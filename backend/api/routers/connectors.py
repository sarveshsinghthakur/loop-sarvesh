"""Connectors router: metadata catalog, accounts, OAuth flows, execute, audit.

OAuth uses the desktop-app loopback flow with a single-use state. Google and
Microsoft also use PKCE. When LOOP has an OAuth app configured (environment
variables or a saved client), the user only clicks "Continue with <provider>";
no API URL or key is requested for a standard OAuth connector.
"""
from __future__ import annotations

import base64
import hashlib
import secrets as _secrets

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel

from backend.api.deps import require_token
from backend.connectors import catalog as connector_catalog
from backend.core.errors import ConnectorError, NotConfigured

router = APIRouter(dependencies=[Depends(require_token)])
# OAuth redirect endpoints: the browser arrives here from the provider without
# the X-LOOP-Token header, so these routes are NOT token-guarded. They are
# protected by the single-use, unguessable `state` issued by the auth-url route.
public_router = APIRouter()


def svc():
    from backend.services.container import get_services

    return get_services()


def _env_credential(connector_id: str) -> tuple[str, str]:
    settings = svc().settings
    provider = {
        "google-drive": "google", "gmail": "google", "google-calendar": "google", "google-sheets": "google",
        "onedrive": "microsoft", "outlook": "microsoft", "microsoft-calendar": "microsoft", "teams": "microsoft",
        "github": "github", "notion": "notion", "slack": "slack", "discord": "discord",
    }.get(connector_id, "")
    if not provider:
        return "", ""
    return (str(getattr(settings, f"{provider}_client_id", "") or ""),
            str(getattr(settings, f"{provider}_client_secret", "") or ""))


def _provider_for(connector_id: str) -> str:
    entry = connector_catalog.get_catalog(connector_id, svc().connectors) or {}
    return entry.get("oauth_provider", "")


@router.get("/catalog")
def catalog():
    manager = svc().connectors
    accounts = manager.list_accounts()
    rows = connector_catalog.list_catalog(manager)
    for row in rows:
        conn_accounts = [a for a in accounts if a["connector_id"] == row["id"]]
        row["connected"] = any(a["status"] == "connected" and a["enabled"] for a in conn_accounts)
        row["accounts"] = len(conn_accounts)
        cid, csec = _env_credential(row["id"])
        row["oauth_configured"] = bool(cid and csec) or any(
            (a.get("config") or {}).get("client_id") and a.get("has_secret") for a in conn_accounts
        )
    return {"connectors": rows, "oauth_providers": connector_catalog.oauth_connectors()}


@router.get("/specs")
def list_specs():
    return svc().connectors.list_specs()


@router.get("/accounts")
def list_accounts():
    return svc().connectors.list_accounts()


class AccountCreate(BaseModel):
    connector_id: str
    name: str = ""
    config: dict = {}
    client_secret: str | None = None


def _split_secret(config: dict) -> tuple[dict, str | None]:
    """The GUI sends the credential as `api_key`/`token`; it must go to the vault."""
    cfg = dict(config or {})
    secret = cfg.pop("api_key", None) or cfg.pop("token", None)
    return cfg, secret


@router.post("/accounts")
def create_account(body: AccountCreate):
    config, secret = _split_secret(body.config)
    secret = body.client_secret or secret
    try:
        return svc().connectors.create_account(body.connector_id, body.name or body.connector_id, config, client_secret=secret)
    except ConnectorError as exc:
        raise HTTPException(400, str(exc))


class AccountUpdate(BaseModel):
    config: dict | None = None
    client_secret: str | None = None
    enabled: bool | None = None


@router.patch("/accounts/{account_id}")
def update_account(account_id: str, body: AccountUpdate):
    config = body.config
    secret = body.client_secret
    if config is not None:
        config, embedded = _split_secret(config)
        if secret is None and embedded is not None:
            secret = embedded
    return svc().connectors.update_account(account_id, config=config, client_secret=secret, enabled=body.enabled)


@router.delete("/accounts/{account_id}")
def delete_account(account_id: str):
    return {"ok": svc().connectors.delete_account(account_id)}


@router.post("/accounts/{account_id}/test")
async def test_account(account_id: str):
    return await svc().connectors.test(account_id)


class ExecuteRequest(BaseModel):
    action: str
    params: dict = {}
    approved: bool = False


@router.post("/accounts/{account_id}/execute")
async def execute(account_id: str, body: ExecuteRequest):
    from backend.core.errors import ApprovalRequired

    try:
        result = await svc().connectors.execute(account_id, body.action, body.params, approved=body.approved)
        return {"ok": True, "result": result}
    except ApprovalRequired as exc:
        raise HTTPException(202, str(exc))
    except (ConnectorError, NotConfigured) as exc:
        raise HTTPException(400, str(exc))


@router.get("/audit")
def audit(connector_id: str | None = None, limit: int = 100):
    return svc().connectors.audit_log(connector_id, limit)


# ---- OAuth loopback flows ----------------------------------------------------
_pending_states: dict[str, dict] = {}
_SAFE_RETURN_ORIGINS = {f"http://127.0.0.1:{p}" for p in range(3000, 3011)} | {
    f"http://localhost:{p}" for p in range(3000, 3011)
}

_OAUTH_PROVIDERS = {
    "google-drive": "google", "gmail": "google", "google-calendar": "google", "google-sheets": "google",
    "slack": "slack", "discord": "discord",
    "onedrive": "microsoft", "outlook": "microsoft", "microsoft-calendar": "microsoft", "teams": "microsoft",
    "github": "github", "notion": "notion",
}

_PKCE_PROVIDERS = {"google", "microsoft"}


class OAuthOrigin(BaseModel):
    return_to: str | None = None


class OAuthStart(OAuthOrigin):
    account_id: str


class GoogleAuthStart(OAuthStart):
    pass


class OAuthConnect(OAuthOrigin):
    connector_id: str
    name: str = ""


def _redirect_origin(return_to: str | None) -> str:
    if return_to and return_to in _SAFE_RETURN_ORIGINS:
        return return_to
    try:
        port = svc().settings.port
        if return_to in (f"http://127.0.0.1:{port}", f"http://localhost:{port}"):
            return return_to
    except Exception:  # noqa: BLE001
        pass
    return ""


def _make_oauth(provider: str, client_id: str, client_secret: str, port: int):
    if provider == "google":
        from backend.connectors.google import GoogleOAuth

        return GoogleOAuth(client_id, client_secret, port)
    if provider == "slack":
        from backend.connectors.slack import SlackOAuth

        return SlackOAuth(client_id, client_secret, port)
    if provider == "discord":
        from backend.connectors.discord import DiscordOAuth

        return DiscordOAuth(client_id, client_secret, port)
    if provider == "microsoft":
        from backend.connectors.oauth import MicrosoftOAuth

        return MicrosoftOAuth(client_id, client_secret, port)
    if provider == "github":
        from backend.connectors.oauth import GitHubOAuth

        return GitHubOAuth(client_id, client_secret, port)
    if provider == "notion":
        from backend.connectors.oauth import NotionOAuth

        return NotionOAuth(client_id, client_secret, port)
    raise ConnectorError(f"Unsupported OAuth provider: {provider}")


def _pkce_pair() -> tuple[str, str]:
    verifier = _secrets.token_urlsafe(64)[:96]
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    return verifier, challenge


def _start_auth(account_id: str, return_to: str | None, *, expected_provider: str | None = None) -> dict:
    from backend.database.models import ConnectorAccount

    with svc().db.session() as s:
        acc = s.get(ConnectorAccount, account_id)
        if not acc:
            raise HTTPException(404, "Account not found")
        connector_id = acc.connector_id
        cid = (acc.config or {}).get("client_id", "")
        csec = svc().vault.get(f"{connector_id}:{acc.id}:secret") or ""
        account_scopes = list(acc.scopes or [])
        port_cfg = (acc.config or {}).get("port")
    provider = _OAUTH_PROVIDERS.get(connector_id)
    if not provider:
        raise HTTPException(400, f"{connector_id} does not use an OAuth browser flow")
    if expected_provider and provider != expected_provider:
        raise HTTPException(400, "This endpoint only supports Google connectors")
    env_id, env_secret = _env_credential(connector_id)
    cid = cid or env_id
    csec = csec or env_secret
    if not cid:
        raise HTTPException(409, {
            "message": f"{connector_id} needs an OAuth app before it can sign in.",
            "setup": {
                "provider": provider,
                "client_id_env": f"LOOP_{provider.upper()}_CLIENT_ID",
                "client_secret_env": f"LOOP_{provider.upper()}_CLIENT_SECRET",
                "docs": (connector_catalog.get_catalog(connector_id, svc().connectors) or {}).get("docs", ""),
            },
        })
    spec = svc().connectors.get_spec(connector_id) or {}
    scopes = account_scopes or list(spec.get("scopes") or [])
    if not scopes and provider != "notion":
        raise HTTPException(400, "No OAuth scopes configured for this connector")
    try:
        port = int(port_cfg or svc().settings.port or 8765)
    except Exception:  # noqa: BLE001
        port = 8765
    origin = _redirect_origin(return_to)
    state = _secrets.token_urlsafe(24)
    verifier = challenge = None
    if provider in _PKCE_PROVIDERS:
        verifier, challenge = _pkce_pair()
    _pending_states[state] = {
        "account_id": account_id, "origin": origin, "provider": provider,
        "code_verifier": verifier, "created_at": __import__("time").time(),
    }
    oauth = _make_oauth(provider, cid, csec, port)
    try:
        url = oauth.auth_url(scopes, state, code_challenge=challenge)
    except TypeError:
        url = oauth.auth_url(scopes, state)
    return {"url": url, "provider": provider, "scopes": scopes}


@router.post("/accounts/{account_id}/auth-url")
def account_auth_url(account_id: str, body: OAuthOrigin | None = None):
    return _start_auth(account_id, body.return_to if body else None)


@router.post("/google/auth-url")
def google_auth_url(body: GoogleAuthStart):
    return _start_auth(body.account_id, body.return_to, expected_provider="google")


@router.post("/oauth/connect")
def oauth_connect(body: OAuthConnect):
    """One-click sign-in: create/reuse the account, then return the provider URL."""
    entry = connector_catalog.get_catalog(body.connector_id, svc().connectors) or {}
    if entry.get("auth_type") != "oauth2":
        raise HTTPException(400, "This connector does not use OAuth sign-in")
    cid, csec = _env_credential(body.connector_id)
    accounts = svc().connectors.accounts_for(body.connector_id)
    account_id = accounts[0]["id"] if accounts else ""
    if not account_id:
        if not cid:
            raise HTTPException(409, {
                "message": f"{entry.get('name', body.connector_id)} needs an OAuth app configured on this LOOP install.",
                "setup": {
                    "provider": entry.get("oauth_provider", ""),
                    "client_id_env": f"LOOP_{str(entry.get('oauth_provider', '')).upper()}_CLIENT_ID",
                    "client_secret_env": f"LOOP_{str(entry.get('oauth_provider', '')).upper()}_CLIENT_SECRET",
                    "docs": entry.get("docs", ""),
                },
            })
        config = {"client_id": cid}
        created = svc().connectors.create_account(body.connector_id, body.name or entry.get("name") or body.connector_id,
                                                  config, client_secret=csec or None)
        account_id = created["id"]
    return _start_auth(account_id, body.return_to)


async def _handle_callback(provider: str, code: str, state: str, format: str):
    from fastapi.responses import JSONResponse, RedirectResponse

    from backend.database.models import ConnectorAccount

    want_json = format == "json"

    def _fail(msg: str, origin: str = ""):
        if want_json:
            return JSONResponse({"ok": False, "error": msg}, status_code=400)
        if origin and origin in _SAFE_RETURN_ORIGINS:
            return RedirectResponse(url=f"{origin}/connectors?oauth=error&message={msg[:160]}", status_code=303)
        return JSONResponse({"ok": False, "error": msg}, status_code=400)

    pending = _pending_states.pop(state, None)
    if not pending:
        return _fail("Invalid or expired OAuth state")
    if pending.get("provider") and pending["provider"] != provider:
        return _fail("OAuth state was issued for a different provider")
    account_id = pending["account_id"]
    origin = pending.get("origin", "")
    verifier = pending.get("code_verifier")
    with svc().db.session() as s:
        acc = s.get(ConnectorAccount, account_id)
        if not acc:
            return _fail("Account not found", origin)
        connector_id = acc.connector_id
        cid = (acc.config or {}).get("client_id", "")
        csec = svc().vault.get(f"{connector_id}:{acc.id}:secret") or ""
        port_cfg = (acc.config or {}).get("port")
    env_id, env_secret = _env_credential(connector_id)
    cid = cid or env_id
    csec = csec or env_secret
    try:
        port = int(port_cfg or svc().settings.port or 8765)
    except Exception:  # noqa: BLE001
        port = 8765
    try:
        oauth = _make_oauth(provider, cid, csec, port)
        try:
            tokens = await oauth.exchange_code(code, code_verifier=verifier)
        except TypeError:
            tokens = await oauth.exchange_code(code)
        svc().connectors.store_tokens(account_id, tokens)
    except ConnectorError as exc:
        return _fail(str(exc), origin)
    if want_json:
        return {"ok": True, "account_id": account_id, "status": "connected"}
    path = f"/connectors?oauth=ok&account={account_id}"
    return RedirectResponse(url=f"{origin}{path}" if origin else path, status_code=303)


@public_router.get("/google/callback")
async def google_callback(code: str = Query(...), state: str = Query(...), format: str = Query("redirect")):
    return await _handle_callback("google", code, state, format)


@public_router.get("/slack/callback")
async def slack_callback(code: str = Query(...), state: str = Query(...), format: str = Query("redirect")):
    return await _handle_callback("slack", code, state, format)


@public_router.get("/discord/callback")
async def discord_callback(code: str = Query(...), state: str = Query(...), format: str = Query("redirect")):
    return await _handle_callback("discord", code, state, format)


@public_router.get("/microsoft/callback")
async def microsoft_callback(code: str = Query(...), state: str = Query(...), format: str = Query("redirect")):
    return await _handle_callback("microsoft", code, state, format)


@public_router.get("/github/callback")
async def github_callback(code: str = Query(...), state: str = Query(...), format: str = Query("redirect")):
    return await _handle_callback("github", code, state, format)


@public_router.get("/notion/callback")
async def notion_callback(code: str = Query(...), state: str = Query(...), format: str = Query("redirect")):
    return await _handle_callback("notion", code, state, format)
