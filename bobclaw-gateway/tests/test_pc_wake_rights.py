"""A timer or another wake acts on the owner's PC with the rights of whoever caused it, not as the owner."""
import asyncio
import json
from types import SimpleNamespace

import pytest

import channel_auth
from config import config
from core.config import config as core_config
from core.execution import chat_records, pc_link, timer_context
from core.execution.models import Authority
from core.execution.pc import PC, verify_native
from core.tools.wakes import wake_timer_set
from tests.test_pc_link import App
from tests.test_wake_turns_postgres import core, db, gateway, send, socket  # noqa: F401

SECRET = 'wk3-fixture-secret'
SCOPE = {'may_touch': [], 'may_not_touch': []}


async def wake(db, core, monkeypatch, token, *, phone, between=None):  # noqa: F811
    """One turn with `token` sets a timer; returns the turn, the woken turn and the step it asks of the PC."""
    pool, scope = db
    monkeypatch.setattr(pc_link, 'server_install', lambda: True)
    monkeypatch.setattr('core.execution.pc.verify_native', verify_native)
    monkeypatch.setattr(chat_records, 'POOL', pool)
    monkeypatch.setattr(config, 'BOBCLAW_SECRET', SECRET)
    monkeypatch.setattr(core_config, 'BOBCLAW_SECRET', SECRET)
    pc_link.LIVE.clear()
    pc = SimpleNamespace(portal=Authority(scope.lane, 'owner', 'owner', {}, 'portal', credential_epoch=7), service=PC(pool), pool=pool)
    app = App(pc)
    await app.check(mode='yolo')
    async with gateway(pool) as (client, _):
        async with await socket(client, phone, token=token) as ws:
            await send(ws, scope, 'Set a timer, then run it on my PC.', phone=phone)
            first = await core.next()
            envelope = timer_context.verified(first, SECRET)
            tokens = timer_context.current.set(envelope), timer_context.call_id.set('c1')
            try:
                assert (await wake_timer_set.ainvoke({'note': 'Run it on the PC now.', 'after_seconds': 5})).get('timer_id')
            finally:
                timer_context.current.reset(tokens[0])
                timer_context.call_id.reset(tokens[1])
            if between:
                await between(pool, scope)
            woken = await asyncio.wait_for(core.entered.get(), 30)
            context = woken['pc_context']
            turn = asyncio.create_task(pc.service.request(context, 'pc.run', {'command': 'echo woken', 'cwd': '.', 'timeout_s': 20}, None))
            try:
                async with asyncio.timeout(5):
                    while not (rows := (await app.check())['requests']):
                        if turn.done():
                            return first, woken, turn.exception() or turn.result()
                        await asyncio.sleep(.02)
                return first, woken, rows[0]
            finally:
                turn.cancel()
                await asyncio.gather(turn, return_exceptions=True)


async def test_the_owners_own_timer_works_like_the_owner(db, core, monkeypatch):  # noqa: F811
    from tests.test_wake_turns_postgres import token_for
    first, woken, row = await wake(db, core, monkeypatch, token_for(False), phone=False)
    assert first['timer_context']['caller'] == 'owner_chat' and row['principal'] == 'owner'
    # Stop on the PC counts for a wake too: it goes on only when the owner wrote after the Stop.
    assert woken['pc_context']['began'] <= first['pc_context']['began'] + 1


@pytest.mark.parametrize('who', ['notify', 'chat-only'])
async def test_a_wake_from_somebody_without_the_right_is_a_stranger(db, core, monkeypatch, channel_control, who):  # noqa: F811
    pool, scope = db
    if who == 'notify':
        channel_control('telegram', 'gen2', 'notify')
        token = channel_auth.create_channel_token('owner', SCOPE, 'telegram', 'notify', 'gen2')
    else:
        channel_control('app', 'gen3', 'decide')
        token = channel_auth.create_channel_token('owner', SCOPE, 'app', 'decide', 'gen3')
        await pool.execute("""INSERT INTO phone_devices(id,lane,owner,endpoint_id,name,role,allowed_at)
            VALUES(1234,$1,'owner','x','tablet','chat',now())""", scope.lane)
    _, woken, row = await wake(db, core, monkeypatch, token, phone=True)
    assert woken['pc_context']['authority']['actor'] != 'owner'
    assert row['principal'] != 'owner', row


@pytest.mark.parametrize('removed', [False, True])
async def test_a_wake_from_a_phone_lasts_as_long_as_the_phone(db, core, monkeypatch, channel_control, removed):  # noqa: F811
    pool, scope = db
    channel_control('app', 'gen3', 'decide')
    await pool.execute("""INSERT INTO phone_devices(id,lane,owner,endpoint_id,name,role,allowed_at)
        VALUES(1234,$1,'owner','x','phone','approve',now())""", scope.lane)
    token = channel_auth.create_channel_token('owner', SCOPE, 'app', 'decide', 'gen3')
    seen = {}

    async def between(pool, scope):
        seen['origin'] = json.loads(await pool.fetchval('SELECT creator_ref FROM conversation_wake_timers'))
        if removed:
            await pool.execute('UPDATE phone_devices SET removed_at=now()')
    _, woken, row = await wake(db, core, monkeypatch, token, phone=True, between=between)
    authority = woken['pc_context']['authority']
    assert bool(authority.get('pc_pairing_generation')) is not removed
    if removed:
        assert row['principal'] != 'owner', row
    else:
        assert seen['origin']['pc_pairing_generation'] == authority['pc_pairing_generation']


@pytest.mark.parametrize('role,counts', [('chat', False), ('approve', True)])
async def test_only_a_phone_that_may_decide_ends_a_stop_with_its_message(db, core, monkeypatch, channel_control, role, counts):  # noqa: F811
    """A Stop on the PC ends for the owner's timers when he writes again, not when a phone that may only chat does."""
    from tests.test_wake_turns_postgres import token_for
    pool, scope = db
    written = []

    async def a_phone_writes(pool, scope):
        channel_control('app', 'gen3', 'decide')
        await pool.execute("""INSERT INTO phone_devices(id,lane,owner,endpoint_id,name,role,allowed_at)
            VALUES(1234,$1,'owner','x','tablet',$2,now())""", scope.lane, role)
        token = channel_auth.create_channel_token('owner', SCOPE, 'app', 'decide', 'gen3')
        async with gateway(pool) as (client, _):
            async with await socket(client, True, token=token) as ws:
                await send(ws, scope, 'Hello from the tablet.', phone=True)
                await core.next()
        written.append(await pool.fetchval("""SELECT extract(epoch FROM created_at)::float8 FROM messages
            WHERE conversation_id=$1 AND role='user' ORDER BY created_at DESC LIMIT 1""", scope.conversation_id))

    _, woken, _ = await wake(db, core, monkeypatch, token_for(False), phone=False, between=a_phone_writes)
    assert (woken['pc_context']['began'] >= round(written[0], 3)) is counts


async def test_what_is_not_known_or_mixed_gets_the_fewest_rights(monkeypatch):
    me = Authority('lane', 'owner', 'owner', {}, 'portal')
    assert await timer_context.wake_rights(None, me, {'owner_chat'}) == me
    for origins in (set(), {None}, {'{'}, {'[]'}, {'owner_chat', '{"actor":"helper"}'}, {'{"channel_principal":"channel:app:owner"}'}):
        assert (await timer_context.wake_rights(None, me, origins)).actor != 'owner', origins
