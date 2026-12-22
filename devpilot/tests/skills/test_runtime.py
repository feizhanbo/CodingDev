import json
from pathlib import Path

import pytest

from devpilot.application.bootstrap import initialize_components, register_all_tools
from devpilot.domain.decision import ToolAction
from devpilot.settings import Settings
from devpilot.skills.loader import SkillLoader
from devpilot.skills.manager import SkillManager
from devpilot.skills.models import SkillOptions, SkillRecord
from devpilot.tools.context import ToolContext
from devpilot.tools.registry import ToolRegistry
from tests.runtime.test_runner import _make_task

MANUAL = SkillOptions(mode="manual", name="bug-fix")


def registry():
    tools = ToolRegistry()
    register_all_tools(tools)
    return tools


async def test_scoped_alias_and_isolation(tmp_path):
    tools = registry()
    view = tools.scoped(["repo.read_file"])
    ctx = ToolContext(workspace_root=str(tmp_path), run_id="x")
    action = ToolAction(tool="code_create_file", arguments={"path": "a.py", "content": "x"})
    assert (await view.execute(action, ctx)).error == "skill_tool_denied"
    assert not (tmp_path / "a.py").exists()
    assert len(tools.names) == 8
    assert view.names == ["repo.read_file"]
    assert [s["name"] for s in view.list_schemas()] == view.names


def test_budget_and_restore(tmp_path):
    import shutil

    root = tmp_path / "skills"
    shutil.copytree(SkillLoader().root, root)
    tools = registry().names
    mgr = SkillManager(MANUAL, loader=SkillLoader(root))
    task = _make_task()
    session = mgr.prepare(task, tools)
    block = mgr.render(session, "implementing", True, 500)
    assert "最近一次" in block.text
    assert not mgr.render(session, "implementing", True, 0).text
    saved = SkillRecord(binding=session.binding, binding_sha256=session.binding.binding_sha256)
    for other in [SkillManager(max_chars=12), SkillManager(operator_limit=["repo.read_file"])]:
        with pytest.raises(ValueError):
            other.prepare(task, tools, restore=saved)
    other_skill = root / "feature-development" / "SKILL.md"
    other_skill.write_bytes(other_skill.read_bytes().replace(b"1.0.0", b"1.0.1"))
    assert mgr.prepare(task, tools).binding.catalog_sha256 != saved.binding.catalog_sha256
    assert mgr.prepare(task, tools, restore=saved).binding == saved.binding
    path = root / "bug-fix" / "SKILL.md"
    path.write_bytes(path.read_bytes() + b"\n")
    with pytest.raises(ValueError, match="changed"):
        mgr.prepare(task, tools, restore=saved)


async def test_manual_full_run(tmp_path):
    s = Settings(
        _env_file=None,
        runs_root=str(tmp_path / "runs"),
        workspace_root=str(tmp_path / "ws"),
        skill_mode="manual",
        skill_name="bug-fix",
    )
    runner = initialize_components(fake=True, settings=s)
    result = await runner.run(_make_task())
    assert result.status == "completed", result.error
    assert result.skill["injections"] == result.budget["llm_requests"] > 0
    assert result.skill["characters"] > 0
    assert "git.status" not in runner.agent.registry.names
    folder = Path(s.runs_root) / result.run_id
    assert json.loads((folder / "checkpoint.json").read_text())["skill"] == result.skill
    assert "skill_rendered" in (folder / "trace.jsonl").read_text(encoding="utf8")


async def test_missing_before_request(tmp_path):
    s = Settings(
        _env_file=None,
        runs_root=str(tmp_path / "runs"),
        workspace_root=str(tmp_path / "ws"),
        skill_mode="manual",
        skill_name="missing",
    )
    runner = initialize_components(fake=True, settings=s)
    result = await runner.run(_make_task())
    assert result.status == "failed"
    assert runner.agent.llm_client.call_count == 0
    assert "Unknown skill" in result.error


async def test_resume_preserves_pinned_selection(tmp_path, monkeypatch):
    from tests.runtime.test_recovery import Interrupted

    s = Settings(
        _env_file=None,
        runs_root=str(tmp_path / "runs"),
        workspace_root=str(tmp_path / "ws"),
        skill_mode="auto",
    )
    runner = initialize_components(fake=True, settings=s)
    task = _make_task()
    task.title = "Fix regression"

    async def crash(messages):
        raise Interrupted()

    runner.agent.decide = crash
    with pytest.raises(Interrupted):
        await runner.run(task)
    checkpoint = next(Path(s.runs_root).glob("*/checkpoint.json"))
    original = checkpoint.read_bytes()
    rid = checkpoint.parent.name
    incompatible = initialize_components(
        fake=True, settings=s.model_copy(update={"skill_max_chars": 10})
    )
    with pytest.raises(ValueError, match="binding changed"):
        await incompatible.resume(rid)
    assert checkpoint.read_bytes() == original

    def forbidden(*args):
        pytest.fail("selection reran")

    monkeypatch.setattr("devpilot.skills.manager.select", forbidden)
    fresh = initialize_components(fake=True, settings=s.model_copy(update={"skill_mode": "off"}))
    result = await fresh.resume(rid)
    assert result.status == "completed"
    assert result.skill["binding"]["selection"]["name"] == "bug-fix"
    assert result.skill["injections"] == 9


def test_off_without_catalog_and_queue_drift(monkeypatch):
    tools = registry()
    task = _make_task()
    manager = SkillManager(MANUAL)
    manager.expected_binding = "stale"
    with pytest.raises(ValueError, match="skill_binding_changed"):
        manager.prepare(task, tools.names)
    monkeypatch.setattr(SkillLoader, "discover", lambda *_: pytest.fail("off accessed catalog"))
    assert SkillManager().prepare(task, tools.names).document is None
