"""Storage choice: local SQLite file or a Neon/PostgreSQL database.

The choice is saved in ``<data_dir>/database.json`` because the database cannot
hold the address of itself. ``LOOP_DATABASE_URL`` still wins over the file.

Nothing here is simulated: a switch runs a real ``SELECT 1`` against the target,
creates the schema and, when asked, copies the existing rows. The running
process keeps its current connection, so the caller must restart LOOP.
"""
from __future__ import annotations

import time
from pathlib import Path
from typing import Any

from sqlalchemy import func, select, text
from sqlalchemy.engine import make_url

from backend.core.config import (
    Settings,
    clear_database_url,
    get_settings,
    normalize_db_url,
    save_database_url,
)
from backend.core.logging import get_logger
from backend.database.db import make_engine
from backend.database.models import Base, ConnectorAccount, Conversation, Provider

log = get_logger("storage")

ROOT = Path(__file__).resolve().parents[2]


def redact_url(url: str) -> str:
    """The URL with the password removed, safe to show in the GUI."""
    try:
        parsed = make_url(url)
        return parsed.render_as_string(hide_password=True)
    except Exception:  # noqa: BLE001 - unparsable URL: never echo it as-is
        return ""


def describe(url: str) -> dict[str, Any]:
    """Human summary of one storage URL."""
    url = normalize_db_url(url)
    if not url:
        return {"kind": "unknown", "label": "Not configured", "url": "", "path": ""}
    if url.startswith("sqlite"):
        path = url.split("///", 1)[-1] if "///" in url else ""
        return {"kind": "sqlite", "label": "Local file (SQLite)", "url": path, "path": path}
    try:
        parsed = make_url(url)
        host = parsed.host or ""
        database = (parsed.database or "").lstrip("/")
        kind = "postgresql" if "postgres" in parsed.drivername else parsed.drivername
        return {
            "kind": kind,
            "label": f"PostgreSQL · {host}" if host else "PostgreSQL",
            "url": redact_url(url),
            "path": database,
            "host": host,
        }
    except Exception:  # noqa: BLE001
        return {"kind": "unknown", "label": "Unknown database URL", "url": "", "path": ""}


def _counts(settings: Settings) -> dict[str, int]:
    engine = make_engine(settings.db_url)
    out: dict[str, int] = {}
    try:
        with engine.connect() as conn:
            for model in (Provider, ConnectorAccount, Conversation):
                out[model.__tablename__] = int(conn.execute(select(func.count()).select_from(model)).scalar() or 0)
    except Exception:  # noqa: BLE001 - an unreadable/absent DB counts as empty
        return {}
    finally:
        engine.dispose()
    return out


def status(settings: Settings | None = None) -> dict[str, Any]:
    """Current backend, where the choice came from, and the local file details."""
    settings = settings or get_settings()
    local_path = Path(settings.db_path)
    size = 0
    try:
        size = local_path.stat().st_size
    except OSError:
        size = 0
    counts = _counts(settings)
    fresh = not any(counts.values())
    source = settings.db_url_source
    return {
        "active": describe(settings.db_url),
        "source": source,
        "stored": describe(settings.stored_db_url) if settings.stored_db_url else None,
        "env_override": settings.db_url_source == "env",
        "local": {"path": str(local_path), "exists": local_path.exists(), "size_bytes": size},
        "data_dir": str(settings.data_dir),
        "config_file": str(settings.db_config_file),
        "fresh_install": fresh,
        "needs_choice": source == "default" and fresh,
        "counts": counts,
        "restart_required": False,
    }


def test_connection(url: str, timeout: int = 12) -> dict[str, Any]:
    """Run a real query against the URL. Returns ok/error/version/latency."""
    url = normalize_db_url(url)
    if not url:
        return {"ok": False, "error": "Database URL is empty.", "version": "", "latency_ms": 0}
    kwargs: dict[str, Any] = {}
    if not url.startswith("sqlite"):
        kwargs["connect_args"] = {"connect_timeout": timeout}
    started = time.perf_counter()
    engine = None
    try:
        engine = make_engine(url)
        with engine.connect() as conn:
            version = str(conn.execute(text("SELECT version()" if not url.startswith("sqlite") else "SELECT sqlite_version()")).scalar() or "")
        return {
            "ok": True,
            "error": "",
            "version": version,
            "latency_ms": int((time.perf_counter() - started) * 1000),
        }
    except Exception as exc:  # noqa: BLE001 - report the driver error to the user
        return {
            "ok": False,
            "error": f"{type(exc).__name__}: {str(exc)[:300]}",
            "version": "",
            "latency_ms": int((time.perf_counter() - started) * 1000),
        }
    finally:
        if engine is not None:
            engine.dispose()


def _stamp_head(engine) -> None:
    """Mark a fresh schema as already at the latest Alembic revision."""
    try:
        from alembic.config import Config
        from alembic.script import ScriptDirectory

        head = ScriptDirectory.from_config(Config(str(ROOT / "alembic.ini"))).get_current_head()
        if not head:
            return
        with engine.begin() as conn:
            conn.execute(text(
                "CREATE TABLE IF NOT EXISTS alembic_version ("
                "version_num VARCHAR(32) NOT NULL, "
                "CONSTRAINT alembic_version_pkc PRIMARY KEY (version_num))"
            ))
            conn.execute(text("DELETE FROM alembic_version"))
            conn.execute(text("INSERT INTO alembic_version (version_num) VALUES (:v)"), {"v": head})
    except Exception as exc:  # noqa: BLE001 - stamping is a convenience, not a requirement
        log.warning("could not stamp the target schema: %s", exc)


def _copy_rows(settings: Settings, target_url: str) -> dict[str, int]:
    """Create the schema on the target and copy every row from the local DB.

    Refuses a target that already holds rows so a mistake cannot overwrite data.
    """
    target = make_engine(target_url)
    try:
        Base.metadata.create_all(target)
        with target.connect() as conn:
            for table in Base.metadata.sorted_tables:
                try:
                    n = int(conn.execute(select(func.count()).select_from(table)).scalar() or 0)
                except Exception:  # noqa: BLE001 - absent table means empty
                    n = 0
                if n:
                    raise ValueError(
                        f"The target database already has {n} row(s) in `{table.name}`. "
                        "Use an empty database, or switch without copying."
                    )
        source = make_engine(settings.db_url)
        counts: dict[str, int] = {}
        try:
            with source.connect() as src, target.begin() as dst:
                for table in Base.metadata.sorted_tables:
                    rows = [dict(row._mapping) for row in src.execute(select(table))]
                    if not rows:
                        continue
                    for start in range(0, len(rows), 500):
                        dst.execute(table.insert(), rows[start:start + 500])
                    counts[table.name] = len(rows)
        finally:
            source.dispose()
        _stamp_head(target)
        return counts
    finally:
        target.dispose()


def apply_choice(url: str, copy_local: bool = False, settings: Settings | None = None) -> dict[str, Any]:
    """Test, optionally copy, then save the chosen storage backend."""
    settings = settings or get_settings()
    url = normalize_db_url(url)
    if not url:
        return {"ok": False, "error": "Database URL is empty.", "restart_required": False}
    if url == settings.db_url:
        return {"ok": True, "error": "", "restart_required": False, "message": "This backend is already active.", "copied": {}}
    tested = test_connection(url)
    if not tested["ok"]:
        return {"ok": False, "error": f"Connection failed: {tested['error']}", "restart_required": False}
    copied: dict[str, int] = {}
    if copy_local:
        try:
            copied = _copy_rows(settings, url)
        except Exception as exc:  # noqa: BLE001 - nothing saved when the copy fails
            return {"ok": False, "error": str(exc)[:400], "restart_required": False}
    save_database_url(url)
    log.info("storage backend saved: %s (copied rows: %s)", describe(url)["label"], sum(copied.values()))
    return {
        "ok": True,
        "error": "",
        "restart_required": True,
        "message": "Saved. Restart LOOP to use the new database.",
        "copied": copied,
        "active": describe(url),
    }


def use_local(settings: Settings | None = None) -> dict[str, Any]:
    """Remove the saved URL so LOOP uses the local SQLite file again."""
    settings = settings or get_settings()
    if settings.db_url_source == "env":
        return {
            "ok": False,
            "error": "LOOP_DATABASE_URL is set in the environment. Unset it to use the local file.",
            "restart_required": False,
        }
    clear_database_url()
    return {"ok": True, "error": "", "restart_required": True, "message": "Saved. Restart LOOP to use the local file."}
