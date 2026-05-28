"""Async OpenAI-compatible provider client."""

import asyncio
import json
import logging
from email.utils import parsedate_to_datetime
from datetime import datetime, timezone
from typing import AsyncIterator, Any

import httpx

from .config import Settings

logger = logging.getLogger(__name__)

TIMEOUT = httpx.Timeout(connect=10.0, read=120.0, write=30.0, pool=5.0)

# Provider statuses worth retrying. 429 is rate limiting (common on free tiers
# like Groq and NIM); 500/502/503/504 are transient upstream errors. 4xx other
# than 429 mean the request is wrong and a retry would just fail again.
RETRYABLE_STATUS = {429, 500, 502, 503, 504}


def _retry_after_seconds(headers: httpx.Headers, fallback: float) -> float:
    """Return how long to wait, honoring a Retry-After header when present."""
    ra = headers.get("retry-after")
    if not ra:
        return fallback
    try:
        return float(ra)  # delta-seconds form
    except ValueError:
        pass
    try:  # HTTP-date form
        when = parsedate_to_datetime(ra)
        return max(0.0, (when - datetime.now(timezone.utc)).total_seconds())
    except (TypeError, ValueError):
        return fallback


class ProviderError(Exception):
    def __init__(self, status_code: int, message: str):
        self.status_code = status_code
        self.message = message
        super().__init__(message)


class ProviderClient:
    def __init__(self, settings: Settings):
        self._settings = settings
        self._client = httpx.AsyncClient(
            base_url=settings.provider_base_url,
            headers={"Authorization": f"Bearer {settings.provider_api_key}"},
            timeout=TIMEOUT,
        )

    async def _backoff(self, attempt: int, headers: httpx.Headers | None) -> None:
        delay = self._settings.provider_retry_base_delay * (2 ** attempt)
        if headers is not None:
            delay = _retry_after_seconds(headers, delay)
        await asyncio.sleep(delay)

    async def complete(self, payload: dict[str, Any]) -> dict[str, Any]:
        payload = {**payload, "stream": False}
        max_attempts = self._settings.provider_max_retries + 1
        last_error: ProviderError | None = None
        for attempt in range(max_attempts):
            try:
                resp = await self._client.post("/chat/completions", json=payload)
            except httpx.TransportError as e:
                last_error = ProviderError(503, f"transport error: {e}")
                if attempt < max_attempts - 1:
                    await self._backoff(attempt, None)
                    continue
                raise last_error
            if resp.status_code == 200:
                return resp.json()
            if resp.status_code in RETRYABLE_STATUS and attempt < max_attempts - 1:
                logger.warning("provider %s, retrying (attempt %d)", resp.status_code, attempt + 1)
                await self._backoff(attempt, resp.headers)
                continue
            raise ProviderError(resp.status_code, resp.text)
        raise last_error or ProviderError(503, "exhausted retries")

    async def stream(self, payload: dict[str, Any]) -> AsyncIterator[dict[str, Any]]:
        payload = {**payload, "stream": True, "stream_options": {"include_usage": True}}
        max_attempts = self._settings.provider_max_retries + 1
        # Only the connection/status phase is retryable. Once chunks start
        # flowing, retrying would re-yield message_start and corrupt the
        # stream, so a mid-stream failure surfaces to the caller instead.
        for attempt in range(max_attempts):
            started = False
            try:
                async with self._client.stream("POST", "/chat/completions", json=payload) as resp:
                    if resp.status_code != 200:
                        body = await resp.aread()
                        if resp.status_code in RETRYABLE_STATUS and attempt < max_attempts - 1:
                            logger.warning("provider %s on stream, retrying (attempt %d)", resp.status_code, attempt + 1)
                            await self._backoff(attempt, resp.headers)
                            continue
                        raise ProviderError(resp.status_code, body.decode())
                    async for line in resp.aiter_lines():
                        line = line.strip()
                        if not line or not line.startswith("data:"):
                            continue
                        data = line[5:].strip()
                        if data == "[DONE]":
                            return
                        try:
                            chunk = json.loads(data)
                        except json.JSONDecodeError:
                            logger.warning("Unparseable SSE chunk: %s", data)
                            continue
                        started = True
                        yield chunk
                    return
            except httpx.TransportError as e:
                if not started and attempt < max_attempts - 1:
                    logger.warning("transport error on stream, retrying (attempt %d): %s", attempt + 1, e)
                    await self._backoff(attempt, None)
                    continue
                raise ProviderError(503, f"transport error: {e}")

    # ── Anthropic-native passthrough ──────────────────────────────────────────

    async def stream_anthropic(self, payload: dict[str, Any]) -> AsyncIterator[str]:
        """Stream raw Anthropic SSE events back untouched (passthrough mode)."""
        payload = {**payload, "stream": True}
        max_attempts = self._settings.provider_max_retries + 1
        for attempt in range(max_attempts):
            started = False
            try:
                async with self._client.stream("POST", "/messages", json=payload) as resp:
                    if resp.status_code != 200:
                        body = await resp.aread()
                        if resp.status_code in RETRYABLE_STATUS and attempt < max_attempts - 1:
                            logger.warning("provider %s on anthropic stream, retrying (attempt %d)", resp.status_code, attempt + 1)
                            await self._backoff(attempt, resp.headers)
                            continue
                        raise ProviderError(resp.status_code, body.decode())
                    async for line in resp.aiter_lines():
                        started = True
                        yield line + "\n"
                    return
            except httpx.TransportError as e:
                if not started and attempt < max_attempts - 1:
                    logger.warning("transport error on anthropic stream, retrying (attempt %d): %s", attempt + 1, e)
                    await self._backoff(attempt, None)
                    continue
                raise ProviderError(503, f"transport error: {e}")

    async def aclose(self):
        await self._client.aclose()
