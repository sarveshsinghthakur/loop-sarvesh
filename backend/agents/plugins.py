"""Developer Plugin SDK schema and safe loader for LOOP.

Plugins live in ``<data_dir>/plugins/<plugin-id>/`` with a ``plugin.json``
manifest describing metadata, required permissions, and tool entry points.

Safety model:
- Discovery validates manifests strictly (schema, safe IDs, no path traversal,
  known permissions only) without importing or executing plugin code.
- Loading a plugin requires explicit ``trusted=True`` so untrusted folders can
  never execute arbitrary code automatically.
"""
from __future__ import annotations

import importlib
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from backend.agent_manager.service import ALL_PERMISSIONS
from backend.core.logging import get_logger

log = get_logger("agents.plugins")

_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
_ENTRY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_.]*:[A-Za-z_][A-Za-z0-9_]*$")
_VERSION_RE = re.compile(r"^\d+\.\d+\.\d+(?:[-+][A-Za-z0-9.-]+)?$")
ALLOWED_PERMISSION_SET = frozenset(ALL_PERMISSIONS)

PLUGIN_MANIFEST_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["id", "name", "version", "entry"],
    "properties": {
        "id": {"type": "string", "pattern": _ID_RE.pattern},
        "name": {"type": "string", "minLength": 1, "maxLength": 120},
        "version": {"type": "string", "pattern": _VERSION_RE.pattern},
        "description": {"type": "string", "maxLength": 500},
        "author": {"type": "string", "maxLength": 120},
        "entry": {"type": "string", "pattern": _ENTRY_RE.pattern, "description": "module.path:register_fn"},
        "permissions": {"type": "array", "items": {"type": "string", "enum": sorted(ALLOWED_PERMISSION_SET)}},
        "tools": {"type": "array", "items": {"type": "string"}},
        "enabled": {"type": "boolean", "default": True},
    },
    "additionalProperties": False,
}


@dataclass(frozen=True)
class PluginManifest:
    id: str
    name: str
    version: str
    entry: str
    description: str = ""
    author: str = ""
    permissions: tuple[str, ...] = field(default_factory=tuple)
    tools: tuple[str, ...] = field(default_factory=tuple)
    enabled: bool = True
    path: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "version": self.version,
            "description": self.description,
            "author": self.author,
            "entry": self.entry,
            "permissions": list(self.permissions),
            "tools": list(self.tools),
            "enabled": self.enabled,
            "path": self.path,
        }


def validate_manifest(data: Any, *, source_path: Path | None = None) -> PluginManifest:
    """Validate a plugin manifest dict strictly and return a ``PluginManifest``."""
    if not isinstance(data, dict):
        raise ValueError("Plugin manifest must be a JSON object.")

    allowed_keys = set(PLUGIN_MANIFEST_SCHEMA["properties"].keys())
    unknown = sorted(set(data.keys()) - allowed_keys)
    if unknown:
        raise ValueError(f"Unknown plugin manifest field(s): {', '.join(unknown)}")

    plugin_id = str(data.get("id") or "").strip()
    if not _ID_RE.match(plugin_id):
        raise ValueError(f"Invalid plugin id '{plugin_id}' (use lowercase letters, digits, '-' or '_').")

    name = str(data.get("name") or "").strip()
    if not name or len(name) > 120:
        raise ValueError("Plugin 'name' must be 1..120 characters.")

    version = str(data.get("version") or "").strip()
    if not _VERSION_RE.match(version):
        raise ValueError(f"Invalid plugin version '{version}' (expected semver like 1.0.0).")

    entry = str(data.get("entry") or "").strip()
    if not _ENTRY_RE.match(entry):
        raise ValueError(f"Invalid plugin entry '{entry}' (expected 'module.path:register_fn').")

    description = str(data.get("description") or "").strip()
    if len(description) > 500:
        raise ValueError("Plugin 'description' must be at most 500 characters.")

    author = str(data.get("author") or "").strip()
    if len(author) > 120:
        raise ValueError("Plugin 'author' must be at most 120 characters.")

    raw_perms = data.get("permissions") or []
    if not isinstance(raw_perms, list):
        raise ValueError("Plugin 'permissions' must be a list of strings.")
    perms: list[str] = []
    for p in raw_perms:
        if not isinstance(p, str) or p not in ALLOWED_PERMISSION_SET:
            raise ValueError(f"Unknown or disallowed plugin permission: {p!r}")
        if p not in perms:
            perms.append(p)

    raw_tools = data.get("tools") or []
    if not isinstance(raw_tools, list) or not all(isinstance(t, str) and t.strip() for t in raw_tools):
        raise ValueError("Plugin 'tools' must be a list of non-empty tool names.")

    enabled = bool(data.get("enabled", True))
    return PluginManifest(
        id=plugin_id,
        name=name,
        version=version,
        entry=entry,
        description=description,
        author=author,
        permissions=tuple(perms),
        tools=tuple(t.strip() for t in raw_tools),
        enabled=enabled,
        path=str(source_path) if source_path else "",
    )


def validate_manifest_file(path: str | Path) -> PluginManifest:
    """Read and validate a ``plugin.json`` file from disk."""
    p = Path(path).expanduser().resolve()
    if not p.is_file():
        raise FileNotFoundError(f"Plugin manifest not found: {p}")
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"Invalid JSON in {p.name}: {exc}") from exc
    return validate_manifest(data, source_path=p)


def plugins_dir(settings) -> Path:
    d = Path(settings.data_dir) / "plugins"
    d.mkdir(parents=True, exist_ok=True)
    return d


def discover_plugins(root: str | Path) -> tuple[list[PluginManifest], list[dict[str, str]]]:
    """Scan ``root`` for valid ``<plugin>/plugin.json`` manifests without executing code."""
    base = Path(root).expanduser().resolve()
    if not base.is_dir():
        return [], []
    manifests: list[PluginManifest] = []
    errors: list[dict[str, str]] = []
    for child in sorted(base.iterdir()):
        if not child.is_dir() or child.is_symlink():
            continue
        manifest_file = child / "plugin.json"
        if not manifest_file.is_file():
            continue
        try:
            resolved = manifest_file.resolve()
            if not resolved.is_relative_to(base):
                errors.append({"path": str(child), "error": "Manifest path escapes plugins directory"})
                continue
            manifests.append(validate_manifest_file(resolved))
        except Exception as exc:  # noqa: BLE001
            errors.append({"path": str(manifest_file), "error": str(exc)})
    return manifests, errors


def load_plugin(manifest: PluginManifest, tool_registry, *, trusted: bool = False) -> dict[str, Any]:
    """Import and run a validated plugin's register entry point.

    Requires ``trusted=True``. The callable receives ``(tool_registry, manifest)``.
    """
    if not trusted:
        raise PermissionError(
            f"Refusing to load plugin '{manifest.id}' without explicit trusted=True approval."
        )
    if not manifest.enabled:
        return {"ok": False, "id": manifest.id, "reason": "disabled"}

    module_name, fn_name = manifest.entry.split(":", 1)
    module = importlib.import_module(module_name)
    register_fn = getattr(module, fn_name, None)
    if not callable(register_fn):
        raise ValueError(f"Plugin entry '{manifest.entry}' is not callable.")
    result = register_fn(tool_registry, manifest)
    log.info("loaded plugin %s v%s", manifest.id, manifest.version)
    return {"ok": True, "id": manifest.id, "version": manifest.version, "result": result}
