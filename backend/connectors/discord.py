"""Discord connector for LOOP.

Actions:
- list_text_channels: List text channels visible to the token
- send_message: Send a message to a channel
- files_upload: Upload a file to a channel

OAuth flow uses the desktop-app loopback on
http://127.0.0.1:8765/api/connectors/discord/callback
"""
from __future__ import annotations

import asyncio
import urllib.parse

import requests

from backend.connectors.base import ActionSpec, BaseConnector, ConnectorSpec
from backend.core.errors import ApprovalRequired, ConnectorError, NotConfigured
from backend.core.logging import get_logger

log = get_logger("connectors")

DISCORD_API = "https://discord.com/api/v10"
DISCORD_SCOPES = ["identify", "guilds"]


class DiscordOAuth:
    def __init__(self, client_id: str, client_secret: str, port: int = 8765):
        self.client_id = client_id
        self.client_secret = client_secret
        self.port = port
        self.authorize_endpoint = "https://discord.com/api/oauth2/authorize"
        self.token_url = "https://discord.com/api/oauth2/token"

    @property
    def redirect_uri(self) -> str:
        return f"http://127.0.0.1:{self.port}/api/connectors/discord/callback"

    def auth_url(self, scopes: list[str], state: str) -> str:
        params = {
            "client_id": self.client_id,
            "scope": " ".join(scopes or DISCORD_SCOPES),
            "response_type": "code",
            "redirect_uri": self.redirect_uri,
            "state": state,
        }
        return f"{self.authorize_endpoint}?{urllib.parse.urlencode(params)}"

    async def exchange_code(self, code: str) -> dict:
        def _exchange() -> dict:
            resp = requests.post(self.token_url, data={
                "client_id": self.client_id,
                "client_secret": self.client_secret,
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": self.redirect_uri,
            }, headers={"Content-Type": "application/x-www-form-urlencoded"}, timeout=30)
            try:
                data = resp.json()
            except Exception:
                raise ConnectorError(f"Discord token exchange failed ({resp.status_code}): {resp.text[:200]}")
            if resp.status_code != 200 or data.get("error") or not data.get("access_token"):
                raise ConnectorError(f"Discord token exchange failed: {data.get('error_description') or data}")
            return data

        data = await asyncio.to_thread(_exchange)
        return {
            "access_token": data["access_token"],
            "token_type": data.get("token_type", "Bearer"),
            "expires_in": data.get("expires_in"),
            "refresh_token": data.get("refresh_token", ""),
            "scope": data.get("scope", ""),
        }


class DiscordClient:
    def __init__(self, token: str):
        # Bot tokens are prefixed explicitly; OAuth tokens use Bearer.
        if token.startswith("Bot ") or token.startswith("Bearer "):
            self.authorization = token
        else:
            self.authorization = f"Bearer {token}"

    def _request(self, method: str, url: str, **kwargs) -> dict | list:
        headers = {"Authorization": self.authorization}
        if kwargs.get("json") is not None:
            headers["Content-Type"] = "application/json"
        resp = requests.request(method, url, headers=headers, timeout=30, **kwargs)
        if resp.status_code == 204:
            return {}
        try:
            data = resp.json()
        except Exception:
            raise ConnectorError(f"Discord API error ({resp.status_code}): {resp.text[:200]}")
        if not resp.ok or (isinstance(data, dict) and data.get("error")):
            msg = data.get("message") if isinstance(data, dict) else str(data)
            raise ConnectorError(f"Discord API error: {msg}")
        return data

    def list_guilds_sync(self) -> list[dict]:
        data = self._request("GET", f"{DISCORD_API}/users/@me/guilds")
        return data if isinstance(data, list) else []

    def list_text_channels_sync(self, limit: int = 100, guild_id: str | None = None) -> list[dict]:
        channels: list[dict] = []
        guilds = [{"id": guild_id}] if guild_id else self.list_guilds_sync()
        for g in guilds:
            try:
                data = self._request("GET", f"{DISCORD_API}/guilds/{g['id']}/channels")
            except ConnectorError:
                continue  # missing access on one guild should not hide the rest
            if isinstance(data, list):
                channels.extend(c for c in data if isinstance(c, dict) and c.get("type") == 0)
            if len(channels) >= limit:
                break
        return channels[:limit]

    def send_message_sync(self, channel_id: str, content: str) -> dict:
        return self._request("POST", f"{DISCORD_API}/channels/{channel_id}/messages", json={"content": content})

    def upload_file_sync(self, channel_id: str, file_path: str, filename: str | None = None) -> dict:
        with open(file_path, "rb") as f:
            files = {"file": (filename or "upload.txt", f)}
            resp = requests.post(
                f"{DISCORD_API}/channels/{channel_id}/messages",
                files=files, timeout=60, headers={"Authorization": self.authorization},
            )
        try:
            payload = resp.json()
        except Exception:
            raise ConnectorError(f"Discord upload failed ({resp.status_code}): {resp.text[:200]}")
        if not resp.ok:
            raise ConnectorError(f"Discord upload failed: {payload.get('message') or payload}")
        return payload


class DiscordConnector(BaseConnector):
    spec = ConnectorSpec(
        id="discord", name="Discord",
        description="List Discord servers/channels, send messages and upload files.",
        auth_type="oauth2",
        scopes=list(DISCORD_SCOPES),
        setup_help="Create a Discord application (https://discord.com/developers/applications), add the redirect URI below under OAuth2, then enter client_id and client_secret and authorize. Note: sending messages/files requires a bot token, which you can paste under Credentials instead of authorizing.",
        actions=[
            ActionSpec("list_text_channels", "List text channels", "List text channels in your Discord servers", {"type": "object", "properties": {"guild_id": {"type": "string"}, "limit": {"type": "integer"}}}, modifies_external=False),
            ActionSpec("send_message", "Send message", "Send a message to a Discord channel", {"type": "object", "properties": {"channel_id": {"type": "string"}, "content": {"type": "string"}}}, modifies_external=True, requires_approval=True),
            ActionSpec("files_upload", "Upload file", "Upload a file to a Discord channel", {"type": "object", "properties": {"channel_id": {"type": "string"}, "file_path": {"type": "string"}, "filename": {"type": "string"}}}, modifies_external=True, requires_approval=True),
        ],
    )

    def _token(self) -> str:
        tokens = self.tokens()
        token = tokens.get("access_token")
        if not token:
            # Fall back to a bot token pasted under Credentials (stored as the
            # account secret, wrapped as "Bot <token>" for Discord's API).
            secret = self.secret()
            if secret:
                token = secret if secret.startswith("Bot ") else f"Bot {secret}"
        if not token:
            raise NotConfigured("Discord OAuth token not configured. Authorize the account first.")
        return token

    async def test(self) -> bool:
        try:
            client = DiscordClient(self._token())
            await asyncio.to_thread(client.list_guilds_sync)
            return True
        except Exception as exc:
            log.warning("discord test failed: %s", exc)
            return False

    async def execute(self, action: str, params: dict, *, approved: bool = False) -> Any:
        client = DiscordClient(self._token())

        if action == "list_text_channels":
            channels = await asyncio.to_thread(
                client.list_text_channels_sync,
                int(params.get("limit", 100) or 100),
                params.get("guild_id") or None,
            )
            self.audit("list_text_channels", {"count": len(channels)})
            return {"channels": channels}

        if action == "send_message":
            if not approved:
                raise ApprovalRequired("Sending to Discord requires explicit approval.")
            channel_id = params.get("channel_id", "")
            content = params.get("content", "")
            if not channel_id or not content:
                raise ConnectorError("channel_id and content are required")
            result = await asyncio.to_thread(client.send_message_sync, channel_id, content)
            self.audit("send_message", {"channel": channel_id, "sent": bool(result.get("id"))})
            return result

        if action == "files_upload":
            if not approved:
                raise ApprovalRequired("Uploading to Discord requires explicit approval.")
            channel_id = params.get("channel_id", "")
            file_path = params.get("file_path", "")
            filename = params.get("filename", "")
            result = await asyncio.to_thread(client.upload_file_sync, channel_id, file_path, filename)
            self.audit("files_upload", {"channel": channel_id, "file": filename, "sent": bool(result.get("id"))})
            return result

        raise ConnectorError(f"Unknown action: {action}")
