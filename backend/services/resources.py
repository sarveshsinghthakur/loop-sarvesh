"""Real local CPU, memory, disk, and process resource metrics.

Uses ``psutil`` when installed, with stdlib fallbacks on Windows and Linux.
Metrics that cannot be read are explicitly reported as ``None`` / ``unavailable``
— no values or provider costs are ever fabricated.
"""
from __future__ import annotations

import os
import platform
import shutil
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

_START_TIME = time.time()


def _system_memory_windows() -> dict[str, Any] | None:
    try:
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
                ("sullAvailExtendedVirtual", ctypes.c_ulonglong),
            ]

        stat = MEMORYSTATUSEX()
        stat.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat)):
            total = int(stat.ullTotalPhys)
            avail = int(stat.ullAvailPhys)
            used = max(0, total - avail)
            return {
                "total_bytes": total,
                "available_bytes": avail,
                "used_bytes": used,
                "percent": round((used / total) * 100.0, 1) if total else None,
                "source": "windows_global_memory_status",
            }
    except Exception:
        pass
    return None


def _system_memory_proc() -> dict[str, Any] | None:
    meminfo = Path("/proc/meminfo")
    if not meminfo.is_file():
        return None
    try:
        values: dict[str, int] = {}
        for line in meminfo.read_text(encoding="utf-8", errors="ignore").splitlines():
            parts = line.split()
            if len(parts) >= 2 and parts[0].endswith(":"):
                values[parts[0][:-1]] = int(parts[1]) * 1024
        total = values.get("MemTotal", 0)
        avail = values.get("MemAvailable", values.get("MemFree", 0))
        if not total:
            return None
        used = max(0, total - avail)
        return {
            "total_bytes": total,
            "available_bytes": avail,
            "used_bytes": used,
            "percent": round((used / total) * 100.0, 1),
            "source": "proc_meminfo",
        }
    except Exception:
        return None


def get_resource_metrics(data_dir: str | Path | None = None) -> dict[str, Any]:
    """Collect real local CPU, memory, disk, and process metrics."""
    cpu_count = os.cpu_count()
    cpu_percent: float | None = None
    memory: dict[str, Any] | None = None
    process_info: dict[str, Any] = {
        "pid": os.getpid(),
        "rss_bytes": None,
        "cpu_percent": None,
        "threads": None,
        "uptime_s": round(max(0.0, time.time() - _START_TIME), 1),
    }

    try:
        import psutil  # type: ignore

        cpu_percent = round(float(psutil.cpu_percent(interval=None)), 1)
        vm = psutil.virtual_memory()
        memory = {
            "total_bytes": int(vm.total),
            "available_bytes": int(vm.available),
            "used_bytes": int(vm.used),
            "percent": round(float(vm.percent), 1),
            "source": "psutil",
        }
        proc = psutil.Process(os.getpid())
        mem_info = proc.memory_info()
        process_info["rss_bytes"] = int(mem_info.rss)
        process_info["cpu_percent"] = round(float(proc.cpu_percent(interval=None)), 1)
        process_info["threads"] = int(proc.num_threads())
        source = "psutil"
    except Exception:
        source = "stdlib"
        if os.name == "nt":
            memory = _system_memory_windows()
        else:
            memory = _system_memory_proc()

    disk_target = Path(data_dir) if data_dir else Path.cwd()
    disk: dict[str, Any] | None = None
    try:
        if not disk_target.exists():
            disk_target = disk_target.parent
        usage = shutil.disk_usage(disk_target)
        disk = {
            "path": str(disk_target),
            "total_bytes": int(usage.total),
            "used_bytes": int(usage.used),
            "free_bytes": int(usage.free),
            "percent": round((usage.used / usage.total) * 100.0, 1) if usage.total else None,
        }
    except OSError:
        disk = None

    return {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "platform": platform.platform(),
        "python": platform.python_version(),
        "source": source,
        "cpu": {
            "cores": cpu_count,
            "percent": cpu_percent,
            "available": cpu_percent is not None,
        },
        "memory": memory or {"available": False},
        "disk": disk or {"available": False},
        "process": process_info,
        "cost": {
            "available": False,
            "reason": "Provider billing/cost tracking is not connected; LOOP does not fabricate cost estimates.",
        },
    }
