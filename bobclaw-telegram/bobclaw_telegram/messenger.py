"""Shared timing and content-free diagnostics for the messenger adapters."""
from asyncio import sleep
import logging
from time import monotonic

import aiohttp

CALL_SECONDS = 30
POLL_WAIT = 10
RETRY_SECONDS = 300
log = logging.getLogger(__name__)


def retry_delay(exc):
    """Return seconds to wait, or None for a permanent/non-messenger failure."""
    from telegram.error import BadRequest, NetworkError, RetryAfter

    if isinstance(exc, RetryAfter):
        delay = exc.retry_after
        return delay.total_seconds() if hasattr(delay, 'total_seconds') else float(delay)
    if isinstance(exc, NetworkError) and not isinstance(exc, BadRequest):
        return 0
    if isinstance(exc, (aiohttp.ClientConnectionError, aiohttp.ClientPayloadError, ConnectionError, TimeoutError)):
        return 0
    try:
        import discord
    except ImportError:
        return None
    if isinstance(exc, discord.RateLimited):
        return exc.retry_after
    if isinstance(exc, discord.HTTPException) and exc.status >= 500:
        return 0
    if isinstance(exc, discord.GatewayNotFound):
        return 0
    return None


def failure(place, exc, *, quiet=False, reason=None):
    code = None
    delay = None
    module = type(exc).__module__.split('.')[0]
    if module in {'telegram', 'discord'}:
        code = getattr(exc, 'code', None) or getattr(exc, 'status', None)
        seconds = getattr(exc, 'retry_after', None)
        delay = seconds.total_seconds() if hasattr(seconds, 'total_seconds') else seconds
    if module == 'telegram' and code is None:
        code = {'BadRequest': 400, 'Forbidden': 403, 'Conflict': 409, 'RetryAfter': 429}.get(type(exc).__name__)
    fields = [place, type(exc).__name__]
    if isinstance(code, int):
        fields.append(f'code={code}')
    if isinstance(delay, (int, float)):
        fields.append(f'retry_after={delay:g}s')
    if reason:
        fields.append('reason=' + reason)
    log.log(logging.INFO if quiet else logging.WARNING, '%s', ' '.join(fields))


def progress_edit_reason(exc):
    """Map transport errors to safe reasons. Never log remote text or request bodies."""
    from telegram.error import BadRequest

    if isinstance(exc, BadRequest):
        message = str(exc).casefold()
        for phrase, reason in (
            ('message is not modified', 'unchanged'),
            ('message to edit not found', 'message_to_edit_not_found'),
            ("message can't be edited", 'message_cannot_be_edited'),
            ('message is too long', 'message_too_long'),
            ('message text is empty', 'message_text_empty'),
            ("can't parse entities", 'invalid_message_entities'),
            ('chat not found', 'chat_not_found'),
        ):
            if message.startswith(phrase):
                return reason
        return 'unrecognized_bad_request'
    return {10008: 'message_to_edit_not_found', 50013: 'missing_permissions',
            50035: 'invalid_form_body'}.get(getattr(exc, 'code', None), type(exc).__name__)


async def retry(place, action, *, window=RETRY_SECONDS, classify=retry_delay):
    """Retry transient failures with 1, 2, 4, 8, 16, 30 … second delays."""
    started = monotonic()
    delay = 1
    while True:
        try:
            return await action()
        except Exception as exc:
            failure(place, exc)
            wait = classify(exc)
            if wait is None or (window is not None and monotonic() - started >= window):
                raise
            await sleep(max(wait, delay))
            delay = min(delay * 2, CALL_SECONDS)


async def cosmetic(place, action):
    try:
        return await action()
    except Exception as exc:
        failure(place, exc, quiet=True)
        return None
