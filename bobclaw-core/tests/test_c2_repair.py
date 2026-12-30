"""What the second review found: what a script deletes, moves and other chats, and sentences that were not true."""
import asyncio
import json
import os
import uuid

import pytest

from core.builder import private_copies
from core.execution.models import ExecutionError
from test_c1_losses import answer, h, lists, mode, tool  # noqa: F401
from test_c2_changes import fresh, get, other_chat, press, record, text  # noqa: F401
from test_c2_history import COMMIT, git, repo
from test_o1_parked_waits import builder, fast_live_wait, mock_redis, pg  # noqa: F401

HIDDEN = {'server.key': 'key\n', 'data.p12': 'p12\n', '.vscode/settings.json': '{}\n', '.eslintrc.json': '{"a":1}\n', 'secrets': 's\n',
          '.npmrc': 'token\n', '.prettierrc': 'p\n', '.dockerignore': 'd\n', 'app/.editorconfig': 'e\n'}


def put(h, files):
    for name, words in files.items():
        (h.root / name).parent.mkdir(parents=True, exist_ok=True)
        (h.root / name).write_text(words)


# ------------------------------------------------- what a script deletes

async def test_a_script_deletes_hidden_and_key_files_and_undo_brings_all_back(h):
    await mode(h, 'auto')
    put(h, {**HIDDEN, 'notes.txt': 'n\n', 'clean.sh': 'rm -rf server.key data.p12 .vscode .eslintrc.json secrets .npmrc .prettierrc .dockerignore app\necho x >> notes.txt\n'})
    with (h.root / 'film.mp4').open('wb') as film:
        film.truncate(67 * 1024 * 1024)
    result = await tool(h, 'shell_run', command='sh clean.sh; rm film.mp4')
    assert result['status'] == 'completed' and not (h.root / 'server.key').exists() and not (h.root / 'film.mp4').exists()
    [reply] = await record(h)
    named = ' '.join(reply['notes'])
    assert reply['line'] == '11 files changed' and 'server.key' in named and '.vscode' in named and 'Undo takes them back too' in named
    done = await press(h, reply['undo'])
    assert {name: text(h, name) for name in HIDDEN} == HIDDEN and (h.root / 'film.mp4').stat().st_size == 67 * 1024 * 1024
    assert 'are back as they were.' in done['result']['detail'] and 'server.key' in done['result']['detail']
    [reply] = await record(h)
    assert reply['state'] == 'undone' and reply['line'].endswith('taken back')
    await press(h, reply['back'])
    assert not any((h.root / name).exists() for name in (*HIDDEN, 'film.mp4', 'app'))


async def test_a_hidden_file_that_a_command_changed_is_on_record(h):
    await mode(h, 'auto')
    put(h, {'.eslintrc.json': '{"a":1}\n'})
    await tool(h, 'shell_run', command="sed -i 's/1/2/' .eslintrc.json")
    [reply] = await record(h)
    assert reply['line'] == '1 file changed' and reply['notes'] == ['Without their lines: .eslintrc.json. Undo takes them back too, if nobody changed them since.']
    (h.root / '.eslintrc.json').write_text('mine\n')
    done = await press(h, reply['undo'])
    assert text(h, '.eslintrc.json') == 'mine\n' and done['result']['detail'] == '.eslintrc.json is not touched: it changed since.'


async def test_what_no_copy_holds_asks_first_and_is_named(h, monkeypatch):
    await mode(h, 'auto')
    monkeypatch.setattr(private_copies, 'REST', 100)
    put(h, {'.big': 'x' * 200, 'clean.sh': 'rm .big\n', 'test_a.py': ''})
    assert (await tool(h, 'shell_run', command='cat clean.sh'))['status'] == 'completed'
    assert (await tool(h, 'shell_run', command='python3 -m pytest -q'))['status'] != 'parked'
    result = await tool(h, 'shell_run', command='sh clean.sh')
    assert result['status'] == 'parked' and (h.root / '.big').exists()
    assert 'No copy of .big is kept. If this deletes it, it is gone.' in (await get(h, result['approval_id']))['display']['lines']
    await answer(h, result['approval_id'])
    reply = (await record(h))[0]
    assert [(f['path'], f['what'], f['state']) for f in reply['files']] == [('.big', 'deleted', 'not_kept')]


async def test_what_tests_leave_behind_is_no_change(h):
    await mode(h, 'auto')
    await tool(h, 'shell_run', command='mkdir .pytest_cache .hypothesis; echo x > .pytest_cache/x; echo x > .hypothesis/x; echo x > .coverage')
    assert await record(h) == []


# ------------------------------------------------- moves

MINE = ''.join(f'mine {n}\n' for n in range(30))


@pytest.mark.parametrize('command', ['mkdir book; mv chapter.txt book/chapter.txt', "mkdir book; mv chapter.txt book/chapter.txt; sed -i 's/line 3$/LINE 3/' book/chapter.txt",
                                     'mkdir book; mv chapter.txt book/one.txt'])
@pytest.mark.parametrize('single', [False, True])
async def test_a_moved_file_stays_when_its_old_name_is_taken(h, command, single):
    await mode(h, 'auto')
    words = ''.join(f'line {n}\n' for n in range(30))
    put(h, {'chapter.txt': words})
    await tool(h, 'shell_run', command=command)
    [moved] = (h.root / 'book').iterdir()
    held = moved.read_text()
    [reply] = await record(h)
    assert [(f['what'], f['from']) for f in reply['files']] == [('moved', 'chapter.txt')] and reply['line'] == '1 file changed'
    put(h, {'chapter.txt': MINE})
    done = await press(h, reply['undo'] + ('-0' if single else ''))
    assert moved.read_text() == held and text(h, 'chapter.txt') == MINE
    assert done['result']['detail'] == f'Nothing was taken back. book/{moved.name} stays: something else has its old name now.'
    (h.root / 'chapter.txt').unlink()
    await press(h, reply['undo'])
    assert text(h, 'chapter.txt') == words and not (h.root / 'book').exists()


async def test_a_moved_key_file_stays_when_its_old_name_is_taken(h):
    await mode(h, 'auto')
    put(h, {'server.key': 'old\n', 'config.txt': 'c\n'})
    put(h, {'go.sh': 'mkdir keys; mv server.key keys/server.key; mv config.txt .config\n'})
    await tool(h, 'shell_run', command='sh go.sh')
    put(h, {'server.key': 'mine\n', 'config.txt': 'mine\n'})
    [reply] = await record(h)
    await press(h, reply['undo'])
    assert text(h, 'server.key') == 'mine\n' and text(h, 'keys/server.key') == 'old\n' and text(h, '.config') == 'c\n'


async def test_equal_files_move_each_to_its_own_name(h):
    await mode(h, 'auto')
    put(h, {f'a/{n}/x.txt': 'same\n' for n in range(5)} | {'a/0/__init__.py': '', 'a/1/__init__.py': ''})
    await tool(h, 'shell_run', command='mv a b')
    [reply] = await record(h)
    assert {f['what'] for f in reply['files']} == {'moved'} and reply['count'] == 7
    await press(h, reply['undo'])
    assert sorted(p.relative_to(h.root).as_posix() for p in h.root.rglob('*.txt')) == [f'a/{n}/x.txt' for n in range(5)] and not (h.root / 'b').exists()


# ------------------------------------------------- the chat beside this one

async def test_going_back_names_what_another_chat_changed(h):
    await mode(h, 'auto')
    put(h, {'a.txt': 'a\n'})
    await tool(h, 'fs_write', path='one.txt', content='1\n', turn='one')
    await tool(h, 'shell_run', command='echo cmd > made.txt', turn='one')
    two = await other_chat(h)
    await h.pg.execute("UPDATE conversations SET title='Chat two' WHERE id=$1", two.conversation_id)
    await mode(two, 'auto')
    await tool(two, 'fs_write', path='chat2.txt', content='2\n', turn='x')
    reply = (await record(h))[0]
    asked = await get(h, reply['before'])
    assert (asked['names'], asked['count']) == (['chat2.txt'], 1), asked
    assert 'Changed in the chat "Chat two", and that goes too: chat2.txt.' in asked['display']['lines']
    assert not any('Somebody else' in line for line in asked['display']['lines'])


async def test_a_command_of_bob_is_not_somebody_else(h):
    await mode(h, 'auto')
    put(h, {'garden.py': 'a\n'})
    await tool(h, 'shell_run', command="sed -i 's/a/b/' garden.py", turn='one')
    [reply] = await record(h)
    asked = await get(h, reply['before'])
    assert (asked['names'], asked['count']) == ([], 0) and asked['command'] == {'names': ['garden.py'], 'count': 1}
    assert asked['display']['lines'][0].startswith('Changed while a command of Bob ran: garden.py.')


# ------------------------------------------------- the person's work in git

async def test_undo_leaves_git_alone_when_the_person_staged_something(h):
    await mode(h, 'yolo')
    repo(h)
    await tool(h, 'shell_run', command=COMMIT)
    put(h, {'mine.txt': 'm\n'})
    git(h, 'add', 'mine.txt')
    [reply] = await record(h)
    done = await press(h, reply['undo'])
    assert 'The Git history is not touched: it changed since.' in done['result']['detail'] and 'A  mine.txt' in git(h, 'status', '--porcelain')


async def test_undo_leaves_a_merge_under_way(h):
    await mode(h, 'yolo')
    repo(h)
    git(h, 'branch', 'other')
    await tool(h, 'shell_run', command='echo b > b.txt; git add b.txt; git -c user.name=b -c user.email=b@b commit -qm second')
    (h.root / '.git/MERGE_HEAD').write_text(git(h, 'rev-parse', 'other') + '\n')
    [reply] = await record(h)
    done = await press(h, reply['undo'])
    assert (h.root / '.git/MERGE_HEAD').exists() and 'not touched' in done['result']['detail']


async def test_a_look_with_git_is_no_change(h):
    await mode(h, 'yolo')
    repo(h)
    os.utime(h.root / 'a.txt')
    await tool(h, 'shell_run', command='git status; true')
    assert await record(h) == []


# ------------------------------------------------- small words

async def test_the_words_for_moved_and_gone_files(h):
    await mode(h, 'auto')
    put(h, {'a.txt': 'a\n'})
    await tool(h, 'fs_read', path='a.txt', turn='one')
    await tool(h, 'fs_edit', path='a.txt', old='a', new='b', turn='one')
    await tool(h, 'fs_write', path='n.txt', content='n\n', turn='two')
    await tool(h, 'fs_move', path='a.txt', to='c.txt', turn='three')
    (h.root / 'n.txt').unlink()
    three, two, one = await record(h)
    assert (await press(h, one['undo']))['result']['detail'] == 'Nothing was taken back. a.txt stays: it was moved since.'
    assert (await press(h, two['undo']))['result']['detail'] == 'Nothing was taken back. n.txt is gone already.'
    assert (await record(h))[1]['back'] is None and text(h, 'c.txt') == 'b\n'


# ------------------------------------------------- secrets, the disk, and answers that help

ENV = 'API_TOKEN=tok_live_8812aa\nexport DB_PASSWORD="hunter2 and more"\nDATABASE_URL=postgres://bob:s3cr3tpw@db/x\nPORT=8080\nMODE=production\nPUBLIC_URL=https://example.org\n'


async def test_the_output_of_a_command_does_not_show_values_of_env_files(h):
    await mode(h, 'auto')
    put(h, {'.env': ENV, 'app.py': 'API_TOKEN = 1\n'})
    result = await tool(h, 'shell_run', command='grep -rn "" . ; cat $(ls -A | grep env); date')
    out = result['stdout']
    assert not any(value in out for value in ('tok_live_8812aa', 'hunter2', 's3cr3tpw')) and '[secret]' in out
    assert 'PORT=8080' in out and 'MODE=production' in out and 'https://example.org' in out and result['detail'] == 'A value from a .env file is shown as [secret].'
    assert 'tok_live_8812aa' not in json.dumps([dict(r) for r in await h.service.pool.fetch('SELECT result::text FROM builder_approvals')])
    assert 'detail' not in await tool(h, 'shell_run', command='cat app.py; date')


async def test_a_look_that_the_person_allowed_shows_the_file(h):
    await mode(h, 'auto')
    put(h, {'.env': ENV})
    card = await tool(h, 'shell_run', command='cat .env')
    assert card['status'] == 'parked'
    await answer(h, card['approval_id'])
    stored = await h.service.pool.fetchval('SELECT result::text FROM builder_approvals WHERE id=$1', card['approval_id'])
    assert 'tok_live_8812aa' in stored, 'Whoever allowed "cat .env" wants to see it.'


async def test_a_command_that_fills_the_disk_is_stopped(h, monkeypatch):
    from core.builder import service
    real, calls = service.shutil.disk_usage, []

    class Disk:
        @staticmethod
        def disk_usage(path):
            calls.append(path)
            return real(path)._replace(free=100 * 1024**3 if len(calls) == 1 else 1024)

    async def worker(*a):
        try:
            await asyncio.sleep(60)
        except asyncio.CancelledError as exc:
            exc.worker_cleanup, exc.worker_started, exc.execution_ids = 'idle_proved', True, ['e']
            raise
    await mode(h, 'auto')
    monkeypatch.setattr(h.service, 'worker', worker)
    monkeypatch.setattr(service, 'shutil', Disk)
    result = await asyncio.wait_for(tool(h, 'shell_run', command='fallocate -l 3G big'), 20)
    assert result['status'] == 'failed' and result['error']['code'] == 'disk_almost_full' and result['detail'].startswith('Stopped, because the disk'), result


async def test_a_command_that_wants_tmp_hears_where_it_may_write(h):
    await mode(h, 'auto')
    result = await tool(h, 'shell_run', command='echo "sh: cannot create /tmp/x: Permission denied" >&2; exit 2')
    assert result['detail'] == 'Commands cannot use /tmp. Use the folder in $TMPDIR; it ends with the command.'


async def test_deleting_a_folder_as_a_file_says_so(h):
    await mode(h, 'auto')
    put(h, {'book/one.txt': '1\n'})
    with pytest.raises(ExecutionError) as caught:
        await tool(h, 'fs_delete', path='book')
    assert caught.value.code == 'is_a_folder' and 'book is a folder' in caught.value.detail and text(h, 'book/one.txt') == '1\n'


async def test_an_undo_under_way_is_said_and_shows_no_second_button(h):
    await mode(h, 'auto')
    await tool(h, 'fs_write', path='a.txt', content='a\n')
    [reply] = await record(h)
    await press(h, reply['undo'])
    step = await h.service.pool.fetchval('SELECT id FROM builder_approvals ORDER BY created_at DESC LIMIT 1')
    await h.service.pool.execute("UPDATE builder_approvals SET execution_state='running' WHERE id=$1", step)
    [reply] = await record(h)
    assert reply['line'] == '1 file changed, being taken back now' and reply['pressing'] is True and not reply['undo'] and not reply['back'], reply
    assert reply['why_not'].startswith('Bob is changing the files right now.')
