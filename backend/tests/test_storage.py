"""Storage choice tests: URL normalising, real connection tests and data copy."""
from __future__ import annotations

import asyncio

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from backend.api.app import create_app
from backend.core.config import normalize_db_url, read_stored_db_url
from backend.database import storage
from backend.database.models import Provider


@pytest.fixture
def client(services):
    return TestClient(create_app())


def _h(services):
    return {"X-LOOP-Token": services.settings.api_token}


def test_normalize_accepts_neon_urls():
    assert normalize_db_url("postgres://u:p@h/db") == "postgresql+psycopg://u:p@h/db"
    assert normalize_db_url("postgresql://u:p@h/db") == "postgresql+psycopg://u:p@h/db"
    assert normalize_db_url("postgresql+psycopg://u:p@h/db").startswith("postgresql+psycopg://")
    assert normalize_db_url("") == ""


def test_describe_hides_the_password():
    info = storage.describe("postgresql://user:secret@ep-1.neon.tech/neondb?sslmode=require")
    assert info["kind"] == "postgresql"
    assert "secret" not in info["url"]
    assert "ep-1.neon.tech" in info["url"]


def test_status_reports_the_default_local_file(services):
    st = storage.status(services.settings)
    assert st["active"]["kind"] == "sqlite"
    assert st["source"] == "default"
    assert st["needs_choice"] is True
    assert st["local"]["path"].endswith("loop.db")


def test_test_connection_reports_the_real_driver_error():
    res = storage.test_connection("postgresql://user:pass@127.0.0.1:1/none")
    assert res["ok"] is False
    assert res["error"]


def test_test_connection_accepts_sqlite(services, tmp_path):
    res = storage.test_connection(f"sqlite:///{(tmp_path / 'probe.db').as_posix()}")
    assert res["ok"] is True
    assert res["version"]


def test_apply_copies_local_rows_into_an_empty_target(services, tmp_path):
    with services.db.session() as s:
        s.add(Provider(name="copy-me", kind="openai", base_url="https://example.com/v1"))

    target = tmp_path / "target.db"
    url = f"sqlite:///{target.as_posix()}"
    res = storage.apply_choice(url, copy_local=True, settings=services.settings)

    assert res["ok"] is True
    assert res["restart_required"] is True
    assert res["copied"].get("providers") == 1
    assert read_stored_db_url(services.settings.db_config_file) == url

    from backend.database.db import make_engine

    engine = make_engine(url)
    try:
        with engine.connect() as conn:
            assert int(conn.execute(select(func.count()).select_from(Provider)).scalar() or 0) == 1
            version = conn.exec_driver_sql("SELECT COUNT(*) FROM alembic_version").scalar()
            assert int(version or 0) == 1
    finally:
        engine.dispose()


def test_apply_refuses_a_target_that_already_holds_rows(services, tmp_path):
    target = tmp_path / "full.db"
    url = f"sqlite:///{target.as_posix()}"
    from backend.database.db import make_engine
    from backend.database.models import Base

    engine = make_engine(url)
    Base.metadata.create_all(engine)
    with engine.begin() as conn:
        conn.execute(Provider.__table__.insert(), [{"id": "p1", "name": "old", "kind": "openai", "base_url": "https://x"}])
    engine.dispose()

    res = storage.apply_choice(url, copy_local=True, settings=services.settings)
    assert res["ok"] is False
    assert "already has" in res["error"]
    assert read_stored_db_url(services.settings.db_config_file) == ""


def test_use_local_removes_the_saved_choice(services, tmp_path):
    storage.apply_choice(f"sqlite:///{(tmp_path / 'other.db').as_posix()}", settings=services.settings)
    assert read_stored_db_url(services.settings.db_config_file)

    res = storage.use_local(services.settings)
    assert res["ok"] is True
    assert read_stored_db_url(services.settings.db_config_file) == ""


def test_storage_api_and_command(client, services):
    st = client.get("/api/storage", headers=_h(services)).json()
    assert st["active"]["kind"] == "sqlite"

    tested = client.post("/api/storage/test", headers=_h(services), json={"url": "postgresql://u:p@127.0.0.1:1/x"})
    assert tested.status_code == 200
    assert tested.json()["ok"] is False

    bad = client.post("/api/storage/apply", headers=_h(services), json={"url": "not-a-url"})
    assert bad.status_code in (400, 422)

    from backend.commands import execute_command

    out = asyncio.run(execute_command(services, "/storage"))
    assert out["ok"] is True
    assert "Storage:" in out["output"]
