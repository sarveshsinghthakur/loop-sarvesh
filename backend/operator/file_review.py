"""Read-only project and file review.

Produces a report: duplicates, large files, categories, metadata and project
configuration checks. It never deletes anything. Rename is a separate,
approved, reversible action.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
from datetime import datetime, timezone
from pathlib import Path

from backend.core.errors import ApprovalRequired
from backend.core.paths import resolve_safe_path
from backend.database.models import AuditLog

_CATEGORIES = {
    "code": {".py", ".js", ".ts", ".tsx", ".jsx", ".go", ".rs", ".java", ".c", ".cpp", ".cs", ".rb", ".php", ".sh"},
    "docs": {".md", ".txt", ".pdf", ".docx", ".doc", ".rtf", ".pptx"},
    "data": {".json", ".csv", ".xlsx", ".xml", ".yaml", ".yml", ".sql", ".db", ".sqlite"},
    "media": {".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".mp4", ".mp3", ".wav"},
    "archives": {".zip", ".tar", ".gz", ".7z", ".rar"},
}
_MAX_FILES = 5000
_HASH_LIMIT = 20 * 1024 * 1024


def _category(path: Path) -> str:
    ext = path.suffix.lower()
    for name, exts in _CATEGORIES.items():
        if ext in exts:
            return name
    return "other"


def _hash(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


class FileReviewService:
    def __init__(self, db, settings):
        self.db = db
        self.settings = settings

    def review(self, path: str, *, max_files: int = _MAX_FILES) -> dict:
        root = resolve_safe_path(path, self.settings)
        if not root.is_dir():
            raise ValueError("File review needs a folder")
        files: list[Path] = []
        for base, dirs, names in os.walk(root):
            dirs[:] = [d for d in dirs if d not in {".git", "node_modules", "__pycache__", ".venv", "venv", "dist", "build"}]
            for name in names:
                files.append(Path(base) / name)
                if len(files) >= max_files:
                    break
            if len(files) >= max_files:
                break

        by_size: dict[int, list[str]] = {}
        by_hash: dict[str, list[str]] = {}
        by_category: dict[str, int] = {}
        total = 0
        for f in files:
            try:
                size = f.stat().st_size
            except OSError:
                continue
            total += size
            by_size.setdefault(size, []).append(str(f))
            by_category[_category(f)] = by_category.get(_category(f), 0) + 1
            if 0 < size <= _HASH_LIMIT:
                try:
                    by_hash.setdefault(_hash(f), []).append(str(f))
                except OSError:
                    continue

        same_size = [group for group in by_size.values() if len(group) > 1]
        duplicates = [group for group in by_hash.values() if len(group) > 1]
        duplicate_bytes = 0
        for group in duplicates:
            try:
                duplicate_bytes += Path(group[0]).stat().st_size * (len(group) - 1)
            except OSError:
                pass
        large = sorted(({"path": str(f), "size": f.stat().st_size} for f in files if f.is_file() and f.stat().st_size > 5 * 1024 * 1024), key=lambda x: -x["size"])[:20]

        project = self._project_checks(root)
        report = {
            "root": str(root),
            "file_count": len(files),
            "total_bytes": total,
            "categories": by_category,
            "duplicates": [{"sha256": "", "files": group} for group in duplicates[:50]],
            "same_size_groups": same_size[:50],
            "duplicate_bytes": duplicate_bytes,
            "large_files": large,
            "project": project,
            "suggestions": self._suggestions(duplicates, large, project),
            "read_only": True,
            "checked_at": datetime.now(timezone.utc).isoformat(),
        }
        with self.db.session() as s:
            s.add(AuditLog(actor="operator", action="operator.file_review", detail={"root": str(root), "files": len(files)}))
        return report

    def _project_checks(self, root: Path) -> dict:
        manifests = [name for name in ("package.json", "pyproject.toml", "requirements.txt", "Cargo.toml", "go.mod", "pom.xml") if (root / name).is_file()]
        issues: list[str] = []
        if (root / "package.json").is_file():
            try:
                package = json.loads((root / "package.json").read_text(encoding="utf-8"))
                deps = {**(package.get("dependencies") or {}), **(package.get("devDependencies") or {})}
                if deps and not (root / "node_modules").is_dir():
                    issues.append("package.json lists dependencies but node_modules is missing. Run npm install.")
            except Exception:  # noqa: BLE001
                issues.append("package.json is not valid JSON.")
        if (root / "requirements.txt").is_file() and not any((root / d).is_dir() for d in (".venv", "venv", "env")):
            issues.append("requirements.txt found but no local virtual environment folder is present.")
        if not manifests:
            issues.append("No project manifest found. This may not be a project root.")
        return {"manifests": manifests, "issues": issues}

    @staticmethod
    def _suggestions(duplicates: list, large: list, project: dict) -> list[str]:
        out: list[str] = []
        if duplicates:
            out.append(f"{len(duplicates)} duplicate file group(s) found. Review them before removing anything.")
        if large:
            out.append(f"{len(large)} file(s) are larger than 5 MB. Move archives or media out of the source tree.")
        out += project.get("issues", [])
        if not out:
            out.append("No obvious cleanup issue found. This is not a guarantee.")
        return out

    # -------------------------------------------------------------- rename
    def preview_rename(self, path: str, new_name: str) -> dict:
        source = resolve_safe_path(path, self.settings)
        clean = (new_name or "").strip()
        if not clean or "/" in clean or "\\" in clean:
            raise ValueError("New name must be a plain file name")
        target = source.with_name(clean)
        resolve_safe_path(target.parent, self.settings)
        return {
            "source": str(source), "target": str(target),
            "conflict": target.exists(), "approved": False,
            "reversible": True,
        }

    def apply_rename(self, path: str, new_name: str, *, approved: bool = False) -> dict:
        preview = self.preview_rename(path, new_name)
        if not approved:
            raise ApprovalRequired("Renaming a file needs explicit approval.")
        if preview["conflict"]:
            raise ValueError(f"Target already exists: {preview['target']}")
        Path(preview["source"]).rename(preview["target"])
        with self.db.session() as s:
            s.add(AuditLog(actor="operator", action="operator.rename", detail={"from": preview["source"], "to": preview["target"]}))
        return {**preview, "ok": True, "undo": {"rename": preview["target"], "to": Path(preview["source"]).name}}
