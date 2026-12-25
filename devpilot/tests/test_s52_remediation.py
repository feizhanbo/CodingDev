"""S5.2 regressions. No live provider or archived private data required."""

import json
from pathlib import Path

import pytest

from devpilot.application import intake, readonly
from devpilot.domain.decision import AgentDecision, ToolAction
from devpilot.domain.intent import Answer, IntentResult, TaskDraft
from devpilot.domain.plan import ImplementationPlan, PlanStep
from devpilot.domain.state import DevPilotState
from devpilot.evals.benchmark import packaged_baseline
from devpilot.llm.base import LLMResponse
from devpilot.runtime.base import RuntimeConfig
from devpilot.runtime.shared import planning, strategy
from devpilot.runtime.shared.context import ContextBuilder
from devpilot.runtime.shared.loop_guard import GuardrailViolation
from devpilot.runtime.shared.state_manager import StateManager
from devpilot.runtime.shared.steps import ExecutionSteps
from devpilot.settings import Settings
from devpilot.tools import ToolRegistry
from devpilot.tools.context import ToolResult
from tests import test_planning_flow as flow

NEW = "tests/test_added.py"


def make_plan(target="test_pass.py"):
    return ImplementationPlan(
        goal="edit and test",
        steps=[
            PlanStep(id=1, description="edit app", target="app.py", criteria=[1], status="pending"),
            PlanStep(
                id=2,
                description="check app",
                target=target,
                criteria=[2],
                depends_on=[1],
                status="pending",
            ),
        ],
    )


def decision(tool, **args):
    return AgentDecision(action=ToolAction(tool=tool, arguments=args))


def state():
    run = DevPilotState(run_id="test", task=flow._make_task(), phase="implementing")
    planning.install(run, make_plan(), 3)
    return run


def observe(run, files, name, error=None, args=None, **data):
    action = decision(name, **(args or {})).action
    result = ToolResult(success=not error, error=error, data=data)
    StateManager(RuntimeConfig()).apply_tool_result(run, result, name, 1)
    strategy.diagnosis(run, action)
    planning.record(run, action, result, workspace=files)


def written(run, files):
    observe(run, files, "code.apply_patch", written_paths=["app.py"], modified_files=["app.py"])
    observe(run, files, "code.create_file", path=NEW, modified_files=[NEW])


@pytest.mark.parametrize(
    "drift",
    [
        "none",
        "unrelated",
        "source",
        "test",
        "criteria",
        "depends",
        "failed",
        "targeted",
        "no_receipt",
    ],
)
def test_plan_rebind_only_matching_writes(drift):
    run = state()
    files = {"app.py": "new", NEW: "test"}
    written(run, files)
    observe(run, files, "test.run", args={"target": "tests"} if drift == "targeted" else {})
    assert NEW in planning.outstanding(run)
    run = DevPilotState.model_validate_json(run.model_dump_json())
    plan = make_plan(NEW)
    if drift == "source":
        files["app.py"] = "other"
    if drift == "test":
        files[NEW] = "other"
    if drift == "unrelated":
        files["extra.py"] = "other"
    if drift == "criteria":
        plan.steps[1].criteria = [1, 2]
    if drift == "depends":
        plan.steps[1].depends_on = []
    if drift == "failed":
        observe(run, files, "test.run", error="failed")
    if drift == "no_receipt":
        run.observations.pop(1)
    planning.install(run, plan, 3, workspace=files)
    if drift == "source":
        assert run.progress.writes == {}
    if drift in {"criteria", "test", "depends", "no_receipt"}:
        assert run.progress.writes == {1: 1}
    if drift == "none":
        assert run.progress.writes == {1: 1, 2: 2}
        assert run.progress.suite_step == 3 and not planning.outstanding(run)
        planning.install(run, plan, 3, workspace=files)
        assert not planning.outstanding(run)
        observe(run, files, "code.apply_patch", written_paths=["app.py"])
    assert run.progress.suite_step is None


def test_out_of_order_creation_never_unlocks_plan():
    run = state()
    files = {"app.py": "new", NEW: "test"}
    observe(run, files, "code.create_file", path=NEW)
    observe(run, files, "code.apply_patch", written_paths=["app.py"])
    planning.install(run, make_plan(NEW), 3, workspace=files)
    assert run.progress.writes == {1: 2}


@pytest.mark.parametrize("revise_first", [True, False])
async def test_real_graph_revised_test_path_and_verification(tmp_path, revise_first):
    base = tmp_path / "base"
    flow._setup_baseline(base)

    def submit(plan):
        return LLMResponse(decision=AgentDecision(plan_update=plan), model="fake")

    revision = submit(make_plan(NEW))
    test = flow._resp_action("test.run")
    runner = flow._make_runner(
        [
            flow._resp_action("repo.read_file", path="app.py"),
            submit(make_plan()),
            flow._resp_action("code.apply_patch", patch=flow.PATCH_MODIFY_APP),
            flow._resp_action(
                "code.create_file", path=NEW, content="def test_new():\n    assert 1+1==2\n"
            ),
            *([revision, test] if revise_first else [test, revision]),
            revision,
            flow._resp_finish(),
        ],
        RuntimeConfig(max_steps=20),
        base,
        tmp_path,
    )
    outcome = await runner.run(flow._make_task())
    assert outcome.status == "completed", outcome.error
    assert outcome.verification["success"]
    assert sum(o.name == "test.run" for o in outcome.observations) == 1
    assert next(o for o in outcome.observations if o.name == "plan_update").data[
        "protected_targets"
    ] == ["test_pass.py"]
    events = flow._read_trace_events(Path(runner.sandbox.runs_root) / outcome.run_id)
    assert any(e["event"] == "verifier_result" for e in events)


def test_benchmark_baseline_retries_and_post_edit_failure():
    run = state()
    run.task.id = "DEV-002"
    run.task.metadata.clear()
    call = decision("test.run", target=".")
    report = {"errors": [{"type": "AssertionError"}]}
    for edited in (False, True):
        if edited:
            written(run, {"app.py": "new", NEW: "test"})
            assert not strategy.before_dispatch(run, call)
        observe(run, {}, "test.run", error="failed", args={"target": "."}, test_failure=report)
        feedback = strategy.before_dispatch(run, call)
        if edited:
            assert feedback["reason"] == "unchanged_failure"
        else:
            assert feedback is None


def test_read_stall_and_patch_recovery():
    run = state()
    observe(
        run,
        {},
        "code.apply_patch",
        error="error: patch failed: tests/test_added.py:15",
        args={"patch": "bad"},
    )
    assert strategy.before_dispatch(run, decision("code.apply_patch", patch="bad"))
    assert "10-27" in strategy.repair_instruction(run)
    for i in (10, 25, 30):
        observe(
            run, {}, "repo.read_file", path=NEW, start_line=i, end_line=i + 10, content="excerpt"
        )
    run = DevPilotState.model_validate_json(run.model_dump_json())
    call = decision("repo.read_file", path=NEW, start_line=5)
    feedback = strategy.before_dispatch(run, call)
    assert feedback["reason"] == "read_loop" and "15" in feedback["message"]
    assert "Rebuild" in ContextBuilder(RuntimeConfig(), ToolRegistry()).build(run, "")[-1].content
    assert not strategy.before_dispatch(run, decision("code.apply_patch", patch="smaller"))
    engine = ExecutionSteps()
    engine.state_manager = StateManager(RuntimeConfig())
    for _ in range(2):
        engine.plan_feedback_step(run, call, feedback)
    with pytest.raises(GuardrailViolation, match="read_loop"):
        engine.plan_feedback_step(run, call, feedback)


def test_read_streak_allows_truncation_and_resets_on_write():
    run = state()
    written(run, {"app.py": "new", NEW: "test"})
    for i in range(1, 7):
        observe(
            run,
            {},
            "repo.read_file",
            path="a.py",
            start_line=i,
            end_line=i + 100,
            content="abc\n" * 800,
        )
    data = run.observations[-1].data
    resume = strategy.read_resume(data)
    assert f"start_line={resume}" in ContextBuilder(
        RuntimeConfig(), ToolRegistry()
    )._format_observation_data(run.observations[-1])
    assert not strategy.before_dispatch(
        run, decision("repo.read_file", path="a.py", start_line=resume)
    )
    call = decision("repo.read_file", path="x.py")
    assert strategy.before_dispatch(run, call)["reason"] == "read_loop"
    observe(run, {}, "code.apply_patch", written_paths=["app.py"])
    assert not strategy.before_dispatch(run, call)


@pytest.mark.parametrize(
    "case,followup",
    [
        (4, "是否需要分页或排序？"),
        (6, "sort 不是 amount_desc 时保持默认排序还是其他方式？"),
        (10, "是否需要测试来覆盖重复取消？"),
    ],
)
def test_compatible_followup_keeps_confirmed_scope(case, followup, monkeypatch, tmp_path):
    corpus = Path(__file__).resolve().parents[2] / "scripts/s5_cases.json"
    first, reply = json.loads(corpus.read_text(encoding="utf-8"))["clarify"][case - 1]
    messages = [
        {"role": "user", "content": first},
        {"role": "assistant", "content": "请补充具体规则"},
        {"role": "user", "content": reply},
    ]
    intent = "bugfix" if case == 10 else "feature"
    asked = IntentResult(intent=intent, goal=first, questions=[followup])
    confirmed = IntentResult(
        intent=intent,
        goal=first,
        draft=TaskDraft(title=first, description=reply, acceptance_criteria=[reply]),
    )
    calls = []

    def fake(cfg, prompt, *args):
        calls.append(cfg.max_llm_requests)
        return asked if len(calls) == 1 else confirmed

    monkeypatch.setattr(intake, "request_json", fake)
    settings = Settings(_env_file=None, base_repo=str(tmp_path))
    result = intake.intake(settings, messages, [], classify_only=True)
    assert result["status"] == "draft" and calls == [settings.max_llm_requests, 1]
    assert result["result"]["draft"]["acceptance_criteria"] == [reply]
    assert not result["result"]["questions"]
    assert followup in result["result"]["draft"]["assumptions"][-1]


def test_optional_recheck_fails_closed(tmp_path, monkeypatch):
    question = "需不需要分页？"
    asked = IntentResult(intent="feature", goal="scope", questions=[question])

    def fake(cfg, *_):
        if cfg.max_llm_requests == 1:
            raise intake.IntakeError("bad reply")
        return asked

    monkeypatch.setattr(intake, "request_json", fake)
    settings = Settings(_env_file=None, base_repo=str(tmp_path), max_llm_requests=3)
    messages = [
        {"role": "user", "content": "增加查询"},
        {"role": "assistant", "content": "范围？"},
        {"role": "user", "content": "原有查询保持不变"},
    ]
    turn = intake.intake(settings, messages, [], classify_only=True)
    assert turn["status"] == "clarify" and turn["result"]["questions"] == [question]


@pytest.mark.parametrize(
    "question,limit",
    [
        ("是否允许删除？是否需要分页？", 5),
        ("需要哪些权限？默认规则是什么？", 5),
        ("是否需要分页？", 1),
        ("金额上限是多少？", 3),
    ],
)
def test_keep_blocking_questions(question, limit, tmp_path, monkeypatch):
    answers = iter([IntentResult(intent="feature", goal="scope", questions=[question])])
    monkeypatch.setattr(intake, "request_json", lambda *_: next(answers))
    settings = Settings(_env_file=None, base_repo=str(tmp_path), max_llm_requests=limit)
    messages = [
        {"role": "user", "content": "增加规则"},
        {"role": "assistant", "content": "范围？"},
        {"role": "user", "content": "其他行为保持不变"},
    ]
    turn = intake.intake(settings, messages, [], classify_only=True)
    assert turn["status"] == "clarify" and not turn["result"]["draft"]


def test_code_review_searches_local_sources_before_asking(monkeypatch):
    cfg = Settings(_env_file=None, base_repo=str(packaged_baseline()))
    question = "只读审查订单支付的先检查后更新是否有并发风险，引用具体代码。"
    monkeypatch.setattr(
        intake,
        "request_json",
        lambda *_: IntentResult(
            intent="review", goal=question, questions=["请提供订单支付相关代码"]
        ),
    )

    def answer(cfg, prompt, payload, *_):
        sources = payload["source"]
        assert any("status !=" in s for s in sources["app/services/order_service.py"])
        assert any(
            "order.status = new_status" in s
            for s in sources["app/repositories/order_repository.py"]
        )
        return Answer(
            answer="存在并发风险", citations=[{"path": "app/services/order_service.py", "line": 96}]
        )

    monkeypatch.setattr(readonly, "request_json", answer)
    r = intake.intake(cfg, [{"role": "user", "content": question}], [])
    assert r["status"] == "answer" and r["read_only"] and r["answer"]["citations"]
    assert not r["result"]["draft"]


def test_stock_call_chain_preserves_real_line_numbers():
    cfg = Settings(_env_file=None, base_repo=str(packaged_baseline()))
    files = readonly._sources(cfg, "只读说明商品库存在哪个时点扣减，引用代码。")
    assert len(json.dumps(files, ensure_ascii=False)) <= 16000
    service = files["app/services/order_service.py"]
    assert any("57:" in s and "order_repo.create" in s for s in service)
    assert any("67:" in s and "product_repo.update_stock" in s for s in service)
    assert any("self.db.commit()" in s for s in files["app/repositories/product_repository.py"])


def test_sparse_citation_rejects_gaps(tmp_path, monkeypatch):
    source = tmp_path / "pricing.py"
    source.write_text("# filler\n" * 1200 + "def verify_price():\n    return 42\n")
    cfg = Settings(_env_file=None, base_repo=str(tmp_path), max_context_chars=4200)
    citation = [100, 1202]

    def answer(cfg, prompt, payload, *_):
        lines = payload["source"]["pricing.py"]
        assert not any(row.startswith("100:") for row in lines)
        return Answer(answer="42", citations=[{"path": "pricing.py", "line": citation.pop(0)}])

    monkeypatch.setattr(readonly, "request_json", answer)
    assert not readonly.answer_question(cfg, "verify_price", [])["citations"]
    assert readonly.answer_question(cfg, "verify_price", [])["citations"]
