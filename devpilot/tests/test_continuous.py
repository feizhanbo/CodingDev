"""Exercise real graph, tools, verification and persistence without provider traffic."""

import json
import os
import shutil
import sys
from io import BytesIO
from types import SimpleNamespace
from zipfile import ZipFile

import pytest
from fastapi.testclient import TestClient

from devpilot.application import bootstrap, intake
from devpilot.application.runtime import ApplicationRuntime
from devpilot.domain.decision import AgentDecision, FinishIntent, ToolAction
from devpilot.domain.intent import IntentResult, TaskDraft
from devpilot.llm.base import LLMResponse
from devpilot.llm.fake import FakeLLMClient
from devpilot.settings import Settings
from devpilot.web import server, worker
from devpilot.workspace.versions import Versions

URL = "/api/conversations"


@pytest.fixture
def setup(tmp_path, monkeypatch):
    repo = tmp_path / "project"
    shutil.copytree(bootstrap.smoke_repository(), repo)
    cfg = Settings(
        _env_file=None,
        api_key="local-offline",
        nl_enabled=True,
        base_repo=str(repo),
        runs_root=str(tmp_path / "runs"),
        workspace_root=str(tmp_path / "workspaces"),
        test_python=sys.executable,
    )

    def classify(settings, prompt, history, *args):
        title = history[-1]["content"]
        return IntentResult(
            intent="feature",
            goal=title,
            draft=TaskDraft(title=title, description=title, acceptance_criteria=[title]),
        )

    monkeypatch.setattr(intake, "request_json", classify)
    monkeypatch.setattr(worker, "workbench_settings", lambda: cfg)
    monkeypatch.setattr(
        worker, "create_runtime", lambda **kw: ApplicationRuntime(**{**kw, "fake": True})
    )
    return cfg


def launch(client, url, c, monkeypatch):
    with monkeypatch.context() as patch:
        patch.setattr(server.subprocess, "Popen", lambda *a, **k: SimpleNamespace(pid=os.getpid()))
        patch.setattr(server.subprocess, "run", lambda *a, **k: SimpleNamespace(stdout="rev"))
        response = client.post(
            url + "/execute",
            json=dict(key="launch_key_unique_" + str(c["revision"]), revision=c["revision"]),
        )
    assert response.status_code == 202, response.text
    return response.json()


def create(client, key="a"):
    response = client.post(URL, json=dict(key=key * 32, message="修复加法"))
    assert response.status_code == 200, response.text
    c = response.json()
    return c, URL + "/" + c["id"]


async def test_two_deliveries_across_restart(setup, monkeypatch, tmp_path):
    cfg = setup
    client = TestClient(server.create_app(cfg))
    c, url = create(client)
    versions = Versions(cfg)
    first = None
    for i in range(2):
        if i:
            client = TestClient(server.create_app(cfg))
            assert client.get(URL + "?q=加法").json()[0]["id"] == c["id"]
            assert client.get(url).json() == c
            c = client.post(
                url + "/messages", json=dict(message="补充负数测试", revision=c["revision"])
            ).json()
            actions = [
                ToolAction(tool="repo.read_file", arguments={"path": "calculator.py"}),
                ToolAction(
                    tool="code.create_file",
                    arguments={
                        "path": "tests/test_neg.py",
                        "content": "from calculator import add\ndef test(): assert add(-1,2)==1\n",
                    },
                ),
                ToolAction(tool="test.run", arguments={}),
            ]
            replies = [LLMResponse(model="fake", decision=AgentDecision(action=a)) for a in actions]
            replies.append(
                LLMResponse(
                    model="fake",
                    decision=AgentDecision(finish=FinishIntent(summary="test", risk="low")),
                )
            )
            monkeypatch.setattr(
                bootstrap, "create_fake_client", lambda seq=replies: FakeLLMClient(seq)
            )
        job = launch(client, url, c, monkeypatch)
        if i:
            assert job["task"]["metadata"]["base_snapshot"] == first
            assert "修复加法" in job["task"]["metadata"]["memory"]
        jid = job["job_id"]
        await worker.execute(tmp_path / "runs" / "web-jobs" / (jid + ".json"), job["launch_id"])
        outcome = client.get("/api/jobs/" + jid).json()
        assert outcome["status"] == "completed", outcome.get("error")
        body = dict(job_id=jid, revision=c["revision"], accept=True)
        assert client.post(url + "/review", json=body).status_code == 409
        report = tmp_path / "runs" / outcome["run_id"] / "result.json"
        original = report.read_bytes()
        report.write_bytes(original + b" ")
        assert client.post(url + "/review", json={**body, "checked": [0]}).status_code == 409
        report.write_bytes(original)
        assert client.post(
            url + "/review", json={**body, "checked": [0], "criterion_notes": ["x", "y"]}
        ).status_code == 409
        response = client.post(
            url + "/review",
            json={**body, "checked": [0], "criterion_notes": ["核验 local-offline"]},
        )
        assert response.status_code == 200, response.text
        c = response.json()
        if not i:
            first = c["head"]
        assert client.post(url + "/review", json={**body, "checked": [0]}).status_code == 409
        assert len(c["history"]) == i + 1
    assert (versions.open(c["head"]) / "tests/test_neg.py").exists()
    assert (versions.open(first) / "tests/test_addition_edges.py").exists()
    assert b"calculator.py" in client.get(url + "/export/1?cumulative=true").content
    assert b"calculator.py" not in client.get(url + "/export/1").content
    with ZipFile(BytesIO(client.get(url + "/export/1?bundle=true").content)) as bundle:
        manifest = json.loads(bundle.read("manifest.json"))
        assert manifest["accepted"]["snapshot"] == c["head"]
        assert manifest["coverage"][0]["human_checked"]
        assert manifest["coverage"][0]["criterion"] == manifest["accepted"]["criteria"][0]
        assert manifest["accepted"]["criterion_notes"] == ["核验 [REDACTED]"]
        assert "tests/test_neg.py" in manifest["files"]
        assert all(row["passed"] for row in manifest["checks"])
        assert bundle.read("incremental.patch") == client.get(url + "/export/1").content
        assert b"calculator.py" in bundle.read("cumulative.patch")
    assert not (versions.project / "tests/test_neg.py").exists()
    rollback = client.post(url + "/restart", json=dict(revision=c["revision"], index=0)).json()
    assert rollback["head"] == first
    from devpilot.application.threads import accepted_memory

    assert "补充负数" not in accepted_memory(rollback)
    assert "修复加法" in accepted_memory(rollback)
    assert client.get(url + "/export/1").is_success


def test_queue_and_decline(setup, monkeypatch):
    client = TestClient(server.create_app(setup))
    c, a = create(client)
    first = launch(client, a, c, monkeypatch)
    d, b = create(client, "b")
    second = launch(client, b, d, monkeypatch)
    assert first["status"] == "queued" and second["status"] == "waiting"
    assert client.post("/api/jobs/" + second["job_id"] + "/cancel").json()["status"] == "cancelled"
    response = client.post(
        b + "/review", json=dict(job_id=second["job_id"], revision=1, accept=False)
    )
    c = response.json()
    assert c["head"] == c["initial"]
    assert c["history"][0]["accepted"] is False
    assert (
        client.patch(b, json=dict(title="库存", revision=c["revision"], archived=True)).status_code
        == 200
    )
    assert len(client.get(URL).json()) == 1
    assert client.get(URL + "?archived=true").json()[0]["title"] == "库存"


def test_vault_refuses_drift(setup):
    server.create_app(setup)
    versions = Versions(setup)
    head = versions.freeze(versions.project)
    (versions.open(head) / "calculator.py").write_text("changed")
    with pytest.raises(ValueError):
        versions.open(head)


def test_migrate_json_once_and_keep_original(setup):
    from pathlib import Path

    from devpilot.persistence.threads import ThreadStore

    root = Path(setup.runs_root)
    old = root / "conversations"
    old.mkdir(parents=True)
    cid = "d" * 32
    data = dict(
        id=cid,
        revision=2,
        messages=[dict(role="user", content="之前的需求")],
        turns=1,
        clarifications=0,
        metrics=[],
        status="submitted",
        job_id="e" * 32,
    )
    path = old / (cid + ".json")
    path.write_text(json.dumps(data))
    (old / ("f" * 32 + ".json")).write_text("{")
    store = ThreadStore(root)
    report = store.migrate(True)
    assert not store.get(cid) and report["missing_jobs"] == [cid] and report["invalid"]
    client = TestClient(server.create_app(setup))
    assert client.get(URL + "/" + cid).json()["legacy"]
    assert store.migrate()["existing"] == [cid]
    assert json.loads(path.read_text()) == data


def test_lock_conflict_and_read_only_survive_restart(setup, monkeypatch):
    from pathlib import Path

    from devpilot.storage import RunLock

    monkeypatch.setattr(intake, "answer_question", lambda *a: dict(answer="ok", citations=[]))
    client = TestClient(server.create_app(setup))
    c = client.post(URL, json=dict(message="仅限只读", key="c" * 32)).json()
    url = URL + "/" + c["id"]
    with RunLock(Path(setup.runs_root) / "conversations" / (c["id"] + ".lock")):
        assert client.post(url + "/restart", json=dict(revision=1)).status_code == 409
    assert client.post(url + "/restart", json=dict(revision=1)).is_success
    r = client.post(url + "/messages", json=dict(message="写个功能", revision=2))
    assert r.json()["status"] == "answer"
    assert client.post(url + "/execute", json=dict(revision=3, key="b" * 32)).status_code == 409
    assert client.get(url + "/messages?offset=1&limit=1").json()["total"] == 5


async def test_cancel_before_worker_starts(setup, monkeypatch, tmp_path):
    client = TestClient(server.create_app(setup))
    c, url = create(client)
    j = launch(client, url, c, monkeypatch)
    path = "/api/jobs/" + j["job_id"]
    assert client.post(path + "/cancel").json()["status"] == "cancelling"
    await worker.execute(tmp_path / "runs" / "web-jobs" / (j["job_id"] + ".json"), j["launch_id"])
    assert client.get(path).json()["status"] == "cancelled"
    assert (
        client.post(
            url + "/review", json=dict(revision=1, accept=True, checked=[0], job_id=j["job_id"])
        ).status_code
        == 409
    )


def test_cross_project_and_conflicting_confirmation(setup, monkeypatch, tmp_path):
    client = TestClient(server.create_app(setup))
    c, url = create(client)
    other = TestClient(server.create_app(setup.model_copy(update={"base_repo": str(tmp_path)})))
    assert other.post(url + "/execute", json=dict(revision=1, key="e" * 32)).status_code == 409
    j = launch(client, url, c, monkeypatch)
    assert (
        client.post(url + "/execute", json=dict(revision=2, key="launch_key_unique_1")).status_code
        == 409
    )
    assert client.get(url).json()["job_id"] == j["job_id"]


def test_byte_exact_export_with_autocrlf(setup, monkeypatch):
    from pathlib import Path

    from devpilot.workspace import versions

    env = versions.process_environment()
    env.update(GIT_CONFIG_COUNT="1", GIT_CONFIG_KEY_0="core.autocrlf", GIT_CONFIG_VALUE_0="true")
    monkeypatch.setattr(versions, "process_environment", lambda: env)
    store = Versions(setup)
    repo = Path(setup.base_repo)
    Path(setup.runs_root).mkdir(exist_ok=True)
    mixed = repo / "混合.txt"
    mixed.write_bytes(b"one\r\ntwo\n")
    base = store.freeze(repo)
    mixed.write_bytes(b"one\ntwo\r\n")
    (repo / "empty.txt").touch()
    (repo / "binary.bin").write_bytes(b"\x00\xff")
    second = store.freeze(repo)
    mixed.unlink()
    final = store.freeze(repo)
    assert b"GIT binary patch" in store.export(base, second)
    assert b"deleted file" in store.export(second, final)
    assert b"empty.txt" in store.export(base, final)
    (store.open(final) / "empty.txt").write_bytes(b"changed")
    with pytest.raises(ValueError, match="版本已变化"):
        store.export(base, final)
