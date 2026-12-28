"""PC1 regression tests at the real command, task, and native poll boundaries."""
import asyncio
from dataclasses import replace
import hashlib
import json
from pathlib import Path
import time

from aiohttp import web
import pytest

import commands
from core import channel_state
from core.execution import pc_modes
from core.execution.models import ExecutionError
from routers.execution import chat_pc_fields
from tests.test_ch7_pc_phone import phone_pc
from tests.test_c7_pc_postgres import signed

FIXTURE = json.loads((Path(__file__).with_name('pc1_receipt_evidence.json')).read_text(encoding='utf-8'))
SESSION = 'e' * 32


async def command(h, text, bearer=None, conversation=None, surface='phone'):
    response = await h.client.post('/commands/run', headers=bearer or h.headers(), json={
        'text': text, 'conversation_id': conversation or h.followed, 'surface': surface,
    })
    return response.status, await response.json()


async def poll(h, *, conversations=None, acks=None, enabled=True):
    return await h.service.command(h.portal, 'pc.pending', {'mode_sync': {
        'scope': json.dumps([h.portal.lane, h.portal.owner, 3], separators=(',', ':')),
        'session': SESSION, 'enabled': enabled, 'conversations': conversations or {}, 'acks': acks or {},
    }})


async def test_pc1_app_and_paired_turn_share_task_but_notify_and_delegates_do_not(phone_pc):
    h = phone_pc
    current = dict(sub='owner', token_type='channel', jti='channel-jti', exp=int(time.time()) + 60,
                   channel_kind='telegram', channel_generation='telegram', approvals='decide',
                   channel_account_stated='123')
    context = await chat_pc_fields(current, h.followed, 'assistant')
    from core.execution.models import Authority
    actor = Authority(**context['pc_context']['authority'])
    assert actor.actor == 'channel-jti' and actor.pc_pairing_generation
    owner_id, _, _ = await h.park('pc.info', FIXTURE['info_args'], 'app')
    phone_id, _, _ = await h.park('pc.info', FIXTURE['info_args'], 'phone', actor=actor)
    notify = replace(actor, actor='notify-token', pc_pairing_generation='')
    isolated_id, _, _ = await h.park('pc.info', FIXTURE['info_args'], 'notify', actor=notify)
    delegate = replace(h.portal, actor='delegate', token_type='agent')
    delegated_id, _, _ = await h.park('pc.info', FIXTURE['info_args'], 'delegate', actor=delegate)
    rows = {row['id']: row for row in (await poll(h))['requests']}
    assert rows[owner_id]['task_id'] == rows[phone_id]['task_id']
    assert len({rows[k]['task_id'] for k in (owner_id, isolated_id, delegated_id)}) == 3
    with pytest.raises(ExecutionError, match='pc_phone_conversation_unavailable'):
        await h.service.task(actor, 'assistant', h.unfollowed, phone=pc_modes.turn_origin(actor))
    with pytest.raises(ExecutionError, match='conversation_not_found'):
        await h.service.task(actor, 'assistant', h.foreign, phone=pc_modes.turn_origin(actor))
    projection = json.loads(h.pair_projection.read_text())
    projection['pc_pairings'][hashlib.sha256(b'456').hexdigest()] = 'c'*32
    projection['paired_count'] = 2
    h.pair_projection.write_text(json.dumps(projection))
    second = await chat_pc_fields({**current, 'channel_account_stated':'456'}, h.followed, 'assistant')
    other_phone = Authority(**second['pc_context']['authority'])
    assert other_phone.pc_pairing_generation != actor.pc_pairing_generation
    with pytest.raises(ExecutionError, match='pc_phone_conversation_unavailable'):
        await h.service.task(other_phone, 'assistant', h.followed, phone=pc_modes.turn_origin(other_phone))


async def test_pc1_slash_forms_confirm_cancel_expiry_and_connection(phone_pc, monkeypatch):
    h = phone_pc
    async def installation(*_):
        return web.json_response({'pc': {'connected': False}})
    monkeypatch.setattr(commands.execution, 'proxy', installation)
    assert (await command(h, '/pc'))[1]['reply'] == 'PC mode: unknown. Folder: None. Time left: unknown. Windows app: disconnected.'
    folder = FIXTURE['folder']
    assert 'disconnected' in (await command(h, f'/pc approve {folder}'))[1]['reply']
    await poll(h)
    assert (await command(h, '/pc'))[1]['reply'] == 'PC mode: Off. Folder: None. Time left: 0m 0s. Windows app: connected.'
    assert (await command(h, '/pc', h.portal_headers(), surface='app'))[1]['action'] == {'type': 'open_pc_access'}
    assert 'folder is needed' in (await command(h, '/pc approve'))[1]['reply']
    assert 'paired decide' in (await command(h, '/pc auto', h.headers('discord','notify')))[1]['reply']
    assert (await command(h, '/pc', conversation=h.foreign))[0] == 404
    await poll(h, enabled=False)
    assert 'turned off' in (await command(h, f'/pc approve {folder}'))[1]['reply']
    await poll(h)
    for mode in ('approve', 'auto', 'off'):
        local = {h.followed: {'revision': 2, 'last_folder': folder}}
        await poll(h, conversations=local)
        result = await command(h, f'/pc {mode}')
        assert f'PC {mode.title()} recorded.' in result[1]['reply']
        [decision] = (await poll(h, conversations=local))['mode_sync']['decisions']
        assert decision['mode'] == mode
        assert decision['folder'] == (None if mode == 'off' else folder)
        assert decision['origin']['channel'] == 'telegram'
        assert decision['origin']['account_id_stated'] == '123'
        await poll(h, conversations=local, acks={decision['id']: 'applied'})
    _, yolo = await command(h, f'/pc yolo "{folder}"')
    assert '30 minutes' in yolo['reply']
    assert [c['label'] for c in yolo['choices']] == ['Confirm','Cancel']
    assert (await poll(h, conversations=local))['mode_sync']['decisions'] == []
    assert (await command(h, yolo['choices'][1]['command']))[1]['reply'] == 'PC Yolo cancelled.'
    assert 'expired or' in (await command(h, yolo['choices'][0]['command']))[1]['reply']
    _, stale = await command(h, '/pc yolo')
    old_id = stale['choices'][0]['command'].split()[-1]
    await h.pool.execute('UPDATE pc_mode_decisions SET expires_at=0 WHERE id=$1', old_id)
    assert 'expired or' in (await command(h, stale['choices'][0]['command']))[1]['reply']
    _, fresh = await command(h, '/pc yolo')
    assert 'recorded' in (await command(h, fresh['choices'][0]['command']))[1]['reply']
    [decision] = (await poll(h, conversations=local))['mode_sync']['decisions']
    assert decision['created_at'] <= decision['confirmed_at'] < decision['expires_at']
    assert decision['folder'] == folder
    grant = {'revision': 3, 'last_folder': folder, 'grant': {
        'mode': 'yolo', 'folder': folder, 'until': int(time.time()) + 1800, 'origin_id': decision['id'],
    }}
    await poll(h, conversations={h.followed: grant}, acks={decision['id']: 'applied'})
    assert 'PC mode: Yolo.' in (await command(h, '/pc'))[1]['reply']


@pytest.mark.parametrize('revoke', ['unpair','link'])
async def test_pc1_unpair_or_revoked_link_ends_phone_setting(phone_pc, revoke):
    h = phone_pc
    await poll(h)
    await command(h, f"/pc auto {FIXTURE['folder']}")
    [decision] = (await poll(h))['mode_sync']['decisions']
    snapshot = {h.followed: {'revision': 1, 'last_folder': FIXTURE['folder'], 'grant': {
        'mode': 'auto', 'folder': FIXTURE['folder'], 'until': int(time.time()) + 7200, 'origin_id': decision['id'],
    }}}
    await poll(h, conversations=snapshot, acks={decision['id']: 'applied'})
    active_id, active_turn, _ = await h.park('pc.info', FIXTURE['info_args'], 'automatic-before-revoke')
    active = next(row for row in (await poll(h, conversations=snapshot))['requests'] if row['id']==active_id)
    automatic = signed(active, 'pc.claim')
    automatic['payload']['grant_decision_id'] = decision['id']
    assert (await h.service.command(h.portal, 'pc.claim', automatic))['claimed']
    await h.service.command(h.portal, 'pc.receipt', signed(active, 'pc.receipt', {'status':'done'}))
    assert (await asyncio.wait_for(active_turn, 2))['status'] == 'done'

    native_id, turn, _ = await h.park('pc.info', FIXTURE['info_args'], 'manual-after-revoke')
    request = next(row for row in (await poll(h, conversations=snapshot))['requests'] if row['id']==native_id)
    claim = signed(request, 'pc.claim')
    claim['payload']['grant_decision_id'] = decision['id']
    if revoke == 'unpair':
        h.pair_projection.write_text('{"paired_count":0,"pc_pairings":{}}')
    else:
        channel_state.control_path('owner','telegram').write_text(
            '{"enrolled":false,"generation":"revoked","approvals":"decide"}')
    reply = await poll(h, conversations=snapshot)
    assert reply['mode_sync']['revoked'] == [decision['id']]
    with pytest.raises(ExecutionError, match='pc_phone_authority_ended'):
        await h.service.command(h.portal, 'pc.claim', claim)
    assert (await h.service.command(h.portal, 'pc.claim', signed(request, 'pc.claim')))['claimed']
    await h.service.command(h.portal, 'pc.receipt', signed(request, 'pc.receipt', {'status': 'done'}))
    assert (await asyncio.wait_for(turn, 2))['status'] == 'done'


@pytest.mark.parametrize('op,args,shown', [
    ('pc.list', FIXTURE['list_args'], 'Path:'),
    ('pc.write', {'path': FIXTURE['folder'] + r'\pc1.txt', 'content': 'private ' * 2000}, 'Write size: 16000 bytes'),
    ('pc.open', {'path': FIXTURE['folder'] + r'\pc1.txt'}, 'Path:'),
])
async def test_pc1_new_one_time_operations_and_phone_receipt(phone_pc, op, args, shown):
    h = phone_pc
    req, turn, _ = await h.park(op, args, op)
    cards = await (await h.client.get('/channel/waiting', headers=h.headers())).json()
    [card] = [item['data'] for item in cards['items'] if item['id'] == req]
    assert card['decidable'] and shown in card['details'] and 'private ' not in card['details']
    assert (await h.decide(req))[0] == 200
    queue = await poll(h)
    [request] = [r for r in queue['requests'] if r['id'] == req]
    [decision] = queue['request_decisions']
    claim = signed(request, 'pc.claim')
    claim['payload']['authorization'] = 'phone_once'
    assert (await h.service.command(h.portal, 'pc.claim', claim))['claimed']
    receipt = signed(request, 'pc.receipt', {'status': 'done'})
    receipt['payload']['authorization'] = {
        'decision':'phone_once','mode':'approve','channel':'telegram',
        'decided_at_ms':round(decision['phone_decision']['decided_at'] * 1000),
    }
    assert (await h.service.command(h.portal, 'pc.receipt', receipt))['recorded']
    result = await asyncio.wait_for(turn, 2)
    assert result['authorization']['decision'] == 'phone_once'
    assert result['authorization']['mode'] == 'approve'
    assert result['authorization']['channel'] == 'telegram'
    assert result['authorization']['waited_ms'] >= 0


async def test_pc1_malformed_mode_sync_and_ended_decision_leave_ordinary_reply_intact(phone_pc, monkeypatch):
    h = phone_pc
    await poll(h)
    await command(h, f"/pc approve {FIXTURE['folder']}")
    await h.service.command(h.portal, 'pc.end', {'conversation_id': h.followed})
    assert (await poll(h))['mode_sync']['decisions'] == []
    from aiohttp.test_utils import TestServer
    from routers import chat

    ready = asyncio.Event()
    request_ids = []
    assistant_reply = 'The Windows app approved and completed the request.'

    def wait_frame(frame):
        if frame['waiting'] and not request_ids:
            request_ids.append(frame['approval_id'])
            ready.set()

    async def upstream(http_request):
        payload = await http_request.json()
        outcome = await h.service.request(payload['pc_context'], 'pc.info', FIXTURE['info_args'], 'fault', wait_frame)
        assert outcome['status'] == 'done' and outcome['authorization']['decision'] == 'allow_once'
        events = [{'type':'chunk','content':assistant_reply}, {'type':'message_complete'}]
        return web.Response(text=''.join(f'data: {json.dumps(frame)}\n\n' for frame in events),
                            content_type='text/event-stream')

    app = web.Application()
    app.router.add_post('/api/chat', upstream)
    async with TestServer(app) as server:
        monkeypatch.setattr(chat.config, 'CORE_URL', str(server.make_url('/')))
        from unittest.mock import AsyncMock
        emit = AsyncMock()
        turn = asyncio.create_task(chat.run_conversation_turn(
            emit, h.followed, {'content':'Read the PC hardware summary.'}, {}, h.pool, 'owner',
            token_claims={'sub':'owner','token_type':'portal','exp':int(time.time())+60,
                          'jti':'fixture-portal'}, vetted_face_id='assistant'))
        try:
            await asyncio.wait_for(ready.wait(), 3)
            queue = await h.service.command(h.portal, 'pc.pending', {'mode_sync': 'malformed'})
            assert 'mode_sync' not in queue
            [request] = [row for row in queue['requests'] if row['id'] == request_ids[0]]
            assert (await h.service.command(h.portal, 'pc.claim', signed(request, 'pc.claim')))['claimed']
            receipt = signed(request, 'pc.receipt', {'status': 'done'})
            receipt['payload']['authorization'] = {'decision':'allow_once', 'mode':'approve', 'channel':None,
                                                   'decided_at_ms':int(time.time() * 1000)}
            assert (await h.service.command(h.portal, 'pc.receipt', receipt))['recorded']
            await asyncio.wait_for(turn, 3)
        finally:
            if not turn.done():
                turn.cancel()
                await asyncio.gather(turn, return_exceptions=True)

    assert (await h.pool.fetchval("""SELECT content FROM messages
        WHERE conversation_id=$1::text::uuid AND role='assistant'""", h.followed)) == assistant_reply
    assert emit.await_args.args[0]['message_id']


@pytest.mark.parametrize('decision,mode,channel', [
    (*authorization.values(), None) for authorization in FIXTURE['native_authorizations']
] + [('allow_task','auto',None), ('deny','approve',None), ('automatic','yolo','telegram')])
def test_pc1_tool_authorization_projects_signed_decision_mode_and_wait(decision, mode, channel):
    from core.execution.pc import result_authorization
    receipt = FIXTURE['old_receipt']
    at = receipt['payload']['iat']
    result = result_authorization({'state':'done','created_at':at-3.25,'receipt':{
        **receipt, 'payload':{**receipt['payload'], 'authorization':{
            'decision':decision,'mode':mode,'channel':channel,'decided_at_ms':at*1000,
        }},
    }})
    assert result == {'decision':decision,'mode':mode,'channel':channel,'waited_ms':3250}


def test_pc1_legacy_receipt_does_not_guess_authorization():
    from core.execution.pc import result_authorization
    assert result_authorization({'state':'done','receipt':FIXTURE['old_receipt']}) == {
        'decision':'unknown','mode':'unknown','channel':None,'waited_ms':None,
    }


async def test_removed_app_phone_ends_only_its_pc_mode(phone_pc, channel_control):
    h = phone_pc
    channel_control('app', 'app')
    await h.pool.execute("""INSERT INTO phone_devices(id,lane,owner,endpoint_id,name,role,allowed_at)
        VALUES (123,$1,'owner','test','Test phone','approve',now())""", h.portal.lane)
    headers = h.headers('app')
    assert (await h.client.get('/channel/events', params={'conversation_id': h.followed}, headers=headers)).status == 200
    await poll(h)
    await command(h, f"/pc auto {FIXTURE['folder']}", headers)
    [decision] = (await poll(h))['mode_sync']['decisions']
    assert decision['origin']['channel'] == 'app'
    snapshot = {h.followed: {'revision': 1, 'grant': {
        'mode': 'auto', 'folder': FIXTURE['folder'], 'until': int(time.time()) + 7200, 'origin_id': decision['id'],
    }}}
    synced = await poll(h, conversations=snapshot, acks={decision['id']: 'applied'})
    assert not synced['mode_sync']['revoked']
    await h.pool.execute("UPDATE phone_devices SET removed_at=now() WHERE id=123")
    assert (await poll(h, conversations=snapshot))['mode_sync']['revoked'] == [decision['id']]
