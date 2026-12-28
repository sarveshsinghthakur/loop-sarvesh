"""Real desktop automation for the local computer runtime.

Windows:
- window discovery/activation (Win32 EnumWindows / SetForegroundWindow),
- mouse click, scroll and Unicode text input (Win32 SendInput),
- key combinations (hotkeys),
- Windows UI Automation (UIA) element search/invoke through
  UIAutomationClient in PowerShell,
- application launch through the Start Menu, PATH or a known executable.

Linux uses xdotool when it is installed. Every missing dependency raises
NotConfigured; nothing is simulated.
"""
from __future__ import annotations

import ctypes
from ctypes import wintypes
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from backend.core.errors import LoopError, NotConfigured
from backend.core.logging import get_logger

log = get_logger("computer.desktop")

_IS_WIN = os.name == "nt"
_POWERSHELL = "powershell.exe" if _IS_WIN else "pwsh"

_APP_ALIASES = {
    "chrome": ["chrome", "Google Chrome"],
    "google chrome": ["chrome", "Google Chrome"],
    "edge": ["msedge", "Microsoft Edge"],
    "firefox": ["firefox", "Firefox"],
    "notepad": ["notepad", "Notepad"],
    "word": ["winword", "Microsoft Word"],
    "microsoft word": ["winword", "Microsoft Word"],
    "excel": ["excel", "Microsoft Excel"],
    "powerpoint": ["powerpnt", "Microsoft PowerPoint"],
    "calculator": ["calc", "Calculator"],
    "explorer": ["explorer", "File Explorer"],
    "vscode": ["code", "Visual Studio Code"],
    "vs code": ["code", "Visual Studio Code"],
    "terminal": ["wt", "Windows Terminal"],
    "cmd": ["cmd"],
    "paint": ["mspaint", "Paint"],
}

_UIA_PS1 = r"""param([string]$Mode, [string]$Name, [string]$Value, [int]$TimeoutMs = 4000)
Add-Type -AssemblyName UIAutomationClient
Add-Type -AssemblyName UIAutomationTypes
$root = [System.Windows.Automation.AutomationElement]::RootElement
$cond = New-Object System.Windows.Automation.OrCondition(
    (New-Object System.Windows.Automation.PropertyCondition([System.Windows.Automation.AutomationElement]::NameProperty, $Name)),
    (New-Object System.Windows.Automation.PropertyCondition([System.Windows.Automation.AutomationElement]::AutomationIdProperty, $Name))
)
$deadline = [DateTime]::UtcNow.AddMilliseconds($TimeoutMs)
$el = $null
while (-not $el -and [DateTime]::UtcNow -lt $deadline) {
    $el = $root.FindFirst([System.Windows.Automation.TreeScope]::Descendants, $cond)
    if (-not $el) { Start-Sleep -Milliseconds 200 }
}
if (-not $el) { Write-Output '{"ok":false,"error":"element not found"}'; exit 0 }
$info = @{ ok = $true; name = $el.Current.Name; id = $el.Current.AutomationId; type = $el.Current.ControlType.ProgrammaticName }
if ($Mode -eq "invoke") {
    $pattern = $null
    if ($el.TryGetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern, [ref]$pattern)) {
        $pattern.Invoke()
    } elseif ($el.TryGetCurrentPattern([System.Windows.Automation.SelectionItemPattern]::Pattern, [ref]$pattern)) {
        $pattern.Select()
    } else {
        $info.ok = $false; $info.error = "element has no invoke or selection pattern"
    }
} elseif ($Mode -eq "set") {
    $pattern = $null
    if ($el.TryGetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern, [ref]$pattern)) {
        $pattern.SetValue($Value)
    } else {
        $info.ok = $false; $info.error = "element has no value pattern"
    }
}
$info | ConvertTo-Json -Compress
"""


class DesktopDriver:
    """Native application control on the user's own computer."""

    name = "windows-uia" if _IS_WIN else "xdotool"

    # ------------------------------------------------------------ capabilities
    def available(self) -> tuple[bool, str]:
        if _IS_WIN:
            return True, ""
        if shutil.which("xdotool"):
            return True, ""
        return False, "Desktop control needs Windows or xdotool on Linux. Install xdotool."

    def _require(self) -> None:
        ok, reason = self.available()
        if not ok:
            raise NotConfigured(reason)

    # ---------------------------------------------------------------- windows
    def windows(self) -> list[dict]:
        self._require()
        if _IS_WIN:
            return self._windows_win()
        return self._windows_xdotool()

    def _windows_win(self) -> list[dict]:
        user32 = ctypes.windll.user32
        rows: list[dict] = []
        fg = user32.GetForegroundWindow()

        @ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
        def callback(hwnd, _lparam):
            try:
                if not user32.IsWindowVisible(hwnd):
                    return True
                length = user32.GetWindowTextLengthW(hwnd)
                if length <= 0:
                    return True
                buf = ctypes.create_unicode_buffer(length + 1)
                copied = user32.GetWindowTextW(hwnd, buf, length + 1)
                if copied <= 0:
                    return True
                rect = wintypes.RECT()
                user32.GetWindowRect(hwnd, ctypes.byref(rect))
                pid = ctypes.c_ulong()
                user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                rows.append({
                    "id": str(hwnd), "title": buf.value,
                    "app": str(pid.value), "pid": int(pid.value),
                    "rect": {"x": rect.left, "y": rect.top, "width": rect.right - rect.left, "height": rect.bottom - rect.top},
                    "active": bool(fg == hwnd),
                })
            except Exception as exc:  # noqa: BLE001
                log.debug("EnumWindows callback skipped window: %s", exc)
            return True

        user32.EnumWindows(callback, 0)
        return rows

    def _windows_xdotool(self) -> list[dict]:
        proc = subprocess.run(["xdotool", "search", "--onlyvisible", "--name", "."], capture_output=True, text=True, timeout=20, check=False)
        rows = []
        for wid in proc.stdout.split():
            title_proc = subprocess.run(["xdotool", "getwindowname", wid], capture_output=True, text=True, timeout=10, check=False)
            rows.append({"id": wid, "title": title_proc.stdout.strip(), "app": "", "active": False})
        return rows

    def focus_window(self, match: str) -> dict:
        self._require()
        match = (match or "").strip()
        if not match:
            raise LoopError("A window title is required")
        if _IS_WIN:
            user32 = ctypes.windll.user32
            found: list[tuple[int, str]] = []

            @ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
            def callback(hwnd, _lparam):
                if not user32.IsWindowVisible(hwnd):
                    return True
                length = user32.GetWindowTextLengthW(hwnd)
                if length <= 0:
                    return True
                buf = ctypes.create_unicode_buffer(length + 1)
                user32.GetWindowTextW(hwnd, buf, length + 1)
                if match.lower() in buf.value.lower():
                    found.append((hwnd, buf.value))
                return True

            user32.EnumWindows(callback, 0)
            if not found:
                raise LoopError(f"No visible window matches '{match}'")
            hwnd, title = found[0]
            user32.ShowWindow(hwnd, 9)  # SW_RESTORE
            user32.SetForegroundWindow(hwnd)
            # Poll until the target window becomes foreground (bounded at 0.5s).
            deadline = time.monotonic() + 0.5
            while time.monotonic() < deadline:
                if user32.GetForegroundWindow() == hwnd:
                    break
                time.sleep(0.02)
            return {"ok": True, "window": title, "id": str(hwnd), "focused": bool(user32.GetForegroundWindow() == hwnd)}
        proc = subprocess.run(["xdotool", "search", "--onlyvisible", "--name", match], capture_output=True, text=True, timeout=20)
        ids = proc.stdout.split()
        if not ids:
            raise LoopError(f"No visible window matches '{match}'")
        subprocess.run(["xdotool", "windowactivate", ids[0]], capture_output=True, text=True, timeout=10)
        return {"ok": True, "window": match, "id": ids[0]}

    # ------------------------------------------------------------------ input
    def click(self, x: int, y: int, *, double: bool = False, button: str = "left") -> dict:
        self._require()
        if _IS_WIN:
            user32 = ctypes.windll.user32
            user32.SetCursorPos(int(x), int(y))
            time.sleep(0.02)
            down, up = (0x0008, 0x0010) if button == "right" else (0x0002, 0x0004)
            user32.mouse_event(down, 0, 0, 0, 0)
            user32.mouse_event(up, 0, 0, 0, 0)
            if double:
                time.sleep(0.05)
                user32.mouse_event(down, 0, 0, 0, 0)
                user32.mouse_event(up, 0, 0, 0, 0)
        else:
            cmd = ["xdotool", "mousemove", str(x), str(y), "click"]
            if double:
                cmd.append("--repeat")
                cmd.append("2")
            cmd.append("3" if button == "right" else "1")
            subprocess.run(cmd, capture_output=True, text=True, timeout=15)
        return {"ok": True, "x": x, "y": y, "double": double, "button": button}

    def scroll(self, amount: int) -> dict:
        self._require()
        if _IS_WIN:
            user32 = ctypes.windll.user32
            delta = int(amount) * 120
            user32.mouse_event(0x0800, 0, 0, delta, 0)
        else:
            subprocess.run(["xdotool", "click", "5" if amount < 0 else "4"], capture_output=True, text=True, timeout=15)
        return {"ok": True, "amount": amount}

    def _send_unicode(self, text: str) -> None:
        if not text:
            return
        user32 = ctypes.windll.user32

        class KEYBDINPUT(ctypes.Structure):
            _fields_ = [("wVk", ctypes.c_ushort), ("wScan", ctypes.c_ushort),
                        ("dwFlags", ctypes.c_ulong), ("time", ctypes.c_ulong),
                        ("dwExtraInfo", ctypes.c_size_t)]

        class _INPUT_UNION(ctypes.Union):
            _fields_ = [("ki", KEYBDINPUT)]

        class INPUT(ctypes.Structure):
            _fields_ = [("type", ctypes.c_ulong), ("u", _INPUT_UNION)]

        # Encode as UTF-16LE so non-BMP characters (e.g. emoji) emit proper surrogate pairs.
        raw_utf16 = text.encode("utf-16-le")
        code_units = [int.from_bytes(raw_utf16[i:i + 2], "little") for i in range(0, len(raw_utf16), 2)]
        unit = 4  # KEYEVENTF_UNICODE
        events: list[INPUT] = []
        for code in code_units:
            events.append(INPUT(type=1, u=_INPUT_UNION(ki=KEYBDINPUT(0, code, unit, 0, 0))))
            events.append(INPUT(type=1, u=_INPUT_UNION(ki=KEYBDINPUT(0, code, unit | 2, 0, 0))))

        # Send in bounded batches to avoid giant SendInput arrays.
        chunk_size = 64
        size = ctypes.sizeof(INPUT)
        for i in range(0, len(events), chunk_size):
            chunk = events[i:i + chunk_size]
            arr = (INPUT * len(chunk))(*chunk)
            user32.SendInput(len(chunk), arr, size)

    def type_text(self, text: str) -> dict:
        self._require()
        if _IS_WIN:
            self._send_unicode(text or "")
        else:
            subprocess.run(["xdotool", "type", "--clearmodifiers", "--", text or ""], capture_output=True, text=True, timeout=60)
        return {"ok": True, "chars": len(text or "")}

    _VK = {
        "enter": 0x0D, "return": 0x0D, "tab": 0x09, "escape": 0x1B, "esc": 0x1B,
        "space": 0x20, "backspace": 0x08, "delete": 0x2E, "insert": 0x2D,
        "home": 0x24, "end": 0x23, "pgup": 0x21, "pageup": 0x21, "pgdn": 0x22, "pagedown": 0x22,
        "up": 0x26, "down": 0x28, "left": 0x25, "right": 0x27,
        "ctrl": 0x11, "control": 0x11, "shift": 0x10, "alt": 0x12, "win": 0x5B,
        "f1": 0x70, "f2": 0x71, "f3": 0x72, "f4": 0x73, "f5": 0x74, "f6": 0x75,
        "f7": 0x76, "f8": 0x77, "f9": 0x78, "f10": 0x79, "f11": 0x7A, "f12": 0x7B,
        "a": 0x41, "c": 0x43, "s": 0x53, "v": 0x56, "x": 0x58,
        "f": 0x46, "o": 0x4F, "p": 0x50, "n": 0x4E, "t": 0x54, "w": 0x57,
    }

    def press(self, keys: str) -> dict:
        self._require()
        keys = (keys or "Enter").strip()
        if not _IS_WIN:
            subprocess.run(["xdotool", "key", "--clearmodifiers", keys], capture_output=True, text=True, timeout=15, check=False)
            return {"ok": True, "keys": keys}
        user32 = ctypes.windll.user32
        parts = [p.strip().lower() for p in keys.replace("+", " ").split() if p.strip()]
        if not parts:
            parts = ["enter"]
        codes: list[int] = []
        for p in parts:
            code = self._VK.get(p)
            if code is None and len(p) == 1 and p.isalnum():
                code = ord(p.upper())
            if code:
                codes.append(code)
        if not codes:
            raise LoopError(f"Unsupported key specification: '{keys}'")
        for code in codes:
            user32.keybd_event(code, 0, 0, 0)
        for code in reversed(codes):
            user32.keybd_event(code, 0, 2, 0)
        return {"ok": True, "keys": keys}

    # ------------------------------------------------------------- UIA helpers
    def _uia(self, mode: str, name: str, value: str = "") -> dict:
        if not _IS_WIN:
            raise NotConfigured("Windows UI Automation is only available on Windows")
        tmp_path: Path | None = None
        try:
            with tempfile.NamedTemporaryFile("w", suffix=".ps1", delete=False, encoding="utf-8") as fh:
                fh.write(_UIA_PS1)
                tmp_path = Path(fh.name)
            proc = subprocess.run(
                [_POWERSHELL, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(tmp_path),
                 "-Mode", mode, "-Name", name, "-Value", value],
                capture_output=True, text=True, timeout=20, check=False,
            )
        finally:
            if tmp_path is not None:
                try:
                    tmp_path.unlink(missing_ok=True)
                except OSError:
                    pass
        if proc.returncode != 0:
            raise LoopError(f"UI Automation failed: {(proc.stderr or proc.stdout)[:300]}")
        lines = [line.strip() for line in (proc.stdout or "").splitlines() if line.strip()]
        if not lines:
            raise LoopError("UI Automation returned no result")
        try:
            data = json.loads(lines[-1])
        except Exception as exc:  # noqa: BLE001
            raise LoopError(f"UI Automation returned invalid JSON: {exc}")
        if not data.get("ok"):
            raise LoopError(f"UI Automation: {data.get('error', 'element not found')}")
        return data

    def uia_find(self, name: str) -> dict:
        return self._uia("find", name)

    def uia_invoke(self, name: str) -> dict:
        return self._uia("invoke", name)

    def uia_set_value(self, name: str, value: str) -> dict:
        return self._uia("set", name, value)

    # ---------------------------------------------------------------- launch
    def resolve_app(self, name: str) -> str:
        raw = (name or "").strip().strip('"').strip("'")
        if not raw:
            raise LoopError("An application name is required")
        path = Path(raw).expanduser()
        if path.is_file():
            return str(path)
        candidates = _APP_ALIASES.get(raw.lower()) or [raw]
        for candidate in candidates:
            exe = shutil.which(candidate)
            if exe:
                return exe
        if _IS_WIN:
            # Fast-path common install locations before walking Start Menu .lnk trees.
            local = Path(os.environ.get("LOCALAPPDATA", ""))
            program = Path(os.environ.get("PROGRAMFILES", ""))
            program86 = Path(os.environ.get("PROGRAMFILES(X86)", ""))
            known = {
                "chrome": [program / "Google/Chrome/Application/chrome.exe", program86 / "Google/Chrome/Application/chrome.exe", local / "Google/Chrome/Application/chrome.exe"],
                "edge": [program86 / "Microsoft/Edge/Application/msedge.exe", program / "Microsoft/Edge/Application/msedge.exe"],
                "firefox": [program / "Mozilla Firefox/firefox.exe", program86 / "Mozilla Firefox/firefox.exe"],
                "word": [program / "Microsoft Office/root/Office16/WINWORD.EXE", program86 / "Microsoft Office/root/Office16/WINWORD.EXE"],
                "excel": [program / "Microsoft Office/root/Office16/EXCEL.EXE", program86 / "Microsoft Office/root/Office16/EXCEL.EXE"],
                "powerpoint": [program / "Microsoft Office/root/Office16/POWERPNT.EXE", program86 / "Microsoft Office/root/Office16/POWERPNT.EXE"],
                "notepad": [Path(os.environ.get("WINDIR", "C:/Windows")) / "System32/notepad.exe"],
                "vscode": [local / "Programs/Microsoft VS Code/Code.exe", program / "Microsoft VS Code/Code.exe"],
            }
            lower_candidates = {c.lower() for c in candidates}
            for key, paths in known.items():
                if raw.lower() == key or key in lower_candidates:
                    for p in paths:
                        if p.is_file():
                            return str(p)
            for candidate in candidates:
                for base in (
                    Path(os.environ.get("APPDATA", "")) / "Microsoft/Windows/Start Menu/Programs",
                    Path(os.environ.get("PROGRAMDATA", "")) / "Microsoft/Windows/Start Menu/Programs",
                ):
                    if not base.is_dir():
                        continue
                    try:
                        for lnk in base.rglob("*.lnk"):
                            if candidate.lower() in lnk.stem.lower():
                                return str(lnk)
                    except OSError as exc:
                        log.debug("Start Menu scan failed under %s: %s", base, exc)
        raise NotConfigured(f"Application '{name}' was not found. Install it or use its full path.")

    def open_app(self, name: str, *, args: list[str] | None = None) -> dict:
        self._require()
        exe = self.resolve_app(name)
        before_ids: set[str] = set()
        if _IS_WIN:
            try:
                before_ids = {w["id"] for w in self._windows_win()}
            except Exception:  # noqa: BLE001
                before_ids = set()
        try:
            if _IS_WIN:
                if args:
                    subprocess.Popen([exe, *args], close_fds=True)
                else:
                    os.startfile(exe)  # type: ignore[attr-defined]
            else:
                subprocess.Popen([exe, *(args or [])], close_fds=True)
        except OSError as exc:
            raise LoopError(f"Could not start '{exe}': {exc}")
        window_title = ""
        if _IS_WIN:
            deadline = time.monotonic() + 2.0
            needle = name.strip().lower()
            while time.monotonic() < deadline:
                try:
                    wins = self._windows_win()
                    new_wins = [w for w in wins if w["id"] not in before_ids]
                    match = next((w for w in new_wins if needle in (w.get("title") or "").lower()), None)
                    if match or new_wins:
                        window_title = (match or new_wins[0]).get("title", "")
                        break
                except Exception:  # noqa: BLE001
                    break
                time.sleep(0.05)
        else:
            time.sleep(0.4)
        return {"ok": True, "app": name, "exe": exe, "window": window_title}

    def active_window(self) -> dict | None:
        self._require()
        if _IS_WIN:
            user32 = ctypes.windll.user32
            hwnd = user32.GetForegroundWindow()
            length = user32.GetWindowTextLengthW(hwnd)
            buf = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(hwnd, buf, length + 1)
            return {"id": str(hwnd), "title": buf.value}
        rows = self._windows_xdotool()
        return rows[0] if rows else None
