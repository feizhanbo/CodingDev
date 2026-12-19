"""One request per graph turn. Human clarification occurs between turns."""

import re
from typing import TypedDict

from langgraph.graph import END, START, StateGraph
from langsmith import tracing_context

from devpilot.application.readonly import answer_question
from devpilot.domain.intent import IntentResult
from devpilot.llm.intent import CLASSIFY, request_json


class Turn(TypedDict, total=False):
    messages: list[dict]
    result: dict
    status: str
    answer: dict


def intake(settings, messages, metrics):
    def classify(state):
        r = request_json(settings, CLASSIFY, state["messages"], IntentResult, metrics)
        explicit_read = any(
            re.search(
                r"只读|只(?:需|要)?(?:解释|分析|审查|看看)"
                r"|(?:不要|禁止|不许|别)(?:做任何)?(?:改|修改|写)"
                r"|read.only|do not (?:edit|modify|change)|no changes",
                m["content"],
                re.I,
            )
            for m in state["messages"]
            if m["role"] == "user"
        )
        if explicit_read and r.draft:
            r = IntentResult(intent="explain", goal=state["messages"][-1]["content"][:2000])
        if r.questions:
            status = "clarify"
        elif r.intent == "unsupported":
            status = "unsupported"
        elif r.draft:
            status = "draft"
        else:
            status = "answer"
        return {"result": r.model_dump(), "status": status}

    def respond(state):
        return {"answer": answer_question(settings, state["result"]["goal"], metrics)}

    g = StateGraph(Turn)
    g.add_node("classify", classify)
    g.add_node("readonly", respond)
    g.add_edge(START, "classify")
    g.add_conditional_edges("classify", lambda s: "readonly" if s["status"] == "answer" else END)
    g.add_edge("readonly", END)
    with tracing_context(enabled=False):
        return g.compile().invoke({"messages": messages})
