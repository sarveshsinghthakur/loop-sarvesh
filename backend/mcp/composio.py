"""Per-app connections for the Composio MCP server.

Signing in to Composio only opens the MCP server session. Each app (Gmail,
Google Drive, Slack…) still needs its own account connection inside Composio
before any tool can read or write it. This module asks Composio which apps are
really connected, and starts the browser link for one that is not.

No state is guessed: every answer comes from ``COMPOSIO_MANAGE_CONNECTIONS``.
"""
from __future__ import annotations

import json
from typing import Any

from backend.core.logging import get_logger
from backend.mcp import McpRegistry

log = get_logger("mcp.composio")

TOOL_MANAGE = "COMPOSIO_MANAGE_CONNECTIONS"

# Apps LOOP offers next to the single Composio sign-in. The slug is the Composio
# toolkit name; the icon is the same Iconify name the connector catalog uses.
TOOLKITS: list[dict[str, str]] = [
    {"slug": "gmail", "label": "Gmail", "icon": "logos:google-gmail"},
    {"slug": "google_drive", "label": "Google Drive", "icon": "logos:google-drive"},
    {"slug": "google_calendar", "label": "Google Calendar", "icon": "logos:google-calendar"},
    {"slug": "google_sheets", "label": "Google Sheets", "icon": "simple-icons:googlesheets"},
    {"slug": "slack", "label": "Slack", "icon": "logos:slack-icon"},
    {"slug": "github", "label": "GitHub", "icon": "logos:github-icon"},
    {"slug": "notion", "label": "Notion", "icon": "logos:notion"},
    {"slug": "linear", "label": "Linear", "icon": "logos:linear-icon"},
    {"slug": "jira", "label": "Jira", "icon": "logos:jira"},
    {"slug": "outlook", "label": "Outlook", "icon": "vscode-icons:file-type-outlook"},
]
BY_SLUG = {t["slug"]: t for t in TOOLKITS}

# Composio connection states -> the three states the GUI shows.
_STATE = {
    "active": "connected",
    "initiated": "pending",
    "initializing": "pending",
    "pending": "pending",
    "failed": "failed",
    "error": "failed",
    "expired": "failed",
    "inactive": "failed",
}


def find_server(registry: McpRegistry) -> dict | None:
    """The configured Composio server, if the user added one."""
    for srv in registry.list_servers():
        url = (srv.get("url") or "").lower()
        if "composio.dev" in url:
            return srv
    return None


def _json_text(result: dict) -> Any:
    """Composio returns its payload as JSON inside the first text content item."""
    for item in (result or {}).get("content") or []:
        if not isinstance(item, dict):
            continue
        text = item.get("text") or ""
        if not text.strip():
            continue
        try:
            return json.loads(text)
        except (TypeError, ValueError):
            continue
    return None


def payload_of(result: dict) -> dict:
    """Unwrap ``{successful, data: {...}}`` and older flat shapes."""
    body = _json_text(result)
    if not isinstance(body, dict):
        return {}
    data = body.get("data")
    if isinstance(data, dict):
        merged = dict(data)
        merged.setdefault("successful", body.get("successful"))
        merged.setdefault("error", body.get("error"))
        return merged
    return body


def _first_url(node: Any, depth: int = 0) -> str:
    if depth > 6:
        return ""
    if isinstance(node, dict):
        for key in ("redirect_url", "redirectUrl", "redirect_uri"):
            value = node.get(key)
            if isinstance(value, str) and value.startswith("http"):
                return value
        for value in node.values():
            found = _first_url(value, depth + 1)
            if found:
                return found
    elif isinstance(node, list):
        for value in node:
            found = _first_url(value, depth + 1)
            if found:
                return found
    return ""


def _results_map(node: Any) -> dict[str, dict]:
    """Accept `results` as a slug->row map or as a list of rows."""
    out: dict[str, dict] = {}
    if isinstance(node, dict):
        for slug, row in node.items():
            if isinstance(row, dict):
                out[str(slug)] = row
    elif isinstance(node, list):
        for row in node:
            if isinstance(row, dict) and row.get("toolkit"):
                out[str(row["toolkit"])] = row
    return out


def _app_row(slug: str, row: dict, error: str = "") -> dict:
    meta = BY_SLUG.get(slug, {"slug": slug, "label": slug.replace("_", " ").title(), "icon": "lucide:plug"})
    accounts = []
    for acc in row.get("accounts") or []:
        if not isinstance(acc, dict):
            continue
        info = acc.get("user_info") or {}
        accounts.append(
            {
                "id": str(acc.get("id") or ""),
                "status": str(acc.get("status") or ""),
                "email": str((info or {}).get("email") or ""),
                "name": str((info or {}).get("name") or ""),
            }
        )
    raw = str(row.get("status") or "").lower()
    state = _STATE.get(raw, "unknown")
    if accounts and all(a["status"] == "active" for a in accounts) and state != "failed":
        state = "connected"
    return {
        "toolkit": slug,
        "label": meta["label"],
        "icon": meta["icon"],
        "status": state,
        "raw_status": raw,
        "accounts": accounts,
        "redirect_url": _first_url(row),
        "error": error,
    }


async def apps(registry: McpRegistry, names: list[str] | None = None) -> dict:
    """Real connection state for the offered apps.

    Returns ``{signed_in, server, apps, error}``. An unconfigured server or a
    Composio error is reported as text — never as a fake "connected".
    """
    slugs = [s for s in (names or [t["slug"] for t in TOOLKITS]) if s in BY_SLUG]
    server = find_server(registry)
    if not server:
        return {
            "signed_in": False,
            "server": "",
            "apps": [_app_row(slug, {}, "Composio is not configured.") for slug in slugs],
            "error": "",
        }
    try:
        result = await registry.call_tool(
            server["id"],
            TOOL_MANAGE,
            {"toolkits": [{"name": slug, "action": "list"} for slug in slugs]},
            timeout=60,
        )
    except Exception as exc:  # noqa: BLE001 - expired token, network, MCP error
        message = str(exc).strip() or type(exc).__name__
        log.warning("Composio app state failed: %s", message)
        return {
            "signed_in": False,
            "server": server.get("name") or "",
            "apps": [_app_row(slug, {}) for slug in slugs],
            "error": message,
        }
    payload = payload_of(result)
    results = _results_map(payload.get("results"))
    error = str(payload.get("error") or "")
    if payload.get("successful") is False and not error:
        error = str(payload.get("message") or "Composio could not report the app connections.")
    rows = [
        _app_row(slug, results.get(slug) or {}, error if not results else "")
        for slug in slugs
    ]
    return {
        "signed_in": bool(results) or bool(payload.get("successful")),
        "server": server.get("name") or "",
        "apps": rows,
        "error": error,
    }


async def connect_app(registry: McpRegistry, toolkit: str) -> dict:
    """Start (or restart) the browser sign-in for one app.

    Returns ``{ok, status, redirect_url, error, app}``. The user must finish the
    provider page in the browser; the GUI then re-reads :func:`apps`.
    """
    if toolkit not in BY_SLUG:
        return {"ok": False, "status": "unknown", "redirect_url": "", "error": f"Unknown app: {toolkit}", "app": None}
    server = find_server(registry)
    if not server:
        return {
            "ok": False,
            "status": "unknown",
            "redirect_url": "",
            "error": "Composio is not configured. Sign in first.",
            "app": None,
        }
    try:
        result = await registry.call_tool(
            server["id"],
            TOOL_MANAGE,
            {"toolkits": [{"name": toolkit, "action": "add"}]},
            timeout=60,
        )
    except Exception as exc:  # noqa: BLE001 - expired token, network, MCP error
        message = str(exc).strip() or type(exc).__name__
        log.warning("Composio app connect failed for %s: %s", toolkit, message)
        return {"ok": False, "status": "failed", "redirect_url": "", "error": message, "app": None}
    payload = payload_of(result)
    results = _results_map(payload.get("results"))
    row = results.get(toolkit) or {}
    app = _app_row(toolkit, row)
    url = app["redirect_url"] or _first_url(payload)
    error = str(payload.get("error") or "")
    if not url and app["status"] != "connected" and not error:
        error = f"Composio did not return a sign-in link for {app['label']}."
    log.info("Composio app %s -> %s (link: %s)", toolkit, app["status"], "yes" if url else "no")
    return {
        "ok": bool(url or app["status"] == "connected"),
        "status": app["status"],
        "redirect_url": url,
        "error": error,
        "app": app,
    }
