"""Offline coverage for intake, independent of the execution model."""

import os
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from devpilot.application import intake
from devpilot.domain.intent import IntentResult, TaskDraft
from devpilot.llm.intent import IntakeError
from devpilot.settings import Settings
from devpilot.verification.evidence import validate_write
from devpilot.web.server import create_app

DRAFT = TaskDraft(title="筛选", description="按金额查询", acceptance_criteria=["上下限均包含"])
WRITE = IntentResult(goal="筛选", intent="feature", draft=DRAFT)
KEY = "a" * 32
BASE = "/api/conversations"


@pytest.fixture
def client(tmp_path, monkeypatch):
    settings = Settings(
        _env_file=None,
        api_key="private-value",
        nl_enabled=True,
        runs_root=str(tmp_path / "runs"),
        base_repo=str(tmp_path),
    )
    monkeypatch.setattr(intake, "request_json", lambda *args: WRITE)
    return TestClient(create_app(settings))


def create(client, text="增加金额筛选"):
    r = client.post(BASE, json={"message": text, "key": KEY})
    assert r.status_code == 200
    return r.json()


def test_disabled(tmp_path):
    app = create_app(Settings(_env_file=None, runs_root=str(tmp_path), nl_enabled=False))
    assert TestClient(app).post(BASE, json={}).status_code == 404


@pytest.mark.parametrize(
    "intent", ["review", "diagnose", "explain", "unsupported", "unclear", "bad"]
)
def test_invalid_draft(intent):
    with pytest.raises(ValidationError):
        IntentResult(intent=intent, goal="x", draft=DRAFT)


def test_clarify_edit_submit_once(client, monkeypatch):
    answers = iter([IntentResult(intent="unclear", goal="?", questions=["范围？"]), WRITE])
    monkeypatch.setattr(intake, "request_json", lambda *args: next(answers))
    c = create(client, "改一下")
    url = BASE + "/" + c["id"]
    assert create(client, "改一下") == c
    assert client.post(url + "/execute", json={"revision": 1, "key": KEY}).status_code == 409
    c = client.post(url + "/messages", json={"message": "按金额查询", "revision": 1}).json()
    assert c["status"] == "draft" and len(c["messages"]) == 4
    assert client.get(url).json() == c
    d = DRAFT.model_dump()
    d["title"] = "修改后"
    assert client.patch(url + "/draft", json={"revision": 2, "draft": d}).status_code == 200
    assert client.post(url + "/execute", json={"revision": 2, "key": KEY}).status_code == 409
    calls = []

    def launch(*args, **kwargs):
        calls.append(args)
        return SimpleNamespace(pid=os.getpid())

    monkeypatch.setattr("devpilot.web.server.subprocess.Popen", launch)
    monkeypatch.setattr(
        "devpilot.web.server.subprocess.run", lambda *a, **kw: SimpleNamespace(stdout="abc")
    )
    payload = {"revision": 3, "key": KEY}
    j = client.post(url + "/execute", json=payload).json()
    assert j["task"]["title"] == "修改后" and j["task"]["id"].startswith("CUSTOM-")
    assert j["task"]["metadata"]["conversation_id"] == c["id"]
    assert client.post(url + "/execute", json=payload).json()["job_id"] == j["job_id"]
    assert len(calls) == 1
    assert client.post(url + "/messages", json={"revision": 3, "message": "new"}).status_code == 409


def test_read_only_overrides_draft(client, monkeypatch):
    monkeypatch.setattr(
        intake, "answer_question", lambda *args: {"answer": "依据不足", "citations": []}
    )
    c = create(client, "只解释，不要修改 private-value")
    assert c["status"] == "answer" and "private-value" not in str(c)
    assert (
        client.post(BASE + "/" + c["id"] + "/execute", json={"revision": 1, "key": KEY}).status_code
        == 409
    )
    assert not client.get("/api/jobs").json()


def test_failed_turn_invalidates_draft(client, monkeypatch):
    c = create(client)
    url = BASE + "/" + c["id"]

    def fail(*args):
        raise IntakeError("bad response")

    monkeypatch.setattr(intake, "request_json", fail)
    r = client.post(url + "/messages", json={"revision": 1, "message": "change"}).json()
    assert r["status"] == "error" and r["result"] is None
    assert client.post(url + "/execute", json={"revision": 2, "key": KEY}).status_code == 409


@pytest.mark.parametrize(
    "path", ["app/test_main.py", "tests/conftest.py", "tests/../app/test_x.py"]
)
def test_test_only(tmp_path, path):
    with pytest.raises(PermissionError):
        validate_write(tmp_path, path, None, True)
    validate_write(tmp_path, "tests/test_new.py", None, True)


def test_read_only_rejects_unseen_citation(tmp_path, monkeypatch):
    from devpilot.application import readonly
    from devpilot.domain.intent import Answer

    (tmp_path / "app").mkdir()
    (tmp_path / "app/main.py").write_text("value = 1\n")
    (tmp_path / ".env").write_text("DO_NOT_SEND")
    settings = Settings(_env_file=None, base_repo=str(tmp_path))

    def respond(settings, prompt, payload, schema, metrics):
        assert list(payload["source"]) == ["app/main.py"]
        return Answer(answer="unsupported", citations=[{"path": "app/main.py", "line": 99}])

    monkeypatch.setattr(readonly, "request_json", respond)
    result = readonly.answer_question(settings, "explain", [])
    assert not result["citations"]
    assert "不足" in result["answer"]


def test_clarifications_are_bounded(client, monkeypatch):
    monkeypatch.setattr(
        intake,
        "request_json",
        lambda *args: IntentResult(intent="unclear", goal="?", questions=["范围？"]),
    )
    c = create(client)
    url = BASE + "/" + c["id"] + "/messages"
    for rev in range(1, 4):
        c = client.post(url, json={"message": "继续", "revision": rev}).json()
    assert c["status"] == "manual"
    assert client.post(url, json={"message": "继续", "revision": 4}).status_code == 409


def test_provider_retries_invalid_schema(monkeypatch):
    from contextlib import nullcontext

    from devpilot.llm import intent

    calls = []

    def invalid(**kwargs):
        calls.append(kwargs)
        return SimpleNamespace(
            usage=None, choices=[SimpleNamespace(message=SimpleNamespace(content="{}"))]
        )

    fake = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=invalid)))
    monkeypatch.setattr(intent.openai, "OpenAI", lambda **kwargs: nullcontext(fake))
    records = []
    with pytest.raises(IntakeError):
        intent.request_json(
            Settings(_env_file=None, max_llm_requests=3), "test", [], IntentResult, records
        )
    assert len(calls) == len(records) == 3
    assert all(x["status"] == "ValidationError" for x in records)


def test_retry_message_is_deterministic_and_bounded():
    from devpilot.llm.base import LLMMessage
    from devpilot.runtime.shared.steps import ExecutionSteps

    steps = ExecutionSteps()
    steps.context_builder = SimpleNamespace(max_context_chars=500, reserved_chars=10)
    original = [LLMMessage(role="user", content="hello")]
    assert steps._attempt_messages(original, 1) == original
    retry = steps._attempt_messages(original, 2)
    assert retry == steps._attempt_messages(original, 2)
    assert retry != original and retry != steps._attempt_messages(original, 3)
    steps.context_builder.max_context_chars = 16
    assert steps._attempt_messages(original, 2) == original


@pytest.mark.parametrize("text", ["新增接口测试覆盖所有范围", "必须新增测试", "Add unit tests"])
def test_explicit_test_requirement(text):
    from devpilot.verification.verifier import requires_tests

    assert requires_tests(text)
    assert not requires_tests("无需新增测试")
    assert not requires_tests("Do not add tests")


def test_scenario_not_certified_by_existence_of_tests():
    from devpilot.domain.task import DevelopmentTask
    from devpilot.verification.verifier import coverage_for

    task = DevelopmentTask(
        id="CUSTOM-1234",
        title="test",
        description="",
        acceptance_criteria=["新增测试", "新增接口测试覆盖上下限"],
    )
    results = coverage_for(task, [{"name": "required_new_tests", "passed": True}])
    assert [r["status"] for r in results] == ["verified", "uncovered"]
