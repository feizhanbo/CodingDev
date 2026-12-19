"""A later bad hunk must not silently commit an earlier valid hunk."""

from devpilot.tools.code.apply_patch import ApplyPatch, ApplyPatchInput
from devpilot.tools.context import ToolContext


async def test_mixed_valid_invalid_patch_leaves_files_unchanged(git_repo):
    original = (git_repo / "app.py").read_bytes()
    patch = (
        "--- a/app.py\n+++ b/app.py\n@@ -1,2 +1,2 @@\n-x = 1\n+x = 100\n y = 2\n"
        "--- a/src/main.py\n+++ b/src/main.py\n@@ -1,2 +1,2 @@\n-does not exist\n"
        "+unexpected change\n neither does this\n"
    )
    result = await ApplyPatch().execute(
        ApplyPatchInput(patch=patch), ToolContext(workspace_root=str(git_repo), run_id="atomic")
    )
    assert not result.success
    assert (git_repo / "app.py").read_bytes() == original
    assert result.data["modified_files"] == []


async def test_crlf_file_accepts_lf_patch_without_normalizing_other_lines(git_repo):
    path = git_repo / "windows.py"
    path.write_bytes(b"value = 0\r\nuntouched = 1\r\n")
    patch = "--- a/windows.py\n+++ b/windows.py\n@@ -1 +1 @@\n-value = 0\n+value = 2\n"
    result = await ApplyPatch().execute(
        ApplyPatchInput(patch=patch), ToolContext(workspace_root=str(git_repo), run_id="crlf")
    )
    assert result.success, result.error
    assert b"value = 2" in path.read_bytes()
    assert b"untouched = 1\r\n" in path.read_bytes()


async def test_recount_single_file_and_missing_terminal_newline(git_repo):
    patch = "--- a/app.py\n+++ b/app.py\n@@ -1,7 +1,8 @@\n-x = 1\n+x = 77\n y = 2"
    result = await ApplyPatch().execute(
        ApplyPatchInput(patch=patch), ToolContext(workspace_root=str(git_repo), run_id="recount")
    )
    assert result.success, result.error
    assert (git_repo / "app.py").read_text().startswith("x = 77\ny = 2")


async def test_bare_hunk_only_at_unique_exact_match(git_repo):
    path = git_repo / "app.py"
    ctx = ToolContext(workspace_root=str(git_repo), run_id="anchor")
    patch = "--- a/app.py\n+++ b/app.py\n@@\n-x = 1\n+x = 5\n y = 2\n"
    args = ApplyPatchInput(patch=patch)
    for original in ("x = 11\ny = 2\n", "x = 1\ny = 2\nx = 1\ny = 2\n"):
        path.write_text(original)
        result = await ApplyPatch().execute(args, ctx)
        assert not result.success
        assert path.read_text() == original
    path.write_text("start\nx = 1\ny = 2\nend\n")
    result = await ApplyPatch().execute(args, ctx)
    assert result.success, result.error
    assert path.read_text() == "start\nx = 5\ny = 2\nend\n"


async def test_bare_hunk_rejects_other_paths(git_repo):
    patch = "--- a/app.py\n+++ b/other.py\n@@\n-x = 1\n+x = 5\n y = 2\n"
    result = await ApplyPatch().execute(
        ApplyPatchInput(patch=patch), ToolContext(workspace_root=str(git_repo), run_id="invalid")
    )
    assert not result.success
    assert not (git_repo / "other.py").exists()
