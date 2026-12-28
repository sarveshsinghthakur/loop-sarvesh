"""Slash-command + shared selection router for the GUI.

The GUI calls ``POST /api/commands/execute`` with the exact same slash commands
the CLI accepts; ``GET/POST /api/commands/state`` exposes the persisted active
provider/model so both surfaces stay in sync.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends
from pydantic import BaseModel

from backend.api.deps import require_token
from backend.commands import catalog, execute_command
from backend.services.selection import resolve_selection, set_selection

router = APIRouter(dependencies=[Depends(require_token)])


def svc():
    from backend.services.container import get_services

    return get_services()


class CommandRequest(BaseModel):
    text: str
    conversation_id: str | None = None


class SelectionUpdate(BaseModel):
    provider_id: str | None = None
    model: str | None = None


@router.get("")
def commands_info():
    s = svc()
    return {
        "commands": catalog(),
        "active": resolve_selection(s.db, s.providers),
    }


@router.get("/state")
def get_state():
    s = svc()
    return resolve_selection(s.db, s.providers)


@router.post("/state")
def update_state(body: SelectionUpdate):
    s = svc()
    return set_selection(s.db, s.providers, provider_id=body.provider_id, model=body.model)


@router.post("/execute")
async def run_command(body: CommandRequest):
    s = svc()
    return await execute_command(s, body.text, surface="gui", conversation_id=body.conversation_id)
