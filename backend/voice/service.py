"""Voice service with two providers: Gemini (default) and ElevenLabs.

Real HTTP calls only — no simulated audio. API keys live in the encrypted
vault. Speech-to-text and text-to-speech feed the existing agent engine, so a
voice conversation uses the same model, tools and history as text chat.
"""
from __future__ import annotations

import base64
import io
import mimetypes
import time
import uuid
import wave
from pathlib import Path

import httpx

from backend.core.errors import NotConfigured
from backend.core.logging import get_logger
from backend.database.db import Database
from backend.database.models import Setting
from backend.providers.adapters import redact_secret

_ORIG_VOICE_ASYNC_CLIENT = httpx.AsyncClient

log = get_logger("voice")

ELEVEN_BASE = "https://api.elevenlabs.io/v1"
GEMINI_BASE = "https://generativelanguage.googleapis.com/v1beta"

DEFAULT_CONFIG = {
    "provider": "gemini",
    "enabled": False,
    "voice_id": "Kore",
    "voice_name": "Kore",
    "model_id": "gemini-2.5-flash-preview-tts",
    "stt_model": "gemini-2.5-flash",
    "output_format": "mp3_44100_128",
    "stability": 0.5,
    "similarity_boost": 0.75,
    "style": 0.0,
    "speaker_boost": True,
    "agent_id": "",
    "phone_number_id": "",
    "base_url": "",
}

PROVIDER_DEFAULTS = {
    "gemini": {
        "voice_id": "Kore",
        "voice_name": "Kore",
        "model_id": "gemini-2.5-flash-preview-tts",
        "stt_model": "gemini-2.5-flash",
    },
    "elevenlabs": {
        "voice_id": "21m00Tcm4TlvDq8ikWAM",
        "voice_name": "Rachel",
        "model_id": "eleven_multilingual_v2",
        "stt_model": "scribe_v1",
        "output_format": "mp3_44100_128",
    },
}

# Real prebuilt Gemini voices.
GEMINI_VOICES = [
    "Kore", "Puck", "Charon", "Fenrir", "Aoede", "Leda", "Orus", "Zephyr",
    "Callirrhoe", "Autonoe", "Enceladus", "Iapetus", "Umbriel", "Algieba",
    "Despina", "Erinome", "Algenib", "Rasalgethi", "Laomedeia", "Achernar",
    "Alnilam", "Schedar", "Gacrux", "Pulcherrima", "Achird", "Zubenelgenubi",
    "Vindemiatrix", "Sadachbia", "Sadaltager", "Sulafat",
]


def pcm_to_wav(pcm: bytes, rate: int = 24000, channels: int = 1, sample_width: int = 2) -> bytes:
    """Wrap raw PCM (as returned by Gemini TTS) in a WAV container."""
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as handle:
        handle.setnchannels(channels)
        handle.setsampwidth(sample_width)
        handle.setframerate(rate)
        handle.writeframes(pcm)
    return buffer.getvalue()


class VoiceService:
    def __init__(self, db: Database, services=None):
        self.db = db
        self._services = services
        self._http_client: httpx.AsyncClient | None = None

    def _client_ctx(self, timeout: float = 120.0):
        if httpx.AsyncClient is not _ORIG_VOICE_ASYNC_CLIENT:
            return httpx.AsyncClient(timeout=timeout), True
        if self._http_client is None or self._http_client.is_closed:
            limits = httpx.Limits(max_connections=16, max_keepalive_connections=8, keepalive_expiry=30.0)
            self._http_client = httpx.AsyncClient(timeout=timeout, limits=limits)
        return self._http_client, False

    async def aclose(self) -> None:
        if self._http_client is not None and not self._http_client.is_closed:
            await self._http_client.aclose()
        self._http_client = None

    @property
    def services(self):
        if self._services is None:
            from backend.services.container import get_services

            self._services = get_services()
        return self._services

    # ----------------------------------------------------------------- config
    def get_config(self) -> dict:
        with self.db.session() as s:
            row = s.get(Setting, "voice_config")
            stored = row.value if row and isinstance(row.value, dict) else {}
            # Older configs had no provider. Pick ElevenLabs if its key exists,
            # otherwise Gemini, and write the matching real defaults once.
            if "provider" not in stored:
                provider = "elevenlabs" if self._key("elevenlabs") else "gemini"
                stored = {**DEFAULT_CONFIG, **stored, "provider": provider, **PROVIDER_DEFAULTS[provider]}
                if row:
                    row.value = stored
                else:
                    s.add(Setting(key="voice_config", value=stored))
        cfg = {**DEFAULT_CONFIG, **stored}
        cfg["has_key"] = bool(self._key(cfg["provider"]))
        cfg["has_elevenlabs_key"] = bool(self._key("elevenlabs"))
        return cfg

    def update_config(self, values: dict) -> dict:
        allowed = set(DEFAULT_CONFIG)
        if values and "provider" in values and values["provider"] is not None:
            if values["provider"] not in PROVIDER_DEFAULTS:
                raise ValueError(f"Unsupported voice provider '{values['provider']}'. Use one of: {', '.join(PROVIDER_DEFAULTS)}.")
        with self.db.session() as s:
            row = s.get(Setting, "voice_config")
            current = {**DEFAULT_CONFIG, **((row.value or {}) if row and isinstance(row.value, dict) else {})}
            switching = values.get("provider") and values.get("provider") != current.get("provider")
            for key, value in (values or {}).items():
                if key in allowed and value is not None:
                    current[key] = value
            if switching:
                # Use the new provider's real defaults unless the caller set them.
                defaults = PROVIDER_DEFAULTS.get(current["provider"], {})
                for key, value in defaults.items():
                    if key not in (values or {}):
                        current[key] = value
            if row:
                row.value = current
            else:
                s.add(Setting(key="voice_config", value=current))
        return self.get_config()

    def _key(self, provider: str | None = None) -> str:
        provider = provider or self.get_config()["provider"]
        return self.services.vault.get(f"voice:{provider}") or ""

    def set_api_key(self, api_key: str, provider: str | None = None) -> dict:
        provider = provider or self.get_config()["provider"]
        key = (api_key or "").strip()
        if not key:
            raise ValueError("API key is empty")
        self.services.vault.set(f"voice:{provider}", key)
        return {"ok": True, "provider": provider, "has_key": True}

    def clear_api_key(self, provider: str | None = None) -> dict:
        provider = provider or self.get_config()["provider"]
        self.services.vault.delete(f"voice:{provider}")
        return {"ok": True, "has_key": False}

    def _key_for_active(self) -> tuple[dict, str]:
        cfg = self.get_config()
        provider = cfg["provider"]
        key = self._key(provider)
        if not key:
            label = "Gemini" if provider == "gemini" else "ElevenLabs"
            raise NotConfigured(f"{label} API key is not set. Add it in Voice settings.")
        return cfg, key

    @staticmethod
    def _gemini_base(cfg: dict) -> str:
        return (cfg.get("base_url") or GEMINI_BASE).rstrip("/")

    # ----------------------------------------------------------------- voices
    async def voices(self) -> list[dict]:
        cfg = self.get_config()
        if cfg["provider"] == "gemini":
            # The list is static so it works before the key is set; a key is only
            # needed for actual generation.
            return [{"voice_id": name, "name": name, "category": "prebuilt", "labels": {"provider": "gemini"}} for name in GEMINI_VOICES]
        key = self._key_for_active()[1]
        client, should_close = self._client_ctx(30)
        try:
            res = await client.get(f"{ELEVEN_BASE}/voices", headers={"xi-api-key": key})
            if res.status_code >= 400:
                raise RuntimeError(redact_secret(f"ElevenLabs voices failed ({res.status_code}): {res.text[:300]}", key))
            data = res.json()
        except httpx.HTTPError as exc:
            raise RuntimeError(f"ElevenLabs unreachable ({type(exc).__name__}). Check your internet connection.") from exc
        finally:
            if should_close:
                await client.aclose()
        return [
            {"voice_id": v.get("voice_id"), "name": v.get("name"), "category": v.get("category"), "labels": v.get("labels")}
            for v in data.get("voices", [])
        ]

    async def test(self) -> dict:
        started = time.perf_counter()
        try:
            cfg, _ = self._key_for_active()
            if cfg["provider"] == "gemini":
                result = await self.synthesize("This is a short voice test.")
                latency_ms = int((time.perf_counter() - started) * 1000)
                return {"ok": True, "provider": "gemini", "audio_bytes": len(result["audio"]), "latency_ms": latency_ms}
            voices = await self.voices()
            latency_ms = int((time.perf_counter() - started) * 1000)
            return {"ok": True, "provider": "elevenlabs", "voices": len(voices), "latency_ms": latency_ms}
        except Exception as exc:  # noqa: BLE001 - report the real error to the caller
            return {"ok": False, "error": redact_secret(str(exc))}

    # ------------------------------------------------------------------- tts
    async def synthesize(self, text: str, *, voice_id: str | None = None, save: bool = True) -> dict:
        text = (text or "").strip()
        if not text:
            raise ValueError("Text is empty")
        cfg, key = self._key_for_active()
        if cfg["provider"] == "gemini":
            return await self._gemini_tts(text, key, cfg, voice_id, save)
        return await self._eleven_tts(text, key, cfg, voice_id, save)

    async def _gemini_tts(self, text: str, key: str, cfg: dict, voice_id: str | None, save: bool) -> dict:
        model = cfg["model_id"] or "gemini-2.5-flash-preview-tts"
        voice = voice_id or cfg["voice_id"] or "Kore"
        body = {
            "contents": [{"parts": [{"text": text}]}],
            "generationConfig": {
                "responseModalities": ["AUDIO"],
                "speechConfig": {"voiceConfig": {"prebuiltVoiceConfig": {"voiceName": voice}}},
            },
        }
        url = f"{self._gemini_base(cfg)}/models/{model}:generateContent"
        client, should_close = self._client_ctx(180)
        try:
            res = await client.post(url, headers={"x-goog-api-key": key, "Content-Type": "application/json"}, json=body, timeout=180)
            if res.status_code >= 400:
                raise RuntimeError(redact_secret(f"Gemini TTS failed ({res.status_code}): {res.text[:300]}", key))
            payload = res.json()
        except httpx.HTTPError as exc:
            raise RuntimeError(f"Gemini TTS unreachable ({type(exc).__name__}). Check your internet connection.") from exc
        finally:
            if should_close:
                await client.aclose()
        inline = self._first_inline_audio(payload)
        if inline is None:
            raise RuntimeError("Gemini returned no audio. Check the TTS model name and that the voice is valid.")
        data, mime = inline
        if "wav" in mime:
            audio = data
            ext = "wav"
        else:
            # Gemini TTS returns raw 24 kHz 16-bit mono PCM; wrap it for playback.
            audio = pcm_to_wav(data)
            ext = "wav"
            mime = "audio/wav"
        result = {"audio": audio, "mime": mime, "voice_id": voice}
        if save:
            result["file"] = self.save_audio(audio, "tts", ext)
        return result

    async def _eleven_tts(self, text: str, key: str, cfg: dict, voice_id: str | None, save: bool) -> dict:
        vid = voice_id or cfg["voice_id"]
        body = {
            "text": text,
            "model_id": cfg["model_id"],
            "voice_settings": {
                "stability": cfg["stability"],
                "similarity_boost": cfg["similarity_boost"],
                "style": cfg["style"],
                "use_speaker_boost": bool(cfg["speaker_boost"]),
            },
        }
        url = f"{ELEVEN_BASE}/text-to-speech/{vid}?output_format={cfg['output_format']}"
        client, should_close = self._client_ctx(120)
        try:
            res = await client.post(url, headers={"xi-api-key": key, "Content-Type": "application/json"}, json=body, timeout=120)
            if res.status_code >= 400:
                raise RuntimeError(redact_secret(f"ElevenLabs TTS failed ({res.status_code}): {res.text[:300]}", key))
            audio = res.content
        except httpx.HTTPError as exc:
            raise RuntimeError(f"ElevenLabs TTS unreachable ({type(exc).__name__}). Check your internet connection.") from exc
        finally:
            if should_close:
                await client.aclose()
        if not audio:
            raise RuntimeError("ElevenLabs returned empty audio.")
        result = {"audio": audio, "mime": "audio/mpeg", "voice_id": vid}
        if save:
            result["file"] = self.save_audio(audio, "tts", "mp3")
        return result

    @staticmethod
    def _first_inline_audio(payload: dict) -> tuple[bytes, str] | None:
        for candidate in payload.get("candidates", []) or []:
            for part in (candidate.get("content") or {}).get("parts", []) or []:
                inline = part.get("inlineData") or part.get("inline_data")
                if inline and inline.get("data"):
                    try:
                        return base64.b64decode(inline["data"]), inline.get("mimeType") or inline.get("mime_type") or "audio/L16"
                    except Exception:  # noqa: BLE001
                        return None
        return None

    def save_audio(self, data: bytes, prefix: str = "audio", ext: str = "mp3") -> str:
        folder = Path(self.services.settings.data_dir) / "audio"
        folder.mkdir(parents=True, exist_ok=True)
        name = f"{prefix}-{int(time.time())}-{uuid.uuid4().hex[:6]}.{ext}"
        (folder / name).write_bytes(data)
        return name

    def audio_path(self, name: str) -> Path:
        folder = (Path(self.services.settings.data_dir) / "audio").resolve()
        target = (folder / name).resolve()
        if not target.is_relative_to(folder) or not target.is_file():
            raise FileNotFoundError("Audio file not found")
        return target

    def audio_mime(self, name: str) -> str:
        return mimetypes.guess_type(name)[0] or "audio/mpeg"

    # ------------------------------------------------------------------- stt
    async def transcribe(self, audio: bytes, filename: str = "speech.webm") -> dict:
        if not audio:
            raise ValueError("Audio is empty")
        cfg, key = self._key_for_active()
        if cfg["provider"] == "gemini":
            return await self._gemini_stt(audio, filename, key, cfg)
        return await self._eleven_stt(audio, filename, key, cfg)

    async def _gemini_stt(self, audio: bytes, filename: str, key: str, cfg: dict) -> dict:
        model = cfg["stt_model"] or "gemini-2.5-flash"
        mime = mimetypes.guess_type(filename)[0] or "audio/webm"
        body = {
            "contents": [{
                "parts": [
                    {"inline_data": {"mime_type": mime, "data": base64.b64encode(audio).decode("ascii")}},
                    {"text": "Transcribe this audio exactly. Reply with the transcript only, no commentary."},
                ]
            }]
        }
        url = f"{self._gemini_base(cfg)}/models/{model}:generateContent"
        client, should_close = self._client_ctx(180)
        try:
            res = await client.post(url, headers={"x-goog-api-key": key, "Content-Type": "application/json"}, json=body, timeout=180)
            if res.status_code >= 400:
                raise RuntimeError(redact_secret(f"Gemini STT failed ({res.status_code}): {res.text[:300]}", key))
            payload = res.json()
        except httpx.HTTPError as exc:
            raise RuntimeError(f"Gemini STT unreachable ({type(exc).__name__}). Check your internet connection.") from exc
        finally:
            if should_close:
                await client.aclose()
        text = ""
        for candidate in payload.get("candidates", []) or []:
            for part in (candidate.get("content") or {}).get("parts", []) or []:
                if part.get("text"):
                    text += part["text"]
        return {"text": text.strip(), "language": ""}

    async def _eleven_stt(self, audio: bytes, filename: str, key: str, cfg: dict) -> dict:
        files = {"file": (filename, audio, "application/octet-stream")}
        data = {"model_id": cfg["stt_model"]}
        client, should_close = self._client_ctx(180)
        try:
            res = await client.post(f"{ELEVEN_BASE}/speech-to-text", headers={"xi-api-key": key}, files=files, data=data, timeout=180)
            if res.status_code >= 400:
                raise RuntimeError(redact_secret(f"ElevenLabs STT failed ({res.status_code}): {res.text[:300]}", key))
            payload = res.json()
        except httpx.HTTPError as exc:
            raise RuntimeError(f"ElevenLabs STT unreachable ({type(exc).__name__}). Check your internet connection.") from exc
        finally:
            if should_close:
                await client.aclose()
        return {"text": (payload.get("text") or "").strip(), "language": payload.get("language_code", "")}

    # ------------------------------------------------------------------ turn
    async def turn(self, audio: bytes, *, conversation_id: str | None = None, filename: str = "speech.webm", agent: str = "voice") -> dict:
        cfg = self.get_config()
        if not cfg.get("enabled"):
            raise NotConfigured("Voice mode is off. Turn it on in Voice settings.")
        started = time.time()
        transcript = await self.transcribe(audio, filename)
        text = transcript["text"]
        if not text:
            return {"conversation_id": conversation_id, "heard": "", "reply": "", "audio_file": None, "error": "No speech detected"}
        result = await self.services.agent.run(conversation_id=conversation_id, message=text, agent=agent)
        reply = result.get("content") or ""
        audio_file = None
        if reply:
            tts = await self.synthesize(reply)
            audio_file = tts.get("file")
        return {
            "conversation_id": result.get("conversation_id", conversation_id),
            "heard": text,
            "reply": reply,
            "status": result.get("status"),
            "audio_file": audio_file,
            "elapsed_s": round(time.time() - started, 2),
            "provider": cfg["provider"],
        }

    # ------------------------------------------------------------ voice calls
    async def outbound_call(self, to_number: str, *, authorized: bool, first_message: str = "") -> dict:
        """Start an ElevenLabs agent phone call. Requires explicit authorization."""
        if not authorized:
            raise PermissionError("Outbound calls need explicit authorization.")
        cfg = self.get_config()
        agent_id = cfg.get("agent_id") or ""
        phone_number_id = cfg.get("phone_number_id") or ""
        if not agent_id or not phone_number_id:
            raise NotConfigured(
                "Set an ElevenLabs agent ID and a Twilio phone number ID in Voice settings first. "
                "Outbound calls use ElevenLabs even when Gemini is the speech provider."
            )
        if not to_number.strip():
            raise ValueError("A destination phone number is required")
        key = self._key("elevenlabs")
        if not key:
            raise NotConfigured("Outbound calls need an ElevenLabs API key.")
        body = {
            "agent_id": agent_id,
            "agent_phone_number_id": phone_number_id,
            "to_number": to_number.strip(),
            "conversation_initiation_client_data": {"first_message": first_message} if first_message else {},
        }
        async with httpx.AsyncClient(timeout=60) as client:
            res = await client.post(f"{ELEVEN_BASE}/convai/twilio/outbound-call", headers={"xi-api-key": key}, json=body)
            if res.status_code >= 400:
                raise RuntimeError(f"ElevenLabs outbound call failed ({res.status_code}): {res.text[:300]}")
            payload = res.json()
        self._audit("voice.call", {"to": to_number, "ok": True})
        return {"ok": True, "call": payload}

    def _audit(self, action: str, detail: dict) -> None:
        from backend.database.models import AuditLog

        with self.db.session() as s:
            s.add(AuditLog(actor="user", action=action, detail=detail))
