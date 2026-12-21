"""Dependency validation, receipt handling, re-planning and persisted state."""

import pytest

from devpilot.domain.decision import ToolAction
from devpilot.domain.plan import ImplementationPlan, PlanStep
from devpilot.domain.state import DevPilotState
from devpilot.domain.task import DevelopmentTask
from devpilot.runtime.shared import planning
from devpilot.tools.context import ToolResult


@pytest.fixture
def state():
    return DevPilotState(
        run_id="file-plan",
        phase="planning",
        task=DevelopmentTask(
            id="CUSTOM-1", title="task", description="goal", acceptance_criteria=["one", "two"]
        ),
    )


@pytest.fixture
def plan():
    return ImplementationPlan(
        goal="goal",
        steps=[
            PlanStep(id=1, description="add", status="completed", target="a.py", criteria=[1]),
            PlanStep(
                id=2,
                description="call",
                status="skipped",
                target="b.py",
                depends_on=[1],
                criteria=[2],
            ),
        ],
    )


def tool(state, name, success=True, **data):
    state.total_steps += 1
    action = ToolAction(tool=name, arguments={})
    return planning.record(state, action, ToolResult(success=success, data=data))


@pytest.mark.parametrize(
    "changes",
    [
        dict(depends_on=[2]),
        dict(depends_on=[8]),
        dict(id=1),
        dict(target="a.py"),
        dict(criteria=[3]),
        dict(criteria=[]),
        dict(target="../b.py"),
        dict(target=".env"),
        dict(target="/b.py"),
        dict(target="folder\\b.py"),
        dict(target=""),
        dict(target=None),
    ],
)
def test_invalid_revision_is_atomic(state, plan, changes):
    planning.install(state, plan, 3)
    before = state.model_dump()
    plan.steps[1] = plan.steps[1].model_copy(update=changes)
    with pytest.raises(ValueError):
        planning.install(state, plan, 3)
    assert state.model_dump() == before


def test_receipts_and_replanning(state, plan):
    planning.install(state, plan, 3)
    assert planning.blocked_targets(state) == {"b.py"}
    tool(state, "code.apply_patch", modified_files=["a.py"], written_paths=["other.py"])
    tool(state, "code.create_file", False, path="a.py")
    assert not state.progress.writes
    tool(state, "code.create_file", path="a.py")
    restored = DevPilotState.model_validate_json(state.model_dump_json())
    assert not planning.blocked_targets(restored)
    tool(restored, "code.apply_patch", written_paths=["b.py"])
    tool(restored, "test.run")
    assert not planning.outstanding(restored)
    tool(restored, "test.run", False)
    assert planning.outstanding(restored)
    tool(restored, "test.run")
    tool(restored, "code.apply_patch", written_paths=["other.py"])
    assert planning.outstanding(restored)
    plan.steps[1].target = "c.py"
    planning.install(restored, plan, 3)
    assert restored.progress.writes == {1: 3}
    assert restored.plan.revision == 2
    assert "c.py" in planning.outstanding(restored)
    plan.steps[0].target = "new.py"
    planning.install(restored, plan, 3)
    assert not restored.progress.writes
    assert planning.blocked_targets(restored) == {"c.py"}


def test_cannot_downgrade_to_advisory(state, plan):
    planning.install(state, plan, 2)
    with pytest.raises(ValueError):
        planning.install(state, ImplementationPlan(goal="skip", steps=[]), 2)
    assert planning.outstanding(state)


async def test_blocked_patch_leaves_workspace_unchanged(tmp_path):
    from devpilot.tools.code.apply_patch import ApplyPatch, ApplyPatchInput
    from devpilot.tools.context import ToolContext

    path = tmp_path / "b.py"
    path.write_text("b = 1\n")
    context = ToolContext(workspace_root=str(tmp_path), run_id="test", blocked_targets={"b.py"})
    patch = ApplyPatchInput(patch="--- a/b.py\n+++ b/b.py\n@@ -1 +1 @@\n-b = 1\n+b = 2\n")
    result = await ApplyPatch().execute(patch, context)
    assert not result.success and "prerequisite" in result.error
    assert path.read_text() == "b = 1\n"
