"""Deterministic pre-dispatch decisions derived from the checkpointed run history."""

from __future__ import annotations

import hashlib
import json

from devpilot.domain.decision import AgentDecision, ToolAction
from devpilot.domain.state import DevPilotState, Observation
from devpilot.runtime.shared import planning

WRITES = {"code.apply_patch", "code.create_file"}

GUIDANCE = {
    "imports": "Check package layout, import paths and the failing module before changing code.",
    "signature": "Compare the failing call with the current definition and all direct callers.",
    "assertion": "Compare expected and actual values and trace the failing input to its producer.",
    "syntax": "Inspect the reported source lines and correct syntax or indentation.",
    "dependency": "Finish the prerequisite files or correct the dependencies in plan_update.",
    "patch": "Read the current target lines and rebuild a smaller patch with exact context.",
    "resource": "Check timeout or output limits. Narrow the test scope to diagnose the problem.",
    "collection": "Check the selected test path, discovery rules and collection errors.",
    "other": "Inspect the original failure and collect more evidence before retrying.",
}


def classify(obs: Observation) -> str:
    if obs.name == "code.apply_patch":
        if "prerequisite" in obs.summary:
            return "dependency"
        return "patch"
    data = obs.data or {}
    if data.get("exit_code") == -1:
        return "resource"
    report = data.get("test_failure") or {}
    kinds = {error.get("type") for error in report.get("errors", [])}
    for category, names in (
        ("syntax", {"SyntaxError", "IndentationError", "TabError"}),
        ("imports", {"ImportError", "ModuleNotFoundError"}),
        ("signature", {"TypeError", "AttributeError"}),
        ("assertion", {"AssertionError"}),
    ):
        if kinds & names:
            return category
    return "collection" if data.get("exit_code") in {2, 4, 5} else "other"


def fingerprint(action: ToolAction) -> str:
    args = action.arguments
    if action.tool == "test.run":
        extra = args.get("extra_args") or []
        args = [args.get("target") or ".", [flag for flag in extra if flag != "-q"]]
    elif action.tool == "code.apply_patch":
        args = str(args.get("patch", "")).rstrip("\n")
    payload = json.dumps([action.tool, args], sort_keys=True)
    return hashlib.sha256(payload.encode()).hexdigest()


def changed(obs: Observation) -> bool:
    if not obs.success or obs.name not in WRITES:
        return False
    data = obs.data or {}
    if obs.name == "code.create_file":
        return bool(data.get("path"))
    return bool(data.get("written_paths", data.get("modified_files")))


def repeated_after_change(state: DevPilotState) -> bool:
    """Compare named failing tests across real edits, ignoring unrelated diagnostics."""
    current = state.observations[-1]
    report = (current.data or {}).get("test_failure") or {}
    failed = set(report.get("failed_tests") or [])
    if not failed:
        return False
    edited = False
    for earlier in reversed(state.observations[:-1]):
        if changed(earlier):
            edited = True
        if earlier.name != "test.run":
            continue
        data = earlier.data or {}
        if earlier.success and data.get("full_suite"):
            break
        tests = (data.get("test_failure") or {}).get("failed_tests") or []
        if edited and failed.intersection(tests) and classify(earlier) == classify(current):
            return True
    return False


def guidance(obs: Observation) -> str:
    message = GUIDANCE[classify(obs)]
    if (obs.data or {}).get("repeated_after_change"):
        message += (
            " The same test still fails after an edit. Reconsider the previous hypothesis. "
            "Inspect a different caller, dependency or fixture before the next patch."
        )
    return message


def diagnosis(state: DevPilotState, action: ToolAction) -> dict | None:
    """Persist only a digest of the attempted arguments, never another copy of a patch."""
    obs = state.observations[-1]
    if obs.success and action.tool == "test.run" and obs.data is not None:
        obs.action_digest = fingerprint(action)
        obs.data["full_suite"] = planning.full_suite(action)
    if obs.success or not is_custom(state) or action.tool not in {"test.run", "code.apply_patch"}:
        return None
    category = classify(obs)
    obs.action_digest = fingerprint(action)
    repeated = action.tool == "test.run" and repeated_after_change(state)
    if repeated:
        obs.data["repeated_after_change"] = True
    return {
        "category": category,
        "message": guidance(obs),
        "step": obs.step_id,
        "repeated_after_change": repeated,
    }


def is_custom(state: DevPilotState) -> bool:
    return bool(state.task.metadata.get("conversation_id")) or state.task.id.startswith("CUSTOM-")


def missing_tests(state: DevPilotState) -> str:
    from devpilot.verification.evidence import is_test
    from devpilot.verification.verifier import requires_tests

    needs_tests = state.task.metadata.get("intent") == "test" or any(
        requires_tests(c) for c in state.task.acceptance_criteria
    )
    if needs_tests and not any(is_test(p) for p in state.modified_files):
        return (
            "Add a new tests/test_*.py module with code.create_file, then run the full suite. "
            "Do not edit baseline tests."
        )
    return ""


def repeated_target(state: DevPilotState, action: ToolAction) -> dict | None:
    if state.repair_required or not state.modified_files:
        return None
    key = fingerprint(action)
    for obs in reversed(state.observations):
        if changed(obs) or obs.name == "verification_failed":
            break
        if obs.name != "test.run":
            continue
        if not obs.success:
            break
        if obs.action_digest == key and not (obs.data or {}).get("full_suite"):
            advice = after_full_pass(state)
            if advice:
                return advice
            next_step = missing_tests(state) or planning.outstanding(state)
            return {
                "reason": "unchanged_pass",
                "required_next_behavior": "complete_work",
                "message": f"Targeted tests passed at step {obs.step_id}. "
                + (next_step or "Run test.run with empty arguments for the full suite."),
            }
    return None


def after_full_pass(state: DevPilotState) -> dict | None:
    """Advise on current receipts only. Never accept work on the model's behalf."""
    if state.repair_required or not state.modified_files:
        return None
    for obs in reversed(state.observations):
        if changed(obs) or obs.name == "verification_failed":
            return None
        if obs.name != "test.run":
            continue
        if not obs.success:
            return None
        if (obs.data or {}).get("full_suite"):
            break
    else:
        return None

    if state.progress and state.progress.suite_step is None:
        # A revised plan needs its own full-suite receipt.
        return None
    remaining = missing_tests(state) or planning.outstanding(state)
    return {
        "reason": "unchanged_pass",
        "required_next_behavior": "complete_work" if remaining else "finish",
        "message": f"Full suite passed at step {obs.step_id}. "
        + (
            remaining or "If all criteria are met, request finish now for independent verification."
        ),
    }


def before_dispatch(state: DevPilotState, decision: AgentDecision) -> dict | None:
    """Return actionable feedback without invoking a tool or spending a test retry."""
    if decision.plan_update:
        return None
    action = decision.action
    if action and action.tool == "test.run":
        return_on_pass = (
            after_full_pass(state)
            if planning.full_suite(action)
            else repeated_target(state, action)
        )
        if return_on_pass:
            return return_on_pass
    if not is_custom(state):
        return None
    if decision.finish or (action and action.tool in WRITES):
        reason = planning.required(state)
        if reason and not state.progress:
            return {
                "reason": "file_plan_required",
                "required_next_behavior": "plan_update",
                "message": reason,
            }
    if not action or action.tool not in {"test.run", "code.apply_patch"}:
        return None
    key = fingerprint(action)
    for obs in reversed(state.observations):
        if changed(obs):
            break
        if obs.name != action.tool:
            continue
        if obs.success and action.tool == "test.run" and (obs.data or {}).get("full_suite"):
            break
        if obs.action_digest != key or obs.success:
            continue
        category = classify(obs)
        if category in {"other", "resource", "dependency"}:
            continue
        return {
            "reason": "unchanged_failure",
            "required_next_behavior": "inspect_or_correct",
            "message": f"Skipped unchanged {action.tool} from step {obs.step_id}. " + guidance(obs),
        }
    return None
