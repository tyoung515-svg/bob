import asyncio
import json
import os
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

import jwt
import pytest
from aiohttp import web

import auth
import channel_auth
from core import channel_state, credential_state
from routers import approvals


@pytest.mark.skipif(os.name != 'posix', reason='POSIX control file ownership')
def test_reject_non_root_channel_control(channel_control):
    channel_control('telegram', 'generation', uid=1000)
    with pytest.raises(ValueError, match='unsafe channel control'):
        channel_state.read_control('owner', 'telegram')


@pytest.mark.asyncio
async def test_phone_preferences_catalog_pins_clear_stale_effort_and_next_relay(claims, monkeypatch):
    from uuid import uuid4
    from aiohttp.test_utils import TestClient, TestServer
    from app_state import CONVERSATION_STATE_KEY, POSTGRES_POOL_KEY, get_conversation_session
    from routers import chat, conversation_preferences as prefs, conversations, execution, models
    import credential_auth
    monkeypatch.setattr(credential_auth, 'require_loaded', lambda: None)
    old, new = str(uuid4()), str(uuid4())
    empty = dict(face_id='assistant', backend_preference=None, model_preference=None,
                 effort_preference=None, effort_backend=None)
    conversations_db = {old: dict(empty), new: dict(empty)}
    available = [
        {'backend': 'claude_code', 'available': True, 'model': 'sonnet',
         'choices': [{'model': 'sonnet', 'label': 'Sonnet', 'default': True},
                     {'model': 'opus', 'label': 'Opus', 'default': False}]},
        {'backend': 'deepseek_v4_flash', 'available': True, 'model': 'flash',
         'choices': [{'model': 'flash', 'label': 'Flash', 'default': True}]},
        {'backend': 'openai_codex', 'available': True, 'model': 'gpt-first',
         'reasoning_efforts': {'gpt-first': ['low'], 'gpt-second': ['high', 'ultra']},
         'choices': [{'model': 'gpt-first', 'label': 'GPT First', 'default': True},
                     {'model': 'gpt-second', 'label': 'GPT Second', 'default': False}]},
    ]
    agent = {'id': 'assistant', 'effective': {'backend': 'deepseek_v4_flash', 'model': 'flash'},
             'source': 'agent', 'runnable': True}
    async def core_catalog(method, path):
        return available if path == '/api/models/available' else {'faces': [agent]}

    class Pool:
        async def fetchrow(self, query, *args):
            if 'agent_run_steps' in query or str(args[0]) not in conversations_db:
                return None
            row = conversations_db[str(args[0])]
            if query.startswith('UPDATE'):
                assert args[1] == 'owner'
                assert list(args[6:]) == [row[key] for key in
                    ('backend_preference','model_preference','effort_backend','effort_preference','face_id')]
                row.update(backend_preference=args[2], model_preference=args[3],
                           effort_backend=args[4], effort_preference=args[5])
                return {'id': args[0]}
            return {**row, 'project_name': None, 'profile': None, 'locale': None}

    monkeypatch.setattr(prefs, '_proxy_json', core_catalog)
    monkeypatch.setattr(models, '_proxy_json', core_catalog)
    app = web.Application(middlewares=[auth.auth_middleware])
    app[POSTGRES_POOL_KEY] = Pool()
    app[CONVERSATION_STATE_KEY] = {}
    app.add_routes(conversations.router)
    path = f'/conversations/{old}/preferences'
    headers = {'Authorization': 'Bearer ' + claims[0], 'X-Bob-Channel-Account': '123'}
    async with TestClient(TestServer(app)) as client:
        async def request(method, path=path, **kwargs):
            async with client.request(method, path, headers=headers, **kwargs) as result:
                return result.status, await result.json()

        status, data = await request('GET')
        assert status == 200 and data['effective']['source'] == 'agent'
        expected = [(row['backend'], choice['model']) for row in available for choice in row['choices']]
        assert [(item['backend'], item['model']) for item in data['choices']] == expected
        status, result = await request('PATCH', json={'effort': 'high'})
        assert status == 400 and 'has no reasoning effort' in result['error']['detail']
        assert conversations_db[old] == empty

        pair = {'backend': 'claude_code', 'model': 'opus'}
        status, result = await request('PATCH', json={'model': pair})
        assert status == 200 and result['effective']['source'] == 'conversation'
        status, result = await request('PATCH', json={'effort': 'xhigh'})
        assert status == 200 and result['effort']['value'] == 'xhigh'
        fresh = (await request('GET', f'/conversations/{new}/preferences'))[1]
        assert fresh['effective']['model'] == 'flash' and fresh['effort']['value'] is None

        available[0].update(available=False, reason='Claude sign-in expired')
        status, rejected = await request('PATCH', json={'model': pair})
        assert status == 400 and 'Claude sign-in expired' in rejected['error']['detail']
        available[0]['available'] = True

        captured = []
        async def core_chat(request):
            captured.append(await request.json())
            events = [{'type': 'message_complete'}]
            if captured[-1]['backend'] == 'openai_codex':
                events.insert(0, {'type': 'model_observation', 'backend': 'openai_codex',
                    'model': 'gpt-second', 'reasoning_effort': {'requested': 'high', 'applied': False}})
            return web.Response(text=''.join('data: ' + json.dumps(event) + '\n\n' for event in events),
                                content_type='text/event-stream')
        core = web.Application()
        core.router.add_post('/api/chat', core_chat)
        monkeypatch.setattr(execution, 'chat_work_fields', AsyncMock(return_value={}))
        monkeypatch.setattr(execution, 'chat_pc_fields', AsyncMock(return_value={}))
        monkeypatch.setattr(chat, '_save_message', AsyncMock(return_value={'id': 'reply'}))
        async def relay():
            ws = NS(send_json=AsyncMock())
            async with TestServer(core) as server:
                monkeypatch.setattr(chat.config, 'CORE_URL', str(server.make_url('')).rstrip('/'))
                session = get_conversation_session(app, 'owner', old)
                await chat._relay_chat_to_client(ws, old, {'content': 'hello'}, session,
                                                 app[POSTGRES_POOL_KEY], 'owner', token_claims=claims[1])
            return [call.args[0] for call in ws.send_json.await_args_list]

        await relay()
        assert captured[0]['model'] == 'opus' and captured[0]['backend'] == 'claude_code'
        assert captured[0]['effort'] == 'xhigh' and captured[0]['effort_backend'] == 'claude_code'
        assert captured[0]['face_id'] == 'assistant' and captured[0]['pin_authoritative'] is True

        status, cleared = await request('PATCH', json={'effort': None})
        assert status == 200 and cleared['effort']['value'] is None

        gpt_pin = {'backend': 'openai_codex', 'model': 'gpt-second'}
        status, selected = await request('PATCH', json={'model': gpt_pin})
        assert status == 200 and selected['effort'] == {'choices': ['high', 'ultra'], 'value': None}
        status, _ = await request('PATCH', json={'effort': 'low'})
        assert status == 400
        status, selected = await request('PATCH', json={'effort': 'high'})
        assert status == 200 and selected['effort']['value'] == 'high'
        status, claude = await request('PATCH', json={'model': pair})
        assert status == 200 and claude['effort']['value'] is None
        assert conversations_db[old]['effort_backend'] == 'openai_codex'
        assert conversations_db[old]['effort_preference'] == 'high'
        await relay()
        assert captured[-1]['backend'] == 'claude_code' and captured[-1]['effort_backend'] == 'openai_codex'
        status, restored = await request('PATCH', json={'model': gpt_pin})
        assert status == 200 and restored['effort']['value'] == 'high'
        frames = await relay()
        assert captured[-1]['backend'] == captured[-1]['effort_backend'] == 'openai_codex'
        assert captured[-1]['effort'] == 'high'
        observation = next(frame for frame in frames if frame['type'] == 'model_observation')
        assert observation['reasoning_effort'] == {'requested': 'high', 'applied': False}
        assert (await request('GET'))[1]['effort']['value'] == 'high'
        status, cleared = await request('PATCH', json={'effort': None})
        assert status == 200 and cleared['effort']['value'] is None
        status, cleared = await request('PATCH', json={'model': None})
        assert status == 200 and cleared['effective']['source'] == 'agent'
        assert cleared['effective']['model'] == 'flash' and conversations_db[old] == empty
        agent['source'] = 'default'
        assert (await request('GET'))[1]['effective']['source'] == 'default'


class Request(dict):
    def __init__(self, method, canonical, token, body=None):
        super().__init__()
        self.method = method
        self.path = canonical.replace('{conv_id}', 'id').replace('{run_id}', 'id')
        self.headers = {'Authorization':'Bearer ' + token,'X-Bob-Channel-Account':'11223344'}
        self.match_info = NS(route=NS(resource=NS(canonical=canonical)))
        self.body = body

    async def json(self):
        return self.body


@pytest.mark.asyncio
@pytest.mark.parametrize('route', sorted(channel_auth.ALLOWED | channel_auth.READ_ROUTES | channel_auth.DECIDE_ROUTES))
async def test_every_allowed_route_reaches_handler(claims, monkeypatch, route):
    import credential_auth
    monkeypatch.setattr(credential_auth, 'require_loaded', lambda: None)
    request = Request(*route, claims[0], body={'decision':'approve'})
    handler = AsyncMock(return_value=web.json_response({'ok':True}))
    response = await auth.auth_middleware(request, handler)
    assert response.status == 200
    handler.assert_awaited_once_with(request)
    assert request['user']['token_type'] == 'channel'


@pytest.mark.asyncio
@pytest.mark.parametrize('method,path', [('GET','/settings'),('POST','/settings/password'),
    ('GET','/auth/status'),('POST','/auth/login'),('GET','/health'),('GET','/'),
    ('POST','/auth/owner/lock'),('POST','/agent-services/runs'),
    ('GET','/models/available'),('POST','/settings/secrets'),('GET','/bob-inspection/{operation}'),
    ('GET','/agents/models'),('POST','/agents/models/set'),('POST','/agents/models/clear'),('POST','/models/select'),
    ('POST','/conversations/{conv_id}/preferences'),('PATCH','/conversations/{conv_id}'),
    ('GET','/ws/approvals'),('GET','/ws/monitor'),('POST','/conversations/{conv_id}/rename'),
    ('DELETE','/conversations/{conv_id}'),('GET','/unknown'),('POST','/api/work/{operation}')])
async def test_refused_even_on_public_owner_or_open_routes(claims, monkeypatch, method, path):
    import credential_auth
    monkeypatch.setattr(credential_auth, 'require_loaded', lambda: None)
    monkeypatch.setattr(auth.config, 'AGENT_INNER_GATES', 'open')
    handler = AsyncMock()
    response = await auth.auth_middleware(Request(method, path, claims[0]), handler)
    assert response.status == 403 and json.loads(response.text)['error']['code'] == 'channel_not_allowed'
    assert not handler.called


@pytest.mark.asyncio
async def test_notify_decision_cannot_reach_handler(claims, monkeypatch):
    import credential_auth
    monkeypatch.setattr(credential_auth, 'require_loaded', lambda: None)
    token, payload, folder = claims
    (folder/(payload['channel_kind']+'.json')).write_text(json.dumps({'enrolled':True,'generation':'new','approvals':'notify'}))
    token = channel_auth.create_channel_token('owner', {'may_touch': [], 'may_not_touch': []}, payload['channel_kind'], 'notify', 'new')
    handler = AsyncMock()
    response = await auth.auth_middleware(Request('POST', '/approvals/{approval_id}/decide', token), handler)
    assert response.status == 403 and not handler.called


def test_bearer_type_mode_generation_and_revocation(claims):
    token, payload, folder = claims
    assert payload['channel_kind'] in {'telegram','discord'} and payload['approvals'] == 'decide'
    assert payload['token_type'] == 'channel' and payload['jti']
    portal = auth.create_portal_token('owner', {'may_touch': [], 'may_not_touch': []})
    human = auth.create_access_token('owner')
    agent = auth.create_agent_token('owner')
    (folder/(payload['channel_kind']+'.json')).write_text(json.dumps({'enrolled':False,'generation':'revoked','approvals':'decide'}))
    assert auth.decode_access_token(token) is None
    assert all(auth.decode_access_token(t) for t in (portal, human, agent))


@pytest.mark.asyncio
async def test_idle_socket_revoked(claims):
    token, payload, folder = claims
    ws = NS(closed=False, close=AsyncMock())
    channel_auth.watch(ws, payload)
    (folder/(payload['channel_kind']+'.json')).write_text(json.dumps({'enrolled':False,'generation':'revoked','approvals':'decide'}))
    await asyncio.wait_for(ws._channel_watch, 1)
    ws.close.assert_awaited_once()


@pytest.mark.asyncio
async def test_approval_notify_defense_inside_router_before_db_write():
    request = Request('POST','/approvals/{approval_id}/decide','', {'decision':'approve'})
    request['user'] = {'sub':'owner','token_type':'channel','approvals':'notify'}
    request.match_info = {'approval_id':'id'}
    from app_state import POSTGRES_POOL_KEY
    pool = NS(fetchrow=AsyncMock())
    request.app = {POSTGRES_POOL_KEY:pool}
    response = await approvals.decide_approval(request)
    assert response.status == 403 and not pool.fetchrow.called


@pytest.mark.asyncio
async def test_channel_conversation_prevents_model_preferences_and_marks_origin():
    from routers import conversations
    request = Request('POST', '/conversations', '', {'model_preference':'forbidden'})
    request['user'] = {'sub':'owner','token_type':'channel'}
    response = await conversations.create_conversation(request)
    assert response.status == 403
    from app_state import POSTGRES_POOL_KEY
    pool = NS(fetchrow=AsyncMock(return_value={'id':'id'}))
    request.app = {POSTGRES_POOL_KEY:pool}
    request.body = {'title':'A chat','face_id':'assistant'}
    response = await conversations.create_conversation(request)
    assert response.status == 201
    assert pool.fetchrow.call_args.args[2] == '[Telegram] A chat'


@pytest.mark.asyncio
async def test_waiting_feed_owner_and_lane_filtered(claims):
    from routers.channels import waiting
    from app_state import POSTGRES_POOL_KEY
    pool = NS(fetch=AsyncMock(side_effect=[
        [{'id':'approval','action_type':'task_approval','details':{'action':'check'}}],
        [{'id':'question','question':'What next?'}], [{'id':'run','status':'blocked'}], [], [], [], []]))
    request = Request('GET','/channel/waiting',claims[0])
    request['user'] = claims[1]
    request.app = {POSTGRES_POOL_KEY:pool}
    result = json.loads((await waiting(request)).text)
    assert [r['kind'] for r in result['items']] == ['approval','question','run']
    assert all(c.args[1] == 'owner' for c in pool.fetch.call_args_list)
    assert all('lane=$2' in pool.fetch.call_args_list[i].args[0] for i in (2,3,4,5))
    # Read every few seconds: every query is bounded, and finished runs are recent ones only.
    assert all(' LIMIT ' in c.args[0] for c in pool.fetch.call_args_list)
    assert "interval '2 days'" in pool.fetch.call_args_list[2].args[0]
    assert all('at' in r for r in result['items'])


@pytest.mark.asyncio
async def test_real_socket_closed_frames_and_allowed_chat_controls(claims, monkeypatch):
    from aiohttp.test_utils import TestClient, TestServer
    from app_state import POSTGRES_POOL_KEY, SESSION_STATE_KEY, CONVERSATION_STATE_KEY
    from routers.chat import router
    import credential_auth
    monkeypatch.setattr(credential_auth, 'require_loaded', lambda: None)
    app = web.Application(middlewares=[auth.auth_middleware])
    app[POSTGRES_POOL_KEY] = None
    app[SESSION_STATE_KEY] = {}
    app[CONVERSATION_STATE_KEY] = {}
    app.router.add_routes(router)
    async with TestClient(TestServer(app)) as client:
        async with client.ws_connect('/ws/chat', headers={'Authorization':'Bearer '+claims[0]}) as ws:
            for frame in ['approval_response', 'switch_model', 'switch_profile', 'switch_locale', 'unknown']:
                await ws.send_json({'type':frame})
                assert (await ws.receive_json())['code'] == 'channel_not_allowed'
            for frame, code in [('message','invalid_message'), ('stop_generation','invalid_conversation'), ('switch_face','invalid_conversation')]:
                await ws.send_json({'type':frame})
                assert (await ws.receive_json())['code'] == code
            await ws.send_json({'type':'message','conversation_id':'id','content':'text','backend':'unauthorized'})
            assert (await ws.receive_json())['code'] == 'channel_not_allowed'


@pytest.mark.asyncio
async def test_decide_mode_uses_atomic_owner_approval_route_without_totp(monkeypatch, claims):
    from app_state import POSTGRES_POOL_KEY
    request = Request('POST','/approvals/{approval_id}/decide','', {'decision':'approve'})
    request['user'] = claims[1]
    monkeypatch.setattr(channel_auth,'audit',AsyncMock())
    request.match_info = {'approval_id':'00000000-0000-0000-0000-000000000001'}
    pool = NS(fetchrow=AsyncMock(return_value={'id':'id','conversation_id':'conversation','user_id':'owner','status':'approved'}))
    request.app = {POSTGRES_POOL_KEY:pool}
    def offline(*args, **kwargs):
        raise RuntimeError('fake core unavailable')
    monkeypatch.setattr(approvals.aiohttp, 'ClientSession', offline)
    result = await approvals.decide_approval(request)
    assert result.status == 200
    sql, identifier, decision, owner, principal = pool.fetchrow.call_args.args
    assert 'user_id = $3' in sql and "status = 'pending'" in sql
    assert owner == 'owner' and principal == 'channel:'+claims[1]['channel_kind']+':owner' and decision == 'approved'
    pool.fetchrow.reset_mock()
    request.body = {'decision':'approve','totp':'123456'}
    assert (await approvals.decide_approval(request)).status == 403
    assert not pool.fetchrow.called


def test_both_kinds_have_independent_generations_and_account_origins(channel_control,monkeypatch):
    monkeypatch.setenv('BOB_DEFAULT_OWNER','owner')
    monkeypatch.setattr(credential_state,'enabled',lambda:False)
    monkeypatch.setattr(credential_state,'require_loaded',lambda:None)
    tokens={}
    for kind in ('telegram','discord'):
        channel_control(kind, kind)
        tokens[kind]=channel_auth.create_channel_token('owner',{'may_touch':[],'may_not_touch':[]},kind,'decide',kind)
    tg,dc=(auth.decode_access_token(tokens[k]) for k in ('telegram','discord'))
    assert channel_auth.principal(tg)=='channel:telegram:owner', 'Telegram principal changed'
    assert channel_auth.principal(dc)=='channel:discord:owner', 'Discord principal missing kind'
    assert channel_auth.origin(dc,'222')['account_id_stated']=='222', 'Discord account origin changed'
    assert channel_auth.origin(tg,'111')['account_id_stated']=='111', 'Discord origin contaminated Telegram'
    assert not channel_state.channel_current({**dc,'channel_generation':'telegram'}), 'Discord accepted Telegram generation'
    channel_state.control_path('owner','discord').write_text(json.dumps({'enrolled':False,'generation':'revoked','approvals':'decide'}))
    assert auth.decode_access_token(tokens['discord']) is None, 'Discord clear left Discord bearer active'
    assert auth.decode_access_token(tokens['telegram']) is not None, 'Discord clear revoked Telegram bearer'


def test_the_installation_summary_lists_each_phone_link(tmp_path,monkeypatch,channel_control):
    monkeypatch.setenv('BOB_DEFAULT_OWNER','owner')
    monkeypatch.setattr(channel_state,'STATE',tmp_path/'state')
    empty={'enrolled':False,'paired_count':0,'approvals':None}
    assert channel_state.installation_channels()=={'telegram':empty,'discord':empty,'app':empty}, 'an installation with no phone link was misreported'
    channel_control('discord', 'g', 'notify')
    (tmp_path/'state/owner/discord').mkdir(parents=True)
    (tmp_path/'state/owner/discord/paired-count.json').write_text(json.dumps({'paired_count':2}))
    assert channel_state.installation_channels()=={'telegram':empty,'app':empty,
        'discord':{'enrolled':True,'paired_count':2,'approvals':'notify'}}, 'a Discord link was missing from the installation summary'
    channel_control('telegram', 't')
    summary=channel_state.installation_channels()
    assert summary['telegram']=={'enrolled':True,'paired_count':0,'approvals':'decide'}, 'the Telegram entry changed shape'
    assert summary['discord']['paired_count']==2, 'one link\'s paired accounts were counted for the other'
