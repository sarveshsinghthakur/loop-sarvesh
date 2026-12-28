"""Core modal screens: model picker, provider manager, add provider, approval."""
from __future__ import annotations

import json
from typing import Any

from rich.markup import escape
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Button, Input, OptionList, Select, Static
from textual.widgets.option_list import Option

from backend.providers.catalog import load_catalog
from backend.schemas import ProviderCreate, ProviderUpdate
from backend.services.quick import default_name, detect_provider, pick_model

LOCAL_PRESETS: dict[str, dict] = {
    "lmstudio": {
        "name": "LM Studio (local)",
        "kind": "lmstudio",
        "base_url": "http://localhost:1234/v1",
        "auth_method": "none",
        "api_format": "openai",
        "is_local": True,
        "default_model": "",
    },
    "vllm": {
        "name": "vLLM (local)",
        "kind": "openai_compatible",
        "base_url": "http://localhost:8000/v1",
        "auth_method": "none",
        "api_format": "openai",
        "is_local": True,
        "default_model": "",
    },
}


def provider_presets() -> dict[str, dict]:
    """kind -> preset, built from the shared catalog plus local/custom presets."""
    presets: dict[str, dict] = {}
    try:
        for p in load_catalog().get("providers", []):
            kind = p.get("kind") or ""
            if kind:
                presets[kind] = dict(p)
    except Exception:  # noqa: BLE001
        pass
    presets.update(LOCAL_PRESETS)
    return presets


def preset_model(kind: str) -> str:
    try:
        for m in load_catalog().get("models", []):
            if m.get("kind") == kind and m.get("id"):
                return m["id"]
    except Exception:  # noqa: BLE001
        pass
    from backend.providers.manager import _fallback_model_for

    return _fallback_model_for(kind) or ""


class BaseModal(ModalScreen[Any]):
    """Shared modal chrome: title, scrollable body, actions, hint."""

    title_text: str = "LOOP"
    subtitle_text: str = ""
    hint_text: str = "esc close"
    wide: bool = False
    BINDINGS = [Binding("escape", "close", "Close", show=False)]

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)

    def compose(self) -> ComposeResult:
        with Vertical(id="modal", classes="wide" if self.wide else ""):
            yield Static(escape(self.title_text), id="modal-title", markup=False)
            if self.subtitle_text:
                yield Static(self.subtitle_text, id="modal-sub", markup=False)
            with VerticalScroll(id="modal-body"):
                yield from self.body()
            with Horizontal(id="modal-actions"):
                for label, ident, style in self.buttons():
                    yield Button(label, id=ident, classes=style)
            yield Static(self.hint_text, id="modal-hint", markup=False)

    def body(self) -> ComposeResult:
        yield from ()

    def buttons(self) -> list[tuple[str, str, str]]:
        return [("Close", "close", "")]

    def on_mount(self) -> None:
        self.call_after_refresh(self.focus_default)

    def focus_default(self) -> None:
        for widget in self.query(Input):
            widget.focus()
            return
        options = self.query(OptionList)
        if options:
            options.first().focus()
            return
        buttons = self.query(Button)
        if buttons:
            buttons.first().focus()

    def action_close(self) -> None:
        self.dismiss(None)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id and event.button.id != "close":
            handler = getattr(self, f"on_{event.button.id}", None)
            if handler:
                handler()
                return
        if event.button.id == "close":
            self.dismiss(None)


class ConfirmModal(BaseModal):
    BINDINGS = [
        Binding("escape", "close", "Cancel", show=False),
        Binding("n", "close", "Cancel", show=False),
        Binding("y", "confirm", "Confirm", show=False),
    ]

    def __init__(self, title: str, message: str, confirm_label: str = "Confirm", danger: bool = False) -> None:
        super().__init__()
        self.title_text = title
        self.subtitle_text = message
        self._confirm_label = confirm_label
        self._danger = danger
        self.hint_text = "y confirm   n / esc cancel"

    def buttons(self) -> list[tuple[str, str, str]]:
        return [("Cancel", "close", ""), (self._confirm_label, "confirm", "danger" if self._danger else "primary")]

    def on_confirm(self) -> None:
        self.dismiss(True)

    def action_confirm(self) -> None:
        self.dismiss(True)


class ApprovalModal(BaseModal):
    """Human approval gate for tools the agent may not run on its own."""

    BINDINGS = [
        Binding("escape", "decline", "Decline", show=False),
        Binding("n", "decline", "Decline", show=False),
        Binding("y", "approve", "Approve", show=False),
    ]

    def __init__(self, proposal: list[dict]) -> None:
        super().__init__()
        self.proposal = proposal or []
        self.title_text = "Approval required"
        self.subtitle_text = "LOOP wants to run the following action(s). Nothing runs until you approve."
        self.hint_text = "y approve   n / esc decline"

    def body(self) -> ComposeResult:
        for item in self.proposal:
            tool = item.get("tool", "tool")
            desc = item.get("description", "")
            args = json.dumps(item.get("args", {}), indent=2, default=str)
            if len(args) > 600:
                args = args[:600] + "\n…"
            yield Static(
                f"[$warning b]⚙ {escape(tool)}[/]\n[dim]{escape(desc)}[/dim]\n[dim]{escape(args)}[/dim]",
                classes="kv",
                markup=True,
            )

    def buttons(self) -> list[tuple[str, str, str]]:
        return [("Decline", "decline", "danger"), ("Approve", "approve", "primary")]

    def on_approve(self) -> None:
        self.dismiss(True)

    def on_decline(self) -> None:
        self.dismiss(False)

    def action_approve(self) -> None:
        self.dismiss(True)

    def action_decline(self) -> None:
        self.dismiss(False)


class ModelPicker(BaseModal):
    """Searchable, provider-aware model selector.

    Keyboard model: type to filter, ↑/↓ move the highlight (they work even
    while the search box has focus), Enter switches to the highlighted model.
    An exact model name typed in the box always wins; a name that matches
    nothing becomes a custom model id on the active provider.
    """

    wide = True

    BINDINGS = [
        Binding("escape", "close", "Close", show=False),
        Binding("up", "cursor_up", "Up", show=False),
        Binding("down", "cursor_down", "Down", show=False),
    ]

    def __init__(self, session, initial_query: str = "") -> None:
        super().__init__()
        self.session = session
        self.initial_query = initial_query
        self.title_text = "Switch model"
        self.subtitle_text = "Type to filter, use ↑/↓ to pick a model and press Enter. Switching a model switches its provider, endpoint, auth and wire format together."
        self.hint_text = "type to filter · ↑↓ move · enter switch · tab list · ctrl+enter add model"
        self._choices: list[dict] = []
        self._search = Input(placeholder="Search or type a model id, e.g. gpt-4o, claude-sonnet-4-5…", id="model-search", value=initial_query)
        self._list = OptionList(id="model-list")
        self._status = Static("", id="modal-status")

    def body(self) -> ComposeResult:
        yield self._search
        yield self._list
        yield self._status

    def buttons(self) -> list[tuple[str, str, str]]:
        return [
            ("Add model", "add_model", ""),
            ("Refresh models", "refresh", ""),
            ("Use selected", "use", "primary"),
            ("Close", "close", ""),
        ]

    def on_mount(self) -> None:
        self._populate(self.initial_query)
        self.call_after_refresh(self.focus_default)

    def focus_default(self) -> None:
        self._search.focus()

    # ── keys ──
    def action_cursor_up(self) -> None:
        self._move(-1)

    def action_cursor_down(self) -> None:
        self._move(1)

    def _move(self, delta: int) -> None:
        if not self._choices:
            return
        current = self._list.highlighted if self._list.highlighted is not None else 0
        self._list.highlighted = max(0, min(len(self._choices) - 1, current + delta))

    # ── data ──
    def _label(self, c: dict) -> str:
        mark = "[$primary]●[/]" if c["active"] else "[$loop-faint]○[/]"
        src = f" [dim]{c['source']}[/dim]" if c["source"] not in ("catalog", "added") else ""
        return f"{mark} [b]{escape(c['provider'])}[/b] [dim]{escape(c['kind'])}[/dim] · {escape(c['model'])}{src}"

    def _populate(self, query: str) -> None:
        self._choices = self.session.model_choices(query)
        self._list.clear_options()
        if not self._choices:
            self._list.add_option(Option("[dim]No configured model matches.[/dim]", id="none", disabled=True))
            tip = "[dim]Press Enter to use this name as a model id on the active provider, or clear the search.[/dim]"
            if not self.session.active_provider():
                tip = "[dim]No provider configured yet — use /provider add first.[/dim]"
            self._status.update(tip)
            return
        for choice in self._choices:
            self._list.add_option(
                Option(self._label(choice), id=f"{choice['provider_id']}::{choice['model']}")
            )
        # Prefer an exact model match for the typed query so `gpt-4o` + Enter
        # does not land on `gpt-4o-mini`.
        needle = query.strip().lower()
        highlight = 0
        if needle:
            for i, choice in enumerate(self._choices):
                if choice["model"].lower() == needle:
                    highlight = i
                    break
        self._list.highlighted = highlight
        self._status.update(
            f"[dim]{len(self._choices)} model(s) · active: {escape(self.session.active_model() or 'none')}[/dim]"
        )

    def on_input_changed(self, event: Input.Changed) -> None:
        if event.input.id == "model-search":
            self._populate(event.value)

    def on_input_submitted(self, event: Input.Submitted) -> None:
        if event.input.id == "model-search":
            self._submit()

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        self._pick(event.option.id or "")

    def _submit(self) -> None:
        if self._choices:
            self._choose_highlighted()
            return
        typed = self._search.value.strip()
        provider = self.session.active_provider()
        if typed and provider is not None:
            self.dismiss({"provider_id": provider.id, "model": typed})
            return
        self._choose_highlighted()

    def _choose_highlighted(self) -> None:
        idx = self._list.highlighted
        if idx is None or not self._choices or idx >= len(self._choices):
            return
        c = self._choices[idx]
        self._pick(f"{c['provider_id']}::{c['model']}")

    def _pick(self, option_id: str) -> None:
        if not option_id or option_id == "none" or "::" not in option_id:
            return
        provider_id, model = option_id.split("::", 1)
        self.dismiss({"provider_id": provider_id, "model": model})

    def on_use(self) -> None:
        self._submit()

    def on_add_model(self) -> None:
        idx = self._list.highlighted
        provider_id = ""
        if idx is not None and self._choices and 0 <= idx < len(self._choices):
            provider_id = self._choices[idx]["provider_id"]
        self.dismiss({"action": "add-model", "provider_id": provider_id})

    def on_refresh(self) -> None:
        self._status.update("[dim]Asking providers for their model lists…[/dim]")
        self.run_worker(self._refresh_models(), exclusive=True, group="models")

    async def _refresh_models(self) -> None:
        refreshed = 0
        errors = 0
        for provider in self.session.enabled_providers():
            try:
                models = await self.session.svc.providers.list_models(provider.id)
                self.session.remember_discovered(provider.id, models)
                refreshed += 1
            except Exception:  # noqa: BLE001
                errors += 1
        self._populate(self._search.value)
        note = f"[dim]refreshed {refreshed} provider(s)"
        if errors:
            note += f", {errors} unreachable"
        self._status.update(note + "[/dim]")


class ProviderManager(BaseModal):
    """List, test, add and remove AI providers."""

    wide = True

    def __init__(self, session) -> None:
        super().__init__()
        self.session = session
        self.title_text = "AI providers"
        self.subtitle_text = "Enter tests a provider's connection. Adding a provider is real: base URL + API key + wire format are stored and used for requests."
        self.hint_text = "↑↓ move   enter test   controls: add / delete"
        self._list = OptionList(id="provider-list")
        self._status = Static("", id="modal-status")
        self._providers = []

    def body(self) -> ComposeResult:
        yield self._list
        yield self._status

    def buttons(self) -> list[tuple[str, str, str]]:
        return [
            ("Add provider", "add", "primary"),
            ("Add model", "add_model", ""),
            ("Test", "test", ""),
            ("Delete", "delete", "danger"),
            ("Close", "close", ""),
        ]

    def on_mount(self) -> None:
        self._reload()

    def _reload(self) -> None:
        self._providers = self.session.providers()
        self._list.clear_options()
        if not self._providers:
            self._list.add_option(Option("[dim]No providers configured yet. Use Add provider.[/dim]", id="none", disabled=True))
            self._status.update("[dim]Tip: add OpenAI, Gemini, Anthropic, OpenRouter, Groq, Mistral, DeepSeek, Together, Ollama or any OpenAI-compatible endpoint.[/dim]")
            return
        for p in self._providers:
            self._list.add_option(Option(self._label(p), id=p.id))
        self._list.highlighted = 0
        self._status.update(f"[dim]{len(self._providers)} provider(s) · active: {escape(self.session.active_provider().name if self.session.active_provider() else 'none')}[/dim]")

    def _label(self, p) -> str:
        key = "[$success]key ✓[/]" if p.has_key else "[$error]key —[/]"
        status_color = {"ok": "$success", "error": "$error"}.get(p.last_status, "$loop-dim")
        status = f"[{status_color}]{escape(p.last_status or 'unknown')}[/]"
        active = "● " if self.session.active_provider() and self.session.active_provider().id == p.id else "○ "
        return f"{active}[b]{escape(p.name)}[/b]  [dim]{escape(p.kind)} · {escape(p.api_format)}[/dim]  {key}  {status}\n   [dim]{escape(p.base_url)} · model: {escape(p.default_model or '—')}[/dim]"

    def _highlighted(self):
        idx = self._list.highlighted
        if idx is None or idx >= len(self._providers):
            return None
        return self._providers[idx]

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        self._test_selected()

    def on_test(self) -> None:
        self._test_selected()

    def on_add(self) -> None:
        self.dismiss({"action": "add"})

    def on_add_model(self) -> None:
        p = self._highlighted()
        self.dismiss({"action": "add-model", "provider_id": p.id if p else ""})

    def on_delete(self) -> None:
        p = self._highlighted()
        if not p:
            return
        def done(ok: bool | None) -> None:
            if ok:
                try:
                    self.session.svc.providers.delete_provider(p.id)
                    if self.session.state.get("provider_id") == p.id:
                        self.session.state["provider_id"] = ""
                        self.session.state["model"] = ""
                        self.session.save()
                    self._status.update(f"[$success]Deleted {escape(p.name)}.[/]")
                except Exception as exc:  # noqa: BLE001
                    self._status.update(f"[$error]Delete failed: {escape(str(exc))}[/]")
                self._reload()
        self.app.push_screen(
            ConfirmModal(f"Delete {p.name}?", "The provider and its stored API key are removed. This cannot be undone.", "Delete", danger=True),
            callback=done,
        )

    def _test_selected(self) -> None:
        p = self._highlighted()
        if not p:
            return
        self._status.update(f"[dim]Testing {escape(p.name)}…[/dim]")
        self.run_worker(self._test(p.id), exclusive=True, group="providers")

    async def _test(self, provider_id: str) -> None:
        try:
            result = await self.session.svc.providers.test_connection(provider_id)
        except Exception as exc:  # noqa: BLE001
            result = {"ok": False, "models": [], "error": str(exc)}
        self._reload()
        provider = next((p for p in self._providers if p.id == provider_id), None)
        name = provider.name if provider else provider_id
        if result.get("ok"):
            models = result.get("models") or []
            note = f"[$success]✓ {escape(name)} connected[/] [dim]({len(models)} models)[/dim]"
            if models:
                self.session.remember_discovered(provider_id, models)
                note += f"  [dim]e.g. {escape(', '.join(models[:3]))}[/dim]"
            self._status.update(note)
        else:
            self._status.update(f"[$error]✗ {escape(name)}[/] [dim]{escape(str(result.get('error') or 'no response'))}[/dim]")


class AddProvider(BaseModal):
    """Create a provider from a base URL, API key/auth method and wire format."""

    wide = True

    def __init__(self, session, kind: str = "") -> None:
        super().__init__()
        self.session = session
        self.presets = provider_presets()
        self._kinds = list(self.presets.keys())
        self.title_text = "Add AI provider"
        self.subtitle_text = "Paste a base URL and API key — the provider type, auth and models are detected automatically. Or pick a preset to prefill the endpoint."
        self.hint_text = "Base URL + key is enough · Fetch models fills the list · API keys go to the encrypted vault, never the database"
        self._name = Input(placeholder="Name (optional — derived from the URL)", id="f-name")
        self._kind = Select(
            [(f"{v.get('name', k)}", k) for k, v in self.presets.items()],
            prompt="Provider kind",
            id="f-kind",
            allow_blank=True,
        )
        self._base_url = Input(placeholder="https://api.example.com/v1", id="f-base-url")
        self._api_format = Select(
            [("auto (from kind)", "auto"), ("openai", "openai"), ("anthropic", "anthropic"), ("gemini", "gemini")],
            value="auto",
            allow_blank=False,
            id="f-format",
        )
        self._auth = Select(
            [("bearer — Authorization: Bearer <key>", "bearer"), ("x-api-key — Anthropic style", "x-api-key"), ("query-key — ?key=<key>", "query-key"), ("none — local / keyless", "none"), ("custom-header", "custom-header")],
            value="bearer",
            allow_blank=False,
            id="f-auth",
        )
        self._auth_header = Input(placeholder="header name, only for custom-header", id="f-auth-header")
        self._api_key = Input(placeholder="API key (leave empty for local/keyless)", password=True, id="f-key")
        self._model = Input(placeholder="model id — blank = fetch and pick one", id="f-model")
        self._models = OptionList(id="ap-models")
        self._models.display = False
        self._fetched: list[str] = []
        self._created_provider_id = ""
        self._status = Static("", id="modal-status")

    def body(self) -> ComposeResult:
        def field(label: str, widget) -> ComposeResult:
            with Vertical(classes="field"):
                yield Static(label, classes="label", markup=False)
                yield widget

        yield from field("Base URL", self._base_url)
        yield from field("API key / token", self._api_key)
        yield from field("Default model (optional — fetch or type)", self._model)
        yield self._models
        yield from field("Name (optional)", self._name)
        yield from field("Kind (optional — auto-detected)", self._kind)
        with Horizontal():
            with Vertical(classes="field"):
                yield Static("Wire format", classes="label", markup=False)
                yield self._api_format
            with Vertical(classes="field"):
                yield Static("Auth method", classes="label", markup=False)
                yield self._auth
        yield from field("Custom auth header (optional)", self._auth_header)
        yield self._status

    def buttons(self) -> list[tuple[str, str, str]]:
        return [
            ("Cancel", "close", ""),
            ("Fetch models", "fetch", ""),
            ("Save provider", "save", "primary"),
        ]

    def on_select_changed(self, event: Select.Changed) -> None:
        if event.select.id == "f-kind" and event.value not in (None, Select.BLANK):
            self._apply_preset(str(event.value))

    def on_input_submitted(self, event: Input.Submitted) -> None:
        """Enter in the API key field moves on; Enter in the model field saves."""
        if event.input.id in ("f-key", "f-auth-header"):
            self._model.focus()
        elif event.input.id == "f-model":
            self.on_save()

    def _apply_preset(self, kind: str) -> None:
        preset = self.presets.get(kind)
        if not preset:
            return
        self._base_url.value = preset.get("base_url", "")
        auth = preset.get("auth_method", "bearer")
        self._auth.value = auth if auth in ("bearer", "x-api-key", "query-key", "none", "custom-header") else "bearer"
        fmt = preset.get("api_format", "openai")
        self._api_format.value = fmt if fmt in ("openai", "anthropic", "gemini") else "auto"
        if not self._name.value.strip():
            self._name.value = preset.get("name", kind)
        if not self._model.value.strip():
            self._model.value = preset_model(kind)

    def _resolved_format(self, kind: str) -> str:
        fmt = self._api_format.value
        if fmt in ("openai", "anthropic", "gemini"):
            return str(fmt)
        if kind == "anthropic":
            return "anthropic"
        if kind == "gemini":
            return "gemini"
        return "openai"

    def _resolve_fields(self) -> dict | None:
        base_url = self._base_url.value.strip()
        if not base_url:
            self._status.update("[$error]Base URL is required.[/]")
            return None
        if not base_url.startswith(("http://", "https://")):
            self._status.update("[$error]Base URL must start with http:// or https://[/]")
            return None
        base_url = base_url.rstrip("/")
        explicit = self._kind.value if self._kind.value not in (None, Select.BLANK) else ""
        detected = detect_provider(base_url)
        kind = str(explicit) if explicit else detected["kind"]
        preset = self.presets.get(kind, {}) if explicit else {}
        if explicit:
            auth = str(self._auth.value) if self._auth.value not in (None, Select.BLANK) else "bearer"
            api_format = self._resolved_format(kind)
            name = self._name.value.strip() or preset.get("name") or default_name(base_url, "provider-")
            is_local = bool(preset.get("is_local", False))
        else:
            auth = detected["auth_method"]
            api_format = detected["api_format"]
            name = self._name.value.strip() or default_name(base_url, "provider-")
            is_local = kind in ("ollama", "lmstudio")
        if auth == "custom-header" and not self._auth_header.value.strip():
            self._status.update("[$error]Custom header name is required for custom-header auth.[/]")
            return None
        return {
            "name": name,
            "kind": kind,
            "base_url": base_url,
            "auth_method": auth,
            "api_format": api_format,
            "api_key": self._api_key.value or None,
            "default_model": self._model.value.strip(),
            "is_local": is_local,
        }

    def _ensure_provider(self):
        """Create the provider once (or reuse it after Fetch models)."""
        fields = self._resolve_fields()
        if fields is None:
            return None
        svc = self.session.svc.providers
        if self._created_provider_id:
            update = {"default_model": fields["default_model"]} if fields["default_model"] else {}
            if fields["api_key"]:
                update["api_key"] = fields["api_key"]
            if update:
                return svc.update_provider(self._created_provider_id, ProviderUpdate(**update))
            return svc.get_provider(self._created_provider_id)
        try:
            provider = svc.create_provider(
                ProviderCreate(
                    name=fields["name"],
                    kind=fields["kind"],
                    base_url=fields["base_url"],
                    auth_method=fields["auth_method"],
                    auth_header=self._auth_header.value.strip(),
                    api_format=fields["api_format"],
                    api_key=fields["api_key"],
                    default_model=fields["default_model"],
                    is_local=fields["is_local"],
                )
            )
        except Exception as exc:  # noqa: BLE001
            self._status.update(f"[$error]Could not create provider: {escape(str(exc))}[/]")
            return None
        self._created_provider_id = provider.id
        return provider

    def on_fetch(self) -> None:
        provider = self._ensure_provider()
        if provider is None:
            return
        self._status.update(f"[dim]Fetching models from {escape(provider.name)}…[/dim]")
        self.run_worker(self._fetch_models(provider), exclusive=True, group="provider-fetch")

    async def _fetch_models(self, provider) -> None:
        try:
            result = await self.session.svc.providers.test_connection(provider.id)
        except Exception as exc:  # noqa: BLE001
            result = {"ok": False, "models": [], "error": str(exc)}
        models = [str(m) for m in (result.get("models") or [])]
        if not result.get("ok") and not models:
            self._status.update(f"[$error]Fetch failed: {escape(str(result.get('error') or 'no response'))}[/]")
            return
        self._fetched = models
        self._models.clear_options()
        if models:
            self.session.remember_discovered(provider.id, models)
            for m in models[:200]:
                self._models.add_option(Option(m, id=m))
            self._models.display = True
            if not self._model.value.strip():
                self._model.value = pick_model(provider.kind, models)
            self._models.highlighted = next((i for i, m in enumerate(models) if m == self._model.value.strip()), 0)
            self._status.update(
                f"[$success]{len(models)} model(s) found[/] [dim]— ↑↓ pick one or press Save provider. Default: {escape(self._model.value.strip())}[/dim]"
            )
        else:
            self._status.update("[dim]Provider reachable, but it listed no models. Type a model id and press Save provider.[/dim]")

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        if event.option.id:
            self._model.value = str(event.option.id)

    def on_save(self) -> None:
        provider = self._ensure_provider()
        if provider is None:
            return
        model = self._model.value.strip()
        if not model and self._models.highlighted is not None and self._fetched:
            idx = self._models.highlighted
            if 0 <= idx < len(self._fetched):
                model = self._fetched[idx]
        if model and provider.default_model != model:
            try:
                provider = self.session.svc.providers.update_provider(provider.id, ProviderUpdate(default_model=model))
            except Exception as exc:  # noqa: BLE001
                self._status.update(f"[$error]Could not save model: {escape(str(exc))}[/]")
                return
        self.dismiss({"provider": provider, "model": provider.default_model or model})


class AddModel(BaseModal):
    """Add a model to an existing provider — only the model id is required.

    Predefined providers (OpenAI/ChatGPT, Anthropic/Claude, Gemini, …) already
    have their base URL, auth method and wire format, so adding a model needs
    just its id; the API key field is only there to fill a missing key. Custom
    providers were created with a base URL + key, so they only need the model.

    Deliberately simple: type the model id and press Enter. If several
    providers exist, ↑/↓ (or clicking the provider line) cycles between them —
    nothing is hidden behind a dropdown overlay and no digits are stolen from
    the API key field.
    """

    wide = True

    BINDINGS = [
        Binding("escape", "close", "Close", show=False),
        Binding("up", "prev_provider", "Previous provider", show=False),
        Binding("down", "next_provider", "Next provider", show=False),
    ]

    def __init__(self, session, provider_id: str = "", model: str = "") -> None:
        super().__init__()
        self.session = session
        self._providers = self.session.enabled_providers() or self.session.providers()
        self._index = 0
        for i, p in enumerate(self._providers):
            if p.id == provider_id:
                self._index = i
                break
        self.title_text = "Add model"
        self.subtitle_text = (
            "Type the model id and press Enter. Predefined providers already have their "
            "endpoint, auth and wire format — the new model is used right away."
        )
        self.hint_text = "↑↓ or click the provider to switch · enter saves · esc cancels"
        self._model = Input(
            value=model,
            placeholder="model id, e.g. gpt-4o, claude-sonnet-4-5, gemini-2.5-pro",
            id="am-model",
        )
        self._api_key = Input(placeholder="API key (only if this provider has none yet)", password=True, id="am-key")
        self._provider_line = Static("", id="am-provider", markup=True)
        self._hint = Static("", id="am-hint", classes="kv", markup=True)
        self._status = Static("", id="modal-status")

    def body(self) -> ComposeResult:
        def field(label: str, widget) -> ComposeResult:
            with Vertical(classes="field"):
                yield Static(label, classes="label", markup=False)
                yield widget

        yield Static("Provider", classes="label", markup=False)
        yield self._provider_line
        yield from field("Model id", self._model)
        yield from field("API key (optional)", self._api_key)
        yield self._hint
        yield self._status

    def buttons(self) -> list[tuple[str, str, str]]:
        return [
            ("Cancel", "close", ""),
            ("Connect provider", "connect", ""),
            ("Save model", "save", "primary"),
        ]

    def on_connect(self) -> None:
        self.dismiss({"action": "add-provider"})

    def on_mount(self) -> None:
        super().on_mount()
        self._sync()
        self.call_after_refresh(self._focus_model)

    def _focus_model(self) -> None:
        try:
            self._model.focus()
        except Exception:  # noqa: BLE001
            pass

    # ── provider selection ──
    def _current(self):
        if not self._providers:
            return None
        return self._providers[max(0, min(len(self._providers) - 1, self._index))]

    def _move(self, delta: int) -> None:
        if len(self._providers) < 2:
            return
        self._index = (self._index + delta) % len(self._providers)
        self._sync()

    def action_prev_provider(self) -> None:
        self._move(-1)

    def action_next_provider(self) -> None:
        self._move(1)

    def on_click(self, event) -> None:
        """Clicking the provider line cycles to the next provider."""
        try:
            if event.widget is self._provider_line:
                self._move(1)
        except Exception:  # noqa: BLE001
            pass

    def on_input_submitted(self, event: Input.Submitted) -> None:
        if event.input.id == "am-model":
            self.on_save()
        elif event.input.id == "am-key":
            self.on_save()

    def _sync(self) -> None:
        provider = self._current()
        if provider is None:
            self._provider_line.update("[$warning]No provider yet — add one first with /provider add.[/]")
            self._hint.update("")
            return
        rows = []
        for i, p in enumerate(self._providers):
            marker = "[$primary]●[/]" if i == self._index else "[dim]○[/]"
            rows.append(f"{marker} {escape(p.name)} [dim]({escape(p.kind)} · {escape(p.default_model or 'no model yet')})[/dim]")
        if len(self._providers) > 1:
            rows.append("[dim]↑↓ to choose a different provider[/dim]")
        self._provider_line.update("\n".join(rows))
        key_state = "[$success]key stored[/]" if provider.has_key else "[$warning]no key yet — paste one below[/]"
        self._hint.update(
            f"[dim]reuses[/dim] {escape(provider.base_url)}  [dim]· format[/dim] {escape(provider.api_format)}"
            f"  [dim]· auth[/dim] {escape(provider.auth_method)}  · {key_state}"
        )
        if not self._model.value.strip():
            suggestion = preset_model(provider.kind) or provider.default_model
            if suggestion:
                self._model.placeholder = f"model id, e.g. {suggestion}"

    def _provider_missing_key(self, provider) -> bool:
        return not provider.has_key and not provider.is_local and provider.auth_method != "none"

    def on_save(self) -> None:
        provider = self._current()
        if provider is None:
            self._status.update("[$error]Add a provider first with /provider add.[/]")
            return
        model = self._model.value.strip()
        if not model:
            self._status.update("[$error]Enter a model id.[/]")
            return
        key = self._api_key.value.strip()
        if self._provider_missing_key(provider) and not key:
            self._status.update(
                f"[$error]{escape(provider.name)} has no API key yet — paste the key below (or add it with /provider).[/]"
            )
            self._api_key.focus()
            return
        update = ProviderUpdate(default_model=model)
        if key:
            update.api_key = key
        try:
            self.session.svc.providers.update_provider(provider.id, update)
            self.session.set_selection(provider.id, model)
        except Exception as exc:  # noqa: BLE001
            self._status.update(f"[$error]Could not add model: {escape(str(exc))}[/]")
            return
        self.dismiss({"provider_id": provider.id, "model": model, "provider": provider.name, "key": key})
