"""System diagnostics helper (powers `/doctor` in CLI, API, and UI).

Every check reports real status honestly (`ok` | `warn` | `error`) with
actionable hints and never fabricates health results or leaks secrets.
"""
from __future__ import annotations

import os
import platform
import shutil
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from sqlalchemy import func, select, text

from backend.services.resources import get_resource_metrics


def _check(name: str, status: str, summary: str, *, detail: dict[str, Any] | None = None, hint: str = "") -> dict[str, Any]:
    return {
        "name": name,
        "status": status,  # ok | warn | error
        "summary": summary,
        "detail": detail or {},
        "hint": hint,
    }


def run_doctor(svc=None, *, check_ollama: bool = False) -> dict[str, Any]:
    """Run real local diagnostics and return a structured report.

    Safe to call with ``svc=None`` (falls back to ``get_services()``).
    """
    t0 = time.perf_counter()
    if svc is None:
        from backend.services.container import get_services

        svc = get_services()

    checks: list[dict[str, Any]] = []

    # 1. Runtime & Python environment
    py_ver = platform.python_version()
    py_ok = sys.version_info >= (3, 10)
    checks.append(_check(
        "runtime",
        "ok" if py_ok else "error",
        f"Python {py_ver} on {platform.system()} {platform.release()}",
        detail={"python": py_ver, "executable": sys.executable, "platform": platform.platform(), "pid": os.getpid()},
        hint="" if py_ok else "Upgrade to Python 3.10 or newer.",
    ))

    # 2. Data directory & disk space
    data_dir = Path(svc.settings.data_dir)
    try:
        data_dir.mkdir(parents=True, exist_ok=True)
        writable = os.access(data_dir, os.W_OK)
        usage = shutil.disk_usage(data_dir)
        free_gb = round(usage.free / (1024 ** 3), 2)
        disk_status = "ok" if (writable and free_gb >= 1.0) else ("warn" if writable else "error")
        checks.append(_check(
            "storage",
            disk_status,
            f"Data dir {'writable' if writable else 'NOT writable'}, {free_gb} GB free",
            detail={"data_dir": str(data_dir), "writable": writable, "free_gb": free_gb},
            hint="" if disk_status == "ok" else ("Grant write permissions to data_dir." if not writable else "Free up disk space (< 1 GB remaining)."),
        ))
    except OSError as exc:
        checks.append(_check("storage", "error", f"Cannot access data dir: {exc}", detail={"data_dir": str(data_dir)}))

    # 3. Database health, pragmas, and row counts
    try:
        from backend.database.models import Conversation, MemoryItem, Provider, Scan, ScheduleTask, Task, Workflow

        db_t0 = time.perf_counter()
        pragmas: dict[str, Any] = {}
        with svc.db.engine.connect() as conn:
            conn.execute(text("SELECT 1")).scalar()
            if svc.db.engine.dialect.name == "sqlite":
                for p in ("journal_mode", "synchronous", "foreign_keys", "busy_timeout", "cache_size"):
                    pragmas[p] = conn.execute(text(f"PRAGMA {p}")).scalar()
        db_ms = round((time.perf_counter() - db_t0) * 1000.0, 2)

        with svc.db.session() as s:
            counts = {
                "providers": int(s.execute(select(func.count()).select_from(Provider)).scalar() or 0),
                "conversations": int(s.execute(select(func.count()).select_from(Conversation)).scalar() or 0),
                "tasks": int(s.execute(select(func.count()).select_from(Task)).scalar() or 0),
                "scans": int(s.execute(select(func.count()).select_from(Scan)).scalar() or 0),
                "memories": int(s.execute(select(func.count()).select_from(MemoryItem)).scalar() or 0),
                "schedules": int(s.execute(select(func.count()).select_from(ScheduleTask)).scalar() or 0),
                "workflows": int(s.execute(select(func.count()).select_from(Workflow)).scalar() or 0),
            }
        db_size_bytes: int | None = None
        if svc.settings.db_url.startswith("sqlite:///"):
            raw_path = svc.settings.db_url.replace("sqlite:///", "", 1)
            if raw_path and raw_path != ":memory:":
                p = Path(raw_path)
                if p.exists():
                    db_size_bytes = p.stat().st_size
        checks.append(_check(
            "database",
            "ok",
            f"Database healthy ({svc.db.engine.dialect.name}, ping {db_ms}ms)",
            detail={"dialect": svc.db.engine.dialect.name, "ping_ms": db_ms, "pragmas": pragmas, "counts": counts, "size_bytes": db_size_bytes},
        ))
    except Exception as exc:
        checks.append(_check("database", "error", f"Database check failed: {exc}", hint="Verify database URL and file permissions."))

    # 4. Secret vault readiness (never reads or exposes secret values)
    try:
        vault = svc.vault
        vault_ok = vault is not None
        vault_detail = {"backend": type(vault).__name__}
        checks.append(_check(
            "vault",
            "ok" if vault_ok else "warn",
            f"Secret vault initialized ({type(vault).__name__})" if vault_ok else "Secret vault not initialized",
            detail=vault_detail,
        ))
    except Exception as exc:
        checks.append(_check("vault", "error", f"Secret vault error: {exc}"))

    # 5. Active provider / model selection
    try:
        from backend.services.selection import resolve_selection

        sel = resolve_selection(svc.db, svc.providers)
        configured = bool(sel.get("configured"))
        summary = (
            f"Active: {sel.get('provider_name')} / {sel.get('model') or '(default)'}"
            if configured
            else "No enabled AI provider configured"
        )
        checks.append(_check(
            "provider_selection",
            "ok" if configured else "warn",
            summary,
            detail={
                "configured": configured,
                "provider_id": sel.get("provider_id"),
                "provider_name": sel.get("provider_name"),
                "provider_kind": sel.get("provider_kind"),
                "model": sel.get("model"),
            },
            hint="" if configured else "Add or enable a provider via Settings or `/connect`.",
        ))
    except Exception as exc:
        checks.append(_check("provider_selection", "warn", f"Could not resolve provider selection: {exc}"))

    # 6. Scanners status
    try:
        statuses = svc.scanner.scanner_status()
        available = [s["name"] for s in statuses if s.get("available")]
        unavailable = [s["name"] for s in statuses if not s.get("available")]
        checks.append(_check(
            "scanners",
            "ok" if available else "warn",
            f"{len(available)}/{len(statuses)} scanners available",
            detail={"available": available, "unavailable": unavailable},
            hint="" if not unavailable else f"Optional scanners not installed: {', '.join(unavailable)}",
        ))
    except Exception as exc:
        checks.append(_check("scanners", "warn", f"Scanner status check failed: {exc}"))

    # 7. Optional local Ollama probe (non-blocking short timeout)
    if check_ollama:
        try:
            import httpx

            r = httpx.get("http://127.0.0.1:11434/api/tags", timeout=1.5)
            if r.status_code == 200:
                models = [m.get("name", "") for m in (r.json().get("models") or [])]
                checks.append(_check("ollama", "ok", f"Ollama reachable ({len(models)} models)", detail={"models": models[:20]}))
            else:
                checks.append(_check("ollama", "warn", f"Ollama responded HTTP {r.status_code}"))
        except Exception:
            checks.append(_check("ollama", "warn", "Ollama not reachable at 127.0.0.1:11434", hint="Start Ollama if you want offline/local models."))

    # 8. Resources snapshot
    resources = get_resource_metrics(data_dir)
    mem_pct = (resources.get("memory") or {}).get("percent")
    res_status = "warn" if isinstance(mem_pct, (int, float)) and mem_pct >= 90 else "ok"
    checks.append(_check(
        "resources",
        res_status,
        f"CPU cores: {resources['cpu']['cores']}, Memory used: {mem_pct if mem_pct is not None else 'n/a'}%",
        detail=resources,
        hint="System memory usage is high." if res_status == "warn" else "",
    ))

    # 9. Allowed directories
    allowed = list(getattr(svc.settings, "allowed_dirs", []) or [])
    checks.append(_check(
        "allowed_dirs",
        "ok" if allowed else "warn",
        f"{len(allowed)} authorized directory(s)",
        detail={"count": len(allowed)},
        hint="" if allowed else "Authorize a folder before scanning or editing local files.",
    ))

    counts_by_status = {"ok": 0, "warn": 0, "error": 0}
    for c in checks:
        counts_by_status[c["status"]] = counts_by_status.get(c["status"], 0) + 1
    overall = "error" if counts_by_status["error"] else ("warn" if counts_by_status["warn"] else "ok")

    return {
        "status": overall,
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "duration_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        "summary": counts_by_status,
        "checks": checks,
    }
