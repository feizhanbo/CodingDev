"""Local, versioned intake. Only explicit confirmation calls the job launcher."""

import hashlib
import json
import re
from contextlib import contextmanager
from pathlib import Path

from fastapi import HTTPException, Response
from pydantic import Field

from devpilot.application.threads import Threads
from devpilot.domain.intent import Contract, Line, TaskDraft
from devpilot.security import redact
from devpilot.storage import LockBusy, RunLock


class Create(Contract):
    message: Line
    key: str = Field(pattern=r"^[a-zA-Z0-9_-]{16,80}$")


class Version(Contract):
    revision: int = Field(ge=1)


class Message(Version):
    message: Line


class Edit(Version):
    draft: TaskDraft


class Execute(Version):
    key: str = Field(pattern=r"^[a-zA-Z0-9_-]{16,80}$")


class Review(Version):
    job_id: str
    accept: bool
    checked: list[int] = Field(default_factory=list, max_length=30)
    note: str = Field(default="", max_length=2000)


class Restart(Version):
    index: int | None = None


class Rename(Version):
    title: str = Field(min_length=1, max_length=200)
    archived: bool = False


def register(app, settings, enqueue, get_job):
    service = Threads(settings)
    store = service.store
    store.migrate()
    root = Path(settings.runs_root).resolve() / "conversations"

    def file(cid):
        if not re.fullmatch("[a-f0-9]{32}", cid):
            raise HTTPException(404, "会话不存在")
        p = root / (cid + ".json")
        if p.resolve() != p:
            raise HTTPException(400, "会话路径无效")
        return p

    def load(cid):
        file(cid)
        c = store.get(cid)
        if not c:
            raise HTTPException(404, "会话不存在")
        return c

    save = store.save

    @contextmanager
    def locked(cid):
        try:
            with RunLock(file(cid).with_suffix(".lock")):
                yield
        except (ValueError, KeyError, OSError) as exc:
            raise HTTPException(
                409, str(exc) if isinstance(exc, ValueError) else "操作失败，请检查版本或存储"
            ) from exc
        except LockBusy as exc:
            raise HTTPException(409, "会话正在处理") from exc

    def check(c, body):
        if c["revision"] != body.revision or c.get("job_id") or c.get("archived"):
            raise HTTPException(409, "会话已更新或已执行，请刷新")

    def turn(c, message):
        if not settings.api_key:
            raise HTTPException(400, "请先配置模型 API Key")
        if c["turns"] >= 8:
            raise HTTPException(409, "本轮已达上限，请开始新一轮需求")
        return service.turn(c, message)

    @app.get("/api/conversations")
    def listing(q: str = "", archived: bool = False, offset: int = 0, limit: int = 50):
        return store.history(q, archived, max(0, offset), max(1, min(limit, 100)))

    @app.patch("/api/conversations/{cid}")
    def rename(cid: str, body: Rename):
        with locked(cid):
            c = load(cid)
            if c["revision"] != body.revision or c.get("job_id"):
                raise HTTPException(409, "会话已变更或正在执行")
            c.update(
                title=redact(body.title, (settings.api_key,)),
                archived=body.archived,
                revision=c["revision"] + 1,
            )
            save(c)
            return c

    @app.post("/api/conversations/{cid}/restart")
    def restart(cid: str, body: Restart):
        with locked(cid):
            c = load(cid)
            check(c, body)
            return service.restart(c, body.index)

    @app.post("/api/conversations/{cid}/review")
    def review(cid: str, body: Review):
        with locked(cid):
            c = load(cid)
            if c["revision"] != body.revision or c.get("job_id") != body.job_id:
                raise HTTPException(409, "请刷新后重新核对任务")
            return service.review(c, get_job(body.job_id), body.accept, body.checked, body.note)

    @app.get("/api/conversations/{cid}/export/{index}")
    def export(cid: str, index: int, cumulative: bool = False, bundle: bool = False):
        c = load(cid)
        if not 0 <= index < len(c.get("history", [])) or not c["history"][index].get("snapshot"):
            raise HTTPException(404, "找不到已接受的版本")
        item = c["history"][index]
        with locked(cid):
            if bundle:
                return Response(
                    service.versions.bundle(c["initial"], item),
                    media_type="application/zip",
                    headers={"Content-Disposition": f'attachment; filename="{cid}-{index}.zip"'},
                )
            patch = service.versions.export(
                c["initial"] if cumulative else item["base"], item["snapshot"]
            )
        return Response(
            patch,
            media_type="application/octet-stream",
            headers={"Content-Disposition": f'attachment; filename="{cid}-{index}.patch"'},
        )

    @app.post("/api/conversations")
    def create(body: Create):
        cid = hashlib.sha256(body.key.encode()).hexdigest()[:32]
        with locked(cid):
            if store.get(cid):
                c = load(cid)
                if c["messages"][0]["content"] != redact(body.message, (settings.api_key,)):
                    raise HTTPException(409, "请求标识已使用")
                return c
            return turn(
                dict(id=cid, revision=0, messages=[], metrics=[], turns=0, clarifications=0),
                body.message,
            )

    @app.get("/api/conversations/{cid}")
    def read(cid: str):
        return load(cid)

    @app.get("/api/conversations/{cid}/messages")
    def messages(cid: str, offset: int = 0, limit: int = 50):
        rows = load(cid)["messages"]
        start = max(0, offset)
        return {"total": len(rows), "messages": rows[start : start + min(100, max(1, limit))]}

    @app.post("/api/conversations/{cid}/messages")
    def append(cid: str, body: Message):
        with locked(cid):
            c = load(cid)
            check(c, body)
            if c["status"] == "manual":
                raise HTTPException(409, "请改用手填任务")
            return turn(c, body.message)

    @app.patch("/api/conversations/{cid}/draft")
    def edit(cid: str, body: Edit):
        with locked(cid):
            c = load(cid)
            check(c, body)
            if c["status"] != "draft":
                raise HTTPException(409, "当前没有可编辑草稿")
            c["result"]["draft"] = json.loads(
                redact(body.draft.model_dump_json(), (settings.api_key,))
            )
            c["revision"] += 1
            save(c)
            return c

    @app.post("/api/conversations/{cid}/execute", status_code=202)
    def execute(cid: str, body: Execute):
        with locked(cid):
            c = load(cid)
            previous = store.confirmation(cid, body.key)
            if previous:
                if previous[0] != body.revision:
                    raise HTTPException(409, "确认标识已使用")
                return get_job(previous[1])
            if c.get("execution_key") == body.key and c["revision"] == body.revision:
                return get_job(c["job_id"])
            check(c, body)
            if c["status"] != "draft":
                raise HTTPException(409, "请先完成需求澄清")
            draft = TaskDraft.model_validate(c["result"]["draft"])

            def reserve(job):
                c.update(job_id=job["job_id"], execution_key=body.key, status="submitted")
                save(c, job)

            return enqueue(draft, service.prepare(c), reserve)
