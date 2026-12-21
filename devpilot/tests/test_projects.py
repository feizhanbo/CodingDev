"""Offline acceptance tests for project-bound threads."""

import json
import os
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from devpilot.application import intake
from devpilot.domain.intent import IntentResult, TaskDraft
from devpilot.settings import Settings
from devpilot.web import server

BASE = "/api/conversations"


@pytest.fixture
def projects(tmp_path, monkeypatch):
    for name in ("first", "second"):
        root = tmp_path / name
        root.mkdir()
        (root / f"{name}.py").write_text("x=1\n")
    registry = tmp_path / "projects.json"
    registry.write_text(json.dumps([dict(root="second", name="库存", test_python=sys.executable)]))
    cfg = Settings(
        _env_file=None,
        api_key="offline",
        nl_enabled=True,
        runs_root=str(tmp_path / "runs"),
        workspace_root=str(tmp_path / "ws"),
        base_repo=str(tmp_path / "first"),
        projects_file=str(registry),
    )

    def classify(settings, prompt, history, *args):
        title = history[-1]["content"]
        return IntentResult(
            intent="feature",
            goal=title,
            draft=TaskDraft(title=title, description=title, acceptance_criteria=["新增测试"]),
        )

    monkeypatch.setattr(intake, "request_json", classify)
    return cfg


def test_registry_and_history(projects, monkeypatch):
    client = TestClient(server.create_app(projects))
    info = client.get("/api/environment").json()["projects"]
    assert [i["name"] for i in info] == ["first", "库存"]
    assert str(Path(projects.runs_root).parent) not in str(info)
    a, b = [i["id"] for i in info]
    data = dict(key="z" * 32, message="任务")
    assert client.post(BASE, json={**data, "project": "0" * 64}).status_code == 409
    assert client.post(BASE, json={**data, "base_repo": "other"}).status_code == 422
    c = client.post(BASE, json={**data, "project": b}).json()
    url = BASE + "/" + c["id"]
    assert c["project"] == b
    assert client.post(BASE, json={**data, "project": a}).status_code == 409
    assert not client.get(BASE).json()
    assert client.get(BASE, params={"project": b}).json()[0]["id"] == c["id"]
    assert (Path(projects.runs_root) / "versions" / c["head"] / "second.py").is_file()
    old = TestClient(server.create_app(projects.model_copy(update={"projects_file": None})))
    assert old.post(url + "/execute", json=dict(revision=1, key="y" * 32)).status_code == 409
    envs = []

    def spawn(*args, **kwargs):
        envs.append(kwargs["env"])
        return SimpleNamespace(pid=os.getpid())

    monkeypatch.setattr(server.subprocess, "Popen", spawn)
    monkeypatch.setattr(server.subprocess, "run", lambda *a, **k: SimpleNamespace(stdout="test"))
    j = client.post(url + "/execute", json=dict(revision=1, key="y" * 32)).json()
    assert j["task"]["metadata"]["project_name"] == "库存"
    assert Path(envs[0]["DEVPILOT_BASE_REPO"]).name == "second"
    assert envs[0]["DEVPILOT_TEST_PYTHON"] == sys.executable


@pytest.mark.parametrize("bad", ["first", "ws", "second/sub"])
def test_registry_overlap(projects, tmp_path, bad):
    (tmp_path / bad).mkdir(exist_ok=True)
    path = Path(projects.projects_file)
    rows = json.loads(path.read_text())
    rows.append(dict(name="bad", root=bad, test_python=sys.executable))
    path.write_text(json.dumps(rows))
    with pytest.raises(ValueError, match="重叠"):
        server.create_app(projects)


def test_source_change_requires_current_confirmation(projects, monkeypatch):
    client = TestClient(server.create_app(projects))
    c = client.post(BASE, json=dict(key="a" * 32, message="任务")).json()
    url = BASE + "/" + c["id"]
    root = Path(projects.base_repo)
    (root / ".env").write_text("not shared")
    assert client.get(url + "/source").json()["changed"] == 0
    (root / "first.py").write_text("x=2\n")
    check = client.get(url + "/source").json()
    assert check["paths"] == ["first.py"]
    payload = dict(revision=1, key="e" * 32)
    assert client.post(url + "/execute", json=payload).status_code == 409
    (root / "more.py").write_text("y=1\n")
    payload["acknowledge_source"] = check["digest"]
    assert client.post(url + "/execute", json=payload).status_code == 409
    payload["acknowledge_source"] = client.get(url + "/source").json()["digest"]
    monkeypatch.setattr(
        server.subprocess, "Popen", lambda *a, **k: SimpleNamespace(pid=os.getpid())
    )
    monkeypatch.setattr(server.subprocess, "run", lambda *a, **k: SimpleNamespace(stdout="test"))
    job = client.post(url + "/execute", json=payload).json()
    assert job["task"]["metadata"]["base_snapshot"] == c["head"]
    assert client.post(url + "/execute", json=payload).json()["job_id"] == job["job_id"]


def test_preflight_never_imports_project_code(projects):
    root = Path(projects.base_repo)
    (root / "test_danger.py").write_text("raise AssertionError('must not be collected')")
    client = TestClient(server.create_app(projects))
    a, b = client.get("/api/environment").json()["projects"]

    def check(project):
        return client.post("/api/projects/" + project["id"] + "/check").json()

    assert not check(a)["issues"]
    assert check(b)["tests"] == 0 and check(b)["issues"]
    assert client.post("/api/projects/unregistered/check").status_code == 404
    assert not client.get("/api/jobs").json()


@pytest.mark.parametrize("change", ["rename", "remove", "endpoint"])
def test_waiting_job_after_restart(projects, monkeypatch, change):
    client = TestClient(server.create_app(projects))
    key = client.get("/api/environment").json()["projects"][1]["id"]
    c = client.post(BASE, json=dict(project=key, key="b" * 32, message="补充测试")).json()
    with monkeypatch.context() as busy:
        busy.setattr(server, "available", lambda *args: 0)
        job = client.post(
            f"{BASE}/{c['id']}/execute", json=dict(revision=1, key="j" * 32)
        ).json()
    assert job["status"] == "waiting"
    if change == "remove":
        projects = projects.model_copy(update={"projects_file": None})
    elif change == "endpoint":
        projects = projects.model_copy(update={"base_url": "https://changed.invalid"})
    else:
        path = Path(projects.projects_file)
        rows = json.loads(path.read_text())
        rows[0]["name"] = "新名称"
        path.write_text(json.dumps(rows))
    launches = []

    def spawn(*args, **kwargs):
        launches.append(Path(kwargs["env"]["DEVPILOT_BASE_REPO"]).name)
        return SimpleNamespace(pid=os.getpid())

    monkeypatch.setattr(server.subprocess, "Popen", spawn)
    monkeypatch.setattr(server.subprocess, "run", lambda *a, **k: SimpleNamespace(stdout="test"))
    with TestClient(server.create_app(projects)) as restarted:
        deadline = time.monotonic() + 6
        while time.monotonic() < deadline:
            result = restarted.get("/api/jobs/" + job["job_id"]).json()
            if launches or result["status"] == "failed":
                break
            time.sleep(0.1)
    if change == "rename":
        assert launches == ["second"]
    else:
        assert not launches
        assert result["status"] == "failed" and "项目已移除" in result["error"]
