"""Central configuration for LOOP.

All paths default to a per-user data directory so nothing is written into the
source tree at runtime. Environment variables (LOOP_*) override defaults.
Secrets are NEVER stored here — see backend.core.secrets.
"""
from __future__ import annotations

import os
import secrets as _secrets
from pathlib import Path

from pydantic import BaseModel, Field

APP_VERSION = "1.1.0"


def _parse_bool(value: object) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    return str(value).strip().lower() in ("1", "true", "yes", "on")


def _default_data_dir() -> Path:
    if os.name == "nt":
        base = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local"))
    else:
        base = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share"))
    return base / "LOOP"


class Settings(BaseModel):
    """Runtime settings. Loaded once at startup; persisted overrides live in DB."""

    data_dir: Path = Field(default_factory=_default_data_dir)
    host: str = "127.0.0.1"
    port: int = 8765
    # Local service auth token. Generated on first run, stored in data dir.
    api_token: str = ""
    # Filesystem guard
    allowed_dirs: list[str] = Field(default_factory=list)
    max_file_size_mb: int = 200
    max_archive_entries: int = 5000
    max_archive_total_mb: int = 500
    max_archive_ratio: int = 100  # expansion ratio guard (zip bomb protection)
    # Scanning
    local_only: bool = False  # when True, never send file content to cloud models
    cloud_content_consent: bool = False
    # Agent
    autonomous_mode: bool = False  # when False, sensitive tools need approval
    work_loop: bool = True  # LangGraph plan → act → verify loop re-checks work until done
    max_agent_iterations: int = 12  # max model turns per request in the work loop
    max_agent_rechecks: int = 3  # max completion checks per request
    request_timeout_s: int = 120
    # Scheduler (opt-in: off until the user enables it)
    scheduler_enabled: bool = False
    # External scanner engines (ClamAV, YARA, Bandit, Semgrep, pip-audit, npm).
    # Built-in heuristics + archive safety always run.
    external_scanners: bool = True
    # Operator file transfers (upload/download between approved folders)
    operator_transfer_max_mb: int = 25
    # Computer-use browser: visible window by default. Set LOOP_COMPUTER_HEADLESS=1 to hide it.
    computer_headless: bool = False
    # Optional Chrome DevTools endpoint to reuse an existing browser session.
    computer_cdp_url: str = ""
    # Optional browser channel (chrome, msedge). Empty = auto-detect.
    computer_channel: str = ""
    # OAuth app credentials for one-click connector login (env or settings).
    google_client_id: str = ""
    google_client_secret: str = ""
    microsoft_client_id: str = ""
    microsoft_client_secret: str = ""
    github_client_id: str = ""
    github_client_secret: str = ""
    notion_client_id: str = ""
    notion_client_secret: str = ""
    slack_client_id: str = ""
    slack_client_secret: str = ""
    discord_client_id: str = ""
    discord_client_secret: str = ""

    @property
    def db_path(self) -> Path:
        return self.data_dir / "loop.db"

    @property
    def db_config_file(self) -> Path:
        """Chosen storage backend. Lives on disk because the DB cannot hold it."""
        return self.data_dir / "database.json"

    @property
    def stored_db_url(self) -> str:
        return read_stored_db_url(self.db_config_file)

    @property
    def db_url(self) -> str:
        url = os.environ.get("LOOP_DATABASE_URL") or self.stored_db_url
        if url:
            return normalize_db_url(url)
        return f"sqlite:///{self.db_path.as_posix()}"

    @property
    def db_url_source(self) -> str:
        """Where the active URL came from: ``env``, ``file`` or ``default``."""
        if os.environ.get("LOOP_DATABASE_URL"):
            return "env"
        if self.stored_db_url:
            return "file"
        return "default"

    @property
    def quarantine_dir(self) -> Path:
        return self.data_dir / "quarantine"

    @property
    def uploads_dir(self) -> Path:
        return self.data_dir / "uploads"

    @property
    def temp_dir(self) -> Path:
        return self.data_dir / "tmp"

    @property
    def reports_dir(self) -> Path:
        return self.data_dir / "reports"

    @property
    def logs_dir(self) -> Path:
        return self.data_dir / "logs"

    @property
    def secrets_file(self) -> Path:
        return self.data_dir / "secrets.enc"

    @property
    def key_file(self) -> Path:
        return self.data_dir / ".vault_key"

    @property
    def token_file(self) -> Path:
        return self.data_dir / ".api_token"

    def ensure_dirs(self) -> None:
        for d in (
            self.data_dir,
            self.quarantine_dir,
            self.uploads_dir,
            self.temp_dir,
            self.reports_dir,
            self.logs_dir,
        ):
            d.mkdir(parents=True, exist_ok=True)


def normalize_db_url(url: str) -> str:
    """Accept the URL Neon gives you and use the psycopg 3 driver."""
    text = (url or "").strip()
    if not text:
        return ""
    if text.startswith("postgres://"):
        text = "postgresql+psycopg://" + text[len("postgres://"):]
    elif text.startswith("postgresql://"):
        text = "postgresql+psycopg://" + text[len("postgresql://"):]
    return text


def read_stored_db_url(path: Path) -> str:
    """URL saved by the storage setup page, or "" when the user never chose."""
    try:
        import json

        data = json.loads(path.read_text(encoding="utf-8"))
        return normalize_db_url(str((data or {}).get("url") or ""))
    except Exception:  # noqa: BLE001 - no file or bad file means "no choice yet"
        return ""


def save_database_url(url: str) -> None:
    """Persist the chosen backend with owner-only permissions."""
    import json

    path = get_settings().db_config_file
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps({"url": normalize_db_url(url)}), encoding="utf-8")
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    tmp.replace(path)


def clear_database_url() -> None:
    """Go back to the local SQLite file."""
    path = get_settings().db_config_file
    try:
        path.unlink()
    except FileNotFoundError:
        pass


def load_settings() -> Settings:
    env = {k[len("LOOP_"):].lower(): v for k, v in os.environ.items() if k.startswith("LOOP_")}
    allowed: dict = {}
    for key in (
        "host", "port", "data_dir", "max_file_size_mb", "max_archive_entries",
        "max_archive_total_mb", "max_archive_ratio",
        "local_only", "cloud_content_consent", "autonomous_mode", "work_loop",
        "max_agent_iterations", "max_agent_rechecks", "request_timeout_s",
        "scheduler_enabled", "external_scanners",
        "operator_transfer_max_mb", "computer_headless", "computer_cdp_url", "computer_channel",
        "google_client_id", "google_client_secret", "microsoft_client_id", "microsoft_client_secret",
        "github_client_id", "github_client_secret", "notion_client_id", "notion_client_secret",
        "slack_client_id", "slack_client_secret", "discord_client_id", "discord_client_secret",
    ):
        if key in env:
            allowed[key] = env[key]
    for flag in (
        "local_only", "cloud_content_consent", "autonomous_mode", "work_loop",
        "scheduler_enabled", "external_scanners", "computer_headless",
    ):
        if flag in allowed and isinstance(allowed[flag], str):
            allowed[flag] = _parse_bool(allowed[flag])
    if "allowed_dirs" in env:
        allowed["allowed_dirs"] = [p for p in env["allowed_dirs"].split(os.pathsep) if p]
    s = Settings(**allowed)
    s.ensure_dirs()
    if not s.api_token:
        s.api_token = _load_or_create_token(s)
    return s


def _load_or_create_token(s: Settings) -> str:
    if s.token_file.exists():
        tok = s.token_file.read_text(encoding="utf-8").strip()
        if tok:
            return tok
    tok = _secrets.token_urlsafe(32)
    s.token_file.write_text(tok, encoding="utf-8")
    try:
        if os.name == "nt":
            import subprocess

            user = os.environ.get("USERNAME", "")
            if user:
                subprocess.run(
                    ["icacls", str(s.token_file), "/inheritance:r", "/grant:r", f"{user}:F"],
                    capture_output=True,
                    check=False,
                )
        else:
            os.chmod(s.token_file, 0o600)
    except Exception:
        pass
    return tok


_settings: Settings | None = None


def get_settings() -> Settings:
    global _settings
    if _settings is None:
        _settings = load_settings()
    return _settings


def reset_settings_for_tests(settings: Settings) -> None:
    global _settings
    _settings = settings