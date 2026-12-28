"""User information profile used to fill forms and documents.

Only fields the user explicitly saves are stored. Values are kept in the
local settings table, are never written to chat memory, and are only used
when an instruction asks LOOP to fill a form with the saved information.
LOOP never invents a value for a missing field and never submits a form.
"""
from __future__ import annotations

import re

from backend.database.models import Setting
from backend.database.db import Database

SETTING_KEY = "user_profile"

FIELDS: list[dict] = [
    {"key": "full_name", "label": "Full name", "type": "text", "aliases": ["name", "full name", "your name", "applicant name"]},
    {"key": "first_name", "label": "First name", "type": "text", "aliases": ["first name", "given name"]},
    {"key": "last_name", "label": "Last name", "type": "text", "aliases": ["last name", "surname", "family name"]},
    {"key": "email", "label": "Email", "type": "email", "aliases": ["email", "e-mail", "email address", "mail"]},
    {"key": "phone", "label": "Phone", "type": "tel", "aliases": ["phone", "mobile", "telephone", "phone number", "contact number"]},
    {"key": "address", "label": "Address", "type": "text", "aliases": ["address", "street address", "mailing address"]},
    {"key": "city", "label": "City", "type": "text", "aliases": ["city", "town"]},
    {"key": "country", "label": "Country", "type": "text", "aliases": ["country", "nation"]},
    {"key": "postal_code", "label": "Postal code", "type": "text", "aliases": ["postal code", "zip", "zip code", "pin code"]},
    {"key": "company", "label": "Company", "type": "text", "aliases": ["company", "organisation", "organization", "employer"]},
    {"key": "job_title", "label": "Job title", "type": "text", "aliases": ["job title", "role", "position", "designation"]},
    {"key": "education", "label": "Education", "type": "text", "aliases": ["education", "degree", "qualification", "university", "college"]},
    {"key": "portfolio", "label": "Portfolio URL", "type": "url", "aliases": ["portfolio", "website", "portfolio website", "personal website"]},
    {"key": "linkedin", "label": "LinkedIn URL", "type": "url", "aliases": ["linkedin", "linkedin profile"]},
    {"key": "github", "label": "GitHub URL", "type": "url", "aliases": ["github", "github profile"]},
    {"key": "projects", "label": "Projects", "type": "textarea", "aliases": ["projects", "project information", "project details"]},
    {"key": "bio", "label": "Professional summary", "type": "textarea", "aliases": ["bio", "summary", "about you", "professional summary", "about"]},
]

FIELD_KEYS = {f["key"] for f in FIELDS}


def load_profile(db: Database) -> dict:
    with db.session() as s:
        row = s.get(Setting, SETTING_KEY)
        stored = row.value if row and isinstance(row.value, dict) else {}
    return {k: str(stored.get(k) or "") for k in FIELD_KEYS}


def save_profile(db: Database, values: dict) -> dict:
    current = load_profile(db)
    for key, value in (values or {}).items():
        if key in FIELD_KEYS:
            current[key] = str(value or "").strip()[:4000]
    with db.session() as s:
        row = s.get(Setting, SETTING_KEY)
        if row:
            row.value = current
        else:
            s.add(Setting(key=SETTING_KEY, value=current))
    return current


def _tokens(text: str) -> set[str]:
    return {t for t in re.split(r"[^a-z0-9]+", (text or "").lower()) if len(t) > 1}


def match_field(label: str, profile: dict) -> str | None:
    """Map a form label to a saved profile field with a filled value.

    Returns the profile key only when the match is clear; never guesses a
    value and never returns an empty field.
    """
    if not label:
        return None
    text = label.lower().strip().rstrip("*:").strip()
    best_key, best_score = None, 0
    want = _tokens(text)
    for field in FIELDS:
        key = field["key"]
        if not profile.get(key):
            continue
        aliases = [key.replace("_", " "), field["label"].lower(), *field["aliases"]]
        score = 0
        for alias in aliases:
            alias_low = alias.lower()
            if text == alias_low:
                score = max(score, 100)
            elif alias_low in text or text in alias_low:
                score = max(score, 60)
            score = max(score, len(want & _tokens(alias_low)) * 10)
        if score > best_score:
            best_key, best_score = key, score
    return best_key if best_score >= 20 else None


def fields_for_ui() -> list[dict]:
    return [{"key": f["key"], "label": f["label"], "type": f["type"]} for f in FIELDS]
