"""Retry behavior for transient provider failures."""

import httpx
import pytest

from src.proxy.client import ProviderClient, ProviderError, _retry_after_seconds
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
        provider_retry_base_delay=0.0,  # no real sleeping in tests
        provider_max_retries=2,
    )
    base.update(overrides)
    return Settings(**base)


async def test_complete_retries_then_succeeds():
    calls = {"n": 0}

    def handler(request):
        calls["n"] += 1
        if calls["n"] == 1:
            return httpx.Response(429, text="rate limited")
        return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]})

    client = _client(_settings(), handler)
    result = await client.complete({"model": "m", "messages": []})
    assert calls["n"] == 2
    assert result["choices"][0]["message"]["content"] == "ok"
    await client.aclose()


async def test_complete_gives_up_after_max_retries():
    calls = {"n": 0}

    def handler(request):
        calls["n"] += 1
        return httpx.Response(503, text="unavailable")

    client = _client(_settings(provider_max_retries=2), handler)
    with pytest.raises(ProviderError) as exc:
        await client.complete({"model": "m", "messages": []})
    assert exc.value.status_code == 503
    assert calls["n"] == 3  # initial attempt + 2 retries
    await client.aclose()


async def test_complete_does_not_retry_non_retryable():
    calls = {"n": 0}

    def handler(request):
        calls["n"] += 1
        return httpx.Response(404, text="model not found")

    client = _client(_settings(), handler)
    with pytest.raises(ProviderError) as exc:
        await client.complete({"model": "m", "messages": []})
    assert exc.value.status_code == 404
    assert calls["n"] == 1  # no retry on a 404
    await client.aclose()


async def test_retries_disabled_when_max_is_zero():
    calls = {"n": 0}

    def handler(request):
        calls["n"] += 1
        return httpx.Response(429, text="rate limited")

    client = _client(_settings(provider_max_retries=0), handler)
    with pytest.raises(ProviderError):
        await client.complete({"model": "m", "messages": []})
    assert calls["n"] == 1  # disabled: single attempt only
    await client.aclose()


def test_retry_after_seconds_parses_delta_and_falls_back():
    assert _retry_after_seconds(httpx.Headers({"retry-after": "2"}), 0.5) == 2.0
    assert _retry_after_seconds(httpx.Headers({}), 0.5) == 0.5
    assert _retry_after_seconds(httpx.Headers({"retry-after": "garbage"}), 0.5) == 0.5
