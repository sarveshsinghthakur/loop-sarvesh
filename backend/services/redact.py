"""Shared secret detection and redaction helpers for backend services and logs.

Used across memory_store, workflows, scheduling, tasks, and backup so plaintext
API keys, tokens, passwords, and private keys are never persisted in logs,
long-term memory, or backups.
"""
from __future__ import annotations

import re
from typing import Any

# Ordered from most specific to most generic.
SECRET_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("private_key", re.compile(r"-----BEGIN (?:RSA |EC |DSA |OPENSSH |PGP |ENCRYPTED )?PRIVATE KEY-----[\s\S]*?(?:-----END [A-Z ]+PRIVATE KEY-----|$)")),
    ("aws_access_key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("github_token", re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}\b|\bgithub_pat_[A-Za-z0-9_]{20,}\b")),
    ("slack_token", re.compile(r"\bxox[baprs]-[A-Za-z0-9\-]{10,}\b")),
    ("google_api_key", re.compile(r"\bAIza[0-9A-Za-z_\-]{30,}\b")),
    ("stripe_key", re.compile(r"\b(?:sk|rk)_(?:live|test)_[A-Za-z0-9]{16,}\b")),
    ("openai_key", re.compile(r"\bsk-(?:proj-)?[A-Za-z0-9_\-]{20,}\b")),
    ("anthropic_key", re.compile(r"\bsk-ant-[A-Za-z0-9_\-]{20,}\b")),
    ("composio_key", re.compile(r"\bck_[A-Za-z0-9_\-]{16,}\b")),
    ("bearer_token", re.compile(r"(?i)\bBearer\s+[A-Za-z0-9\-_\.=]{20,}")),
    ("jwt", re.compile(r"\beyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\b")),
    ("kv_secret", re.compile(r"(?i)\b(api[_-]?key|apikey|secret[_-]?key|access[_-]?token|auth[_-]?token|password|passwd|pwd)\s*[:=]\s*['\"]?[^\s'\",;]{8,}['\"]?")),
)

REDACTED = "[REDACTED]"

# Field names whose values must always be stripped/masked when sanitizing dicts.
SENSITIVE_KEYS: frozenset[str] = frozenset({
    "api_key",
    "apikey",
    "secret",
    "secret_key",
    "client_secret",
    "access_token",
    "refresh_token",
    "auth_token",
    "token",
    "password",
    "passwd",
    "pwd",
    "authorization",
    "x-api-key",
    "x-consumer-api-key",
    "context7_api_key",
    "private_key",
    "bearer",
})


def contains_secret(text: str) -> str | None:
    """Return the matched secret kind if ``text`` appears to contain a secret, else None."""
    if not text:
        return None
    for name, pat in SECRET_PATTERNS:
        if pat.search(text):
            return name
    return None


def redact_text(text: str, replacement: str = REDACTED) -> str:
    """Replace any recognizable secret patterns inside ``text``."""
    if not text:
        return text
    out = text
    for name, pat in SECRET_PATTERNS:
        if name == "kv_secret":
            out = pat.sub(lambda m: f"{m.group(1)}={replacement}", out)
        elif name == "bearer_token":
            out = pat.sub(f"Bearer {replacement}", out)
        else:
            out = pat.sub(replacement, out)
    return out


def redact_data(value: Any, *, _depth: int = 0) -> Any:
    """Recursively redact secrets in dicts/lists/strings (bounded depth)."""
    if _depth > 12:
        return value
    if isinstance(value, str):
        return redact_text(value)
    if isinstance(value, dict):
        cleaned: dict[Any, Any] = {}
        for k, v in value.items():
            kl = str(k).lower().strip()
            if kl in SENSITIVE_KEYS and v not in (None, "", False):
                cleaned[k] = REDACTED
            else:
                cleaned[k] = redact_data(v, _depth=_depth + 1)
        return cleaned
    if isinstance(value, list):
        return [redact_data(v, _depth=_depth + 1) for v in value]
    if isinstance(value, tuple):
        return tuple(redact_data(v, _depth=_depth + 1) for v in value)
    return value
