"""CH2 closed authority, request lifetime, origin and delivery contracts."""
import json
from contextlib import asynccontextmanager
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock
import pytest
from aiohttp import web
import auth
import channel_auth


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
@pytest.mark.parametrize('route', sorted(channel_auth.DECIDE_ROUTES))
@pytest.mark.parametrize('mode', ['notify','factor','decide'])
async def test_every_work_route_mode_and_lane_policy(claims, monkeypatch, route, mode):
    import credential_auth
    monkeypatch.setattr(credential_auth,'require_loaded',lambda:None)
    payload=dict(claims[1]); payload['approvals']='notify' if mode=='notify' else 'decide'
    monkeypatch.setattr(auth,'decode_access_token',lambda _:payload)
    monkeypatch.setattr(channel_auth,'channel_current',lambda _:True,raising=False)
    from core import channel_state
    monkeypatch.setattr(channel_state,'channel_current',lambda _:True)
    if mode=='factor': monkeypatch.delenv('BOB_OWNER_WORK_APPROVAL')
    handler=AsyncMock(return_value=web.json_response({'ok':True}))
    response=await auth.auth_middleware(Request(*route,claims[0]),handler)
    assert response.status == (200 if mode=='decide' else 403)
    assert handler.await_count == (1 if mode=='decide' else 0)


@pytest.mark.asyncio
@pytest.mark.parametrize('route', sorted(set(auth.OWNER_ROUTE_OPERATIONS)-channel_auth.DECIDE_ROUTES))
@pytest.mark.parametrize('mode',['decide','notify'])
async def test_every_other_owner_route_closed_even_in_open_mode(claims,monkeypatch,route,mode):
    import credential_auth
    monkeypatch.setattr(credential_auth,'require_loaded',lambda:None)
    payload={**claims[1],'approvals':mode}
    monkeypatch.setattr(auth,'decode_access_token',lambda _:payload)
    monkeypatch.setattr(auth.config,'AGENT_INNER_GATES','open')
    handler=AsyncMock()
    response=await auth.auth_middleware(Request(*route,claims[0]),handler)
    assert response.status==403 and not handler.called
    assert json.loads(response.text)['error']['code']=='channel_not_allowed'


@pytest.mark.asyncio
@pytest.mark.parametrize('operation',sorted(channel_auth.WRITE_OPERATIONS))
async def test_second_write_guard_requires_current_decide_and_stated_account(claims,monkeypatch,operation):
    from core import channel_state
    request=Request('POST','/whatever',claims[0]); request['user']=claims[1]
    assert channel_auth.check(request,operation) is None
    request.headers.pop('X-Bob-Channel-Account')
    assert channel_auth.check(request,operation).status==403
    request.headers['X-Bob-Channel-Account']='1'
    monkeypatch.setattr(channel_state,'channel_current',lambda _:False)
    assert channel_auth.check(request,operation).status==403


@pytest.mark.asyncio
@pytest.mark.parametrize('operation',sorted(channel_auth.OWNER_OPERATIONS))
async def test_internal_owner_authority_is_one_operation_and_audited(claims,tmp_path,monkeypatch,operation):
    import owner_sessions
    from core.execution import owner
    from db import _sqlite_connection
    monkeypatch.setenv('GATEWAY_SQLITE_PATH',str(tmp_path/'gateway.sqlite3'))
    monkeypatch.setenv('BOB_EXECUTION_BOUNDARY','worker')
    monkeypatch.setattr(owner_sessions,'owner_mapping',lambda _:True)
    monkeypatch.setattr(owner,'current_epoch',AsyncMock(return_value=7))
    await owner_sessions.initialize()
    request=Request('POST','/one',claims[0]); request['user']=claims[1]
    value=await owner_sessions.authenticate(request,operation)
    assert request['user']['token_type']=='channel'
    assert value['allowed_operations']==[operation]
    assert value['channel_principal']=='channel:'+claims[1]['channel_kind']+':owner'
    assert value['channel_account_stated']=='11223344'
    assert not any('bearer' in k for k in value)
    receipt=await channel_auth.audit(request,operation,{'decision':'approve','run_id':'one'})
    async with _sqlite_connection() as db:
        row=await (await db.execute('SELECT principal,account_id_stated,account_verified_by_gateway,operation FROM channel_decisions WHERE id=?',(receipt,))).fetchone()
        assert row==('channel:'+claims[1]['channel_kind']+':owner','11223344',0,operation)
        assert (await (await db.execute('SELECT allowed_operations FROM owner_sessions')).fetchone())[0]==json.dumps([operation])
    from routers.execution import authority_from_claims
    monkeypatch.setattr(owner,'owner_mapping',lambda _:True)
    internal=authority_from_claims(value)
    await owner.require_owner(internal,operation)
    with pytest.raises(Exception):
        await owner.require_owner(internal,'policy.set')
    await owner_sessions.release_channel_authority(request)
    async with _sqlite_connection() as db:
        assert await (await db.execute('SELECT count(*) FROM owner_sessions')).fetchone()==(0,)


def test_origin_is_signed_bound_to_turn_and_not_client_frame():
    from core.channel_origin import turn_fields,verified,system_instruction
    claims={'token_type':'channel','channel_kind':'future-kind','sub':'owner'}
    payload={'conversation_id':'one','user_id':'owner','content':'  original words  '}
    payload.update(turn_fields(claims,'one',payload['content'],'secret'))
    assert verified(payload,'secret')=='future-kind'
    assert 'small phone screen' in system_instruction(payload,'secret')
    payload['content']='forged'
    assert verified(payload,'secret') is None
    assert turn_fields({'token_type':'portal'},'one','text','secret')=={}


@pytest.mark.asyncio
async def test_dynamic_builder_route_does_not_allow_other_operations(claims):
    from routers.execution import proxy
    request=Request('POST','/api/builder/{operation}',claims[0]);request['user']=claims[1]
    for operation in ('builder.mode.set','builder.network.set','work.publish','grants.issue','jobs.start','owner.summary'):
        response=await proxy(request,operation,{})
        assert response.status==403


@pytest.mark.asyncio
async def test_event_feed_scoped_ordered_bounded(claims):
    from routers.channels import events
    from app_state import POSTGRES_POOL_KEY
    request=Request('GET','/channel/events',claims[0]);request['user']=claims[1]
    request.query={'conversation_id':'00000000-0000-0000-0000-000000000001','after':'2','since':'10'}
    @asynccontextmanager
    async def context(**kwargs): yield pool
    pool=NS(fetchval=AsyncMock(side_effect=[1,100]),execute=AsyncMock(),
        fetch=AsyncMock(return_value=[{'seq':3,'kind':'reply','source_id':'reply','payload':'{"content":"done"}','at':11}]),
        acquire=context,transaction=context)
    request.app={POSTGRES_POOL_KEY:pool}
    response=await events(request)
    assert json.loads(response.text)['events'][0]['seq']=='3'
    sql,*args=pool.fetch.call_args.args
    assert 'e.owner=$1' in sql and 'e.conversation_id=$2' in sql and 'ORDER BY e.seq LIMIT 100' in sql
    assert args[0]=='owner' and args[2:5]==[2,10.0,100]
    assert pool.execute.call_args_list[0].args[0]=='SELECT channel_number_events()'
    assert 'INSERT INTO channel_follows' in pool.execute.call_args_list[1].args[0]
    assert 'LEFT JOIN messages' in sql
    assert "r.workflow_state->'run'->'report'->>'summary'" in sql


@pytest.mark.asyncio
async def test_event_feed_checks_owner_before_registering_or_numbering(claims):
    from routers.channels import events
    from app_state import POSTGRES_POOL_KEY
    request=Request('GET','/channel/events',claims[0]);request['user']=claims[1]
    request.query={'conversation_id':'00000000-0000-0000-0000-000000000001'}
    @asynccontextmanager
    async def context(**kwargs): yield pool
    pool=NS(fetchval=AsyncMock(return_value=None),execute=AsyncMock(),fetch=AsyncMock(),acquire=context,transaction=context)
    request.app={POSTGRES_POOL_KEY:pool}
    with pytest.raises(web.HTTPNotFound): await events(request)
    assert not pool.execute.called and not pool.fetch.called


@pytest.mark.asyncio
async def test_waiting_proposals_newest_first_and_unexpired(claims):
    from routers.channels import waiting
    from app_state import POSTGRES_POOL_KEY
    request=Request('GET','/channel/waiting',claims[0]);request['user']=claims[1]
    pool=NS(fetch=AsyncMock(return_value=[])); request.app={POSTGRES_POOL_KEY:pool}
    response=await waiting(request)
    assert json.loads(response.text)=={'items':[]}
    sql=next(c.args[0] for c in pool.fetch.call_args_list if 'FROM agent_admission_intents' in c.args[0])
    assert 'ORDER BY created_at DESC,id DESC LIMIT 100' in sql
    assert "->>'expires_at')::timestamptz > clock_timestamp()" in sql


@pytest.mark.asyncio
@pytest.mark.parametrize('route',[
 ('POST','/auth/login'),('POST','/auth/refresh'),('POST','/auth/owner/begin'),('POST','/auth/owner/confirm'),
 ('GET','/health'),('GET','/'),('POST','/settings/password'),('POST','/settings/factors/commit'),
 ('POST','/auth/recovery/prepare'),('POST','/api/pc/{operation}'),('POST','/api/work/{operation}'),
 ('POST','/api/tool-jobs'),('GET','/models/available'),('POST','/workflows'),
 ('POST','/workflow-proposals'),('POST','/workflow-proposals/{proposal_id}/propose-again'),
 ('POST','/conversations/{conv_id}/project'),('GET','/ws/approvals')])
@pytest.mark.parametrize('mode',['notify','decide'])
async def test_other_public_native_and_setting_routes_closed(claims,monkeypatch,route,mode):
    import credential_auth
    monkeypatch.setattr(credential_auth,'require_loaded',lambda:None)
    monkeypatch.setattr(auth.config,'AGENT_INNER_GATES','open')
    monkeypatch.setattr(auth,'decode_access_token',lambda _:{**claims[1],'approvals':mode})
    handler=AsyncMock()
    response=await auth.auth_middleware(Request(*route,claims[0]),handler)
    assert response.status==403 and not handler.called


@pytest.mark.asyncio
@pytest.mark.parametrize('handler_name',['cancel_run','manager_message'])
async def test_team_handlers_defend_notify_without_middleware(claims,handler_name):
    from routers import agent_services
    request=Request('POST','/team',claims[0]);request['user']={**claims[1],'approvals':'notify'}
    response=await getattr(agent_services,handler_name)(request)
    assert response.status==403


@pytest.mark.asyncio
@pytest.mark.parametrize('operation',['mode.get','preview','network_log','unknown'])
async def test_builder_dynamic_route_closed_before_dispatch(claims,operation):
    from routers.builder import command
    request=Request('POST','/api/builder/{operation}',claims[0]);request['user']=claims[1]
    request.match_info={'operation':operation}
    assert (await command(request)).status==403


@pytest.mark.asyncio
@pytest.mark.parametrize('encoding,status',[('base64',403),('utf8',200)])
async def test_artifact_phone_read_is_text_only(claims,monkeypatch,encoding,status):
    from aiohttp.test_utils import TestServer
    from routers import execution
    from core.execution import owner
    monkeypatch.setattr(owner,'owner_mapping',lambda _:True)
    monkeypatch.setattr(owner,'current_epoch',AsyncMock(return_value=1))
    monkeypatch.setattr(execution.config,'BOBCLAW_SECRET','channel-artifact-secret')
    async def core(request):return web.json_response({'encoding':encoding,'content':'result'})
    app=web.Application();app.router.add_post('/api/execution/workflows.artifact',core)
    async with TestServer(app) as server:
        monkeypatch.setattr(execution.config,'CORE_URL',str(server.make_url('')).rstrip('/'))
        request=Request('GET','/workflow-runs/{run_id}/artifacts/{artifact_id}',claims[0]);request['user']=claims[1]
        result=await execution.proxy(request,'workflows.artifact',{'contract_version':1,'run_id':'r','artifact_id':'a'})
        assert result.status==status


@pytest.mark.asyncio
async def test_phone_chat_proposal_uses_owner_conversation_without_generic_owner_tools(claims,monkeypatch):
    from routers.execution import chat_work_fields
    from core.execution import owner
    from core.tools.workflow_context import dispatch
    import core.workflow_surface
    monkeypatch.setattr(owner,'owner_mapping',lambda _:True)
    monkeypatch.setattr(owner,'current_epoch',AsyncMock(return_value=1))
    monkeypatch.setattr(auth.config,'BOBCLAW_SECRET','workflow-phone-fixture')
    fields=await chat_work_fields({**claims[1],'channel_account_stated':'11223344'},'conversation','assistant')
    value=fields['workflow_context']
    assert value['authority']['token_type']=='portal'
    assert value['authority']['actor']=='owner'
    assert not value['authority']['session_kind']
    method=AsyncMock(return_value={'proposal':{'id':'p','revision':1,'digest':'d','coverage':{'definition':{'name':'Workflow'}}}})
    class Surface:
        def __init__(self,*args,**kwargs):pass
        command=method
    monkeypatch.setattr(core.workflow_surface,'WorkflowSurface',Surface)
    result=await dispatch(NS(),value,'propose',{})
    assert result['action']['proposal_id']=='p'
    for operation in ('stop','message','grant_start'):
        with pytest.raises(Exception) as exc:await dispatch(NS(),value,operation,{})
        assert exc.value.code=='channel_not_allowed'
    monkeypatch.delenv('BOB_OWNER_WORK_APPROVAL')
    with pytest.raises(Exception) as exc:await dispatch(NS(),value,'propose',{})
    assert exc.value.code=='channel_not_allowed'
