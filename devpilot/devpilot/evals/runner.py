"""Evaluation runner for DevPilot issues."""

from __future__ import annotations

import re
import subprocess
import tempfile
import time
import uuid
from collections.abc import Callable
from importlib.resources import files
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

from devpilot.application.factory import create_runtime
from devpilot.application.runtime import artifact_store
from devpilot.domain.result import AgentRunResult
from devpilot.domain.state import DevPilotState
from devpilot.domain.task import DevelopmentTask
from devpilot.evals.acceptance import benchmark_coverage, complete_cases
from devpilot.evals.metrics import collect_metrics
from devpilot.execution import current_policy, execution_scope
from devpilot.processes import capture_process, run_sync
from devpilot.runtime.base import RuntimeConfig
from devpilot.runtime.contracts import FrozenPolicy, RunRequest, RuntimePort, WorkspaceStart
from devpilot.security import redact
from devpilot.settings import Settings
from devpilot.storage import atomic_write, tree_bytes
from devpilot.workspace.sandbox import SandboxWorkspace

_PASSED_RE = re.compile(r"(\d+) passed")
_FAILED_RE = re.compile(r"(\d+) failed")


class EvalResult(BaseModel):
    """Result of evaluating a single issue."""

    schema_version: int = 2
    skill: dict | None = None
    acceptance_coverage: list[dict] = Field(default_factory=list)
    evaluation_mode: Literal["smoke", "capability"] = "capability"
    evaluation_status: Literal["PASS", "FAIL", "NOT_EVALUATED", "ERROR"] = "NOT_EVALUATED"
    evaluation_reason: str | None = None
    verification: dict = Field(default_factory=dict)
    issue_id: str
    run_id: str
    task_success: bool | None
    visible_test_pass_rate: float | None
    hidden_test_pass_rate: float | None = None
    regression_rate: float | None = None
    avg_steps: int = 0
    avg_test_retries: int = 0
    tool_failure_rate: float = 0.0
    change_scope: dict = {}
    token_cost: int | None = None
    runtime_duration_ms: int = 0
    agent_status: str
    error: str | None = None
    token_usage: int | None = None
    known_tokens: int = 0
    llm_requests: int = 0
    artifact_errors: list[str] = Field(default_factory=list)
    recovery_file: str | None = None
    budget: dict = Field(default_factory=dict)


class EvalRunner:
    """Runs evaluations on DevPilot issues with hidden tests and metrics."""

    def __init__(
        self,
        base_repo_path: str | None = None,
        issues_dir: str | None = None,
        hidden_tests_dir: str | None = None,
        config: RuntimeConfig | None = None,
        settings: Settings | None = None,
        runner_factory: Callable[..., RuntimePort] | None = None,
    ) -> None:
        from devpilot.evals.benchmark import packaged_baseline

        self.base_repo = (
            Path(base_repo_path).resolve()
            if base_repo_path
            else (
                Path((settings or Settings()).base_repo).resolve()
                if issues_dir
                else packaged_baseline()
            )
        )
        self.issues_dir = (
            Path(issues_dir) if issues_dir else Path(str(files("devpilot.evals") / "issues"))
        )
        self.hidden_tests_dir = (
            Path(hidden_tests_dir)
            if hidden_tests_dir
            else Path(str(files("devpilot.evals") / "hidden_tests"))
        )
        self.settings = settings or Settings()
        self.config = config or self.settings.runtime_config()
        self.runner_factory = runner_factory

    async def run_eval(
        self,
        issue_id: str,
        fake: bool = False,
        on_event: Callable[[str, dict], None] | None = None,
    ) -> EvalResult:
        """Run evaluation for a single issue."""
        from devpilot.evals.benchmark import resource_root

        mode = "smoke" if fake else "capability"
        fallback_id = f"eval_error_{uuid.uuid4().hex[:12]}"
        try:
            from devpilot.application.bootstrap import load_issue

            task = load_issue(str(self.issues_dir / f"{issue_id}.yaml"))
            runner = self._init_components(fake=fake, on_event=on_event)
            builtin = self.issues_dir.resolve() == (resource_root() / "issues").resolve()
            start = (
                None
                if fake
                else WorkspaceStart(
                    str(self.base_repo),
                    "benchmark" if builtin else "copy",
                    issue_id if builtin else None,
                )
            )
            outcome = await runner.execute(
                RunRequest(task, "evaluation", start, FrozenPolicy.from_config(self.config))
            )
            run_result = outcome.result
            sandbox = artifact_store(outcome, self.settings, self.config)
            evidence = outcome.evidence
            visible = dict(evidence.get("visible", {}))
            verified = run_result.verification or {}
            digest = verified.get("candidate_sha256") if run_result.status == "completed" else None
            if digest:
                visible["candidate_sha256"] = digest
            evaluation_budget = dict(outcome.budget)
            hidden_started = time.monotonic()
            if fake:
                hidden = {
                    "status": "NOT_EVALUATED",
                    "details": "Smoke does not run hidden acceptance tests",
                }
            else:
                global_remaining = min(
                    outcome.budget.get("remaining_seconds", 0),
                    outcome.budget.get("deadline_at", 0) - time.time(),
                )
                evaluation_remaining = outcome.budget.get("evaluation_remaining_seconds", 0)
                available = min(global_remaining, evaluation_remaining)
                if available <= 0:
                    hidden = {"status": "ERROR", "details": "Task/evaluation budget exhausted"}
                else:
                    with (
                        execution_scope(
                            deadline=time.monotonic() + available,
                            timeout_reason="evaluation_timeout_seconds",
                        ),
                        sandbox.admit_artifacts(
                            run_result.run_id, self.config.max_test_output_bytes
                        ),
                    ):
                        hidden = await run_sync(
                            self._run_hidden_tests, issue_id, run_result.run_id, sandbox,
                            evidence.get("candidate"), digest,
                        )
            hidden_seconds = 0 if fake else time.monotonic() - hidden_started
            evaluation_budget["evaluation_seconds"] = (
                evaluation_budget.get("evaluation_seconds", 0) + hidden_seconds
            )
            evaluation_budget["evaluation_remaining_seconds"] = max(
                0, evaluation_budget.get("evaluation_remaining_seconds", 0) - hidden_seconds
            )
            evaluation_budget["remaining_seconds"] = max(
                0, evaluation_budget.get("deadline_at", time.time()) - time.time()
            )
            if fake:
                status = "PASS" if run_result.status == "completed" else "FAIL"
                reason = "Runtime smoke only; excluded from capability success rate"
            elif hidden.get("status") in {"NOT_EVALUATED", "ERROR"}:
                status, reason = hidden["status"], hidden.get("details")
            elif run_result.status != "completed":
                status, reason = "FAIL", run_result.error
            elif visible.get("status") != "PASS":
                status, reason = "ERROR", "Missing trusted visible-test evidence"
            else:
                status = "PASS" if hidden.get("passed") else "FAIL"
                reason = hidden.get("details")
            final_diff = outcome.final_diff
            state = (
                DevPilotState.model_validate(outcome.state)
                if outcome.state
                else DevPilotState(run_id=run_result.run_id, task=task, phase=run_result.phase)
            )
            metrics = self._collect_metrics(run_result, state)
            total = visible.get("passed", 0) + visible.get("failed", 0)
            coverage = run_result.acceptance_coverage
            if (
                builtin and not fake and task.id == issue_id
                and self.hidden_tests_dir.resolve() == (resource_root() / "hidden_tests").resolve()
            ):
                coverage = benchmark_coverage(task, digest, hidden, coverage)
                if status == "PASS" and not complete_cases(coverage):
                    status, reason = "ERROR", "Missing independent benchmark evidence"
            evaluation = EvalResult(
                skill=run_result.skill,
                issue_id=issue_id,
                run_id=run_result.run_id,
                evaluation_mode=mode,
                evaluation_status=status,
                evaluation_reason=reason,
                task_success=(
                    status == "PASS" if not fake and status in {"PASS", "FAIL"} else None
                ),
                visible_test_pass_rate=visible.get("passed", 0) / total if total else None,
                hidden_test_pass_rate=hidden.get("pass_rate"),
                avg_steps=run_result.total_steps,
                avg_test_retries=metrics.get("test_retries", 0),
                tool_failure_rate=round(metrics["tool_failures"] / metrics["tool_calls"], 4)
                if metrics["tool_calls"]
                else 0.0,
                change_scope=self._calculate_change_scope(run_result, final_diff),
                runtime_duration_ms=run_result.duration_ms or 0,
                agent_status=run_result.status,
                error=run_result.error,
                token_usage=outcome.statistics.get("tokens"),
                known_tokens=outcome.statistics.get("known_tokens", 0),
                llm_requests=run_result.budget.get("llm_requests", 0),
                acceptance_coverage=coverage,
                verification={
                    "visible": visible, "hidden": hidden, "added": evidence.get("added"),
                    "candidate_sha256": digest, "diff_sha256": verified.get("diff_sha256"),
                },
                artifact_errors=run_result.artifact_errors,
                recovery_file=run_result.recovery_file,
                budget=evaluation_budget,
            )
            self._persist_evaluation(evaluation, sandbox)
            return evaluation
        except Exception as exc:
            evaluation = EvalResult(
                issue_id=issue_id,
                run_id=run_result.run_id if "run_result" in locals() else fallback_id,
                evaluation_mode=mode,
                skill=run_result.skill if "run_result" in locals() else None,
                evaluation_status="ERROR",
                evaluation_reason=redact(str(exc), (self.settings.api_key,)),
                error=redact(str(exc), (self.settings.api_key,)),
                task_success=None,
                visible_test_pass_rate=None,
                agent_status="failed",
            )
            sandbox = (
                sandbox
                if "sandbox" in locals()
                else SandboxWorkspace(str(self.base_repo), runs_root=self.settings.runs_root)
            )
            self._persist_evaluation(evaluation, sandbox)
            return evaluation

    def _persist_evaluation(self, evaluation: EvalResult, sandbox: SandboxWorkspace) -> None:
        """Keep an explicit error and redacted diagnostic fallback after disk failure."""
        try:
            sandbox.save_artifact(
                evaluation.run_id, "eval_result.json", evaluation.model_dump_json(indent=2)
            )
        except OSError as exc:
            evaluation.artifact_errors.append(f"eval_result.json: {type(exc).__name__}")
            path = (
                Path(tempfile.gettempdir()) / "devpilot-recovery" / f"eval-{evaluation.run_id}.json"
            )
            evaluation.recovery_file = str(path)
            try:
                atomic_write(
                    path, redact(evaluation.model_dump_json(indent=2), (self.settings.api_key,))
                )
            except OSError:
                evaluation.artifact_errors.append("recovery_file: OSError")
                evaluation.recovery_file = None

    async def run_all(
        self,
        fake: bool = False,
        on_event: Callable[[str, dict], None] | None = None,
    ) -> list[EvalResult]:
        """Run evaluation for all issues."""
        results: list[EvalResult] = []
        issue_files = sorted(self.issues_dir.glob("DEV-*.yaml"))
        for issue_file in issue_files:
            issue_id = issue_file.stem
            result = await self.run_eval(issue_id, fake=fake, on_event=on_event)
            results.append(result)
        return results

    def _init_components(self, fake=False, on_event=None) -> RuntimePort:
        options = dict(
            config=self.config,
            fake=fake,
            base_repo=None if fake else str(self.base_repo),
            on_event=on_event,
            settings=self.settings,
        )
        if self.runner_factory is not None:
            return self.runner_factory(**options)
        return create_runtime(**options)

    def _check_visible_tests(self, run_result: AgentRunResult) -> float:
        """Check visible test pass rate from run result.

        Looks at test.run observations and verifier outcomes.
        Returns 1.0 if all visible tests passed, 0.0 if failed.
        """
        # If run completed, verifier passed -> visible tests passed
        if run_result.status == "completed":
            return 1.0

        # If run failed, check test.run observations for pass rate
        test_obs = [
            o for o in run_result.observations if o.source == "tool" and o.name == "test.run"
        ]
        if not test_obs:
            return 0.0

        # Use the last test run for pass rate
        last_test = test_obs[-1]
        if last_test.data:
            passed = last_test.data.get("passed")
            failed = last_test.data.get("failed")
            if passed is not None and failed is not None:
                total = passed + failed
                if total > 0:
                    return passed / total
        return 0.0 if not last_test.success else 1.0

    def _run_hidden_tests(
        self,
        issue_id: str,
        run_id: str,
        sandbox: SandboxWorkspace,
        candidate: str | None = None,
        digest: str | None = None,
    ) -> dict:
        """Hidden test contents remain outside the Agent workspace and its observations."""
        from devpilot.evals.benchmark import (
            has_behavior_assertions,
            resource_root,
            run_independent_suite,
        )

        if not has_behavior_assertions(self.hidden_tests_dir / issue_id):
            return {
                "status": "NOT_EVALUATED",
                "passed": False,
                "pass_rate": None,
                "details": "Missing or placeholder hidden tests",
            }
        if (
            current_policy.get().deadline is not None
            and time.monotonic() >= current_policy.get().deadline
        ):
            return {
                "status": "ERROR",
                "passed": False,
                "pass_rate": None,
                "details": "Run deadline exceeded before hidden tests",
            }
        sandbox.check_artifacts(
            run_id, tree_bytes(self.hidden_tests_dir / issue_id) + self.config.max_test_output_bytes
        )
        from devpilot.verification.evidence import candidate_digest

        source = Path(candidate) if digest and candidate else Path(sandbox.get_repo_path(run_id))
        if digest and candidate_digest(source) != digest:
            raise ValueError("Candidate changed before hidden tests")
        suite = run_independent_suite(
            source,
            self.hidden_tests_dir / issue_id,
            Path(sandbox.get_runs_dir(run_id)) / "hidden",
            self.settings.test_python,
            timeout=self.config.test_timeout_seconds,
            deadline=current_policy.get().deadline,
            cancel=current_policy.get().cancel,
            output_limit=self.config.max_test_output_bytes,
            secrets=(self.settings.api_key,),
            trusted_fixtures=self.hidden_tests_dir.resolve()
            == (resource_root() / "hidden_tests").resolve(),
        )
        if digest and candidate_digest(source) != digest:
            raise ValueError("Candidate changed during hidden tests")
        total = suite.passed + suite.failed
        return {
            **suite.model_dump(),
            "candidate_sha256": digest,
            "passed_count": suite.passed,
            "passed": suite.status == "PASS" and not suite.skipped,
            "pass_rate": suite.passed / total if total else None,
            "details": suite.reason or f"{suite.passed} passed, {suite.failed} failed",
        }

    def _load_state(self, run_id: str, sandbox: SandboxWorkspace) -> DevPilotState:
        """Load saved state from runs directory."""
        runs_dir = Path(sandbox.get_runs_dir(run_id))
        state_file = runs_dir / "state.json"
        if state_file.is_file():
            content = state_file.read_text(encoding="utf-8")
            return DevPilotState.model_validate_json(content)
        # Return a minimal state if file not found
        return DevPilotState(
            run_id=run_id,
            task=DevelopmentTask(
                id="unknown",
                title="unknown",
                description="",
                acceptance_criteria=[],
            ),
            phase="failed",
        )

    def _collect_metrics(self, run_result: AgentRunResult, state: DevPilotState) -> dict:
        """Collect metrics from run result and state."""
        return collect_metrics(run_result, state)

    def _save_final_diff(self, run_id: str, sandbox: SandboxWorkspace) -> str:
        """Get git diff from workspace and save as final.diff artifact."""
        saved = Path(sandbox.get_runs_dir(run_id)) / "final.diff"
        if saved.is_file():
            return saved.read_text(encoding="utf-8")
        workspace_repo = Path(sandbox.get_repo_path(run_id))
        try:
            result = capture_process(
                ["git", "diff", "HEAD", "--no-color"],
                cwd=str(workspace_repo),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
            diff = result.stdout
        except (OSError, subprocess.SubprocessError):
            diff = ""
        sandbox.save_artifact(run_id, "final.diff", diff)
        return diff

    def _calculate_change_scope(self, run_result: AgentRunResult, diff: str) -> dict:
        """Calculate the scope of changes (files and lines)."""
        files = len(run_result.modified_files)
        lines = 0
        if diff:
            for line in diff.splitlines():
                if (line.startswith("+") and not line.startswith("+++")) or (
                    line.startswith("-") and not line.startswith("---")
                ):
                    lines += 1
        return {"files": files, "lines": lines}

    def generate_summary(self, results: list[EvalResult]) -> str:
        """Generate a summary table of all eval results."""
        if not results:
            return "No evaluation results to display."

        lines: list[str] = []
        header = (
            f"{'Issue':<10} {'Mode':<12} {'Outcome':<8} "
            f"{'Visible%':<10} {'Hidden%':<10} {'Steps':<6} "
            f"{'Retries':<8} {'Duration':<10}"
        )
        lines.append(header)
        lines.append("-" * len(header))

        for r in results:
            visible_pct = (
                f"{r.visible_test_pass_rate * 100:.0f}%"
                if r.visible_test_pass_rate is not None
                else "N/A"
            )
            hidden_pct = (
                f"{r.hidden_test_pass_rate * 100:.0f}%"
                if r.hidden_test_pass_rate is not None
                else "N/A"
            )
            duration = f"{r.runtime_duration_ms}ms"
            success = r.evaluation_status
            lines.append(
                f"{r.issue_id:<10} {r.evaluation_mode:<12} {success:<8} "
                f"{visible_pct:<10} {hidden_pct:<10} "
                f"{r.avg_steps:<6} {r.avg_test_retries:<8} "
                f"{duration:<10}"
            )

        total = len(results)
        capability = [r for r in results if r.evaluation_mode == "capability"]
        counts = {
            status: sum(r.evaluation_status == status for r in capability)
            for status in ("PASS", "FAIL", "NOT_EVALUATED", "ERROR")
        }
        valid = counts["PASS"] + counts["FAIL"]
        lines.append("-" * len(header))
        lines.append(
            f"Total: {total}, Capability success: {counts['PASS']}; "
            f"FAIL: {counts['FAIL']}; NOT_EVALUATED: {counts['NOT_EVALUATED']}; "
            f"ERROR: {counts['ERROR']}"
        )
        lines.append(
            f"Capability coverage: {valid}/{len(capability)}; "
            f"Smoke runs: {total - len(capability)} (excluded from capability success)"
        )
        return "\n".join(lines)

    def generate_comparison_table(self, results: list[EvalResult]) -> str:
        """Generate a markdown comparison table."""
        if not results:
            return "No results to compare."

        lines: list[str] = []
        lines.append("| Issue | Mode | Outcome | Visible% | Hidden% | Steps | Retries | Duration |")
        lines.append(
            "|-------|--------|---------|----------|---------|-------|---------|----------|"
        )
        for r in results:
            visible_pct = (
                f"{r.visible_test_pass_rate * 100:.0f}%"
                if r.visible_test_pass_rate is not None
                else "N/A"
            )
            hidden_pct = (
                f"{r.hidden_test_pass_rate * 100:.0f}%"
                if r.hidden_test_pass_rate is not None
                else "N/A"
            )
            duration = f"{r.runtime_duration_ms}ms"
            success = r.evaluation_status
            lines.append(
                f"| {r.issue_id} | {r.evaluation_mode} | {success} | "
                f"{visible_pct} | {hidden_pct} | "
                f"{r.avg_steps} | {r.avg_test_retries} | {duration} |"
            )
        return "\n".join(lines)


def _first_int(pattern: re.Pattern[str], text: str) -> int | None:
    """Return the first integer matched by *pattern* in *text*."""
    m = pattern.search(text)
    return int(m.group(1)) if m else None
