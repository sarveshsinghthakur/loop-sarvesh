"""Voice service tests: config, vault key, voice turn wiring, call authorization."""
from __future__ import annotations

import asyncio

import pytest


def test_config_and_key(services):
    cfg = services.voice.get_config()
    assert cfg["enabled"] is False
    assert cfg["has_key"] is False
    assert services.voice.set_api_key("el-test")["has_key"] is True
    assert services.voice.get_config()["has_key"] is True
    cfg = services.voice.update_config({"enabled": True, "voice_id": "abc", "stability": 0.4})
    assert cfg["enabled"] is True and cfg["voice_id"] == "abc"


def test_turn_uses_agent_engine(services, monkeypatch):
    services.voice.set_api_key("el-test")
    services.voice.update_config({"enabled": True})

    async def fake_transcribe(audio, filename="speech.webm"):
        return {"text": "what is on my calendar", "language": "eng"}

    async def fake_synth(text, voice_id=None, save=True):
        services.voice.save_audio(b"audio", "tts", "mp3")
        return {"audio": b"audio", "mime": "audio/mpeg", "file": "tts-test.mp3"}

    async def fake_agent_run(**kwargs):
        assert kwargs["message"] == "what is on my calendar"
        assert kwargs["agent"] == "voice"
        return {"conversation_id": "conv-1", "content": "You have one meeting.", "status": "done"}

    monkeypatch.setattr(services.voice, "transcribe", fake_transcribe)
    monkeypatch.setattr(services.voice, "synthesize", fake_synth)
    monkeypatch.setattr(services.agent, "run", fake_agent_run)

    result = asyncio.run(services.voice.turn(b"fake", conversation_id=None))
    assert result["heard"] == "what is on my calendar"
    assert result["reply"] == "You have one meeting."
    assert result["audio_file"] == "tts-test.mp3"


def test_turn_requires_voice_mode(services):
    services.voice.set_api_key("el-test")
    with pytest.raises(Exception):
        asyncio.run(services.voice.turn(b"fake"))


def test_outbound_call_needs_authorization(services):
    services.voice.set_api_key("el-test")
    with pytest.raises(PermissionError):
        asyncio.run(services.voice.outbound_call("+10000000000", authorized=False))
    with pytest.raises(Exception):
        asyncio.run(services.voice.outbound_call("+10000000000", authorized=True))
