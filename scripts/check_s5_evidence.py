"""Check metering and replay passing runs without invoking a model or candidate code."""

import argparse
import hashlib
import json
import re
import subprocess
import tempfile
from collections import Counter
from pathlib import Path

from devpilot.evals.benchmark import packaged_baseline, prepare_task
from devpilot.security import process_environment
from devpilot.verification.evidence import candidate_digest


def verify(folder):
    ledger = json.loads((folder / "ledger.json").read_bytes())
    results = []
    for row in ledger["rows"]:
        if row["kind"] != "benchmark" or row["status"] == "RUNNING":
            continue
        rid = row.get("run_id", "")
        if not re.fullmatch("run_[a-f0-9]{8}", rid):
            if row["status"] == "ERROR":
                continue
            raise ValueError("Unrecognized run")
        directory = folder / "runs" / rid
        result = json.loads((directory / "result.json").read_bytes())
        issue = row["sample"].split(".")[0]
        if result["run_id"] != rid or result["task_id"] != issue:
            raise ValueError("Evidence mismatch")
        calls = json.loads((directory / "llm-requests.json").read_bytes())
        metered = [(c.get("inputs"), c.get("outputs")) for c in row["calls"]]
        recorded = [(c.get("input_tokens"), c.get("output_tokens")) for c in calls]
        extra = calls[len(metered) :]
        # The runtime records rejected local attempts too. Keep those visible.
        if extra and not (
            row is ledger["rows"][-1]
            and row["status"] == "ERROR"
            and ledger["stop"] in {"limit", "unsettled"}
            and all(
                c.get("error_type") == "RuntimeError"
                and c.get("status") == "api_error"
                and c.get("input_tokens") is None
                and c.get("output_tokens") is None
                for c in extra
            )
        ):
            raise ValueError(f"Unexplained extra requests: {rid}")
        if metered != recorded[: len(metered)] or any(None in c for c in metered):
            raise ValueError(f"Usage mismatch: {rid}")
        entries = result["observations"]
        evidence = dict(
            sample=row["sample"],
            run=rid,
            status=row["status"],
            responses=dict(Counter(c["model"] for c in calls[: len(metered)])),
            local_errors_without_usage=len(extra),
            steps=result["total_steps"],
            termination=result["termination_reason"],
            target_errors=sum(o["summary"].startswith("Each step needs a unique") for o in entries),
            green_tests=sum(o["name"] == "test.run" and o["success"] for o in entries),
        )
        if result.get("error") in {"Exceeded max_steps=30", "Max steps (30) exceeded"}:
            evidence["termination"] = "max_steps"
        if result.get("error") == "Too many consecutive decisions without action":
            evidence["termination"] = "no_action"
        if row["status"] == "PASS":
            diff = (directory / "final.diff").read_bytes()
            proof = result["verification"]
            if (
                not proof["success"]
                or hashlib.sha256(diff).hexdigest() != proof["diff_sha256"]
                or proof["candidate_sha256"] != row["candidate"]
            ):
                raise ValueError(f"Invalid receipt: {rid}")
            with tempfile.TemporaryDirectory() as temp:
                fresh = Path(temp) / "source"
                prepare_task(packaged_baseline(), fresh, issue)
                evidence["baseline"] = candidate_digest(fresh)
                subprocess.run(
                    ["git", "-c", "core.autocrlf=false", "apply", "--binary", "-"],
                    cwd=fresh,
                    input=diff,
                    check=True,
                    env=process_environment(),
                )
                evidence["replay"] = candidate_digest(fresh)
                if evidence["replay"] != row["candidate"]:
                    raise ValueError(f"Replay mismatch: {rid}")
        results.append(evidence)
    return results


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("formal", type=Path)
    print(json.dumps(verify(parser.parse_args().formal), indent=2))
