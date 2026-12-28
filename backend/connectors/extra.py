"""Additional predefined connectors: GitHub, Google Calendar, Google Sheets,
Linear, Jira and Telegram.

All of them use the shared BaseConnector/ActionSpec/ConnectorSpec from
``backend.connectors.base`` and raise ``ApprovalRequired`` before any write.
"""
from __future__ import annotations

import base64
import time
import urllib.parse
from typing import Any

import httpx

from backend.connectors.base import ActionSpec, BaseConnector, ConnectorSpec
from backend.core.errors import ApprovalRequired, ConnectorError, NotConfigured
from backend.core.logging import get_logger

log = get_logger("connectors")

GOOGLE_CALENDAR_SCOPES = [
    "https://www.googleapis.com/auth/calendar.readonly",
    "https://www.googleapis.com/auth/calendar.events",
]
GOOGLE_SHEETS_SCOPES = ["https://www.googleapis.com/auth/spreadsheets"]

CALENDAR_API = "https://www.googleapis.com/calendar/v3"
SHEETS_API = "https://sheets.googleapis.com/v4/spreadsheets"


def _google_port(account) -> int:
    from backend.connectors.manager import google_redirect_port

    return google_redirect_port(account)


def _google_tokens(connector_id: str, account, vault):
    from backend.connectors.google import GoogleOAuth, GoogleTokenManager

    cid = (account.config or {}).get("client_id", "")
    csec = vault.get(f"{connector_id}:{account.id}:secret") or ""
    if not cid or not csec:
        raise NotConfigured(f"{connector_id} client_id/client_secret not set.")
    oauth = GoogleOAuth(cid, csec, _google_port(account))
    return GoogleTokenManager(vault, f"{connector_id}:{account.id}:tokens", oauth)


# --------------------------------------------------------------------------- GitHub
class GitHubConnector(BaseConnector):
    spec = ConnectorSpec(
        id="github", name="GitHub",
        description="Read repositories and issues, and create issues on GitHub.",
        auth_type="api_key",
        scopes=["repo", "read:user"],
        setup_help="Create a Personal Access Token at https://github.com/settings/tokens (classic: repo, read:user; or fine-grained with repository read/write). Paste the token.",
        actions=[
            ActionSpec("get_user", "Get authenticated user", "Show the account the token belongs to", {"type": "object", "properties": {}}, modifies_external=False),
            ActionSpec("list_repos", "List repositories", "List repositories visible to the token", {"type": "object", "properties": {"per_page": {"type": "integer"}, "sort": {"type": "string"}}}, modifies_external=False),
            ActionSpec("list_issues", "List issues", "List issues in a repository", {"type": "object", "properties": {"owner": {"type": "string"}, "repo": {"type": "string"}, "state": {"type": "string"}, "per_page": {"type": "integer"}}}, modifies_external=False),
            ActionSpec("create_issue", "Create issue", "Create an issue in a repository", {"type": "object", "properties": {"owner": {"type": "string"}, "repo": {"type": "string"}, "title": {"type": "string"}, "body": {"type": "string"}, "labels": {"type": "array"}}}, modifies_external=True, requires_approval=True),
        ],
    )

    def _token(self) -> str:
        token = self.secret()
        if not token:
            token = str(self.tokens().get("access_token") or "")
        if not token:
            raise NotConfigured("GitHub is not connected. Use Continue with GitHub or add a personal access token.")
        return token

    async def _client(self) -> tuple[httpx.AsyncClient, dict[str, str]]:
        token = self._token()
        headers = {
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "LOOP-agent",
        }
        return httpx.AsyncClient(base_url="https://api.github.com", headers=headers, timeout=30), headers

    @staticmethod
    def _json(resp: httpx.Response) -> Any:
        if resp.status_code >= 400:
            try:
                msg = resp.json().get("message", resp.text[:200])
            except Exception:
                msg = resp.text[:200]
            raise ConnectorError(f"GitHub API error ({resp.status_code}): {msg}")
        return resp.json()

    async def test(self) -> bool:
        try:
            async with httpx.AsyncClient(
                base_url="https://api.github.com",
                headers={"Authorization": f"Bearer {self._token()}", "Accept": "application/vnd.github+json", "User-Agent": "LOOP-agent"},
                timeout=20,
            ) as client:
                resp = await client.get("/user")
            return resp.status_code == 200
        except Exception as exc:
            log.warning("github test failed: %s", exc)
            return False

    async def execute(self, action: str, params: dict, *, approved: bool = False) -> Any:
        async with await self._client() as client:
            if action == "get_user":
                user = self._json(await client.get("/user"))
                self.audit("get_user", {"login": user.get("login")})
                return {"login": user.get("login"), "name": user.get("name"), "id": user.get("id"), "html_url": user.get("html_url")}
            if action == "list_repos":
                resp = await client.get("/user/repos", params={"per_page": int(params.get("per_page", 30) or 30), "sort": params.get("sort", "updated")})
                repos = [
                    {"full_name": r.get("full_name"), "private": r.get("private"), "description": r.get("description"),
                     "html_url": r.get("html_url"), "default_branch": r.get("default_branch"), "updated_at": r.get("updated_at")}
                    for r in self._json(resp)
                ]
                self.audit("list_repos", {"count": len(repos)})
                return {"repositories": repos}
            if action == "list_issues":
                owner, repo = params.get("owner", ""), params.get("repo", "")
                if not owner or not repo:
                    raise ConnectorError("owner and repo are required")
                resp = await client.get(
                    f"/repos/{owner}/{repo}/issues",
                    params={"state": params.get("state", "open"), "per_page": int(params.get("per_page", 30) or 30)},
                )
                issues = [
                    {"number": i.get("number"), "title": i.get("title"), "state": i.get("state"),
                     "html_url": i.get("html_url"), "user": (i.get("user") or {}).get("login"),
                     "pull_request": bool(i.get("pull_request"))}
                    for i in self._json(resp) if isinstance(i, dict)
                ]
                self.audit("list_issues", {"repo": f"{owner}/{repo}", "count": len(issues)})
                return {"issues": issues}
            if action == "create_issue":
                if not approved:
                    raise ApprovalRequired("Creating a GitHub issue requires explicit approval.")
                owner, repo, title = params.get("owner", ""), params.get("repo", ""), params.get("title", "")
                if not owner or not repo or not title:
                    raise ConnectorError("owner, repo and title are required")
                payload: dict = {"title": title, "body": params.get("body", "")}
                if params.get("labels"):
                    payload["labels"] = params["labels"]
                issue = self._json(await client.post(f"/repos/{owner}/{repo}/issues", json=payload))
                self.audit("create_issue", {"repo": f"{owner}/{repo}", "number": issue.get("number")})
                return {"number": issue.get("number"), "html_url": issue.get("html_url"), "title": issue.get("title")}
        raise ConnectorError(f"Unknown action: {action}")


# --------------------------------------------------------------------------- Google Calendar
class GoogleCalendarConnector(BaseConnector):
    spec = ConnectorSpec(
        id="google-calendar", name="Google Calendar",
        description="List upcoming events and create events on Google Calendar.",
        auth_type="oauth2",
        scopes=list(GOOGLE_CALENDAR_SCOPES),
        setup_help="Create an OAuth client (Desktop app) in Google Cloud Console, enable the Google Calendar API, enter client_id and client_secret, then authorize.",
        actions=[
            ActionSpec("list_events", "List events", "List events on a calendar", {"type": "object", "properties": {"calendar_id": {"type": "string"}, "time_min": {"type": "string"}, "time_max": {"type": "string"}, "max_results": {"type": "integer"}}}, modifies_external=False),
            ActionSpec("create_event", "Create event", "Create an event on a calendar", {"type": "object", "properties": {"calendar_id": {"type": "string"}, "summary": {"type": "string"}, "start": {"type": "string"}, "end": {"type": "string"}, "description": {"type": "string"}}}, modifies_external=True, requires_approval=True),
        ],
    )

    def _tm(self):
        return _google_tokens("google-calendar", self.account, self.vault)

    async def test(self) -> bool:
        try:
            tm = self._tm()
            headers = await tm.headers()
            async with httpx.AsyncClient(timeout=30) as client:
                resp = await client.get(f"{CALENDAR_API}/calendars/primary/events", params={"maxResults": 1}, headers=headers)
            return resp.status_code == 200
        except Exception as exc:
            log.warning("google-calendar test failed: %s", exc)
            return False

    async def execute(self, action: str, params: dict, *, approved: bool = False) -> Any:
        tm = self._tm()
        headers = await tm.headers()
        calendar_id = urllib.parse.quote(params.get("calendar_id") or "primary", safe="")
        async with httpx.AsyncClient(timeout=30) as client:
            if action == "list_events":
                now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
                query = {
                    "timeMin": params.get("time_min") or now,
                    "maxResults": int(params.get("max_results", 25) or 25),
                    "singleEvents": "true",
                    "orderBy": "startTime",
                }
                if params.get("time_max"):
                    query["timeMax"] = params["time_max"]
                resp = await client.get(f"{CALENDAR_API}/calendars/{calendar_id}/events", params=query, headers=headers)
                if resp.status_code != 200:
                    raise ConnectorError(f"Calendar list failed ({resp.status_code}): {resp.text[:200]}")
                events = [
                    {"id": e.get("id"), "summary": e.get("summary"), "start": e.get("start"), "end": e.get("end"),
                     "htmlLink": e.get("htmlLink"), "status": e.get("status")}
                    for e in resp.json().get("items", [])
                ]
                self.audit("list_events", {"count": len(events)})
                return {"events": events}

            if action == "create_event":
                if not approved:
                    raise ApprovalRequired("Creating a calendar event requires explicit approval.")
                summary = params.get("summary", "")
                start, end = params.get("start", ""), params.get("end", "")
                if not summary or not start or not end:
                    raise ConnectorError("summary, start and end are required (ISO 8601 timestamps)")
                body = {
                    "summary": summary,
                    "description": params.get("description", ""),
                    "start": {"dateTime": start} if "T" in start else {"date": start},
                    "end": {"dateTime": end} if "T" in end else {"date": end},
                }
                resp = await client.post(f"{CALENDAR_API}/calendars/{calendar_id}/events", json=body, headers=headers)
                if resp.status_code not in (200, 201):
                    raise ConnectorError(f"Calendar create failed ({resp.status_code}): {resp.text[:200]}")
                data = resp.json()
                self.audit("create_event", {"id": data.get("id"), "summary": summary})
                return {"id": data.get("id"), "htmlLink": data.get("htmlLink"), "summary": data.get("summary")}
        raise ConnectorError(f"Unknown action: {action}")


# --------------------------------------------------------------------------- Google Sheets
class GoogleSheetsConnector(BaseConnector):
    spec = ConnectorSpec(
        id="google-sheets", name="Google Sheets",
        description="Read cell ranges and append rows to Google Sheets.",
        auth_type="oauth2",
        scopes=list(GOOGLE_SHEETS_SCOPES),
        setup_help="Create an OAuth client (Desktop app) in Google Cloud Console, enable the Google Sheets API, enter client_id and client_secret, then authorize.",
        actions=[
            ActionSpec("get_values", "Get values", "Read values from a range (A1 notation)", {"type": "object", "properties": {"spreadsheet_id": {"type": "string"}, "range": {"type": "string"}}}, modifies_external=False),
            ActionSpec("append_row", "Append row", "Append one or more rows to a range", {"type": "object", "properties": {"spreadsheet_id": {"type": "string"}, "range": {"type": "string"}, "values": {"type": "array"}}}, modifies_external=True, requires_approval=True),
        ],
    )

    def _tm(self):
        return _google_tokens("google-sheets", self.account, self.vault)

    async def test(self) -> bool:
        try:
            tm = self._tm()
            await tm.access_token()  # refreshes if needed; proves the credentials work
            return True
        except Exception as exc:
            log.warning("google-sheets test failed: %s", exc)
            return False

    async def execute(self, action: str, params: dict, *, approved: bool = False) -> Any:
        tm = self._tm()
        headers = await tm.headers()
        sheet_id = params.get("spreadsheet_id", "")
        cell_range = params.get("range", "")
        if not sheet_id or not cell_range:
            raise ConnectorError("spreadsheet_id and range are required")
        async with httpx.AsyncClient(timeout=30) as client:
            if action == "get_values":
                url = f"{SHEETS_API}/{sheet_id}/values/{urllib.parse.quote(cell_range, safe='')}"
                resp = await client.get(url, headers=headers)
                if resp.status_code != 200:
                    raise ConnectorError(f"Sheets read failed ({resp.status_code}): {resp.text[:200]}")
                data = resp.json()
                self.audit("get_values", {"spreadsheet_id": sheet_id, "range": data.get("range")})
                return {"range": data.get("range"), "values": data.get("values", [])}

            if action == "append_row":
                if not approved:
                    raise ApprovalRequired("Appending rows to Google Sheets requires explicit approval.")
                rows = params.get("values") or []
                if rows and not isinstance(rows[0], list):
                    rows = [rows]
                if not rows:
                    raise ConnectorError("values is required (a row as an array of cells)")
                url = f"{SHEETS_API}/{sheet_id}/values/{urllib.parse.quote(cell_range, safe='')}:append"
                resp = await client.post(
                    url,
                    params={"valueInputOption": "USER_ENTERED", "insertDataOption": "INSERT_ROWS"},
                    json={"values": rows},
                    headers=headers,
                )
                if resp.status_code != 200:
                    raise ConnectorError(f"Sheets append failed ({resp.status_code}): {resp.text[:200]}")
                data = resp.json()
                self.audit("append_row", {"spreadsheet_id": sheet_id, "range": cell_range, "rows": len(rows)})
                return {"updatedRange": (data.get("updates") or {}).get("updatedRange"), "updatedRows": (data.get("updates") or {}).get("updatedRows")}
        raise ConnectorError(f"Unknown action: {action}")


# --------------------------------------------------------------------------- Linear
class LinearConnector(BaseConnector):
    spec = ConnectorSpec(
        id="linear", name="Linear",
        description="List and create issues in Linear workspaces.",
        auth_type="api_key",
        setup_help="Create a Linear personal API key at https://linear.app/settings/api and paste it.",
        actions=[
            ActionSpec("list_issues", "List issues", "List recent issues", {"type": "object", "properties": {"first": {"type": "integer"}, "team_id": {"type": "string"}}}, modifies_external=False),
            ActionSpec("create_issue", "Create issue", "Create an issue in a team", {"type": "object", "properties": {"team_id": {"type": "string"}, "title": {"type": "string"}, "description": {"type": "string"}}}, modifies_external=True, requires_approval=True),
        ],
    )

    async def _graphql(self, query: str, variables: dict | None = None) -> dict:
        token = self.secret()
        if not token:
            raise NotConfigured("Linear API key not configured.")
        async with httpx.AsyncClient(timeout=30) as client:
            resp = await client.post(
                "https://api.linear.app/graphql",
                json={"query": query, "variables": variables or {}},
                headers={"Authorization": token, "Content-Type": "application/json"},
            )
        if resp.status_code != 200:
            raise ConnectorError(f"Linear API error ({resp.status_code}): {resp.text[:200]}")
        data = resp.json()
        if data.get("errors"):
            raise ConnectorError(f"Linear API error: {data['errors'][0].get('message', data['errors'])}")
        return data.get("data") or {}

    async def test(self) -> bool:
        try:
            data = await self._graphql("{ viewer { id name } }")
            return bool((data.get("viewer") or {}).get("id"))
        except Exception as exc:
            log.warning("linear test failed: %s", exc)
            return False

    async def execute(self, action: str, params: dict, *, approved: bool = False) -> Any:
        if action == "list_issues":
            query = """
            query($first: Int, $teamId: String) {
              issues(first: $first, filter: { team: { id: { eq: $teamId } } }) {
                nodes { id identifier title state { name } url team { id name } }
              }
            }"""
            variables = {"first": int(params.get("first", 25) or 25), "teamId": params.get("team_id") or None}
            data = await self._graphql(query, variables)
            issues = [n for n in (data.get("issues") or {}).get("nodes", []) if n]
            self.audit("list_issues", {"count": len(issues)})
            return {"issues": issues}

        if action == "create_issue":
            if not approved:
                raise ApprovalRequired("Creating a Linear issue requires explicit approval.")
            team_id, title = params.get("team_id", ""), params.get("title", "")
            if not team_id or not title:
                raise ConnectorError("team_id and title are required")
            query = """
            mutation($teamId: String!, $title: String!, $description: String) {
              issueCreate(input: { teamId: $teamId, title: $title, description: $description }) {
                success
                issue { id identifier title url }
              }
            }"""
            data = await self._graphql(query, {"teamId": team_id, "title": title, "description": params.get("description", "")})
            payload = data.get("issueCreate") or {}
            if not payload.get("success"):
                raise ConnectorError("Linear did not create the issue")
            self.audit("create_issue", {"identifier": (payload.get("issue") or {}).get("identifier")})
            return payload.get("issue") or {}

        raise ConnectorError(f"Unknown action: {action}")


# --------------------------------------------------------------------------- Jira
class JiraConnector(BaseConnector):
    spec = ConnectorSpec(
        id="jira", name="Jira",
        description="Search, read and create Jira issues.",
        auth_type="api_key",
        setup_help="Use your Atlassian account email + an API token (https://id.atlassian.com/manage-profile/security/api-tokens) and set the site base URL (e.g. https://your-domain.atlassian.net).",
        actions=[
            ActionSpec("search_issues", "Search issues", "Search issues with JQL", {"type": "object", "properties": {"jql": {"type": "string"}, "max_results": {"type": "integer"}}}, modifies_external=False),
            ActionSpec("get_issue", "Get issue", "Fetch a single issue by key", {"type": "object", "properties": {"issue_key": {"type": "string"}}}, modifies_external=False),
            ActionSpec("create_issue", "Create issue", "Create an issue in a project", {"type": "object", "properties": {"project_key": {"type": "string"}, "summary": {"type": "string"}, "description": {"type": "string"}, "issue_type": {"type": "string"}}}, modifies_external=True, requires_approval=True),
        ],
    )

    def _cfg(self) -> tuple[str, str, str]:
        cfg = self.account.config or {}
        base = (cfg.get("base_url") or "").rstrip("/")
        email = cfg.get("email") or ""
        token = self.secret()
        if not base:
            raise NotConfigured("Jira base_url is not configured (e.g. https://your-domain.atlassian.net).")
        if not email or not token:
            raise NotConfigured("Jira email and API token are required.")
        return base, email, token

    def _headers(self, email: str, token: str) -> dict[str, str]:
        raw = base64.b64encode(f"{email}:{token}".encode()).decode()
        return {"Authorization": f"Basic {raw}", "Accept": "application/json", "Content-Type": "application/json"}

    async def test(self) -> bool:
        try:
            base, email, token = self._cfg()
            async with httpx.AsyncClient(timeout=20) as client:
                resp = await client.get(f"{base}/rest/api/3/myself", headers=self._headers(email, token))
            return resp.status_code == 200
        except Exception as exc:
            log.warning("jira test failed: %s", exc)
            return False

    async def execute(self, action: str, params: dict, *, approved: bool = False) -> Any:
        base, email, token = self._cfg()
        headers = self._headers(email, token)
        async with httpx.AsyncClient(timeout=30) as client:
            if action == "search_issues":
                jql = params.get("jql") or "order by updated DESC"
                resp = await client.get(
                    f"{base}/rest/api/3/search",
                    params={"jql": jql, "maxResults": int(params.get("max_results", 25) or 25), "fields": "summary,status,assignee,priority,updated"},
                    headers=headers,
                )
                if resp.status_code != 200:
                    raise ConnectorError(f"Jira search failed ({resp.status_code}): {resp.text[:200]}")
                data = resp.json()
                issues = [
                    {"key": i.get("key"), "summary": ((i.get("fields") or {}).get("summary")),
                     "status": (((i.get("fields") or {}).get("status") or {}).get("name")),
                     "priority": (((i.get("fields") or {}).get("priority") or {}).get("name")),
                     "updated": (i.get("fields") or {}).get("updated")}
                    for i in data.get("issues", [])
                ]
                self.audit("search_issues", {"count": len(issues), "jql": jql})
                return {"total": data.get("total", len(issues)), "issues": issues}

            if action == "get_issue":
                key = params.get("issue_key", "")
                if not key:
                    raise ConnectorError("issue_key is required")
                resp = await client.get(f"{base}/rest/api/3/issue/{urllib.parse.quote(key, safe='')}", headers=headers)
                if resp.status_code != 200:
                    raise ConnectorError(f"Jira get issue failed ({resp.status_code}): {resp.text[:200]}")
                data = resp.json()
                fields = data.get("fields") or {}
                self.audit("get_issue", {"issue_key": key})
                return {
                    "key": data.get("key"),
                    "summary": fields.get("summary"),
                    "description": fields.get("description"),
                    "status": (fields.get("status") or {}).get("name"),
                    "issuetype": (fields.get("issuetype") or {}).get("name"),
                    "assignee": (fields.get("assignee") or {}).get("displayName"),
                    "created": fields.get("created"),
                    "updated": fields.get("updated"),
                }

            if action == "create_issue":
                if not approved:
                    raise ApprovalRequired("Creating a Jira issue requires explicit approval.")
                project_key, summary = params.get("project_key", ""), params.get("summary", "")
                if not project_key or not summary:
                    raise ConnectorError("project_key and summary are required")
                description = params.get("description", "")
                payload = {
                    "fields": {
                        "project": {"key": project_key},
                        "summary": summary,
                        "issuetype": {"name": params.get("issue_type") or "Task"},
                        "description": {
                            "type": "doc", "version": 1,
                            "content": [{"type": "paragraph", "content": ([{"type": "text", "text": description}] if description else [])}],
                        },
                    }
                }
                resp = await client.post(f"{base}/rest/api/3/issue", json=payload, headers=headers)
                if resp.status_code not in (200, 201):
                    raise ConnectorError(f"Jira create failed ({resp.status_code}): {resp.text[:300]}")
                data = resp.json()
                self.audit("create_issue", {"key": data.get("key"), "project": project_key})
                return {"id": data.get("id"), "key": data.get("key"), "self": data.get("self")}
        raise ConnectorError(f"Unknown action: {action}")


# --------------------------------------------------------------------------- Telegram
class TelegramConnector(BaseConnector):
    spec = ConnectorSpec(
        id="telegram", name="Telegram",
        description="Send messages with a Telegram bot and read recent updates.",
        auth_type="api_key",
        setup_help="Create a bot with @BotFather on Telegram, copy the bot token and paste it. Send the bot a message (or add it to a group) so it can reply.",
        actions=[
            ActionSpec("get_me", "Get bot info", "Show the bot account", {"type": "object", "properties": {}}, modifies_external=False),
            ActionSpec("get_updates", "Get updates", "Read recent incoming updates", {"type": "object", "properties": {"limit": {"type": "integer"}, "timeout": {"type": "integer"}}}, modifies_external=False),
            ActionSpec("send_message", "Send message", "Send a message to a chat", {"type": "object", "properties": {"chat_id": {"type": "string"}, "text": {"type": "string"}}}, modifies_external=True, requires_approval=True),
        ],
    )

    def _base(self) -> str:
        token = self.secret()
        if not token:
            raise NotConfigured("Telegram bot token not configured.")
        return f"https://api.telegram.org/bot{token}"

    @staticmethod
    def _unwrap(resp: httpx.Response) -> Any:
        try:
            data = resp.json()
        except Exception:
            raise ConnectorError(f"Telegram API error ({resp.status_code}): {resp.text[:200]}")
        if resp.status_code != 200 or not data.get("ok"):
            raise ConnectorError(f"Telegram API error: {data.get('description') or data}")
        return data.get("result")

    async def test(self) -> bool:
        try:
            async with httpx.AsyncClient(timeout=20) as client:
                resp = await client.get(f"{self._base()}/getMe")
            return resp.status_code == 200 and bool(resp.json().get("ok"))
        except Exception as exc:
            log.warning("telegram test failed: %s", exc)
            return False

    async def execute(self, action: str, params: dict, *, approved: bool = False) -> Any:
        base = self._base()
        async with httpx.AsyncClient(timeout=40) as client:
            if action == "get_me":
                result = self._unwrap(await client.get(f"{base}/getMe"))
                self.audit("get_me", {"username": (result or {}).get("username")})
                return result
            if action == "get_updates":
                result = self._unwrap(await client.get(
                    f"{base}/getUpdates",
                    params={"limit": int(params.get("limit", 20) or 20), "timeout": int(params.get("timeout", 0) or 0)},
                ))
                updates = result or []
                self.audit("get_updates", {"count": len(updates)})
                return {"updates": updates}
            if action == "send_message":
                if not approved:
                    raise ApprovalRequired("Sending a Telegram message requires explicit approval.")
                chat_id, text = params.get("chat_id", ""), params.get("text", "")
                if not chat_id or not text:
                    raise ConnectorError("chat_id and text are required")
                result = self._unwrap(await client.post(f"{base}/sendMessage", json={"chat_id": chat_id, "text": text}))
                self.audit("send_message", {"chat_id": chat_id, "message_id": (result or {}).get("message_id")})
                return {"message_id": (result or {}).get("message_id"), "chat": (result or {}).get("chat")}
        raise ConnectorError(f"Unknown action: {action}")
