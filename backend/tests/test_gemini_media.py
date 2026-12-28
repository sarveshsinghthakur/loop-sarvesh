"""Gemini provider tests for image generation and speech (mocked HTTP)."""
from __future__ import annotations

import asyncio
import base64
import struct

import pytest


class FakeResponse:
    def __init__(self, payload: dict, status: int = 200):
        self._payload = payload
        self.status_code = status
        self.text = str(payload)
        self.content = b""

    def json(self):
        return self._payload

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(self.text)


class FakeClient:
    calls: list[tuple[str, dict]] = []
    payload: dict = {}

    def __init__(self, *args, **kwargs):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def post(self, url, **kwargs):
        FakeClient.calls.append((url, kwargs))
        return FakeResponse(FakeClient.payload)

    async def get(self, url, **kwargs):
        FakeClient.calls.append((url, kwargs))
        return FakeResponse(FakeClient.payload)

    async def aclose(self):
        return None


@pytest.fixture(autouse=True)
def reset_fake():
    FakeClient.calls = []
    FakeClient.payload = {}


def test_pcm_wav_wrapper():
    from backend.voice.service import pcm_to_wav

    pcm = b"\x00\x00" * 100
    data = pcm_to_wav(pcm)
    assert data[:4] == b"RIFF"
    assert data[8:12] == b"WAVE"
    rate = struct.unpack("<I", data[24:28])[0]
    assert rate == 24000


def test_first_inline_audio():
    from backend.voice.service import VoiceService

    payload = {"candidates": [{"content": {"parts": [{"inlineData": {"mimeType": "audio/L16", "data": base64.b64encode(b"pcm").decode()}}]}}]}
    data, mime = VoiceService._first_inline_audio(payload)
    assert data == b"pcm"
    assert mime == "audio/L16"
    assert VoiceService._first_inline_audio({"candidates": []}) is None


def test_voice_provider_switch_defaults(services):
    services.voice.update_config({"provider": "elevenlabs"})
    cfg = services.voice.get_config()
    assert cfg["provider"] == "elevenlabs"
    assert cfg["model_id"] == "eleven_multilingual_v2"
    cfg = services.voice.update_config({"provider": "gemini"})
    assert cfg["provider"] == "gemini"
    assert cfg["model_id"] == "gemini-2.5-flash-preview-tts"
    assert cfg["stt_model"] == "gemini-2.5-flash"
    assert cfg["voice_id"] == "Kore"


def test_gemini_tts_returns_wav(services, monkeypatch):
    services.voice.update_config({"provider": "gemini", "enabled": True})
    services.voice.set_api_key("AIza-test", "gemini")
    pcm = b"\x01\x00" * 120
    FakeClient.payload = {"candidates": [{"content": {"parts": [{"inlineData": {"mimeType": "audio/L16;codec=pcm;rate=24000", "data": base64.b64encode(pcm).decode()}}]}}]}
    monkeypatch.setattr("backend.voice.service.httpx.AsyncClient", lambda *a, **k: FakeClient())

    result = asyncio.run(services.voice.synthesize("Hello there"))
    assert result["mime"] == "audio/wav"
    assert result["file"].endswith(".wav")
    assert result["audio"][:4] == b"RIFF"
    path = services.voice.audio_path(result["file"])
    assert path.is_file()
    assert "gemini-2.5-flash-preview-tts" in FakeClient.calls[0][0]
    body = FakeClient.calls[0][1]["json"]
    assert body["generationConfig"]["responseModalities"] == ["AUDIO"]
    assert body["generationConfig"]["speechConfig"]["voiceConfig"]["prebuiltVoiceConfig"]["voiceName"] == "Kore"


def test_gemini_stt(services, monkeypatch):
    services.voice.update_config({"provider": "gemini"})
    services.voice.set_api_key("AIza-test", "gemini")
    FakeClient.payload = {"candidates": [{"content": {"parts": [{"text": "open the scheduler"}]}}]}
    monkeypatch.setattr("backend.voice.service.httpx.AsyncClient", lambda *a, **k: FakeClient())

    result = asyncio.run(services.voice.transcribe(b"audio-bytes", "speech.webm"))
    assert result["text"] == "open the scheduler"
    assert "speech.webm" not in FakeClient.calls[0][0]


def test_gemini_voices_without_key(services):
    services.voice.update_config({"provider": "gemini"})
    voices = asyncio.run(services.voice.voices())
    assert any(v["voice_id"] == "Kore" for v in voices)


def test_gemini_image_generate(services, monkeypatch):
    services.images.update_config({"provider": "gemini", "model": "gemini-2.5-flash-image"})
    services.images.set_api_key("AIza-test", "gemini")
    png = b"\x89PNG\r\n\x1a\nfake-image"
    FakeClient.payload = {"candidates": [{"content": {"parts": [{"inlineData": {"mimeType": "image/png", "data": base64.b64encode(png).decode()}}]}}]}
    monkeypatch.setattr("backend.images.service.httpx.AsyncClient", lambda *a, **k: FakeClient())

    result = asyncio.run(services.images.generate("a fox in snow", ratio="1:1"))
    assert result["ok"] is True
    item = result["images"][0]
    assert item["provider"] == "gemini"
    assert services.images.image_path(item["image_path"]).read_bytes() == png
    assert "gemini-2.5-flash-image:generateContent" in FakeClient.calls[0][0]
    assert FakeClient.calls[0][1]["headers"]["x-goog-api-key"] == "AIza-test"


def test_gemini_imagen_predict(services, monkeypatch):
    services.images.update_config({"provider": "gemini", "model": "imagen-4.0-generate-001"})
    services.images.set_api_key("AIza-test", "gemini")
    FakeClient.payload = {"predictions": [{"bytesBase64Encoded": base64.b64encode(b"png-bytes").decode(), "mimeType": "image/png"}]}
    monkeypatch.setattr("backend.images.service.httpx.AsyncClient", lambda *a, **k: FakeClient())

    result = asyncio.run(services.images.generate("a lighthouse", ratio="16:9"))
    assert result["images"][0]["status"] == "done"
    assert ":predict" in FakeClient.calls[0][0]
    assert FakeClient.calls[0][1]["json"]["parameters"]["aspectRatio"] == "16:9"


def test_gemini_image_no_image_is_an_error(services, monkeypatch):
    services.images.update_config({"provider": "gemini", "model": "gemini-2.5-flash-image"})
    services.images.set_api_key("AIza-test", "gemini")
    FakeClient.payload = {"candidates": [{"content": {"parts": [{"text": "I cannot make that image."}]}}]}
    monkeypatch.setattr("backend.images.service.httpx.AsyncClient", lambda *a, **k: FakeClient())

    with pytest.raises(RuntimeError):
        asyncio.run(services.images.generate("blocked request"))
    history = services.images.history()
    assert history[0]["status"] == "error"
