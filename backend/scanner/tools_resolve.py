"""Resolve external scanner executables robustly.

`shutil.which` only searches PATH. On Windows, `pip install --user` puts
console scripts in ``%APPDATA%\\Python\\PythonXY\\Scripts``, which is often NOT
on PATH. LOOP therefore also probes:

- the current interpreter's scripts dir (``sysconfig``)
- the per-user site base + ``PythonXY/Scripts``
- for Semgrep: the ``pysemgrep`` launcher (the ``semgrep`` wrapper shells out to
  ``pysemgrep`` on PATH and fails when Scripts is not on PATH)
- known install locations (ClamAV under Program Files)

Everything is purely "is this trusted tool installed?" — no download happens
here.
"""
from __future__ import annotations

import os
import shutil
import sys
import sysconfig
from pathlib import Path

_EXE_SUFFIXES = (".exe", ".cmd", ".bat", "") if os.name == "nt" else ("",)


def _candidate_dirs() -> list[Path]:
    dirs: list[Path] = []
    try:
        p = sysconfig.get_paths().get("scripts")
        if p:
            dirs.append(Path(p))
    except Exception:
        pass
    # per-user script dir (pip install --user)
    try:
        import site

        base = site.getuserbase()
        ver = f"Python{sys.version_info.major}{sys.version_info.minor}"
        dirs.append(Path(base) / ver / "Scripts")
        dirs.append(Path(base) / "Scripts")
        dirs.append(Path(base) / "bin")
    except Exception:
        pass
    if os.name == "nt":
        appdata = os.environ.get("APPDATA")
        if appdata:
            py_root = Path(appdata) / "Python"
            if py_root.exists():
                for d in py_root.glob("Python*/Scripts"):
                    dirs.append(d)
    else:
        dirs.append(Path.home() / ".local" / "bin")
    # de-dup, keep order
    seen: set[str] = set()
    out: list[Path] = []
    for d in dirs:
        k = os.path.normcase(str(d))
        if k not in seen:
            seen.add(k)
            out.append(d)
    return out


def find_tool(name: str, *, extra: list[Path] | None = None) -> str | None:
    """Locate an executable by name (with or without extension)."""
    hit = shutil.which(name)
    if hit:
        return hit
    dirs = ([Path(e) for e in extra] if extra else []) + _candidate_dirs()
    for d in dirs:
        if not d.exists():
            continue
        for suffix in _EXE_SUFFIXES:
            cand = d / f"{name}{suffix}"
            if cand.is_file():
                return str(cand)
    if os.name == "nt":
        for base in (r"C:\Program Files\ClamAV", r"C:\Program Files (x86)\ClamAV"):
            for suffix in (".exe",):
                cand = Path(base) / f"{name}{suffix}"
                if cand.is_file():
                    return str(cand)
    return None


def subprocess_env(tool_path: str) -> dict:
    """Environment for launching a console script so sibling scripts resolve.

    The ``semgrep`` launcher on Windows runs ``pysemgrep`` as a child process;
    if the Scripts dir is not on PATH that lookup fails. We prepend the tool's
    own directory to PATH for the child only.
    """
    env = dict(os.environ)
    d = str(Path(tool_path).parent)
    env["PATH"] = d + os.pathsep + env.get("PATH", "")
    return env
