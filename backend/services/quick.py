"""One-step "base URL + key" connect for connectors, MCP servers and AI models.

Every interface (TUI, GUI, CLI) uses the same helpers so a Composio MCP URL,
a plain REST API or an OpenAI-compatible model endpoint only needs the URL and
the token. The URL decides what is created:

* MCP-ish URL (``/mcp``, ``/sse``, ``mcp.*`` host, ``connect.composio.dev``)
  -> MCP server (streamable HTTP / SSE) with the right auth header.
* Anything else -> ``custom-api`` connector account.

Model URLs are handled by :func:`connect_model`, which detects the provider
kind/auth/format from the URL, stores the key in the vault and returns the
model list.
"""
from __future__ import annotations

from typing import Any
from urllib.parse import urlparse

from backend.core.errors import ConnectorError
from backend.mcp import McpError
from backend.schemas import ProviderCreate, ProviderUpdate

# Predefined remote MCP servers. Add new entries here to make them appear in
# both the TUI and GUI preset pickers.
MCP_PRESETS: list[dict[str, str]] = [
    {
        "id": "composio",
        "name": "Composio (1000+ apps)",
        "url": "https://connect.composio.dev/mcp",
        "transport": "http",
        "header": "x-consumer-api-key",
        "hint": "Paste your Composio consumer key (starts with ck_).",
    },
    {
        "id": "context7",
        "name": "Context7 (library docs)",
        "url": "https://mcp.context7.com/mcp",
        "transport": "http",
        "header": "CONTEXT7_API_KEY",
        "hint": "Optional: paste your Context7 API key.",
    },
]


# --------------------------------------------------------------------------- helpers
def _host(url: str) -> str:
    try:
        return (urlparse(url).hostname or "").lower()
    except Exception:
        return ""


def is_mcp_url(url: str) -> bool:
    """True when a URL looks like a remote MCP endpoint (HTTP or SSE)."""
    try:
        parsed = urlparse(url)
    except Exception:
        return False
    host = (parsed.hostname or "").lower()
    path = (parsed.path or "").lower().rstrip("/")
    if host.endswith("composio.dev"):
        return True
    if host.startswith("mcp.") or ".mcp." in host:
        return True
    return path.endswith("/mcp") or path.endswith("/sse") or "/mcp/" in path


def infer_auth_header(url: str) -> str:
    """Header name a host expects for its token. ``Authorization`` = Bearer."""
    host = _host(url)
    if host.endswith("composio.dev"):
        return "x-consumer-api-key"
    if host.endswith("context7.com"):
        return "CONTEXT7_API_KEY"
    if "anthropic.com" in host:
        return "x-api-key"
    return "Authorization"


def _auth_header_value(header: str, key: str) -> str:
    if not key:
        return ""
    if header.lower() == "authorization":
        return f"Bearer {key}"
    return key


def default_name(url: str, prefix: str = "") -> str:
    host = _host(url) or "custom"
    if "composio" in host:
        return "composio"
    labels = [p for p in host.split(".") if p not in ("www", "api", "mcp", "connect", "app", "dev")]
    base = labels[0] if labels else host
    return f"{prefix}{base}" if prefix else base


def _validate_url(url: str, label: str = "URL") -> str:
    url = (url or "").strip()
    if not url:
        raise ValueError(f"{label} is required.")
    if not url.startswith(("http://", "https://")):
        raise ValueError(f"{label} must start with http:// or https://")
    return url.rstrip("/")


# --------------------------------------------------------------------------- connector / MCP
async def connect_url(
    svc,
    url: str,
    key: str = "",
    name: str = "",
    header: str = "",
    transport: str = "",
    test: bool = True,
) -> dict[str, Any]:
    """Connect any URL with an optional key. Returns a result dict.

    Result keys: ``kind`` (``"mcp"`` or ``"connector"``), ``ok``, ``error``,
    plus ``server``/``tools`` for MCP or ``account`` for connectors.
    """
    url = _validate_url(url, "Base URL")
    key = (key or "").strip()
    name = (name or "").strip()

    if transport == "stdio" or is_mcp_url(url):
        return await _connect_mcp(svc, url, key, name, header, transport, test)
    return await _connect_rest(svc, url, key, name, header, test)


async def _connect_mcp(
    svc,
    url: str,
    key: str,
    name: str,
    header: str,
    transport: str,
    test: bool,
) -> dict[str, Any]:
    if not url:
        raise ValueError("MCP server URL is required.")
    path = (urlparse(url).path or "").lower().rstrip("/")
    mcp_transport = transport if transport in ("http", "sse") else ("sse" if path.endswith("/sse") else "http")
    header_name = (header or "").strip() or infer_auth_header(url)
    headers: dict[str, str] = {}
    if key:
        headers[header_name] = _auth_header_value(header_name, key)

    # Older builds could save an MCP URL as a broken custom-api account.
    # Remove those stale rows now that the URL is correctly handled as MCP.
    for acc in svc.connectors.list_accounts():
        if acc.get("connector_id") == "custom-api" and (acc.get("config") or {}).get("base_url", "").rstrip("/") == url:
            svc.connectors.delete_account(acc["id"])

    # Reuse an existing server with the same URL so re-connecting just updates
    # the key instead of creating duplicates.
    existing = next((s for s in svc.mcp.list_servers() if (s.get("url") or "").rstrip("/") == url), None)
    if existing:
        server = svc.mcp.update_server(
            existing["id"],
            headers=headers or existing.get("headers") or {},
            transport=mcp_transport,
            enabled=True,
        )
    else:
        final_name = name or default_name(url)
        taken = {(s.get("name") or "").lower() for s in svc.mcp.list_servers()}
        candidate, n = final_name, 2
        while candidate.lower() in taken:
            candidate = f"{final_name}-{n}"
            n += 1
        server = svc.mcp.add_server(candidate, mcp_transport, url=url, headers=headers)

    result = {"kind": "mcp", "ok": True, "error": "", "server": server, "tools": []}
    if test:
        try:
            tested = await svc.mcp.test_server(server["id"])
        except McpError as exc:  # pragma: no cover - test_server catches internally
            tested = {"ok": False, "error": str(exc), "tools": []}
        result["ok"] = bool(tested.get("ok"))
        result["error"] = str(tested.get("error") or "")
        result["tools"] = list(tested.get("tools") or [])
        fresh = svc.mcp.get_server(server["id"])
        if fresh:
            result["server"] = fresh
    return result


async def _connect_rest(
    svc,
    url: str,
    key: str,
    name: str,
    header: str,
    test: bool,
) -> dict[str, Any]:
    header_name = (header or "").strip() or infer_auth_header(url)
    auth_type = "bearer" if header_name.lower() == "authorization" else "header"
    config = {
        "base_url": url,
        "auth_type": auth_type,
        "auth_header": "" if auth_type == "bearer" else header_name,
        "test_path": "",
    }
    account_name = name or default_name(url)
    try:
        account = svc.connectors.create_account("custom-api", account_name, config, client_secret=key or None)
    except ConnectorError as exc:
        raise ValueError(str(exc)) from exc
    result = {"kind": "connector", "ok": True, "error": "", "account": account, "header": header_name}
    if test:
        tested = await svc.connectors.test(account["id"])
        result["ok"] = bool(tested.get("ok"))
        result["error"] = str(tested.get("error") or "")
    return result


# --------------------------------------------------------------------------- AI model
# host fragment -> (kind, api_format, auth_method)
_PROVIDER_HOSTS: tuple[tuple[str, tuple[str, str, str]], ...] = (
    ("api.openai.com", ("openai", "openai", "bearer")),
    ("anthropic.com", ("anthropic", "anthropic", "x-api-key")),
    ("generativelanguage.googleapis.com", ("gemini", "gemini", "query-key")),
    ("openrouter.ai", ("openrouter", "openai", "bearer")),
    ("api.groq.com", ("groq", "openai", "bearer")),
    ("api.together.xyz", ("together", "openai", "bearer")),
    ("api.fireworks.ai", ("fireworks", "openai", "bearer")),
    ("api.deepseek.com", ("deepseek", "openai", "bearer")),
    ("api.mistral.ai", ("mistral", "openai", "bearer")),
    ("localhost:11434", ("ollama", "openai", "none")),
    ("127.0.0.1:11434", ("ollama", "openai", "none")),
    ("localhost:1234", ("lmstudio", "openai", "none")),
    ("127.0.0.1:1234", ("lmstudio", "openai", "none")),
)


def detect_provider(base_url: str) -> dict[str, str]:
    """Infer provider kind, wire format and auth method from a base URL."""
    low = (base_url or "").lower()
    for fragment, (kind, fmt, auth) in _PROVIDER_HOSTS:
        if fragment in low:
            return {"kind": kind, "api_format": fmt, "auth_method": auth}
    return {"kind": "openai_compatible", "api_format": "openai", "auth_method": "bearer"}


def pick_model(kind: str, models: list[str], wanted: str = "") -> str:
    if wanted and (not models or wanted in models):
        return wanted
    if not models:
        return wanted
    from backend.providers.catalog import load_catalog

    catalog_ids = [m.get("id") for m in load_catalog().get("models", []) if m.get("kind") == kind]
    for cid in catalog_ids:
        if cid in models:
            return str(cid)
    return models[0]


async def connect_model(
    svc,
    base_url: str,
    key: str = "",
    name: str = "",
    model: str = "",
    api_format: str = "",
    kind: str = "",
) -> dict[str, Any]:
    """Create (or update) a provider from a base URL + key and fetch its models.

    Returns ``{kind, ok, error, provider, models, model}``. ``provider`` is a
    plain dict (``ProviderOut.model_dump()``).
    """
    base_url = _validate_url(base_url, "Base URL")
    if is_mcp_url(base_url):
        raise ValueError(
            "That looks like an MCP endpoint (e.g. Composio). Add it as a connector or MCP server instead."
        )
    key = (key or "").strip()
    model = (model or "").strip()
    detected = detect_provider(base_url)
    kind = (kind or "").strip() or detected["kind"]
    if not api_format:
        api_format = detected["api_format"] if kind == detected["kind"] else ("anthropic" if kind == "anthropic" else "gemini" if kind == "gemini" else "openai")
    auth_method = detected["auth_method"] if kind == detected["kind"] else "bearer"
    if kind in ("ollama", "lmstudio"):
        auth_method = "none"
    is_local = kind in ("ollama", "lmstudio")

    # Reuse a provider already pointing at the same endpoint.
    existing = next(
        (p for p in svc.providers.list_providers() if (p.base_url or "").rstrip("/") == base_url),
        None,
    )
    if existing:
        update: dict[str, Any] = {"enabled": True}
        if key:
            update["api_key"] = key
        if model:
            update["default_model"] = model
        svc.providers.update_provider(existing.id, ProviderUpdate(**update))
        provider_id = existing.id
    else:
        data = ProviderCreate(
            name=(name or "").strip() or default_name(base_url, "provider-"),
            kind=kind,
            base_url=base_url,
            auth_method=auth_method,
            api_format=api_format,
            api_key=key or None,
            default_model=model,
            is_local=is_local,
        )
        provider = svc.providers.create_provider(data)
        provider_id = provider.id

    result: dict[str, Any] = {"kind": "model", "ok": True, "error": "", "models": [], "model": model}
    try:
        tested = await svc.providers.test_connection(provider_id)
    except Exception as exc:  # noqa: BLE001 - keep the provider, report the error
        tested = {"ok": False, "models": [], "error": str(exc)}
    models = [str(m) for m in (tested.get("models") or [])]
    result["models"] = models
    result["ok"] = bool(tested.get("ok"))
    result["error"] = str(tested.get("error") or "")

    provider = svc.providers.get_provider(provider_id)
    current = (provider.default_model if provider else "") or ""
    chosen = pick_model(kind, models, model or current)
    if chosen and provider and provider.default_model != chosen:
        provider = svc.providers.update_provider(provider_id, ProviderUpdate(default_model=chosen))
        if not result["model"]:
            result["model"] = chosen
    if not result["model"]:
        result["model"] = chosen
    result["provider"] = provider.model_dump() if provider else None
    return result


def presets_payload() -> dict[str, Any]:
    """Presets shared with the frontends."""
    try:
        from backend.providers.catalog import load_catalog

        providers = load_catalog().get("providers", [])
        models = load_catalog().get("models", [])
    except Exception:  # noqa: BLE001
        providers, models = [], []
    return {"mcp": MCP_PRESETS, "providers": providers, "models": models}
