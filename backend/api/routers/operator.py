"""Operator API: tasks, recorder, context, profiles, macros, plans, team,
browser intelligence, file review, transfers, notifications and the builder."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from backend.api.deps import require_token
from backend.core.errors import ApprovalRequired, LoopError, NotConfigured

router = APIRouter(dependencies=[Depends(require_token)])


def svc():
    from backend.services.container import get_services

    return get_services()


def _http(exc: Exception) -> HTTPException:
    if isinstance(exc, ApprovalRequired):
        return HTTPException(202, str(exc))
    if isinstance(exc, NotConfigured):
        return HTTPException(409, str(exc))
    if isinstance(exc, LoopError):
        return HTTPException(exc.status or 400, str(exc))
    if isinstance(exc, (ValueError, FileNotFoundError)):
        return HTTPException(400, str(exc))
    return HTTPException(500, str(exc))


# ------------------------------------------------------------------- tasks
class TaskBody(BaseModel):
    name: str
    objective: str = ""
    kind: str = "computer"
    agent: str = ""
    environment: str = ""
    steps: list[dict] = []


class StatusBody(BaseModel):
    status: str
    message: str = ""


@router.get("/tasks")
def list_tasks(status: str | None = None, kind: str | None = None, limit: int = 50):
    return {"tasks": svc().operator.tasks.list(status=status, kind=kind, limit=limit)}


@router.post("/tasks")
def create_task(body: TaskBody):
    try:
        return svc().operator.tasks.create(**body.model_dump())
    except Exception as exc:  # noqa: BLE001
        raise _http(exc)


@router.get("/tasks/{task_id}")
def get_task(task_id: str):
    task = svc().operator.tasks.get(task_id)
    if not task:
        raise HTTPException(404, "Task not found")
    return task


@router.post("/tasks/{task_id}/status")
def set_status(task_id: str, body: StatusBody):
    try:
        return svc().operator.tasks.set_status(task_id, body.status, body.message)
    except Exception as exc:  # noqa: BLE001
        raise _http(exc)


@router.post("/tasks/{task_id}/pause")
def pause(task_id: str):
    try:
        return svc().operator.tasks.pause(task_id)
    except Exception as exc:  # noqa: BLE001
        raise _http(exc)


@router.post("/tasks/{task_id}/resume")
def resume(task_id: str):
    try:
        return svc().operator.tasks.resume(task_id)
    except Exception as exc:  # noqa: BLE001
        raise _http(exc)


@router.post("/tasks/{task_id}/stop")
def stop(task_id: str):
    try:
        return svc().operator.tasks.stop(task_id)
    except Exception as exc:  # noqa: BLE001
        raise _http(exc)


@router.get("/tasks/{task_id}/report")
def report(task_id: str):
    try:
        return svc().operator.tasks.report(task_id)
    except Exception as exc:  # noqa: BLE001
        raise _http(exc)


# ---------------------------------------------------------------- recorder
class RecordStart(BaseModel):
    name: str = "Recording"


class RecordEvent(BaseModel):
    type: str
    target: str = ""
    value: str = ""
    description: str = ""
    url: str = ""


class RecordSave(BaseModel):
    name: str = ""
    description: str = ""
    tags: list[str] = []


class ReplayBody(BaseModel):
    approved: bool = False


@router.get("/recordings")
def recordings():
    return {"recordings": svc().operator.recorder.list(), "active": svc().operator.recorder.active()}


@router.post("/recordings/start")
def record_start(body: RecordStart):
    try:
        return svc().operator.recorder.start(body.name)
    except Exception as exc:  # noqa: BLE001
        raise _http(exc)


@router.post("/recordings/{recording_id}/pause")
def record_pause(recording_id: str):
    try:
        return svc().operator.recorder.pause(recording_id)
    except Exception as exc:  # noqa: BLE001
        raise _http(exc)


@router.post("/recordings/{recording_id}/resume")
def record_resume(recording_id: str):
    try:
        return svc().operator.recorder.resume(recording_id)
    except Exception as exc:  # noqa: BLE001
        raise _http(exc)


@router.post("/recordings/{recording_id}/stop")
def record_stop(recording_id: str):
    try:
        return svc().operator.recorder.stop(recording_id)
    except Exception as exc:  # noqa: BLE001
        raise _http(exc)


@router.post("/recordings/{recording_id}/events")
def record_event(recording_id: str, body: RecordEvent):
    """Append an event to the active recording (used by the GUI recorder)."""
    active = svc().operator.recorder.active()
    if not active or active["id"] != recording_id:
        raise HTTPException(400, "Recording is not active")
    try:
        return svc().operator.recorder.add(body.type, target=body.target, value=body.value, description=body.description, url=body.url)
    except Exception as exc:  # noqa: BLE001
        raise _http(exc)


@router.get("/recordings/{recording_id}")
def recording(recording_id: str):
    item = svc().operator.recorder.get(recording_id)
    if not item:
        raise HTTPException(404, "Recording not found")
    return item


@router.post("/recordings/{recording_id}/save")
def record_save(recording_id: str, body: RecordSave):
    try:
        return svc().operator.recorder.save(recording_id, name=body.name, description=body.description, tags=body.tags)
    except Exception as exc:  # noqa: BLE001
        raise _http(exc)


@router.post("/recordings/{recording_id}/replay")
def record_replay(recording_id: str, body: ReplayBody):
    try:
        return svc().operator.recorder.replay(recording_id, approved=body.approved)
    except Exception as exc:  # noqa: BLE001
        raise _http(exc)


@router.get("/recordings/{recording_id}/script")
def record_script(recording_id: str):
    item = svc().operator.recorder.get(recording_id)
    if not item:
        raise HTTPException(404, "Recording not found")
    return {"script": svc().operator.recorder.to_playwright(item)}


@router.get("/recordings/{recording_id}/instruction")
def record_instruction(recording_id: str):
    item = svc().operator.recorder.get(recording_id)
    if not item:
        raise HTTPException(404, "Recording not found")
    return {"instruction": svc().operator.recorder.to_instruction(item)}


# ----------------------------------------------------------------- context
class ContextBody(BaseModel):
    apps: list[str] | None = None
    folders: list[str] | None = None
    urls: list[str] | None = None
    browser: str | None = None
    workspace: str | None = None
    projects: list[str] | None = None
    patterns: list[str] | None = None
    notes: list[str] | None = None


class ProfileBody(BaseModel):
    name: str
    kind: str = "custom"
    browser: str = ""
    workspace: str = ""
    apps: list[str] = []
    folders: list[str] = []
    urls: list[str] = []
    settings: dict = {}


@router.get("/context")
def get_context():
    return svc().operator.context.get()


@router.put("/context")
def put_context(body: ContextBody):
    try:
        return svc().operator.context.update(body.model_dump(exclude_none=True))
    except Exception as exc:  # noqa: BLE001
        raise _http(exc)


@router.get("/context/search")
def search_context(q: str = ""):
    return svc().operator.context.search(q)


@router.post("/context/forget")
def forget_context(key: str, value: str | None = None):
    try:
        return svc().operator.context.forget(key, value)
    except Exception as exc:  # noqa: BLE001
        raise _http(exc)


@router.post("/context/resolve-project")
def resolve_project(request: str):
    return svc().operator.context.resolve_project(request)


@router.get("/profiles")
def list_profiles():
    return {"profiles": svc().operator.context.list_profiles()}


@router.post("/profiles")
def create_profile(body: ProfileBody):
    try:
        return svc().operator.context.create_profile(**body.model_dump())
    except Exception as exc:  # noqa: BLE001
        raise _http(exc)


@router.get("/profiles/{profile_id}")
def get_profile(profile_id: str):
    item = svc().operator.context.get_profile(profile_id)
    if not item:
        raise HTTPException(404, "Profile not found")
    return item


@router.put("/profiles/{profile_id}")
def update_profile(profile_id: str, body: ProfileBody):
    try:
        return svc().operator.context.update_profile(profile_id, body.model_dump())
    except Exception as exc:  # noqa: BLE001
        raise _http(exc)


@router.delete("/profiles/{profile_id}")
def delete_profile(profile_id: str):
    if not svc().operator.context.delete_profile(profile_id):
        raise HTTPException(404, "Profile not found")
    return {"ok": True}


@router.post("/profiles/{profile_id}/activate")
def activate_profile(profile_id: str):
    try:
        return svc().operator.context.activate_profile(profile_id)
    except Exception as exc:  # noqa: BLE001
        raise _http(exc)


# ------------------------------------------------------------------ macros
class MacroBody(BaseModel):
    name: str
    description: str = ""
    inputs: list[str] = []
    variables: dict = {}
    steps: list[dict] = []
    tags: list[str] = []


class MacroRun(BaseModel):
    inputs: dict = {}
    approved: bool = False


@router.get("/macros")
def macros():
    return {"macros": svc().operator.macros.list()}


@router.post("/macros")
def create_macro(body: MacroBody):
    try:
        return svc().operator.macros.create(body.model_dump())
    except Exception as exc:  # noqa: BLE001
        raise _http(exc)


@router.get("/macros/{macro_id}")
def get_macro(macro_id: str):
    item = svc().operator.macros.get(macro_id)
    if not item:
        raise HTTPException(404, "Macro not found")
    return item


@router.put("/macros/{macro_id}")
def update_macro(macro_id: str, body: MacroBody):
    try:
        return svc().operator.macros.update(macro_id, body.model_dump())
    except Exception as exc:  # noqa: BLE001
        raise _http(exc)


@router.delete("/macros/{macro_id}")
def delete_macro(macro_id: str):
    if not svc().operator.macros.delete(macro_id):
        raise HTTPException(404, "Macro not found")
    return {"ok": True}


@router.post("/macros/{macro_id}/run")
def run_macro(macro_id: str, body: MacroRun):
    try:
        return svc().operator.macros.run(macro_id, inputs=body.inputs, approved=body.approved)
    except Exception as exc:  # noqa: BLE001
        raise _http(exc)


# ------------------------------------------------------------------- plans
class PlanBody(BaseModel):
    objective: str
    agent: str = ""


class PlanApprove(BaseModel):
    indexes: list[int] | None = None
    approve_all: bool = False


class PlanEdit(BaseModel):
    steps: list[dict] | None = None
    skip_index: int | None = None
    instruction: str | None = None


@router.post("/plans")
def create_plan(body: PlanBody):
    try:
        return svc().operator.plan_task(body.objective, agent=body.agent)
    except Exception as exc:  # noqa: BLE001
        raise _http(exc)


@router.post("/plans/{task_id}/approve")
def approve_plan(task_id: str, body: PlanApprove):
    try:
        return svc().operator.approve_plan(task_id, indexes=body.indexes, approve_all=body.approve_all)
    except Exception as exc:  # noqa: BLE001
        raise _http(exc)


@router.post("/plans/{task_id}/edit")
def edit_plan(task_id: str, body: PlanEdit):
    try:
        return svc().operator.edit_plan(task_id, steps=body.steps, skip_index=body.skip_index, instruction=body.instruction)
    except Exception as exc:  # noqa: BLE001
        raise _http(exc)


# -------------------------------------------------------------------- team
class TeamBody(BaseModel):
    objective: str
    agent: str = ""
    approved: bool = False


@router.get("/team/roles")
def team_roles():
    return {"roles": svc().operator.team.roles()}


@router.post("/team/run")
async def team_run(body: TeamBody):
    try:
        return await svc().operator.team.run(body.objective, agent=body.agent, approved=body.approved)
    except Exception as exc:  # noqa: BLE001
        raise _http(exc)


# ----------------------------------------------------------------- browser
class AuditBody(BaseModel):
    url: str
    check_links: bool = True
    screenshot: bool = True


class CompareBody(BaseModel):
    first: str
    second: str
    output: str = ""


class SessionBody(BaseModel):
    url: str = ""


@router.post("/browser/audit")
async def browser_audit(body: AuditBody):
    try:
        return await svc().operator.browser.audit(body.url, check_links=body.check_links, screenshot=body.screenshot)
    except Exception as exc:  # noqa: BLE001
        raise _http(exc)


@router.post("/browser/compare")
def browser_compare(body: CompareBody):
    try:
        return svc().operator.browser.compare_screenshots(body.first, body.second, output=body.output)
    except Exception as exc:  # noqa: BLE001
        raise _http(exc)


@router.get("/browser/sessions")
def browser_sessions():
    return {"sessions": svc().operator.browser.list_sessions()}


@router.post("/browser/sessions")
async def browser_open(body: SessionBody):
    try:
        return await svc().operator.browser.open_session(body.url)
    except Exception as exc:  # noqa: BLE001
        raise _http(exc)


@router.post("/browser/sessions/{session_id}/tabs")
async def browser_new_tab(session_id: str, body: SessionBody):
    try:
        return await svc().operator.browser.new_tab(session_id, body.url)
    except Exception as exc:  # noqa: BLE001
        raise _http(exc)


@router.post("/browser/sessions/{session_id}/tabs/{tab_id}")
async def browser_switch_tab(session_id: str, tab_id: int):
    try:
        return await svc().operator.browser.switch_tab(session_id, tab_id)
    except Exception as exc:  # noqa: BLE001
        raise _http(exc)


@router.delete("/browser/sessions/{session_id}")
async def browser_close(session_id: str):
    if not await svc().operator.browser.close_session(session_id):
        raise HTTPException(404, "Session not found")
    return {"ok": True}


# ------------------------------------------------------------------- files
class ReviewBody(BaseModel):
    path: str


class RenameBody(BaseModel):
    path: str
    new_name: str
    approved: bool = False


@router.post("/files/review")
def file_review(body: ReviewBody):
    try:
        return svc().operator.files.review(body.path)
    except Exception as exc:  # noqa: BLE001
        raise _http(exc)


@router.post("/files/rename/preview")
def rename_preview(body: RenameBody):
    try:
        return svc().operator.files.preview_rename(body.path, body.new_name)
    except Exception as exc:  # noqa: BLE001
        raise _http(exc)


@router.post("/files/rename")
def rename_apply(body: RenameBody):
    try:
        return svc().operator.files.apply_rename(body.path, body.new_name, approved=body.approved)
    except Exception as exc:  # noqa: BLE001
        raise _http(exc)


# --------------------------------------------------------------- transfers
class TransferBody(BaseModel):
    source: str
    destination: str
    direction: str = "upload"


class TransferApprove(BaseModel):
    approved: bool = True


@router.get("/transfers")
def list_transfers():
    return {"transfers": svc().operator.sharing.list()}


@router.post("/transfers")
def propose_transfer(body: TransferBody):
    try:
        return svc().operator.sharing.propose(source=body.source, destination=body.destination, direction=body.direction)
    except Exception as exc:  # noqa: BLE001
        raise _http(exc)


@router.post("/transfers/{transfer_id}/approve")
def approve_transfer(transfer_id: str, body: TransferApprove):
    try:
        return svc().operator.sharing.approve(transfer_id, approved=body.approved)
    except Exception as exc:  # noqa: BLE001
        raise _http(exc)


@router.post("/transfers/{transfer_id}/deny")
def deny_transfer(transfer_id: str):
    try:
        return svc().operator.sharing.deny(transfer_id)
    except Exception as exc:  # noqa: BLE001
        raise _http(exc)


# ----------------------------------------------------------- notifications
@router.get("/notifications")
def notifications(unread_only: bool = False, limit: int = 100):
    return {
        "notifications": svc().operator.notifications.list(unread_only=unread_only, limit=limit),
        "unread": svc().operator.notifications.unread_count(),
    }


@router.post("/notifications/read")
def notifications_read(notification_id: str | None = None):
    return {"read": svc().operator.notifications.mark_read(notification_id)}


@router.delete("/notifications")
def notifications_clear():
    return {"deleted": svc().operator.notifications.clear()}


# ----------------------------------------------------------------- builder
class GraphBody(BaseModel):
    graph: dict
    name: str = ""
    description: str = ""
    enabled: bool = True


class GraphText(BaseModel):
    text: str


@router.post("/builder/validate")
def builder_validate(body: GraphBody):
    try:
        return svc().operator.builder_validate(body.graph)
    except Exception as exc:  # noqa: BLE001
        raise _http(exc)


@router.post("/builder/compile")
def builder_compile(body: GraphBody):
    try:
        return svc().operator.builder_compile(body.graph, name=body.name, description=body.description)
    except Exception as exc:  # noqa: BLE001
        raise _http(exc)


@router.post("/builder/save")
def builder_save(body: GraphBody):
    try:
        return svc().operator.builder_save(body.graph, name=body.name, description=body.description, enabled=body.enabled)
    except Exception as exc:  # noqa: BLE001
        raise _http(exc)


@router.post("/builder/from-text")
def builder_from_text(body: GraphText):
    try:
        return svc().operator.builder_from_text(body.text)
    except Exception as exc:  # noqa: BLE001
        raise _http(exc)


@router.get("/permissions")
def permissions():
    return svc().operator.permissions_summary()
