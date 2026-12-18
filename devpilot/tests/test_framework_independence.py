"""Domain, tools and evaluation must not depend on a concrete graph runner."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parent.parent


def _import_and_check_runtime(import_stmt: str) -> set[str]:
    """Import a module in a fresh Python process.

    Returns the set of ``devpilot.runtime`` submodules that get loaded
    as a side effect of the import.
    """
    code = (
        f"{import_stmt}\n"
        "import sys\n"
        "mods = sorted(k for k in sys.modules"
        " if k.startswith('devpilot.runtime'))\n"
        "print('\\n'.join(mods))\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        cwd=str(PROJECT_ROOT),
    )
    if result.returncode != 0:
        pytest.fail(f"Import failed: {import_stmt}\n{result.stderr.strip()}")
    return {m for m in result.stdout.splitlines() if m.strip()}


class TestDomainIndependence:
    """Domain models must not import any runtime modules."""

    def test_state_no_runtime(self) -> None:
        assert not _import_and_check_runtime("import devpilot.domain.state")

    def test_task_no_runtime(self) -> None:
        assert not _import_and_check_runtime("import devpilot.domain.task")

    def test_decision_no_runtime(self) -> None:
        assert not _import_and_check_runtime("import devpilot.domain.decision")

    def test_result_no_runtime(self) -> None:
        assert not _import_and_check_runtime("import devpilot.domain.result")

    def test_plan_no_runtime(self) -> None:
        assert not _import_and_check_runtime("import devpilot.domain.plan")


class TestToolsIndependence:
    """Tools must not import any runtime modules."""

    def test_registry_no_runtime(self) -> None:
        assert not _import_and_check_runtime("import devpilot.tools.registry")

    def test_repo_tools_no_runtime(self) -> None:
        assert not _import_and_check_runtime(
            "from devpilot.tools.repo import ListFiles, ReadFile, SearchCode"
        )

    def test_code_tools_no_runtime(self) -> None:
        assert not _import_and_check_runtime(
            "from devpilot.tools.code import ApplyPatch, CreateFile"
        )

    def test_git_tools_no_runtime(self) -> None:
        assert not _import_and_check_runtime("from devpilot.tools.git import GitDiff, GitStatus")

    def test_test_tool_no_runtime(self) -> None:
        assert not _import_and_check_runtime("from devpilot.tools.test import RunTests")


class TestWorkspaceIndependence:
    """Workspace must not import any runtime modules."""

    def test_sandbox_no_runtime(self) -> None:
        assert not _import_and_check_runtime(
            "from devpilot.workspace.sandbox import SandboxWorkspace"
        )


@pytest.mark.parametrize("module", ["devpilot.verification", "devpilot.evals.runner"])
def test_no_concrete_engine_dependency(module):
    modules = _import_and_check_runtime(f"import {module}")
    assert "devpilot.runtime.langgraph.runner" not in modules
