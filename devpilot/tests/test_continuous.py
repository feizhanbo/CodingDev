"""Exercise real graph, tools, verification and persistence without provider traffic."""

import json
import os
import shutil
import subprocess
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
from devpilot.persistence.maintenance import maintain
from devpilot.persistence.threads import ThreadStore
from devpilot.security import process_environment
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


def crash_process(cfg, jid, action):
    # Exit without running any Python context manager or SQLite cleanup.
    code = """
import os, sys, psutil
from contextlib import contextmanager
from devpilot.settings import Settings
from devpilot.application.threads import Threads
from devpilot.persistence.threads import ThreadStore

root, project, jid, action = sys.argv[1:]
service = Threads(Settings(_env_file=None, runs_root=root, base_repo=project))
job = service.store.job(jid)
if action == "claim":
    job.update(status="running", pid=os.getpid(), process_started=psutil.Process().create_time())
    if service.store.claim(job):
        os._exit(71)
else:
    thread = service.store.get(job["task"]["metadata"]["conversation_id"])
    transaction = ThreadStore.transaction
    @contextmanager
    def before_commit(store):
        with transaction(store) as db:
            yield db
            if db.total_changes:
                os._exit(71)
    ThreadStore.transaction = before_commit
    service.review(thread, job, True, [0], "")
"""
    child = subprocess.run(
        [sys.executable, "-c", code, cfg.runs_root, cfg.base_repo, jid, action],
        env=process_environment(),
        timeout=60,
    )
    assert child.returncode == 71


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
        assert (
            client.post(
                url + "/review", json={**body, "checked": [0], "criterion_notes": ["x", "y"]}
            ).status_code
            == 409
        )
        if not i:
            import errno

            ready = client.get(url).json()
            review = {**body, "checked": [0]}
            with monkeypatch.context() as patch:

                def full(*args):
                    raise OSError(errno.ENOSPC, "disk full")

                patch.setattr(Versions, "freeze", full)
                assert client.post(url + "/review", json=review).status_code == 409
            assert client.get(url).json() == ready
            crash_process(cfg, jid, "accept")
            client = TestClient(server.create_app(cfg))
            assert client.get(url).json() == ready
            versions.open(ready["head"])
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
    backup, restored = tmp_path / "backup", tmp_path / "restored"
    maintain("backup", versions.runs, backup)
    maintain("restore", backup, restored)
    reopened = TestClient(server.create_app(cfg.model_copy(update={"runs_root": str(restored)})))
    assert reopened.get(url).json() == rollback
    assert reopened.get(url + "/export/1?bundle=true").is_success
    with pytest.raises(ValueError, match="referenced"):
        maintain("clean", restored, digest=c["head"])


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
    preview = maintain("preflight", root)
    assert not (root / "workbench.sqlite3").exists()
    store = ThreadStore(root)
    report = store.migrate(True)
    assert report == preview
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


def test_long_thread_drift_retry_and_lost_worker(setup, monkeypatch):
    client = TestClient(server.create_app(setup))
    c, url = create(client)
    for i in range(9):
        response = client.post(
            url + "/messages", json=dict(message=f"追加需求{i}", revision=c["revision"])
        )
        assert response.is_success
        c = response.json()
    assert c["turns"] == 10 and c["status"] == "draft"
    store = ThreadStore(setup.runs_root)
    repo = Versions(setup).project
    (repo / "new.py").write_text("x=1")
    body = dict(key="launch_key_unique_10", revision=10)
    assert client.post(url + "/execute", json=body).status_code == 409
    body["acknowledge_source"] = client.get(url + "/source").json()["digest"]
    (repo / "new.py").write_text("x=2")
    assert client.post(url + "/execute", json=body).status_code == 409
    assert not store.ids()
    body["acknowledge_source"] = client.get(url + "/source").json()["digest"]
    with monkeypatch.context() as patch:
        patch.setattr(server.subprocess, "Popen", lambda *a, **kw: SimpleNamespace(pid=os.getpid()))
        patch.setattr(server.subprocess, "run", lambda *a, **kw: SimpleNamespace(stdout="rev"))
        job = client.post(url + "/execute", json=body).json()
    jid = job["job_id"]
    assert client.post(url + "/execute", json=body).json()["job_id"] == jid
    crash_process(setup, jid, "claim")
    assert store.job(jid)["status"] == "running" and not store.claim(job)
    with pytest.raises(ValueError, match="outstanding"):
        maintain("clean", Versions(setup).runs)
    restarted = TestClient(server.create_app(setup))
    assert restarted.get("/api/jobs/" + jid).json()["status"] == "interrupted"
    assert restarted.post(url + "/execute", json=body).json()["job_id"] == jid
    assert store.ids() == [jid]
    original = restarted.get(url).json()
    assert original["head"] == c["initial"] and original["messages"] == c["messages"]


def test_branch_with_identical_content():
    from devpilot.application.threads import accepted_memory

    def entry(title, base, snapshot, parent):
        return dict(
            title=title,
            criteria=[],
            constraints=[title + "限制"],
            base=base,
            snapshot=snapshot,
            parent_index=parent,
        )

    history = [
        entry("第一版", "a", "b", None),
        entry("放弃", "b", "b", 0),
        entry("继续", "b", "c", 0),
    ]
    memory = accepted_memory(dict(history=history, head_index=2, head="c"))
    assert "第一版限制" in memory and "继续限制" in memory and "放弃" not in memory
    assert not accepted_memory(dict(history=history, head_index=-1, head="b"))


def test_maintenance_fails_closed(setup, tmp_path):
    client = TestClient(server.create_app(setup))
    c, _ = create(client)
    versions = Versions(setup)
    root = versions.runs
    (versions.project / "new.py").write_text("x=1")
    unused = versions.freeze(versions.project)
    assert maintain("clean", root) == {"unreferenced": [unused]}
    backup = tmp_path / "copy"
    maintain("backup", root, backup)
    with pytest.raises(ValueError, match="destination"):
        maintain("restore", backup, root)
    (backup / "runs" / "versions" / unused / "new.py").write_text("tampered")
    with pytest.raises(ValueError, match="mismatch"):
        maintain("restore", backup, tmp_path / "bad")
    assert not (tmp_path / "bad").exists()
    with pytest.raises(ValueError, match="referenced"):
        maintain("clean", root, digest=c["head"])
    legacy = root / "conversations" / ("f" * 32 + ".json")
    legacy.write_text("{")
    with pytest.raises(ValueError):
        maintain("clean", root, digest=unused)
    legacy.write_text(json.dumps({"head": unused}))
    with pytest.raises(ValueError, match="referenced"):
        maintain("clean", root, digest=unused)
    legacy.unlink()
    maintain("clean", root, digest=unused)
    assert not (versions.root / unused).exists()
    versions.open(c["head"])
