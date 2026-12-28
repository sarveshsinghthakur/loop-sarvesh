"""Tests for the CLI speech-to-text, microphone, call and computer commands."""
from __future__ import annotations

from backend.commands import execute_command


async def test_stt_transcribes_a_file(services, tmp_path, monkeypatch):
    audio = tmp_path / "note.wav"
    audio.write_bytes(b"RIFFfake")

    async def fake_transcribe(data: bytes, filename: str = "speech.webm") -> dict:
        assert data == b"RIFFfake"
        assert filename == "note.wav"
        return {"text": "hello from audio", "language": "en"}

    monkeypatch.setattr(services.voice, "transcribe", fake_transcribe)
    result = await execute_command(services, f"/stt {audio}", surface="cli")
    assert result["ok"] is True
    assert "hello from audio" in result["output"]


async def test_stt_rejects_missing_file(services, tmp_path):
    result = await execute_command(services, f"/stt {tmp_path / 'nope.wav'}", surface="cli")
    assert result["ok"] is False
    assert "not found" in result["output"]


async def test_mic_reports_missing_dependency(services, monkeypatch):
    import backend.voice.record as recorder

    monkeypatch.setattr(recorder, "availability", lambda: (False, "Run: pip install sounddevice numpy"))
    result = await execute_command(services, "/mic 3", surface="cli")
    assert result["ok"] is False
    assert "sounddevice" in result["output"]


async def test_mic_records_and_sends(services, monkeypatch):
    import backend.voice.record as recorder

    monkeypatch.setattr(recorder, "availability", lambda: (True, ""))
    monkeypatch.setattr(recorder, "record", lambda seconds: (b"wavbytes", "microphone.wav", 4))

    async def fake_transcribe(data: bytes, filename: str = "speech.webm") -> dict:
        return {"text": "summarize my tasks", "language": "en"}

    async def fake_agent_run(**kwargs) -> dict:
        assert kwargs["message"] == "summarize my tasks"
        return {"content": "You have two tasks.", "conversation_id": "c1"}

    monkeypatch.setattr(services.voice, "transcribe", fake_transcribe)
    monkeypatch.setattr(services.agent, "run", fake_agent_run)
    result = await execute_command(services, "/mic 4 --send", surface="cli")
    assert result["ok"] is True
    assert "summarize my tasks" in result["output"]
    assert "You have two tasks." in result["output"]


async def test_call_needs_explicit_yes(services):
    result = await execute_command(services, "/call +15551234567 :: say hello", surface="cli")
    assert result["ok"] is False
    assert "--yes" in result["output"]


async def test_computer_status_and_enable(services):
    status = await execute_command(services, "/computer status", surface="cli")
    assert status["ok"] is True
    assert "Local computer" in status["output"]

    enabled = await execute_command(services, "/computer on example.com", surface="cli")
    assert enabled["ok"] is True
    perms = services.local_computer.permissions()
    assert perms["enabled"] is True
    assert perms["urls"] == ["example.com"]
    assert services.computer.enabled is True
    assert "example.com" in services.computer.allowlist

    denied = await execute_command(services, "/computer open https://evil.test", surface="cli")
    assert denied["ok"] is False
    assert "approval" in denied["output"].lower()

    stopped = await execute_command(services, "/computer stop", surface="cli")
    assert stopped["ok"] is True
    assert services.local_computer.permissions()["enabled"] is False
    assert services.computer.enabled is False
