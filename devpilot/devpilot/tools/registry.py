"""Tool registry: registration, lookup, execution dispatch, and schema export."""

from __future__ import annotations

import time
from typing import Any

from pydantic import ValidationError

from devpilot.domain.decision import ToolAction
from devpilot.execution import execution_scope
from devpilot.storage import ArtifactQuotaExceeded
from devpilot.tools.base import Tool
from devpilot.tools.context import ToolContext, ToolResult


class ToolRegistry:
    """In-memory registry mapping tool names to :class:`Tool` instances."""

    def __init__(self) -> None:
        self._allowed: frozenset[str] | None = None
        self._tools: dict[str, Tool] = {}
        self._aliases: dict[str, str] = {}

    def scoped(self, names):
        from copy import copy

        view = copy(self)
        view._allowed = frozenset(self.names).intersection(names)
        return view

    def permits(self, name):
        return self._allowed is None or self.canonical_name(name) in self._allowed

    def register(self, tool: Tool) -> None:
        """Register a tool. Raises ``ValueError`` if the name is taken."""
        aliases = {tool.name, tool.name.replace(".", "_")}
        if tool.name in self._tools:
            raise ValueError(f"Tool '{tool.name}' is already registered")
        if aliases & self._aliases.keys():
            raise ValueError(f"Tool name/alias collision: {tool.name}")
        self._tools[tool.name] = tool
        for alias in aliases:
            self._aliases[alias] = tool.name

    def get(self, name: str) -> Tool | None:
        return self._tools.get(self._aliases.get(name, name))

    def canonical_name(self, name: str) -> str:
        tool = self.get(name)
        return tool.name if tool else name

    async def execute(self, action: ToolAction, ctx: ToolContext) -> ToolResult:
        """Validate *action*, dispatch to the target tool, handle errors.

        Returns a :class:`ToolResult` (never raises) so callers can treat
        every outcome uniformly.
        """
        if not self.permits(action.tool):
            return ToolResult(success=False, error="skill_tool_denied")
        tool = self.get(action.tool)
        if tool is None:
            return ToolResult(
                success=False,
                error=f"Unknown tool: {action.tool}",
            )

        try:
            args = tool.input_model.model_validate(action.arguments)
        except ValidationError as exc:
            return ToolResult(
                success=False,
                error=f"Invalid arguments for '{action.tool}': {exc}",
            )

        start = time.monotonic()
        try:
            with execution_scope(deadline=ctx.deadline, output_limit=ctx.max_output_bytes):
                result = await tool.execute(args, ctx)
            if len(result.model_dump_json().encode("utf-8")) > ctx.max_output_bytes:
                result = ToolResult(
                    success=False, error="tool_output_limit_exceeded: complete result unavailable"
                )
        except ArtifactQuotaExceeded:
            raise
        except PermissionError as exc:
            return ToolResult(success=False, error=str(exc))
        except Exception as exc:  # noqa: BLE001 - registry must not raise
            return ToolResult(
                success=False,
                error=f"Tool '{action.tool}' failed: {exc}",
            )

        if result.duration_ms is None:
            result.duration_ms = int((time.monotonic() - start) * 1000)
        return result

    def list_schemas(self) -> list[dict[str, Any]]:
        """Return ``[{name, description, input_schema}]`` for each tool."""
        return [
            {
                "name": tool.name,
                "description": tool.description,
                "input_schema": tool.input_model.model_json_schema(),
            }
            for tool in self._tools.values()
            if self.permits(tool.name)
        ]

    @property
    def names(self) -> list[str]:
        """Names of all registered tools."""
        return [name for name in self._tools if self.permits(name)]
