"""BU22: real preference transactions, route decisions and proposal coverage; no provider I/O."""
from copy import deepcopy
from dataclasses import replace
import importlib.util
import json
from pathlib import Path
import sqlite3
import sys
import time
from types import SimpleNamespace, ModuleType
from unittest.mock import AsyncMock

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
import pytest

# Import modules with bound catalog/lane aliases before installing test doubles.
from api import server
from core.nodes import execute, route
from core import agent_models as am, lane_config as lc
from core.execution.models import ExecutionError, Authority
from core.execution.workflow_context import current as stage_context
from core.faces import registry as fr
from test_workflow_authority import setup, proposal_args, call as workflow_call

READ_LANE_ON_DISK = lc.read_lane


@pytest.fixture(autouse=True)
def mock_redis():
    yield


@pytest.fixture
def configured(tmp_path, monkeypatch):
    monkeypatch.delenv('BOB_ROSTER_FILE', raising=False)
    monkeypatch.delenv('BOB_SERVICE_ROLE', raising=False)
    lane = lc.LaneConfiguration(tmp_path, {}, {
        'openai_codex': lc.LaneBackend('openai_codex','cloud','gpt-6.2-sol',models=('gpt-6.2-sol','gpt-6.1-sol')),
        'deepseek_v4_flash': lc.LaneBackend('deepseek_v4_flash','cloud','deepseek-v4-flash',models=('deepseek-v4-flash',)),
        'claude_code': lc.LaneBackend('claude_code','cli','opus',models=('opus','sonnet')),
        'codex_code': lc.LaneBackend('codex_code','cli','gpt-6.2-sol',models=('gpt-6.2-sol','gpt-6.1-sol')),
    }, 'openai_codex')
    monkeypatch.setattr(lc,'get_lane',lambda:lane)
    monkeypatch.setattr(lc,'read_lane',lambda root:lane)
    monkeypatch.setattr(am,'get_lane',lambda:lane)
    monkeypatch.setattr(fr,'get_lane',lambda:lane)
    monkeypatch.setattr(lc,'execution_mode',lambda:'legacy')
    registry = fr.FaceRegistry()
    monkeypatch.setattr(fr,'get_registry',lambda:registry)
    monkeypatch.setattr(fr,'get_default_registry',lambda:registry)
    choices = [v.row() for v in lane.backends.values()]
    monkeypatch.setattr(lc,'catalog',AsyncMock(return_value=choices))
    return lane,registry,choices


def change(configured, agent='builder', backend='deepseek_v4_flash', model='deepseek-v4-flash', key='request_001', revision=None, actor=None):
    lane,registry,choices=configured
    return am.change('set',{'agent_id':agent,'backend':backend,'model':model,
        'expected_revision':am.snapshot()[0] if revision is None else revision,'request_key':key},
        actor or {'kind':'owner_app','owner':'owner'},choices,registry)


def test_precedence_set_clear_cas_and_transactional_audit(configured):
    lane,registry,choices=configured
    assert am.selection('builder') == ({'backend':'openai_codex','model':'gpt-6.2-sol'},'default')
    result=change(configured)
    assert result['revision']==1 and result['change']['old'] is None
    assert result['change']['new']=={'backend':'deepseek_v4_flash','model':'deepseek-v4-flash'}
    assert am.selection('builder')[1]=='agent'
    assert am.selection('builder',model='gpt-6.1-sol') == ({'backend':'openai_codex','model':'gpt-6.1-sol'},'conversation')
    assert am.selection('builder',backend='openai_codex',model='gpt-6.1-sol') == (
        {'backend':'openai_codex','model':'gpt-6.1-sol'},'conversation')
    assert change(configured,revision=0)['replayed'] is True
    assert am.snapshot()[0]==1
    for kwargs,code in [({'key':'other_001','revision':0},'revision_conflict'),
                        ({'model':'different','revision':0},'request_key_used')]:
        with pytest.raises(ExecutionError) as e: change(configured,**kwargs)
        assert e.value.code==code
    result=am.change('clear',dict(agent_id='builder',expected_revision=1,request_key='clear_001'),
        {'kind':'owner_app','owner':'owner'},choices,registry)
    assert result['revision']==2 and result['change']['new'] is None
    assert result['change']['old']['backend']=='deepseek_v4_flash'
    assert am.selection('builder')[1]=='default'
    with sqlite3.connect(lane.root/'agent-models.sqlite3') as db:
        rows=db.execute('SELECT revision,time,actor,agent,old_value,new_value FROM changes ORDER BY revision').fetchall()
    assert len(rows)==2 and [r[0] for r in rows]==[1,2]
    assert all(r[1] and json.loads(r[2])['owner']=='owner' and r[3]=='builder' for r in rows)
    assert json.loads(rows[1][4])==result['change']['old']


@pytest.mark.parametrize('kwargs,code',[
    ({'agent':'unknown'},'unknown_agent'), ({'backend':'absent'},'model_unavailable'),
    ({'model':'withdrawn'},'model_unavailable'),
])
def test_refusals_list_choices_and_never_write(configured,kwargs,code):
    with pytest.raises(ExecutionError) as e: change(configured,**kwargs)
    assert e.value.code==code and 'Available models:' in e.value.detail
    if code=='model_unavailable': assert 'Settings, Keys and sign-ins' in e.value.detail
    assert am.snapshot()==(0,{})


@pytest.mark.asyncio
async def test_route_next_turn_snapshot_and_unavailable_no_fallback(configured,monkeypatch):
    from core.nodes import route
    lane,registry,choices=configured
    monkeypatch.setattr(route.teams,'require_team',lambda _:None)
    monkeypatch.setattr(route.teams,'get_active_team',lambda:None)
    monkeypatch.setattr('core.flight.enforcement.paused_flight_refusal',AsyncMock(return_value=None))
    state={'task':'hello','face_id':'builder','selected_face_id':'builder','messages':[]}
    before=await route._configured_route(state)
    assert (before['backend'],before['model_override'])==('openai_codex','gpt-6.2-sol')
    change(configured)
    after=await route._configured_route(state)
    assert (after['backend'],after['model_override'])==('deepseek_v4_flash','deepseek-v4-flash')
    assert before['backend']=='openai_codex'  # in-flight state is immutable
    assert registry.get_face('builder').preferred_backend=='deepseek_v4_flash'
    pin=await route._configured_route({**state,'backend_override':'openai_codex','model_override':'gpt-6.1-sol'})
    assert (pin['backend'],pin['model_override'])==('openai_codex','gpt-6.1-sol')
    partial=await route._configured_route({**state,'model_override':'gpt-6.1-sol'})
    assert (partial['backend'],partial['model_override'])==('openai_codex','gpt-6.1-sol')
    legacy=await route._configured_route({**state,'model_override':'openai_codex'})
    assert (legacy['backend'],legacy['model_override'])==('openai_codex','gpt-6.2-sol')
    lane.backends['deepseek_v4_flash']=replace(lane.backends['deepseek_v4_flash'],available=False,reason='key removed')
    # Refresh fake catalog evidence, just as lane catalog does on the live path.
    choices[:]=[v.row() for v in lane.backends.values()]
    failed=await route._configured_route(state)
    assert failed['backend'] is None and 'builder' in failed['error']
    assert 'deepseek-v4-flash' in failed['error'] and 'key removed' in failed['error']
    row=next(r for r in am.view(choices,registry)['agents'] if r['id']=='builder')
    assert not row['runnable'] and row['source']=='agent' and 'key removed' in row['reason']
    assert (await route._configured_route({**state,'backend_override':'openai_codex','model_override':'gpt-6.1-sol'}))['backend']=='openai_codex'


def test_codex_posture_and_roster_untouched(configured,monkeypatch):
    lane,registry,_=configured
    change(configured,backend='codex_code',model='gpt-6.1-sol')
    assert registry.get_face('builder').codex_posture['model']=='gpt-6.1-sol'
    monkeypatch.setenv('BOB_ROSTER_FILE','legacy-selector')
    legacy=fr.FaceRegistry(profiles_dir=registry._dir)
    assert not legacy._lane_managed
    assert legacy.get_face('builder').preferred_backend != 'codex_code'
    with pytest.raises(ExecutionError) as e: am.snapshot()
    assert e.value.code=='configured_lane_required'


def test_tools_only_assistant_and_never_in_stages(configured):
    _,registry,_=configured
    for face in registry.all_faces():
        offered=set(registry.get_allowed_tools(face.id)) & am.TOOL_NAMES
        assert offered==(am.TOOL_NAMES if face.id=='assistant' else set())
    token=stage_context.set(SimpleNamespace(face='assistant'))
    try: assert not (set(registry.get_allowed_tools('assistant')) & am.TOOL_NAMES)
    finally: stage_context.reset(token)


@pytest.mark.asyncio
async def test_native_tools_signed_context_self_change_and_forgeries(configured,monkeypatch):
    from core.tools import agent_models as tools, workflow_context as context
    from core.execution import api, owner
    from core.config import config
    from api.server import ROUTER_KEY
    lane,registry,choices=configured
    auth=Authority('lane','owner','owner',{},'portal',credential_epoch=1)
    monkeypatch.setattr(config,'BOBCLAW_SECRET','bu22-test-secret')
    monkeypatch.setattr(api,'lane_id',lambda:'lane')
    monkeypatch.setattr(api,'policy_epoch',lambda _:auth.policy_epoch)
    monkeypatch.setattr(api,'check_resources',AsyncMock())
    monkeypatch.setattr(owner,'owner_mapping',lambda o:o=='owner')
    monkeypatch.setattr(owner,'check_epoch',AsyncMock())
    app=web.Application();app[api.SERVICE_KEY]=SimpleNamespace(store=SimpleNamespace(pool=object()))
    app[ROUTER_KEY]=object();app.add_routes(tools.router)
    async with TestClient(TestServer(app)) as client:
        monkeypatch.setattr(config,'PORT',client.server.port)
        now=int(time.time())
        value=dict(authority=auth.as_dict(),conversation_id='conversation',face_id='assistant',iat=now,exp=now+600)
        proof=context.signature(value,config.BOBCLAW_SECRET)
        token=context.current.set((value,proof))
        try:
            from core import model_lists
            reading=AsyncMock();monkeypatch.setattr(model_lists,'refresh',reading)
            plain=await tools.agents_models.ainvoke({})
            assert plain['revision']==0 and reading.await_count==0
            assert set(plain['lists'])=={'claude','chatgpt','codex'} and 'read_at' in plain['lists']['chatgpt']
            assert (await tools.agents_models.ainvoke({'refresh':True}))['revision']==0 and reading.await_count==1
            # Another lane cannot have this lane's lists read, however well it signs.
            foreign={**value,'authority':{**value['authority'],'lane':'other'}}
            response=await client.post('/api/chat-agent-models/get',json=dict(context=foreign,
                vouch=context.signature(foreign,config.BOBCLAW_SECRET),args={'refresh':True}))
            assert response.status==403 and reading.await_count==1
            args=dict(agent_id='assistant',backend='deepseek_v4_flash',model='deepseek-v4-flash',expected_revision=0,request_key='self_001')
            result=await tools.agent_model_set.ainvoke(args)
            assert result['change']['applies']=='next_reply'
            assert result['change']['actor']==dict(kind='assistant_chat',owner='owner',agent_id='assistant',conversation_id='conversation')
            cleared=await tools.agent_model_clear.ainvoke(dict(agent_id='assistant',expected_revision=1,request_key='clear_002'))
            assert cleared['change']['old']==result['change']['new'] and cleared['change']['new'] is None
            for changed in ({**value,'face_id':'planner'}, {**value,'conversation_id':'forged'},
                            {**value,'authority':{**value['authority'],'owner':'other'}}):
                response=await client.post('/api/chat-agent-models/set',json=dict(context=changed,vouch=proof,args=args))
                assert response.status==403
            blocked=stage_context.set(object())
            try: assert (await tools.agents_models.ainvoke({}))['error']['code']=='owner_required'
            finally: stage_context.reset(blocked)
        finally: context.current.reset(token)
    assert am.snapshot()[0]==2


@pytest.mark.asyncio
@pytest.mark.parametrize('same_provider',[False,True])
async def test_real_workflow_proposal_uses_assignments_for_review_policy(configured,setup,same_provider):
    lane,registry,choices=configured
    service,auth,_=setup
    change(configured,'builder',backend='openai_codex',model='gpt-6.2-sol')
    change(configured,'reviewer',backend='openai_codex' if same_provider else 'deepseek_v4_flash',
        model='gpt-6.2-sol' if same_provider else 'deepseek-v4-flash',key='reviewer_001')
    definitions=lc.agent_service_definitions(choices)
    from core.roster import AgentServices
    AgentServices.model_validate(definitions)  # gateway's strict schema
    service.runtime.rows=[dict(binding_id=k,backend=v['backend'],model=v['model'],model_identity=v.get('model_identity','unknown'),
        family=v.get('family'),face_ids=[f.id for f in registry.all_faces()],tool_capable=True,runnable=True,reasons=[])
        for k,v in definitions['models'].items()]
    args=proposal_args();args['bindings']={}
    p=(await workflow_call(service,auth,'propose',**args))['proposal']
    bound=p['coverage']['bindings']
    assert bound['builder']['backend']=='openai_codex'
    assert bound['reviewer']['backend']==('openai_codex' if same_provider else 'deepseek_v4_flash')
    assert p['coverage']['review']['policy_met'] is (not same_provider)
    # An explicit proposal binding wins over the reviewer's assignment.
    args['request_key']='explicit-proposal'
    args['bindings']={'reviewer':bound['builder']['binding_id']}
    explicit=(await workflow_call(service,auth,'propose',**args))['proposal']
    assert explicit['coverage']['bindings']['reviewer']['backend']=='openai_codex'
    assert not explicit['coverage']['review']['policy_met']


def test_strict_catalog_contains_all_claude_choices(configured):
    _,_,choices=configured
    from core.roster import AgentServices
    specs=AgentServices.model_validate(lc.agent_service_definitions(choices)).models
    assert {v.model for v in specs.values() if v.backend=='claude_code'}=={'opus','sonnet'}


def test_online_backup_contains_assignment_revision_and_audit(configured,tmp_path):
    lane,_,_=configured
    change(configured)
    module_path=Path(__file__).resolve().parents[2]/'deploy/runtime/lib/agent_model_backup.py'
    spec=importlib.util.spec_from_file_location('bu22_backup',module_path)
    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    folder=tmp_path/'backup';folder.mkdir()
    module.backup(folder,[('owner',lane.root/'lane.env')])
    with sqlite3.connect(folder/'agent-models/owner.sqlite3') as db:
        assert db.execute('SELECT revision FROM model_state').fetchone()[0]==1
        assert db.execute('SELECT count(*) FROM changes').fetchone()[0]==1
        assert db.execute('SELECT agent FROM assignments').fetchone()[0]=='builder'


@pytest.mark.asyncio
@pytest.mark.parametrize('backend,model',[('claude_code','sonnet'),('codex_code','gpt-6.1-sol')])
async def test_claude_and_codex_keep_exact_assignment_on_next_turn(configured,monkeypatch,backend,model):
    from core.nodes import route
    monkeypatch.setattr(route.teams,'require_team',lambda _:None)
    monkeypatch.setattr(route.teams,'get_active_team',lambda:None)
    monkeypatch.setattr('core.flight.enforcement.paused_flight_refusal',AsyncMock(return_value=None))
    change(configured,backend=backend,model=model)
    selected=await route._configured_route({'task':'hello','face_id':'builder','selected_face_id':'builder','messages':[]})
    assert selected['backend']==backend and selected['model_override']==model
    assert selected['escalation_backend'] is None
    if backend=='codex_code': assert selected['codex_posture']['model']==model


@pytest.mark.asyncio
async def test_provider_admission_failure_keeps_diagnostics_out_of_text(configured,monkeypatch):
    from core.nodes import execute
    monkeypatch.setattr(execute,'_append_agent_turn_event',AsyncMock())
    result=await execute._execution_failure(dict(face_id='builder',backend='deepseek_v4_flash',model_override='deepseek-v4-flash'),
        lc.LaneConfigurationError('needs provider deepseek_v4_flash: key removed'))
    message=result['messages'][0]['content']
    assert message == 'Something went wrong inside Bob.' and result['failure']['code'] == 'internal_error'
    assert result['error']=='model_unavailable'


def test_concurrent_revision_writes_have_one_winner(configured):
    from concurrent.futures import ThreadPoolExecutor
    def attempt(key):
        try: return change(configured,key=key,revision=0)['revision']
        except ExecutionError as exc: return exc.code
    with ThreadPoolExecutor(max_workers=2) as pool:
        results=list(pool.map(attempt,['parallel_001','parallel_002']))
    assert sorted(map(str,results))==['1','revision_conflict']
    assert am.snapshot()[0]==1


@pytest.mark.parametrize('withdrawal',['key_removed','model_withdrawn'])
def test_assignment_rechecks_enrollment_files_without_restart(configured,monkeypatch,withdrawal):
    lane,registry,choices=configured
    values={'BOB_LANE_DEFAULT_BACKEND':'openai_codex','DEEPSEEK_API_KEY':'FAKE-FIXTURE-KEY','DEEPSEEK_MODEL':'deepseek-v4-flash'}
    def publish():
        (lane.root/'lane.env').write_text(''.join(k+'='+json.dumps(v)+'\n' for k,v in values.items()))
    publish()
    monkeypatch.setattr(lc,'read_lane',READ_LANE_ON_DISK)
    change(configured)
    if withdrawal=='key_removed': values.pop('DEEPSEEK_API_KEY')
    else: values['DEEPSEEK_MODEL']='withdrawal-fixture-new-model'
    publish()
    row=next(r for r in am.view(choices,registry)['agents'] if r['id']=='builder')
    assert not row['runnable'] and row['effective']['model']=='deepseek-v4-flash'
    assert 'builder' in row['reason'] and 'deepseek-v4-flash' in row['reason']
    with pytest.raises(lc.LaneConfigurationError):
        am.require_selection('builder',row['effective'],refresh=True)
    assert am.snapshot()[0]==1 and am.selection('builder')[1]=='agent'
    with pytest.raises(ExecutionError) as refused:
        change(configured,key='withdrawn_001')
    assert refused.value.code=='model_unavailable'
    offered=refused.value.detail.split('Available models: ',1)[1].split('. The owner',1)[0]
    assert 'deepseek-v4-flash' not in offered


@pytest.mark.asyncio
async def test_owner_operation_real_execution_vouch_needs_no_executor(configured,monkeypatch):
    from core.execution import api, owner
    from core.permissions import execution_vouch
    from core.config import config
    monkeypatch.setattr(config,'BOBCLAW_SECRET','bu22-owner-operation-test')
    monkeypatch.setattr(api,'lane_id',lambda:'lane')
    monkeypatch.setattr(owner,'owner_mapping',lambda o:o=='owner')
    monkeypatch.setattr(owner,'check_epoch',AsyncMock())
    auth=Authority('lane','owner','owner',{},'portal',policy_epoch=api.policy_epoch(config.BOBCLAW_SECRET),credential_epoch=1)
    app=web.Application();app[server.ROUTER_KEY]=object();app.add_routes(api.router)
    # No execution SERVICE_KEY, runner, cap or root settings helper is installed.
    async with TestClient(TestServer(app)) as client:
        async def request(op,args,actor=auth):
            now=int(time.time())
            envelope=dict(operation='agents.models.'+op,args=args,authority=actor.as_dict(),iat=now,exp=now+30)
            return await client.post('/api/execution/agents.models.'+op,json=dict(envelope=envelope,vouch=execution_vouch(envelope,config.BOBCLAW_SECRET)))
        response=await request('get',{})
        assert response.status==200 and (await response.json())['revision']==0
        args=dict(agent_id='builder',backend='deepseek_v4_flash',model='deepseek-v4-flash',expected_revision=0,request_key='owner_001')
        response=await request('set',args)
        result=await response.json()
        assert response.status==200,result
        assert result['change']['actor']==dict(kind='owner_app',owner='owner')
        response=await request('clear',dict(agent_id='builder',expected_revision=1,request_key='owner_002'))
        assert response.status==200 and (await response.json())['change']['new'] is None
        response=await request('set',{**args,'request_key':'denied_001'},replace(auth,token_type='agent'))
        assert response.status==403 and (await response.json())['error']['code']=='owner_required'


@pytest.mark.asyncio
async def test_named_team_map_still_routes_its_roles(configured,monkeypatch):
    """Review fix: a team map outranks the agent's assignment; a conversation pin outranks both."""
    from core.nodes import route
    lane,registry,_=configured
    monkeypatch.setattr(route.teams,'require_team',lambda _:None)
    monkeypatch.setattr(route.teams,'get_active_team',lambda:None)
    monkeypatch.setattr('core.flight.enforcement.paused_flight_refusal',AsyncMock(return_value=None))
    role=registry.get_face('builder').role
    slot={'backend':'claude_code','escalation_chain':['deepseek_v4_flash']}
    monkeypatch.setattr(route.teams,'_team_role_cfg',lambda team,r:[slot] if team=='crew' and r==role else None)
    monkeypatch.setattr(route.teams,'_primary_slot',lambda cfg:cfg[0] if cfg else None)
    monkeypatch.setattr(route.teams,'resolve',AsyncMock(return_value='claude_code'))
    change(configured)
    state={'task':'hello','face_id':'builder','selected_face_id':'builder','messages':[]}
    plain=await route._configured_route(state)
    assert (plain['backend'],plain['escalation_backend'])==('deepseek_v4_flash',None)
    mapped=await route._configured_route({**state,'team':'crew'})
    assert (mapped['backend'],mapped['model_override'],mapped['escalation_backend'])==('claude_code',None,'deepseek_v4_flash')
    pinned=await route._configured_route({**state,'team':'crew','backend_override':'openai_codex','model_override':'gpt-6.1-sol'})
    assert (pinned['backend'],pinned['model_override'],pinned['escalation_backend'])==('openai_codex','gpt-6.1-sol',None)


def test_update_backup_skips_what_it_cannot_copy_and_never_raises(configured,tmp_path):
    """Review fix: a damaged or unsafe preference file must not stop a runtime update."""
    lane,_,_=configured
    module_path=Path(__file__).resolve().parents[2]/'deploy/runtime/lib/agent_model_backup.py'
    spec=importlib.util.spec_from_file_location('bu22_backup_skip',module_path)
    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    damaged=tmp_path/'damaged';damaged.mkdir();(damaged/'agent-models.sqlite3').write_bytes(b'not a database'*64)
    folderish=tmp_path/'folderish';(folderish/'agent-models.sqlite3').mkdir(parents=True)
    absent=tmp_path/'absent';absent.mkdir()
    change(configured)
    folder=tmp_path/'backup';folder.mkdir()
    record=module.backup(folder,[('good',lane.root/'lane.env'),('damaged',damaged/'lane.env'),
        ('folderish',folderish/'lane.env'),('absent',absent/'lane.env')])
    assert record['good']=='copied' and record['damaged'].startswith('skipped') and record['folderish'].startswith('skipped')
    assert 'absent' not in record
    assert not (folder/'agent-models/damaged.sqlite3').exists()
    assert json.loads((folder/'agent-models/index.json').read_text())==record


def test_unavailable_sentence_never_prints_a_missing_model(configured):
    with pytest.raises(lc.LaneConfigurationError) as caught:
        am.require_selection('builder',{'backend':'absent_provider','model':None})
    assert 'None' not in str(caught.value) and '"absent_provider"' in str(caught.value)


def test_a_file_that_is_still_being_created_reads_as_nothing_assigned(configured):
    """The first change on a lane creates the file; a turn that reads at that moment must not fail."""
    import sqlite3
    from core import agent_models
    target = agent_models.preference_path()
    sqlite3.connect(target).close()
    assert target.exists() and agent_models.snapshot() == (0, {})
    db = sqlite3.connect(target)
    db.execute('CREATE TABLE model_state (id INTEGER PRIMARY KEY CHECK(id=1), revision INTEGER NOT NULL)')
    db.commit(); db.close()
    assert agent_models.snapshot() == (0, {})
    target.write_bytes(b'not a database at all, and long enough to be read as a header ' * 4)
    with pytest.raises(ExecutionError) as refused:
        agent_models.snapshot()
    assert refused.value.code == 'agent_models_unavailable'
