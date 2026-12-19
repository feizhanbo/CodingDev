"""Check one trusted ShopFlow snapshot against independent HTTP cases, outside the agent."""

import argparse
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SERVICE = ROOT / "shopflow-order-service"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("snapshot", type=Path, help="ShopFlow tree containing app/")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        shutil.copytree(
            args.snapshot / "app",
            folder / "app",
            ignore=shutil.ignore_patterns("__pycache__"),
        )
        shutil.copyfile(SERVICE / "tests/conftest.py", folder / "conftest.py")
        shutil.copyfile(
            ROOT / "scripts/intake_checks/amount_cases.py", folder / "test_amount.py"
        )
        return subprocess.run(
            [
                sys.executable,
                "-I",
                "-m",
                "pytest",
                "-q",
                "--tb=short",
                "--rootdir=.",
                "-o",
                "pythonpath=.",
            ],
            cwd=folder,
            check=False,
            env={k: v for k, v in os.environ.items() if not k.startswith("DEVPILOT_")},
        ).returncode


if __name__ == "__main__":
    sys.exit(main())
