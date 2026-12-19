"""Install and check the built wheel from a directory outside the source tree."""

from __future__ import annotations

import os
import subprocess
import tempfile
from pathlib import Path

repo = Path(__file__).resolve().parents[1]
wheel = next((repo / "devpilot" / "dist").glob("devpilot-*.whl"))
with tempfile.TemporaryDirectory(prefix="devpilot-wheel-") as tmp:
    root = Path(tmp)
    env = root / "venv"
    # Reuse the frozen dependency set. A fresh CI cache need not contain index metadata.
    subprocess.run(
        ["uv", "sync", "--offline", "--frozen", "--no-install-project", "--python", "3.12"],
        cwd=repo / "devpilot",
        env={**os.environ, "UV_PROJECT_ENVIRONMENT": str(env)},
        check=True,
    )
    python = env / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    subprocess.run(
        ["uv", "pip", "install", "--offline", "--no-deps", "--python", str(python), str(wheel)],
        check=True,
    )
    subprocess.run(["uv", "pip", "check", "--python", str(python)], check=True)
    code = """
from pathlib import Path
import devpilot
from devpilot.evals.runner import EvalRunner
from typer.testing import CliRunner
from devpilot.cli import app
assert Path(devpilot.__file__).is_relative_to(Path.cwd() / 'venv')
for args in (["list"], ["validate"], ["show", "bug-fix", "--body"]):
    check = CliRunner().invoke(app, ["skills", *args])
    assert check.exit_code == 0 and "bug-fix" in check.output, check.output
r = EvalRunner('.')
assert len(list(r.issues_dir.glob('DEV-*.yaml'))) == 8
assert (r.hidden_tests_dir / 'DEV-002' / 'test_hidden_dev002.py').is_file()
from devpilot.evals.benchmark import load_manifest, verify_resources, packaged_baseline, prepare_task
assert len(load_manifest()['issues']) == 8
for issue in load_manifest()['issues']:
    verify_resources(issue)
assert len(load_manifest()["baseline_files"]) == 44
prepare_task(packaged_baseline(), Path.cwd() / "candidate", "DEV-007")
result = CliRunner().invoke(app, ['eval', '--help'])
assert result.exit_code == 0, result.output
result = CliRunner().invoke(app, ['resume', '--help'])
assert result.exit_code == 0, result.output
from devpilot.processes import run_process
from devpilot.security import process_environment
from devpilot.storage import RunLock
import sys
with RunLock(Path.cwd() / 'installed-run.lock'):
    process = run_process([sys.executable, '-c', "print('installed-process-ok')"],
        cwd=Path.cwd(), env=process_environment(), log=Path.cwd() / 'process.log', timeout=10)
assert process.exit_code == 0
assert 'installed-process-ok' in (Path.cwd() / 'process.log').read_text()
print('Installed wheel CLI and evaluation resources verified')
"""
    subprocess.run([str(python), "-I", "-c", code], cwd=root, check=True)
