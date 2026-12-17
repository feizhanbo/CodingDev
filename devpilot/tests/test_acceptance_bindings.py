import ast

import pytest

from devpilot.application.bootstrap import load_issue
from devpilot.evals.acceptance import BINDINGS, acceptance
from devpilot.evals.benchmark import resource_root


@pytest.mark.parametrize("issue", BINDINGS)
def test_all_preset_requirements_bound_to_real_tests(issue):
    root = resource_root()
    task = load_issue(root / "issues" / f"{issue}.yaml")
    task.acceptance_criteria.reverse()
    names = {
        node.name
        for file in (root / "hidden_tests" / issue).glob("test*.py")
        for node in ast.walk(ast.parse(file.read_text(encoding="utf-8")))
        if isinstance(node, ast.FunctionDef)
    }
    outcomes = {}
    for group in BINDINGS[issue].values():
        for name in group:
            assert name.split("[")[0] in names
            outcomes["suite::" + name] = "PASS"
    evidence = {"status": "PASS", "node_outcomes": outcomes, "report_file": "report.xml"}
    checks = [{"name": "required_new_tests", "passed": True}]
    rows = acceptance(task, checks, evidence, builtin=True)
    assert len(rows) == len(task.acceptance_criteria)
    assert len({row["id"] for row in rows}) == len(rows)
    assert all(row["status"] == "verified" for row in rows)
    assert all(
        row["status"] == "uncovered" for row in acceptance(task, [], evidence, builtin=False)
    )


def test_missing_skipped_failed_and_unrelated_cases():
    task = load_issue(resource_root() / "issues/DEV-007.yaml")
    hidden = {
        "status": "FAIL",
        "report_file": "report.xml",
        "node_outcomes": {
            "suite::test_reject_non_pending_payment[paid]": "PASS",
            "suite::test_reject_non_pending_payment[shipped]": "FAIL",
            "suite::test_reject_non_pending_payment[cancelled]": "SKIP",
        },
    }
    rows = acceptance(task, [{"name": "required_new_tests", "passed": False}], hidden, builtin=True)
    assert [r["status"] for r in rows] == ["verified", "failed", "uncovered", "uncovered", "failed"]
    hidden["status"] = "ERROR"
    assert all(r["status"] == "uncovered" for r in acceptance(task, [], hidden, builtin=True))


@pytest.mark.parametrize("value", ["paid", "[]", "[null]", "[' ']", "{a: b}"])
def test_reject_malformed_criteria(tmp_path, value):
    issue = tmp_path / "issue.yaml"
    issue.write_text(f"id: X\ntitle: T\ndescription: D\nacceptance_criteria: {value}")
    with pytest.raises(ValueError, match="acceptance_criteria"):
        load_issue(issue)
