"""Owner preference transport: middleware, signed core vouch and packaged broker."""
import io
import json
import urllib.error
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
import pytest

from auth import auth_middleware, create_portal_token, create_agent_token
from config import config
from core.permissions import verify_execution_vouch
from routers import agent_models
from tests.test_day_one_broker_sync import BACKEND, load_broker


@pytest.fixture(autouse=True)
def _isolated_gateway_db():
    yield


@pytest.mark.asyncio
async def test_signed_owner_preferences_agent_denied_even_open(monkeypatch):
    hits=[]
    monkeypatch.setattr(config,'BOBCLAW_SECRET','bu22-gateway-test-secret')
    monkeypatch.setattr(config,'AGENT_INNER_GATES','open')
    monkeypatch.setattr('core.execution.owner.owner_mapping',lambda owner:owner=='owner')
    monkeypatch.setattr('core.execution.owner.current_epoch',AsyncMock(return_value=1))
    async def endpoint(request):
        value=await request.json()
        assert verify_execution_vouch(value['envelope'],value['vouch'],config.BOBCLAW_SECRET)
        hits.append(value['envelope'])
        return web.json_response({'revision':1,'agents':[],'choices':[]})
    core=web.Application();core.router.add_post('/api/execution/{operation}',endpoint)
    async with TestClient(TestServer(core)) as upstream:
        monkeypatch.setattr(config,'CORE_URL',str(upstream.make_url('/')).rstrip('/'))
        app=web.Application(middlewares=[auth_middleware]);app.add_routes(agent_models.router)
        async with TestClient(TestServer(app)) as client:
            for method,path,args in [('GET','/agents/models',{}),
                ('POST','/agents/models/set',dict(agent_id='builder',backend='openai_codex',model='gpt-6.2-sol',expected_revision=0,request_key='request_001')),
                ('POST','/agents/models/clear',dict(agent_id='builder',expected_revision=1,request_key='request_002'))]:
                headers={'Authorization':'Bearer '+create_portal_token('owner',{})}
                response=await client.request(method,path,headers=headers,**({} if method=='GET' else {'json':args}))
                assert response.status==200,await response.text()
                assert hits[-1]['operation']=='agents.models.'+path.rsplit('/',1)[-1] if method!='GET' else hits[-1]['operation']=='agents.models.get'
                assert hits[-1]['args']==args and hits[-1]['authority']['token_type']=='portal'
                for token in (create_agent_token('owner',faces=['assistant']),create_portal_token('foreign',{})):
                    response=await client.request(method,path,headers={'Authorization':'Bearer '+token},**({} if method=='GET' else {'json':args}))
                    assert response.status==403
            assert len(hits)==3


def test_packaged_broker_operations_and_exact_refusal(monkeypatch):
    module=load_broker(BACKEND/'portal-broker/portal-broker.py',monkeypatch)
    transport=SimpleNamespace(rest=Mock(return_value={'revision':0,'agents':[],'choices':[]}))
    broker=module.Broker(transport,{'sub':'owner','token_type':'portal'},SimpleNamespace())
    for suffix,args in [('get',{}),('set',dict(agent_id='builder',backend='openai_codex',model='gpt-6.2-sol',expected_revision=0,request_key='request_001')),
                        ('clear',dict(agent_id='builder',expected_revision=1,request_key='request_002'))]:
        value=broker.handle({'id':1,'op':'agents.models.'+suffix,'args':args}).value
        assert value['revision']==0
        call=transport.rest.call_args
        assert call.args==('GET','/agents/models') if suffix=='get' else call.args==('POST','/agents/models/'+suffix)
        if suffix!='get': assert call.kwargs['body']==args
    sentence='The agents’ models changed. Read them again before making this change.'
    err=urllib.error.HTTPError('http://127.0.0.1/agents/models/set',409,'Conflict',{},
        io.BytesIO(json.dumps({'error':{'code':'revision_conflict','detail':sentence}}).encode()))
    refusal=module._http_error(err,agent_models=True)
    assert refusal.code=='revision_conflict' and refusal.detail==sentence
    broker.identity['token_type']='agent'
    with pytest.raises(module.BrokerError) as e:
        broker.handle({'id':1,'op':'agents.models.get','args':{}})
    assert e.value.code=='owner_required'
