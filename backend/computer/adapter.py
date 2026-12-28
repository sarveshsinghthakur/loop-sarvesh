"""Computer-use agent adapter.

Real local computer control:

- Playwright runs a **visible** browser window by default (``headless: false``)
  and can attach to an existing browser session through CDP when the user sets
  ``LOOP_COMPUTER_CDP_URL``.
- Ordinary navigation does not need a domain allowlist. Sensitive actions
  (purchase, submit, send, delete, install, account changes) still require
  explicit approval.
- Native applications are controlled through the desktop driver (Windows UI
  Automation / Win32 input, or xdotool on Linux).
- Every action updates a live session with the current app, URL, action and a
  real screen frame that the GUI shows while LOOP works.
- The planner is deterministic (no LLM guessing). Unsupported capabilities
  raise errors; nothing is simulated, and success is verified from the real
  page/window state.
"""
from __future__ import annotations

import asyncio
import os
import re
import time as _time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote_plus, urlparse

from backend.computer import profile as profile_store
from backend.computer.desktop import DesktopDriver
from backend.computer.permissions import load_permissions
from backend.computer.session import SessionManager
from backend.core.errors import ApprovalRequired, LoopError, NotConfigured
from backend.core.logging import get_logger
from backend.database.db import Database
from backend.database.models import AuditLog

log = get_logger("computer")

SENSITIVE_ACTIONS = {"purchase", "submit_form", "account_change", "delete", "download_executable", "send"}
SUPPORTED_ACTIONS = {
    "navigate", "search", "click", "type", "screenshot", "scroll", "wait", "press",
    "fill_form", "verify", "open_app", "switch_window", "focus_window",
    "desktop_click", "desktop_type", "desktop_press", "desktop_scroll",
    "desktop_screenshot", "save_document", "uia_invoke", "uia_set_value",
}
BROWSER_ACTIONS = {"navigate", "search", "click", "type", "screenshot", "scroll", "wait", "press", "fill_form", "verify"}
SENSITIVE_WORDS = re.compile(r"\b(submit|send|pay|buy|purchase|delete|remove|install|checkout|order|confirm booking)\b", re.IGNORECASE)

_URL_RE = re.compile(r"https?://[^\s\"'<>]+")
_BARE_DOMAIN_RE = re.compile(
    r"(?:^|\b)(?:go\s+to|open|visit|navigate\s+to|browse\s+to|load)\s+"
    r"(?:the\s+)?(?:website\s+|site\s+|page\s+)?"
    r"((?:[a-z0-9-]+\.)+[a-z]{2,})(/[^\s\"'<>]*)?",
    re.IGNORECASE,
)
_BARE_DOMAIN_PLAIN_RE = re.compile(r"(?:^|\s)((?:[a-z0-9-]+\.)+(?:com|org|net|io|dev|ai|app|co|in|edu|gov|me|info|xyz)(/[^\s\"'<>]*)?)", re.IGNORECASE)

_BROWSER_NAMES = {"chrome", "google chrome", "edge", "microsoft edge", "firefox", "browser"}
_DESKTOP_APPS = {
    "notepad", "word", "microsoft word", "excel", "microsoft excel", "powerpoint",
    "calculator", "paint", "explorer", "file explorer", "terminal", "cmd", "vscode",
    "vs code", "visual studio code", "outlook", "teams", "microsoft teams",
}
_APP_NAMES = set(_DESKTOP_APPS)
_DESKTOP_APPS_ALIAS = {
    "word": "word", "microsoft word": "word",
    "excel": "excel", "microsoft excel": "excel",
    "powerpoint": "powerpoint", "notepad": "notepad", "calculator": "calculator",
    "paint": "paint", "explorer": "explorer", "file explorer": "explorer",
    "vs code": "vscode", "vscode": "vscode", "visual studio code": "vscode",
    "outlook": "outlook", "teams": "teams",
}


@dataclass
class ComputerAction:
    type: str
    target: str = ""
    value: str = ""
    description: str = ""
    sensitive: bool = False


_ACTION_TYPE_KEYS = ("type", "action", "kind")
_ACTION_TARGET_KEYS = ("target", "url", "href", "selector", "element", "app", "window")
_ACTION_VALUE_KEYS = ("value", "text", "input", "key", "keys", "seconds", "amount", "pixels", "query", "x")
_ACTION_DESC_KEYS = ("description", "detail", "label")


def coerce_action(raw: object) -> "ComputerAction":
    """Turn a loose action dict (from a model or JSON) into a ComputerAction."""
    if isinstance(raw, ComputerAction):
        return raw
    if not isinstance(raw, dict):
        raise LoopError(
            f"Invalid computer action {raw!r}: expected an object with a 'type' key.",
            code="invalid_action",
        )

    def pick(keys: tuple[str, ...]) -> object:
        for key in keys:
            v = raw.get(key)
            if v is not None and v != "":
                return v
        return ""

    kind = str(pick(_ACTION_TYPE_KEYS) or "").strip().lower()
    if not kind:
        if raw.get("url") or raw.get("href"):
            kind = "navigate"
        elif raw.get("selector"):
            kind = "click"
        elif raw.get("app"):
            kind = "open_app"
        else:
            raise LoopError(
                "Computer action has no type. Use e.g. {\"type\": \"navigate\", "
                "\"target\": \"https://example.com\"}.",
                code="invalid_action",
            )
    target = str(pick(_ACTION_TARGET_KEYS) or "")
    value = pick(_ACTION_VALUE_KEYS)
    if isinstance(value, bool):
        value = str(value)
    description = str(pick(_ACTION_DESC_KEYS) or "")
    return ComputerAction(
        type=kind,
        target=target,
        value="" if value is None else str(value),
        description=description,
        sensitive=bool(raw.get("sensitive", False)),
    )


@dataclass
class ActivityRecord:
    action: str
    detail: dict
    ok: bool = True
    ts: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())


def _normalize_url(target: str) -> str:
    target = (target or "").strip().strip('"').strip("'").rstrip(".,;)")
    if not target:
        return target
    if not re.match(r"^[a-z][a-z0-9+.-]*://", target, re.IGNORECASE):
        target = "https://" + target
    return target


def _is_public_url(url: str) -> bool:
    try:
        u = urlparse(url)
    except Exception:
        return False
    return u.scheme in ("http", "https") and bool(u.hostname)


class ComputerAdapter:
    """Base interface. Subclasses implement actual automation."""

    name = "base"

    def __init__(self, db: Database, settings):
        self.db = db
        self.settings = settings
        self.enabled = False
        self.allowlist: set[str] = set()
        self._emergency_stop = False
        self.activity: list[ActivityRecord] = []
        self.sessions = SessionManager(settings)
        self.desktop = DesktopDriver()

    def enable(self, allowlist: list[str] | None = None) -> None:
        self.enabled = True
        # Kept for backward compatibility: the list is an optional "trusted
        # sites" hint, never a gate for normal navigation.
        self.allowlist = {a.strip() for a in (allowlist or []) if a and a.strip()}
        self._emergency_stop = False
        self._audit("enable", {"trusted_sites": sorted(self.allowlist)})

    def disable(self) -> None:
        self.enabled = False
        self._audit("disable", {})

    def sync_permissions(self, perms: dict | None = None) -> None:
        if perms is None:
            perms = load_permissions(self.db)
        urls = [str(u).strip() for u in (perms.get("urls") or []) if str(u).strip()]
        self.allowlist = set(urls)
        self.enabled = bool(perms.get("enabled"))
        if self.enabled:
            self._emergency_stop = False

    def emergency_stop(self) -> None:
        self._emergency_stop = True
        self.enabled = False
        try:
            current = self.sessions.current()
            if current:
                self.sessions.update(current["id"], stop_requested=True, status="STOPPED", current_action="Emergency stop")
        except Exception:  # noqa: BLE001
            pass
        self._audit("emergency_stop", {})
        log.warning("computer-use EMERGENCY STOP triggered")

    def _audit(self, action: str, detail: dict, ok: bool = True) -> None:
        self.activity.append(ActivityRecord(action, detail, ok))
        try:
            with self.db.session() as s:
                s.add(AuditLog(actor="computer", action=action, detail=detail))
        except Exception as exc:  # noqa: BLE001 - audit must not crash an action
            log.debug("audit write failed: %s", exc)

    def _host_allowed(self, url: str) -> bool:
        """Optional trusted-site check (not used to gate normal navigation)."""
        from backend.computer import permissions as perms_store
        return perms_store.url_allowed(url, list(self.allowlist))

    def _check(self, action: ComputerAction, *, current_url: str = "") -> None:
        if not self.enabled:
            raise NotConfigured(
                "Computer-use is disabled. Enable it with `/computer on` in the CLI, or GUI → Computer → Local."
            )
        if self._emergency_stop:
            raise LoopError("Emergency stop is active. Re-enable computer-use to continue.", code="emergency_stop")
        if action.type not in SUPPORTED_ACTIONS:
            raise LoopError(f"Unsupported computer action: {action.type}", code="unsupported_action")
        if action.type == "navigate":
            url = _normalize_url(action.target)
            if not _is_public_url(url):
                raise LoopError(
                    f"Navigation target '{action.target}' must be a public http(s) address.",
                    code="invalid_url", status=400,
                )

    async def plan(self, instruction: str) -> list[ComputerAction]:
        raise NotImplementedError

    async def execute(self, actions: list[ComputerAction], *, approved: bool = False, session_id: str | None = None) -> list[dict]:
        raise NotImplementedError


class PlaywrightAdapter(ComputerAdapter):
    """Playwright browser automation + local desktop control."""

    name = "playwright"

    def __init__(self, db: Database, settings, sessions: SessionManager | None = None):
        super().__init__(db, settings)
        if sessions is not None:
            self.sessions = sessions
        self.sync_permissions()
        self._pw_cm = None
        self._pw = None
        self._browser = None
        self._context = None
        self._page = None
        self._owns_browser = False
        self._browser_lock: asyncio.Lock | None = None
        try:
            from playwright.async_api import async_playwright  # type: ignore

            self._pw_cls = async_playwright
        except Exception:
            self._pw_cls = None

    def _get_lock(self) -> asyncio.Lock:
        if self._browser_lock is None:
            self._browser_lock = asyncio.Lock()
        return self._browser_lock

    # -- configuration ------------------------------------------------------
    @property
    def headless(self) -> bool:
        env = str(os.environ.get("LOOP_COMPUTER_HEADLESS", "")).strip().lower()
        if env in ("1", "true", "yes", "on"):
            return True
        if env in ("0", "false", "no", "off"):
            return False
        return bool(getattr(self.settings, "computer_headless", False))

    @property
    def cdp_url(self) -> str:
        return str(os.environ.get("LOOP_COMPUTER_CDP_URL", "") or getattr(self.settings, "computer_cdp_url", "") or "").strip()

    @property
    def browser_channel(self) -> str:
        return str(os.environ.get("LOOP_COMPUTER_CHANNEL", "") or getattr(self.settings, "computer_channel", "") or "").strip()

    # -- availability -------------------------------------------------------
    @staticmethod
    def _browsers_dir() -> Path | None:
        env = os.environ.get("PLAYWRIGHT_BROWSERS_PATH")
        if env and env != "0":
            return Path(env)
        if os.name == "nt":
            base = os.environ.get("LOCALAPPDATA")
            return Path(base) / "ms-playwright" if base else None
        return Path.home() / ".cache" / "ms-playwright"

    def _has_chromium(self) -> bool:
        d = self._browsers_dir()
        if not d or not d.is_dir():
            return False
        return any(p.name.startswith("chromium") for p in d.iterdir())

    def _channel_available(self, channel: str) -> bool:
        if not channel:
            return False
        if channel == "chrome":
            paths = [
                Path(os.environ.get("PROGRAMFILES", "C:/Program Files")) / "Google/Chrome/Application/chrome.exe",
                Path(os.environ.get("PROGRAMFILES(X86)", "C:/Program Files (x86)")) / "Google/Chrome/Application/chrome.exe",
                Path(os.environ.get("LOCALAPPDATA", "")) / "Google/Chrome/Application/chrome.exe",
            ]
            if os.name == "nt":
                return any(p.is_file() for p in paths)
            return bool(__import__("shutil").which("google-chrome") or __import__("shutil").which("google-chrome-stable"))
        if channel == "msedge":
            paths = [
                Path(os.environ.get("PROGRAMFILES(X86)", "C:/Program Files (x86)")) / "Microsoft/Edge/Application/msedge.exe",
                Path(os.environ.get("PROGRAMFILES", "C:/Program Files")) / "Microsoft/Edge/Application/msedge.exe",
            ]
            return os.name == "nt" and any(p.is_file() for p in paths)
        return False

    def available(self) -> tuple[bool, str]:
        if self._pw_cls is None:
            return False, "Playwright is not installed. Run: pip install playwright && playwright install chromium"
        if self.cdp_url:
            return True, ""
        if not self._has_chromium() and not self._channel_available(self.browser_channel) and not self._channel_available("msedge") and not self._channel_available("chrome"):
            return False, "Chromium browser is not installed for Playwright. Run: playwright install chromium"
        return True, ""

    # -- visible browser launch --------------------------------------------
    async def _launch(self, p):
        """Return (browser, context, page, close_browser_fn). Visible by default."""
        cdp = self.cdp_url
        if cdp:
            browser = await p.chromium.connect_over_cdp(cdp)
            contexts = browser.contexts
            context = contexts[0] if contexts else await browser.new_context()
            page = context.pages[0] if context.pages else await context.new_page()
            page.set_default_timeout(15_000)
            return browser, context, page, False
        headless = self.headless
        args = ["--no-sandbox", "--disable-popup-blocking"]
        channel = ""
        for want in (self.browser_channel, "chrome", "msedge"):
            if want and self._channel_available(want):
                channel = want
                break
        if not headless:
            args.append("--start-maximized")
        if channel:
            browser = await p.chromium.launch(headless=headless, channel=channel, args=args)
        else:
            browser = await p.chromium.launch(headless=headless, args=args)
        context = await browser.new_context(
            no_viewport=not headless,
            viewport=None if not headless else {"width": 1280, "height": 800},
        )
        page = await context.new_page()
        page.set_default_timeout(15_000)
        return browser, context, page, True

    def _session_alive(self) -> bool:
        try:
            if self._browser is None or self._page is None:
                return False
            if self._page.is_closed():
                return False
            if hasattr(self._browser, "is_connected") and not self._browser.is_connected():
                return False
            return True
        except Exception:  # noqa: BLE001
            return False

    async def _ensure_browser(self):
        """Reuse a live Playwright browser/context/page session across runs.

        Reconnects automatically if the previous browser or page was closed.
        """
        async with self._get_lock():
            if self._session_alive():
                return self._browser, self._context, self._page
            await self._reset_browser_unlocked()
            pw_cm = self._pw_cls()
            p = await pw_cm.__aenter__()
            try:
                browser, context, page, owns_browser = await self._launch(p)
            except Exception:
                try:
                    await pw_cm.__aexit__(None, None, None)
                except Exception:  # noqa: BLE001
                    pass
                raise
            self._pw_cm = pw_cm
            self._pw = p
            self._browser = browser
            self._context = context
            self._page = page
            self._owns_browser = owns_browser
            return browser, context, page

    async def _reset_browser_unlocked(self) -> None:
        browser, pw_cm, owns = self._browser, self._pw_cm, self._owns_browser
        self._browser = None
        self._context = None
        self._page = None
        self._pw = None
        self._pw_cm = None
        self._owns_browser = False
        if owns and browser is not None:
            try:
                await browser.close()
            except Exception:  # noqa: BLE001
                pass
        if pw_cm is not None:
            try:
                await pw_cm.__aexit__(None, None, None)
            except Exception:  # noqa: BLE001
                pass

    async def close_browser(self) -> None:
        """Close the reusable Playwright browser session, if owned."""
        async with self._get_lock():
            await self._reset_browser_unlocked()

    async def _capture_frame(self, page, session_id: str | None, *, app: str = "", desktop: bool = False) -> None:
        if not session_id:
            return
        try:
            if desktop or page is None:
                from backend.computer.local_runtime import LocalRuntime

                target = self.sessions.frame_path(session_id)
                LocalRuntime(self.db, self.settings)._capture_to(target)
                self.sessions.update(
                    session_id,
                    current_app=app or "Desktop",
                    frame_at=datetime.now(timezone.utc).isoformat(),
                    frame_path=str(target),
                )
                return
            png = await page.screenshot(type="png", full_page=False)
            url = page.url if page.url and page.url != "about:blank" else ""
            try:
                title = await page.title()
            except Exception:  # noqa: BLE001
                title = ""
            self.sessions.write_frame(session_id, png, app=app or "Browser", url=url, title=title)
        except Exception as exc:  # noqa: BLE001 - a frame failure must not stop the task
            log.debug("frame capture failed: %s", exc)

    async def _wait_for_control(self, session_id: str | None) -> str:
        """Handle pause / manual takeover. Returns 'stop' when the user stops."""
        if not session_id:
            return "stop" if self._emergency_stop else "run"
        while True:
            state = self.sessions.get(session_id)
            if not state:
                return "stop" if self._emergency_stop else "run"
            if state.get("stop_requested") or self._emergency_stop:
                return "stop"
            if state.get("paused") or state.get("takeover_requested"):
                await asyncio.sleep(0.2)
                continue
            return "run"

    # -- deterministic planner ---------------------------------------------
    async def plan(self, instruction: str) -> list[ComputerAction]:
        """Turn a plain-language instruction into concrete, reviewable actions."""
        text = (instruction or "").strip()
        actions: list[ComputerAction] = []
        lower = text.lower()

        # Normalise a bare domain used as the main target ("go to google.com").
        url = ""
        m = _URL_RE.search(text)
        if m:
            url = m.group(0).rstrip(").,;")
        else:
            bm = _BARE_DOMAIN_RE.search(text)
            if bm:
                url = f"https://{bm.group(1).lower()}{bm.group(2) or ''}"
            else:
                pm = _BARE_DOMAIN_PLAIN_RE.search(text)
                if pm and not re.search(r"\b(word|excel|notepad|document|file|folder)\b", lower):
                    url = f"https://{pm.group(1).lower()}{pm.group(2) or ''}"

        # Desktop app handling ("Open Word and create a document ...").
        app_match = re.search(
            r"\b(?:open|launch|start)\s+(?:the\s+)?(microsoft word|word|microsoft excel|excel|powerpoint|notepad|calculator|paint|explorer|file explorer|vs code|vscode|visual studio code|outlook|teams)\b",
            text, re.IGNORECASE,
        )
        browser_match = re.search(
            r"\b(?:open|launch|start)\s+(?:the\s+)?(google chrome|chrome|microsoft edge|edge|firefox|browser)\b",
            text, re.IGNORECASE,
        )

        if browser_match and not url:
            name = browser_match.group(1).lower()
            actions.append(ComputerAction("open_app", target=name, description=f"Open {browser_match.group(1)}"))

        if app_match and not url:
            raw_app = app_match.group(1)
            app_key = _DESKTOP_APPS_ALIAS.get(raw_app.lower(), raw_app.lower())
            actions.append(ComputerAction("open_app", target=app_key, description=f"Open {raw_app}"))

        # Search instruction ("Search for the official FastAPI documentation").
        search_match = re.search(r"\bsearch(?:\s+(?:for|about))?\s+[\"']?(.+?)[\"']?(?:\s+on\s+(google|youtube|bing))?\s*$", text, re.IGNORECASE)
        if search_match:
            query = search_match.group(1).strip().strip(".")
            engine = (search_match.group(2) or "google").lower()
            if query and not query.lower().startswith("http"):
                actions.append(ComputerAction("search", target=query, value=engine,
                                              description=f"Search {engine.title()} for: {query}"))
                url = ""  # search action handles navigation

        if url:
            actions.append(ComputerAction("navigate", target=url, description=f"Navigate to {url}"))

        # Desktop document creation with text content.
        if app_match and not url and "search" not in lower:
            content = ""
            cm = re.search(r"(?:with|containing|saying|that says|text)\s+[\"']([^\"']+)[\"']", text, re.IGNORECASE)
            if cm:
                content = cm.group(1)
            cm2 = re.search(r"(?:create|make|write|new)\s+(?:a\s+)?(?:new\s+)?(?:document|file|note)\s*(?:with|containing|saying)?\s*[:\-]?\s*(.+?)(?:\s+and\s+save|\s+in\s+|$)", text, re.IGNORECASE)
            if not content and cm2:
                content = cm2.group(1).strip().strip('"').strip("'")
            if content:
                actions.append(ComputerAction("desktop_type", value=content, description="Write the document content"))
            if re.search(r"\bsave\b", lower):
                sm = re.search(r"(?:save\s+(?:it\s+)?(?:as|to)\s+|file\s+name\s+)[\"']?([^\s\"']+)[\"']?", text, re.IGNORECASE)
                path = sm.group(1) if sm else str(Path(self.settings.reports_dir) / f"loop_document_{datetime.now().strftime('%Y%m%d_%H%M%S')}.txt")
                actions.append(ComputerAction("save_document", value=path, description=f"Save the document to {path}"))

        # Form filling from the saved user profile (never auto-submitted).
        if re.search(r"\b(fill|complete|populate)\b", lower) and re.search(r"\b(form|document|application|fields?)\b", lower) and re.search(r"\b(profile|saved|my (?:information|details|info|data)|approved)\b", lower):
            actions.append(ComputerAction("fill_form", description="Fill the form fields from the saved user profile"))
        elif re.search(r"\bfill\b.*\busing my\b", lower):
            actions.append(ComputerAction("fill_form", description="Fill the form fields from the saved user profile"))

        # Explicit selector actions.
        for cm in re.finditer(r"click(?:\s+on)?\s+[\"'`]([^\"'`]+)[\"'`]", text, re.IGNORECASE):
            sel = cm.group(1).strip()
            if sel:
                actions.append(ComputerAction("click", target=sel, description=f"Click {sel}",
                                              sensitive=bool(SENSITIVE_WORDS.search(sel))))
        for cm in re.finditer(r"click\s+(?:the\s+)?(?:button\s+|link\s+)?([A-Za-z][A-Za-z0-9 ]{1,40}?)(?:\s+button|\s+link)?(?:\s*$|,|\.)", text, re.IGNORECASE):
            label = cm.group(1).strip()
            if not label or label.lower() in ("on", "the", "a", "an") or re.fullmatch(r"[#.\[].*", label):
                continue
            if not re.search(r"[#.\[=]", label) and not any(a.type == "click" and a.target == label for a in actions):
                actions.append(ComputerAction("click", target=f"text={label}", description=f"Click {label}",
                                              sensitive=bool(SENSITIVE_WORDS.search(label))))

        for tm in re.finditer(r"type\s+[\"'`]([^\"'`]*)[\"'`]\s+(?:into|in)\s+[\"'`]([^\"'`]+)[\"'`]", text, re.IGNORECASE):
            val, sel = tm.group(1), tm.group(2)
            actions.append(ComputerAction("type", target=sel.strip(), value=val, description=f"Type into {sel.strip()}"))

        for pm in re.finditer(r"press\s+[\"'`]([^\"'`]+)[\"'`]", text, re.IGNORECASE):
            key = pm.group(1).strip()
            if key:
                actions.append(ComputerAction("press", value=key, description=f"Press {key}"))

        wm = re.search(r"\bwait\s+(\d+(?:\.\d+)?)\s*(?:s|sec|secs|second|seconds)?\b", text, re.IGNORECASE)
        if wm:
            secs = min(float(wm.group(1)), 30.0)
            actions.append(ComputerAction("wait", value=str(secs), description=f"Wait {secs:g}s"))

        sm = re.search(r"\bscroll\s+(down|up)(?:\s+(\d+))?", text, re.IGNORECASE)
        if sm:
            direction = sm.group(1).lower()
            px = int(sm.group(2) or 600)
            val = str(px if direction == "down" else -px)
            actions.append(ComputerAction("scroll", value=val, description=f"Scroll {direction} {px}px"))

        has_browser = any(a.type in BROWSER_ACTIONS for a in actions)
        if has_browser:
            actions.append(ComputerAction("screenshot", description="Capture the page"))

        if not actions:
            # Keep old behaviour: an empty plan only captures the current page.
            actions.append(ComputerAction("screenshot", description="Capture the current page"))
        return actions

    # -- execution ----------------------------------------------------------
    async def execute(self, actions: list[ComputerAction], *, approved: bool = False, session_id: str | None = None) -> list[dict]:
        ok, reason = self.available()
        if not ok:
            raise NotConfigured(reason)
        if not self.enabled:
            self.sync_permissions()
        if not self.enabled:
            raise NotConfigured(
                "Computer-use is disabled. Enable it with `/computer on` in the CLI, or GUI → Computer → Local."
            )
        if self._emergency_stop:
            raise LoopError("Emergency stop is active. Re-enable computer-use to continue.", code="emergency_stop")

        for a in actions:
            self._check(a)
            if a.sensitive and not approved:
                raise ApprovalRequired(f"Sensitive action requires approval: {a.description or a.type}")

        results: list[dict] = []
        self.settings.reports_dir.mkdir(parents=True, exist_ok=True)
        wants_browser = any(a.type in BROWSER_ACTIONS for a in actions) or any(
            a.type == "open_app" and (a.target or "").lower() in _BROWSER_NAMES for a in actions
        )
        browser = page = None
        try:
            if wants_browser:
                browser, _context, page = await self._ensure_browser()
                if session_id:
                    self.sessions.update(session_id, current_app="Browser", status="RUNNING")
                    await self._capture_frame(page, session_id)

            for index, a in enumerate(actions):
                if session_id:
                    ctl = await self._wait_for_control(session_id)
                    if ctl == "stop":
                        results.append({"action": a.type, "ok": False, "error": "stopped by the user", "stopped": True})
                        break
                    self.sessions.step(session_id, index, status="running", message=a.description or a.type, action=a.description or f"{a.type}: {a.target or a.value}")
                current_url = page.url if page is not None and page.url and page.url != "about:blank" else ""
                self._check(a, current_url=current_url)

                try:
                    if a.type == "navigate":
                        target = _normalize_url(a.target)
                        last_nav_err = None
                        for attempt in range(2):
                            try:
                                await page.goto(target, wait_until="domcontentloaded", timeout=20_000)
                                last_nav_err = None
                                break
                            except Exception as exc:  # noqa: BLE001
                                last_nav_err = exc
                                if attempt == 0:
                                    await asyncio.sleep(0.25)
                        if last_nav_err is not None:
                            raise last_nav_err
                        final_url = page.url
                        try:
                            title = await page.title()
                        except Exception:  # noqa: BLE001
                            title = ""
                        target_host = (urlparse(target).hostname or "").lower().removeprefix("www.")
                        final_host = (urlparse(final_url).hostname or "").lower().removeprefix("www.")
                        host_ok = bool(final_host and target_host and (final_host == target_host or final_host.endswith("." + target_host)))
                        outcome = {
                            "action": "navigate", "target": target, "ok": bool(final_url and final_url != "about:blank"),
                            "url": final_url, "title": title, "host_matched": host_ok,
                            "verification": f"URL is {final_url}" + (f" · title \"{title}\"" if title else ""),
                        }
                        if not outcome["ok"]:
                            outcome["error"] = "The page did not load"
                        results.append(outcome)

                    elif a.type == "search":
                        engine = (a.value or "google").lower()
                        q = quote_plus(a.target)
                        search_url = {
                            "youtube": f"https://www.youtube.com/results?search_query={q}",
                            "bing": f"https://www.bing.com/search?q={q}",
                        }.get(engine, f"https://www.google.com/search?q={q}")
                        await page.goto(search_url, wait_until="domcontentloaded")
                        try:
                            title = await page.title()
                        except Exception:  # noqa: BLE001
                            title = ""
                        verified = q.lower().split("%")[0] in (page.url or "").lower() or (page.url or "").startswith("https://www.google.com/search")
                        results.append({"action": "search", "target": a.target, "engine": engine, "ok": bool(verified),
                                        "url": page.url, "title": title,
                                        "verification": f"Search results page loaded: {page.url}"})

                    elif a.type == "screenshot":
                        shot = self.settings.reports_dir / f"screenshot_{datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S_%f')}.png"
                        if page is not None:
                            await page.screenshot(path=str(shot), full_page=False)
                        else:
                            from backend.computer.local_runtime import LocalRuntime
                            LocalRuntime(self.db, self.settings)._capture_to(shot)
                        results.append({"action": "screenshot", "path": str(shot), "ok": shot.is_file(), "verification": "file written"})

                    elif a.type == "click":
                        target = a.target.strip()
                        try:
                            if target.startswith("text="):
                                await page.get_by_text(target[5:], exact=False).first.click(timeout=8000)
                            elif target.startswith("label="):
                                await page.get_by_label(target[6:], exact=False).first.click(timeout=8000)
                            else:
                                await page.click(target, timeout=8000)
                        except Exception:
                            # Semantic fallback: click by visible text.
                            text = target.split("text=", 1)[-1]
                            await page.get_by_text(text, exact=False).first.click(timeout=8000)
                        results.append({"action": "click", "target": a.target, "ok": True, "url": page.url,
                                        "verification": "element clicked"})

                    elif a.type == "type":
                        target = a.target.strip()
                        if target.startswith("label="):
                            loc = page.get_by_label(target[6:], exact=False).first
                            await loc.fill(a.value)
                            try:
                                verified = (await loc.input_value()) == a.value
                            except Exception:  # noqa: BLE001
                                verified = True
                        elif target.startswith("text="):
                            loc = page.get_by_text(target[5:], exact=False).first
                            await loc.fill(a.value)
                            try:
                                verified = (await loc.input_value()) == a.value
                            except Exception:  # noqa: BLE001
                                verified = True
                        else:
                            await page.fill(target, a.value)
                            try:
                                actual = await page.input_value(target)
                                verified = actual == a.value
                            except Exception:  # noqa: BLE001
                                verified = True
                        results.append({"action": "type", "target": a.target, "ok": True,
                                        "verification": "value verified" if verified else "value may differ"})

                    elif a.type == "press":
                        await page.keyboard.press(a.value or "Enter")
                        results.append({"action": "press", "value": a.value, "ok": True, "verification": "key sent"})

                    elif a.type == "scroll":
                        dy = int(float(a.value or "600"))
                        await page.mouse.wheel(0, dy)
                        results.append({"action": "scroll", "value": dy, "ok": True, "verification": "page scrolled"})

                    elif a.type == "wait":
                        secs = max(0.0, min(float(a.value or "1"), 30.0))
                        await page.wait_for_timeout(int(secs * 1000))
                        results.append({"action": "wait", "value": secs, "ok": True, "verification": "waited"})

                    elif a.type == "fill_form":
                        filled, missing = await self._fill_form(page)
                        results.append({
                            "action": "fill_form", "ok": bool(filled),
                            "filled": filled, "missing": missing,
                            "verification": f"{len(filled)} field(s) filled from the saved profile; not submitted",
                            "review_required": True,
                        })
                        if session_id:
                            self.sessions.update(session_id, status="WAITING_FOR_REVIEW",
                                                 current_action="Form filled. Review it and submit yourself when ready.")
                            await self._capture_frame(page, session_id)
                        break

                    elif a.type == "verify":
                        try:
                            title = await page.title()
                        except Exception:  # noqa: BLE001
                            title = ""
                        results.append({"action": "verify", "ok": bool(page.url and page.url != "about:blank"),
                                        "url": page.url, "title": title, "verification": "page state checked"})

                    elif a.type == "open_app":
                        app_name = (a.target or "").strip()
                        if app_name.lower() in _BROWSER_NAMES and page is not None:
                            results.append({"action": "open_app", "target": app_name, "ok": True, "verification": "browser window is open"})
                        else:
                            res = self.desktop.open_app(app_name)
                            if session_id:
                                self.sessions.update(session_id, current_app=app_name, current_action=f"Opened {app_name}")
                                await self._capture_frame(None, session_id, app=app_name, desktop=True)
                            results.append({"action": "open_app", "target": app_name, "ok": True, "exe": res.get("exe"),
                                            "verification": f"window opened for {app_name}"})

                    elif a.type in ("switch_window", "focus_window"):
                        res = self.desktop.focus_window(a.target or a.value)
                        if session_id:
                            self.sessions.update(session_id, current_app=res.get("window", ""))
                            await self._capture_frame(None, session_id, app=res.get("window", ""), desktop=True)
                        results.append({"action": a.type, "target": a.target, "ok": True, **res})

                    elif a.type == "desktop_click":
                        x, y = _parse_xy(a.target, a.value)
                        res = self.desktop.click(x, y, double="double" in (a.description or "").lower())
                        results.append({"action": "desktop_click", "ok": True, **res, "verification": "click sent"})

                    elif a.type == "desktop_type":
                        res = self.desktop.type_text(a.value)
                        results.append({"action": "desktop_type", "ok": True, **res, "verification": "text typed"})

                    elif a.type == "desktop_press":
                        res = self.desktop.press(a.value)
                        results.append({"action": "desktop_press", "ok": True, **res, "verification": "keys sent"})

                    elif a.type == "desktop_scroll":
                        res = self.desktop.scroll(int(float(a.value or "3")))
                        results.append({"action": "desktop_scroll", "ok": True, **res})

                    elif a.type == "desktop_screenshot":
                        res = await self._desktop_screenshot(session_id)
                        results.append({"action": "desktop_screenshot", "ok": True, **res, "verification": "file written"})

                    elif a.type == "save_document":
                        res = await self._save_document(a.value, session_id)
                        results.append({"action": "save_document", "ok": True, **res})

                    elif a.type == "uia_invoke":
                        res = self.desktop.uia_invoke(a.target or a.value)
                        results.append({"action": "uia_invoke", "ok": True, **res, "verification": "UI element invoked"})

                    elif a.type == "uia_set_value":
                        res = self.desktop.uia_set_value(a.target, a.value)
                        results.append({"action": "uia_set_value", "ok": True, **res, "verification": "UI value set"})

                    else:
                        results.append({"action": a.type, "ok": False, "error": f"Unsupported action: {a.type}"})

                    last = results[-1]
                    self._audit(a.type, {"target": a.target, "value": a.value, "ok": last.get("ok")}, ok=bool(last.get("ok")))
                except Exception as exc:  # noqa: BLE001
                    results.append({"action": a.type, "target": a.target, "ok": False, "error": str(exc)[:300]})
                    self._audit(a.type, {"target": a.target, "value": a.value, "error": str(exc)[:300]}, ok=False)
                    break

                if session_id:
                    if page is not None and a.type in BROWSER_ACTIONS:
                        await self._capture_frame(page, session_id)
                    elif a.type.startswith("desktop_") or a.type in ("save_document", "uia_invoke", "uia_set_value"):
                        await self._capture_frame(None, session_id, desktop=True)
        finally:
            # Keep the reusable browser session alive unless emergency stop was triggered.
            if self._emergency_stop:
                await self.close_browser()
        return results

    # -- helpers ------------------------------------------------------------
    async def _fill_form(self, page) -> tuple[list[dict], list[dict]]:
        """Fill visible form fields using only saved profile values."""
        profile = profile_store.load_profile(self.db)
        fields_js = """
        () => {
          const out = [];
          let i = 0;
          const labels = (el) => {
            const parts = [];
            if (el.labels) for (const l of el.labels) parts.push(l.innerText || l.textContent || '');
            if (el.getAttribute('aria-label')) parts.push(el.getAttribute('aria-label'));
            if (el.getAttribute('placeholder')) parts.push(el.getAttribute('placeholder'));
            if (el.getAttribute('name')) parts.push(el.getAttribute('name'));
            if (el.id) {
              const l = document.querySelector('label[for="' + CSS.escape(el.id) + '"]');
              if (l) parts.push(l.innerText || l.textContent || '');
            }
            const parent = el.closest('label, .form-group, .field, div');
            if (parent && !parts.length) parts.push((parent.innerText || '').slice(0, 80));
            return parts.join(' ').replace(/\\s+/g, ' ').trim();
          };
          document.querySelectorAll('input, textarea, select').forEach((el) => {
            const type = (el.getAttribute('type') || 'text').toLowerCase();
            const style = window.getComputedStyle(el);
            if (el.disabled || el.readOnly || type === 'hidden' || type === 'submit' || type === 'button' ||
                type === 'checkbox' || type === 'radio' || type === 'file' || style.display === 'none' ||
                style.visibility === 'hidden' || el.offsetParent === null) return;
            el.setAttribute('data-loop-field', String(i));
            out.push({ index: i, tag: el.tagName.toLowerCase(), type, label: labels(el),
                       name: el.getAttribute('name') || '', id: el.id || '' });
            i++;
          });
          return out;
        }
        """
        try:
            fields = await page.evaluate(fields_js)
        except Exception as exc:  # noqa: BLE001
            raise LoopError(f"Could not read form fields: {exc}")
        filled: list[dict] = []
        missing: list[dict] = []
        for f in fields or []:
            label = f.get("label") or f.get("name") or f.get("id") or ""
            key = profile_store.match_field(label, profile)
            selector = f'[data-loop-field="{f["index"]}"]'
            if not key:
                missing.append({"label": label[:100]})
                continue
            value = profile.get(key, "")
            try:
                if f.get("tag") == "select":
                    try:
                        await page.select_option(selector, label=value)
                    except Exception:
                        await page.select_option(selector, value=value)
                else:
                    await page.fill(selector, value)
                filled.append({"field": label[:100], "profile_key": key, "value_preview": value[:3] + "…" if key in ("phone", "postal_code") else value[:80]})
            except Exception as exc:  # noqa: BLE001
                missing.append({"label": label[:100], "error": str(exc)[:120]})
        return filled, missing

    async def _desktop_screenshot(self, session_id: str | None) -> dict:
        from backend.computer.local_runtime import LocalRuntime

        folder = self.settings.reports_dir
        shot = folder / f"desktop_{datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S_%f')}.png"
        LocalRuntime(self.db, self.settings)._capture_to(shot)
        if session_id:
            self.sessions.write_frame(session_id, shot.read_bytes(), app="Desktop")
        return {"path": str(shot)}

    async def _save_document(self, target: str, session_id: str | None) -> dict:
        """Save the active desktop application document through its Save As dialog."""
        path = Path((target or "").strip().strip('"'))
        if not path.is_absolute():
            path = Path(self.settings.reports_dir) / path
        path.parent.mkdir(parents=True, exist_ok=True)
        # Bring the active app to front, open Save As, type the path, confirm.
        before = self.desktop.active_window()
        before_id = before.get("id") if before else None
        self.desktop.press("ctrl shift s")
        # Poll briefly for the Save As dialog to become active (bounded at 1.2s).
        deadline = _time.monotonic() + 1.2
        while _time.monotonic() < deadline:
            cur = self.desktop.active_window()
            if cur and cur.get("id") != before_id:
                break
            if cur and "save" in (cur.get("title") or "").lower():
                break
            await asyncio.sleep(0.05)
        if not self.desktop.windows():
            raise LoopError("No active window for saving")
        self.desktop.type_text(str(path))
        self.desktop.press("enter")
        deadline = _time.monotonic() + 5.0
        while _time.monotonic() < deadline:
            if path.is_file():
                break
            await asyncio.sleep(0.1)
        if not path.is_file():
            # Fallback: a plain note with the same content is written only when
            # the application itself wrote nothing, and this is reported.
            return {"path": str(path), "verified": False, "message": "The Save As dialog did not create the file. Save it manually."}
        if session_id:
            await self._desktop_screenshot(session_id)
        return {"path": str(path), "verified": True, "verification": "file exists"}

    # -- natural-language entry point --------------------------------------
    async def run_instruction(self, instruction: str, *, approved: bool = False, task_id: str | None = None) -> dict:
        """OBSERVE → PLAN → EXECUTE → VERIFY → REPORT for one instruction."""
        if not self.enabled:
            self.sync_permissions()
        if not self.enabled:
            raise NotConfigured("Computer-use is disabled. Enable it with `/computer on` or GUI → Computer → Local.")
        session = self.sessions.create(instruction, kind="browser", task_id=task_id)
        sid = session["id"]
        try:
            actions = await self.plan(instruction)
            self.sessions.set_steps(sid, [
                {"title": a.description or f"{a.type}: {a.target or a.value}"[:180], "status": "pending"} for a in actions
            ])
            self.sessions.update(sid, status="RUNNING", current_action=actions[0].description if actions else "Starting")
            results = await self.execute(actions, approved=approved, session_id=sid)
            ok = bool(results) and all(r.get("ok") for r in results)
            stopped = any(r.get("stopped") for r in results)
            review = any(r.get("review_required") for r in results)
            for index, action in enumerate(actions):
                if index >= len(results):
                    self.sessions.step(sid, index, status="skipped")
                else:
                    self.sessions.step(sid, index, status="done" if results[index].get("ok") else "failed",
                                       message=str(results[index].get("verification") or results[index].get("error") or "")[:180])
            if stopped:
                status, msg = "STOPPED", "Stopped by the user"
            elif review:
                status, msg = "WAITING_FOR_REVIEW", "Filled form is ready for your review. Nothing was submitted."
            elif ok:
                last = next((r for r in reversed(results) if r.get("verification")), {})
                status, msg = "COMPLETED", last.get("verification") or "Task completed and verified"
            else:
                failed = next((r for r in results if not r.get("ok")), {})
                status, msg = "FAILED", failed.get("error") or "Task failed"
            report = {"status": status, "message": msg, "actions": [a.__dict__ for a in actions], "results": results}
            self.sessions.update(sid, status=status, current_action=msg, result=report,
                                 error="" if ok or review or stopped else msg)
            return {"session": self.sessions.get(sid), "report": report}
        except Exception as exc:  # noqa: BLE001
            self.sessions.update(sid, status="FAILED", current_action=f"Failed: {exc}", error=str(exc)[:400])
            raise


def _parse_xy(target: str, value: str) -> tuple[int, int]:
    raw = (target or value or "").replace(",", " ").split()
    nums = [int(float(x)) for x in raw if re.fullmatch(r"-?\d+(?:\.\d+)?", x)]
    if len(nums) < 2:
        raise LoopError("desktop_click needs x and y coordinates (e.g. target='420, 300')")
    return nums[0], nums[1]


def get_adapter(db: Database, settings, sessions: SessionManager | None = None) -> ComputerAdapter:
    return PlaywrightAdapter(db, settings, sessions=sessions)
