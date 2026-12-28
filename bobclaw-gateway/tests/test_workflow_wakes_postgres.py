"""WK5 producer, real workflow tools and headless delivery on disposable Postgres."""
from contextlib import asynccontextmanager
from copy import deepcopy
from dataclasses import replace
from datetime import timedelta
import json
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

from aiohttp import web
from aiohttp.test_utils import TestServer
import pytest
import pytest_asyncio

from core.config import config as core_config
from core.execution import owner, wake_context
from core.execution.api import SERVICE_KEY, policy_epoch
from core.execution.models import Authority, ExecutionError, canonical
from core.execution.store import EXECUTION_MIGRATIONS, Store
from core.execution.wake_store import WakeStore
from core.execution.workflow_controller import WorkflowController
from core.execution.workflow_views import DETAIL_CHARS, RESPONSE_CHARS, size
from core.execution.workflows import WorkflowService
from core.tools import workflow_context, workflows as tools
from test_wake_postgres import allow_claim, seed_conversation, sql
from test_workflow_authority import Runtime, call, start

sys.path.append(str(Path(__file__).resolve().parent))  # After the core tests, which share some file names.
from test_wake_turns_postgres import core, db, gateway, outcome, rows, tx  # noqa: E402, F401


pytestmark = pytest.mark.asyncio


class FixtureRuntime(Runtime):
    async def resolve(self, c, auth, args, definition, project):
        result = await super().resolve(c, auth, args, definition, project)
        if args.get('origin_conversation_id') and not args.get('_origin_wakes'):
            result['assistant_binding'] = {**self.rows[0], 'face_id': 'assistant'}
        return result


@pytest_asyncio.fixture
async def workflow(db, monkeypatch):
    pool, scope = db
    store = Store(pool, scope.lane)
    clock = await pool.fetchval('SELECT clock_timestamp()')
    auth = Authority(scope.lane, scope.owner, scope.owner, {}, 'human',
                     policy_epoch=policy_epoch('wk3-fixture-secret'), credential_epoch=scope.credential_epoch)
    click = replace(auth, session_kind='owner_stepup', audience=owner.AUDIENCE)
    monkeypatch.setattr(owner, 'require_owner', AsyncMock())
    admission = SimpleNamespace(store=store)
    service = WorkflowService(admission, runtime=FixtureRuntime(), test_only_runner_available=True, clock=lambda: clock)
    turn = SimpleNamespace(start=AsyncMock(return_value='Legacy workflow summary.'))
    controller = WorkflowController(SimpleNamespace(store=store, admission=admission, clock=lambda: clock, poll=0.01), turn=turn)
    controller.service.test_only_runner_available = True
    return SimpleNamespace(pool=pool, scope=scope, store=store, service=service, controller=controller,
                           auth=auth, click=click, clock=clock, turn=turn, admission=admission)


def report_definition(name='Test build', *, gate=False):
    stages = [{'id': 'report', 'kind': 'report', 'depends_on': ['gate'] if gate else []}]
    if gate:
        stages.insert(0, {'id': 'gate', 'kind': 'gate', 'depends_on': [], 'prompt': 'Private gate prompt'})
    from core.execution.workflows import PREMADES
    definition = deepcopy(PREMADES['premade-plan-build-review-fix'])
    definition.update(name=name, stages=stages, distinct_models=[], review_policy='any')
    return definition


async def admit(h, *, origin=True, mode=None, gate=False, name='Test build', project_id=None):
    from test_workflow_authority import proposal_args
    args = proposal_args(key=uuid4().hex)
    args.pop('definition_ref')
    args.update(definition=report_definition(name, gate=gate), bindings={},
                expires_at=(h.clock + timedelta(hours=1)).isoformat(),
                origin_conversation_id=str(h.scope.conversation_id) if origin else None)
    if mode is not None:
        args['notification_mode'] = mode
    if project_id is not None:
        args.update(project_id=str(project_id), workspace=None)
    p = (await call(h.service, h.auth, 'propose', **args))['proposal']
    return p, (await start(h.service, h.click, p, key=uuid4().hex))['run']


async def claim(h, run):
    row = await h.store.claim('wk5-test', workflows=True)
    assert row['id'] == run['id']
    return row


async def event_rows(h, run):
    records = await h.pool.fetch('SELECT * FROM conversation_wake_events WHERE source_id=$1 ORDER BY queued_at,id', run['id'])
    return [dict(event, note=json.loads(event['summary']), refs=json.loads(event['refs'])) for event in records]


async def wake_claim(h):
    async with tx(h.pool) as conn:
        await allow_claim(conn, h.scope)
        return await WakeStore().claim_ready(conn, h.scope.lane,
            credential_epochs={h.scope.owner: h.scope.credential_epoch})


async def dispatch_batch(h, batch):
    async with tx(h.pool) as conn:
        return await WakeStore().mark_dispatched(conn, h.scope, batch['turn']['request_id'])


async def finish_batch(h, batch, result='replied', reason=None):
    async with tx(h.pool) as conn:
        turn = batch['turn']
        if result == 'replied':
            await conn.execute("INSERT INTO messages(id,conversation_id,role,content) VALUES($1,$2,'assistant','Reply')",
                               turn['reply_message_id'], h.scope.conversation_id)
        return await WakeStore().settle_turn(conn, h.scope, turn['request_id'], outcome=result, reason=reason)


async def parallel_stages(h, row, keys=('builder', 'parallel')):
    async def seed(c, record):
        stages = record['run']['stages']
        for key in keys:
            conversation = await seed_conversation(c, h.auth.owner)
            stage = dict(key=key, ordinal=len(stages), state='running', kind='agent', agent_alias='builder', unit_id=None,
                         conversation_id=str(conversation), request_id=str(uuid4()), actual_models=[])
            stages.append(stage)
            await h.store.wf_stage(c, h.auth, row['id'], stage)
        await h.controller.state(c, record, 'running')
        return {stage['key']: SimpleNamespace(row=row, stage=stage) for stage in stages if stage['key'] in keys}
    return await h.controller.change(row, seed)


async def builder_card(h, context, card_id=None, *, expires_at=None):
    card_id = card_id or uuid4().hex
    expiry = expires_at or (h.clock + timedelta(minutes=30)).timestamp()
    await h.pool.execute('''INSERT INTO builder_approvals(id,lane,owner,conversation_id,project_id,
        session_id,turn_id,kind,mode,summary,detail,payload,expires_at)
        VALUES($1,$2,$3,$4,$5,'session','turn','command','auto','private command','{}','{}',$6)''',
        card_id, h.auth.lane, h.auth.owner, UUID(context.stage['conversation_id']), uuid4(), expiry)
    return card_id


async def test_workflow_wait_in_parallel_stage_wakes_origin_once_before_finish(workflow):
    h = workflow
    p, run = await admit(h)
    assert p['coverage']['assistant_summary_calls'] == 0
    assert 'assistant_binding' not in p['coverage']
    row = await claim(h, run)
    stages = await parallel_stages(h, row)
    card = await builder_card(h, stages['builder'])
    wait = await h.controller.open_wait(stages['builder'], 'approval', card, 'private command prompt')
    assert (await h.controller.load(row))['run']['status'] == 'running'
    assert await h.pool.fetchval('SELECT count(*) FROM workflow_report_outbox') == 0
    event, = await event_rows(h, run)
    assert event['conversation_id'] == h.scope.conversation_id
    assert event['source_key'] == f"workflow:{run['id']}:wait:{wait['wait_id']}"
    assert event['note']['kind'] == 'needs_you'
    assert event['note']['waiting'][0]['record_id'] == card
    assert 'private' not in event['summary'] and len(event['summary'].encode()) < 1024


@pytest.mark.parametrize('when', ['pending', 'claimed', 'dispatched'])
async def test_workflow_wait_card_decision_races_dispatch(workflow, when):
    h = workflow
    _, run = await admit(h)
    row = await claim(h, run)
    stages = await parallel_stages(h, row)
    card = await builder_card(h, stages['builder'])
    wait = await h.controller.open_wait(stages['builder'], 'approval', card, 'private')
    other = await h.controller.open_wait(stages['parallel'], 'recovery', 'resume', 'private')
    batch = await wake_claim(h) if when != 'pending' else None
    if when == 'dispatched':
        assert (await dispatch_batch(h, batch))['dispatch']
    await h.pool.execute("UPDATE builder_approvals SET state='allowed' WHERE id=$1", card)
    event, sibling = await event_rows(h, run)
    # The native card transaction wins before the controller polls its receipt.
    assert await h.pool.fetchval('SELECT state FROM workflow_waits WHERE id=$1', wait['wait_id']) == 'open'
    if when == 'dispatched':
        assert event['state'] == sibling['state'] == 'claimed'
        await h.controller.close_wait(stages['builder'], wait, {'decision': 'allowed'})
        assert (await finish_batch(h, batch))['outcome'] == 'replied'
        assert [e['state'] for e in await event_rows(h, run)] == ['consumed', 'consumed']
    else:
        assert event['state'] == 'suppressed' and sibling['state'] == 'pending'
        if when == 'claimed':
            with pytest.raises(ExecutionError, match='wake_source_unavailable'):
                await dispatch_batch(h, batch)
            await finish_batch(h, batch, 'suppressed', 'source_missing')
        next_batch = await wake_claim(h)
        assert [json.loads(e['refs'])['wait_id'] for e in next_batch['events']] == [other['wait_id']]


async def test_workflow_wait_expiry_between_claim_and_dispatch(workflow):
    h = workflow
    _, run = await admit(h)
    row = await claim(h, run)
    stages = await parallel_stages(h, row)
    card = await builder_card(h, stages['builder'])
    await h.controller.open_wait(stages['builder'], 'approval', card, 'private')
    batch = await wake_claim(h)
    # Move the stored deadline behind the database clock, without a card callback.
    await h.pool.execute("""UPDATE conversation_wake_events SET refs=jsonb_set(refs,'{wait_expires_at}',
        to_jsonb((clock_timestamp()-interval '1 second')::text)) WHERE source_id=$1""", run['id'])
    with pytest.raises(ExecutionError, match='wake_source_unavailable'):
        await dispatch_batch(h, batch)
    await finish_batch(h, batch, 'suppressed', 'source_missing')
    event, = await event_rows(h, run)
    assert (event['state'], event['last_reason']) == ('suppressed', 'wait_closed')


async def test_workflow_question_and_task_approval_have_owner_wait_notes(workflow, monkeypatch):
    h = workflow
    _, run = await admit(h)
    row = await claim(h, run)
    stages = await parallel_stages(h, row)
    question_id = uuid4().hex
    await h.pool.execute('''INSERT INTO chat_questions(id,conversation_id,user_id,question,choices,expires_at)
        VALUES($1,$2,$3,'private question','[]',$4)''', question_id, UUID(stages['builder'].stage['conversation_id']),
        h.auth.owner, (h.clock + timedelta(minutes=20)).timestamp())
    question = await h.controller.open_wait(stages['builder'], 'question', question_id, 'private question')
    await h.pool.execute("UPDATE chat_questions SET answer='private answer' WHERE id=$1", question_id)
    await h.controller.close_wait(stages['builder'], question, {'answer': 'private answer'})
    monkeypatch.setattr('core.permissions.task_requires_approval', lambda _: True)
    await h.controller.agent(row, 'parallel', {'agent': 'builder', 'brief': 'private brief'}, {})
    events = await event_rows(h, run)
    assert [(e['note']['waiting'][0]['kind'], e['state']) for e in events] == [('question', 'suppressed'), ('task_approval', 'pending')]
    assert all('private' not in e['summary'] for e in events)


async def test_wake_workflow_terminal_report_and_outbox_atomic_without_legacy_summary(workflow, monkeypatch):
    h = workflow
    project = await h.pool.fetchval("INSERT INTO projects(user_id,name) VALUES('owner','Fixture') RETURNING id")
    _, run = await admit(h, project_id=project)
    row = await claim(h, run)
    assert await h.pool.fetchval('SELECT remaining FROM agent_pool_holds WHERE run_id=$1', run['id']) > 0
    enqueue = WakeStore.enqueue_event

    await h.controller.terminal(row, 'completed')
    event, = await event_rows(h, run)
    report = await h.pool.fetchrow('SELECT * FROM workflow_report_outbox WHERE run_id=$1', run['id'])
    assert report['state'] == 'delivered' and event['refs']['message_id'] == str(report['message_id'])
    assert event['source_key'] == f"workflow:{run['id']}:state:{event['source_revision']}"
    message = await h.pool.fetchrow('SELECT content,metadata FROM messages WHERE id=$1', report['message_id'])
    assert message['content'].startswith('Workflow completed.')
    assert json.loads(message['metadata']) == {'kind': 'workflow_report', 'author': 'workflow_controller',
        'run_id': run['id'], 'artifact_id': event['refs']['artifact_id'], 'report_digest': report['report_digest']}
    assert await h.pool.fetchval('SELECT digest FROM workflow_artifacts WHERE id=$1', event['refs']['artifact_id']) == report['report_digest']
    assert await h.pool.fetchval('SELECT remaining FROM agent_pool_holds WHERE run_id=$1', run['id']) == 0
    assert await h.pool.fetchval('SELECT count(*) FROM agent_attempts WHERE run_id=$1', run['id']) == 0
    assert not h.turn.start.called

    await h.controller.terminal(row, 'completed')
    assert await event_rows(h, run) == [event]
    assert await h.pool.fetchrow('SELECT * FROM workflow_report_outbox WHERE run_id=$1', run['id']) == report


async def test_workflow_direct_stop_gate_reject_and_cleanup_unknown_have_wake(workflow):
    h = workflow
    _, stopped = await admit(h)
    result = await call(h.service, h.auth, 'stop', run_id=stopped['id'], request_key='stop')
    assert result['run']['status'] == 'stopped'
    assert [e['note']['state'] for e in await event_rows(h, stopped)] == ['stopped']

    _, gated = await admit(h, gate=True)
    await h.controller.tick(await claim(h, gated))
    async with h.store.transaction() as c:
        current = (await h.service.run_record(c, h.auth, gated['id']))['run']
    wait, = current['needs_you']
    await call(h.service, h.click, 'gate', run_id=gated['id'], wait_id=wait['wait_id'], decision='reject',
               expected_revision=current['revision'], request_key='reject')
    events = await event_rows(h, gated)
    assert [(e['note']['state'], e['state']) for e in events] == [('needs_you', 'suppressed'), ('blocked', 'pending')]

    _, unknown = await admit(h)
    row = await claim(h, unknown)
    await h.pool.execute("INSERT INTO worker_callers(lane,owner,principal,caller_group,boundary) VALUES($1,$2,'fixture','fixture','fixture')",
                         h.auth.lane, h.auth.owner)
    await h.pool.execute('''INSERT INTO worker_job_attempts(lane,owner,execution_id,principal,caller_group,
        logical_job_id,boundary,run_id,run_generation,request,admission_digest,selected_seconds,outcome,cleanup)
        VALUES($1,$2,'fixture-job','fixture','fixture','fixture','fixture',$3,$4,'{}','fixture',1,'unknown','unknown')''',
        h.auth.lane, h.auth.owner, unknown['id'], row['generation'])
    await h.controller.terminal(row, 'stopped', 'owner_stopped')
    event, = await event_rows(h, unknown)
    assert event['note']['state'] == 'unknown' and 'could not establish outcome' in event['note']['summary']


async def test_workflow_quiet_still_wakes_wait_and_publishes_report(workflow):
    h = workflow
    proposal, run = await admit(h, mode='quiet')
    assert proposal['notification_mode'] == run['notification_mode'] == 'quiet'
    assert 'notification_mode' not in proposal['coverage']
    row = await claim(h, run)
    stages = await parallel_stages(h, row)
    wait = await h.controller.open_wait(stages['builder'], 'recovery', 'resume', 'private')
    assert [e['note']['kind'] for e in await event_rows(h, run)] == ['needs_you']
    await h.controller.close_wait(stages['builder'], wait, {'decision': 'retry'})
    await h.controller.terminal(row, 'completed')
    assert [(e['note']['kind'], e['state']) for e in await event_rows(h, run)] == [('needs_you', 'suppressed')]
    assert await h.pool.fetchval('SELECT state FROM workflow_report_outbox WHERE run_id=$1', run['id']) == 'delivered'
    assert not h.turn.start.called


async def test_workflow_settled_pause_wakes_inert_and_active_runs(workflow):
    h = workflow
    _, run = await admit(h)
    await call(h.service, h.auth, 'pause', run_id=run['id'], expected_revision=run['revision'], request_key='pause-inert')
    event, = await event_rows(h, run)
    assert event['note']['state'] == 'paused' and 'Resume' in event['note']['waiting'][0]

    _, active = await admit(h)
    row = await claim(h, active)
    await parallel_stages(h, row)
    current = (await h.controller.load(row))['run']
    await call(h.service, h.auth, 'pause', run_id=active['id'], expected_revision=current['revision'], request_key='pause-active')
    assert await event_rows(h, active) == []
    assert not await h.controller.boundary(row)
    notice, = await event_rows(h, active)
    assert notice['note']['state'] == 'paused'


async def test_workflow_enrollment_requires_mapping_and_keeps_original_project(workflow, monkeypatch):
    h = workflow
    with monkeypatch.context() as unmapped:
        unmapped.setattr(owner, 'owner_mapping', lambda _: False)
        proposal, legacy = await admit(h)
        assert proposal['coverage']['assistant_summary_calls'] == 1
        assert 'notification_mode' not in legacy
    await h.controller.tick(await claim(h, legacy))
    assert h.turn.start.await_count == 1 and await event_rows(h, legacy) == []

    _, run = await admit(h)
    project = await h.pool.fetchval("INSERT INTO projects(user_id,name) VALUES('owner','Moved project') RETURNING id")
    await h.pool.execute('UPDATE conversations SET project_id=$1 WHERE id=$2', project, h.scope.conversation_id)
    await h.controller.tick(await claim(h, run))
    assert await event_rows(h, run) == [] and h.turn.start.await_count == 1
    assert await h.pool.fetchval('SELECT state FROM workflow_report_outbox WHERE run_id=$1', run['id']) == 'delivered'


@asynccontextmanager
async def tool_endpoint(h, monkeypatch):
    app = web.Application()
    app[SERVICE_KEY] = h.admission
    app.add_routes(workflow_context.router)
    async with TestServer(app) as server:
        monkeypatch.setattr(core_config, 'BOBCLAW_SECRET', 'wk3-fixture-secret')
        monkeypatch.setattr(core_config, 'PORT', server.port)
        yield


@asynccontextmanager
async def live_tool_context(h, conversation, face='assistant'):
    import time
    issued = int(time.time())
    value = {'authority': h.auth.as_dict(), 'conversation_id': str(conversation), 'face_id': face,
             'iat': issued, 'exp': issued + 60}
    token = workflow_context.bind({'workflow_context': value,
        'workflow_context_vouch': workflow_context.signature(value, core_config.BOBCLAW_SECRET),
        'conversation_id': str(conversation), 'face_id': face, 'user_id': h.auth.owner})
    try:
        yield
    finally:
        workflow_context.current.reset(token)


async def test_workflow_unit_notifications_are_refused_and_scoped(workflow, monkeypatch):
    h = workflow
    with pytest.raises(ExecutionError, match='per_unit_notifications_unavailable'):
        await admit(h, mode='per_unit')
    _, run = await admit(h)
    _, no_origin = await admit(h, origin=False)
    assert 'notification_mode' not in no_origin
    other = await h.pool.fetchval("INSERT INTO conversations(user_id) VALUES('owner') RETURNING id")
    args = {'run_id': run['id'], 'mode': 'quiet', 'request_key': 'switch-mode'}
    async with tool_endpoint(h, monkeypatch):
        async with live_tool_context(h, h.scope.conversation_id, 'planner'):
            assert (await tools.workflow_run_notifications.ainvoke({**args, 'mode': 'per_unit'}))['error']['code'] == 'per_unit_notifications_unavailable'
            changed = await tools.workflow_run_notifications.ainvoke(args)
            assert changed['notification_mode'] == 'quiet' and changed['notification_revision'] == 2
            assert await tools.workflow_run_notifications.ainvoke(args) == changed
            assert (await tools.workflow_run_notifications.ainvoke({'run_id': run['id'], 'mode': 'default'}))['notification_revision'] == 3
        async with live_tool_context(h, other):
            assert (await tools.workflow_run_notifications.ainvoke(args))['error']['code'] == 'not_found'
        async with live_tool_context(h, h.scope.conversation_id, 'orchestrator'):
            assert (await tools.workflow_run_notifications.ainvoke(args))['error']['code'] == 'not_found'


async def test_legacy_workflow_summary_not_replayed_on_wake_upgrade(workflow, monkeypatch, core):
    h = workflow
    # Emulate the pre-WK5 DDL while this isolated database admits two runs.
    await h.pool.execute('DROP FUNCTION close_workflow_wait_wake(text,text,text,text)')
    proposal, historical = await admit(h)
    assert proposal['coverage']['assistant_summary_calls'] == 1
    assert 'notification_mode' not in historical
    await h.controller.tick(await claim(h, historical))
    assert h.turn.start.await_count == 1
    message = await h.pool.fetchrow('SELECT * FROM messages WHERE conversation_id=$1', h.scope.conversation_id)
    outbox = await h.pool.fetchrow('SELECT * FROM workflow_report_outbox WHERE run_id=$1', historical['id'])
    _, inflight = await admit(h)

    await h.pool.execute(sql('migrations/' + EXECUTION_MIGRATIONS[-1]))
    async with gateway(h.pool) as (_, worker):
        assert await worker._claim_wake() is None
        assert await h.pool.fetchrow('SELECT * FROM messages WHERE id=$1', message['id']) == message
        assert await h.pool.fetchrow('SELECT * FROM workflow_report_outbox WHERE run_id=$1', historical['id']) == outbox
        await h.controller.tick(await claim(h, inflight))
        assert h.turn.start.await_count == 2
        assert await worker._claim_wake() is None
    assert not core.calls
    assert await h.pool.fetchval('SELECT count(*) FROM conversation_wake_events') == 0


async def test_workflow_terminal_wake_dispatches_signed_report_and_saves_one_reply(workflow, core):
    h = workflow
    _, run = await admit(h)
    await h.controller.tick(await claim(h, run))
    event, = await event_rows(h, run)
    async with tx(h.pool) as c:
        await allow_claim(c, h.scope)
    async with gateway(h.pool):
        request = await core.next()
        receipt = await outcome(h.pool)
    verified = wake_context.verified(request, 'wk3-fixture-secret')
    note, = json.loads(verified['note'])['events']
    assert verified['source'] == 'wake' and request['conversation_id'] == str(h.scope.conversation_id)
    assert note['source_id'] == run['id'] and note['refs'] == event['refs']
    assert json.loads(note['summary'])['report']['digest'] == event['refs']['digest']
    transcript = await rows(h.pool, h.scope)
    replies = [entry for entry in transcript if entry[2].get('turn_origin') == 'wake' and entry[0] == 'assistant']
    reply, = replies
    assert reply[1] == 'A reply.' and reply[2]['wake_references'][0]['refs'] == event['refs']
    assert receipt['autonomous'] and (await event_rows(h, run))[0]['state'] == 'consumed'
    assert len(core.calls) == 1 and not h.turn.start.called


async def test_wake_uses_wf1_bounded_summary_and_single_stage(workflow, monkeypatch, core):
    h = workflow
    _, run = await admit(h, mode='quiet')
    paused = (await call(h.service, h.auth, 'pause', run_id=run['id'], expected_revision=run['revision'],
                         request_key='pause-for-report'))['run']
    await call(h.service, h.click, 'resume', run_id=run['id'], expected_revision=paused['revision'],
               request_key='resume-after-report')
    row = await claim(h, run)
    keys = tuple(f'units/unit-{i:02d}/work/build' for i in range(64))
    stages = await parallel_stages(h, row, keys)
    async def set_evidence(c, record):
        w = record['run']
        for index, stage in enumerate(w['stages'][1:]):
            stage.update(unit_id=f'unit-{index:02d}', state='succeeded' if index else 'running',
                         output={'text': 'a' * 30_000}, envelope={'secret': 'not in any bounded view'})
    await h.controller.change(row, set_evidence)
    await h.controller.open_wait(stages[keys[0]], 'recovery', 'resume', 'Private prompt for the owner')
    async with tx(h.pool) as c:
        await allow_claim(c, h.scope)
    async with tool_endpoint(h, monkeypatch), gateway(h.pool):
        request = await core.next()
        assert request['source'] == 'wake'
        token = workflow_context.bind({**request, 'user_id': h.scope.owner})
        try:
            value = request.get('workflow_context') or {}
            assert workflow_context.current.get(), (request['face_id'], value.keys(), len(value.get('inspection_faces', [])))
            args = {'run_id': run['id']}
            summary = await tools.workflow_run_status.ainvoke(args)
            assert summary.get('view') == 'summary', summary
            assert summary['run']['counts']['waiting'] == 1
            assert sum(summary['run']['counts']['stages'].values()) == 65 and size(summary) <= RESPONSE_CHARS
            stage = await tools.workflow_run_status.ainvoke({**args, 'stage_key': keys[0]})
            assert stage['view'] == 'stage' and stage['stage_key'] == keys[0]
            assert len(stage['chunk']) == DETAIL_CHARS and stage['next_cursor']
            assert 'envelope' not in canonical(summary) + canonical(stage)
            events = await tools.workflow_run_events.ainvoke({**args, 'limit': 2})
            assert len(events['events']) == 2 and size(events) <= RESPONSE_CHARS
            report = await tools.workflow_run_report.ainvoke(args)
            assert report['report']['outcome'] == 'paused'
        finally:
            workflow_context.current.reset(token)
        await outcome(h.pool)


async def test_thirteen_stage_workflow_wake_notes(workflow):
    h = workflow
    # Three Builder approvals of a two-item board, the last one still open. All
    # other stages are inert fixture rows.
    def wait_of(ordinal, unit, record, state):
        return {'ordinal': ordinal, 'state': state, 'view': {
            'kind': 'approval', 'stage_key': f'units/{unit}/work/build', 'record_id': record}}
    capture = {'waits': [wait_of(3, 'one', 'a' * 32, 'answered'), wait_of(8, 'two', 'b' * 32, 'answered'),
                         wait_of(8, 'two', 'c' * 32, 'open')],
               'builder_approvals': [{'id': letter * 32, 'kind': 'command'} for letter in 'abc']}
    captured_waits = [item['view'] for item in capture['waits']]
    assert [w['kind'] for w in captured_waits] == ['approval'] * 3
    assert [item['state'] for item in capture['waits']] == ['answered', 'answered', 'open']
    name = 'Spec → board → builds → audit'
    _, run = await admit(h, name=name)
    row = await claim(h, run)
    build_at_ordinal = {item['ordinal']: item['view']['stage_key'] for item in capture['waits']}
    build_keys = tuple(build_at_ordinal.values())
    stages = await parallel_stages(h, row, tuple(build_at_ordinal.get(i, f'fixture-stage-{i}') for i in range(1, 13)))
    cards = {item['id']: item for item in capture['builder_approvals']}
    assert len((await h.controller.load(row))['run']['stages']) == 13

    for index, actual in enumerate(captured_waits):
        stage = stages[actual['stage_key']]
        assert cards[actual['record_id']]['kind'] == 'command'
        card = await builder_card(h, stage, actual['record_id'])
        wait = await h.controller.open_wait(stage, actual['kind'], card, 'Builder command omitted')
        events = await event_rows(h, run)
        assert len(events) == index + 1 and [e['state'] for e in events] == ['consumed'] * index + ['pending']
        current = events[-1]
        note = current['note']
        assert note['kind'] == 'needs_you' and note['state'] == 'needs_you'
        assert note['summary'] == name + ' needs you for a Builder approval. Units applied: 0.'
        assert note['waiting'][0] == {'kind': 'approval', 'stage_key': actual['stage_key'], 'wait_id': wait['wait_id'],
            'record_id': card, 'expires_at': note['waiting'][0]['expires_at'], 'how_to_answer': 'Use the Builder approval card in Needs you.'}
        assert len(current['summary'].encode()) < 1024
        print('WAKE_NOTE ' + current['summary'])
        batch = await wake_claim(h)
        assert (await dispatch_batch(h, batch))['dispatch']
        await h.pool.execute("UPDATE builder_approvals SET state='allowed' WHERE id=$1", card)
        await h.controller.close_wait(stage, wait, {'decision': 'allowed'})
        await finish_batch(h, batch)
        assert [e['state'] for e in await event_rows(h, run)] == ['consumed'] * (index + 1)

    async def settle_units(c, record):
        # Settle successfully, with two applied units and a check.
        record['run']['stages'][0].update(state='succeeded', checks=[{'passed': True}])
        for stage in record['run']['stages'][1:]:
            stage['state'] = 'succeeded'
    await h.controller.change(row, settle_units)
    h.controller.history_view = lambda record: record['run']['history']
    async def applied(c, record):
        record['run']['history'] = {'units': {key: {'progress': {'applied': True}} for key in build_keys}}
    await h.controller.change(row, applied)
    await h.controller.terminal(row, 'completed')
    events = await event_rows(h, run)
    assert [e['state'] for e in events] == ['consumed'] * 3 + ['pending']
    assert events[-1]['note']['summary'] == name + ' completed. Units applied: 2. Recorded deterministic checks passed.'
    assert events[-1]['note']['inspect']['args'] == {'run_id': run['id']}
    assert len(events[-1]['summary'].encode()) < 1024
    print('WAKE_NOTE ' + events[-1]['summary'])


async def test_run_ends_and_reports_when_its_wake_cannot_be_queued(workflow, monkeypatch):
    """Reviewer's rule: a fault in the wake machinery never costs the owner the work itself."""
    h = workflow
    _, run = await admit(h)
    row = await claim(h, run)
    enqueue = WakeStore.enqueue_event

    async def failed_enqueue(*args, **kwargs):
        await enqueue(*args, **kwargs)
        raise RuntimeError('wake fault')

    monkeypatch.setattr(WakeStore, 'enqueue_event', failed_enqueue)
    await h.controller.terminal(row, 'completed')
    assert await h.pool.fetchval('SELECT status FROM agent_runs WHERE id=$1', run['id']) == 'completed'
    assert await h.pool.fetchval('SELECT state FROM workflow_report_outbox WHERE run_id=$1', run['id']) == 'delivered'
    assert await h.pool.fetchval('SELECT remaining FROM agent_pool_holds WHERE run_id=$1', run['id']) == 0
    # The failed notice left nothing half written behind its savepoint.
    assert await h.pool.fetchval('SELECT count(*) FROM conversation_wake_events') == 0


async def test_card_decision_commits_when_closing_its_notice_fails(workflow):
    h = workflow
    _, run = await admit(h)
    stages = await parallel_stages(h, await claim(h, run))
    card = await builder_card(h, stages['builder'])
    await h.controller.open_wait(stages['builder'], 'approval', card, 'private command prompt')
    assert len(await event_rows(h, run)) == 1
    await h.pool.execute("""CREATE OR REPLACE FUNCTION close_workflow_wait_wake(
        p_lane TEXT, p_owner TEXT, p_run TEXT, p_wait TEXT) RETURNS VOID LANGUAGE plpgsql AS $$
        BEGIN RAISE EXCEPTION 'wake fault'; END $$""")
    await h.pool.execute("UPDATE builder_approvals SET state='allowed' WHERE id=$1", card)
    assert await h.pool.fetchval('SELECT state FROM builder_approvals WHERE id=$1', card) == 'allowed'


async def test_w1_04_workflow_rejected_after_changes(workflow):
    h = workflow
    _, run = await admit(h,gate=True)
    row = await claim(h,run)
    async def edited(c,r):
        r['run']['stages'][0]['changed_files'] = [dict(path='Trip.md',operation='delete')]
    await h.controller.change(row,edited)
    await h.controller.tick(row)
    async with h.store.transaction() as c:
        current = (await h.service.run_record(c, h.auth, run['id']))['run']
    wait, = current['needs_you']
    result = await call(h.service,h.click,'gate',run_id=run['id'],wait_id=wait['wait_id'],decision='reject',
                        expected_revision=current['revision'],request_key='reject')
    assert 'Say "undo"' in result['run']['report']['summary']
    assert wait['file_changes']['Deleted']=='Trip.md'
