"""Quarantine tests."""
from __future__ import annotations

from pathlib import Path

import pytest

from backend.security.quarantine import QuarantineManager


def test_quarantine_copies_not_deletes(fixtures_dir, services):
    f = fixtures_dir / "bad.py"
    f.write_text("malicious")
    services.authorize_dir(str(fixtures_dir))
    result = services.quarantine.quarantine(str(f), "test threat")
    # original still exists
    assert f.exists()
    # quarantine copy exists
    assert Path(result["quarantine_path"]).exists()
    assert result["moved_original"] is False


def test_quarantine_move_original(fixtures_dir, services):
    f = fixtures_dir / "bad2.py"
    f.write_text("malicious")
    services.authorize_dir(str(fixtures_dir))
    result = services.quarantine.quarantine(str(f), "test", move_original=True)
    assert result["moved_original"] is True
    assert not f.exists()


def test_quarantine_list_and_delete(fixtures_dir, services):
    f = fixtures_dir / "bad3.py"
    f.write_text("x")
    services.authorize_dir(str(fixtures_dir))
    item = services.quarantine.quarantine(str(f), "x")
    items = services.quarantine.list_items()
    assert any(i["id"] == item["id"] for i in items)
    assert services.quarantine.delete_item(item["id"]) is True


def test_restore(fixtures_dir, services, tmp_path):
    f = fixtures_dir / "bad4.py"
    f.write_text("x")
    services.authorize_dir(str(fixtures_dir))
    dest = tmp_path / "restore"
    dest.mkdir()
    services.authorize_dir(str(dest))
    item = services.quarantine.quarantine(str(f), "x")
    result = services.quarantine.restore(item["id"], str(dest))
    assert Path(result["restored_to"]).exists()