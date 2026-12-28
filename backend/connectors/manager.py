"""Universal connector framework.

Connectors implement a consistent interface and declare their permissions and
available actions. The ConnectorManager owns the registry, account records,
audit logging, and approval gating for modifying actions. Secrets (OAuth
tokens, API keys) live in the encrypted vault — never in the DB or browser.
"""
from __future__ import annotations

import json
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass, field, asdict
from typing import Any

from sqlalchemy import select

from backend.core.errors import ApprovalRequired, ConnectorError, NotConfigured
from backend.core.events import get_bus
from backend.core.logging import get_logger
from backend.core.secrets import SecretVault, get_vault
from backend.database.db import Database
from backend.database.models import ConnectorAccount, ConnectorAudit
from backend.connectors.base import ActionSpec, BaseConnector, ConnectorSpec
from backend.connectors.slack import SlackConnector
from backend.connectors.discord import DiscordConnector
from backend.connectors.notion import NotionConnector
from backend.connectors.microsoft import (
    MicrosoftCalendarConnector,
    OneDriveConnector,
    OutlookConnector,
    TeamsConnector,
)
from backend.connectors.ai import OllamaConnector, OpenAICompatibleConnector
from backend.connectors.extra import (
    GitHubConnector,
    GoogleCalendarConnector,
    GoogleSheetsConnector,
    JiraConnector,
    LinearConnector,
    TelegramConnector,
)
import importlib

log = get_logger("connectors")

# Full-colour brand icon per connector, served by the icon cache (Iconify logos set).
# Without this the GUI falls back to a grey placeholder icon.
CONNECTOR_ICONS: dict[str, str] = {
    "google-drive": "logos:google-drive",
    "gmail": "logos:google-gmail",
    "google-calendar": "logos:google-calendar",
    "google-sheets": "simple-icons:googlesheets",
    "github": "logos:github-icon",
    "slack": "logos:slack-icon",
    "discord": "logos:discord-icon",
    "notion": "logos:notion",
    "onedrive": "logos:microsoft-onedrive",
    "outlook": "vscode-icons:file-type-outlook",
    "microsoft-calendar": "logos:microsoft-icon",
    "teams": "logos:microsoft-teams",
    "linear": "logos:linear-icon",
    "jira": "logos:jira",
    "telegram": "logos:telegram",
    "openai-compatible": "lucide:brain-circuit",
    "ollama": "simple-icons:ollama",
    "custom-api": "lucide:globe",
    "local-fs": "lucide:folder-open",
}


def icon_for(connector_id: str) -> str:
    return CONNECTOR_ICONS.get(connector_id, "lucide:plug")


def google_redirect_port(account: ConnectorAccount | Any) -> int:
    """Loopback port for Google OAuth redirects (account override or server port)."""
    cfg = getattr(account, "config", None) or {}
    try:
        port = int(cfg.get("port") or 0)
        if port:
            return port
    except (TypeError, ValueError):
        pass
    try:
        from backend.core.config import get_settings

        return int(get_settings().port)
    except Exception:
        return 8765


# --------------------------------------------------------------------------- Google Drive
class GoogleDriveConnector(BaseConnector):
    spec = ConnectorSpec(
        id="google-drive", name="Google Drive",
        description="Browse, scan and sanitize files from Google Drive. Uploads sanitized copies to a destination folder.",
        auth_type="oauth2",
        scopes=["https://www.googleapis.com/auth/drive.readonly", "https://www.googleapis.com/auth/drive.file"],
        setup_help="Create an OAuth client in Google Cloud Console (Desktop app type). Enter its client_id and client_secret here, then authorize.",
        actions=[
            ActionSpec("list_files", "List files", "List files in a Drive folder", {"type": "object", "properties": {"folder_id": {"type": "string"}}}, modifies_external=False),
            ActionSpec("download_file", "Download file", "Download a file to controlled temp storage", {"type": "object", "properties": {"file_id": {"type": "string"}}}, modifies_external=False),
            ActionSpec("upload_copy", "Upload sanitized copy", "Upload a sanitized copy to a destination folder", {"type": "object", "properties": {"local_path": {"type": "string"}, "name": {"type": "string"}, "folder_id": {"type": "string"}}}, modifies_external=True, requires_approval=True),
        ],
    )

    def _client(self):
        from backend.connectors.google import DriveClient, GoogleOAuth, GoogleTokenManager

        cid = self.account.config.get("client_id", "")
        csec = self.vault.get(f"google-drive:{self.account.id}:secret") or ""
        if not cid or not csec:
            raise NotConfigured("Google Drive client_id/client_secret not set.")
        oauth = GoogleOAuth(cid, csec, google_redirect_port(self.account))
        tokens = GoogleTokenManager(self.vault, f"google-drive:{self.account.id}:tokens", oauth)
        return DriveClient(tokens)

    async def test(self) -> bool:
        try:
            client = self._client()
            await client.list_files(page_size=1)
            return True
        except Exception as exc:
            log.warning("drive test failed: %s", exc)
            return False

    async def execute(self, action: str, params: dict, *, approved: bool = False) -> Any:
        client = self._client()
        if action == "list_files":
            files = await client.list_files(params.get("folder_id"), page_size=params.get("page_size", 100))
            self.audit("list_files", {"count": len(files)})
            return {"files": files}
        if action == "download_file":
            import tempfile
            from pathlib import Path

            from backend.core.config import get_settings

            dest = Path(get_settings().temp_dir) / f"drive_{params['file_id']}_{int(time.time())}"
            n = await client.download(params["file_id"], dest, get_settings().max_file_size_mb * 1024 * 1024)
            self.audit("download_file", {"file_id": params["file_id"], "bytes": n})
            return {"local_path": str(dest), "bytes": n}
        if action == "upload_copy":
            if not approved:
                raise ApprovalRequired("Uploading to Google Drive requires explicit approval.")
            res = await client.upload(params["local_path"], params["name"], params.get("folder_id"))
            self.audit("upload_copy", {"file_id": res.get("id"), "name": params["name"]})
            return res
        raise ConnectorError(f"Unknown action: {action}")


# --------------------------------------------------------------------------- Gmail
class GmailConnector(BaseConnector):
    spec = ConnectorSpec(
        id="gmail", name="Gmail",
        description="Read, search and summarize Gmail. Draft and send approved emails.",
        auth_type="oauth2",
        scopes=["https://www.googleapis.com/auth/gmail.readonly", "https://www.googleapis.com/auth/gmail.compose", "https://www.googleapis.com/auth/gmail.send"],
        setup_help="Create an OAuth client in Google Cloud Console (Desktop app type), enable Gmail API, then authorize.",
        actions=[
            ActionSpec("list_messages", "List messages", "List/search messages", {"type": "object", "properties": {"query": {"type": "string"}, "max_results": {"type": "integer"}}}, modifies_external=False),
            ActionSpec("get_message", "Get message", "Fetch a full message", {"type": "object", "properties": {"message_id": {"type": "string"}}}, modifies_external=False),
            ActionSpec("send_message", "Send message", "Send an approved email", {"type": "object", "properties": {"to": {"type": "string"}, "subject": {"type": "string"}, "body": {"type": "string"}, "cc": {"type": "string"}}}, modifies_external=True, requires_approval=True),
        ],
    )

    def _client(self):
        from backend.connectors.google import GmailClient, GoogleOAuth, GoogleTokenManager

        cid = self.account.config.get("client_id", "")
        csec = self.vault.get(f"gmail:{self.account.id}:secret") or ""
        if not cid or not csec:
            raise NotConfigured("Gmail client_id/client_secret not set.")
        oauth = GoogleOAuth(cid, csec, google_redirect_port(self.account))
        tokens = GoogleTokenManager(self.vault, f"gmail:{self.account.id}:tokens", oauth)
        return GmailClient(tokens)

    async def test(self) -> bool:
        try:
            client = self._client()
            await client.list_messages(max_results=1)
            return True
        except Exception as exc:
            log.warning("gmail test failed: %s", exc)
            return False

    async def execute(self, action: str, params: dict, *, approved: bool = False) -> Any:
        from backend.connectors.google import GmailClient

        client = self._client()
        if action == "list_messages":
            msgs = await client.list_messages(params.get("query", ""), params.get("max_results", 25))
            self.audit("list_messages", {"count": len(msgs)})
            return {"messages": msgs}
        if action == "get_message":
            data = await client.get_message(params["message_id"])
            parsed = GmailClient.parse_message(data)
            self.audit("get_message", {"message_id": params["message_id"]})
            return parsed
        if action == "send_message":
            if not approved:
                raise ApprovalRequired("Sending email requires explicit approval.")
            raw = GmailClient.build_raw(params["to"], params["subject"], params["body"], params.get("cc", ""))
            res = await client.send_raw(raw)
            self.audit("send_message", {"to": params["to"], "subject": params["subject"], "message_id": res.get("id")})
            return res
        raise ConnectorError(f"Unknown action: {action}")


# --------------------------------------------------------------------------- Local filesystem
class LocalFilesystemConnector(BaseConnector):
    spec = ConnectorSpec(
        id="local-fs", name="Local Filesystem",
        description="Read files from authorized local directories.",
        auth_type="none",
        actions=[
            ActionSpec("list_files", "List files", "List files in an authorized directory", {"type": "object", "properties": {"path": {"type": "string"}}}, modifies_external=False),
        ],
    )

    async def test(self) -> bool:
        return True

    async def execute(self, action: str, params: dict, *, approved: bool = False) -> Any:
        from backend.core.paths import iter_files, resolve_safe_path

        if action == "list_files":
            root = resolve_safe_path(params["path"])
            files = [str(p) for p in iter_files(root, recursive=False)]
            self.audit("list_files", {"path": params["path"], "count": len(files)})
            return {"files": files}
        raise ConnectorError(f"Unknown action: {action}")


# --------------------------------------------------------------------------- Custom API
class CustomApiConnector(BaseConnector):
    """Generic HTTP connector configured with a base URL + credential.

    Config (non-secret):
      - base_url: e.g. https://api.example.com
      - auth_type: bearer | header | query | basic | none
      - auth_header: header/query parameter name (default X-API-Key / api_key)
      - test_path: path appended to base_url for connection tests (default "")
    Secret (encrypted in vault): the API key / token / "user:pass".
    """

    spec = ConnectorSpec(
        id="custom-api",
        name="Custom API (Base URL + Key)",
        description="Connect any HTTP API by supplying its base URL and an API key or auth token.",
        auth_type="api_key",
        setup_help="Enter the API's base URL and how it authenticates (Bearer, API key header, query param or Basic).",
        actions=[
            ActionSpec("ping", "Ping", "Send a GET request to the base URL to check connectivity", {"type": "object", "properties": {"path": {"type": "string"}}}, modifies_external=False),
            ActionSpec("request", "Request", "Call any endpoint on the API", {"type": "object", "properties": {"method": {"type": "string"}, "path": {"type": "string"}, "query": {"type": "object"}, "body": {"type": "object"}}}, modifies_external=True, requires_approval=True),
        ],
    )

    def _auth(self) -> tuple[dict[str, str], dict[str, str]]:
        """Return (headers, query_params) carrying the credential."""
        cfg = self.account.config or {}
        auth_type = (cfg.get("auth_type") or "bearer").lower()
        header_name = cfg.get("auth_header") or ("Authorization" if auth_type == "bearer" else "X-API-Key")
        secret = self.vault.get(f"{self.spec.id}:{self.account.id}:secret") or ""
        headers: dict[str, str] = {}
        query: dict[str, str] = {}
        if auth_type == "none" or not secret:
            return headers, query
        if auth_type == "bearer":
            headers["Authorization"] = f"Bearer {secret}"
        elif auth_type == "header":
            headers[header_name] = secret
        elif auth_type == "query":
            query[cfg.get("auth_header") or "api_key"] = secret
        elif auth_type == "basic":
            import base64

            token = secret if ":" in secret else f":{secret}"
            headers["Authorization"] = "Basic " + base64.b64encode(token.encode()).decode()
        return headers, query

    def _url(self, path: str = "") -> str:
        base = ((self.account.config or {}).get("base_url") or "").rstrip("/")
        if not base:
            raise NotConfigured("Custom API base_url not set.")
        if not (base.startswith("http://") or base.startswith("https://")):
            raise ConnectorError("Custom API base_url must start with http:// or https://")
        if not path:
            return base
        return f"{base}/{path.lstrip('/')}"

    async def test(self) -> bool:
        try:
            import httpx

            headers, params = self._auth()
            test_path = (self.account.config or {}).get("test_path") or ""
            headers.setdefault("Accept", "application/json")
            timeout = float((self.account.config or {}).get("timeout") or 15)
            async with httpx.AsyncClient(timeout=timeout) as client:
                res = await client.get(self._url(test_path), headers=headers, params=params)
            if res.status_code >= 400:
                self._last_test_error = f"HTTP {res.status_code} from {self._url(test_path)}"
                return False
            self._last_test_error = ""
            return True
        except Exception as exc:
            self._last_test_error = str(exc)[:300]
            log.warning("custom-api test failed: %s", exc)
            return False

    async def execute(self, action: str, params: dict, *, approved: bool = False) -> Any:
        import httpx

        headers, auth_query = self._auth()
        headers.setdefault("Accept", "application/json")

        if action == "ping":
            url = self._url(params.get("path", (self.account.config or {}).get("test_path") or ""))
            query = {**(params.get("query") or {}), **auth_query}
            try:
                async with httpx.AsyncClient(timeout=20) as client:
                    res = await client.get(url, headers=headers, params=query)
            except httpx.HTTPError as exc:
                raise ConnectorError(f"Custom API unreachable ({type(exc).__name__}): {url}") from exc
            self.audit("ping", {"url": url, "status": res.status_code})
            return {"status": res.status_code, "body": _safe_json(res)}

        if action == "request":
            method = str(params.get("method") or "GET").upper()
            if method not in ("GET", "POST", "PUT", "PATCH", "DELETE"):
                raise ConnectorError(f"Unsupported method: {method}")
            if method != "GET" and not approved:
                raise ApprovalRequired(f"{method} request to the custom API requires explicit approval.")
            url = self._url(params.get("path", ""))
            query = {**(params.get("query") or {}), **auth_query}
            try:
                async with httpx.AsyncClient(timeout=30) as client:
                    res = await client.request(
                        method, url, headers=headers, params=query,
                        json=params.get("body") if method != "GET" else None,
                    )
            except httpx.HTTPError as exc:
                raise ConnectorError(f"Custom API request failed ({type(exc).__name__}): {url}") from exc
            self.audit("request", {"method": method, "url": url, "status": res.status_code})
            return {"status": res.status_code, "body": _safe_json(res)}

        raise ConnectorError(f"Unknown action: {action}")


def _safe_json(res) -> Any:
    try:
        return res.json()
    except Exception:
        return res.text[:2000]


# --------------------------------------------------------------------------- Registry
_REGISTRY: dict[str, type[BaseConnector]] = {
    "google-drive": GoogleDriveConnector,
    "gmail": GmailConnector,
    "google-calendar": GoogleCalendarConnector,
    "google-sheets": GoogleSheetsConnector,
    "local-fs": LocalFilesystemConnector,
    "slack": SlackConnector,
    "discord": DiscordConnector,
    "notion": NotionConnector,
    "github": GitHubConnector,
    "linear": LinearConnector,
    "jira": JiraConnector,
    "telegram": TelegramConnector,
    "custom-api": CustomApiConnector,
    "onedrive": OneDriveConnector,
    "outlook": OutlookConnector,
    "microsoft-calendar": MicrosoftCalendarConnector,
    "teams": TeamsConnector,
    "openai-compatible": OpenAICompatibleConnector,
    "ollama": OllamaConnector,
}


class ConnectorManager:
    def __init__(self, db: Database, vault: SecretVault | None = None):
        self.db = db
        self.vault = vault or get_vault()

    def list_specs(self) -> list[dict]:
        return [
            {"id": s.id, "name": s.name, "description": s.description, "auth_type": s.auth_type,
             "icon": icon_for(s.id),
             "scopes": s.scopes, "setup_help": s.setup_help,
             "actions": [{"id": a.id, "name": a.name, "description": a.description, "modifies_external": a.modifies_external, "requires_approval": a.requires_approval} for a in s.actions]}
            for s in (c.spec for c in _REGISTRY.values())
        ]

    def get_spec(self, connector_id: str) -> dict | None:
        cls = _REGISTRY.get(connector_id)
        if not cls:
            return None
        s = cls.spec
        return {
            "id": s.id, "name": s.name, "description": s.description, "auth_type": s.auth_type,
            "icon": icon_for(s.id),
            "scopes": list(s.scopes), "setup_help": s.setup_help,
            "actions": [
                {"id": a.id, "name": a.name, "description": a.description,
                 "modifies_external": a.modifies_external, "requires_approval": a.requires_approval}
                for a in s.actions
            ],
        }

    def is_registered(self, connector_id: str) -> bool:
        return connector_id in _REGISTRY

    def accounts_for(self, connector_id: str) -> list[dict]:
        return [a for a in self.list_accounts() if a["connector_id"] == connector_id]

    def register_custom_connector(self, name: str, class_path: str, display_name: str | None = None,
                                  description: str | None = None, auth_type: str = "api_key",
                                  setup_help: str | None = None) -> dict:
        """Dynamically import and register a custom connector class.

        class_path format: "module.package:ClassName"
        The class must inherit from BaseConnector and define a ConnectorSpec.
        """
        try:
            module_name, class_name = class_path.rsplit(":", 1)
            module = importlib.import_module(module_name)
            connector_class = getattr(module, class_name)
        except (ImportError, AttributeError, ValueError) as exc:
            raise ConnectorError(f"Could not import connector class {class_path}: {exc}")

        if not issubclass(connector_class, BaseConnector):
            raise ConnectorError(f"Connector class {class_path} does not inherit from BaseConnector")

        # Instantiate to get the spec
        # We need a dummy account/db/vault for spec inspection - use minimal setup
        from unittest.mock import MagicMock
        dummy_account = MagicMock(spec=ConnectorAccount)
        dummy_vault = MagicMock(spec=get_vault())
        dummy_db = MagicMock(spec=Database)

        try:
            instance = connector_class(dummy_account, dummy_vault, dummy_db)
        except Exception as exc:
            raise ConnectorError(f"Could not instantiate connector {class_path}: {exc}")

        spec = instance.spec
        spec.id = name
        if display_name:
            spec.name = display_name
        if description:
            spec.description = description
        if setup_help:
            spec.setup_help = setup_help

        # Register in registry
        _REGISTRY[name] = connector_class
        # Also update the spec id
        instance.spec.id = name

        return {"ok": True, "connector_id": name, "spec": {**asdict(spec), "id": name}}

    def _get_row(self, account_id: str) -> ConnectorAccount:
        with self.db.session() as s:
            acc = s.get(ConnectorAccount, account_id)
            if not acc:
                raise NotConfigured(f"Connector account {account_id} not found")
            return acc

    def list_accounts(self) -> list[dict]:
        _hidden = {"client_secret", "api_key", "token", "secret", "password", "bot_token", "access_token", "refresh_token"}
        with self.db.session() as s:
            rows = s.execute(select(ConnectorAccount).order_by(ConnectorAccount.created_at.desc())).scalars().all()
            return [
                {"id": r.id, "connector_id": r.connector_id, "name": r.name, "status": r.status,
                 "enabled": r.enabled, "scopes": r.scopes or [], "config": {k: v for k, v in (r.config or {}).items() if k.lower() not in _hidden},
                 "last_error": r.last_error, "has_secret": bool(self.vault.get(f"{r.connector_id}:{r.id}:tokens") or self.vault.get(f"{r.connector_id}:{r.id}:secret"))}
                for r in rows
            ]

    def create_account(self, connector_id: str, name: str, config: dict, *, client_secret: str | None = None) -> dict:
        if connector_id not in _REGISTRY:
            raise ConnectorError(f"Unknown connector: {connector_id}")
        if connector_id == "custom-api":
            from backend.services.quick import is_mcp_url

            base_url = str((config or {}).get("base_url") or "").strip()
            if base_url and is_mcp_url(base_url):
                raise ConnectorError(
                    "This URL is an MCP endpoint (for example Composio). Add it as an MCP server "
                    "in Connectors → MCP servers, or use Quick connect so it is detected automatically."
                )
        spec = _REGISTRY[connector_id].spec
        with self.db.session() as s:
            acc = ConnectorAccount(
                connector_id=connector_id,
                name=name,
                config=config or {},
                scopes=list(spec.scopes),
                status="pending",
            )
            s.add(acc)
            s.flush()
            aid = acc.id
        if client_secret:
            self.vault.set(f"{connector_id}:{aid}:secret", client_secret)
        return {"id": aid, "status": "pending"}

    def update_account(self, account_id: str, *, config: dict | None = None, client_secret: str | None = None, enabled: bool | None = None) -> dict:
        with self.db.session() as s:
            acc = s.get(ConnectorAccount, account_id)
            if not acc:
                raise NotConfigured(f"Connector account {account_id} not found")
            if config is not None:
                acc.config = config
            if enabled is not None:
                acc.enabled = enabled
            cid = acc.connector_id
        if client_secret is not None:
            if client_secret == "":
                self.vault.delete(f"{cid}:{account_id}:secret")
            else:
                self.vault.set(f"{cid}:{account_id}:secret", client_secret)
        return {"id": account_id, "ok": True}

    def store_tokens(self, account_id: str, tokens: dict) -> None:
        """Persist OAuth tokens returned by the loopback callback."""
        tokens = dict(tokens)
        # Normalise expiry once so every connector can share the same refresh logic.
        if "expires_in" in tokens and "expires_at" not in tokens:
            try:
                tokens["expires_at"] = time.time() + int(tokens["expires_in"]) - 60
            except (TypeError, ValueError):
                pass
        with self.db.session() as s:
            acc = s.get(ConnectorAccount, account_id)
            if not acc:
                raise NotConfigured(f"Connector account {account_id} not found")
            acc.status = "connected"
            acc.last_error = ""
            cid = acc.connector_id
        self.vault.set(f"{cid}:{account_id}:tokens", json.dumps(tokens))

    def delete_account(self, account_id: str) -> bool:
        with self.db.session() as s:
            acc = s.get(ConnectorAccount, account_id)
            if not acc:
                return False
            cid = acc.connector_id
            s.delete(acc)
        self.vault.delete(f"{cid}:{account_id}:secret")
        self.vault.delete(f"{cid}:{account_id}:tokens")
        return True

    def _instantiate(self, account_id: str) -> BaseConnector:
        with self.db.session() as s:
            acc = s.get(ConnectorAccount, account_id)
            if not acc:
                raise NotConfigured(f"Connector account {account_id} not found")
            if not acc.enabled:
                raise NotConfigured(f"Connector account {account_id} is disabled")
            # detach for use outside session
            s.expunge(acc)
        cls = _REGISTRY.get(acc.connector_id)
        if not cls:
            raise ConnectorError(f"Unknown connector: {acc.connector_id}")
        return cls(acc, self.vault, self.db)

    async def test(self, account_id: str) -> dict:
        started = time.perf_counter()
        try:
            conn = self._instantiate(account_id)
            ok = await conn.test()
            err = "" if ok else (getattr(conn, "_last_test_error", "") or "connection test failed")
            secret = conn.secret()
            if secret and len(secret) >= 4:
                err = err.replace(secret, "[REDACTED]")
            latency_ms = int((time.perf_counter() - started) * 1000)
            with self.db.session() as s:
                acc = s.get(ConnectorAccount, account_id)
                acc.status = "connected" if ok else "error"
                acc.last_error = err[:300]
            out = {"ok": ok, "latency_ms": latency_ms}
            if err:
                out["error"] = err[:300]
            return out
        except Exception as exc:
            err = str(exc)[:300]
            with self.db.session() as s:
                acc = s.get(ConnectorAccount, account_id)
                if acc:
                    acc.status = "error"
                    acc.last_error = err
            return {"ok": False, "error": err}

    async def execute(self, account_id: str, action: str, params: dict, *, approved: bool = False, autonomous: bool = False) -> Any:
        conn = self._instantiate(account_id)
        return await conn.execute(action, params, approved=approved)

    def audit_log(self, connector_id: str | None = None, limit: int = 100) -> list[dict]:
        with self.db.session() as s:
            q = select(ConnectorAudit).order_by(ConnectorAudit.created_at.desc()).limit(limit)
            if connector_id:
                q = q.where(ConnectorAudit.connector_id == connector_id)
            rows = s.execute(q).scalars().all()
            return [
                {"id": r.id, "connector_id": r.connector_id, "account_id": r.account_id,
                 "action": r.action, "detail": r.detail, "ok": r.ok, "created_at": r.created_at.isoformat() if r.created_at else ""}
                for r in rows
            ]