"""Tool: code.create_file - create a new file in the workspace."""

from __future__ import annotations

from pathlib import Path

from pydantic import BaseModel

from devpilot.execution import check_execution
from devpilot.processes import capture_process_async, run_sync
from devpilot.tools.base import Tool
from devpilot.tools.context import ToolContext, ToolResult
from devpilot.tools.path_guard import PathGuard
from devpilot.verification.evidence import validate_write


class CreateFileInput(BaseModel):
    """Input model for code.create_file."""

    path: str
    content: str


class CreateFile(Tool):
    """Create a new UTF-8 file, creating parent directories as needed."""

    name = "code.create_file"
    description = """\
name: code.create_file
purpose: Create a new UTF-8 file in the workspace.
use_when:
  - you need to create a brand-new file that does not yet exist
  - you have full file content ready to write
avoid_when:
  - you want to modify an existing file; use code.apply_patch instead
constraints:
  - path must be inside workspace
  - forbidden files are denied by runtime
  - parent directories are created automatically
"""
    input_model = CreateFileInput

    async def execute(self, args: BaseModel, ctx: ToolContext) -> ToolResult:
        inp = args  # validated by registry as CreateFileInput
        guard = PathGuard(ctx.workspace_root)
        try:
            resolved = guard.validate_path(inp.path)
            if resolved.relative_to(guard.workspace_root).as_posix() in ctx.blocked_targets:
                raise PermissionError("Complete prerequisite plan steps before writing this file")
            validate_write(Path(ctx.workspace_root), inp.path, ctx.trusted_root, ctx.tests_only)
        except PermissionError as exc:
            return ToolResult(
                success=False,
                error=str(exc),
                data={"path": inp.path, "modified_files": []},
            )

        if len(inp.content.encode("utf-8")) > ctx.max_output_bytes:
            raise ValueError("file_content_limit_exceeded: complete content required")
        try:
            await run_sync(_write_file, resolved, inp.content)
        except OSError as exc:
            return ToolResult(
                success=False,
                error=str(exc),
                data={"path": inp.path, "modified_files": []},
            )

        # Stage the file so it appears in ``git diff HEAD`` and is
        # tracked as a modified file by the state manager / verifier.
        await _git_add(ctx.workspace_root, str(resolved))

        rel = _relative(resolved, Path(ctx.workspace_root))
        return ToolResult(
            success=True,
            data={"path": rel, "error": None, "modified_files": [rel]},
        )


def _write_file(path: Path, content: str) -> None:
    """Create parent dirs and write UTF-8 content (no newline translation)."""
    check_execution()
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf-8", newline="") as handle:
        handle.write(content)


async def _git_add(workspace_root: str, file_path: str) -> None:
    """Stage a file so it appears in git diff HEAD."""
    result = await capture_process_async(["git", "add", "--", file_path], cwd=workspace_root)
    if result.returncode:
        raise RuntimeError(f"git add failed: {result.stderr}")


def _relative(path: Path, workspace_root: Path) -> str:
    try:
        return path.relative_to(workspace_root).as_posix()
    except ValueError:
        return path.as_posix()
