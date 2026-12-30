"""The protected copies of Git history and secret files, and going back with or without other people's files."""
import asyncio
import json
import os
import subprocess
import uuid

import pytest

from core.builder import private_copies, undo
from core.builder.private_copies import Private
from core.execution.models import ExecutionError
from test_c1_losses import h, lists, mode, tool  # noqa: F401
from test_c2_changes import fresh, get, press, record, text  # noqa: F401
from test_o1_parked_waits import builder, fast_live_wait, mock_redis, pg  # noqa: F401

SECRET = 'TOKEN=do-not-show-this'


def git(h, *args):
    return subprocess.run(['git', '-c', 'user.name=x', '-c', 'user.email=x@x', *args], cwd=h.root, capture_output=True, text=True, check=True).stdout.strip()


def repo(h):
    git(h, 'init', '-q', '-b', 'main')
    (h.root / 'a.txt').write_text('a\n')
    git(h, 'add', 'a.txt')
    git(h, 'commit', '-qm', 'first')
    (h.root / '.env').write_text(SECRET + '\n')
    return git(h, 'rev-parse', 'HEAD')


COMMIT = 'echo b >> a.txt; git -c user.name=b -c user.email=b@b commit -qam second'


async def test_undo_takes_a_commit_and_a_secret_file_back(h):
    await mode(h, 'yolo')
    first = repo(h)
    await tool(h, 'shell_run', command=COMMIT + '; echo TOKEN=new > .env; echo X=1 > .env.local')
    second = git(h, 'rev-parse', 'HEAD')
    assert second != first
    [reply] = await record(h)
    assert reply['line'] == '1 file changed' and reply['notes'] == ['Git history and secret files go back too, if nobody changed them since.']
    done = await press(h, reply['undo'])
    assert 'The Git history is back as it was.' in done['result']['detail']
    assert git(h, 'rev-parse', 'HEAD') == first and git(h, 'status', '--porcelain') == '?? .env' and git(h, 'fsck') == ''
    assert text(h, '.env') == SECRET + '\n' and text(h, '.env.local') is None and text(h, 'a.txt') == 'a\n'
    [reply] = await record(h)
    await press(h, reply['back'])
    assert git(h, 'rev-parse', 'HEAD') == second and git(h, 'log', '--format=%s') == 'second\nfirst' and git(h, 'fsck') == ''
    assert text(h, '.env') == 'TOKEN=new\n' and text(h, '.env.local') == 'X=1\n' and text(h, 'a.txt') == 'a\nb\n'


async def test_a_thrown_away_history_comes_back(h):
    await mode(h, 'yolo')
    first = repo(h)
    git(h, 'branch', 'other')
    await tool(h, 'shell_run', command='rm -rf .git .env')
    [reply] = await record(h)
    assert reply['line'] == 'The Git history or a secret file changed' and reply['count'] == 0 and reply['undo']
    await press(h, reply['undo'])
    assert git(h, 'rev-parse', 'other') == first and git(h, 'fsck') == '' and git(h, 'status', '--porcelain') == '?? .env' and text(h, '.env') == SECRET + '\n'
    [reply] = await record(h)
    assert reply['state'] == 'undone' and reply['line'].endswith(', taken back')


async def test_a_history_that_a_command_began_goes_away_whole_and_comes_back(h):
    await mode(h, 'yolo')
    (h.root / 'a.txt').write_text('a\n')
    await tool(h, 'shell_run', command='git init -q -b main . && git add -A && git -c user.name=b -c user.email=b@b commit -qm first')
    [reply] = await record(h)
    await press(h, reply['undo'])
    assert sorted(p.name for p in h.root.iterdir()) == ['a.txt'], 'Not even the empty folders stay.'
    [reply] = await record(h)
    await press(h, reply['back'])
    assert git(h, 'log', '--format=%s') == 'first' and git(h, 'status', '--porcelain') == ''


async def test_a_lock_that_a_cut_off_git_left_does_not_hold_the_history(h):
    await mode(h, 'yolo')
    await tool(h, 'shell_run', command='git init -q -b main . && echo a > a.txt && git add -A && git -c user.name=b -c user.email=b@b commit -qm first; : > .git/gc.log.lock')
    [reply] = await record(h)
    result = await press(h, reply['undo'])
    assert not (h.root / '.git').exists() and 'The Git history is back as it was.' in result['result']['detail']
    [reply] = await record(h)
    await press(h, reply['back'])
    assert git(h, 'log', '--format=%s') == 'first' and not (h.root / '.git/gc.log.lock').exists()


async def test_somebody_commits_in_the_moment_of_undo(h, monkeypatch):
    """Whole or not at all: never half of the old history and half of the new one."""
    import core.worker.client as client
    await mode(h, 'yolo')
    repo(h)
    await tool(h, 'shell_run', command=COMMIT + '; git tag mark; git branch other')
    [reply] = await record(h)
    worker, came = client.execute_async, []

    async def slow(profile, **kw):
        operations = json.loads(kw['input'])['args'].get('operations', ())
        if any(op.get('private') for op in operations) and not came:
            came.append(1)
            (h.root / 'theirs.txt').write_text('t')
            git(h, 'add', 'theirs.txt')
            git(h, 'commit', '-qm', 'theirs')
        return await worker(profile, **kw)
    monkeypatch.setattr(client, 'execute_async', slow)
    result = await press(h, reply['undo'])
    assert came and 'The Git history is not touched: it changed since.' in result['result']['detail'], result
    assert git(h, 'log', '--format=%s').split() == ['theirs', 'second', 'first'] and git(h, 'tag') == 'mark' and 'other' in git(h, 'branch')
    assert not list(h.root.rglob('.bob-restore-*'))  # Git took such a file in refs for a broken branch.
    git(h, 'fsck', '--strict')


async def test_a_later_commit_of_the_person_stays(h):
    await mode(h, 'yolo')
    repo(h)
    await tool(h, 'shell_run', command=COMMIT)
    (h.root / 'mine.txt').write_text('mine\n')
    git(h, 'add', 'mine.txt')
    git(h, 'commit', '-qm', 'mine')
    mine = git(h, 'rev-parse', 'HEAD')
    [reply] = await record(h)
    done = await press(h, reply['undo'])
    assert git(h, 'rev-parse', 'HEAD') == mine and 'The Git history is not touched: it changed since.' in done['result']['detail'] and text(h, 'a.txt') == 'a\n'


async def test_a_look_at_the_state_is_no_change(h):
    await mode(h, 'yolo')
    first = repo(h)
    await tool(h, 'shell_run', command=COMMIT)
    os.utime(h.root / 'a.txt')
    git(h, 'status')  # Writes the index again.
    [reply] = await record(h)
    await press(h, reply['undo'])
    assert git(h, 'rev-parse', 'HEAD') == first and git(h, 'status', '--porcelain') == '?? .env'


async def test_a_secret_is_never_shown(h, caplog):
    await mode(h, 'yolo')
    repo(h)
    await tool(h, 'shell_run', command='echo TOKEN=second-secret > .env; echo K=3 > .env.production; echo x > x.txt')
    [reply] = await record(h)
    await press(h, reply['undo'])
    rows = [dict(r) for r in await h.pg.fetch('SELECT payload,result,detail FROM builder_approvals')]
    commands = [r for r in rows if 'second-secret' in json.dumps(r['payload'])]
    assert len(commands) == 1  # The command that the model itself wrote, nothing else.
    record_said = json.dumps([await record(h), await get(h, 'change-' + reply['id']), *(r['result'] for r in rows if 'going back' not in (r['result'] or '').lower())])
    said = record_said + caplog.text + json.dumps([r['result'] for r in rows])
    assert 'do-not-show-this' not in said and 'second-secret' not in said and '.env' not in record_said + caplog.text
    place = Private.project('lane', 'owner', h.project).directory
    assert place.parent.stat().st_mode & 0o077 == 0 and not place.is_relative_to(h.root)


async def test_a_history_over_the_limit_has_no_way_back_and_says_so(h, monkeypatch):
    await mode(h, 'approve')
    repo(h)
    monkeypatch.setattr(private_copies, 'LIMIT', 1000)
    result = await tool(h, 'shell_run', command=COMMIT)
    card = await get(h, result['approval_id'])
    assert 'No way back for git here.' in card['display']['lines'][0]
    from test_c1_losses import answer
    await answer(h, result['approval_id'])
    [reply] = await record(h)
    assert reply['notes'] == ['No way back for git here.']
    second = git(h, 'rev-parse', 'HEAD')
    done = await press(h, reply['undo'])
    assert git(h, 'rev-parse', 'HEAD') == second and text(h, 'a.txt') == 'a\n' and 'No way back for git here.' in done['result']['detail']


async def test_unchanged_history_is_not_copied_again(h, monkeypatch):
    await mode(h, 'yolo')
    repo(h)
    (h.root / '.git/big').write_bytes(b'x' * 3_000_000)
    old = 1_700_000_000
    await tool(h, 'shell_run', command='echo 1 > 1.txt')
    place = Private.project('lane', 'owner', h.project).directory
    assert len(list((place / 'copies').iterdir())) == 2  # .git and .env
    files = {p.name: p.stat().st_ino for p in (place / 'files').iterdir()}
    await tool(h, 'shell_run', command='echo 2 > 2.txt')
    assert files.keys() == {p.name for p in (place / 'files').iterdir()} and old


async def test_copies_are_cleared_with_the_steps_that_need_them(h):
    from core.builder.retention import sweep
    await mode(h, 'yolo')
    first = repo(h)
    await tool(h, 'shell_run', command=COMMIT)
    place = Private.project('lane', 'owner', h.project).directory
    for path in (*(place / 'copies').iterdir(), *(place / 'files').iterdir()):
        os.utime(path, (1, 1))
    lonely = place / 'copies' / ('0' * 64)
    lonely.write_text('{"files":{},"folders":[]}')
    os.utime(lonely, (1, 1))
    await sweep(h.pg, 'lane')
    assert not lonely.exists()
    [reply] = await record(h)
    await press(h, reply['undo'])
    assert git(h, 'rev-parse', 'HEAD') == first and git(h, 'fsck') == ''
    await h.pg.execute("DELETE FROM builder_checkpoints")
    await h.pg.execute("UPDATE projects SET is_archived=TRUE,updated_at=now()-interval '31 days'")
    await sweep(h.pg, 'lane')
    assert not place.exists()


async def test_no_path_leads_out_of_the_project_or_into_tool_folders(h):
    from core.builder.version_paths import private_parts
    from core.portal_resources import ResourceError
    for path in ('a/../.git/config', '.git/../x', '/.git', '.config/../../x', '.git//x', '', 'node_modules/.x/y', 'venv/.env', 'a\nb/.env'):
        with pytest.raises((ExecutionError, ResourceError)):
            private_parts(path)
    for path in ('sub/.git/refs/heads/main', 'app/.env.local', '.vscode/settings.json', 'server.key', 'secrets/a.txt', 'film.mp4'):
        assert private_parts(path)


# ------------------------------------------------- going back over several replies

async def foreign(h):
    """Bob writes two files in reply one, the person changes one and makes another, Bob writes on in reply two."""
    (h.root / 'a.txt').write_text('a\n')
    (h.root / 'mine.txt').write_text('old\n')
    await tool(h, 'fs_write', path='b.txt', content='b\n', turn='one')
    await tool(h, 'fs_edit', path='a.txt', old='a', new='A', turn='one')
    (h.root / 'mine.txt').write_text('new words of mine\n')
    (h.root / 'logo.txt').write_text('mine too\n')
    await tool(h, 'fs_write', path='c.txt', content='c\n', turn='two')


async def test_go_back_to_before_a_reply(h):
    await mode(h, 'auto')
    await foreign(h)
    two, one = await record(h)
    assert one['before'] == 'before-' + one['id']
    asked = await get(h, one['before'])
    assert asked['kind'] == 'before' and set(asked['names']) >= {'mine.txt', 'logo.txt'} and asked['count'] == len(asked['names']) and asked['display']['title']
    done = await press(h, one['before'])
    assert done['execution_state'] == 'completed' and done['result']['detail'].startswith('Restored')
    assert (text(h, 'a.txt'), text(h, 'mine.txt'), text(h, 'b.txt'), text(h, 'c.txt'), text(h, 'logo.txt')) == ('a\n', 'old\n', None, None, None)
    back, two, one = await record(h)
    # Both replies are taken back by it, and going back is itself on record.
    assert one['state'] == two['state'] == 'undone' and back['line'].endswith('changed') and back['undo']
    await press(h, back['undo'])
    assert (text(h, 'a.txt'), text(h, 'mine.txt'), text(h, 'b.txt'), text(h, 'c.txt'), text(h, 'logo.txt')) == ('A\n', 'new words of mine\n', 'b\n', 'c\n', 'mine too\n')
    back, two, one = await record(h)
    assert one['state'] == two['state'] == 'changed' and back['state'] == 'undone'
    await press(h, one['undo'])
    assert (text(h, 'a.txt'), text(h, 'b.txt'), text(h, 'c.txt')) == ('a\n', None, 'c\n')


async def versions(h):
    items = (await h.service.tool(h.auth, h.conversation, 'checkpoint_list', {}))['items']
    return {i['turn_id']: i['checkpoint_id'] for i in items}


async def test_go_back_but_keep_my_files(h):
    await mode(h, 'auto')
    await foreign(h)
    card = await tool(h, 'checkpoint_restore', checkpoint_id=(await versions(h))['one'], turn='three')
    detail = (await get(h, card['approval_id']))['detail']['restore']
    keep = detail['keep']
    assert keep['id'] == 'keep-' + card['approval_id'] and keep['label'] == 'Go back, keep my files' and keep['count'] == len(keep['names']) == 2
    asked = await get(h, keep['id'])
    assert asked['display']['title'] and 'mine.txt' in asked['display']['lines'][0]
    key = uuid.uuid4().hex
    done = await press(h, keep['id'], key)
    assert done['execution_state'] == 'completed' and done['result']['detail'] == 'Restored 3 items. 2 files stay as they are: logo.txt, mine.txt.'
    assert (text(h, 'a.txt'), text(h, 'mine.txt'), text(h, 'b.txt'), text(h, 'c.txt'), text(h, 'logo.txt')) == ('a\n', 'new words of mine\n', None, None, 'mine too\n')
    assert (await press(h, keep['id'], key))['result']['detail'] == done['result']['detail']
    assert (await get(h, card['approval_id']))['state'] == 'allowed'


async def test_keep_is_refused_when_a_file_changed_since_the_card(h):
    await mode(h, 'auto')
    await foreign(h)
    card = await tool(h, 'checkpoint_restore', checkpoint_id=(await versions(h))['one'], turn='three')
    (h.root / 'b.txt').unlink()
    done = await press(h, 'keep-' + card['approval_id'])
    assert done['execution_state'] == 'failed' and 'changed since the preview' in done['result']['detail'] and text(h, 'c.txt') == 'c\n'


async def test_bob_goes_back_with_keep_without_a_card(h):
    await mode(h, 'auto')
    await foreign(h)
    done = await tool(h, 'checkpoint_restore', checkpoint_id=(await versions(h))['one'], keep=True, turn='three')
    assert done['status'] == 'completed' and 'approval_id' in done and '2 files stay as they are' in done['detail']
    assert text(h, 'mine.txt') == 'new words of mine\n' and text(h, 'a.txt') == 'a\n' and text(h, 'b.txt') is None


async def test_a_folder_with_my_file_in_it_stays(h):
    await mode(h, 'auto')
    await tool(h, 'fs_write', path='new/b.txt', content='b\n', turn='one')
    (h.root / 'new/mine.txt').write_text('mine\n')
    done = await tool(h, 'checkpoint_restore', checkpoint_id=(await versions(h))['one'], keep=True, turn='two')
    assert done['status'] == 'completed' and text(h, 'new/mine.txt') == 'mine\n' and text(h, 'new/b.txt') is None


# ------------------------------------------------- folders on the PC

async def pc_step(h, reply, operation, args, result=None, state='done'):
    from core.builder.pc_changes import step_key
    task = await h.pg.fetchval('SELECT id FROM pc_tasks LIMIT 1')
    if not task:
        task = uuid.uuid4().hex
        columns = {r['column_name']: r for r in await h.pg.fetch("SELECT column_name,data_type,is_nullable,column_default FROM information_schema.columns WHERE table_name='pc_tasks' AND table_schema=current_schema()")}
        values = {'id': task, 'lane': 'lane', 'owner': 'owner', 'conversation_id': h.conversation_id}
        for name, r in columns.items():
            if name not in values and r['is_nullable'] == 'NO' and r['column_default'] is None:
                values[name] = 1 if r['data_type'] in ('bigint', 'integer', 'double precision') else '{}' if r['data_type'] == 'jsonb' else 'x'
        names = list(values)
        await h.pg.execute(f"INSERT INTO pc_tasks({','.join(names)}) VALUES({','.join('$%d' % (n + 1) for n in range(len(names)))})", *values.values())
    name = uuid.uuid4().hex
    import time
    await h.pg.execute("""INSERT INTO pc_requests(id,task_id,operation,args,args_sha256,request_key,created_at,expires_at,state,receipt)
        VALUES($1,$2,$3,$4::jsonb,'x',$5,$6,$6,$7,$8::jsonb)""", name, task, operation, json.dumps(args), step_key(reply), time.time(), state,
        json.dumps({'payload': {'result': result or {}}}))
    return name


async def test_steps_on_the_pc_are_listed_without_an_undo(h):
    edit = await pc_step(h, 'req-pc', 'pc.edit', {'path': 'C:\\site\\index.html', 'old': 'a', 'new': 'b'})
    await pc_step(h, 'req-pc', 'pc.files', {'action': 'move', 'paths': ['C:\\site\\a.png'], 'to': 'C:\\site\\img'})
    await pc_step(h, 'req-pc', 'pc.read', {'path': 'C:\\site\\index.html'})
    await pc_step(h, 'req-pc', 'pc.write', {'path': 'C:\\site\\no.txt', 'content': 'x'}, state='denied')
    await pc_step(h, 'req-two', 'pc.run', {'argv': ['x']}, {'changed': [{'path': '/home/a/x.txt', 'what': 'new'}], 'changed_total': 3})
    two, one = await record(h)
    assert one['where'] == 'pc' and one['line'] == '2 files changed on the PC' and one['undo'] is one['back'] is None and one['why_not'] == 'Undo this on the PC.'
    assert one['files'][0]['step'] == edit and one['files'][0]['path'] == 'C:\\site\\index.html' and one['files'][0]['by'] == 'bob'
    assert (one['files'][1]['path'], one['files'][1]['from'], one['files'][1]['what']) == ('C:\\site\\img\\a.png', 'C:\\site\\a.png', 'moved')
    assert two['count'] == 3 and two['more'] == 2 and two['files'][0]['by'] == 'command' and two['files'][0]['text'] == 'Changed by a command on the PC. Bob cannot undo this.'
    assert (await get(h, 'change-' + one['id']))['replies'][0]['line'] == one['line']


def test_the_key_of_a_pc_step_names_its_reply():
    from core.builder.pc_changes import reply_of, step_key
    from core.execution.models import request_key
    for reply in ('req-1', str(uuid.uuid4()), uuid.uuid4().hex, 'x' * 200):
        assert reply_of(request_key(step_key(reply))) == reply[:80]
    assert reply_of(uuid.uuid4().hex) is None and reply_of('builder:1') is None and len(step_key(None)) == 32
