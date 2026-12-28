"""Slack connector for LOOP.

Actions:
- list_channels: List channels the bot is in
- post_message: Post a message to a channel
- files_upload: Upload a file to a channel or DM

OAuth flow uses the desktop-app loopback on
http://127.0.0.1:8765/api/connectors/slack/callback
"""
from __future__ import annotations

import asyncio
import time
import urllib.parse

import requests

from backend.connectors.base import ActionSpec, BaseConnector, ConnectorSpec
from backend.core.errors import ApprovalRequired, ConnectorError, NotConfigured
from backend.core.logging import get_logger

log = get_logger("connectors")

SLACK_SCOPES = ["channels:read", "chat:write", "files:write"]


class SlackOAuth:
    """Minimal OAuth v2 helper for the desktop-app loopback flow."""

    def __init__(self, client_id: str, client_secret: str, port: int = 8765):
        self.client_id = client_id
        self.client_secret = client_secret
        self.port = port
        self.authorize_url = "https://slack.com/oauth/v2/authorize"
        self.token_url = "https://slack.com/api/oauth.v2.access"

    @property
    def redirect_uri(self) -> str:
        return f"http://127.0.0.1:{self.port}/api/connectors/slack/callback"

    def auth_url(self, scopes: list[str], state: str) -> str:
        params = {
            "client_id": self.client_id,
            "scope": ",".join(scopes or SLACK_SCOPES),
            "redirect_uri": self.redirect_uri,
            "state": state,
        }
        return f"{self.authorize_url}?{urllib.parse.urlencode(params)}"

    # Alias kept for older callers/tests.
    authorize_url_for = auth_url

    def authorize_url_legacy(self, state: str = "") -> str:  # pragma: no cover - compatibility
        return self.auth_url(SLACK_SCOPES, state)

    async def exchange_code(self, code: str) -> dict:
        def _exchange() -> dict:
            resp = requests.post(self.token_url, data={
                "client_id": self.client_id,
                "client_secret": self.client_secret,
                "code": code,
                "redirect_uri": self.redirect_uri,
            }, timeout=30)
            try:
                data = resp.json()
            except Exception:
                raise ConnectorError(f"Slack token exchange failed ({resp.status_code}): {resp.text[:200]}")
            if resp.status_code != 200 or not data.get("ok"):
                raise ConnectorError(f"Slack token exchange failed: {data.get('error') or data}")
            return data

        data = await asyncio.to_thread(_exchange)
        tokens = {
            "access_token": data.get("access_token") or (data.get("authed_user") or {}).get("access_token") or "",
            "token_type": data.get("token_type", "Bearer"),
            "scope": data.get("scope", ""),
            "team": (data.get("team") or {}).get("name", ""),
            "team_id": (data.get("team") or {}).get("id", ""),
            "bot_user_id": data.get("bot_user_id", ""),
        }
        if not tokens["access_token"]:
            raise ConnectorError("Slack token exchange returned no access token")
        return tokens


class SlackClient:
    """Thin wrapper around Slack Web APIs using requests (called in a thread)."""

    def __init__(self, token: str):
        self.token = token

    def _request(self, method: str, url: str, **kwargs) -> dict:
        headers = {"Authorization": f"Bearer {self.token}"}
        if kwargs.get("json") is not None:
            headers["Content-Type"] = "application/json"
        resp = requests.request(method, url, headers=headers, timeout=30, **kwargs)
        try:
            data = resp.json()
        except Exception:
            raise ConnectorError(f"Slack API error ({resp.status_code}): {resp.text[:200]}")
        if not resp.ok or data.get("ok") is False or data.get("error"):
            raise ConnectorError(f"Slack API error: {data.get('error') or data}")
        return data

    def list_channels_sync(self, limit: int = 100) -> list[dict]:
        data = self._request(
            "GET", "https://slack.com/api/conversations.list",
            params={"limit": limit, "types": "public_channel,private_channel", "exclude_archived": "true"},
        )
        return data.get("channels", [])

    def post_message_sync(self, channel: str, text: str) -> dict:
        return self._request(
            "POST", "https://slack.com/api/chat.postMessage",
            json={"channel": channel, "text": text},
        )

    def upload_file_sync(self, channel: str, file_path: str, filename: str | None = None) -> dict:
        with open(file_path, "rb") as f:
            files = {"file": (filename or "upload.txt", f)}
            data = {"channels": channel}
            resp = requests.post(
                "https://slack.com/api/files.upload",
                data=data, files=files, timeout=60,
                headers={"Authorization": f"Bearer {self.token}"},
            )
        try:
            payload = resp.json()
        except Exception:
            raise ConnectorError(f"Slack upload failed ({resp.status_code}): {resp.text[:200]}")
        if not resp.ok or payload.get("ok") is False:
            raise ConnectorError(f"Slack upload failed: {payload.get('error') or payload}")
        return payload


class SlackConnector(BaseConnector):
    spec = ConnectorSpec(
        id="slack", name="Slack",
        description="Post messages, list channels, and upload files to Slack.",
        auth_type="oauth2",
        scopes=list(SLACK_SCOPES),
        setup_help="Create a Slack app (https://api.slack.com/apps), add the redirect URI below under OAuth & Permissions and the bot scopes channels:read, chat:write, files:write. Enter client_id and client_secret, then authorize.",
        actions=[
            ActionSpec("list_channels", "List channels", "List Slack channels the bot is in", {"type": "object", "properties": {"limit": {"type": "integer"}}}, modifies_external=False),
            ActionSpec("post_message", "Post message", "Post a message to a Slack channel", {"type": "object", "properties": {"channel": {"type": "string"}, "text": {"type": "string"}}}, modifies_external=True, requires_approval=True),
            ActionSpec("files_upload", "Upload file", "Upload a file to a Slack channel or DM", {"type": "object", "properties": {"channel": {"type": "string"}, "file_path": {"type": "string"}, "filename": {"type": "string"}}}, modifies_external=True, requires_approval=True),
        ],
    )

    def _token(self) -> str:
        tokens = self.tokens()
        token = tokens.get("access_token")
        if not token:
            raise NotConfigured("Slack OAuth token not configured. Authorize the account first.")
        return token

    async def test(self) -> bool:
        try:
            client = SlackClient(self._token())
            await asyncio.to_thread(client.list_channels_sync, 1)
            return True
        except Exception as exc:
            log.warning("slack test failed: %s", exc)
            return False

    async def execute(self, action: str, params: dict, *, approved: bool = False) -> Any:
        client = SlackClient(self._token())

        if action == "list_channels":
            channels = await asyncio.to_thread(client.list_channels_sync, int(params.get("limit", 100) or 100))
            self.audit("list_channels", {"count": len(channels)})
            return {"channels": channels}

        if action == "post_message":
            if not approved:
                raise ApprovalRequired("Posting to Slack requires explicit approval.")
            channel = params.get("channel", "")
            text = params.get("text", "")
            if not channel or not text:
                raise ConnectorError("channel and text are required")
            result = await asyncio.to_thread(client.post_message_sync, channel, text)
            self.audit("post_message", {"channel": channel, "sent": bool(result.get("ok"))})
            return result

        if action == "files_upload":
            if not approved:
                raise ApprovalRequired("Uploading to Slack requires explicit approval.")
            channel = params.get("channel", "")
            file_path = params.get("file_path", "")
            filename = params.get("filename", "")
            result = await asyncio.to_thread(client.upload_file_sync, channel, file_path, filename)
            self.audit("files_upload", {"channel": channel, "file": filename, "sent": bool(result.get("ok"))})
            return result

        raise ConnectorError(f"Unknown action: {action}")
