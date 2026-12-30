"""O1: approvals, questions and PC requests wait live briefly, then park durably.

Real disposable Postgres (WORKFLOW_TEST_POSTGRES_URL), real migrations, real Builder
file edits through the in-process worker adapter. No provider, no Windows host.
Every fault test reads the stored rows back: the owner's decision, the action's
receipt and the owed wake must all be on record, not just a frame or a return value.
"""
import asyncio
from dataclasses import replace
import json
import os
from pathlib import Path
from types import SimpleNamespace
import time
import uuid

import pytest
import pytest_asyncio

from core.builder.service import Builder, turn_id
from core.execution import chat_records, parking
from core.execution.models import Authority, ExecutionError, canonical
from core.execution.store import Store
from core.tools import ask

ROOT = Path(__file__).resolve().parents[2]
MONTH = 2592000


@pytest.fixture(autouse=True)
def mock_redis():
    yield


@pytest.fixture(autouse=True)
def fast_live_wait(monkeypatch):
    monkeypatch.setattr(parking, 'live_wait', lambda: 0.3)
    monkeypatch.delenv('BOB_APPROVAL_PARK_SECONDS', raising=False)
    ask.reset_pending_questions()
    yield
    ask.reset_pending_questions()


@pytest_asyncio.fixture
async def pg():
    url = os.environ.get('WORKFLOW_TEST_POSTGRES_URL')
    if not url:
        pytest.skip('WORKFLOW_TEST_POSTGRES_URL not configured; O1 Postgres gate not run')
    import asyncpg
    admin = await asyncpg.connect(url)
    name = 'o1_' + uuid.uuid4().hex
    await admin.execute('CREATE SCHEMA ' + name)
    pool = None
    try:
        async def configure(c):
            await c.execute('SET search_path TO ' + name + ',public')
        pool = await asyncpg.create_pool(url, min_size=2, max_size=6, setup=configure)
        async with pool.acquire() as c:
            await c.execute((ROOT / 'init.sql').read_text(encoding='utf-8').replace('CREATE EXTENSION IF NOT EXISTS "uuid-ossp";', ''))
        store = Store(pool, 'lane')
        await store.initialize()
        await store.initialize()  # the migration is additive and idempotent
        yield pool
    finally:
        if pool is not None:
            await pool.close()
        await admin.execute('DROP SCHEMA IF EXISTS ' + name + ' CASCADE')
        await admin.close()


@pytest_asyncio.fixture
async def builder(pg, tmp_path, monkeypatch):
    project, conversation = uuid.uuid4(), uuid.uuid4()
    await pg.execute("INSERT INTO projects(id,user_id,name) VALUES($1,$2,'Fixture')", project, 'owner')
    await pg.execute('INSERT INTO conversations(id,user_id,project_id) VALUES($1,$2,$3)', conversation, 'owner', project)
    # These tests are about cards: this person chose "New chats start in: Ask first".
    monkeypatch.setattr('core.builder.store.START', 'approve')
    root = tmp_path / 'projects' / str(project)
    root.mkdir(parents=True)
    folders = tmp_path / 'project-folders.json'
    folders.write_text(json.dumps([{'attachment_id': str(uuid.uuid4()), 'owner': 'owner', 'project_id': str(project),
                                    'path': 'projects/' + str(project), 'label': 'Fixture'}]), encoding='utf-8')
    monkeypatch.setenv('BOB_LANE_ROOT', str(tmp_path))
    from core.execution import owner

    async def require(auth, op):
        if auth.session_kind != 'owner_stepup' or op not in auth.allowed_operations:
            raise ExecutionError('owner_required', 403)
    monkeypatch.setattr(owner, 'require_owner', require)
    auth = Authority('lane', 'owner', 'owner', {}, 'portal', credential_epoch=1)
    elevated = replace(auth, token_type='human', session_kind='owner_stepup', audience='bob-owner-controls',
                       allowed_operations=('builder.mode.set', 'builder.approve'))
    calls = []
    from core.worker.builder_runner import execute

    async def worker(profile, **kwargs):
        payload = json.loads(kwargs['input'])
        calls.append(payload)
        result = execute(payload, kwargs['cwd'])
        return {'stdout': canonical({'adapter': 'builder-command/1', 'result': result}).encode(), 'stderr': b'',
                'returncode': 0, 'cleanup': 'idle_proved', 'execution_id': uuid.uuid4().hex, 'execution_seconds': .01}
    import core.worker.client as client
    monkeypatch.setattr(client, 'execute_async', worker)
    return SimpleNamespace(pg=pg, service=Builder(pg), auth=auth, owner=elevated, root=root, folders=folders,
                           conversation=str(conversation), conversation_id=conversation, project=project, calls=calls)


async def wake_events(pool, conversation):
    rows = await pool.fetch('''SELECT * FROM conversation_wake_events WHERE conversation_id=$1
        ORDER BY queued_at''', conversation)
    return [dict(r, summary=json.loads(r['summary'])) for r in rows]


async def park_write(h, path='index.html', content='Hello'):
    frames = []
    started = time.monotonic()
    token = turn_id.set('turn-' + uuid.uuid4().hex)
    try:
        result = await asyncio.wait_for(h.service.tool(h.auth, h.conversation, 'fs_write',
                                                       {'path': path, 'content': content}, writer=frames.append), 10)
    finally:
        turn_id.reset(token)
    return result, frames, time.monotonic() - started


# ---------------------------------------------------------------- Builder approvals


async def test_builder_parks_after_live_wait_and_a_late_allow_resumes_once(builder):
    h = builder
    result, frames, waited = await park_write(h)
    # Short live wait, then the tool returns: the turn is no longer holding anything.
    assert result['status'] == 'parked' and result['end_turn'] is True and waited < 5
    approval_id = result['approval_id']
    assert result['parked'] == {'kind': 'approval', 'id': approval_id}
    assert not (h.root / 'index.html').exists() and h.calls == []
    assert any(f.get('type') == 'builder_wait' and f.get('parked') for f in frames)
    row = await h.pg.fetchrow('SELECT * FROM builder_approvals WHERE id=$1', approval_id)
    assert row['state'] == 'pending' and row['parked_at'] is not None
    assert abs(row['expires_at'] - (row['parked_at'] + MONTH)) < 1
    context = json.loads(row['resume_context'])
    assert context['conversation_id'] == h.conversation and context['tool'] == 'builder.fs_write'
    assert context['credential_epoch'] == 1 and context['args_digest'] and context['session_id'] == row['session_id']
    assert await wake_events(h.pg, h.conversation_id) == []  # parking itself starts no model turn

    # Still in Needs you after the turn ended, including after a Builder session rotation.
    await h.pg.execute('UPDATE builder_modes SET session_until=1 WHERE conversation_id=$1', h.conversation_id)
    view = await h.service.command(h.auth, 'builder.mode.get', {'conversation_id': h.conversation})
    assert view['session_until'] > time.time() and [a['approval_id'] for a in view['approvals']] == [approval_id]
    assert view['approvals'][0]['parked_at'] == row['parked_at']
    async with h.pg.acquire() as c:
        listed = await parking.parked_items(c, 'lane', 'owner')
    assert [(i['kind'], i['id']) for i in listed['items']] == [('approval', approval_id)]

    # A session allowance belongs to a live session only (unchanged); allow once runs it.
    with pytest.raises(ExecutionError, match='builder_session_expired'):
        await h.service.approve(h.owner, {'approval_id': approval_id, 'decision': 'allow_session', 'request_key': 'k1'})
    decided = await h.service.approve(h.owner, {'approval_id': approval_id, 'decision': 'allow_once', 'request_key': 'k2'})
    assert decided['state'] == 'allowed' and decided['execution_state'] == 'completed'
    assert (h.root / 'index.html').read_text() == 'Hello' and len(h.calls) == 1
    row = await h.pg.fetchrow('SELECT * FROM builder_approvals WHERE id=$1', approval_id)
    assert row['park_outcome'] == 'allowed' and row['woken_at'] is not None and row['wake_due_at'] is None
    events = await wake_events(h.pg, h.conversation_id)
    assert len(events) == 1
    event = events[0]
    assert (event['source_kind'], event['source_id'], event['state']) == ('approval', approval_id, 'pending')
    note = event['summary']
    assert note['kind'] == 'parked_answer' and note['outcome'] == 'allowed' and note['operation'] == 'fs_write'
    assert note['result']['status'] == 'completed' and note['resume']['tool'] == 'builder.fs_write'
    assert 'It ran' in note['text']
    # A replayed click neither runs again nor queues a second wake.
    again = await h.service.approve(h.owner, {'approval_id': approval_id, 'decision': 'allow_once', 'request_key': 'k2'})
    assert again['state'] == 'allowed' and len(h.calls) == 1
    assert len(await wake_events(h.pg, h.conversation_id)) == 1
    async with h.pg.acquire() as c:
        assert (await parking.parked_items(c, 'lane', 'owner'))['items'] == []


async def test_builder_parked_deny_wakes_and_nothing_runs(builder):
    h = builder
    result, _, _ = await park_write(h)
    decided = await h.service.approve(h.owner, {'approval_id': result['approval_id'], 'decision': 'deny', 'request_key': 'd'})
    assert decided['state'] == 'denied' and h.calls == [] and not (h.root / 'index.html').exists()
    row = await h.pg.fetchrow('SELECT * FROM builder_approvals WHERE id=$1', result['approval_id'])
    assert row['park_outcome'] == 'denied' and row['woken_at'] is not None
    [event] = await wake_events(h.pg, h.conversation_id)
    assert event['summary']['outcome'] == 'denied' and 'Nothing ran' in event['summary']['text']


async def test_builder_parked_approval_is_voided_when_the_sign_in_changes(builder):
    h = builder
    result, _, _ = await park_write(h)
    later = replace(h.owner, credential_epoch=2)
    decided = await h.service.approve(later, {'approval_id': result['approval_id'], 'decision': 'allow_once', 'request_key': 'v'})
    assert decided['state'] == 'expired' and h.calls == [] and not (h.root / 'index.html').exists()
    row = await h.pg.fetchrow('SELECT * FROM builder_approvals WHERE id=$1', result['approval_id'])
    assert row['park_outcome'] == 'voided' and json.loads(row['result'])['error']['code'] == 'credential_epoch_changed'
    [event] = await wake_events(h.pg, h.conversation_id)
    assert event['summary']['outcome'] == 'voided' and 'sign-in changed' in event['summary']['text']


async def test_builder_parked_preimage_change_refuses_and_reports(builder):
    h = builder
    (h.root / 'notes.txt').write_text('v1')
    token = turn_id.set('t-pre')
    try:
        await h.service.tool(h.auth, h.conversation, 'fs_read', {'path': 'notes.txt'})
        result = await asyncio.wait_for(h.service.tool(h.auth, h.conversation, 'fs_write',
                                                       {'path': 'notes.txt', 'content': 'v2'}), 10)
    finally:
        turn_id.reset(token)
    assert result['status'] == 'parked'
    (h.root / 'notes.txt').write_text('edited while parked')
    decided = await h.service.approve(h.owner, {'approval_id': result['approval_id'], 'decision': 'allow_once', 'request_key': 'p'})
    assert decided['execution_state'] == 'failed'
    assert (h.root / 'notes.txt').read_text() == 'edited while parked'
    [event] = await wake_events(h.pg, h.conversation_id)
    assert event['summary']['outcome'] == 'failed'
    assert event['summary']['result']['error']['code'] == 'builder_preimage_changed'
    assert 'Nothing was written' in event['summary']['text']


async def test_fault_wake_enqueue_fails_result_is_kept_and_the_sweep_delivers(builder, monkeypatch):
    h = builder
    result, _, _ = await park_write(h)
    from core.execution.wake_store import WakeStore
    original = WakeStore.enqueue_event

    async def broken(self, *args, **kwargs):
        raise RuntimeError('wake storage down')
    monkeypatch.setattr(WakeStore, 'enqueue_event', broken)
    decided = await h.service.approve(h.owner, {'approval_id': result['approval_id'], 'decision': 'allow_once', 'request_key': 'f'})
    # The owner's decision and the action's receipt are committed regardless.
    assert decided['state'] == 'allowed' and decided['execution_state'] == 'completed'
    assert (h.root / 'index.html').read_text() == 'Hello'
    row = await h.pg.fetchrow('SELECT * FROM builder_approvals WHERE id=$1', result['approval_id'])
    assert row['state'] == 'allowed' and row['execution_state'] == 'completed'
    assert json.loads(row['result'])['status'] == 'completed'
    assert row['park_outcome'] == 'allowed' and row['woken_at'] is None
    assert row['wake_attempts'] == 1 and row['wake_error'] == 'RuntimeError' and row['wake_due_at'] > time.time()
    assert await wake_events(h.pg, h.conversation_id) == []
    async with h.pg.acquire() as c:
        owed = (await parking.parked_items(c, 'lane', 'owner'))['undelivered']
    assert [(o['kind'], o['id'], o['outcome']) for o in owed] == [('approval', result['approval_id'], 'allowed')]
    # A sweep before the back-off does nothing; after it, the wake goes out once.
    assert (await parking.sweep(h.pg, 'lane'))['due'] == 0
    monkeypatch.setattr(WakeStore, 'enqueue_event', original)
    assert (await parking.sweep(h.pg, 'lane', now=time.time() + 3600)) == {'due': 1, 'sent': 1}
    assert (await parking.sweep(h.pg, 'lane', now=time.time() + 7200)) == {'due': 0, 'sent': 0}
    [event] = await wake_events(h.pg, h.conversation_id)
    assert event['summary']['outcome'] == 'allowed' and event['summary']['result']['status'] == 'completed'
    row = await h.pg.fetchrow('SELECT * FROM builder_approvals WHERE id=$1', result['approval_id'])
    assert row['woken_at'] is not None and row['wake_error'] is None
    assert len(h.calls) == 1  # delivery never re-runs the action


async def test_fault_resume_cannot_start_is_recorded_answerable_and_owed(builder):
    h = builder
    result, _, _ = await park_write(h)
    h.folders.write_text('[]', encoding='utf-8')  # the workspace went away while it waited
    decided = await h.service.approve(h.owner, {'approval_id': result['approval_id'], 'decision': 'allow_once', 'request_key': 'r'})
    assert decided['state'] == 'allowed' and decided['execution_state'] == 'failed'
    row = await h.pg.fetchrow('SELECT * FROM builder_approvals WHERE id=$1', result['approval_id'])
    stored = json.loads(row['result'])
    assert row['execution_state'] == 'failed' and stored['error']['code'] == 'workspace_unavailable'
    assert row['park_outcome'] == 'failed' and row['woken_at'] is not None and h.calls == []
    [event] = await wake_events(h.pg, h.conversation_id)
    assert event['summary']['outcome'] == 'failed' and 'did not run' in event['summary']['text']


async def test_fault_resume_worker_crash_is_unknown_never_replayed(builder, monkeypatch):
    h = builder
    result, _, _ = await park_write(h)
    import core.worker.client as client

    async def crash(profile, **kwargs):
        raise OSError('worker went away mid-run')
    monkeypatch.setattr(client, 'execute_async', crash)
    decided = await h.service.approve(h.owner, {'approval_id': result['approval_id'], 'decision': 'allow_once', 'request_key': 'c'})
    assert decided['execution_state'] == 'unknown'
    row = await h.pg.fetchrow('SELECT * FROM builder_approvals WHERE id=$1', result['approval_id'])
    assert row['execution_state'] == 'unknown' and row['park_outcome'] == 'failed' and row['woken_at'] is not None
    [event] = await wake_events(h.pg, h.conversation_id)
    assert event['summary']['result']['error']['code'] == 'builder_outcome_unknown'


async def test_fault_parking_storage_fails_keeps_todays_live_wait(builder, monkeypatch):
    h = builder
    import core.builder.service as service

    async def broken(*args, **kwargs):
        raise OSError('parking storage down')
    monkeypatch.setattr(parking, 'park', broken)
    monkeypatch.setattr(service, 'APPROVAL_WAIT', 1.5)
    result, _, waited = await park_write(h)
    assert result['status'] == 'expired' and result['error']['code'] == 'approval_expired'
    assert 'Parking was unavailable' in result['detail'] and waited >= 1
    row = await h.pg.fetchrow('SELECT * FROM builder_approvals WHERE id=$1', result['approval_id'])
    assert row['parked_at'] is None and h.calls == []


async def test_workflow_approvals_never_park(builder):
    h = builder
    assert h.service.park_context(h.auth, h.conversation, {'workflow_run_id': 'run', 'conversation_id': h.conversation_id,
                                                           'project_id': h.project, 'session_id': 's'}, 'fs_write', {}) is None


# ---------------------------------------------------------------- 30-day auto-deny


async def test_builder_auto_denied_after_park_seconds_with_notice(builder):
    h = builder
    result, _, _ = await park_write(h)
    assert (await parking.sweep(h.pg, 'lane', now=time.time() + MONTH - 60))['due'] == 0
    assert (await parking.sweep(h.pg, 'lane', now=time.time() + MONTH + 60)) == {'due': 1, 'sent': 1}
    row = await h.pg.fetchrow('SELECT * FROM builder_approvals WHERE id=$1', result['approval_id'])
    assert row['state'] == 'expired' and row['park_outcome'] == 'auto_denied' and h.calls == []
    assert json.loads(row['result'])['error']['code'] == 'approval_parked_expired'
    [event] = await wake_events(h.pg, h.conversation_id)
    assert event['summary']['outcome'] == 'auto_denied' and 'denied automatically' in event['summary']['text']
    # A click after the deadline records nothing new and runs nothing.
    late = await h.service.approve(h.owner, {'approval_id': result['approval_id'], 'decision': 'allow_once', 'request_key': 'late'})
    assert late['state'] == 'expired' and h.calls == []
    assert len(await wake_events(h.pg, h.conversation_id)) == 1


async def test_never_setting_keeps_waiting(builder, monkeypatch):
    h = builder
    monkeypatch.setenv('BOB_APPROVAL_PARK_SECONDS', 'none')
    result, _, _ = await park_write(h)
    assert result['expires_at'] is None
    row = await h.pg.fetchrow('SELECT * FROM builder_approvals WHERE id=$1', result['approval_id'])
    assert row['expires_at'] == parking.NEVER
    assert (await parking.sweep(h.pg, 'lane', now=time.time() + 10 * 365 * 86400))['due'] == 0
    assert (await h.pg.fetchval('SELECT state FROM builder_approvals WHERE id=$1', result['approval_id'])) == 'pending'


# ---------------------------------------------------------------- ask_operator questions


@pytest_asyncio.fixture
async def question_turn(pg, monkeypatch):
    conversation = await pg.fetchval("INSERT INTO conversations(user_id) VALUES('owner') RETURNING id")
    monkeypatch.setattr(chat_records, 'POOL', pg)
    from core.tools.projects import _current_conversation_id, _current_user_id
    frames = []
    tokens = (_current_user_id.set('owner'), _current_conversation_id.set(str(conversation)),
              chat_records.request_id.set('turn-q'))
    writer = ask.bind_writer(frames.append)
    yield SimpleNamespace(pool=pg, conversation=conversation, frames=frames)
    ask.unbind_writer(writer)
    _current_user_id.reset(tokens[0])
    _current_conversation_id.reset(tokens[1])
    chat_records.request_id.reset(tokens[2])


def answer(question_id, text):
    now = int(time.time())
    return {'question_id': question_id, 'user_id': 'owner', 'answer': text, 'iat': now, 'exp': now + 30}


async def test_question_parks_then_a_late_answer_wakes_the_conversation(question_turn):
    q = question_turn
    await q.pool.execute('INSERT INTO channel_follows(conversation_id,owner) VALUES($1,$2)', q.conversation, 'owner')
    raw = await asyncio.wait_for(ask._ask_question('Which colour?', ['red', 'blue']), 5)
    result = json.loads(raw)
    question_id = result['question_id']
    assert result['status'] == 'parked' and result['end_turn'] is True and result['ok'] is False
    assert question_id not in ask.pending_questions()  # no live future is held
    row = await q.pool.fetchrow('SELECT * FROM chat_questions WHERE id=$1', question_id)
    assert row['parked_at'] is not None and row['answer'] is None
    assert abs(row['expires_at'] - (row['parked_at'] + MONTH)) < 1
    context = json.loads(row['resume_context'])
    assert context['tool'] == 'ask_operator' and context['request_id'] == 'turn-q' and context['lane']
    # The phone got the question again with its new deadline (the existing channel trigger).
    phone = await q.pool.fetch("SELECT payload FROM channel_events WHERE kind='question' AND source_id=$1 ORDER BY id", question_id)
    assert len(phone) == 2 and json.loads(phone[-1]['payload'])['expires_at'] == row['expires_at']
    async with q.pool.acquire() as c:
        listed = await parking.parked_items(c, context['lane'], 'owner')
    assert [(i['kind'], i['id'], i['choices']) for i in listed['items']] == [('question', question_id, ['red', 'blue'])]

    accepted = await chat_records.accept(answer(question_id, 'blue'))
    assert accepted['resolved'] is True and accepted['parked'] is True and accepted['wake_queued'] is True
    stored = await q.pool.fetchrow('SELECT * FROM chat_questions WHERE id=$1', question_id)
    assert stored['answer'] == 'blue' and stored['park_outcome'] == 'answered' and stored['woken_at'] is not None
    history = await q.pool.fetchval('SELECT content FROM messages WHERE conversation_id=$1', q.conversation)
    assert history.endswith('blue')
    [event] = await wake_events(q.pool, q.conversation)
    assert event['source_kind'] == 'question' and event['summary']['answer'] == 'blue'
    assert event['summary']['question'] == 'Which colour?'
    # A second answer is refused as today; no second wake.
    with pytest.raises(ExecutionError, match='question_already_answered'):
        await chat_records.accept(answer(question_id, 'red'))
    assert len(await wake_events(q.pool, q.conversation)) == 1


async def test_stopping_the_reply_withdraws_its_question(question_turn, monkeypatch):
    monkeypatch.setattr(parking, 'live_wait', lambda: 30)
    pg = question_turn.pool
    task = asyncio.create_task(ask._ask_question('Which gate?', ['North', 'West']))
    async with asyncio.timeout(5):
        while not await pg.fetchval('SELECT count(*) FROM chat_questions'):
            await asyncio.sleep(0.02)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    row = await pg.fetchrow('SELECT answer,expires_at FROM chat_questions')
    assert row['answer'] is None and row['expires_at'] <= time.time()


async def test_question_answered_during_the_live_wait_returns_in_the_turn(question_turn):
    q = question_turn
    task = asyncio.create_task(ask._ask_question('Proceed?', ['yes', 'no']))
    for _ in range(100):
        if q.frames:
            break
        await asyncio.sleep(.01)
    accepted = await chat_records.accept(answer(q.frames[0]['question_id'], 'yes'))
    assert accepted['delivered_to_turn'] is True
    assert json.loads(await asyncio.wait_for(task, 5)) == {'ok': True, 'answer': 'yes'}
    row = await q.pool.fetchrow('SELECT * FROM chat_questions WHERE id=$1', q.frames[0]['question_id'])
    assert row['parked_at'] is None and await wake_events(q.pool, q.conversation) == []


async def test_question_wake_failure_keeps_the_answer_and_retries(question_turn, monkeypatch):
    q = question_turn
    result = json.loads(await asyncio.wait_for(ask._ask_question('Name?'), 5))
    from core.execution import wake_store

    async def broken(*args, **kwargs):
        raise OSError('wake down')
    monkeypatch.setattr(wake_store.WakeStore, 'enqueue_event', broken)
    accepted = await chat_records.accept(answer(result['question_id'], 'Ada'))
    assert accepted['resolved'] is True and accepted['wake_queued'] is False
    row = await q.pool.fetchrow('SELECT * FROM chat_questions WHERE id=$1', result['question_id'])
    assert row['answer'] == 'Ada' and row['park_outcome'] == 'answered' and row['woken_at'] is None
    assert row['wake_error'] == 'OSError' and row['wake_due_at'] > time.time()
    monkeypatch.undo()
    lane = json.loads(row['resume_context'])['lane']
    assert (await parking.sweep(q.pool, lane, now=time.time() + 3600))['sent'] == 1
    [event] = await wake_events(q.pool, q.conversation)
    assert event['summary']['answer'] == 'Ada'


async def test_question_auto_denied_after_park_seconds(question_turn):
    q = question_turn
    result = json.loads(await asyncio.wait_for(ask._ask_question('Still needed?'), 5))
    lane = json.loads(await q.pool.fetchval('SELECT resume_context FROM chat_questions WHERE id=$1', result['question_id']))['lane']
    assert (await parking.sweep(q.pool, lane, now=time.time() + MONTH + 60))['sent'] == 1
    row = await q.pool.fetchrow('SELECT * FROM chat_questions WHERE id=$1', result['question_id'])
    assert row['park_outcome'] == 'auto_denied' and row['answer'] is None
    [event] = await wake_events(q.pool, q.conversation)
    assert event['summary']['outcome'] == 'auto_denied' and 'not answered in time' in event['summary']['text']
    with pytest.raises(ExecutionError, match='question_expired'):
        await chat_records.accept(answer(result['question_id'], 'late'))


async def test_step_limit_and_unstored_questions_keep_todays_live_wait(question_turn, monkeypatch):
    monkeypatch.setattr(ask, 'DEFAULT_TIMEOUT_S', 0.4)
    q = question_turn
    raw = await ask._ask_question('Keep going?', ['Keep going', 'Stop here'], origin='step_limit')
    assert json.loads(raw)['timed_out'] is True
    from core.tools.projects import _current_user_id
    token = _current_user_id.set(None)
    try:
        assert json.loads(await ask._ask_question('Unstored?'))['timed_out'] is True
    finally:
        _current_user_id.reset(token)
    assert await q.pool.fetchval('SELECT count(*) FROM chat_questions WHERE parked_at IS NOT NULL') == 0


# ---------------------------------------------------------------- PC requests


@pytest_asyncio.fixture
async def pc_turn(pg, monkeypatch):
    from core.execution import pc
    conversation = await pg.fetchval("INSERT INTO conversations(user_id) VALUES('owner') RETURNING id")
    auth = Authority('lane', 'owner', 'owner', {}, 'portal', credential_epoch=1)
    context = dict(authority=auth.as_dict(), face_id='assistant', conversation_id=str(conversation), exp=time.time() + 600)
    monkeypatch.setattr(pc, 'verify_native', lambda payload, signature: True)
    return SimpleNamespace(pool=pg, conversation=conversation, auth=auth, context=context, service=pc.PC(pg), pc=pc)


def native(kind, row, **extra):
    now = int(time.time())
    return {'payload': {'kind': kind, 'request_id': row['id'], 'task_id': row['task_id'], 'args_sha256': row['args_sha256'],
                        'host_id': 'host', 'iat': now, 'exp': now + 30, 'nonce': uuid.uuid4().hex, **extra},
            'signature': 'fixture'}


async def test_pc_request_parks_then_the_native_receipt_wakes(pc_turn):
    p = pc_turn
    result = await asyncio.wait_for(p.service.request(p.context, 'pc.read', {'path': r'C:\task\a.txt'}, 'k1'), 10)
    assert result['status'] == 'parked' and result['end_turn'] is True
    row = dict(await p.pool.fetchrow('SELECT * FROM pc_requests WHERE id=$1', result['request_id']))
    assert row['state'] == 'pending' and row['parked_at'] is not None and abs(row['expires_at'] - row['parked_at'] - MONTH) < 1
    # The Windows queue still offers it (no ten-minute expiry), as before for live requests.
    queue = await p.service.command(p.auth, 'pc.pending', {})
    assert [r['id'] for r in queue['requests']] == [row['id']]
    assert (await p.service.command(p.auth, 'pc.claim', native('pc.claim', row)))['claimed'] is True
    receipt = native('pc.receipt', row, result={'status': 'done', 'content': 'file text'})
    assert (await p.service.command(p.auth, 'pc.receipt', receipt))['recorded'] is True
    stored = await p.pool.fetchrow('SELECT * FROM pc_requests WHERE id=$1', row['id'])
    assert stored['state'] == 'done' and stored['park_outcome'] == 'done' and stored['woken_at'] is not None
    [event] = await wake_events(p.pool, p.conversation)
    assert event['source_kind'] == 'pc_request' and event['summary']['outcome'] == 'done'
    assert event['summary']['result'] == {'status': 'done', 'content': 'file text'}


async def test_pc_request_auto_denied_after_park_seconds(pc_turn):
    p = pc_turn
    result = await asyncio.wait_for(p.service.request(p.context, 'pc.info', {}, 'k2'), 10)
    assert result['status'] == 'parked'
    assert (await parking.sweep(p.pool, 'lane', now=time.time() + MONTH + 60))['sent'] == 1
    stored = await p.pool.fetchrow('SELECT * FROM pc_requests WHERE id=$1', result['request_id'])
    assert stored['state'] == 'expired' and stored['park_outcome'] == 'auto_denied'
    [event] = await wake_events(p.pool, p.conversation)
    assert event['summary']['outcome'] == 'auto_denied' and 'Nothing ran' in event['summary']['text']


async def test_pc_parked_request_stopped_by_the_owner_still_owes_a_notice(pc_turn):
    p = pc_turn
    result = await asyncio.wait_for(p.service.request(p.context, 'pc.info', {}, 'k3'), 10)
    await p.service.command(p.auth, 'pc.end', {'conversation_id': str(p.conversation)})
    assert (await parking.sweep(p.pool, 'lane'))['sent'] == 1
    stored = await p.pool.fetchrow('SELECT * FROM pc_requests WHERE id=$1', result['request_id'])
    assert stored['state'] == 'stopped' and stored['park_outcome'] == 'stopped'


# ---------------------------------------------------------------- the turn ends and releases


def test_parked_tool_result_ends_the_turn_with_a_waiting_line():
    from core.nodes.execute import _parked_line
    parked = canonical(parking.parked_reply('question', 'q1', 'answer "Which colour?"', time.time() + 60))
    line = _parked_line(parked)
    assert line.startswith('Waiting for you: answer "Which colour?"')
    assert _parked_line(canonical({'status': 'parked'})) is None  # needs end_turn
    assert _parked_line('{"status":"completed"}') is None and _parked_line('not json') is None


async def test_tool_loop_ends_the_turn_on_a_parked_question(question_turn, monkeypatch):
    """The model is called once; nothing keeps polling, so no worker slot or turn lease is held."""
    from unittest.mock import AsyncMock
    from langchain_core.messages import AIMessage
    from core.nodes import execute
    from test_tool_loop import _FakeModel, _final_response
    monkeypatch.setattr(execute, '_append_agent_turn_event', AsyncMock())
    monkeypatch.setattr(execute, '_get_stream_writer', lambda: question_turn.frames.append)
    call = AIMessage(content='', tool_calls=[{'name': 'ask_operator', 'args': {'question': 'Which colour?'}, 'id': 'c1'}])
    model = _FakeModel([call, _final_response('should not be reached')])
    monkeypatch.setattr(execute, '_build_tool_model', lambda backend: model)
    state = dict(task='Ask me a colour.', backend='deepseek_v4_flash', face_id='assistant', messages=[],
                 user_id='owner', conversation_id=str(question_turn.conversation), request_id='turn-q')
    started = time.monotonic()
    result = await asyncio.wait_for(execute.execute_node(state), 20)
    assert time.monotonic() - started < 15
    assert len(model.bound_model.invocations) == 1
    assert result['messages'][-1]['content'].startswith('Waiting for you: answer "Which colour?"')
    assert ask.pending_questions() == []
    row = await question_turn.pool.fetchrow('SELECT * FROM chat_questions WHERE conversation_id=$1', question_turn.conversation)
    assert row['parked_at'] is not None and json.loads(row['resume_context'])['tool_call_id'] == 'c1'
    assert json.loads(row['resume_context'])['seat'] == 'assistant'


async def test_a_parking_call_lets_the_rest_of_its_round_run_and_says_so(question_turn, monkeypatch):
    """Sibling calls in the parked round were admitted: they run, keep their paired
    results, and the stored closing note names them for the woken turn."""
    from unittest.mock import AsyncMock
    from langchain_core.messages import AIMessage
    from core.nodes import execute
    from test_tool_loop import _FakeModel, _final_response
    stored = AsyncMock()
    monkeypatch.setattr(execute, '_append_agent_turn_event', stored)
    monkeypatch.setattr(execute, '_get_stream_writer', lambda: question_turn.frames.append)
    call = AIMessage(content='', tool_calls=[
        {'name': 'ask_operator', 'args': {'question': 'Which colour?'}, 'id': 'c-park'},
        {'name': 'get_server_time', 'args': {}, 'id': 'c-time'}])
    model = _FakeModel([call, _final_response('should not be reached')])
    monkeypatch.setattr(execute, '_build_tool_model', lambda backend: model)
    state = dict(task='Ask me a colour and tell me the time.', backend='deepseek_v4_flash', face_id='assistant',
                 messages=[], user_id='owner', conversation_id=str(question_turn.conversation), request_id='turn-q')
    result = await asyncio.wait_for(execute.execute_node(state), 20)
    assert len(model.bound_model.invocations) == 1
    # Both calls ran, in order, each with its own result.
    activity = [(f['tool'], f['phase']) for f in question_turn.frames if f.get('type') == 'tool_activity']
    assert activity == [('ask_operator', 'start'), ('ask_operator', 'result'),
                        ('get_server_time', 'start'), ('get_server_time', 'result')]
    assert [f['ok'] for f in question_turn.frames if f.get('type') == 'tool_activity' and f['phase'] == 'result'] == [True, True]
    reply = result['messages'][-1]['content']
    assert reply.startswith('Waiting for you: answer "Which colour?"')
    assert reply.endswith('Also done in the same step: get_server_time (ok).')
    # The stored turn text is the same note, so the woken turn sees what already ran.
    assert stored.await_args.kwargs['assistant_response'] == reply
    row = await question_turn.pool.fetchrow('SELECT * FROM chat_questions WHERE conversation_id=$1', question_turn.conversation)
    assert row['parked_at'] is not None and json.loads(row['resume_context'])['tool_call_id'] == 'c-park'


# ---------------------------------------------------------------- limits registry


def test_limits_registry_values_and_aliases(monkeypatch):
    from core.execution import limits
    for name in ('BOB_APPROVAL_LIVE_WAIT', 'BOB_APPROVAL_PARK_SECONDS', 'BOB_APPROVAL_UNPARKED_WAIT'):
        monkeypatch.delenv(name, raising=False)
    assert limits.value('approval.live_wait') == 90
    assert limits.value('approval.park_seconds') == MONTH
    assert limits.value('approval.unparked_wait') == 600
    assert limits.value('builder.approval_wait') == limits.value('question.wait') == 90
    assert limits.SPECS['question.wait']['alias_of'] == 'approval.live_wait'
    monkeypatch.setenv('BOB_APPROVAL_LIVE_WAIT', '45')
    assert limits.value('approval.live_wait') == limits.value('builder.approval_wait') == 45
    monkeypatch.setenv('BOB_APPROVAL_PARK_SECONDS', 'never'.replace('never', 'none'))
    assert limits.value('approval.park_seconds') is None and parking.park_deadline(100) == parking.NEVER
    monkeypatch.setenv('BOB_APPROVAL_PARK_SECONDS', '604800')
    assert parking.park_deadline(100) == 604900


@pytest.mark.parametrize('operation', ['fs_write', 'shell_run'])
async def test_w6_parked_stop_keeps_receipt_without_wake(builder, monkeypatch, operation):
    h = builder
    entered = asyncio.Event()

    async def running(*args):
        entered.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError as exc:
            exc.worker_cleanup = 'idle_proved'
            exc.worker_started = True
            exc.execution_ids = ['attempt']
            raise

    monkeypatch.setattr(h.service, 'worker', running)
    args = {'command': 'touch hello'} if operation == 'shell_run' else {'path': 'hello', 'content': 'hi'}
    parked = await h.service.tool(h.auth, h.conversation, operation, args)
    assert parked['status'] == 'parked'
    aid = parked['approval_id']
    async with asyncio.timeout(8):
        task = asyncio.create_task(h.service.approve(h.owner, dict(
            approval_id=aid, decision='allow_once', request_key='allow')))
        await entered.wait()
        await h.service.command(h.auth, 'builder.task.end', {'conversation_id': h.conversation})
        decision = await task
    await parking.sweep(h.pg, 'lane')
    row = await h.pg.fetchrow('SELECT * FROM builder_approvals WHERE id=$1', aid)
    assert row['execution_state'] == 'stopped' and json.loads(row['result']) == decision['result']
    assert decision['result']['error']['code'] == 'task_stopped'
    assert await wake_events(h.pg, h.conversation_id) == []
    assert row['wake_due_at'] is None and row['park_outcome'] is None


async def test_w6_approval_progress_marks_actual_start(builder, monkeypatch):
    h = builder
    monkeypatch.setattr(parking, 'live_wait', lambda: 30)
    frames = []
    release = asyncio.Event()
    worker = h.service.worker

    async def running(*args):
        await release.wait()
        return await worker(*args)

    monkeypatch.setattr(h.service, 'worker', running)
    async with asyncio.timeout(8):
        pending = asyncio.create_task(h.service.tool(h.auth, h.conversation, 'fs_write',
            {'path': 'hello.txt', 'content': 'hello'}, writer=frames.append))
        while not any(f.get('waiting') for f in frames):
            await asyncio.sleep(.01)
        aid = next(f['approval_id'] for f in frames if f.get('waiting'))
        decision = asyncio.create_task(h.service.approve(h.owner, dict(
            approval_id=aid, decision='allow_once', request_key='allow')))
        try:
            for _ in range(150):
                if any(f.get('activity') == 'running' for f in frames):
                    break
                await asyncio.sleep(.01)
        finally:
            release.set()
            await decision
            await pending
    assert [f['activity'] for f in frames if f.get('activity')] == ['asking', 'running']


async def test_w6_non_user_stop_still_wakes(builder, monkeypatch):
    h = builder
    parked, _, _ = await park_write(h)
    async def lease_lost(*args):
        return dict(status='stopped', error={'code':'task_stopped'})
    monkeypatch.setattr(h.service, 'worker_for_task', lease_lost)
    await h.service.approve(h.owner, dict(approval_id=parked['approval_id'],
                                         decision='allow_once', request_key='allow'))
    await parking.sweep(h.pg, 'lane')
    event, = await wake_events(h.pg, h.conversation_id)
    assert event['source_id'] == parked['approval_id']
