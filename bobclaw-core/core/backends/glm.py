"""
BoBClaw Core — GLM-5.2 client (OpenAI-compatible API)

Thin async wrapper around Z.AI's /api/paas/v4/* endpoints.
Identical interface to DeepSeekClient for drop-in interchangeability.

Resilience (NB-W2 P0): Z.AI returns HTTP **429** for two very different conditions —
a genuine transient rate burst (retry helps) AND an **account-balance exhaustion**
(error code ``1113`` / "Insufficient balance or no resource package"), where retry is
futile and the only cures are a recharge or a stand-in backend. We therefore classify
the 429 body: a balance error raises :class:`GLMUnavailableError` IMMEDIATELY (no retry,
clear message); a transient 429/5xx is retried with bounded exponential backoff. The
critic layer (``core/nodes/critic.py``) stands in a healthy backend when GLM raises.
"""
from __future__ import annotations

import asyncio
from typing import Any, AsyncGenerator, Optional

import aiohttp

from core.backends import provider_failure as failures

from core.config import config


class GLMUnavailableError(failures.AdapterError):
    """GLM is unusable for this call (balance exhausted, or transient 429/5xx that
    exhausted the retry budget). Distinct from a generic HTTP error so callers — the
    critic stand-in, the health-walk — can route around GLM deterministically."""


# Bounded retry for genuinely transient failures (rate burst / 5xx).
_MAX_RETRIES = 2          # total attempts = 1 + _MAX_RETRIES
_BACKOFF_BASE = 0.5       # seconds: 0.5, 1.0 (jitter-free; small, bounded)


class GLMClient:
    """Async client for GLM-5.2's OpenAI-compatible REST API."""

    def __init__(
        self,
        base_url: Optional[str] = None,
        api_key: Optional[str] = None,
        vault_provider: Optional[str] = 'glm',
    ) -> None:
        self.base_url = (base_url or config.ZAI_BASE_URL).rstrip("/")
        self.api_key = api_key or config.ZAI_API_KEY
        self._vault_provider = vault_provider
        self._timeout = aiohttp.ClientTimeout(total=180, connect=5)
        self._discover_timeout = aiohttp.ClientTimeout(total=5)

    @property
    def api_key(self):
        from core.settings_client import provider_key
        return (provider_key(self._vault_provider, self._api_key)
                if self._vault_provider else self._api_key)

    @api_key.setter
    def api_key(self, value):
        self._api_key = value

    # ── health & model discovery ───────────────────────────────────────────────

    async def health_check(self) -> bool:
        """Return True when the backend is reachable and usable.

        We first probe ``{base_url}/models`` (OpenAI-compatible discovery). Z.AI's
        ``paas/v4`` surface has been observed to 404 on ``/models``; in that case
        we fall back to a simple key-presence check so a valid key still reads
        healthy.

        NOTE: ``/models`` reachability does NOT detect a balance-exhausted account
        (that 429s only on ``/chat/completions``); the critic stand-in owns that
        negative so a healthy-looking-but-broke key still degrades gracefully.
        """
        if not self.api_key:
            return False
        try:
            async with aiohttp.ClientSession(timeout=self._discover_timeout) as s:
                async with s.get(
                    f"{self.base_url}/models",
                    headers={"Authorization": f"Bearer {self.api_key}"},
                ) as resp:
                    if resp.status == 200:
                        return True
                    # Z.AI paas/v4 does not always expose /models; treat a 404
                    # as "API base reachable, key is present" rather than down.
                    if resp.status == 404:
                        return True
                    return False
        except Exception:
            return False

    async def list_models(self) -> list[str]:
        if not self.api_key:
            return []
        try:
            async with aiohttp.ClientSession(timeout=self._timeout) as s:
                async with s.get(
                    f"{self.base_url}/models",
                    headers={"Authorization": f"Bearer {self.api_key}"},
                ) as resp:
                    resp.raise_for_status()
                    data = await resp.json(content_type=None)
                    return [m["id"] for m in data.get("data", [])]
        except Exception:
            return []

    # ── chat completion ────────────────────────────────────────────────────────

    async def chat(
        self,
        messages: list[dict[str, str]],
        model: Optional[str] = None,
        **kwargs: Any,
    ) -> dict[str, Any]:
        payload = {
            "model": model or config.ZAI_MODEL,
            "messages": messages,
            "stream": False,
            **{k: v for k, v in kwargs.items() if v is not None},
        }
        for attempt in range(_MAX_RETRIES + 1):
            async with aiohttp.ClientSession(timeout=self._timeout) as s:
                async with s.post(
                    f"{self.base_url}/chat/completions",
                    json=payload,
                    headers={"Authorization": f"Bearer {self.api_key}"},
                ) as resp:
                    status = getattr(resp, "status", None)
                    # Real responses carry an int status; test mocks leave a MagicMock
                    # here — the isinstance guard keeps mocked success paths unchanged.
                    if isinstance(status, int) and (status == 429 or 500 <= status < 600):
                        failure = await failures.http_failure(resp)
                        if failure.code in {'model_usage_limit', 'model_auth_rejected'}:
                            raise GLMUnavailableError("GLM balance or access unavailable", failure=failure)
                        retry_after = _parse_retry_after(resp.headers.get("Retry-After"))
                    else:
                        return await failures.read_reply(resp)
            # transient failure — back off and retry unless budget exhausted
            if attempt < _MAX_RETRIES:
                await asyncio.sleep(retry_after if retry_after else _BACKOFF_BASE * (2 ** attempt))
        raise GLMUnavailableError("GLM retries exhausted", failure=failure)

    async def stream_chat(
        self,
        messages: list[dict[str, str]],
        model: Optional[str] = None,
        **kwargs: Any,
    ) -> AsyncGenerator[str, None]:
        payload = {
            "model": model or config.ZAI_MODEL,
            "messages": messages,
            "stream": True,
            **{k: v for k, v in kwargs.items() if v is not None},
        }
        async with aiohttp.ClientSession(timeout=self._timeout) as s:
            async with s.post(
                f"{self.base_url}/chat/completions",
                json=payload,
                headers={"Authorization": f"Bearer {self.api_key}"},
            ) as resp:
                async for delta in failures.stream_reply(resp):
                    yield delta


def _parse_retry_after(value: Optional[str]) -> Optional[float]:
    """Parse a ``Retry-After`` header (delta-seconds form). Returns None when absent or
    not a plain number (HTTP-date form is ignored — we fall back to fixed backoff)."""
    if not value:
        return None
    try:
        secs = float(value.strip())
        return secs if secs >= 0 else None
    except (TypeError, ValueError):
        return None
