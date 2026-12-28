"""Opt-in real DDL/Store gate, isolated in a rolled-back PostgreSQL schema.

WORKFLOW_TEST_POSTGRES_URL must identify an explicitly disposable test database.
No default, production URL or secret file is consulted.
"""
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
import json
import os
from types import SimpleNamespace
import uuid

import pytest

from core.execution.store import Store
from core.execution.models import ExecutionError
from core.execution.workflows import WorkflowService
from test_workflow_authority import Runtime, call, proposed, start, setup
import asyncio
import pytest_asyncio
from copy import deepcopy


@pytest_asyncio.fixture
async def child_postgres(setup,monkeypatch):
    """Committed isolated schema: each racer gets a real independent connection."""
    url=os.environ.get('WORKFLOW_TEST_POSTGRES_URL')
    if not url: pytest.skip('WORKFLOW_TEST_POSTGRES_URL not configured; SW3 real transactions not run')
    import asyncpg
    from unittest.mock import AsyncMock
    monkeypatch.setattr('core.execution.owner.check_epoch',AsyncMock())
    admin=await asyncpg.connect(url)
    name='sw3_'+uuid.uuid4().hex
    await admin.execute('CREATE SCHEMA '+name)
    pool=None
    try:
        async def configure(c): await c.execute('SET search_path TO '+name+',public')
        pool=await asyncpg.create_pool(url,min_size=2,max_size=4,setup=configure)
        async with pool.acquire() as c:
            initial=(Path(__file__).resolve().parents[2]/'init.sql').read_text(encoding='utf-8')
            await c.execute(initial.replace('CREATE EXTENSION IF NOT EXISTS "uuid-ossp";',''))
        store=Store(pool,'lane'); await store.initialize(); await store.initialize()
        _,auth,click=setup
        class ChildRuntime(Runtime):
            async def resolve(self,c,a,args,d,project):
                result=await super().resolve(c,a,args,d,project)
                result['faces']={face:dict(definition={'allowed_tools':['bob_guide','ask_operator','fs_read','fs_write','shell_run']},digest='test')
                    for face in ('planner','builder','reviewer')}
                return result
        async with pool.acquire() as c: now=await store.wf_clock(c)
        service=WorkflowService(SimpleNamespace(store=store),runtime=ChildRuntime(),test_only_runner_available=True,clock=lambda:now)
        proposal=await proposed(service,auth,expires_at=(now+timedelta(days=1)).isoformat())
        run=(await start(service,click,proposal))['run']
        row=await store.claim('sw3-postgres',workflows=True)
        assert row and row['id']==run['id'], 'SW3 test run must be claimed by workflow controller'
        async with store.transaction() as c:
            record=await store.wf_get(c,auth,'run',row['id'])
            record['run']['status']='running'
            parent=dict(key='units',ordinal=40,kind='foreach',state='pending',agent_alias=None,conversation_id=None,request_id=None)
            record['run']['stages'].append(parent)
            await store.wf_stage(c,auth,row['id'],parent)
            await store.wf_run(c,auth,record)
        spec=dict(agent='builder',access='write',output='text',brief='Build supplied unit',skills=[])
        async def spawn(key='units/u/build',request_key='spawn-one'):
            async with store.transaction() as c:
                await store._lock_pools(c,('lane',auth.owner,row['id']))
                await store._fenced(c,row)
                record=await store.wf_get(c,auth,'run',row['id'])
                stage=next((s for s in record['run']['stages'] if s['key']==key),None)
                if stage is None:
                    stage=dict(key=key,ordinal=max(s['ordinal'] for s in record['run']['stages'])+1,kind='agent',state='pending',
                        foreach_parent='units',agent_alias='builder',conversation_id=None,request_id=None,actual_models=[])
                    record['run']['stages'].append(stage)
                    await store.wf_stage(c,auth,row['id'],stage)
                child=await store.wf_spawn_child(c,row,record,stage,spec,{'id':key,'acceptance':'test'},record['coverage']['bindings']['builder'],request_key)
                if child:
                    stage['child_spec']=deepcopy(spec)
                    await store.wf_stage(c,auth,row['id'],stage)
                await store.wf_run(c,auth,record)
                return child
        yield SimpleNamespace(store=store,pool=pool,service=service,auth=auth,click=click,row=row,spec=spec,spawn=spawn)
    finally:
        if pool is not None: await pool.close()
        await admin.execute('DROP SCHEMA '+name+' CASCADE')
        await admin.close()


async def test_wf1_real_reply_upserts_events_and_phone_completion(child_postgres):
    from core.execution.agent_turn import StageContext
    from core.execution.workflow_controller import WorkflowController

    h=child_postgres
    controller=WorkflowController(SimpleNamespace(store=h.store,admission=SimpleNamespace(store=h.store)))
    async with h.store.transaction() as c:
        record=await h.store.wf_get(c,h.auth,'run',h.row['id'])
        # ChildRuntime only records workspace admission. Conversation rows
        # still need a real project for the production foreign key.
        await c.execute('INSERT INTO projects(id,user_id,name) VALUES($1,$2,$3) ON CONFLICT(id) DO NOTHING',
                        uuid.UUID(record['run']['project_id']),h.auth.owner,'Workflow fixture')
        s=record['run']['stages'][0]
        s.update(request_id=str(uuid.uuid4()),conversation_id=str(uuid.uuid4()))
        outro={**s,'key':'parallel','request_id':str(uuid.uuid4()),'conversation_id':str(uuid.uuid4())}
        for stage in (s,outro):
            await h.store.wf_conversation(c,h.auth,record,stage,'planner')
            await c.execute('INSERT INTO channel_follows(conversation_id,owner) VALUES($1,$2)',
                uuid.UUID(stage['conversation_id']),h.auth.owner)
        # Seed the pre-WF1 state through SQL, then verify the store strips it
        # without changing the exact prompt digest or review evidence.
        s['envelope']={'review_evidence':{'snapshot':{'digest':'frozen'}},
            'prior_receipts':[{'envelope':{'prior_receipts':[{'envelope':{}}]}}]}
        input_digest=s['input_digest']
        await h.store.wf_run(c,h.auth,record)
    async with h.pool.acquire() as c:
        initial=await c.fetchrow('SELECT revision,workflow_state,event_seq FROM agent_runs WHERE id=$1',h.row['id'])
    ctx=StageContext(controller,h.row,record,s,{},None,'planner')
    parallel=StageContext(controller,h.row,record,outro,{},None,'planner')
    event={'type':'token','content':'first'}
    await asyncio.gather(controller.stream(ctx,event),controller.stream(parallel,{'type':'token','content':'parallel'}))
    await controller.stream(ctx,event)
    await controller.stream(ctx,{'type':'token','content':' and second'})
    await ctx.finish_piece()
    # Recovery seals the last durable prefix of the other attempt.
    async with h.store.transaction() as c:
        await h.store.wf_finish_interrupted_reply(c,outro)
        await h.store.wf_finish_interrupted_reply(c,outro)
        messages=await c.fetch("SELECT id,content,metadata FROM messages WHERE conversation_id=$1",
                               uuid.UUID(s['conversation_id']))
        assert len(messages)==1 and messages[0]['content']=='first and second'
        assert json.loads(messages[0]['metadata'])['workflow_streaming'] is False
        phone=await c.fetch('SELECT source_id,payload FROM channel_events WHERE conversation_id=$1 ORDER BY id',
                            uuid.UUID(s['conversation_id']))
        assert [json.loads(p['payload']) for p in phone]==[
            {'workflow_streaming':True},{'workflow_streaming':False}]
        assert {p['source_id'] for p in phone}=={str(messages[0]['id'])}
        parallel_phone=await c.fetch('SELECT payload FROM channel_events WHERE conversation_id=$1 ORDER BY id',
                                     uuid.UUID(outro['conversation_id']))
        assert [json.loads(p['payload']) for p in parallel_phone]==[
            {'workflow_streaming':True},{'workflow_streaming':False}]
        current=await c.fetchrow('SELECT revision,workflow_state,event_seq FROM agent_runs WHERE id=$1',h.row['id'])
        assert current==initial
        resumed=await h.store.wf_get(c,h.auth,'run',h.row['id'])
        stage=resumed['run']['stages'][0]
        assert stage['envelope']=={'review_evidence':{'snapshot':{'digest':'frozen'}}}
        assert stage['input_digest']==input_digest
        assert resumed['run']['event_seq']==initial['event_seq']+3
        await h.store._event(c,(h.auth.lane,h.auth.owner,h.row['id']),'paused',{'reason':'owner policy'})
        resumed=await h.store.wf_get(c,h.auth,'run',h.row['id'])
        await h.service.event(c,h.auth,resumed,'activity',{'content':'after the chunks'})
    events=await call(h.service,h.auth,'events',run_id=h.row['id'],after_seq=initial['event_seq'])
    assert [e['seq'] for e in events['events']]==list(range(initial['event_seq']+1,initial['event_seq']+6))
    assert events['events'][-2]['payload']=={'reason':'owner policy'}
    assert [e['payload']['content'] for e in events['events'] if e['stage_key']==s['key']]==['first',' and second']


async def test_sw4_real_child_fields_join_apply_history_and_restart(child_postgres,tmp_path):
    """Real existing migration columns plus durable run-state receipt projection."""
    from core.execution.child_workspaces import History
    h=child_postgres;child=await h.spawn()
    workspace=tmp_path/'project';workspace.mkdir();(workspace/'a').write_bytes(b'base\r\n')
    trees=tmp_path/'trees';trees.mkdir();history=History(tmp_path/'history')
    base=history.create(workspace)['base_commit']
    entry=history.tree(trees,child['id'],'units/u')
    async with h.store.transaction() as c:
        record=await h.store.wf_get(c,h.auth,'run',h.row['id'])
        stage=next(s for s in record['run']['stages'] if s.get('child_id')==child['id'])
        stage.update(tree_bound=True,workspace_handle=entry['workspace_handle'],base_digest=base,result_digest=None,state='running')
        await h.store.wf_stage(c,h.auth,h.row['id'],stage)
        await h.store.wf_run(c,h.auth,record)
    async with h.pool.acquire() as c:
        persisted=await c.fetchrow('SELECT workspace_handle,base_digest,result_digest FROM workflow_children WHERE id=$1',child['id'])
        assert persisted['workspace_handle']==entry['workspace_handle'], 'Postgres child record lost the admitted tree handle'
        assert persisted['base_digest']==base and persisted['result_digest'] is None, 'Postgres child did not retain its immutable starting commit'
    tree=trees/entry['workspace_handle'][4:];(tree/'a').write_bytes(b'new\n')
    (tree/'.env').write_bytes(b'not retained')
    (tree/'.pytest_cache').mkdir()
    final=history.finish(trees,child['id'],idle=True);join=history.join('units/u',base);apply=history.apply(workspace)
    async with h.store.transaction() as c:
        record=await h.store.wf_get(c,h.auth,'run',h.row['id'])
        stage=next(s for s in record['run']['stages'] if s.get('child_id')==child['id'])
        stage.update(workspace_handle=None,result_digest=final['result_digest'],left_out=final['left_out'],state='succeeded')
        await h.store.wf_stage(c,h.auth,h.row['id'],stage)
        from core.execution.workflow_controller import WorkflowController
        controller=WorkflowController(SimpleNamespace(store=h.store,admission=SimpleNamespace(store=h.store)))
        controller.history=lambda record:history
        controller.history_view(record)
        await h.service.make_report(c,h.auth,record)
        await h.store.wf_run(c,h.auth,record)
    # Reapply every registered additive migration; neither history nor existing
    # child columns may be reset. This uses real DDL, not a query-text fake.
    await h.store.initialize();await h.store.initialize()
    async with h.store.transaction() as c:
        record=await h.store.wf_get(c,h.auth,'run',h.row['id'])
        page=await h.store.wf_children(c,h.auth,h.row['id'])
        saved=page['items'][0]
        assert saved['base_digest']==base and saved['result_digest']==final['result_digest'], 'Repeated migrations or restart lost child commit columns'
        assert saved['workspace_handle'] is None, 'Removed child tree is still advertised as present'
        assert record['run']['history']['joins']==[join], 'Postgres workflow state lost the durable join receipt'
        assert record['run']['history']['applies']==[apply], 'Postgres workflow state lost the durable apply receipt'
        assert record['run']['report']['history']==record['run']['history'], 'Report and durable history disagree after restart'
        assert record['run']['history']['applied_workspace_digest'], 'Applied workspace digest was not persisted for the next history round'
        assert record['run']['report']['children'][0]['left_out']['credential']['paths'] == ['.env'], 'Postgres report lost child left_out evidence'
        assert record['run']['report']['children'][0]['left_out']['dependency']['paths'] == ['.pytest_cache'], 'Postgres report lost excluded child cache evidence'
        assert apply['digest_kind'] == 'applied_paths/1', 'Postgres apply receipt lost the changed-path digest contract'


async def test_children_real_concurrent_request_key_is_one_child(child_postgres):
    h=child_postgres
    a,b=await asyncio.gather(h.spawn(),h.spawn())
    assert a['id']==b['id'], 'Concurrent identical spawn keys must return the same child'
    async with h.pool.acquire() as c:
        assert await c.fetchval('SELECT count(*) FROM workflow_children')==1, 'Spawn key duplicated child rows'
        assert await c.fetchval("SELECT count(*) FROM agent_budget_allocations WHERE id<>'root'")==1, 'Spawn replay duplicated budget allocation'
    with pytest.raises(ExecutionError,match='idempotency_conflict'):
        await h.spawn('units/different/build','spawn-one')


async def test_children_real_concurrent_allocations_cannot_overspend(child_postgres):
    h=child_postgres
    outcomes=await asyncio.gather(h.spawn('units/a/build','a'),h.spawn('units/b/build','b'),return_exceptions=True)
    assert sum(isinstance(x,dict) for x in outcomes)==1, 'Serial child allocations must not both reserve the same root remainder'
    denied=next(x for x in outcomes if isinstance(x,Exception))
    assert isinstance(denied,ExecutionError) and denied.code=='allocation_shortfall', 'Losing allocator must name allocation_shortfall'
    async with h.pool.acquire() as c:
        root=await c.fetchrow("SELECT * FROM agent_budget_allocations WHERE id='root'")
        children=await c.fetchval("SELECT sum(allowance) FROM agent_budget_allocations WHERE id<>'root'")
        assert children==root['delegated']<=root['allowance'], 'Concurrent reservations overspent root allocation'


async def test_children_real_failed_spend_double_finish_and_read_report(child_postgres):
    h=child_postgres; child=await h.spawn()
    async with h.store.transaction() as c:
        await h.store._lock_pools(c,('lane',h.auth.owner,h.row['id'])); await h.store._fenced(c,h.row)
        record=await h.store.wf_get(c,h.auth,'run',h.row['id'])
        stage=next(s for s in record['run']['stages'] if s.get('child_id')==child['id'])
        stage['state']='running'; await h.store.wf_stage(c,h.auth,h.row['id'],stage)
        attempt=await h.store.wf_charge(c,h.row,stage,child['binding'],'one request',record)
        await h.store.wf_model_result(c,h.row,attempt)
        stage.update(state='failed',reason='known_failure')
        record['run']['budget']['consumed_calls']+=1
        await h.store.wf_stage(c,h.auth,h.row['id'],stage)
        await h.store.wf_run(c,h.auth,record)
    async with h.store.transaction() as c:
        await h.store._lock_pools(c,('lane',h.auth.owner,h.row['id'])); await h.store._fenced(c,h.row)
        before=dict(await c.fetchrow("SELECT * FROM agent_budget_allocations WHERE id='root'"))
        await h.store.wf_finish_child(c,('lane',h.auth.owner,h.row['id']),child['id'],'failed')
        assert dict(await c.fetchrow("SELECT * FROM agent_budget_allocations WHERE id='root'"))==before, 'Repeated finish refunded twice'
        assert before['consumed']==1 and before['delegated']==0, 'Failed child must retain its spent call and return only unused calls'
        record=await h.store.wf_get(c,h.auth,'run',h.row['id'])
        await h.service.make_report(c,h.auth,record,publish=False)
        read=await h.service._run(c,h.auth,{'run_id':h.row['id']})
        assert read['run']['children']['items']==record['run']['report']['children'], 'Run read and report disagree on child spend'
        assert read['run']['spend']==record['run']['report']['spend'], 'Run read and report disagree on root spend'
        spend=read['run']['children']['items'][0]['spend']['calls']
        assert spend['allocated']==sum(spend[k] for k in ('spent','reserved','unknown','available','returned')), 'Child calls are not conserved'


async def test_children_real_wait_reservation_at_capacity_queues(child_postgres,monkeypatch):
    from core.execution.limits import SPECS
    h=child_postgres
    monkeypatch.setitem(SPECS['workflow.wait_capacity'],'default',1)
    async with h.store.transaction() as c:
        record=await h.store.wf_get(c,h.auth,'run',h.row['id']); stage=record['run']['stages'][0]
        wait=dict(wait_id='occupied',record_id='owner',stage_key=stage['key'],kind='gate',state='open',expires_at=record['run']['grant']['expires_at'])
        await h.store.wf_open_wait(c,h.auth,h.row['id'],stage,wait)
    assert await h.spawn() is None, 'Wait exhaustion must queue admission, not fail or dispatch'
    async with h.store.transaction() as c:
        assert await c.fetchval('SELECT count(*) FROM workflow_children')==0, 'Child admitted without its reserved owner question'
        wait['state']='answered'; await h.store.wf_wait(c,h.auth,h.row['id'],wait,{'decision':'approve'})
    assert (await h.spawn())['id'], 'Resolving a wait must allow the queued child to be admitted'


async def test_children_real_unknown_job_holds_and_receipt_reconciliation(child_postgres):
    from core.execution.job_store import JobStore
    from core.execution.models import canonical
    h=child_postgres; child=await h.spawn(); execution=uuid.uuid4().hex
    keys=('lane',h.auth.owner,h.row['id'])
    async with h.store.transaction() as c:
        await c.execute("INSERT INTO worker_callers(lane,owner,principal,caller_group,boundary) VALUES($1,$2,$2,'test',$3)",keys[0],keys[1],h.row['boundary'])
        await c.execute('''INSERT INTO worker_job_attempts(lane,owner,principal,caller_group,execution_id,logical_job_id,run_id,
            run_generation,request,admission_digest,selected_seconds,boundary,outcome,effective_seconds,budget_hold_seconds,
            dispatched_at,workflow_child_id) VALUES($1,$2,$2,'test',$4,$4,$3,$5,'{}','test',100,$6,'running',100,130,clock_timestamp(),$7)''',
            *keys,execution,h.row['generation'],h.row['boundary'],child['id'])
        await c.execute('UPDATE run_job_accounts SET dispatched=1,held=1,seconds_held=130 WHERE lane=$1 AND owner=$2 AND run_id=$3',*keys)
        await c.execute('UPDATE workflow_children SET job_attempts=1,job_seconds_held=130 WHERE lane=$1 AND owner=$2 AND run_id=$3 AND id=$4',*keys,child['id'])
    jobs=JobStore(h.pool,'lane')
    async with h.store.transaction() as c:
        job=dict(await c.fetchrow('SELECT * FROM worker_job_attempts WHERE execution_id=$1',execution))
        await jobs._settle(c,job,dict(outcome='unknown',cleanup='idle_proved'),None,check_identity=False)
        await jobs._settle(c,job,dict(outcome='unknown',cleanup='idle_proved'),None,check_identity=False)
        account=await c.fetchrow('SELECT * FROM run_job_accounts')
        assert account['seconds_held']==130 and account['unknown']==1, 'Unknown replay must keep one full time hold'
        run=await c.fetchrow('SELECT status,reason,event_seq,workflow_state FROM agent_runs')
        assert (run['status'],run['reason'])!=('paused','worker_outcome_unknown'), 'An unknown command must not pause the workflow row behind the controller'
        assert run['event_seq']==json.loads(run['workflow_state'])['run']['event_seq']==await c.fetchval('SELECT max(seq) FROM agent_run_events'), 'Something other than the workflow took one of its event numbers'
        record=await h.store.wf_get(c,h.auth,'run',h.row['id'])
        record['run']['status']='unknown'
        await h.service.make_report(c,h.auth,record)
    async with h.store.transaction() as c:
        job=dict(await c.fetchrow('SELECT * FROM worker_job_attempts WHERE execution_id=$1',execution))
        receipt=dict(outcome='succeeded',cleanup='idle_proved',execution_seconds=40,cleanup_seconds=0)
        await jobs._settle(c,job,receipt,None,check_identity=False,recovered=True)
        await jobs._settle(c,job,receipt,None,check_identity=False,recovered=True)
        account=await c.fetchrow('SELECT * FROM run_job_accounts')
        ch=await c.fetchrow('SELECT * FROM workflow_children')
        assert account['seconds_used']==ch['job_seconds_used']==40, 'Job settlement must charge child and root equally once'
        assert account['seconds_held']==ch['job_seconds_held']==0 and account['unknown']==0, 'Known receipt must release unknown hold once'
        read=(await h.service._run(c,h.auth,{'run_id':h.row['id']}))['run']
        assert read['spend']==read['report']['spend'], 'Reconciliation left the root report holding stale unknown spend'
        assert read['children']['items']==read['report']['children'], 'Reconciliation left stale per-child spend in the report'
        await h.store.wf_finish_child(c,keys,child['id'],'failed')
        page=await h.store.wf_children(c,h.auth,h.row['id'])
        for resource in page['items'][0]['spend'].values():
            assert resource['allocated']==pytest.approx(sum(resource[k] for k in ('spent','reserved','unknown','available','returned'))), 'Settlement violated child conservation'


async def test_children_real_pages_follow_the_order_of_the_work(child_postgres):
    h=child_postgres; keys=('lane',h.auth.owner,h.row['id']); made=[]
    for name in ('a','b','c','d','e'):
        child=await h.spawn('units/'+name+'/build','spawn-'+name)
        assert child, 'A child must be admitted once the one before it has finished and returned its budget'
        made.append(child['id'])
        async with h.store.transaction() as c:
            await h.store.wf_finish_child(c,keys,child['id'],'succeeded')
    seen=[]; cursor=None
    async with h.store.transaction() as c:
        while True:
            page=await h.store.wf_children(c,h.auth,h.row['id'],cursor,2)
            assert page['total']==5, 'The child total must count every child of the run'
            seen.extend(ch['id'] for ch in page['items']); cursor=page['next_cursor']
            if cursor is None: break
        whole=await h.store.wf_children(c,h.auth,h.row['id'])
    assert seen==made, 'Child pages must follow the order of the work, not the order of their random ids'
    assert [ch['id'] for ch in whole['items']]==made and whole['next_cursor'] is None, 'One page must list the children in the same order'


async def test_children_real_restart_preserves_output_and_charges_new_attempt(child_postgres):
    from core.execution.workflow_controller import WorkflowController
    h=child_postgres; finished=await h.spawn('units/a/build','first')
    async with h.store.transaction() as c:
        record=await h.store.wf_get(c,h.auth,'run',h.row['id'])
        stage=next(s for s in record['run']['stages'] if s.get('child_id')==finished['id'])
        stage.update(state='succeeded',output={'text':'exact saved output'},output_artifact_id='exact-output')
        await h.store.wf_stage(c,h.auth,h.row['id'],stage)
        await h.store.wf_run(c,h.auth,record)
        saved=dict(await c.fetchrow('SELECT * FROM workflow_children WHERE id=$1',finished['id']))
    active=await h.spawn('units/b/build','second')
    async with h.store.transaction() as c:
        record=await h.store.wf_get(c,h.auth,'run',h.row['id'])
        stage=next(s for s in record['run']['stages'] if s.get('child_id')==active['id'])
        stage['state']='running'; await h.store.wf_stage(c,h.auth,h.row['id'],stage)
        await h.store.wf_charge(c,h.row,stage,active['binding'],'interrupted request',record)
        record['run']['budget']['consumed_calls']+=1
        await h.store.wf_run(c,h.auth,record)
        next_row=await h.store.wf_claim(c,h.row,'sw3-restarted')
    h.row.clear(); h.row.update(next_row)
    controller=WorkflowController(SimpleNamespace(store=h.store,admission=SimpleNamespace(store=h.store)))
    assert await controller.interrupted(h.row), 'A real persisted in-flight child must require owner recovery'
    async with h.pool.acquire() as c:
        assert dict(await c.fetchrow('SELECT * FROM workflow_children WHERE id=$1',finished['id']))==saved, 'Restart rewrote a completed child or its output digest'
        assert await c.fetchval('SELECT state FROM workflow_children WHERE id=$1',active['id'])=='interrupted'
        assert await c.fetchval("SELECT count(*) FROM agent_attempts WHERE state='unknown'")==1, 'Restart must retain the charged call as unknown exactly once'
    run=(await call(h.service,h.auth,'run',run_id=h.row['id']))['run']
    wait=next(w for w in run['needs_you'] if w.get('child_id')==active['id'])
    assert wait['choices']==['Resume this stage','Stop'], 'Interrupted child lost the owner recovery choices'
    await call(h.service,h.click,'resume',run_id=h.row['id'],wait_id=wait['wait_id'],expected_revision=run['revision'],request_key='resume-child')
    # Simulate the next claimed controller boundary; no model is dispatched.
    async with h.store.transaction() as c:
        record=await h.store.wf_get(c,h.auth,'run',h.row['id']); record['run']['status']='running'
        await h.store.wf_run(c,h.auth,record)
    fresh=await h.spawn('units/b/build','second-owner-resume')
    assert fresh['attempt']==2 and fresh['id']!=active['id'], 'Owner resume must preserve attempt lineage, not replay the old dispatch'
    async with h.pool.acquire() as c:
        assert await c.fetchval("SELECT consumed FROM agent_budget_allocations WHERE id='root'")==1, 'Resume refunded an unknown model charge'


async def test_children_real_job_dispatch_holds_before_transport(child_postgres):
    from core.execution.job_store import JobStore
    from core.execution.jobs import JobContext
    import time
    h=child_postgres; child=await h.spawn(); jobs=JobStore(h.pool,'lane')
    await jobs.initialize()
    context=JobContext(h.auth.owner,h.auth.actor,'builder:'+h.auth.owner,h.row['boundary'],h.row['id'],h.row['generation'],workflow_child_id=child['id'])
    request=dict(version=1,job_id=uuid.uuid4().hex,profile='builder',workspace='projects',
        cwd=h.row['request']['project_id'],args=[],input='{"operation":"fs_read","args":{"path":"x"}}',
        timeout=100,output_limit=1024,expires=time.time()+120)
    execution=uuid.uuid4().hex
    admitted=await jobs.admit(context,execution,request)
    assert admitted['workflow_child_id']==child['id'], 'Worker admission lost its child allocation identity'
    async with h.pool.acquire() as c:
        await c.execute("UPDATE worker_lane_slots SET generation=1,controller_session='sw3',daemon_epoch='epoch',cleanup='idle_proved' WHERE lane='lane'")
        slot=dict(await c.fetchrow("SELECT * FROM worker_lane_slots WHERE lane='lane'"))
        selected=await jobs.select(c,slot,{'builder':'a'*64})
    assert selected and selected['outcome']=='dispatch_intent', 'Child job did not reach a durable pre-transport dispatch intent'
    async with h.pool.acquire() as c:
        account=await c.fetchrow('SELECT * FROM run_job_accounts')
        ch=await c.fetchrow('SELECT * FROM workflow_children')
        assert account['seconds_held']==ch['job_seconds_held']==130, 'Child and root must hold timeout plus receipt grace before transport'
        assert account['dispatched']==ch['job_attempts']==1, 'Child and root job attempts must charge once before launch'
        assert await jobs.select(c,slot,{'builder':'a'*64}) is None, 'A live worker slot dispatched the same child twice'


@pytest.fixture(autouse=True)
def mock_redis():
    yield


@pytest.mark.asyncio
async def test_fresh_upgrade_repeat_and_atomic_start(setup):
    url=os.environ.get('WORKFLOW_TEST_POSTGRES_URL')
    if not url: pytest.skip('WORKFLOW_TEST_POSTGRES_URL not configured; real PostgreSQL gate not run')
    import asyncpg
    conn=await asyncpg.connect(url)
    outer=conn.transaction(); await outer.start()
    try:
        name='wb1_'+uuid.uuid4().hex
        await conn.execute('CREATE SCHEMA '+name)
        await conn.execute('SET LOCAL search_path TO '+name)
        root=Path(__file__).resolve().parents[2]
        initial=(root/'init.sql').read_text(encoding='utf-8')
        initial=initial.replace('CREATE EXTENSION IF NOT EXISTS "uuid-ossp";','')
        await conn.execute(initial)
        class Pool:
            @asynccontextmanager
            async def acquire(self): yield conn
        store=Store(Pool(),'lane')
        await store.initialize()
        await store.initialize()  # Upgrade/reapply leaves old rows/contracts intact.
        service,auth,click=setup
        # The real Store checks grant expiry against clock_timestamp(), unlike
        # MemoryStore. Anchor this gate's service clock AND proposal deadlines to
        # that database, leaving the golden fixture's fixed clock untouched.
        database_now = await store.wf_clock(conn)
        service=WorkflowService(SimpleNamespace(store=store),runtime=Runtime(),
                                test_only_runner_available=True,clock=lambda:database_now)
        grant_end = (database_now + timedelta(days=1)).isoformat()
        p=await proposed(service,auth,expires_at=grant_end)
        first=await start(service,click,p)
        await store.initialize()  # Restart with an already persisted matcher4 grant.
        assert await start(service,click,p)==first
        assert await start(service,click,p,key='second-click')==first
        assert await conn.fetchval("SELECT count(*) FROM agent_runs WHERE topology='workflow/v1'")==1
        assert await conn.fetchval('SELECT count(*) FROM agent_execution_grants WHERE matcher_version=4')==1
        assert await conn.fetchval("SELECT count(*) FROM agent_budget_allocations WHERE id='root'")==1
        assert await store.claim('legacy-pump') is None
        # New controller migration is repeatable and supports multiple model
        # requests on one expanded leaf without the legacy four-step limit.
        assert await conn.fetchval("SELECT count(*) FROM information_schema.columns WHERE table_schema=current_schema() AND table_name='builder_modes' AND column_name IN ('workflow_run_id','workflow_generation')")==2
        row=await store.claim('workflow-pump',workflows=True)
        assert row['topology']=='workflow/v1'
        stage={'key':'work/build','ordinal':40,'kind':'agent','state':'running','agent_alias':'builder',
               'conversation_id':None,'request_id':None,'actual_models':[]}
        async with store.transaction() as c:
            await store.wf_stage(c,auth,row['id'],stage)
            binding=p['coverage']['bindings']['builder']
            one=await store.wf_charge(c,row,stage,binding,'first model round',{})
            stage['calls']=1
            two=await store.wf_charge(c,row,stage,binding,'second model round',{})
            assert one!=two
            await store.wf_model_result(c,row,one)
            await store.wf_model_result(c,row,two)
            wait={'wait_id':'controller-recovery','record_id':'work/build','kind':'recovery','state':'open',
                  'stage_key':'work/build','expires_at':first['run']['grant']['expires_at']}
            await store.wf_open_wait(c,auth,row['id'],stage,wait)
            wait['state']='answered'
            await store.wf_wait(c,auth,row['id'],wait,{'decision':'Resume this stage'})
        assert await conn.fetchval('SELECT consumed FROM agent_budget_accounts')==2
        assert await conn.fetchval('SELECT count(*) FROM agent_attempts WHERE ordinal=40')==2
        assert await conn.fetchval("SELECT state FROM workflow_waits WHERE id='controller-recovery'")=='answered'
        assert not (await store.runs(auth,None,20))['items']
        w=(await call(service,auth,'stop',run_id=first['run']['id'],request_key='stop'))['run']
        assert w['status']=='stopped'
        assert await conn.fetchval('SELECT reserved FROM agent_call_pools')==0
        assert await conn.fetchval('SELECT revoked FROM agent_execution_grants')
        assert len((await call(service,auth,'events',run_id=w['id'],after_seq=0))['events'])==3
        # BU13: the internal pre-summary artifact is not posted. Regenerating a
        # published report updates one stable origin message and its outbox row.
        origin=uuid.uuid4()
        await conn.execute("INSERT INTO conversations(id,user_id,title) VALUES($1,$2,$3)",origin,auth.owner,'BU13 test report')
        record=await store.wf_get(conn,auth,'run',w['id'])
        record['run']['origin_conversation_id']=str(origin)
        await service.make_report(conn,auth,record,publish=False)
        assert await conn.fetchval("SELECT count(*) FROM messages WHERE conversation_id=$1",origin)==0
        record['run']['budget']['consumed_calls']=11
        await service.make_report(conn,auth,record)
        first_digest=record['run']['report']['digest']
        record['run']['budget']['consumed_calls']=12
        await service.make_report(conn,auth,record)
        await service.make_report(conn,auth,record)
        await store.wf_run(conn,auth,record)
        assert record['run']['report']['digest']!=first_digest
        posted=await conn.fetch("SELECT id,content,metadata FROM messages WHERE conversation_id=$1",origin)
        assert len(posted)==1 and 'Calls used: 12.' in posted[0]['content']
        outbox=await conn.fetchrow("SELECT message_id,report_digest FROM workflow_report_outbox WHERE lane=$1 AND owner=$2 AND run_id=$3",
                                  auth.lane,auth.owner,w['id'])
        assert outbox['message_id']==posted[0]['id']
        assert outbox['report_digest']==record['run']['report']['digest']
        # BU3 exercises the real JSONB history query, timestamp cursor, durable
        # links and normal Start with actual transaction rollback on refusal.
        from core.workflow_surface import WorkflowSurface
        old = await proposed(service,auth,request_key='bu3-old',expires_at=grant_end)
        another = await proposed(service,auth,request_key='bu3-another',expires_at=grant_end)
        clock = service.clock
        surface = WorkflowSurface(SimpleNamespace(store=store),runtime=service.runtime,
            test_only_runner_available=True,clock=lambda:clock()+timedelta(days=2))
        page = await call(surface,auth,'proposals',include_expired=True,limit=1)
        assert len(page['items'])==1 and page['items'][0]['state']=='expired'
        assert page['next_cursor']
        next_page = await call(surface,auth,'proposals',include_expired=True,limit=1,cursor=page['next_cursor'])
        assert {page['items'][0]['id'],next_page['items'][0]['id']}=={old['id'],another['id']}
        fresh = (await call(surface,auth,'propose_again',proposal_id=old['id']))['proposal']
        await store.initialize()
        assert fresh['previous_proposal_id']==old['id']
        old_record = (await call(surface,auth,'proposal',proposal_id=old['id']))['proposal']
        assert old_record['state']=='expired' and old_record['proposed_again_ids']==[fresh['id']]
        assert [item['id'] for item in (await call(surface,auth,'proposals'))['items']]==[fresh['id']]
        await start(surface,click,fresh,key='bu3-start')
        with pytest.raises(ExecutionError,match='proposal_expired'):
            await start(surface,click,old,key='bu3-old-start')
        count = await conn.fetchval('SELECT count(*) FROM agent_admission_intents')
        surface.test_only_runner_available=False
        # A renewed proposal that carries a caveat (here: no runner) is returned
        # like a first-time one. It starts nothing; Start stays the owner's click.
        caveated = (await call(surface,auth,'propose_again',proposal_id=another['id']))['proposal']
        assert caveated['state']=='proposed' and caveated['reasons']
        assert caveated['previous_proposal_id']==another['id']
        # One new proposal record, and no run.
        assert await conn.fetchval('SELECT count(*) FROM agent_admission_intents')==count+1
        assert not caveated.get('run_id')
        # BU14: a restart can discover the original consumed proposal even for
        # old JSON snapshots, using the original selected grant's stored link.
        await conn.execute("UPDATE agent_runs SET workflow_state=workflow_state #- '{run,proposal_id}' WHERE lane=$1 AND owner=$2 AND id=$3",
                           auth.lane,auth.owner,w['id'])
        await store.initialize()
        renewed_service = WorkflowService(SimpleNamespace(store=store),runtime=Runtime(),
            test_only_runner_available=True,clock=lambda:database_now+timedelta(minutes=1))
        detail = (await call(renewed_service,auth,'run',run_id=w['id']))['run']
        summary = next(r for r in (await call(renewed_service,auth,'runs'))['items'] if r['id']==w['id'])
        assert detail['proposal_id']==summary['proposal_id']==p['id']
        foreign = replace(auth,owner='other',actor='other')
        with pytest.raises(ExecutionError,match='not_found'):
            await call(renewed_service,foreign,'run',run_id=w['id'])
        assert (await call(renewed_service,foreign,'runs'))['items']==[]
        with pytest.raises(ExecutionError,match='proposal_not_found'):
            await call(renewed_service,foreign,'propose_again',proposal_id=p['id'])
        run_count = await conn.fetchval('SELECT count(*) FROM agent_runs')
        grant_count = await conn.fetchval('SELECT count(*) FROM agent_execution_grants')
        fresh_run = (await call(renewed_service,auth,'propose_again',proposal_id=p['id']))['proposal']
        assert fresh_run['previous_proposal_id']==p['id']
        assert fresh_run['coverage']['project_id']==w['project_id']
        assert not fresh_run['coverage']['workspace'].get('create')
        assert fresh_run['run_id'] is None
        await store.initialize()
        assert (await call(renewed_service,auth,'propose_again',proposal_id=p['id']))['proposal']==fresh_run
        consumed = await conn.fetchrow('SELECT consumed,grant_id,workflow_coverage FROM agent_admission_intents WHERE lane=$1 AND owner=$2 AND id=$3',
                                       auth.lane,auth.owner,p['id'])
        from core.execution.workflow_store import decoded
        original = decoded(consumed['workflow_coverage'])
        assert consumed['consumed'] and consumed['grant_id']==first['grant_id']
        assert original['proposal']['state']=='granted'
        assert original['proposal']['proposed_again_ids']==[fresh_run['id']]
        assert await conn.fetchval('SELECT count(*) FROM agent_runs')==run_count
        assert await conn.fetchval('SELECT count(*) FROM agent_execution_grants')==grant_count
        started_again = (await start(renewed_service,click,fresh_run,key='bu14-postgres-start'))['run']
        assert started_again['proposal_id']==fresh_run['id']
        assert started_again['grant']['id']!=first['grant_id']
        # Explicit cancelled records use the same terminal definition in JSON
        # persistence and propose_again; normal owner Stop remains stopped.
        async with store.transaction() as c:
            cancelled = await store.wf_get(c,auth,'run',started_again['id'])
            cancelled['run']['status']='cancelled'
            cancelled['run']['grant']['active']=False
            await store.wf_stop(c,auth,cancelled)
            await store.wf_run(c,auth,cancelled)
        assert await conn.fetchval('SELECT terminal_outcome FROM agent_runs WHERE id=$1',started_again['id'])=='cancelled'
        assert (await call(renewed_service,auth,'propose_again',proposal_id=fresh_run['id']))['proposal']['previous_proposal_id']==fresh_run['id']
    finally:
        await outer.rollback()
        await conn.close()


async def test_sw4_real_stop_during_import_does_not_wait_for_row_lock(child_postgres, tmp_path, monkeypatch):
    import threading
    from core.execution.child_workspaces import History
    from core.execution.workflow_controller import WorkflowController
    h = child_postgres; child = await h.spawn()
    workspace = tmp_path/'project'; workspace.mkdir(); (workspace/'a').write_bytes(b'base')
    trees = tmp_path/'trees'; trees.mkdir()
    history = History(tmp_path/'history')
    controller = WorkflowController(SimpleNamespace(store=h.store, admission=SimpleNamespace(store=h.store)))
    controller.history = lambda r: history
    controller.root = lambda r: workspace
    monkeypatch.setattr('core.worker.client.configuration', lambda: {'run_workspace_root': str(trees)})
    monkeypatch.setattr('core.tool_jobs.service.effective_scope', lambda auth: None)
    async with h.store.transaction() as c:
        record = await h.store.wf_get(c, h.auth, 'run', h.row['id'])
        key = next(s['key'] for s in record['run']['stages'] if s.get('child_id') == child['id'])
        stage = next(s for s in record['run']['stages'] if s['key'] == key)
        stage['unit_id'] = 'u'
        await h.store.wf_run(c, h.auth, record)
    entered, release = threading.Event(), threading.Event()
    original = history.create
    def held(*args, **kwargs):
        entered.set()
        assert release.wait(15), 'Postgres held import did not receive its release'
        return original(*args, **kwargs)
    monkeypatch.setattr(history, 'create', held)
    task = asyncio.create_task(controller.allocate_tree(h.row, key, h.spec))
    try:
        assert await asyncio.to_thread(entered.wait, 10), 'Postgres controller did not enter detached import'
        await asyncio.wait_for(call(h.service, h.auth, 'stop', run_id=h.row['id'], request_key='stop-held-import'), 2)
        async with h.store.transaction() as c:
            latest = await h.store.wf_get(c, h.auth, 'run', h.row['id'])
        assert latest['run']['status'] == 'stopping', 'Real Postgres Stop waited behind import row lock'
        assert not release.is_set(), 'Postgres import finished before Stop was tested'
    finally:
        release.set()
        await asyncio.wait_for(task, 15)
    assert history.journal()['children'][child['id']]['state'] == 'ready', 'Stopped import lost its durable undispatched tree receipt'
