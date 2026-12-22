"""Content-addressed, filtered project versions. Only verified candidates can advance a thread."""

import hashlib
import json
import re
import shutil
import subprocess
import tempfile
from io import BytesIO
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

from devpilot.security import permitted_files, process_environment
from devpilot.storage import tree_bytes
from devpilot.tools.repo.streaming import content_digest
from devpilot.verification.evidence import candidate_digest, inventory


class Versions:
    def __init__(self, settings):
        self.settings = settings
        self.runs = Path(settings.runs_root).resolve()
        self.root = self.runs / "versions"
        self.project = Path(settings.base_repo).resolve()
        if self.root.resolve() != self.root:
            raise ValueError("版本目录不可用")

    def open(self, digest):
        if not re.fullmatch("[a-f0-9]{64}", digest or ""):
            raise ValueError("无效版本")
        path = self.root / digest
        if path.resolve() != path or candidate_digest(path) != digest:
            raise ValueError("版本已变化，请核对备份")
        return path

    def _sources(self, source):
        return [
            p
            for p in permitted_files(source, source)
            if not p.name.endswith((".pyc", ".pyo", ".db", ".db-journal"))
            and (source != self.project or not p.is_relative_to(self.runs))
        ]

    def project_files(self):
        if not self.project.is_dir() or self.project.resolve() != self.project:
            raise ValueError("原仓库不可用")
        return self._sources(self.project)

    def compare_project(self, initial):
        """Check local edits against the original source, not our own later changes."""
        original = inventory(self.open(initial))
        current = {}
        total = 0
        for path in self.project_files():
            if not path.is_file():
                raise ValueError("不支持特殊文件")
            total += path.stat().st_size
            if total > self.settings.workspace_max_bytes:
                raise ValueError("项目超过工作区大小上限")
            current[path.relative_to(self.project).as_posix()] = content_digest(path)
        changed = sorted(
            p for p in original.keys() | current.keys() if original.get(p) != current.get(p)
        )
        fingerprint = hashlib.sha256(json.dumps(current, sort_keys=True).encode()).hexdigest()
        return dict(changed=len(changed), paths=changed[:20], digest=fingerprint)

    def freeze(self, source, expected=None):
        if not source.is_dir() or source.resolve() != source:
            raise ValueError("项目或候选目录不存在")
        self.root.mkdir(exist_ok=True)
        files = self._sources(source)
        size = sum(p.stat().st_size for p in files)
        if (
            size > self.settings.workspace_max_bytes
            or tree_bytes(self.runs) + size > self.settings.runs_total_max_bytes
        ):
            raise ValueError("版本存储空间不足")
        with tempfile.TemporaryDirectory(dir=self.root) as tmp:
            stage = Path(tmp) / "source"
            stage.mkdir()
            for p in files:
                if not p.is_file():
                    raise ValueError("不支持特殊文件")
                dest = stage / p.relative_to(source)
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(p, dest)
            digest = candidate_digest(stage)
            if expected and digest != expected:
                raise ValueError("候选摘要与验证证据不符")
            target = self.root / digest
            if not target.exists():
                try:
                    stage.rename(target)
                except OSError:
                    if not target.exists():
                        raise
            self.open(digest)
            return digest

    def candidate(self, job):
        rid = job.get("run_id") or ""
        if job["status"] != "completed" or not re.fullmatch("run_[a-f0-9]{8}", rid):
            raise ValueError("无法接受未完成的运行")
        root = self.runs / rid
        result_file = root / "result.json"
        if result_file.resolve() != result_file:
            raise ValueError("证据路径异常")
        raw = result_file.read_bytes()
        if not job.get("result_sha256") or job["result_sha256"] != hashlib.sha256(raw).hexdigest():
            raise ValueError("验证报告已变化或缺少摘要，无法接受")
        result = json.loads(raw)
        verification = result.get("verification") or {}
        if (
            result["run_id"] != rid
            or result["task_id"] != job["task"]["id"]
            or result["status"] != "completed"
            or result.get("artifact_errors")
            or not verification.get("success")
            or any(not row.get("passed") for row in verification.get("checks", []))
            or any(row.get("status") == "failed" for row in verification.get("coverage", []))
            or not verification.get("candidate_sha256")
        ):
            raise ValueError("运行与验证证据不一致")
        rows = verification.get("coverage", [])
        criteria = job["task"]["acceptance_criteria"]
        if len(rows) != len(criteria) or any(
            row.get("index") != index
            or row.get("criterion") != criteria[index]
            or row.get("status") not in {"verified", "uncovered"}
            for index, row in enumerate(rows)
        ):
            raise ValueError("验收条件与验证报告不匹配")
        evidence = Path(verification["evidence_ref"]).resolve()
        if evidence.parent != root or not re.fullmatch("verification-[0-9a-f]{32}", evidence.name):
            raise ValueError("无效候选目录")
        base = job["task"]["metadata"]["base_snapshot"]
        if candidate_digest(root / "trusted" / "baseline") != base:
            raise ValueError("执行起点与确认版本不匹配")
        return self.freeze(evidence / "b", verification["candidate_sha256"])

    def export(self, base, head):
        """Recreate the patch including new files; replay it before returning bytes."""

        def git(cwd, *args, data=None):
            return subprocess.run(
                ["git", "-c", "core.autocrlf=false", "-c", "core.safecrlf=false", *args],
                cwd=cwd,
                env=process_environment(),
                timeout=45,
                input=data,
                capture_output=True,
            )

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            a, b = root / "a", root / "b"
            for name, path in ((base, a), (head, b)):
                source = self.open(name)
                path.mkdir()
                for relative in inventory(source):
                    target = path / relative
                    target.parent.mkdir(exist_ok=True, parents=True)
                    shutil.copyfile(source / relative, target)
            diff = git(
                root,
                "diff",
                "--no-index",
                "--binary",
                "--no-ext-diff",
                "--no-color",
                "--src-prefix=",
                "--dst-prefix=",
                "--",
                "a",
                "b",
            )
            if diff.returncode not in (0, 1):
                raise ValueError("无法生成补丁")
            if (
                diff.stdout
                and git(
                    a, "apply", "--binary", "--whitespace=nowarn", "-", data=diff.stdout
                ).returncode
            ):
                raise ValueError("补丁无法在基线上回放")
            if candidate_digest(a) != head:
                raise ValueError("补丁回放摘要不一致")
            return diff.stdout

    def bundle(self, initial, item):
        """Export portable evidence without worker paths, prompts or execution logs."""
        head = item["snapshot"]
        rid = item["run_id"]
        if not re.fullmatch("run_[0-9a-f]{8}", rid):
            raise ValueError("运行标识无效")
        report = self.runs / rid / "result.json"
        if report.resolve() != report:
            raise ValueError("报告路径发生变化")
        raw = report.read_bytes()
        if hashlib.sha256(raw).hexdigest() != item.get("result_sha256"):
            raise ValueError("报告摘要不一致")
        verification = json.loads(raw)["verification"]
        manifest = {
            "initial": initial,
            "accepted": item,
            "files": inventory(self.open(head)),
            "checks": [
                {
                    "name": v["name"],
                    "passed": v["passed"],
                    "passed_tests": v.get("result", {}).get("passed"),
                    "failed_tests": v.get("result", {}).get("failed"),
                }
                for v in verification["checks"]
            ],
            "coverage": [
                {
                    "index": row["index"],
                    "criterion": row["criterion"],
                    "status": row["status"],
                    "checks": row.get("checks", []),
                    "human_checked": row["index"] in item.get("checked", []),
                }
                for row in verification["coverage"]
            ],
        }
        data = BytesIO()
        with ZipFile(data, "w", compression=ZIP_DEFLATED) as output:
            for filename, base in (
                ("incremental.patch", item["base"]),
                ("cumulative.patch", initial),
            ):
                patch = self.export(base, head)
                output.writestr(filename, patch)
                manifest[filename] = hashlib.sha256(patch).hexdigest()
            output.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2))
        return data.getvalue()
