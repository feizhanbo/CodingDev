"""Dependency-aware file plans. Progress is derived only from observed tool results."""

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


def install(state: DevPilotState, plan: ImplementationPlan, max_files: int):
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
        previous = old.get(step.id)
        if (
            previous
            and step.id in state.progress.writes
            and step.target == previous.target
            and step.criteria == previous.criteria
            and step.depends_on == previous.depends_on
            and set(step.depends_on) <= progress.writes.keys()
        ):
            progress.writes[step.id] = state.progress.writes[step.id]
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
    return (action.arguments.get("target") or ".") == "." and not action.arguments.get(
        "extra_args"
    )


def record(state: DevPilotState, action, result) -> bool:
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
        return True
    if not result.success or action.tool not in {"code.apply_patch", "code.create_file"}:
        return False
    progress.suite_step = None
    paths = (
        data.get("written_paths", []) if action.tool == "code.apply_patch" else [data.get("path")]
    )
    blocked = blocked_targets(state)
    for step in state.plan.steps:
        if step.target in paths and step.target not in blocked:
            progress.writes[step.id] = state.total_steps
    _refresh(state)
    return True


def outstanding(state: DevPilotState) -> str:
    if state.progress:
        for step in state.plan.steps:
            if step.status == "running":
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
