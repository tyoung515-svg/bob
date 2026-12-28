import asyncio
import json
import logging
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock

import pytest

from bobclaw_telegram.channel_state import ChannelState, MAX_ACCOUNTS, UNPAIRED_REPLY
from bobclaw_telegram import config, gateway_client
from bobclaw_telegram.packaged import Announcer, Gateway, SafeLog, build_phone_handlers
from bobclaw_telegram.session_map import SessionMap


@pytest.fixture
def state(tmp_path):
    clock = [1000.0]
    value = ChannelState(tmp_path / 'state', clock=lambda: clock[0])
    value.now = clock
    yield value
    value.close()


def pair(state, user=1):
    code, expires = state.pair()
    assert len(code) == 8 and expires == state.now[0] + 600
    assert state.redeem(user, code)


def test_pair_single_use_expiry_restart_and_no_usernames(state):
    code, _ = state.pair()
    assert state.redeem(10, code)
    assert not state.redeem(11, code)
    assert not state.redeem('name', code)
    code, _ = state.pair()
    state.now[0] += 600
    assert not state.redeem(11, code)
    other = ChannelState(state.directory)
    assert other.accounts() == [10]
    other.close()
    raw = (state.directory / 'channel.sqlite3').read_bytes()
    assert code.encode() not in raw


def test_pair_five_attempts_cancel_and_replacement(state):
    code, _ = state.pair()
    # Ordinary text cannot be the code, so it does not use up a try.
    for _ in range(9):
        assert not state.redeem(2, 'hello there')
    wrong = ('B' if code[0] == 'A' else 'A') + code[1:]
    for _ in range(5):
        assert not state.redeem(2, wrong)
    assert not state.redeem(2, code)
    old, _ = state.pair()
    new, _ = state.pair()
    assert not state.redeem(2, old)
    assert state.redeem(2, new)


def test_pair_limit_and_unpair(state):
    for user in range(1, MAX_ACCOUNTS + 1):
        pair(state, user)
    with pytest.raises(ValueError, match='pair_limit'):
        state.pair()
    assert state.unpair(1)
    assert not state.unpair(1)
    assert not state.is_allowed(1)
    pair(state, 6)


@pytest.mark.asyncio
async def test_service_bearer_never_reads_password_or_refresh(tmp_path, monkeypatch):
    path = tmp_path / 'bearer'
    path.write_text('channel-bearer')
    monkeypatch.setenv('BOB_CHANNEL_BEARER_FILE', str(path))
    monkeypatch.setattr(gateway_client, '_load_credentials', Mock(side_effect=AssertionError('password read')))
    monkeypatch.setattr(gateway_client, '_read_cache', Mock(side_effect=AssertionError('cache read')))
    assert await gateway_client.get_access_token('127.0.0.1:7836') == 'channel-bearer'
    path.unlink()
    with pytest.raises(gateway_client.AuthError):
        await gateway_client.get_access_token('127.0.0.1:7836')


def test_packaged_config_bypasses_source_env(monkeypatch):
    monkeypatch.setattr(config, '_read_env_file', Mock(side_effect=AssertionError('source env read')))
    monkeypatch.setattr(Path, 'is_file', lambda _: True)
    def read(path, *args, **kwargs):
        if path.name == 'bot-token':
            return '123456:private-token'
        return json.dumps({'enrolled': True, 'gateway_port': 7836, 'approvals': 'notify'})
    monkeypatch.setattr(Path, 'read_text', read)
    value = config.load_config({'BOB_CHANNEL_LANE': 'owner'})
    assert value.approvals == 'notify' and value.channel_directory is not None
    assert 'private-token' not in repr(value)


def update(user=1, body='hello', media=False, room_type='private'):
    message = NS(text=None if media else body, reply_text=AsyncMock())
    chat = NS(id=user, type=room_type, send_action=AsyncMock())
    message.chat = chat
    return NS(effective_user=NS(id=user), effective_chat=chat, effective_message=message,
              message=message, update_id=None)


@pytest.fixture
def phone(state, tmp_path):
    gateway = NS(create_conversation=AsyncMock(return_value='conversation'),
        stop_turn=AsyncMock(return_value=True), faces=AsyncMock(return_value=[{'id': 'assistant'}, {'id': 'researcher'}]),
        waiting=AsyncMock(return_value={'items': []}), decide=AsyncMock())
    gateway.for_chat = lambda _: gateway
    async def stream(*args, **kwargs):
        yield 'hello from Bob'
    gateway.stream_turn = Mock(side_effect=stream)
    sessions = SessionMap(tmp_path / 'sessions.db')
    handlers = build_phone_handlers(NS(approvals='decide'), state, sessions, gateway, batch_delay=.001)
    yield handlers, gateway, sessions
    sessions.close()


@pytest.mark.asyncio
async def test_unpaired_no_gateway_and_one_reply_hour_across_restart(state, phone):
    handlers, gateway, sessions = phone
    item = update(22)
    await handlers.text(item, None)
    await handlers.command(update(22, '/status'), None)
    await handlers.media(update(22, media=True), None)
    item.message.reply_text.assert_awaited_once_with(UNPAIRED_REPLY)
    assert not gateway.waiting.called and not gateway.create_conversation.called
    other = ChannelState(state.directory, clock=lambda: state.now[0])
    assert not other.may_refuse(22)
    other.close()
    state.now[0] += 3600
    assert state.may_refuse(22)


@pytest.mark.asyncio
async def test_pair_gate_commands_and_media(state, phone):
    handlers, gateway, sessions = phone
    code, _ = state.pair()
    await handlers.text(update(1, code), None)
    assert state.is_allowed(1) and not gateway.create_conversation.called
    await handlers.command(update(1, '/new'), None)
    assert sessions.conversation_for(1) == 'conversation'
    await handlers.command(update(1, '/agent researcher'), None)
    assert state.face(1) == 'researcher'
    await handlers.command(update(1, '/agent'), None)
    gateway.waiting.return_value = {'items': [
        {'kind':'run','id':'old','status':'completed','summary':'old completed task'},
        {'kind':'run','id':'new','status':'running','summary':'current task'}]}
    status = update(1, '/status')
    await handlers.command(status, None)
    assert 'current task' in status.message.reply_text.call_args.args[0]
    assert 'old completed' not in status.message.reply_text.call_args.args[0]
    await handlers.command(update(1, '/help'), None)
    await handlers.command(update(1, '/stop'), None)
    gateway.stop_turn.assert_awaited()
    media = update(1, media=True)
    await handlers.media(media, None)
    assert 'plain text' in media.message.reply_text.call_args.args[0]
    group = update(1, room_type='group')
    await handlers.text(group, None)
    assert not group.message.reply_text.called


@pytest.mark.asyncio
async def test_no_owner_turn_caps_and_unpair_during_batch(state, phone):
    handlers, gateway, sessions = phone
    pair(state)
    for _ in range(205):
        assert handlers.chat is not None
        from bobclaw_telegram.packaged import Unlimited
        assert Unlimited().check(1) is None
    await handlers.text(update(), None)
    state.unpair(1)
    await asyncio.sleep(.03)
    assert not gateway.create_conversation.called


@pytest.mark.asyncio
async def test_announcement_receipts_survive_restart_per_recipient(state):
    pair(state, 1)
    pair(state, 2)
    items = [{'kind': k, 'id': k, 'status': s, 'summary': 'An action', 'decidable': k == 'approval'}
        for k, s in [('approval', 'pending'), ('question', 'pending'), ('run', 'completed')]]
    gateway = NS(waiting=AsyncMock(return_value={'items': items}))
    send = AsyncMock()
    await Announcer(state, gateway, send, 'decide').poll_once()
    assert send.await_count == 6
    assert [label for label,_ in send.call_args_list[0].args[2]['buttons']]==['Approve','Reject']
    reopened = ChannelState(state.directory)
    await Announcer(reopened, gateway, send, 'decide').poll_once()
    reopened.close()
    assert send.await_count == 6


@pytest.mark.asyncio
async def test_pairing_does_not_replay_what_was_already_there(state):
    pair(state, 1)
    since = state.since(1)
    assert state.since(999) == float('inf')
    items = [{'kind': 'run', 'id': 'old', 'status': 'completed', 'summary': 'Old run', 'decidable': False, 'at': since - 60},
        {'kind': 'approval', 'id': 'stale', 'status': 'pending', 'summary': 'Old approval', 'decidable': True, 'at': since - 5},
        {'kind': 'run', 'id': 'new', 'status': 'completed', 'summary': 'New run', 'decidable': False, 'at': since + 1}]
    gateway = NS(waiting=AsyncMock(return_value={'items': items}))
    send = AsyncMock()
    await Announcer(state, gateway, send, 'decide').poll_once()
    assert len(send.call_args_list)==1 and send.call_args.args[1].endswith('New run')


@pytest.mark.asyncio
async def test_notify_has_no_buttons_and_refuses_callback(state, phone):
    pair(state)
    send = AsyncMock()
    gateway = NS(waiting=AsyncMock(return_value={'items': [{'kind':'approval','id':'a','status':'pending','summary':'action','decidable':True}]}))
    await Announcer(state, gateway, send, 'notify').poll_once()
    assert send.call_args.args[2]['buttons']==[]
    handlers, gateway, sessions = phone
    notify = build_phone_handlers(NS(approvals='notify'), state, sessions, gateway)
    item = update()
    item.callback_query = NS(answer=AsyncMock(), data='approve:123', edit_message_reply_markup=AsyncMock())
    await notify.callback(item, None)
    assert not gateway.decide.called
    state.unpair(1)
    await handlers.callback(item, None)
    assert not gateway.decide.called


def test_logs_redact_token_url_bearer_and_exception():
    token = '123456:private-token'
    record = logging.LogRecord('httpx', 40, '', 1, 'https://api.telegram.org/bot%s/getMe Bearer private-bearer', (token,), (ValueError, ValueError(token), None))
    assert SafeLog(token).filter(record)
    assert token not in record.getMessage() and 'private-bearer' not in record.getMessage()
    assert record.exc_info is None
