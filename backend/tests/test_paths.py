"""Path safety: allowlisting, traversal, symlink handling."""
from __future__ import annotations

import os
import tempfile
from pathlib import Path

import pytest

from backend.core.paths import (
    PathAccessError, add_allowed_dir, check_size, is_within,
    iter_files, resolve_safe_path,
)


def test_is_within(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    inside = root / "a.txt"
    inside.write_text("x")
    outside = tmp_path / "outside.txt"
    outside.write_text("y")
    assert is_within(inside, root)
    assert not is_within(outside, root)


def test_resolve_rejects_outside(settings, tmp_path):
    target = tmp_path / "secret.txt"
    target.write_text("x")
    with pytest.raises(PathAccessError):
        resolve_safe_path(target, settings)


def test_resolve_allows_authorized(settings, tmp_path):
    d = tmp_path / "proj"
    d.mkdir()
    (d / "f.txt").write_text("x")
    add_allowed_dir(str(d), settings)
    p = resolve_safe_path(d / "f.txt", settings)
    assert p.exists()


def test_check_size(settings, tmp_path):
    settings.max_file_size_mb = 0
    f = tmp_path / "big.bin"
    f.write_bytes(b"0" * 10)
    with pytest.raises(ValueError):
        check_size(f, settings)


def test_iter_files_skips_escaping_symlinks(settings, tmp_path):
    if os.name == "nt":
        pytest.skip("symlink test on windows requires admin")
    root = tmp_path / "root"
    root.mkdir()
    (root / "real.txt").write_text("x")
    outside = tmp_path / "outside.txt"
    outside.write_text("secret")
    (root / "link.txt").symlink_to(outside)
    add_allowed_dir(str(root), settings)
    files = [f.name for f in iter_files(root, True, settings)]
    assert "real.txt" in files
    assert "link.txt" not in files  # escaping symlink skipped


def test_add_remove_allowed_dir(settings, tmp_path):
    d = tmp_path / "x"
    d.mkdir()
    add_allowed_dir(str(d), settings)
    assert str(d) in [str(Path(p)) for p in settings.allowed_dirs] or any(Path(p) == d for p in settings.allowed_dirs)
    # remove
    from backend.core.paths import remove_allowed_dir

    assert remove_allowed_dir(str(d), settings)