"""Shared phone surface: pairing, commands, turns, decisions and announcements.

Adapters provide message reply/edit and typing methods; no platform SDK here.
"""
from __future__ import annotations
import asyncio
import errno
import logging
import time
from collections.abc import Callable
from types import SimpleNamespace
from .ratelimit import RateLimiter
from .render import EditThrottle, chunk_text
from .session_map import SessionMap
from .messenger import cosmetic, failure, progress_edit_reason, retry

log = logging.getLogger(__name__)
BATCH_DELAY = 0.6
TYPING_COOLDOWN = 4.0
GROUP_REFUSAL = "I only chat in DMs right now — message me directly."
NO_CONVERSATION_REPLY = "No conversation yet — send me a message first."
STOPPED_REPLY = "Stopped."
NOTHING_TO_STOP_REPLY = "Nothing is generating right now."
RESTART_REPLY = 'Bob is restarting or unreachable; check the app and runtime, then try again.'

def _user_id(update):
    user = getattr(update, 'effective_user', None)
    return user.id if user else None

def _chat(update):
    return getattr(update, 'effective_chat', None) or getattr(update.message, 'chat', None)

def _is_dm(update):
    return getattr(_chat(update), 'type', None) == 'private'

async def _refuse(update):
    log.warning('refused channel account')
    if update.message:
        await update.message.reply_text('not authorized')

async def plain_reply(message, text, *, silent=False):
    return await message.reply_text(text, **({'disable_notification':True} if silent else {}))

async def plain_edit(message, text):
    return await message.edit_text(text)


def turn_error(exc):
    if getattr(exc, 'code', None) in {'stream_closed', 'core_restarting', 'gateway_restarting'}:
        return RESTART_REPLY
    cause = exc.os_error if isinstance(exc, aiohttp.ClientConnectorError) else exc
    if isinstance(cause, ConnectionRefusedError) or getattr(cause, 'errno', None) in {errno.ECONNREFUSED, 10061}:
        return RESTART_REPLY
    if getattr(exc, 'code', None) == 'invalid_pin':
        return str(exc)
    return 'Bob could not finish this request. Check the conversation in the app, then try again.'


class MessageBatcher:
    """Debounce rapid messages per chat into ONE turn.

    Each message (re)arms a *delay*-second timer; when it fires without a
    newer message, all buffered texts are joined with newline and flushed
    once. Synchronous ``add`` — the flush runs as an asyncio task.
    """

    def __init__(self, delay: float = BATCH_DELAY) -> None:
        self.delay = delay
        self._pending: dict[int, list[str]] = {}
        self._tasks: dict[int, asyncio.Task] = {}
        self._callbacks: dict[int, Callable] = {}
        self._update_ids: dict[int, list[int]] = {}

    def add(self, chat_id: int, text: str, on_flush: Callable, update_id=None) -> None:
        self._pending.setdefault(chat_id, []).append(text)
        if update_id is not None:
            self._update_ids.setdefault(chat_id, []).append(update_id)
        self._callbacks[chat_id] = on_flush
        task = self._tasks.get(chat_id)
        if task is not None and not task.done():
            task.cancel()
        self._tasks[chat_id] = asyncio.ensure_future(self._flush_later(chat_id))

    async def _flush_later(self, chat_id: int) -> None:
        try:
            await asyncio.sleep(self.delay)
        except asyncio.CancelledError:
            return  # re-armed by a newer message
        texts = self._pending.pop(chat_id, [])
        on_flush = self._callbacks.pop(chat_id, None)
        update_ids = self._update_ids.pop(chat_id, [])
        self._tasks.pop(chat_id, None)
        if texts and on_flush is not None:
            await on_flush(chat_id, "\n".join(texts), update_ids)


# ── serial turn delivery ─────────────────────────────────────────────────

_TURN_LOCKS: dict[int, asyncio.Lock] = {}


def _turn_lock(chat_id: int) -> asyncio.Lock:
    """One in-flight turn per chat — a second flush while a turn is parked (e.g. on
    a core approval wait) waits its turn instead of racing the stream (audit 3A)."""
    return _TURN_LOCKS.setdefault(chat_id, asyncio.Lock())

# ── typing indicator ──────────────────────────────────────────────────────

async def _typing_loop(update, stop: asyncio.Event, interval: float, active=None) -> None:
    """Send the typing action immediately, then at most once per *interval*."""
    chat = _chat(update)
    while not stop.is_set():
        if active is None or active():
            await cosmetic('Typing indicator', lambda: chat.send_action("typing"))
        try:
            await asyncio.wait_for(stop.wait(), timeout=interval)
        except asyncio.TimeoutError:
            pass


# ── handlers ──────────────────────────────────────────────────────────────

def build_handlers(
    *,
    config,
    sessions: SessionMap,
    gateway,
    limiter: RateLimiter | None = None,
    batch_delay: float = BATCH_DELAY,
    edit_interval: float = 0.8,
    typing_interval: float = TYPING_COOLDOWN,
    clock: Callable[[], float] = time.monotonic,
    reply=None, edit=None, preview=None, final_reply=None, message_limit=4096, final_limit=3800,
    conversation_label='Conversation', approval_note='This turn is waiting for approval; decide in the app.',
) -> SimpleNamespace:
    """Build the gated Task-2/Task-3 handlers.

    *gateway* is any object with ``create_conversation(title) -> str``,
    ``stream_turn(conversation_id, content, on_approval=None) ->
    AsyncIterator[str]``, and ``stop_turn(conversation_id) -> bool`` (see
    ``GatewayAdapter``); tests inject a fake. *limiter* is the per-chat turn
    rate limiter (Task 3); defaults to the standard 10/min + 200/day caps.
    """
    reply = reply or plain_reply
    edit = edit or plain_edit
    preview = preview or reply
    final_reply = final_reply or reply
    batcher = MessageBatcher(delay=batch_delay)
    limiter = limiter or RateLimiter()

    async def ping(update, context) -> None:
        if not config.is_allowed(_user_id(update)):
            await _refuse(update)
            return
        await update.message.reply_text("pong")

    async def stop(update, context) -> None:
        if not config.is_allowed(_user_id(update)):
            await _refuse(update)
            return
        if not _is_dm(update):
            await update.message.reply_text(GROUP_REFUSAL)
            return
        chat_id = _chat(update).id
        conversation_id = sessions.conversation_for(chat_id)
        if conversation_id is None:
            await update.message.reply_text(NO_CONVERSATION_REPLY)
            return
        stopped = await gateway.stop_turn(conversation_id)
        await update.message.reply_text(STOPPED_REPLY if stopped else NOTHING_TO_STOP_REPLY)

    async def text(update, context) -> None:
        if not config.is_allowed(_user_id(update)):
            await _refuse(update)
            return
        if not _is_dm(update):
            log.info("refused group message from user id=%r", _user_id(update))
            await update.message.reply_text(GROUP_REFUSAL)
            return
        update_id = getattr(update, "update_id", None)
        if update_id is not None and sessions.is_replay(update_id):
            log.info("skipping replayed update_id=%r", update_id)
            return
        # NOTE: the watermark is advanced only after the turn actually reaches the
        # gateway (in flush below) — marking at receipt would silently DROP the
        # message on a mid-window restart, which is worse than replaying it
        # (audit 3A task-2).
        body = (getattr(update.message, "text", None) or "")
        if not body.strip():
            return

        if _turn_lock(_chat(update).id).locked():
            await cosmetic('Queued turn notice', lambda: update.message.reply_text(
                "Your message is queued for the next turn.", disable_notification=True))

        async def flush(chat_id: int, joined: str, update_ids: list, _update=update) -> None:
            async with _turn_lock(chat_id):  # one in-flight turn per chat (audit 3A)
                try:
                    await _run_turn(_update, chat_id, joined)
                except Exception as exc:
                    failure('Phone turn setup', exc)
                    await cosmetic('Phone turn setup receipt',
                        lambda: _update.message.reply_text(turn_error(exc)))
            for uid in update_ids:
                sessions.mark_processed(uid)

        batcher.add(_chat(update).id, body, flush, update_id=update_id)

    async def resend(update, content, conversation_id):
        chat_id = _chat(update).id
        update_id = getattr(update, 'update_id', None)
        async with _turn_lock(chat_id):
            if update_id is not None and sessions.is_replay(update_id):
                return
            await _run_turn(update, chat_id, content, conversation_id)
            if update_id is not None:
                sessions.mark_processed(update_id)

    async def _run_turn(update, chat_id: int, content: str, conversation_id=None) -> None:
        # Pairing may have been removed while this debounced turn was queued.
        if not config.is_allowed(_user_id(update)):
            return
        turn_gateway = gateway.for_chat(chat_id) if hasattr(gateway, 'for_chat') else gateway
        refusal = limiter.check(chat_id)
        if refusal is not None:
            log.info("rate-limited chat %s", chat_id)
            await update.message.reply_text(refusal)
            return
        conversation_id = conversation_id or sessions.conversation_for(chat_id)
        if conversation_id is None:
            conversation_id = sessions.ensure_conversation(
                chat_id, await turn_gateway.create_conversation(f"{conversation_label} {chat_id}")
            )
            log.info("chat %s -> new conversation %s", chat_id, conversation_id)

        progress_msg = progress_task = None
        waiting_text = pending_progress = last_sent = last_attempt = None
        refused = set()
        started = clock()

        async def show_progress(text):
            nonlocal progress_msg, last_sent, last_attempt
            if hasattr(turn_gateway, 'has_pending_reply_failure') and turn_gateway.has_pending_reply_failure():
                return
            if text in (last_sent, last_attempt):
                return
            if progress_msg is None:
                progress_msg = await cosmetic('Phone progress send',
                    lambda: update.message.reply_text(text, disable_notification=True))
                if progress_msg is not None:
                    last_sent = text
            else:
                last_attempt = text
                try:
                    await progress_msg.edit_text(text)
                    last_sent = text
                except Exception as exc:
                    reason = progress_edit_reason(exc)
                    if reason == 'unchanged':
                        last_sent = text
                    elif reason not in refused:
                        refused.add(reason)
                        failure('Phone progress edit', exc, quiet=True, reason=reason)

        async def deliver_progress():
            nonlocal pending_progress
            while pending_progress is not None:
                text, pending_progress = pending_progress, None
                await show_progress(text)

        def progress(text):
            nonlocal progress_task, pending_progress
            pending_progress = text
            if progress_task is None or progress_task.done():
                progress_task = asyncio.create_task(deliver_progress())

        async def _note_approval(frame: dict) -> None:
            nonlocal waiting_text
            label = frame.get('action')
            waiting_text = getattr(turn_gateway, 'approval_note', approval_note)
            if isinstance(label, str) and label != 'task_approval':
                waiting_text += ' ' + label.replace('_', ' ')[:150] + '.'
            progress(waiting_text)
            await progress_task

        async def event(frame):
            nonlocal waiting_text
            kind = frame.get('type')
            if kind == 'queued':
                await cosmetic('Queued turn notice', lambda: update.message.reply_text(
                    frame['message'], disable_notification=True))
                return
            if kind == 'builder_wait':
                if frame.get('waiting'):
                    if frame.get('wait_kind') == 'pc':
                        phase = {'native_claim': 'Waiting for the Windows app to pick up the PC request',
                                 'running': 'Waiting for the Windows app to finish the PC request'}.get(
                                     frame.get('phase'), 'Waiting for your approval of the PC request')
                        waiting_text = phase + ' — ' + frame['summary'] + '.'
                    else:
                        waiting_text = 'Waiting for your approval of the Builder request.'
                    progress(waiting_text)
                elif waiting_text is not None:
                    waiting_text = None
                    progress('Continuing the turn.')
            elif kind == 'question':
                waiting_text = 'Waiting for your answer to a question.'
                progress(waiting_text)
            elif kind == 'tool_activity' and waiting_text is None:
                progress('Working: '+str(frame.get('summary') or frame.get('tool') or frame.get('status') or 'tool in progress')[:800])

        async def working():
            while True:
                await asyncio.sleep(120)
                if waiting_text is None:
                    progress('Working, '+str(max(1,int((clock()-started)/60)))+' min.')

        stop_typing = asyncio.Event()
        typing_task = asyncio.ensure_future(
            _typing_loop(update, stop_typing, typing_interval, active=lambda: waiting_text is None)
        )
        await asyncio.sleep(0)  # let the first typing ping fire before streaming
        work_task=asyncio.create_task(working())
        acc = ""
        streamed_msg = None
        preview_attempted = False
        preview_task = None
        throttle = EditThrottle(edit_interval)
        stream_failed = False

        async def show_preview(text):
            nonlocal streamed_msg, preview_attempted
            if not preview_attempted:
                preview_attempted = True
                if hasattr(turn_gateway, 'report_reply_failures'):
                    await cosmetic('Phone undelivered reply notice before preview', turn_gateway.report_reply_failures)
                streamed_msg = await cosmetic('Phone streaming send', lambda: preview(
                    update.message, text, silent=getattr(turn_gateway, 'notify_final', False)))
            elif streamed_msg is not None:
                await cosmetic('Phone streaming edit', lambda: edit(streamed_msg, text))

        try:
            async for chunk in turn_gateway.stream_turn(
                conversation_id, content, on_approval=_note_approval,
                **({"on_event":event} if getattr(turn_gateway,"stream_events",False) else {})
            ):
                if waiting_text is not None:
                    waiting_text = None
                    progress('Continuing the turn.')
                acc += chunk
                # Edit-in-place only while the reply fits one message; the
                # final send chunk_text()s anything longer.
                if (len(acc) <= message_limit and (preview_task is None or preview_task.done())
                        and throttle.due(clock())):
                    preview_task = asyncio.create_task(show_preview(acc))
        except Exception as exc:
            stream_failed = True
            failure('Bob chat stream', exc)
            if not acc.strip():
                acc = turn_error(exc)
        finally:
            stop_typing.set()
            tasks = [task for task in (work_task, typing_task, progress_task) if task is not None]
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

        try:
            if preview_task is not None:
                await preview_task
            if hasattr(turn_gateway, 'report_reply_failures'):
                await cosmetic('Phone undelivered reply notice before final', turn_gateway.report_reply_failures)
            await _deliver_final(update.message, streamed_msg, acc, final_reply, edit, final_limit)
            # A displayed failure is delivered too. The journal must not send it again.
            if (not stream_failed or getattr(turn_gateway, 'completed_ids', None)) and hasattr(turn_gateway,'delivered'):
                turn_gateway.delivered(conversation_id)
            if not stream_failed and getattr(turn_gateway,'notify_final',False) and streamed_msg is not None and clock()-started > 20:
                await cosmetic('Phone reply completion notice', lambda: update.message.reply_text('Reply complete ↑'))
        except Exception:
            if not stream_failed and hasattr(turn_gateway, 'delivery_failed'):
                turn_gateway.delivery_failed(conversation_id)
        finally:
            if hasattr(turn_gateway,'ended'):
                turn_gateway.ended(conversation_id)

    return SimpleNamespace(ping=ping, stop=stop, text=text, resend=resend, batcher=batcher)


async def _deliver_final(message, streamed_msg, text: str, reply, edit, final_limit) -> None:
    """Final render: fence-aware chunks; first replaces the streamed message."""
    chunks = chunk_text(text,limit=final_limit) if text else ["(no response)"]
    if len(chunks)>1:
        chunks=['('+str(i+1)+'/'+str(len(chunks))+')\n'+part for i,part in enumerate(chunks)]
    first, rest = chunks[0], chunks[1:]
    if streamed_msg is not None:
        await retry('Phone final edit', lambda: edit(streamed_msg, first))
    else:
        await reply(message, first)
    for extra in rest:
        await reply(message, extra)




import asyncio
import logging
import os
import re
from uuid import UUID

import aiohttp

from . import gateway_client
from .channel_state import ChannelState, TEXT_ONLY_REPLY, UNPAIRED_REPLY
from .session_map import SessionMap
from .phone_cards import describe as card_text, actions, act, control, short, words
from .render import chunk_text
from .command_catalog import BY_NAME, CATALOG, help_text
from .preference_text import (CardChoice, EFFORT_UNSUPPORTED, agent_name, model_pin,
                              model_choice, effort_choice, model_summary, effort_summary)

HELP = help_text('phone')
POLL_SECONDS = 15


class Unlimited:
    def check(self, chat_id):
        return None


class PairedConfig:
    def __init__(self, state):
        self.state = state

    def is_allowed(self, identifier):
        return self.state.is_allowed(identifier)


class Gateway:
    stream_events = True
    notify_final = True
    approval_note = 'This turn is waiting for approval; use the announcement buttons if enabled, or decide in the app.'
    def __init__(self, config, state, chat=None):
        self.config, self.state, self.chat = config, state, chat
        self.completed_ids = []
        if not hasattr(state,"active_conversations"):
            state.active_conversations = set()

    def for_chat(self, chat):
        return type(self)(self.config, self.state, chat)

    async def request(self, method, path, body=None):
        token = await gateway_client.get_access_token(self.config.gateway)
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=30)) as session:
            async with session.request(method, gateway_client._base_url(self.config.gateway) + path,
                    json=body, headers={'Authorization': 'Bearer ' + token, **({'X-Bob-Channel-Account':str(self.chat)} if self.chat else {})}) as response:
                if response.status >= 400:
                    try:
                        payload = await response.json()
                    except (aiohttp.ContentTypeError, ValueError):
                        if path == '/commands/run' and response.status in (404, 405):
                            raise gateway_client.GatewayError('Command route unavailable.', 'command_route_missing') from None
                        raise
                    error = payload.get('error',{})
                    code = error.get('code','request_failed') if isinstance(error,dict) else str(error)
                    if path == '/commands/run' and response.status in (404, 405) and code != 'conversation_not_found':
                        raise gateway_client.GatewayError('Command route unavailable.', 'command_route_missing')
                    detail = error.get('detail') if isinstance(error,dict) else None
                    raise gateway_client.GatewayError(detail if isinstance(detail,str) else
                        ('Decide this in the app.' if code=='channel_not_allowed' else
                         'This item changed, expired or could not be decided; check its current state in the app.'), code)
                return await response.json()

    async def create_conversation(self, title):
        identifier = await gateway_client.create_conversation(self.config.gateway, title=title,
            face_id=self.state.face(self.chat))
        self.state.subscribe(self.chat,identifier)
        return identifier

    async def follow_pc_conversation(self, conversation):
        if any(recipient == self.chat and identifier == conversation
               for recipient, identifier, _, _ in self.state.subscriptions()):
            await self.events(conversation, 0, self.state.since(self.chat))

    async def preferences(self, conversation, change=None):
        from urllib.parse import urlencode
        face = urlencode({'face_id': self.state.face(self.chat)})
        path = '/conversations/' + str(UUID(conversation)) + '/preferences?' + face
        return await self.request('GET' if change is None else 'PATCH', path, change)

    async def waking(self, conversation, *, change=None, timer_id=None):
        path = '/conversations/' + str(UUID(conversation)) + '/waking'
        if timer_id is not None:
            return await self.request('DELETE', path + '/timers/' + str(UUID(timer_id)))
        if change is not None:
            return await self.request('POST', path, {'waking': change})
        return await self.request('GET', path)

    async def stream_turn(self, conversation_id, content, on_approval=None, on_event=None):
        self.state.subscribe(self.chat,conversation_id)
        # Register the owner-checked Postgres follow before this turn can write
        # a reply or question, even if the announcer has not polled yet.
        await self.events(conversation_id,0,self.state.since(self.chat))
        self.state.active_conversations.add(conversation_id)
        self.completed_ids = []
        async def event(frame):
            if frame.get('type') == 'message_complete' or (frame.get('type') == 'error' and frame.get('failure')):
                self.completed_ids = [frame.get('message_id'),*frame.get('pre_question_message_ids',[])]
            if on_event:
                await on_event(frame)
        async for chunk in gateway_client.stream_turn(self.config.gateway,conversation_id,content,
                face_id=self.state.face(self.chat),on_approval=on_approval,on_event=event,account_id=self.chat):
            yield chunk

    def delivered(self, conversation_id):
        for identifier in self.completed_ids:
            if identifier:
                self.state.delivered(self.chat,'source:reply:'+identifier)
        self.state.active_conversations.discard(conversation_id)

    def delivery_failed(self, conversation_id):
        if self.completed_ids:
            self.state.reply_failed(self.chat, conversation_id, self.completed_ids)

    def has_pending_reply_failure(self):
        return bool(self.state.reply_failures(self.chat))

    async def report_reply_failures(self):
        if report := getattr(self.state, 'report_reply_failures', None):
            await report(self.chat)

    def ended(self, conversation_id):
        self.state.active_conversations.discard(conversation_id)

    async def events(self, conversation, after, since, through=None):
        from urllib.parse import urlencode
        return await self.request('GET','/channel/events?'+urlencode({'conversation_id':conversation,'after':after,'since':since,**({'through':through} if through is not None else {})}))

    async def stop_turn(self, conversation_id):
        return await gateway_client.stop_turn(self.config.gateway, conversation_id)

    async def faces(self):
        payload = await self.request('GET', '/faces')
        return payload if isinstance(payload, list) else payload.get('items', payload.get('faces', []))

    async def waiting(self):
        return await self.request('GET', '/channel/waiting')

    async def decide(self, identifier, decision):
        identifier = str(UUID(identifier))
        return await self.request('POST', '/approvals/' + identifier + '/decide', {'decision': decision})


def build_phone_handlers(config, state, sessions, gateway, *, batch_delay=.6,
                         turn_builder=build_handlers, prefix='/', kind='telegram', buttons=True,
                         show_choices=None, show_command_choices=None):
    model_menus = {}
    wake_menus = {}

    def present(text):
        return command_text(text, prefix)

    async def say(message, text):
        return await message.reply_text(present(text))

    def describe(item):
        return card_text(item, prefix=prefix)
    chat = turn_builder(config=PairedConfig(state), sessions=sessions, gateway=gateway,
                          limiter=Unlimited(), batch_delay=batch_delay)

    async def gate(update):
        user, room = update.effective_user, update.effective_chat
        if not user or not room or room.type != 'private' or room.id != user.id:
            return False
        if state.is_allowed(user.id):
            return True
        body = (getattr(update.effective_message, 'text', None) or '').strip()
        if body.startswith(('/start ', '!start ') if prefix=='!' else ('/start ',)):
            body = body.split(' ', 1)[1]
        if state.redeem(user.id, body):
            await say(update.effective_message, 'Paired. Send plain text to talk to Bob. From now on I will tell you here when something needs you or finishes. ' + HELP)
        elif state.may_refuse(user.id):
            await say(update.effective_message, UNPAIRED_REPLY)
        return False

    async def edit_decided_card(context,recipient,item,result,action=None):
        message_id=state.card_message(recipient,item['id'])
        if message_id is not None and context is not None:
            try:
                text = (describe(item) if item['kind']=='pc' else
                        item['kind'].title()+' '+short(item['id'])+'\n'+result_text(result,action)[-3600:])
                await context.bot.edit_message_text(chat_id=recipient,message_id=message_id,text=text,reply_markup=None)
            except Exception as exc:
                failure('Phone decided card edit', exc)

    async def follow_item(recipient,item):
        if item['kind'] == 'pc':
            return  # The request must already belong to a followed conversation.
        origin=item.get('conversation_id') or item.get('data',{}).get('origin_conversation_id')
        if origin:
            state.subscribe(recipient,origin)
            client=gateway.for_chat(recipient)
            if hasattr(client,'events'):
                await client.events(origin,0,state.since(recipient))

    async def text(update, context):
        if await gate(update):
            await chat.text(update, context)

    async def preference(message, recipient, name, selection):
        conversation = sessions.conversation_for(recipient)
        if not conversation:
            await say(message, NO_CONVERSATION_REPLY)
            return
        client = gateway.for_chat(recipient)
        face = state.face(recipient)
        menu_key = (conversation, face)
        value = await client.preferences(conversation)
        if name == 'model':
            choices = value['choices']
            if not selection:
                model_menus[recipient] = (menu_key, choices)
            elif selection.casefold() == 'default':
                value = await client.preferences(conversation, {'model': None})
            else:
                shown = model_menus.get(recipient)
                choice = model_choice(shown[1] if shown and shown[0] == menu_key else choices, selection)
                value = await client.preferences(conversation, {'model': model_pin(choice)})
        else:
            choices = value['effort']['choices']
            if not choices:
                await say(message, EFFORT_UNSUPPORTED)
                return
            if selection:
                level = effort_choice(choices, selection)
                value = await client.preferences(conversation, {'effort': level})
        summary = model_summary(value) if name == 'model' else effort_summary(value)
        if selection:
            await say(message, summary)
            return
        if name == 'model':
            lines = [f"{i}. {choice['label']}" +
                     (f" (unavailable: {choice['reason']})" if not choice['available'] else '')
                     for i, choice in enumerate(choices, 1)]
            picks = [(str(i), model_pin(choice)) for i, choice in enumerate(choices, 1) if choice['available']]
        else:
            lines = [f'{i}. {level}' for i, level in enumerate(choices, 1)]
            picks = [(level, level) for level in choices]
        prompt = f'Type /{name} followed by a number, name, or default.'
        await reply_parts(message, present('\n'.join([summary, *lines, prompt])))
        if show_choices and picks:
            controls = [(label, state.callback(recipient, {
                'item': {'id': 'preferences:' + conversation},  # use the existing orphan-button retention
                'conversation': conversation, 'face': face, 'change': {name: option},
            })[4:]) for label, option in [*picks, ('Default', None)]]
            await show_choices(message, f'Choose {name} for this conversation.', controls)

    async def waking(message, recipient, args):
        conversation = sessions.conversation_for(recipient)
        if not conversation:
            await say(message, NO_CONVERSATION_REPLY)
            return
        client = gateway.for_chat(recipient)
        if not args:
            result = await client.waking(conversation)
        elif args == ['stop'] or args == ['resume']:
            result = await client.waking(conversation, change='off' if args[0] == 'stop' else 'on')
        elif len(args) == 2 and args[0] == 'cancel':
            shown_conversation, shown_timers = wake_menus.get(recipient, (None, []))
            number = args[1]
            if (shown_conversation != conversation or len(number) != 1
                    or number not in '12345' or int(number) > len(shown_timers)):
                await say(message, 'Use /wake and choose a timer number from that list.')
                return
            await client.waking(conversation, timer_id=shown_timers[int(number) - 1])
            wake_menus.pop(recipient, None)
            await say(message, f'Timer {number} cancelled.')
            return
        else:
            await say(message, 'Use /wake, /wake stop, /wake resume, or /wake cancel <n>.')
            return

        reason = {'manual_stop': 'stopped here', 'owner_epoch_limit': 'automatic turn limit reached'}
        state_text = 'Waking is ' + result['waking']
        if result['pause_reason']:
            state_text += ' (' + reason.get(result['pause_reason'], 'paused') + ')'
        timers = result['timers'][:5]
        wake_menus[recipient] = (conversation, [timer['timer_id'] for timer in timers])
        lines = [state_text + '.']
        for number, timer in enumerate(timers, 1):
            note = ' '.join(timer['note'].split())
            if len(note) > 96:
                note = note[:95] + '…'
            due = timer['next_due_at']
            when = 'queued'
            if due:
                when = due[:16 if due[17:19] == '00' else 19].replace('T', ' ') + ' UTC'
            if timer['state'] == 'paused':
                when += ' (paused)'
            lines.append(f'{number}. {when} — {note}')
        if not timers:
            lines.append('No pending timers.')
        elif len(result['timers']) > len(timers) or result.get('next_cursor'):
            lines.append('Showing the first five timers.')
        pending = result['pending_count']
        if pending:
            lines.append('1 wake queued.' if pending == 1 else f'{pending} wakes queued.')
        await message.reply_text('\n'.join(lines))

    async def new_conversation(message, recipient):
        old = sessions.conversation_for(recipient)
        if old:
            await gateway.stop_turn(old)
        client = gateway.for_chat(recipient)
        identifier = await client.create_conversation(kind.title()+' conversation')
        sessions.new_conversation(recipient, identifier)
        model_menus.pop(recipient, None)
        wake_menus.pop(recipient, None)
        try:
            value = await client.preferences(identifier)
        except Exception as exc:
            failure('New conversation model lookup', exc)
            await say(message, 'New conversation started. The model could not be checked. Use /model to try again.')
        else:
            await say(message, 'New conversation started with ' + agent_name(state.face(recipient))
                + '. ' + model_summary(value))

    async def service_command(update, text):
        message = update.effective_message
        recipient = update.effective_chat.id
        client = gateway.for_chat(recipient)
        conversation = sessions.conversation_for(recipient)
        try:
            if conversation and text.split()[0] == '/pc' and hasattr(client, 'follow_pc_conversation'):
                await client.follow_pc_conversation(conversation)
            result = await client.request('POST', '/commands/run', {
                'text': text, 'conversation_id': conversation, 'surface': 'phone',
            })
        except gateway_client.GatewayError as exc:
            # Older channel middleware refuses unregistered routes before a
            # 404 can reach the caller. In either case, preserve the old help.
            if exc.code not in {'command_route_missing', 'channel_not_allowed'}:
                raise
            await say(message, HELP)
            return

        action = result.get('action') if result['handled'] else None
        if action and action['type'] == 'open_conversation':
            identifier = str(UUID(action['conversation_id']))
            opened = await client.request('GET', f'/conversations/{identifier}')
            state.subscribe(recipient, identifier)
            state.face(recipient, opened['face_id'] or 'assistant')
            sessions.new_conversation(recipient, identifier)
            model_menus.pop(recipient, None)
            wake_menus.pop(recipient, None)

        choices = result['choices']
        pc_confirmation = text.split()[0] == '/pc' and bool(choices)
        if not (pc_confirmation and buttons and show_command_choices):
            await reply_parts(message, present(result['reply']))
        if choices and buttons and show_command_choices:
            controls = [(choice['label'], state.callback(recipient, {
                'item': {'id': 'commands:' + (conversation or 'no-conversation')},
                'conversation': conversation, 'command': choice['command'],
            })[4:]) for choice in choices]
            await show_command_choices(message, result['reply'] if pc_confirmation else 'Choose a command.', controls)
        elif choices and not pc_confirmation:
            await reply_parts(message, present('\n'.join(
                f"{i}. {choice['command']}" for i, choice in enumerate(choices, 1))))

        if action and action['type'] == 'send' and conversation:
            await chat.resend(update, action['content'], conversation)
        elif action and action['type'] == 'new_conversation':
            state.face(recipient, action['agent'])
            await new_conversation(message, recipient)

    async def command(update, context):
        if not await gate(update):
            return
        if report := getattr(state, 'report_reply_failures', None):
            await cosmetic('Phone undelivered reply notice before command', lambda: report(update.effective_user.id))
        message = update.effective_message
        parts = (message.text or '').split(None, 1)
        if not parts or not parts[0].startswith(('/', prefix)):
            return
        token = '/' + parts[0][1:].split('@')[0].casefold()
        entry = BY_NAME.get(token[1:])
        name = '/' + entry.name if entry and entry.phone else token
        selection = parts[1] if len(parts) == 2 else ''
        args = selection.split()
        try:
            if name=='/resolve':
                if config.approvals!='decide':
                    await say(message, 'Decide this in the app.')
                    return
                cards=[c for c in state.cards(update.effective_user.id) if c['kind']=='flag']
                item=choose(cards,args[0]) if args else None
                if not item or len(args)<3 or args[1] not in {'inspected','resume_with_guidance','cancel'}:
                    await say(message, 'Use /resolve id inspected, resume_with_guidance or cancel, followed by your guidance; this records the decision and does not resume or cancel the run.')
                    return
                result=await act(gateway.for_chat(update.effective_chat.id),item,args[1],' '.join(args[2:]))
                state.forget_card(update.effective_user.id,item['id'])
                await edit_decided_card(context,update.effective_user.id,item,result,args[1])
                await reply_parts(message,result_text(result,args[1]))
            elif name in {'/approve','/reject','/answer','/start'}:
                if config.approvals != 'decide':
                    await say(message, 'Decide this in the app.')
                    return
                cards = state.cards(update.effective_user.id)
                kinds = {'question'} if name=='/answer' else {'proposal'} if name=='/start' else {'approval','builder','job','gate','proposal','flag','pc'}
                candidates = [c for c in cards if c['kind'] in kinds and (c['kind'] != 'pc' or args or c['status'] == 'pending')]
                explicit = bool(args and (name!='/answer' or len(candidates)!=1 or any(
                    c['id']==args[0] or (len(args[0])>=4 and c['id'].startswith(args[0])) for c in candidates)))
                if explicit:
                    item = choose(candidates,args[0]); args=args[1:]
                elif len(candidates)==1:
                    item = candidates[0]
                else:
                    raise CardChoice('Give the id of the waiting item: '+', '.join(short(c['id']) for c in candidates))
                action = name[1:]
                if name=='/answer' and not args:
                    await say(message, 'Use /answer '+short(item['id'])+' your answer.')
                    return
                if item['kind']=='flag':
                    await say(message, 'Use its Mark inspected button or /resolve id decision guidance.' if buttons
                        else 'Use /resolve id decision guidance.')
                    return
                if item['kind']=='pc' and item['data']['app_only']:
                    await say(message, 'This request needs the Windows app.')
                    return
                await follow_item(update.effective_user.id,item)
                answer_text=' '.join(args) or None
                if name=='/answer':
                    raw=(message.text or '').split(None,2)
                    explicit=len(raw)>1 and (raw[1]==item['id'] or (len(raw[1])>=4 and item['id'].startswith(raw[1])))
                    answer_text=raw[2] if explicit and len(raw)>2 else (message.text or '').split(None,1)[1]
                result = await act(gateway.for_chat(update.effective_chat.id),item,action,answer_text)
                item = record_card_decision(state, update.effective_user.id, item, result)
                await edit_decided_card(context,update.effective_user.id,item,result,action)
                await reply_parts(message,result_text(result,action))
            elif name in {'/pause','/resume','/message'} or (name=='/stop' and args):
                if config.approvals != 'decide':
                    await say(message, 'Decide this in the app.')
                    return
                team = bool(args and args[0]=='team')
                if team: args=args[1:]
                if not args:
                    await say(message, 'Give the run id after the command.')
                    return
                runs=[c for c in state.cards(update.effective_user.id) if c['kind']=='run']
                if hasattr(gateway,'waiting'):
                    runs += [c for c in (await gateway.waiting())['items'] if c['kind']=='run']
                run=choose(runs,args[0])
                await follow_item(update.effective_user.id,run)
                result=await control(gateway.for_chat(update.effective_chat.id),run['id'],name[1:],' '.join(args[1:]) or None,team)
                await reply_parts(message,result_text(result,name[1:]))
            elif name == '/stop':
                await chat.stop(update, context)
            elif name == '/new':
                await new_conversation(message, update.effective_chat.id)
            elif name == '/agent':
                faces = await gateway.faces()
                identifiers = list(dict.fromkeys(['assistant', *(f['id'] for f in faces)]))
                recipient = update.effective_user.id
                chosen = args[0].casefold() if len(args) == 1 else None
                if chosen == 'default':
                    chosen = 'assistant'
                if chosen in identifiers:
                    state.face(recipient, chosen)
                    await say(message, 'Agent set to ' + agent_name(chosen) + '. /new will keep this choice.')
                else:
                    await reply_parts(message, 'Current agent: ' + agent_name(state.face(recipient))
                        + '. Available: ' + ', '.join(agent_name(i) + (' (default)' if i == 'assistant' else '')
                                                       for i in identifiers) + '.')
            elif name in {'/model', '/effort'}:
                await preference(message, update.effective_user.id, name[1:], ' '.join(args))
            elif name == '/wake':
                await waking(message, update.effective_user.id, [arg.casefold() for arg in args])
            elif name in {'/status','/runs'}:
                value = await gateway.waiting()
                finished = {'completed', 'failed', 'cancelled', 'stopped', 'expired'}
                recipient = update.effective_user.id
                followed = {conv for user, conv, _, _ in state.subscriptions() if user == recipient}
                visible = [item for item in value['items'] if item.get('status') not in finished
                           and (item['kind'] != 'pc' or (item['conversation_id'] in followed
                                and item['status'] in {'pending', 'awaiting_pc', 'running'}))]
                for item in visible:
                    state.card(recipient,item)
                lines = [describe(item) for item in visible]
                await reply_parts(message,'\n'.join(lines) if lines else 'Nothing is running or waiting for you.')
            elif name == '/help' and not args:
                await say(message, HELP)
            else:
                await service_command(update, token + (' ' + selection if selection else ''))
        except CardChoice as exc:
            await say(message, str(exc))
        except gateway_client.GatewayError as exc:
            failure('Phone command Gateway', exc)
            await say(message, error_text(exc))
        except ValueError:
            await say(message, 'This item changed or expired. Read its current card in the app.')
        except Exception as exc:
            failure('Phone command', exc)
            await cosmetic('Phone command failure receipt', lambda: say(message, turn_error(exc)))

    async def media(update, context):
        if await gate(update):
            if report := getattr(state, 'report_reply_failures', None):
                await cosmetic('Phone undelivered reply notice before media receipt', lambda: report(update.effective_user.id))
            await say(update.effective_message, TEXT_ONLY_REPLY)

    async def callback_decide(recipient, key):
        # Presentation adapters can offer choices without owning any decision logic.
        if not state.is_allowed(recipient):
            raise ValueError('This account is not paired.')
        if config.approvals!='decide':
            raise gateway_client.GatewayError('Decide this in the app.','channel_not_allowed')
        payload=state.callback_payload(recipient,key)
        if not payload or 'action' not in payload:
            raise ValueError()
        item,action=payload['item'],payload['action']
        await follow_item(recipient,item)
        result=await act(gateway.for_chat(recipient),item,action)
        item = record_card_decision(state, recipient, item, result)
        return item,result_text(result,action)

    async def callback_preference(recipient, key):
        if not state.is_allowed(recipient):
            raise ValueError('This account is not paired.')
        payload = state.callback_payload(recipient, key)
        if (not payload or 'change' not in payload
                or sessions.conversation_for(recipient) != payload['conversation']
                or state.face(recipient) != payload['face']):
            raise ValueError('This selection expired.')
        value = await gateway.for_chat(recipient).preferences(payload['conversation'], payload['change'])
        return model_summary(value) if 'model' in payload['change'] else effort_summary(value)

    async def callback_command(update, key):
        if not await gate(update):
            raise ValueError('This account is not paired.')
        recipient = update.effective_chat.id
        payload = state.callback_payload(recipient, key)
        if (not payload or 'command' not in payload
                or sessions.conversation_for(recipient) != payload['conversation']):
            raise ValueError('This selection expired.')
        # CallbackQuery updates have no .message; use the bot's DM message as
        # the reply anchor, including for the normal turn path used by retry.
        proxy = SimpleNamespace(effective_chat=update.effective_chat, effective_user=update.effective_user,
                                effective_message=update.effective_message, message=update.effective_message)
        await service_command(proxy, payload['command'])

    return type('PhoneHandlers', (), dict(text=staticmethod(text), command=staticmethod(command),
        media=staticmethod(media), callback_decide=staticmethod(callback_decide),
        callback_preference=staticmethod(callback_preference), callback_command=staticmethod(callback_command),
        chat=chat))()


def choose(cards, prefix):
    exact={c['id']:c for c in cards if c['id']==prefix}
    matches=exact or {c['id']:c for c in cards if len(prefix)>=4 and c['id'].startswith(prefix)}
    if len(matches)==1: return next(iter(matches.values()))
    if len(matches)>1:
        raise CardChoice('That id is not unique. Candidates: '+', '.join(short(i) for i in matches)+'. Type a longer part of the id.')
    raise CardChoice('No matching item. Use /status to read the current cards; give at least four characters of its id.')


def error_text(exc):
    code=getattr(exc,'code','') or ''
    if code.startswith('wake_') or code in {'invalid_waking', 'waking_changed'}:
        return str(exc)
    if code in {'core_restarting','gateway_restarting','stream_closed','invalid_pin','invalid_effort','invalid_preferences','preferences_changed'}:
        return turn_error(exc) if code in {'core_restarting','gateway_restarting','stream_closed'} else str(exc)
    if 'expired' in code: return 'This expired.'
    if any(w in code for w in ('decided','resolved','already')): return 'This was already decided.'
    if code=='channel_not_allowed': return 'Decide this in the app.'
    if code=='pc_request_app_only': return 'This request needs the Windows app.'
    if 'stale' in code: return 'This changed. Read its current card in the app.'
    return 'Bob could not do that: the action could not be confirmed. Check its current state in the app.'


def result_text(result,action=None):
    if not isinstance(result,dict): return 'Bob could not confirm the result. Check the app.'
    if result.get('error'):
        error=result['error']
        return error_text(gateway_client.GatewayError('',error.get('code','') if isinstance(error,dict) else ''))
    state=result.get('state',result.get('status',result.get('decision','')))
    if isinstance(state,dict): state=state.get('state',state.get('decision',''))
    if not isinstance(state,str): state=''
    if state=='expired': return 'This expired.'
    if state in {'already_decided','already_resolved'} or result.get('already_decided'): return 'This was already decided.'
    if state in {'denied','rejected','deny','reject'}: return 'Rejected.'
    if state=='awaiting_pc': return 'One-time decision recorded. Waiting for the Windows app to pick up the request.'
    if state=='Not now; nothing started.': return 'Not now; nothing started.'
    if result.get('execution_state')=='unknown': return 'The decision was recorded, but the outcome is unknown. Inspect the work in the app before retrying.'
    execution=result.get('result')
    if isinstance(execution,dict) and execution.get('status') in {'failed','blocked','unknown','error'}:
        return 'Bob could not finish the approved work. Review the result in the app before retrying.'
    if state in {'failed','blocked','unknown','error'} or result.get('ok') is False:
        return 'Bob could not do that: '+words(result.get('reason'),'review the current state in the app')+'.'
    if result.get('resolved'): return 'The decision was recorded.'
    if result.get('answered') or result.get('answer') is not None or action=='answer' or (action or '').startswith('answer:'): return 'Answered.'
    if action=='message' or result.get('message_id'):
        return 'Your message was queued for the run.' if state=='queued' else 'Your message was sent.'
    if action in {'approve','reject'}:
        return 'Approved.' if action=='approve' else 'Rejected.'
    run=result.get('run')
    if isinstance(run,dict):
        status=run.get('status','running')
        prefix='Started. ' if (action is None or action=='start') and status in {'running','accepted','queued'} else ''
        return prefix+'Run '+short(run.get('id',result.get('run_id','')))+' is '+words(status)+('; I will tell you here when it finishes or needs you.' if prefix else '.')
    if action=='stop': return 'Stopping was requested; I will tell you here when the run ends.'
    if result.get('run_id') and state in {'started','running','accepted','queued'}:
        return 'Started. Run '+short(result['run_id'])+' is '+words(state)+'; I will tell you here when it finishes or needs you.'
    if state in {'approved','allowed','allow_once','approve'}: return 'Approved.'
    if state in {'queued','sent'}: return 'Your message was sent.'
    if state in {'stopped','cancelled'}: return 'Stopped.'
    return 'The request was recorded. Check the app for its current state.'


async def reply_parts(message,text):
    parts=chunk_text(text,limit=getattr(message,'part_limit',3800))
    for i,part in enumerate(parts):
        await message.reply_text(('('+str(i+1)+'/'+str(len(parts))+')\n' if len(parts)>1 else '')+part)


def announcement_key(item):
    d=item.get('data',item)
    key='source:'+item['kind']+':'+str(item['id'])
    return key+':'+str(d.get('status',item.get('status','unknown'))) if item['kind']=='run' else key


def record_card_decision(state, recipient, item, result):
    if item['kind'] == 'pc':
        # Keep the id for an explicit late typed press; the backend adjudicates it.
        item = {**item, 'status': result['status'], 'data': {**item['data'], 'status': result['status'],
                'decision_channel': result['decision_channel'], 'decidable': False}}
        state.card(recipient, item)
    else:
        state.forget_card(recipient, item['id'])
    return item


class Announcer:
    def __init__(self, state, gateway, send, approvals, *, prefix='/', part_limit=3650, buttons=True):
        self.prefix, self.part_limit, self.buttons = prefix, part_limit, buttons
        self.state, self.gateway, self.send, self.approvals = state, gateway, send, approvals
        self.recovering = True
        self.notice_locks = {}

    async def poll_once(self):
        await self.reply_failures()
        if hasattr(self.gateway,'events'):
            await self.events_once()
        if hasattr(self.gateway,'waiting'):
            value=await self.gateway.waiting()
            follows = {(user, conv) for user, conv, _, _ in self.state.subscriptions()}
            for item in value['items']:
                if item['kind'] != 'pc' and item.get('status') in {'accepted','queued','running','recovering'}: continue
                for recipient in self.state.accounts():
                    if item['kind'] == 'pc' and (recipient, item['conversation_id']) not in follows: continue
                    if item.get('at') is not None and item['at'] < self.state.since(recipient): continue
                    await self.deliver(recipient,item)
        self.recovering=False

    async def reply_failures(self, account=None):
        recipients = dict.fromkeys(recipient for recipient, _, _ in self.state.reply_failures(account))
        for recipient in recipients:
            async with self.notice_locks.setdefault(recipient, asyncio.Lock()):
                for _, key, conversation in self.state.reply_failures(recipient):
                    await self.send_part(recipient, key,
                        'I could not deliver a reply here. The answer is in the app in conversation '
                        + conversation + '.', {'notice': True})
                    self.finish_part(recipient, key)

    async def send_part(self, recipient, key, text, presentation):
        # Preserve the confirmed ID before editing. A later journal poll (even
        # after a service restart) can retry the same edit if its result is unknown.
        reference = 'delivery:' + key
        identifier = self.state.card_message(recipient, reference)
        if identifier is not None:
            presentation['edit_message_id'] = identifier
        else:
            presentation['remember_message'] = lambda message_id: self.state.card_message(
                recipient, reference, message_id)
        return await self.send(recipient, text, presentation)

    def finish_part(self, recipient, key):
        self.state.delivered(recipient, key)
        self.state.forget_message(recipient, 'delivery:' + key)

    async def deliver(self,recipient,item):
        await self.reply_failures(recipient)
        if item['kind']=='reply' and 'workflow_streaming' in item.get('data',{}):
            await self.deliver_workflow_reply(recipient,item)
            return
        key=announcement_key(item)
        sent,attempts=self.state.delivery(recipient,key)
        if item['kind'] == 'pc' and item['status'] != 'pending':
            if sent:
                message_id = self.state.card_message(recipient,item['id'])
                status_key = key + ':' + item['status']
                if message_id is not None and not self.state.delivery(recipient, status_key)[0]:
                    await self.send(recipient, card_text(item, prefix=self.prefix),
                                    {'buttons':[], 'silent':True, 'edit_message_id':message_id})
                    self.state.delivered(recipient, status_key)
                    self.state.card(recipient,item)
            return
        if sent:
            # Later Builder execution receipts update the existing card silently;
            # the same approval is never announced a second time.
            if item['kind']=='builder':
                previous=next((c for c in self.state.cards(recipient) if c['id']==item['id']),{})
                before=previous.get('data',{})
                after=item.get('data',{})
                def signature(data):
                    result=data.get('result')
                    if isinstance(result,dict): result={k:v for k,v in result.items() if v is not None}
                    return data.get('status','pending'),data.get('execution_state','pending'),result or None
                message_id=self.state.card_message(recipient,item['id'])
                if message_id is not None and signature(before)!=signature(after):
                    await self.send(recipient,card_text(item, prefix=self.prefix)[:4000],{'buttons':[], 'silent':True,'edit_message_id':message_id})
                    self.state.card(recipient,item)
            await self.deliver_gates(recipient,item)
            return
        if item['kind']=='builder' and item.get('data',{}).get('status','pending')!='pending':
            return  # Never asked here: a step that ran without a card, or somebody's Undo.
        text=card_text(item, prefix=self.prefix)
        self.state.card(recipient,item)
        markup=[(label,self.state.callback(recipient,{'item':item,'action':action})) for label,action in actions(item)] if self.approvals=='decide' and (self.buttons or item['kind']=='pc') else []
        note='Link restored; this may be a repeat.\n' if attempts or self.recovering else ''
        parts=chunk_text(text,limit=self.part_limit)
        self.state.attempting(recipient,key)
        for i,part in enumerate(parts):
            partkey=key+':part:'+str(i)
            if self.state.delivery(recipient,partkey)[0]: continue
            self.state.attempting(recipient,partkey)
            prefix='('+str(i+1)+'/'+str(len(parts))+')\n' if len(parts)>1 else ''
            try:
                sent_message=await self.send_part(recipient,partkey,prefix+note+part,{'buttons':markup if i==len(parts)-1 else [],
                    'silent':item['kind'] not in {'reply','approval','builder','job','question','proposal','gate','flag','pc'}})
            except Exception:
                if item['kind'] != 'reply' or not item.get('conversation_id'):
                    raise
                self.state.reply_failed(recipient, item['conversation_id'], [str(item['id'])])
                self.state.forget_message(recipient, 'delivery:' + partkey)
                return
            if i==len(parts)-1 and isinstance(getattr(sent_message,'message_id',None),int):
                self.state.card_message(recipient,item['id'],sent_message.message_id)
            self.finish_part(recipient, partkey)
        self.state.delivered(recipient,key)
        await self.deliver_gates(recipient,item)

    async def deliver_workflow_reply(self,recipient,item):
        key=announcement_key(item)
        if self.state.delivery(recipient,key)[0]:
            return
        text=card_text(item,prefix=self.prefix)
        parts=chunk_text(text,limit=self.part_limit)
        preview_key=key+':preview'
        message_id=self.state.card_message(recipient,preview_key)
        streaming=item['data']['workflow_streaming']
        first=parts[0] if parts else text
        if message_id is not None:
            # Editing an existing message is silent on both phone transports.
            # A replay with identical text may be refused by Telegram.
            previous=next((c for c in self.state.cards(recipient) if c['id']==preview_key),{})
            if previous.get('text') != first:
                await self.send(recipient,first,{'buttons':[],'silent':True,'edit_message_id':message_id})
                self.state.card(recipient,{'id':preview_key,'text':first,'kind':'reply'})
            parts=parts[1:]
        elif streaming:
            sent=await self.send(recipient,first,{'buttons':[],'silent':True})
            if isinstance(getattr(sent,'message_id',None),int):
                self.state.card_message(recipient,preview_key,sent.message_id)
                self.state.card(recipient,{'id':preview_key,'text':first,'kind':'reply'})
            return

        if streaming:
            return
        # A completed piece generates one notification. Extra parts of the
        # platform-length split are quiet, like edits to the preview.
        parts=parts or ['Reply complete ↑']
        for index,part in enumerate(parts):
            part_key=key+':complete:'+str(index)
            if self.state.delivery(recipient,part_key)[0]:
                continue
            self.state.attempting(recipient,part_key)
            await self.send(recipient,part,{'buttons':[],'silent':index!=0})
            self.state.delivered(recipient,part_key)
        self.state.delivered(recipient,key)
        self.state.forget_card(recipient,preview_key)

    async def deliver_gates(self,recipient,item):
        # Workflow gates share receipts with standalone waiting-feed gates.
        if item.get('about') and 'seq' not in item:
            return  # The waiting feed already includes separate gate cards.
        for wait in item.get('data',{}).get('needs_you',[]):
            if wait.get('kind')=='gate' and wait.get('state')=='open':
                await self.deliver(recipient,{'kind':'gate','id':wait['wait_id'],
                    'about':item.get('gate_about',{}).get(wait['wait_id']), 'data':{**wait,
                    'run_id':item['id'],'revision':item['data']['revision'],
                    'summary':wait.get('prompt',wait.get('summary','Workflow gate'))}})

    async def events_once(self):
        pending=[]; heads={};bounds={}
        for recipient,conversation,since,cursor in self.state.subscriptions():
            page=await self.gateway.for_chat(recipient).events(conversation,cursor,max(since,self.state.since(recipient)),
                **({'through':heads[recipient]} if recipient in heads else {}))
            if 'head' in page: heads.setdefault(recipient,page['head'])
            if len(page['events'])==100:
                bounds[recipient]=min(bounds.get(recipient,int(page['events'][-1]['seq'])),int(page['events'][-1]['seq']))
            pending.extend((recipient,conversation,item) for item in page['events'])
        pending=[row for row in pending if int(row[2]['seq'])<=bounds.get(row[0],float('inf'))]
        pending.sort(key=lambda row:(row[0],int(row[2]['seq'])))
        latest_previews={(who,item['id']):item['seq'] for who,_,item in pending
                         if item['kind']=='reply' and 'workflow_streaming' in item.get('data',{})}
        held=set()
        for recipient,conversation,item in pending:
            if not self.state.is_allowed(recipient): continue
            item={**item,'conversation_id':conversation}
            if item.get('at') is not None and item['at']<self.state.since(recipient):
                self.state.advance(recipient,conversation,item['seq']); continue
            active=conversation in getattr(self.state,'active_conversations',set())
            if item['kind']=='reply' and active:
                held.add(recipient); continue
            if not (item['kind']=='reply' and item.get('data',{}).get('workflow_streaming')
                    and latest_previews[recipient,item['id']]!=item['seq']):
                await self.deliver(recipient,item)
            if recipient not in held: self.state.advance(recipient,conversation,item['seq'])


class SafeLog(logging.Filter):
    def __init__(self, token):
        super().__init__()
        self.token = token

    def filter(self, record):
        text = record.getMessage()
        if self.token: text = text.replace(self.token, '[credential]')
        text = re.sub(r'(?i)(Bearer|Bot)\s+\S+', r'\1 [credential]', text)
        text = re.sub(r'(?:mfa\.[A-Za-z0-9_-]{20,}|[A-Za-z0-9_-]{16,}\.[A-Za-z0-9_-]{4,12}\.[A-Za-z0-9_-]{16,})', '[credential]', text)
        text = re.sub(r'/bot[0-9]+:[A-Za-z0-9_-]+', '/bot[credential]', text)
        record.msg, record.args, record.exc_info, record.exc_text = text, (), None, None
        return True



COMMANDS = tuple(command.name for command in CATALOG if command.phone)

def command_text(text, prefix='/'):
    if prefix=='/': return text
    names = '|'.join(name for name, command in BY_NAME.items() if command.phone)
    return re.sub(r'/(?=(?:'+ names +r')\b)', prefix, text)
