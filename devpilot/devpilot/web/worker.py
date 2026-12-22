"""Isolated workbench execution process."""

import asyncio
import hashlib
import json
import os
import sys
import tempfile
from datetime import UTC, datetime
from pathlib import Path

from devpilot.application.factory import create_runtime
from devpilot.application.threads import config_digest
from devpilot.domain.task import DevelopmentTask
from devpilot.evals.runner import EvalRunner
from devpilot.persistence.threads import ThreadStore
from devpilot.runtime.contracts import RunRequest, WorkspaceStart
from devpilot.security import redact
from devpilot.web.server import read_json, save, workbench_settings
from devpilot.workspace.versions import Versions


async def run_with_cancel(operation, store, job):
    if not job.get("managed"):
        return await operation
    task = asyncio.create_task(operation)
    try:
        while not task.done():
            if store.cancelled(job["job_id"]):
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
                return None
            await asyncio.wait([task], timeout=0.5)
        return task.result()
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


async def execute(path, launch_id=None):
    store = ThreadStore(path.parent.parent) if path.parent.name == "web-jobs" else None

    def publish():
        if job.get("managed"):
            store.update(job)
        else:
            save(path, job)

    # Parent publishes the process identity before the worker writes job state.
    for _ in range(100):
        job = (store.job(path.stem) if store else {}) or read_json(path)
        if (
            job.get("pid")
            and job.get("launch_id") == launch_id
            and (launch_id is None or job.get("status") == "queued")
        ):
            break
        await asyncio.sleep(0.05)
    else:
        return
    settings = workbench_settings()
    if job.get("skill_binding"):
        options = job["skill_binding"]["options"]
        settings = settings.model_copy(
            update={"skill_mode": options["mode"], "skill_name": options["name"]}
        )
        settings._expected_binding = job["binding_sha256"]
    job.update(status="running", started_at=datetime.now(UTC).isoformat())
    if job.get("managed"):
        if not store.claim(job):
            return
    else:
        publish()

    def event(kind, data):
        if kind == "run_started":
            job["run_id"] = data["run_id"]
            publish()
        record = {"event": kind, "data": data, "timestamp": datetime.now(UTC).isoformat()}
        with path.with_suffix(".events.jsonl").open("a", encoding="utf-8") as out:
            out.write(redact(json.dumps(record, ensure_ascii=False), (settings.api_key,)) + "\n")

    try:
        if job["mode"] == "real" and job["task"]["id"].startswith("DEV-"):
            evaluator = EvalRunner(settings=settings)
            result = await evaluator.run_eval(job["task"]["id"], on_event=event)
            job.update(
                status="completed" if result.task_success else "failed",
                error=None if result.task_success else (result.error or result.evaluation_reason),
            )
        else:
            if (
                job.get("managed")
                and config_digest(settings) != job["task"]["metadata"]["config_digest"]
            ):
                raise ValueError("项目、模型或运行配置已变化，请重新确认任务")
            runtime = create_runtime(settings=settings, fake=job["mode"] == "smoke", on_event=event)
            if job.get("resume"):
                with path.with_suffix(".events.jsonl").open("a", encoding="utf-8") as stream:
                    stream.write("\n")
                event("resume_requested", {"run_id": job["run_id"]})
                operation = runtime.resume(job["run_id"])
            else:
                task = DevelopmentTask.model_validate(job["task"])
                start = None
                if job.get("managed"):
                    source = Versions(settings).open(task.metadata["base_snapshot"])
                    start = WorkspaceStart(source=str(source))
                operation = runtime.execute(RunRequest(task, workspace_start=start))
            outcome = await run_with_cancel(operation, store, job)
            if outcome is None:
                job.update(status="cancelled", finished_at=datetime.now(UTC).isoformat())
                publish()
                return
            result = outcome.result
            if job.get("managed") and result.status == "completed" and not result.artifact_errors:
                result_file = store.root / result.run_id / "result.json"
                job["result_sha256"] = hashlib.sha256(result_file.read_bytes()).hexdigest()
                job["modified_files"] = result.modified_files
            if result.artifact_errors:
                job.update(status="failed", error="运行证据保存不完整，请检查恢复文件")
            else:
                job.update(status=result.status, error=result.error)
    except Exception as exc:
        job.update(
            status="interrupted" if job.get("resume") else "failed",
            error=redact(str(exc), (settings.api_key,)),
        )
    job["finished_at"] = datetime.now(UTC).isoformat()
    publish()


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="devpilot-worker-") as temp:
        # pytest and any subprocesses use process-specific scratch space.
        os.environ.update(TMPDIR=temp, TMP=temp, TEMP=temp)
        tempfile.tempdir = temp
        asyncio.run(execute(Path(sys.argv[1]), sys.argv[2]))
