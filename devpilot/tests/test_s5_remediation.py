"""Offline reproductions of S5 hold findings. No provider calls."""

import pytest

from devpilot.application import intake
from devpilot.domain.decision import AgentDecision, ToolAction
from devpilot.domain.intent import IntentResult, TaskDraft
from devpilot.domain.plan import ImplementationPlan, PlanStep
from devpilot.domain.state import DevPilotState, Observation
from devpilot.domain.task import DevelopmentTask
from devpilot.runtime.base import RuntimeConfig
from devpilot.runtime.shared import planning, strategy
from devpilot.runtime.shared.context import ContextBuilder
from devpilot.runtime.shared.loop_guard import GuardrailViolation, LoopGuard
from devpilot.runtime.shared.state_manager import StateManager
from devpilot.runtime.shared.steps import ExecutionSteps
from devpilot.settings import Settings
from devpilot.tools.registry import ToolRegistry
from devpilot.verification.evidence import capture_snapshot
from devpilot.verification.verifier import TaskVerifier


@pytest.fixture
def state():
    task = DevelopmentTask(
        id="DEV-002", title="cancel", description="fix", acceptance_criteria=["新增回归测试"]
    )
    return DevPilotState(run_id="s5", task=task, phase="implementing")


def plan(target):
    return ImplementationPlan(
        goal="cancel",
        steps=[
            PlanStep(id=i, description="write", status="pending", target=path, criteria=[1])
            for i, path in enumerate(["app.py", target], 1)
        ],
    )


@pytest.mark.parametrize(
    ("target", "reason"),
    [(None, "missing"), ("app.py", "duplicate"), ("../x", "unsafe"), (".env", "unsafe")],
)
def test_target_feedback(state, target, reason):
    with pytest.raises(ValueError, match=f"Step 2: {reason}") as error:
        planning.install(state, plan(target), 5)
    if reason == "duplicate":
        assert "app.py" in str(error.value) and "step 1" in str(error.value)
    if reason == "unsafe":
        assert target not in str(error.value)
    assert state.plan is None


def test_bad_plan_stops_after_restart(state):
    runtime = ExecutionSteps()
    runtime.config = RuntimeConfig()
    runtime.state_manager = StateManager(runtime.config)
    runtime._trace = lambda *a, **kw: None
    decision = AgentDecision(plan_update=plan(None))
    for count in (1, 2):
        runtime.plan_feedback_step(state, decision, None)
        state = DevPilotState.model_validate_json(state.model_dump_json())
        assert state.observations[-1].data["count"] == count
    builder = ContextBuilder(runtime.config, ToolRegistry())
    assert "Correct the rejected plan_update" in builder.build(state, ".")[-1].content
    with pytest.raises(GuardrailViolation, match="Repeated invalid"):
        runtime.plan_feedback_step(state, decision, None)


@pytest.mark.parametrize("phase", ["planning", "implementing", "exploring"])
def test_phase_does_not_bypass_guard(phase):
    guard = LoopGuard(RuntimeConfig())
    decision = AgentDecision(plan_update=plan("tests/test_cancel.py"))
    for _ in range(4):
        guard.check_plan_update_loop(decision, phase, False)
    with pytest.raises(GuardrailViolation, match="without action"):
        guard.check_plan_update_loop(decision, phase, False)


def record(state, name, **data):
    obs = Observation(
        step_id=len(state.observations) + 1,
        source="tool",
        name=name,
        success=True,
        summary="ok",
        data=data,
    )
    state.observations.append(obs)
    strategy.diagnosis(state, ToolAction(tool=name, arguments={}))
    return obs


def test_missing_test_then_finish_after_real_write(state):
    state.modified_files = ["app.py"]
    record(state, "test.run", passed=1)
    record(state, "git.diff", diff="changes")
    full = AgentDecision(action=ToolAction(tool="test.run", arguments={}))
    narrow = AgentDecision(action=ToolAction(tool="test.run", arguments={"target": "test_one.py"}))
    state = DevPilotState.model_validate_json(state.model_dump_json())
    assert "code.create_file" in strategy.before_dispatch(state, full)["message"]
    assert strategy.before_dispatch(state, narrow) is None
    record(state, "code.create_file", path="tests/test_cancel.py")
    state.modified_files.append("tests/test_cancel.py")
    assert strategy.before_dispatch(state, full) is None
    record(state, "test.run", passed=2)
    assert strategy.before_dispatch(state, full)["required_next_behavior"] == "finish"
    assert not state.completion_requested
    state.repair_required = True
    assert strategy.before_dispatch(state, full) is None
    state.repair_required = False
    record(state, "test.run", passed=0).success = False
    assert strategy.before_dispatch(state, full) is None


def test_deduplicate_identical_excerpts_only(state):
    builder = ContextBuilder(RuntimeConfig(), ToolRegistry())
    for content in ("before", "after", "after"):
        record(state, "repo.read_file", path="a.py", content=content, start_line=1, end_line=1)
    record(state, "repo.read_file", path="a.py", content="after", start_line=2, end_line=2)
    result = builder._build_state_content(state)
    assert result.count("before") == 1 and result.count("after") == 2
    assert len(state.observations) == 4
    large = record(state, "repo.read_file", path="a.py", content="abc\n" * 900, start_line=40)
    assert "request start_line=" in builder._format_observation_data(large)


def turn(tmp_path, monkeypatch, text, response):
    monkeypatch.setattr(intake, "request_json", lambda *a: response)
    cfg = Settings(_env_file=None, base_repo=str(tmp_path))
    return intake.intake(cfg, [dict(role="user", content=t) for t in text], [], classify_only=True)


@pytest.mark.parametrize(
    "extra", ["只读", "禁止修改任何文件", "do not edit files", "禁止改业务代码和测试"]
)
def test_global_prohibition_wins(tmp_path, monkeypatch, extra):
    r = IntentResult(
        intent="test",
        goal="test",
        draft=TaskDraft(title="test", description="add", acceptance_criteria=["新增测试"]),
    )
    reply = turn(tmp_path, monkeypatch, [extra, "只新增 API 测试，禁止改业务代码。"], r)
    assert reply["read_only"] and reply["result"]["draft"] is None


def test_clarification_nine(tmp_path, monkeypatch):
    text = [
        "补一下支付这块的测试。",
        "只新增 API 测试，检查支付不存在的订单返回 404，禁止改业务代码。",
    ]
    r = IntentResult(
        intent="test",
        goal="test",
        draft=TaskDraft(title="test", description="add", acceptance_criteria=["新增测试"]),
    )
    reply = turn(tmp_path, monkeypatch, text, r)
    assert reply["status"] == "draft" and not reply["read_only"]
    assert reply["result"]["intent"] == "test"
    assert (
        turn(tmp_path, monkeypatch, text, r.model_copy(update={"intent": "feature"}))["status"]
        == "clarify"
    )


def test_unconfirmed_rejection_policy(tmp_path, monkeypatch):
    r = IntentResult(
        intent="feature",
        goal="排序",
        draft=TaskDraft(
            title="排序",
            description="排序",
            acceptance_criteria=["不支持的 sort 值返回明确的错误响应"],
            assumptions=["不支持的 sort 值应返回 4xx"],
        ),
    )
    text = ["新增金额降序，缺省保持不变"]
    assert turn(tmp_path, monkeypatch, text, r)["status"] == "clarify"
    assert turn(tmp_path, monkeypatch, text + ["非法值返回 400"], r)["status"] == "draft"


def test_missing_metrics(tmp_path, monkeypatch):
    r = IntentResult(intent="diagnose", goal="P99", questions=["请提供监控数据"])
    reply = turn(tmp_path, monkeypatch, ["只读诊断 P99 变慢幅度"], r)
    assert "材料不足" in reply["result"]["questions"][0]


async def test_test_scope_checked_against_actual_files(tmp_path, state):
    state.task.metadata["intent"] = "test"
    with pytest.raises(ValueError, match="only new test"):
        planning.install(state, plan("tests/test_added.py"), 5)
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "app.py").write_text("x=0")
    verifier = TaskVerifier(RuntimeConfig())
    verifier.bind_snapshot(state.run_id, capture_snapshot(repo, tmp_path / "artifacts"))
    (repo / "app.py").write_text("x=1")
    (repo / "tests").mkdir()
    (repo / "tests/test_added.py").write_text("def test_ok(): assert True")
    state.modified_files = ["tests/test_added.py"]
    result = await verifier.verify(state.task, str(repo), state, ToolRegistry())
    assert not result.success and result.checks[-1]["name"] == "test_scope"


def test_dev002_repeated_target_across_plan_revision(state):
    state.modified_files = ["app.py"]
    action = ToolAction(tool="test.run", arguments={"target": "tests/api/test_orders.py"})
    record(state, "test.run", passed=2)
    strategy.diagnosis(state, action)
    record(state, "plan_update")
    state = DevPilotState.model_validate_json(state.model_dump_json())
    action.arguments["extra_args"] = ["-q"]
    decision = AgentDecision(action=action)
    assert "code.create_file" in strategy.before_dispatch(state, decision)["message"]
    assert (
        strategy.before_dispatch(
            state, AgentDecision(action=ToolAction(tool="test.run", arguments={}))
        )
        is None
    )
    action.arguments["extra_args"] = ["-k", "other"]
    assert strategy.before_dispatch(state, decision) is None
    action.arguments["extra_args"] = []
    record(state, "code.apply_patch", written_paths=["app.py"])
    assert strategy.before_dispatch(state, decision) is None


def test_repeated_target_limit_survives_restart(state):
    state.modified_files = ["app.py"]
    action = ToolAction(tool="test.run", arguments={"target": "tests/api/test_orders.py"})
    record(state, "test.run", passed=2)
    strategy.diagnosis(state, action)
    runtime = ExecutionSteps()
    runtime.config = RuntimeConfig()
    runtime.state_manager = StateManager(runtime.config)
    decision = AgentDecision(action=action)
    for _ in range(2):
        runtime.plan_feedback_step(state, decision, strategy.before_dispatch(state, decision))
        state = DevPilotState.model_validate_json(state.model_dump_json())
    with pytest.raises(GuardrailViolation, match="Repeated passing test"):
        runtime.plan_feedback_step(state, decision, strategy.before_dispatch(state, decision))


def test_targeted_pass_is_not_full_verification(state):
    state.modified_files = ["tests/test_cancel.py"]
    action = ToolAction(tool="test.run", arguments={"target": "tests/test_cancel.py"})
    record(state, "test.run", passed=2)
    strategy.diagnosis(state, action)
    advice = strategy.before_dispatch(state, AgentDecision(action=action))
    assert advice["required_next_behavior"] == "complete_work"
    assert "empty arguments" in advice["message"]
    assert strategy.after_full_pass(state) is None
    record(state, "test.run", passed=0).success = False
    assert strategy.before_dispatch(state, AgentDecision(action=action)) is None
