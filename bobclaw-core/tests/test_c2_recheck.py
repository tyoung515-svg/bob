"""What the checkers of the finished package found: each case failed there before the repair."""
import json
import os
import uuid

import pytest

from core.builder import changes
from test_c1_losses import h, mode, tool  # noqa: F401
from test_c2_changes import BASE, fresh, get, press, record, text  # noqa: F401
from test_c2_repair import put
from test_o1_parked_waits import builder, fast_live_wait, mock_redis, pg  # noqa: F401


def tree(h):
    """The whole folder: names, texts, links and folders."""
    found = {}
    for here, folders, names in os.walk(h.root):
        for name in (*folders, *names):
            path = os.path.join(here, name)
            key = os.path.relpath(path, h.root)
            found[key] = 'link ' + os.readlink(path) if os.path.islink(path) else 'folder' if os.path.isdir(path) else open(path, 'rb').read()
    return found


async def there_and_back(h, command, turn='turn-1'):
    """Run it, take it back, bring it back, take it back: each time the exact folder, with one press."""
    before = tree(h)
    await tool(h, 'shell_run', command=command, turn=turn)
    after = tree(h)
    assert after != before
    for _ in range(2):
        reply = (await record(h))[0]
        done = await press(h, reply['undo'])
        assert tree(h) == before and 'stay' not in done['result']['detail'], done['result']['detail']
        reply = (await record(h))[0]
        done = await press(h, reply['back'])
        assert tree(h) == after and 'stay' not in done['result']['detail'], done['result']['detail']


# ------------------------------------------------- a link, a folder or something large took the name

@pytest.mark.parametrize('single', [False, True])
async def test_the_only_copy_stays_when_a_link_took_its_name(h, single):
    await mode(h, 'auto')
    put(h, {'data.json': BASE})
    await tool(h, 'shell_run', command='mkdir shared && mv data.json shared/ && ln -s shared/data.json data.json')
    after = tree(h)
    [reply] = await record(h)
    assert [(f['what'], f['from'], f['path'], f['state']) for f in reply['files']] == [('moved', 'data.json', 'shared/data.json', 'changed')]
    done = await press(h, reply['undo'] + ('-0' if single else ''))
    assert tree(h) == after
    assert done['result']['detail'] == 'Nothing was taken back. shared/data.json stays: something else has its old name now.'


async def test_a_file_that_a_link_replaced_is_kept_and_never_called_lost(h):
    await mode(h, 'auto')
    put(h, {'a.txt': BASE, 'b.txt': 'b\n'})
    await tool(h, 'shell_run', command='rm a.txt && ln -s b.txt a.txt')
    [reply] = await record(h)
    [file] = reply['files']
    assert (file['what'], file['state'], file['path']) == ('changed', 'changed', 'a.txt')
    assert 'no lines to show' in (await get(h, f"lines-{reply['id']}-0"))['text']
    done = await press(h, reply['undo'])
    assert done['result']['detail'] == 'Nothing was taken back. a.txt stays: something else has this name now.'
    (h.root / 'a.txt').unlink()
    await press(h, reply['undo'])
    assert text(h, 'a.txt') == BASE


async def test_a_file_that_grew_too_large_is_not_lost(h):
    await mode(h, 'auto')
    put(h, {'a.log': BASE})
    await tool(h, 'shell_run', command='truncate -s 70000000 a.log')
    [reply] = await record(h)
    done = await press(h, reply['undo'])
    assert (h.root / 'a.log').stat().st_size == 70000000 and 'a.log stays: something else has this name now.' in done['result']['detail']


@pytest.mark.parametrize('taken', ['folder', 'link', 'large', 'full'])
async def test_undo_says_that_the_old_name_is_taken(h, taken):
    await mode(h, 'auto')
    put(h, {'notes': BASE, 'x.txt': 'x\n'})
    await tool(h, 'fs_move', path='notes', to='notes.md')
    await tool(h, 'fs_edit', path='x.txt', old='x', new='y')
    place = h.root / 'notes'
    if taken == 'link':
        place.symlink_to('x.txt')
    elif taken == 'large':
        with place.open('wb') as file:
            file.truncate(70000000)
    else:
        place.mkdir()
        if taken == 'full':
            put(h, {'notes/mine.txt': 'mine\n'})
    [reply] = await record(h)
    looked = (await get(h, 'change-' + reply['id']))['replies'][0]
    assert [f['now'] for f in looked['files']] == ['old_name', 'same']
    done = await press(h, reply['undo'])
    assert done['result']['detail'] == '1 file is back. notes.md stays: something else has its old name now.'
    assert text(h, 'notes.md') == BASE and text(h, 'x.txt') == 'x\n' and os.path.lexists(place)
    assert taken != 'full' or text(h, 'notes/mine.txt') == 'mine\n'


async def test_a_file_where_the_old_folder_was(h):
    await mode(h, 'auto')
    put(h, {'notes/a.txt': BASE})
    await tool(h, 'shell_run', command='mv notes/a.txt a.txt && rmdir notes')
    put(h, {'notes': 'mine\n'})
    [reply] = await record(h)
    done = await press(h, reply['undo'])
    assert text(h, 'notes') == 'mine\n' and text(h, 'a.txt') == BASE
    assert done['result']['detail'] == 'Nothing was taken back. a.txt stays: something else has its old name now.'


# ------------------------------------------------- one file of a reply

BACKUPS = ['mv plan.txt plan.old.txt && echo new > plan.txt', 'cp plan.txt plan.old.txt && echo new > plan.txt',
           'mv plan.txt plan.old.txt && echo more >> plan.old.txt && echo new > plan.txt',
           'mv plan.txt plan.old.txt && echo more >> plan.old.txt && ln -s plan.old.txt plan.txt']


@pytest.mark.parametrize('command', BACKUPS)
async def test_undo_of_one_file_never_takes_the_only_text(h, command):
    await mode(h, 'auto')
    put(h, {'plan.txt': BASE})
    await tool(h, 'shell_run', command=command)
    after = tree(h)
    [reply] = await record(h)
    old = next(f for f in reply['files'] if f['path'] == 'plan.old.txt')
    done = await press(h, f"{reply['undo']}-{old['n']}")
    assert tree(h) == after, done['result']['detail']
    assert done['result']['detail'].startswith('Nothing was taken back. plan.old.txt stays: ')
    if 'ln -s' in command:
        return
    await press(h, (await record(h))[0]['undo'])  # All of it goes back as ever.
    assert tree(h) == {'plan.txt': BASE.encode()}


async def test_the_other_file_is_back_and_changed_again(h):
    await mode(h, 'auto')
    put(h, {'plan.txt': BASE})
    await tool(h, 'shell_run', command=BACKUPS[0])
    [reply] = await record(h)
    of = {f['path']: f['n'] for f in reply['files']}
    await press(h, f"{reply['undo']}-{of['plan.txt']}")
    put(h, {'plan.txt': 'something of mine\n'})
    done = await press(h, f"{reply['undo']}-{of['plan.old.txt']}")
    assert text(h, 'plan.old.txt') == BASE and 'only copy' in done['result']['detail']
    put(h, {'plan.txt': BASE + 'mine\n'})  # All its lines are somewhere else now.
    done = await press(h, f"{reply['undo']}-{of['plan.old.txt']}")
    assert text(h, 'plan.old.txt') is None and done['result']['detail'].startswith('plan.old.txt is gone again, as it was before this reply.')


async def test_bringing_one_file_back_never_takes_the_only_text(h):
    await mode(h, 'auto')
    put(h, {'plan.txt': BASE})
    await tool(h, 'shell_run', command=BACKUPS[0])
    after = tree(h)
    [reply] = await record(h)
    of = {f['path']: f['n'] for f in reply['files']}
    await press(h, reply['undo'])
    done = await press(h, f"back-{reply['id']}-{of['plan.txt']}")
    assert text(h, 'plan.txt') == BASE and 'only copy' in done['result']['detail']
    await press(h, f"back-{reply['id']}-{of['plan.old.txt']}")
    await press(h, f"back-{reply['id']}-{of['plan.txt']}")
    assert tree(h) == after


async def test_one_of_two_like_files_goes_back_alone(h):
    """Files that look alike are no reason to hold one back."""
    await mode(h, 'auto')
    put(h, {'a.py': BASE, 'b.py': BASE + 'b\n'})
    for name in ('a.py', 'b.py'):
        await tool(h, 'fs_edit', path=name, old='line 5\n', new=f'line 5 in {name}\n')
    [reply] = await record(h)
    done = await press(h, reply['undo'] + '-1')
    assert text(h, 'b.py') == BASE + 'b\n' and done['result']['detail'] == 'b.py is back as it was.'


# ------------------------------------------------- long chats

async def test_a_long_chat_has_no_damaged_replies(h, monkeypatch):
    await mode(h, 'auto')
    monkeypatch.setattr(changes, 'keep', lambda cache, key, value, size, keep=changes.keep: keep(cache, key, value, 3 if size == 400 else size))
    for n in range(8):
        await tool(h, 'fs_write', path=f'{n}.txt', content=f'{n}\n', turn=f'turn-{n // 2}')
    replies = await record(h)
    assert [r['line'] for r in replies] == ['2 files changed'] * 4 and all(r['undo'] for r in replies)
    assert (await get(h, replies[-1]['before']))['count'] == 0  # What Bob made himself is not somebody else's.


# ------------------------------------------------- names that change hands inside one press

@pytest.mark.parametrize('command', [
    'mv a.txt b.txt && echo new > a.txt',
    'mv a.txt b.txt && mv c.txt a.txt && echo new > c.txt',
    'mv a.txt t && mv c.txt a.txt && mv t c.txt',
    'mv a.txt t && mv d a.txt && mv t d',                    # A file and a folder change names.
    'mv a.txt t && mkdir a.txt && mv t a.txt/all.txt',
    'rm a.txt && mkdir a.txt && echo x > a.txt/x.txt',
    'rm -r d && echo file > d',
    'mv d t && mkdir d && mv t d/t',
])
async def test_names_that_change_hands_go_back_with_one_press(h, command):
    await mode(h, 'auto')
    put(h, {'a.txt': BASE, 'c.txt': BASE.replace('line', 'row'), 'd/x.txt': 'x of d\n' * 9, 'd/deep/y.txt': 'y of d\n' * 9})
    await there_and_back(h, command)


async def test_steps_of_bob_that_change_names_go_back_with_one_press(h):
    await mode(h, 'auto')
    put(h, {'a.txt': BASE, 'b.txt': BASE.replace('line', 'row')})
    before = tree(h)
    await tool(h, 'fs_move', path='a.txt', to='t.txt')
    await tool(h, 'fs_move', path='b.txt', to='a.txt')
    await tool(h, 'fs_move', path='t.txt', to='b.txt')
    after = tree(h)
    [reply] = await record(h)
    await press(h, reply['undo'])
    assert tree(h) == before
    done = await press(h, reply['back'] or 'back-' + reply['id'])
    assert tree(h) == after and done['result']['detail'] == '2 files are changed again.'


@pytest.mark.parametrize('command', ['mv a.txt b.txt && echo new > a.txt', 'mv a.txt t && mv c.txt a.txt && mv t c.txt',
                                     'mv a.txt t && mkdir a.txt && mv t a.txt/all.txt', 'mv a.txt t && mv d a.txt && mv t d'])
@pytest.mark.parametrize('back', [False, True])
async def test_a_cut_off_press_with_changing_names_is_finished(h, monkeypatch, command, back):
    """Cut off after every single change of a file: the next press ends with the exact folder."""
    import core.worker.builder_restore as writer
    from core.builder.undo import Press
    await mode(h, 'auto')
    put(h, {'a.txt': BASE, 'c.txt': BASE.replace('line', 'row'), 'd/x.txt': 'x of d\n' * 9})
    before = tree(h)
    await tool(h, 'shell_run', command=command)
    after = tree(h)
    send, one = Press.send, writer.perform
    for cut in range(1, 7):
        reply = (await record(h))[0]
        if back:
            done = await press(h, reply['undo'])
            assert tree(h) == before, (cut, done['result']['detail'])
            reply = (await record(h))[0]
        left = [cut]

        def perform(*args):
            if not left[0]:
                raise RuntimeError('power cut')
            left[0] -= 1
            return one(*args)
        monkeypatch.setattr(writer, 'perform', perform)
        way = reply['back'] if back else reply['undo']
        try:
            done = await press(h, way)
        finally:
            monkeypatch.setattr(writer, 'perform', one)
        ended = left[0] or done['execution_state'] == 'completed'
        if not ended:
            assert done['execution_state'] == 'unknown'
            reply = (await record(h))[0]
            done = await press(h, ('back-' if back else 'undo-') + reply['id'])
        assert tree(h) == (after if back else before), (cut, done['result']['detail'])
        if not back:
            done = await press(h, 'back-' + reply['id'])
            assert tree(h) == after, (cut, done['result']['detail'])
    assert ended, 'more changes than were tried'


# ------------------------------------------------- words

async def test_the_words_after_a_press(h):
    await mode(h, 'auto')
    put(h, {'a.txt': BASE, 'draft.txt': 'd\n', '.prettierrc': '{}\n'})
    await tool(h, 'fs_write', path='new.txt', content='n\n', turn='one')
    assert (await press(h, (await record(h))[0]['undo']))['result']['detail'] == 'new.txt is gone again, as it was before this reply.'
    await tool(h, 'fs_move', path='a.txt', to='b.txt', turn='two')
    assert (await press(h, (await record(h))[0]['undo']))['result']['detail'] == 'a.txt is back as it was.'
    # Moved and then deleted: the person knows it under its old name.
    await tool(h, 'shell_run', command='mkdir old && mv draft.txt old/', turn='three')
    await tool(h, 'shell_run', command='rm -r old', turn='three')
    reply = (await record(h))[0]
    assert [(f['what'], f['path'], f['from']) for f in reply['files']] == [('deleted', 'draft.txt', None)]
    assert (await press(h, reply['undo']))['result']['detail'].startswith('draft.txt is back as it was.')
    # A hidden file went back, the other one stays.
    await tool(h, 'shell_run', command="echo '{1}' > .prettierrc; echo two > a.txt", turn='four')
    put(h, {'a.txt': 'mine\n'})
    detail = (await press(h, (await record(h))[0]['undo']))['result']['detail']
    assert 'Nothing was' not in detail and 'a.txt stays' in detail and '.prettierrc is back as it was.' in detail


async def test_a_press_that_fails_inside_bob_says_that_nothing_was_changed(h, monkeypatch):
    await mode(h, 'auto')
    put(h, {'a.txt': BASE})
    await tool(h, 'fs_edit', path='a.txt', old='line 5\n', new='five\n')
    after = tree(h)
    [reply] = await record(h)

    def broken(*args):
        raise AttributeError('oops')
    monkeypatch.setattr(changes.Way, 'names', broken)
    done = await press(h, reply['undo'])
    assert done['execution_state'] == 'failed' and tree(h) == after
    assert done['result'] == {'status': 'refused', 'detail': 'Something went wrong inside Bob. Nothing was changed.', 'files': [], 'error': {'code': 'undo_failed'}}
    assert (await get(h, 'change-' + reply['id']))['replies'][0]['line'] == '1 file changed'  # And the list still opens.


# ------------------------------------------------- one card for the commits of a reply

WHO = 'git -c user.name="Bob B" -c user.email=b@b '


def test_what_counts_as_a_plain_commit(tmp_path):
    from core.builder.policy import plain_commit
    from test_c2_history import repo
    from types import SimpleNamespace
    repo(SimpleNamespace(root=tmp_path))
    (tmp_path / 'id_rsa').write_text('x')
    plain = lambda command, **more: plain_commit(tmp_path, {'command': command, 'cwd': '', 'network': False, **more})
    for command in ('git add -A', 'git add a.txt b.txt', 'git commit -m "Fix (x) #12"', "git commit -am 'It is {done}'", 'git add . && git commit -qm "two words"',
                    WHO + 'commit -m "x; y | z"', 'git status --short && git add -A && git commit -m x && git log -1', 'git commit -m "a\nb"', 'git commit --message=x'):
        assert plain(command), command
    for command in ('git commit --amend -m x', 'git commit -m x --amend', 'git commit "--amend"', 'git commit --no-verify -m x', 'git commit -nm x', 'git commit -C HEAD', 'git add -f x',
                    'git add id_rsa', 'git add ../x', 'git reset --hard', 'git add -A; git reset --hard', 'git clean -fd', 'git add . && git clean -fd', 'git checkout a.txt', 'git restore a.txt',
                    'git rebase main', 'git branch -D x', 'git tag -d x', 'git push', 'git commit -m x && git push -f', 'git commit -m "$(rm a.txt)"', 'git commit -m "`rm a.txt`"',
                    'git commit -m x > a.txt', 'git add . && rm a.txt', 'git add . && npm test', 'git status', 'ls', "git commit -m 'x' '--amend'", 'git -c core.editor=evil commit',
                    'git -c user.name="$(x)" commit -m x', 'git commit', "git commit -m 'a' && echo x > .env", 'git commit -m "x\\" --amend "'):
        if command != 'git commit':
            assert not plain(command), command
    assert not plain('git commit -m x', network=True)
    (tmp_path / '.git/hooks').mkdir(exist_ok=True)
    (tmp_path / '.git/hooks/pre-commit').write_text('x')
    assert not plain('git commit -m x') and not plain('git add -A')


async def ask(h, command, answer, reply='reply-1', turn='turn-1'):
    """Run a command; a card is answered. Returns (the card or None, the result)."""
    import asyncio
    from core.execution.chat_records import request_id
    token = request_id.set(reply)
    try:
        run = asyncio.create_task(tool(h, 'shell_run', command=command, turn=turn))
    finally:
        request_id.reset(token)
    for _ in range(200):
        row = await h.pg.fetchrow("SELECT * FROM builder_approvals WHERE state='pending' ORDER BY created_at DESC LIMIT 1")
        if row or run.done():
            break
        await asyncio.sleep(.02)
    if not row:
        return None, await run
    card = h.service.store.card(dict(row))
    await h.service.command(h.owner, 'builder.approve', {'approval_id': row['id'], 'decision': answer, 'request_key': uuid.uuid4().hex})
    return card, await run


async def test_one_yes_for_the_commits_of_a_reply(h):
    from test_c2_history import repo
    repo(h)  # The mode is Ask first: every command asks.
    put(h, {'b.txt': 'b\n'})
    card, _ = await ask(h, 'git add b.txt', 'deny')
    assert 'Commits of this reply' in card['display']['lines'][0]
    card, _ = await ask(h, 'git add b.txt', 'allow_once')
    assert 'Commits of this reply' in card['display']['lines'][0], 'A no is no yes.'
    assert [f['value'] for f in card['about']['facts'] if f['label'] == 'Commits of this reply'] == ['With your yes, more git add and git commit in this reply do not ask again.']
    for command in (WHO + 'commit -qm "Second (b)"', 'git add -A', WHO + 'commit -q --allow-empty -m third'):
        card, done = await ask(h, command, 'deny')
        assert card is None and done['exit_code'] == 0, (command, done)
    for command in (WHO + 'commit -q --amend -m x', 'git reset -q --hard', 'git add -A && rm b.txt', 'touch x'):
        card, _ = await ask(h, command, 'deny')
        assert card and 'Commits of this reply' not in str(card['display']), command
    card, _ = await ask(h, 'git add -A', 'deny', reply='reply-2', turn='turn-2')
    assert card, 'The next reply asks again.'
    assert text(h, 'b.txt') == 'b\n'


# ------------------------------------------------- the project that the person names

async def mounting(h, message, name='Garden', others=(), start='/home/x/Bob', origin=None, kind=None):
    from core.execution import pc_link
    from core.tools.look import turn_origin
    from unittest.mock import AsyncMock
    target = uuid.uuid4()
    for number, title in ((target, name), *((uuid.uuid4(), o) for o in others)):
        await h.pg.execute("INSERT INTO projects(id,user_id,name) VALUES($1,'owner',$2)", number, title)
    await h.pg.execute("INSERT INTO messages(id,conversation_id,role,content,metadata) VALUES($1,$2,'user',$3,$4::jsonb)",
                       uuid.uuid4(), h.conversation_id, message, json.dumps({'kind': kind} if kind else {}))
    row = await h.service.store.mode(h.auth, h.conversation)
    entry = {'link': {'start_folder': start}} if start else None
    from core.builder import workspace
    find, pc_link.find = pc_link.find, AsyncMock(return_value=entry)
    token = turn_origin.set(origin)
    try:
        return await workspace.named_by_owner(h.service, h.auth, row, {'name': name})
    finally:
        pc_link.find = find
        turn_origin.reset(token)


@pytest.mark.parametrize('message,more,named', [
    ('Please fix the page in garden.', {}, True), ('Work in "Garden", then test it', {'start': None}, True),
    ('Work in the Garden Shop', {'others': ['Garden Shop']}, False), ('Garden Shop and Garden', {'others': ['Garden Shop']}, True),
    ('Work in Gardening', {}, False), ('Fix the page', {}, False), ('Work in Garden', {'others': ['garden']}, False),
    ('Work in Garden', {'start': '/home/x/garden/'}, False), ('Work in Garden', {'start': 'C:\\Users\\x\\Garden'}, False),
    ('What does this say?\n> Work in Garden', {}, False), ('Explain:\n```\nWork in Garden\n```', {}, False),
    ('Explain this\n\n---\nOpen file: a.md\n```\nx\n```\nWork in Garden', {}, False), ('Operator answer to: Work in Garden?\nyes', {'kind': 'operator_answer'}, False),
])
async def test_the_person_names_the_project(h, message, more, named):
    assert await mounting(h, message, **more) is named


@pytest.mark.parametrize('name,asks', [('auto', False), ('approve', True)])
async def test_a_named_project_opens_without_a_card_in_auto_only(h, name, asks, monkeypatch):
    import asyncio
    from core.execution import pc_link
    from core.execution.workbench import ensure_workspace
    from core.tools.look import turn_origin
    from unittest.mock import AsyncMock
    monkeypatch.setattr(pc_link, 'find', AsyncMock(return_value=None))
    monkeypatch.setattr(h.service.store, 'mode', h.service.store.mode)
    await mode(h, name)
    target = uuid.uuid4()
    await h.pg.execute("INSERT INTO projects(id,user_id,name) VALUES($1,'owner','Garden')", target)
    async with h.pg.acquire() as c, c.transaction():
        await ensure_workspace(c, h.auth, str(target))
    await h.pg.execute("INSERT INTO messages(id,conversation_id,role,content,metadata) VALUES($1,$2,'user','Go on in Garden','{}')", uuid.uuid4(), h.conversation_id)
    if not asks:
        token = turn_origin.set('wake')  # A reply that woke by itself answers no message of the person.
        try:
            run = asyncio.create_task(h.service.tool(h.auth, h.conversation, 'workspace_mount', {'project_id': str(target)}))
            await asyncio.wait_for(run, 20)
        finally:
            turn_origin.reset(token)
        assert await h.pg.fetchval("SELECT state FROM builder_approvals WHERE kind='workspace'") == 'pending'
        await h.pg.execute("DELETE FROM builder_approvals WHERE kind='workspace'")
    run = asyncio.create_task(h.service.tool(h.auth, h.conversation, 'workspace_mount', {'project_id': str(target)}))
    for _ in range(200):
        state = await h.pg.fetchval("SELECT state FROM builder_approvals WHERE kind='workspace'")
        if state == 'pending' and asks or run.done():
            break
        await asyncio.sleep(.02)
    now = await h.pg.fetchval('SELECT project_id FROM conversations WHERE id=$1', h.conversation_id)
    if asks:
        assert state == 'pending' and now == h.project
        run.cancel()
    else:
        assert (await run)['status'] == 'completed' and now == target


# ------------------------------------------------- smaller things

def test_more_names_of_secrets_ask_in_auto(tmp_path):
    from core.builder.policy import auto_asks
    from core.execution.workspaces import CREDENTIAL_NAMES
    for name in ('.env', 'keys/id_rsa', 'keys/id_ed25519', 'credentials.json', '.editorconfig', 'a.key', '.env.example'):
        (tmp_path / name).parent.mkdir(exist_ok=True)
        (tmp_path / name).write_text('x')
    for command in ('cat .e*', 'cat .en?', 'cat keys/id_rsa', 'cat keys/id_*', 'cat keys/*_rsa', 'cat *.key', 'cat credentials.json', 'cat cred*', 'echo K=1 > .env', 'printf x >> .env'):
        assert auto_asks(tmp_path, {'command': command, 'cwd': ''}) == 'This command uses a file with secrets.', command
    (tmp_path / '.env').unlink()
    for command in ('cat .e*', "echo '.env' >> .gitignore", 'echo ".env" > notes.txt', 'cat .env.example', 'echo id_rsa'):
        assert auto_asks(tmp_path, {'command': command, 'cwd': ''}) is None, command
    assert 'id_rsa' not in CREDENTIAL_NAMES, 'A version keeps what it kept.'


async def test_no_yellow_line_about_files_that_undo_covers(h):
    await mode(h, 'auto')
    put(h, {'.prettierrc': '{}\n', '.env': 'A=1\n'})
    done = await tool(h, 'shell_run', command='echo a > a.txt; echo "{1}" > .prettierrc')
    assert 'Going back does not cover' not in json.dumps(done), done
    await press(h, (await record(h))[0]['undo'])
    assert text(h, '.prettierrc') == '{}\n' and text(h, 'a.txt') is None


async def test_a_phone_message_hears_why_it_cannot_work_in_projects(h):
    from dataclasses import replace
    from core.execution.models import ExecutionError
    for channel, words in (('channel:app:owner', 'Messages from a phone cannot work in projects yet.'), ('', None)):
        with pytest.raises(ExecutionError) as error:
            await h.service.tool(replace(h.auth, token_type='agent', channel_principal=channel), h.conversation, 'fs_list', {})
        assert error.value.code == 'not_found' and (error.value.detail or None if words is None else error.value.detail.startswith(words)) == (True if words else None)


async def test_lines_of_keys_are_not_shown_and_a_move_says_so(h):
    await mode(h, 'auto')
    put(h, {'a.txt': BASE})
    key = '-----BEGIN OPENSSH ' + 'PRIVATE KEY-----\nabc\n'
    await tool(h, 'fs_write', path='deploy.txt', content=key)
    await tool(h, 'fs_write', path='keys/id_ed25519', content='abc\n')
    await tool(h, 'fs_move', path='a.txt', to='b.txt')
    [reply] = await record(h)
    said = {f['path']: await get(h, f"lines-{reply['id']}-{f['n']}") for f in reply['files']}
    assert {p: (a['text'], a['diff']) for p, a in said.items()} == {
        'deploy.txt': ('This file holds a key. Its lines are not shown.', ''), 'keys/id_ed25519': ('This file holds a key. Its lines are not shown.', ''),
        'b.txt': ('This file was only moved.', '')}
