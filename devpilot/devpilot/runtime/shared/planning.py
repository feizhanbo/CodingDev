"""Dependency-aware file plans. Progress is derived only from observed tool results."""

import hashlib
import json
import re

from devpilot.domain.plan import ImplementationPlan
from devpilot.domain.state import DevPilotState, PlanProgress
from devpilot.security import forbidden


def needs_test_file(state: DevPilotState) -> bool:
    from devpilot.verification.verifier import requires_tests

    task = state.task
    return bool(task.metadata.get("conversation_id")) and any(
        requires_tests(c) for c in task.acceptance_criteria
    )


def trigger(state: DevPilotState) -> str:
    """Apply the planning policy to confirmed natural-language development tasks."""
    task = state.task
    if not task.metadata.get("conversation_id"):
        return ""
    text = " ".join([task.title, task.description, *task.acceptance_criteria])
    if needs_test_file(state) and task.metadata.get("intent") in {"feature", "bugfix", "optimize"}:
        return "implementation_tests"
    elif len(task.acceptance_criteria) >= 3:
        return "criteria_count"
    elif len(set(re.findall(r"[a-zA-Z0-9_./-]+\.py(?![a-zA-Z0-9_])", text))) >= 2:
        return "multiple_paths"
    return ""


def required(state: DevPilotState) -> str:
    reason = {
        "implementation_tests": "Implementation and new tests requested.",
        "criteria_count": "Three or more acceptance criteria.",
        "multiple_paths": "Multiple Python paths mentioned.",
    }.get(trigger(state))
    if not reason:
        return ""
    return reason + " Inspect first, then submit a file plan_update before writing or finishing."


def blocked_targets(state: DevPilotState) -> set[str]:
    if not state.progress:
        return set()
    return {
        step.target
        for step in state.plan.steps
        if not state.progress.writes.keys() >= set(step.depends_on)
    }


def _validate(plan, criteria_count, max_files):
    if not 1 <= len(plan.steps) <= max_files:
        raise ValueError(f"Use between 1 and {max_files} file steps")
    targets = {}
    ids = set()
    coverage = set()
    for step in plan.steps:
        path = step.target or ""
        label = f"Step {step.id}"
        if not path.strip():
            raise ValueError(
                f"{label}: missing target. Specify one file to write or remove this step. "
                "Put checks in verification_hint, not a separate step."
            )
        if (
            len(path) > 300
            or forbidden(path)
            or path.startswith("/")
            or ":" in path
            or "\\" in path
            or not path.isprintable()
            or any(p in {"", ".", ".."} for p in path.split("/"))
        ):
            raise ValueError(f"{label}: unsafe target. Use an allowed relative file path.")
        if path in targets:
            raise ValueError(
                f"{label}: duplicate target {path!r} from step {targets[path]}. "
                "Merge both steps and their criteria. Update dependent IDs."
            )
        if step.id <= 0 or step.id in ids:
            raise ValueError("Use unique positive step IDs")
        if not set(step.depends_on) <= ids:
            raise ValueError("List prerequisites before dependents and reference earlier IDs only")
        if (
            not step.description.strip()
            or len(step.description) + len(step.verification_hint or "") > 500
        ):
            raise ValueError("Use concise nonempty file step descriptions")
        ids.add(step.id)
        targets[path] = step.id
        coverage.update(step.criteria)
    if coverage != set(range(1, criteria_count + 1)):
        raise ValueError(f"Cover all acceptance criteria with numbers 1 through {criteria_count}")


def _snapshot_id(workspace):
    return hashlib.sha256(json.dumps(workspace, sort_keys=True).encode()).hexdigest()


def _receipt(state, number):
    return next(
        (
            o
            for o in reversed(state.observations)
            if o.step_id == number and o.source == "tool" and o.success
        ),
        None,
    )


def _replacement(state, step):
    """Only explicit test creation under this revision can replace its pending test."""
    for obs in reversed(state.observations):
        data = obs.data or {}
        if (
            obs.source == "tool"
            and obs.success
            and obs.name == "code.create_file"
            and data.get("alternate_for") == [state.plan.revision, step.id]
        ):
            yield obs


def _carry(state, previous, step, writes, workspace):
    if (
        not previous
        or previous.criteria != step.criteria
        or previous.depends_on != step.depends_on
        or not set(step.depends_on) <= writes.keys()
    ):
        return None
    if previous.target == step.target:
        number = state.progress.writes.get(step.id)
        if number is None or workspace is None:
            return number
        receipt = _receipt(state, number)
    else:
        receipt = next(
            (o for o in _replacement(state, step) if o.data["path"] == step.target), None
        )
        if not receipt or workspace is None:
            return None
        if any(writes[d] >= receipt.step_id for d in step.depends_on):
            return None
    if receipt:
        recorded = (receipt.data or {}).get("write_hashes", {}).get(step.target)
        if recorded and recorded == workspace.get(step.target):
            return receipt.step_id
    return None


def _suite_valid(state, plan, progress, workspace):
    if not state.progress or state.progress.suite_step is None or state.repair_required:
        return False
    if len(plan.steps) != len(state.plan.steps) or len(progress.writes) != len(plan.steps):
        return False
    number = state.progress.suite_step
    if any(n >= number for n in progress.writes.values()):
        return False
    if workspace is None:
        return False
    obs = _receipt(state, number)
    return bool(
        obs
        and obs.name == "test.run"
        and (obs.data or {}).get("suite_snapshot") == _snapshot_id(workspace)
    )


def install(state: DevPilotState, plan: ImplementationPlan, max_files: int, *, workspace=None):
    """Validate the entire replacement before changing the previous plan."""
    tracked = any(s.target is not None or s.depends_on or s.criteria for s in plan.steps)
    if not tracked and required(state):
        raise ValueError("Provide target, criteria and depends_on for each file step")
    if not tracked and not state.progress:
        state.plan = plan
        return
    _validate(plan, len(state.task.acceptance_criteria), max_files)
    if needs_test_file(state) or state.task.metadata.get("intent") == "test":
        from devpilot.verification.evidence import is_test

        if state.task.metadata.get("intent") == "test":
            for step in plan.steps:
                if not step.target.startswith("tests/") or not is_test(step.target):
                    raise ValueError(f"Step {step.id}: only new test modules under tests/ allowed")
        if not any(is_test(step.target) for step in plan.steps):
            raise ValueError("Include a new pytest module in the plan for the required tests")
    old = {s.id: s for s in state.plan.steps} if state.progress else {}
    progress = PlanProgress()
    for step in plan.steps:
        number = _carry(state, old.get(step.id), step, progress.writes, workspace)
        if number is not None:
            progress.writes[step.id] = number
    if _suite_valid(state, plan, progress, workspace):
        progress.suite_step = state.progress.suite_step
    revision = state.plan.revision + 1 if state.plan else 1
    state.plan = plan.model_copy(deep=True, update={"revision": revision})
    state.progress = progress
    _refresh(state)


def _refresh(state):
    blocked = blocked_targets(state)
    active = False
    for step in state.plan.steps:
        if step.id in state.progress.writes:
            step.status = "completed"
        elif step.target in blocked or active:
            step.status = "pending"
        else:
            step.status = "running"
            active = True


def full_suite(action) -> bool:
    return (action.arguments.get("target") or ".") == "." and not action.arguments.get("extra_args")


def record(state: DevPilotState, action, result, *, workspace=None) -> bool:
    """A successful tool receipt is evidence of a write, not business acceptance."""
    progress = state.progress
    if not progress:
        return False
    data = result.data or {}
    if action.tool == "test.run":
        if not result.success:
            progress.suite_step = None
        elif full_suite(action):
            progress.suite_step = state.total_steps
            if workspace is not None:
                obs = state.observations[-1]
                obs.data = {**(obs.data or {}), "suite_snapshot": _snapshot_id(workspace)}
        return True
    if not result.success or action.tool not in {"code.apply_patch", "code.create_file"}:
        return False
    progress.suite_step = None
    paths = (
        data.get("written_paths", []) if action.tool == "code.apply_patch" else [data.get("path")]
    )
    blocked = blocked_targets(state)
    if workspace is not None:
        from devpilot.verification.evidence import is_test

        obs = state.observations[-1]
        obs.data = {
            **(obs.data or {}),
            "write_hashes": {p: workspace[p] for p in paths if p in workspace},
        }
        path = data.get("path")
        active = [s for s in state.plan.steps if s.status == "running" and is_test(s.target)]
        if (
            action.tool == "code.create_file"
            and path
            and is_test(path)
            and path not in {s.target for s in state.plan.steps}
            and len(active) == 1
        ):
            obs.data["alternate_for"] = [state.plan.revision, active[0].id]
    for step in state.plan.steps:
        if step.target in paths and step.target not in blocked:
            progress.writes[step.id] = state.total_steps
    _refresh(state)
    return True


def outstanding(state: DevPilotState) -> str:
    if state.progress:
        for step in state.plan.steps:
            if step.status == "running":
                created = next(_replacement(state, step), None)
                if created:
                    return (
                        f"Test module {created.data['path']} created at {created.step_id}. "
                        f"If it implements step {step.id}, revise its target. "
                        "Keep IDs, criteria and dependencies."
                    )
                latest = next(
                    (o for o in reversed(state.observations) if o.name == "plan_update"), None
                )
                if latest and step.target in (latest.data or {}).get("protected_targets", []):
                    return (
                        f"Step {step.id} targets a protected baseline test. Use code.create_file "
                        "for a NEW tests/test_*.py module and update that step's target."
                    )
                return f"Write step {step.id} ({step.target}) or revise the file plan"
        if state.progress.suite_step is None:
            return "Fix outstanding failures and run test.run with empty arguments"
    return ""


def snapshot(state: DevPilotState):
    blocked = blocked_targets(state)
    return {
        "revision": state.plan.revision,
        "suite_step": state.progress.suite_step,
        "steps": [
            dict(
                id=s.id,
                target=s.target,
                description=s.description,
                criteria=s.criteria,
                depends_on=s.depends_on,
                status="blocked" if s.target in blocked else s.status,
                write_step=state.progress.writes.get(s.id),
            )
            for s in state.plan.steps
        ],
    }
