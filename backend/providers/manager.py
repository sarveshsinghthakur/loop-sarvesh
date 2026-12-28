"""Provider manager: CRUD + connection testing + chat dispatch.

API keys live in the SecretVault under key `provider:{id}`. The DB stores only
a `secret_ref` pointer. The manager injects the key at call time.
"""
from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import AsyncIterator

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.core.errors import NotConfigured, ProviderError, ProviderUnavailable
from backend.core.logging import get_logger
from backend.core.secrets import SecretVault, get_vault
from backend.database.db import Database
from backend.database.models import Provider
from backend.providers.adapters import (
    ChatChunk,
    ChatResult,
    OllamaAdapter,
    get_adapter_class,
    make_adapter,
    redact_secret,
)
from backend.providers.catalog import get_model_capabilities, load_catalog
from backend.schemas import ProviderCreate, ProviderOut, ProviderUpdate
from backend.services.redact import REDACTED, SENSITIVE_KEYS

log = get_logger("providers")

_SENSITIVE_HEADER_TOKENS = ("auth", "key", "token", "secret", "pass", "cookie")


# Sensible default models per provider kind, used only when a provider is
# created without an explicit default model. Kept in sync with catalog.json.
_FALLBACK_MODELS: dict[str, str] = {
    "openai": "gpt-4o-mini",
    "anthropic": "claude-3-5-haiku-20241022",
    "gemini": "gemini-1.5-pro",
    "openrouter": "openai/gpt-4o",
    "groq": "llama-3.3-70b-versatile",
    "together": "meta-llama/Llama-3-70b-chat-hf",
    "fireworks": "accounts/fireworks/models/llama-v3p1-70b-instruct",
    "deepseek": "deepseek-chat",
    "mistral": "mistral-large-latest",
    "ollama": "llama3.2",
}


def _is_sensitive_header(name: str) -> bool:
    low = str(name or "").lower().strip()
    return low in SENSITIVE_KEYS or any(tok in low for tok in _SENSITIVE_HEADER_TOKENS)


def _mask_headers(headers: dict | None) -> dict[str, str]:
    out: dict[str, str] = {}
    for k, v in (headers or {}).items():
        out[str(k)] = REDACTED if _is_sensitive_header(str(k)) and v else str(v)
    return out


def _validate_base_url(base_url: str, *, allow_empty: bool = False) -> str:
    url = (base_url or "").strip()
    if not url:
        if allow_empty:
            return ""
        raise ProviderError("base_url is required")
    if not url.startswith(("http://", "https://")):
        raise ProviderError("base_url must start with http:// or https://")
    return url.rstrip("/")


def _catalog_default_model(kind: str) -> str:
    """Return the first catalog model for a provider kind, or ''."""
    try:
        for m in load_catalog().get("models", []):
            if m.get("kind") == kind and m.get("id"):
                return m["id"]
    except Exception:
        pass
    return ""


def _fallback_model_for(kind: str) -> str:
    return _FALLBACK_MODELS.get(kind, "") or _catalog_default_model(kind)


@dataclass(frozen=True)
class _ResolvedProvider:
    id: str
    name: str
    kind: str
    base_url: str
    auth_method: str
    auth_header: str
    default_model: str
    fallback_model: str
    headers: dict[str, str]
    timeout_s: int
    temperature: float
    max_tokens: int
    is_local: bool
    enabled: bool


def _snapshot(p: Provider) -> _ResolvedProvider:
    return _ResolvedProvider(
        id=p.id,
        name=p.name,
        kind=p.kind,
        base_url=p.base_url,
        auth_method=p.auth_method or "",
        auth_header=p.auth_header or "",
        default_model=p.default_model or "",
        fallback_model=p.fallback_model or "",
        headers=dict(p.headers or {}),
        timeout_s=int(p.timeout_s or 120),
        temperature=float(p.temperature if p.temperature is not None else 0.7),
        max_tokens=int(p.max_tokens or 4096),
        is_local=bool(p.is_local),
        enabled=bool(p.enabled),
    )


class ProviderManager:
    def __init__(self, db: Database, vault: SecretVault | None = None):
        self.db = db
        self.vault = vault or get_vault()

    # -- CRUD ---------------------------------------------------------------
    def _to_out(self, p: Provider) -> ProviderOut:
        return ProviderOut(
            id=p.id,
            name=p.name,
            kind=p.kind,
            base_url=p.base_url,
            auth_method=p.auth_method,
            auth_header=p.auth_header,
            api_format=p.api_format,
            default_model=p.default_model,
            fallback_model=p.fallback_model,
            headers=_mask_headers(p.headers),
            timeout_s=p.timeout_s,
            temperature=p.temperature,
            max_tokens=p.max_tokens,
            is_local=p.is_local,
            enabled=p.enabled,
            has_key=bool(self.vault.get(f"provider:{p.id}")),
            last_status=p.last_status,
            last_error=p.last_error,
            last_checked=p.last_checked.isoformat() if p.last_checked else None,
            created_at=p.created_at.isoformat() if p.created_at else None,
        )

    def list_providers(self) -> list[ProviderOut]:
        with self.db.session() as s:
            rows = s.execute(select(Provider).order_by(Provider.created_at)).scalars().all()
            return [self._to_out(p) for p in rows]

    def get_provider(self, provider_id: str) -> ProviderOut | None:
        with self.db.session() as s:
            p = s.get(Provider, provider_id)
            return self._to_out(p) if p else None

    def _get_row(self, s: Session, provider_id: str) -> Provider:
        p = s.get(Provider, provider_id)
        if not p:
            raise NotConfigured(f"Provider {provider_id} not found")
        return p

    def create_provider(self, data: ProviderCreate) -> ProviderOut:
        base_url = _validate_base_url(data.base_url)
        with self.db.session() as s:
            p = Provider(
                name=data.name.strip(),
                kind=data.kind.strip(),
                base_url=base_url,
                auth_method=data.auth_method,
                auth_header=(data.auth_header or "").strip(),
                api_format=data.api_format,
                default_model=(data.default_model or "").strip() or _fallback_model_for(data.kind),
                fallback_model=(data.fallback_model or "").strip(),
                headers=data.headers or {},
                timeout_s=data.timeout_s or 120,
                temperature=data.temperature if data.temperature is not None else 0.7,
                max_tokens=data.max_tokens or 4096,
                is_local=bool(data.is_local or data.kind == "ollama"),
                enabled=data.enabled if data.enabled is not None else True,
            )
            s.add(p)
            s.flush()
            if data.api_key:
                self.vault.set(f"provider:{p.id}", data.api_key)
                p.secret_ref = f"provider:{p.id}"
            out = self._to_out(p)
        log.info("provider created: %s (%s)", out.name, out.kind)
        return out

    def update_provider(self, provider_id: str, data: ProviderUpdate) -> ProviderOut:
        with self.db.session() as s:
            p = self._get_row(s, provider_id)
            for f in ("name", "kind", "base_url", "auth_method", "auth_header", "api_format", "default_model", "fallback_model", "timeout_s", "temperature", "max_tokens", "is_local", "enabled"):
                v = getattr(data, f, None)
                if v is not None:
                    if f == "base_url":
                        v = _validate_base_url(v)
                    elif isinstance(v, str):
                        v = v.strip()
                    setattr(p, f, v)
            if data.headers is not None:
                existing = dict(p.headers or {})
                merged: dict[str, str] = {}
                for k, v in data.headers.items():
                    ks = str(k)
                    # Preserve existing secret headers if the UI round-tripped the mask.
                    if _is_sensitive_header(ks) and str(v) in (REDACTED, "***") and ks in existing:
                        merged[ks] = existing[ks]
                    else:
                        merged[ks] = str(v)
                p.headers = merged
            if data.api_key is not None:
                if data.api_key == "":
                    self.vault.delete(f"provider:{p.id}")
                    p.secret_ref = ""
                else:
                    self.vault.set(f"provider:{p.id}", data.api_key)
                    p.secret_ref = f"provider:{p.id}"
            out = self._to_out(p)
        return out

    def delete_provider(self, provider_id: str) -> bool:
        with self.db.session() as s:
            p = self._get_row(s, provider_id)
            s.delete(p)
        self.vault.delete(f"provider:{provider_id}")
        return True

    # -- connection testing ------------------------------------------------
    async def test_connection(self, provider_id: str) -> dict:
        started = time.perf_counter()
        with self.db.session() as s:
            p = self._get_row(s, provider_id)
            snap = _snapshot(p)
            api_key = self.vault.get(f"provider:{p.id}") or ""
            requires_key = not snap.is_local and snap.kind != "ollama" and (snap.auth_method or "bearer") != "none"
            if requires_key and not api_key:
                error = f"Missing API key for {snap.name}. Add it under Settings → AI Models."
                p.last_status = "error"
                p.last_error = error
                p.last_checked = datetime.now(timezone.utc)
                return {"ok": False, "models": [], "error": error, "latency_ms": 0}
            if snap.auth_method == "custom-header" and not snap.auth_header:
                error = f"auth_header is required for {snap.name} when auth_method is 'custom-header'."
                p.last_status = "error"
                p.last_error = error
                p.last_checked = datetime.now(timezone.utc)
                return {"ok": False, "models": [], "error": error, "latency_ms": 0}

        timeout = min(snap.timeout_s, 5) if (snap.kind == "ollama" or snap.is_local) else min(snap.timeout_s, 30)
        adapter = make_adapter(snap.kind, snap.base_url, timeout, auth_method=snap.auth_method, auth_header=snap.auth_header)
        models: list[str] = []
        error = ""
        ok = False
        try:
            models = await adapter.list_models(api_key, snap.headers)
            ok = True
        except (ProviderError, ProviderUnavailable) as exc:
            error = redact_secret(str(exc), api_key)
        latency_ms = int((time.perf_counter() - started) * 1000)

        with self.db.session() as s:
            p = s.get(Provider, provider_id)
            if p:
                p.last_status = "ok" if ok else "error"
                p.last_error = error[:500]
                p.last_checked = datetime.now(timezone.utc)
        return {"ok": ok, "models": models, "error": error, "latency_ms": latency_ms}

    async def probe_ollama(self, base_url: str = "http://127.0.0.1:11434", timeout: float = 1.0) -> dict:
        """Fast reachability check for local Ollama without stalling online calls."""
        adapter = OllamaAdapter(base_url, timeout=max(1, int(timeout)))
        return await adapter.probe(timeout=timeout)

    async def list_models(self, provider_id: str) -> list[str]:
        with self.db.session() as s:
            p = self._get_row(s, provider_id)
            snap = _snapshot(p)
            api_key = self.vault.get(f"provider:{p.id}") or ""
        timeout = min(snap.timeout_s, 5) if (snap.kind == "ollama" or snap.is_local) else min(snap.timeout_s, 30)
        adapter = make_adapter(snap.kind, snap.base_url, timeout, auth_method=snap.auth_method, auth_header=snap.auth_header)
        return await adapter.list_models(api_key, snap.headers)

    # -- chat dispatch ------------------------------------------------------
    def provider_format(self, provider_id: str | None) -> str:
        """Wire format of the provider that would handle a request (no vault hit)."""
        try:
            with self.db.session() as s:
                if provider_id:
                    p = s.get(Provider, provider_id)
                else:
                    p = s.execute(select(Provider).where(Provider.enabled.is_(True)).order_by(Provider.created_at)).scalars().first()
                if not p:
                    return "openai"
                return getattr(get_adapter_class(p.kind), "api_format", "openai")
        except Exception:
            return "openai"

    def _resolve(self, provider_id: str | None) -> tuple[_ResolvedProvider, str, object]:
        with self.db.session() as s:
            if provider_id:
                p = self._get_row(s, provider_id)
                if not p.enabled:
                    raise NotConfigured(f"Provider {p.name} is disabled. Enable it under Settings → AI Models.")
            else:
                p = s.execute(select(Provider).where(Provider.enabled.is_(True)).order_by(Provider.created_at)).scalars().first()
                if not p:
                    raise NotConfigured("No AI provider configured. Add one under Settings → AI Models.")
            snap = _snapshot(p)
        api_key = self.vault.get(f"provider:{snap.id}") or ""
        adapter = make_adapter(snap.kind, snap.base_url, snap.timeout_s, auth_method=snap.auth_method, auth_header=snap.auth_header)
        return snap, api_key, adapter

    async def _resolve_model(self, p: _ResolvedProvider, api_key: str, adapter, model: str | None) -> str:
        """Pick the exact model to call: explicit → provider default → discovered.

        Never silently substitutes a different model when the caller supplied
        one explicitly.
        """
        explicit = (model or "").strip()
        if explicit:
            return explicit
        default = (p.default_model or "").strip()
        if default:
            return default
        # Ask the provider for its actual live model list if no default is set.
        try:
            models = await adapter.list_models(api_key, p.headers)
        except Exception:
            models = []
        if models:
            return models[0]
        raise NotConfigured(
            f"No model selected for provider {p.name}. Set a default model under Settings → AI Models."
        )

    async def chat(self, provider_id: str | None, model: str | None, messages: list[dict], *, temperature: float | None = None, max_tokens: int | None = None, tools: list | None = None) -> ChatResult:
        p, api_key, adapter = self._resolve(provider_id)
        used_model = await self._resolve_model(p, api_key, adapter, model)
        temp = temperature if temperature is not None else p.temperature
        mtok = max_tokens or p.max_tokens
        try:
            res = await adapter.chat(api_key, p.headers, used_model, messages, temperature=temp, max_tokens=mtok, tools=tools)
            res.provider_id = p.id
            if not res.model:
                res.model = used_model
            return res
        except ProviderUnavailable as exc:
            if p.fallback_model and p.fallback_model != used_model:
                log.warning("primary model %s failed (%s); trying configured fallback %s", used_model, redact_secret(str(exc), api_key), p.fallback_model)
                res = await adapter.chat(api_key, p.headers, p.fallback_model, messages, temperature=temp, max_tokens=mtok, tools=tools)
                res.provider_id = p.id
                res.fallback_used = True
                if not res.model:
                    res.model = p.fallback_model
                return res
            raise

    async def stream_chat(self, provider_id: str | None, model: str | None, messages: list[dict], *, temperature: float | None = None, max_tokens: int | None = None, tools: list | None = None) -> AsyncIterator[ChatChunk]:
        p, api_key, adapter = self._resolve(provider_id)
        used_model = await self._resolve_model(p, api_key, adapter, model)
        temp = temperature if temperature is not None else p.temperature
        mtok = max_tokens or p.max_tokens
        emitted = False
        try:
            async for chunk in adapter.stream_chat(api_key, p.headers, used_model, messages, temperature=temp, max_tokens=mtok, tools=tools):
                emitted = True
                yield chunk
        except ProviderUnavailable as exc:
            if not emitted and p.fallback_model and p.fallback_model != used_model:
                log.warning("primary stream model %s failed (%s); trying configured fallback %s", used_model, redact_secret(str(exc), api_key), p.fallback_model)
                async for chunk in adapter.stream_chat(api_key, p.headers, p.fallback_model, messages, temperature=temp, max_tokens=mtok, tools=tools):
                    yield chunk
                return
            raise

    # -- catalog & capabilities ---------------------------------------------
    @staticmethod
    def catalog() -> dict:
        return load_catalog()

    @staticmethod
    def model_capabilities(kind: str, model_id: str) -> dict:
        return get_model_capabilities(kind, model_id)
