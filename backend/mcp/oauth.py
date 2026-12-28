"""Browser sign-in for remote MCP servers (OAuth 2.1 + PKCE, RFC 8252 loopback).

Hosted MCP servers such as Composio Connect (``https://connect.composio.dev/mcp``)
protect their tools with OAuth. This module runs the whole flow locally so the
user only signs in with their normal browser account: no client ID, client
secret or API key is needed.

The flow is started from the GUI, the provider page opens in the browser, and
the provider redirects back to ``/api/mcp/oauth/callback`` on this machine. Access
and refresh tokens are stored under the user's data directory, never in the
database or the logs.
"""
from __future__ import annotations

import asyncio
import json
import os
import time
from pathlib import Path
from typing import Any

import httpx

from backend.core.logging import get_logger

log = get_logger("mcp.oauth")

MAX_FLOW_SECONDS = 280.0
URL_WAIT_SECONDS = 12.0

# Exactly one flow runs at a time: the loopback callback carries no server id,
# only the provider ``state`` that the MCP SDK generates and validates itself.
_ACTIVE: dict[str, dict[str, Any]] = {}


def _settings():
    from backend.core.config import get_settings

    return get_settings()


def _storage_path(server_id: str) -> Path:
    folder = (Path(_settings().data_dir) / "mcp_oauth").resolve()
    folder.mkdir(parents=True, exist_ok=True)
    return folder / f"{server_id}.json"


class FileTokenStorage:
    """TokenStorage protocol implementation backed by a private JSON file."""

    def __init__(self, path: Path) -> None:
        self.path = path

    def _read(self) -> dict:
        try:
            return json.loads(self.path.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001 - missing or unreadable file means "no tokens"
            return {}

    def expires_at(self) -> float:
        """Absolute expiry of the stored access token (0 when unknown)."""
        data = self._read()
        tokens = data.get("tokens") or {}
        obtained = float(data.get("obtained_at") or 0)
        expires_in = float(tokens.get("expires_in") or 0)
        if not expires_in:
            return 0.0
        if not obtained:
            # Older token files predate the timestamp: treat them as expired so
            # the refresh token is used instead of a failing 401 call.
            return 1.0
        return obtained + expires_in - 60.0

    def _write(self, data: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data), encoding="utf-8")
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        tmp.replace(self.path)

    async def get_tokens(self):
        from mcp.shared.auth import OAuthToken

        raw = self._read().get("tokens")
        if not raw:
            return None
        try:
            return OAuthToken.model_validate(raw)
        except Exception:  # noqa: BLE001
            return None

    async def set_tokens(self, tokens) -> None:
        data = self._read()
        data["tokens"] = tokens.model_dump(mode="json")
        data["obtained_at"] = time.time()
        self._write(data)

    async def get_client_info(self):
        from mcp.shared.auth import OAuthClientInformationFull

        raw = self._read().get("client")
        if not raw:
            return None
        try:
            return OAuthClientInformationFull.model_validate(raw)
        except Exception:  # noqa: BLE001
            return None

    async def set_client_info(self, client_info) -> None:
        data = self._read()
        data["client"] = client_info.model_dump(mode="json")
        self._write(data)


def has_tokens(server_id: str) -> bool:
    try:
        return bool(FileTokenStorage(_storage_path(server_id))._read().get("tokens"))
    except Exception:  # noqa: BLE001
        return False


def _redirect_uri() -> str:
    port = int(getattr(_settings(), "port", 8765) or 8765)
    return f"http://127.0.0.1:{port}/api/mcp/oauth/callback"


def _client_metadata():
    from mcp.shared.auth import OAuthClientMetadata

    return OAuthClientMetadata(
        redirect_uris=[_redirect_uri()],
        client_name="LOOP",
        grant_types=["authorization_code", "refresh_token"],
        response_types=["code"],
        token_endpoint_auth_method="none",
        scope="openid profile email offline_access",
    )


def _describe(exc: BaseException) -> str:
    """Turn (possibly nested) async errors into one readable sentence."""
    if isinstance(exc, BaseExceptionGroup):
        parts = [_describe(e) for e in exc.exceptions]
        return next((p for p in parts if p), str(exc))
    text = str(exc).strip()
    return text or type(exc).__name__


class McpTokenAuth(httpx.Auth):
    """Bearer auth that refreshes the stored token itself.

    The MCP SDK only refreshes tokens it fetched in the same process, and it
    loses the token endpoint on restart, so an expired token always started a
    full interactive sign-in. This keeps the refresh path local and silent.
    """

    requires_response_body = True

    def __init__(self, server: dict) -> None:
        self.server_url = str(server.get("url") or "")
        self.storage = FileTokenStorage(_storage_path(server["id"]))
        self.server_name = server.get("name") or "server"

    # ---------------------------------------------------------------- helpers
    def _expired(self) -> bool:
        expires_at = self.storage.expires_at()
        return bool(expires_at and time.time() >= expires_at)

    async def _token_endpoint(self) -> str:
        from urllib.parse import urlparse

        data = self.storage._read()
        cached = str(data.get("token_endpoint") or "")
        if cached:
            return cached
        parsed = urlparse(self.server_url)
        base = f"{parsed.scheme}://{parsed.netloc}"
        async with httpx.AsyncClient(timeout=15) as client:
            for path in ("/.well-known/oauth-authorization-server", "/.well-known/openid-configuration"):
                try:
                    res = await client.get(base + path)
                except Exception:  # noqa: BLE001 - try the next well-known URL
                    continue
                if res.status_code == 200:
                    endpoint = str((res.json() or {}).get("token_endpoint") or "")
                    if endpoint:
                        data["token_endpoint"] = endpoint
                        self.storage._write(data)
                        return endpoint
        return ""

    async def _refresh(self) -> bool:
        from mcp.shared.auth import OAuthToken

        data = self.storage._read()
        old = data.get("tokens") or {}
        client = data.get("client") or {}
        refresh_token = old.get("refresh_token")
        endpoint = await self._token_endpoint()
        if not refresh_token or not endpoint:
            return False
        payload = {
            "grant_type": "refresh_token",
            "refresh_token": refresh_token,
            "client_id": client.get("client_id", ""),
        }
        if client.get("client_secret"):
            payload["client_secret"] = client["client_secret"]
        try:
            async with httpx.AsyncClient(timeout=30) as http:
                res = await http.post(endpoint, data=payload)
        except Exception as exc:  # noqa: BLE001 - network failure means "sign in again"
            log.warning("MCP token refresh failed for %s: %s", self.server_name, exc)
            return False
        if res.status_code != 200:
            log.warning("MCP token refresh rejected for %s: HTTP %s %s", self.server_name, res.status_code, res.text[:160])
            return False
        body = res.json()
        if not body.get("access_token"):
            return False
        merged = {**old, **body}
        merged.setdefault("refresh_token", refresh_token)
        await self.storage.set_tokens(OAuthToken.model_validate(merged))
        return True

    def _header(self, request: httpx.Request, token: str) -> None:
        request.headers["Authorization"] = f"Bearer {token}"

    async def async_auth_flow(self, request: httpx.Request):
        tokens = await self.storage.get_tokens()
        if tokens is None or self._expired():
            await self._refresh()
            tokens = await self.storage.get_tokens()
        if tokens is None or not tokens.access_token:
            raise RuntimeError(f"Sign in again from Connectors → Sign in with {self.server_name}.")
        self._header(request, tokens.access_token)
        response = yield request
        if response.status_code == 401:
            if not await self._refresh():
                raise RuntimeError(f"Sign in again from Connectors → Sign in with {self.server_name}.")
            fresh = await self.storage.get_tokens()
            if fresh is None or not fresh.access_token:
                raise RuntimeError(f"Sign in again from Connectors → Sign in with {self.server_name}.")
            self._header(request, fresh.access_token)
            yield request


def _provider(server: dict, *, redirect_handler, callback_handler):
    """OAuth provider that knows when the stored tokens expire.

    The base provider only tracks expiry for tokens it fetched in this process.
    Tokens loaded from disk looked valid forever, so an expired token made every
    call return 401 and the SDK started a full interactive sign-in instead of a
    silent refresh. This subclass restores the expiry time from storage.
    """
    from mcp.client.auth import OAuthClientProvider

    storage = FileTokenStorage(_storage_path(server["id"]))

    class _Provider(OAuthClientProvider):
        async def _initialize(self) -> None:
            await super()._initialize()
            if self.context.current_tokens and not self.context.token_expiry_time:
                expires_at = storage.expires_at()
                if expires_at:
                    self.context.token_expiry_time = expires_at

    return _Provider(
        str(server.get("url") or ""),
        _client_metadata(),
        storage,
        redirect_handler=redirect_handler,
        callback_handler=callback_handler,
        timeout=MAX_FLOW_SECONDS,
    )


def build_auth(server: dict) -> httpx.Auth:
    """Bearer auth for normal MCP calls; refreshes silently from the token file."""
    return McpTokenAuth(server)


async def _open_session(server: dict, state: dict[str, Any]) -> list[dict]:
    from mcp import ClientSession
    from mcp.client.streamable_http import create_mcp_http_client, streamable_http_client

    async def redirect_handler(url: str) -> None:
        state["authorize_url"] = url

    async def callback_handler() -> tuple[str, str | None]:
        code, returned_state = await asyncio.wait_for(state["queue"].get(), timeout=MAX_FLOW_SECONDS)
        return code, returned_state

    auth = _provider(server, redirect_handler=redirect_handler, callback_handler=callback_handler)
    tools: list[dict] = []
    async with create_mcp_http_client(timeout=httpx.Timeout(60.0, connect=15.0), auth=auth) as client:
        async with streamable_http_client(server["url"], http_client=client) as (read, write, _):
            async with ClientSession(read, write) as session:
                await session.initialize()
                result = await session.list_tools()
                for tool in getattr(result, "tools", []) or []:
                    tools.append(
                        {
                            "name": getattr(tool, "name", ""),
                            "description": getattr(tool, "description", "") or "",
                            "input_schema": getattr(tool, "inputSchema", None)
                            or getattr(tool, "input_schema", None)
                            or {},
                        }
                    )
    # Remember the token endpoint so later token refreshes need no discovery.
    try:
        meta = getattr(getattr(auth, "context", None), "oauth_metadata", None)
        endpoint = str(getattr(meta, "token_endpoint", "") or "")
        if endpoint:
            store = FileTokenStorage(_storage_path(server["id"]))
            data = store._read()
            data["token_endpoint"] = endpoint
            store._write(data)
    except Exception:  # noqa: BLE001 - cache only
        log.debug("could not cache the token endpoint", exc_info=True)
    return tools


async def _run(server: dict, state: dict[str, Any], registry) -> None:
    try:
        tools = await _open_session(server, state)
    except BaseException as exc:  # noqa: BLE001 - anyio groups, timeouts, network errors
        message = _describe(exc)
        log.warning("MCP sign-in failed for %s: %s", server.get("name"), message)
        registry.set_status(server["id"], "error", message, tool_count=0)
        state["status"] = "error"
        state["error"] = message
        return
    registry.set_status(server["id"], "ok", "", tool_count=len(tools))
    state["status"] = "connected"
    state["error"] = ""
    state["tools"] = tools
    log.info("MCP sign-in complete for %s (%d tools)", server.get("name"), len(tools))


def current_status(server_id: str = "") -> dict:
    state = _ACTIVE.get("current")
    if not state or (server_id and state.get("server_id") != server_id):
        return {"status": "idle", "authorize_url": "", "error": ""}
    return {
        "status": state.get("status", "idle"),
        "authorize_url": state.get("authorize_url", ""),
        "error": state.get("error", ""),
        "server_id": state.get("server_id", ""),
    }


def handle_callback(code: str, state: str) -> bool:
    """Deliver the provider redirect to the waiting flow."""
    current = _ACTIVE.get("current")
    if not current or current.get("status") != "authorizing":
        return False
    try:
        current["queue"].put_nowait((code, state))
    except Exception:  # noqa: BLE001
        return False
    return True


async def start_flow(server: dict, registry) -> dict:
    """Begin the browser sign-in and return once the provider URL is known."""
    if has_tokens(server["id"]):
        # A stored token may still be valid; refresh happens automatically.
        try:
            tools = await registry.list_tools(server["id"])
            registry.set_status(server["id"], "ok", "", tool_count=len(tools))
            return {"status": "connected", "authorize_url": "", "error": "", "tools": tools}
        except Exception:  # noqa: BLE001 - expired or revoked: fall through to a new sign-in
            pass

    state: dict[str, Any] = {
        "server_id": server["id"],
        "status": "authorizing",
        "authorize_url": "",
        "error": "",
        "started": time.time(),
        "queue": asyncio.Queue(),
    }
    _ACTIVE["current"] = state
    asyncio.create_task(_run(server, state, registry))

    deadline = time.time() + URL_WAIT_SECONDS
    while time.time() < deadline:
        if state["authorize_url"] or state["status"] != "authorizing":
            break
        await asyncio.sleep(0.15)
    return {
        "status": state["status"],
        "authorize_url": state["authorize_url"],
        "error": state["error"],
    }
