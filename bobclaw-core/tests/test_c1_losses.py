"""Nothing gets lost, nothing gets stuck: what a person or Bob could lose without a word.

Real Postgres, real files, real commands through a stand-in for the isolated worker
(it runs /bin/sh and keeps the worker's output limit). Each test failed before its repair.
"""
import asyncio
from dataclasses import replace
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
from types import SimpleNamespace
import uuid

import pytest

from core.builder import service as builder_service
from core.builder.service import turn_id
from core.execution import workbench
from core.execution.models import ExecutionError, canonical
from test_o1_parked_waits import builder, fast_live_wait, mock_redis, pg  # noqa: F401


@pytest.fixture
def h(builder, monkeypatch):
    from core.worker.builder_runner import execute
    from core.builder import network_client
    import core.worker.client as client

    async def worker(profile, **kw):
        payload, limit, reason = json.loads(kw['input']), kw['output_limit'], None
        if payload['operation'] == 'shell_run':
            done = await asyncio.to_thread(subprocess.run, ['/bin/sh', '-c', payload['args']['command']],
                                           cwd=kw['cwd'], capture_output=True, timeout=60)
            out, err, code = done.stdout, done.stderr, done.returncode
            if len(out) + len(err) > limit:
                out, err, code, reason = out[:limit], b'', -9, 'output_limit'
        else:
            try:
                out, err, code = {'adapter': 'builder-command/1', 'result': execute(payload, kw['cwd'])}, b'', 0
            except Exception as exc:
                out, err, code = {'adapter': 'builder-command/1', 'error': getattr(exc, 'code', 'io_error'), 'result': {}}, b'', 1
            out = canonical(out).encode()
        return {'stdout': out, 'stderr': err, 'returncode': code, 'cleanup': 'idle_proved', 'reason': reason,
                'execution_id': uuid.uuid4().hex, 'execution_seconds': .01}

    class Network:
        def __init__(self, *a, **k):
            self.token, self.job_id, self.events, self.approvals = 'x' * 64, 'job', [], []
            self.url = 'http://bob:' + self.token + '@127.0.0.1:9'

        async def __aenter__(self): return self

        async def __aexit__(self, *a): return False

    lane = builder.root.parent.parent
    monkeypatch.setattr(client, 'configuration', lambda: {
        'workspaces': {'projects': str(lane / 'projects')}, 'run_workspace_root': str(lane / 'run-workspaces')})
    monkeypatch.setattr(client, 'execute_async', worker)
    monkeypatch.setattr(network_client, 'JobNetwork', Network)
    return builder


async def mode(h, name):
    state = await h.service.command(h.auth, 'builder.mode.get', {'conversation_id': h.conversation})
    return await h.service.command(h.owner, 'builder.mode.set', {
        'conversation_id': h.conversation, 'mode': name,
        'expected_revision': state['revision'], 'request_key': uuid.uuid4().hex,
        **({'yolo_acknowledged': True} if name == 'yolo' else {})})


async def tool(h, op, turn='turn-1', **args):
    token = turn_id.set(turn)
    try:
        return await asyncio.wait_for(h.service.tool(h.auth, h.conversation, op, args), 30)
    finally:
        turn_id.reset(token)


async def lists(h):
    return await h.service.command(h.auth, 'builder.mode.get', {'conversation_id': h.conversation})


# ------------------------------------------------- reading and running (rows 1, 3, 4, 5, 8)

async def test_a_big_file_can_be_read_by_line(h):
    (h.root / 'big.log').write_text('line\n' * 100 + 'x' * (6 * 1024 * 1024))
    result = await tool(h, 'fs_read', path='big.log', line=1, lines=3)
    assert result['content'].count('line') == 3 and result['scanned_bytes'] == builder_service.files.PREVIEW_CAP


async def test_a_zero_character_in_the_output_keeps_the_reply_alive(h):
    await mode(h, 'yolo')
    (h.root / 'a.jpg').write_text('x')
    result = await tool(h, 'shell_run', command='find . -name a.jpg -print0')
    assert result['exit_code'] == 0 and result['stdout'] == './a.jpg\\0' and not result.get('end_turn')


async def test_a_zero_character_in_the_input_is_refused_before_anything_runs(h):
    await mode(h, 'auto')
    for op, args in (('fs_write', {'path': 'a.txt', 'content': 'a\0b'}), ('shell_run', {'command': 'echo a\0b'})):
        with pytest.raises(ExecutionError) as error:
            await tool(h, op, **args)
        assert error.value.code == 'invalid_tool_arguments' and 'zero character' in error.value.detail
    assert not (h.root / 'a.txt').exists()


async def test_a_file_step_says_its_facts_once(h):
    await mode(h, 'auto')
    result = await tool(h, 'fs_write', path='a.txt', content='hello')
    assert result['bytes'] == 5 and 'stdout' not in result
    assert 'builder-command/1' not in json.dumps(result)


async def test_a_long_output_is_kept_and_the_lists_stay_short(h):
    await mode(h, 'yolo')
    result = await tool(h, 'shell_run', command='seq 1 100000; echo THE END')
    assert result['exit_code'] == 0 and result['stdout'].endswith('THE END\n') and len(result['stdout']) > 500_000
    listed = await lists(h)
    record = listed['approval_records'][0]
    assert len(json.dumps(listed)) < 50_000 and 'left out here' in record['result']['stdout']
    assert record['result']['stdout'].startswith('1\n2\n') and record['result']['stdout'].endswith('THE END\n')
    named = await h.service.command(h.auth, 'builder.approvals.get',
                                    {'conversation_id': h.conversation, 'ids': [record['approval_id']]})
    assert named['records'][0]['result'] == record['result']
    full = await h.service.command(h.auth, 'builder.approval.get', {'approval_id': record['approval_id']})
    assert full['result']['stdout'] == result['stdout']


async def test_an_endless_output_says_why_it_stopped(h):
    await mode(h, 'yolo')
    result = await tool(h, 'shell_run', command='seq 1 1000000')
    assert result['truncated'] and result['status'] == 'failed' and 'printed too much' in result['detail']


async def test_long_records_do_not_push_a_waiting_card_or_a_result_off_the_list(h):
    await mode(h, 'yolo')
    for n in range(12):
        await tool(h, 'shell_run', command=f'seq 1 20000; echo run {n}')
    await mode(h, 'approve')
    asks = [asyncio.create_task(tool(h, 'fs_write', path=f'{n}.txt', content='word\n' * 40_000)) for n in range(4)]
    await asyncio.sleep(.2)
    listed = await lists(h)
    await asyncio.gather(*asks)
    assert len(listed['approvals']) == 4 and not listed['approvals_truncated']
    commands = [r for r in listed['approval_records'] if r['kind'] == 'command']
    assert len(commands) == 12 and commands[0]['result']['stdout'].endswith('run 11\n')
    assert len(json.dumps(listed)) < 3 * 1024 * 1024


# ------------------------------------------------- the Workspace shows the project (row 60)

# ------------------------------------------------- a late answer goes on with the job

async def project(h, name='Other', folder=True):
    identifier = uuid.uuid4()
    await h.pg.execute("INSERT INTO projects(id,user_id,name) VALUES($1,'owner',$2)", identifier, name)
    if folder:
        await workbench.ensure_workspace(h.pg, h.auth, str(identifier))
    return identifier


async def answer(h, approval_id, decision='allow_once'):
    return await h.service.command(h.owner, 'builder.approve', {
        'approval_id': approval_id, 'decision': decision, 'request_key': uuid.uuid4().hex})


async def waking(h, **state):
    """The chat has woken before, as every chat that used timers or parked cards has."""
    from core.execution.wake_store import WakeScope, WakeStore
    async with h.pg.acquire() as c, c.transaction():
        await WakeStore().lock_conversation(c, WakeScope('lane', 'owner', h.conversation_id, 0))
        if state:
            await c.execute('UPDATE conversation_wake_state SET waking=$1,pause_reason=$2', state['waking'], state['reason'])


async def wakes(h):
    return [dict(r, summary=json.loads(r['summary'])) for r in await h.pg.fetch(
        'SELECT * FROM conversation_wake_events ORDER BY queued_at')]


async def test_a_late_yes_to_a_project_card_wakes_the_job_in_the_new_project(h):
    other = await project(h)
    await waking(h)
    await h.pg.execute('''INSERT INTO conversation_owner_turn_queue(lane,owner,conversation_id,request_id,credential_epoch,project_id,frame,gateway_id,caller)
        VALUES('lane','owner',$1,$2,0,$3,'{}',$2,'{}')''', h.conversation_id, uuid.uuid4(), h.project)
    write = await tool(h, 'fs_write', path='old.txt', content='x')
    card = await tool(h, 'workspace_mount', project_id=str(other))
    assert write['status'] == card['status'] == 'parked'
    # Two hours later the session of the first reply is over. The card is still good.
    await h.pg.execute('UPDATE builder_modes SET session_until=$1', time.time() - 1)
    result = await answer(h, card['approval_id'])
    assert result['result']['status'] == 'completed' and 'fs_write old.txt' in result['result']['detail']
    from core.execution.parking import sweep
    await sweep(h.pg, 'lane')
    events = await wakes(h)
    assert [(e['source_id'], e['state']) for e in events] == [(card['approval_id'], 'pending')]  # Once per answer.
    state = await h.pg.fetchrow('SELECT * FROM conversation_wake_state')
    assert state['project_id'] == other and state['waking'] == 'on'
    assert await h.pg.fetchval('SELECT project_id FROM conversation_owner_turn_queue') == other
    # The gateway takes it: this is what starts the new reply.
    from core.execution.wake_store import WakeStore
    await h.pg.execute('DELETE FROM conversation_owner_turn_queue')
    await h.pg.execute("UPDATE conversation_wake_events SET queued_at=now()-interval '1 day',due_at=now()-interval '1 day'")
    await h.pg.execute("UPDATE conversation_wake_state SET available_at=now()-interval '1 day'")
    async with h.pg.acquire() as c, c.transaction():
        batch = await WakeStore().claim_ready(c, 'lane', credential_epochs={'owner': 0}, gateway_id=uuid.uuid4())
    assert batch and await h.pg.fetchval('SELECT state FROM conversation_wake_events') == 'claimed'


async def test_a_late_answer_wakes_a_chat_that_was_moved_by_hand_but_never_a_stopped_one(h):
    other = await project(h)
    await waking(h)
    for stopped in (False, True):
        card = await tool(h, 'fs_write', path=f'{stopped}.txt', content='x')
        await h.pg.execute('UPDATE conversations SET project_id=$1', other if not stopped else h.project)
        await h.pg.execute('UPDATE builder_modes SET project_id=$1', other if not stopped else h.project)
        if stopped:
            await h.pg.execute("UPDATE conversation_wake_state SET waking='off',pause_reason='manual_stop',project_id=$1", h.project)
        result = await answer(h, card['approval_id'])  # Nothing runs in another project than the one on the card.
        assert result['state'] == 'expired'
        state = await h.pg.fetchrow('SELECT * FROM conversation_wake_state')
        assert state['waking'] == ('off' if stopped else 'on')
    assert len(await wakes(h)) == 2 and not list(h.root.iterdir())


async def test_nobody_answered_means_no_wake_after_a_move(h):
    other = await project(h)
    await waking(h)
    card = await tool(h, 'fs_write', path='a.txt', content='x')
    await h.pg.execute('UPDATE conversations SET project_id=$1', other)
    await h.pg.execute('UPDATE builder_approvals SET expires_at=1')
    from core.execution.parking import sweep
    await sweep(h.pg, 'lane')
    assert card['status'] == 'parked' and await wakes(h) == []


@pytest.mark.parametrize('name', ['approve', 'yolo'])
async def test_a_reply_that_woke_by_itself_goes_on_after_it_moved_the_chat(h, name, monkeypatch):
    from core.execution import parking
    from core.tools.look import turn_origin
    monkeypatch.setattr(parking, 'live_wait', lambda: 60)
    other = await project(h)
    await waking(h)
    await mode(h, name)
    token = turn_origin.set('wake')
    try:
        result = await asyncio.wait_for(tool(h, 'workspace_mount', project_id=str(other)), 5)
    finally:
        turn_origin.reset(token)
    assert result['end_turn'] and result['status'] == ('parked' if name == 'approve' else 'completed')
    if name == 'approve':
        await answer(h, result['approval_id'])
    assert [e['source_id'] for e in await wakes(h)] == [result['approval_id']]


async def test_a_card_of_a_woken_reply_stays_open_while_the_app_looks(h, monkeypatch):
    """A woken reply has no sign-in of its own. It works in the session of the chat and does not start another one."""
    from dataclasses import replace
    from core.tools.look import turn_origin
    await waking(h)
    woken, h.auth = h.auth, replace(h.auth, scope={'may_touch': ['/family/owner/**'], 'may_not_touch': []})
    assert woken.scope == {}
    await mode(h, 'approve')
    await lists(h)
    session = await h.pg.fetchval('SELECT session_id FROM builder_modes')
    signed_in, h.auth = h.auth, woken
    token = turn_origin.set('wake')
    try:
        card = await tool(h, 'fs_write', path='late.txt', content='x')
    finally:
        turn_origin.reset(token)
        h.auth = signed_in
    assert [c['approval_id'] for c in (await lists(h))['approvals']] == [card['approval_id']]  # The app looks every second.
    assert await h.pg.fetchval('SELECT session_id FROM builder_modes') == session
    assert (await answer(h, card['approval_id']))['result']['status'] == 'completed' and (h.root / 'late.txt').exists()
    # Another sign-in with other rights still starts a session of its own.
    h.auth = replace(h.auth, scope={'may_touch': []})
    await lists(h)
    assert await h.pg.fetchval('SELECT session_id FROM builder_modes') != session


async def test_the_note_says_when_an_approved_command_ran_and_failed(h):
    card = await tool(h, 'shell_run', command='echo broken >&2; exit 3')
    await answer(h, card['approval_id'])
    note = (await wakes(h))[0]['summary']
    assert 'ran and ended with exit code 3' in note['text'] and note['result']['stderr'] == 'broken\n'


# ------------------------------------------------- opening a project

@pytest.mark.parametrize('name', ['suggest', 'auto', 'yolo'])
async def test_opening_a_project_keeps_the_mode(h, name):
    other = await project(h)
    if name == 'suggest':  # Suggest only proposes, so the card comes from before.
        waiting = asyncio.create_task(tool(h, 'workspace_mount', project_id=str(other)))
        await asyncio.sleep(.1)
        card = (await lists(h))['approvals'][0]['approval_id']
        await h.pg.execute("UPDATE builder_modes SET mode='suggest'")
        await answer(h, card)
        result = await waiting
    else:
        chosen = await mode(h, name)
        result = await tool(h, 'workspace_mount', project_id=str(other))
        if name == 'auto':
            result = (await answer(h, result['approval_id']))['result']
    now = await lists(h)
    assert result['mode'] == now['mode'] == name and now['project_id'] == str(other)
    if name == 'yolo':
        assert now['expires_at'] == chosen['expires_at']  # The two hours are not started again.


async def test_a_project_without_a_folder_gets_one_and_no_twin(h):
    bare = await project(h, 'Recipes', folder=False)
    await h.pg.execute('UPDATE conversations SET project_id=$1', bare)
    hint = await tool(h, 'fs_list')
    assert hint['tools'] == ['workspace_mount'] and str(bare) in hint['detail']
    with pytest.raises(ExecutionError) as error:
        await tool(h, 'workspace_create', name='recipes')
    assert error.value.code == 'workspace_name_taken' and str(bare) in error.value.detail
    await mode(h, 'yolo')
    result = await tool(h, 'workspace_mount', project_id=str(bare))
    assert result['status'] == 'completed' and (await tool(h, 'fs_list', path=''))['items'] == []
    assert await h.pg.fetchval("SELECT count(*) FROM projects WHERE lower(name)='recipes'") == 1


async def test_a_project_of_another_person_gets_no_folder(h):
    theirs = uuid.uuid4()
    await h.pg.execute("INSERT INTO projects(id,user_id,name) VALUES($1,'someone','Theirs')", theirs)
    with pytest.raises(ExecutionError) as error:
        await tool(h, 'workspace_mount', project_id=str(theirs))
    assert error.value.code == 'project_not_found'


# ------------------------------------------------- a long job keeps its session (row 11)

async def test_every_step_keeps_the_session_open_up_to_the_end_of_the_permit(h):
    from core.execution.chat_context import current
    await mode(h, 'yolo')
    soon = time.time() + 5
    await h.pg.execute('UPDATE builder_modes SET session_until=$1', soon)
    context = {'conversation_id': h.conversation, 'exp': time.time() + 14400}
    token = current.set(context)
    try:
        await tool(h, 'fs_list', path='')
        row = await h.pg.fetchrow('SELECT * FROM builder_modes')
        assert 7100 < row['session_until'] - time.time() <= 7200
        before = row['expires_at']
        await h.pg.execute('UPDATE builder_modes SET session_until=$1', soon)
        context['exp'] = time.time() + 600
        await tool(h, 'fs_list', path='')
        row = await h.pg.fetchrow('SELECT * FROM builder_modes')
        assert row['session_until'] == context['exp'] and row['expires_at'] == before
        # What was ended stays ended: the next step gets a new session, without Yolo.
        await h.pg.execute('UPDATE builder_modes SET session_until=0')
        await tool(h, 'fs_list', path='')
        fresh = await h.pg.fetchrow('SELECT * FROM builder_modes')
        assert fresh['session_id'] != row['session_id'] and fresh['mode'] == 'auto'
    finally:
        current.reset(token)
    # Looking at the chat is not work.
    await h.pg.execute('UPDATE builder_modes SET session_until=$1', soon + 60)
    await lists(h)
    assert await h.pg.fetchval('SELECT session_until FROM builder_modes') == soon + 60


# ------------------------------------------------- going back asks before it takes other people's work

async def go_back(h, turn, index=-1):
    versions = (await tool(h, 'checkpoint_list'))['items']
    return await tool(h, 'checkpoint_restore', turn, checkpoint_id=versions[index]['checkpoint_id'])


async def test_going_back_over_own_work_does_not_ask(h):
    await mode(h, 'auto')
    (h.root / 'x.py').write_text('a = 1\n')
    (h.root / 'b.txt').write_text('left alone\n')
    await tool(h, 'fs_edit', path='x.py', old='a = 1', new='a = 2')
    await tool(h, 'fs_write', path='new.py', content='one\n')
    await tool(h, 'fs_edit', path='new.py', old='one', new='two')
    result = await go_back(h, 'turn-2')
    assert result['status'] == 'completed' and (h.root / 'x.py').read_text() == 'a = 1\n'
    assert not (h.root / 'new.py').exists() and 'not made in that reply' not in result['detail']
    result = await go_back(h, 'turn-3', 0)  # And forward again: the going back was Bob's own step too.
    assert result['status'] == 'completed' and (h.root / 'new.py').read_text() == 'two\n' and 'somebody' not in result['detail']


async def test_going_back_asks_and_names_what_others_made(h):
    await mode(h, 'auto')
    (h.root / 'notes.txt').write_text('old\n')
    (h.root / 'x.py').write_text('a = 1\nb = 1\n')
    await tool(h, 'fs_edit', path='x.py', old='a = 1', new='a = 2')
    (h.root / 'mine.txt').write_text('typed by the person')
    (h.root / 'notes.txt').write_text('changed by the person\n')
    (h.root / 'x.py').write_text('a = 2\nb = 7\n')
    await tool(h, 'fs_edit', path='x.py', old='a = 2', new='a = 3')  # The same reply, on top of the person's line.
    for n in range(7):
        await tool(h, 'fs_write', 'turn-2', path=f'later{n}.txt', content='another reply')
    result = await go_back(h, 'turn-3')
    assert result['status'] == 'parked' and (h.root / 'mine.txt').exists()
    card = (await lists(h))['approvals'][0]
    foreign = card['detail']['restore']
    assert foreign['foreign_count'] == 10 and foreign['foreign'][-1] == 'mine.txt'
    line = card['display']['lines'][1]
    assert line.startswith('Not made in that reply') and 'later0.txt' in line and line.endswith('mine.txt and 2 more')
    await answer(h, result['approval_id'])
    assert not (h.root / 'mine.txt').exists() and (h.root / 'notes.txt').read_text() == 'old\n'


async def test_yolo_does_not_ask_but_says_it_and_can_be_taken_back(h):
    await mode(h, 'yolo')
    await tool(h, 'fs_write', path='x.py', content='a')
    (h.root / 'mine.txt').write_text('typed by the person')
    result = await go_back(h, 'turn-2')
    assert result['status'] == 'completed' and not (h.root / 'mine.txt').exists()
    assert 'not made in that reply' in result['detail'] and 'mine.txt' in result['detail']
    await tool(h, 'checkpoint_restore', 'turn-3', checkpoint_id=result['rollback_checkpoint_id'])
    assert (h.root / 'mine.txt').read_text() == 'typed by the person'


async def test_what_a_command_of_the_reply_made_is_its_own_work(h):
    await mode(h, 'yolo')
    await tool(h, 'shell_run', command='echo built > out.txt; echo built > touched.txt; sleep .1')
    await asyncio.sleep(.1)
    (h.root / 'touched.txt').write_text('then the person')
    await mode(h, 'auto')
    result = await go_back(h, 'turn-2')
    assert result['status'] == 'parked'
    assert (await lists(h))['approvals'][0]['detail']['restore']['foreign'] == ['touched.txt']


async def test_a_file_that_changed_while_a_command_ran_is_named_when_it_goes(h):
    """Nobody can tell whose it is. So going back does not ask, but it does not keep quiet either."""
    await mode(h, 'auto')
    await tool(h, 'fs_write', path='x.py', content='a')
    await mode(h, 'yolo')
    command = asyncio.create_task(tool(h, 'shell_run', command='sleep .6'))
    await asyncio.sleep(.3)
    (h.root / 'person.txt').write_text('my own words')
    await command
    await mode(h, 'auto')
    result = await go_back(h, 'turn-2')
    assert result['status'] == 'completed' and not (h.root / 'person.txt').exists()
    assert 'changed while a command' in result['detail'] and 'person.txt' in result['detail'] and 'x.py' not in result['detail']
    await tool(h, 'checkpoint_restore', 'turn-3', checkpoint_id=result['rollback_checkpoint_id'])
    assert (h.root / 'person.txt').read_text() == 'my own words'


# ------------------------------------------------- nobody's lines are written over unseen (row 31)

async def test_a_stop_right_after_an_edit_does_not_leave_the_project_blocked(h, monkeypatch):
    await mode(h, 'auto')
    read, reading = builder_service.files.read, threading.Event()

    def slow(root, path, *args, **kw):
        found = read(root, path, *args, **kw)
        if found[0] == b'new':
            reading.set()
            time.sleep(.3)
        return found
    monkeypatch.setattr(builder_service.files, 'read', slow)
    step = asyncio.create_task(tool(h, 'fs_write', path='a.txt', content='new'))
    assert await asyncio.to_thread(reading.wait, 10)
    step.cancel()
    with pytest.raises(asyncio.CancelledError):
        await step
    assert (h.root / 'a.txt').read_text() == 'new'
    assert await h.service.pool.fetchval('SELECT execution_state FROM builder_approvals') == 'completed'


@pytest.mark.parametrize('op', ['fs_write', 'fs_edit'])
async def test_a_file_that_changed_since_bob_read_it_is_refused_once_with_the_changed_lines(h, op):
    await mode(h, 'yolo')
    path = h.root / 'q.py'
    path.write_text('one\ntwo\n')
    await tool(h, 'fs_read', path='q.py', **({'line': 1, 'lines': 5} if op == 'fs_edit' else {}))
    change = {'content': 'one\nTWO\n'} if op == 'fs_write' else {'old': 'two', 'new': 'TWO'}
    path.write_text('one\ntwo\nfrom the person\n')
    result = await tool(h, op, 'turn-2', path='q.py', **change)
    assert result['status'] == 'refused' and result['error']['code'] == 'file_changed'
    assert '+from the person' in result['changed'] and path.read_text() == 'one\ntwo\nfrom the person\n'
    result = await tool(h, op, 'turn-2', path='q.py', **change)
    assert result['status'] == 'completed' and 'TWO' in path.read_text()
    path.write_text('one\nTWO\nand again\n')  # His own write counts as read, a new change is told again.
    result = await tool(h, op, 'turn-2', path='q.py', content='x') if op == 'fs_write' else await tool(
        h, op, 'turn-2', path='q.py', old='text that is gone', new='x')
    assert result['error']['code'] == 'file_changed' and '+and again' in result['changed']


@pytest.mark.parametrize('op', ['fs_write', 'fs_edit'])
async def test_a_line_written_right_after_bobs_own_change_is_not_taken_as_read(h, monkeypatch, op):
    await mode(h, 'yolo')
    path, real = h.root / 'q.py', h.service.worker_for_task
    path.write_text('one\n')
    await tool(h, 'fs_read', path='q.py')

    async def then_a_person(auth, root, operation, args, row):
        result = await real(auth, root, operation, args, row)
        with path.open('a') as file:
            file.write('from the person\n')
        return result
    monkeypatch.setattr(h.service, 'worker_for_task', then_a_person)
    change = {'content': 'two\n'} if op == 'fs_write' else {'old': 'one', 'new': 'two'}
    assert (await tool(h, op, path='q.py', **change))['status'] == 'completed'
    monkeypatch.setattr(h.service, 'worker_for_task', real)
    result = await tool(h, 'fs_write', path='q.py', content='two\nthree\n')
    assert result['status'] == 'refused' and path.read_text() == 'two\nfrom the person\n'
    await tool(h, 'fs_read', path='q.py')
    assert (await tool(h, 'fs_write', path='q.py', content='two\nfrom the person\nthree\n'))['status'] == 'completed'


@pytest.mark.parametrize('op', ['fs_write', 'fs_edit'])
async def test_a_line_written_while_bob_writes_is_not_wiped(h, monkeypatch, op):
    """The new text goes to the disk first, which can take a moment. A person can write in that moment."""
    from core.worker import builder_runner
    await mode(h, 'yolo')
    path, sync = h.root / 'q.py', os.fsync
    path.write_text('one\n')
    await tool(h, 'fs_read', path='q.py')

    def then_a_person(fd):
        sync(fd)
        if list(h.root.glob('builder-*')):  # Bob's new text, not the saving of the version before it.
            path.write_text('one\nfrom the person\n')
    monkeypatch.setattr(builder_runner.os, 'fsync', then_a_person)
    result = await tool(h, op, path='q.py', **({'content': 'two\n'} if op == 'fs_write' else {'old': 'one', 'new': 'two'}))
    monkeypatch.setattr(builder_runner.os, 'fsync', sync)
    assert result['status'] in ('failed', 'refused') and path.read_text() == 'one\nfrom the person\n'
    assert 'builder_preimage_changed' in json.dumps(result) and [p.name for p in h.root.iterdir()] == ['q.py']


async def test_a_file_bob_never_read_is_created_but_not_replaced(h):
    await mode(h, 'yolo')
    assert (await tool(h, 'fs_write', path='new.txt', content='a'))['status'] == 'completed'
    assert (await tool(h, 'fs_write', path='new.txt', content='b'))['status'] == 'completed'
    (h.root / 'empty.txt').touch()
    assert (await tool(h, 'fs_write', path='empty.txt', content='b'))['status'] == 'completed'
    (h.root / 'mine.txt').write_text('typed by the person')
    for _ in range(2):  # Not only once: he has not seen it yet.
        result = await tool(h, 'fs_write', path='mine.txt', content='b')
        assert result['status'] == 'refused' and result['error']['code'] == 'file_not_read'
    await tool(h, 'fs_read', path='mine.txt')
    assert (await tool(h, 'fs_write', path='mine.txt', content='b'))['status'] == 'completed'
    big = h.root / 'big.txt'
    big.write_text('x' * 3_000_000)  # longer than what Bob may edit, so its text is not kept
    await tool(h, 'fs_read', path='big.txt', offset=0, max_bytes=10)
    big.write_text('y' * 1000)
    result = await tool(h, 'fs_write', path='big.txt', content='b')
    assert result['error']['code'] == 'file_changed' and 'changed' not in result


# ------------------------------------------------- a failed check is told with every card of the reply (row 10)

async def test_the_records_of_a_reply_say_how_its_checks_ended(h):
    await mode(h, 'yolo')

    async def check():
        listed = await lists(h)
        assert all('reply_check' not in card for card in listed['approvals'])
        return {r['summary']: r.get('reply_check') for r in listed['approval_records']}
    await tool(h, 'fs_write', path='page.html', content='x')
    assert await check() == {'fs_write': None}
    await tool(h, 'shell_run', command='grep nothing page.html')  # Only a look: no match is not a failed check.
    assert (await check())['fs_write'] is None
    await tool(h, 'shell_run', command='cd . && test -f missing.txt | cat; test -f missing.txt')
    await tool(h, 'shell_run', command='mkdir made')
    assert (await check())['fs_write'] == 'failed'
    await tool(h, 'fs_write', path='missing.txt', content='x')
    await tool(h, 'shell_run', command='cd . && test -f missing.txt | cat; test -f missing.txt')
    assert (await check())['fs_write'] == 'passed'
    await tool(h, 'shell_run', 'turn-2', command='exit 1')
    assert (await check())['fs_write'] == 'passed'


def test_the_same_check_is_known_again():
    from core.builder.policy import check_key
    assert check_key('npm test') == check_key('cd app && npm test 2>&1 | tail -20') == 'npm test'
    assert check_key('python -m pytest tests/a.py') == check_key('python -m pytest -q')
    assert check_key('npm test') != check_key('npm run build') and check_key('ls -la') is None
    assert check_key('for f in *; do $f; done') == 'for f in *; do $f; done'
    # The workshop has both names, and models use one after the other.
    assert check_key('pytest -q') == check_key('python -m pytest -q') == check_key('uv run pytest tests/a.py') == 'pytest'
    assert check_key('npx tsc --noEmit') == check_key('tsc -p .') == 'tsc'
    # A program that runs other things says nothing by its own name: a clean-up does not repair a test.
    for one, other in (('make test', 'make clean'), ('npx tsc', 'npx eslint'), ('python a.py', 'python b.py'), ('node a.js', 'node b.js')):
        assert check_key(one) != check_key(other)
    assert check_key('make test') == check_key('make test | tail -5')


async def test_a_waiting_card_reads_the_same_in_the_list_and_alone(h):
    """The app compares the two before it sends an answer. Any difference throws the first press away."""
    await mode(h, 'yolo')
    await tool(h, 'shell_run', command='test -f missing.txt; true')  # A command of this reply has ended.
    await tool(h, 'fs_write', path='old.txt', content='x')
    await mode(h, 'approve')
    # The small ones first: the list has the oldest cards, and the writes are more than one list may hold.
    for steps in ([('shell_run', {'command': 'mkdir made'}), ('fs_delete', {'path': 'old.txt'})],
                  [('fs_write', {'path': f'{n}.txt', 'content': 'word\n' * 40_000}) for n in range(9)]):
        await asyncio.gather(*(tool(h, op, **args) for op, args in steps))
    listed = await lists(h)
    waiting = [r for r in listed['approval_records'] if r['state'] == 'pending']
    named = (await h.service.command(h.auth, 'builder.approvals.get', {
        'conversation_id': h.conversation, 'ids': [r['approval_id'] for r in waiting][-3:]}))['records']
    alone = {r['approval_id']: await h.service.command(h.auth, 'builder.approval.get', {'approval_id': r['approval_id']}) for r in waiting}
    assert {r['summary'] for r in waiting} == {'shell_run', 'fs_delete', 'fs_write'}
    assert [r['approval_id'] for r in waiting] == [c['approval_id'] for c in listed['approvals']]
    assert listed['approvals_truncated'] and len(waiting) > 6 and len(json.dumps(listed)) < 6 * 1024 * 1024  # The app's go-between carries 8 MB.
    for record in [*waiting, *named]:
        assert record == alone[record['approval_id']]
    assert [r for r in listed['approval_records'] if r['state'] == 'allowed'][0]['reply_check'] == 'passed'


async def test_a_look_at_the_mode_while_the_chat_moves_is_answered(h, monkeypatch):
    """The app asks every second. Between the two reads of one look the chat can get another project."""
    await mode(h, 'yolo')
    store, real, old = h.service.store, h.service.store.binding, []

    async def binding(*args, **kw):
        found = await real(*args, **kw)
        if not old:
            old.append(found)
            assert (await tool(h, 'workspace_create', name='Next one'))['status'] == 'completed'
        return found
    monkeypatch.setattr(store, 'binding', binding)
    seen = await store.mode(h.auth, h.conversation)
    assert seen['project_id'] != old[0][1] and seen['mode'] == 'yolo'
