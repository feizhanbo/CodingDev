"""End-to-end evaluator outcomes using a deterministic repair, never a paid model."""

from __future__ import annotations

import runpy
from pathlib import Path

import pytest

from devpilot.cli import initialize_components
from devpilot.evals.runner import EvalRunner
from devpilot.settings import Settings


@pytest.mark.parametrize(
    "test_code,status,success",
    [
        ("from calculator import add\ndef test_hidden(): assert add(53, -2) == 51\n", "PASS", True),
        (
            "from calculator import add\ndef test_hidden(): assert add(53, -2) == 99\n",
            "FAIL",
            False,
        ),
        (None, "NOT_EVALUATED", None),
        ("def test_placeholder(): assert True\n", "NOT_EVALUATED", None),
        ("def test_hidden(missing_fixture): assert missing_fixture == 1\n", "ERROR", None),
    ],
)
async def test_capability_verdict_requires_trusted_evidence(
    tmp_path, monkeypatch, test_code, status, success
):
    issues = tmp_path / "issues"
    issues.mkdir()
    (issues / "DEV-001.yaml").write_text(
        "id: DEV-001\ntitle: Add\ndescription: Fix addition\n"
        "acceptance_criteria: [Must add tests]\n",
        encoding="utf-8",
    )
    hidden = tmp_path / "hidden"
    if test_code is not None:
        (hidden / "DEV-001").mkdir(parents=True)
        (hidden / "DEV-001/test_hidden.py").write_text(test_code, encoding="utf-8")
    settings = Settings(
        _env_file=None,
        skill_mode="manual",
        skill_name="bug-fix",
        workspace_root=str(tmp_path / "ws"),
        runs_root=str(tmp_path / "runs"),
    )
    evaluator = EvalRunner(
        str(tmp_path), issues_dir=str(issues), hidden_tests_dir=str(hidden), settings=settings
    )
    # Inject a scripted model at the composition boundary, while exercising all
    # production capability evidence collection and verdict logic.
    monkeypatch.setattr(
        evaluator,
        "_init_components",
        lambda **kwargs: initialize_components(fake=True, settings=settings),
    )
    original = evaluator._run_hidden_tests

    def evaluate_snapshot(issue_id, run_id, sandbox, candidate):
        workspace = Path(sandbox.get_repo_path(run_id))
        assert candidate != workspace
        (workspace / "calculator.py").write_text("def add(a,b): return -100")
        return original(issue_id, run_id, sandbox, candidate)

    monkeypatch.setattr(evaluator, "_run_hidden_tests", evaluate_snapshot)
    result = await evaluator.run_eval("DEV-001", fake=False)
    assert result.skill["binding"]["selection"]["name"] == "bug-fix"
    digest = result.verification["candidate_sha256"]
    for suite in ("visible", "hidden", "added"):
        assert result.verification[suite]["candidate_sha256"] == digest
    assert result.evaluation_status == status, result
    assert result.task_success is success
    assert result.evaluation_mode == "capability"
    assert result.visible_test_pass_rate == 1.0
    assert not (Path(settings.workspace_root) / result.run_id / "repo/hidden_tests").exists()
    saved = Path(settings.runs_root) / result.run_id / "eval_result.json"
    assert saved.is_file()

    # Exercise the report reader against real artifact layouts, including non-PASS verdicts.
    reader = runpy.run_path(str(Path(__file__).resolve().parents[2] / "scripts/compare_skills.py"))
    slots = reader["plan"](True)
    slots[1]["path"] = str(saved.relative_to(tmp_path))
    summary = reader["compare"]({"pilot": True, "runs": slots}, tmp_path)
    assert summary["manual"]["counts"][status] == 1


async def test_bad_issue_preserves_error_artifact(tmp_path):
    settings = Settings(_env_file=None, runs_root=str(tmp_path / "runs"))
    evaluator = EvalRunner(str(tmp_path), issues_dir=str(tmp_path), settings=settings)
    result = await evaluator.run_eval("MISSING")
    assert result.evaluation_status == "ERROR"
    assert result.task_success is None
    assert (Path(settings.runs_root) / result.run_id / "eval_result.json").is_file()


async def test_evaluation_disk_failure_returns_redacted_fallback(tmp_path, monkeypatch):
    from devpilot.workspace.sandbox import SandboxWorkspace

    settings = Settings(
        _env_file=None, runs_root=str(tmp_path / "runs"), api_key="synthetic-p2-secret"
    )
    evaluator = EvalRunner(str(tmp_path), issues_dir=str(tmp_path), settings=settings)

    def unavailable(*args):
        raise OSError("synthetic-p2-secret")

    monkeypatch.setattr(SandboxWorkspace, "save_artifact", unavailable)
    monkeypatch.setattr("devpilot.evals.runner.tempfile.gettempdir", lambda: str(tmp_path))
    result = await evaluator.run_eval("MISSING")
    assert result.evaluation_status == "ERROR"
    assert result.artifact_errors == ["eval_result.json: OSError"]
    assert Path(result.recovery_file).is_file()
    assert settings.api_key not in Path(result.recovery_file).read_text(encoding="utf-8")
