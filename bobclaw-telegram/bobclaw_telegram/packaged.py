"""Telegram SDK adapter for the shared packaged phone surface."""
import asyncio
import logging
import os
from . import gateway_client
from .phone_cards import describe as card_text
from .bot import _edit_md, build_handlers
from .channel_state import ChannelState
from .session_map import SessionMap
from .link_health import Contact, maintenance
from .telegram_health import ContactBot
from .messenger import cosmetic, failure, retry
from .command_catalog import CATALOG
from .phone_surface import (Gateway, Announcer, SafeLog, HELP, POLL_SECONDS, COMMANDS,
    Unlimited, PairedConfig, CardChoice, choose, error_text, result_text,
    reply_parts, announcement_key)
from .phone_surface import build_phone_handlers as _build_phone_handlers


async def edit_confirmed(action):
    from telegram.error import BadRequest
    try:
        return await action()
    except BadRequest as exc:
        if not str(exc).lower().startswith('message is not modified'):
            raise


async def preview_reply(message, text, *, silent=False):
    sent = await message.reply_text('Working…', disable_notification=silent)
    await cosmetic('Telegram preview edit', lambda: _edit_md(sent, text))
    return sent


async def final_reply(message, text, *, silent=False):
    sent = await retry('Telegram reserve reply', lambda: message.reply_text(
        'Bob reply pending. If this line remains, check the conversation in the app.',
        disable_notification=silent))
    return await retry('Telegram final edit', lambda: _edit_md(sent, text))


def telegram_turns(**kwargs):
    return build_handlers(**kwargs, preview=preview_reply, final_reply=final_reply)


async def configure_menu(bot):
    from telegram import BotCommand

    menu = [BotCommand(command.name, command.description) for command in CATALOG if command.phone]

    async def sync_menu():
        if list(await bot.get_my_commands()) != menu:
            await bot.set_my_commands(menu)

    await retry('Telegram command menu', sync_menu, window=None)


def build_phone_handlers(config, state, sessions, gateway, *, batch_delay=.6):
    from telegram import InlineKeyboardButton, InlineKeyboardMarkup

    async def show_choices(message, text, buttons, callback='pref:'):
        # Telegram keyboards max out at 100 buttons. The numbered text menu
        # and typed names still work for catalogs larger than one keyboard.
        for offset in range(0, len(buttons), 100):
            batch = buttons[offset:offset + 100]
            markup = InlineKeyboardMarkup([[InlineKeyboardButton(label, callback_data=callback + token)
                for label, token in batch[i:i + 4]] for i in range(0, len(batch), 4)])
            await message.reply_text(text, reply_markup=markup)

    async def show_command_choices(message, text, buttons):
        await show_choices(message, text, buttons, 'cmd:')

    handlers = _build_phone_handlers(config, state, sessions, gateway,
        batch_delay=batch_delay, turn_builder=telegram_turns, show_choices=show_choices,
        show_command_choices=show_command_choices)

    async def callback(update, context):
        query = update.callback_query
        # CallbackQuery has no update.message. Recheck numeric sender and DM,
        # independent of what keyboard is visible or who saw an old message.
        if (not query or not state.is_allowed(update.effective_user.id)
                or update.effective_chat.type != 'private' or update.effective_chat.id != update.effective_user.id):
            if query:
                await query.answer('This account is not paired.')
            return
        if (query.data or '').startswith('cmd:'):
            try:
                await query.answer()
                await handlers.callback_command(update, query.data[4:])
            except gateway_client.GatewayError as exc:
                failure('Telegram command callback', exc)
                await update.effective_message.reply_text(error_text(exc))
            except ValueError:
                await update.effective_message.reply_text('This selection expired. Open the current command menu.')
            except Exception as exc:
                failure('Telegram command callback', exc)
                await update.effective_message.reply_text('That command could not be completed.')
            return
        if (query.data or '').startswith('pref:'):
            try:
                result = await handlers.callback_preference(update.effective_user.id, query.data[5:])
                await query.answer(result[:180])
            except gateway_client.GatewayError as exc:
                failure('Telegram preference callback', exc)
                await query.answer(error_text(exc)[:180])
            except ValueError:
                await query.answer('This selection expired. Open the current model or effort menu.')
            return
        if config.approvals != 'decide':
            await query.answer('Decide this in the app.')
            return
        try:
            if not query.data.startswith('act:'):
                raise ValueError()
            item,text=await handlers.callback_decide(update.effective_user.id,query.data[4:])
            await query.answer(text[:180])
            try:
                rendered = card_text(item)
                if item['kind'] != 'pc':
                    rendered += '\n\n'+text
                await query.edit_message_text(rendered[-4000:],reply_markup=None)
            except Exception as exc:
                failure('Telegram decision edit', exc)
                if getattr(query,'message',None):
                    await query.message.reply_text(text[:4000])
        except gateway_client.GatewayError as exc:
            failure('Telegram decision Gateway', exc)
            await query.answer(error_text(exc)[:180])
        except Exception as exc:
            failure('Telegram decision callback', exc)
            await query.answer('This item was decided, changed or expired; check the app for its current state.')

    handlers.callback = callback
    return handlers

def build_app(config):
    from telegram import InlineKeyboardButton, InlineKeyboardMarkup
    from telegram.ext import ApplicationBuilder, CallbackQueryHandler, MessageHandler, filters
    os.environ['BOB_CHANNEL_BEARER_FILE'] = str(config.channel_directory / 'bearer')
    for handler in logging.getLogger().handlers:
        handler.addFilter(SafeLog(config.bot_token))
    state = ChannelState(config.channel_directory / 'state')
    sessions = SessionMap(config.channel_directory / 'state/sessions.db')
    gateway = Gateway(config, state)
    handlers = build_phone_handlers(config, state, sessions, gateway)
    for recipient in state.accounts():
        conversation=sessions.conversation_for(recipient)
        if conversation: state.subscribe(recipient,conversation)
    relay = {}
    contact = Contact(config.channel_directory / 'state')

    async def start(app):
        # Menu registration is independent of polling and cannot block startup.
        relay['menu'] = asyncio.create_task(configure_menu(app.bot))
        relay['maintenance'] = asyncio.create_task(maintenance(state))
        async def watch_rejection():
            while True:
                if contact.rejected and app.running:
                    app.stop_running()
                    return
                await asyncio.sleep(.1)
        relay['health'] = asyncio.create_task(watch_rejection())
        async def send(recipient, text, presentation):
            if not state.is_allowed(recipient): return
            window = {'window': 0} if presentation.get('notice') else {}
            buttons=presentation.get('buttons',[]) if isinstance(presentation,dict) else []
            markup=InlineKeyboardMarkup([[InlineKeyboardButton(label,callback_data=token)] for label,token in buttons]) if buttons else None
            if isinstance(presentation,dict) and presentation.get('edit_message_id') is not None:
                return await retry('Telegram announcement edit', lambda: edit_confirmed(
                    lambda: app.bot.edit_message_text(chat_id=recipient, message_id=presentation['edit_message_id'],
                        text=text, reply_markup=markup)), **window)
            sent = await retry('Telegram reserve announcement', lambda: app.bot.send_message(
                chat_id=recipient, text='Bob update pending. If this line remains, check the app.',
                disable_notification=presentation.get('silent', False)), **window)
            if remember := presentation.get('remember_message'):
                remember(sent.message_id)
            await retry('Telegram announcement edit', lambda: edit_confirmed(
                lambda: sent.edit_text(text, reply_markup=markup)), **window)
            return sent
        announcer = Announcer(state, gateway, send, config.approvals)
        state.report_reply_failures = announcer.reply_failures
        async def loop():
            while not app.running:
                await asyncio.sleep(.1)
            while True:
                try:
                    await announcer.poll_once()
                except asyncio.CancelledError:
                    return
                except Exception as exc:
                    announcer.recovering=True
                    failure('Telegram channel announcements', exc)
                await asyncio.sleep(POLL_SECONDS)
        relay['task'] = asyncio.create_task(loop())

    async def shutdown(app):
        for name in ('maintenance', 'health', 'menu'):
            if relay.get(name):
                relay[name].cancel()
                await asyncio.gather(relay[name], return_exceptions=True)
        if not contact.rejected:
            contact.set('stopped')
        if relay.get('task'):
            relay['task'].cancel()
            await asyncio.gather(relay['task'], return_exceptions=True)
        sessions.close()
        state.close()

    app = ApplicationBuilder().bot(ContactBot(config.bot_token, contact)).post_init(start).post_shutdown(shutdown).build()
    app.bot_data['contact'] = contact
    app.add_handler(CallbackQueryHandler(handlers.callback))
    app.add_handler(MessageHandler(filters.COMMAND, handlers.command))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handlers.text))
    app.add_handler(MessageHandler(~filters.TEXT, handlers.media))
    async def error(update, context):
        from telegram.error import InvalidToken
        if isinstance(context.error, InvalidToken):
            contact.set('token_rejected')
            app.stop_running()
            return
        failure('Telegram update', context.error)
    app.add_error_handler(error)
    return app
