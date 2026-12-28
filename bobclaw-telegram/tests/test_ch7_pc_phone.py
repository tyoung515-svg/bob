"""Render and act on real CH7 gateway responses through both phone adapters."""
import asyncio
import json
import logging
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

import discord
import pytest
from telegram.error import BadRequest
from telegram.request import HTTPXRequest

from bobclaw_telegram import packaged, phone_surface
from bobclaw_telegram.channel_state import ChannelState
from bobclaw_telegram.gateway_client import GatewayError
from bobclaw_telegram.phone_surface import Announcer, Unlimited
from bobclaw_telegram.session_map import SessionMap
from test_discord_phone import phone
from test_phone_fixes import update

pytestmark = pytest.mark.asyncio


@pytest.fixture
def pc_wire():
    return json.loads(Path(__file__).with_name('ch7_pc_gateway.json').read_text(encoding='utf-8'))


def card(wire, mode, summary, *, app_only=False):
    return next(item for item in wire[mode]['items'] if item['summary'] == summary and item['data']['app_only'] == app_only)


@pytest.mark.parametrize('kind,prefix', [('telegram', '/'), ('discord', '!')])
@pytest.mark.parametrize('mode', ['decide', 'notify'])
async def test_pc_cards_use_gateway_data_and_only_followed_conversations(tmp_path, pc_wire, kind, prefix, mode):
    items = pc_wire[mode]['items']
    state = ChannelState(tmp_path / kind, clock=lambda: min(item['at'] for item in items) - 1)
    try:
        for user in (1, 2):
            code, _ = state.pair()
            assert state.redeem(user, code)
        state.subscribe(1, items[0]['conversation_id'])
        state.subscribe(2, 'some-other-conversation')
        send = AsyncMock()
        relay = Announcer(state, NS(waiting=AsyncMock(return_value=pc_wire[mode])), send, mode,
                          prefix=prefix, buttons=kind=='telegram')
        relay.recovering = False
        await relay.poll_once()
        rendered = {item['id']: call.args for item, call in zip(items, send.await_args_list, strict=True)}
        for item in items:
            recipient, text, presentation = rendered[item['id']]
            assert recipient == 1
            assert 'Agent: assistant' in text and 'the enrolled Windows PC' in text
            assert ' UTC.' in text and 'Windows app must be connected' in text
            if item['data']['app_only']:
                assert 'needs the Windows app' in text
            else:
                assert item['data']['details'] in text
            if mode == 'decide' and not item['data']['app_only']:
                assert [label for label, _ in presentation['buttons']] == ['Approve once', 'Reject']
                assert prefix + 'approve ' + item['id'] in text and prefix + 'reject ' + item['id'] in text
            else:
                assert not presentation['buttons'] and prefix + 'approve ' not in text
    finally:
        state.close()


async def test_telegram_pc_typed_approval_and_late_button_use_gateway(tmp_path, pc_wire):
    state = ChannelState(tmp_path / 'state')
    sessions = SessionMap(tmp_path / 'sessions.db')
    try:
        code, _ = state.pair()
        assert state.redeem(1, code)
        request = AsyncMock(return_value=pc_wire['approved'])
        gateway = NS(request=request)
        gateway.for_chat = lambda _: gateway
        handlers = packaged.build_phone_handlers(NS(approvals='decide'), state, sessions, gateway)
        command = card(pc_wire, 'decide', 'Run a command')
        state.card(1, command)
        state.card_message(1, command['id'], 52)
        bot = NS(edit_message_text=AsyncMock())
        incoming = update('/approve ' + command['id'])
        await handlers.command(incoming, NS(bot=bot))
        request.assert_awaited_once_with('POST', '/channel/pc-requests/' + command['id'] + '/decide', {'decision': 'allow_once'})
        assert 'Waiting for the Windows app' in incoming.message.reply_text.await_args.args[0]
        assert 'Decision recorded in Telegram' in bot.edit_message_text.await_args.kwargs['text']
        assert bot.edit_message_text.await_args.kwargs['reply_markup'] is None

        typed_late = update('/approve ' + command['id'])
        request.side_effect = GatewayError('', pc_wire['late']['error']['code'])
        await handlers.command(typed_late, NS(bot=bot))
        assert typed_late.message.reply_text.await_args.args[0] == 'This was already decided.'

        info = card(pc_wire, 'decide', 'Read the hardware summary')
        token = state.callback(1, {'item': info, 'action': 'approve'})
        callback = update('')
        callback.callback_query = NS(data=token, answer=AsyncMock(), edit_message_text=AsyncMock())
        request.side_effect = GatewayError('', pc_wire['expired']['error']['code'])
        await handlers.callback(callback, NS(bot=bot))
        callback.callback_query.answer.assert_awaited_once_with('This expired.')
        callback.callback_query.edit_message_text.assert_not_awaited()
    finally:
        sessions.close()
        state.close()


@pytest.mark.parametrize('use_button', [True, False])
async def test_discord_pc_button_and_typed_reject_use_gateway(phone, pc_wire, use_button):
    phone.pair()
    item = card(pc_wire, 'decide', 'Read a file')
    phone.state.subscribe(1, item['conversation_id'])
    phone.gateway.request.return_value = pc_wire['rejected']
    await phone.transport.announcer.deliver(1, item)
    message = phone.messages[-1]
    buttons = message.kwargs['view'].children
    assert [button.label for button in buttons] == ['Approve once', 'Reject']
    assert '!reject ' + item['id'] in message.text
    if use_button:
        interaction = NS(data={'custom_id': buttons[1].custom_id}, type=discord.InteractionType.component,
                         guild_id=None, user=NS(id=1), message=message, response=NS(defer=AsyncMock()),
                         followup=NS(send=AsyncMock()))
        await phone.transport.on_interaction(interaction)
        assert interaction.followup.send.await_args.args[0] == 'Rejected.'
        phone.gateway.request.side_effect = GatewayError('', pc_wire['late']['error']['code'])
        await phone.transport.on_interaction(interaction)
        assert interaction.followup.send.await_args.args[0] == 'This was already decided.'
    else:
        await phone.receive('!reject ' + item['id'])
        assert phone.messages[-1].text == 'Rejected.'
    assert 'Decision recorded in Discord.' in message.text and message.kwargs['view'] is None
    phone.gateway.request.assert_any_await('POST', '/channel/pc-requests/' + item['id'] + '/decide', {'decision': 'deny'})


@pytest.mark.parametrize('kind', ['telegram', 'discord'])
async def test_pc_waiting_suppresses_typing_and_leaves_next_message_queued(tmp_path, pc_wire, kind, monkeypatch):
    original_sleep = asyncio.sleep

    async def sleep(seconds):
        # Run the two-minute working timer during the parked turn.
        await original_sleep(.004 if seconds == 120 else seconds)

    monkeypatch.setattr(asyncio, 'sleep', sleep)
    monkeypatch.setattr(phone_surface, '_TURN_LOCKS', {})
    sessions = SessionMap(tmp_path / 'sessions.db')
    first = update('first')
    second = update('next')
    sent, edited, turns = [], [], []
    parked, resume, finished = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def edit(text):
        edited.append(text)

    async def reply(text, **kwargs):
        sent.append(text)
        if text.startswith('Waiting for your approval'):
            parked.set()
        return NS(edit_text=edit)

    first.message.reply_text = reply

    async def stream(_, body, *, on_event, **kwargs):
        turns.append(body)
        if body == 'first':
            for _ in range(115):
                await on_event(pc_wire['wait'])
                await original_sleep(0)
            await resume.wait()
            await on_event({**pc_wire['wait'], 'waiting': False})
        else:
            finished.set()
        yield 'This turn finished.'

    client = NS(create_conversation=AsyncMock(return_value=pc_wire['wait']['conversation_id']),
                stream_events=True, stream_turn=stream)
    builder = phone_surface.build_handlers(config=NS(is_allowed=lambda _: True), sessions=sessions, gateway=client,
        limiter=Unlimited(), batch_delay=.001, typing_interval=.003, message_limit=2000 if kind == 'discord' else 4096)
    try:
        await builder.text(first, None)
        await asyncio.wait_for(parked.wait(), 1)
        typing_count = first.effective_chat.send_action.await_count
        await builder.text(second, None)
        await original_sleep(.025)
        assert first.effective_chat.send_action.await_count == typing_count
        assert [message for message in sent if message.startswith('Waiting')] == ['Waiting for your approval of the PC request — Run a command.']
        assert not edited and not any(message.startswith('Working') for message in sent)
        assert 'queued for the next turn' in second.message.reply_text.await_args.args[0]
        assert turns == ['first']
        resume.set()
        await asyncio.wait_for(finished.wait(), 1)
        await original_sleep(.01)
        assert turns == ['first', 'next']
    finally:
        resume.set()
        sessions.close()


async def test_telegram_progress_refusals_use_library_reason_without_logging_content(tmp_path, caplog, monkeypatch):
    # Exercise python-telegram-bot's actual error conversion with a simulated Bot API response.
    transport = HTTPXRequest()
    error_descriptions = iter([
        'Bad Request: message is not modified: the new message content is the same',
        'Bad Request: message to edit not found: PRIVATE-OWNER-TEXT',
        'Bad Request: message to edit not found: PRIVATE-OWNER-TEXT',
    ])

    async def do_request(*args, **kwargs):
        return 400, json.dumps({'ok': False, 'description': next(error_descriptions)}).encode()

    monkeypatch.setattr(HTTPXRequest, 'do_request', do_request)
    attempted = []

    async def edit(text):
        attempted.append(text)
        with pytest.raises(BadRequest) as exc:
            await transport._request_wrapper('https://fixture.invalid/editMessageText', 'POST')
        raise exc.value

    item = update('hello')
    item.message.reply_text.return_value = NS(edit_text=edit)
    sessions = SessionMap(tmp_path / 'sessions.db')

    async def stream(*args, on_event, **kwargs):
        for text in ('one', 'one', 'two', 'two', 'three', 'three', 'four'):
            await on_event({'type': 'tool_activity', 'summary': text})
            await asyncio.sleep(0)
        yield 'Done.'

    gateway = NS(create_conversation=AsyncMock(return_value='conversation'), stream_turn=stream, stream_events=True)
    handler = phone_surface.build_handlers(config=NS(is_allowed=lambda _: True), sessions=sessions, gateway=gateway,
                                           batch_delay=.001)
    try:
        with caplog.at_level(logging.INFO):
            await handler.text(item, None)
            await asyncio.sleep(.04)
        assert attempted[:3] == ['Working: two', 'Working: three', 'Working: four']
        assert 'Working: one' not in attempted and attempted.count('Working: two') == 1
        assert caplog.text.count('Phone progress edit BadRequest code=400 reason=message_to_edit_not_found') == 1
        assert 'reason=unchanged' not in caplog.text and 'PRIVATE-OWNER-TEXT' not in caplog.text
    finally:
        await transport.shutdown()
        sessions.close()
