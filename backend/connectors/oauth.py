"""OAuth providers for Microsoft, GitHub and Notion.

Google, Slack and Discord keep their existing implementations in
``google.py``, ``slack.py`` and ``discord.py``.
"""
from __future__ import annotations

import base64
import urllib.parse

import httpx

from backend.core.errors import ConnectorError

AUTH = "authorize"
TOKEN = "token"


class MicrosoftOAuth:
    """Microsoft identity platform v2 authorization-code flow (PKCE supported)."""

    AUTH_URL = "https://login.microsoftonline.com/common/oauth2/v2.0/authorize"
    TOKEN_URL = "https://login.microsoftonline.com/common/oauth2/v2.0/token"

    def __init__(self, client_id: str, client_secret: str = "", redirect_port: int = 8765):
        self.client_id = client_id
        self.client_secret = client_secret
        self.redirect_uri = f"http://127.0.0.1:{redirect_port}/api/connectors/microsoft/callback"

    def auth_url(self, scopes: list[str], state: str, code_challenge: str | None = None) -> str:
        params = {
            "client_id": self.client_id,
            "redirect_uri": self.redirect_uri,
            "response_type": "code",
            "response_mode": "query",
            "scope": " ".join(scopes or ["offline_access", "User.Read"]),
            "state": state,
            "prompt": "select_account",
        }
        if code_challenge:
            params["code_challenge"] = code_challenge
            params["code_challenge_method"] = "S256"
        return f"{self.AUTH_URL}?{urllib.parse.urlencode(params)}"

    async def exchange_code(self, code: str, code_verifier: str | None = None) -> dict:
        data = {
            "client_id": self.client_id,
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": self.redirect_uri,
            "scope": "offline_access User.Read",
        }
        if self.client_secret:
            data["client_secret"] = self.client_secret
        if code_verifier:
            data["code_verifier"] = code_verifier
        async with httpx.AsyncClient(timeout=30) as client:
            res = await client.post(self.TOKEN_URL, data=data)
        if res.status_code != 200:
            raise ConnectorError(f"Microsoft token exchange failed ({res.status_code}): {res.text[:200]}")
        return res.json()

    async def refresh(self, refresh_token: str) -> dict:
        data = {
            "client_id": self.client_id,
            "grant_type": "refresh_token",
            "refresh_token": refresh_token,
            "redirect_uri": self.redirect_uri,
        }
        if self.client_secret:
            data["client_secret"] = self.client_secret
        async with httpx.AsyncClient(timeout=30) as client:
            res = await client.post(self.TOKEN_URL, data=data)
        if res.status_code != 200:
            raise ConnectorError(f"Microsoft token refresh failed ({res.status_code}): {res.text[:200]}")
        return res.json()


class GitHubOAuth:
    AUTH_URL = "https://github.com/login/oauth/authorize"
    TOKEN_URL = "https://github.com/login/oauth/access_token"

    def __init__(self, client_id: str, client_secret: str, redirect_port: int = 8765):
        self.client_id = client_id
        self.client_secret = client_secret
        self.redirect_uri = f"http://127.0.0.1:{redirect_port}/api/connectors/github/callback"

    def auth_url(self, scopes: list[str], state: str, code_challenge: str | None = None) -> str:
        params = {
            "client_id": self.client_id,
            "redirect_uri": self.redirect_uri,
            "scope": " ".join(scopes or ["repo", "read:user"]),
            "state": state,
            "allow_signup": "true",
        }
        return f"{self.AUTH_URL}?{urllib.parse.urlencode(params)}"

    async def exchange_code(self, code: str, code_verifier: str | None = None) -> dict:
        async with httpx.AsyncClient(timeout=30) as client:
            res = await client.post(
                self.TOKEN_URL,
                data={"client_id": self.client_id, "client_secret": self.client_secret,
                      "code": code, "redirect_uri": self.redirect_uri},
                headers={"Accept": "application/json"},
            )
        if res.status_code != 200:
            raise ConnectorError(f"GitHub token exchange failed ({res.status_code}): {res.text[:200]}")
        data = res.json()
        if data.get("error"):
            raise ConnectorError(f"GitHub OAuth failed: {data.get('error_description') or data.get('error')}")
        return data


class NotionOAuth:
    AUTH_URL = "https://api.notion.com/v1/oauth/authorize"
    TOKEN_URL = "https://api.notion.com/v1/oauth/token"

    def __init__(self, client_id: str, client_secret: str, redirect_port: int = 8765):
        self.client_id = client_id
        self.client_secret = client_secret
        self.redirect_uri = f"http://127.0.0.1:{redirect_port}/api/connectors/notion/callback"

    def auth_url(self, scopes: list[str], state: str, code_challenge: str | None = None) -> str:
        params = {
            "client_id": self.client_id,
            "redirect_uri": self.redirect_uri,
            "response_type": "code",
            "owner": "user",
            "state": state,
        }
        return f"{self.AUTH_URL}?{urllib.parse.urlencode(params)}"

    async def exchange_code(self, code: str, code_verifier: str | None = None) -> dict:
        basic = base64.b64encode(f"{self.client_id}:{self.client_secret}".encode()).decode()
        async with httpx.AsyncClient(timeout=30) as client:
            res = await client.post(
                self.TOKEN_URL,
                json={"grant_type": "authorization_code", "code": code, "redirect_uri": self.redirect_uri},
                headers={"Authorization": f"Basic {basic}", "Content-Type": "application/json"},
            )
        if res.status_code != 200:
            raise ConnectorError(f"Notion token exchange failed ({res.status_code}): {res.text[:200]}")
        return res.json()
