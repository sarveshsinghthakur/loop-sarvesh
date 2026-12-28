"""Microphone recording for the CLI `/mic` command.

Real capture through the optional `sounddevice` package (which needs numpy).
When the package is missing we raise NotConfigured with the install command —
we never pretend audio was recorded.
"""
from __future__ import annotations

import io
import wave

from backend.core.errors import NotConfigured

SAMPLE_RATE = 16000


def availability() -> tuple[bool, str]:
    try:
        import sounddevice  # noqa: F401
    except Exception:
        return False, "Microphone recording needs the optional dependency. Run: pip install sounddevice numpy"
    try:
        import numpy  # noqa: F401
    except Exception:
        return False, "Microphone recording needs numpy. Run: pip install sounddevice numpy"
    return True, ""


def record(seconds: float = 5.0, *, sample_rate: int = SAMPLE_RATE) -> tuple[bytes, str, int]:
    """Record mono 16-bit audio from the default input device.

    Returns (wav_bytes, filename, duration_seconds).
    """
    ok, reason = availability()
    if not ok:
        raise NotConfigured(reason)
    seconds = max(0.5, min(float(seconds), 120.0))
    import sounddevice as sd

    frames = sd.rec(int(seconds * sample_rate), samplerate=sample_rate, channels=1, dtype="int16")
    sd.wait()
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(sample_rate)
        handle.writeframes(frames.tobytes())
    return buffer.getvalue(), "microphone.wav", int(seconds)
