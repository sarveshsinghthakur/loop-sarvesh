"""Pydantic schemas for the API layer. Kept thin and explicit."""
from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field


class ProviderBase(BaseModel):
    name: str
    kind: str
    base_url: str
    auth_method: Literal["bearer", "x-api-key", "query-key", "none", "custom-header"] = "bearer"
    auth_header: str = ""
    api_format: Literal["openai", "anthropic", "gemini"] = "openai"
    default_model: str = ""
    fallback_model: str = ""
    headers: dict[str, str] = Field(default_factory=dict)
    timeout_s: int = 120
    temperature: float = 0.7
    max_tokens: int = 4096
    is_local: bool = False
    enabled: bool = True


class ProviderCreate(ProviderBase):
    api_key: str | None = None  # written to vault, never persisted in DB


class ProviderUpdate(BaseModel):
    name: str | None = None
    kind: str | None = None
    base_url: str | None = None
    auth_method: str | None = None
    auth_header: str | None = None
    api_format: str | None = None
    default_model: str | None = None
    fallback_model: str | None = None
    headers: dict[str, str] | None = None
    timeout_s: int | None = None
    temperature: float | None = None
    max_tokens: int | None = None
    is_local: bool | None = None
    enabled: bool | None = None
    api_key: str | None = None  # "" removes the key


class ProviderOut(ProviderBase):
    id: str
    has_key: bool
    last_status: str
    last_error: str
    last_checked: str | None = None
    created_at: str | None = None


class ChatMessageIn(BaseModel):
    role: Literal["user", "assistant", "system", "tool"]
    content: str
    tool_calls: list | None = None
    attachments: list | None = None


class ChatRequest(BaseModel):
    conversation_id: str | None = None
    provider_id: str | None = None
    model: str | None = None
    agent: str = "assistant"
    message: str
    attachments: list[dict] = Field(default_factory=list)
    stream: bool = True
    temperature: float | None = None
    max_tokens: int | None = None


class ConversationOut(BaseModel):
    id: str
    title: str
    agent: str
    provider_id: str | None
    model: str
    archived: bool
    created_at: str
    updated_at: str
    messages: list[dict] = Field(default_factory=list)


class ToolOut(BaseModel):
    name: str
    description: str
    permissions: list[str]
    requires_approval: bool
    modifies_external: bool
    input_schema: dict
    output_schema: dict


class ScanRequest(BaseModel):
    path: str
    recursive: bool = True
    source: Literal["local", "upload", "drive"] = "local"
    scanners: list[str] | None = None


class ScanOut(BaseModel):
    id: str
    status: str
    stats: dict
    created_at: str
    finished_at: str | None = None
    findings: list[dict] = Field(default_factory=list)


class RemediationRequest(BaseModel):
    scan_id: str | None = None
    finding_ids: list[str] = Field(default_factory=list)
    output_dir: str
    apply: bool = False  # False = preview only


class RemediationOut(BaseModel):
    id: str
    source_path: str
    output_path: str
    patch: str
    status: str
    report: dict


class ConnectorOut(BaseModel):
    id: str
    connector_id: str
    name: str
    status: str
    enabled: bool
    scopes: list[str]
    config: dict
    last_error: str
    has_secret: bool


class EmailDraftIn(BaseModel):
    account_id: str
    to: str
    cc: str = ""
    subject: str
    body: str


class EmailDraftOut(BaseModel):
    id: str
    account_id: str
    to: str
    cc: str
    subject: str
    body: str
    status: str
    error: str
    created_at: str
    sent_at: str | None = None


class TaskOut(BaseModel):
    id: str
    kind: str
    name: str
    status: str
    progress: float
    params: dict
    result: dict
    error: str
    created_at: str
    updated_at: str


class ScheduledJobIn(BaseModel):
    name: str
    kind: str
    schedule: dict
    params: dict
    enabled: bool = False


class ScheduledJobOut(ScheduledJobIn):
    id: str
    last_run: str | None = None
    next_run: str | None = None
    last_result: dict
    last_error: str


class PathAuthIn(BaseModel):
    path: str


class SettingsOut(BaseModel):
    allowed_dirs: list[str]
    max_file_size_mb: int
    local_only: bool
    cloud_content_consent: bool
    autonomous_mode: bool
    scheduler_enabled: bool


class GenericResponse(BaseModel):
    ok: bool = True
    message: str = ""
    data: Any = None