"""bobclaw-telegram — PTB long-polling runner (phase 3A).

Starts the bot, applies the allowlist gate to every inbound update, answers
``/ping`` with ``pong``, batches DM text into rate-limited BoB turns over
/ws/chat, and maps ``/stop`` to stop_generation. Non-allowlisted users get
the fixed refusal and are logged; group chats get a polite refusal (DMs only
in 3A). Alongside the handlers, an approvals relay polls the gateway's
``/approvals?status=pending`` every ~15s and notifies each allowlisted DM of
NEW pending approvals — notify-only, decisions stay in the TUI.

Run: ``python -m bobclaw_telegram`` (from the ``bobclaw-telegram/`` dir, with
``TELEGRAM_BOT_TOKEN`` / ``TELEGRAM_ALLOWED_USERS`` in the environment or
``.secrets/bobclaw.env``). Missing/invalid config exits with a clear message.
"""
from __future__ import annotations

import asyncio
import logging
import sys

from .approvals import POLL_INTERVAL_S, ApprovalNotifier
from .bot import GatewayAdapter, build_handlers
from .config import Config, ConfigError, load_config
from .gateway_client import list_pending_approvals
from .session_map import SessionMap

log = logging.getLogger("bobclaw-telegram")


def build_app(config: Config):
    """Construct the PTB Application: gated handlers + the approvals relay."""
    if config.channel_directory is not None:
        from .packaged import build_app as build_packaged_app
        return build_packaged_app(config)
    from telegram.ext import ApplicationBuilder, CommandHandler, MessageHandler, filters
    from .telegram_health import request

    handlers = build_handlers(
        config=config,
        sessions=SessionMap(),
        gateway=GatewayAdapter(config.gateway),
    )

    # The approvals relay is a plain asyncio task on PTB's loop (no apscheduler
    # dependency for JobQueue). DM chat ids equal the allowlisted user ids.
    relay: dict = {}

    async def _start_relay(app) -> None:
        async def fetch() -> list[dict]:
            return await list_pending_approvals(config.gateway)

        async def send(chat_id: int, text: str) -> None:
            await app.bot.send_message(chat_id=chat_id, text=text)

        notifier = ApprovalNotifier(
            fetch=fetch, send=send, chat_ids=sorted(config.allowed_users)
        )
        relay["stop"] = asyncio.Event()
        relay["task"] = asyncio.ensure_future(notifier.loop(relay["stop"]))
        log.info("approvals relay polling every %.0fs", POLL_INTERVAL_S)

    async def _stop_relay(app) -> None:
        stop, task = relay.get("stop"), relay.get("task")
        if stop is not None:
            stop.set()
        if task is not None:
            await asyncio.gather(task, return_exceptions=True)

    app = (
        ApplicationBuilder()
        .token(config.bot_token)
        .request(request())
        .get_updates_request(request())
        .post_init(_start_relay)
        .post_shutdown(_stop_relay)
        .build()
    )
    app.add_handler(CommandHandler("ping", handlers.ping))
    app.add_handler(CommandHandler("stop", handlers.stop))
    # DMs only (3A scope) — group messages are refused by the handlers, and this
    # filter keeps them from reaching the turn path at all (audit 3A).
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND & filters.ChatType.PRIVATE, handlers.text))
    return app


REJECTED_TOKEN_EXIT = 78  # Both units: RestartPreventExitStatus


class QuietSDK(logging.Filter):
    def filter(self, record):
        # SDKs log their own exception messages/URLs during bootstrap and retry.
        # Our fixed entry-point sentence is the sole startup diagnostic.
        return not record.name.startswith(('telegram', 'discord', 'httpx', 'httpcore', 'aiohttp'))


def finish_failure(kind, contact, *, rejected=False, unreachable=False):
    if contact is not None:
        contact.set('token_rejected' if rejected else 'connecting' if unreachable else 'stopped')
    sentence = ('rejected the bot token; set a new one in Settings.' if rejected else
                'could not be reached (network).' if unreachable else 'could not start (service failure).')
    print('bobclaw-telegram: '+kind+' '+sentence, file=sys.stderr)
    sys.exit(REJECTED_TOKEN_EXIT if rejected else 1)


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(name)s %(levelname)s %(message)s",
    )
    # httpx logs full request URLs at INFO — which include the bot token in the
    # path. Clamp it (and PTB's HTTP chatter) to WARNING so tokens never hit logs.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("telegram").setLevel(logging.WARNING)
    try:
        config = load_config()
    except ConfigError as exc:
        print(f"bobclaw-telegram: configuration error: {exc}", file=sys.stderr)
        sys.exit(2)
    from .phone_surface import SafeLog
    from .messenger import POLL_WAIT, failure
    for handler in logging.getLogger().handlers:
        handler.addFilter(QuietSDK())
        handler.addFilter(SafeLog(config.bot_token))
    if config.kind == 'discord':
        import aiohttp
        import discord
        from .discord_transport import build_client
        client = build_client(config)
        contact = getattr(client, 'contact', None)
        try:
            client.run(config.bot_token, log_handler=None)
        except discord.LoginFailure as exc:
            failure('Discord service', exc)
            finish_failure('Discord', contact, rejected=True)
        except discord.ConnectionClosed as exc:
            failure('Discord service', exc)
            finish_failure('Discord', contact, rejected=exc.code == 4004)
        except discord.HTTPException as exc:
            failure('Discord service', exc)
            finish_failure('Discord', contact, rejected=exc.status == 401, unreachable=exc.status != 401)
        except (aiohttp.ClientError, OSError, asyncio.TimeoutError, discord.GatewayNotFound) as exc:
            failure('Discord service', exc)
            finish_failure('Discord', contact, unreachable=True)
        if contact is not None and contact.rejected:
            finish_failure('Discord', contact, rejected=True)
        return
    from telegram.error import InvalidToken, NetworkError, TelegramError
    app = build_app(config)
    contact = app.bot_data.get('contact') if getattr(config, 'channel_directory', None) is not None else None
    try:
        app.run_polling(bootstrap_retries=0, timeout=POLL_WAIT)
    except InvalidToken as exc:
        failure('Telegram service', exc)
        finish_failure('Telegram', contact, rejected=True)
    except (NetworkError, OSError, asyncio.TimeoutError) as exc:
        failure('Telegram service', exc)
        finish_failure('Telegram', contact, unreachable=True)
    except TelegramError as exc:
        failure('Telegram service', exc)
        finish_failure('Telegram', contact)
    if contact is not None and contact.rejected:
        finish_failure('Telegram', contact, rejected=True)


if __name__ == "__main__":
    main()
