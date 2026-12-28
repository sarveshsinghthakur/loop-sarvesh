"""Workflow recorder and replay.

Records real interaction events (from the API/CLI or a Playwright page that
LOOP opened), removes secret input values, saves the result as a normal LOOP
workflow, and can generate a Playwright/Python script or a natural-language
instruction.

Secret fields (password, token, OTP, card…) are recorded as `[redacted]` and
never replayed automatically.
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timezone

from sqlalchemy import select

from backend.computer.adapter import coerce_action
from backend.core.errors import LoopError
from backend.database.db import Database
from backend.database.models import OperatorRecording

ACTION_TYPES = ("navigate", "click", "type", "press", "scroll", "wait", "screenshot")
_SECRET_HINTS = ("password", "passwd", "secret", "token", "otp", "cvv", "card", "ssn", "security-code", "auth")

# Runs in the page. Only collects element facts; values of secret fields are
# dropped before they leave the browser.
_CAPTURE_JS = """
(() => {
  if (window.__loopRecorderInstalled) return;
  window.__loopRecorderInstalled = true;
  window.__loopRecorded = window.__loopRecorded || [];
  const css = (el) => {
    if (el.id) return '#' + CSS.escape(el.id);
    if (el.getAttribute('data-testid')) return '[data-testid="' + el.getAttribute('data-testid') + '"]';
    if (el.getAttribute('name')) return el.tagName.toLowerCase() + '[name="' + el.getAttribute('name') + '"]';
    return el.tagName.toLowerCase();
  };
  const sensitive = (el) => {
    const t = ((el.type || '') + ' ' + (el.name || '') + ' ' + (el.id || '') + ' ' + (el.getAttribute('aria-label') || '')).toLowerCase();
    return /password|passwd|secret|token|otp|cvv|card|ssn|security-code|auth/.test(t);
  };
  document.addEventListener('click', (ev) => {
    const el = ev.target.closest('a,button,input,select,textarea,[role=button]');
    if (!el) return;
    window.__loopRecorded.push({type: 'click', target: css(el), description: (el.innerText || el.getAttribute('aria-label') || el.tagName).trim().slice(0, 120)});
  }, true);
  document.addEventListener('change', (ev) => {
    const el = ev.target;
    if (!el || !('value' in el)) return;
    const secret = sensitive(el);
    window.__loopRecorded.push({type: 'type', target: css(el), value: secret ? '[redacted]' : String(el.value).slice(0, 300), sensitive: secret, description: (el.getAttribute('aria-label') || el.name || el.tagName).slice(0, 120)});
  }, true);
})();
"""


def _iso(value):
    return value.isoformat() if value else None


def is_secret_field(selector: str, description: str = "") -> bool:
    text = f"{selector} {description}".lower()
    return any(h in text for h in _SECRET_HINTS)


class RecorderService:
    def __init__(self, db: Database, services=None):
        self.db = db
        self._services = services

    @property
    def services(self):
        if self._services is None:
            from backend.services.container import get_services

            self._services = get_services()
        return self._services

    # ----------------------------------------------------------------- read
    @staticmethod
    def _serialize(row: OperatorRecording) -> dict:
        return {
            "id": row.id,
            "name": row.name,
            "status": row.status,
            "events": row.events or [],
            "event_count": len(row.events or []),
            "redacted": row.redacted,
            "workflow_id": row.workflow_id,
            "created_at": _iso(row.created_at),
            "updated_at": _iso(row.updated_at),
        }

    def list(self) -> list[dict]:
        with self.db.session() as s:
            rows = s.execute(select(OperatorRecording).order_by(OperatorRecording.created_at.desc())).scalars().all()
            return [self._serialize(r) for r in rows]

    def get(self, recording_id: str) -> dict | None:
        with self.db.session() as s:
            row = s.get(OperatorRecording, recording_id)
            return self._serialize(row) if row else None

    def active(self) -> dict | None:
        with self.db.session() as s:
            row = s.execute(
                select(OperatorRecording).where(OperatorRecording.status.in_(("recording", "paused"))).order_by(OperatorRecording.created_at.desc())
            ).scalars().first()
            return self._serialize(row) if row else None

    # ---------------------------------------------------------------- control
    def start(self, name: str = "Recording") -> dict:
        current = self.active()
        if current:
            raise LoopError(f"Recording '{current['name']}' is already {current['status']}. Stop it first.", code="recording_active")
        with self.db.session() as s:
            row = OperatorRecording(name=name or "Recording", status="recording", events=[])
            s.add(row)
            s.flush()
            return self._serialize(row)

    def pause(self, recording_id: str | None = None) -> dict:
        return self._set_status(recording_id, "paused")

    def resume(self, recording_id: str | None = None) -> dict:
        return self._set_status(recording_id, "recording")

    def stop(self, recording_id: str | None = None) -> dict:
        return self._set_status(recording_id, "stopped")

    def _set_status(self, recording_id: str | None, status: str) -> dict:
        with self.db.session() as s:
            row = s.get(OperatorRecording, recording_id) if recording_id else s.execute(
                select(OperatorRecording).where(OperatorRecording.status.in_(("recording", "paused"))).order_by(OperatorRecording.created_at.desc())
            ).scalars().first()
            if not row:
                raise ValueError("No active recording")
            if status == "stopped" and row.status == "stopped":
                return self._serialize(row)
            if status != "stopped" and row.status == "stopped":
                raise ValueError("This recording is already stopped")
            row.status = status
            return self._serialize(row)

    def add(self, event_type: str, *, target: str = "", value: str = "", description: str = "", url: str = "") -> dict:
        kind = (event_type or "").strip().lower()
        if kind not in ACTION_TYPES:
            raise ValueError(f"Unsupported action '{event_type}'. Use one of {ACTION_TYPES}")
        with self.db.session() as s:
            row = s.execute(
                select(OperatorRecording).where(OperatorRecording.status == "recording").order_by(OperatorRecording.created_at.desc())
            ).scalars().first()
            if not row:
                raise ValueError("Recording is not active")
            redacted = False
            if kind == "type" and is_secret_field(target, description):
                value = "[redacted]"
                redacted = True
            events = list(row.events or [])
            events.append({
                "type": kind, "target": target, "value": value,
                "description": description or kind, "url": url,
                "sensitive": redacted, "ts": datetime.now(timezone.utc).isoformat(),
            })
            row.events = events
            if redacted:
                row.redacted += 1
            return self._serialize(row)

    # ------------------------------------------------------- page capture
    @staticmethod
    async def install_capture(page) -> None:
        """Install click/change listeners in a Playwright page LOOP controls."""
        await page.add_init_script(_CAPTURE_JS)
        try:
            await page.evaluate(_CAPTURE_JS)
        except Exception:  # noqa: BLE001 - page may not be ready yet
            pass

    async def drain_capture(self, page) -> int:
        """Copy browser-recorded events into the active recording."""
        try:
            raw = await page.evaluate("() => { const r = window.__loopRecorded || []; window.__loopRecorded = []; return r; }")
        except Exception:  # noqa: BLE001
            return 0
        count = 0
        for item in raw or []:
            if not isinstance(item, dict):
                continue
            try:
                self.add(
                    item.get("type", ""), target=item.get("target", ""),
                    value=item.get("value", ""), description=item.get("description", ""),
                    url=item.get("url", ""),
                )
                count += 1
            except ValueError:
                continue
        return count

    # --------------------------------------------------------------- compile
    @staticmethod
    def actions(recording: dict) -> list[dict]:
        out = []
        for e in recording.get("events") or []:
            if e.get("type") not in ACTION_TYPES:
                continue
            action = {
                "type": e["type"], "target": e.get("target", ""),
                "value": e.get("value", ""), "description": e.get("description", ""),
            }
            if coerce_action(action).type:
                out.append(action)
        return out

    def compile_steps(self, recording: dict) -> list[dict]:
        actions = self.actions(recording)
        if not actions:
            raise ValueError("Nothing to save: the recording has no browser actions")
        if any(a.get("value") == "[redacted]" for a in actions):
            note = "One or more fields were redacted. Fill those fields manually when the workflow reaches them."
        else:
            note = "Review the recorded browser actions before the first run."
        return [
            {"type": "approval", "message": note},
            {"type": "browser", "actions": actions},
        ]

    def save(self, recording_id: str, *, name: str = "", description: str = "", tags: list | None = None) -> dict:
        recording = self.get(recording_id)
        if not recording:
            raise ValueError("Recording not found")
        workflow = self.services.workflows.create(
            name=name or recording["name"],
            description=description or f"Recorded workflow with {recording['event_count']} events",
            trigger={"type": "manual", "tags": tags or [], "source": "recording", "recording_id": recording_id},
            steps=self.compile_steps(recording),
        )
        with self.db.session() as s:
            row = s.get(OperatorRecording, recording_id)
            if row:
                row.workflow_id = workflow["id"]
                row.status = "stopped"
        return workflow

    # --------------------------------------------------------------- replay
    def replay(self, recording_id: str, *, approved: bool = False) -> dict:
        recording = self.get(recording_id)
        if not recording:
            raise ValueError("Recording not found")
        actions = self.actions(recording)
        if not actions:
            raise ValueError("This recording has no replayable actions")
        if any(a.get("value") == "[redacted]" for a in actions) and approved:
            raise LoopError(
                "This recording contains redacted input. Replay it with the fields filled manually; "
                "LOOP will not type stored secrets.",
                code="redacted_input",
            )
        return self.services.operator.run_browser(actions, approved=approved, name=f"Replay: {recording['name']}", task_kind="recording")

    # ------------------------------------------------------------ generation
    @staticmethod
    def to_playwright(recording: dict) -> str:
        actions = RecorderService.actions(recording)
        lines = [
            '"""Generated by LOOP workflow recorder. Review before running."""',
            "import asyncio",
            "",
            "from playwright.async_api import async_playwright",
            "",
            "",
            "async def main() -> None:",
            "    async with async_playwright() as p:",
            "        browser = await p.chromium.launch(headless=True)",
            "        page = await browser.new_page()",
        ]
        for a in actions:
            kind, target, value = a["type"], a["target"], a["value"]
            if kind == "navigate":
                lines.append(f"        await page.goto({json.dumps(target)})")
            elif kind == "click":
                lines.append(f"        await page.click({json.dumps(target)})")
            elif kind == "type":
                if value == "[redacted]":
                    lines.append(f"        # REDACTED: fill {json.dumps(target)} manually")
                else:
                    lines.append(f"        await page.fill({json.dumps(target)}, {json.dumps(value)})")
            elif kind == "press":
                lines.append(f"        await page.keyboard.press({json.dumps(value or 'Enter')})")
            elif kind == "scroll":
                lines.append(f"        await page.mouse.wheel(0, {int(float(value or 600))})")
            elif kind == "wait":
                lines.append(f"        await page.wait_for_timeout(int({float(value or 1)} * 1000))")
            elif kind == "screenshot":
                lines.append("        await page.screenshot(path='screenshot.png', full_page=True)")
            lines.append("        await page.wait_for_timeout(150)")
        lines += ["        await browser.close()", "", "", "if __name__ == '__main__':", "    asyncio.run(main())", ""]
        return "\n".join(lines)

    @staticmethod
    def to_instruction(recording: dict) -> str:
        parts = []
        for a in RecorderService.actions(recording):
            kind, target, value = a["type"], a["target"], a["value"]
            if kind == "navigate":
                parts.append(f"Open {target}")
            elif kind == "click":
                parts.append(f"click \"{target}\"")
            elif kind == "type":
                parts.append(f"type \"[redacted]\" into \"{target}\"" if value == "[redacted]" else f"type \"{value}\" into \"{target}\"")
            elif kind == "press":
                parts.append(f"press \"{value}\"")
            elif kind == "scroll":
                parts.append(f"scroll down {abs(int(float(value or 600)))}")
            elif kind == "wait":
                parts.append(f"wait {value}")
            elif kind == "screenshot":
                parts.append("take a screenshot")
        if not parts:
            return "The recording is empty."
        return "; ".join(parts) + "."
