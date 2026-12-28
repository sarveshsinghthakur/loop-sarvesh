"""Provider adapter tests (mocked HTTP)."""
from __future__ import annotations

import json
from unittest.mock import AsyncMock, patch

import httpx
import pytest

from backend.core.errors import ProviderError, ProviderUnavailable
from backend.providers.adapters import AnthropicAdapter, GeminiAdapter, OpenAIAdapter


def test_openai_build_body():
    a = OpenAIAdapter("https://api.openai.com/v1")
    body = a.build_body("gpt-4o", [{"role": "user", "content": "hi"}], 0.5, 100, False, None)
    assert body["model"] == "gpt-4o"
    assert body["messages"][0]["content"] == "hi"
    assert body["stream"] is False
    assert body["max_tokens"] == 100


def test_openai_parse_result():
    a = OpenAIAdapter("https://x")
    data = {"choices": [{"message": {"content": "hello"}, "finish_reason": "stop"}], "usage": {}}
    r = a.parse_result(data)
    assert r.text == "hello"
    assert r.finish_reason == "stop"


def test_openai_parse_chunk_done():
    a = OpenAIAdapter("https://x")
    chunks = a.parse_chunk("data: [DONE]")
    assert chunks[0].finish_reason == "stop"


def test_openai_parse_chunk_text():
    a = OpenAIAdapter("https://x")
    data = 'data: {"choices":[{"delta":{"content":"foo"}}]}'
    chunks = a.parse_chunk(data)
    assert chunks[0].text == "foo"


def test_anthropic_build_body_separates_system():
    a = AnthropicAdapter("https://x")
    body = a.build_body("claude", [{"role": "system", "content": "sys"}, {"role": "user", "content": "hi"}], 0.7, 100, False, None)
    assert body["system"] == "sys"
    assert body["messages"] == [{"role": "user", "content": "hi"}]


def test_gemini_build_body():
    a = GeminiAdapter("https://x")
    body = a.build_body("gemini-pro", [{"role": "system", "content": "s"}, {"role": "user", "content": "u"}], 0.5, 100, False, None)
    assert body["systemInstruction"]["parts"][0]["text"] == "s"
    assert body["contents"][0]["role"] == "user"


@pytest.mark.asyncio
async def test_openai_chat_mocked():
    a = OpenAIAdapter("https://api.test/v1", timeout=10)

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/chat/completions"
        assert request.headers["authorization"] == "Bearer sk-test"
        return httpx.Response(200, json={"choices": [{"message": {"content": "hi"}, "finish_reason": "stop"}]})

    transport = httpx.MockTransport(handler)
    client = httpx.AsyncClient(transport=transport, timeout=10)
    with patch("backend.providers.adapters.httpx.AsyncClient", return_value=client):
        result = await a.chat("sk-test", {}, "gpt-4o", [{"role": "user", "content": "hi"}])
    assert result.text == "hi"
    await client.aclose()


@pytest.mark.asyncio
async def test_provider_error_on_401():
    a = OpenAIAdapter("https://api.test/v1", timeout=10)

    def handler(request):
        return httpx.Response(401, json={"error": {"message": "invalid key"}})

    transport = httpx.MockTransport(handler)
    client = httpx.AsyncClient(transport=transport, timeout=10)
    with patch("backend.providers.adapters.httpx.AsyncClient", return_value=client):
        with pytest.raises(ProviderError):
            await a.chat("bad", {}, "gpt-4o", [{"role": "user", "content": "hi"}])
    await client.aclose()


@pytest.mark.asyncio
async def test_provider_unavailable_on_network_error():
    a = OpenAIAdapter("https://api.test/v1", timeout=5)

    def handler(request):
        raise httpx.ConnectError("no connection")

    transport = httpx.MockTransport(handler)
    client = httpx.AsyncClient(transport=transport, timeout=5)
    with patch("backend.providers.adapters.httpx.AsyncClient", return_value=client):
        with pytest.raises(ProviderUnavailable):
            await a.chat("k", {}, "gpt-4o", [{"role": "user", "content": "hi"}])
    await client.aclose()