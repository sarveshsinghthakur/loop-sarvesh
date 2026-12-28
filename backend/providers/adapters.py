"""AI provider adapters.

Each adapter knows how to:
- build authenticated HTTP headers for its provider
- translate a unified {messages, model, temperature, max_tokens, stream} request
  into the provider's native request body
- parse non-streaming and streaming responses into a unified shape
- list available models when the provider supports it
- normalize provider-specific errors and reported token usage

Adapters never log or return secrets. The API key is injected at call time from
the SecretVault by the ProviderManager, never stored on the adapter.
"""
from __future__ import annotations

import asyncio
import json
import random
import re
import weakref
from email.utils import parsedate_to_datetime
from datetime import datetime, timezone
from typing import AsyncIterator

import httpx

from backend.core.errors import ProviderError, ProviderUnavailable
from backend.services.redact import redact_text

_ORIG_ASYNC_CLIENT = httpx.AsyncClient
_TRANSIENT_STATUS = frozenset({429, 502, 503, 504})
_SECRET_RE = re.compile(r"(Bearer\s+[^\s'\"]+|sk-[A-Za-z0-9_\-]{12,}|AIza[A-Za-z0-9_\-]{20,})")
_MODEL_ID_BAD_RE = re.compile(r"[\s?#\\]|(?:\.\.)")

# Loop-scoped pooled HTTP clients so clients are reused within an event loop
# without ever leaking across closed loops (CLI, tests, background threads).
_LOOP_CLIENTS: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, dict[int, httpx.AsyncClient]] = weakref.WeakKeyDictionary()


def redact_secret(text: str, api_key: str = "") -> str:
    """Strip API keys and common bearer/key patterns from error messages."""
    out = str(text or "")
    if api_key and len(api_key) >= 4:
        out = out.replace(api_key, "[REDACTED]")
    out = redact_text(out)
    return _SECRET_RE.sub("[REDACTED]", out)


def _get_shared_client(timeout: int) -> httpx.AsyncClient:
    """Return a reusable pooled AsyncClient scoped to the current event loop."""
    key = max(1, int(timeout or 120))
    loop = asyncio.get_running_loop()
    bucket = _LOOP_CLIENTS.get(loop)
    if bucket is None:
        bucket = {}
        _LOOP_CLIENTS[loop] = bucket
    client = bucket.get(key)
    if client is None or client.is_closed:
        limits = httpx.Limits(max_connections=32, max_keepalive_connections=16, keepalive_expiry=30.0)
        client = httpx.AsyncClient(timeout=key, limits=limits)
        bucket[key] = client
    return client


async def close_shared_clients() -> None:
    """Close pooled HTTP clients during graceful shutdown."""
    for bucket in list(_LOOP_CLIENTS.values()):
        for client in list(bucket.values()):
            if not client.is_closed:
                try:
                    await client.aclose()
                except Exception:
                    pass
        bucket.clear()
    _LOOP_CLIENTS.clear()


def _retry_delay(resp: httpx.Response | None, attempt: int, base_backoff: float = 0.25) -> float:
    if resp is not None:
        retry_after = resp.headers.get("retry-after")
        if retry_after:
            raw = retry_after.strip()
            try:
                return max(0.05, min(float(raw), 5.0))
            except ValueError:
                try:
                    dt = parsedate_to_datetime(raw)
                    if dt.tzinfo is None:
                        dt = dt.replace(tzinfo=timezone.utc)
                    delta = (dt - datetime.now(timezone.utc)).total_seconds()
                    return max(0.05, min(delta, 5.0))
                except Exception:
                    pass
    base = min(base_backoff * (2 ** attempt), 4.0)
    return base + random.uniform(0.0, min(0.15, base * 0.2))


def normalize_usage(raw_usage: dict | None, api_format: str = "openai") -> dict[str, int]:
    """Extract only actually-reported integer token counts. Never invents values."""
    if not isinstance(raw_usage, dict) or not raw_usage:
        return {}
    out: dict[str, int] = {}
    if api_format == "anthropic":
        prompt = raw_usage.get("input_tokens")
        completion = raw_usage.get("output_tokens")
        if isinstance(prompt, (int, float)) and not isinstance(prompt, bool):
            out["prompt_tokens"] = int(prompt)
        if isinstance(completion, (int, float)) and not isinstance(completion, bool):
            out["completion_tokens"] = int(completion)
        if "prompt_tokens" in out and "completion_tokens" in out:
            out["total_tokens"] = out["prompt_tokens"] + out["completion_tokens"]
    elif api_format == "gemini":
        prompt = raw_usage.get("promptTokenCount")
        completion = raw_usage.get("candidatesTokenCount")
        total = raw_usage.get("totalTokenCount")
        if isinstance(prompt, (int, float)) and not isinstance(prompt, bool):
            out["prompt_tokens"] = int(prompt)
        if isinstance(completion, (int, float)) and not isinstance(completion, bool):
            out["completion_tokens"] = int(completion)
        if isinstance(total, (int, float)) and not isinstance(total, bool):
            out["total_tokens"] = int(total)
        elif "prompt_tokens" in out and "completion_tokens" in out:
            out["total_tokens"] = out["prompt_tokens"] + out["completion_tokens"]
    else:
        prompt = raw_usage.get("prompt_tokens")
        completion = raw_usage.get("completion_tokens")
        total = raw_usage.get("total_tokens")
        if isinstance(prompt, (int, float)) and not isinstance(prompt, bool):
            out["prompt_tokens"] = int(prompt)
        if isinstance(completion, (int, float)) and not isinstance(completion, bool):
            out["completion_tokens"] = int(completion)
        if isinstance(total, (int, float)) and not isinstance(total, bool):
            out["total_tokens"] = int(total)
        elif "prompt_tokens" in out and "completion_tokens" in out:
            out["total_tokens"] = out["prompt_tokens"] + out["completion_tokens"]
    return out


def _api_messages(messages: list[dict]) -> list[dict]:
    """Normalize internal messages for the OpenAI wire format.

    Content may be a plain string or a list of multimodal parts (text +
    ``image_url``). Some compatible servers only accept string content, so a
    text-only parts list is flattened back to a string.
    """
    out: list[dict] = []
    for m in messages:
        msg = dict(m)
        content = msg.get("content")
        if isinstance(content, list):
            if all(isinstance(p, dict) and p.get("type") == "text" for p in content):
                msg["content"] = "\n\n".join(str(p.get("text", "")) for p in content)
            else:
                msg["content"] = [
                    {k: v for k, v in p.items()} if isinstance(p, dict) else p for p in content
                ]
        out.append(msg)
    return out


def _anthropic_tools(tools: list | None) -> list[dict] | None:
    """Convert OpenAI function tool specs into Anthropic tool schema format."""
    if not tools:
        return None
    converted: list[dict] = []
    for t in tools:
        if not isinstance(t, dict):
            continue
        if t.get("type") == "function" and isinstance(t.get("function"), dict):
            fn = t["function"]
            name = fn.get("name")
            if not name:
                continue
            item: dict = {
                "name": name,
                "description": fn.get("description") or "",
                "input_schema": fn.get("parameters") or {"type": "object", "properties": {}},
            }
            converted.append(item)
        elif t.get("name") and ("input_schema" in t or "parameters" in t):
            item = {
                "name": t["name"],
                "description": t.get("description") or "",
                "input_schema": t.get("input_schema") or t.get("parameters") or {"type": "object", "properties": {}},
            }
            converted.append(item)
    return converted or None


def _validate_model_id(model: str, provider_kind: str) -> str:
    clean = (model or "").strip()
    if not clean:
        raise ProviderError(f"{provider_kind}: model id is required")
    if _MODEL_ID_BAD_RE.search(clean):
        raise ProviderError(f"{provider_kind}: invalid model id '{clean}'")
    return clean


class ChatChunk:
    """A unified streaming chunk."""

    __slots__ = ("text", "tool_calls", "finish_reason", "usage")

    def __init__(
        self,
        text: str = "",
        tool_calls: list | None = None,
        finish_reason: str | None = None,
        usage: dict | None = None,
    ):
        self.text = text
        self.tool_calls = tool_calls or []
        self.finish_reason = finish_reason
        self.usage = usage or {}


class ChatResult:
    """A unified non-streaming result."""

    __slots__ = ("text", "tool_calls", "finish_reason", "usage", "raw", "model", "provider_id", "fallback_used")

    def __init__(
        self,
        text: str = "",
        tool_calls: list | None = None,
        finish_reason: str | None = None,
        usage: dict | None = None,
        raw: dict | None = None,
        model: str = "",
        provider_id: str = "",
        fallback_used: bool = False,
    ):
        self.text = text
        self.tool_calls = tool_calls or []
        self.finish_reason = finish_reason
        self.usage = usage or {}
        self.raw = raw or {}
        self.model = model
        self.provider_id = provider_id
        self.fallback_used = fallback_used


class BaseAdapter:
    kind: str = "base"
    api_format: str = "openai"
    max_retries: int = 2
    retry_backoff: float = 0.25

    def __init__(self, base_url: str, timeout: int = 120, auth_method: str = "", auth_header: str = ""):
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.auth_method = (auth_method or "").strip().lower()
        self.auth_header = (auth_header or "").strip()

    def _is_mocked(self) -> bool:
        return httpx.AsyncClient is not _ORIG_ASYNC_CLIENT

    def _client_context(self):
        """Use a pooled client in production; respect monkeypatched AsyncClient in tests."""
        if self._is_mocked():
            return httpx.AsyncClient(timeout=self.timeout), True
        return _get_shared_client(self.timeout), False

    def _apply_auth_override(self, headers: dict, api_key: str) -> dict:
        if not api_key or not self.auth_method:
            return headers
        if self.auth_method == "none":
            headers.pop("Authorization", None)
            headers.pop("x-api-key", None)
            headers.pop("x-goog-api-key", None)
            return headers
        if self.auth_method == "custom-header" and self.auth_header:
            if "\r" in self.auth_header or "\n" in self.auth_header:
                raise ProviderError(f"{self.kind}: invalid auth header name")
            headers.pop("Authorization", None)
            headers[self.auth_header] = api_key
            return headers
        if self.auth_method == "x-api-key":
            headers.pop("Authorization", None)
            headers["x-api-key"] = api_key
            return headers
        return headers

    # subclasses override these
    def auth_headers(self, api_key: str, custom_headers: dict) -> dict: ...
    def build_body(self, model: str, messages: list[dict], temperature: float, max_tokens: int, stream: bool, tools: list | None) -> dict: ...
    def parse_result(self, data: dict) -> ChatResult: ...
    def parse_chunk(self, raw: str) -> list[ChatChunk]: ...
    def models_url(self) -> str | None: ...
    def parse_models(self, data: dict) -> list[str]: ...

    # shared transport
    async def chat(self, api_key: str, custom_headers: dict, model: str, messages: list[dict], *, temperature: float = 0.7, max_tokens: int = 4096, tools: list | None = None) -> ChatResult:
        url, body, headers = self._prepare(api_key, custom_headers, model, messages, temperature, max_tokens, stream=False, tools=tools)
        client, should_close = self._client_context()
        try:
            for attempt in range(self.max_retries + 1):
                try:
                    resp = await client.post(url, json=body, headers=headers)
                except httpx.HTTPError as exc:
                    if attempt < self.max_retries:
                        await asyncio.sleep(_retry_delay(None, attempt, self.retry_backoff))
                        continue
                    raise ProviderUnavailable(self._network_error_msg(exc)) from exc
                if resp.status_code in _TRANSIENT_STATUS and attempt < self.max_retries:
                    await asyncio.sleep(_retry_delay(resp, attempt, self.retry_backoff))
                    continue
                self._raise_for_status(resp, api_key)
                res = self.parse_result(resp.json())
                if not res.model:
                    res.model = model
                return res
        finally:
            if should_close:
                await client.aclose()
        raise ProviderUnavailable(f"{self.kind}: request failed after retries")

    async def stream_chat(self, api_key: str, custom_headers: dict, model: str, messages: list[dict], *, temperature: float = 0.7, max_tokens: int = 4096, tools: list | None = None) -> AsyncIterator[ChatChunk]:
        url, body, headers = self._prepare(api_key, custom_headers, model, messages, temperature, max_tokens, stream=True, tools=tools)
        client, should_close = self._client_context()
        emitted = False
        try:
            for attempt in range(self.max_retries + 1):
                try:
                    async with client.stream("POST", url, json=body, headers=headers) as resp:
                        if resp.status_code in _TRANSIENT_STATUS and not emitted and attempt < self.max_retries:
                            await resp.aread()
                            await asyncio.sleep(_retry_delay(resp, attempt, self.retry_backoff))
                            continue
                        if resp.status_code >= 400:
                            await resp.aread()
                            self._raise_for_status(resp, api_key)
                        async for line in resp.aiter_lines():
                            if not line or line.startswith(":"):
                                continue
                            for chunk in self.parse_chunk(line):
                                emitted = True
                                yield chunk
                        return
                except httpx.HTTPError as exc:
                    if not emitted and attempt < self.max_retries:
                        await asyncio.sleep(_retry_delay(None, attempt, self.retry_backoff))
                        continue
                    raise ProviderUnavailable(self._network_error_msg(exc)) from exc
        finally:
            if should_close:
                await client.aclose()

    async def list_models(self, api_key: str, custom_headers: dict) -> list[str]:
        url = self.models_url()
        if not url:
            return []
        headers = self._apply_auth_override(self.auth_headers(api_key, custom_headers), api_key)
        client, should_close = self._client_context()
        try:
            for attempt in range(self.max_retries + 1):
                try:
                    resp = await client.get(url, headers=headers)
                except httpx.HTTPError as exc:
                    if attempt < self.max_retries:
                        await asyncio.sleep(_retry_delay(None, attempt, self.retry_backoff))
                        continue
                    raise ProviderUnavailable(self._network_error_msg(exc)) from exc
                if resp.status_code in _TRANSIENT_STATUS and attempt < self.max_retries:
                    await asyncio.sleep(_retry_delay(resp, attempt, self.retry_backoff))
                    continue
                self._raise_for_status(resp, api_key)
                return self.parse_models(resp.json())
        finally:
            if should_close:
                await client.aclose()
        return []

    def _network_error_msg(self, exc: httpx.HTTPError) -> str:
        return f"{self.kind}: network error — {type(exc).__name__}"

    def _prepare(self, api_key, custom_headers, model, messages, temperature, max_tokens, stream, tools):
        body = self.build_body(model, messages, temperature, max_tokens, stream, tools)
        headers = self._apply_auth_override(self.auth_headers(api_key, custom_headers), api_key)
        headers["Content-Type"] = "application/json"
        url = self._chat_url()
        return url, body, headers

    def _chat_url(self) -> str:
        return f"{self.base_url}/chat/completions"

    def _raise_for_status(self, resp: httpx.Response, api_key: str = "") -> None:
        if resp.status_code < 400:
            return
        try:
            data = resp.json()
            msg = (data.get("error") or {}).get("message") if isinstance(data.get("error"), dict) else data.get("error")
            msg = str(msg or json.dumps(data)[:300])
        except Exception:
            msg = resp.text[:300]
        msg = redact_secret(msg, api_key)
        if resp.status_code in _TRANSIENT_STATUS:
            raise ProviderUnavailable(f"{self.kind} unavailable ({resp.status_code}): {msg}")
        raise ProviderError(f"{self.kind} error ({resp.status_code}): {msg}", status=resp.status_code)


class OpenAIAdapter(BaseAdapter):
    kind = "openai"
    api_format = "openai"

    def auth_headers(self, api_key, custom_headers):
        h = {}
        if api_key:
            h["Authorization"] = f"Bearer {api_key}"
        h.update(custom_headers or {})
        return h

    def build_body(self, model, messages, temperature, max_tokens, stream, tools):
        body = {"model": model, "messages": _api_messages(messages), "temperature": temperature, "stream": stream}
        if max_tokens:
            body["max_tokens"] = max_tokens
        if tools:
            body["tools"] = tools
        return body

    def parse_result(self, data):
        choice = (data.get("choices") or [{}])[0]
        msg = choice.get("message", {})
        usage = normalize_usage(data.get("usage"), "openai")
        return ChatResult(
            text=msg.get("content") or "",
            tool_calls=msg.get("tool_calls") or [],
            finish_reason=choice.get("finish_reason"),
            usage=usage,
            raw=data,
            model=str(data.get("model") or ""),
        )

    def parse_chunk(self, raw):
        if raw.startswith("data:"):
            raw = raw[5:].lstrip()
        if raw.strip() == "[DONE]":
            return [ChatChunk(finish_reason="stop")]
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            return []
        usage = normalize_usage(data.get("usage"), "openai")
        choices = data.get("choices") or []
        if not choices:
            return [ChatChunk(usage=usage)] if usage else []
        choice = choices[0]
        delta = choice.get("delta", {})
        return [ChatChunk(text=delta.get("content") or "", tool_calls=delta.get("tool_calls"), finish_reason=choice.get("finish_reason"), usage=usage)]

    def models_url(self):
        return f"{self.base_url}/models"

    def parse_models(self, data):
        return [m.get("id", "") for m in data.get("data", []) if m.get("id")]


class OpenAICompatibleAdapter(OpenAIAdapter):
    kind = "openai_compatible"


class OllamaAdapter(OpenAIAdapter):
    kind = "ollama"
    max_retries = 0  # fail fast when local Ollama is offline instead of stalling

    def _root_url(self) -> str:
        base = self.base_url.rstrip("/")
        if base.endswith("/v1"):
            return base[:-3]
        return base

    def _v1_url(self) -> str:
        base = self.base_url.rstrip("/")
        if base.endswith("/v1"):
            return base
        return f"{base}/v1"

    def _chat_url(self) -> str:
        return f"{self._v1_url()}/chat/completions"

    def models_url(self):
        return f"{self._v1_url()}/models"

    def _network_error_msg(self, exc: httpx.HTTPError) -> str:
        return (
            f"ollama: not reachable at {self._root_url()} ({type(exc).__name__}). "
            "Make sure Ollama is running locally (ollama serve)."
        )

    async def probe(self, timeout: float = 1.0) -> dict:
        """Quick non-stalling local reachability check for Ollama."""
        root = self._root_url()
        try:
            async with httpx.AsyncClient(timeout=min(max(timeout, 0.2), 3.0)) as client:
                resp = await client.get(f"{root}/api/tags")
            if resp.status_code == 200:
                models = [m.get("name", "") for m in resp.json().get("models", []) if m.get("name")]
                return {"reachable": True, "url": root, "models": models, "error": ""}
            return {"reachable": False, "url": root, "models": [], "error": f"HTTP {resp.status_code}"}
        except Exception as exc:
            return {"reachable": False, "url": root, "models": [], "error": type(exc).__name__}

    async def list_models(self, api_key: str, custom_headers: dict) -> list[str]:
        try:
            return await super().list_models(api_key, custom_headers)
        except ProviderError as exc:
            # Older Ollama servers expose /api/tags instead of /v1/models.
            if exc.status != 404:
                raise
        client, should_close = self._client_context()
        try:
            resp = await client.get(f"{self._root_url()}/api/tags", headers=self.auth_headers(api_key, custom_headers))
            self._raise_for_status(resp, api_key)
            data = resp.json()
            return [m.get("name", "") for m in data.get("models", []) if m.get("name")]
        except httpx.HTTPError as exc:
            raise ProviderUnavailable(self._network_error_msg(exc)) from exc
        finally:
            if should_close:
                await client.aclose()


class AnthropicAdapter(BaseAdapter):
    kind = "anthropic"
    api_format = "anthropic"

    def auth_headers(self, api_key, custom_headers):
        h = {"x-api-key": api_key, "anthropic-version": "2023-06-01"}
        h.update(custom_headers or {})
        return h

    def _chat_url(self):
        return f"{self.base_url}/messages"

    def build_body(self, model, messages, temperature, max_tokens, stream, tools):
        system_parts: list[str] = []
        conv: list[dict] = []
        for m in messages:
            role = m.get("role")
            content = m.get("content", "")
            if role == "system":
                if isinstance(content, str):
                    system_parts.append(content)
                else:
                    system_parts.append("\n\n".join(p.get("text", "") for p in content if isinstance(p, dict)))
                continue
            if isinstance(content, list):
                blocks: list[dict] = []
                for p in content:
                    if not isinstance(p, dict):
                        continue
                    if p.get("type") == "text" and p.get("text"):
                        blocks.append({"type": "text", "text": p["text"]})
                    elif p.get("type") == "image_url":
                        url = (p.get("image_url") or {}).get("url") or ""
                        if url.startswith("data:"):
                            head, _, data = url.partition(",")
                            mime = head[5:].split(";")[0] or "image/png"
                            blocks.append({"type": "image", "source": {"type": "base64", "media_type": mime, "data": data}})
                        elif url:
                            blocks.append({"type": "image", "source": {"type": "url", "url": url}})
                    elif p.get("type") == "image" and p.get("source"):
                        blocks.append({"type": "image", "source": p["source"]})
                conv.append({"role": "assistant" if role == "assistant" else "user", "content": blocks})
                continue
            if role == "tool":
                tool_use_id = m.get("tool_call_id") or ""
                if tool_use_id:
                    conv.append({
                        "role": "user",
                        "content": [{"type": "tool_result", "tool_use_id": tool_use_id, "content": str(content)[:8000]}],
                    })
                else:
                    conv.append({"role": "user", "content": [{"type": "text", "text": f"[tool result] {str(content)[:8000]}"}]})
                continue
            conv.append({"role": "assistant" if role == "assistant" else "user", "content": content})
        body = {"model": model, "messages": conv, "temperature": temperature, "max_tokens": max_tokens or 4096, "stream": stream}
        if system_parts:
            body["system"] = "\n\n".join(system_parts)
        converted_tools = _anthropic_tools(tools)
        if converted_tools:
            body["tools"] = converted_tools
        return body

    def parse_result(self, data):
        parts = []
        tool_calls = []
        for block in data.get("content", []):
            btype = block.get("type")
            if btype == "text":
                parts.append(block.get("text", ""))
            elif btype == "tool_use":
                tool_calls.append({
                    "id": block.get("id", ""),
                    "type": "function",
                    "function": {
                        "name": block.get("name", ""),
                        "arguments": json.dumps(block.get("input") or {}),
                    },
                })
        return ChatResult(
            text="".join(parts),
            tool_calls=tool_calls,
            finish_reason=data.get("stop_reason"),
            usage=normalize_usage(data.get("usage"), "anthropic"),
            raw=data,
            model=str(data.get("model") or ""),
        )

    def parse_chunk(self, raw):
        if raw.startswith("data:"):
            raw = raw[5:].lstrip()
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            return []
        t = data.get("type")
        if t == "message_start":
            msg_usage = normalize_usage((data.get("message") or {}).get("usage"), "anthropic")
            return [ChatChunk(usage=msg_usage)] if msg_usage else []
        if t == "message_delta":
            delta_usage = normalize_usage(data.get("usage"), "anthropic")
            stop_reason = (data.get("delta") or {}).get("stop_reason")
            if delta_usage or stop_reason:
                return [ChatChunk(finish_reason=stop_reason, usage=delta_usage)]
            return []
        if t == "content_block_start":
            cb = data.get("content_block", {})
            if cb.get("type") == "tool_use":
                return [ChatChunk(tool_calls=[{
                    "index": data.get("index", 0),
                    "id": cb.get("id", ""),
                    "type": "function",
                    "function": {"name": cb.get("name", ""), "arguments": ""},
                }])]
        if t == "content_block_delta":
            d = data.get("delta", {})
            if d.get("type") == "text_delta":
                return [ChatChunk(text=d.get("text", ""))]
            if d.get("type") == "input_json_delta":
                return [ChatChunk(tool_calls=[{
                    "index": data.get("index", 0),
                    "function": {"arguments": d.get("partial_json", "")},
                }])]
        if t == "message_stop":
            return [ChatChunk(finish_reason="stop")]
        return []

    def models_url(self):
        return f"{self.base_url}/models"

    def parse_models(self, data):
        return [m.get("id", "") for m in data.get("data", []) if m.get("id")]


class GeminiAdapter(BaseAdapter):
    kind = "gemini"
    api_format = "gemini"

    def auth_headers(self, api_key, custom_headers):
        h = {}
        if api_key:
            h["x-goog-api-key"] = api_key
        h.update(custom_headers or {})
        return h

    def _chat_url(self):
        return f"{self.base_url}/models"

    @staticmethod
    def _clean_model(model: str) -> str:
        clean = _validate_model_id(model, "gemini")
        if clean.startswith("models/"):
            clean = clean[len("models/"):]
        return _validate_model_id(clean, "gemini")

    def build_body(self, model, messages, temperature, max_tokens, stream, tools):
        contents = []
        sys_parts = []
        for m in messages:
            role = m.get("role")
            content = m.get("content", "")
            if role == "system":
                sys_parts.append(content if isinstance(content, str) else "\n\n".join(p.get("text", "") for p in content if isinstance(p, dict)))
                continue
            parts: list[dict] = []
            if isinstance(content, list):
                for p in content:
                    if not isinstance(p, dict):
                        continue
                    if p.get("type") == "text" and p.get("text"):
                        parts.append({"text": p["text"]})
                    elif p.get("type") == "image_url":
                        url = (p.get("image_url") or {}).get("url") or ""
                        if url.startswith("data:"):
                            head, _, data = url.partition(",")
                            mime = head[5:].split(";")[0] or "image/png"
                            parts.append({"inlineData": {"mimeType": mime, "data": data}})
                    elif p.get("inlineData"):
                        parts.append(p)
                    elif p.get("type") == "image" and p.get("data"):
                        parts.append({"inlineData": {"mimeType": p.get("mime", "image/png"), "data": p["data"]}})
            else:
                parts.append({"text": str(content)})
            if not parts:
                parts.append({"text": ""})
            role_name = "user" if role in ("user", "tool") else "model"
            contents.append({"role": role_name, "parts": parts})
        body: dict = {"contents": contents, "generationConfig": {"temperature": temperature, "maxOutputTokens": max_tokens or 4096}}
        if sys_parts:
            body["systemInstruction"] = {"parts": [{"text": "\n\n".join(sys_parts)}]}
        if tools:
            declarations = []
            for t in tools:
                if not isinstance(t, dict):
                    continue
                fn = t.get("function") if t.get("type") == "function" else t
                if isinstance(fn, dict) and fn.get("name"):
                    decl = {"name": fn["name"], "description": fn.get("description", "")}
                    if fn.get("parameters"):
                        decl["parameters"] = fn["parameters"]
                    declarations.append(decl)
            if declarations:
                body["tools"] = [{"functionDeclarations": declarations}]
        return body

    async def chat(self, api_key, custom_headers, model, messages, *, temperature=0.7, max_tokens=4096, tools=None):
        clean_model = self._clean_model(model)
        url = f"{self.base_url}/models/{clean_model}:generateContent"
        body = self.build_body(clean_model, messages, temperature, max_tokens, False, tools)
        headers = self._apply_auth_override(self.auth_headers(api_key, custom_headers), api_key)
        headers["Content-Type"] = "application/json"
        client, should_close = self._client_context()
        try:
            for attempt in range(self.max_retries + 1):
                try:
                    resp = await client.post(url, json=body, headers=headers)
                except httpx.HTTPError as exc:
                    if attempt < self.max_retries:
                        await asyncio.sleep(_retry_delay(None, attempt, self.retry_backoff))
                        continue
                    raise ProviderUnavailable(self._network_error_msg(exc)) from exc
                if resp.status_code in _TRANSIENT_STATUS and attempt < self.max_retries:
                    await asyncio.sleep(_retry_delay(resp, attempt, self.retry_backoff))
                    continue
                self._raise_for_status(resp, api_key)
                res = self._parse(resp.json())
                if not res.model:
                    res.model = clean_model
                return res
        finally:
            if should_close:
                await client.aclose()
        raise ProviderUnavailable(f"{self.kind}: request failed after retries")

    async def stream_chat(self, api_key, custom_headers, model, messages, *, temperature=0.7, max_tokens=4096, tools=None):
        clean_model = self._clean_model(model)
        url = f"{self.base_url}/models/{clean_model}:streamGenerateContent?alt=sse"
        body = self.build_body(clean_model, messages, temperature, max_tokens, True, tools)
        headers = self._apply_auth_override(self.auth_headers(api_key, custom_headers), api_key)
        headers["Content-Type"] = "application/json"
        client, should_close = self._client_context()
        emitted = False
        try:
            for attempt in range(self.max_retries + 1):
                try:
                    async with client.stream("POST", url, json=body, headers=headers) as resp:
                        if resp.status_code in _TRANSIENT_STATUS and not emitted and attempt < self.max_retries:
                            await resp.aread()
                            await asyncio.sleep(_retry_delay(resp, attempt, self.retry_backoff))
                            continue
                        if resp.status_code >= 400:
                            await resp.aread()
                            self._raise_for_status(resp, api_key)
                        async for line in resp.aiter_lines():
                            if not line or not line.startswith("data:"):
                                continue
                            try:
                                data = json.loads(line[5:].lstrip())
                            except json.JSONDecodeError:
                                continue
                            usage = normalize_usage(data.get("usageMetadata"), "gemini")
                            for cand in data.get("candidates", []):
                                for part in cand.get("content", {}).get("parts", []):
                                    if "text" in part:
                                        emitted = True
                                        yield ChatChunk(text=part["text"])
                                    elif "functionCall" in part:
                                        fc = part["functionCall"]
                                        emitted = True
                                        yield ChatChunk(tool_calls=[{
                                            "id": fc.get("name", ""),
                                            "type": "function",
                                            "function": {"name": fc.get("name", ""), "arguments": json.dumps(fc.get("args") or {})},
                                        }])
                                if cand.get("finishReason"):
                                    emitted = True
                                    yield ChatChunk(finish_reason=cand["finishReason"], usage=usage)
                                    usage = {}
                            if usage:
                                emitted = True
                                yield ChatChunk(usage=usage)
                        return
                except httpx.HTTPError as exc:
                    if not emitted and attempt < self.max_retries:
                        await asyncio.sleep(_retry_delay(None, attempt, self.retry_backoff))
                        continue
                    raise ProviderUnavailable(self._network_error_msg(exc)) from exc
        finally:
            if should_close:
                await client.aclose()

    def _parse(self, data):
        text = ""
        tool_calls = []
        finish_reason = None
        for cand in data.get("candidates", []):
            for part in cand.get("content", {}).get("parts", []):
                if "text" in part:
                    text += part["text"]
                elif "functionCall" in part:
                    fc = part["functionCall"]
                    tool_calls.append({
                        "id": fc.get("name", ""),
                        "type": "function",
                        "function": {"name": fc.get("name", ""), "arguments": json.dumps(fc.get("args") or {})},
                    })
            if cand.get("finishReason") and not finish_reason:
                finish_reason = cand["finishReason"]
        return ChatResult(
            text=text,
            tool_calls=tool_calls,
            finish_reason=finish_reason,
            usage=normalize_usage(data.get("usageMetadata"), "gemini"),
            raw=data,
        )

    def parse_result(self, data):
        return self._parse(data)

    def parse_chunk(self, raw):
        return []

    async def list_models(self, api_key, custom_headers):
        url = f"{self.base_url}/models"
        headers = self._apply_auth_override(self.auth_headers(api_key, custom_headers), api_key)
        client, should_close = self._client_context()
        try:
            for attempt in range(self.max_retries + 1):
                try:
                    resp = await client.get(url, headers=headers)
                except httpx.HTTPError as exc:
                    if attempt < self.max_retries:
                        await asyncio.sleep(_retry_delay(None, attempt, self.retry_backoff))
                        continue
                    raise ProviderUnavailable(self._network_error_msg(exc)) from exc
                if resp.status_code in _TRANSIENT_STATUS and attempt < self.max_retries:
                    await asyncio.sleep(_retry_delay(resp, attempt, self.retry_backoff))
                    continue
                self._raise_for_status(resp, api_key)
                names = []
                for m in resp.json().get("models", []):
                    name = m.get("name", "").replace("models/", "")
                    if name:
                        names.append(name)
                return names
        finally:
            if should_close:
                await client.aclose()
        return []

    def models_url(self):
        return None  # handled in list_models override

    def parse_models(self, data):
        return []


_ADAPTERS: dict[str, type[BaseAdapter]] = {
    "openai": OpenAIAdapter,
    "openai_compatible": OpenAICompatibleAdapter,
    "ollama": OllamaAdapter,
    "anthropic": AnthropicAdapter,
    "gemini": GeminiAdapter,
    "openrouter": OpenAIAdapter,
    "groq": OpenAIAdapter,
    "together": OpenAIAdapter,
    "fireworks": OpenAIAdapter,
    "deepseek": OpenAIAdapter,
    "mistral": OpenAIAdapter,
}


def get_adapter_class(kind: str) -> type[BaseAdapter]:
    cls = _ADAPTERS.get(kind)
    if not cls:
        # treat unknown kinds as openai-compatible
        return OpenAICompatibleAdapter
    return cls


def make_adapter(
    kind: str,
    base_url: str,
    timeout: int = 120,
    *,
    auth_method: str = "",
    auth_header: str = "",
) -> BaseAdapter:
    return get_adapter_class(kind)(base_url, timeout, auth_method=auth_method, auth_header=auth_header)
