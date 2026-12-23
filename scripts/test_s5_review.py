"""No network required. Run with the candidate's DevPilot interpreter."""

import json
from types import SimpleNamespace

import pytest
from s5_formal import suite
from s5_pilot import Ledger


def ledger(path):
    cfg = SimpleNamespace(model="offline", llm_backend="openai")
    meter = Ledger(path, cfg)
    meter.data["rows"].append({"calls": []})
    return meter


@pytest.mark.parametrize("key", ["input_limit", "output_limit"])
def test_independent_limits(tmp_path, key):
    meter = ledger(tmp_path)
    meter.data[key] = 1
    with pytest.raises(RuntimeError, match="limit"):
        meter.admit([{"content": "test"}], 4096)
    assert meter.data["requests"] == 0


def test_unsettled(tmp_path):
    meter = ledger(tmp_path)
    meter.admit([], 20)
    with pytest.raises(RuntimeError, match="unsettled"):
        meter.admit([], 20)
    stored = json.loads(meter.path.read_bytes())
    assert stored["stop"] == "unsettled" and stored["requests"] == 1


def test_invalid_usage(tmp_path):
    meter = ledger(tmp_path)
    meter.admit([], 20)
    with pytest.raises(RuntimeError, match="unknown_usage"):
        meter.settle(7, 6, None)
    assert meter.pending


def test_retry_charged(tmp_path):
    meter = ledger(tmp_path)
    meter.data["output_limit"] = 21
    for _ in range(2):
        meter.admit([], 10)
        meter.settle(13, 3, 10)
    with pytest.raises(RuntimeError, match="limit"):
        meter.admit([], 10)
    assert meter.data["input_tokens"] == 6 and meter.data["output_tokens"] == 20
    assert meter.data["requests"] == 2


def test_samples():
    intake = suite(False)
    full = suite(True)
    assert full[:115] == intake and len(full) == 139
    assert len({r[0] for r in full}) == 139
    assert sum(r[1] == "classify" for r in full) == 90
    assert sum(r[1] == "conversation" and r[2] == "clarify" for r in full) == 10
    assert sum(r[1] == "benchmark" for r in full) == 24


def test_review_denominators(tmp_path):
    import hashlib

    from s5_score import CASES, REV, catalog, digest, samples, score

    base = dict(
        model="offline",
        skill="off",
        backend="openai",
        revision=REV,
        dataset=digest(catalog()),
        requests=0,
        input_tokens=0,
        output_tokens=0,
    )
    pilot = [dict(sample=name, calls=[]) for name, *_ in samples("preflight", catalog())]
    (tmp_path / "ledger.json").write_text(json.dumps(dict(**base, rows=pilot)))
    pending = score(tmp_path, {})
    assert pending["classification"] == "NOT_EVALUATED" and len(pending["rows"]) == 139
    rows = []
    reviews = {}
    for name, kind, *_ in suite(True):
        row = dict(sample=name, status="PASS", calls=[])
        if kind == "conversation":
            row["status"] = "NOT_EVALUATED"
            reviews[name] = "PASS"
        if kind == "benchmark":
            row.update(
                run_id=f"run_{len(rows):08x}", candidate="a" * 64, visible="PASS", hidden="PASS"
            )
        rows.append(row)
    folder = tmp_path / "formal"
    folder.mkdir()

    def write():
        data = dict(**base, rows=rows, cases=hashlib.sha256(CASES.read_bytes()).hexdigest())
        (folder / "ledger.json").write_text(json.dumps(data))

    write()
    result = score(tmp_path, reviews)
    assert all(
        result[k] == "PASS"
        for k in ("classification", "questions", "clarification", "benchmark_ability")
    )
    assert result["decision"] == "HOLD"
    for r in rows[:3]:
        r["status"] = "FAIL"
    for r in rows:
        if r["sample"] == "DEV-001.2":
            r["status"] = "FAIL"
    write()
    reviews.update(
        {"clarify-review-1": "FAIL", "clarify-review-2": "FAIL", "explain-review-1": "FAIL"}
    )
    result = score(tmp_path, reviews)
    assert result["questions"] == "PASS" and result["clarification"] == "FAIL"
    assert result["classification"] == "FAIL" and result["benchmark_ability"] == "FAIL"
    rows[-1]["run_id"] = rows[-2]["run_id"]
    write()
    with pytest.raises(ValueError, match="Repeated run"):
        score(tmp_path, reviews)


def test_rejected_retry_preserves_limit(tmp_path):
    meter = ledger(tmp_path)
    meter.data["input_limit"] = 2047
    for _ in range(3):
        with pytest.raises(RuntimeError, match="limit"):
            meter.admit([], 4096)
    stored = json.loads(meter.path.read_bytes())
    assert stored["stop"] == "limit" and stored["requests"] == 0
    assert not stored["rows"][-1]["calls"]
