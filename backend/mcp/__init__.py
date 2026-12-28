"""MCP (Model Context Protocol) integration for LOOP.

Provides a persisted registry of user-configured MCP servers (stdio, streamable
HTTP, and SSE transports) plus a small async client used to discover and call
the tools those servers expose. Nothing here is mocked: every ``test`` and
``call_tool`` opens a real MCP session against the configured server.
"""
from __future__ import annotations

import asyncio
import json
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from typing import Any, AsyncIterator

import httpx
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from backend.core.logging import get_logger

log = get_logger("mcp")

SETTING_KEY = "mcp_servers"
TRANSPORTS = ("stdio", "http", "sse")
DEFAULT_TIMEOUT = 30.0


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _coerce_args(args: Any) -> list[str]:
    if args is None:
        return []
    if isinstance(args, str):
        args = args.strip()
        if not args:
            return []
        if args.startswith("["):
            try:
                parsed = json.loads(args)
                return [str(a) for a in parsed]
            except Exception:
                pass
        return args.split()
    return [str(a) for a in args]


def _coerce_dict(value: Any) -> dict[str, str]:
    if value is None or value == "":
        return {}
    if isinstance(value, dict):
        return {str(k): str(v) for k, v in value.items()}
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return {}
        try:
            parsed = json.loads(text)
            if isinstance(parsed, dict):
                return {str(k): str(v) for k, v in parsed.items()}
        except Exception:
            pass
        out: dict[str, str] = {}
        for part in text.replace("\n", ",").split(","):
            if "=" in part:
                k, v = part.split("=", 1)
                if k.strip():
                    out[k.strip()] = v.strip()
        return out
    return {}


def _redact_server_error(server: dict, message: str) -> str:
    """Strip any header/env secret values from an MCP error string."""
    out = str(message or "")
    for mapping in (server.get("headers") or {}, server.get("env") or {}):
        for k, v in mapping.items():
            val = str(v or "")
            if not val or len(val) < 6:
                continue
            low_k = str(k).lower()
            if any(tok in low_k for tok in ("auth", "key", "token", "secret", "pass", "cookie")):
                out = out.replace(val, "[REDACTED]")
                if val.lower().startswith("bearer ") and len(val) > 12:
                    out = out.replace(val[7:].strip(), "[REDACTED]")
    return out[:500]


def describe_error(exc: BaseException) -> str:
    """Flatten anyio exception groups into one readable sentence."""
    if isinstance(exc, BaseExceptionGroup):
        for sub in exc.exceptions:
            text = describe_error(sub)
            if text:
                return text
        return "MCP request failed"
    return str(exc).strip() or type(exc).__name__


def redact_server(server: dict) -> dict:
    """Return a copy of a server dict with sensitive env/header values masked."""
    copy = dict(server)
    for field in ("env", "headers"):
        raw = server.get(field) or {}
        masked = {}
        for k, v in raw.items():
            low_k = str(k).lower()
            if any(tok in low_k for tok in ("auth", "key", "token", "secret", "pass", "cookie")):
                masked[k] = "***"
            else:
                masked[k] = v
        copy[field] = masked
    return copy


class McpError(Exception):
    """Raised when an MCP server cannot be reached or a tool call fails."""


class McpRegistry:
    """CRUD + real client for MCP servers, persisted in the ``settings`` table."""

    def __init__(self, db) -> None:
        self.db = db

    # ------------------------------------------------------------ persistence
    def _load(self) -> list[dict]:
        from backend.database.models import Setting

        with self.db.session() as s:
            row = s.get(Setting, SETTING_KEY)
            if row and isinstance(row.value, list):
                return [dict(item) for item in row.value if isinstance(item, dict)]
            return []

    def _save(self, servers: list[dict]) -> None:
        from backend.database.models import Setting

        with self.db.session() as s:
            row = s.get(Setting, SETTING_KEY)
            if row:
                row.value = servers
            else:
                s.add(Setting(key=SETTING_KEY, value=servers))
            s.flush()

    # ------------------------------------------------------------ CRUD
    def list_servers(self) -> list[dict]:
        return self._load()

    def get_server(self, server_id: str) -> dict | None:
        if not server_id:
            return None
        needle = server_id.strip().lower()
        servers = self._load()
        for srv in servers:
            if srv.get("id") == server_id:
                return srv
        for srv in servers:
            if (srv.get("name") or "").lower() == needle:
                return srv
        for srv in servers:
            if (srv.get("id") or "").startswith(server_id):
                return srv
        return None

    def add_server(
        self,
        name: str,
        transport: str = "stdio",
        *,
        command: str = "",
        args: Any = None,
        env: Any = None,
        cwd: str = "",
        url: str = "",
        headers: Any = None,
        enabled: bool = True,
        auth: str = "none",
    ) -> dict:
        name = (name or "").strip()
        if not name:
            raise ValueError("MCP server name is required.")
        transport = (transport or "stdio").strip().lower()
        if transport not in TRANSPORTS:
            raise ValueError(f"Unsupported MCP transport '{transport}'. Use one of: {', '.join(TRANSPORTS)}.")
        if transport == "stdio" and not (command or "").strip():
            raise ValueError("stdio MCP servers require a command.")
        if transport in ("http", "sse") and not (url or "").strip():
            raise ValueError(f"{transport} MCP servers require a URL.")
        servers = self._load()
        if any(s.get("name", "").lower() == name.lower() for s in servers):
            raise ValueError(f"An MCP server named '{name}' already exists.")
        server = {
            "id": uuid.uuid4().hex[:12],
            "name": name,
            "transport": transport,
            "command": (command or "").strip(),
            "args": _coerce_args(args),
            "env": _coerce_dict(env),
            "cwd": (cwd or "").strip(),
            "url": (url or "").strip(),
            "headers": _coerce_dict(headers),
            "auth": (auth or "none").strip().lower(),
            "enabled": bool(enabled),
            "created_at": _now(),
            "last_status": "unknown",
            "last_error": "",
            "tool_count": 0,
        }
        servers.append(server)
        self._save(servers)
        return server

    def update_server(self, server_id: str, **fields: Any) -> dict:
        servers = self._load()
        target = None
        for srv in servers:
            if srv.get("id") == server_id or (srv.get("name") or "").lower() == str(server_id).lower():
                target = srv
                break
        if target is None:
            raise ValueError(f"MCP server '{server_id}' not found.")
        for key in ("name", "transport", "command", "cwd", "url", "auth", "enabled"):
            if key in fields and fields[key] is not None:
                val = fields[key]
                if key == "transport":
                    val = str(val).strip().lower()
                    if val not in TRANSPORTS:
                        raise ValueError(f"Unsupported MCP transport '{val}'. Use one of: {', '.join(TRANSPORTS)}.")
                elif isinstance(val, str):
                    val = val.strip()
                target[key] = val
        for key in ("args", "env", "headers"):
            if key in fields and fields[key] is not None:
                target[key] = _coerce_args(fields[key]) if key == "args" else _coerce_dict(fields[key])
        if target.get("transport") == "stdio" and not (target.get("command") or "").strip():
            raise ValueError("stdio MCP servers require a command.")
        if target.get("transport") in ("http", "sse") and not (target.get("url") or "").strip():
            raise ValueError(f"{target.get('transport')} MCP servers require a URL.")
        self._save(servers)
        return target

    def set_status(self, server_id: str, status: str, error: str = "", tool_count: int | None = None) -> None:
        servers = self._load()
        for srv in servers:
            if srv.get("id") == server_id:
                srv["last_status"] = status
                srv["last_error"] = error[:500]
                if tool_count is not None:
                    srv["tool_count"] = tool_count
                break
        self._save(servers)

    def remove_server(self, server_id: str) -> bool:
        servers = self._load()
        keep = [s for s in servers if s.get("id") != server_id and (s.get("name") or "").lower() != str(server_id).lower()]
        if len(keep) == len(servers):
            return False
        self._save(keep)
        return True

    # ------------------------------------------------------------ client
    @asynccontextmanager
    async def _session(self, server: dict, timeout: float = DEFAULT_TIMEOUT) -> AsyncIterator[ClientSession]:
        transport = (server.get("transport") or "stdio").lower()
        if transport == "stdio":
            env = dict(server.get("env") or {})
            params = StdioServerParameters(
                command=server.get("command") or "",
                args=list(server.get("args") or []),
                env=env or None,
                cwd=server.get("cwd") or None,
            )
            async with stdio_client(params) as (read, write):
                async with ClientSession(read, write) as session:
                    await asyncio.wait_for(session.initialize(), timeout=timeout)
                    yield session
            return
        headers = dict(server.get("headers") or {}) or None
        if transport == "sse":
            from mcp.client.sse import sse_client

            async with sse_client(server.get("url") or "", headers=headers, timeout=min(timeout, 15.0)) as (read, write):
                async with ClientSession(read, write) as session:
                    await asyncio.wait_for(session.initialize(), timeout=timeout)
                    yield session
            return
        # Prefer the non-deprecated streamable_http_client when available; it
        # takes a preconfigured httpx client so custom headers still apply.
        try:
            from mcp.client.streamable_http import create_mcp_http_client, streamable_http_client
        except ImportError:  # older mcp releases
            from mcp.client.streamable_http import streamablehttp_client

            async with streamablehttp_client(server.get("url") or "", headers=headers, timeout=timeout) as (read, write, _get_session_id):
                async with ClientSession(read, write) as session:
                    await asyncio.wait_for(session.initialize(), timeout=timeout)
                    yield session
            return

        http_timeout = httpx.Timeout(timeout)
        auth = None
        if (server.get("auth") or "").lower() == "oauth":
            from backend.mcp.oauth import build_auth

            auth = build_auth(server)
        async with create_mcp_http_client(headers=headers, timeout=http_timeout, auth=auth) as http_client:
            async with streamable_http_client(server.get("url") or "", http_client=http_client) as (read, write, _get_session_id):
                async with ClientSession(read, write) as session:
                    await asyncio.wait_for(session.initialize(), timeout=timeout)
                    yield session

    async def list_tools(self, server_id: str, timeout: float = DEFAULT_TIMEOUT) -> list[dict]:
        server = self.get_server(server_id)
        if not server:
            raise McpError(f"MCP server '{server_id}' not found.")
        try:
            async with self._session(server, timeout=timeout) as session:
                result = await asyncio.wait_for(session.list_tools(), timeout=timeout)
        except Exception as exc:  # noqa: BLE001 - surface a clean error to the caller
            err = _redact_server_error(server, describe_error(exc))
            self.set_status(server["id"], "error", err)
            raise McpError(err) from exc
        tools = []
        for tool in getattr(result, "tools", []) or []:
            tools.append(
                {
                    "name": getattr(tool, "name", ""),
                    "description": getattr(tool, "description", "") or "",
                    "input_schema": getattr(tool, "inputSchema", None) or getattr(tool, "input_schema", None) or {},
                }
            )
        self.set_status(server["id"], "ok", "", tool_count=len(tools))
        return tools

    async def test_server(self, server_id: str, timeout: float = DEFAULT_TIMEOUT) -> dict:
        server = self.get_server(server_id)
        if not server:
            return {"ok": False, "error": f"MCP server '{server_id}' not found.", "tools": []}
        try:
            tools = await self.list_tools(server["id"], timeout=timeout)
            return {"ok": True, "error": "", "tools": tools, "server": server}
        except McpError as exc:
            return {"ok": False, "error": str(exc), "tools": [], "server": server}

    async def call_tool(self, server_id: str, tool_name: str, arguments: dict | None = None, timeout: float = DEFAULT_TIMEOUT) -> dict:
        server = self.get_server(server_id)
        if not server:
            raise McpError(f"MCP server '{server_id}' not found.")
        try:
            async with self._session(server, timeout=timeout) as session:
                result = await asyncio.wait_for(session.call_tool(tool_name, arguments or {}), timeout=timeout)
        except Exception as exc:  # noqa: BLE001
            err = _redact_server_error(server, describe_error(exc))
            self.set_status(server["id"], "error", err)
            raise McpError(err) from exc
        content: list[dict] = []
        for item in getattr(result, "content", []) or []:
            if hasattr(item, "model_dump"):
                content.append(item.model_dump(mode="json"))
            else:
                content.append({"text": str(item)})
        return {
            "server": server["name"],
            "tool": tool_name,
            "is_error": bool(getattr(result, "isError", False)),
            "content": content,
        }


def register_mcp_tools(tools_registry, svc) -> None:
    """Register MCP bridge tools on the shared ToolRegistry (idempotent)."""
    if tools_registry.get("mcp_call_tool") is not None:
        return

    registry = McpRegistry(svc.db)

    @tools_registry.tool(
        "mcp_list_tools",
        "List tools exposed by configured MCP servers (real connections). Pass a server name/id to inspect one server, or omit it to list all enabled servers.",
        input_schema={
            "type": "object",
            "properties": {
                "server": {"type": "string", "description": "Optional MCP server name or id"},
            },
        },
        permissions=["connector.read"],
        timeout_s=60,
    )
    async def mcp_list_tools(server: str = ""):
        servers = registry.list_servers()
        if server:
            servers = [s for s in servers if s.get("name", "").lower() == server.lower() or s.get("id") == server]
            if not servers:
                return {"error": f"MCP server '{server}' not found."}
        out = []
        for srv in servers:
            if not srv.get("enabled", True):
                continue
            try:
                tools = await registry.list_tools(srv["id"])
                out.append({"server": srv["name"], "ok": True, "tools": tools})
            except McpError as exc:
                out.append({"server": srv["name"], "ok": False, "error": str(exc), "tools": []})
        return {"servers": out}

    @tools_registry.tool(
        "mcp_call_tool",
        "Call a tool exposed by a configured MCP server. Use mcp_list_tools first to discover server/tool names and input schemas.",
        input_schema={
            "type": "object",
            "properties": {
                "server": {"type": "string", "description": "MCP server name or id"},
                "tool": {"type": "string", "description": "Tool name to call on that server"},
                "arguments": {"type": "object", "description": "Arguments object for the tool"},
            },
            "required": ["server", "tool"],
        },
        permissions=["connector.read"],
        timeout_s=120,
        requires_approval=True,
        modifies_external=True,
    )
    async def mcp_call_tool(server: str, tool: str, arguments: dict | None = None):
        try:
            return await registry.call_tool(server, tool, arguments or {})
        except McpError as exc:
            return {"error": str(exc)}
