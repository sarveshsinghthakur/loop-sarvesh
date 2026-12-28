"""Agent skills: reusable instruction packs an agent can be assigned.

A skill adds guidance to the system prompt (a checklist, a house style, a
procedure). It never grants permissions: the agent profile still decides what
the agent may touch.
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timezone

from sqlalchemy import select

from backend.database.db import Database
from backend.database.models import Skill

MAX_INSTRUCTIONS = 20_000
MAX_SKILLS_PER_AGENT = 20

# Skills that ship with LOOP. They are added once and can be disabled.
BUILTIN_SKILLS: list[dict] = [
    {
        "id": "code-review",
        "name": "Code review",
        "description": "A short, practical review checklist for code changes.",
        "category": "engineering",
        "agents": ["coding", "assistant"],
        "instructions": (
            "When you review or change code:\n"
            "1. Read the existing code before you change it.\n"
            "2. Check the happy path, error path and empty input.\n"
            "3. Look for leaked secrets, unsafe shell use and path traversal.\n"
            "4. State the smallest test that proves the change.\n"
            "5. Report what you could not check."
        ),
    },
    {
        "id": "weekly-report",
        "name": "Weekly report",
        "description": "Structure for a short weekly status report.",
        "category": "productivity",
        "agents": ["assistant", "scheduling", "research"],
        "instructions": (
            "When you write a status report use these sections: Done, In progress, "
            "Blocked, Next. One line per item. Name the owner or source of each fact. "
            "Do not invent numbers."
        ),
    },
    {
        "id": "email-etiquette",
        "name": "Email etiquette",
        "description": "Tone and safety rules for drafted email.",
        "category": "communication",
        "agents": ["email", "assistant"],
        "instructions": (
            "When you draft email: keep it under 150 words, use a clear subject, "
            "greet by name, state the ask in the first two lines, and close politely. "
            "Never send without explicit approval."
        ),
    },
    {
        "id": "research-citations",
        "name": "Research citations",
        "description": "Separate verified facts from inference, with sources.",
        "category": "research",
        "agents": ["research", "assistant"],
        "instructions": (
            "When you research: give a source link for every factual claim, mark any "
            "inference with 'inference:', and say plainly when you could not verify a "
            "claim. Never invent a citation."
        ),
    },
]


def _slug(value: str) -> str:
    text = re.sub(r"[^a-z0-9]+", "-", (value or "").strip().lower()).strip("-")
    return text[:60] or "skill"


class SkillService:
    def __init__(self, db: Database):
        self.db = db

    # ------------------------------------------------------------------ seeding
    def ensure_builtins(self) -> None:
        """Add built-in skills that are missing; keep user edits and enable state."""
        with self.db.session() as s:
            existing = {row.id for row in s.execute(select(Skill)).scalars().all()}
            for item in BUILTIN_SKILLS:
                if item["id"] in existing:
                    continue
                s.add(Skill(
                    id=item["id"],
                    name=item["name"],
                    description=item["description"],
                    category=item["category"],
                    instructions=item["instructions"],
                    agents=list(item["agents"]),
                    builtin=True,
                    enabled=True,
                ))

    # ------------------------------------------------------------------- reading
    def _row(self, skill_id: str) -> dict | None:
        with self.db.session() as s:
            row = s.get(Skill, skill_id)
            return self._dump(row) if row else None

    @staticmethod
    def _dump(row: Skill) -> dict:
        return {
            "id": row.id,
            "name": row.name,
            "description": row.description,
            "category": row.category,
            "instructions": row.instructions,
            "agents": list(row.agents or []),
            "builtin": bool(row.builtin),
            "enabled": bool(row.enabled),
            "version": row.version,
            "created_at": row.created_at.isoformat() if row.created_at else "",
            "updated_at": row.updated_at.isoformat() if row.updated_at else "",
        }

    def list(self, *, enabled_only: bool = False) -> list[dict]:
        with self.db.session() as s:
            rows = s.execute(select(Skill).order_by(Skill.name)).scalars().all()
            return [self._dump(r) for r in rows if (not enabled_only or r.enabled)]

    def get(self, skill_id: str) -> dict | None:
        return self._row(skill_id)

    def for_agent(self, agent_id: str) -> list[dict]:
        """Enabled skills that apply to this agent, capped to keep prompts small."""
        chosen = [s for s in self.list(enabled_only=True) if not s["agents"] or agent_id in s["agents"]]
        return chosen[:MAX_SKILLS_PER_AGENT]

    def prompt_block(self, agent_id: str) -> str:
        skills = self.for_agent(agent_id)
        if not skills:
            return ""
        parts = [f"- {s['name']}: {s['instructions']}" for s in skills]
        return "Skills assigned to you (follow them):\n" + "\n".join(parts)

    # ------------------------------------------------------------------- writing
    def create(self, name: str, instructions: str, *, description: str = "", category: str = "custom",
               agents: list[str] | None = None, enabled: bool = True, skill_id: str = "") -> dict:
        name = (name or "").strip()
        instructions = (instructions or "").strip()
        if not name:
            raise ValueError("A skill needs a name")
        if not instructions:
            raise ValueError("A skill needs instructions")
        if len(instructions) > MAX_INSTRUCTIONS:
            raise ValueError(f"Instructions are too long (max {MAX_INSTRUCTIONS} characters)")
        sid = _slug(skill_id or name)
        with self.db.session() as s:
            if s.get(Skill, sid):
                raise ValueError(f"Skill '{sid}' already exists")
            s.add(Skill(
                id=sid, name=name, description=description.strip(), category=category or "custom",
                instructions=instructions, agents=list(agents or []), builtin=False, enabled=enabled,
            ))
        return self.get(sid) or {}

    def update(self, skill_id: str, fields: dict) -> dict:
        allowed = {"name", "description", "category", "instructions", "agents", "enabled", "version"}
        with self.db.session() as s:
            row = s.get(Skill, skill_id)
            if not row:
                raise ValueError(f"Skill '{skill_id}' not found")
            for key, value in (fields or {}).items():
                if key not in allowed or value is None:
                    continue
                if key == "instructions":
                    value = str(value).strip()
                    if not value:
                        raise ValueError("Instructions cannot be empty")
                    if len(value) > MAX_INSTRUCTIONS:
                        raise ValueError(f"Instructions are too long (max {MAX_INSTRUCTIONS} characters)")
                if key == "agents":
                    value = [str(a) for a in value]
                row.__setattr__(key, value)
            row.updated_at = datetime.now(timezone.utc)
        return self.get(skill_id) or {}

    def set_enabled(self, skill_id: str, enabled: bool) -> dict:
        return self.update(skill_id, {"enabled": bool(enabled)})

    def delete(self, skill_id: str) -> bool:
        with self.db.session() as s:
            row = s.get(Skill, skill_id)
            if not row or row.builtin:
                return False
            s.delete(row)
        return True

    # --------------------------------------------------------- import / export
    @staticmethod
    def _validate_payload(payload: dict) -> dict:
        if not isinstance(payload, dict):
            raise ValueError("A skill package must be a JSON object")
        name = str(payload.get("name") or "").strip()
        instructions = str(payload.get("instructions") or "").strip()
        if not name or not instructions:
            raise ValueError("A skill package needs 'name' and 'instructions'")
        agents = payload.get("agents") or []
        if not isinstance(agents, list):
            raise ValueError("'agents' must be a list of agent ids")
        return {
            "name": name,
            "id": str(payload.get("id") or ""),
            "description": str(payload.get("description") or ""),
            "category": str(payload.get("category") or "imported"),
            "instructions": instructions,
            "agents": [str(a) for a in agents],
            "enabled": bool(payload.get("enabled", True)),
            "version": str(payload.get("version") or "1.0.0"),
        }

    def import_skill(self, payload: dict, *, overwrite: bool = False) -> dict:
        data = self._validate_payload(payload)
        sid = _slug(data["id"] or data["name"])
        existing = self.get(sid)
        if existing:
            if existing["builtin"]:
                raise ValueError(f"'{sid}' is a built-in skill and cannot be replaced")
            if not overwrite:
                raise ValueError(f"Skill '{sid}' already exists. Import with overwrite to replace it.")
            fields = {k: v for k, v in data.items() if k not in ("id",)}
            return self.update(sid, fields)
        return self.create(
            data["name"], data["instructions"], description=data["description"],
            category=data["category"], agents=data["agents"], enabled=data["enabled"], skill_id=sid,
        )

    def export_skill(self, skill_id: str) -> dict:
        skill = self.get(skill_id)
        if not skill:
            raise ValueError(f"Skill '{skill_id}' not found")
        return {
            "schema": "loop.skill/1",
            "name": skill["name"],
            "id": skill["id"],
            "description": skill["description"],
            "category": skill["category"],
            "instructions": skill["instructions"],
            "agents": skill["agents"],
            "version": skill["version"],
            "exported_at": datetime.now(timezone.utc).isoformat(),
        }

    def export_json(self, skill_id: str) -> str:
        return json.dumps(self.export_skill(skill_id), indent=2, ensure_ascii=False)
