"""Persistent, user-editable computer context and saved environment profiles.

Only approved, non-secret preferences are stored: application names, folders,
approved websites, browser choice, workspace paths and notes. Credentials are
rejected, never saved.
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timezone

from sqlalchemy import select

from backend.database.db import Database
from backend.database.models import AuditLog, OperatorProfile, Setting

CONTEXT_KEY = "operator_context"
DEFAULT_CONTEXT: dict = {
    "apps": [],
    "folders": [],
    "urls": [],
    "browser": "",
    "workspace": "",
    "projects": [],
    "patterns": [],
    "notes": [],
}
_SECRET_WORDS = ("password", "passwd", "secret", "token", "api_key", "apikey", "otp", "cvv", "card", "ssn", "credential", "private_key")


def looks_secret(text: str) -> bool:
    low = (text or "").lower()
    return any(w in low for w in _SECRET_WORDS)


def _audit(db: Database, action: str, detail: dict) -> None:
    with db.session() as s:
        s.add(AuditLog(actor="operator", action=action, detail=detail))


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


class ContextService:
    def __init__(self, db: Database):
        self.db = db

    # ---------------------------------------------------------- preferences
    def get(self) -> dict:
        with self.db.session() as s:
            row = s.get(Setting, CONTEXT_KEY)
            stored = row.value if row and isinstance(row.value, dict) else {}
        merged = {**DEFAULT_CONTEXT, **stored}
        for key in ("apps", "folders", "urls", "projects", "patterns", "notes"):
            value = merged.get(key) or []
            merged[key] = [v for v in value if str(v).strip() and not looks_secret(str(v))]
        for key in ("browser", "workspace"):
            merged[key] = str(merged.get(key) or "")
            if looks_secret(merged[key]):
                merged[key] = ""
        return merged

    def update(self, values: dict) -> dict:
        current = self.get()
        for key, value in (values or {}).items():
            if key not in DEFAULT_CONTEXT:
                continue
            if key in ("apps", "folders", "urls", "projects", "patterns", "notes"):
                current[key] = sorted({str(v).strip() for v in (value or []) if str(v).strip() and not looks_secret(str(v))})
            elif key in ("browser", "workspace"):
                text = str(value or "").strip()
                if looks_secret(text):
                    raise ValueError("Refusing to store credential-like text in computer memory")
                current[key] = text
        with self.db.session() as s:
            row = s.get(Setting, CONTEXT_KEY)
            if row:
                row.value = current
            else:
                s.add(Setting(key=CONTEXT_KEY, value=current))
        _audit(self.db, "operator.context.update", {"keys": sorted(values or {})})
        return self.get()

    def remember(self, *, apps: list | None = None, urls: list | None = None, folders: list | None = None, browser: str | None = None, workspace: str | None = None, project: str | None = None) -> dict:
        current = self.get()
        values: dict = {}
        if apps:
            values["apps"] = sorted(set(current["apps"]) | set(apps))
        if urls:
            values["urls"] = sorted(set(current["urls"]) | set(urls))
        if folders:
            values["folders"] = sorted(set(current["folders"]) | set(folders))
        if browser is not None:
            values["browser"] = browser
        if workspace is not None:
            values["workspace"] = workspace
        if project:
            values["projects"] = sorted(set(current["projects"]) | {project})
        return self.update(values)

    def forget(self, key: str, value: str | None = None) -> dict:
        current = self.get()
        if key not in current:
            raise ValueError("Unknown context key")
        if value is None:
            if isinstance(current[key], list):
                current[key] = []
            else:
                current[key] = ""
        elif isinstance(current[key], list):
            current[key] = [v for v in current[key] if v != value]
        elif current[key] == value:
            current[key] = ""
        self.update({key: current[key]})
        _audit(self.db, "operator.context.forget", {"key": key, "value": value})
        return self.get()

    def search(self, query: str) -> dict:
        needle = (query or "").strip().lower()
        context = self.get()
        hits: list[dict] = []

        def add(where: str, text: str):
            if not needle or needle in text.lower():
                hits.append({"where": where, "text": text})

        for key in ("apps", "folders", "urls", "projects", "patterns", "notes"):
            for value in context[key]:
                add(key, value)
        for key in ("browser", "workspace"):
            if context[key]:
                add(key, context[key])
        for profile in self.list_profiles():
            blob = f"{profile['name']} {profile['kind']} {profile['workspace']} {' '.join(profile['apps'])} {' '.join(profile['urls'])}"
            add(f"profile:{profile['id']}", blob.strip())
        return {"query": query, "hits": hits[:50], "context": context}

    # -------------------------------------------------------------- profiles
    @staticmethod
    def _profile(row: OperatorProfile) -> dict:
        return {
            "id": row.id,
            "name": row.name,
            "kind": row.kind,
            "browser": row.browser,
            "workspace": row.workspace,
            "apps": row.apps or [],
            "folders": row.folders or [],
            "urls": row.urls or [],
            "settings": row.settings or {},
            "created_at": row.created_at.isoformat() if row.created_at else None,
            "updated_at": row.updated_at.isoformat() if row.updated_at else None,
        }

    def list_profiles(self) -> list[dict]:
        with self.db.session() as s:
            rows = s.execute(select(OperatorProfile).order_by(OperatorProfile.name)).scalars().all()
            return [self._profile(r) for r in rows]

    def get_profile(self, profile_id: str) -> dict | None:
        with self.db.session() as s:
            row = s.get(OperatorProfile, profile_id)
            return self._profile(row) if row else None

    def create_profile(self, *, name: str, kind: str = "custom", browser: str = "", workspace: str = "", apps: list | None = None, folders: list | None = None, urls: list | None = None, settings: dict | None = None) -> dict:
        if not (name or "").strip():
            raise ValueError("A profile needs a name")
        if kind not in ("development", "research", "testing", "custom"):
            raise ValueError("kind must be development, research, testing or custom")
        for value in [browser, workspace, *(apps or []), *(folders or []), *(urls or [])]:
            if looks_secret(str(value)):
                raise ValueError("Refusing to store credential-like text in a profile")
        if looks_secret(json.dumps(settings or {})):
            raise ValueError("Refusing to store credential-like text in a profile")
        with self.db.session() as s:
            row = OperatorProfile(
                name=name.strip(), kind=kind, browser=browser, workspace=workspace,
                apps=sorted(set(apps or [])), folders=sorted(set(folders or [])),
                urls=sorted(set(urls or [])), settings=settings or {},
            )
            s.add(row)
            s.flush()
            result = self._profile(row)
        _audit(self.db, "operator.profile.create", {"id": result["id"], "name": name})
        return result

    def update_profile(self, profile_id: str, values: dict) -> dict:
        with self.db.session() as s:
            row = s.get(OperatorProfile, profile_id)
            if not row:
                raise ValueError("Profile not found")
            for key in ("name", "kind", "browser", "workspace"):
                if key in values and values[key] is not None:
                    if looks_secret(str(values[key])):
                        raise ValueError("Refusing to store credential-like text in a profile")
                    setattr(row, key, values[key])
            for key in ("apps", "folders", "urls"):
                if key in values and values[key] is not None:
                    setattr(row, key, sorted({str(v).strip() for v in values[key] if str(v).strip()}))
            if "settings" in values and values["settings"] is not None:
                row.settings = values["settings"]
            result = self._profile(row)
        _audit(self.db, "operator.profile.update", {"id": profile_id})
        return result

    def delete_profile(self, profile_id: str) -> bool:
        with self.db.session() as s:
            row = s.get(OperatorProfile, profile_id)
            if not row:
                return False
            s.delete(row)
        _audit(self.db, "operator.profile.delete", {"id": profile_id})
        return True

    def activate_profile(self, profile_id: str) -> dict:
        """Load a profile into the shared context.

        Returns a restore plan. Applications are NOT started automatically:
        opening apps or URLs needs a separate approved action.
        """
        profile = self.get_profile(profile_id)
        if not profile:
            raise ValueError("Profile not found")
        self.update({
            "apps": sorted(set(self.get()["apps"]) | set(profile["apps"])),
            "folders": sorted(set(self.get()["folders"]) | set(profile["folders"])),
            "urls": sorted(set(self.get()["urls"]) | set(profile["urls"])),
            "browser": profile["browser"],
            "workspace": profile["workspace"],
        })
        return {
            "profile": profile,
            "restore": {
                "apps": [{"action": "open_app", "target": app} for app in profile["apps"]],
                "urls": [{"action": "open_url", "target": url} for url in profile["urls"]],
                "workspace": profile["workspace"],
                "needs_approval": True,
                "started": False,
            },
        }

    def resolve_project(self, request: str) -> dict:
        """Resolve 'open my coding project' only when the match is unambiguous."""
        text = (request or "").lower()
        context = self.get()
        candidates: list[dict] = []
        if context["workspace"]:
            candidates.append({"name": "workspace", "path": context["workspace"], "source": "context"})
        for path in context["projects"]:
            candidates.append({"name": re.split(r"[\\/]", path.rstrip("\\/"))[-1] or path, "path": path, "source": "project"})
        for profile in self.list_profiles():
            if profile["workspace"]:
                candidates.append({"name": profile["name"], "path": profile["workspace"], "source": f"profile:{profile['id']}"})
        seen = set()
        unique = []
        for c in candidates:
            if c["path"] in seen:
                continue
            seen.add(c["path"])
            unique.append(c)
        named = [c for c in unique if re.search(r"\b" + re.escape(c["name"].lower()) + r"\b", text)]
        pool = named or unique
        if len(pool) == 1:
            return {"resolved": True, "candidate": pool[0], "candidates": unique}
        return {"resolved": False, "candidate": None, "candidates": unique, "reason": "ambiguous or unknown project"}
