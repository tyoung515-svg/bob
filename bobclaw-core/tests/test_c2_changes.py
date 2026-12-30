"""What each reply changed, Undo, "Bring it back" and the way back over several replies.

Real Postgres, real files, real versions, real commands through the stand-in for the isolated
worker. Everything goes through the two operations that the apps use: approval.get and approve.
"""
import asyncio
import json
import os
import subprocess
import time
import uuid

import pytest

from core.builder import changes, undo
from core.builder import service as builder_service
from core.builder.private_copies import Private
from core.builder.versions import Versions
from core.execution.models import ExecutionError
from dataclasses import replace
from test_c1_losses import h, lists, mode, tool  # noqa: F401
from test_o1_parked_waits import builder, fast_live_wait, mock_redis, pg  # noqa: F401

BASE = ''.join(f'line {n}\n' for n in range(1, 21))


@pytest.fixture(autouse=True)
def fresh():
    for cache in (changes.INDEXES, changes.TEXTS, changes.COUNTS, undo.ANSWERS):
        cache.clear()


async def get(h, identifier, auth=None):
    return await h.service.command(auth or h.auth, 'builder.approval.get', {'approval_id': identifier})


async def record(h):
    return (await get(h, 'changes-' + h.conversation))['replies']


async def press(h, identifier, key=None, auth=None):
    answer = await h.service.command(auth or h.owner, 'builder.approve', {
        'approval_id': identifier, 'decision': 'allow_once', 'request_key': key or uuid.uuid4().hex})
    assert answer['approval_id'] == identifier and answer['state'] == 'allowed' and answer['result_ref']
    return answer


def text(h, path):
    return (h.root / path).read_text() if (h.root / path).exists() else None


async def other_chat(h):
    chat = uuid.uuid4()
    await h.pg.execute('INSERT INTO conversations(id,user_id,project_id) VALUES($1,$2,$3)', chat, 'owner', h.project)
    from types import SimpleNamespace
    return SimpleNamespace(**{**vars(h), 'conversation': str(chat), 'conversation_id': chat})


# ------------------------------------------------- the record

async def test_a_reply_has_one_line_with_its_files_and_their_lines(h):
    await mode(h, 'auto')
    (h.root / 'budget.py').write_text(BASE)
    await tool(h, 'fs_edit', path='budget.py', old='line 5\n', new='line five\nline 5b\n')
    await tool(h, 'fs_write', path='docs/new.txt', content='hello\n')
    [reply] = await record(h)
    assert reply['line'] == '2 files changed' and reply['state'] == 'changed' and reply['reply'] == 'turn-1'
    assert (reply['count'], reply['added'], reply['removed'], reply['running'], reply['where']) == (2, 3, 1, False, 'server')
    assert reply['undo'] == 'undo-' + reply['id'] and reply['back'] is None and len(reply['id']) == 32
    assert [(f['n'], f['path'], f['what'], f['type'], f['by'], f['state'], f['added'], f['removed']) for f in reply['files']] == [
        (0, 'budget.py', 'changed', 'text', 'bob', 'changed', 2, 1), (1, 'docs/new.txt', 'new', 'text', 'bob', 'changed', 1, 0)]
    lines = await get(h, f"lines-{reply['id']}-0")
    assert lines['kind'] == 'change_lines' and lines['diff'].startswith('@@') and '-line 5\n+line five\n+line 5b\n' in lines['diff'] and not lines['cut']
    one = await get(h, 'change-' + reply['id'])
    assert one['kind'] == 'change' and one['project']['name'] == 'Fixture' and [f['now'] for f in one['replies'][0]['files']] == ['same', 'same']


async def test_a_chat_without_changes_answers_with_an_empty_list(h):
    answer = await get(h, 'changes-' + h.conversation)
    assert answer['kind'] == 'changes' and answer['schema_version'] == 1 and answer['replies'] == [] and answer['conversation_id'] == h.conversation
    for wrong in ('changes-' + str(uuid.uuid4()), 'change-' + uuid.uuid4().hex, 'undo-' + uuid.uuid4().hex, 'lines-' + uuid.uuid4().hex + '-0'):
        with pytest.raises(ExecutionError) as error:
            await get(h, wrong)
        assert error.value.status == 404


async def test_the_step_is_bound_to_the_reply_of_the_message(h):
    from core.execution import chat_records
    await mode(h, 'auto')
    token = chat_records.request_id.set('req-of-the-message')
    try:
        await tool(h, 'fs_write', path='a.txt', content='a\n')
    finally:
        chat_records.request_id.reset(token)
    [reply] = await record(h)
    assert reply['reply'] == 'req-of-the-message'
    assert 'req-of-the-message' not in json.dumps((await lists(h))['approval_records'])


async def test_what_a_reply_made_and_removed_again_is_no_change(h):
    await mode(h, 'yolo')
    await tool(h, 'fs_write', path='a.txt', content='a\n')
    await tool(h, 'shell_run', command='rm a.txt')
    assert await record(h) == []


async def test_the_revision_moves_and_the_undo_is_no_card(h):
    await mode(h, 'auto')
    first = (await lists(h))['changes']
    assert first == (await lists(h))['changes']
    await tool(h, 'fs_write', path='a.txt', content='a\n')
    state = await lists(h)
    assert state['changes'] != first
    [reply] = await record(h)
    await press(h, reply['undo'])
    after = await lists(h)
    assert after['changes'] != state['changes'] and [r['summary'] for r in after['approval_records']] == ['fs_write']


# ------------------------------------------------- Undo and Bring it back

async def test_undo_and_bring_it_back(h):
    await mode(h, 'auto')
    (h.root / 'budget.py').write_text(BASE)
    (h.root / 'old.txt').write_text('one\ntwo\n')
    (h.root / 'p.bin').write_bytes(b'\0old')
    await tool(h, 'fs_edit', path='budget.py', old='line 5\n', new='line five\n')
    await tool(h, 'fs_write', path='docs/deep/new.txt', content='hello\n')
    await tool(h, 'fs_move', path='p.bin', to='pictures/p.bin')
    await tool(h, 'fs_delete', path='old.txt')
    [reply] = await record(h)
    assert reply['line'] == '4 files changed' and [f['what'] for f in reply['files']] == ['changed', 'new', 'moved', 'deleted']
    assert reply['files'][2]['from'] == 'p.bin' and reply['files'][2]['path'] == 'pictures/p.bin'
    done = await press(h, reply['undo'])
    assert done['execution_state'] == 'completed' and done['result']['detail'] == '4 files are back as they were.'
    assert text(h, 'budget.py') == BASE and text(h, 'old.txt') == 'one\ntwo\n' and (h.root / 'p.bin').read_bytes() == b'\0old'
    assert not (h.root / 'docs').exists() and not (h.root / 'pictures').exists()  # Also the folders that the reply made.
    [reply] = await record(h)
    assert reply['state'] == 'undone' and reply['line'] == '4 files changed, taken back' and reply['undo'] is None and reply['back'] == 'back-' + reply['id']
    assert {f['state'] for f in reply['files']} == {'undone'} and reply['files'][0]['text'] == 'Taken back.'
    done = await press(h, reply['back'])
    assert done['result']['detail'] == '4 files are changed again.'
    assert 'line five' in text(h, 'budget.py') and text(h, 'docs/deep/new.txt') == 'hello\n' and text(h, 'old.txt') is None
    assert (h.root / 'pictures/p.bin').read_bytes() == b'\0old' and not (h.root / 'p.bin').exists()
    [reply] = await record(h)
    assert reply['state'] == 'changed' and reply['undo'] and reply['back'] is None
    await press(h, reply['undo'])
    assert text(h, 'budget.py') == BASE and text(h, 'old.txt') == 'one\ntwo\n'


async def test_what_the_person_wrote_since_stays(h):
    await mode(h, 'auto')
    (h.root / 'other.py').write_text(BASE)
    (h.root / 'same.py').write_text(BASE)
    for name in ('other.py', 'same.py'):
        await tool(h, 'fs_edit', path=name, old='line 5\n', new='line 5 by Bob\n')
    await tool(h, 'fs_write', path='new.txt', content='from Bob\n')
    (h.root / 'other.py').write_text(text(h, 'other.py').replace('line 15', 'line 15 mine'))
    (h.root / 'same.py').write_text(text(h, 'same.py').replace('line 5 by Bob', 'line 5 by Bob and me'))
    [reply] = await record(h)
    looked = (await get(h, 'change-' + reply['id']))['replies'][0]
    seen = looked['files']
    assert [f['now'] for f in seen] == ['other_lines', 'same_lines', 'same']
    assert 'Undo leaves these as they are, because they changed since: same.py.' in looked['notes'], 'said before the press'
    assert seen[1]['text'] == 'Somebody changed the same lines since. Undo leaves this file as it is.'
    done = await press(h, reply['undo'])
    assert text(h, 'other.py') == BASE.replace('line 15', 'line 15 mine')
    assert text(h, 'same.py') == BASE.replace('line 5\n', 'line 5 by Bob and me\n') and text(h, 'new.txt') is None
    assert done['result']['detail'] == ("2 files are back. In other.py only Bob's lines went back, the newer lines stay. "
                                        'same.py stays: somebody changed the same lines since.')
    assert [f['state'] for f in done['result']['files']] == ['undone', 'stays', 'undone']
    [reply] = await record(h)
    assert reply['state'] == 'partly_undone' and reply['line'] == '3 files changed, 2 taken back' and reply['undo'] and reply['back']
    await press(h, reply['back'])
    assert text(h, 'other.py') == BASE.replace('line 5\n', 'line 5 by Bob\n').replace('line 15', 'line 15 mine') and text(h, 'new.txt') == 'from Bob\n'


async def test_a_line_written_between_two_steps_is_not_lost(h):
    await mode(h, 'auto')
    (h.root / 'a.py').write_text(BASE)
    await tool(h, 'fs_edit', path='a.py', old='line 5\n', new='line 5 by Bob\n')
    (h.root / 'a.py').write_text(text(h, 'a.py').replace('line 10\n', 'line 10 mine\n'))
    await tool(h, 'fs_read', path='a.py')
    await tool(h, 'fs_edit', path='a.py', old='line 15\n', new='line 15 by Bob\n')
    [reply] = await record(h)
    assert reply['notes'] == ['a.py was also written by somebody else in between.'] and (reply['added'], reply['removed']) == (2, 2)
    await press(h, reply['undo'])
    assert text(h, 'a.py') == BASE.replace('line 10\n', 'line 10 mine\n')


async def test_a_later_reply_in_the_same_lines_goes_first(h):
    await mode(h, 'auto')
    (h.root / 'a.py').write_text(BASE)
    await tool(h, 'fs_edit', path='a.py', old='line 5\n', new='line 5 by one\n', turn='one')
    await tool(h, 'fs_edit', path='a.py', old='line 5 by one\n', new='line 5 by one and two\n', turn='two')
    two, one = await record(h)
    assert (await get(h, 'change-' + one['id']))['replies'][0]['files'][0]['now'] == 'later_reply'
    done = await press(h, one['undo'])
    assert done['execution_state'] == 'completed' and done['result']['detail'] == 'Nothing was taken back. a.py stays: a later reply changed the same lines.'
    assert (await record(h))[1]['files'][0]['state'] == 'stays'
    await press(h, two['undo'])
    await press(h, one['undo'])
    assert text(h, 'a.py') == BASE


async def test_one_file_of_a_reply(h):
    await mode(h, 'auto')
    for name in 'abc':
        await tool(h, 'fs_write', path=f'in/{name}.txt', content=name)
    [reply] = await record(h)
    done = await press(h, reply['undo'] + '-1')
    assert (text(h, 'in/a.txt'), text(h, 'in/b.txt'), text(h, 'in/c.txt')) == ('a', None, 'c') and done['result']['detail'] == 'in/b.txt is gone again, as it was before this reply.'
    [reply] = await record(h)
    assert reply['line'] == '3 files changed, 1 taken back' and [f['state'] for f in reply['files']] == ['changed', 'undone', 'changed']
    await press(h, reply['back'] + '-1')
    assert text(h, 'in/b.txt') == 'b'


async def test_a_program_stays_a_program(h):
    await mode(h, 'yolo')
    (h.root / 'run.sh').write_text('#!/bin/sh\necho 1\n')
    os.chmod(h.root / 'run.sh', 0o770)
    await tool(h, 'fs_edit', path='run.sh', old='echo 1', new='echo 2')
    await tool(h, 'fs_write', path='b.sh', content='echo b\n', turn='two')
    await tool(h, 'shell_run', command='chmod +x b.sh', turn='three')
    three, _, one = await record(h)
    assert three['line'] == '1 file changed' and three['files'][0]['path'] == 'b.sh'
    await press(h, one['undo'])
    await press(h, three['undo'])
    assert os.access(h.root / 'run.sh', os.X_OK) and not os.access(h.root / 'b.sh', os.X_OK) and text(h, 'b.sh') == 'echo b\n'


async def test_many_files_are_listed_shortly_and_go_back_all(h):
    await mode(h, 'yolo')
    await tool(h, 'shell_run', command='mkdir p; for n in $(seq 1 600); do echo $n > p/$n.txt; done')
    [reply] = await record(h)
    assert reply['count'] == 600 and len(reply['files']) == 20 and reply['more'] == 580
    assert len((await get(h, 'change-' + reply['id']))['replies'][0]['files']) == 500
    await press(h, reply['undo'])
    assert not (h.root / 'p').exists()


# ------------------------------------------------- commands

async def test_a_command_has_a_version_before_and_after(h):
    await mode(h, 'yolo')
    (h.root / 'a.txt').write_text('a\n')
    (h.root / 'gone.txt').write_text('gone\n')
    await tool(h, 'shell_run', command='echo b >> a.txt; rm gone.txt; mkdir -p out; echo new > out/new.txt')
    [reply] = await record(h)
    assert {f['path']: (f['what'], f['by'], f['text']) for f in reply['files']} == {
        'a.txt': ('changed', 'command', 'Changed by a command.'), 'gone.txt': ('deleted', 'command', 'Changed by a command.'),
        'out/new.txt': ('new', 'command', 'Changed by a command.')}
    done = await press(h, reply['undo'])
    assert text(h, 'a.txt') == 'a\n' and text(h, 'gone.txt') == 'gone\n' and not (h.root / 'out').exists()
    assert "A command changed a.txt, gone.txt, out/new.txt. If you wrote in them at that moment, Bring it back returns it." in done['result']['detail']


async def test_a_command_that_only_looks_costs_no_version(h, monkeypatch):
    await mode(h, 'yolo')
    (h.root / 'a.txt').write_text('a\n')
    calls, capture = [], Versions.capture
    monkeypatch.setattr(Versions, 'capture', lambda self, *a: calls.append(1) or capture(self, *a))
    await tool(h, 'shell_run', command='cat a.txt | head -3')
    assert len(calls) == 1 and await record(h) == []  # The one version of the reply, as before.


async def test_a_person_writes_while_a_command_runs(h):
    await mode(h, 'yolo')
    (h.root / 'mine.txt').write_text('before\n')
    run = asyncio.create_task(tool(h, 'shell_run', command='echo start > flag; while [ ! -e go ]; do sleep .05; done; echo done > made.txt; rm flag go'))
    while not (h.root / 'flag').exists():
        await asyncio.sleep(.02)
    (h.root / 'mine.txt').write_text('written by the person\n')
    (h.root / 'go').write_text('')
    await run
    [reply] = await record(h)
    assert {f['path'] for f in reply['files']} == {'mine.txt', 'made.txt'}
    done = await press(h, reply['undo'])
    # Nobody knows who wrote it. It is named, and it can come back.
    assert 'mine.txt' in done['result']['detail'] and 'If you wrote in them at that moment, Bring it back returns it.' in done['result']['detail']
    [reply] = await record(h)
    await press(h, reply['back'])
    assert text(h, 'mine.txt') == 'written by the person\n' and text(h, 'made.txt') == 'done\n'


async def test_a_failed_and_a_stopped_command_are_on_record(h):
    await mode(h, 'yolo')
    await tool(h, 'shell_run', command='echo x > x.txt; exit 3')
    [reply] = await record(h)
    assert reply['files'][0]['path'] == 'x.txt'
    run = asyncio.create_task(tool(h, 'shell_run', command='echo y > y.txt; sleep 1', turn='two'))
    while not (h.root / 'y.txt').exists():
        await asyncio.sleep(.02)
    run.cancel()
    await asyncio.gather(run, return_exceptions=True)
    reply = (await record(h))[0]
    # The stand-in for the worker cannot prove that the command ended, so nobody claims to know its files.
    assert reply['reply'] == 'two' and reply['state'] == 'unknown' and reply['line'] == 'A step was cut off. Bob cannot say what it changed.'


# ------------------------------------------------- races and faults

async def busy(h, reply, conversation=None):
    """What the gateway writes down while a reply runs."""
    run = uuid.uuid4()
    await h.pg.execute("""INSERT INTO conversation_wake_state(lane,owner,conversation_id,credential_epoch,active_request_id,wire_request_id)
        VALUES('lane','owner',$1,1,$2,$3) ON CONFLICT(lane,owner,conversation_id) DO UPDATE SET active_request_id=$2,wire_request_id=$3""",
        conversation or h.conversation_id, run, reply)


async def test_no_undo_while_the_reply_runs(h):
    await mode(h, 'auto')
    await tool(h, 'fs_write', path='a.txt', content='a\n')
    await busy(h, 'turn-1')
    [reply] = await record(h)
    assert reply['running'] and reply['line'] == '1 file changed so far' and reply['undo'] is None and reply['why_not'] == 'Bob is still working on this reply.'
    done = await press(h, 'undo-' + reply['id'])
    assert (done['execution_state'], done['result']['status'], done['result']['error']['code']) == ('failed', 'refused', 'reply_running')
    assert text(h, 'a.txt') == 'a\n'
    await busy(h, 'another-reply')
    [reply] = await record(h)
    assert not reply['running']
    await press(h, reply['undo'])
    assert text(h, 'a.txt') is None


async def test_undo_twice(h):
    await mode(h, 'auto')
    (h.root / 'a.py').write_text(BASE)
    await tool(h, 'fs_edit', path='a.py', old='line 5\n', new='x\n')
    [reply] = await record(h)
    key = uuid.uuid4().hex
    first, second, third = await asyncio.gather(press(h, reply['undo'], key), press(h, reply['undo'], key), press(h, reply['undo']))
    assert first == second and first['result']['detail'] == 'a.py is back as it was.'
    assert third['result']['error']['code'] == 'nothing_to_undo' and third['result']['detail'] == 'This is already taken back.'
    assert await press(h, reply['undo'], key) == first and text(h, 'a.py') == BASE
    assert await h.pg.fetchval("SELECT count(*) FROM builder_approvals WHERE summary='changes_undo'") == 1
    with pytest.raises(ExecutionError) as error:
        await press(h, 'back-' + reply['id'], key)
    assert error.value.code == 'idempotency_conflict'
    await press(h, 'back-' + reply['id'])
    again = await press(h, 'back-' + reply['id'])
    assert again['result']['detail'] == 'This is already there again.'


async def test_a_cut_off_undo_is_finished_by_a_second_press(h, monkeypatch):
    await mode(h, 'yolo')
    (h.root / 'a.txt').write_text('a\n')
    (h.root / 'b.txt').write_text('b\n')
    await tool(h, 'fs_move', path='a.txt', to='moved/a.txt')
    await tool(h, 'fs_write', path='new.txt', content='new\n')
    await tool(h, 'fs_edit', path='b.txt', old='b', new='B')
    import core.worker.client as client
    worker, calls = client.execute_async, []

    async def cut(profile, **kw):
        calls.append(1)
        if len(calls) == 2:
            raise ExecutionError('worker_gone', 503)
        return await worker(profile, **kw)
    monkeypatch.setattr(client, 'execute_async', cut)
    [reply] = await record(h)
    done = await press(h, reply['undo'])
    assert done['execution_state'] == 'unknown' and done['result']['detail'] == 'Undo was cut off. Some files may be back already. Press Undo again to finish.'
    assert text(h, 'a.txt') == 'a\n' and text(h, 'moved/a.txt') == 'a\n'  # Written first, removed last: nothing is ever missing.
    [reply] = await record(h)
    assert reply['undo'] and reply['state'] == 'changed'
    done = await press(h, reply['undo'])
    assert done['execution_state'] == 'completed'
    assert (text(h, 'a.txt'), text(h, 'b.txt'), text(h, 'new.txt'), (h.root / 'moved').exists()) == ('a\n', 'b\n', None, False)
    [reply] = await record(h)
    assert reply['state'] == 'undone'
    await press(h, reply['back'])
    assert (text(h, 'a.txt'), text(h, 'b.txt'), text(h, 'new.txt'), text(h, 'moved/a.txt')) == (None, 'B\n', 'new\n', 'a\n')


async def test_undo_after_a_restart(h, monkeypatch):
    """The process ended in the middle of Undo: its row still says running and all caches are empty."""
    await mode(h, 'auto')
    (h.root / 'a.txt').write_text('a\n')
    await tool(h, 'fs_edit', path='a.txt', old='a', new='A')
    await tool(h, 'fs_write', path='new.txt', content='new\n')
    [reply] = await record(h)
    import core.worker.client as client
    worker = client.execute_async

    class Died(BaseException):
        pass

    async def dies(profile, **kw):
        await worker(profile, **kw)
        raise Died
    monkeypatch.setattr(client, 'execute_async', dies)
    monkeypatch.setattr(undo.log, 'warning', lambda *a: None)
    with pytest.raises(Died):
        await press(h, reply['undo'])
    monkeypatch.setattr(client, 'execute_async', worker)
    await h.pg.execute("UPDATE builder_approvals SET execution_state='running',result=NULL WHERE summary='changes_undo'")
    from core.builder.restore import recover_interrupted
    await recover_interrupted(h.pg, 'lane')
    row = await h.pg.fetchrow("SELECT execution_state,result FROM builder_approvals WHERE summary='changes_undo'")
    assert row['execution_state'] == 'unknown' and 'Press Undo again' in json.loads(row['result'])['detail']
    assert await h.pg.fetchval('SELECT count(*) FROM messages') == 0  # No message in the chat for a button.
    changes.INDEXES.clear(), changes.TEXTS.clear()
    await press(h, reply['undo'])
    assert (text(h, 'a.txt'), text(h, 'new.txt')) == ('a\n', None)
    [reply] = await record(h)
    await press(h, reply['back'])
    assert (text(h, 'a.txt'), text(h, 'new.txt')) == ('A\n', 'new\n')


async def test_somebody_saves_in_the_very_moment_of_undo(h, monkeypatch):
    await mode(h, 'auto')
    (h.root / 'a.txt').write_text('a\n')
    (h.root / 'b.txt').write_text('b\n')
    await tool(h, 'fs_edit', path='a.txt', old='a', new='A')
    await tool(h, 'fs_edit', path='b.txt', old='b', new='B')
    import core.worker.client as client
    worker = client.execute_async

    async def late(profile, **kw):
        (h.root / 'a.txt').write_text('saved now\n')
        return await worker(profile, **kw)
    monkeypatch.setattr(client, 'execute_async', late)
    [reply] = await record(h)
    done = await press(h, reply['undo'])
    assert text(h, 'a.txt') == 'saved now\n' and text(h, 'b.txt') == 'b\n'
    assert done['result']['detail'] == '1 file is back. a.txt stays: somebody changed it in this moment.'
    [reply] = await record(h)
    assert reply['state'] == 'partly_undone' and {f['path']: f['state'] for f in reply['files']} == {'a.txt': 'stays', 'b.txt': 'undone'}


async def test_a_full_disk(h, monkeypatch):
    await mode(h, 'yolo')
    (h.root / 'a.txt').write_text('a\n')
    await tool(h, 'fs_edit', path='a.txt', old='a', new='A')
    [reply] = await record(h)
    import core.builder.versions as versions
    usage = versions.shutil.disk_usage

    class Full:
        disk_usage = staticmethod(lambda p: usage(p)._replace(free=1000))

        def __getattr__(self, name):
            return getattr(__import__('shutil'), name)
    monkeypatch.setattr(versions, 'shutil', Full())
    done = await press(h, reply['undo'])
    assert done['result'] == {'status': 'refused', 'detail': 'There is too little free disk space to save a version. Nothing was changed.',
                              'files': [], 'error': {'code': 'no_space'}} and text(h, 'a.txt') == 'A\n'
    # A step on a full disk goes on as today, and says that there is no way back.
    await tool(h, 'fs_write', path='b.txt', content='b\n', turn='two')
    await tool(h, 'shell_run', command='echo c > c.txt', turn='three')
    three, two, _ = await record(h)
    assert two['state'] == 'nothing_kept' and two['line'] == '1 file changed. No way back for this one.' and two['undo'] is None
    assert two['files'][0]['path'] == 'b.txt' and two['files'][0]['state'] == 'not_kept'
    assert three['state'] == 'nothing_kept' and three['line'] == 'A command ran without a saved version. Bob cannot say what it changed.'
    done = await press(h, 'undo-' + two['id'])
    assert done['result']['error']['code'] == 'nothing_kept'


async def test_two_chats_in_one_project(h, monkeypatch):
    await mode(h, 'yolo')
    b = await other_chat(h)
    await mode(b, 'yolo')
    (h.root / 'a.py').write_text(BASE)
    await tool(h, 'fs_edit', path='a.py', old='line 5\n', new='line 5 by A\n')
    await tool(b, 'fs_read', path='a.py')
    await tool(b, 'fs_edit', path='a.py', old='line 15\n', new='line 15 by B\n', turn='turn-b')
    await tool(b, 'fs_write', path='b.txt', content='b\n', turn='turn-b')
    [mine], [theirs] = await record(h), await record(b)
    assert [f['path'] for f in mine['files']] == ['a.py'] and [f['path'] for f in theirs['files']] == ['a.py', 'b.txt']
    # A command of the other chat runs: the press waits for it, but not for ever.
    monkeypatch.setattr(undo, 'PATIENCE', .3)
    run = asyncio.create_task(tool(b, 'shell_run', command='sleep 1; echo x > x.txt', turn='turn-b'))
    await asyncio.sleep(.5)
    done = await press(h, mine['undo'])
    assert done['result']['error']['code'] == 'project_busy' and 'line 5 by A' in text(h, 'a.py')
    await run
    monkeypatch.setattr(undo, 'PATIENCE', 10)
    run = asyncio.create_task(tool(b, 'shell_run', command='sleep .5; echo y > y.txt', turn='turn-b'))
    await asyncio.sleep(.2)
    await press(h, mine['undo'])
    await run
    assert text(h, 'a.py') == BASE.replace('line 15\n', 'line 15 by B\n')
    [theirs] = await record(b)
    assert {f['path'] for f in theirs['files']} == {'a.py', 'b.txt', 'x.txt', 'y.txt'}
    await press(b, theirs['undo'])
    assert sorted(p.name for p in h.root.iterdir()) == ['a.py'] and text(h, 'a.py') == BASE


async def test_moved_chat_and_archived_project(h):
    await mode(h, 'auto')
    await tool(h, 'fs_write', path='a.txt', content='a\n')
    [reply] = await record(h)
    await h.pg.execute('UPDATE projects SET is_archived=TRUE WHERE id=$1', h.project)
    assert (await press(h, reply['undo']))['result']['error']['code'] == 'project_archived'
    assert (await record(h))[0]['line'] == '1 file changed'
    await h.pg.execute('UPDATE projects SET is_archived=FALSE WHERE id=$1', h.project)
    other = uuid.uuid4()
    await h.pg.execute("INSERT INTO projects(id,user_id,name) VALUES($1,'owner','Other')", other)
    await h.pg.execute('UPDATE conversations SET project_id=$2 WHERE id=$1', h.conversation_id, other)
    done = await press(h, reply['undo'])
    assert done['result']['error']['code'] == 'other_project' and done['result']['detail'] == (
        'This chat works in another project now. Open "Fixture" here, then press again.')
    assert text(h, 'a.txt') == 'a\n'


async def test_who_may_press(h):
    await mode(h, 'auto')
    await tool(h, 'fs_write', path='a.txt', content='a\n')
    [reply] = await record(h)
    with pytest.raises(ExecutionError) as error:
        await press(h, reply['undo'], auth=h.auth)  # Bob's own authority, not the person's.
    assert error.value.code == 'owner_required'
    stranger = replace(h.auth, owner='somebody')
    for name in ('changes-' + h.conversation, 'change-' + reply['id'], f"lines-{reply['id']}-0", reply['undo']):
        with pytest.raises(ExecutionError) as error:
            await get(h, name, stranger)
        assert error.value.status == 404
    phone = replace(h.owner, channel_principal='device:1')
    assert (await press(h, reply['undo'], auth=phone))['execution_state'] == 'completed'
    for decision in ('allow_session', 'deny'):
        with pytest.raises(ExecutionError) as error:
            await h.service.command(h.owner, 'builder.approve', {'approval_id': reply['undo'], 'decision': decision, 'request_key': 'k' * 20})
        assert error.value.code == 'invalid_args'


async def test_old_copies_go_after_thirty_days_but_the_last_replies_stay(h, monkeypatch):
    from core.builder.retention import sweep
    await mode(h, 'auto')
    for n in range(3):
        await tool(h, 'fs_write', path=f'{n}.txt', content=str(n), turn=f'reply-{n}')
    monkeypatch.setattr(changes, 'KEPT_REPLIES', 2)
    await h.pg.execute("UPDATE builder_approvals SET created_at=now()-interval '40 days',payload=jsonb_set(payload,'{change,at}',to_jsonb(extract(epoch FROM now())-40*86400)) WHERE turn_id<>'reply-2'")
    await h.pg.execute("UPDATE builder_approvals SET created_at=now()-interval '41 days' WHERE turn_id='reply-0'")
    await sweep(h.pg, 'lane')
    changes.INDEXES.clear(), changes.TEXTS.clear()
    two, one, old = sorted(await record(h), key=lambda r: r['reply'], reverse=True)
    assert old['state'] == 'too_old' and old['line'] == '1 file changed. The details are no longer kept (30 days).' and not old['undo'] and not old['back']
    assert (await press(h, 'undo-' + old['id']))['result']['error']['code'] == 'too_old'
    for reply in (two, one):
        assert reply['state'] == 'changed'
        await press(h, reply['undo'])
    assert (text(h, '0.txt'), text(h, '1.txt'), text(h, '2.txt')) == ('0', None, None)


async def test_damaged_copies_are_told(h):
    import shutil
    await mode(h, 'auto')
    await tool(h, 'fs_write', path='a.txt', content='a')
    [reply] = await record(h)
    store = Versions.project('lane', 'owner', h.project)
    shutil.rmtree(store.repo)
    changes.INDEXES.clear(), changes.TEXTS.clear(), undo.ANSWERS.clear()
    [reply] = await record(h)
    assert reply['state'] == 'nothing_kept' and reply['line'] == '1 file changed. The saved copies are damaged.'
    assert (await press(h, 'undo-' + reply['id']))['result']['error']['code'] == 'damaged' and text(h, 'a.txt') == 'a'
