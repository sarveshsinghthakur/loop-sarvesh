"""Filesystem access guard: allowlisting, traversal protection, symlink policy.

Every filesystem operation performed on behalf of the GUI/CLI/agent MUST pass
through `resolve_safe_path`. Rules:
- Path must resolve (realpath) inside an explicitly allowed directory.
- Symlinks that escape the allowlist are rejected.
- Uploads/temp/quarantine dirs managed by LOOP are implicitly allowed.
- Size limits are enforced before reading.
"""
from __future__ import annotations

import os
from pathlib import Path

from backend.core.config import Settings, get_settings


class PathAccessError(PermissionError):
    """Raised when a path is outside the authorized allowlist."""


def _norm(p: Path) -> str:
    return os.path.normcase(os.path.realpath(str(p)))


def is_within(path: Path, root: Path) -> bool:
    try:
        rp, rr = _norm(path), _norm(root)
        return os.path.commonpath([rp, rr]) == rr
    except ValueError:
        return False  # different drives on Windows


def allowed_roots(settings: Settings | None = None) -> list[Path]:
    s = settings or get_settings()
    roots = [s.uploads_dir, s.temp_dir, s.quarantine_dir, s.reports_dir]
    roots += [Path(p) for p in s.allowed_dirs if p]
    return roots


def resolve_safe_path(
    raw: str | Path,
    settings: Settings | None = None,
    must_exist: bool = True,
    extra_roots: list[Path] | None = None,
) -> Path:
    """Resolve `raw` and verify it lies inside an allowed root.

    Raises PathAccessError otherwise. Returns the resolved absolute path.
    """
    s = settings or get_settings()
    p = Path(raw).expanduser()
    if not p.is_absolute():
        p = Path.cwd() / p
    resolved = Path(os.path.realpath(str(p)))
    roots = allowed_roots(s) + (extra_roots or [])
    if not any(is_within(resolved, r) for r in roots):
        raise PathAccessError(
            f"Path '{raw}' is outside the authorized directories. "
            "Add it under Settings → Filesystem permissions first."
        )
    if must_exist and not resolved.exists():
        raise FileNotFoundError(f"Path does not exist: {raw}")
    return resolved


def check_size(path: Path, settings: Settings | None = None) -> int:
    s = settings or get_settings()
    size = path.stat().st_size
    limit = s.max_file_size_mb * 1024 * 1024
    if size > limit:
        raise ValueError(f"File exceeds size limit ({size} bytes > {limit} bytes): {path.name}")
    return size


def add_allowed_dir(raw: str, settings: Settings | None = None) -> Path:
    """Authorize a directory (explicit user action from Settings/CLI)."""
    s = settings or get_settings()
    p = Path(raw).expanduser().resolve()
    if not p.exists() or not p.is_dir():
        raise NotADirectoryError(f"Not an existing directory: {raw}")
    norm = os.path.normcase(str(p))
    if norm not in [os.path.normcase(d) for d in s.allowed_dirs]:
        s.allowed_dirs.append(str(p))
    return p


def remove_allowed_dir(raw: str, settings: Settings | None = None) -> bool:
    s = settings or get_settings()
    norm = os.path.normcase(str(Path(raw).expanduser().resolve()))
    before = len(s.allowed_dirs)
    s.allowed_dirs = [d for d in s.allowed_dirs if os.path.normcase(d) != norm]
    return len(s.allowed_dirs) < before


def iter_files(root: Path, recursive: bool = True, settings: Settings | None = None):
    """Yield regular files under root, skipping symlinks that escape the root."""
    s = settings or get_settings()
    root = resolve_safe_path(root, s)
    if root.is_file():
        yield root
        return
    walker = os.walk(root, followlinks=False) if recursive else [(str(root), [], os.listdir(root))]
    for dirpath, dirnames, filenames in walker:
        # prune symlinked directories (never follow links out of the tree)
        dirnames[:] = [d for d in dirnames if not (Path(dirpath) / d).is_symlink()]
        for name in sorted(filenames):
            fp = Path(dirpath) / name
            if fp.is_symlink():
                target = Path(os.path.realpath(str(fp)))
                if not is_within(target, root):
                    continue  # skip escaping symlinks
            if fp.is_file():
                yield fp