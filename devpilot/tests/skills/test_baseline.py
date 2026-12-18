import hashlib
import json

from devpilot.application.bootstrap import initialize_components, load_issue
from devpilot.evals.benchmark import resource_root
from devpilot.settings import Settings


async def test_off_baseline(tmp_path):
    settings = Settings(
        _env_file=None, runs_root=str(tmp_path / "runs"), workspace_root=str(tmp_path / "ws")
    )
    runner = initialize_components(fake=True, settings=settings)
    task = load_issue(str(resource_root() / "issues/DEV-001.yaml"))
    calls = []
    decide = runner.agent.decide

    async def capture(messages):
        decision = await decide(messages)
        calls.append(
            (
                decision.action.tool if decision.action else "finish",
                hashlib.sha256(json.dumps([m.content for m in messages]).encode()).hexdigest(),
            )
        )
        return decision

    runner.agent.decide = capture
    result = await runner.run(task)
    assert calls[0][1] == "4e86d9261a7f0eb403a3c47d5173b9ffb30ac03b53e682655c0c6c63279aaa54"
    assert [name for name, _ in calls] == [
        "repo.search_code",
        "repo.read_file",
        "code.apply_patch",
        "test.run",
        "code.apply_patch",
        "code.create_file",
        "test.run",
        "finish",
    ]
    assert result.verification["success"]
    assert len(runner.registry.names) == 8
    diff = tmp_path / "runs" / result.run_id / "final.diff"
    assert hashlib.sha256(diff.read_bytes()).hexdigest() == result.verification["diff_sha256"]
    assert result.status == "completed"
