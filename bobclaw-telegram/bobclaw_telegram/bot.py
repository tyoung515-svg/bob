"""bobclaw-telegram — PTB handlers and turn plumbing (phase 3A, Task 2).

PTB-free by design: handlers duck-type ``update``/``context`` so tests drive
them with plain fakes; only ``__main__`` builds the real PTB Application.

Flow: allowlist gate → DMs-only check → update_id idempotency → batching
(~0.6s debounce, rapid messages joined with newline into ONE BoB turn) →
find-or-create conversation → /ws/chat turn via the gateway client →
edit-in-place streamed reply (~1 edit / 0.8s) → final fence-aware chunked
send. Typing indicator runs while the turn runs. ``/stop`` → stop_generation.
"""
from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import AsyncIterator, Callable
from types import SimpleNamespace

from . import gateway_client
from .config import NOT_AUTHORIZED_REPLY, Config
from .ratelimit import RateLimiter
from .render import (
    TELEGRAM_LIMIT,
    EditThrottle,
    chunk_text,
    markdown_rejected,
    md_v2,
)
from .session_map import SessionMap

log = logging.getLogger("bobclaw-telegram")

BATCH_DELAY = 0.6          # debounce window for rapid messages
TYPING_COOLDOWN = 4.0      # Telegram typing action lasts ~5s; re-send under that
TELEGRAM_FACE = "telegram-bob"  # the bot's persona face (tools + BoB identity)
GROUP_REFUSAL = "I only chat in DMs right now — message me directly."
NO_CONVERSATION_REPLY = "No conversation yet — send me a message first."
STOPPED_REPLY = "Stopped."
NOTHING_TO_STOP_REPLY = "Nothing is generating right now."
# Sent (once per turn) when the turn parks on a core approval wait — the
# stream stays open and completes when the approval is decided in the TUI.
APPROVAL_PARK_NOTE = (
    "⏳ This turn is waiting on an approval — decide in the TUI; "
    "it will continue once decided."
)


# ── update helpers ────────────────────────────────────────────────────────

def _user_id(update) -> int | None:
    user = getattr(update, "effective_user", None)
    return user.id if user else None


def _chat(update):
    return getattr(update, "effective_chat", None) or getattr(update.message, "chat", None)


def _is_dm(update) -> bool:
    chat = _chat(update)
    return getattr(chat, "type", None) == "private"


async def _refuse(update) -> None:
    log.warning("refused telegram account")
    if update.message:
        await update.message.reply_text(NOT_AUTHORIZED_REPLY)


from .phone_surface import MessageBatcher, _turn_lock, _TURN_LOCKS, build_handlers as _build_turn_handlers

async def _reply_md(message, text: str, *, silent=False):
    """Reply with degraded MarkdownV2; any BadRequest → plain text resend."""
    try:
        return await message.reply_text(md_v2(text), parse_mode="MarkdownV2", **({"disable_notification":True} if silent else {}))
    except Exception as exc:
        if not markdown_rejected(exc):
            raise
        log.info("markdown rejected by Telegram; resending as plain text")
        return await message.reply_text(text, **({"disable_notification":True} if silent else {}))


async def _edit_md(sent, text: str):
    try:
        return await sent.edit_text(md_v2(text), parse_mode="MarkdownV2")
    except Exception as exc:
        if not markdown_rejected(exc):
            raise
        if _is_not_modified(exc):
            return sent  # final render identical to the last streamed edit
        log.info("markdown rejected by Telegram; editing as plain text")
        try:
            return await sent.edit_text(text)
        except Exception as plain_exc:
            if markdown_rejected(plain_exc) and _is_not_modified(plain_exc):
                return sent
            raise


def _is_not_modified(exc: BaseException) -> bool:
    return "not modified" in str(exc).lower()


def build_handlers(*, config, sessions, gateway, limiter=None, batch_delay=BATCH_DELAY,
                   edit_interval=0.8, typing_interval=TYPING_COOLDOWN, clock=time.monotonic,
                   preview=None, final_reply=None):
    return _build_turn_handlers(config=config, sessions=sessions, gateway=gateway,
        limiter=limiter, batch_delay=batch_delay, edit_interval=edit_interval,
        typing_interval=typing_interval, clock=clock, reply=_reply_md, edit=_edit_md,
        preview=preview, final_reply=final_reply,
        conversation_label='Telegram chat', approval_note=APPROVAL_PARK_NOTE)


class GatewayAdapter:
    """Thin adapter over gateway_client — token fetch/rotation stays there."""

    def __init__(self, gateway: str) -> None:
        self._gateway = gateway

    async def create_conversation(self, title: str) -> str:
        return await gateway_client.create_conversation(
            self._gateway, title=title, face_id=TELEGRAM_FACE
        )

    def stream_turn(
        self, conversation_id: str, content: str, on_approval=None
    ) -> AsyncIterator[str]:
        return gateway_client.stream_turn(
            self._gateway, conversation_id, content, on_approval=on_approval,
            face_id=TELEGRAM_FACE,
        )

    async def stop_turn(self, conversation_id: str) -> bool:
        return await gateway_client.stop_turn(self._gateway, conversation_id)
