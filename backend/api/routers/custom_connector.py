"""Custom connector registration API.

Allows users to dynamically register their own connector Python classes.
Endpoints:
  POST /api/custom_connectors/register - Register a custom connector by import path
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from typing import Any

from backend.api.deps import require_token
from backend.connectors.manager import ConnectorManager
from backend.core.config import get_settings
from backend.core.errors import ConnectorError
from backend.services.container import get_services


router = APIRouter(dependencies=[Depends(require_token)])


class CustomConnectorRegister(BaseModel):
    class_path: str  # e.g. "my_connectors:MyCustomConnector"
    display_name: str | None = None
    description: str | None = None
    auth_type: str = "api_key"
    setup_help: str | None = None


def svc():
    from backend.services.container import get_services
    return get_services()


@router.post("/custom_connectors/register")
def custom_connector_register(body: CustomConnectorRegister):
    """Dynamically import and register a custom connector class.

    The class_path should be in "module.path:ClassName" format.
    The class must inherit from BaseConnector and define a ConnectorSpec.
    """
    s = svc()
    try:
        result = s.connectors.register_custom_connector(
            name=body.class_path.replace(":", "_").replace("/", "_"),
            class_path=body.class_path,
            display_name=body.display_name,
            description=body.description,
            auth_type=body.auth_type,
            setup_help=body.setup_help,
        )
    except ConnectorError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return result