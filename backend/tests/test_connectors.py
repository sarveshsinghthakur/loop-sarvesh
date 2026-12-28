"""Connector framework tests."""
from __future__ import annotations

import pytest

from backend.connectors.manager import ConnectorManager
from backend.core.errors import NotConfigured


def test_list_specs(services):
    specs = services.connectors.list_specs()
    ids = [s["id"] for s in specs]
    assert "google-drive" in ids
    assert "gmail" in ids
    assert "local-fs" in ids


def test_create_delete_account(services):
    acc = services.connectors.create_account("local-fs", "test-fs", {})
    assert acc["status"] == "pending"
    accounts = services.connectors.list_accounts()
    assert any(a["id"] == acc["id"] for a in accounts)
    assert services.connectors.delete_account(acc["id"]) is True


def test_drive_requires_config(services):
    acc = services.connectors.create_account("google-drive", "drive", {"client_id": "x"})
    import asyncio

    result = asyncio.run(services.connectors.test(acc["id"]))
    assert result["ok"] is False  # no client_secret / tokens


def test_unknown_connector_raises(services):
    with pytest.raises(Exception):
        services.connectors.create_account("nonexistent", "x", {})


def test_specs_carry_brand_icons(services):
    specs = services.connectors.list_specs()
    for spec in specs:
        assert spec.get("icon"), f"{spec['id']} has no icon"
        assert ":" in spec["icon"], spec["icon"]


def test_unfinished_gmail_account_is_not_used(services):
    """A Gmail account that never finished sign-in must not block Composio mail."""
    services.connectors.create_account("gmail", "gmail-pending", {"client_id": "x"})
    with pytest.raises(NotConfigured):
        services.email._gmail_account()


def test_audit_log(services):
    acc = services.connectors.create_account("local-fs", "test", {})
    import asyncio

    asyncio.run(services.connectors.execute(acc["id"], "list_files", {"path": str(services.settings.uploads_dir)}))
    log = services.connectors.audit_log()
    assert any(entry["action"] == "list_files" for entry in log)