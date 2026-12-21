"""Local conversation aggregates and durable dispatch records.

The workbench serializes per-thread changes with RunLock. No transaction spans an
LLM call, subprocess launch or filesystem copy. Old JSON files stay read-only.
"""

import json
import re
import sqlite3
from contextlib import closing, contextmanager
from datetime import UTC, datetime
from pathlib import Path


def now():
    return datetime.now(UTC).isoformat()


class ThreadStore:
    def __init__(self, root):
        self.root = Path(root).resolve()
        self.path = self.root / "workbench.sqlite3"
        if self.path.resolve() != self.path:
            raise ValueError("Invalid workbench database path")
        with self.transaction() as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS threads(id TEXT PRIMARY KEY, updated TEXT, data TEXT)"
            )
            db.execute("CREATE TABLE IF NOT EXISTS cancellations(id TEXT PRIMARY KEY)")
            db.execute("CREATE TABLE IF NOT EXISTS dispatch(id TEXT PRIMARY KEY, data TEXT)")
            db.execute(
                "CREATE TABLE IF NOT EXISTS confirmations(thread TEXT, key TEXT,"
                " revision INTEGER, job TEXT, PRIMARY KEY(thread,key))"
            )

    @contextmanager
    def transaction(self):
        with closing(sqlite3.connect(self.path, timeout=10)) as db, db:
            yield db

    def migrate(self, dry_run=False):
        report = {"imported": [], "invalid": [], "existing": [], "missing_jobs": []}
        with self.transaction() as db:
            for path in sorted((self.root / "conversations").glob("*.json")):
                try:
                    if path.resolve() != path or not re.fullmatch("[a-f0-9]{32}", path.stem):
                        raise ValueError
                    if db.execute("SELECT 1 FROM threads WHERE id=?", (path.stem,)).fetchone():
                        report["existing"].append(path.stem)
                        continue
                    c = json.loads(path.read_text(encoding="utf8"))
                    if (
                        c["id"] != path.stem
                        or not c["messages"]
                        or not isinstance(c["revision"], int)
                    ):
                        raise ValueError
                    c["title"] = c["messages"][0]["content"][:64]
                    if jid := c.get("job_id"):
                        if (
                            not re.fullmatch("[a-f0-9]{32}", jid)
                            or not (self.root / "web-jobs" / (jid + ".json")).is_file()
                        ):
                            report["missing_jobs"].append(path.stem)
                        c["legacy"] = True
                    if not dry_run:
                        db.execute(
                            "INSERT OR IGNORE INTO threads VALUES(?,?,?)",
                            (
                                path.stem,
                                datetime.fromtimestamp(path.stat().st_mtime, UTC).isoformat(),
                                json.dumps(c),
                            ),
                        )
                    report["imported"].append(path.stem)
                except (OSError, ValueError, TypeError, KeyError, IndexError):
                    report["invalid"].append(path.name)
        return report

    def get(self, cid):
        with self.transaction() as db:
            row = db.execute("SELECT data FROM threads WHERE id=?", (cid,)).fetchone()
            return json.loads(row[0]) if row else None

    def history(self, q, archived, offset, limit, project=None, default=None):
        with self.transaction() as db:
            rows = db.execute(
                """SELECT id,updated,json_extract(data,'$.title'),json_extract(data,'$.status')
                FROM threads WHERE coalesce(json_extract(data,'$.archived'),0)=?
                AND instr(lower(json_extract(data,'$.title')),lower(?))>0
                AND (? IS NULL OR coalesce(json_extract(data,'$.project'),?)=?)
                ORDER BY updated DESC,id LIMIT ? OFFSET ?""",
                (archived, q, project, default, project, limit, offset),
            )
            return [dict(id=i, updated=t, title=name, status=s) for i, t, name, s in rows]

    def save(self, c, job=None):
        with self.transaction() as db:
            db.execute(
                "INSERT OR REPLACE INTO threads VALUES(?,?,?)",
                (c["id"], now(), json.dumps(c, ensure_ascii=False)),
            )
            if job:
                db.execute(
                    "INSERT INTO confirmations VALUES(?,?,?,?)",
                    (c["id"], c["execution_key"], c["revision"], job["job_id"]),
                )
                db.execute("INSERT INTO dispatch VALUES(?,?)", (job["job_id"], json.dumps(job)))

    def confirmation(self, cid, key):
        with self.transaction() as db:
            return db.execute(
                "SELECT revision,job FROM confirmations WHERE thread=? AND key=?", (cid, key)
            ).fetchone()

    def pending(self):
        with self.transaction() as db:
            return bool(
                db.execute(
                    "SELECT 1 FROM dispatch WHERE json_extract(data,'$.status')='waiting' LIMIT 1"
                ).fetchone()
            )

    def ids(self):
        with self.transaction() as db:
            return [row[0] for row in db.execute("SELECT id FROM dispatch")]

    def job(self, jid):
        with self.transaction() as db:
            row = db.execute("SELECT data FROM dispatch WHERE id=?", (jid,)).fetchone()
            return json.loads(row[0]) if row else {}

    def mark_interrupted(self, job):
        """Do not overwrite a concurrently recorded worker receipt or a fresh launch."""
        with self.transaction() as db:
            db.execute(
                """UPDATE dispatch SET data=?
                WHERE id=? AND json_extract(data,'$.launch_id') IS ?
                AND json_extract(data,'$.status') IN ('queued','running')""",
                (json.dumps(job), job["job_id"], job.get("launch_id")),
            )

    def cancel(self, jid):
        with self.transaction() as db:
            db.execute("INSERT OR IGNORE INTO cancellations VALUES(?)", (jid,))

    def cancelled(self, jid):
        with self.transaction() as db:
            return bool(db.execute("SELECT 1 FROM cancellations WHERE id=?", (jid,)).fetchone())

    def claim(self, job):
        """Only the worker belonging to this exact launch can leave queued."""
        with self.transaction() as db:
            return (
                db.execute(
                    """UPDATE dispatch SET data=? WHERE id=?
                AND json_extract(data,'$.status')='queued'
                AND json_extract(data,'$.launch_id')=?""",
                    (json.dumps(job), job["job_id"], job["launch_id"]),
                ).rowcount
                == 1
            )

    def update(self, job):
        with self.transaction() as db:
            if not db.execute(
                "UPDATE dispatch SET data=? WHERE id=?", (json.dumps(job), job["job_id"])
            ).rowcount:
                raise ValueError("Missing dispatch record")


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser()
    parser.add_argument("runs_root", type=Path)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    print(json.dumps(ThreadStore(args.runs_root).migrate(not args.apply), indent=2))
