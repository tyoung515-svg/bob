"""Serial controller contracts; PostgreSQL concurrency lives in its opt-in gate."""
from copy import deepcopy
from datetime import datetime, timezone, timedelta

import pytest

from core.execution.agent_turn import StageContext
from core.execution.models import ExecutionError, digest
from core.execution.workflow_children import child_authority, validate_child
from core.execution import limits
from test_workflow_authority import call
from test_workflow_controller import harness, drive, mock_redis


async def child_fixture(h, row, key='units/one/work/build'):
    spec=dict(agent='builder',access='write',output='text',brief='Build one unit.',skills=[])
    unit=dict(id='one',title='One',brief='Build',acceptance='Works',depends_on=[])
    await h.controller.ensure_stage(row,key,dict(kind='agent',**spec),unit['id'])
    async def spawn(c,r):
        s=h.controller.stage(r,key)
        ch=await h.store.wf_spawn_child(c,row,r,s,spec,unit,r['coverage']['bindings']['builder'],key+'/1')
        if ch:
            s['child_spec']=spec
            await h.controller.stage_event(c,r,s)
        return ch
    child=await h.controller.change(row,spawn)
    return child,spec,unit


async def test_serial_children_own_models_conserve_and_match_report(harness):
    h=harness; h.fail_review=True
    row=await h.new('premade-sprint-board',same=True)
    w=await drive(h,row)
    assert w['status']=='completed',w['reason']
    read=(await call(h.service,h.auth,'run',run_id=row['id']))['run']
    assert read['children']['total']>=4
    assert read['children']['items']==w['report']['children']
    assert read['spend']==w['report']['spend']
    assert w['report']['review_downgraded'] is True
    child_calls=sum(ch['spend']['calls']['consumed'] for ch in read['children']['items'])
    root_calls=sum(s.get('calls',0) for s in w['stages'] if not s.get('child_id'))
    assert child_calls+root_calls==w['budget']['consumed_calls']==w['report']['calls_used']
    for ch in read['children']['items']:
        assert ch['state']=='succeeded'
        assert ch['model']['model']==w['report']['children'][read['children']['items'].index(ch)]['model']['model']
        for resource in ch['spend'].values():
            assert resource['allocated']==pytest.approx(sum(resource[k] for k in ('spent','reserved','unknown','available','returned')))
        assert ch['times']['released_at'] and ch['output_digest']
        assert ch['workspace_handle'] is None, 'Idle committed child still advertises a live tree'
        if ch['face']=='builder':
            assert ch['base_digest'] and ch['result_digest'], 'Writing child has no controller commit evidence'
        else:
            assert ch['result_digest'] is None, 'Read-only child was given a writable result line'
    assert h.store.pool.allocations[row['id'],'root']['delegated']==0


async def test_failed_child_keeps_charge_and_finish_replay_returns_nothing(harness):
    h=harness; row=await h.new('premade-sprint-board')
    ch,spec,_=await child_fixture(h,row)
    async def finish(c,r):
        s=h.controller.stage(r,ch['stage_key']); s['state']='running'
        await h.controller.stage_event(c,r,s)
        attempt=await h.store.wf_charge(c,row,s,ch['binding'],'request',r)
        await h.store.wf_model_result(c,row,attempt)
        s.update(state='failed',reason='known_failure')
        await h.controller.stage_event(c,r,s)
    await h.controller.change(row,finish)
    before=deepcopy(h.store.pool.allocations)
    async def replay(c,r):
        await h.store.wf_finish_child(c,('lane','owner',row['id']),ch['id'],'failed')
    await h.controller.change(row,replay)
    assert h.store.pool.allocations==before
    assert before[row['id'],ch['id']]['consumed']==1
    assert before[row['id'],'root']['consumed']==1
    assert before[row['id'],'root']['delegated']==0


@pytest.mark.parametrize('change,code',[
    ('depth','spawn_depth_limit'),('agent','child_not_granted'),('model','binding_unavailable'),
    ('scope','child_scope_denied'),('mode','child_mode_denied'),('tools','child_tool_denied'),
    ('network','child_network_denied'),('pause','run_paused'),('stop','run_stopped'),('revoke','grant_revoked'),('expiry','grant_expired'),
])
async def test_child_checks_name_the_refusal(harness,change,code):
    h=harness; row=await h.new('premade-sprint-board'); ch,spec,_=await child_fixture(h,row)
    record=h.store.record(row['id']); ch=deepcopy(ch)
    if change=='depth': ch['depth']+=1
    if change=='agent': ch['agent_alias']='not-granted'
    if change=='model': ch['binding']['model']='different'
    if change=='scope': ch['authority']['scope']={}
    if change=='mode': ch['authority']['mode']='yolo'
    if change=='tools': ch['authority']['tools'].append('settings_set')
    if change=='network': ch['authority']['network']={'policy':'anything'}
    if change=='pause': record['run']['status']='paused'
    if change=='stop': record['run']['status']='stopping'
    if change=='revoke': record['run']['grant']['active']=False
    if change=='expiry': ch['expires_at']=datetime.now(timezone.utc)-timedelta(seconds=1)
    with pytest.raises(ExecutionError) as failure:
        validate_child(record,ch,spec,now=datetime.now(timezone.utc))
    assert failure.value.code==code
    assert failure.value.detail.endswith('.')


async def test_changed_live_child_binding_blocks_before_charge(harness,monkeypatch):
    h=harness; row=await h.new('premade-sprint-board'); ch,spec,_=await child_fixture(h,row)
    r=h.store.record(row['id']); stage=h.controller.stage(r,ch['stage_key'])
    ctx=StageContext(h.controller,row,r,stage,spec,ch['binding'],'builder')
    original=h.controller.service.runtime.bindings
    async def changed(auth):
        bindings=await original(auth)
        for binding in bindings: binding['model']='replacement'
        return bindings
    monkeypatch.setattr(h.controller.service.runtime,'bindings',changed)
    with pytest.raises(ExecutionError) as failure: await h.controller.charge(ctx,[])
    assert failure.value.code=='binding_unavailable'
    assert not h.store.pool.attempts


async def test_child_read_pages_and_foreign_cursor(harness):
    h=harness; row=await h.new('premade-sprint-board'); await drive(h,row)
    all_ids=[]; cursor=None
    while True:
        args=dict(run_id=row['id'],child_limit=1)
        if cursor: args['child_cursor']=cursor
        page=(await call(h.service,h.auth,'run',**args))['run']['children']
        all_ids.extend(ch['id'] for ch in page['items']); cursor=page['next_cursor']
        if cursor is None: break
    assert len(all_ids)==len(set(all_ids))==page['total']
    with pytest.raises(ExecutionError,match='invalid_cursor'):
        await call(h.service,h.auth,'run',run_id=row['id'],child_cursor='foreign')


async def test_wait_capacity_queues_without_creating_or_charging(harness,monkeypatch):
    h=harness; row=await h.new('premade-sprint-board')
    monkeypatch.setitem(limits.SPECS['workflow.wait_capacity'],'default',1)
    # An existing owner gate occupies the only slot. Nothing is discarded.
    record=h.store.data['lane','owner','run',row['id']]
    record['run']['needs_you']=[dict(wait_id='existing',stage_key='board',state='open')]
    from core.execution.workflow_context import WorkflowParked
    with pytest.raises(WorkflowParked):
        await h.controller.agent(row,'units/one/work/build',dict(agent='builder',access='write',output='text',brief='Build',skills=[]),{},dict(id='one'))
    w=h.store.record(row['id'])['run']
    assert w['status']=='queued' and w['needs_you'][0]['wait_id']=='existing'
    assert next(s for s in w['stages'] if s['key']=='units/one/work/build')['reason']=='wait_capacity'
    assert not h.store.pool.children and not h.store.pool.attempts


async def test_restart_preserves_finished_child_and_marks_only_inflight_unknown(harness):
    h=harness; row=await h.new('premade-sprint-board')
    done,spec,_=await child_fixture(h,row)
    async def finish(c,r):
        s=h.controller.stage(r,done['stage_key']); s.update(state='succeeded',output={'text':'kept'},output_artifact_id='kept')
        await h.controller.stage_event(c,r,s)
    await h.controller.change(row,finish)
    active,_,_=await child_fixture(h,row,'units/two/work/build')
    async def dispatch(c,r):
        s=h.controller.stage(r,active['stage_key']); s.update(state='running',conversation_id=None,request_id=None)
        await h.controller.stage_event(c,r,s)
        await h.store.wf_charge(c,row,s,active['binding'],'in flight',r)
    await h.controller.change(row,dispatch)
    saved=deepcopy(h.store.pool.children[done['id']])
    row['generation']+=1; h.store.generations[row['id']]=row['generation']
    assert await h.controller.interrupted(row)
    assert h.store.pool.children[done['id']]==saved
    assert h.store.pool.children[active['id']]['state']=='interrupted'
    assert next(iter(h.store.pool.attempts.values()))['state']=='unknown'
    assert h.store.pool.allocations[row['id'],'root']['consumed']==1
    w=h.store.record(row['id'])['run']; wait=w['needs_you'][0]
    assert wait['choices']==['Resume this stage','Stop'] and wait['child_id']==active['id']


async def test_old_run_and_definition_keep_root_path(harness):
    h=harness; row=await h.new()
    record=h.store.data['lane','owner','run',row['id']]
    record['coverage']['limits'].pop('child_depth',None)
    record['coverage'].pop('child_network',None)
    assert not (await call(h.service,h.auth,'run',run_id=row['id']))['run']['children']['items']
    assert (await drive(h,row))['status']=='completed'
    assert not h.store.pool.children


async def test_unsent_child_survives_controller_lease_after_task_approval(harness):
    h=harness; row=await h.new('premade-sprint-board'); child,spec,_=await child_fixture(h,row)
    row['generation']+=1; h.store.generations[row['id']]=row['generation']
    async def validate(c,r):
        stage=h.controller.stage(r,child['stage_key'])
        return await h.store.wf_validate_child(c,row,r,stage,spec,child['binding'])
    adopted=await h.controller.change(row,validate)
    assert adopted['id']==child['id'] and adopted['generation']==row['generation']
    assert len(h.store.pool.children)==1 and not h.store.pool.attempts


async def test_legacy_foreach_pending_stage_gets_parent_without_restarting_finished_work(harness):
    h=harness; row=await h.new('premade-sprint-board')
    spec=dict(kind='agent',agent='builder',access='write',output='text',brief='Build',skills=[])
    stage=await h.controller.ensure_stage(row,'units/u/work/build',spec,'u')
    record=h.store.data['lane','owner','run',row['id']]
    old=next(s for s in record['run']['stages'] if s['key']==stage['key']); old.pop('foreach_parent')
    record['coverage']['limits'].pop('child_depth',None); record['coverage'].pop('child_network',None)
    migrated=await h.controller.ensure_stage(row,stage['key'],spec,'u')
    assert migrated['foreach_parent']=='units' and migrated['state']=='pending'
    assert (await drive(h,row))['status']=='completed'


async def test_child_question_reuses_reserved_slot_at_limit(harness,monkeypatch):
    h=harness; h.ask=True
    monkeypatch.setitem(limits.SPECS['workflow.wait_capacity'],'default',1)
    observed=[]
    async def waiting(row,w,wait):
        if wait['kind']=='question':
            assert wait.get('child_id'), 'Child question lost its durable child identity'
            ch=h.store.pool.children[wait['child_id']]
            assert ch['wait_reserved'] and ch['state']=='waiting'
            observed.append(wait['child_id'])
    h.on_wait=waiting
    row=await h.new('premade-sprint-board')
    assert (await drive(h,row))['status']=='completed'
    assert len(set(observed))==2


async def test_child_reviewer_question_capability_adds_no_effect_tools(harness):
    from types import SimpleNamespace
    h=harness; row=await h.new('premade-sprint-board'); r=h.store.record(row['id'])
    ctx=StageContext(h.controller,row,r,dict(key='review',child_id='review-child'),
        dict(agent='reviewer',access='read'),r['coverage']['bindings']['reviewer'],'reviewer')
    tools=ctx.filter_tools([SimpleNamespace(name=n) for n in ('bob_guide','fs_read','shell_run','fs_write')])
    assert {t.name for t in tools}=={'bob_guide','fs_read','ask_operator'}


async def test_child_storage_failure_sends_nothing_and_names_receipt_refusal(harness,monkeypatch):
    from unittest.mock import AsyncMock
    h=harness; row=await h.new('premade-sprint-board')
    monkeypatch.setattr(h.store,'wf_spawn_child',AsyncMock(side_effect=OSError('receipt storage failed')))
    with pytest.raises(ExecutionError) as failed:
        await h.controller.agent(row,'units/u/work/build',dict(agent='builder',access='write',output='text',brief='Build',skills=[]),{},dict(id='u'))
    assert failed.value.code=='receipt_storage_unavailable'
    assert failed.value.detail=='The child could not start because its execution record could not be saved.'
    assert not h.calls and not h.store.pool.children and not h.store.pool.attempts


async def test_a_child_has_the_web_tools_and_network_rules_of_a_stage(harness):
    """A child is no wider than its parent, and no narrower than a stage is today."""
    from core.execution.workflow_children import child_authority
    h=harness; row=await h.new('premade-sprint-board'); ch,spec,_=await child_fixture(h,row)
    record=h.store.record(row['id'])
    for face in record['resolved']['faces']:
        frozen=set(record['resolved']['faces'][face]['definition'].get('allowed_tools',[]))
        authority=child_authority(record,spec,face)
        if face!='reviewer':
            assert {'web_search','web_fetch'} & frozen <= set(authority['tools']), face
        assert authority['network']=={'policy':'project'}
    # A run started before this round has no network field in its coverage and still works.
    record['coverage'].pop('child_network',None)
    assert child_authority(record,spec,ch['face'])['network']=={'policy':'project'}
