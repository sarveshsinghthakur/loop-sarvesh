"""Encrypted local secret storage.

Strategy (in order of preference):
1. OS credential manager via `keyring` (Windows Credential Manager / macOS
   Keychain / Secret Service) for the vault master key.
2. Fallback: master key file with restrictive ACLs (Windows icacls / chmod 600).

All provider API keys and OAuth tokens are stored encrypted (Fernet) in a
single vault file. Plaintext secrets never touch the database, logs, or the
browser. The GUI only ever receives masked values.
"""
from __future__ import annotations

import base64
import json
import os
import threading
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken

from backend.core.config import Settings
from backend.core.logging import get_logger, register_secret

log = get_logger("secrets")

_KEYRING_SERVICE = "LOOP-vault"
_KEYRING_USER = "master-key"


class SecretVault:
    def __init__(self, settings: Settings):
        self._settings = settings
        self._lock = threading.RLock()
        self._fernet = Fernet(self._load_or_create_key())
        self._cache: dict[str, str] = {}
        self._load()

    # -- key management ---------------------------------------------------
    def _load_or_create_key(self) -> bytes:
        try:
            import keyring

            existing = keyring.get_password(_KEYRING_SERVICE, _KEYRING_USER)
            if existing:
                return existing.encode("utf-8")
            key = Fernet.generate_key()
            keyring.set_password(_KEYRING_SERVICE, _KEYRING_USER, key.decode("utf-8"))
            return key
        except Exception as exc:  # keyring unavailable (headless Linux, etc.)
            log.warning("OS keyring unavailable (%s); using ACL-protected key file", type(exc).__name__)
        kf = self._settings.key_file
        if kf.exists():
            return kf.read_bytes().strip()
        key = Fernet.generate_key()
        kf.write_bytes(key)
        self._restrict_file(kf)
        return key

    @staticmethod
    def _restrict_file(path: Path) -> None:
        try:
            if os.name == "nt":
                import subprocess

                user = os.environ.get("USERNAME", "")
                if user:
                    subprocess.run(
                        ["icacls", str(path), "/inheritance:r", "/grant:r", f"{user}:F"],
                        capture_output=True,
                        check=False,
                    )
            else:
                os.chmod(path, 0o600)
        except Exception:
            pass

    # -- vault io ----------------------------------------------------------
    def _load(self) -> None:
        f = self._settings.secrets_file
        if not f.exists():
            return
        try:
            data = json.loads(self._fernet.decrypt(f.read_bytes()).decode("utf-8"))
            if isinstance(data, dict):
                self._cache = {str(k): str(v) for k, v in data.items()}
                for v in self._cache.values():
                    register_secret(v)
        except (InvalidToken, ValueError):
            log.error("Secret vault could not be decrypted (key mismatch?). Starting empty vault.")
            self._cache = {}

    def _persist(self) -> None:
        blob = self._fernet.encrypt(json.dumps(self._cache).encode("utf-8"))
        tmp = self._settings.secrets_file.with_suffix(".tmp")
        tmp.write_bytes(blob)
        self._restrict_file(tmp)
        tmp.replace(self._settings.secrets_file)

    # -- public api ---------------------------------------------------------
    def set(self, name: str, value: str) -> None:
        with self._lock:
            self._cache[name] = value
            register_secret(value)
            self._persist()

    def get(self, name: str) -> str | None:
        with self._lock:
            return self._cache.get(name)

    def delete(self, name: str) -> bool:
        with self._lock:
            if name in self._cache:
                del self._cache[name]
                self._persist()
                return True
            return False

    def names(self) -> list[str]:
        with self._lock:
            return sorted(self._cache.keys())

    @staticmethod
    def mask(value: str | None) -> str:
        if not value:
            return ""
        if len(value) <= 8:
            return "•" * len(value)
        return value[:4] + "•" * 8 + value[-4:]


_vault: SecretVault | None = None
_vault_lock = threading.Lock()


def get_vault() -> SecretVault:
    global _vault
    with _vault_lock:
        if _vault is None:
            from backend.core.config import get_settings

            _vault = SecretVault(get_settings())
        return _vault


def reset_vault_for_tests(vault: SecretVault | None) -> None:
    global _vault
    _vault = vault