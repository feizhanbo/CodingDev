"""Frozen, sequential evaluation batches. A claimed sample is never auto-replayed."""

import hashlib
import json
import math
import re
import time
from dataclasses import asdict, dataclass
from pathlib import Path

from devpilot.evals.benchmark import load_manifest, resource_root
from devpilot.llm.meter import active_meter
from devpilot.storage import RunLock, atomic_write

STATES = ("PASS", "FAIL", "ERROR", "NOT_EVALUATED", "PENDING", "RUNNING")
SUITES = ("smoke", "benchmark", "intent", "preflight")


def digest(obj):
    return hashlib.sha256(json.dumps(obj, sort_keys=True).encode()).hexdigest()


def catalog():
    data = json.loads((resource_root() / "corpus.json").read_text(encoding="utf-8"))
    fixed = load_manifest()
    if (
        len(data["preflight"]) != 7
        or len(data["dynamic"]) != 5
        or len(fixed["issues"]) != 8
        or len(data["intent"]) != 9
        or any(len(items) != 10 for items in data["intent"].values())
    ):
        raise ValueError("Incomplete dataset")
    texts = [
        *data["debug"],
        *(r[2] for r in data["preflight"]),
        *(r[1] for r in data["dynamic"]),
        *(s for items in data["intent"].values() for s in items),
    ]
    if len(set(s.strip().casefold() for s in texts)) != len(texts):
        raise ValueError("Overlapping samples")
    return dict(**data, benchmark=fixed["issues"], baseline=digest(fixed))


def samples(suite, data):
    if suite in {"smoke", "benchmark"}:
        return [[key, "benchmark", "PASS", key] for key in sorted(data["benchmark"])]
    if suite == "intent":
        return [
            [f"{label}-{i}", "classify", label, text]
            for label, items in data["intent"].items()
            for i, text in enumerate(items, 1)
        ]
    if suite == "preflight":
        return [[f"pilot-{i}", *row] for i, row in enumerate(data["preflight"], 1)]
    raise ValueError("Unknown suite")


@dataclass(frozen=True)
class Limits:
    requests: int
    tokens: int
    micro_usd: int
    seconds: int
    # USD per million tokens, equivalently micro-USD per token.
    input_rate: float
    output_rate: float

    def __post_init__(self):
        if not all(math.isfinite(n) and n > 0 for n in asdict(self).values()):
            raise ValueError("All limits and prices must be finite and positive")


def make_plan(settings, suite, revision, limits, repeats=1):
    if not re.fullmatch(r"[0-9a-f]{7,64}", revision) or not 1 <= repeats <= 10:
        raise ValueError("Specify a commit hash and 1–10 rounds")
    if suite != "smoke" and limits is None:
        raise ValueError("Explicit budget required")
    if suite in {"intent", "preflight"} and repeats != 1:
        raise ValueError("Use a single round for intake")
    data = catalog()
    model = "fake" if suite == "smoke" else settings.model
    skill = settings.skill_name or settings.skill_mode
    if any(not re.fullmatch(r"[a-zA-Z0-9_./:-]{1,100}", value) for value in (model, skill)):
        raise ValueError("Invalid model or skill identifier")
    if settings.api_key and any(settings.api_key in x for x in (model, skill)):
        raise ValueError("Unsafe model or skill identifier")
    rows = {
        f"{name}.{i}": dict(sample=name, kind=kind, expected=expected, prompt=prompt, round=i)
        for i in range(1, repeats + 1)
        for name, kind, expected, prompt in samples(suite, data)
    }
    package = resource_root().parent
    source = digest(
        {
            f.relative_to(package).as_posix(): hashlib.sha256(f.read_bytes()).hexdigest()
            for f in [*package.rglob("*.py"), *(package / "skills" / "builtin").rglob("*.md")]
        }
    )
    return dict(
        source=source,
        schema=1,
        version=data["version"],
        dataset=digest(data),
        revision=revision,
        suite=suite,
        model=model,
        skill=skill,
        skill_mode=settings.skill_mode,
        backend=settings.llm_backend,
        temperature=settings.temperature,
        max_tokens=settings.max_tokens,
        runtime=asdict(settings.runtime_config()),
        config=digest([settings.public_snapshot(), settings.base_url, str(Path.cwd())]),
        limits=asdict(limits) if limits else None,
        rows=rows,
    )


def location(root, name):
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}", name):
        raise ValueError("Invalid batch ID")
    path = Path(root).resolve() / "batches" / (name + ".json")
    if path.resolve() != path:
        raise ValueError("Unsafe batch path")
    return path


def save(path, state):
    atomic_write(path, json.dumps({"sha256": digest(state), "state": state}, ensure_ascii=False))


def unique(items):
    result = {}
    for k, v in items:
        if k in result:
            raise ValueError("Duplicate record")
        result[k] = v
    return result


def read(path):
    if path.stat().st_size > 16 * 1024**2:
        raise ValueError("Batch exceeds size limit")
    raw = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique)
    state = raw["state"]
    if digest(state) != raw["sha256"] or state["plan"]["schema"] != 1:
        raise ValueError("Invalid batch checksum or schema")
    if set(state["results"]) - set(state["plan"]["rows"]):
        raise ValueError("Unknown sample")
    return state


def usage(results):
    calls = [call for r in results for call in r["calls"]]
    unknown = any(c.get("tokens") is None for c in calls)
    return dict(
        requests=len(calls),
        input_tokens=sum(c.get("inputs", 0) for c in calls),
        output_tokens=sum(c.get("outputs", 0) for c in calls),
        known_tokens=sum(c.get("tokens", 0) for c in calls),
        micro_usd=None if unknown else sum(c["micro_usd"] for c in calls),
        unknown=unknown,
    )


class BudgetStop(RuntimeError):
    pass


class Meter:
    def __init__(self, path, state, row):
        self.path, self.state, self.row = path, state, row
        self.limits = state["plan"]["limits"]

    def stop(self, reason):
        self.state["stop"] = reason
        raise BudgetStop(reason)

    def check(self, tokens=0, cost=0):
        if self.state["stop"]:
            self.stop(self.state["stop"])
        totals = usage(self.state["results"].values())
        if totals["unknown"]:
            self.stop("unknown_usage")
        if not self.limits:
            return
        if time.time() >= self.state["deadline"]:
            self.stop("time")
        for key, used, reserve in [
            ("requests", totals["requests"], 1),
            ("tokens", totals["known_tokens"], tokens),
            ("micro_usd", totals["micro_usd"], cost),
        ]:
            if used >= self.limits[key] or used + reserve > self.limits[key]:
                self.stop(key)

    def price(self, inputs, outputs):
        return math.ceil(inputs * self.limits["input_rate"] + outputs * self.limits["output_rate"])

    def admit(self, messages, maximum):
        if not self.limits:
            self.stop("offline")
        # Conservative estimate; only provider usage can settle the actual cost.
        inputs = len(json.dumps(messages, ensure_ascii=False).encode()) + 256
        self.check(inputs + maximum, self.price(inputs, maximum))
        self.row["calls"].append({})
        save(self.path, self.state)

    def settle(self, total, inputs, outputs):
        if (
            not all(type(x) is int and x >= 0 for x in (inputs, outputs, total))
            or total != inputs + outputs
        ):
            self.stop("unknown_usage")
        self.row["calls"][-1].update(
            tokens=total, inputs=inputs, outputs=outputs, micro_usd=self.price(inputs, outputs)
        )
        save(self.path, self.state)


async def execute(settings, plan, name, run_one, *, resume=False, limit=None):
    path = location(settings.runs_root, name)
    path.parent.mkdir(exist_ok=True, parents=True)
    with RunLock(path.with_suffix(".lock")):
        if resume:
            state = read(path)
            report(state)
            if state["plan"] != plan:
                raise ValueError("Batch configuration changed")
            if any(r["status"] == "RUNNING" for r in state["results"].values()):
                raise ValueError(
                    "Interrupted sample: reconcile provider records before a new batch"
                )
        else:
            if path.exists():
                raise ValueError("Batch already exists; use --resume")
            now = time.time()
            state = dict(
                plan=plan,
                started=now,
                stop=None,
                results={},
                deadline=now + plan["limits"]["seconds"] if plan["limits"] else None,
            )
            save(path, state)
        count = 0
        for key, sample in plan["rows"].items():
            if key in state["results"]:
                continue
            if limit is not None and count >= limit:
                break
            row = dict(status="RUNNING", calls=[], started=time.time())
            meter = Meter(path, state, row)
            try:
                meter.check()
            except BudgetStop:
                break
            state["results"][key] = row
            save(path, state)
            token = active_meter.set(meter)
            started = time.monotonic()
            try:
                result = await run_one(settings, plan["suite"], sample)
                if result["status"] not in STATES[:4]:
                    raise ValueError("Invalid result")
                if result.get("run_id") and any(
                    other.get("run_id") == result["run_id"] for other in state["results"].values()
                ):
                    meter.stop("duplicate_run")
                row.update(result)
            except Exception:
                row.update(status="ERROR", stage="execution")
            finally:
                active_meter.reset(token)
            row["duration_ms"] = round((time.monotonic() - started) * 1000)
            if usage([row])["unknown"]:
                state["stop"] = "unknown_usage"
            if state["stop"]:
                row.update(status="ERROR", stage=state["stop"])
            save(path, state)
            count += 1
        save(path, state)
        return report(state)


def projection(rows):
    # Only estimate the three sampled workloads; the benchmark is a different workload.
    estimates = {}
    for kind, planned in (("classify", 90), ("question", 15), ("development", 15)):
        group = [r for r in rows if r["kind"] == kind]
        prices = [
            r["micro_usd"]
            for r in group
            if r["requests"]
            and not r["unknown"]
            and r["status"] in {"PASS", "FAIL", "NOT_EVALUATED"}
        ]
        estimates[kind] = dict(
            observed=len(prices),
            planned=planned,
            low_micro_usd=min(prices) * planned if prices else None,
            high_micro_usd=max(prices) * planned if prices else None,
        )
    return estimates


def report(state):
    plan = state["plan"]
    rows = []
    seen = set()
    for key, sample in plan["rows"].items():
        row = state["results"].get(key, dict(status="PENDING", calls=[]))
        run = row.get("run_id")
        if row["status"] not in STATES:
            raise ValueError("Invalid sample state")
        if run and run in seen:
            raise ValueError("Duplicate run")
        if run:
            seen.add(run)
        rows.append(
            dict(
                key=key,
                sample=sample["sample"],
                kind=sample["kind"],
                round=sample["round"],
                **{
                    k: row.get(k)
                    for k in (
                        "status",
                        "duration_ms",
                        "stage",
                        "run_id",
                        "candidate",
                        "visible",
                        "hidden",
                        "retries",
                        "first_correct",
                        "correct",
                        "verified",
                        "criteria",
                    )
                },
                **usage([row]),
            )
        )
    totals = usage(state["results"].values())
    classification = {}
    for key, sample in plan["rows"].items():
        if sample["kind"] == "classify":
            group = classification.setdefault(sample["expected"], dict(planned=0, first=0, final=0))
            group["planned"] += 1
            result = state["results"].get(key, {})
            group["first"] += int(bool(result.get("first_correct")))
            group["final"] += int(result.get("status") == "PASS")
    return dict(
        classification=classification,
        **{
            k: plan[k]
            for k in (
                "version",
                "suite",
                "revision",
                "model",
                "skill",
                "dataset",
                "limits",
                "skill_mode",
                "backend",
                "temperature",
                "max_tokens",
            )
        },
        source=plan.get("source"),
        projections=projection(rows) if plan["suite"] == "preflight" else None,
        started=state["started"],
        deadline=state["deadline"],
        stop=state["stop"],
        counts={s: sum(r["status"] == s for r in rows) for s in STATES},
        planned=len(rows),
        rows=rows,
        **totals,
    )


async def run_sample(settings, suite, sample):
    from devpilot.application.bootstrap import smoke_repository
    from devpilot.application.factory import create_runtime
    from devpilot.application.intake import intake
    from devpilot.application.readonly import answer_question
    from devpilot.domain.task import DevelopmentTask
    from devpilot.evals.benchmark import packaged_baseline
    from devpilot.evals.runner import EvalRunner
    from devpilot.runtime.contracts import RunRequest, WorkspaceStart

    kind = sample["kind"]
    prompt = sample["prompt"]
    if kind == "benchmark":
        result = await EvalRunner(settings=settings).run_eval(prompt, fake=suite == "smoke")
        proof = result.verification
        visible = proof.get("visible") or {}
        hidden = proof.get("hidden") or {}
        stage = None
        if result.evaluation_status != "PASS":
            stage = (
                "agent"
                if result.agent_status != "completed"
                else ("visible" if visible.get("status") != "PASS" else "hidden")
            )
        return dict(
            status=result.evaluation_status,
            stage=stage,
            run_id=result.run_id,
            candidate=proof.get("candidate_sha256"),
            visible=visible.get("status"),
            hidden=hidden.get("status"),
            retries=result.avg_test_retries,
            criteria=len(result.acceptance_coverage),
            verified=sum(r["status"] == "verified" for r in result.acceptance_coverage),
        )
    metrics = []
    if kind == "classify":
        cfg = settings.model_copy(update={"base_repo": str(packaged_baseline())})
        turn = intake(cfg, [dict(role="user", content=prompt)], metrics, classify_only=True)
        ok = turn["result"]["intent"] == sample["expected"]
        return dict(
            status="PASS" if ok else "FAIL",
            correct=ok,
            first_correct=ok and len(metrics) == 1,
            stage=None if ok else "classification",
            retries=len(metrics) - 1,
        )
    if kind == "question":
        cfg = settings.model_copy(update={"base_repo": str(packaged_baseline())})
        answer = answer_question(cfg, prompt, metrics)
        return dict(
            status="NOT_EVALUATED",
            stage="review" if answer["citations"] else "no_citation",
            retries=len(metrics) - 1,
        )
    if kind != "development":
        raise ValueError("Unknown sample")
    task = DevelopmentTask(
        id="PILOT",
        title=prompt,
        description=prompt,
        acceptance_criteria=["Addition is correct", "Add tests"],
    )
    outcome = await create_runtime(settings=settings).execute(
        RunRequest(task, workspace_start=WorkspaceStart(smoke_repository()))
    )
    r = outcome.result
    return dict(
        status="PASS" if r.status == "completed" else "FAIL",
        run_id=r.run_id,
        candidate=(r.verification or {}).get("candidate_sha256"),
        stage=None if r.status == "completed" else "agent",
    )


def dashboard(root):
    directory = Path(root).resolve() / "batches"
    if directory.resolve() != directory or not directory.is_dir():
        return []
    items = []
    for file in sorted(directory.glob("*.json")):
        try:
            path = location(root, file.stem)
            data = report(read(path))
            items.append(dict(id=file.stem, **data))
        except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError):
            items.append(dict(id=file.stem, error="invalid_batch"))
    return sorted(items, key=lambda r: r.get("started", 0), reverse=True)
