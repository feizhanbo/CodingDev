"""Local workbench API; worker processes own execution, files own evidence."""

import asyncio
import hashlib
import json
import logging
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
import uuid
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path

import psutil
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from devpilot.application.bootstrap import load_issue, register_all_tools
from devpilot.application.projects import Projects
from devpilot.application.scheduling import available, waiting
from devpilot.domain.task import DevelopmentTask
from devpilot.evals.benchmark import resource_root
from devpilot.persistence.threads import ThreadStore
from devpilot.runtime.manifest import read_manifest
from devpilot.runtime.shared.recovery import Checkpoint
from devpilot.security import redact
from devpilot.settings import Settings
from devpilot.skills.loader import SkillLoader
from devpilot.skills.manager import SkillManager
from devpilot.skills.models import SkillOptions
from devpilot.skills.registry import SkillRegistry
from devpilot.storage import LockBusy, RunLock, atomic_write
from devpilot.tools.registry import ToolRegistry

ROOT = Path(__file__).resolve().parents[2]


def read_json(path):
    try:
        if path.resolve() != path.absolute():
            return {}
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def save(path, value):
    atomic_write(path, json.dumps(value, ensure_ascii=False, indent=2))


class StartRequest(BaseModel):
    skill: SkillOptions | None = None
    issue_id: str | None = None
    smoke: bool = False
    title: str = Field(default="", max_length=200)
    description: str = Field(default="", max_length=12000)
    acceptance_criteria: list[str] = Field(default_factory=list, max_length=30)


def workbench_settings():
    settings = Settings(_env_file=ROOT / ".env")
    target = (ROOT / settings.base_repo).resolve() / ".venv"
    python = target / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")
    if "test_python" not in settings.model_fields_set and python.is_file():
        settings = settings.model_copy(update={"test_python": str(python)})
    return settings


def create_app(settings=None):
    settings = settings or workbench_settings()
    projects = Projects(settings)
    runs = Path(settings.runs_root).resolve()
    jobs = runs / "web-jobs"
    jobs.mkdir(parents=True, exist_ok=True)
    store = ThreadStore(runs)

    def job_ids():
        return set(store.ids()) | {p.stem for p in jobs.glob("*.json")}

    def persist(job):
        if job.get("managed"):
            store.update(job)
        else:
            save(job_path(job["job_id"]), job)

    # Index historical artifacts as unknown provenance, never infer real-model success.
    indexed_runs = {
        (store.job(i) or read_json(jobs / (i + ".json"))).get("run_id") for i in job_ids()
    }
    for result_path in runs.glob("run_*/result.json"):
        rid = result_path.parent.name
        jid = hashlib.md5(rid.encode(), usedforsecurity=False).hexdigest()
        if rid in indexed_runs:
            continue
        result = read_json(result_path)
        state = read_json(result_path.with_name("state.json"))
        if not state.get("task"):
            continue
        save(
            jobs / (jid + ".json"),
            {
                "job_id": jid,
                "run_id": rid,
                "status": result.get("status", "interrupted"),
                "mode": "unknown",
                "model": "未知（旧记录）",
                "revision": "unknown",
                "task": state["task"],
                "created_at": datetime.fromtimestamp(result_path.stat().st_mtime, UTC).isoformat(),
                "legacy": True,
            },
        )

    @asynccontextmanager
    async def lifespan(app):
        async def dispatch_loop():
            while True:
                await asyncio.sleep(1)
                try:
                    await asyncio.to_thread(dispatch)
                except (OSError, sqlite3.Error, HTTPException):
                    logging.exception("Scheduling paused until the next capacity check")

        task = asyncio.create_task(dispatch_loop())
        try:
            yield
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    app = FastAPI(title="DevPilot Workbench", lifespan=lifespan)

    @app.middleware("http")
    async def local_only(request: Request, call_next):
        host = request.headers.get("host", "").split(":")[0]
        if host not in {"127.0.0.1", "localhost", "testserver"}:
            from fastapi.responses import JSONResponse

            return JSONResponse({"detail": "Local host required"}, status_code=403)
        origin = request.headers.get("origin")
        if origin and origin not in {
            f"http://{request.headers.get('host')}",
            "http://127.0.0.1:5173",
            "http://localhost:5173",
        }:
            from fastapi.responses import JSONResponse

            return JSONResponse({"detail": "Origin rejected"}, status_code=403)
        return await call_next(request)

    def job_path(job_id):
        if not re.fullmatch(r"[0-9a-f]{32}", job_id):
            raise HTTPException(404, "Unknown job")
        return jobs / (job_id + ".json")

    def get_job(job_id):
        path = job_path(job_id)
        job = store.job(job_id) or read_json(path)
        if not job:
            raise HTTPException(404, "Unknown job")
        if job["status"] in {"queued", "running"}:
            if job.get("managed") and not job.get("pid"):
                # The parent records the reservation before publishing the subprocess.
                try:
                    with RunLock(jobs / ".admission.lock"):
                        job = store.job(job_id)
                except LockBusy:
                    if (
                        job.get("created_at")
                        and (
                            datetime.now(UTC)
                            - datetime.fromisoformat(job.get("claimed_at", job["created_at"]))
                        ).total_seconds()
                        < 15
                    ):
                        return job
            try:
                process = psutil.Process(job["pid"])
                alive = (
                    abs(process.create_time() - job["process_started"]) < 1
                    and process.status() != psutil.STATUS_ZOMBIE
                )
            except (psutil.Error, KeyError):
                alive = False
            if not alive:
                observed = job
                job = store.job(job_id) or read_json(path)
                if job.get("launch_id") != observed.get("launch_id"):
                    return job
                if job["status"] in {"queued", "running"}:
                    job.update(
                        status="interrupted", error="执行进程已退出；保留已有证据，不自动重放"
                    )
                    if job.get("managed"):
                        store.mark_interrupted(job)
                        return store.job(job_id)
                    persist(job)
        return job

    def artifact(job, name):
        run_id = job.get("run_id") or ""
        if not re.fullmatch(r"run_[0-9a-f]{8}", run_id):
            return None
        path = runs / run_id / name
        if path.resolve() != path.absolute() or not path.is_file():
            return None
        return path

    @app.get("/api/evaluations")
    def evaluations():
        from devpilot.evals.batches import dashboard

        return json.loads(redact(json.dumps(dashboard(runs)), (settings.api_key,)))

    @app.get("/api/environment")
    def environment():
        return {
            "model": settings.model,
            "configured": bool(settings.api_key),
            "nl_enabled": settings.nl_enabled,
            "endpoint_configured": bool(settings.base_url),
            "max_steps": settings.max_steps,
            "max_run_seconds": settings.max_run_seconds,
            "repository": Path(settings.base_repo).resolve().name,
            "worker_slots": settings.worker_slots,
            "projects": projects.public() if settings.nl_enabled else [],
            "runtime": "LangGraph",
            "llm_backend": settings.llm_backend,
        }

    def skill_tools():
        registry = ToolRegistry()
        register_all_tools(registry, settings)
        return registry.names

    @app.get("/api/skills")
    def skills():
        if not settings.skills_enabled:
            return []
        names = skill_tools()
        allowed = names if settings.skill_operator_tools is None else settings.skill_operator_tools
        catalog = SkillRegistry(SkillLoader().discover(), names)
        return [
            dict(
                name=m.name,
                description=m.description,
                version=m.version,
                available=set(m.required_tools) <= set(allowed),
            )
            for m in catalog.entries.values()
        ]

    @app.get("/api/tasks")
    def tasks():
        return [
            load_issue(str(p)).model_dump()
            for p in sorted((resource_root() / "issues").glob("*.yaml"))
        ]

    @app.get("/api/jobs")
    def list_jobs():
        return sorted(
            [get_job(i) for i in job_ids()],
            key=lambda j: j["created_at"],
            reverse=True,
        )

    def launch(job):
        jid = job["job_id"]
        try:
            selected = projects.for_job(job)
        except ValueError as exc:
            if job.get("resume"):
                raise HTTPException(409, str(exc)) from exc
            job.update(status="failed", error=str(exc), finished_at=datetime.now(UTC).isoformat())
            persist(job)
            return job
        job["launch_id"] = uuid.uuid4().hex
        worker_env = {k: v for k, v in os.environ.items() if not k.startswith("DEVPILOT_")}
        worker_env.update(
            {
                "DEVPILOT_" + k.upper(): json.dumps(v) if isinstance(v, tuple) else str(v)
                for k, v in selected.model_dump().items()
                if v is not None
            }
        )
        for key in ("runs_root", "workspace_root", "base_repo"):
            worker_env["DEVPILOT_" + key.upper()] = str(Path(getattr(selected, key)).resolve())
        with (jobs / (jid + ".log")).open("a", encoding="utf-8") as log:
            proc = subprocess.Popen(
                [sys.executable, "-m", "devpilot.web.worker", str(job_path(jid)), job["launch_id"]],
                cwd=ROOT,
                env=worker_env,
                stdout=log,
                stderr=log,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        job.update(pid=proc.pid, process_started=psutil.Process(proc.pid).create_time())
        persist(job)
        return job

    def dispatch():
        if not settings.nl_enabled or not settings.api_key or not store.pending():
            return
        try:
            with RunLock(jobs / ".admission.lock"):
                current = list_jobs()
                for item in waiting(current)[: available(current, settings.worker_slots)]:
                    item.update(status="queued", claimed_at=datetime.now(UTC).isoformat())
                    persist(item)
                    try:
                        launch(item)
                    except (OSError, psutil.Error):
                        item.update(status="interrupted", error="无法启动执行进程")
                        persist(item)
        except LockBusy:
            return

    @app.post("/api/jobs/{job_id}/cancel")
    def cancel(job_id: str):
        try:
            with RunLock(jobs / ".admission.lock"):
                job = get_job(job_id)
                if job.get("managed") and job["status"] in {"queued", "running"}:
                    store.cancel(job_id)
                    return {"job_id": job_id, "status": "cancelling"}
                if job["status"] != "waiting":
                    raise HTTPException(409, "仅可取消尚未开始的排队任务")
                job.update(status="cancelled", finished_at=datetime.now(UTC).isoformat())
                persist(job)
                return job
        except LockBusy as exc:
            raise HTTPException(409, "调度中，请稍后刷新") from exc

    def recovery(job):
        def blocked(reason):
            return {"allowed": False, "reason": reason}

        if job.get("mode") != "real" or not job.get("task", {}).get("id", "").startswith("CUSTOM-"):
            return blocked("仅支持恢复真实自定义任务。预置评测和自检请重新执行。")
        if artifact(job, "result.json"):
            return blocked("已有终态结果，请查看原始记录。")
        path = artifact(job, "checkpoint.json")
        if not path:
            return blocked("未找到检查点。")
        try:
            manifest = read_manifest(runs, job["run_id"])
            if not manifest or manifest.runtime != "langgraph":
                return blocked("旧任务仅供查看，无法使用 LangGraph 恢复。")
            if not artifact(job, "graph.sqlite") or artifact(job, "failure.json"):
                return blocked("缺少图存档或运行证据保存失败。")
            checkpoint = Checkpoint.model_validate(read_json(path))
        except ValueError:
            return blocked("检查点已损坏或版本不兼容。")
        if (
            checkpoint.runtime_kind != "langgraph"
            or checkpoint.purpose != "ordinary"
            or checkpoint.run_id != job["run_id"]
            or checkpoint.state.run_id != job["run_id"]
            or checkpoint.state.task.id != job["task"]["id"]
        ):
            return blocked("检查点与当前任务不匹配。")
        if checkpoint.stage not in ("ready", "llm_inflight") or checkpoint.state.phase in {
            "completed",
            "failed",
        }:
            return blocked("无法安全重放工具、验证或终态操作，请检查已有证据。")
        if (
            checkpoint.deadline_at <= datetime.now(UTC).timestamp()
            or checkpoint.remaining_seconds <= 0
        ):
            return blocked("原运行时间预算已耗尽，请重新执行。")
        return {
            "allowed": True,
            "stage": checkpoint.stage,
            "reason": "沿用原预算和工作区。中断的模型请求可能重新计费。",
        }

    @app.post("/api/jobs/{job_id}/resume", status_code=202)
    def resume(job_id: str, request: Request, body: dict | None = None):
        if body or request.query_params:
            raise HTTPException(400, "恢复不可覆盖原运行配置")
        try:
            with RunLock(jobs / ".admission.lock"):
                job = get_job(job_id)
                if job["status"] != "interrupted":
                    raise HTTPException(409, "只能恢复已中断的任务")
                if job.get("managed"):
                    if store.cancelled(job_id):
                        raise HTTPException(409, "该任务已取消")
                    thread = store.get(job["task"]["metadata"]["conversation_id"])
                    if not thread or thread.get("job_id") != job_id:
                        raise HTTPException(409, "该会话已结束本次任务")
                info = recovery(job)
                if not info["allowed"]:
                    raise HTTPException(409, info["reason"])
                if not settings.api_key:
                    raise HTTPException(400, "请先配置模型 API Key")
                if any(j["status"] in {"running", "queued"} for j in list_jobs()):
                    raise HTTPException(409, "已有任务正在执行")
                job.update(status="queued", resume=True, error=None)
                for key in ("pid", "process_started", "finished_at"):
                    job.pop(key, None)
                return launch(job)
        except LockBusy as exc:
            raise HTTPException(409, "任务启动中") from exc

    @app.post("/api/jobs", status_code=202)
    def start(body: StartRequest):
        return submit(body)

    def enqueue(draft, metadata, reserve):
        body = StartRequest(
            title=draft.title,
            description=draft.description,
            acceptance_criteria=draft.acceptance_criteria,
        )
        return submit(body, metadata, draft.constraints + draft.assumptions, reserve)

    if settings.nl_enabled:
        from devpilot.web.conversations import register

        register(app, settings, enqueue, get_job, projects)

        @app.post("/api/projects/{key}/check")
        def check_project(key: str):
            if key not in projects.configs:
                raise HTTPException(404, "未登记此项目")
            try:
                return projects.check(key)
            except (ValueError, OSError, subprocess.TimeoutExpired) as exc:
                raise HTTPException(409, "请检查项目路径、链接和解释器配置") from exc

    def submit(body, metadata=None, constraints=None, reserve=None):
        if not body.smoke and not settings.api_key:
            raise HTTPException(400, "请先在服务端 .env 中配置模型 API Key")
        if body.issue_id and body.issue_id not in {t["id"] for t in tasks()}:
            raise HTTPException(400, "Unknown preset task")
        if (
            not body.smoke
            and not body.issue_id
            and (
                not body.title.strip()
                or not body.description.strip()
                or not body.acceptance_criteria
                or any(not x.strip() or len(x) > 2000 for x in body.acceptance_criteria)
            )
        ):
            raise HTTPException(400, "请填写标题、描述与逐条验收条件")
        try:
            with RunLock(jobs / ".admission.lock"):
                current = list_jobs()
                delay = bool(waiting(current)) or not available(
                    current, settings.worker_slots if reserve else 1
                )
                if delay and not reserve:
                    raise HTTPException(409, "已有任务正在执行")
                jid = uuid.uuid4().hex
                task = (
                    {
                        "id": "SMOKE",
                        "title": "流程自检：计算器修复",
                        "description": "修复内置加法样例",
                        "acceptance_criteria": ["新增测试"],
                        "constraints": [],
                    }
                    if body.smoke
                    else next((t for t in tasks() if t["id"] == body.issue_id), None)
                )
                task = task or {
                    "id": "CUSTOM-" + jid[:8],
                    "title": body.title,
                    "description": body.description,
                    "acceptance_criteria": body.acceptance_criteria,
                    "constraints": [],
                }
                if metadata:
                    task.update(metadata=metadata, constraints=constraints)
                try:
                    options = body.skill or (
                        SkillOptions()
                        if body.smoke
                        else SkillOptions(mode=settings.skill_mode, name=settings.skill_name)
                    )
                    manager = SkillManager.from_settings(
                        settings.model_copy(
                            update={"skill_mode": options.mode, "skill_name": options.name}
                        )
                    )
                    binding = manager.prepare(
                        DevelopmentTask.model_validate(task), skill_tools()
                    ).binding
                except (ValueError, OSError) as exc:
                    raise HTTPException(400, "技能配置或权限不可用") from exc
                revision = subprocess.run(
                    ["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True
                ).stdout.strip()
                job = {
                    "job_id": jid,
                    "status": "queued",
                    "skill_binding": binding.model_dump(mode="json"),
                    "binding_sha256": binding.binding_sha256,
                    "mode": "smoke" if body.smoke else "real",
                    "task": task,
                    "model": settings.model if not body.smoke else "FakeLLM",
                    "runtime": "LangGraph",
                    "llm_backend": "fake" if body.smoke else settings.llm_backend,
                    "revision": revision,
                    "source_sha256": hashlib.sha256(
                        b"".join(
                            p.relative_to(ROOT).as_posix().encode() + p.read_bytes()
                            for p in sorted((ROOT / "devpilot").rglob("*.py"))
                        )
                    ).hexdigest(),
                    "created_at": datetime.now(UTC).isoformat(),
                    "run_id": None,
                }
                if reserve:
                    job.update(managed=True, status="waiting" if delay else "queued")
                    reserve(job)
                    if delay:
                        return job
                try:
                    return launch(job)
                except (OSError, psutil.Error) as exc:
                    job.update(status="interrupted", error="启动失败，请检查工作台配置")
                    persist(job)
                    raise HTTPException(409, job["error"]) from exc
        except LockBusy as exc:
            raise HTTPException(409, "任务启动中") from exc

    @app.get("/api/jobs/{job_id}")
    def detail(job_id: str):
        job = get_job(job_id)
        if job["status"] == "interrupted":
            job["recovery"] = recovery(job)
        for name, file in [
            ("result", "result.json"),
            ("evaluation", "eval_result.json"),
            ("requests", "llm-requests.json"),
            ("comparison", "comparison.json"),
        ]:
            p = artifact(job, file)
            job[name] = read_json(p) if p else None
        return json.loads(redact(json.dumps(job), (settings.api_key,)))

    @app.get("/api/jobs/{job_id}/events")
    def events(job_id: str, cursor: int = 0, offset: int | None = None):
        get_job(job_id)
        p = jobs / (job_id + ".events.jsonl")
        values = []
        if not p.is_file():
            legacy_path = artifact(get_job(job_id), "trace.jsonl")
            if legacy_path:
                p = legacy_path
        position = count = 0
        if p.is_file():
            with p.open("rb") as stream:
                if offset is not None and 0 <= offset <= p.stat().st_size:
                    stream.seek(offset)
                    position = offset
                while len(values) < 500:
                    line = stream.readline()
                    if not line:
                        break
                    try:
                        value = json.loads(line)
                    except ValueError:
                        if not line.endswith(b"\n"):
                            break
                        position = stream.tell()
                        continue
                    position = stream.tell()
                    if offset is not None or count >= cursor:
                        values.append(value)
                    count += 1
        if offset is not None:
            return {"events": values, "offset": position}
        return {"events": values, "cursor": count}

    @app.get("/api/jobs/{job_id}/diff")
    def diff(job_id: str):
        job = get_job(job_id)
        p = artifact(job, "final.diff")
        if p:
            return {"diff": redact(p.read_text(encoding="utf-8"), (settings.api_key,))}
        manifest = artifact(job, "trusted/manifest.json")
        if job["status"] != "failed" or not manifest:
            return {"diff": ""}

        from devpilot.verification.evidence import materialize_candidate

        repo = Path(settings.workspace_root).resolve() / job["run_id"] / "repo"
        baseline = manifest.parent / "baseline"
        try:
            for path in (repo, baseline):
                if not path.is_dir() or path.resolve() != path:
                    raise ValueError("Invalid snapshot path")
            with tempfile.TemporaryDirectory() as tmp:
                _, patch, _ = materialize_candidate(repo, manifest.parent, Path(tmp))
            return {"diff": redact(patch, (settings.api_key,)), "diagnostic": True}
        except (OSError, ValueError, RuntimeError, KeyError):
            return {"diff": "", "unavailable": True}

    @app.post("/api/jobs/{job_id}/compare")
    def compare(job_id: str):
        job = get_job(job_id)
        if (
            job["mode"] != "real"
            or job["task"]["id"] != "DEV-001"
            or job["status"] not in {"completed", "failed"}
            or not job.get("run_id")
        ):
            raise HTTPException(400, "仅支持已结束的真实 DEV-001 运行")
        from devpilot.web.compare import compare_run

        try:
            return compare_run(job, settings)
        except (ValueError, OSError) as exc:
            raise HTTPException(400, redact(str(exc), (settings.api_key,))) from exc

    dist = ROOT.parent / "web" / "dist"
    if dist.is_dir():
        app.mount("/assets", StaticFiles(directory=dist / "assets"), name="assets")

        @app.get("/")
        def index():
            return FileResponse(dist / "index.html")

    return app


def main():
    import os

    import uvicorn

    os.chdir(ROOT)
    uvicorn.run(create_app(), host="127.0.0.1", port=8765)


if __name__ == "__main__":
    main()
