"""System router: live host stats for the GUI inspector."""
from __future__ import annotations

import os
import platform
import time
from typing import Any

from fastapi import APIRouter, Depends

from backend.api.deps import require_token
from backend.core.config import APP_VERSION

router = APIRouter(dependencies=[Depends(require_token)])

_STARTED = time.monotonic()
_CPU_PREV: tuple[float, float] | None = None


def _cpu_percent() -> int:
    """Best-effort CPU usage, using psutil when present and OS counters otherwise."""
    global _CPU_PREV
    try:
        import psutil  # type: ignore

        return int(psutil.cpu_percent(interval=None))
    except Exception:  # noqa: BLE001 - optional dependency
        pass
    try:
        if os.name == "nt":
            import ctypes
            from ctypes import wintypes

            class FILETIME(ctypes.Structure):
                _fields_ = [("dwLowDateTime", wintypes.DWORD), ("dwHighDateTime", wintypes.DWORD)]

            idle, kernel, user = FILETIME(), FILETIME(), FILETIME()
            if not ctypes.windll.kernel32.GetSystemTimes(
                ctypes.byref(idle), ctypes.byref(kernel), ctypes.byref(user)
            ):
                return 0

            def secs(ft: FILETIME) -> float:
                value = (ft.dwHighDateTime << 32) | ft.dwLowDateTime
                return value / 10_000_000

            total_now = secs(kernel) + secs(user)
            idle_now = secs(idle)
            prev, _CPU_PREV = _CPU_PREV, (total_now, idle_now)
            if prev is None:
                return 0
            total = total_now - prev[0]
            idle_delta = idle_now - prev[1]
            if total <= 0:
                return 0
            return max(0, min(100, int(round(100 * (total - idle_delta) / total))))
        with open("/proc/stat", "r", encoding="utf-8") as handle:
            parts = [float(p) for p in handle.readline().split()[1:]]
        idle_now = parts[3] + (parts[4] if len(parts) > 4 else 0)
        total_now = sum(parts)
        prev, _CPU_PREV = _CPU_PREV, (total_now, idle_now)
        if prev is None:
            return 0
        total = total_now - prev[0]
        idle_delta = idle_now - prev[1]
        if total <= 0:
            return 0
        return max(0, min(100, int(round(100 * (total - idle_delta) / total))))
    except Exception:  # noqa: BLE001 - best effort
        return 0


def _memory_percent() -> int:
    """Best-effort system memory usage percentage."""
    try:
        import psutil  # type: ignore

        return int(psutil.virtual_memory().percent)
    except Exception:  # noqa: BLE001 - optional dependency
        pass
    try:
        if os.name == "nt":
            import ctypes

            class MEMORYSTATUSEX(ctypes.Structure):
                _fields_ = [
                    ("dwLength", ctypes.c_ulong),
                    ("dwMemoryLoad", ctypes.c_ulong),
                    ("ullTotalPhys", ctypes.c_ulonglong),
                    ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong),
                    ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong),
                    ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
                ]

            status = MEMORYSTATUSEX()
            status.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
                return int(status.dwMemoryLoad)
        with open("/proc/meminfo", "r", encoding="utf-8") as handle:
            values: dict[str, int] = {}
            for line in handle:
                key, _, rest = line.partition(":")
                num = rest.strip().split()
                if num and num[0].isdigit():
                    values[key] = int(num[0])
        total = values.get("MemTotal", 0)
        available = values.get("MemAvailable", values.get("MemFree", 0))
        if total:
            return int(round(100 * (total - available) / total))
    except Exception:  # noqa: BLE001 - best effort
        pass
    return 0


@router.get("")
def system_info() -> dict[str, Any]:
    elapsed = max(0, int(time.monotonic() - _STARTED))
    hours, rem = divmod(elapsed, 3600)
    minutes, seconds = divmod(rem, 60)
    return {
        "cpu": _cpu_percent(),
        "memory": _memory_percent(),
        "uptime": f"{hours:02d}:{minutes:02d}:{seconds:02d}",
        "platform": platform.system() or "Local",
        "version": APP_VERSION,
    }
