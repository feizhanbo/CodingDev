"""Rebuild the de-identified S5 decision from local ledgers. Never calls a provider."""

import argparse
import hashlib
import json
import re
from collections import Counter
from pathlib import Path

from s5_formal import CASES, REV, suite
from s5_pilot import catalog, digest, samples

PENDING = "NOT_EVALUATED"


def verdict(items, minimum):
    if not items or any(r not in {"PASS", "FAIL", "ERROR"} for r in items):
        return PENDING
    return "PASS" if items.count("PASS") >= minimum else "FAIL"


def score(folder, reviews, *, revision=REV):
    pilot = json.loads((folder / "ledger.json").read_bytes())
    path = folder / "formal/ledger.json"
    formal = json.loads(path.read_bytes()) if path.is_file() else None
    plan = suite(True)
    pilot_plan = samples("preflight", catalog())
    costs = []
    for ledger, rows in [(pilot, pilot_plan), (formal, plan)]:
        if ledger is None:
            continue
        if (
            ledger["revision"] != revision
            or ledger["dataset"] != digest(catalog())
            or ledger["skill"] != "off"
            or ledger["model"] != pilot["model"]
            or ledger["backend"] != pilot["backend"]
        ):
            raise ValueError("Candidate or model mismatch")
        if ledger is formal and ledger["cases"] != hashlib.sha256(CASES.read_bytes()).hexdigest():
            raise ValueError("Review corpus mismatch")
        actual = [r["sample"] for r in ledger["rows"]]
        if actual != [r[0] for r in rows[: len(actual)]]:
            raise ValueError("Unexpected sample order")
        calls = [c for r in ledger["rows"] for c in r["calls"]]
        for key, field in [("inputs", "input_tokens"), ("outputs", "output_tokens")]:
            if sum(c.get(key, 0) for c in calls) != ledger[field]:
                raise ValueError("Usage mismatch")
        if len(calls) != ledger["requests"]:
            raise ValueError("Missing request")
        costs.extend(calls)
    known = {key: sum(c.get(key, 0) for c in costs) for key in ("inputs", "outputs")}
    observed = {r["sample"]: r for r in (formal or {}).get("rows", [])}
    groups = {}
    details = []
    usage_by_kind = {}
    runs = set()
    for name, kind, expected, _ in plan:
        group = (
            name.split(".")[0]
            if kind == "benchmark"
            else (expected if kind == "classify" else "review-" + expected)
        )
        row = observed.get(name, {})
        status = row.get("status", "PENDING")
        if name in reviews:
            if kind != "conversation" or status != PENDING or reviews[name] not in {"PASS", "FAIL"}:
                raise ValueError("Invalid review")
            status = reviews[name]
        if (
            kind == "benchmark"
            and status == "PASS"
            and not (
                row.get("run_id")
                and row.get("candidate")
                and row.get("visible") == "PASS"
                and row.get("hidden") == "PASS"
            )
        ):
            raise ValueError("Missing verification evidence")
        evidence = {}
        if rid := row.get("run_id"):
            if not re.fullmatch(r"run_[a-f0-9]{8}|eval_error_[a-f0-9]{12}", rid):
                raise ValueError("Unexpected run identifier")
            result = folder / "formal" / "runs" / rid / "result.json"
            if result.is_file():
                raw = result.read_bytes()
                data = json.loads(raw)
                if data["run_id"] != rid or data["task_id"] != name.split(".")[0]:
                    raise ValueError("Evidence mismatch")
                evidence = dict(
                    result_sha256=hashlib.sha256(raw).hexdigest(),
                    steps=data["total_steps"],
                    termination=data["termination_reason"],
                    guard_feedback=sum(
                        r["name"] == "guardrail_feedback" for r in data["observations"]
                    ),
                )
                if data.get("error") in {"Exceeded max_steps=30", "Max steps (30) exceeded"}:
                    evidence["termination"] = "max_steps"
                if data.get("error") == "Too many consecutive decisions without action":
                    evidence["termination"] = "no_action"

            if rid in runs:
                raise ValueError("Repeated run")
            runs.add(rid)
        groups.setdefault(group, []).append(status)
        usage = dict(
            requests=len(row.get("calls", [])),
            input_tokens=sum(c.get("inputs", 0) for c in row.get("calls", [])),
            output_tokens=sum(c.get("outputs", 0) for c in row.get("calls", [])),
        )
        usage_by_kind.setdefault(kind, Counter()).update(usage)
        details.append(
            dict(
                sample=name,
                **usage,
                **evidence,
                status=status,
                **{
                    k: row[k]
                    for k in (
                        "stage",
                        "run_id",
                        "candidate",
                        "visible",
                        "hidden",
                        "duration_ms",
                        "first_correct",
                        "retries",
                        "citations",
                    )
                    if k in row
                },
            )
        )
    if set(reviews) - set(observed):
        raise ValueError("Review without sample")
    intent = [s for k in catalog()["intent"] for s in groups[k]]
    intent_result = verdict(intent, 81)
    if intent_result == "PASS" and any(
        groups[k].count("PASS") < 8
        for k in catalog()["intent"]
        if k not in ("unclear", "unsupported")
    ):
        intent_result = "FAIL"
    bench = [groups[f"DEV-{i:03}"] for i in range(1, 9)]
    ability = verdict(sum(bench, []), 0)
    if "FAIL" in bench[0] or sum(g.count("FAIL") >= 2 for g in bench[1:5]) >= 2:
        ability = "FAIL"
    if ability == "PASS" and (
        bench[0].count("PASS") != 3 or sum(g.count("PASS") >= 2 for g in bench[1:5]) < 3
    ):
        ability = "FAIL"
    return dict(
        revision=revision,
        dataset=pilot["dataset"],
        model=pilot["model"],
        skill="off",
        known_tokens=known,
        requests=len(costs),
        unsettled=sum("inputs" not in c or "outputs" not in c for c in costs),
        usd=None,
        formal_usage=usage_by_kind,
        classification=intent_result,
        classification_counts={
            k: dict(
                first=sum(
                    bool(r.get("first_correct"))
                    for r in observed.values()
                    if r["sample"].startswith(k + "-") and "-review-" not in r["sample"]
                ),
                final=groups[k].count("PASS"),
                planned=10,
            )
            for k in catalog()["intent"]
        },
        clarification=verdict(groups["review-clarify"], 9),
        questions=verdict(
            sum((groups["review-" + k] for k in ("explain", "review", "diagnose")), []), 14
        ),
        benchmark_ability=ability,
        benchmark_started=sum(s != "PENDING" for g in bench for s in g),
        benchmark_completed=sum(s in {"PASS", "FAIL"} for g in bench for s in g),
        stop=(formal or {}).get("stop"),
        groups={k: dict(Counter(v)) for k, v in groups.items()},
        decision="HOLD",
        remaining=["dynamic", "second_project_live", "cross_day", "business_signoff"],
        rows=details,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pilot", type=Path)
    parser.add_argument("--reviews", type=Path)
    args = parser.parse_args()
    print(
        json.dumps(
            score(args.pilot, json.loads(args.reviews.read_bytes()) if args.reviews else {}),
            indent=2,
        )
    )
