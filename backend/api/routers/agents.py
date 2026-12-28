"""Agents router: list personas + available tools."""
from __future__ import annotations

from fastapi import APIRouter, Depends

from backend.api.deps import require_token
from backend.agents.engine import AGENT_PERSONAS

router = APIRouter(dependencies=[Depends(require_token)])


def svc():
    from backend.services.container import get_services

    return get_services()


@router.get("")
def list_agents():
    return [{"id": k, "name": k.capitalize(), "description": v} for k, v in AGENT_PERSONAS.items()]


@router.get("/tools")
def list_tools():
    return [t.to_dict() for t in svc().tools.list()]