"""Rebuild the criterion matrix from a local benchmark-check summary, offline."""

import argparse
import json
from pathlib import Path

from devpilot.application.bootstrap import load_issue
from devpilot.evals.acceptance import HIDDEN_CASES, benchmark_coverage
from devpilot.evals.benchmark import load_manifest, resource_root

METHODS = {
    "hidden": "独立功能测试",
    "performance": "独立性能测试",
    "manual": "人工检查测试内容",
    "required_new_tests": "新增测试检查",
}
LABELS = {"uncovered": "未验证", "verified": "通过", "failed": "失败"}


def matrix(summary):
    if summary["dataset_version"] != load_manifest()["dataset_version"]:
        raise ValueError("Dataset version mismatch")
    yield "# 基准验收矩阵"
    yield ""
    yield "每行对应一个固定条件。缺陷版与参考修复版均为数据集校验样本，不计入模型能力评测。"
    yield "新增测试要求由实际研发运行或人工审查判定。未执行的检查保留为未验证。"
    yield ""
    yield "| 编号 | 验收条件 | 验证方式 | 缺陷版 | 参考修复版 |"
    yield "| --- | --- | --- | --- | --- |"
    for key in HIDDEN_CASES:
        task = load_issue(str(resource_root() / "issues" / f"{key}.yaml"))
        entry = summary["issues"].get(key, {})
        groups = {}
        for name in ("negative", "positive", "performance"):
            report = entry.get(name, {})
            digest = entry.get("positive" if name == "performance" else name, {}).get(
                "candidate_sha256"
            )
            groups[name] = benchmark_coverage(task, digest, report, [])
        for i, row in enumerate(groups["negative"]):
            method = row["method"]
            ref = groups["performance" if method == "performance" else "positive"][i]
            condition = row["criterion"].replace("|", r"\|")
            yield (
                f"| {key}-{i + 1} | {condition} | {METHODS[method]} | "
                f"{LABELS[row['status']]} | {LABELS[ref['status']]} |"
            )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("summary", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    data = json.loads(args.summary.read_text(encoding="utf-8"))
    args.output.write_text("\n".join(matrix(data)) + "\n", encoding="utf-8")
