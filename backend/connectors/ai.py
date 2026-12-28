"""AI API connectors: OpenAI-compatible endpoints and local Ollama."""
from __future__ import annotations

from typing import Any

import httpx

from backend.connectors.base import ActionSpec, BaseConnector, ConnectorSpec
from backend.core.errors import ConnectorError, NotConfigured
from backend.core.logging import get_logger
from backend.providers.adapters import redact_secret

log = get_logger("connectors.ai")


class OpenAICompatibleConnector(BaseConnector):
    spec = ConnectorSpec(
        id="openai-compatible", name="OpenAI-compatible API",
        description="Connect any OpenAI-compatible chat completions endpoint.",
        auth_type="api_key",
        setup_help="Enter the API base URL (for example https://api.example.com/v1) and the API key.",
        actions=[
            ActionSpec("list_models", "List models", "List models exposed by the endpoint", {"type": "object", "properties": {}}, modifies_external=False),
            ActionSpec("chat", "Chat", "Send a chat completion request", {"type": "object", "properties": {"message": {"type": "string"}, "model": {"type": "string"}}}, modifies_external=False),
        ],
    )

    def _base(self) -> str:
        base = str((self.account.config or {}).get("base_url") or "").rstrip("/")
        if not base:
            raise NotConfigured("The API base URL is not configured.")
        return base

    def _headers(self) -> dict:
        headers = {"Accept": "application/json", "Content-Type": "application/json"}
        key = self.secret()
        if key:
            headers["Authorization"] = f"Bearer {key}"
        return headers

    async def test(self) -> bool:
        try:
            async with httpx.AsyncClient(timeout=15) as client:
                res = await client.get(f"{self._base()}/models", headers=self._headers())
            if res.status_code >= 400:
                self._last_test_error = redact_secret(f"HTTP {res.status_code}: {res.text[:200]}", self.secret())
                return False
            self._last_test_error = ""
            return True
        except Exception as exc:  # noqa: BLE001
            self._last_test_error = redact_secret(str(exc), self.secret())
            log.warning("openai-compatible test failed: %s", self._last_test_error)
            return False

    async def execute(self, action: str, params: dict, *, approved: bool = False) -> Any:
        key = self.secret()
        if action == "list_models":
            try:
                async with httpx.AsyncClient(timeout=20) as client:
                    res = await client.get(f"{self._base()}/models", headers=self._headers())
            except httpx.HTTPError as exc:
                raise ConnectorError(f"Endpoint unreachable ({type(exc).__name__})") from exc
            if res.status_code >= 400:
                raise ConnectorError(redact_secret(f"Model list failed ({res.status_code}): {res.text[:200]}", key))
            data = res.json()
            models = [m.get("id") for m in data.get("data", []) if isinstance(m, dict)]
            self.audit("list_models", {"count": len(models)})
            return {"models": models}
        if action == "chat":
            message = params.get("message", "")
            model = params.get("model") or (self.account.config or {}).get("model") or ""
            if not message or not model:
                raise ConnectorError("message and model are required")
            try:
                async with httpx.AsyncClient(timeout=120) as client:
                    res = await client.post(
                        f"{self._base()}/chat/completions",
                        headers=self._headers(),
                        json={"model": model, "messages": [{"role": "user", "content": message}]},
                    )
            except httpx.HTTPError as exc:
                raise ConnectorError(f"Endpoint unreachable ({type(exc).__name__})") from exc
            if res.status_code >= 400:
                raise ConnectorError(redact_secret(f"Chat request failed ({res.status_code}): {res.text[:200]}", key))
            data = res.json()
            self.audit("chat", {"model": model})
            text = ((data.get("choices") or [{}])[0].get("message") or {}).get("content") or ""
            return {"content": text, "model": model}
        raise ConnectorError(f"Unknown action: {action}")


class OllamaConnector(BaseConnector):
    spec = ConnectorSpec(
        id="ollama", name="Ollama",
        description="Use models from a local Ollama server.",
        auth_type="none",
        setup_help="Run Ollama locally. The default endpoint is http://127.0.0.1:11434.",
        actions=[
            ActionSpec("list_models", "List models", "List installed local models", {"type": "object", "properties": {}}, modifies_external=False),
            ActionSpec("chat", "Chat", "Send a chat request to a local model", {"type": "object", "properties": {"message": {"type": "string"}, "model": {"type": "string"}}}, modifies_external=False),
        ],
    )

    def _base(self) -> str:
        return str((self.account.config or {}).get("base_url") or "http://127.0.0.1:11434").rstrip("/")

    async def test(self) -> bool:
        base = self._base()
        try:
            async with httpx.AsyncClient(timeout=8) as client:
                res = await client.get(f"{base}/api/tags")
            if res.status_code != 200:
                self._last_test_error = f"Ollama returned HTTP {res.status_code} at {base}"
                return False
            self._last_test_error = ""
            return True
        except Exception as exc:  # noqa: BLE001
            self._last_test_error = f"Ollama is not reachable at {base}. Make sure Ollama is running locally (ollama serve)."
            log.warning("ollama test failed: %s", exc)
            return False

    async def execute(self, action: str, params: dict, *, approved: bool = False) -> Any:
        base = self._base()
        if action == "list_models":
            try:
                async with httpx.AsyncClient(timeout=20) as client:
                    res = await client.get(f"{base}/api/tags")
            except httpx.HTTPError as exc:
                raise ConnectorError(f"Ollama is not reachable at {base}. Make sure Ollama is running locally.") from exc
            if res.status_code >= 400:
                raise ConnectorError(f"Ollama request failed ({res.status_code})")
            models = [m.get("name") for m in res.json().get("models", []) if m.get("name")]
            self.audit("list_models", {"count": len(models)})
            return {"models": models}
        if action == "chat":
            message = params.get("message", "")
            model = params.get("model") or ""
            if not message or not model:
                raise ConnectorError("message and model are required")
            try:
                async with httpx.AsyncClient(timeout=180) as client:
                    res = await client.post(f"{base}/api/chat", json={
                        "model": model, "messages": [{"role": "user", "content": message}], "stream": False,
                    })
            except httpx.HTTPError as exc:
                raise ConnectorError(f"Ollama is not reachable at {base}. Make sure Ollama is running locally.") from exc
            if res.status_code >= 400:
                raise ConnectorError(f"Ollama chat failed ({res.status_code}): {res.text[:200]}")
            data = res.json()
            self.audit("chat", {"model": model})
            return {"content": (data.get("message") or {}).get("content") or "", "model": model}
        raise ConnectorError(f"Unknown action: {action}")
