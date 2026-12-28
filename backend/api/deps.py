"""Auth dependency. Local service token required for all /api routes except
bootstrap and health. The token is generated on first run and stored in the
LOOP data directory with restrictive ACLs."""
from __future__ import annotations

import hmac

from fastapi import Depends, Header, HTTPException, status

from backend.core.config import get_settings


def token_matches(provided: str | None, expected: str | None) -> bool:
    """Constant-time token comparison safe for non-ASCII inputs."""
    if not provided or not expected:
        return False
    return hmac.compare_digest(provided.encode("utf-8"), expected.encode("utf-8"))


def require_token(x_loop_token: str | None = Header(default=None, alias="X-LOOP-Token"),
                  authorization: str | None = Header(default=None)) -> str:
    expected = get_settings().api_token
    if not expected:
        raise HTTPException(status_code=503, detail="LOOP service token not initialized")
    provided = x_loop_token or ""
    if not provided and authorization and authorization.lower().startswith("bearer "):
        provided = authorization[7:]
    if not token_matches(provided, expected):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid or missing LOOP token")
    return provided


DependsToken = Depends(require_token)