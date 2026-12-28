"""Shared error types. Messages must never contain secrets."""
from __future__ import annotations


class LoopError(Exception):
    """Base error with a machine-readable code."""

    code = "loop_error"
    status = 400

    def __init__(self, message: str, *, code: str | None = None, status: int | None = None):
        super().__init__(message)
        if code:
            self.code = code
        if status:
            self.status = status


class ProviderError(LoopError):
    code = "provider_error"
    status = 502


class ProviderUnavailable(ProviderError):
    code = "provider_unavailable"
    status = 503


class ApprovalRequired(LoopError):
    code = "approval_required"
    status = 202


class ConnectorError(LoopError):
    code = "connector_error"
    status = 502


class NotConfigured(ConnectorError):
    code = "not_configured"
    status = 409


class ScannerUnavailable(LoopError):
    code = "scanner_unavailable"
    status = 503


class RemediationError(LoopError):
    code = "remediation_error"