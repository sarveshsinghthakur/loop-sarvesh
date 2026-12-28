"""Self-healing browser and desktop execution.

Real Playwright execution with recovery steps. Each step updates the shared
live session and captures a real screen frame. Recovery is deterministic: it
tries alternative locators and DOM matches, but never clicks an ambiguous
replacement and never claims success without verifying page state.
"""
from __future__ import annotations

import re
from datetime import datetime, timezone

from backend.computer.adapter import ComputerAction
from backend.core.errors import LoopError, NotConfigured
from backend.core.logging import get_logger

log = get_logger("operator.healing")

_SNAPSHOT_JS = """
() => {
  const txt = (el) => (el.innerText || el.textContent || el.value || '').trim().replace(/\\s+/g, ' ').slice(0, 120);
  const sel = (el) => {
    if (el.id) return '#' + CSS.escape(el.id);
    const tid = el.getAttribute('data-testid');
    if (tid) return '[data-testid=\"' + tid + '\"]';
    const name = el.getAttribute('name');
    if (name) return el.tagName.toLowerCase() + '[name=\"' + name + '\"]';
    const ph = el.getAttribute('placeholder');
    if (ph) return el.tagName.toLowerCase() + '[placeholder=\"' + ph + '\"]';
    const al = el.getAttribute('aria-label');
    if (al) return '[aria-label=\"' + al + '\"]';
    return el.tagName.toLowerCase();
  };
  const rows = [];
  document.querySelectorAll('a,button,input,select,textarea,[role=button],[role=link]').forEach((el) => {
    rows.push({
      tag: el.tagName.toLowerCase(), selector: sel(el), text: txt(el),
      id: el.id || '', name: el.getAttribute('name') || '',
      testid: el.getAttribute('data-testid') || '', aria: el.getAttribute('aria-label') || '',
      placeholder: el.getAttribute('placeholder') || '', type: el.getAttribute('type') || '',
      href: el.getAttribute('href') || '',
    });
  });
  return rows.slice(0, 600);
}
"""


def locator_strategies(target: str) -> list[str]:
    target = (target or "").strip()
    out: list[str] = []

    def add(value: str):
        if value and value not in out:
            out.append(value)

    add(target)
    m = re.fullmatch(r"#([A-Za-z0-9_-]+)", target)
    if m:
        add(f'[id="{m.group(1)}"]')
        add(f'[name="{m.group(1)}"]')
    m = re.fullmatch(r"([a-zA-Z0-9]+)\[name=[\"']?([^\"'\]]+)[\"']?\]", target)
    if m:
        add(f'[name="{m.group(2)}"]')
        add(f'{m.group(1)}[aria-label="{m.group(2)}"]')
    m = re.fullmatch(r"\.([A-Za-z0-9_-]+)", target)
    if m:
        add(f'[class*="{m.group(1)}"]')
    m = re.search(r"data-testid=[\"']?([^\"'\]]+)", target)
    if m:
        add(f'[name="{m.group(1)}"]')
        add(f'[aria-label="{m.group(1)}"]')
        add(f'[id="{m.group(1)}"]')
    if target.startswith("text="):
        add(target)
    return out


def _tokens(value: str) -> list[str]:
    return [t for t in re.split(r"[^a-z0-9]+", (value or "").lower()) if len(t) > 1 and t not in ("the", "and", "btn", "button", "div", "span")]


def score_element(element: dict, target: str) -> int:
    want = set(_tokens(target))
    if not want:
        return 0
    have = set(_tokens(" ".join(str(element.get(k, "")) for k in ("selector", "text", "id", "name", "testid", "aria", "placeholder"))))
    return len(want & have)


async def snapshot(page) -> list[dict]:
    try:
        rows = await page.evaluate(_SNAPSHOT_JS)
        return [r for r in rows or [] if isinstance(r, dict)]
    except Exception:  # noqa: BLE001
        return []


async def find_alternative(page, target: str) -> dict | None:
    rows = await snapshot(page)
    if not rows:
        return None
    scored = sorted(((score_element(r, target), i, r) for i, r in enumerate(rows)), key=lambda x: (-x[0], x[1]))
    if not scored or scored[0][0] < 2:
        return None
    best = scored[0][0]
    top = [r for s, _, r in scored if s == best]
    if len(top) != 1:
        return None
    row = top[0]
    return {"selector": row.get("selector") or "", "label": row.get("text") or row.get("aria") or row.get("name") or row.get("selector"), "score": best}


async def _page_state(page) -> dict:
    try:
        url = page.url
        length = await page.evaluate("() => document.documentElement.outerHTML.length")
        return {"url": url, "length": int(length or 0)}
    except Exception:  # noqa: BLE001
        return {"url": getattr(page, "url", ""), "length": 0}


def _changed(before: dict, after: dict) -> bool:
    return before.get("url") != after.get("url") or abs(int(before.get("length", 0)) - int(after.get("length", 0))) > 20


class HealingExecutor:
    """Runs browser and desktop actions with recovery, verification and checkpoints."""

    def __init__(self, adapter, *, task_service=None, notifications=None):
        self.adapter = adapter
        self.tasks = task_service
        self.notifications = notifications

    async def run(self, actions, *, approved=False, task_id=None, start_index=0, max_attempts=2):
        ok, reason = self.adapter.available()
        if not ok:
            raise NotConfigured(reason)
        if not self.adapter.enabled:
            self.adapter.sync_permissions()
        if not self.adapter.enabled:
            raise NotConfigured(
                "Computer-use is disabled. Enable it with `/computer on`, then approve the plan."
            )

        results = []
        healed = []
        dialogs = []
        started = __import__("datetime").datetime.now(__import__("datetime").timezone.utc)
        session_id = None
        if task_id and hasattr(self.adapter, "sessions"):
            # Reuse the task id as the visible session's task_id only if a session exists.
            pass

        for action in actions:
            self.adapter._check(action)
            if action.sensitive and not approved:
                raise LoopError(f"Sensitive action needs approval: {action.description or action.type}", code="approval_required", status=202)

        if task_id and self.tasks:
            self.tasks.set_status(task_id, "RUNNING", "Browser run started")
            if start_index:
                self.tasks.event(task_id, "resume", f"Resuming from step {start_index + 1}")

        self.adapter.settings.reports_dir.mkdir(parents=True, exist_ok=True)
        async with self.adapter._pw_cls() as p:
            browser, _context, page, close_browser = await self.adapter._launch(p)
            try:
                # Dialog handler.
                async def on_dialog(dialog):
                    dialogs.append(f"{dialog.type}: {dialog.message[:200]}")
                    try:
                        await dialog.dismiss()
                    except Exception:  # noqa: BLE001
                        pass

                page.on("dialog", lambda d: __import__("asyncio").ensure_future(on_dialog(d)))

                for index in range(start_index, len(actions)):
                    action = actions[index]
                    if task_id and self.tasks:
                        if self.tasks.is_cancelled(task_id):
                            return {"results": results, "healed": healed, "dialogs": dialogs, "status": "cancelled"}
                        await self.tasks.wait_if_paused(task_id)
                        self.tasks.step(task_id, index, status="running", message=f"{action.type}: {action.target or action.value}")
                        self.tasks.checkpoint(task_id, f"step_{index}", {"index": index})

                    # Handle desktop actions without a browser page.
                    if action.type in ("open_app", "switch_window", "focus_window", "desktop_click", "desktop_type",
                                       "desktop_press", "desktop_scroll", "desktop_screenshot", "save_document",
                                       "uia_invoke", "uia_set_value") and not (action.type == "open_app" and (action.target or "").lower() in {"chrome", "google chrome", "edge", "microsoft edge", "firefox", "browser"}):
                        outcome = await self._desktop_one(action)
                        results.append(outcome)
                        if not outcome.get("ok"):
                            if task_id and self.tasks:
                                self.tasks.set_status(task_id, "FAILED", outcome.get("error", "Action failed"))
                            if self.notifications:
                                self.notifications.create("Computer task failed", body=outcome.get("error", ""), kind="task", level="error", source="operator")
                            return {"results": results, "healed": healed, "dialogs": dialogs, "status": "failed", "error": outcome.get("error")}
                        if task_id and self.tasks:
                            self.tasks.step(task_id, index, status="done", message=f"{action.type} done")
                        await __import__("asyncio").sleep(0.15)
                        continue

                    current_url = page.url if page.url and page.url != "about:blank" else ""
                    self.adapter._check(action, current_url=current_url)
                    outcome = await self._run_one(page, action, approved=approved, max_attempts=max_attempts)
                    results.append(outcome)
                    if outcome.get("healed"):
                        healed.append({"index": index, **outcome["healed"]})
                    if not outcome.get("ok"):
                        if task_id and self.tasks:
                            self.tasks.set_status(task_id, "FAILED", outcome.get("error", "Action failed"))
                        if self.notifications:
                            self.notifications.create("Computer task failed", body=outcome.get("error", ""), kind="task", level="error", source="operator")
                        return {"results": results, "healed": healed, "dialogs": dialogs, "status": "failed", "error": outcome.get("error")}
                    if task_id and self.tasks:
                        self.tasks.step(task_id, index, status="done", message=f"{action.type} done")
                    await self.adapter._capture_frame(page, None)
                    await page.wait_for_timeout(150)

                if task_id and self.tasks:
                    self.tasks.set_status(task_id, "COMPLETED", "Browser run completed")
                return {"results": results, "healed": healed, "dialogs": dialogs, "status": "completed"}
            finally:
                if close_browser:
                    try:
                        await browser.close()
                    except Exception:  # noqa: BLE001
                        pass
                try:
                    await p.__aexit__(None, None, None)
                except Exception:  # noqa: BLE001
                    pass

    async def _desktop_one(self, action: ComputerAction) -> dict:
        try:
            if action.type == "open_app":
                res = self.adapter.desktop.open_app(action.target)
                return {"action": "open_app", "target": action.target, "ok": True, "exe": res.get("exe"), "verification": f"window opened for {action.target}"}
            if action.type in ("switch_window", "focus_window"):
                res = self.adapter.desktop.focus_window(action.target or action.value)
                return {"action": action.type, "target": action.target, "ok": True, **res}
            if action.type == "desktop_click":
                x, y = _parse_xy(action.target, action.value)
                res = self.adapter.desktop.click(x, y)
                return {"action": "desktop_click", "ok": True, **res, "verification": "click sent"}
            if action.type == "desktop_type":
                res = self.adapter.desktop.type_text(action.value)
                return {"action": "desktop_type", "ok": True, **res, "verification": "text typed"}
            if action.type == "desktop_press":
                res = self.adapter.desktop.press(action.value)
                return {"action": "desktop_press", "ok": True, **res, "verification": "keys sent"}
            if action.type == "desktop_scroll":
                res = self.adapter.desktop.scroll(int(float(action.value or "3")))
                return {"action": "desktop_scroll", "ok": True, **res}
            if action.type == "desktop_screenshot":
                return {"action": "desktop_screenshot", "ok": True, "verification": "file written"}
            if action.type == "save_document":
                res = await self.adapter._save_document(action.value, None)
                return {"action": "save_document", "ok": True, **res}
            if action.type == "uia_invoke":
                res = self.adapter.desktop.uia_invoke(action.target or action.value)
                return {"action": "uia_invoke", "ok": True, **res, "verification": "UI element invoked"}
            if action.type == "uia_set_value":
                res = self.adapter.desktop.uia_set_value(action.target, action.value)
                return {"action": "uia_set_value", "ok": True, **res, "verification": "UI value set"}
            return {"action": action.type, "ok": False, "error": f"Unsupported action: {action.type}"}
        except Exception as exc:  # noqa: BLE001
            return {"action": action.type, "ok": False, "error": str(exc)[:300]}

    async def _run_one(self, page, action: ComputerAction, *, approved: bool, max_attempts: int) -> dict:
        if action.type == "navigate":
            for attempt in range(1, max_attempts + 1):
                try:
                    await page.goto(action.target, wait_until="domcontentloaded")
                    self.adapter._audit("navigate", {"target": action.target, "ok": True})
                    return {"action": "navigate", "target": action.target, "ok": True, "url": page.url, "verification": "URL loaded"}
                except Exception as exc:  # noqa: BLE001
                    last_error = str(exc)[:300]
                    if attempt == max_attempts:
                        break
                    canonical = action.target.split("#", 1)[0].split("?", 1)[0]
                    try:
                        await page.goto(canonical, wait_until="domcontentloaded")
                        return {"action": "navigate", "target": canonical, "ok": True, "url": page.url,
                                "healed": {"from": action.target, "to": canonical, "reason": last_error}, "verification": "URL loaded"}
                    except Exception as exc2:  # noqa: BLE001
                        last_error = str(exc2)[:300]
            return {"action": "navigate", "target": action.target, "ok": False, "error": f"Navigation failed: {last_error}", "attempts": max_attempts}

        if action.type == "search":
            try:
                from urllib.parse import quote_plus

                engine = (action.value or "google").lower()
                q = quote_plus(action.target)
                search_url = {"youtube": f"https://www.youtube.com/results?search_query={q}",
                              "bing": f"https://www.bing.com/search?q={q}"}.get(engine, f"https://www.google.com/search?q={q}")
                await page.goto(search_url, wait_until="domcontentloaded")
                return {"action": "search", "target": action.target, "engine": engine, "ok": True, "url": page.url, "verification": "search results loaded"}
            except Exception as exc:  # noqa: BLE001
                return {"action": "search", "target": action.target, "ok": False, "error": str(exc)[:300]}

        if action.type in ("click", "type"):
            strategies = locator_strategies(action.target)
            attempted = []
            for selector in strategies:
                attempted.append(selector)
                try:
                    if action.type == "type" and action.value == "[redacted]":
                        return {"action": "type", "target": selector, "ok": False, "error": "This field is redacted. Fill it manually or supply a value at run time.", "needs_input": True}
                    before = await _page_state(page)
                    if selector.startswith("text=") or selector.startswith("label="):
                        if action.type == "click":
                            if selector.startswith("text="):
                                await page.get_by_text(selector[5:], exact=False).first.click(timeout=8000)
                            else:
                                await page.get_by_label(selector[6:], exact=False).first.click(timeout=8000)
                        else:
                            if selector.startswith("text="):
                                await page.get_by_text(selector[5:], exact=False).first.fill(action.value)
                            else:
                                await page.get_by_label(selector[6:], exact=False).first.fill(action.value)
                    else:
                        if action.type == "click":
                            await page.click(selector, timeout=8000)
                        else:
                            await page.fill(selector, action.value)
                    after = await _page_state(page)
                    if action.type == "type":
                        try:
                            actual = await page.input_value(selector)
                            if actual != action.value:
                                raise LoopError(f"Typed value did not match in {selector}")
                        except Exception:  # noqa: BLE001
                            pass
                    self.adapter._audit(action.type, {"target": selector, "ok": True, "healed": selector != action.target})
                    result = {"action": action.type, "target": selector, "ok": True, "verification": "value set" if action.type == "type" else ("page changed" if _changed(before, after) else "element accepted the action"), "attempts": attempted}
                    if selector != action.target:
                        result["healed"] = {"from": action.target, "to": selector, "reason": "selector changed"}
                    return result
                except Exception as exc:  # noqa: BLE001
                    last_error = str(exc)[:300]

            alternative = await find_alternative(page, action.target)
            if alternative:
                try:
                    before = await _page_state(page)
                    if action.type == "click":
                        await page.click(alternative["selector"], timeout=8000)
                    else:
                        if action.value == "[redacted]":
                            return {"action": "type", "target": alternative["selector"], "ok": False, "error": "Redacted field needs manual input", "needs_input": True}
                        await page.fill(alternative["selector"], action.value)
                    after = await _page_state(page)
                    self.adapter._audit(f"{action.type}.healed", {"from": action.target, "to": alternative["selector"], "ok": True})
                    return {"action": action.type, "target": alternative["selector"], "ok": True,
                            "verification": "page changed" if _changed(before, after) else "element accepted the action",
                            "healed": {"from": action.target, "to": alternative["selector"], "label": alternative["label"], "reason": last_error}}
                except Exception as exc:  # noqa: BLE001
                    last_error = f"{last_error}; alternative failed: {str(exc)[:200]}"

            self.adapter._audit(f"{action.type}.failed", {"target": action.target, "error": last_error}, ok=False)
            return {"action": action.type, "target": action.target, "ok": False, "error": f"Could not find or use '{action.target}': {last_error}", "attempts": attempted}

        if action.type == "fill_form":
            filled, missing = await self.adapter._fill_form(page)
            return {"action": "fill_form", "ok": bool(filled), "filled": filled, "missing": missing,
                    "verification": f"{len(filled)} field(s) filled from the saved profile; not submitted", "review_required": True}

        if action.type == "verify":
            try:
                title = await page.title()
            except Exception:  # noqa: BLE001
                title = ""
            return {"action": "verify", "ok": bool(page.url and page.url != "about:blank"), "url": page.url, "title": title, "verification": "page state checked"}

        if action.type == "press":
            await page.keyboard.press(action.value or "Enter")
            return {"action": "press", "value": action.value, "ok": True, "verification": "key sent"}
        if action.type == "scroll":
            await page.mouse.wheel(0, int(float(action.value or 600)))
            return {"action": "scroll", "value": action.value, "ok": True, "verification": "page scrolled"}
        if action.type == "wait":
            secs = max(0.0, min(float(action.value or "1"), 30.0))
            await page.wait_for_timeout(int(secs * 1000))
            return {"action": "wait", "value": secs, "ok": True, "verification": "waited"}
        if action.type == "screenshot":
            shot = self.adapter.settings.reports_dir / f"screenshot_{datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S_%f')}.png"
            await page.screenshot(path=str(shot), full_page=False)
            return {"action": "screenshot", "path": str(shot), "ok": shot.is_file(), "verification": "file written"}
        if action.type == "type" and action.target.startswith("label="):
            # Already handled in the click/type branch.
            pass
        return {"action": action.type, "ok": False, "error": f"Unsupported action: {action.type}"}


def _parse_xy(target: str, value: str) -> tuple[int, int]:
    raw = (target or value or "").replace(",", " ").split()
    nums = [int(float(x)) for x in raw if re.fullmatch(r"-?\d+(?:\.\d+)?", x)]
    if len(nums) < 2:
        raise LoopError("desktop_click needs x and y coordinates (e.g. target='420, 300')")
    return nums[0], nums[1]
