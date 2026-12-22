import os
import sys
from pathlib import Path

import psutil
import pytest
from fastapi.testclient import TestClient

from devpilot.settings import Settings
from devpilot.web.server import create_app, save


def target_python():
    root = Path(__file__).resolve().parents[2] / "shopflow-order-service/.venv"
    path = root / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")
    if not path.is_file():
        pytest.skip("ShopFlow environment is required for application probes")
    return str(path)


def client_for(tmp_path):
    settings = Settings(
        _env_file=None,
        api_key="",
        runs_root=str(tmp_path / "runs"),
        workspace_root=str(tmp_path / "workspaces"),
    )
    return TestClient(create_app(settings)), tmp_path / "runs" / "web-jobs"


def test_environment_and_validation(tmp_path):
    client, jobs = client_for(tmp_path)
    assert client.get("/api/environment").json()["configured"] is False
    assert client.get("/api/environment").json()["runtime"] == "LangGraph"
    assert len(client.get("/api/tasks").json()) == 8
    assert client.post("/api/jobs", json={"issue_id": "DEV-001"}).status_code == 400
    assert client.get("/api/jobs/invalid").status_code == 404
    assert client.get("/api/tasks", headers={"host": "evil.example"}).status_code == 403
    assert (
        client.post(
            "/api/jobs", json={"smoke": True}, headers={"origin": "https://evil.example"}
        ).status_code
        == 403
    )


def test_pending_job_without_run_id_and_admission(tmp_path):
    client, jobs = client_for(tmp_path)
    jid = "a" * 32
    save(
        jobs / (jid + ".json"),
        {
            "job_id": jid,
            "status": "queued",
            "pid": os.getpid(),
            "process_started": psutil.Process().create_time(),
            "created_at": "2026",
            "run_id": None,
        },
    )
    assert client.get("/api/jobs/" + jid).status_code == 200
    assert client.get("/api/jobs/" + jid + "/diff").json() == {"diff": ""}
    assert client.post("/api/jobs", json={"smoke": True}).status_code == 409


def test_dead_worker_and_partial_event(tmp_path):
    client, jobs = client_for(tmp_path)
    jid = "b" * 32
    save(
        jobs / (jid + ".json"),
        {
            "job_id": jid,
            "status": "running",
            "pid": os.getpid(),
            "process_started": 0,
            "created_at": "2026",
            "run_id": None,
        },
    )
    (jobs / (jid + ".events.jsonl")).write_text('{"event":"first"}\n{"event":', encoding="utf-8")
    assert client.get("/api/jobs/" + jid).json()["status"] == "interrupted"
    assert client.get("/api/jobs/" + jid + "/events").json() == {
        "events": [{"event": "first"}],
        "cursor": 1,
    }
    assert client.get("/api/jobs/" + jid + "/events?cursor=1").json()["events"] == []


def test_probe_rejects_defect_and_accepts_reference(tmp_path):
    from devpilot.evals.benchmark import apply_dataset_patch, packaged_baseline, prepare_task
    from devpilot.web.compare import probe

    repo = tmp_path / "before"
    prepare_task(packaged_baseline(), repo, "DEV-001")
    python = target_python()
    before = probe(repo, python, tmp_path / "before.json")
    assert [c["passed"] for c in before["cases"]] == [False, False, True]
    apply_dataset_patch(repo, "DEV-001", "reference")
    # Probe creates its own data; remove only the database from this pytest temp repo.
    (repo / "shopflow.db").unlink()
    after = probe(repo, python, tmp_path / "after.json")
    assert all(c["passed"] for c in after["cases"])


def test_legacy_provenance_and_trace(tmp_path):
    root = tmp_path / "runs" / "run_12345678"
    root.mkdir(parents=True)
    save(root / "result.json", {"status": "completed"})
    save(root / "state.json", {"task": {"id": "DEV-001", "title": "Old run"}})
    (root / "trace.jsonl").write_text('{"event":"run_completed"}\n', encoding="utf-8")
    client, _ = client_for(tmp_path)
    job = client.get("/api/jobs").json()[0]
    assert job["mode"] == "unknown"
    assert job["model"] == "未知（旧记录）"
    assert (
        client.get("/api/jobs/" + job["job_id"] + "/events").json()["events"][0]["event"]
        == "run_completed"
    )
    assert client.post("/api/jobs/" + job["job_id"] + "/compare").status_code == 400


def test_comparison_evidence_is_bound_and_original_unchanged(tmp_path):
    from devpilot.evals.benchmark import apply_dataset_patch, packaged_baseline, prepare_task
    from devpilot.web.compare import compare_run
    from devpilot.web.server import read_json

    run_id = "run_12345678"
    workspace = tmp_path / "workspaces" / run_id / "repo"
    prepare_task(packaged_baseline(), workspace, "DEV-001")
    apply_dataset_patch(workspace, "DEV-001", "reference")
    from devpilot.evals.acceptance import BINDINGS

    original = {
        "acceptance_coverage": [
            {"criterion": text, "status": "uncovered"}
            for text in [*BINDINGS["DEV-001"], "新增测试"]
        ]
    }
    output = tmp_path / "runs" / run_id
    output.mkdir(parents=True)
    save(output / "result.json", original)
    python = target_python()
    settings = Settings(
        _env_file=None,
        runs_root=str(tmp_path / "runs"),
        workspace_root=str(tmp_path / "workspaces"),
        test_python=python,
    )
    result = compare_run({"run_id": run_id}, settings)
    assert len(result["candidate_sha256"]) == 64
    assert [x["status"] for x in result["acceptance_coverage"]] == ["verified"] * 3 + ["uncovered"]
    assert read_json(output / "result.json") == original
    assert read_json(output / "comparison.json") == result
    assert not (workspace / "shopflow.db").exists()


@pytest.mark.parametrize("skill", [None, {"mode": "manual", "name": "bug-fix"}])
def test_api_worker_smoke_end_to_end(tmp_path, skill):
    import time

    client, _ = client_for(tmp_path)
    assert "bug-fix" in {s["name"] for s in client.get("/api/skills").json()}
    response = client.post("/api/jobs", json={"smoke": True, "skill": skill})
    assert response.status_code == 202
    jid = response.json()["job_id"]
    deadline = time.monotonic() + 90
    while time.monotonic() < deadline:
        job = client.get("/api/jobs/" + jid).json()
        if job["status"] not in {"queued", "running"}:
            break
        time.sleep(0.2)
    assert job["status"] == "completed", job.get("error")
    record = job["result"]["skill"]
    assert record["binding_sha256"] == job["binding_sha256"]
    assert record["binding"]["selection"]["name"] == (skill and skill["name"])
    assert bool(record["injections"]) == bool(skill)
    assert job["mode"] == "smoke"
    assert job["task"]["id"] == "SMOKE"
    assert job["result"]["status"] == "completed"
    assert "calculator.py" in client.get("/api/jobs/" + jid + "/diff").json()["diff"]
    events = client.get("/api/jobs/" + jid + "/events").json()["events"]
    assert any(e["event"] == "tool_result" and e["data"].get("success") is False for e in events)
    assert events[-1]["event"] == "run_completed"


@pytest.mark.asyncio
async def test_successful_evaluation_reason_is_not_error(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from devpilot.web import worker

    path = tmp_path / "job.json"
    save(path, {"pid": os.getpid(), "mode": "real", "task": {"id": "DEV-002"}})

    class SuccessfulEvaluator:
        def __init__(self, **kwargs):
            pass

        async def run_eval(self, *args, **kwargs):
            return SimpleNamespace(
                task_success=True, error=None, evaluation_reason="9 passed, 0 failed"
            )

    monkeypatch.setattr(worker, "EvalRunner", SuccessfulEvaluator)
    monkeypatch.setattr(worker, "workbench_settings", lambda: Settings(_env_file=None, api_key=""))
    await worker.execute(path)
    result = worker.read_json(path)
    assert result["status"] == "completed"
    assert result["error"] is None


def test_missing_baseline_does_not_verify_unchanged(tmp_path, monkeypatch):
    from devpilot.evals.acceptance import BINDINGS
    from devpilot.web.compare import compare_run

    rid = "run_12345678"
    (tmp_path / rid / "repo").mkdir(parents=True)
    settings = Settings(_env_file=None, runs_root=str(tmp_path), workspace_root=str(tmp_path))
    answers = iter([{"error": "TimeoutExpired"}, {"cases": [{"passed": True} for _ in range(3)]}])
    monkeypatch.setattr("devpilot.web.compare.probe", lambda *args: next(answers))
    task = {"acceptance_criteria": list(reversed(BINDINGS["DEV-001"]))}
    output = compare_run({"run_id": rid, "task": task}, settings)
    assert output["source"] == "diagnostic_workspace"
    assert output["acceptance_coverage"][0]["status"] == "uncovered"
    assert output["after"]["cases"][2]["passed"] is None


def test_interrupted_unsafe_resume_and_event_tail(tmp_path):
    client, jobs = client_for(tmp_path)
    jid = "c" * 32
    rid = "run_12345678"
    path = "/api/jobs/" + jid
    save(
        jobs / (jid + ".json"),
        {
            "job_id": jid,
            "status": "interrupted",
            "run_id": rid,
            "mode": "real",
            "task": {"id": "CUSTOM-X"},
        },
    )
    (jobs.parent / rid).mkdir()
    save(
        jobs.parent / rid / "checkpoint.json",
        {
            "run_id": rid,
            "purpose": "ordinary",
            "state": {"task": {"id": "CUSTOM-X"}},
            "stage": "tool_inflight",
        },
    )
    assert not client.get(path).json()["recovery"]["allowed"]
    assert client.post(path + "/resume").status_code == 409
    stream = jobs / (jid + ".events.jsonl")
    stream.write_bytes(b'{"n":1}\n{"n":')
    page = client.get(path + "/events?offset=0").json()
    assert page["events"] == [{"n": 1}]
    with stream.open("ab") as out:
        out.write(b"2}\n")
    assert client.get(path + "/events?offset=" + str(page["offset"])).json()["events"] == [{"n": 2}]


async def test_resume_api_dispatches_original_checkpoint(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from devpilot.web import worker
    from tests.runtime.test_recovery import interrupted_run
    from tests.runtime.test_runner import _make_runner, _make_task, _resp_finish

    task = _make_task()
    task.id = "CUSTOM-X"
    base, config, rid, checkpoint = await interrupted_run(tmp_path, task=task)
    settings = Settings(
        _env_file=None,
        runs_root=str(tmp_path / "runs"),
        workspace_root=str(tmp_path / "workspaces"),
        api_key="test-only",
    )
    client = TestClient(create_app(settings))
    jid = "d" * 32
    path = checkpoint.parent.parent / "web-jobs" / (jid + ".json")
    save(
        path,
        {
            "job_id": jid,
            "status": "interrupted",
            "run_id": rid,
            "mode": "real",
            "created_at": "2026",
            "task": task.model_dump(),
        },
    )
    url = "/api/jobs/" + jid
    assert client.get(url).json()["recovery"]["allowed"]
    with monkeypatch.context() as patch:
        patch.setattr(
            "devpilot.web.server.subprocess.Popen",
            lambda *a, **kw: SimpleNamespace(pid=os.getpid()),
        )
        assert client.post(url + "/resume").status_code == 202
        assert client.post(url + "/resume").status_code == 409
    runner = _make_runner([_resp_finish()], config, base, tmp_path)
    from devpilot.application.runtime import ApplicationRuntime

    runner_port = ApplicationRuntime(factory=lambda **options: runner, settings=settings)
    monkeypatch.setattr(worker, "create_runtime", lambda **kw: runner_port)
    monkeypatch.setattr(worker, "workbench_settings", lambda: settings)
    await worker.execute(path, worker.read_json(path)["launch_id"])
    job = client.get(url).json()
    assert job["status"] == "completed"
    assert job["run_id"] == rid
    assert job["result"]["budget"]["llm_requests"] == 3
    assert client.post(url + "/resume").status_code == 409


def test_compare_rejects_changed_verified_snapshot_before_probing(tmp_path, monkeypatch):
    from devpilot.verification.evidence import candidate_digest
    from devpilot.web.compare import compare_run

    rid = "run_12345678"
    root = tmp_path / rid / "verification-test"
    candidate = root / "b"
    candidate.mkdir(parents=True)
    code = candidate / "app.py"
    code.write_text("x = 1", encoding="utf-8")
    verification = {"evidence_ref": str(root), "candidate_sha256": candidate_digest(candidate)}
    save(root.parent / "result.json", {"status": "completed", "verification": verification})
    code.write_text("x = 2", encoding="utf-8")
    monkeypatch.setattr("devpilot.web.compare.probe", lambda *_: pytest.fail("Unverified code"))
    with pytest.raises(ValueError, match="候选快照已变化"):
        compare_run({"run_id": rid}, Settings(_env_file=None, runs_root=str(tmp_path)))


def test_explicit_python_overrides_shopflow_default(tmp_path, monkeypatch):
    from devpilot.web import server

    root = tmp_path / "devpilot"
    root.mkdir()
    monkeypatch.setattr(server, "ROOT", root)
    target = tmp_path / "shopflow-order-service/.venv"
    python = target / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")
    python.parent.mkdir(parents=True)
    python.touch()
    monkeypatch.delenv("DEVPILOT_TEST_PYTHON", raising=False)
    assert server.workbench_settings().test_python == str(python)
    monkeypatch.setenv("DEVPILOT_TEST_PYTHON", sys.executable)
    assert server.workbench_settings().test_python == sys.executable


def test_failed_run_diagnostic_diff(tmp_path):
    from devpilot.verification.evidence import capture_snapshot

    client, jobs = client_for(tmp_path)
    jid, rid = "e" * 32, "run_12345678"
    save(jobs / (jid + ".json"), {"job_id": jid, "status": "failed", "run_id": rid})
    repo = tmp_path / "workspaces" / rid / "repo"
    repo.mkdir(parents=True)
    source = repo / "app.py"
    source.write_text("x = 1\n")
    run = tmp_path / "runs" / rid
    capture_snapshot(repo, run)
    source.write_text("x = 2\n")
    url = f"/api/jobs/{jid}/diff"
    result = client.get(url).json()
    assert result["diagnostic"] and "+x = 2" in result["diff"]
    assert not (run / "final.diff").exists()
    (run / "final.diff").write_text("saved")
    assert client.get(url).json() == {"diff": "saved"}
