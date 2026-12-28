"""Central tool registry.

Every tool declares: name, description, input/output schemas, required
permissions, timeout, approval requirement, and whether it modifies external
data. The agent can ONLY act through registered tools — no arbitrary code
execution. Permission checks run on every invocation.
"""
from __future__ import annotations

import asyncio
import inspect
import time
from dataclasses import dataclass, field
from typing import Any, Callable

from backend.core.errors import ApprovalRequired, LoopError
from backend.core.logging import get_logger

log = get_logger("tools")


@dataclass
class ToolSpec:
    name: str
    description: str
    input_schema: dict
    output_schema: dict
    permissions: list[str] = field(default_factory=list)
    timeout_s: int = 60
    requires_approval: bool = False
    modifies_external: bool = False
    handler: Callable[..., Any] | None = None

    def to_openai_tool(self) -> dict:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.input_schema,
            },
        }

    def to_dict(self) -> dict:
        return {
            "name": self.name,
            "description": self.description,
            "input_schema": self.input_schema,
            "output_schema": self.output_schema,
            "permissions": self.permissions,
            "timeout_s": self.timeout_s,
            "requires_approval": self.requires_approval,
            "modifies_external": self.modifies_external,
        }


class ToolRegistry:
    def __init__(self):
        self._tools: dict[str, ToolSpec] = {}

    def register(self, spec: ToolSpec) -> None:
        if spec.handler is None:
            raise ValueError(f"Tool {spec.name} has no handler")
        self._tools[spec.name] = spec

    def tool(self, name: str, description: str, *, input_schema: dict | None = None, output_schema: dict | None = None, permissions: list[str] | None = None, timeout_s: int = 60, requires_approval: bool = False, modifies_external: bool = False):
        """Decorator form."""

        def deco(fn):
            self.register(
                ToolSpec(
                    name=name,
                    description=description,
                    input_schema=input_schema or {"type": "object", "properties": {}},
                    output_schema=output_schema or {"type": "object"},
                    permissions=permissions or [],
                    timeout_s=timeout_s,
                    requires_approval=requires_approval,
                    modifies_external=modifies_external,
                    handler=fn,
                )
            )
            return fn

        return deco

    def get(self, name: str) -> ToolSpec | None:
        return self._tools.get(name)

    def list(self, agent_permissions: set[str] | None = None) -> list[ToolSpec]:
        tools = list(self._tools.values())
        if agent_permissions is not None:
            tools = [t for t in tools if all(p in agent_permissions for p in t.permissions)]
        return tools

    def openai_tools(self, names: list[str] | None = None) -> list[dict]:
        tools = self._tools.values() if names is None else [self._tools[n] for n in names if n in self._tools]
        return [t.to_openai_tool() for t in tools]

    async def execute(self, name: str, args: dict, *, granted_permissions: set[str], approved: bool = False, autonomous: bool = False) -> Any:
        spec = self._tools.get(name)
        if spec is None:
            raise LoopError(f"Unknown tool: {name}", code="unknown_tool")
        missing = [p for p in spec.permissions if p not in granted_permissions]
        if missing:
            raise LoopError(f"Tool {name} requires permissions not granted: {missing}", code="permission_denied", status=403)
        needs_approval = spec.requires_approval or spec.modifies_external
        if needs_approval and not approved and not autonomous:
            raise ApprovalRequired(f"Tool '{name}' requires explicit user approval before execution.")
        handler = spec.handler
        try:
            if inspect.iscoroutinefunction(handler):
                return await asyncio.wait_for(handler(**args), timeout=spec.timeout_s)
            return await asyncio.wait_for(asyncio.to_thread(lambda: handler(**args)), timeout=spec.timeout_s)
        except asyncio.TimeoutError:
            raise LoopError(f"Tool {name} timed out after {spec.timeout_s}s", code="tool_timeout", status=504)