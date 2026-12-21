"""Pre-dispatch policies for confirmed workbench tasks."""

import pytest

from devpilot.domain.decision import AgentDecision, FinishIntent, ToolAction
from devpilot.domain.plan import ImplementationPlan, PlanStep
from devpilot.domain.state import DevPilotState, Observation
from devpilot.domain.task import DevelopmentTask
from devpilot.runtime.shared import planning, strategy


@pytest.fixture
def state():
    task = DevelopmentTask(
        id="CUSTOM-1",
        title="修复计价",
        description="修复负数处理",
        acceptance_criteria=["返回正确价格"],
        metadata={"conversation_id": "abc", "intent": "bugfix"},
    )
    return DevPilotState(run_id="test", task=task, phase="implementing")


def call(tool, **args):
    return AgentDecision(action=ToolAction(tool=tool, arguments=args))


def observe(state, action, success, **data):
    state.observations.append(
        Observation(
            step_id=len(state.observations) + 1,
            source="tool",
            name=action.tool,
            success=success,
            summary="result",
            data=data,
        )
    )
    return strategy.diagnosis(state, action)


@pytest.mark.parametrize(
    "description,criteria,required",
    [
        ("只修改一个文件", ["正常返回", "无需新增测试"], False),
        ("改 app.py，检查 app.py", ["正常返回"], False),
        ("修改 a.py 和 b.py", ["正常返回"], True),
        ("修复计价", ["正常返回", "新增回归测试"], True),
        ("修复计价", ["a", "b", "c"], True),
    ],
)
def test_plan_selection(state, description, criteria, required):
    state.task.description = description
    state.task.acceptance_criteria = criteria
    assert bool(planning.required(state)) == required
    assert not strategy.before_dispatch(state, call("repo.read_file", path="a.py"))
    for decision in (
        call("code.create_file"),
        call("code.apply_patch"),
        AgentDecision(finish=FinishIntent(summary="done", risk="low")),
    ):
        assert bool(strategy.before_dispatch(state, decision)) == required
    state.task.metadata = {}
    assert not planning.required(state)


def test_test_only_and_new_test_plan(state):
    state.task.acceptance_criteria = ["新增测试"]
    step = PlanStep(id=1, status="pending", description="fix", target="a.py", criteria=[1])
    plan = ImplementationPlan(goal="fix", steps=[step])
    with pytest.raises(ValueError, match="pytest"):
        planning.install(state, plan, 5)
    step.target = "tests/test_a.py"
    planning.install(state, plan, 5)
    assert not strategy.before_dispatch(state, call("code.create_file"))
    state.task.metadata["intent"] = "test"
    assert not planning.required(state)


@pytest.mark.parametrize(
    "error,category",
    [
        ("TypeError", "signature"),
        ("AssertionError", "assertion"),
        ("ModuleNotFoundError", "imports"),
        ("IndentationError", "syntax"),
    ],
)
def test_repaired_tests_unblock_across_restart(state, error, category):
    test = call("test.run")
    advice = observe(state, test.action, False, test_failure={"errors": [{"type": error}]})
    assert advice["category"] == category
    observe(state, call("repo.read_file").action, True)
    state = DevPilotState.model_validate_json(state.model_dump_json())
    assert strategy.before_dispatch(state, call("test.run", target=".", extra_args=[]))
    assert not strategy.before_dispatch(state, call("test.run", target="tests/test_a.py"))
    patch = call("code.apply_patch", patch="patch")
    observe(state, patch.action, True, written_paths=[], modified_files=["a.py"])
    assert strategy.before_dispatch(state, test)
    observe(state, patch.action, True, written_paths=["a.py"])
    assert not strategy.before_dispatch(state, test)


def test_patch_retry_and_timeout(state):
    patch = call("code.apply_patch", patch="bad")
    observe(state, patch.action, False)
    assert strategy.before_dispatch(state, call("code.apply_patch", patch="bad\n"))
    assert not strategy.before_dispatch(state, call("code.apply_patch", patch="fixed"))
    test = call("test.run")
    advice = observe(state, test.action, False, exit_code=-1)
    assert advice["category"] == "resource"
    assert not strategy.before_dispatch(state, test)


def test_failure_persists_after_edit_and_resets_after_full_pass(state):
    test = call("test.run").action
    patch = call("code.apply_patch", patch="fix").action
    failure = {"failed_tests": ["test_a.py::test_discount"], "errors": [{"type": "TypeError"}]}
    assert not observe(state, test, False, test_failure=failure)["repeated_after_change"]
    observe(state, patch, True, written_paths=["a.py"])
    restored = DevPilotState.model_validate_json(state.model_dump_json())
    advice = observe(restored, test, False, test_failure=failure)
    assert advice["repeated_after_change"] and "hypothesis" in advice["message"]
    assert "hypothesis" in strategy.guidance(restored.observations[-1])
    observe(restored, patch, True, written_paths=["b.py"])
    observe(restored, test, True, status="PASS")
    observe(restored, patch, True, written_paths=["c.py"])
    assert not observe(restored, test, False, test_failure=failure)["repeated_after_change"]


def test_changed_failure_does_not_trigger_same_case_advice(state):
    test = call("test.run").action
    observe(state, test, False, test_failure={"failed_tests": ["test_a.py::test_first"]})
    observe(state, call("code.create_file").action, True, path="new.py")
    advice = observe(state, test, False, test_failure={"failed_tests": ["test_a.py::test_second"]})
    assert not advice["repeated_after_change"]


def test_dependency_error_is_not_a_patch_mismatch(state):
    patch = call("code.apply_patch", patch="fix")
    observe(state, patch.action, False)
    state.observations[-1].summary = "Complete prerequisite plan steps first"
    assert strategy.classify(state.observations[-1]) == "dependency"
    assert not strategy.before_dispatch(state, patch)
