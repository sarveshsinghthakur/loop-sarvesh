"""Chat session state shared by the CLI widgets.

Holds the active provider/model/agent, the current conversation, UI
preferences and a small cache of discovered provider models. Everything is
persisted in the ``settings`` table so the next launch restores the session —
and so the CLI and GUI read the same provider configuration.
"""
from __future__ import annotations

import time
from datetime import datetime, timezone
from typing import Any

from backend.core.errors import NotConfigured
from backend.core.logging import get_logger
from backend.providers.adapters import make_adapter
from backend.providers.catalog import load_catalog
from backend.schemas import ProviderOut, ProviderUpdate

log = get_logger("cli.session")

STATE_KEY = "cli_state"

DEFAULT_STATE: dict[str, Any] = {
    "theme": "dark",
    "compact": False,
    "sidebar": True,
    "provider_id": "",
    "model": "",
    "agent": "assistant",
    "conversation_id": "",
    "discovered": {},
    "added": {},
    "history": [],
}


class ChatSession:
    """Provider/model aware chat state with persistence."""

    def __init__(self, svc) -> None:
        self.svc = svc
        self.state: dict[str, Any] = dict(DEFAULT_STATE)
        self._cache_ts: float = 0.0
        self._cache_providers: list[ProviderOut] | None = None
        self._cache_selection: dict[str, Any] | None = None
        self.load()

    def invalidate_cache(self) -> None:
        self._cache_ts = 0.0
        self._cache_providers = None
        self._cache_selection = None

    def _cached_selection(self) -> dict[str, Any]:
        now = time.monotonic()
        if self._cache_selection is not None and (now - self._cache_ts) < 0.75:
            return self._cache_selection
        from backend.services.selection import resolve_selection

        sel = resolve_selection(self.svc.db, self.svc.providers)
        self._cache_selection = sel
        self._cache_ts = now
        return sel

    # ------------------------------------------------------------ persistence
    def load(self) -> None:
        from backend.database.models import Setting

        try:
            with self.svc.db.session() as s:
                row = s.get(Setting, STATE_KEY)
                stored = dict(row.value) if row and isinstance(row.value, dict) else {}
        except Exception:  # noqa: BLE001 - state is best-effort
            stored = {}
        state = dict(DEFAULT_STATE)
        state.update(stored)
        if not isinstance(state.get("discovered"), dict):
            state["discovered"] = {}
        if not isinstance(state.get("added"), dict):
            state["added"] = {}
        if not isinstance(state.get("history"), list):
            state["history"] = []
        self.state = state

    def save(self) -> None:
        from backend.database.models import Setting

        try:
            with self.svc.db.session() as s:
                row = s.get(Setting, STATE_KEY)
                if row:
                    row.value = dict(self.state)
                else:
                    s.add(Setting(key=STATE_KEY, value=dict(self.state)))
                s.flush()
        except Exception as exc:  # noqa: BLE001
            log.warning("could not persist CLI state: %s", exc)

    # ------------------------------------------------------------ preferences
    @property
    def theme(self) -> str:
        return "light" if self.state.get("theme") == "light" else "dark"

    def set_theme(self, name: str) -> str:
        self.state["theme"] = "light" if name == "light" else "dark"
        self.save()
        return self.theme

    @property
    def compact(self) -> bool:
        return bool(self.state.get("compact"))

    def toggle_compact(self) -> bool:
        self.state["compact"] = not self.compact
        self.save()
        return self.compact

    @property
    def sidebar(self) -> bool:
        return bool(self.state.get("sidebar", True))

    def toggle_sidebar(self) -> bool:
        self.state["sidebar"] = not self.sidebar
        self.save()
        return self.sidebar

    @property
    def agent(self) -> str:
        return self.state.get("agent") or "assistant"

    def set_agent(self, name: str) -> None:
        self.state["agent"] = name
        self.save()

    # ------------------------------------------------------------ context
    def context_limit(self) -> int:
        """Best-effort context window for the active model, from the catalog."""
        model = (self.active_model() or "").strip().lower()
        provider = self.active_provider()
        kind = provider.kind if provider else ""
        if not model:
            return 0
        for entry in self.catalog_models(kind):
            if str(entry.get("id", "")).strip().lower() == model:
                try:
                    return int(entry.get("context") or 0)
                except (TypeError, ValueError):
                    return 0
        # Search every catalog entry if the provider kind does not match.
        try:
            for entry in load_catalog().get("models", []):
                if str(entry.get("id", "")).strip().lower() == model:
                    try:
                        return int(entry.get("context") or 0)
                    except (TypeError, ValueError):
                        return 0
        except Exception:  # noqa: BLE001
            pass
        return 0

    def context_usage(self) -> dict[str, Any]:
        """Rough token estimate for the current conversation."""
        messages = self.messages() if self.conversation_id else []
        chars = sum(len(m.get("content") or "") for m in messages)
        tokens = chars // 4 if chars else 0
        limit = self.context_limit()
        pct = int(min(100, round(tokens * 100 / limit))) if limit else 0
        return {
            "messages": len(messages),
            "chars": chars,
            "tokens": tokens,
            "limit": limit,
            "pct": pct,
        }

    # ------------------------------------------------------------ providers
    def providers(self) -> list[ProviderOut]:
        now = time.monotonic()
        if self._cache_providers is not None and (now - self._cache_ts) < 0.75:
            return self._cache_providers
        try:
            items = self.svc.providers.list_providers()
            self._cache_providers = items
            self._cache_ts = now
            return items
        except Exception:  # noqa: BLE001
            return []

    def enabled_providers(self) -> list[ProviderOut]:
        return [p for p in self.providers() if getattr(p, "enabled", True)]

    def active_provider(self) -> ProviderOut | None:
        """The provider from the shared selection (same state the GUI and engine read)."""
        sel = self._cached_selection()
        if sel.get("configured") and sel.get("provider_id"):
            for p in self.providers():
                if p.id == sel["provider_id"] and getattr(p, "enabled", True):
                    return p
        stored = self.state.get("provider_id") or ""
        if stored:
            for p in self.providers():
                if p.id == stored and getattr(p, "enabled", True):
                    return p
        enabled = self.enabled_providers()
        return enabled[0] if enabled else None

    def active_model(self) -> str:
        provider = self.active_provider()
        if not provider:
            return ""
        sel = self._cached_selection()
        if sel.get("provider_id") == provider.id and (sel.get("model") or "").strip():
            return (sel.get("model") or "").strip()
        stored = (self.state.get("model") or "").strip()
        if stored and self.state.get("provider_id") == provider.id:
            return stored
        return provider.default_model or self._fallback_model(provider.kind)

    @staticmethod
    def _fallback_model(kind: str) -> str:
        from backend.providers.manager import _fallback_model_for

        return _fallback_model_for(kind)

    def resolve(self) -> tuple[str, str]:
        """Return (provider_id, model) for the next request."""
        provider = self.active_provider()
        if not provider:
            raise NotConfigured("No AI provider configured. Run /provider to add one.")
        model = self.active_model()
        if not model:
            raise NotConfigured(
                f"No model selected for {provider.name}. Run /model to choose one."
            )
        return provider.id, model

    def set_selection(self, provider_id: str, model: str) -> None:
        """Persist the active provider/model in the shared selection and provider default."""
        from backend.services.selection import set_selection as _persist

        provider = next((p for p in self.providers() if p.id == provider_id), None)
        if provider is None:
            raise NotConfigured(f"Provider {provider_id} not found.")
        model = (model or "").strip() or provider.default_model or self._fallback_model(provider.kind)
        self.state["provider_id"] = provider_id
        self.state["model"] = model
        if provider.default_model != model:
            try:
                self.svc.providers.update_provider(
                    provider_id, ProviderUpdate(default_model=model)
                )
            except Exception as exc:  # noqa: BLE001
                log.warning("could not persist provider default model: %s", exc)
        try:
            _persist(self.svc.db, self.svc.providers, provider_id=provider_id, model=model)
        except Exception as exc:  # noqa: BLE001
            log.warning("could not persist shared selection: %s", exc)
        self.remember_model(provider_id, model)
        self.invalidate_cache()
        self.save()

    # ------------------------------------------------------------ model lists
    def catalog_models(self, kind: str) -> list[dict]:
        try:
            models = load_catalog().get("models", [])
        except Exception:  # noqa: BLE001
            models = []
        return [m for m in models if m.get("kind") == kind]

    def model_choices(self, query: str = "") -> list[dict]:
        """Every model the user can actually select, with its provider.

        Sources, in priority order: the provider's configured default, the
        static catalog for that provider kind, models discovered earlier from
        the live provider, and the currently active model.
        """
        choices: list[dict] = []
        seen: set[tuple[str, str]] = set()
        active_provider = self.active_provider()
        active_model = self.active_model()

        def add(provider: ProviderOut, model: str, source: str) -> None:
            model = (model or "").strip()
            if not model or (provider.id, model) in seen:
                return
            seen.add((provider.id, model))
            choices.append(
                {
                    "provider_id": provider.id,
                    "provider": provider.name,
                    "kind": provider.kind,
                    "model": model,
                    "source": source,
                    "active": bool(
                        active_provider
                        and provider.id == active_provider.id
                        and model == active_model
                    ),
                }
            )

        for provider in self.enabled_providers():
            add(provider, provider.default_model, "default")
            for entry in self.catalog_models(provider.kind):
                add(provider, entry.get("id", ""), "catalog")
            for model in (self.state.get("added") or {}).get(provider.id, []) or []:
                add(provider, model, "added")
            for model in (self.state.get("discovered") or {}).get(provider.id, []) or []:
                add(provider, model, "discovered")
            if active_provider and provider.id == active_provider.id:
                add(provider, active_model, "active")

        if query:
            needle = query.lower()
            choices = [
                c
                for c in choices
                if needle in c["model"].lower()
                or needle in c["provider"].lower()
                or needle in c["kind"].lower()
            ]

        provider_order = {p.id: i for i, p in enumerate(self.enabled_providers())}
        choices.sort(key=lambda c: (provider_order.get(c["provider_id"], 99), not c["active"], c["model"]))
        return choices

    def remember_discovered(self, provider_id: str, models: list[str]) -> None:
        self.state.setdefault("discovered", {})[provider_id] = list(models)
        self.save()

    def remember_model(self, provider_id: str, model: str) -> None:
        """Keep a user-added model (and the previous default) in the picker list.

        Providers only store one ``default_model``, so without this a custom
        model would vanish from ``/model`` as soon as another one is added.
        """
        model = (model or "").strip()
        if not model:
            return
        added = self.state.setdefault("added", {})
        items = [m for m in (added.get(provider_id) or []) if isinstance(m, str)]
        previous = next(
            (p.default_model for p in self.providers() if p.id == provider_id),
            "",
        )
        for candidate in (previous, model):
            candidate = (candidate or "").strip()
            if candidate and candidate not in items:
                items.append(candidate)
        added[provider_id] = items[-50:]
        self.save()

    def adapter_for(self, provider: ProviderOut):
        """The adapter that will actually handle requests for this provider."""
        return make_adapter(provider.kind, provider.base_url, provider.timeout_s)

    # ------------------------------------------------------------ conversations
    @property
    def conversation_id(self) -> str | None:
        return self.state.get("conversation_id") or None

    def set_conversation(self, conversation_id: str | None) -> None:
        self.state["conversation_id"] = conversation_id or ""
        self.save()

    def new_conversation(self) -> None:
        self.set_conversation(None)

    def messages(self, conversation_id: str | None = None) -> list[dict]:
        from sqlalchemy import select

        from backend.database.models import Message

        conv_id = conversation_id or self.conversation_id
        if not conv_id:
            return []
        try:
            with self.svc.db.session() as s:
                rows = (
                    s.execute(
                        select(Message)
                        .where(Message.conversation_id == conv_id)
                        .order_by(Message.created_at)
                    )
                    .scalars()
                    .all()
                )
                return [
                    {
                        "id": m.id,
                        "role": m.role,
                        "content": m.content or "",
                        "model": m.model or "",
                        "created_at": m.created_at,
                    }
                    for m in rows
                ]
        except Exception:  # noqa: BLE001
            return []

    def history(self, limit: int = 40) -> list[dict]:
        from sqlalchemy import select

        from backend.database.models import Conversation

        try:
            with self.svc.db.session() as s:
                rows = (
                    s.execute(
                        select(Conversation)
                        .order_by(Conversation.updated_at.desc())
                        .limit(limit)
                    )
                    .scalars()
                    .all()
                )
                return [
                    {
                        "id": c.id,
                        "title": c.title or "Untitled",
                        "agent": c.agent or "assistant",
                        "model": c.model or "",
                        "updated_at": c.updated_at,
                    }
                    for c in rows
                ]
        except Exception:  # noqa: BLE001
            return []

    def conversation_title(self) -> str:
        conv_id = self.conversation_id
        if not conv_id:
            return "new session"
        from sqlalchemy import select

        from backend.database.models import Conversation

        try:
            with self.svc.db.session() as s:
                conv = s.get(Conversation, conv_id)
                return (conv.title if conv else "session") or "session"
        except Exception:  # noqa: BLE001
            return "session"

    # ------------------------------------------------------------ prompt history
    def push_history(self, text: str) -> None:
        text = text.strip()
        if not text:
            return
        items = [t for t in self.state.get("history", []) if t != text]
        items.append(text)
        self.state["history"] = items[-100:]
        self.save()


def relative_time(value: datetime | str | None) -> str:
    if not value:
        return ""
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value)
        except ValueError:
            return ""
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    delta = datetime.now(timezone.utc) - value
    seconds = int(delta.total_seconds())
    if seconds < 60:
        return "just now"
    if seconds < 3600:
        return f"{seconds // 60}m ago"
    if seconds < 86400:
        return f"{seconds // 3600}h ago"
    return f"{seconds // 86400}d ago"
