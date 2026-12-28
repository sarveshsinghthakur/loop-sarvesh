"""Notion connector for LOOP.

Actions:
- query_db: Query a database page
- create_page: Create a new page in a database
- update_page: Update a page's properties

Uses a Notion Integration token (no OAuth browser flow needed).
"""
from __future__ import annotations

import asyncio

import requests

from backend.connectors.base import ActionSpec, BaseConnector, ConnectorSpec
from backend.core.errors import ApprovalRequired, ConnectorError, NotConfigured
from backend.core.logging import get_logger

log = get_logger("connectors")

NOTION_BASE = "https://api.notion.com/v1"
NOTION_VERSION = "2022-06-28"


class NotionClient:
    def __init__(self, integration_token: str):
        self.integration_token = integration_token
        self.base = NOTION_BASE

    def _headers(self) -> dict:
        return {
            "Authorization": f"Bearer {self.integration_token}",
            "Content-Type": "application/json",
            "Notion-Version": NOTION_VERSION,
        }

    def _request(self, method: str, path: str, **kwargs) -> dict:
        url = path if path.startswith("http") else f"{self.base}{path if path.startswith('/') else '/' + path}"
        resp = requests.request(method, url, headers=self._headers(), timeout=30, **kwargs)
        try:
            data = resp.json()
        except Exception:
            data = {"message": resp.text[:300]}
        if not resp.ok:
            msg = data.get("message") if isinstance(data, dict) else str(data)
            raise ConnectorError(f"Notion API error ({resp.status_code}): {msg}")
        return data

    def me_sync(self) -> dict:
        return self._request("GET", "/users/me")

    def query_db_sync(self, database_id: str, filter: dict | None = None, sorts: list | None = None) -> dict:
        if not database_id:
            raise ConnectorError("database_id is required")
        payload: dict = {"page_size": 100}
        if filter:
            payload["filter"] = filter
        if sorts:
            payload["sorts"] = sorts
        return self._request("POST", f"/databases/{database_id}/query", json=payload)

    def create_page_sync(self, parent: dict, properties: dict, children: list | None = None) -> dict:
        if not parent:
            raise ConnectorError("parent is required (e.g. {\"database_id\": \"...\"})")
        payload: dict = {"parent": parent, "properties": properties}
        if children:
            payload["children"] = children
        return self._request("POST", "/pages", json=payload)

    def update_page_sync(self, page_id: str, properties: dict) -> dict:
        if not page_id:
            raise ConnectorError("page_id is required")
        payload: dict = {"properties": properties}
        return self._request("PATCH", f"/pages/{page_id}", json=payload)


class NotionConnector(BaseConnector):
    spec = ConnectorSpec(
        id="notion", name="Notion",
        description="Query databases, create and update pages in Notion.",
        auth_type="api_key",
        setup_help="Create a Notion integration (https://www.notion.so/my-integrations), copy the Integration token, share the target databases/pages with the integration, then paste the token.",
        actions=[
            ActionSpec("query_db", "Query database", "Query a Notion database", {"type": "object", "properties": {"database_id": {"type": "string"}, "filter": {"type": "object"}, "sorts": {"type": "array"}}}, modifies_external=False),
            ActionSpec("create_page", "Create page", "Create a new page in a Notion database", {"type": "object", "properties": {"parent": {"type": "object"}, "properties": {"type": "object"}, "children": {"type": "array"}}}, modifies_external=True, requires_approval=True),
            ActionSpec("update_page", "Update page", "Update a page's properties", {"type": "object", "properties": {"page_id": {"type": "string"}, "properties": {"type": "object"}}}, modifies_external=True, requires_approval=True),
        ],
    )

    def _token(self) -> str:
        token = self.secret() or str(self.tokens().get("access_token") or "")
        if not token:
            raise NotConfigured("Notion is not connected. Use Continue with Notion or add an integration token.")
        return token

    async def test(self) -> bool:
        try:
            client = NotionClient(self._token())
            await asyncio.to_thread(client.me_sync)
            return True
        except Exception as exc:
            log.warning("notion test failed: %s", exc)
            return False

    async def execute(self, action: str, params: dict, *, approved: bool = False) -> Any:
        client = NotionClient(self._token())

        if action == "query_db":
            result = await asyncio.to_thread(
                client.query_db_sync,
                params.get("database_id", ""),
                params.get("filter"),
                params.get("sorts"),
            )
            self.audit("query_db", {"database_id": params.get("database_id"), "results": len(result.get("results", []))})
            return result

        if action == "create_page":
            if not approved:
                raise ApprovalRequired("Creating a Notion page requires explicit approval.")
            result = await asyncio.to_thread(
                client.create_page_sync,
                params.get("parent", {}),
                params.get("properties", {}),
                params.get("children", []),
            )
            self.audit("create_page", {"page_id": result.get("id")})
            return result

        if action == "update_page":
            if not approved:
                raise ApprovalRequired("Updating a Notion page requires explicit approval.")
            page_id = params.get("page_id", "")
            result = await asyncio.to_thread(client.update_page_sync, page_id, params.get("properties", {}))
            self.audit("update_page", {"page_id": page_id})
            return result

        raise ConnectorError(f"Unknown action: {action}")
