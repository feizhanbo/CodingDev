import json
import runpy
from pathlib import Path

import pytest

compare_module = runpy.run_path(
    str(Path(__file__).resolve().parents[3] / "scripts" / "compare_skills.py")
)
plan = compare_module["plan"]
compare = compare_module["compare"]


def test_empty_and_duplicate(tmp_path):
    assert len(plan(False)) == 72
    manifest = {"pilot": True, "runs": plan(True)}
    assert compare(manifest, tmp_path)["auto"]["counts"]["UNRUN"] == 3
    manifest["runs"][0] = manifest["runs"][1]
    with pytest.raises(ValueError, match="duplicate"):
        compare(manifest, tmp_path)


def sample(root, slot, model="m", baseline="x"):
    folder = root / slot["mode"]
    folder.mkdir()

    def save(name, obj):
        (folder / name).write_text(json.dumps(obj))

    mode = slot["mode"]
    skill = dict(
        injections=1,
        characters=10,
        denials=0,
        reductions=0,
        binding_sha256=mode,
        binding=dict(
            options=dict(mode=mode),
            selection=dict(name=None, reason=mode),
            policy_version=1,
            max_chars=50,
            catalog_sha256="sha",
        ),
    )
    base = dict(run_id=mode, skill=skill)
    slot["path"] = mode + "/eval_result.json"
    save(
        "eval_result.json",
        dict(
            **base,
            issue_id=slot["issue"],
            evaluation_mode="capability",
            evaluation_status="FAIL",
            agent_status="failed",
            token_usage=10,
            llm_requests=1,
            avg_steps=1,
            avg_test_retries=0,
            runtime_duration_ms=1,
            acceptance_coverage=[],
        ),
    )
    save(
        "checkpoint.json",
        dict(
            **base,
            identity="runtime",
            purpose="evaluation",
            state=dict(task=dict(id=slot["issue"])),
        ),
    )
    save("result.json", dict(**base, task_id=slot["issue"], observations=[], status="failed"))
    (folder / "trusted").mkdir()
    save("trusted/manifest.json", dict(files={"file": baseline}))
    save("llm-requests.json", [dict(model=model)])


@pytest.mark.parametrize("change", [{}, {"model": "other"}, {"baseline": "different"}])
def test_pairing(tmp_path, change):
    manifest = {"pilot": True, "runs": plan(True)}
    sample(tmp_path, manifest["runs"][0])
    sample(tmp_path, manifest["runs"][1], **change)
    if change:
        with pytest.raises(ValueError, match="Mismatch"):
            compare(manifest, tmp_path)
    else:
        assert compare(manifest, tmp_path)["manual"]["paired"]["FAIL → FAIL"] == 1


def test_release_gates():
    recommend = compare_module["recommendation"]
    manifest = {"pilot": False, "runs": plan(False)}
    rows = manifest["runs"]
    for row in rows:
        row["status"] = "FAIL"
    summary = {
        "auto": dict(
            counts={"PASS": 2}, planned=24, paired_usage_count=24, median_token_growth=0.1
        ),
        "off": dict(counts={"PASS": 0}),
    }
    rows[2]["status"] = rows[5]["status"] = "PASS"
    assert "人工复核" in recommend(manifest, summary)
    summary["auto"]["paired_usage_count"] = 23
    assert "用量不可比" in recommend(manifest, summary)
    rows[6]["status"] = "PASS"
    rows[8]["status"] = "PASS"
    summary["auto"]["counts"]["PASS"] = 3
    summary["off"]["counts"]["PASS"] = 1
    rows[6]["status"], rows[9]["status"] = "FAIL", "PASS"
    assert "整题退化" in recommend(manifest, summary)
    rows[9]["status"] = "UNRUN"
    assert "未运行" in recommend(manifest, summary)
