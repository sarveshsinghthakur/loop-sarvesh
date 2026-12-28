"""Connector metadata registry.

Each connector declares what LOOP needs to show and how it authenticates, so
the GUI can generate the correct setup screen instead of one generic form.
"""
from __future__ import annotations

from backend.connectors.manager import ConnectorManager

OAUTH = "oauth2"
API_KEY = "api_key"
NONE = "none"


def _field(name: str, label: str, *, type: str = "text", required: bool = False, secret: bool = False,
           placeholder: str = "", advanced: bool = False, help: str = "", default: str = "", options: list | None = None) -> dict:
    return {"name": name, "label": label, "type": type, "required": required, "secret": secret,
            "placeholder": placeholder, "advanced": advanced, "help": help, "default": default, "options": options or []}


CATALOG: list[dict] = [
    {
        "id": "google-drive", "name": "Google Drive", "category": "Storage",
        "description": "Browse, scan and upload files in Google Drive.",
        "icon": "logos:google-drive", "auth_type": OAUTH, "oauth_provider": "google",
        "scopes": ["https://www.googleapis.com/auth/drive.readonly", "https://www.googleapis.com/auth/drive.file"],
        "fields": [], "base_url": "", "docs": "https://console.cloud.google.com/apis/credentials",
    },
    {
        "id": "gmail", "name": "Gmail", "category": "Email",
        "description": "Read, search, draft and send approved emails.",
        "icon": "logos:google-gmail", "auth_type": OAUTH, "oauth_provider": "google",
        "scopes": ["https://www.googleapis.com/auth/gmail.readonly", "https://www.googleapis.com/auth/gmail.compose", "https://www.googleapis.com/auth/gmail.send"],
        "fields": [], "docs": "https://console.cloud.google.com/apis/credentials",
    },
    {
        "id": "google-calendar", "name": "Google Calendar", "category": "Productivity",
        "description": "List upcoming events and create approved events.",
        "icon": "logos:google-calendar", "auth_type": OAUTH, "oauth_provider": "google",
        "scopes": ["https://www.googleapis.com/auth/calendar.readonly", "https://www.googleapis.com/auth/calendar.events"],
        "fields": [], "docs": "https://console.cloud.google.com/apis/credentials",
    },
    {
        "id": "google-sheets", "name": "Google Sheets", "category": "Productivity",
        "description": "Read ranges and append rows to Google Sheets.",
        "icon": "simple-icons:googlesheets", "auth_type": OAUTH, "oauth_provider": "google",
        "scopes": ["https://www.googleapis.com/auth/spreadsheets"],
        "fields": [], "docs": "https://console.cloud.google.com/apis/credentials",
    },
    {
        "id": "github", "name": "GitHub", "category": "Developer",
        "description": "Read repositories and issues, and create approved issues.",
        "icon": "logos:github-icon", "auth_type": OAUTH, "oauth_provider": "github",
        "scopes": ["repo", "read:user"],
        "fields": [_field("token", "Personal access token", type="password", secret=True, advanced=True,
                          placeholder="ghp_…", help="Optional alternative to GitHub sign-in.")],
        "docs": "https://github.com/settings/developers",
    },
    {
        "id": "slack", "name": "Slack", "category": "Communication",
        "description": "Search channels and send approved messages.",
        "icon": "logos:slack-icon", "auth_type": OAUTH, "oauth_provider": "slack",
        "scopes": ["channels:read", "chat:write", "users:read"],
        "fields": [], "docs": "https://api.slack.com/apps",
    },
    {
        "id": "discord", "name": "Discord", "category": "Communication",
        "description": "Read channels and send approved messages.",
        "icon": "logos:discord-icon", "auth_type": OAUTH, "oauth_provider": "discord",
        "scopes": ["identify", "guilds", "bot"],
        "fields": [], "docs": "https://discord.com/developers/applications",
    },
    {
        "id": "notion", "name": "Notion", "category": "Productivity",
        "description": "Query databases and create or update pages.",
        "icon": "logos:notion", "auth_type": OAUTH, "oauth_provider": "notion",
        "scopes": [],
        "fields": [_field("token", "Integration token", type="password", secret=True, advanced=True,
                          placeholder="secret_…", help="Optional: paste an internal integration token.")],
        "docs": "https://www.notion.so/my-integrations",
    },
    {
        "id": "onedrive", "name": "OneDrive", "category": "Storage",
        "description": "Browse and manage files in Microsoft OneDrive.",
        "icon": "logos:microsoft-onedrive", "auth_type": OAUTH, "oauth_provider": "microsoft",
        "scopes": ["offline_access", "User.Read", "Files.ReadWrite.All"],
        "fields": [], "docs": "https://portal.azure.com/#view/Microsoft_AAD_RegisteredApps",
    },
    {
        "id": "outlook", "name": "Outlook", "category": "Email",
        "description": "Read mail and send approved messages with Microsoft Graph.",
        "icon": "vscode-icons:file-type-outlook", "auth_type": OAUTH, "oauth_provider": "microsoft",
        "scopes": ["offline_access", "User.Read", "Mail.ReadWrite", "Mail.Send"],
        "fields": [], "docs": "https://portal.azure.com/#view/Microsoft_AAD_RegisteredApps",
    },
    {
        "id": "microsoft-calendar", "name": "Microsoft Calendar", "category": "Productivity",
        "description": "List and create Outlook calendar events.",
        "icon": "lucide:calendar", "auth_type": OAUTH, "oauth_provider": "microsoft",
        "scopes": ["offline_access", "User.Read", "Calendars.ReadWrite"],
        "fields": [], "docs": "https://portal.azure.com/#view/Microsoft_AAD_RegisteredApps",
    },
    {
        "id": "teams", "name": "Microsoft Teams", "category": "Communication",
        "description": "Read teams and chats, and send approved messages.",
        "icon": "logos:microsoft-teams", "auth_type": OAUTH, "oauth_provider": "microsoft",
        "scopes": ["offline_access", "User.Read", "Chat.ReadWrite", "Team.ReadBasic.All"],
        "fields": [], "docs": "https://portal.azure.com/#view/Microsoft_AAD_RegisteredApps",
    },
    {
        "id": "linear", "name": "Linear", "category": "Developer",
        "description": "List and create issues in Linear.",
        "icon": "logos:linear-icon", "auth_type": API_KEY,
        "fields": [_field("api_key", "API key", type="password", required=True, secret=True, placeholder="lin_api_…")],
        "docs": "https://linear.app/settings/api",
    },
    {
        "id": "jira", "name": "Jira", "category": "Developer",
        "description": "Search, read and create Jira issues.",
        "icon": "logos:jira", "auth_type": "basic",
        "fields": [
            _field("base_url", "Site URL", required=True, placeholder="https://your-domain.atlassian.net"),
            _field("email", "Account email", type="email", required=True),
            _field("api_key", "API token", type="password", required=True, secret=True),
        ],
        "docs": "https://id.atlassian.com/manage-profile/security/api-tokens",
    },
    {
        "id": "telegram", "name": "Telegram", "category": "Communication",
        "description": "Send messages with a Telegram bot.",
        "icon": "logos:telegram", "auth_type": API_KEY,
        "fields": [_field("api_key", "Bot token", type="password", required=True, secret=True)],
        "docs": "https://core.telegram.org/bots#botfather",
    },
    {
        "id": "openai-compatible", "name": "OpenAI-compatible API", "category": "AI",
        "description": "Connect any OpenAI-compatible chat completions endpoint.",
        "icon": "lucide:brain-circuit", "auth_type": API_KEY,
        "fields": [
            _field("base_url", "Base URL", required=True, placeholder="https://api.example.com/v1"),
            _field("api_key", "API key", type="password", required=True, secret=True),
            _field("model", "Default model", placeholder="gpt-4o-mini", advanced=True),
        ],
        "docs": "",
    },
    {
        "id": "ollama", "name": "Ollama", "category": "AI",
        "description": "Use models from a local Ollama server.",
        "icon": "simple-icons:ollama", "auth_type": NONE,
        "fields": [_field("base_url", "Local endpoint", required=True, default="http://127.0.0.1:11434")],
        "docs": "https://ollama.com",
    },
    {
        "id": "custom-api", "name": "Custom REST API", "category": "Developer",
        "description": "Connect any HTTP API with a base URL and a key.",
        "icon": "lucide:globe", "auth_type": API_KEY,
        "fields": [
            _field("base_url", "Base URL", required=True, placeholder="https://api.example.com"),
            _field("api_key", "API key", type="password", secret=True),
            _field("auth_type", "Authentication", type="select", default="bearer",
                   options=["bearer", "header", "basic", "query", "none"], advanced=True),
            _field("auth_header", "Header or query name", placeholder="X-API-Key", advanced=True),
            _field("test_path", "Test endpoint path", placeholder="/health", advanced=True),
            _field("timeout", "Timeout (seconds)", type="number", default="20", advanced=True),
        ],
        "docs": "",
    },
    {
        "id": "local-fs", "name": "Local Filesystem", "category": "Local",
        "description": "Read files from authorized local folders.",
        "icon": "lucide:folder-open", "auth_type": NONE, "fields": [], "docs": "",
    },
    {
        "id": "mcp", "name": "MCP Server", "category": "AI",
        "description": "Connect a Model Context Protocol server and its tools.",
        "icon": "lucide:server", "auth_type": "mcp",
        "fields": [_field("url", "Server URL or command", required=True)],
        "docs": "https://modelcontextprotocol.io", "external_tab": "mcp",
    },
]

_BY_ID = {entry["id"]: entry for entry in CATALOG}


def _merge_spec(entry: dict, manager: ConnectorManager) -> dict:
    spec = manager.get_spec(entry["id"]) or {}
    row = dict(entry)
    row["actions"] = spec.get("actions", [])
    row["setup_help"] = spec.get("setup_help", "")
    row["description"] = spec.get("description") or entry.get("description", "")
    return row


def list_catalog(manager: ConnectorManager) -> list[dict]:
    """All predefined connectors, plus registered connectors that have no metadata."""
    rows = [_merge_spec(entry, manager) for entry in CATALOG]
    known = {entry["id"] for entry in CATALOG}
    for spec in manager.list_specs():
        if spec["id"] in known:
            continue
        rows.append({
            "id": spec["id"], "name": spec["name"], "category": "Other",
            "description": spec["description"], "icon": "lucide:plug",
            "auth_type": spec["auth_type"], "scopes": spec.get("scopes", []),
            "fields": [], "actions": spec.get("actions", []), "setup_help": spec.get("setup_help", ""),
            "docs": "",
        })
    return rows


def get_catalog(connector_id: str, manager: ConnectorManager) -> dict | None:
    entry = _BY_ID.get(connector_id)
    if not entry:
        spec = manager.get_spec(connector_id)
        return spec
    return _merge_spec(entry, manager)


def oauth_connectors() -> list[dict]:
    return [{"id": e["id"], "name": e["name"], "provider": e.get("oauth_provider", ""), "icon": e.get("icon", "")}
            for e in CATALOG if e.get("auth_type") == OAUTH]
