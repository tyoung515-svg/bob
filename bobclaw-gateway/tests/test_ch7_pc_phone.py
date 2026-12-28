"""Exercise the real channel HTTP surface and PC store against isolated Postgres."""
import asyncio
from dataclasses import replace
import hashlib
import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

import auth
import channel_auth
import credential_auth
import commands
from app_state import POSTGRES_POOL_KEY
from core import channel_state, credential_state
from core.execution.api import lane_id
from core.execution.models import Authority, ExecutionError
from core.execution.pc import PC
from core.execution.store import Store
from db import _sqlite_connection
import owner_sessions
from routers import channels, pc
from test_wake_postgres import schema, seed_conversation
from tests.test_c7_pc_postgres import signed


@pytest.fixture
async def phone_pc(monkeypatch, tmp_path, channel_control):
    monkeypatch.setenv('BOB_DEFAULT_OWNER', 'owner')
    monkeypatch.setenv('BOB_EXECUTION_BOUNDARY', 'worker')
    monkeypatch.setenv('BOB_LANE_ROOT', str(tmp_path))
    monkeypatch.setenv('GATEWAY_SQLITE_PATH', str(tmp_path / 'gateway.db'))
    monkeypatch.setattr(channel_state, 'STATE', tmp_path / 'paired')
    pair_projection = channel_state.STATE / 'owner' / 'telegram' / 'paired-count.json'
    pair_projection.parent.mkdir(parents=True)
    pair_projection.write_text(json.dumps({'paired_count': 1,
        'pc_pairings': {hashlib.sha256(b'123').hexdigest(): 'a'*32}}))
    monkeypatch.setattr(credential_state, 'enabled', lambda: False)
    monkeypatch.setattr(credential_state, 'require_loaded', lambda: None)
    monkeypatch.setattr(credential_auth, 'require_loaded', lambda: None)
    monkeypatch.setattr(auth.config, 'JWT_SECRET', 'ch7-fixture-jwt-only-not-a-deployed-secret')
    monkeypatch.setattr('core.execution.pc.verify_native', lambda _, signature: signature == 'fixture-native')
    for kind, mode in [('telegram', 'decide'), ('discord', 'notify')]:
        channel_control(kind, kind, mode)

    def headers(kind='telegram', mode='decide', owner='owner'):
        scope = {'may_touch': [], 'may_not_touch': []}
        token = channel_auth.create_channel_token(owner, scope, kind, mode, kind)
        return {'Authorization': 'Bearer ' + token, 'X-Bob-Channel-Account': '123'}

    def portal_headers():
        return {'Authorization': 'Bearer ' + auth.create_portal_token('owner', {'may_touch': []})}

    lane = lane_id()
    await owner_sessions.initialize()
    async with _sqlite_connection() as conn:
        await conn.execute('UPDATE owner_epochs SET epoch=3 WHERE lane=? AND owner=?', (lane, 'owner'))
        await conn.commit()

    async with schema() as pool:
        await Store(pool, lane).initialize()
        app = web.Application(middlewares=[auth.auth_middleware])
        app[POSTGRES_POOL_KEY] = pool
        app.add_routes(channels.router)
        app.add_routes(pc.router)
        app.add_routes(commands.router)
        portal = Authority(lane, 'owner', 'owner', {}, 'portal', credential_epoch=3)
        service = PC(pool)
        turns = []
        async with TestClient(TestServer(app)) as client:
            async with pool.acquire() as conn:
                followed = str(await seed_conversation(conn))
                unfollowed = str(await seed_conversation(conn))
                foreign = str(await seed_conversation(conn, 'other'))
            assert (await client.get('/channel/events', params={'conversation_id': followed}, headers=headers())).status == 200

            async def park(operation, args, key, conversation=followed, actor=portal):
                context = {'authority': actor.as_dict(), 'face_id': 'assistant', 'conversation_id': conversation}
                frames = []
                ready = asyncio.Event()

                def emit(frame):
                    frames.append(frame)
                    ready.set()

                turn = asyncio.create_task(service.request(context, operation, args, key, emit))
                turns.append(turn)
                await asyncio.wait_for(ready.wait(), 3)
                if turn.done():
                    await turn
                return frames[0]['approval_id'], turn, frames

            async def decide(request_id, decision='allow_once', bearer=None):
                response = await client.post('/channel/pc-requests/' + request_id + '/decide',
                                             json={'decision': decision}, headers=bearer or headers())
                return response.status, await response.json()

            try:
                yield SimpleNamespace(pool=pool, client=client, headers=headers, portal=portal, service=service,
                                      park=park, decide=decide, followed=followed, unfollowed=unfollowed, foreign=foreign,
                                      pair_projection=pair_projection, portal_headers=portal_headers)
            finally:
                for turn in turns:
                    if not turn.done():
                        turn.cancel()
                await asyncio.gather(*turns, return_exceptions=True)


async def test_pc_channel_decision_boundaries_and_real_phone_fixture(phone_pc):
    h = phone_pc
    command, _, wait_frames = await h.park('pc.run', {'shell': 'cmd', 'argv': ['/C', 'echo fixture'],
        'cwd': r'C:\fixture', 'timeout_s': 20}, 'command')
    read, rejected_turn, _ = await h.park('pc.read', {'path': r'C:\fixture\hello.txt'}, 'read')
    info, _, _ = await h.park('pc.info', {}, 'info')
    folder, _, _ = await h.park('pc.list', {'path': r'C:\fixture'}, 'folder')
    long_command, _, _ = await h.park('pc.run', {'shell': 'cmd', 'argv': ['/C', 'x' * 1700],
        'cwd': r'C:\fixture', 'timeout_s': 20}, 'long')
    unfollowed, _, _ = await h.park('pc.info', {}, 'other-conversation', h.unfollowed)
    foreign, _, _ = await h.park('pc.info', {}, 'other-owner', h.foreign,
                                replace(h.portal, owner='other', actor='other'))

    decide_cards = await (await h.client.get('/channel/waiting', headers=h.headers())).json()
    notify = h.headers('discord', 'notify')
    notify_cards = await (await h.client.get('/channel/waiting', headers=notify)).json()
    assert {item['id'] for item in decide_cards['items']} == {command, read, info, folder, long_command}
    assert {item['id'] for item in decide_cards['items'] if item['data']['decidable']} == {command, read, info, folder}
    assert all(not item['data']['decidable'] for item in notify_cards['items'])
    assert (await h.decide(command, bearer=notify))[0] == 403
    assert (await h.decide(command, bearer=h.headers(owner='other')))[0] == 401
    for identifier in (foreign, unfollowed):
        assert (await h.decide(identifier)) == (404, {'error': {'code': 'pc_request_not_found'}})
    assert (await h.decide(long_command)) == (403, {'error': {'code': 'pc_request_app_only'}})
    for path in ('pending', 'claim', 'receipt', 'end', 'open-grant', 'extend-grant'):
        assert (await h.client.post('/api/pc/' + path, headers=h.headers(), json={'contract_version': 2})).status == 403
    for decision in ('allow_task', 'allow_yolo', 'extend_grant'):
        assert (await h.decide(command, decision))[0] == 422

    results = await asyncio.gather(h.decide(command), h.decide(command))
    approved, late = sorted(results)
    assert approved[0] == 200 and approved[1]['status'] == 'awaiting_pc'
    assert late == (409, {'error': {'code': 'pc_request_already_decided'}})
    channel_state.control_path('owner', 'discord').write_text(json.dumps(
        {'enrolled': True, 'generation': 'discord', 'approvals': 'decide'}))
    status, rejected = await h.decide(read, 'deny', h.headers('discord'))
    assert status == 200 and rejected['status'] == 'denied'
    assert rejected['decision_channel'] == 'discord'
    result = await asyncio.wait_for(rejected_turn, 2)
    assert result['status'] == 'denied'
    assert result['authorization']['decision'] == 'deny'
    assert result['authorization']['channel'] == 'discord'
    assert result['authorization']['mode'] == 'unknown'
    assert result['authorization']['waited_ms'] >= 0
    await h.pool.execute('UPDATE pc_requests SET expires_at=0 WHERE id=$1', info)
    status, expired = await h.decide(info)
    assert status == 409 and expired['error']['code'] == 'pc_request_expired'
    async with _sqlite_connection() as conn:
        rows = await (await conn.execute("SELECT principal,account_id_stated,account_verified_by_gateway,resource,outcome FROM channel_decisions WHERE outcome IN ('awaiting_pc','denied')")).fetchall()
    assert {row[4] for row in rows} == {'awaiting_pc', 'denied'}
    assert {row[:3] for row in rows} == {('channel:telegram:owner', '123', 0), ('channel:discord:owner', '123', 0)}
    assert {json.loads(row[3])['request_id'] for row in rows} == {command, read}

    fixture_path = Path(__file__).resolve().parents[2] / 'bobclaw-telegram/tests/ch7_pc_gateway.json'
    if os.environ.get('CH7_DUMP_PHONE_FIXTURE') == '1':
        fixture = {'decide': decide_cards, 'notify': notify_cards, 'approved': approved[1],
                   'rejected': rejected, 'late': late[1], 'expired': expired, 'wait': wait_frames[0]}
        fixture_path.write_text(json.dumps(fixture, indent=2) + '\n', encoding='utf-8')


async def test_pc_once_requires_native_claim_and_cannot_cover_the_next_request(phone_pc):
    h = phone_pc
    first, turn, events = await h.park('pc.info', {}, 'first')
    queue = await h.service.command(h.portal, 'pc.pending', {})
    row = queue['requests'][0]
    claim = signed(row, 'pc.claim')
    claim['payload']['authorization'] = 'phone_once'
    with pytest.raises(ExecutionError, match='pc_phone_approval_required'):
        await h.service.command(h.portal, 'pc.claim', claim)
    assert (await h.decide(first))[0] == 200
    queue = await h.service.command(h.portal, 'pc.pending', {})
    decision = queue['request_decisions'][0]
    assert (decision['id'], decision['task_id'], decision['args_sha256']) == (first, row['task_id'], row['args_sha256'])
    assert decision['phone_decision']['channel'] == 'telegram'
    assert queue['requests'][0] == row  # Legacy native parser is strict.
    for _ in range(100):
        if any(frame['phase'] == 'native_claim' for frame in events):
            break
        await asyncio.sleep(.01)
    assert any(frame['phase'] == 'native_claim' for frame in events)
    assert not turn.done()
    with pytest.raises(ExecutionError, match='native_signature_required'):
        await h.service.command(h.portal, 'pc.claim', {**claim, 'signature': 'wrong'})
    assert (await h.service.command(h.portal, 'pc.claim', claim))['claimed']
    with pytest.raises(ExecutionError, match='pc_request_not_pending'):
        await h.service.command(h.portal, 'pc.claim', claim)
    await h.service.command(h.portal, 'pc.receipt', signed(row, 'pc.receipt', {'status': 'done'}))
    assert (await asyncio.wait_for(turn, 2))['status'] == 'done'
    assert events[-1]['waiting'] is False

    second, next_turn, next_events = await h.park('pc.info', {}, 'second')
    row2 = (await h.service.command(h.portal, 'pc.pending', {}))['requests'][0]
    assert row2['task_id'] == row['task_id'] and row2['id'] != first
    assert row2['args_sha256'] == row['args_sha256'] and next_events[0]['phase'] == 'approval'
    claim2 = signed(row2, 'pc.claim')
    claim2['payload']['authorization'] = 'phone_once'
    with pytest.raises(ExecutionError, match='pc_phone_approval_required'):
        await h.service.command(h.portal, 'pc.claim', claim2)
    assert (await h.decide(second, 'deny'))[0] == 200
    assert (await asyncio.wait_for(next_turn, 2))['status'] == 'denied'


async def test_a_pc_card_fault_does_not_take_down_the_phone_feed_or_the_app_queue(phone_pc, monkeypatch):
    # Review, 2026-11-23: both reads are additions to paths the owner already depends on.
    request_id, _, _ = await phone_pc.park('pc.info', {}, 'r' * 32)

    async def broken(*args, **kwargs):
        raise RuntimeError('injected fault')

    monkeypatch.setattr(PC, 'phone_cards', broken)
    response = await phone_pc.client.get('/channel/waiting', headers=phone_pc.headers())
    assert response.status == 200 and isinstance((await response.json())['items'], list)

    class Pool:
        def __init__(self, pool):
            self.pool = pool

        def __getattr__(self, name):
            return getattr(self.pool, name)

        async def fetch(self, query, *args):
            if 'phone_decision IS NOT NULL' in query:
                raise RuntimeError('injected fault')
            return await self.pool.fetch(query, *args)

    pending = await PC(Pool(phone_pc.pool)).command(phone_pc.portal, 'pc.pending', {})
    assert [row['id'] for row in pending['requests']] == [request_id] and pending['request_decisions'] == []


async def test_channel_replays_failure_without_private_metadata(phone_pc):
    from core.backends.provider_failure import reply_failure
    from routers.chat import _save_message
    h = phone_pc
    problem = reply_failure("model_unreachable", partial=True)
    await _save_message(h.pool, h.followed, "assistant", "First words",
                        {"failure": problem, "tool_ledger": "private"})
    result = await h.client.get('/channel/events', params={'conversation_id': h.followed}, headers=h.headers())
    reply, = [item for item in (await result.json())['events'] if item['kind'] == 'reply']
    assert reply['data'] == {'content': 'First words', 'failure': problem}
