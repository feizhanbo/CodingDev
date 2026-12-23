"""Offline administration. Stop the server and workers before using these commands."""

import argparse
import hashlib
import json
import re
import shutil
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path

from devpilot.persistence.threads import ThreadStore
from devpilot.security import linked
from devpilot.verification.evidence import candidate_digest

DB = "workbench.sqlite3"
DIGEST = re.compile("[a-f0-9]{64}")


def files(root):
    if linked(root) or not root.is_dir():
        raise ValueError("Expected a local directory")
    for path in root.iterdir():
        if linked(path):
            raise ValueError(f"Refusing link: {path}")
        if path.is_dir():
            yield from files(path)
        elif path.is_file():
            yield path
        else:
            raise ValueError(f"Special file: {path}")


def manifest(root):
    result = {}
    for path in files(root):
        with path.open("rb") as stream:
            result[path.relative_to(root).as_posix()] = hashlib.file_digest(
                stream, "sha256"
            ).hexdigest()
    return result


def inspect_store(root, db):
    if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
        raise ValueError("Database integrity check failed")
    refs = set()

    def visit(value):
        if isinstance(value, dict):
            for child in value.values():
                visit(child)
        elif isinstance(value, list):
            for child in value:
                visit(child)
        elif isinstance(value, str) and DIGEST.fullmatch(value):
            refs.add(value)

    def record(value, job):
        if not isinstance(value, dict):
            raise ValueError("Invalid record")
        if job and value.get("status") in {"waiting", "queued", "running"}:
            raise ValueError("Resolve outstanding jobs before maintenance")
        visit(value)

    for table in ("threads", "dispatch"):
        for (data,) in db.execute(f"SELECT data FROM {table}"):
            record(json.loads(data), table == "dispatch")
    for folder in ("conversations", "web-jobs"):
        for path in (root / folder).glob("*.json"):
            record(json.loads(path.read_bytes()), folder == "web-jobs")
    vault = root / "versions"
    unused = []
    if vault.exists():
        for path in vault.iterdir():
            if DIGEST.fullmatch(path.name):
                if candidate_digest(path) != path.name:
                    raise ValueError("Damaged snapshot")
                if path.name not in refs:
                    unused.append(path.name)
    for (data,) in db.execute("SELECT data FROM threads"):
        thread = json.loads(data)
        for row in [thread, *thread.get("history", [])]:
            for field in ("initial", "head", "base", "snapshot"):
                key = row.get(field)
                if key and (not DIGEST.fullmatch(key) or not (vault / key).is_dir()):
                    raise ValueError("Missing snapshot")
            if row.get("accepted") and row.get("result_sha256"):
                rid = row["run_id"]
                if not re.fullmatch("run_[a-f0-9]{8}", rid):
                    raise ValueError("Invalid run")
                raw = (root / rid / "result.json").read_bytes()
                if hashlib.sha256(raw).hexdigest() != row["result_sha256"]:
                    raise ValueError("Damaged report")
    return sorted(unused)


def copy_store(source, dest, *, preflight=False):
    list(files(source))
    if not preflight and not (source / DB).is_file():
        raise ValueError("Missing database")
    dest.mkdir()
    for folder in ("conversations", "web-jobs") if preflight else ():
        if (source / folder).exists():
            shutil.copytree(source / folder, dest / folder)
    if not preflight:
        for path in source.iterdir():
            if path.name in {DB, DB + "-shm", DB + "-wal", DB + "-journal"}:
                continue
            if path.is_dir():
                shutil.copytree(path, dest / path.name)
            else:
                shutil.copy2(path, dest / path.name)
    if (source / DB).exists():
        with (
            closing(sqlite3.connect((source / DB).as_uri() + "?mode=ro", uri=True)) as src,
            closing(sqlite3.connect(dest / DB)) as out,
        ):
            src.backup(out)


def maintain(action, root, target=None, digest=None):
    if linked(root):
        raise ValueError("Refusing linked root")
    root = root.resolve(strict=True)
    if action == "preflight":
        with tempfile.TemporaryDirectory() as tmp:
            copy = Path(tmp) / "runs"
            copy_store(root, copy, preflight=True)
            return ThreadStore(copy).migrate(dry_run=True)
    if action == "clean":
        list(files(root))
        if not (root / DB).is_file():
            raise ValueError("Missing database")
        with closing(sqlite3.connect(root / DB)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            unused = inspect_store(root, db)
            if digest is None:
                return {"unreferenced": unused}
            if digest not in unused:
                raise ValueError("Snapshot referenced or unavailable")
            shutil.rmtree(root / "versions" / digest)
            return {"removed": digest}
    if action not in {"backup", "restore"} or not target:
        raise ValueError("Expected backup or restore destination")
    if linked(target) or target.exists() or target.resolve().is_relative_to(root):
        raise ValueError("Choose a new destination outside the source")
    with tempfile.TemporaryDirectory(dir=target.parent) as tmp:
        stage = Path(tmp) / "stage"
        if action == "backup":
            stage.mkdir(mode=0o700)
            data = stage / "runs"
            copy_store(root, data)
        else:
            list(files(root))
            data = stage
            shutil.copytree(root / "runs", data)
            if manifest(data) != json.loads((root / "manifest.json").read_bytes()):
                raise ValueError("Backup manifest mismatch")
        with closing(sqlite3.connect(data / DB)) as db:
            inspect_store(data, db)
        if action == "backup":
            (stage / "manifest.json").write_text(json.dumps(manifest(data)), encoding="utf8")
        stage.rename(target)
    return {"destination": str(target)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    for name in ("preflight", "backup", "restore", "clean"):
        command = commands.add_parser(name)
        command.add_argument("root", type=Path)
        if name in {"backup", "restore"}:
            command.add_argument("target", type=Path)
        if name == "clean":
            command.add_argument("--apply", dest="digest")
    try:
        print(json.dumps(maintain(**vars(parser.parse_args())), indent=2))
    except (ValueError, OSError, sqlite3.Error, KeyError, TypeError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
