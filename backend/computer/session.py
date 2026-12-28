"""Live computer-use sessions.

One session records what LOOP is doing on the user's computer right now:
the task, the current action, the current application/URL, progress, the
latest real screen frame, and the control state (LOOP or the user).

Frames are real PNGs written by Playwright (browser page) or the desktop
capture backend. The GUI polls the session and shows the latest frame. No
frame is fabricated or replayed from an old task: every write replaces the
previous frame of the same session.
"""
from __future__ import annotations

import hashlib
import io
import re
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path

from backend.core.logging import get_logger

log = get_logger("computer.session")

ACTIVE = {"STARTING", "RUNNING", "PAUSED", "WAITING_FOR_APPROVAL", "WAITING_FOR_REVIEW"}
_SAFE_SESSION_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,80}$")
DEFAULT_MAX_FRAME_WIDTH = 1440


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _optimize_png(png: bytes, *, max_width: int = DEFAULT_MAX_FRAME_WIDTH) -> bytes:
    """Resize oversized PNG frames and apply fast lossless compression.

    Returns the original bytes unchanged if Pillow is unavailable or the
    frame is already compact. Never fabricates image data.
    """
    if not png or max_width <= 0:
        return png
    try:
        from PIL import Image  # type: ignore

        with Image.open(io.BytesIO(png)) as img:
            w, h = img.size
            needs_resize = w > max_width
            if not needs_resize and len(png) < 120_000:
                return png
            if needs_resize:
                new_h = max(1, int(h * (max_width / w)))
                img = img.resize((max_width, new_h), Image.Resampling.BILINEAR)
            out = io.BytesIO()
            img.save(out, format="PNG", compress_level=3)
            optimized = out.getvalue()
            return optimized if len(optimized) < len(png) else png
    except Exception:  # noqa: BLE001 - optimization must never drop real frames
        return png


class SessionManager:
    """Thread-safe in-memory session store with a frame file per session."""

    def __init__(self, settings, bus=None):
        self.settings = settings
        self.bus = bus
        self._lock = threading.RLock()
        self._sessions: dict[str, dict] = {}

    # ------------------------------------------------------------- storage
    def _root(self) -> Path:
        root = (Path(self.settings.data_dir) / "sessions").resolve()
        root.mkdir(parents=True, exist_ok=True)
        return root

    def frame_dir(self, session_id: str) -> Path:
        sid = str(session_id or "").strip()
        if not _SAFE_SESSION_ID_RE.fullmatch(sid):
            raise ValueError(f"Invalid session id: {session_id!r}")
        root = self._root()
        folder = (root / sid).resolve()
        if folder == root or not folder.is_relative_to(root):
            raise ValueError(f"Invalid session id path: {session_id!r}")
        folder.mkdir(parents=True, exist_ok=True)
        return folder

    def frame_path(self, session_id: str) -> Path:
        return self.frame_dir(session_id) / "frame.png"

    # ------------------------------------------------------------- lifecycle
    def create(self, task: str, *, kind: str = "browser", task_id: str | None = None) -> dict:
        sid = uuid.uuid4().hex
        state = {
            "id": sid,
            "task_id": task_id or "",
            "task": (task or "").strip()[:2000],
            "kind": kind,
            "status": "STARTING",
            "current_action": "Preparing the computer runtime",
            "current_app": "",
            "url": "",
            "title": "",
            "progress": {"done": 0, "total": 0},
            "steps": [],
            "control": "loop",
            "paused": False,
            "stop_requested": False,
            "takeover_requested": False,
            "error": "",
            "result": None,
            "frame_at": "",
            "frame_path": "",
            "frame_hash": "",
            "frame_size": 0,
            "frame_skipped": 0,
            "started_at": _now(),
            "updated_at": _now(),
        }
        with self._lock:
            self._sessions[sid] = state
        self._publish(state)
        return dict(state)

    def get(self, session_id: str) -> dict | None:
        with self._lock:
            state = self._sessions.get(session_id)
            return dict(state) if state else None

    def current(self) -> dict | None:
        with self._lock:
            if not self._sessions:
                return None
            latest = max(self._sessions.values(), key=lambda s: s["started_at"])
            return dict(latest)

    def list(self, limit: int = 20) -> list[dict]:
        with self._lock:
            rows = sorted(self._sessions.values(), key=lambda s: s["started_at"], reverse=True)
            return [dict(r) for r in rows[:limit]]

    def update(self, session_id: str, **fields) -> dict | None:
        with self._lock:
            state = self._sessions.get(session_id)
            if not state:
                return None
            for key, value in fields.items():
                if key in state:
                    state[key] = value
            state["updated_at"] = _now()
            snapshot = dict(state)
        self._publish(snapshot)
        return snapshot

    def set_steps(self, session_id: str, steps: list[dict]) -> None:
        self.update(session_id, steps=steps, progress={"done": 0, "total": len(steps)})

    def step(self, session_id: str, index: int, *, status: str, message: str = "", action: str = "") -> None:
        with self._lock:
            state = self._sessions.get(session_id)
            if not state:
                return
            steps = [dict(s) for s in state.get("steps") or []]
            while len(steps) <= index:
                steps.append({"title": f"Step {len(steps) + 1}", "status": "pending"})
            steps[index].update({"status": status})
            if message:
                steps[index]["message"] = message[:500]
            done = sum(1 for s in steps if s.get("status") in ("done", "skipped", "failed"))
            state["steps"] = steps
            state["progress"] = {"done": done, "total": len(steps)}
            if action:
                state["current_action"] = action[:600]
            state["updated_at"] = _now()
            snapshot = dict(state)
        self._publish(snapshot)

    # --------------------------------------------------------------- control
    def pause(self, session_id: str) -> dict | None:
        state = self.update(session_id, paused=True, status="PAUSED", current_action="Paused by the user")
        return state

    def resume(self, session_id: str) -> dict | None:
        return self.update(session_id, paused=False, status="RUNNING", current_action="Resumed by the user")

    def stop(self, session_id: str) -> dict | None:
        return self.update(session_id, stop_requested=True, status="STOPPED", current_action="Stopped by the user")

    def take_control(self, session_id: str) -> dict | None:
        return self.update(
            session_id, takeover_requested=True, control="user",
            current_action="Manual control: LOOP is paused until you return control",
        )

    def return_control(self, session_id: str) -> dict | None:
        return self.update(
            session_id, takeover_requested=False, control="loop",
            current_action="Control returned to LOOP",
        )

    # ---------------------------------------------------------------- frames
    def write_frame(
        self,
        session_id: str,
        png: bytes,
        *,
        app: str = "",
        url: str = "",
        title: str = "",
        optimize: bool = True,
        max_width: int = DEFAULT_MAX_FRAME_WIDTH,
    ) -> str:
        target = self.frame_path(session_id)
        data = _optimize_png(png, max_width=max_width) if optimize else png
        digest = hashlib.sha256(data).hexdigest()
        fields: dict = {}
        if app:
            fields["current_app"] = app
        if url:
            fields["url"] = url
        if title:
            fields["title"] = title

        with self._lock:
            existing = self._sessions.get(session_id)
            prev_hash = existing.get("frame_hash", "") if existing else ""
            prev_skipped = int(existing.get("frame_skipped", 0)) if existing else 0

        if prev_hash and digest == prev_hash and target.is_file():
            fields["frame_skipped"] = prev_skipped + 1
            fields["frame_at"] = _now()
            fields["frame_path"] = str(target)
            self.update(session_id, **fields)
            return str(target)

        temp = target.with_suffix(".tmp")
        temp.write_bytes(data)
        temp.replace(target)
        fields.update({
            "frame_at": _now(),
            "frame_path": str(target),
            "frame_hash": digest,
            "frame_size": len(data),
        })
        self.update(session_id, **fields)
        return str(target)

    # -------------------------------------------------------------- events
    def _publish(self, state: dict) -> None:
        if not self.bus:
            return
        try:
            self.bus.publish("computer.session", {
                "id": state["id"], "status": state["status"], "task": state["task"],
                "current_action": state["current_action"], "current_app": state["current_app"],
                "url": state["url"], "progress": state["progress"],
            })
        except Exception as exc:  # noqa: BLE001 - UI events must not break a task
            log.debug("session publish failed: %s", exc)
