"""Discord DM adapter."""
import asyncio
import logging
import os
import re
from secrets import token_hex
from types import SimpleNamespace as NS

import discord
import aiohttp

from .channel_state import ChannelState
from .gateway_client import GatewayError
from .phone_cards import describe as card_text
from .session_map import SessionMap
from .link_health import Contact, maintenance
from .phone_surface import Gateway, Announcer, SafeLog, build_phone_handlers, error_text, POLL_SECONDS
from .phone_surface import build_handlers, COMMANDS
from .render import chunk_text
from .messenger import CALL_SECONDS, cosmetic, failure, retry, retry_delay

# Only a known command is a command. Anything else that happens to start with
# ! or / is ordinary text for Bob. A phone keyboard may capitalise the word.
COMMAND = re.compile(r'[!/](' + '|'.join(COMMANDS) + r')(?=\s|$)', re.IGNORECASE)


class DiscordGateway(Gateway):
    approval_note = 'This turn is waiting for approval; use the commands on its card if enabled, or decide in the app.'


def parts(text):
    # Leave space for numbering; use the common fence-aware renderer.
    text = text or '(no response)'
    if len(text)<=2000:
        return [text]
    chunks = chunk_text(text, limit=1950)
    return [('('+str(i+1)+'/'+str(len(chunks))+')\n' if len(chunks)>1 else '')+part
            for i,part in enumerate(chunks)]


class Sent:
    def __init__(self, message, room):
        self.message, self.room = message, room
        self.message_id = message.id

    async def edit_text(self, text, **kwargs):
        chunks = parts(text)
        await self.message.edit(content=chunks[0], allowed_mentions=discord.AllowedMentions.none(), **kwargs)
        for part in chunks[1:]:
            await self.room.send(part, allowed_mentions=discord.AllowedMentions.none(), silent=True)
        return self


class Message:
    part_limit = 1950

    def __init__(self, raw, room):
        self.text, self.room = raw.content, room

    async def reply_text(self, text, **kwargs):
        first = None
        for part in parts(text):
            sent = await self.room.send(part, allowed_mentions=discord.AllowedMentions.none(),
                                        silent=kwargs.get('disable_notification', False))
            if first is None: first = sent
        return Sent(first, self.room)


async def reserve_reply(message, *, silent=False, text='Bob reply pending. If this line remains, check the conversation in the app.', **retry_options):
    # discord.py adds enforce_nonce for an explicit nonce. The answer itself
    # is only written by ID, so it stays safe outside the nonce retention window.
    nonce = token_hex(10)
    async def send():
        return Sent(await message.room.send(text, nonce=nonce, silent=silent,
            allowed_mentions=discord.AllowedMentions.none()), message.room)
    return await retry('Discord reserve message', send, **retry_options)


async def preview_reply(message, text, *, silent=False):
    sent = await message.reply_text('Working…', disable_notification=silent)
    await cosmetic('Discord preview edit', lambda: sent.edit_text(text))
    return sent


async def final_reply(message, text, *, silent=False):
    sent = await reserve_reply(message, silent=silent)
    return await retry('Discord final edit', lambda: sent.edit_text(text))


def turn_handlers(**kwargs):
    return build_handlers(**kwargs, message_limit=2000, final_limit=1950,
                          edit_interval=1.3, typing_interval=8.0,
                          conversation_label='Discord chat', preview=preview_reply, final_reply=final_reply)


class Transport:
    """Injectable client boundary; tests use real handlers and a fake Discord client."""
    def __init__(self, client, config, state, sessions, gateway, *, batch_delay=.6):
        self.client, self.state, self.sessions = client, state, sessions
        self.rooms = {}
        self.handlers = build_phone_handlers(config, state, sessions, gateway,
            batch_delay=batch_delay, turn_builder=turn_handlers, prefix='!', kind='discord', buttons=False)
        self.announcer = Announcer(state, gateway, self.send, config.approvals,
                                  prefix='!', part_limit=1900, buttons=False)
        state.report_reply_failures = self.announcer.reply_failures

    async def on_message(self, raw):
        # Ignore guilds, group DMs, webhooks and bots, before pairing or sending.
        if (raw.author.bot or raw.guild is not None
                or not isinstance(raw.channel, discord.DMChannel)):
            return
        async def typing(action):
            await raw.channel.typing()
        room = NS(id=raw.author.id, type='private', send_action=typing)
        message = Message(raw, raw.channel)
        update = NS(effective_user=NS(id=raw.author.id), effective_chat=room,
                    effective_message=message, message=message, update_id=None)
        context = NS(bot=self)
        command = COMMAND.match(raw.content)
        if command:
            message.text = '!' + command.group(1).lower() + raw.content[command.end():]
            await self.handlers.command(update, context)
        elif raw.content:
            await self.handlers.text(update, context)
        else:
            await self.handlers.media(update, context)

    async def on_interaction(self, interaction):
        custom_id = (interaction.data or {}).get('custom_id', '')
        if (interaction.type != discord.InteractionType.component or interaction.guild_id is not None
                or not isinstance(custom_id, str) or not custom_id.startswith('act:')
                or not self.state.is_allowed(interaction.user.id)):
            return
        await interaction.response.defer(thinking=True, ephemeral=True)
        try:
            item, text = await self.handlers.callback_decide(interaction.user.id, custom_id[4:])
        except GatewayError as exc:
            text = error_text(exc)
        except ValueError:
            text = 'This selection expired. Use !status to read the current cards.'
        else:
            await cosmetic('Discord decision edit', lambda: self.edit_message_text(chat_id=interaction.user.id,
                message_id=interaction.message.id, text=card_text(item, prefix='!'), reply_markup=None))
        await interaction.followup.send(text, ephemeral=True, allowed_mentions=discord.AllowedMentions.none())

    async def dm(self, recipient):
        # One lookup per account for the life of the service, not one per announcement.
        room = self.rooms.get(recipient)
        if room is None:
            user = self.client.get_user(recipient) or await self.client.fetch_user(recipient)
            room = self.rooms[recipient] = user.dm_channel or await user.create_dm()
        return room

    async def edit_message_text(self, *, chat_id, message_id, text, **kwargs):
        if not self.state.is_allowed(chat_id): return
        room = await self.dm(chat_id)
        # IDs are persisted; no history or privileged message-content intent.
        view = {'view': None} if 'reply_markup' in kwargs else {}
        return await Sent(room.get_partial_message(message_id), room).edit_text(text, **view)

    async def send(self, recipient, text, presentation):
        if not self.state.is_allowed(recipient): return
        window = {'window': 0} if presentation.get('notice') else {}
        if presentation.get('edit_message_id') is not None:
            return await retry('Discord announcement edit', lambda: self.edit_message_text(
                chat_id=recipient, message_id=presentation['edit_message_id'], text=text, reply_markup=None), **window)
        room = await retry('Discord open announcement DM', lambda: self.dm(recipient), **window)
        sent = await reserve_reply(Message(NS(content=''), room), silent=presentation.get('silent', False),
            text='Bob update pending. If this line remains, check the app.', **window)
        if remember := presentation.get('remember_message'):
            remember(sent.message_id)
        buttons = presentation.get('buttons') or []
        view = {}
        if buttons:
            # On reconnect the shared callback tokens still resolve in ChannelState.
            components = discord.ui.View(timeout=None)
            for label, custom_id in buttons:
                components.add_item(discord.ui.Button(label=label, custom_id=custom_id))
            view['view'] = components
        await retry('Discord announcement edit', lambda: sent.edit_text(text, **view), **window)
        return sent


def intents():
    value = discord.Intents.none()
    value.dm_messages = True
    return value


def build_client(config):
    os.environ['BOB_CHANNEL_BEARER_FILE'] = str(config.channel_directory/'bearer')
    for handler in logging.getLogger().handlers:
        handler.addFilter(SafeLog(config.bot_token))
    state = ChannelState(config.channel_directory/'state')
    sessions = SessionMap(config.channel_directory/'state/sessions.db')

    contact = Contact(config.channel_directory/'state')

    class Client(discord.Client):
        def __init__(self, **kwargs):
            super().__init__(**kwargs)
            self.contact = contact
            self.logging_in = True
            # Observe REST refusal too: event handlers may otherwise swallow it.
            request = self.http.request
            timeout = aiohttp.ClientTimeout(total=CALL_SECONDS, connect=CALL_SECONDS,
                sock_connect=CALL_SECONDS, sock_read=CALL_SECONDS)

            async def checked_request(*args, **kwargs):
                kwargs['timeout'] = timeout
                async def call():
                    return await request(*args, **kwargs)
                try:
                    if self.logging_in:
                        return await retry('Discord startup REST', call, window=None)
                    return await call()
                except discord.HTTPException as exc:
                    if exc.status == 401:
                        contact.set('token_rejected')
                        # A REST request may be running inside announcements;
                        # close from a separate task so it never awaits itself.
                        # Held on the client: the loop keeps only a weak reference to a task.
                        if not self.logging_in:
                            self.closing = asyncio.create_task(self.close())
                            raise discord.LoginFailure('Discord rejected the bot token.') from None
                    raise
            self.http.request = checked_request

            ws_connect = self.http.ws_connect
            async def checked_connect(*args, **kwargs):
                try:
                    async with asyncio.timeout(CALL_SECONDS):
                        return await ws_connect(*args, **kwargs)
                except Exception as exc:
                    failure('Discord WebSocket upgrade', exc)
                    raise
            self.http.ws_connect = checked_connect

        def dispatch(self, event, /, *args, **kwargs):
            # SDK dispatch is synchronous: no late scheduled on_ready handler
            # can overwrite a disconnect that happened immediately afterwards.
            if event in {'ready', 'resumed'}:
                self.logging_in = False
                contact.set('online')
            elif event == 'disconnect':
                contact.set('connecting')
            return super().dispatch(event, *args, **kwargs)

        async def connect(self, *, reconnect=True):
            async def connect_once():
                try:
                    return await super(Client, self).connect(reconnect=reconnect)
                except AttributeError as exc:
                    # discord.py 2.7.1 attempts RESUME after an initial failure,
                    # before it has assigned self.ws. Retry the original fault.
                    original = exc.__context__
                    if self.ws is None and reconnect and (retry_delay(original) is not None
                            or isinstance(original, discord.ConnectionClosed) and original.code == 1000):
                        if isinstance(original, discord.ConnectionClosed):
                            failure('Discord initial WebSocket', original)
                            raise aiohttp.ServerDisconnectedError() from None
                        raise original from None
                    raise

            try:
                if not reconnect:
                    return await connect_once()
                return await retry('Discord connection', connect_once, window=None)
            except discord.ConnectionClosed as exc:
                if exc.code == 4004:
                    contact.set('token_rejected')
                raise

        async def setup_hook(self):
            self.logging_in = False
            self.maintenance = asyncio.create_task(maintenance(state, contact))
            self.transport = Transport(self, config, state, sessions, DiscordGateway(config, state))
            for recipient in state.accounts():
                conversation = sessions.conversation_for(recipient)
                if conversation: state.subscribe(recipient, conversation)

            async def announce():
                await self.wait_until_ready()
                while not self.is_closed():
                    try:
                        await self.transport.announcer.poll_once()
                    except asyncio.CancelledError:
                        return
                    except Exception as exc:
                        self.transport.announcer.recovering = True
                        failure('Discord channel announcements', exc)
                    await asyncio.sleep(POLL_SECONDS)
            self.announcements = asyncio.create_task(announce())

        async def on_message(self, message):
            try:
                await self.transport.on_message(message)
            except Exception as exc:
                failure('Discord message', exc)

        async def on_interaction(self, interaction):
            try:
                await self.transport.on_interaction(interaction)
            except Exception as exc:
                failure('Discord component', exc)

        async def close(self):
            if getattr(self, 'maintenance', None):
                self.maintenance.cancel()
                await asyncio.gather(self.maintenance, return_exceptions=True)
                self.maintenance = None
            if not contact.rejected:
                contact.set('stopped')
            if getattr(self, 'announcements', None):
                self.announcements.cancel()
                await asyncio.gather(self.announcements, return_exceptions=True)
                self.announcements = None
            await super().close()
            if not getattr(self, 'state_closed', False):
                sessions.close()
                state.close()
                self.state_closed = True

    return Client(intents=intents(), allowed_mentions=discord.AllowedMentions.none(),
                  max_ratelimit_timeout=CALL_SECONDS)
