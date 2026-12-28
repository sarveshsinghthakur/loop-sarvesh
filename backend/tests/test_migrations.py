"""Alembic migration tests: upgrade/downgrade on a fresh SQLite database."""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest
from sqlalchemy import create_engine, inspect

from backend.database.models import Base

ROOT = Path(__file__).resolve().parents[2]


def _alembic(db_url: str, *args: str) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    env["LOOP_DATABASE_URL"] = db_url
    return subprocess.run(
        [sys.executable, "-m", "alembic", *args],
        cwd=str(ROOT), env=env, capture_output=True, text=True, timeout=120, check=False,
    )


pytestmark = pytest.mark.skipif(
    not (ROOT / "alembic.ini").exists(),
    reason="alembic.ini not present",
)


def test_upgrade_head_creates_all_tables(tmp_path):
    db = tmp_path / "mig.db"
    url = f"sqlite:///{db.as_posix()}"
    proc = _alembic(url, "upgrade", "head")
    if proc.returncode != 0 and "alembic" in (proc.stderr or "").lower() and "No module named" in (proc.stderr or ""):
        pytest.skip("alembic not installed")
    assert proc.returncode == 0, proc.stderr[-800:]
    insp = inspect(create_engine(url))
    tables = set(insp.get_table_names())
    expected = set(Base.metadata.tables.keys())
    assert expected <= tables, f"missing tables: {expected - tables}"
    assert "alembic_version" in tables


def test_downgrade_drops_schema(tmp_path):
    db = tmp_path / "mig_down.db"
    url = f"sqlite:///{db.as_posix()}"
    up = _alembic(url, "upgrade", "head")
    if up.returncode != 0:
        pytest.skip("alembic not runnable here")
    down = _alembic(url, "downgrade", "base")
    assert down.returncode == 0, down.stderr[-800:]
    tables = set(inspect(create_engine(url)).get_table_names())
    assert not (set(Base.metadata.tables.keys()) & tables)
