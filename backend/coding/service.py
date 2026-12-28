"""Coding agent workspace.

Generates project plans with the active model, previews diffs, backs up every
file it touches and only writes after explicit approval. Commands run inside
the selected workspace with credential-looking environment variables stripped.
"""
from __future__ import annotations

import difflib
import json
import os
import shutil
import subprocess
import time
import uuid
from pathlib import Path

from backend.core.errors import NotConfigured
from backend.core.logging import get_logger
from backend.core.paths import resolve_safe_path
from backend.database.db import Database
from backend.database.models import Setting

log = get_logger("coding")

LANG_BY_EXT = {
    ".py": "Python", ".js": "JavaScript", ".mjs": "JavaScript", ".cjs": "JavaScript",
    ".ts": "TypeScript", ".tsx": "TypeScript", ".jsx": "JavaScript", ".java": "Java",
    ".go": "Go", ".rs": "Rust", ".rb": "Ruby", ".php": "PHP", ".cs": "C#", ".c": "C",
    ".h": "C", ".cpp": "C++", ".hpp": "C++", ".swift": "Swift", ".kt": "Kotlin",
    ".html": "HTML", ".css": "CSS", ".scss": "SCSS", ".sql": "SQL", ".sh": "Shell",
    ".ps1": "PowerShell", ".md": "Markdown", ".json": "JSON", ".yaml": "YAML", ".yml": "YAML",
}
SKIP_DIRS = {".git", "node_modules", ".venv", "venv", "__pycache__", "dist", "build", ".next", ".idea", ".pytest_cache"}
MANIFESTS = ("package.json", "pyproject.toml", "requirements.txt", "Cargo.toml", "go.mod", "pom.xml", "build.gradle", "composer.json", "Gemfile")
MAX_FILES = 4000

PLAN_SYSTEM = """You are a coding agent that plans file changes for a project.
Reply with ONLY valid JSON, no prose, no code fences:
{"summary": "short plan", "files": [{"path": "relative/path", "action": "create|update", "content": "full file content"}], "commands": ["optional shell command"], "tests": ["optional test command"]}
Rules: paths are relative to the project root, never absolute and never contain '..'.
Generate complete, runnable file contents. Keep the plan as small as the request allows."""


class CodingService:
    def __init__(self, db: Database, services=None):
        self.db = db
        self._services = services

    @property
    def services(self):
        if self._services is None:
            from backend.services.container import get_services

            self._services = get_services()
        return self._services

    @property
    def backups_dir(self) -> Path:
        d = Path(self.services.settings.data_dir) / "backups"
        d.mkdir(parents=True, exist_ok=True)
        return d

    # ------------------------------------------------------------- workspace
    def workspace(self, root: str) -> Path:
        path = resolve_safe_path(root, self.services.settings)
        if not path.is_dir():
            raise NotADirectoryError(f"Not a folder: {root}")
        return path

    def analyze(self, root: str) -> dict:
        base = self.workspace(root)
        counts: dict[str, int] = {}
        total_size = 0
        file_count = 0
        dirs = 0
        samples: list[str] = []
        truncated = False
        for dirpath, dirnames, filenames in os.walk(base):
            dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
            dirs += len(dirnames)
            for name in filenames:
                if file_count >= MAX_FILES:
                    truncated = True
                    break
                fp = Path(dirpath) / name
                try:
                    size = fp.stat().st_size
                except OSError:
                    continue
                file_count += 1
                total_size += size
                ext = fp.suffix.lower()
                lang = LANG_BY_EXT.get(ext, "Other" if ext else "No extension")
                counts[lang] = counts.get(lang, 0) + 1
                if len(samples) < 60 and ext in LANG_BY_EXT:
                    samples.append(str(fp.relative_to(base)).replace("\\", "/"))
        manifests = [m for m in MANIFESTS if (base / m).is_file()]
        return {
            "root": str(base),
            "file_count": file_count,
            "dir_count": dirs,
            "total_bytes": total_size,
            "languages": dict(sorted(counts.items(), key=lambda kv: kv[1], reverse=True)),
            "manifests": manifests,
            "sample_files": samples,
            "truncated": truncated,
            "git": self._git(base, ["status", "--porcelain"]),
        }

    def tree(self, root: str, depth: int = 2) -> list[dict]:
        base = self.workspace(root)

        def walk(path: Path, level: int) -> list[dict]:
            if level > depth:
                return []
            out = []
            try:
                entries = sorted(path.iterdir(), key=lambda p: (p.is_file(), p.name.lower()))
            except OSError:
                return []
            for entry in entries[:200]:
                if entry.name in SKIP_DIRS:
                    continue
                out.append({
                    "name": entry.name,
                    "path": str(entry.relative_to(base)).replace("\\", "/"),
                    "type": "dir" if entry.is_dir() else "file",
                    "size": entry.stat().st_size if entry.is_file() else 0,
                    "children": walk(entry, level + 1) if entry.is_dir() else [],
                })
            return out

        return walk(base, 1)

    # ------------------------------------------------------------------- git
    def _git(self, base: Path, args: list[str]) -> dict:
        try:
            result = subprocess.run(["git", *args], cwd=base, capture_output=True, text=True, timeout=30)
        except (OSError, subprocess.TimeoutExpired) as exc:
            return {"ok": False, "error": str(exc)}
        return {"ok": result.returncode == 0, "stdout": result.stdout[-8000:], "stderr": result.stderr[-2000:]}

    def git(self, root: str, action: str = "status") -> dict:
        base = self.workspace(root)
        if action == "status":
            return self._git(base, ["status", "--short", "--branch"])
        if action == "diff":
            return self._git(base, ["diff", "--stat"]) | {"diff": self._git(base, ["diff"])["stdout"][-12000:]}
        if action == "log":
            return self._git(base, ["log", "--oneline", "-10"])
        if action == "init":
            return self._git(base, ["init"])
        raise ValueError(f"Unknown git action: {action}")

    # ------------------------------------------------------------------ plan
    async def plan(self, instruction: str, root: str, *, provider_id: str | None = None, model: str | None = None) -> dict:
        instruction = (instruction or "").strip()
        if not instruction:
            raise ValueError("Instruction is empty")
        base = self.workspace(root)
        analysis = self.analyze(str(base))
        from backend.services.selection import resolve_selection

        selection = resolve_selection(self.db, self.services.providers)
        pid = provider_id or (selection.get("provider_id") if selection.get("configured") else None)
        if not pid:
            raise NotConfigured("No AI provider configured. Add one in AI Models to use the coding agent.")
        chosen_model = model or (selection.get("model") if selection.get("provider_id") == pid else "")
        context = {
            "root": str(base),
            "instruction": instruction,
            "analysis": {k: analysis[k] for k in ("file_count", "languages", "manifests", "sample_files", "git")},
        }
        messages = [
            {"role": "system", "content": PLAN_SYSTEM},
            {"role": "user", "content": json.dumps(context, indent=2)},
        ]
        # Bounded retry (1 retry) if the model returns malformed JSON.
        plan = None
        last_exc: Exception | None = None
        for attempt in range(2):
            result = await self.services.providers.chat(pid, chosen_model, messages)
            try:
                plan = self._parse_plan(result.text)
                break
            except ValueError as exc:
                last_exc = exc
                if attempt == 0:
                    messages.append({"role": "assistant", "content": result.text or ""})
                    messages.append({"role": "user", "content": f"Your previous reply could not be parsed ({exc}). Return ONLY valid JSON matching the schema."})
        if plan is None:
            raise last_exc or ValueError("The model did not return a valid JSON plan.")
        plan_id = uuid.uuid4().hex
        plan.update({"id": plan_id, "instruction": instruction, "root": str(base), "model": chosen_model, "created_at": time.time(), "applied": False})
        plan["files"] = [f for f in plan.get("files", []) if self._safe_rel(f.get("path", ""))]
        self._store_plan(plan)
        return plan

    @staticmethod
    def _parse_plan(text: str) -> dict:
        raw = (text or "").strip()
        if raw.startswith("```"):
            raw = raw.split("```")[1] if "```" in raw else raw
            if raw.lstrip().startswith("json"):
                raw = raw.lstrip()[4:]
        start, end = raw.find("{"), raw.rfind("}")
        if start < 0 or end <= start:
            raise ValueError("The model did not return a JSON plan. Try a more specific instruction.")
        data = json.loads(raw[start:end + 1])
        if not isinstance(data, dict) or not isinstance(data.get("files", []), list):
            raise ValueError("The model returned an unexpected plan format.")
        files = []
        for item in data.get("files", [])[:60]:
            if not isinstance(item, dict) or not item.get("path"):
                continue
            files.append({
                "path": str(item["path"]).replace("\\", "/"),
                "action": item.get("action", "create"),
                "content": item.get("content", ""),
            })
        return {
            "summary": data.get("summary", ""),
            "files": files,
            "commands": [str(c) for c in data.get("commands", [])][:10],
            "tests": [str(c) for c in data.get("tests", [])][:10],
        }

    @staticmethod
    def _safe_rel(path: str) -> bool:
        if not path or "\x00" in path:
            return False
        if path.startswith(("/", "\\")) or ":" in path:
            return False
        normalized = path.replace("\\", "/")
        parts = normalized.split("/")
        if any(p in ("", ".", "..") for p in parts):
            return False
        return True

    def _store_plan(self, plan: dict) -> None:
        with self.db.session() as s:
            row = s.get(Setting, "code_plans")
            plans = dict(row.value or {}) if row and isinstance(row.value, dict) else {}
            plans[plan["id"]] = plan
            # keep the newest 20 plans
            if len(plans) > 20:
                for key in sorted(plans, key=lambda k: plans[k].get("created_at", 0))[:-20]:
                    plans.pop(key, None)
            if row:
                row.value = plans
            else:
                s.add(Setting(key="code_plans", value=plans))

    def get_plan(self, plan_id: str) -> dict | None:
        ref = (plan_id or "").strip()
        if not ref:
            return None
        with self.db.session() as s:
            row = s.get(Setting, "code_plans")
            plans = dict(row.value or {}) if row and isinstance(row.value, dict) else {}
        if ref in plans:
            return plans[ref]
        matches = [p for key, p in plans.items() if key.startswith(ref)]
        return matches[0] if len(matches) == 1 else None

    # ----------------------------------------------------------------- apply
    async def apply(self, plan_id: str, *, approved: bool, backup: bool = True) -> dict:
        plan = self.get_plan(plan_id)
        if not plan:
            raise ValueError("Plan not found (it may have expired)")
        plan_id = plan["id"]
        if not approved:
            raise PermissionError("Applying code changes needs approval.")
        base = self.workspace(plan["root"])
        timestamp = time.strftime("%Y%m%d-%H%M%S")
        results: list[dict] = []
        backup_dir = (self.backups_dir / f"{timestamp}-{plan_id[:8]}").resolve()
        for item in plan.get("files", []):
            rel = item.get("path", "")
            if not self._safe_rel(rel):
                results.append({"path": rel, "ok": False, "error": "Unsafe path rejected"})
                continue
            target = (base / rel).resolve()
            if not target.is_relative_to(base):
                results.append({"path": rel, "ok": False, "error": "Path escapes the workspace"})
                continue
            before = ""
            existed = target.exists()
            if existed:
                try:
                    before = target.read_text(encoding="utf-8", errors="replace")
                except OSError:
                    before = ""
                if backup:
                    dest = (backup_dir / rel).resolve()
                    if not dest.is_relative_to(backup_dir):
                        results.append({"path": rel, "ok": False, "error": "Backup path escapes backup directory"})
                        continue
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(target, dest)
            after = item.get("content", "")
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(after, encoding="utf-8")
            results.append({
                "path": rel,
                "ok": True,
                "action": "update" if existed else "create",
                "diff": self.make_diff(rel, before, after)[:20000] if existed else "",
            })
        plan["applied"] = True
        self._store_plan(plan)
        self._audit("coding.apply", {"plan_id": plan_id, "files": [r["path"] for r in results if r.get("ok")]})
        return {
            "ok": all(r.get("ok") for r in results),
            "plan_id": plan_id,
            "root": str(base),
            "backup_dir": str(backup_dir) if backup else "",
            "files": results,
        }

    @staticmethod
    def make_diff(path: str, before: str, after: str) -> str:
        diff = difflib.unified_diff(
            before.splitlines(keepends=True),
            after.splitlines(keepends=True),
            fromfile=f"a/{path}",
            tofile=f"b/{path}",
        )
        return "".join(diff)

    def preview(self, plan_id: str) -> list[dict]:
        plan = self.get_plan(plan_id)
        if not plan:
            raise ValueError("Plan not found")
        base = self.workspace(plan["root"])
        out = []
        for item in plan.get("files", []):
            rel = item.get("path", "")
            target = (base / rel) if self._safe_rel(rel) else None
            before = ""
            if target and target.is_file():
                try:
                    before = target.read_text(encoding="utf-8", errors="replace")
                except OSError:
                    before = ""
            out.append({
                "path": rel,
                "action": "update" if before else "create",
                "diff": self.make_diff(rel, before, item.get("content", "")) if before else item.get("content", "")[:12000],
            })
        return out

    # ------------------------------------------------------------------- run
    def run(self, root: str, command: str, *, approved: bool, timeout_s: int = 120) -> dict:
        if not approved:
            raise PermissionError("Running a command needs approval.")
        base = self.workspace(root)
        if not command.strip():
            raise ValueError("Command is empty")
        _secret_tags = ("API_KEY", "TOKEN", "SECRET", "PASSWORD", "PASSWD", "CREDENTIAL", "PRIVATE_KEY", "ACCESS_KEY")
        _secret_prefixes = ("LOOP_", "OPENAI", "ANTHROPIC", "GEMINI", "GOOGLE", "ELEVENLABS", "HF_", "AZURE_", "AWS_SECRET", "GITHUB_TOKEN", "SLACK_TOKEN")
        env = {
            k: v for k, v in os.environ.items()
            if not (any(tag in k.upper() for tag in _secret_tags) or k.upper().startswith(_secret_prefixes))
        }
        try:
            result = subprocess.run(
                command, shell=True, cwd=base, capture_output=True, text=True,
                timeout=min(300, max(5, timeout_s)), env=env,
            )
        except subprocess.TimeoutExpired:
            return {"ok": False, "error": f"Command timed out after {timeout_s}s"}
        self._audit("coding.run", {"root": str(base), "command": command, "exit": result.returncode})
        return {
            "ok": result.returncode == 0,
            "exit_code": result.returncode,
            "stdout": result.stdout[-20000:],
            "stderr": result.stderr[-8000:],
            "command": command,
        }

    def _audit(self, action: str, detail: dict) -> None:
        from backend.database.models import AuditLog

        with self.db.session() as s:
            s.add(AuditLog(actor="agent", action=action, detail=detail))
