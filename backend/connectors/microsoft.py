"""Microsoft Graph connectors (OneDrive, Outlook, Calendar, Teams).

Tokens are obtained with the Microsoft identity platform OAuth flow and are
kept in the encrypted vault. Every modifying action requires approval.
"""
from __future__ import annotations

import time
from typing import Any

import httpx

from backend.connectors.base import ActionSpec, BaseConnector, ConnectorSpec
from backend.core.errors import ApprovalRequired, ConnectorError, NotConfigured
from backend.core.logging import get_logger

log = get_logger("connectors.microsoft")
GRAPH = "https://graph.microsoft.com/v1.0"

TOKEN_SCOPE_FILES = ["offline_access", "User.Read", "Files.ReadWrite.All"]
TOKEN_SCOPE_MAIL = ["offline_access", "User.Read", "Mail.ReadWrite", "Mail.Send"]
TOKEN_SCOPE_CALENDAR = ["offline_access", "User.Read", "Calendars.ReadWrite"]
TOKEN_SCOPE_TEAMS = ["offline_access", "User.Read", "Chat.ReadWrite", "Team.ReadBasic.All"]


class MicrosoftBase(BaseConnector):
    scopes: list[str] = ["offline_access", "User.Read"]

    def _tokens(self) -> dict:
        raw = self.vault.get(f"{self.spec.id}:{self.account.id}:tokens")
        if not raw:
            raise NotConfigured("Microsoft account not connected. Use Continue with Microsoft.")
        import json

        try:
            return json.loads(raw)
        except Exception:
            raise NotConfigured("Stored Microsoft tokens are corrupt; reconnect the account.")

    async def _access_token(self) -> str:
        tokens = self._tokens()
        if time.time() < float(tokens.get("expires_at", 0)):
            return tokens["access_token"]
        refresh_token = tokens.get("refresh_token")
        if not refresh_token:
            raise NotConfigured("Microsoft session expired; reconnect the account.")
        from backend.core.config import get_settings
        from backend.connectors.oauth import MicrosoftOAuth
        from backend.connectors.manager import google_redirect_port

        cfg = self.account.config or {}
        client_id = cfg.get("client_id") or get_settings().microsoft_client_id
        client_secret = self.vault.get(f"{self.spec.id}:{self.account.id}:secret") or get_settings().microsoft_client_secret
        oauth = MicrosoftOAuth(client_id, client_secret, google_redirect_port(self.account))
        fresh = await oauth.refresh(refresh_token)
        fresh.setdefault("refresh_token", refresh_token)
        fresh["expires_at"] = time.time() + int(fresh.get("expires_in", 3600)) - 60
        import json

        self.vault.set(f"{self.spec.id}:{self.account.id}:tokens", json.dumps(fresh))
        return fresh["access_token"]

    async def _headers(self) -> dict:
        return {"Authorization": f"Bearer {await self._access_token()}", "Accept": "application/json"}

    async def _get(self, path: str, params: dict | None = None) -> dict:
        async with httpx.AsyncClient(timeout=40) as client:
            res = await client.get(f"{GRAPH}{path}", params=params or {}, headers=await self._headers())
        return self._json(res)

    async def _send(self, method: str, path: str, *, json: dict | None = None) -> dict:
        async with httpx.AsyncClient(timeout=40) as client:
            res = await client.request(method, f"{GRAPH}{path}", json=json, headers=await self._headers())
        return self._json(res)

    @staticmethod
    def _json(res: httpx.Response) -> dict:
        if res.status_code == 204:
            return {}
        if res.status_code >= 400:
            try:
                err = res.json().get("error", {})
                msg = err.get("message") if isinstance(err, dict) else str(err)
            except Exception:
                msg = res.text[:200]
            raise ConnectorError(f"Microsoft Graph error ({res.status_code}): {msg}")
        try:
            return res.json()
        except Exception:
            return {}


class OneDriveConnector(MicrosoftBase):
    scopes = TOKEN_SCOPE_FILES
    spec = ConnectorSpec(
        id="onedrive", name="OneDrive",
        description="Browse and manage files in Microsoft OneDrive.",
        auth_type="oauth2", scopes=TOKEN_SCOPE_FILES,
        setup_help="Sign in with Microsoft. The app needs Files.ReadWrite.All delegated permission.",
        actions=[
            ActionSpec("list_files", "List files", "List files in a OneDrive folder", {"type": "object", "properties": {"folder_id": {"type": "string"}}}, modifies_external=False),
            ActionSpec("get_file", "Get file", "Get metadata for one file", {"type": "object", "properties": {"item_id": {"type": "string"}}}, modifies_external=False),
            ActionSpec("upload_file", "Upload file", "Upload a new file", {"type": "object", "properties": {"local_path": {"type": "string"}, "name": {"type": "string"}}}, modifies_external=True, requires_approval=True),
        ],
    )

    async def test(self) -> bool:
        try:
            data = await self._get("/me/drive/root")
            return bool(data.get("id") or data.get("name"))
        except Exception as exc:  # noqa: BLE001
            log.warning("onedrive test failed: %s", exc)
            return False

    async def execute(self, action: str, params: dict, *, approved: bool = False) -> Any:
        if action == "list_files":
            folder = params.get("folder_id") or "root"
            data = await self._get(f"/me/drive/items/{folder}/children", {"$top": 100})
            files = [{"id": f.get("id"), "name": f.get("name"), "size": f.get("size"), "type": "folder" if f.get("folder") else "file", "modified": f.get("lastModifiedDateTime")} for f in data.get("value", [])]
            self.audit("list_files", {"count": len(files)})
            return {"files": files}
        if action == "get_file":
            item = await self._get(f"/me/drive/items/{params.get('item_id', '')}")
            self.audit("get_file", {"id": item.get("id")})
            return item
        if action == "upload_file":
            if not approved:
                raise ApprovalRequired("Uploading a file to OneDrive requires approval.")
            path = params.get("local_path", "")
            name = params.get("name", "")
            if not path or not name:
                raise ConnectorError("local_path and name are required")
            with open(path, "rb") as fh:
                content = fh.read()
            async with httpx.AsyncClient(timeout=120) as client:
                res = await client.put(
                    f"{GRAPH}/me/drive/root:/{name}:/content",
                    content=content,
                    headers={"Authorization": f"Bearer {await self._access_token()}", "Content-Type": "application/octet-stream"},
                )
            data = self._json(res)
            self.audit("upload_file", {"id": data.get("id"), "name": name})
            return {"id": data.get("id"), "name": data.get("name"), "webUrl": data.get("webUrl")}
        raise ConnectorError(f"Unknown action: {action}")


class OutlookConnector(MicrosoftBase):
    scopes = TOKEN_SCOPE_MAIL
    spec = ConnectorSpec(
        id="outlook", name="Outlook",
        description="Read mail and send approved messages with Microsoft Graph.",
        auth_type="oauth2", scopes=TOKEN_SCOPE_MAIL,
        setup_help="Sign in with Microsoft. The app needs Mail.ReadWrite and Mail.Send delegated permissions.",
        actions=[
            ActionSpec("list_messages", "List messages", "List recent messages", {"type": "object", "properties": {"max_results": {"type": "integer"}}}, modifies_external=False),
            ActionSpec("get_message", "Get message", "Fetch one message", {"type": "object", "properties": {"message_id": {"type": "string"}}}, modifies_external=False),
            ActionSpec("send_message", "Send message", "Send an approved email", {"type": "object", "properties": {"to": {"type": "string"}, "subject": {"type": "string"}, "body": {"type": "string"}}}, modifies_external=True, requires_approval=True),
        ],
    )

    async def test(self) -> bool:
        try:
            data = await self._get("/me/messages", {"$top": 1})
            return "value" in data
        except Exception as exc:  # noqa: BLE001
            log.warning("outlook test failed: %s", exc)
            return False

    async def execute(self, action: str, params: dict, *, approved: bool = False) -> Any:
        if action == "list_messages":
            data = await self._get("/me/messages", {"$top": int(params.get("max_results", 25) or 25),
                                                    "$select": "id,subject,from,receivedDateTime,isRead,bodyPreview"})
            msgs = [{"id": m.get("id"), "subject": m.get("subject"), "from": ((m.get("from") or {}).get("emailAddress") or {}).get("address"),
                     "received": m.get("receivedDateTime"), "is_read": m.get("isRead"), "preview": m.get("bodyPreview")} for m in data.get("value", [])]
            self.audit("list_messages", {"count": len(msgs)})
            return {"messages": msgs}
        if action == "get_message":
            msg = await self._get(f"/me/messages/{params.get('message_id', '')}")
            self.audit("get_message", {"id": msg.get("id")})
            return msg
        if action == "send_message":
            if not approved:
                raise ApprovalRequired("Sending email requires explicit approval.")
            to, subject, body = params.get("to", ""), params.get("subject", ""), params.get("body", "")
            if not to or not subject:
                raise ConnectorError("to and subject are required")
            payload = {"message": {"subject": subject, "body": {"contentType": "Text", "content": body},
                                   "toRecipients": [{"emailAddress": {"address": to}}]}}
            await self._send("POST", "/me/sendMail", json=payload)
            self.audit("send_message", {"to": to, "subject": subject})
            return {"ok": True, "to": to, "subject": subject}
        raise ConnectorError(f"Unknown action: {action}")


class MicrosoftCalendarConnector(MicrosoftBase):
    scopes = TOKEN_SCOPE_CALENDAR
    spec = ConnectorSpec(
        id="microsoft-calendar", name="Microsoft Calendar",
        description="List and create Outlook calendar events.",
        auth_type="oauth2", scopes=TOKEN_SCOPE_CALENDAR,
        setup_help="Sign in with Microsoft. The app needs Calendars.ReadWrite delegated permission.",
        actions=[
            ActionSpec("list_events", "List events", "List upcoming events", {"type": "object", "properties": {"max_results": {"type": "integer"}}}, modifies_external=False),
            ActionSpec("create_event", "Create event", "Create an event", {"type": "object", "properties": {"subject": {"type": "string"}, "start": {"type": "string"}, "end": {"type": "string"}}}, modifies_external=True, requires_approval=True),
        ],
    )

    async def test(self) -> bool:
        try:
            data = await self._get("/me/events", {"$top": 1})
            return "value" in data
        except Exception as exc:  # noqa: BLE001
            log.warning("microsoft-calendar test failed: %s", exc)
            return False

    async def execute(self, action: str, params: dict, *, approved: bool = False) -> Any:
        if action == "list_events":
            data = await self._get("/me/events", {"$top": int(params.get("max_results", 25) or 25),
                                                  "$orderby": "start/dateTime"})
            events = [{"id": e.get("id"), "subject": e.get("subject"), "start": e.get("start"), "end": e.get("end"),
                       "location": ((e.get("location") or {}).get("displayName")), "webLink": e.get("webLink")} for e in data.get("value", [])]
            self.audit("list_events", {"count": len(events)})
            return {"events": events}
        if action == "create_event":
            if not approved:
                raise ApprovalRequired("Creating a calendar event requires approval.")
            subject, start, end = params.get("subject", ""), params.get("start", ""), params.get("end", "")
            if not subject or not start or not end:
                raise ConnectorError("subject, start and end are required (ISO 8601)")
            payload = {"subject": subject, "start": {"dateTime": start, "timeZone": "UTC"},
                       "end": {"dateTime": end, "timeZone": "UTC"}}
            data = await self._send("POST", "/me/events", json=payload)
            self.audit("create_event", {"id": data.get("id"), "subject": subject})
            return {"id": data.get("id"), "webLink": data.get("webLink")}
        raise ConnectorError(f"Unknown action: {action}")


class TeamsConnector(MicrosoftBase):
    scopes = TOKEN_SCOPE_TEAMS
    spec = ConnectorSpec(
        id="teams", name="Microsoft Teams",
        description="Read teams and chats, and send approved messages.",
        auth_type="oauth2", scopes=TOKEN_SCOPE_TEAMS,
        setup_help="Sign in with Microsoft. The app needs Chat.ReadWrite and Team.ReadBasic.All delegated permissions.",
        actions=[
            ActionSpec("list_chats", "List chats", "List recent chats", {"type": "object", "properties": {"max_results": {"type": "integer"}}}, modifies_external=False),
            ActionSpec("send_chat_message", "Send chat message", "Send an approved message to a chat", {"type": "object", "properties": {"chat_id": {"type": "string"}, "text": {"type": "string"}}}, modifies_external=True, requires_approval=True),
        ],
    )

    async def test(self) -> bool:
        try:
            data = await self._get("/me/chats", {"$top": 1})
            return "value" in data
        except Exception as exc:  # noqa: BLE001
            log.warning("teams test failed: %s", exc)
            return False

    async def execute(self, action: str, params: dict, *, approved: bool = False) -> Any:
        if action == "list_chats":
            data = await self._get("/me/chats", {"$top": int(params.get("max_results", 20) or 20)})
            chats = [{"id": c.get("id"), "topic": c.get("topic"), "type": c.get("chatType"), "updated": c.get("lastUpdatedDateTime")} for c in data.get("value", [])]
            self.audit("list_chats", {"count": len(chats)})
            return {"chats": chats}
        if action == "send_chat_message":
            if not approved:
                raise ApprovalRequired("Sending a Teams message requires explicit approval.")
            chat_id, text = params.get("chat_id", ""), params.get("text", "")
            if not chat_id or not text:
                raise ConnectorError("chat_id and text are required")
            data = await self._send("POST", f"/me/chats/{chat_id}/messages", json={"body": {"content": text}})
            self.audit("send_chat_message", {"chat_id": chat_id, "id": data.get("id")})
            return {"id": data.get("id"), "ok": True}
        raise ConnectorError(f"Unknown action: {action}")
