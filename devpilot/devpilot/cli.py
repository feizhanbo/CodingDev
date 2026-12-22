"""DevPilot command-line interface."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from enum import StrEnum
from pathlib import Path
from typing import Annotated

import typer
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

from devpilot.application.factory import create_runtime
from devpilot.domain.result import AgentRunResult
from devpilot.domain.task import DevelopmentTask
from devpilot.evals.batch_cli import app as batch_app
from devpilot.runtime.contracts import RunRequest
from devpilot.settings import Settings

app = typer.Typer(name="devpilot", help="DevPilot - AI Development Task Agent")
console = Console()


class LLMBackend(StrEnum):
    openai = "openai"
    langchain = "langchain"


@app.callback()
def _callback() -> None:
    """DevPilot - AI Development Task Agent."""


# Public compatibility exports; assembly lives in the application layer.
from devpilot.application.bootstrap import (  # noqa: E402, F401
    create_fake_client,
    initialize_components,
    load_issue,
    register_all_tools,
    smoke_repository,
)

skills_app = typer.Typer(help="Inspect bundled skills")
app.add_typer(skills_app, name="skills")
app.add_typer(batch_app, name="batch")


def _catalog():
    from devpilot.skills.loader import SkillLoader
    from devpilot.skills.registry import SkillRegistry
    from devpilot.tools.registry import ToolRegistry

    tools = ToolRegistry()
    register_all_tools(tools)
    loader = SkillLoader()
    try:
        return loader, SkillRegistry(loader.discover(), tools.names)
    except (ValueError, OSError) as exc:
        raise typer.BadParameter(str(exc)) from exc


@skills_app.command("list")
def list_skills():
    _, registry = _catalog()
    for meta in registry.entries.values():
        typer.echo(f"{meta.name} {meta.version}  {meta.description}")


@skills_app.command("show")
def show_skill(name: str, body: bool = typer.Option(False, "--body")):
    loader, registry = _catalog()
    try:
        meta = registry.get(name)
        typer.echo(meta.model_dump_json(indent=2))
        if body:
            for key, value in loader.load(meta).sections:
                typer.echo(f"## {key}\n{value}")
    except (OSError, ValueError) as exc:
        raise typer.BadParameter(str(exc)) from exc


@skills_app.command("validate")
def validate_skills():
    loader, registry = _catalog()
    for meta in registry.entries.values():
        try:
            typer.echo(f"{meta.name} {loader.load(meta).digest}")
        except (ValueError, OSError) as exc:
            raise typer.BadParameter(f"{meta.name}: {exc}") from exc


def _format_tool_result(tool: str, success: bool, data: dict | None) -> str:
    """Format a tool result into a concise one-line summary."""
    if data is None:
        return "OK" if success else "failed"
    if tool == "test.run":
        passed = data.get("passed")
        failed = data.get("failed")
        if passed is not None or failed is not None:
            return f"pytest: {failed or 0} failed, {passed or 0} passed"
        return "pytest: done" if success else "pytest: failed"
    if tool == "code.apply_patch":
        files = data.get("modified_files") or []
        if files:
            return f"patch applied: {', '.join(files)}"
        return "patch applied" if success else "patch failed"
    if tool == "code.create_file":
        path = data.get("path", "?")
        return f"file created: {path}" if success else f"create failed: {path}"
    if tool.startswith("repo.") or tool.startswith("git."):
        return "OK" if success else "failed"
    return "OK" if success else "failed"


def _make_rich_callback(task_id: str, verbose: bool = False) -> Callable[[str, dict], None]:
    """Create a progress-event callback that prints Rich-formatted lines."""
    # Rich interprets [..] as markup tags; escape the literal brackets.
    prefix = f"\\[{task_id}]"

    def callback(event_type: str, data: dict) -> None:
        if event_type == "run_started":
            phase = data.get("phase", "")
            count = data.get("acceptance_criteria_count", 0)
            console.print(
                f"[bold cyan]{prefix}[/] {phase:<12} -> parsed {count} acceptance criteria"
            )
        elif event_type == "phase_changed" and verbose:
            new_phase = data.get("to", "")
            old_phase = data.get("from", "")
            console.print(f"[bold]{prefix}[/] {new_phase:<12} -> phase: {old_phase} -> {new_phase}")
        elif event_type == "tool_called" and verbose:
            phase = data.get("phase", "")
            tool = data.get("tool", "")
            args = data.get("arguments", {})
            arg_str = ", ".join(repr(v) for v in args.values())
            console.print(f"{prefix} {phase:<12} -> {tool}({arg_str})")
        elif event_type == "tool_result":
            phase = data.get("phase", "")
            tool = data.get("tool", "")
            success = data.get("success", False)
            data_dict = data.get("data")
            summary = _format_tool_result(tool, success, data_dict)
            color = "green" if success else "red"
            console.print(f"{prefix} {phase:<12} -> [{color}]{summary}[/]")
        elif event_type == "verifier_started":
            phase = data.get("phase", "")
            console.print(f"[bold magenta]{prefix}[/] {phase:<12} -> verifier running")
        elif event_type == "verifier_result":
            phase = data.get("phase", "")
            success = data.get("success", False)
            reason = data.get("failure_reason", "")
            if success:
                console.print(f"[bold green]{prefix}[/] {phase:<12} -> verifier passed")
            else:
                console.print(f"[bold red]{prefix}[/] {phase:<12} -> verifier rejected: {reason}")
        elif event_type == "run_completed":
            console.print(f"[bold green]{prefix}[/] {'completed':<12} -> success")
        elif event_type == "run_failed":
            error = data.get("error", "unknown")
            console.print(f"[bold red]{prefix}[/] {'failed':<12} -> {error}")

    return callback


def _display_summary(result: AgentRunResult, task: DevelopmentTask) -> None:
    """Display a Rich table with the final run summary."""
    table = Table(title=f"DevPilot Run Summary: {result.run_id}")
    table.add_column("Field", style="bold cyan", no_wrap=True)
    table.add_column("Value")

    table.add_row("Task ID", result.task_id)
    table.add_row("Title", task.title)
    status_style = "green" if result.status == "completed" else "red"
    table.add_row("Status", f"[{status_style}]{result.status}[/]")
    table.add_row("Total Steps", str(result.total_steps))
    coverage = result.acceptance_coverage
    if coverage:
        verified = sum(c["status"] == "verified" for c in coverage)
        uncovered = sum(c["status"] == "uncovered" for c in coverage)
        table.add_row(
            "Acceptance coverage", f"{verified}/{len(coverage)} verified; {uncovered} uncovered"
        )
    table.add_row(
        "Modified Files",
        ", ".join(result.modified_files) if result.modified_files else "(none)",
    )
    table.add_row(
        "Duration",
        f"{result.duration_ms} ms" if result.duration_ms else "N/A",
    )
    table.add_row("Risk Level", result.risk or "N/A")
    if result.artifact_errors:
        table.add_row("Artifact errors", ", ".join(result.artifact_errors))
        table.add_row("Recovery file", result.recovery_file or "unavailable")
    table.add_row("Summary", result.summary or result.error or "N/A")

    console.print(table)


def _task_settings(env_file, test_python, fake, skill_mode, skill, llm_backend):
    overrides = {"test_python": test_python} if test_python else {}
    if llm_backend is not None:
        overrides["llm_backend"] = llm_backend.value
    if skill_mode is not None or skill is not None:
        overrides.update(
            skill_name=skill, skill_mode=skill_mode if skill_mode is not None else "manual"
        )
    elif fake:
        overrides.update(skill_name=None, skill_mode="off")
    from devpilot.skills.models import SkillOptions

    settings = Settings(_env_file=env_file, **overrides)
    try:
        SkillOptions(mode=settings.skill_mode, name=settings.skill_name)
    except ValueError as exc:
        raise typer.BadParameter("Choose off, auto, or manual with --skill NAME") from exc
    return settings


@app.command()
def run(
    issue_file: str = typer.Argument(..., help="Path to issue YAML file"),
    fake: bool = typer.Option(False, "--fake", help="Use FakeLLMClient for testing"),
    base_repo: str = typer.Option(None, "--base-repo", help="Override base repo path"),
    test_python: str | None = typer.Option(None, help="Target pytest Python interpreter"),
    env_file: str = typer.Option(".env", help="Configuration dotenv file"),
    llm_backend: Annotated[LLMBackend | None, typer.Option(help="Model adapter backend")] = None,
    verbose: bool = typer.Option(False, "--verbose", "-v", help="Verbose output"),
    skill: str | None = typer.Option(None, "--skill"),
    skill_mode: str | None = typer.Option(None, "--skill-mode"),
) -> None:
    """Run DevPilot on a development issue."""
    # 1. Load issue from YAML
    task = load_issue(issue_file)
    console.print(f"[bold]Loaded issue:[/] {task.id} - {task.title}")

    # 2. Initialize components
    settings = _task_settings(env_file, test_python, fake, skill_mode, skill, llm_backend)
    config = settings.runtime_config()
    callback = _make_rich_callback(task.id, verbose=verbose)
    runtime = create_runtime(
        config=config,
        fake=fake,
        base_repo=None if fake else base_repo,
        on_event=callback,
        settings=settings,
    )

    if fake:
        console.print("Runtime smoke uses the bundled fixture; it is not a capability evaluation.")

    # 3. Run agent
    result = asyncio.run(runtime.execute(RunRequest(task=task))).result

    # 4. Display results
    _display_summary(result, task)

    # 5. Exit code
    if result.status != "completed":
        raise typer.Exit(code=1)


@app.command()
def resume(
    run_id: str = typer.Argument(..., help="Interrupted ordinary run ID"),
    test_python: str | None = typer.Option(None, help="Original target pytest interpreter"),
    env_file: str = typer.Option(".env", help="Original configuration dotenv file"),
    verbose: bool = typer.Option(False, "--verbose", "-v"),
) -> None:
    """Resume a compatible checkpoint using its original budget and frozen evidence."""
    overrides = {"test_python": test_python} if test_python else {}
    settings = Settings(_env_file=env_file, **overrides)
    runtime = create_runtime(settings=settings, on_event=_make_rich_callback(run_id, verbose))
    try:
        result = asyncio.run(runtime.resume(run_id)).result
    except (OSError, ValueError, RuntimeError) as exc:
        from devpilot.security import redact

        console.print(redact(str(exc), (settings.api_key,)), markup=False)
        raise typer.Exit(code=1) from None
    from devpilot.security import redact

    console.print_json(json=redact(result.model_dump_json(), (settings.api_key,)))
    if result.status != "completed":
        raise typer.Exit(code=1)


@app.command()
def inspect(
    run_id: str = typer.Argument(..., help="Run ID to inspect"),
    runs_dir: str | None = typer.Option(None, help="Runs directory"),
) -> None:
    """Inspect a run's state, trace, and artifacts."""
    settings = Settings()
    run_path = Path(runs_dir or settings.runs_root) / run_id
    if not run_path.is_dir():
        console.print(f"[red]Run directory not found: {run_path}[/]")
        raise typer.Exit(code=1)

    from devpilot.runtime.manifest import read_manifest

    try:
        manifest = (read_manifest(run_path.parent, run_id)
                    if (run_path / "run-manifest.json").exists() else None)
    except ValueError as exc:
        console.print(str(exc), markup=False)
        raise typer.Exit(code=1) from None
    if manifest is not None:
        console.print_json(data=manifest.model_dump())

    # 1. Load and display state.json
    state_file = run_path / "state.json"
    if state_file.is_file():
        state_data = json.loads(state_file.read_text(encoding="utf-8"))
        state_table = Table(title=f"State: {run_id}")
        state_table.add_column("Field", style="bold cyan")
        state_table.add_column("Value")
        state_table.add_row("Run ID", state_data.get("run_id", ""))
        state_table.add_row("Phase", state_data.get("phase", ""))
        state_table.add_row("Current Step", str(state_data.get("current_step", 0)))
        state_table.add_row("Total Steps", str(state_data.get("total_steps", 0)))
        state_table.add_row("Retry Count", str(state_data.get("retry_count", 0)))
        state_table.add_row(
            "Modified Files",
            ", ".join(state_data.get("modified_files", [])) or "(none)",
        )
        state_table.add_row(
            "Observations",
            str(len(state_data.get("observations", []))),
        )
        console.print(state_table)
    else:
        console.print("[yellow]state.json not found[/]")

    # 2. Load and display result.json
    result_file = run_path / "result.json"
    if result_file.is_file():
        result_data = json.loads(result_file.read_text(encoding="utf-8"))
        result_table = Table(title=f"Result: {run_id}")
        result_table.add_column("Field", style="bold cyan")
        result_table.add_column("Value")
        status = result_data.get("status", "")
        if result_data.get("skill"):
            console.print_json(data=result_data["skill"])
        else:
            console.print("Skill: historical record (unknown)")
        status_style = "green" if status == "completed" else "red"
        result_table.add_row("Status", f"[{status_style}]{status}[/]")
        result_table.add_row("Task ID", result_data.get("task_id", ""))
        result_table.add_row(
            "Modified Files",
            ", ".join(result_data.get("modified_files", [])) or "(none)",
        )
        result_table.add_row(
            "Duration",
            f"{result_data.get('duration_ms', 0)} ms",
        )
        result_table.add_row("Risk", result_data.get("risk", "N/A"))
        result_table.add_row(
            "Summary",
            result_data.get("summary", "N/A"),
        )
        if result_data.get("error"):
            result_table.add_row("Error", result_data.get("error", ""))
        metrics = result_data.get("metrics", {})
        if metrics:
            result_table.add_row("Tool Calls", str(metrics.get("tool_calls", 0)))
            result_table.add_row("Tool Failures", str(metrics.get("tool_failures", 0)))
            result_table.add_row("Test Retries", str(metrics.get("test_retries", 0)))
        console.print(result_table)
    else:
        console.print("[yellow]result.json not found[/]")

    # 3. Load and display trace.jsonl summary
    trace_file = run_path / "trace.jsonl"
    if trace_file.is_file():
        trace_lines = trace_file.read_text(encoding="utf-8").strip().splitlines()
        event_count = len(trace_lines)
        key_events: list[str] = []
        for line in trace_lines:
            try:
                event = json.loads(line)
                event_type = event.get("event", "")
                if event_type in (
                    "run_started",
                    "run_completed",
                    "run_failed",
                    "verifier_started",
                    "verifier_result",
                    "guardrail_triggered",
                ):
                    key_events.append(event_type)
            except json.JSONDecodeError:
                continue
        console.print(
            Panel(
                f"Total events: {event_count}\n"
                f"Key events: {', '.join(key_events) if key_events else '(none)'}",
                title=f"Trace: {run_id}",
            )
        )
    else:
        console.print("[yellow]trace.jsonl not found[/]")

    # 4. Check for final.diff
    diff_file = run_path / "final.diff"
    if diff_file.is_file():
        diff_content = diff_file.read_text(encoding="utf-8").strip()
        if diff_content:
            console.print(
                Panel(
                    diff_content[:2000] if len(diff_content) > 2000 else diff_content,
                    title=f"Diff: {run_id}",
                )
            )
        else:
            console.print("[dim]final.diff is empty[/]")


@app.command()
def diff(
    run_id: str = typer.Argument(..., help="Run ID to diff"),
    runs_dir: str | None = typer.Option(None, help="Runs directory"),
) -> None:
    """Show the final diff for a run."""
    settings = Settings()
    run_path = Path(runs_dir or settings.runs_root) / run_id

    # 1. Try loading final.diff from runs directory
    diff_file = run_path / "final.diff"
    diff_content = ""
    if diff_file.is_file():
        diff_content = diff_file.read_text(encoding="utf-8").strip()

    # 2. If not found or empty, try workspace git diff
    if not diff_content:
        workspace_path = Path(settings.workspace_root) / run_id / "repo"
        if workspace_path.is_dir():
            from devpilot.processes import capture_process

            result = capture_process(
                ["git", "diff", "HEAD", "--no-color"],
                cwd=str(workspace_path),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
            diff_content = result.stdout.strip()

    if not diff_content:
        console.print(f"[yellow]No diff found for run {run_id}[/]")
        raise typer.Exit(code=1)

    # 3. Display the diff
    console.print(
        Panel(
            diff_content,
            title=f"Diff: {run_id}",
            border_style="blue",
        )
    )


@app.command()
def eval(
    issue_id: str = typer.Argument(None, help="Issue ID to evaluate (e.g. DEV-001)"),
    all_issues: bool = typer.Option(False, "--all", help="Run all issues"),
    fake: bool = typer.Option(False, "--fake", help="Use FakeLLMClient"),
    base_repo: str = typer.Option(None, "--base-repo", help="Override base repo path"),
    test_python: str | None = typer.Option(None, help="Target pytest Python interpreter"),
    env_file: str = typer.Option(".env", help="Configuration dotenv file"),
    issues_dir: str | None = typer.Option(None, help="Override packaged issue directory"),
    llm_backend: Annotated[LLMBackend | None, typer.Option(help="Model adapter backend")] = None,
    hidden_tests_dir: str | None = typer.Option(None, help="Override hidden test directory"),
    skill: str | None = typer.Option(None, "--skill"),
    skill_mode: str | None = typer.Option(None, "--skill-mode"),
) -> None:
    """Run evaluation on issues."""
    from devpilot.evals.runner import EvalRunner

    settings = _task_settings(env_file, test_python, fake, skill_mode, skill, llm_backend)
    ws_config = settings.workspace_config()
    from devpilot.evals.benchmark import packaged_baseline

    repo_path = base_repo or (ws_config.base_repo if issues_dir else str(packaged_baseline()))

    eval_runner = EvalRunner(
        base_repo_path=repo_path,
        settings=settings,
        issues_dir=issues_dir,
        hidden_tests_dir=hidden_tests_dir,
    )

    if all_issues:
        console.print("[bold]Running evaluation for all issues...[/]")
        results = asyncio.run(eval_runner.run_all(fake=fake))
    elif issue_id:
        console.print(f"[bold]Running evaluation for {issue_id}...[/]")
        results = [asyncio.run(eval_runner.run_eval(issue_id, fake=fake))]
    else:
        console.print("[red]Please specify an issue ID or use --all[/]")
        raise typer.Exit(code=1)

    # Display summary table
    summary = eval_runner.generate_summary(results)
    console.print(summary)

    # Exit code based on success
    if not results or not all(r.evaluation_status == "PASS" for r in results):
        raise typer.Exit(code=1)


@app.command("benchmark-check")
def benchmark_check(
    output: str = typer.Option(..., help="New directory for self-validation artifacts"),
    base_repo: str | None = typer.Option(None, help="Pinned ShopFlow repository"),
    test_python: str | None = typer.Option(None, help="Target pytest Python interpreter"),
    env_file: str = typer.Option(".env", help="Configuration dotenv file"),
    performance: bool = typer.Option(False, help="Also enforce the hardware latency gate"),
) -> None:
    """Validate all eight defective starting points and reference fixes without an LLM."""
    from devpilot.evals.benchmark import packaged_baseline, validate_benchmark

    settings = Settings(_env_file=env_file)
    summary = validate_benchmark(
        Path(base_repo).resolve() if base_repo else packaged_baseline(),
        Path(output).resolve(),
        test_python or settings.test_python,
        performance=performance,
    )
    if not summary["passed"]:
        raise typer.Exit(code=1)


@app.command("workspace-report")
def workspace_report(retention_days: int = typer.Option(7, min=1)) -> None:
    """Read-only capacity report; retain run evidence and never delete files."""
    import time

    from devpilot.security import permitted_files
    from devpilot.storage import tree_bytes

    settings = Settings()
    root = Path(settings.workspace_root).resolve()
    entries = []
    for folder in sorted(root.iterdir()) if root.exists() else []:
        if not folder.is_dir() or folder.is_symlink() or folder.is_junction():
            continue
        size = sum(p.stat().st_size for p in permitted_files(folder, root))
        result = Path(settings.runs_root) / folder.name / "result.json"
        closed = result.is_file()
        old = time.time() - folder.stat().st_mtime > retention_days * 86400
        entries.append(
            {
                "run_id": folder.name,
                "logical_bytes": size,
                "physical_bytes": tree_bytes(folder),
                "manual_archive_candidate": closed and old,
            }
        )
    artifacts = []
    runs = Path(settings.runs_root).resolve()
    for folder in sorted(runs.iterdir()) if runs.exists() else []:
        if not folder.is_dir() or folder.is_symlink() or folder.is_junction():
            continue
        old = time.time() - folder.stat().st_mtime > retention_days * 86400
        artifacts.append(
            {
                "run_id": folder.name,
                "physical_bytes": tree_bytes(folder),
                "manual_archive_candidate": (folder / "result.json").is_file() and old,
            }
        )
    console.print_json(
        data={
            "execution_mode": "trusted_local",
            "retention": "keep_all",
            "total_limit_bytes": settings.workspace_total_max_bytes,
            "workspaces": entries,
            "artifacts": artifacts,
            "artifacts_limit_bytes": settings.run_artifacts_max_bytes,
            "artifacts_total_limit_bytes": settings.runs_total_max_bytes,
        }
    )


if __name__ == "__main__":
    app()
