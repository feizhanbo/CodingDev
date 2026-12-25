"""Offline paired diagnostics and intake report. No source, prompts, answers or patches exported."""

import argparse
import ast
import json
from pathlib import Path

from check_s5_evidence import verify
from devpilot.domain.decision import ToolAction
from devpilot.runtime.shared.strategy import fingerprint
from s5_pilot import REV as OLD
from s5_score import score
from s51 import CORPUS, DATASET, DIAGNOSTICS, MODEL, REV, manifest, validate


def load(path):
    return json.loads(path.read_bytes())


def metrics(observations, actions):
    # A proxy for progress, not proof that the actions solved the task.
    seen, passed = set(), set()
    effective = duplicate_tests = duplicate_reads = plan_errors = tools = writes = 0
    for obs in observations:
        name = obs["name"]
        data = obs.get("data") or {}
        if name == "guardrail_feedback":
            plan_errors += int(
                data.get("reason") == "invalid_plan"
                or obs["summary"].startswith("Each step needs a unique")
            )
        if obs["source"] != "tool":
            continue
        tools += 1
        if not obs["success"]:
            if name == "test.run":
                passed.clear()
            continue
        if name in {"code.create_file", "code.apply_patch"}:
            if (
                data.get("path")
                or data.get("written_paths")
                or data.get("modified_files")
            ):
                seen.clear()
                passed.clear()
                writes += 1
                effective += 1
        elif name == "test.run":
            key = fingerprint(ToolAction(tool=name, arguments=actions[obs["step_id"]]))
            if key in passed:
                duplicate_tests += 1
            else:
                passed.add(key)
                effective += 1
        else:
            key = (name, json.dumps(data, sort_keys=True))
            if key in seen:
                duplicate_reads += 1
            else:
                seen.add(key)
                effective += 1
    return {
        "tools": tools,
        "writes": writes,
        "effective": effective,
        "effective_pct": round(100 * effective / tools, 1) if tools else None,
        "productive_step_pct": round(100 * effective / len(observations), 1)
        if observations
        else None,
        "repeated_reads": duplicate_reads,
        "repeated_green": duplicate_tests,
        "plan_errors": plan_errors,
        "steps": len(observations),
    }


def plan_signals(history, events):
    """Describe receipt gaps. Do not infer that prior writes satisfy revised criteria."""
    writes = {}
    for o in history:
        if o["success"] and o["name"] in {"code.create_file", "code.apply_patch"}:
            data = o.get("data") or {}
            for path in data.get("written_paths") or [data.get("path")]:
                if path:
                    writes.setdefault(path, []).append(o["step_id"])
    previous = None
    gaps = set()
    lost_suite = 0
    for event in events:
        if event["event"] != "plan_progress":
            continue
        current = event["data"]
        if (
            previous
            and previous["revision"] != current["revision"]
            and previous["suite_step"] is not None
            and current["suite_step"] is None
        ):
            lost_suite += 1
        for step in current["steps"]:
            if step["write_step"] is None and any(
                i <= event["step"] for i in writes.get(step["target"], [])
            ):
                gaps.add(step["target"])
        previous = current
    return {
        "written_but_uncredited_files": len(gaps),
        "suite_resets_on_revision": lost_suite,
    }


def run_metrics(path):
    result = load(path / "result.json")
    with (path / "trace.jsonl").open() as trace:
        events = list(map(json.loads, trace))
    actions = {
        e["step"] + 1: ast.literal_eval(e["arguments_summary"])
        for e in events
        if e["event"] == "tool_call" and e["tool"] == "test.run"
    }
    history = result["observations"]
    return {**metrics(history, actions), **plan_signals(history, events)}


def diagnostic(folder, old=False):
    ledger = load(folder / "ledger.json")
    if (
        ledger["revision"] != (OLD if old else REV)
        or ledger["dataset"] != DATASET
        or ledger["cases"] != CORPUS
        or ledger["model"] != MODEL
        or ledger["skill"] != "off"
        or ledger["backend"] != "langchain"
        or ledger["temperature"] != 0
    ):
        raise ValueError("Not a matching comparison group")
    receipts = {r["sample"]: r for r in verify(folder)}
    result = {}
    for r in ledger["rows"]:
        name = r["sample"]
        if name not in receipts:
            continue
        task = name.removesuffix(".1") if old else name
        if task not in DIAGNOSTICS:
            continue
        path = folder / "runs" / r["run_id"]
        result[task] = {
            **run_metrics(path),
            "status": r["status"],
            "requests": len(r["calls"]),
            "input_tokens": sum(c["inputs"] for c in r["calls"]),
            "output_tokens": sum(c["outputs"] for c in r["calls"]),
            "duration_ms": r["duration_ms"],
            "termination": receipts[name]["termination"],
            "visible": r.get("visible"),
            "hidden": r.get("hidden"),
        }
    return result


def report(root, old, reviews):
    plan = manifest()
    if load(root / "plan.json") != plan:
        raise ValueError("Wrong plan")
    result = {
        "revision": REV,
        "decision": "HOLD",
        "official_benchmark_runs": 0,
        "phases": {},
        "input_tokens": 0,
        "output_tokens": 0,
        "usd": None,
    }
    for phase, spec in plan["phases"].items():
        path = (root if phase == "pilot" else root / phase) / "ledger.json"
        result["phases"][phase] = {"planned": len(spec["planned"]), "started": 0}
        if path.exists():
            ledger = load(path)
            validate(ledger, plan, phase)
            if phase == "pilot":
                for row in ledger["rows"]:
                    if row["kind"] == "development" and row.get("run_id"):
                        path = (root / "runs" / row["run_id"]).resolve()
                        if path.parent != (root / "runs").resolve():
                            raise ValueError("Invalid run identifier")
                        result["pilot_development"] = {
                            "status": row["status"],
                            **run_metrics(path),
                        }
            summary = result["phases"][phase]
            summary.update(
                started=len(ledger["rows"]),
                stop=ledger["stop"],
                requests=ledger["requests"],
            )
            for key in ("input_tokens", "output_tokens"):
                summary[key] = ledger[key]
                result[key] += ledger[key]
    if (root / "ledger.json").exists():
        intake = score(root, reviews, revision=REV)
        result["intake"] = {
            k: intake[k]
            for k in (
                "classification",
                "classification_counts",
                "clarification",
                "questions",
            )
        }
        result["intake"]["rows"] = [
            r for r in intake["rows"] if not r["sample"].startswith("DEV-")
        ]
    previous = diagnostic(old / "formal", True)
    new = (
        diagnostic(root / "diagnostic")
        if (root / "diagnostic/ledger.json").exists()
        else {}
    )
    result["pairs"] = {
        k: {"s5_first": previous[k], "s51": new.get(k)} for k in DIAGNOSTICS
    }
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("old", type=Path)
    parser.add_argument("--reviews", type=Path)
    args = parser.parse_args()
    print(
        json.dumps(
            report(
                args.directory, args.old, load(args.reviews) if args.reviews else {}
            ),
            indent=2,
        )
    )
