"""Structured logging with secret redaction.

API keys, tokens and passwords must never reach log files. A redaction filter
scrubs known secret values plus common key-shaped strings from every record.
"""
from __future__ import annotations

import logging
import re
import sys
import threading
from pathlib import Path

_REDACT_PATTERNS = [
    re.compile(r"(sk-[A-Za-z0-9_\-]{8,})"),
    re.compile(r"(Bearer\s+)[A-Za-z0-9_\-\.=]{8,}", re.IGNORECASE),
    re.compile(r"(ya29\.[A-Za-z0-9_\-\.]{8,})"),
    re.compile(r"(AIza[A-Za-z0-9_\-]{20,})"),
    re.compile(r"(ghp_[A-Za-z0-9]{20,})"),
    re.compile(r"(gho_[A-Za-z0-9]{20,})"),
    re.compile(r"(gsk_[A-Za-z0-9_\-]{20,})"),
    re.compile(r"(hf_[A-Za-z0-9]{20,})"),
    re.compile(r"(AKIA[0-9A-Z]{16})"),
    re.compile(r"(xox[baprs]-[A-Za-z0-9\-]{8,})"),
]

_registered_secrets: set[str] = set()
_secrets_lock = threading.Lock()


def register_secret(value: str) -> None:
    """Register a live secret value so it is scrubbed from all log output."""
    if value and len(value) >= 6:
        with _secrets_lock:
            _registered_secrets.add(value)


def redact(text: str) -> str:
    with _secrets_lock:
        secrets_snapshot = tuple(_registered_secrets)
    for secret in secrets_snapshot:
        if secret in text:
            text = text.replace(secret, "***REDACTED***")
    for pat in _REDACT_PATTERNS:
        text = pat.sub(lambda m: (m.group(1) if m.lastindex else "") + "***REDACTED***", text)
    return text


class RedactingFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.msg, str):
            record.msg = redact(record.msg)
        if record.args:
            # Redact strings but leave numbers/bools untouched so %d / %f
            # formatting keeps working (str() would raise TypeError there).
            def scrub(value):
                return redact(value) if isinstance(value, str) else value

            if isinstance(record.args, dict):
                record.args = {k: scrub(v) for k, v in record.args.items()}
            else:
                record.args = tuple(scrub(a) for a in record.args)
        return True


def setup_logging(logs_dir: Path, level: int = logging.INFO) -> logging.Logger:
    logger = logging.getLogger("loop")
    if logger.handlers:
        return logger
    logger.setLevel(level)
    logger.propagate = False
    fmt = logging.Formatter("%(asctime)s %(levelname)-7s %(name)s: %(message)s")
    filt = RedactingFilter()

    sh = logging.StreamHandler(sys.stderr)
    sh.setFormatter(fmt)
    sh.addFilter(filt)
    logger.addHandler(sh)

    logs_dir.mkdir(parents=True, exist_ok=True)
    fh = logging.FileHandler(logs_dir / "loop.log", encoding="utf-8")
    fh.setFormatter(fmt)
    fh.addFilter(filt)
    logger.addHandler(fh)
    return logger


def get_logger(name: str = "loop") -> logging.Logger:
    return logging.getLogger(name if name.startswith("loop") else f"loop.{name}")