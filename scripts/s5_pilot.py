"""S5 one-shot token-limited pilot. No live requests without --live."""

import argparse
import asyncio
import json
import subprocess
import time
from pathlib import Path

from devpilot.application.readonly import answer_question
from devpilot.evals.batches import catalog, digest, run_sample, samples
from devpilot.evals.benchmark import packaged_baseline
from devpilot.llm.meter import active_meter
from devpilot.settings import Settings
from devpilot.storage import atomic_write

REV = "ab4c19b1a7bd61e6b01b176f3c6b606a46af3c02"


class Ledger:
    def __init__(
        self,
        folder,
        cfg,
        *,
        requests=30,
        seconds=900,
        revision=REV,
        limits=(2000000, 1000000),
    ):
        self.path = folder / "ledger.json"
        self.data = dict(
            revision=revision,
            dataset=digest(catalog()),
            model=cfg.model,
            backend=cfg.llm_backend,
            skill="off",
            usd=None,
            requests=0,
            input_tokens=0,
            output_tokens=0,
            input_limit=limits[0],
            output_limit=limits[1],
            rows=[],
            stop=None,
        )
        self.deadline = time.monotonic() + seconds
        self.request_limit = requests
        self.pending = False
        self.save()

    def save(self):
        atomic_write(self.path, json.dumps(self.data, ensure_ascii=False, indent=2))

    def halt(self, reason):
        self.data["stop"] = reason
        self.save()
        raise RuntimeError(reason)

    def admit(self, messages, maximum):
        d = self.data
        if d["stop"]:
            raise RuntimeError(d["stop"])
        if self.pending:
            self.halt("unsettled")
        reserve = len(json.dumps(messages, ensure_ascii=False).encode()) + 2048
        if (
            d["requests"] >= self.request_limit
            or time.monotonic() >= self.deadline
            or d["input_tokens"] + reserve > d["input_limit"]
            or d["output_tokens"] + maximum > d["output_limit"]
        ):
            self.halt("limit")
        self.pending = True
        d["requests"] += 1
        d["rows"][-1]["calls"].append(dict(reserve=reserve, maximum=maximum))
        self.save()

    def settle(self, total, inputs, outputs):
        if (
            not self.pending
            or any(type(v) is not int or v < 0 for v in (total, inputs, outputs))
            or inputs + outputs != total
        ):
            self.halt("unknown_usage")
        call = self.data["rows"][-1]["calls"][-1]
        call.update(inputs=inputs, outputs=outputs)
        self.data["input_tokens"] += inputs
        self.data["output_tokens"] += outputs
        self.pending = False
        if inputs > call["reserve"] or outputs > call["maximum"]:
            self.halt("unexpected_usage")
        self.save()


async def pilot(folder):
    if (
        subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip() != REV
        or subprocess.check_output(["git", "status", "--porcelain"])
        or Path.cwd().resolve() not in packaged_baseline().resolve().parents
    ):
        raise ValueError("Check out clean S4 and use its own interpreter")
    cfg = Settings(
        _env_file=None,
        base_repo=str(packaged_baseline()),
        runs_root=str(folder / "runs"),
        workspace_root=str(folder / "ws"),
        skill_mode="off",
        skill_name=None,
        max_llm_requests=12,
        max_run_seconds=600,
    )
    if (
        not cfg.api_key
        or cfg.model != "deepseek-v4-flash"
        or cfg.base_url.rstrip("/")
        not in {"https://api.deepseek.com", "https://api.deepseek.com/v1"}
    ):
        raise ValueError("Check provider configuration")
    folder.mkdir(mode=0o700)
    ledger = Ledger(folder, cfg)
    await run_pilot(folder, cfg, ledger)


async def run_pilot(folder, cfg, ledger):
    for name, kind, expected, prompt in samples("preflight", catalog()):
        row = dict(sample=name, kind=kind, status="RUNNING", calls=[])
        ledger.data["rows"].append(row)
        ledger.save()
        start = time.monotonic()
        token = active_meter.set(ledger)
        try:
            if kind == "question":
                answer = answer_question(cfg, prompt, [])
                atomic_write(
                    folder / "private-answer.json",
                    json.dumps(answer, ensure_ascii=False),
                )
                row.update(status="NOT_EVALUATED", stage="review")
            else:
                row.update(
                    await run_sample(
                        cfg,
                        "preflight",
                        dict(kind=kind, expected=expected, prompt=prompt),
                    )
                )
        except Exception as exc:
            row.update(status="ERROR", stage=type(exc).__name__)
        finally:
            active_meter.reset(token)
            row["duration_ms"] = round(1000 * (time.monotonic() - start))
            if ledger.pending and not ledger.data["stop"]:
                ledger.data["stop"] = "unknown_usage"
            if not row["calls"] or ledger.data["stop"]:
                row["status"] = "ERROR"
            ledger.save()
            print(name, row["status"], ledger.data["requests"], flush=True)
        if row["status"] == "ERROR":
            raise SystemExit(1)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--live", action="store_true", required=True)
    asyncio.run(pilot(parser.parse_args().directory.resolve()))
