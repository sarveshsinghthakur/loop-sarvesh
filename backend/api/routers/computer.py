"""Computer-use router."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from backend.api.deps import require_token
from backend.core.errors import ApprovalRequired, LoopError, NotConfigured

router = APIRouter(dependencies=[Depends(require_token)])


def svc():
    from backend.services.container import get_services

    return get_services()


class EnableBody(BaseModel):
    allowlist: list[str] = []


@router.post("/enable")
def enable(body: EnableBody):
    saved = svc().local_computer.permissions()
    urls = sorted(set(saved["urls"]) | set(x.strip() for x in body.allowlist if x.strip()))
    svc().local_computer.update_permissions({"enabled": True, "urls": urls})
    svc().computer.enable(urls)
    return {"ok": True, "enabled": True, "allowlist": sorted(svc().computer.allowlist)}


@router.post("/disable")
def disable():
    svc().computer.disable()
    svc().local_computer.update_permissions({"enabled": False})
    return {"ok": True, "enabled": False}


@router.post("/emergency-stop")
def emergency_stop():
    svc().computer.emergency_stop()
    return {"ok": True, "emergency_stop": True, "enabled": False}


@router.post("/stop")
def stop():
    """Emergency stop alias used by the CLI `/computer stop` command."""
    svc().computer.emergency_stop()
    return {"ok": True, "emergency_stop": True, "enabled": False}


@router.get("/status")
def status():
    c = svc().computer
    ok, reason = c.available()
    return {
        "enabled": c.enabled,
        "emergency_stop": c._emergency_stop,
        "allowlist": sorted(c.allowlist),
        "available": ok,
        "reason": reason,
        "adapter": c.name,
    }


class PlanBody(BaseModel):
    instruction: str


@router.post("/plan")
async def plan(body: PlanBody):
    try:
        actions = await svc().computer.plan(body.instruction)
        return {"actions": [a.__dict__ for a in actions]}
    except NotConfigured as exc:
        raise HTTPException(409, str(exc))
    except LoopError as exc:
        raise HTTPException(exc.status or 400, str(exc))


class ExecuteBody(BaseModel):
    actions: list[dict]
    approved: bool = False


@router.post("/execute")
async def execute(body: ExecuteBody):
    from backend.computer.adapter import coerce_action

    try:
        actions = [coerce_action(a) for a in body.actions]
    except LoopError as exc:
        raise HTTPException(400, str(exc))
    try:
        results = await svc().computer.execute(actions, approved=body.approved)
        return {"results": results, "ok": all(r.get("ok") for r in results) if results else True}
    except ApprovalRequired as exc:
        raise HTTPException(202, str(exc))
    except NotConfigured as exc:
        raise HTTPException(409, str(exc))
    except LoopError as exc:
        raise HTTPException(exc.status or 400, str(exc))


@router.get("/activity")
def activity():
    c = svc().computer
    ok, reason = c.available()
    return {"activity": [a.__dict__ for a in c.activity], "available": ok, "reason": reason,
            "enabled": c.enabled, "emergency_stop": c._emergency_stop, "allowlist": sorted(c.allowlist)}


class RunBody(BaseModel):
    instruction: str
    approved: bool = False


@router.post("/run")
async def run(body: RunBody):
    try:
        result = await svc().computer.run_instruction(body.instruction, approved=body.approved)
        return result
    except NotConfigured as exc:
        raise HTTPException(409, str(exc))
    except LoopError as exc:
        raise HTTPException(exc.status or 400, str(exc))


@router.get("/sessions")
def sessions(limit: int = 20):
    return {"sessions": svc().sessions.list(limit)}


@router.get("/sessions/current")
def current_session():
    cur = svc().sessions.current()
    return {"session": cur}


@router.get("/sessions/{session_id}")
def session_detail(session_id: str):
    s = svc().sessions.get(session_id)
    if not s:
        raise HTTPException(404, "Session not found")
    return {"session": s}


@router.post("/sessions/{session_id}/pause")
def pause_session(session_id: str):
    s = svc().sessions.pause(session_id)
    if not s:
        raise HTTPException(404, "Session not found")
    return {"session": s}


@router.post("/sessions/{session_id}/resume")
def resume_session(session_id: str):
    s = svc().sessions.resume(session_id)
    if not s:
        raise HTTPException(404, "Session not found")
    return {"session": s}


@router.post("/sessions/{session_id}/stop")
def stop_session(session_id: str):
    s = svc().sessions.stop(session_id)
    if not s:
        raise HTTPException(404, "Session not found")
    return {"session": s}


@router.post("/sessions/{session_id}/takeover")
def takeover_session(session_id: str):
    s = svc().sessions.take_control(session_id)
    if not s:
        raise HTTPException(404, "Session not found")
    return {"session": s}


@router.post("/sessions/{session_id}/return-control")
def return_control_session(session_id: str):
    s = svc().sessions.return_control(session_id)
    if not s:
        raise HTTPException(404, "Session not found")
    return {"session": s}


@router.get("/sessions/{session_id}/frame")
def session_frame(session_id: str):
    from fastapi.responses import FileResponse

    s = svc().sessions.get(session_id)
    if not s:
        raise HTTPException(404, "Session not found")
    path = svc().sessions.frame_path(session_id)
    if not path.is_file():
        raise HTTPException(404, "No frame captured yet")
    return FileResponse(path, media_type="image/png", headers={"Cache-Control": "no-store"})
