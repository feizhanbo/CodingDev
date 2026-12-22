"""Offline tests for accounting, resume and redacted workbench reports."""

import json
from dataclasses import replace
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from devpilot.cli import app
from devpilot.evals import batches as b
from devpilot.llm import meter
from devpilot.settings import Settings
from devpilot.storage import LockBusy, RunLock
from devpilot.web.server import create_app

LIMITS = b.Limits(100, 1000000, 5000000, 600, 1, 2)


@pytest.fixture
def cfg(tmp_path):
    return Settings(
        _env_file=None,
        runs_root=str(tmp_path / "runs"),
        api_key="private-key",
        model="local",
        workspace_root=str(tmp_path / "ws"),
    )


async def controlled(settings, suite, sample):
    meter.admit([{"content": "hello"}], 10)
    meter.settle(15, 10, 5)
    return dict(status="PASS", run_id="run_" + b.digest(sample)[:8])


def plan(cfg, **limits):
    return b.make_plan(cfg, "benchmark", "abcdef1", replace(LIMITS, **limits))


def test_catalog(cfg):
    data = b.catalog()
    assert len(data["dynamic"]) == 5
    assert len(b.samples("intent", data)) == 90
    assert len(b.samples("preflight", data)) == 7
    assert len(b.make_plan(cfg, "benchmark", "abcdef1", LIMITS, 3)["rows"]) == 24
    with pytest.raises(ValueError):
        b.location(cfg.runs_root, "../oops")
    assert (
        CliRunner().invoke(app, ["batch", "run", "bad", "abcdef1", "--suite", "intent"]).exit_code
    )


async def test_resume_report_and_api(cfg, monkeypatch):
    p = plan(cfg)
    first = await b.execute(cfg, p, "a", controlled, limit=1)
    assert first["counts"]["PENDING"] == 7
    with pytest.raises(ValueError, match="already"):
        await b.execute(cfg, p, "a", controlled)
    with pytest.raises(ValueError, match="changed"):
        await b.execute(cfg, plan(cfg, requests=2), "a", controlled, resume=True)
    path = b.location(cfg.runs_root, "a")
    with RunLock(path.with_suffix(".lock")), pytest.raises(LockBusy):
        await b.execute(cfg, p, "a", controlled, resume=True)
    final = await b.execute(cfg, p, "a", controlled, resume=True)
    assert final["requests"] == 8 and final["micro_usd"] == 160
    assert final["rows"][0] == first["rows"][0]
    assert final == await b.execute(cfg, p, "a", controlled, resume=True)
    assert "private-key" not in path.read_text(encoding="utf8")
    client = TestClient(create_app(cfg))
    api = client.get("/api/evaluations")
    assert api.json() == [dict(id="a", **final)]
    assert "prompt" not in api.text
    assert client.post("/api/evaluations").status_code in (404, 405)
    monkeypatch.setenv("DEVPILOT_RUNS_ROOT", cfg.runs_root)
    assert json.loads(CliRunner().invoke(app, ["batch", "show", "a"]).stdout) == final
    path.write_text('{"state":{},"state":{}}', encoding="utf8")
    assert b.dashboard(cfg.runs_root) == [dict(id="a", error="invalid_batch")]
    with pytest.raises(ValueError):
        await b.execute(cfg, p, "a", controlled, resume=True)


@pytest.mark.parametrize("field", ["requests", "tokens", "micro_usd", "seconds"])
async def test_stop(cfg, field, monkeypatch):
    now = [100.0]
    monkeypatch.setattr(b, "time", SimpleNamespace(time=lambda: now[0], monotonic=lambda: now[0]))

    async def call(*args):
        r = await controlled(*args)
        now[0] += 2
        return r

    r = await b.execute(cfg, plan(cfg, **{field: 1}), "limits", call)
    assert r["stop"] == ("time" if field == "seconds" else field)
    assert r["requests"] == (1 if field in ("requests", "seconds") else 0)
    assert r["counts"]["PENDING"] >= 7


async def test_unknown_and_interruption(cfg):
    async def failed(*args):
        meter.admit([], 10)
        raise RuntimeError("private-key")

    r = await b.execute(cfg, plan(cfg), "failed", failed)
    assert r["micro_usd"] is None and r["requests"] == 1
    assert r["stop"] == "unknown_usage" and "private-key" not in str(r)
    assert r == await b.execute(cfg, plan(cfg), "failed", controlled, resume=True)

    async def crash(*args):
        meter.admit([], 1)
        raise SystemExit()

    with pytest.raises(SystemExit):
        await b.execute(cfg, plan(cfg), "crash", crash)
    with pytest.raises(ValueError, match="Interrupted"):
        await b.execute(cfg, plan(cfg), "crash", controlled, resume=True)
    assert meter.active_meter.get() is None


async def test_retry_charged_and_limited_before_dispatch(cfg, monkeypatch):
    from openai.resources.chat.completions import Completions

    calls = []

    def create(*args, **kwargs):
        calls.append(kwargs)
        return SimpleNamespace(
            usage=SimpleNamespace(total_tokens=3, prompt_tokens=2, completion_tokens=1),
            choices=[SimpleNamespace(message=SimpleNamespace(content="{}"))],
        )

    monkeypatch.setattr(Completions, "create", create)
    p = b.make_plan(cfg, "intent", "abcd123", replace(LIMITS, requests=1))
    report = await b.execute(cfg, p, "intent", b.run_sample)
    assert len(calls) == 1 and report["stop"] == "requests"
    assert report["requests"] == 1 and report["micro_usd"] == 4


async def test_projected_cost_and_duplicate_run(cfg):
    pilot = b.make_plan(cfg, "preflight", "abcdef1", LIMITS)
    r = await b.execute(cfg, pilot, "pilot", controlled)
    assert r["projections"]["classify"] == dict(
        observed=5, planned=90, low_micro_usd=1800, high_micro_usd=1800
    )
    assert r["input_tokens"] == 70 and r["output_tokens"] == 35

    async def repeated(*args):
        return dict(status="PASS", run_id="run_55555555")

    result = await b.execute(cfg, plan(cfg), "dupe", repeated)
    assert result["stop"] == "duplicate_run"
    assert result["counts"]["PASS"] == result["counts"]["ERROR"] == 1


async def test_missing_provider_usage_stops_retries(cfg):
    async def lost(*args):
        meter.admit([], 5)
        meter.settle(None, None, None)

    r = await b.execute(cfg, plan(cfg), "lost", lost)
    assert r["unknown"] and r["micro_usd"] is None and r["counts"]["PENDING"] == 7
