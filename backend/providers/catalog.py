"""Predefined model catalog. Maintained independently of source code; can be
updated by editing the JSON file at backend/providers/catalog.json."""
from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

CATALOG_PATH = Path(__file__).parent / "catalog.json"

_CACHE: dict[str, Any] = {"mtime_ns": None, "size": None, "data": None}


def load_catalog() -> dict:
    """Load catalog.json with mtime/size-aware caching.

    Returns a deep copy so callers can safely annotate entries without mutating
    the shared cache.
    """
    try:
        stat = CATALOG_PATH.stat()
        if (
            _CACHE["data"] is not None
            and _CACHE["mtime_ns"] == stat.st_mtime_ns
            and _CACHE["size"] == stat.st_size
        ):
            return copy.deepcopy(_CACHE["data"])
        data = json.loads(CATALOG_PATH.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            data = {"providers": [], "models": []}
        _CACHE["mtime_ns"] = stat.st_mtime_ns
        _CACHE["size"] = stat.st_size
        _CACHE["data"] = data
        return copy.deepcopy(data)
    except Exception:
        return {"providers": [], "models": []}


def get_model_capabilities(kind: str, model_id: str) -> dict[str, Any]:
    """Return honest capability metadata for a model.

    Only reports values known from catalog.json (such as context window) and
    explicitly marks unknown fields as ``None`` — never invents costs or fake
    capability flags.
    """
    catalog = load_catalog()
    entry = next(
        (
            m
            for m in catalog.get("models", [])
            if m.get("kind") == kind and m.get("id") == model_id
        ),
        None,
    )
    if entry is None:
        return {
            "kind": kind,
            "model": model_id,
            "in_catalog": False,
            "context_window": None,
            "supports_tools": None,
            "supports_vision": None,
            "cost_per_1k_input": None,
            "cost_per_1k_output": None,
        }
    return {
        "kind": kind,
        "model": model_id,
        "in_catalog": True,
        "label": entry.get("label") or model_id,
        "context_window": entry.get("context"),
        "supports_tools": entry.get("supports_tools"),
        "supports_vision": entry.get("supports_vision"),
        "cost_per_1k_input": None,
        "cost_per_1k_output": None,
    }
