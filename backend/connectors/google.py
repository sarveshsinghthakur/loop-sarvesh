"""Google OAuth 2.0 (installed-app loopback flow) + Drive/Gmail REST clients.

Uses httpx directly against the official Google APIs — no heavyweight client
library. The user supplies their own OAuth client (client_id/client_secret)
created in Google Cloud Console; LOOP never ships embedded credentials.

Least-privilege scopes:
- Drive: drive.readonly (browse/scan) + drive.file (upload app-created copies)
- Gmail: gmail.readonly + gmail.compose + gmail.send
"""
from __future__ import annotations

import base64
import json
import secrets as _secrets
import time
import urllib.parse
from email.mime.text import MIMEText

import httpx

from backend.core.errors import ConnectorError, NotConfigured
from backend.core.logging import get_logger

log = get_logger("google")

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
DRIVE_API = "https://www.googleapis.com/drive/v3"
UPLOAD_API = "https://www.googleapis.com/upload/drive/v3"
GMAIL_API = "https://gmail.googleapis.com/gmail/v1"

DRIVE_SCOPES = [
    "https://www.googleapis.com/auth/drive.readonly",
    "https://www.googleapis.com/auth/drive.file",
]
GMAIL_SCOPES = [
    "https://www.googleapis.com/auth/gmail.readonly",
    "https://www.googleapis.com/auth/gmail.compose",
    "https://www.googleapis.com/auth/gmail.send",
]


class GoogleOAuth:
    """Handles the authorization-code loopback flow and token refresh."""

    def __init__(self, client_id: str, client_secret: str, redirect_port: int = 8765):
        self.client_id = client_id
        self.client_secret = client_secret
        self.redirect_uri = f"http://127.0.0.1:{redirect_port}/api/connectors/google/callback"

    def auth_url(self, scopes: list[str], state: str, code_challenge: str | None = None) -> str:
        params = {
            "client_id": self.client_id,
            "redirect_uri": self.redirect_uri,
            "response_type": "code",
            "scope": " ".join(scopes),
            "access_type": "offline",
            "prompt": "consent",
            "include_granted_scopes": "true",
            "state": state,
        }
        if code_challenge:
            params["code_challenge"] = code_challenge
            params["code_challenge_method"] = "S256"
        return f"{AUTH_URL}?{urllib.parse.urlencode(params)}"

    async def exchange_code(self, code: str, code_verifier: str | None = None) -> dict:
        data = {
            "code": code,
            "client_id": self.client_id,
            "client_secret": self.client_secret,
            "redirect_uri": self.redirect_uri,
            "grant_type": "authorization_code",
        }
        if code_verifier:
            data["code_verifier"] = code_verifier
        async with httpx.AsyncClient(timeout=30) as client:
            resp = await client.post(TOKEN_URL, data=data)
        if resp.status_code != 200:
            raise ConnectorError(f"Google token exchange failed ({resp.status_code}): {resp.text[:200]}")
        return resp.json()

    async def refresh(self, refresh_token: str) -> dict:
        async with httpx.AsyncClient(timeout=30) as client:
            resp = await client.post(TOKEN_URL, data={
                "refresh_token": refresh_token,
                "client_id": self.client_id,
                "client_secret": self.client_secret,
                "grant_type": "refresh_token",
            })
        if resp.status_code != 200:
            raise ConnectorError(f"Google token refresh failed ({resp.status_code}): {resp.text[:200]}")
        return resp.json()


class GoogleTokenManager:
    """Keeps a valid access token, refreshing when expired. Tokens live in vault."""

    def __init__(self, vault, secret_ref: str, oauth: GoogleOAuth):
        self.vault = vault
        self.secret_ref = secret_ref
        self.oauth = oauth

    def _tokens(self) -> dict:
        raw = self.vault.get(self.secret_ref)
        if not raw:
            raise NotConfigured("Google account not connected.")
        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            raise NotConfigured("Stored Google tokens are corrupt; reconnect the account.")

    def save_tokens(self, tokens: dict) -> None:
        tokens = dict(tokens)
        tokens["expires_at"] = time.time() + int(tokens.get("expires_in", 3600)) - 60
        self.vault.set(self.secret_ref, json.dumps(tokens))

    async def access_token(self) -> str:
        tokens = self._tokens()
        if time.time() >= tokens.get("expires_at", 0):
            rt = tokens.get("refresh_token")
            if not rt:
                raise NotConfigured("Google session expired and no refresh token; reconnect.")
            fresh = await self.oauth.refresh(rt)
            fresh.setdefault("refresh_token", rt)
            self.save_tokens(fresh)
            tokens = fresh
        return tokens["access_token"]

    async def headers(self) -> dict:
        return {"Authorization": f"Bearer {await self.access_token()}"}


class DriveClient:
    """Minimal Google Drive v3 REST client."""

    def __init__(self, tokens: GoogleTokenManager):
        self.tokens = tokens

    async def list_files(self, folder_id: str | None = None, page_size: int = 100, query: str | None = None) -> list[dict]:
        q_parts = ["trashed = false"]
        if folder_id:
            q_parts.append(f"'{folder_id}' in parents")
        if query:
            q_parts.append(query)
        params = {
            "q": " and ".join(q_parts),
            "pageSize": page_size,
            "fields": "files(id,name,mimeType,size,modifiedTime,parents),nextPageToken",
            "supportsAllDrives": "true",
            "includeItemsFromAllDrives": "true",
        }
        files: list[dict] = []
        page_token = None
        async with httpx.AsyncClient(timeout=60) as client:
            while True:
                if page_token:
                    params["pageToken"] = page_token
                resp = await client.get(f"{DRIVE_API}/files", params=params, headers=await self.tokens.headers())
                if resp.status_code != 200:
                    raise ConnectorError(f"Drive list failed ({resp.status_code}): {resp.text[:200]}")
                data = resp.json()
                files.extend(data.get("files", []))
                page_token = data.get("nextPageToken")
                if not page_token or len(files) >= 1000:
                    break
        return files

    async def get_file(self, file_id: str) -> dict:
        async with httpx.AsyncClient(timeout=30) as client:
            resp = await client.get(
                f"{DRIVE_API}/files/{file_id}",
                params={"fields": "id,name,mimeType,size,modifiedTime", "supportsAllDrives": "true"},
                headers=await self.tokens.headers(),
            )
        if resp.status_code != 200:
            raise ConnectorError(f"Drive get failed ({resp.status_code}): {resp.text[:200]}")
        return resp.json()

    async def download(self, file_id: str, dest_path, max_bytes: int) -> int:
        """Stream-download a file with a hard size cap. Returns bytes written."""
        written = 0
        async with httpx.AsyncClient(timeout=120) as client:
            async with client.stream(
                "GET", f"{DRIVE_API}/files/{file_id}",
                params={"alt": "media", "supportsAllDrives": "true"},
                headers=await self.tokens.headers(),
            ) as resp:
                if resp.status_code != 200:
                    raise ConnectorError(f"Drive download failed ({resp.status_code})")
                with open(dest_path, "wb") as f:
                    async for chunk in resp.aiter_bytes(65536):
                        written += len(chunk)
                        if written > max_bytes:
                            raise ConnectorError(f"File exceeds size limit ({max_bytes} bytes)")
                        f.write(chunk)
        return written

    async def upload(self, local_path, name: str, folder_id: str | None = None, mime: str = "application/octet-stream") -> dict:
        """Upload a NEW file (never overwrites an existing Drive file)."""
        metadata = {"name": name}
        if folder_id:
            metadata["parents"] = [folder_id]
        boundary = _secrets.token_hex(16)
        with open(local_path, "rb") as f:
            content = f.read()
        body = (
            f"--{boundary}\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n"
            f"{json.dumps(metadata)}\r\n"
            f"--{boundary}\r\nContent-Type: {mime}\r\n\r\n"
        ).encode("utf-8") + content + f"\r\n--{boundary}--".encode("utf-8")
        async with httpx.AsyncClient(timeout=180) as client:
            resp = await client.post(
                f"{UPLOAD_API}/files",
                params={"uploadType": "multipart", "fields": "id,name,mimeType,size", "supportsAllDrives": "true"},
                content=body,
                headers={**(await self.tokens.headers()), "Content-Type": f"multipart/related; boundary={boundary}"},
            )
        if resp.status_code not in (200, 201):
            raise ConnectorError(f"Drive upload failed ({resp.status_code}): {resp.text[:200]}")
        return resp.json()


class GmailClient:
    """Minimal Gmail v1 REST client."""

    def __init__(self, tokens: GoogleTokenManager):
        self.tokens = tokens

    async def list_messages(self, query: str = "", max_results: int = 25) -> list[dict]:
        params = {"maxResults": max_results}
        if query:
            params["q"] = query
        async with httpx.AsyncClient(timeout=60) as client:
            resp = await client.get(f"{GMAIL_API}/users/me/messages", params=params, headers=await self.tokens.headers())
        if resp.status_code != 200:
            raise ConnectorError(f"Gmail list failed ({resp.status_code}): {resp.text[:200]}")
        return resp.json().get("messages", [])

    async def get_message(self, message_id: str) -> dict:
        async with httpx.AsyncClient(timeout=60) as client:
            resp = await client.get(
                f"{GMAIL_API}/users/me/messages/{message_id}",
                params={"format": "full"},
                headers=await self.tokens.headers(),
            )
        if resp.status_code != 200:
            raise ConnectorError(f"Gmail get failed ({resp.status_code}): {resp.text[:200]}")
        return resp.json()

    async def send_raw(self, raw_b64: str) -> dict:
        async with httpx.AsyncClient(timeout=60) as client:
            resp = await client.post(
                f"{GMAIL_API}/users/me/messages/send",
                json={"raw": raw_b64},
                headers=await self.tokens.headers(),
            )
        if resp.status_code != 200:
            raise ConnectorError(f"Gmail send failed ({resp.status_code}): {resp.text[:200]}")
        return resp.json()

    async def create_draft(self, raw_b64: str) -> dict:
        async with httpx.AsyncClient(timeout=60) as client:
            resp = await client.post(
                f"{GMAIL_API}/users/me/drafts",
                json={"message": {"raw": raw_b64}},
                headers=await self.tokens.headers(),
            )
        if resp.status_code != 200:
            raise ConnectorError(f"Gmail draft failed ({resp.status_code}): {resp.text[:200]}")
        return resp.json()

    @staticmethod
    def build_raw(to: str, subject: str, body: str, cc: str = "") -> str:
        msg = MIMEText(body, "plain", "utf-8")
        msg["To"] = to
        msg["Subject"] = subject
        if cc:
            msg["Cc"] = cc
        return base64.urlsafe_b64encode(msg.as_bytes()).decode("ascii")

    @staticmethod
    def parse_message(data: dict) -> dict:
        """Extract headers + plain-text body from a full Gmail message."""
        payload = data.get("payload", {})
        headers = {h["name"].lower(): h["value"] for h in payload.get("headers", [])}

        def walk(part) -> str:
            if part.get("mimeType") == "text/plain" and part.get("body", {}).get("data"):
                return base64.urlsafe_b64decode(part["body"]["data"]).decode("utf-8", errors="replace")
            for sub in part.get("parts", []) or []:
                t = walk(sub)
                if t:
                    return t
            return ""

        body = walk(payload)
        attachments = []

        def collect(part):
            fn = part.get("filename")
            if fn and part.get("body", {}).get("attachmentId"):
                attachments.append({"filename": fn, "attachment_id": part["body"]["attachmentId"], "mime": part.get("mimeType"), "size": part.get("body", {}).get("size", 0)})
            for sub in part.get("parts", []) or []:
                collect(sub)

        collect(payload)
        return {
            "id": data.get("id"),
            "thread_id": data.get("threadId"),
            "from": headers.get("from", ""),
            "to": headers.get("to", ""),
            "subject": headers.get("subject", ""),
            "date": headers.get("date", ""),
            "snippet": data.get("snippet", ""),
            "body": body,
            "attachments": attachments,
            "label_ids": data.get("labelIds", []),
        }