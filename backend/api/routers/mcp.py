"""MCP server management router.

Shares the persisted ``McpRegistry`` (settings table key ``mcp_servers``) with
the CLI `/mcp` command and the ``mcp_list_tools`` / ``mcp_call_tool`` agent
tools, so servers added here are immediately usable from chat and vice versa.
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import HTMLResponse
from pydantic import BaseModel

from backend.api.deps import require_token
from backend.mcp import McpError

router = APIRouter(dependencies=[Depends(require_token)])
# Provider redirect lands here from the browser without the X-LOOP-Token header.
# It is guarded by the unguessable OAuth `state` the provider echoes back.
public_router = APIRouter()

COMPOSIO_URL = "https://connect.composio.dev/mcp"


def svc():
    from backend.services.container import get_services

    return get_services()


class McpServerCreate(BaseModel):
    name: str
    transport: str = "stdio"
    command: str = ""
    args: Any = None
    env: Any = None
    cwd: str = ""
    url: str = ""
    headers: Any = None
    enabled: bool = True
    auth: str = "none"


class McpServerUpdate(BaseModel):
    name: str | None = None
    transport: str | None = None
    command: str | None = None
    args: Any = None
    env: Any = None
    cwd: str | None = None
    url: str | None = None
    headers: Any = None
    enabled: bool | None = None
    auth: str | None = None


@router.get("/servers")
def list_servers():
    return svc().mcp.list_servers()


@router.post("/servers")
def add_server(body: McpServerCreate):
    try:
        return svc().mcp.add_server(
            body.name,
            body.transport,
            command=body.command,
            args=body.args,
            env=body.env,
            cwd=body.cwd,
            url=body.url,
            headers=body.headers,
            enabled=body.enabled,
            auth=body.auth,
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc))


@router.patch("/servers/{server_id}")
def update_server(server_id: str, body: McpServerUpdate):
    fields = {k: v for k, v in body.model_dump().items() if v is not None}
    try:
        return svc().mcp.update_server(server_id, **fields)
    except ValueError as exc:
        raise HTTPException(404, str(exc))


@router.delete("/servers/{server_id}")
def delete_server(server_id: str):
    ok = svc().mcp.remove_server(server_id)
    if not ok:
        raise HTTPException(404, "MCP server not found")
    return {"ok": True}


@router.post("/servers/{server_id}/test")
async def test_server(server_id: str):
    res = await svc().mcp.test_server(server_id)
    if not res.get("ok") and "not found" in str(res.get("error", "")).lower():
        raise HTTPException(404, res.get("error"))
    return res


def _ensure_composio(registry) -> dict:
    """The single Composio Connect server that signs in through the browser."""
    for srv in registry.list_servers():
        if (srv.get("url") or "").rstrip("/") == COMPOSIO_URL:
            if (srv.get("auth") or "") != "oauth" or not srv.get("enabled", True):
                return registry.update_server(srv["id"], auth="oauth", enabled=True)
            return srv
    return registry.add_server("composio", "http", url=COMPOSIO_URL, auth="oauth", enabled=True)


@router.post("/composio/connect")
async def composio_connect():
    """Sign in to the Composio MCP server with the browser.

    This opens the server session only. Each app is connected separately by
    ``/composio/apps/{toolkit}/connect``; the response reports the real state.
    """
    from backend.mcp import composio, oauth

    registry = svc().mcp
    server = _ensure_composio(registry)
    result = await oauth.start_flow(server, registry)
    payload = {**result, "server": registry.get_server(server["id"])}
    if result.get("status") == "connected":
        payload["apps"] = (await composio.apps(registry)).get("apps", [])
    return payload


@router.get("/composio/apps")
async def composio_apps():
    """Real per-app connection state inside Composio (Gmail, Drive, Slack…)."""
    from backend.mcp import composio

    return await composio.apps(svc().mcp)


@router.post("/composio/apps/{toolkit}/connect")
async def composio_app_connect(toolkit: str):
    """Return the browser link that connects one app inside Composio."""
    from backend.mcp import composio

    return await composio.connect_app(svc().mcp, toolkit)


@router.get("/oauth/status")
def oauth_status(server_id: str = ""):
    from backend.mcp import oauth

    return oauth.current_status(server_id)


@public_router.get("/oauth/callback")
async def oauth_callback(code: str = Query(...), state: str = Query("")):
    from backend.mcp import oauth

    ok = oauth.handle_callback(code, state)
    body = (
        "<h2>Signed in</h2><p>You can close this tab and return to LOOP.</p>"
        if ok
        else "<h2>Sign-in expired</h2><p>Start the sign-in again from LOOP → Connectors.</p>"
    )
    return HTMLResponse(
        "<html><body style='font-family:system-ui;padding:32px;background:#0b0b0d;color:#f5f5f7'>"
        + body
        + "</body></html>",
        status_code=200 if ok else 400,
    )


@router.get("/servers/{server_id}/tools")
async def server_tools(server_id: str):
    try:
        return {"tools": await svc().mcp.list_tools(server_id)}
    except McpError as exc:
        raise HTTPException(400, str(exc))
