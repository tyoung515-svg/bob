"""Provider classes and relative prompt-cache prices (OPEN1 §3.8 item 2).

The context-hygiene trigger (``core.tools.results.hygiene``) asks one question
before it stubs old tool output for cost rather than for window fit: does the
input saved on the rounds still to come pay for rewriting the cached prefix
behind the cut? That needs only *relative* prices, with uncached input = 1.0:

    read   what a cached input token costs
    write  what writing a token into the cache costs

Values come from the providers' public price pages (fetched 2026-12-13).
A backend not listed here has no cost trigger: it prunes only to fit its
window. DeepSeek (cache reads about 2%) and local models (every prefix change
is a full prefill) never prune for cost, whatever the table says.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from core.context.windows import LOCAL_BACKENDS

# Backends whose turns run as a CLI inside Bob's tool loop; the CLI owns its own context.
CLI_BACKENDS = frozenset({"claude_code", "codex_code"})


@dataclass(frozen=True)
class CachePrice:
    read: float
    write: float
    source: str = ""


PRICES: dict[str, CachePrice] = {
    # Anthropic Opus/Sonnet 5.5: reads 0.05x, 5-minute writes 1.25x [P].
    "claude_api": CachePrice(0.05, 1.25, "Anthropic prompt caching, 5.5 models"),
    # OpenAI GPT-5.6+: reads 0.1x, 30-minute writes 1.25x [P]. Subscription seats spend quota, not dollars.
    "openai_codex": CachePrice(0.10, 1.25, "OpenAI prompt caching, GPT-5.6+"),
    # Z.AI GLM-5.3: cached $0.26 vs $1.40 (about 19%); storage free for now [P mechanism, S price].
    "glm_5_3": CachePrice(0.19, 1.0, "Z.AI cache pricing"),
    # DeepSeek: about 2% reads, no write charge. Listed for completeness; the class has no cost trigger.
    "deepseek_v4_flash": CachePrice(0.02, 1.0, "DeepSeek KV cache"),
    "deepseek_v4": CachePrice(0.02, 1.0, "DeepSeek KV cache"),
}


def provider_class(backend: Optional[str]) -> str:
    """``cli``, ``local``, ``deepseek`` or ``api``."""
    name = (backend or "").strip().lower()
    if name in CLI_BACKENDS:
        return "cli"
    if name in LOCAL_BACKENDS:
        return "local"
    if name.startswith("deepseek"):
        return "deepseek"
    return "api"


def cache_price(backend: Optional[str]) -> Optional[CachePrice]:
    """Relative cache prices when the cost trigger applies to *backend*, else None."""
    if provider_class(backend) != "api":
        return None
    return PRICES.get((backend or "").strip().lower())
