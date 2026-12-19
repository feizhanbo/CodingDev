"""Local, versioned intake. Only explicit confirmation calls the job launcher."""

import hashlib
import json
import re
from contextlib import contextmanager
from pathlib import Path

from fastapi import HTTPException
from pydantic import Field

from devpilot.application.intake import intake
from devpilot.domain.intent import Contract, Line, TaskDraft
from devpilot.llm.intent import IntakeError
from devpilot.security import redact
from devpilot.storage import RunLock, atomic_write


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


def register(app, settings, enqueue, get_job):
    root = Path(settings.runs_root).resolve() / "conversations"

    def file(cid):
        if not re.fullmatch("[a-f0-9]{32}", cid):
            raise HTTPException(404, "会话不存在")
        p = root / (cid + ".json")
        if p.resolve() != p:
            raise HTTPException(400, "会话路径无效")
        return p

    def load(cid):
        p = file(cid)
        if not p.is_file():
            raise HTTPException(404, "会话不存在")
        return json.loads(p.read_text(encoding="utf8"))

    def save(c):
        atomic_write(file(c["id"]), json.dumps(c, ensure_ascii=False))

    @contextmanager
    def locked(cid):
        try:
            with RunLock(file(cid).with_suffix(".lock")):
                yield
        except BlockingIOError as exc:
            raise HTTPException(409, "会话正在处理") from exc

    def check(c, body):
        if c["revision"] != body.revision or c.get("job_id"):
            raise HTTPException(409, "会话已更新或已执行，请刷新")

    def turn(c, message):
        if not settings.api_key:
            raise HTTPException(400, "请先配置模型 API Key")
        if c["turns"] >= 8:
            raise HTTPException(409, "会话已达上限，请新建会话")
        c["turns"] += 1
        c["revision"] += 1
        history = c["messages"]
        history.append({"role": "user", "content": redact(message, (settings.api_key,))})
        draft = (c.get("result") or {}).get("draft")
        if draft:
            history[-2]["content"] = json.dumps(draft, ensure_ascii=False)
        c.update(status="interrupted", result=None, answer=None)
        save(c)
        try:
            result = intake(settings, history, c["metrics"])
            c.update(
                json.loads(redact(json.dumps(result, ensure_ascii=False), (settings.api_key,)))
            )
            r = c["result"]
            if r["questions"]:
                c["clarifications"] += 1
                if c["clarifications"] > 3:
                    c["status"] = "manual"
            reply = (c["answer"] or {}).get("answer") or "\n".join(r["questions"]) or r["goal"]
        except IntakeError as exc:
            c["status"] = "error"
            reply = str(exc)
        c["messages"].append({"role": "assistant", "content": reply})
        save(c)
        return c

    @app.post("/api/conversations")
    def create(body: Create):
        cid = hashlib.sha256(body.key.encode()).hexdigest()[:32]
        with locked(cid):
            if file(cid).exists():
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
            if c.get("execution_key") == body.key and c["revision"] == body.revision:
                return get_job(c["job_id"])
            check(c, body)
            if c["status"] != "draft":
                raise HTTPException(409, "请先完成需求澄清")
            draft = TaskDraft.model_validate(c["result"]["draft"])

            def reserve(jid):
                c.update(job_id=jid, execution_key=body.key, status="submitted")
                save(c)

            return enqueue(
                draft,
                {
                    "conversation_id": cid,
                    "revision": body.revision,
                    "intent": c["result"]["intent"],
                },
                reserve,
            )
