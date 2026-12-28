"""SW2 source/consumer parity, compatibility and frozen-admission contracts.

The transactional fakes below verify application behavior. They do not replace
the owner's real PostgreSQL gate or installed Linux worker boundary tests.
"""
import ast
from copy import deepcopy
from datetime import timedelta
import json
from pathlib import Path
import runpy
from types import SimpleNamespace

import pytest

from core.execution import limits
from core.execution.models import ExecutionError, wire_integers, digest
from core.execution.workflows import WorkflowRuntime, PREMADES, utc
from core.execution import workflow_schema as schema
from test_workflow_authority import setup, call, proposed, start, proposal_args
from test_workflow_controller import harness, drive


@pytest.fixture(autouse=True)
def mock_redis():
    yield


@pytest.mark.parametrize('name',sorted(limits.definitions()))
def test_every_entry_has_contract_and_source(name):
    spec = limits.definitions()[name]
    assert spec['unit'] and 'default' in spec and spec['type'] and spec['enforcers']
    row = limits._entry(spec,spec.get('process','core'),{})
    assert row['source']['kind'] and row['source']['reference']
    assert 'ceiling' in row and 'ceiling_source' in row
    assert row['changeable'] is False
    if spec.get('binding'):
        # A broken binding must fail this test, even though the read endpoint
        # correctly labels a missing source unavailable instead of inventing it.
        limits._source(spec)
        assert row['available'], row


def test_source_constant_reader_does_not_read_other_environment(monkeypatch):
    seen=[]
    original=limits.os.environ.get
    def observe(key,*args):
        seen.append(key)
        return original(key,*args)
    monkeypatch.setattr(limits.os.environ,'get',observe)
    spec=limits.definitions()['auth.access']
    assert limits._source(spec)>0
    assert set(seen)=={'ACCESS_TOKEN_MINUTES'}


@pytest.mark.parametrize('name',sorted(limits.SPECS))
def test_registered_default_and_explicit_old_value(monkeypatch,name):
    spec = limits.SPECS[name]
    if spec.get('env'): monkeypatch.delenv(spec['env'],raising=False)
    assert limits.value(name) == spec['default']
    if spec.get('env') and spec['old_default'] is not None:
        monkeypatch.setenv(spec['env'],str(spec['old_default']))
        assert limits.value(name) == spec['old_default']
        assert limits._entry(spec,spec['process'],{})['source']['kind'] == 'explicit_setting'


def test_unlimited_lane_maxima_keep_run_budgets_finite(monkeypatch):
    for key in ('calls','active_seconds','job_seconds','job_attempts','grant_seconds'):
        monkeypatch.delenv('BOB_WORKFLOW_MAX_'+key.upper(),raising=False)
        assert limits.value('workflow.max_'+key) is None
    d = deepcopy(next(iter(PREMADES.values())))
    d['budget'] = dict(calls=100001,active_seconds=604801,job_seconds=604801,max_job_attempts=10001)
    assert schema.validate(d)['budget'] == d['budget']
    large=deepcopy(d)
    large['budget']['calls']='9223372036854775807'
    assert wire_integers(schema.validate(large))['budget']['calls']=='9223372036854775807'
    large['budget']['calls']='9223372036854775808'
    with pytest.raises(ExecutionError): schema.validate(large)
    for bad in (None,0,True,float('inf')):
        with pytest.raises(ExecutionError): schema.validate({**d,'budget':{**d['budget'],'calls':bad}})


def test_enforcing_consumers_read_registry(monkeypatch):
    from core.execution.job_store import JobStore
    from core.execution.workflow_controller import WorkflowController
    monkeypatch.delenv('BOB_WORKFLOW_RUN_CONTROLLER_LIMIT',raising=False)
    monkeypatch.setitem(limits.SPECS['workflow.controllers'],'default',27)
    assert WorkflowController.capacity.fget(None) == 27
    assert limits.workflow_limits()['run_controller_limit'] == 27
    monkeypatch.setitem(limits.SPECS['worker.queue_principal'],'default',173)
    monkeypatch.setitem(limits.SPECS['worker.queue_lane'],'default',2345)
    store = JobStore(None,'fixture')
    assert (store.principal_limit,store.lane_limit)==(173,2345)
    explicit=JobStore(None,'fixture',principal_limit=32,lane_limit=256)
    assert (explicit.principal_limit,explicit.lane_limit)==(32,256)
    source=(limits.ROOT/'bobclaw-core/core/execution/store.py').read_text(encoding='utf-8')
    claim=next(n for n in ast.walk(ast.parse(source)) if isinstance(n,ast.AsyncFunctionDef) and n.name=='claim')
    assert "limit_value('workflow.controllers')" in ast.unparse(claim)
    assert 'RUN_CONTROLLER_LIMIT' not in ast.unparse(claim)


@pytest.mark.parametrize('name,premade',[
    ('workflow.definition.agents','premade-plan-build-review-fix'),
    ('workflow.definition.inputs','premade-plan-build-review-fix'),
    ('workflow.top_stages','premade-plan-build-review-fix'),
    ('workflow.body_stages','premade-sprint-board'),
    ('workflow.static_leaves','premade-plan-build-review-fix'),
    ('workflow.expanded_leaves','premade-plan-build-review-fix'),
])
def test_schema_enforces_registry_instead_of_private_maximum(monkeypatch,name,premade):
    d=deepcopy(PREMADES[premade])
    assert schema.validate(d)==d
    if name=='workflow.body_stages':
        # A legitimate body with its existing write/gate dependency chain.
        body=d['stages'][1]['body']
        if len(body)==1:
            body.append({'id':'limit-probe','kind':'gate','depends_on':[body[0]['id']],'prompt':'Inspect this unit'})
    monkeypatch.setitem(limits.SPECS[name],'default',1)
    with pytest.raises(ExecutionError): schema.validate(d)


def test_question_and_chat_consumers_bind_registry_defaults():
    # This binding check is required by SW2: matching metadata alone cannot
    # establish parity if a consumer quietly restores a private constant.
    for path,variable,call in [
        ('tools/ask.py','MAX_QUESTION_CHARS',"limit_value('question.chars')"),
        ('config.py','TOOL_LOOP_MAX_ROUNDS',"limit_value('chat.rounds.default')"),
    ]:
        tree=ast.parse((limits.ROOT/'bobclaw-core/core'/path).read_text(encoding='utf-8'))
        node=next(n for n in ast.walk(tree) if isinstance(n,(ast.Assign,ast.AnnAssign)) and
                  any(isinstance(t,ast.Name) and t.id==variable for t in
                      (n.targets if isinstance(n,ast.Assign) else [n.target])))
        assert ast.unparse(node.value)==call


@pytest.mark.asyncio
async def test_new_proposals_use_registry_ttl_and_explicit_cap(setup,monkeypatch):
    s,a,click=setup
    # Fake lane runtime does not define limits, so the service's production
    # fallback must read a fresh registry snapshot rather than its import cache.
    monkeypatch.setitem(limits.SPECS['workflow.proposal_ttl'],'default',3901)
    p=await proposed(s,a)
    assert (utc(p['expires_at'])-utc(p['created_at'])).total_seconds()==3901
    monkeypatch.setenv('BOB_WORKFLOW_MAX_CALLS','50')
    with pytest.raises(ExecutionError,match='budget_limit'):
        await proposed(s,a,request_key='capped')


@pytest.mark.asyncio
async def test_old_definition_proposal_grant_and_frozen_run_load(setup,monkeypatch):
    s,a,click=setup
    # Simulate the old install and then update only its default policy.
    from core.execution.workflows import LIMITS
    old=deepcopy(LIMITS)
    old.update(workflow_turn_seconds=1800,workflow_tool_rounds=100)
    s.runtime.limits=lambda auth: _result(deepcopy(old))
    p=await proposed(s,a)
    w=(await start(s,click,p))['run']
    before=deepcopy(s.store.data[a.lane,a.owner,'run',w['id']])
    s.runtime.limits=lambda auth: _result(limits.workflow_limits())
    assert (await call(s,a,'get',id=p['definition_ref']['id'],revision=1))['definition']['definition']==p['coverage']['definition']
    assert (await call(s,a,'proposal',proposal_id=p['id']))['proposal']['id']==p['id']
    observed=(await call(s,a,'run',run_id=w['id']))['run']
    assert observed['grant']==w['grant']
    assert s.store.data[a.lane,a.owner,'run',w['id']]['coverage']==before['coverage']


async def _result(value): return value


@pytest.mark.asyncio
async def test_started_controller_uses_frozen_rounds_after_default_change(harness,monkeypatch):
    h=harness
    row=await h.new()
    record=h.store.record(row['id'])
    frozen=deepcopy(record['coverage'])
    from core.faces.registry import get_default_registry
    for face in get_default_registry().all_faces():
        if face.id in {'assistant','planner','builder'}: face.tool_loop_max_rounds=1
    monkeypatch.setenv('BOB_WORKFLOW_TURN_SECONDS','1')
    monkeypatch.setenv('BOB_WORKFLOW_TOOL_ROUNDS','1')
    outcome=await drive(h,row)
    assert outcome['status']=='completed',outcome.get('reason')
    assert h.store.record(row['id'])['coverage']==frozen


def test_legacy_null_face_fallback_and_new_frozen_fallback():
    old={'definition':{'tool_loop_max_rounds':None}}
    assert limits.frozen_rounds(old,100)==25
    assert limits.frozen_rounds({**old,'default_tool_loop_max_rounds':100},400)==100
    assert limits.frozen_rounds({'definition':{'tool_loop_max_rounds':50}},400)==50


@pytest.mark.asyncio
async def test_catalog_shape_revision_no_writes_and_process_provenance(setup):
    s,a,_=setup
    # The ordinary catalog is read often and stays small; the full list is its own view.
    ordinary=await call(s,a,'catalog')
    assert 'limits_registry' not in ordinary and ordinary['limits']['run_controller_limit']==4
    page=await call(s,a,'catalog',view='limits')
    assert set(page)=={'limits_registry'}
    registry=page['limits_registry']
    assert registry['schema']=='limits/1' and registry['revision'].startswith('limits/1:')
    assert set(registry['subsystems']) >= {'workflow','worker','auth','settings','linked_server','graph'}
    assert registry==limits.revise(deepcopy(registry))
    entries={e['name']:e for group in registry['subsystems'].values() for e in group}
    assert entries['worker.slots.effective']['effective']==1
    assert entries['workflow.parallelism']['effective']==2
    assert entries['workflow.wait_capacity']['available']
    assert entries['workflow.wait_capacity']['effective']==256
    assert entries['gateway.requests']['source']['kind']=='unavailable'
    original=registry['revision']
    limits.observe(registry,{'gateway.requests':(73,{'kind':'explicit_setting','reference':'gateway.config'})})
    assert registry['revision']!=original
    assert next(e for e in registry['subsystems']['gateway'] if e['name']=='gateway.requests')['effective']==73
    assert len(json.dumps(registry).encode()) < 8*1024*1024
    assert all(e['changeable'] is False for group in registry['subsystems'].values() for e in group)


def test_fresh_desktop_has_no_default_dollar_caps(monkeypatch):
    for name in ('backend.kimi_daily_usd','research.usd','council.usd'):
        spec=limits.SPECS[name]
        monkeypatch.delenv(spec['env'],raising=False)
        assert limits.value(name) is None
        monkeypatch.setenv(spec['env'],'0.5')
        assert limits.value(name)==0.5
        monkeypatch.setenv(spec['env'],'0')
        assert limits.value(name)==0
    # Source consumers must retain nullable semantics, not turn absence into a
    # private default or a fabricated huge dollar budget.
    for path in ('nodes/debate.py','nodes/grounding.py','research/converge.py','backends/_cost.py'):
        assert 'is not None' in (limits.ROOT/'bobclaw-core/core'/path).read_text(encoding='utf-8')
    from core.backends import _cost
    monkeypatch.setattr(_cost.config,'KIMI_PLATFORM_DAILY_USD_LIMIT',None)
    monkeypatch.setitem(_cost._DAILY_USD,_cost._today(),1000000.0)
    assert _cost.check_cap()[0] is True
    assert _cost.remaining_budget('kimi_platform')==float('inf')


def test_face_defaults_and_explicit_overlay_rounds(tmp_path,monkeypatch):
    import yaml
    from core.faces.registry import FaceRegistry
    from core.lane_config import configured_mode
    monkeypatch.setattr('core.faces.registry.configured_mode',lambda:False)
    templates=limits.ROOT/'bobclaw-core/core/faces/templates'
    registry=FaceRegistry(templates)
    assert registry.get_face('assistant').tool_loop_max_rounds==200
    assert registry.get_face('planner').tool_loop_max_rounds==200
    assert registry.get_face('builder').tool_loop_max_rounds==400
    raw=yaml.safe_load((templates/'builder.yaml').read_text(encoding='utf-8'))
    raw['tool_loop_max_rounds']=100
    (tmp_path/'builder.yaml').write_text(yaml.safe_dump(raw,allow_unicode=True),encoding='utf-8')
    assert FaceRegistry(tmp_path).get_face('builder').tool_loop_max_rounds==100
    raw['tool_loop_max_rounds']=401
    (tmp_path/'builder.yaml').write_text(yaml.safe_dump(raw,allow_unicode=True),encoding='utf-8')
    assert FaceRegistry(tmp_path).get_face('builder').tool_loop_max_rounds==401


@pytest.mark.asyncio
async def test_guide_reads_live_registry_values(monkeypatch):
    from core.guide import render
    from core.faces.registry import FaceRegistry
    registry=FaceRegistry(limits.ROOT/'bobclaw-core/core/faces/templates')
    monkeypatch.setenv('BOB_WORKFLOW_TURN_SECONDS','9876')
    text=(await render('limits',registry=registry,visible_faces=['builder']))['content']
    assert 'workflow.turn_seconds=9876 seconds' in text
    assert 'builder: tool rounds=400' in text
    assert 'one command at a time' in text and 'one builder at a time' in text
    # The waits and time limits the guide stated before this registry are still stated.
    from core.builder.service import APPROVAL_WAIT, COMMAND_DEFAULT_TIMEOUT, COMMAND_MAX_TIMEOUT
    from core.tools.ask import DEFAULT_TIMEOUT_S
    # O1: the old names are aliases of the live wait; the old 600 s stays as the unparked wait.
    live = limits.value('approval.live_wait')
    assert f'builder.approval_wait={live} seconds' in text and f'question.wait={live} seconds' in text
    assert f'approval.live_wait={live} seconds' in text
    assert f'approval.unparked_wait={APPROVAL_WAIT} seconds' in text and APPROVAL_WAIT == DEFAULT_TIMEOUT_S == 600
    assert 'approval.park_seconds=2592000 seconds' in text
    assert f'builder.command_default={COMMAND_DEFAULT_TIMEOUT} seconds' in text
    assert f'builder.command_max={COMMAND_MAX_TIMEOUT} seconds' in text
    assert 'portal.chat_active default=1800 seconds' in text and '=None' not in text
    topic=(limits.ROOT/'bobclaw-core/core/guide/topics/limits.md').read_text(encoding='utf-8')
    assert not any(c.isdigit() for c in topic)
