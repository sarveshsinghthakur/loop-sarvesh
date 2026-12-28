"""Theme engine tests: presets, custom themes, import/export, CSS variables."""
from __future__ import annotations

from backend.themes.service import PRESETS


def test_ten_builtin_themes(services):
    themes = services.themes.list()
    builtin = [t for t in themes if t["builtin"]]
    assert len(builtin) == 10
    assert {t["id"] for t in builtin} == set(PRESETS)
    assert services.themes.active() == "dark"


def test_activate(services):
    theme = services.themes.set_active("dracula")
    assert theme["id"] == "dracula"
    assert services.themes.list()[0]["active"] is False
    css = services.themes.css_vars(theme)
    assert css["--canvas"] == "#282a36"


def test_custom_theme_crud(services):
    saved = services.themes.save("My Theme", {"bg": "#101010", "accent": "#ff0000"})
    assert saved["id"] == "my-theme"
    assert saved["tokens"]["bg"] == "#101010"
    assert saved["tokens"]["text"]  # defaults kept
    assert any(t["id"] == "my-theme" for t in services.themes.list())
    assert services.themes.delete("my-theme") is True
    assert services.themes.delete("nope") is False


def test_builtin_cannot_be_overwritten(services):
    try:
        services.themes.save("Dark", {"bg": "#111111"}, theme_id="dark")
    except ValueError:
        pass
    else:
        raise AssertionError("expected ValueError for built-in theme overwrite")


def test_import_export_roundtrip(services):
    exported = services.themes.export("nord")
    assert exported["id"] == "nord"
    imported = services.themes.import_json({**exported, "id": "nord-copy", "name": "Nord copy"}, activate=True)
    assert imported["id"] == "nord-copy"
    assert services.themes.active() == "nord-copy"
    assert services.themes.get("nord-copy")["tokens"]["bg"] == "#2e3440"
