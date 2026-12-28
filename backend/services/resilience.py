"""Resilience helpers: bounded retries, lightweight circuit breaker, and safe
async-to-sync coroutine execution."""
from __future__ import annotations

import asyncio
import concurrent.futures
import random
import threading
import time
from typing import Awaitable, Callable, TypeVar

T = TypeVar("T")


def run_coro_sync(coro: Awaitable[T], timeout: float | None = None) -> T:
    """Run an awaitable from sync code safely whether or not an event loop is running."""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        if timeout is not None:
            return asyncio.run(asyncio.wait_for(coro, timeout=timeout))
        return asyncio.run(coro)

    # Already inside a running event loop: execute in a dedicated worker thread.
    def _runner() -> T:
        if timeout is not None:
            return asyncio.run(asyncio.wait_for(coro, timeout=timeout))
        return asyncio.run(coro)

    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(_runner)
        return future.result(timeout=(timeout + 5.0) if timeout is not None else None)


def retry_sync(
    fn: Callable[[], T],
    *,
    retries: int = 2,
    base_delay_s: float = 0.25,
    max_delay_s: float = 5.0,
    retry_on: tuple[type[BaseException], ...] = (Exception,),
) -> T:
    """Call ``fn`` with bounded retries and exponential backoff + jitter."""
    attempts = max(1, retries + 1)
    last_exc: BaseException | None = None
    for attempt in range(attempts):
        try:
            return fn()
        except retry_on as exc:
            last_exc = exc
            if attempt + 1 >= attempts:
                break
            delay = min(max_delay_s, base_delay_s * (2 ** attempt))
            delay += random.uniform(0.0, delay * 0.25)
            time.sleep(delay)
    assert last_exc is not None
    raise last_exc


async def retry_async(
    fn: Callable[[], Awaitable[T]],
    *,
    retries: int = 2,
    base_delay_s: float = 0.25,
    max_delay_s: float = 5.0,
    retry_on: tuple[type[BaseException], ...] = (Exception,),
) -> T:
    """Await ``fn()`` with bounded retries and exponential backoff + jitter."""
    attempts = max(1, retries + 1)
    last_exc: BaseException | None = None
    for attempt in range(attempts):
        try:
            return await fn()
        except retry_on as exc:
            last_exc = exc
            if attempt + 1 >= attempts:
                break
            delay = min(max_delay_s, base_delay_s * (2 ** attempt))
            delay += random.uniform(0.0, delay * 0.25)
            await asyncio.sleep(delay)
    assert last_exc is not None
    raise last_exc


class CircuitBreaker:
    """Simple thread-safe circuit breaker for flaky external dependencies."""

    def __init__(self, *, failure_threshold: int = 5, reset_timeout_s: float = 30.0):
        self.failure_threshold = max(1, int(failure_threshold))
        self.reset_timeout_s = max(1.0, float(reset_timeout_s))
        self._failures = 0
        self._opened_at: float | None = None
        self._lock = threading.Lock()

    @property
    def state(self) -> str:
        with self._lock:
            if self._opened_at is None:
                return "closed"
            if (time.monotonic() - self._opened_at) >= self.reset_timeout_s:
                return "half_open"
            return "open"

    def allow(self) -> bool:
        return self.state != "open"

    def record_success(self) -> None:
        with self._lock:
            self._failures = 0
            self._opened_at = None

    def record_failure(self) -> None:
        with self._lock:
            self._failures += 1
            if self._failures >= self.failure_threshold:
                self._opened_at = time.monotonic()

    def reset(self) -> None:
        with self._lock:
            self._failures = 0
            self._opened_at = None
