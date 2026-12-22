"""Only independent, complete observations for an exact requirement may verify it."""

from collections import Counter

import pytest

from devpilot.application.bootstrap import load_issue
from devpilot.evals.acceptance import HIDDEN_CASES, benchmark_coverage
from devpilot.evals.benchmark import load_manifest, resource_root


def issue(key):
    return load_issue(str(resource_root() / "issues" / f"{key}.yaml"))


def test_inventory_and_no_inferred_success():
    methods = Counter()
    assert set(HIDDEN_CASES) == set(load_manifest()["issues"])
    for key, cases in HIDDEN_CASES.items():
        task = issue(key)
        assert list(cases) == task.acceptance_criteria
        rows = benchmark_coverage(task, "abc", {}, [])
        assert all(row["status"] == "uncovered" for row in rows)
        methods.update(row["method"] for row in rows)
    assert methods == {"hidden": 29, "performance": 1, "required_new_tests": 2, "manual": 3}


@pytest.mark.parametrize("key", ["DEV-001", "DEV-002", "DEV-005", "DEV-006", "DEV-007", "DEV-008"])
def test_exact_binding_and_counterexamples(key):
    task = issue(key)
    checks = benchmark_coverage(task, None, {}, [])[0]["checks"]
    outcomes = dict.fromkeys(checks, "PASS")
    report = dict(
        status="PASS", report_file="report.xml", candidate_sha256="abc", node_outcomes=outcomes
    )

    def verdict(**changes):
        return benchmark_coverage(task, "abc", {**report, **changes}, [])[0]["status"]

    assert verdict() == "verified"
    assert verdict(candidate_sha256="old") == "uncovered"
    assert verdict(report_file=None) == "uncovered"
    assert verdict(status="ERROR") == "uncovered"
    assert verdict(node_outcomes={checks[0]: "PASS"}) == "uncovered"
    outcomes[checks[-1]] = "SKIP"
    assert verdict() == "uncovered"
    outcomes[checks[-1]] = "FAIL"
    assert verdict(status="FAIL") == "failed"
    task.acceptance_criteria[0] += " changed"
    assert verdict(status="FAIL") == "uncovered"


def test_latency_is_separate_and_missing_functional_results_block_success():
    from devpilot.evals.acceptance import complete_cases

    task = issue("DEV-005")
    nodes = {
        node: "PASS"
        for row in benchmark_coverage(task, None, {}, [])
        if row["method"] == "hidden"
        for node in row["checks"]
    }
    report = dict(
        status="PASS", report_file="report.xml", candidate_sha256="abc", node_outcomes=nodes
    )
    rows = benchmark_coverage(task, "abc", report, [])
    assert complete_cases(rows)
    assert not complete_cases(rows, "performance")
    assert not complete_cases([])
    nodes.popitem()
    assert not complete_cases(benchmark_coverage(task, "abc", report, []))
