"""Image generation tests: config, vault key, provider call, history, export."""
from __future__ import annotations

import asyncio

import pytest


def test_config_and_key(services):
    cfg = services.images.get_config()
    assert cfg["provider"] == "gemini"
    assert cfg["has_key"] is False
    services.images.update_config({"provider": "openai", "model": "gpt-image-1", "default_ratio": "16:9"})
    services.images.set_api_key("sk-test", "openai")
    cfg = services.images.get_config()
    assert cfg["has_key"] is True
    assert cfg["default_ratio"] == "16:9"


def test_generate_requires_key(services):
    services.images.update_config({"provider": "openai"})
    with pytest.raises(Exception):
        asyncio.run(services.images.generate("a fox"))


def test_generate_and_history(services, monkeypatch):
    services.images.update_config({"provider": "openai", "model": "gpt-image-1"})
    services.images.set_api_key("sk-test", "openai")
    services.coding  # ensure container wiring is complete

    async def fake_openai(self, prompt, key, cfg, provider, model, size, reference, ref_name, variations):
        return [(b"\x89PNG fake bytes", "image/png")]

    monkeypatch.setattr("backend.images.service.ImageService._openai_like", fake_openai)
    result = asyncio.run(services.images.generate("a fox in snow", ratio="16:9"))
    assert result["ok"] is True
    item = result["images"][0]
    assert item["status"] == "done"
    assert services.images.image_path(item["image_path"]).is_file()
    history = services.images.history()
    assert history[0]["id"] == item["id"]
    assert history[0]["size"] == "1792x1024"

    # export needs approval
    from backend.core.errors import LoopError  # noqa: F401 - imported for parity

    with pytest.raises(PermissionError):
        services.images.export(item["id"], str(services.settings.data_dir))
    assert services.images.delete(item["id"]) is True
    assert services.images.history() == []
