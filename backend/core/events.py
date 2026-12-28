"""In-process event bus for live task updates (WebSocket fan-out).

Async-safe publish from worker threads via loop.call_soon_threadsafe.
"""
from __future__ import annotations

import asyncio
import time
from collections import deque
from typing import Any


class EventBus:
    def __init__(self, history: int = 500):
        self._subscribers: set[asyncio.Queue] = set()
        self._history: deque[dict] = deque(maxlen=history)
        self._loop: asyncio.AbstractEventLoop | None = None

    def bind_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop

    def subscribe(self) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=1000)
        self._subscribers.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue) -> None:
        self._subscribers.discard(q)

    def publish(self, event_type: str, data: dict[str, Any] | None = None) -> None:
        event = {"type": event_type, "ts": time.time(), "data": data or {}}
        self._history.append(event)
        loop = self._loop
        if loop is None or loop.is_closed():
            return
        try:
            if loop.is_running():
                loop.call_soon_threadsafe(self._dispatch, event)
            else:
                self._dispatch(event)
        except RuntimeError:
            pass

    def _dispatch(self, event: dict) -> None:
        for q in list(self._subscribers):
            try:
                q.put_nowait(event)
            except asyncio.QueueFull:
                self._subscribers.discard(q)

    def recent(self, limit: int = 100) -> list[dict]:
        return list(self._history)[-limit:]


_bus: EventBus | None = None


def get_bus() -> EventBus:
    global _bus
    if _bus is None:
        _bus = EventBus()
    return _bus