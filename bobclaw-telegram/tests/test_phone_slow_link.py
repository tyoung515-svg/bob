import asyncio
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

import aiohttp
import discord
import pytest
from telegram.error import BadRequest, RetryAfter, TimedOut

from bobclaw_telegram import discord_transport, gateway_client, messenger, packaged
from bobclaw_telegram.channel_state import ChannelState
from bobclaw_telegram.phone_surface import Announcer, RESTART_REPLY, build_handlers
from bobclaw_telegram.session_map import SessionMap

SECRET = 'https://example.invalid/bot123:secret-token/chat-text'
ANSWER = 'The answer from Bob'


@pytest.fixture
def retry_clock(monkeypatch):
    waits = []
    async def sleep(seconds):
        waits.append(seconds)
    monkeypatch.setattr(messenger, 'sleep', sleep)
    monkeypatch.setattr(messenger, 'monotonic', lambda: sum(waits))
    return waits


def network_error(kind):
    if kind == 'telegram':
        return TimedOut(SECRET)
    return discord.DiscordServerError(NS(status=502, reason='Bad Gateway'), {'message': SECRET, 'code': 123})


@pytest.mark.asyncio
@pytest.mark.parametrize('kind', ['telegram', 'discord'])
async def test_two_send_timeouts_then_one_answer(kind, retry_clock, caplog):
    delivered = []
    if kind == 'telegram':
        edit = AsyncMock(side_effect=lambda text, **_: delivered.append(text))
        message = NS(reply_text=AsyncMock(side_effect=[TimedOut(SECRET), TimedOut(SECRET), NS(edit_text=edit)]))
        await packaged.final_reply(message, ANSWER)
        assert all(call.args[0] != ANSWER for call in message.reply_text.call_args_list)
    else:
        edit = AsyncMock(side_effect=lambda *, content, **_: delivered.append(content))
        send = AsyncMock(side_effect=[aiohttp.SocketTimeoutError(SECRET), aiohttp.SocketTimeoutError(SECRET),
                                      NS(id=1, edit=edit)])
        message = discord_transport.Message(NS(content=''), NS(send=send))
        await discord_transport.final_reply(message, ANSWER)
        assert len({call.kwargs['nonce'] for call in send.call_args_list}) == 1
        assert all(call.args[0] != ANSWER for call in send.call_args_list)
    assert delivered == [ANSWER] and retry_clock == [1, 2]
    assert ('TimedOut' if kind == 'telegram' else 'SocketTimeoutError') in caplog.text
    assert SECRET not in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize('kind,delay', [('telegram', 32), ('discord', 45)])
async def test_flood_wait_and_five_minute_retry_window(kind, delay, retry_clock, caplog):
    flood = RetryAfter(delay) if kind == 'telegram' else discord.RateLimited(delay)
    failure = network_error(kind)
    action = AsyncMock(side_effect=[flood] + [failure] * 30)
    with pytest.raises(type(failure)):
        await messenger.retry('Final send', action)
    assert retry_clock[0] == delay and sum(retry_clock) >= 300
    assert f'retry_after={delay}s' in caplog.text and SECRET not in caplog.text
    if kind == 'discord':
        assert 'DiscordServerError code=123' in caplog.text


@pytest.mark.asyncio
async def test_telegram_an_edit_that_arrived_before_its_timeout_is_confirmed(retry_clock):
    # The first attempt reached Telegram. The second gets its actual no-op response.
    edit = AsyncMock(side_effect=[TimedOut(SECRET), BadRequest('Message is not modified')])
    message = NS(reply_text=AsyncMock(return_value=NS(edit_text=edit)))
    await packaged.final_reply(message, ANSWER)
    assert message.reply_text.await_count == 1
    assert edit.await_count == 2 and edit.await_args_list[0] == edit.await_args_list[1]


@pytest.mark.asyncio
@pytest.mark.parametrize('kind', ['telegram', 'discord'])
async def test_progress_edit_timeout_does_not_end_turn(tmp_path, kind, caplog):
    progress_started, progress_failed, done = asyncio.Event(), asyncio.Event(), asyncio.Event()
    answers = []
    async def edit_progress(_):
        progress_failed.set()
        raise network_error(kind)
    async def send(text, **kwargs):
        if text.startswith('Working:'):
            progress_started.set()
            return NS(edit_text=edit_progress)
        answers.append(text)
        return NS(edit_text=AsyncMock())
    async def stream(conversation, content, *, on_event, **kwargs):
        await on_event({'type': 'tool_activity', 'summary': 'one'})
        await progress_started.wait()
        await on_event({'type': 'tool_activity', 'summary': 'two'})
        await progress_failed.wait()
        yield ANSWER
    gateway = NS(create_conversation=AsyncMock(return_value='conversation'), stream_events=True,
                 stream_turn=stream, delivered=lambda _: done.set())
    room = NS(id=1, type='private', send_action=AsyncMock())
    message = NS(text='hello', reply_text=send)
    update = NS(effective_user=NS(id=1), effective_chat=room, message=message, update_id=None)
    sessions = SessionMap(tmp_path/'sessions')
    try:
        handlers = build_handlers(config=NS(is_allowed=lambda _: True), gateway=gateway,
                                  sessions=sessions, batch_delay=0)
        with caplog.at_level('INFO'):
            await handlers.text(update, None)
            await asyncio.wait_for(done.wait(), 1)
        assert answers == [ANSWER] and 'Phone progress edit ' + type(network_error(kind)).__name__ in caplog.text
        assert SECRET not in caplog.text
    finally:
        sessions.close()


@pytest.mark.asyncio
async def test_gateway_queued_notice_is_shown_and_turn_stays_open(tmp_path):
    queued = "Bob is working; your message is queued for the next turn."
    done = asyncio.Event()

    async def stream(_conversation, content, *, on_event, **_kwargs):
        assert content == "submitted text"
        await on_event({"type": "queued", "message": queued})
        yield ANSWER

    gateway = NS(create_conversation=AsyncMock(return_value='conversation'), stream_events=True,
                 stream_turn=stream, delivered=lambda _: done.set())
    room = NS(id=1, type='private', send_action=AsyncMock())
    message = NS(text="submitted text", reply_text=AsyncMock(return_value=NS(edit_text=AsyncMock())))
    update = NS(effective_user=NS(id=1), effective_chat=room, message=message, update_id=None)
    sessions = SessionMap(tmp_path/'sessions')
    try:
        handlers = build_handlers(config=NS(is_allowed=lambda _: True), gateway=gateway,
                                  sessions=sessions, batch_delay=0)
        await handlers.text(update, None)
        await asyncio.wait_for(done.wait(), 1)
        assert message.reply_text.await_args_list[0].args == (queued,)
        assert message.reply_text.await_args_list[0].kwargs == {"disable_notification": True}
        assert sum(call.args == (queued,) for call in message.reply_text.await_args_list) == 1
    finally:
        sessions.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('failure,partial', [
    ('closed', False), ('closed', True), ('refused', False), ('restarting', False), ('timeout', False),
])
async def test_restart_message_depends_on_gateway_evidence_and_preserves_text(tmp_path, failure, partial):
    delivered, done = [], asyncio.Event()
    class Socket:
        close_code = 1001
        async def send_json(self, _):
            pass
        async def __aiter__(self):
            if partial:
                yield NS(type=aiohttp.WSMsgType.TEXT, data='{"type":"chunk","content":"Already streamed."}')
            if failure == 'restarting':
                yield NS(type=aiohttp.WSMsgType.TEXT, data='{"type":"error","code":"core_restarting"}')
    class Connection:
        async def __aenter__(self):
            if failure == 'refused':
                raise ConnectionRefusedError(10061, SECRET)
            return Socket()
        async def __aexit__(self, *_):
            pass
    async def stream(conversation, content, **kwargs):
        async for text in gateway_client.stream_turn('localhost', conversation, content, token='stub',
                session=NS(ws_connect=lambda *a, **k: Connection()), **kwargs):
            yield text
    async def successful_stream(*_, **__):
        yield ANSWER
    async def send(text, **kwargs):
        if failure == 'timeout' and not delivered:
            delivered.append('attempt')
            raise TimedOut(SECRET)
        delivered.append(text)
        async def edit(text):
            delivered[-1] = text
        return NS(edit_text=edit)
    gateway = NS(create_conversation=AsyncMock(return_value='conversation'),
                 stream_turn=successful_stream if failure == 'timeout' else stream,
                 ended=lambda _: done.set())
    room = NS(id=1, type='private', send_action=AsyncMock())
    update = NS(effective_user=NS(id=1), effective_chat=room,
                message=NS(text='hello', reply_text=send), update_id=None)
    sessions = SessionMap(tmp_path/'sessions')
    try:
        handlers = build_handlers(config=NS(is_allowed=lambda _: True), gateway=gateway,
                                  sessions=sessions, batch_delay=0)
        await handlers.text(update, None)
        await asyncio.wait_for(done.wait(), 1)
        expected = ANSWER if failure == 'timeout' else 'Already streamed.' if partial else RESTART_REPLY
        assert delivered[-1] == expected
        assert sum(text == RESTART_REPLY for text in delivered) == (not partial and failure != 'timeout')
    finally:
        sessions.close()


@pytest.mark.asyncio
async def test_exhausted_reply_notice_survives_process_and_blocks_journal_replay(tmp_path):
    state = ChannelState(tmp_path)
    code, _ = state.pair()
    assert state.redeem(1, code)
    state.reply_failed(1, 'the-conversation', ['already-stored'])
    state.close()
    state = ChannelState(tmp_path)
    try:
        send = AsyncMock()
        relay = Announcer(state, NS(), send, 'notify')
        await relay.deliver(1, {'kind': 'reply', 'id': 'already-stored', 'data': {'content': ANSWER}})
        await relay.reply_failures()
        send.assert_awaited_once()
        assert 'I could not deliver a reply here' in send.await_args.args[1]
        assert 'the app in conversation the-conversation' in send.await_args.args[1]
    finally:
        state.close()


@pytest.mark.asyncio
async def test_telegram_model_buttons_are_conversation_local_and_agent_default_is_visible(tmp_path):
    state = ChannelState(tmp_path/'state')
    sessions = SessionMap(tmp_path/'sessions')
    code, _ = state.pair()
    assert state.redeem(1, code)
    choices = [
        {'backend': 'one', 'model': 'first', 'label': 'One / First', 'available': True, 'reason': None},
        {'backend': 'openai_codex', 'model': 'second', 'label': 'GPT / Second', 'available': True, 'reason': None},
    ]
    pins = {}
    efforts = {}
    async def preferences(identifier, change=None):
        if change is not None:
            if 'effort' in change:
                efforts[identifier] = change['effort']
            else:
                pins[identifier] = change['model']
        pin = pins.get(identifier)
        choice = next((item for item in choices if pin and pin['model'] == item['model']), choices[0])
        levels = ['low', 'high', 'ultra'] if choice['backend'] == 'openai_codex' else []
        return {'choices': choices, 'effective': {**choice, 'source': 'conversation' if pin else 'default'},
                'effort': {'choices': levels, 'value': efforts.get(identifier)}}
    gateway = NS(create_conversation=AsyncMock(side_effect=['old', 'new']),
                 stop_turn=AsyncMock(), faces=AsyncMock(return_value=[{'id': 'researcher'}, {'id': 'assistant'}]),
                 preferences=preferences)
    gateway.for_chat = lambda _: gateway
    room = NS(id=1, type='private')
    def update(text):
        message = NS(text=text, reply_text=AsyncMock())
        return NS(effective_user=NS(id=1), effective_chat=room, effective_message=message, message=message)

    try:
        handlers = packaged.build_phone_handlers(NS(approvals='notify'), state, sessions, gateway)
        listing = update('/agent')
        await handlers.command(listing, None)
        assert 'Current agent: Assistant. Available: Assistant (default), researcher.' in listing.message.reply_text.call_args.args[0]
        new = update('/new')
        await handlers.command(new, None)
        assert 'Assistant' in new.message.reply_text.call_args.args[0]
        await handlers.command(update('/agent researcher'), None)

        menu = update('/model')
        await handlers.command(menu, None)
        assert '1. One / First\n2. GPT / Second' in menu.message.reply_text.call_args_list[0].args[0]
        keyboard = menu.message.reply_text.call_args.kwargs['reply_markup'].inline_keyboard
        query = NS(data=keyboard[0][1].callback_data, answer=AsyncMock())
        press = update('')
        press.callback_query = query
        await handlers.callback(press, None)
        assert 'GPT / Second will answer next (pinned here)' in query.answer.call_args.args[0]
        assert pins['old'] == {'backend': 'openai_codex', 'model': 'second'}
        levels = update('/effort')
        await handlers.command(levels, None)
        text = levels.message.reply_text.call_args_list[0].args[0]
        assert 'second with its default reasoning effort' in text
        assert '1. low\n2. high\n3. ultra' in text
        effort = update('/effort high')
        await handlers.command(effort, None)
        effort.message.reply_text.assert_awaited_once_with(
            'Reasoning effort for the next turn with second is high (pinned here).')
        assert efforts == {'old': 'high'}

        next_conversation = update('/new')
        await handlers.command(next_conversation, None)
        assert 'researcher. One / First will answer next (the default)' in next_conversation.message.reply_text.call_args.args[0]
        await handlers.callback(press, None)
        assert 'selection expired' in query.answer.call_args.args[0]
        assert sessions.conversation_for(1) == 'new' and 'new' not in pins
        unsupported = update('/effort high')
        await handlers.command(unsupported, None)
        unsupported.message.reply_text.assert_awaited_once_with('This model has no reasoning effort setting.')
    finally:
        sessions.close()
        state.close()


@pytest.mark.asyncio
async def test_telegram_startup_menu_matches_help_and_skips_an_existing_menu():
    bot = NS(get_my_commands=AsyncMock(return_value=[]), set_my_commands=AsyncMock())
    await packaged.configure_menu(bot)
    menu = bot.set_my_commands.await_args.args[0]
    assert [command.command for command in menu] == list(packaged.COMMANDS)
    assert {'model', 'effort'} <= {command.command for command in menu}
    bot.get_my_commands.return_value = tuple(menu)
    await packaged.configure_menu(bot)
    bot.set_my_commands.assert_awaited_once()
