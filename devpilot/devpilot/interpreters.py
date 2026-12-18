"""Keep the venv entry point when changing the subprocess working directory."""

import os
import shutil


def python_entrypoint(value: str) -> str:
    if not value.strip():
        raise ValueError("Empty Python executable")
    # realpath/resolve would bypass the venv's pyvenv.cfg on Linux.
    if "/" in value or "\\" in value:
        return os.path.abspath(os.path.expanduser(value))
    found = shutil.which(value)
    return os.path.abspath(found) if found else value
