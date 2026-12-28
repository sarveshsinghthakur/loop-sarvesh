"""Shared connector primitives (specs, actions, base class).

Kept in their own module so every built-in connector shares one definition of
``ActionSpec`` / ``ConnectorSpec`` / ``BaseConnector`` (historically Slack,
Discord and Notion each carried private copies, which broke ``isinstance``
checks and the custom-connector loader).
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any

from backend.core.events import get_bus
from backend.core.secrets import SecretVault
from backend.database.db import Database
from backend.database.models import ConnectorAccount, ConnectorAudit


@dataclass
class ActionSpec:
    id: str
    name: str
    description: str
    input_schema: dict = field(default_factory=dict)
    modifies_external: bool = False
    requires_approval: bool = False


@dataclass
class ConnectorSpec:
    id: str
    name: str
    description: str
    auth_type: str  # oauth2|api_key|none
    scopes: list[str] = field(default_factory=list)
    actions: list[ActionSpec] = field(default_factory=list)
    setup_help: str = ""


class BaseConnector(ABC):
    spec: ConnectorSpec

    def __init__(self, account: ConnectorAccount, vault: SecretVault, db: Database):
        self.account = account
        self.vault = vault
        self.db = db
        self.bus = get_bus()

    def audit(self, action: str, detail: dict | None = None, ok: bool = True) -> None:
        with self.db.session() as s:
            s.add(ConnectorAudit(
                connector_id=self.spec.id, account_id=self.account.id,
                action=action, detail=detail or {}, ok=ok,
            ))
        self.bus.publish("connector.event", {"connector_id": self.spec.id, "action": action, "ok": ok})

    def secret(self) -> str:
        """API key / token / client secret for this account, or ``""``."""
        return self.vault.get(f"{self.spec.id}:{self.account.id}:secret") or ""

    def tokens(self) -> dict:
        """Stored OAuth tokens for this account (empty dict when absent/corrupt)."""
        raw = self.vault.get(f"{self.spec.id}:{self.account.id}:tokens")
        if not raw:
            return {}
        try:
            import json

            data = json.loads(raw)
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    @abstractmethod
    async def test(self) -> bool:
        ...

    @abstractmethod
    async def execute(self, action: str, params: dict, *, approved: bool = False) -> Any:
        ...
