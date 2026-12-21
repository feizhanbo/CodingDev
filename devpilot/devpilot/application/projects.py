"""Server-owned project catalogue for the local workbench.

A project identity is the canonical source directory already persisted by Threads.
Display names and ordering never determine where a job runs.
"""

import os
import subprocess
import tempfile
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter

from devpilot.application.threads import config_digest, project_key
from devpilot.security import process_environment
from devpilot.settings import Settings
from devpilot.verification.evidence import is_test
from devpilot.workspace.versions import Versions


class Registration(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    name: str = Field(min_length=1, max_length=80)
    root: str = Field(min_length=1)
    test_python: str = Field(min_length=1)


class Projects:
    def __init__(self, settings: Settings):
        self.default = project_key(settings)
        base = Path(settings.base_repo).resolve()
        self.configs = {self.default: settings.model_copy(update={"base_repo": str(base)})}
        self.names = {self.default: base.name}
        if not settings.projects_file or not settings.nl_enabled:
            return
        path = Path(settings.projects_file).expanduser().resolve(strict=True)
        rows = TypeAdapter(list[Registration]).validate_json(path.read_bytes())
        roots = [base]
        stores = [Path(p).resolve() for p in (settings.runs_root, settings.workspace_root)]
        for row in rows:
            root = (path.parent / row.root).resolve(strict=True)
            # Keep the venv entry point, including Python symlinks.
            python = Path(os.path.abspath(path.parent / row.test_python))
            if not root.is_dir() or not python.is_file() or not os.access(python, os.X_OK):
                raise ValueError(f"项目目录或测试解释器不可用：{row.name}")
            if any(root.is_relative_to(p) or p.is_relative_to(root) for p in roots + stores):
                raise ValueError(f"项目目录与其他项目或运行目录重叠：{row.name}")
            if path.is_relative_to(root) or path.is_relative_to(base):
                raise ValueError("项目清单应保存在目标仓库外")
            if row.name.casefold() in {n.casefold() for n in self.names.values()}:
                raise ValueError(f"项目名称重复：{row.name}")
            config = settings.model_copy(
                update={"base_repo": str(root), "test_python": str(python)}
            )
            key = project_key(config)
            self.configs[key] = config
            self.names[key] = row.name
            roots.append(root)

    def public(self):
        return [
            dict(id=key, name=name, default=key == self.default) for key, name in self.names.items()
        ]

    def for_job(self, job):
        if not job.get("managed"):
            return self.configs[self.default]
        meta = job["task"]["metadata"]
        config = self.configs.get(meta.get("project"))
        if not config or config_digest(config) != meta.get("config_digest"):
            raise ValueError("项目已移除或执行配置已改变，请核对原配置")
        return config

    def check(self, key):
        config = self.configs[key]
        versions = Versions(config)
        files = versions.project_files()
        tests = sum(is_test(p.name) for p in files)
        modules = sum(p.suffix == ".py" for p in files) - tests
        size = sum(p.stat().st_size for p in files)
        issues = []
        if size > config.workspace_max_bytes:
            issues.append("项目超过单个工作区的容量上限")
        if not modules:
            issues.append("未找到 Python 源码")
        if not tests:
            issues.append("未找到符合命名约定的 pytest 测试文件")
        # No project imports, plugin discovery, shell or model credentials.
        with tempfile.TemporaryDirectory() as cwd:
            probe = subprocess.run(
                [
                    config.test_python,
                    "-I",
                    "-c",
                    "from importlib.util import find_spec;"
                    "raise SystemExit(find_spec('pytest') is None)",
                ],
                cwd=cwd,
                env=process_environment(),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=8,
            )
        if probe.returncode:
            issues.append("测试解释器无法找到 pytest")
        return dict(modules=modules, tests=tests, bytes=size, issues=issues)
