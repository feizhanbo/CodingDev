"""Replay S5.1 receipt decisions offline. No tools, provider calls or writes to the archive."""

import argparse
import json
import sqlite3
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

import ormsgpack

from devpilot.application import intake
from devpilot.application.readonly import _sources
from devpilot.domain.decision import AgentDecision
from devpilot.domain.intent import IntentResult, TaskDraft
from devpilot.domain.state import DevPilotState
from devpilot.evals.benchmark import packaged_baseline
from devpilot.runtime.base import RuntimeConfig
from devpilot.runtime.shared import planning, strategy
from devpilot.runtime.shared.state_manager import StateManager
from devpilot.settings import Settings
from devpilot.tools.context import ToolResult


def checkpoints(path):
    uri = path.resolve().as_uri() + "?mode=ro&immutable=1"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        sql = """SELECT checkpoint_id,channel,value FROM writes
        WHERE channel IN ('recovery','decision','domain') AND type='msgpack'
        ORDER BY checkpoint_id,idx"""
        previous = None
        turn = {}
        for key, channel, value in db.execute(sql):
            if previous != key and turn:
                yield turn
                turn = {}
            previous = key
            turn[channel] = ormsgpack.unpackb(value, option=ormsgpack.OPT_NON_STR_KEYS)
        if turn:
            yield turn


def replay(path):
    # Retain the original action stream, even after the first redirect. This is
    # a comparison of policy decisions, not a prediction of the next LLM response.
    runtime = StateManager(RuntimeConfig())
    redirects = []
    changes = []
    state = None
    decision = None
    for frame in checkpoints(path):
        if "domain" not in frame or "recovery" not in frame:
            continue
        current = frame["domain"]
        if not state:
            state = DevPilotState.model_validate(current)
        if "decision" in frame:
            decision = AgentDecision.model_validate(frame["decision"])
            feedback = strategy.before_dispatch(state, decision)
            if feedback and feedback["reason"] == "read_loop":
                redirects.append(state.total_steps + 1)
        if state.total_steps == current["total_steps"]:
            continue
        if not decision or state.total_steps + 1 != current["total_steps"]:
            raise ValueError("Nonsequential checkpoint")
        workspace = frame["recovery"]["workspace"]
        raw = current["observations"][-1]
        if raw["name"] == "plan_update":
            planning.install(state, decision.plan_update, 10, workspace=workspace)
            changes.append(
                {
                    "step": current["total_steps"],
                    "writes": dict(state.progress.writes),
                    "suite": state.progress.suite_step,
                    "ready": not planning.outstanding(state),
                }
            )
        if raw["source"] == "tool":
            action = decision.action
            if not action or action.tool != raw["name"]:
                raise ValueError("Mismatched tool receipt")
            result = ToolResult(
                success=raw["success"], data=raw.get("data"), error=raw.get("summary")
            )
            runtime.apply_tool_result(state, result, action.tool, 0)
            strategy.diagnosis(state, action)
            planning.record(state, action, result, workspace=workspace)
        else:
            from devpilot.domain.state import Observation

            runtime.add_observation(state, Observation.model_validate(raw))
        state.repair_required = current["repair_required"]
        decision = None
    if not state:
        raise ValueError("No state")
    return state.task.id, {
        "checkpoint_steps": state.total_steps,
        "plan_updates": changes,
        "read_redirects": redirects,
    }


def inspect_clarification(cfg, thread):
    # Replay the actual first classifier result, stub only the optional
    # second opinion. A synthetic draft checks routing, never model quality.
    messages = thread["messages"][:-1]
    asked = IntentResult.model_validate(thread["result"])
    reply = messages[-1]["content"]
    candidate = IntentResult(
        intent=asked.intent,
        goal=asked.goal,
        draft=TaskDraft(title="offline", description=reply, acceptance_criteria=[reply]),
    )
    with patch.object(intake, "request_json", side_effect=[asked, candidate]) as stub:
        turn = intake.intake(cfg, messages, [], classify_only=True)
    draft = turn["result"].get("draft")
    return bool(
        stub.call_count == 2
        and turn["status"] == "draft"
        and draft
        and draft["acceptance_criteria"] == [reply]
        and all(any(q in n for n in draft["assumptions"]) for q in asked.questions)
    )


def inspect_questions(folder):
    cfg = Settings(_env_file=None, base_repo=str(packaged_baseline()))
    counts = {"questions": 0, "citations": 0, "retained": 0, "source_json_chars": 0}
    routing = {}
    ledger = json.loads((folder / "ledger.json").read_bytes())
    uri = (folder / "runs/workbench.sqlite3").resolve().as_uri() + "?mode=ro&immutable=1"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        for row in ledger["rows"]:
            if row["kind"] != "conversation":
                continue
            thread = json.loads(
                db.execute("select data from threads where id=?", (row["thread"],)).fetchone()[0]
            )
            if row["expected"] == "clarify":
                if thread["result"]["questions"]:
                    routing[row["sample"]] = inspect_clarification(cfg, thread)
                continue
            goal = (
                thread["result"]["goal"] if thread["answer"] else thread["messages"][0]["content"]
            )
            sources = _sources(cfg, goal)
            counts["questions"] += 1
            counts["source_json_chars"] += len(json.dumps(sources, ensure_ascii=False))
            seen = {
                (key, int(line.split(":", 1)[0]))
                for key, lines in sources.items()
                for line in lines
            }
            for c in (thread["answer"] or {}).get("citations", []):
                counts["citations"] += 1
                counts["retained"] += int((c["path"], c["line"]) in seen)
            if row["sample"] in {"explain-review-4", "review-review-3"}:
                lines = (57, 66, 67) if row["expected"] == "explain" else (93, 96, 98)
                counts[row["sample"]] = all(
                    ("app/services/order_service.py", i) in seen for i in lines
                )
    if set(routing) != {f"clarify-review-{i}" for i in (4, 6, 10)} or not all(routing.values()):
        raise ValueError(f"Clarification routing regression: {routing}")
    if (
        counts["questions"] != 15
        or counts["citations"] != counts["retained"]
        or not counts["retained"]
        or not counts.get("explain-review-4")
        or not counts.get("review-review-3")
    ):
        raise ValueError(f"Retrieval regression: {counts}")
    return {"retrieval": counts, "stubbed_clarification_routing": routing}


def run(root):
    runs = dict(
        replay(path)
        for group in [root, root / "diagnostic"]
        for path in sorted((group / "runs").glob("run_*/graph.sqlite"))
    )
    if set(runs) != {"PILOT", "DEV-001", "DEV-002", "DEV-004", "DEV-005"}:
        raise ValueError("Expected one preflight and four diagnostic cases")
    for key in ["PILOT", "DEV-001", "DEV-004"]:
        if not runs[key]["plan_updates"][-1]["ready"]:
            raise ValueError(f"Missing receipts for {key}")
    for key in ["DEV-002", "DEV-005"]:
        if not runs[key]["read_redirects"]:
            raise ValueError(f"No redirect for {key}")
    return {"runs": runs, **inspect_questions(root / "formal")}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    print(json.dumps(run(parser.parse_args().archive), indent=2))
