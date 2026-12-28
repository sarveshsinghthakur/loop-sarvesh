"""Agent manager router: built-in and custom agents."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from backend.agent_manager.service import ALL_PERMISSIONS
from backend.api.deps import require_token

router = APIRouter(dependencies=[Depends(require_token)])


def svc():
    from backend.services.container import get_services

    return get_services()


class CreateBody(BaseModel):
    name: str
    description: str = ""
    instructions: str = ""
    tools: list[str] | None = None
    permissions: list[str] | None = None
    provider_id: str | None = None
    model: str = ""


class UpdateBody(BaseModel):
    name: str | None = None
    description: str | None = None
    instructions: str | None = None
    tools: list[str] | None = None
    permissions: list[str] | None = None
    provider_id: str | None = None
    model: str | None = None
    enabled: bool | None = None


@router.get("")
def list_agents():
    return svc().agent_manager.list()


@router.get("/permissions")
def permissions():
    return {"permissions": ALL_PERMISSIONS, "tools": [t.name for t in svc().tools.list()]}


@router.post("")
def create_agent(body: CreateBody):
    try:
        return svc().agent_manager.create(**body.model_dump())
    except ValueError as exc:
        raise HTTPException(400, str(exc))


@router.get("/{agent_id}")
def get_agent(agent_id: str):
    agent = svc().agent_manager.get(agent_id)
    if not agent:
        raise HTTPException(404, "Agent not found")
    return agent


@router.patch("/{agent_id}")
def update_agent(agent_id: str, body: UpdateBody):
    try:
        return svc().agent_manager.update(agent_id, body.model_dump(exclude_none=True))
    except ValueError as exc:
        raise HTTPException(404, str(exc))


@router.delete("/{agent_id}")
def delete_agent(agent_id: str):
    if not svc().agent_manager.delete(agent_id):
        raise HTTPException(400, "Built-in agent or not found")
    return {"ok": True}
