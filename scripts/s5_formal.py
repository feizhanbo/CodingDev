"""Single-slot candidate review. The pilot and formal phases share one allowance."""

import argparse
import asyncio
import hashlib
import json
import subprocess
import time
import uuid
from pathlib import Path

from devpilot.application.threads import Threads
from devpilot.evals.batches import catalog, digest, run_sample, samples
from devpilot.evals.benchmark import packaged_baseline
from devpilot.llm.meter import active_meter
from devpilot.settings import Settings
from devpilot.verification.evidence import candidate_digest
from s5_pilot import REV, Ledger

CASES = Path(__file__).with_name("s5_cases.json")


def suite(benchmark):
    data = catalog()
    extra = json.loads(CASES.read_bytes())
    rows = list(samples("intent", data))
    for label, group in extra.items():
        if len(group) != (10 if label == "clarify" else 5):
            raise ValueError("Incomplete review cases")
        for i, prompt in enumerate(group, 1):
            rows.append((f"{label}-review-{i}", "conversation", label, prompt))
    if benchmark:
        for i in range(1, 4):
            for name, kind, expected, prompt in samples("benchmark", data):
                rows.append((f"{name}.{i}", kind, expected, prompt))
    if len({r[0] for r in rows}) != len(rows):
        raise ValueError("Repeated ID")
    return rows


def conversation(cfg, expected, prompt):
    service = Threads(cfg)
    thread = dict(
        id=uuid.uuid4().hex, revision=0, messages=[], metrics=[], turns=0, clarifications=0
    )
    steps = []
    for message in prompt if expected == "clarify" else [prompt]:
        service.turn(thread, message)
        steps.append(thread["status"])
        if thread["status"] in {"error", "interrupted"}:
            raise RuntimeError("Conversation failed")
        if thread.get("job_id") or service.store.ids():
            raise RuntimeError("Unexpected dispatch")
    return dict(
        status="NOT_EVALUATED",
        thread=thread["id"],
        steps=steps,
        citations=len((thread.get("answer") or {}).get("citations", [])),
        read_only=thread.get("read_only", False),
    )


async def main(args):
    root = Path.cwd().resolve()
    if (
        subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip() != REV
        or subprocess.check_output(["git", "status", "--porcelain"])
        or root not in packaged_baseline().resolve().parents
    ):
        raise ValueError("Wrong candidate")
    pilot = json.loads((args.pilot / "ledger.json").read_bytes())
    folder = args.pilot / "formal"
    cfg = Settings(
        _env_file=None,
        base_repo=str(packaged_baseline()),
        runs_root=str(folder / "runs"),
        workspace_root=str(folder / "ws"),
        skill_mode="off",
        skill_name=None,
        test_python=str(root / "shopflow-order-service/.venv/bin/python"),
    )
    if (
        pilot["revision"] != REV
        or pilot["dataset"] != digest(catalog())
        or pilot["stop"]
        or len(pilot["rows"]) != 7
        or not cfg.api_key
        or cfg.model != pilot["model"]
        or cfg.model != "deepseek-v4-flash"
        or cfg.llm_backend != pilot["backend"]
        or cfg.base_url.rstrip("/")
        not in {"https://api.deepseek.com", "https://api.deepseek.com/v1"}
    ):
        raise ValueError("Wrong pilot or provider")
    rows = suite(args.benchmark)
    folder.mkdir(mode=0o700)
    Path(cfg.runs_root).mkdir()
    meter = Ledger(folder, cfg, requests=2000, seconds=14400)
    meter.data.update(
        input_limit=2000000 - pilot["input_tokens"],
        output_limit=1000000 - pilot["output_tokens"],
        cases=hashlib.sha256(CASES.read_bytes()).hexdigest(),
        planned=[r[0] for r in rows],
        temperature=cfg.temperature,
        max_llm_requests=cfg.max_llm_requests,
        max_tokens=cfg.max_tokens,
    )
    meter.save()
    await run_rows(cfg, meter, rows)


async def run_rows(cfg, meter, rows):
    base = candidate_digest(packaged_baseline())
    for name, kind, expected, prompt in rows:
        row = dict(sample=name, kind=kind, expected=expected, status="RUNNING", calls=[])
        meter.data["rows"].append(row)
        meter.save()
        start = time.monotonic()
        token = active_meter.set(meter)
        try:
            if kind == "conversation":
                row.update(conversation(cfg, expected, prompt))
            else:
                row.update(
                    await run_sample(
                        cfg,
                        "intent" if kind == "classify" else "benchmark",
                        dict(kind=kind, expected=expected, prompt=prompt),
                    )
                )
        except Exception as exc:
            row.update(status="ERROR", stage=type(exc).__name__)
        finally:
            active_meter.reset(token)
            row["duration_ms"] = round(1000 * (time.monotonic() - start))
            if meter.pending and not meter.data["stop"]:
                meter.data["stop"] = "unknown_usage"
            if candidate_digest(packaged_baseline()) != base:
                meter.data["stop"] = "source_changed"
            if not row["calls"] or meter.data["stop"]:
                row["status"] = "ERROR"
            meter.save()
            print(
                name,
                row["status"],
                meter.data["input_tokens"],
                meter.data["output_tokens"],
                flush=True,
            )
        if meter.data["stop"] or row["status"] == "ERROR":
            raise SystemExit(1)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pilot", type=Path)
    parser.add_argument("--live", action="store_true", required=True)
    parser.add_argument("--benchmark", action="store_true")
    asyncio.run(main(parser.parse_args()))
