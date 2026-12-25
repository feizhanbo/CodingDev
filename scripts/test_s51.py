"""Offline tests. Use the clean candidate checkout and interpreter."""

import asyncio
import json

import pytest
import s51


def ci():
    return {
        "headSha": s51.REV,
        "conclusion": "success",
        "jobs": [
            {
                "name": f"checks ({os}-latest)",
                "conclusion": "success",
                "status": "completed",
            }
            for os in ("windows", "ubuntu")
        ],
    }


def test_plan():
    plan = s51.manifest()
    phases = plan["phases"]
    assert [len(phases[k]["planned"]) for k in ("pilot", "formal", "diagnostic")] == [
        7,
        115,
        4,
    ]
    assert phases["diagnostic"]["planned"] == list(s51.DIAGNOSTICS)
    assert not any(name.startswith("DEV-") for name in phases["formal"]["planned"])
    assert sum(p["input_limit"] for p in phases.values()) == 1800000
    assert sum(p["output_limit"] for p in phases.values()) == 300000


@pytest.mark.parametrize("bad", ["wrong_sha", "missing", "failed"])
def test_ci(bad):
    proof = ci()
    s51.check_ci(proof)
    if bad == "wrong_sha":
        proof["headSha"] = "0" * 40
    elif bad == "missing":
        proof["jobs"].pop()
    else:
        proof["jobs"][0]["conclusion"] = "failure"
    with pytest.raises(ValueError):
        s51.check_ci(proof)


def test_admission(tmp_path, monkeypatch):
    plan = s51.manifest()
    (tmp_path / "plan.json").write_text(json.dumps(plan))
    monkeypatch.setenv("DEVPILOT_API_KEY", "synthetic")
    monkeypatch.setenv("DEVPILOT_MODEL", s51.MODEL)
    monkeypatch.setenv("DEVPILOT_BASE_URL", "https://api.deepseek.com")

    async def fake(folder, cfg, meter):
        assert cfg.skill_mode == "off" and cfg.max_llm_requests == 12
        for name in meter.data["planned"]:
            meter.data["rows"].append({"sample": name, "status": "PASS", "calls": []})
            meter.admit([], 4096)
            meter.settle(3, 2, 1)

    monkeypatch.setattr(s51, "run_pilot", fake)
    asyncio.run(s51.launch(tmp_path, "pilot", ci(), plan))
    ledger = json.loads((tmp_path / "ledger.json").read_bytes())
    assert ledger["requests"] == 7
    with pytest.raises(FileExistsError):
        asyncio.run(s51.launch(tmp_path, "pilot", ci(), plan))
    for k, v in (
        ("stop", "limit"),
        ("input_limit", 9999999),
        ("input_tokens", 0),
        ("phase", "formal"),
        ("revision", "old"),
        ("requests", 8),
    ):
        with pytest.raises(ValueError):
            s51.validate({**ledger, k: v}, plan, "pilot", complete=True)
    ledger["rows"][0]["calls"][0].pop("outputs")
    with pytest.raises(ValueError):
        s51.validate(ledger, plan, "pilot", complete=True)


def test_progress_denominators():
    from s51_report import metrics

    read = {
        "name": "repo.read_file",
        "source": "tool",
        "success": True,
        "data": {"path": "a.py", "content": "a"},
    }
    plan = {
        "name": "guardrail_feedback",
        "source": "runtime",
        "success": False,
        "data": {"reason": "invalid_plan"},
    }
    test = {"name": "test.run", "source": "tool", "success": True}
    write = {
        "name": "code.create_file",
        "source": "tool",
        "success": True,
        "data": {"path": "tests/test_new.py"},
    }
    obs = [
        plan,
        read,
        read,
        {**test, "step_id": 4},
        {**test, "step_id": 5},
        write,
        read,
        {**test, "step_id": 8},
    ]
    result = metrics(
        obs,
        {
            4: {"target": "tests"},
            5: {"target": "tests", "extra_args": ["-q"]},
            8: {"target": "tests"},
        },
    )
    assert result["tools"] == 7 and result["effective"] == 5
    assert (
        result["repeated_reads"]
        == result["repeated_green"]
        == result["plan_errors"]
        == 1
    )
    assert result["productive_step_pct"] == 62.5


def test_write_before_target_revision():
    from s51_report import plan_signals

    obs = [
        {
            "name": "code.create_file",
            "success": True,
            "step_id": 5,
            "data": {"path": "tests/test_x.py"},
        }
    ]

    def progress(revision, step, path, suite):
        return {
            "event": "plan_progress",
            "step": step,
            "data": {
                "revision": revision,
                "suite_step": suite,
                "steps": [{"target": path, "write_step": None}],
            },
        }

    first = progress(1, 3, "tests/test_x.py", None)
    assert plan_signals(obs, [first])["written_but_uncredited_files"] == 0
    events = [
        first,
        progress(2, 9, "tests/test_x.py", 9),
        progress(3, 9, "tests/test_x.py", None),
    ]
    assert plan_signals(obs, events) == {
        "written_but_uncredited_files": 1,
        "suite_resets_on_revision": 1,
    }
