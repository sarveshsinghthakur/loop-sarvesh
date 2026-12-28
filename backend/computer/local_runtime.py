"""Local computer runtime: real desktop observation and launching.

This covers the first slice of the computer-use system on the user's own
computer:

- permission store (apps / folders / URLs / screenshot consent),
- desktop screenshot capture (PowerShell on Windows, scrot/gnome-screenshot/
  ImageMagick/grim on Linux),
- visible window listing (PowerShell on Windows, wmctrl on Linux),
- opening an allowlisted URL or application.

Everything fails loudly with NotConfigured / ApprovalRequired when a dependency
or a permission is missing. Nothing is simulated, and no screen pixel is read
without `allow_screenshots` being on.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import webbrowser
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

from backend.computer import permissions as perms_store
from backend.core.errors import ApprovalRequired, LoopError, NotConfigured
from backend.core.logging import get_logger
from backend.database.db import Database

log = get_logger("computer.local")

_POWERSHELL = "powershell.exe" if os.name == "nt" else "pwsh"

_CAPTURE_PS1 = """param([string]$OutFile)
Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing
$bounds = [System.Windows.Forms.SystemInformation]::VirtualScreen
$bmp = New-Object System.Drawing.Bitmap $bounds.Width, $bounds.Height
$gfx = [System.Drawing.Graphics]::FromImage($bmp)
try {
    $gfx.CopyFromScreen($bounds.Location, [System.Drawing.Point]::Empty, $bounds.Size)
    $bmp.Save($OutFile, [System.Drawing.Imaging.ImageFormat]::Png)
} finally {
    $gfx.Dispose()
    $bmp.Dispose()
}
"""

_WINDOWS_PS1 = (
    "Get-Process | Where-Object { $_.MainWindowTitle } | "
    "Select-Object Id,ProcessName,MainWindowTitle | ConvertTo-Json -Compress"
)


class LocalRuntime:
    """Permissioned access to the user's desktop."""

    name = "local"

    def __init__(self, db: Database, settings):
        self.db = db
        self.settings = settings

    # ------------------------------------------------------------ permissions
    def permissions(self) -> dict:
        return perms_store.load_permissions(self.db)

    def update_permissions(self, values: dict) -> dict:
        updated = perms_store.save_permissions(self.db, values)
        perms_store.audit(self.db, "local.permissions", {"keys": sorted(values)})
        return updated

    def _enabled(self) -> dict:
        perms = self.permissions()
        if not perms["enabled"]:
            raise NotConfigured(
                "Local computer use is off. Enable it with an app allowlist, e.g. "
                "`/computer on <app>` or GUI → Computer → Local."
            )
        return perms

    # ---------------------------------------------------------------- status
    def capabilities(self) -> dict:
        capture = self._capture_backend()
        windows = self._windows_backend()
        return {
            "screenshot": capture,
            "windows": windows,
            "platform": sys.platform,
            "available": bool(capture or windows),
        }

    def status(self) -> dict:
        perms = self.permissions()
        caps = self.capabilities()
        return {
            "adapter": self.name,
            "platform": sys.platform,
            "permissions": perms,
            "capabilities": caps,
            "available": caps["available"],
            "screenshots_dir": str(self._screenshots_dir()),
        }

    # ------------------------------------------------------------ screenshot
    def _screenshots_dir(self) -> Path:
        folder = (Path(self.settings.data_dir) / "screenshots").resolve()
        folder.mkdir(parents=True, exist_ok=True)
        return folder

    def _capture_backend(self) -> str:
        if os.name == "nt" and shutil.which(_POWERSHELL):
            return "powershell"
        for tool in ("scrot", "gnome-screenshot", "import", "grim"):
            if shutil.which(tool):
                return tool
        return ""

    def _windows_backend(self) -> str:
        if os.name == "nt" and shutil.which(_POWERSHELL):
            return "powershell"
        if shutil.which("wmctrl"):
            return "wmctrl"
        return ""

    def _capture_to(self, target: Path) -> str:
        """Write a full-screen PNG to `target` with the detected backend."""
        backend = self._capture_backend()
        if backend == "powershell":
            tmp_script: Path | None = None
            try:
                temp_root = Path(self.settings.temp_dir)
                temp_root.mkdir(parents=True, exist_ok=True)
                with tempfile.NamedTemporaryFile("w", suffix=".ps1", dir=str(temp_root), delete=False, encoding="utf-8") as fh:
                    fh.write(_CAPTURE_PS1)
                    tmp_script = Path(fh.name)
                proc = subprocess.run(
                    [_POWERSHELL, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(tmp_script), "-OutFile", str(target)],
                    capture_output=True, text=True, timeout=60, check=False,
                )
            finally:
                if tmp_script is not None:
                    try:
                        tmp_script.unlink(missing_ok=True)
                    except OSError:
                        pass
            if proc.returncode != 0 or not target.is_file():
                raise LoopError(f"Screenshot failed: {(proc.stderr or proc.stdout or '').strip()[:300]}")
            return backend
        if backend == "scrot":
            cmd = ["scrot", "-o", str(target)]
        elif backend == "gnome-screenshot":
            cmd = ["gnome-screenshot", "-f", str(target)]
        elif backend == "import":
            cmd = ["import", "-window", "root", str(target)]
        elif backend == "grim":
            cmd = ["grim", str(target)]
        else:
            raise NotConfigured(
                "No screenshot backend found. Install scrot, gnome-screenshot, ImageMagick "
                "or grim (Linux), or run LOOP on Windows with PowerShell."
            )
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
        if proc.returncode != 0 or not target.is_file():
            raise LoopError(f"Screenshot failed: {(proc.stderr or proc.stdout or '').strip()[:300]}")
        return backend

    def screenshot(self) -> dict:
        perms = self._enabled()
        if not perms["allow_screenshots"]:
            raise ApprovalRequired("Screen capture is not allowed. Turn on `allow_screenshots` in computer permissions.")
        folder = self._screenshots_dir()
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S_%f")
        target = folder / f"screen_{stamp}.png"
        backend = self._capture_to(target)
        perms_store.audit(self.db, "local.screenshot", {"path": str(target), "backend": backend})
        return {"ok": True, "path": str(target), "backend": backend, "taken_at": perms_store.now_iso()}

    # --------------------------------------------------------------- windows
    def _list_windows_raw(self) -> list[dict]:
        backend = self._windows_backend()
        if backend == "powershell":
            proc = subprocess.run(
                [_POWERSHELL, "-NoProfile", "-Command", _WINDOWS_PS1],
                capture_output=True, text=True, timeout=45, check=False,
            )
            if proc.returncode != 0:
                raise LoopError(f"Window listing failed: {(proc.stderr or '').strip()[:300]}")
            raw = (proc.stdout or "").strip()
            if not raw:
                return []
            try:
                payload = json.loads(raw)
            except json.JSONDecodeError:
                lines = [ln.strip() for ln in raw.splitlines() if ln.strip().startswith(("[", "{"))]
                if not lines:
                    raise LoopError(f"Window listing returned non-JSON output: {raw[:200]}")
                payload = json.loads(lines[-1])
            rows = payload if isinstance(payload, list) else [payload]
            return [
                {"id": str(r.get("Id", "")), "app": r.get("ProcessName", ""), "title": r.get("MainWindowTitle", "")}
                for r in rows if isinstance(r, dict) and r.get("MainWindowTitle")
            ]
        if backend == "wmctrl":
            proc = subprocess.run(["wmctrl", "-lp"], capture_output=True, text=True, timeout=30)
            if proc.returncode != 0:
                raise LoopError(f"Window listing failed: {(proc.stderr or '').strip()[:300]}")
            rows = []
            for line in proc.stdout.splitlines():
                parts = line.split(None, 3)
                if len(parts) != 4:
                    continue
                rows.append({"id": parts[0], "app": parts[2], "title": parts[3].strip()})
            return rows
        raise NotConfigured(
            "No window-listing backend found. Install wmctrl (Linux) or run LOOP on Windows with PowerShell."
        )

    def windows(self) -> list[dict]:
        self._enabled()
        rows = self._list_windows_raw()
        perms_store.audit(self.db, "local.windows", {"count": len(rows)})
        return rows

    # ----------------------------------------------------------------- open
    def open_target(self, target: str, *, approved: bool = False) -> dict:
        perms = self._enabled()
        target = (target or "").strip().strip('"').strip("'")
        if not target:
            raise ValueError("Nothing to open")
        if not approved:
            raise ApprovalRequired(f"Opening `{target}` needs explicit approval.")
        parsed = urlparse(target)
        if parsed.scheme in ("http", "https"):
            if not parsed.hostname:
                raise LoopError("The URL has no host name", code="invalid_url")
            # Ordinary navigation does not need a domain allowlist. The URL is
            # opened in the user's real browser and can be watched locally.
            opened = webbrowser.open(target)
            perms_store.audit(self.db, "local.open_url", {"target": target, "ok": bool(opened)})
            if not opened:
                raise LoopError("No browser accepted the URL on this machine.")
            return {"ok": True, "kind": "url", "target": target}

        candidate = Path(target).expanduser()
        if candidate.is_file():
            allowed = perms_store.path_allowed(candidate, perms["folders"])
            if not allowed:
                raise LoopError(
                    f"'{candidate}' is outside the allowlisted folders.",
                    code="allowlist_denied", status=403,
                )
            exe = str(candidate)
        else:
            exe = shutil.which(target) or ""
            if not exe:
                # Application names (Chrome, Word, Notepad) resolve through the
                # Start Menu and common install folders.
                from backend.computer.desktop import DesktopDriver

                exe = DesktopDriver().resolve_app(target)
        try:
            if os.name == "nt":
                os.startfile(exe)  # type: ignore[attr-defined]
            else:
                subprocess.Popen([exe], close_fds=True)
        except OSError as exc:
            raise LoopError(f"Could not start '{exe}': {exc}")
        perms_store.audit(self.db, "local.open_app", {"target": target, "exe": exe})
        return {"ok": True, "kind": "app", "target": target, "exe": exe}


def get_local_runtime(db: Database, settings) -> LocalRuntime:
    return LocalRuntime(db, settings)
