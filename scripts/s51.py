"""S5.1. Freeze offline, then run separately authorized single-use phases from a clean candidate."""

import argparse
import asyncio
import hashlib
import json
import subprocess
import sys
from pathlib import Path

from devpilot.evals.batches import catalog, digest, samples
from devpilot.evals.benchmark import packaged_baseline
from devpilot.settings import Settings
from devpilot.storage import RunLock
from s5_formal import CASES, run_rows, suite
from s5_pilot import Ledger, run_pilot

REV = "ff4a9a2df051121a87cd34f5f12d5a498f280387"
DATASET = "d27fe0b2d6671e3ada2c3f3565e8fd0ff362464f458782c7eb20c47804b1c5a9"
CORPUS = "a69b03fc9b32d3552ae1433a28b13b3c18fd8ab93534b58e13501e8e3f5eb2db"
MODEL = "deepseek-v4-flash"
DIAGNOSTICS = ("DEV-001", "DEV-002", "DEV-004", "DEV-005")
# No transfers between phases. These are ceilings, never authorization.
LIMITS = {
    "pilot": (300000, 50000),
    "formal": (500000, 100000),
    "diagnostic": (1000000, 150000),
}


def rows(phase):
    if phase == "formal":
        return suite(
            False
        )  # intake only, never includes the 24 official benchmark runs
    if phase == "diagnostic":
        return [r for r in samples("benchmark", catalog()) if r[0] in DIAGNOSTICS]
    if phase != "pilot":
        raise ValueError("Unknown phase")
    return samples("preflight", catalog())


def manifest():
    root = Path.cwd().resolve()
    if (
        subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip() != REV
        or subprocess.check_output(
            ["git", "status", "--porcelain", "--untracked-files=all"]
        )
        or Path(sys.prefix).resolve() != root / "devpilot/.venv"
        or root not in packaged_baseline().resolve().parents
        or digest(catalog()) != DATASET
        or hashlib.sha256(CASES.read_bytes()).hexdigest() != CORPUS
    ):
        raise ValueError("Dirty or wrong candidate, interpreter or dataset")
    return {
        "revision": REV,
        "dataset": DATASET,
        "cases": CORPUS,
        "model": MODEL,
        "backend": "langchain",
        "temperature": 0,
        "skill": "off",
        "worker_slots": 1,
        "max_steps": 30,
        "max_tokens": 4096,
        "max_context_chars": 30000,
        "max_llm_requests": 90,
        "max_run_seconds": 1800,
        "tools": {
            name: hashlib.sha256(
                Path(__file__).with_name(name).read_bytes()
            ).hexdigest()
            for name in ("s51.py", "s5_formal.py", "s5_pilot.py", "s5_score.py")
        },
        "phases": {
            k: {
                "planned": [r[0] for r in rows(k)],
                "input_limit": v[0],
                "output_limit": v[1],
                "requests": 30 if k == "pilot" else 360,
                "seconds": 900 if k == "pilot" else 7200,
                "max_llm_requests": 12 if k == "pilot" else 90,
                "max_run_seconds": 600 if k == "pilot" else 1800,
            }
            for k, v in LIMITS.items()
        },
    }


def check_ci(ci):
    jobs = {
        j["name"]
        for j in ci["jobs"]
        if j["conclusion"] == "success" and j["status"] == "completed"
    }
    if (
        ci["headSha"] != REV
        or ci["conclusion"] != "success"
        or not {"checks (ubuntu-latest)", "checks (windows-latest)"} <= jobs
    ):
        raise ValueError("Need both successful jobs on the frozen SHA")


def validate(ledger, plan, phase, *, complete=False):
    spec = plan["phases"][phase]
    if (
        any(
            ledger.get(k) != plan[k]
            for k in ("revision", "model", "backend", "dataset", "cases", "skill")
        )
        or ledger.get("plan") != digest(plan)
        or ledger.get("phase") != phase
    ):
        raise ValueError("Ledger binding mismatch")
    names = [r["sample"] for r in ledger["rows"]]
    if names != spec["planned"][: len(names)] or ledger["planned"] != spec["planned"]:
        raise ValueError("Unexpected samples")
    if complete and (
        ledger["stop"]
        or names != spec["planned"]
        or any(
            r["status"] not in {"PASS", "FAIL", "NOT_EVALUATED"} or not r["calls"]
            for r in ledger["rows"]
        )
    ):
        raise ValueError("Phase incomplete")
    calls = [c for row in ledger["rows"] for c in row["calls"]]
    if ledger["requests"] != len(calls) or len(calls) > spec["requests"]:
        raise ValueError("Request mismatch")
    for key in ("input", "output"):
        values = [c.get(key + "s") for c in calls]
        limit = spec[key + "_limit"]
        if (
            any(type(v) is not int or v < 0 for v in values)
            or sum(values) != ledger[key + "_tokens"]
            or sum(values) > limit
            or ledger[key + "_limit"] != limit
        ):
            raise ValueError("Unknown or inconsistent usage")


async def launch(root, phase, ci, plan):
    if json.loads((root / "plan.json").read_bytes()) != plan:
        raise ValueError("Frozen plan changed")
    check_ci(ci)
    if phase != "pilot":
        validate(
            json.loads((root / "ledger.json").read_bytes()),
            plan,
            "pilot",
            complete=True,
        )
        for other in ("formal", "diagnostic"):
            if other != phase and (root / other).exists():
                validate(
                    json.loads((root / other / "ledger.json").read_bytes()),
                    plan,
                    other,
                    complete=True,
                )
    folder = root if phase == "pilot" else root / phase
    spec = plan["phases"][phase]
    cfg = Settings(
        _env_file=None,
        skill_mode="off",
        skill_name=None,
        worker_slots=1,
        temperature=0,
        llm_backend="langchain",
        max_tokens=4096,
        max_context_chars=30000,
        max_steps=30,
        max_llm_requests=spec["max_llm_requests"],
        max_run_seconds=spec["max_run_seconds"],
        base_repo=str(packaged_baseline()),
        runs_root=str(folder / "runs"),
        workspace_root=str(folder / "ws"),
        test_python=str(Path.cwd() / "shopflow-order-service/.venv/bin/python")
        if phase != "pilot"
        else sys.executable,
    )
    if (
        not cfg.api_key
        or cfg.model != MODEL
        or (cfg.base_url or "").rstrip("/")
        not in {"https://api.deepseek.com", "https://api.deepseek.com/v1"}
    ):
        raise ValueError("Wrong provider configuration")
    # A crashed or interrupted phase cannot be started a second time.
    if phase != "pilot":
        folder.mkdir(mode=0o700)
    if (folder / "ledger.json").exists():
        raise FileExistsError("Ledger exists")
    (folder / "runs").mkdir(mode=0o700)
    meter = Ledger(
        folder,
        cfg,
        revision=REV,
        limits=LIMITS[phase],
        requests=spec["requests"],
        seconds=spec["seconds"],
    )
    meter.data.update(
        phase=phase,
        cases=CORPUS,
        planned=spec["planned"],
        plan=digest(plan),
        temperature=cfg.temperature,
        max_llm_requests=cfg.max_llm_requests,
        max_tokens=cfg.max_tokens,
    )
    meter.save()
    if phase == "pilot":
        await run_pilot(folder, cfg, meter)
    else:
        await run_rows(cfg, meter, rows(phase))
    validate(meter.data, plan, phase, complete=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("phase", choices=["freeze", *LIMITS])
    parser.add_argument("directory", type=Path)
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--ci", type=Path)
    args = parser.parse_args()
    folder = args.directory.resolve()
    if folder.is_relative_to(Path.cwd()):
        parser.error("Keep private evidence outside the candidate")
    plan = manifest()
    if args.phase == "freeze":
        folder.mkdir(mode=0o700)
        (folder / "plan.json").write_text(json.dumps(plan, indent=2) + "\n")
        print("Offline plan", digest(plan))
    elif not args.live or not args.ci:
        parser.error("Live phase requires explicit --live and --ci FILE")
    else:
        with RunLock(folder / "phase.lock"):
            asyncio.run(
                launch(folder, args.phase, json.loads(args.ci.read_bytes()), plan)
            )
