"""Anthropic-native passthrough mode."""

import httpx
import pytest

from src.proxy.client import ProviderClient
from src.proxy.config import Settings


def _client(settings: Settings, handler) -> ProviderClient:
    """Build a ProviderClient whose HTTP calls hit an in-memory handler."""
    client = ProviderClient(settings)
    client._client = httpx.AsyncClient(
        base_url=settings.provider_base_url,
        transport=httpx.MockTransport(handler),
    )
    return client


def _settings(**overrides) -> Settings:
    base = dict(
        provider_base_url="https://example.test/v1",
        provider_retry_base_delay=0.0,
        provider_max_retries=2,
    )
    base.update(overrides)
    return Settings(**base)


async def test_stream_anthropic_passthrough_yields_raw_lines():
    """Lines are yielded untouched, no JSON parsing, no translation."""

    async def handler(request):
        assert request.url.path == "/v1/messages"
        async def body():
            yield b"event: message_start\n"
            yield b"data: {\"type\":\"message_start\"}\n"
            yield b"\n"
            yield b"event: content_block_start\n"
            yield b"data: {\"type\":\"content_block_start\",\"content_block\":{\"type\":\"text\",\"text\":\"\"}}\n"
            yield b"\n"
        return httpx.Response(200, content=body())

    client = _client(_settings(), handler)
    lines = [line async for line in client.stream_anthropic({"model": "m", "messages": []})]

    # aiter_lines strips trailing \n, we add it back. Empty lines (SSE delimiters) are kept.
    assert len(lines) == 6
    assert lines[0] == "event: message_start\n"
    assert lines[1] == "data: {\"type\":\"message_start\"}\n"
    assert lines[2] == "\n"  # blank SSE delimiter
    assert lines[3] == "event: content_block_start\n"
    assert lines[4] == "data: {\"type\":\"content_block_start\",\"content_block\":{\"type\":\"text\",\"text\":\"\"}}\n"
    assert lines[5] == "\n"  # blank SSE delimiter
    await client.aclose()


async def test_stream_anthropic_retries_on_503():
    calls = {"n": 0}

    async def handler(request):
        calls["n"] += 1
        if calls["n"] == 1:
            return httpx.Response(503, text="unavailable")
        async def body():
            yield b"data: ok\n"
            yield b"\n"
        return httpx.Response(200, content=body())

    client = _client(_settings(), handler)
    lines = [line async for line in client.stream_anthropic({"model": "m", "messages": []})]

    assert calls["n"] == 2
    # handler yields b"data: ok\n" then b"\n" -> aiter_lines gives "data: ok" then ""
    assert lines == ["data: ok\n", "\n"]
    await client.aclose()


async def test_stream_anthropic_does_not_retry_404():
    calls = {"n": 0}

    async def handler(request):
        calls["n"] += 1
        return httpx.Response(404, text="not found")

    client = _client(_settings(), handler)
    with pytest.raises(Exception):
        async for _ in client.stream_anthropic({"model": "m", "messages": []}):
            pass

    assert calls["n"] == 1  # no retry on 404
    await client.aclose()


def test_config_defaults_to_openai():
    s = Settings()
    assert s.provider_api_format == "openai"


def test_config_accepts_anthropic():
    s = Settings(provider_api_format="anthropic")
    assert s.provider_api_format == "anthropic"


def test_model_routing_still_works_in_passthrough():
    """_resolve_model should work the same regardless of format -- the format
    only controls whether translation is applied, not model selection."""
    from src.proxy.translate import _resolve_model

    s = Settings(
        provider_model="main",
        provider_model_background="cheap",
        provider_api_format="anthropic",
    )
    assert _resolve_model("claude-3-5-haiku-20241022", s) == "cheap"
    assert _resolve_model("claude-opus-4", s) == "main"
