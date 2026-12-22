"""Offline comparison of matched capability runs. No credentials or model calls."""

import argparse
import csv
import hashlib
import json
from collections import Counter
from pathlib import Path
from statistics import median

MODES = ("off", "manual", "auto")
ISSUES = tuple(f"DEV-{i:03d}" for i in range(1, 9))


def read(path):
    return json.loads(path.read_text(encoding="utf8"))


def require(condition, message):
    if not condition:
        raise ValueError(message)


def plan(pilot):
    issues = ("DEV-001", "DEV-002", "DEV-005") if pilot else ISSUES
    return [
        {"issue": issue, "round": n + 1, "mode": mode, "path": None}
        for n in range(1 if pilot else 3)
        for issue in issues
        for mode in MODES[n:] + MODES[:n]
    ]


def key(row):
    return row["issue"], row["round"], row["mode"]


def compare(manifest, root):
    planned = plan(manifest["pilot"])
    records = manifest["runs"]
    require(
        len(records) == len(planned) and set(map(key, records)) == set(map(key, planned)),
        "Missing, duplicate or unexpected slots",
    )
    seen = set()
    frozen = {}

    def pin(field, value):
        require(value and frozen.setdefault(field, value) == value, f"Mismatch: {field}")

    for slot in records:
        require(set(slot) == {"issue", "round", "mode", "path"}, "Unexpected manifest fields")
        issue, _, mode = key(slot)
        slot["status"] = "UNRUN"
        if not slot["path"]:
            continue
        path = root / slot["path"]
        report = read(path)
        rid = report["run_id"]
        require(rid not in seen and issue == report["issue_id"], "Duplicate run or issue mismatch")
        seen.add(rid)
        require(report["evaluation_mode"] == "capability", "Smoke is not capability evidence")
        status = report["evaluation_status"]
        require(status in ("PASS", "FAIL", "NOT_EVALUATED", "ERROR"), "Invalid outcome")
        slot.update(status=status, run_id=rid)
        if status == "ERROR" and not report.get("skill"):
            continue
        skill = report["skill"]
        binding = skill["binding"]
        require(binding["options"]["mode"] == mode, "Mode mismatch")
        require(report["agent_status"] in ("completed", "failed"), "Invalid agent status")
        directory = path.parent
        checkpoint = read(directory / "checkpoint.json")
        result = read(directory / "result.json")
        require(
            checkpoint["run_id"] == result["run_id"] == rid
            and checkpoint["skill"] == result["skill"] == skill
            and checkpoint["purpose"] == "evaluation"
            and checkpoint["state"]["task"]["id"] == result["task_id"] == issue
            and report["agent_status"] == result["status"],
            "Evidence mismatch",
        )
        if status == "PASS":
            proof = report["verification"]
            candidate = proof["candidate_sha256"]
            require(
                report["task_success"] is True
                and result["status"] == "completed"
                and candidate
                and all(
                    proof[s]["candidate_sha256"] == candidate and proof[s]["status"] == "PASS"
                    for s in ("visible", "hidden")
                )
                and hashlib.sha256((directory / "final.diff").read_bytes()).hexdigest()
                == proof["diff_sha256"],
                "Missing PASS evidence",
            )
        pin("runtime", checkpoint["identity"])
        pin(
            "task-" + issue,
            {k: v for k, v in checkpoint["state"]["task"].items() if k != "metadata"},
        )
        pin("baseline-" + issue, read(directory / "trusted/manifest.json")["files"])
        pin("limits", [binding["max_chars"], binding["policy_version"]])
        if mode != "off":
            pin("catalog", binding["catalog_sha256"])
        selected = binding["selection"]["name"]
        if selected:
            pin("content-" + selected, binding["content_sha256"])
        pin(issue + "-" + mode, skill["binding_sha256"])
        requests = read(directory / "llm-requests.json")
        for request in requests:
            if request.get("model"):
                pin("model", request["model"])

        def total(field, requests=requests):
            if requests and all(r.get(field) is not None for r in requests):
                return sum(r[field] for r in requests)
            return None

        trace = directory / "trace.jsonl"
        resumes = None
        if trace.is_file():
            with trace.open(encoding="utf8") as events:
                resumes = sum(json.loads(line)["event"] == "run_resumed" for line in events)
        slot.update(
            resumes=resumes,
            selected=selected,
            reason=binding["selection"]["reason"],
            tokens=report["token_usage"],
            input_tokens=total("input_tokens"),
            output_tokens=total("output_tokens"),
            requests=report["llm_requests"],
            steps=report["avg_steps"],
            retries=report["avg_test_retries"],
            duration_ms=report["runtime_duration_ms"],
            verified=sum(c["status"] == "verified" for c in report["acceptance_coverage"]),
            patch_failures=sum(
                o["name"] == "code.apply_patch" and not o["success"] for o in result["observations"]
            ),
            **{k: skill[k] for k in ("characters", "injections", "denials", "reductions")},
        )
    slots = {key(s): s for s in records}
    summary = {}
    for mode in MODES:
        rows = [r for r in records if r["mode"] == mode]
        counts = Counter(r["status"] for r in rows)
        valid = counts["PASS"] + counts["FAIL"]
        transitions = Counter()
        growth = []
        for row in rows:
            old = slots[row["issue"], row["round"], "off"]
            pair = (old["status"], row["status"])
            if set(pair) <= {"PASS", "FAIL"}:
                transitions[" → ".join(pair)] += 1
                if old.get("tokens") and row.get("tokens") is not None:
                    growth.append(row["tokens"] / old["tokens"] - 1)
            else:
                transitions["incomparable"] += 1
        measurements = {}
        for field in (
            "duration_ms",
            "tokens",
            "requests",
            "patch_failures",
            "retries",
            "characters",
            "resumes",
            "denials",
            "reductions",
        ):
            values = [r[field] for r in rows if r.get(field) is not None]
            if values:
                measurements[field] = dict(
                    count=len(values), median=median(values), maximum=max(values)
                )
        summary[mode] = dict(
            measurements=measurements,
            counts=counts,
            planned=len(rows),
            pass_rate=counts["PASS"] / len(rows),
            valid_rate=counts["PASS"] / valid if valid else None,
            paired=transitions,
            paired_usage_count=len(growth),
            median_token_growth=median(growth) if growth else None,
        )
    return summary


def recommendation(manifest, summary):
    rows = manifest["runs"]
    if any(row["status"] not in ("PASS", "FAIL") for row in rows):
        return "存在未运行或无法判断的样本，保持默认关闭。"
    if manifest["pilot"]:
        return "初筛完成，复核成本与安全记录后再决定是否启动正式实验。"
    auto = summary["auto"]
    if auto["counts"]["PASS"] < summary["off"]["counts"]["PASS"] + 2:
        return "自动组通过数增量不足 2，保持默认关闭。"
    passes = {(r["issue"], r["mode"]) for r in rows if r["status"] == "PASS"}
    if any((i, "off") in passes and (i, "auto") not in passes for i in ISSUES):
        return "存在整题退化，保持默认关闭。"
    if auto["paired_usage_count"] != auto["planned"] or auto["median_token_growth"] > 0.15:
        return "用量不可比或配对 token 中位增幅超过 15%，保持默认关闭。"
    return "达到扩大试用的数值门槛。仍须人工复核权限、证据、恢复和关闭模式回归。"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("--init", choices=("pilot", "formal"))
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if args.init:
        pilot = args.init == "pilot"
        with args.manifest.open("x", encoding="utf8") as out:
            json.dump({"pilot": pilot, "runs": plan(pilot)}, out, indent=2)
        return
    manifest = read(args.manifest)
    summary = compare(manifest, args.manifest.parent)
    dest = args.output or args.manifest.with_suffix(".report")
    dest.mkdir(parents=True, exist_ok=False)
    rows = manifest["runs"]
    with (dest / "runs.csv").open("w", encoding="utf8", newline="") as out:
        writer = csv.DictWriter(out, fieldnames=list(dict.fromkeys(k for r in rows for k in r)))
        writer.writeheader()
        writer.writerows(rows)
    (dest / "summary.json").write_text(
        json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf8"
    )
    lines = [
        "# 技能配对实验",
        "",
        "|模式|计划|通过|失败|错误|未评测|未运行|",
        "|---|---|---|---|---|---|---|",
    ]
    for mode, data in summary.items():
        values = [data["counts"][s] for s in ("PASS", "FAIL", "ERROR", "NOT_EVALUATED", "UNRUN")]
        lines.append("|" + "|".join(map(str, [mode, data["planned"], *values])) + "|")
    lines.extend(["", recommendation(manifest, summary)])
    lines.extend(["", "逐题证据见 runs.csv，配对差异和用量见 summary.json。缺失数据不推断为成功。"])
    (dest / "report.md").write_text("\n".join(lines) + "\n", encoding="utf8")


if __name__ == "__main__":
    main()
