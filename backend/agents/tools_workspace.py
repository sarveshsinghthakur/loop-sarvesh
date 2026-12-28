"""Workspace, filesystem and terminal tools for the LOOP agent.

These give the agent OpenCode-style agency inside the folder it was launched
from: run real shell commands, list/read/write/edit/delete files and folders,
glob and grep — plus read images as vision input.

Safety model (mirrors the rest of LOOP):
- Every path is resolved through ``resolve_safe_path`` against the workspace
  folder (the process CWD when ``loop`` started) and the user-authorized
  ``allowed_dirs`` — traversal and escaping symlinks are rejected.
- Reads run automatically; writes, deletes and shell commands declare
  ``requires_approval=True`` / ``modifies_external=True`` so the engine stops
  for explicit user approval unless autonomous mode is on.
- Shell commands never run with a secret API key in their environment.
"""
from __future__ import annotations

import asyncio
import fnmatch
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

from backend.core.media import encode_image, sniff_image_mime
from backend.core.paths import PathAccessError, check_size, is_within, resolve_safe_path

_SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv", ".mypy_cache", ".pytest_cache", "dist", "build"}
_MAX_READ_CHARS = 60_000
_MAX_GREP_HITS = 80
_MAX_OUTPUT_CHARS = 12_000

_SECRET_ENV = ("API_KEY", "TOKEN", "SECRET", "PASSWORD", "PASSWD", "CREDENTIAL", "PRIVATE_KEY", "ACCESS_KEY")
_SECRET_PREFIXES = ("LOOP_", "OPENAI", "ANTHROPIC", "GEMINI", "GOOGLE", "ELEVENLABS", "HF_", "AZURE_", "AWS_SECRET", "GITHUB_TOKEN", "SLACK_TOKEN")


def workspace_root() -> Path:
    """The folder the agent was launched in — its working directory."""
    return Path.cwd().resolve()


def _allowed_payload(settings) -> str:
    dirs = list(getattr(settings, "allowed_dirs", []) or [])
    return f"{workspace_root()}" + (f", {', '.join(dirs)}" if dirs else "")


def _protected_roots(svc) -> list[Path]:
    roots = [workspace_root()] + [Path(d) for d in (getattr(svc.settings, "allowed_dirs", []) or []) if d]
    return [Path(os.path.realpath(str(r))) for r in roots]


def _resolve(svc, raw: str | None, *, must_exist: bool = True, allow_root: bool = True) -> Path:
    raw = (raw or ".").strip().strip('"').strip("'") or "."
    settings = svc.settings
    extra = [workspace_root()]
    p = resolve_safe_path(raw, settings, must_exist=must_exist, extra_roots=extra)
    if not allow_root:
        for root in _protected_roots(svc):
            if os.path.normcase(str(p)) == os.path.normcase(str(root)):
                raise PermissionError(f"Refusing to modify the root directory itself: {root}")
    return p


def _safe_handler(fn):
    """Turn expected filesystem/shell failures into an ``{"error": ...}`` tool result
    so the model can read and recover instead of crashing the tool loop."""

    def wrapped(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except (PathAccessError, PermissionError, FileNotFoundError, NotADirectoryError, ValueError) as exc:
            return {"error": str(exc)}
        except OSError as exc:
            return {"error": f"{type(exc).__name__}: {exc}"}

    wrapped.__name__ = getattr(fn, "__name__", "workspace_tool")
    return wrapped


def _textext(path: Path, max_chars: int = _MAX_READ_CHARS) -> str:
    with open(path, "r", encoding="utf-8", errors="replace") as fh:
        return fh.read(max_chars)


def _env_without_secrets() -> dict[str, str]:
    """Child-process environment with obvious credential variables stripped."""
    env = {}
    for k, v in os.environ.items():
        up = k.upper()
        if any(tag in up for tag in _SECRET_ENV) or up.startswith(_SECRET_PREFIXES):
            continue
        env[k] = v
    return env


def _shell_argv(command: str) -> tuple[list[str] | str, bool]:
    """Build the shell invocation for the current platform."""
    command = command.strip()
    if not command:
        raise ValueError("command is required")
    if os.name == "nt":
        # Prefer PowerShell when it is available; it is the modern Windows shell.
        powershell = _which("pwsh") or _which("powershell")
        if powershell:
            return [powershell, "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", command], False
        return command, True
    shell = _which("bash") or "/bin/sh"
    return [shell, "-lc", command], False


def _which(name: str) -> str | None:
    import shutil

    return shutil.which(name)


def _run_process(argv: list[str] | str, shell: bool, cwd: Path, timeout_s: int) -> dict:
    try:
        proc = subprocess.run(
            argv,
            shell=shell,
            cwd=str(cwd),
            capture_output=True,
            timeout=timeout_s,
            env=_env_without_secrets(),
        )
    except subprocess.TimeoutExpired as exc:
        out = _decode(exc.stdout)
        err = _decode(exc.stderr)
        return {
            "ok": False,
            "exit_code": -1,
            "timed_out": True,
            "stdout": out[-_MAX_OUTPUT_CHARS:],
            "stderr": (err or f"timed out after {timeout_s}s")[-_MAX_OUTPUT_CHARS:],
        }
    return {
        "ok": proc.returncode == 0,
        "exit_code": proc.returncode,
        "timed_out": False,
        "stdout": _decode(proc.stdout)[-_MAX_OUTPUT_CHARS:],
        "stderr": _decode(proc.stderr)[-_MAX_OUTPUT_CHARS:],
    }


def _decode(data: bytes | str | None) -> str:
    if data is None:
        return ""
    if isinstance(data, str):
        return data
    return data.decode("utf-8", errors="replace")


def register_workspace_tools(tools, svc) -> None:
    """Register the workspace/terminal toolset on the shared ToolRegistry."""

    # ── workspace info ────────────────────────────────────────────────────
    @tools.tool(
        "workspace_info",
        "Show the current working directory (the workspace folder the agent can operate on), platform and authorized directories.",
        input_schema={"type": "object", "properties": {}},
        permissions=["filesystem.read"],
        timeout_s=10,
    )
    def workspace_info():
        return {
            "workspace": str(workspace_root()),
            "platform": sys.platform,
            "authorized_dirs": list(svc.settings.allowed_dirs),
            "shell": "powershell" if os.name == "nt" and (_which("pwsh") or _which("powershell")) else ("cmd" if os.name == "nt" else "bash"),
        }

    # ── list directory ────────────────────────────────────────────────────
    @tools.tool(
        "list_directory",
        "List files and folders in a directory inside the workspace (paths may be relative to the workspace or absolute within authorized folders).",
        input_schema={
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Directory path, defaults to the workspace root"},
                "recursive": {"type": "boolean", "description": "Include nested entries"},
            },
        },
        permissions=["filesystem.read"],
        timeout_s=30,
    )
    @_safe_handler
    def list_directory(path: str = ".", recursive: bool = False):
        root = _resolve(svc, path or ".")
        if not root.is_dir():
            return {"error": f"Not a directory: {root}"}
        entries: list[dict] = []
        if recursive:
            for dirpath, dirnames, filenames in os.walk(root):
                dirnames[:] = sorted(d for d in dirnames if d not in _SKIP_DIRS)
                base = Path(dirpath)
                for d in dirnames:
                    p = base / d
                    entries.append({"path": str(p), "type": "dir"})
                for f in sorted(filenames):
                    p = base / f
                    try:
                        size = p.stat().st_size
                    except OSError:
                        size = 0
                    entries.append({"path": str(p), "type": "file", "size": size})
                if len(entries) > 600:
                    break
        else:
            for p in sorted(root.iterdir(), key=lambda x: (not x.is_dir(), x.name.lower()))[:400]:
                try:
                    size = p.stat().st_size if p.is_file() else 0
                except OSError:
                    size = 0
                entries.append({"path": str(p), "name": p.name, "type": "dir" if p.is_dir() else "file", "size": size})
        return {"root": str(root), "count": len(entries), "entries": entries}

    # ── read file (text or image) ─────────────────────────────────────────
    @tools.tool(
        "read_file",
        "Read a file inside the workspace. Text files return their contents (with optional line range); image files (PNG, JPEG, GIF, WebP, BMP) return a vision block the model can look at.",
        input_schema={
            "type": "object",
            "properties": {
                "path": {"type": "string"},
                "start_line": {"type": "integer", "description": "1-based first line to return"},
                "end_line": {"type": "integer", "description": "1-based last line to return"},
            },
            "required": ["path"],
        },
        permissions=["filesystem.read"],
        timeout_s=30,
    )
    @_safe_handler
    def read_file(path: str, start_line: int | None = None, end_line: int | None = None):
        target = _resolve(svc, path)
        if target.is_dir():
            return {"error": f"'{target}' is a directory — use list_directory."}
        if not target.is_file():
            return {"error": f"File not found: {target}"}
        try:
            check_size(target, svc.settings)
        except ValueError as exc:
            return {"error": str(exc)}
        mime = sniff_image_mime(target)
        if mime:
            try:
                block = encode_image(target)
            except ValueError as exc:
                return {"error": str(exc)}
            assert block is not None
            size = block.get("size", 0)
            return {
                "type": "image",
                "mime": mime,
                "name": target.name,
                "size": size,
                "path": str(target),
                "image_base64": block["data"],
                "__vision__": True,
                "note": "Image content is attached to the next message so a vision-capable model can see it.",
            }
        text = _textext(target)
        total_lines = text.count("\n") + 1
        if start_line or end_line:
            lines = text.splitlines()
            first = max(0, (int(start_line or 1)) - 1)
            last = int(end_line) if end_line else len(lines)
            text = "\n".join(lines[first:last])
            return {"path": str(target), "name": target.name, "start_line": first + 1, "end_line": min(last, len(lines)), "total_lines": total_lines, "content": text}
        return {"path": str(target), "name": target.name, "size": target.stat().st_size, "total_lines": total_lines, "content": text}

    # ── write file ────────────────────────────────────────────────────────
    @tools.tool(
        "write_file",
        "Create or overwrite a file inside the workspace with the given text content (creates parent folders when needed). Requires user approval.",
        input_schema={
            "type": "object",
            "properties": {"path": {"type": "string"}, "content": {"type": "string"}},
            "required": ["path", "content"],
        },
        permissions=["filesystem.write"],
        requires_approval=True,
        modifies_external=True,
        timeout_s=30,
    )
    @_safe_handler
    def write_file(path: str, content: str = ""):
        target = _resolve(svc, path, must_exist=False, allow_root=False)
        target.parent.mkdir(parents=True, exist_ok=True)
        existed = target.exists()
        target.write_text(content or "", encoding="utf-8")
        return {"path": str(target), "created": not existed, "updated": existed, "bytes": target.stat().st_size}

    # ── edit file ─────────────────────────────────────────────────────────
    @tools.tool(
        "edit_file",
        "Replace an exact string in a text file inside the workspace (like a precise patch). Fails when the old text is missing or ambiguous. Requires user approval.",
        input_schema={
            "type": "object",
            "properties": {
                "path": {"type": "string"},
                "old": {"type": "string", "description": "Exact text to find"},
                "new": {"type": "string", "description": "Replacement text"},
                "replace_all": {"type": "boolean"},
            },
            "required": ["path", "old", "new"],
        },
        permissions=["filesystem.write"],
        requires_approval=True,
        modifies_external=True,
        timeout_s=30,
    )
    @_safe_handler
    def edit_file(path: str, old: str, new: str, replace_all: bool = False):
        target = _resolve(svc, path)
        if not target.is_file():
            return {"error": f"File not found: {target}"}
        body = target.read_text(encoding="utf-8", errors="replace")
        count = body.count(old)
        if count == 0:
            return {"error": "old text not found in file", "path": str(target)}
        if count > 1 and not replace_all:
            return {"error": f"old text occurs {count} times — pass replace_all=true or provide more context", "path": str(target)}
        updated = body.replace(old, new) if replace_all else body.replace(old, new, 1)
        target.write_text(updated, encoding="utf-8")
        return {"path": str(target), "replacements": count if replace_all else 1, "bytes": target.stat().st_size}

    # ── create directory ──────────────────────────────────────────────────
    @tools.tool(
        "create_directory",
        "Create a directory (including parents) inside the workspace. Requires user approval.",
        input_schema={"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]},
        permissions=["filesystem.write"],
        requires_approval=True,
        modifies_external=True,
        timeout_s=15,
    )
    @_safe_handler
    def create_directory(path: str):
        target = _resolve(svc, path, must_exist=False, allow_root=False)
        existed = target.exists()
        target.mkdir(parents=True, exist_ok=True)
        return {"path": str(target), "created": not existed}

    # ── delete ────────────────────────────────────────────────────────────
    @tools.tool(
        "delete_path",
        "Delete a file or folder (recursively) inside the workspace. Requires user approval; the workspace root itself cannot be deleted.",
        input_schema={
            "type": "object",
            "properties": {"path": {"type": "string"}, "recursive": {"type": "boolean", "description": "Required for non-empty directories"}},
            "required": ["path"],
        },
        permissions=["filesystem.write"],
        requires_approval=True,
        modifies_external=True,
        timeout_s=30,
    )
    @_safe_handler
    def delete_path(path: str, recursive: bool = False):
        import shutil

        target = _resolve(svc, path, allow_root=False)
        if not target.exists():
            return {"error": f"Path not found: {target}"}
        if target.is_dir():
            if any(target.iterdir()) and not recursive:
                return {"error": "Directory is not empty — pass recursive=true to delete it and its contents"}
            shutil.rmtree(target)
            return {"deleted": str(target), "type": "dir"}
        target.unlink()
        return {"deleted": str(target), "type": "file"}

    # ── glob ──────────────────────────────────────────────────────────────
    @tools.tool(
        "glob_files",
        "Find files inside the workspace matching a glob pattern such as '**/*.py' or 'src/**/*.ts'.",
        input_schema={
            "type": "object",
            "properties": {"pattern": {"type": "string"}, "path": {"type": "string", "description": "Directory to search, defaults to the workspace root"}},
            "required": ["pattern"],
        },
        permissions=["filesystem.read"],
        timeout_s=30,
    )
    @_safe_handler
    def glob_files(pattern: str = "**/*", path: str = "."):
        root = _resolve(svc, path or ".")
        pattern = (pattern or "**/*").replace("\\", "/")
        hits: list[str] = []
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = sorted(d for d in dirnames if d not in _SKIP_DIRS)
            for f in sorted(filenames):
                p = Path(dirpath) / f
                rel = p.relative_to(root).as_posix()
                if fnmatch.fnmatch(rel, pattern) or fnmatch.fnmatch(p.name, pattern):
                    hits.append(str(p))
                    if len(hits) >= 400:
                        return {"root": str(root), "pattern": pattern, "truncated": True, "matches": hits}
            # also match directories against the pattern
        return {"root": str(root), "pattern": pattern, "truncated": False, "matches": hits}

    # ── grep ──────────────────────────────────────────────────────────────
    @tools.tool(
        "grep_files",
        "Search file contents inside the workspace with a regular expression. Optionally restrict with a glob (e.g. '*.py').",
        input_schema={
            "type": "object",
            "properties": {
                "pattern": {"type": "string"},
                "path": {"type": "string"},
                "glob": {"type": "string"},
            },
            "required": ["pattern"],
        },
        permissions=["filesystem.read"],
        timeout_s=40,
    )
    @_safe_handler
    def grep_files(pattern: str, path: str = ".", glob: str | None = None):
        root = _resolve(svc, path or ".")
        try:
            rx = re.compile(pattern)
        except re.error as exc:
            return {"error": f"Invalid regex: {exc}"}
        hits: list[dict] = []
        skipped = 0
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = sorted(d for d in dirnames if d not in _SKIP_DIRS)
            for f in sorted(filenames):
                p = Path(dirpath) / f
                if glob and not (fnmatch.fnmatch(p.name, glob) or fnmatch.fnmatch(p.as_posix(), glob)):
                    continue
                if sniff_image_mime(p):
                    continue
                try:
                    if p.stat().st_size > 2 * 1024 * 1024:
                        skipped += 1
                        continue
                    with open(p, "r", encoding="utf-8", errors="replace") as fh:
                        for i, line in enumerate(fh, 1):
                            if rx.search(line):
                                hits.append({"path": str(p), "line": i, "text": line.rstrip()[:300]})
                                if len(hits) >= _MAX_GREP_HITS:
                                    return {"pattern": pattern, "matches": hits, "truncated": True, "skipped_large": skipped}
                except OSError:
                    skipped += 1
        return {"pattern": pattern, "matches": hits, "truncated": False, "skipped_large": skipped}

    # ── terminal / shell ──────────────────────────────────────────────────
    @tools.tool(
        "run_command",
        "Run a real terminal command inside the workspace folder and return its exit code, stdout and stderr. Uses PowerShell on Windows and bash on Linux/macOS. Requires user approval — it executes on the user's machine.",
        input_schema={
            "type": "object",
            "properties": {
                "command": {"type": "string", "description": "The shell command to run"},
                "cwd": {"type": "string", "description": "Working directory inside the workspace (defaults to the workspace root)"},
                "timeout_s": {"type": "integer", "description": "Seconds before the command is terminated (max 300)"},
            },
            "required": ["command"],
        },
        permissions=["shell.exec"],
        requires_approval=True,
        modifies_external=True,
        timeout_s=310,
    )
    @_safe_handler
    def run_command(command: str, cwd: str = ".", timeout_s: int = 60):
        cwd_path = _resolve(svc, cwd or ".")
        if not cwd_path.is_dir():
            return {"error": f"Working directory not found: {cwd_path}"}
        timeout = max(1, min(int(timeout_s or 60), 300))
        argv, shell = _shell_argv(command)
        result = _run_process(argv, shell, cwd_path, timeout)
        return {"command": command, "cwd": str(cwd_path), **result}
