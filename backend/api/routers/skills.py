"""Skills router: list, create, edit, enable/disable, delete, import and export."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from backend.api.deps import require_token

router = APIRouter(dependencies=[Depends(require_token)])


def svc():
    from backend.services.container import get_services

    return get_services()


class SkillCreate(BaseModel):
    name: str
    instructions: str
    description: str = ""
    category: str = "custom"
    agents: list[str] = []
    enabled: bool = True
    id: str = ""


class SkillUpdate(BaseModel):
    name: str | None = None
    description: str | None = None
    category: str | None = None
    instructions: str | None = None
    agents: list[str] | None = None
    enabled: bool | None = None


class SkillImport(BaseModel):
    skill: dict
    overwrite: bool = False


@router.get("")
def list_skills(agent: str = ""):
    service = svc().skills
    skills = service.list()
    out = {"skills": skills, "count": len(skills)}
    if agent:
        out["for_agent"] = [s["id"] for s in service.for_agent(agent)]
    return out


@router.get("/{skill_id}")
def get_skill(skill_id: str):
    skill = svc().skills.get(skill_id)
    if not skill:
        raise HTTPException(404, "Skill not found")
    return skill


@router.post("")
def create_skill(body: SkillCreate):
    try:
        return svc().skills.create(
            body.name, body.instructions, description=body.description,
            category=body.category, agents=body.agents, enabled=body.enabled, skill_id=body.id,
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc))


@router.patch("/{skill_id}")
def update_skill(skill_id: str, body: SkillUpdate):
    try:
        return svc().skills.update(skill_id, body.model_dump(exclude_none=True))
    except ValueError as exc:
        raise HTTPException(400, str(exc))


@router.delete("/{skill_id}")
def delete_skill(skill_id: str):
    ok = svc().skills.delete(skill_id)
    if not ok:
        raise HTTPException(400, "Built-in skills cannot be deleted. Disable it instead.")
    return {"ok": True}


@router.get("/{skill_id}/export")
def export_skill(skill_id: str):
    try:
        return svc().skills.export_skill(skill_id)
    except ValueError as exc:
        raise HTTPException(404, str(exc))


@router.post("/import")
def import_skill(body: SkillImport):
    try:
        return svc().skills.import_skill(body.skill, overwrite=body.overwrite)
    except ValueError as exc:
        raise HTTPException(400, str(exc))
