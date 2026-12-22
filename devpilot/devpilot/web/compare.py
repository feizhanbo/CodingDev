"""Compare immutable copies of actual starting and candidate code."""

import hashlib
import json
import subprocess
import tempfile
from datetime import UTC, datetime
from pathlib import Path

from devpilot.evals.acceptance import BINDINGS
from devpilot.evals.benchmark import packaged_baseline, prepare_task
from devpilot.security import process_environment, redact
from devpilot.verification.evidence import candidate_digest, inventory
from devpilot.web.server import read_json, save


def probe(repo, python, output):
    try:
        result = subprocess.run(
            [python, str(Path(__file__).with_name("probe.py")), str(repo), str(output)],
            cwd=repo,
            env=process_environment(),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=45,
        )
        if result.returncode or not output.exists():
            return {"error": (result.stderr or result.stdout)[-4000:]}
        return {"cases": json.loads(output.read_text(encoding="utf-8"))}
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {"error": type(exc).__name__}


def compare_run(job, settings):
    workspace = Path(settings.workspace_root).resolve() / job["run_id"] / "repo"
    folder = Path(settings.runs_root).resolve() / job["run_id"]
    original = read_json(folder / "result.json")
    evaluation = read_json(folder / "eval_result.json")
    verification = original.get("verification") or {}
    expected_sha = verification.get("candidate_sha256")
    if original.get("status") == "completed":
        root = Path(verification.get("evidence_ref") or "").resolve()
        if root.parent != folder or not root.name.startswith("verification-") or not expected_sha:
            raise ValueError("缺少已验证快照，无法比较")
        workspace = root / "b"
        if candidate_digest(workspace) != expected_sha:
            raise ValueError("候选快照已变化")
    else:
        expected_sha = None
    if not workspace.is_dir():
        raise ValueError("Candidate workspace is missing")
    with tempfile.TemporaryDirectory(prefix="devpilot-compare-") as folder:
        root = Path(folder)
        before = root / "before"
        after = root / "after"
        starting_point = prepare_task(packaged_baseline(), before, "DEV-001")
        after.mkdir()
        hashes = inventory(workspace)
        for relative, expected in hashes.items():
            source = workspace / relative
            data = source.read_bytes()
            if hashlib.sha256(data).hexdigest() != expected:
                raise ValueError("Candidate changed while snapshotting")
            target = after / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
        result = {
            "run_id": job["run_id"],
            "source": "verified_snapshot" if expected_sha else "diagnostic_workspace",
            "starting_point": starting_point,
            "created_at": datetime.now(UTC).isoformat(),
            "candidate_sha256": hashlib.sha256(
                json.dumps(hashes, sort_keys=True).encode()
            ).hexdigest(),
            "before": probe(before, settings.test_python, root / "before.json"),
            "after": probe(after, settings.test_python, root / "after.json"),
        }
        if candidate_digest(after) != result["candidate_sha256"] or (
            expected_sha and result["candidate_sha256"] != expected_sha
        ):
            raise ValueError("业务探针执行期间候选内容发生变化")
        coverage = original.get("acceptance_coverage") if expected_sha else None
        if (
            expected_sha
            and evaluation.get("run_id") == job["run_id"]
            and evaluation.get("issue_id") == original.get("task_id") == "DEV-001"
            and evaluation.get("verification", {}).get("candidate_sha256") == expected_sha
        ):
            coverage = evaluation.get("acceptance_coverage") or coverage
        if not coverage:
            criteria = job.get("task", {}).get("acceptance_criteria") or [
                c["criterion"] for c in original.get("acceptance_coverage", [])
            ]
            coverage = [
                {"criterion": text, "status": "uncovered", "checks": []} for text in criteria
            ]
        cases = result["after"].get("cases", [])
        before_cases = result["before"].get("cases", [])
        if len(cases) == 3:
            if len(before_cases) != 3 or not before_cases[2].get("passed"):
                cases[2]["passed"] = None
            else:
                cases[2]["passed"] = (
                    cases[2]["passed"] and cases[2]["body"] == before_cases[2]["body"]
                )
            probes = {
                "test_filter_status[paid]": 0,
                "test_invalid_status_is_400": 1,
                "test_no_filter_preserves_response": 2,
            }
            for item in coverage:
                names = BINDINGS["DEV-001"].get(item["criterion"], ())
                if not names or names[0] not in probes:
                    continue
                case = cases[probes[names[0]]]
                verdict = case["passed"]
                # A single probe cannot replace a failed or more comprehensive suite.
                if item.get("method") == "hidden" and verdict is not False:
                    continue
                item.update(
                    status={True: "verified", False: "failed", None: "uncovered"}[verdict],
                    checks=["business_probe"],
                    evidence_refs=["comparison.json"],
                    reason="缺少有效基线" if verdict is None else None,
                )
        result["acceptance_coverage"] = coverage
        result = json.loads(redact(json.dumps(result), (settings.api_key,)))
        save(Path(settings.runs_root) / job["run_id"] / "comparison.json", result)
        return result
