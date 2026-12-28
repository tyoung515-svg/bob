"""Registry observation through the existing catalog route and broker mapping."""
from copy import deepcopy
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from aiohttp import web
from aiohttp.test_utils import make_mocked_request

from config import config
from core.execution import limits
from routers import workflows
from tests.test_day_one_broker_sync import load_broker


@pytest.fixture(autouse=True)
def _isolated_gateway_db():
    yield


async def test_catalog_observes_gateway_and_broker_effective_values(monkeypatch):
    core={'limits_registry':limits.catalog()}
    proxy=AsyncMock(return_value=web.json_response(core))
    monkeypatch.setattr(workflows,'proxy',proxy)
    monkeypatch.setattr(config,'RATE_LIMIT_PER_MINUTE',73)
    monkeypatch.setenv('BOB_OWNER_SESSION_SECONDS','2678400')
    monkeypatch.setattr(config,'RATE_LIMIT_BURST',41)
    monkeypatch.setattr(config,'MAX_CONCURRENT_STREAMS_PER_USER',3)
    monkeypatch.setenv('RATE_LIMIT_PER_MINUTE','73')
    monkeypatch.setenv('BOB_LIMITS_GATEWAY_SOURCE','desktop_defaults')
    monkeypatch.setenv('BOB_LIMITS_GATEWAY_EXPLICIT','RATE_LIMIT_PER_MINUTE,RATE_LIMIT_BURST,BOBCLAW_MAX_CONCURRENT_STREAMS_PER_USER')
    request=make_mocked_request('GET','/workflows/catalog?contract_version=1&view=limits')
    response=await workflows.handler('catalog')(request)
    assert response.status==200
    gateway=json.loads(response.body)
    rows={e['name']:e for group in gateway['limits_registry']['subsystems'].values() for e in group}
    assert rows['gateway.requests']['current']==73
    assert rows['owner.session_seconds']['current']==2678400
    assert rows['owner.session_seconds']['source']['kind']=='explicit_setting'
    assert rows['gateway.burst']['current']==41
    assert rows['gateway.chat_streams']['current']==3
    assert rows['gateway.requests']['source']['kind']=='explicit_setting'
    assert gateway['limits_registry']['revision']!=core['limits_registry']['revision']
    module=load_broker(Path(__file__).resolve().parents[2]/'portal-broker/portal-broker.py',monkeypatch)
    broker=object.__new__(module.Broker)
    broker.fanout_seconds=20
    broker.catalog_seconds=25
    broker.stream_seconds=2468
    hits=[]
    def rest(method,path,**kw):
        hits.append((method,path,kw))
        return deepcopy(gateway)
    broker._rest=rest
    result=broker.op_workflows('catalog',{'contract_version':1,'view':'limits'})
    assert hits[0][0:2]==('GET','/workflows/catalog')
    assert hits[0][2]['params']=={'contract_version':1,'view':'limits'}
    row=next(e for e in result['limits_registry']['subsystems']['portal'] if e['name']=='portal.chat_active')
    assert row['current']==2468 and row['source']['kind']=='explicit_setting'
    assert result['limits_registry']==limits.revise(deepcopy(result['limits_registry']))


def test_desktop_and_generic_rates_read_shared_registry(monkeypatch):
    assert limits.gateway_rate('gateway.requests',{})==60
    assert limits.gateway_rate('gateway.burst',{})==60
    env={'BOB_LIMITS_GATEWAY_SOURCE':'desktop_defaults'}
    assert limits.gateway_rate('gateway.requests',env)==1200
    assert limits.gateway_rate('gateway.burst',env)==600
    assert limits.gateway_rate('gateway.requests',{**env,'RATE_LIMIT_PER_MINUTE':'600'})==600
    monkeypatch.setitem(limits.SPECS['gateway.requests'],'default',1234)
    assert limits.gateway_rate('gateway.requests',env)==1234


def test_stream_and_question_defaults_from_registry(monkeypatch):
    from core.tools.ask import MAX_QUESTION_CHARS
    assert MAX_QUESTION_CHARS==limits.value('question.chars')==1000
    module=load_broker(Path(__file__).resolve().parents[2]/'portal-broker/portal-broker.py',monkeypatch)
    assert module.STREAM_SECONDS==limits.value('portal.chat_active')==1800


def test_broker_starts_as_one_file_and_states_the_registry_default(tmp_path, monkeypatch):
    """A Bob server reached over SSH may have the broker installed as one file."""
    source = Path(__file__).resolve().parents[2] / 'portal-broker/portal-broker.py'
    beside = load_broker(source, monkeypatch)
    assert beside._limits is not None and beside.STREAM_SECONDS == limits.value('portal.chat_active')
    alone = tmp_path / 'opt' / 'bob' / 'portal-broker.py'
    alone.parent.mkdir(parents=True)
    alone.write_bytes(source.read_bytes())
    module = load_broker(alone, monkeypatch)
    assert module._limits is None
    # The number the broker carries is the registry's default.
    assert module.STREAM_SECONDS == float(limits.SPECS['portal.chat_active']['default']) == 1800.0
    broker = object.__new__(module.Broker)
    broker.fanout_seconds, broker.catalog_seconds, broker.stream_seconds = 20, 25, 1800
    page = {'limits_registry': {'schema': 'limits/1', 'subsystems': {}, 'revision': 'x'}}
    broker._rest = lambda method, path, **kw: page
    assert broker.op_workflows('catalog', {'contract_version': 1, 'view': 'limits'}) == page
