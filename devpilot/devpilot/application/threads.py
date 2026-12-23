"""Conversation use cases. Only accepted results become development context."""

import hashlib
import json
from pathlib import Path

from devpilot.application.intake import intake
from devpilot.llm.intent import IntakeError
from devpilot.persistence.threads import ThreadStore, now
from devpilot.security import redact
from devpilot.workspace.versions import Versions


def project_key(settings):
    return hashlib.sha256(str(Path(settings.base_repo).resolve()).encode()).hexdigest()


def config_digest(settings):
    # A queued job cannot silently move to another endpoint or interpreter.
    identity = (
        project_key(settings),
        settings.test_python,
        settings.base_url,
        settings.llm_backend,
        settings.model,
        settings.max_llm_requests,
        settings.max_run_seconds,
    )
    return hashlib.sha256(json.dumps(identity).encode()).hexdigest()


def accepted_memory(c):
    # Follow the selected branch of history, including explicit rollbacks.
    selected = c.get("head")
    rows = []
    constraints = []
    # Content can recur on different branches. Prefer explicit history edges
    # and fall back to digest matching only for legacy entries.
    index = c.get("head_index")
    history = c.get("history", [])
    for i in reversed(range(len(history))):
        if index is not None and i != index:
            continue
        item = history[i]
        if not selected or item.get("snapshot") != selected:
            continue
        selected = item["base"]
        index = item.get("parent_index")
        constraints.extend(item["constraints"])
        rows.append(f"{item['title']} ({item['snapshot'][:10]}): " + " / ".join(item["criteria"]))
    pinned = "\n".join(dict.fromkeys(constraints))
    # Never discard explicit constraints. If they alone exceed the budget the
    # caller must request a smaller scope instead of silently losing them.
    summary = pinned
    for row in rows:
        if len(summary) + len(row) > 5000:
            break
        summary += "\n" + row
    return summary.strip()


class Threads:
    def __init__(self, settings):
        self.settings = settings
        self.store = ThreadStore(settings.runs_root)
        self.versions = Versions(settings)
        self.key = project_key(settings)

    def turn(self, c, message):
        settings = self.settings
        if c.get("project", self.key) != self.key:
            raise ValueError("请切换回原项目")
        c["project"] = self.key
        c["turns"] += 1
        c["revision"] += 1
        history = c["messages"]
        history.append(
            {"role": "user", "content": redact(message, (settings.api_key,)), "at": now()}
        )
        c.setdefault("title", history[0]["content"][:64])
        draft = (c.get("result") or {}).get("draft")
        c.update(status="interrupted", result=None, answer=None)
        self.store.save(c)
        try:
            if c.get("head"):
                settings = settings.model_copy(
                    update={"base_repo": str(self.versions.open(c["head"]))}
                )
            context = history[c.get("turn_start", 0) :]
            if c.get("read_only"):
                context.insert(0, {"role": "user", "content": "本会话仅限只读"})
            if draft:
                context[-2] = {
                    "role": "assistant",
                    "content": json.dumps(draft, ensure_ascii=False),
                }
            memory = accepted_memory(c)
            if memory:
                context.insert(
                    0,
                    {"role": "assistant", "content": "已验收的历史需求，当前更正优先：\n" + memory},
                )
            if len(json.dumps(context, ensure_ascii=False)) > settings.max_context_chars - 4000:
                raise IntakeError("确认约束和本轮对话过长，请缩小需求范围")
            result = intake(settings, context, c["metrics"])
            c["read_only"] = bool(result.get("read_only"))
            data = json.loads(redact(json.dumps(result, ensure_ascii=False), (settings.api_key,)))
            for field in ("status", "result", "answer"):
                c[field] = data.get(field)
            if c["status"] == "draft" and not c.get("initial"):
                c["initial"] = c["head"] = self.versions.freeze(self.versions.project)
            r = c["result"]
            if r["questions"]:
                c["clarifications"] += 1
                if c["clarifications"] > 3:
                    c["status"] = "manual"
            reply = (c["answer"] or {}).get("answer") or "\n".join(r["questions"]) or r["goal"]
        except (IntakeError, OSError, ValueError) as exc:
            c.update(status="error", result=None, answer=None)
            reply = str(exc) if isinstance(exc, IntakeError) else "版本不可读取，请检查项目和备份"
        history.append({"role": "assistant", "content": reply, "at": now()})
        self.store.save(c)
        return c

    def prepare(self, c):
        if c.get("project", self.key) != self.key:
            raise ValueError("请切换回原项目")
        if c.get("read_only"):
            raise ValueError("只读会话无法提交开发")
        if not c.get("head"):
            raise ValueError("旧草稿没有代码基线，请再次发送需求后确认")
        self.versions.open(c["head"])
        return dict(
            conversation_id=c["id"],
            revision=c["revision"],
            intent=c["result"]["intent"],
            base_snapshot=c["head"],
            project=self.key,
            config_digest=config_digest(self.settings),
            memory=accepted_memory(c),
        )

    def review(self, c, job, accept, checked, note, criterion_notes=None):
        if c.get("legacy") or job["job_id"] != c.get("job_id"):
            raise ValueError("任务与会话不匹配")
        meta = job["task"]["metadata"]
        if (
            meta["conversation_id"] != c["id"]
            or meta["base_snapshot"] != c["head"]
            or self.key != meta["project"]
        ):
            raise ValueError("原始项目或版本已变化")
        if job["status"] not in {"completed", "failed", "cancelled", "interrupted"}:
            raise ValueError("请等待执行结束")
        task = job["task"]
        item = dict(
            job_id=job["job_id"],
            run_id=job.get("run_id"),
            title=task["title"],
            criteria=task["acceptance_criteria"],
            constraints=task["constraints"],
            base=c["head"],
            note=redact(note, (self.settings.api_key,)),
            at=now(),
            accepted=accept,
            status=job["status"],
            revision=meta["revision"],
            draft=c["result"]["draft"],
        )
        if criterion_notes and len(criterion_notes) != len(item["criteria"]):
            raise ValueError("逐项备注与验收条件不匹配")
        item["criterion_notes"] = [
            redact(text, (self.settings.api_key,)) for text in (criterion_notes or [])
        ]
        if accept:
            if sorted(checked) != list(range(len(item["criteria"]))):
                raise ValueError("请逐项核实验收条件")
            item["snapshot"] = self.versions.candidate(job)
            item["result_sha256"] = job["result_sha256"]
            item["modified_files"] = job["modified_files"]
            self.versions.export(c["head"], item["snapshot"])
            item["parent_index"] = c.get("head_index")
            c["head_index"] = len(c.get("history", []))
            c["head"] = item["snapshot"]
        item["checked"] = checked if accept else []
        c.setdefault("history", []).append(item)
        action = "已验收" if accept else "未采纳，保留原版本"
        c["messages"].append(
            dict(
                role="assistant", content=f"{action} · {item['title']} · {c['head'][:10]}", at=now()
            )
        )
        c.update(
            turns=0,
            clarifications=0,
            turn_start=len(c["messages"]),
            status="ready",
            revision=c["revision"] + 1,
            result=None,
            answer=None,
            job_id=None,
            execution_key=None,
        )
        self.store.save(c)
        return c

    def restart(self, c, index):
        if c.get("project", self.key) != self.key:
            raise ValueError("请切换回原项目")
        description = "新一轮需求"
        if index is not None:
            if index == -1:
                target = c.get("initial")
            elif 0 <= index < len(c.get("history", [])):
                target = c["history"][index].get("snapshot")
            else:
                target = None
            if not target:
                raise ValueError("未找到已验收版本")
            self.versions.open(target)
            c.setdefault("restores", []).append(dict(at=now(), before=c["head"], after=target))
            c["head_index"] = index
            c["head"] = target
            description = f"已切换至代码版本 {target[:10]}"
        c["messages"].append(dict(role="assistant", content=description, at=now()))
        c.update(
            turn_start=len(c["messages"]),
            turns=0,
            clarifications=0,
            revision=c["revision"] + 1,
            status="ready",
            result=None,
            answer=None,
        )
        self.store.save(c)
        return c
