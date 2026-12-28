"""Settings router."""
from __future__ import annotations

from fastapi import APIRouter, Depends
from pydantic import BaseModel

from backend.api.deps import require_token

router = APIRouter(dependencies=[Depends(require_token)])


def svc():
    from backend.services.container import get_services

    return get_services()


@router.get("")
def get_settings_api():
    s = svc().settings
    return {
        "allowed_dirs": s.allowed_dirs, "max_file_size_mb": s.max_file_size_mb,
        "local_only": s.local_only, "cloud_content_consent": s.cloud_content_consent,
        "autonomous_mode": s.autonomous_mode, "scheduler_enabled": s.scheduler_enabled,
        "work_loop": getattr(s, "work_loop", True),
        "max_agent_iterations": getattr(s, "max_agent_iterations", 12),
        "max_agent_rechecks": getattr(s, "max_agent_rechecks", 3),
        "data_dir": str(s.data_dir),
    }


class SettingsUpdate(BaseModel):
    max_file_size_mb: int | None = None
    local_only: bool | None = None
    cloud_content_consent: bool | None = None
    autonomous_mode: bool | None = None
    scheduler_enabled: bool | None = None
    work_loop: bool | None = None
    max_agent_iterations: int | None = None
    max_agent_rechecks: int | None = None


@router.patch("")
def update_settings(body: SettingsUpdate):
    s = svc().settings
    for f in ("max_file_size_mb", "local_only", "cloud_content_consent", "autonomous_mode", "scheduler_enabled", "work_loop", "max_agent_iterations", "max_agent_rechecks"):
        v = getattr(body, f)
        if v is not None:
            setattr(s, f, v)
    svc().save_flags()
    return {"ok": True, "settings": {
        "allowed_dirs": s.allowed_dirs, "max_file_size_mb": s.max_file_size_mb,
        "local_only": s.local_only, "cloud_content_consent": s.cloud_content_consent,
        "autonomous_mode": s.autonomous_mode, "scheduler_enabled": s.scheduler_enabled,
        "work_loop": getattr(s, "work_loop", True),
    }}


@router.get("/logs")
def get_logs(limit: int = 200):
    from pathlib import Path

    log_file = svc().settings.logs_dir / "loop.log"
    if not log_file.exists():
        return {"lines": []}
    lines = log_file.read_text(encoding="utf-8", errors="replace").splitlines()
    return {"lines": lines[-limit:]}


@router.get("/secrets")
def list_secrets():
    return {"names": svc().vault.names()}