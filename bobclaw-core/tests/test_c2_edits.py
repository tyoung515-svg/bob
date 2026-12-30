"""Changing files like a good coding agent: the answer of an edit helps with the next step.

Real files, real Postgres, the real worker code (without its isolation). Each test failed before its change.
"""
import asyncio
import difflib
import importlib.util
import json
import os
import random
import subprocess
import sys
import time

import pytest

from core.builder import files
from core.builder.textedit import diff, stand_in
from core.execution.models import ExecutionError
from core.portal_resources import ResourceError
from core.worker.builder_runner import execute
from test_c1_losses import builder, fast_live_wait, h, mock_redis, mode, pg, tool  # noqa: F401


def edit(root, path, old, new, **more):
    return execute({'operation': 'fs_edit', 'args': {'path': path, 'old': old, 'new': new, **more}}, root)


def write(root, path, content):
    return execute({'operation': 'fs_write', 'args': {'path': path, 'content': content}}, root)


async def refused(h, op, code, **args):
    with pytest.raises(ExecutionError) as error:
        await tool(h, op, **args)
    assert error.value.code == code, error.value.detail
    return error.value.detail


# ------------------------------------------------------------ errors of the code (row 28)

BROKEN = {
    'a.py': ('def f():\n    return 1\n', 'def f(:\n    return 1\n', 1),
    'a.json': ('{"a": 1}\n', '{"a": 1,}\n', 1),
    'a.toml': ('a = 1\n', 'a = \n', 1),
    'a.yaml': ('a: 1\nb: 2\n', 'a: 1\n  b: 2\n', 2),
    'a.sh': ('if true; then\n  echo a\nfi\n', 'if true; then\n  echo a\n', 3),
    'a.js': ('const a = (1 + 2);\n', 'const a = (1 + 2;\n', 1),
    'a.tsx': ('export const A = () => <p>Hi</p>;\n', 'export const A = () => <p>Hi;\n', 1),
    'a.ts': ('let a: number = 1;\n', 'let a: number = ;\n', 1),
    'a.rs': ('fn main() {\n    let a = 1;\n}\n', 'fn main() {\n    let a = ;\n}\n', 2),
    'a.go': ('package a\n\nfunc f() {\n}\n', 'package a\n\nfunc f( {\n}\n', 3),
    'A.java': ('class A {\n    int a = 1;\n}\n', 'class A {\n    int a = ;\n}\n', 2),
    'a.kt': ('fun f() {\n    g(1)\n}\n', 'fun f() {\n    g(1\n}\n', 3),
    'a.css': ('p { color: red }\n', 'p { color: red \n', 1),
    'a.html': ('<p>x</p>\n<script>\nlet a = 1;\n</script>\n', '<p>x</p>\n<script>\nlet a = ;\n</script>\n', 3),
}


# The package of the server brings tree-sitter (deploy/runtime/requirements.lock). A test Python may lack it.
reads_code = pytest.mark.skipif(not importlib.util.find_spec('tree_sitter'), reason='tree-sitter is not in this Python')


@pytest.mark.parametrize('name', [pytest.param(name, marks=reads_code) if name in {'a.js', 'a.tsx', 'a.ts', 'a.rs', 'a.go', 'A.java', 'a.html'}
                                  else name for name in BROKEN])
def test_a_broken_file_is_named_and_a_good_one_is_ok(tmp_path, name):
    good, bad, line = BROKEN[name]
    assert write(tmp_path, name, good)['syntax'] == 'ok'
    result = write(tmp_path, name, bad)
    assert (tmp_path / name).read_text() == bad, 'A check never takes an edit back.'
    [found] = result['new_errors'][:1]
    assert found['line'] == line and f'{line}|' in found['lines'] and 'syntax' not in result
    assert 'The file is written.' in result['note']


@reads_code
def test_only_new_errors_are_named(tmp_path):
    old = 'const a = (1;\n' + 'let x = 1;\n' * 5
    (tmp_path / 'a.js').write_text(old)
    result = edit(tmp_path, 'a.js', 'const a = (1;\nlet x = 1;', 'const a = (1;\nlet y = 2;')
    assert 'syntax' not in result and 'new_errors' not in result, 'A file that is still broken is not ok.'
    assert result['old_errors'].startswith('This change broke nothing, but') and 'line 1:' in result['old_errors']
    result = edit(tmp_path, 'a.js', 'let y = 2;\n', 'let y = 2;\nlet z = [;\n')
    assert [row['line'] for row in result['new_errors']] == [3]
    assert 'syntax' not in write(tmp_path, 'a.unknown', 'x') and 'syntax' not in write(tmp_path, 'tsconfig.json', '{ // hello\n}')


def test_a_slow_or_crashing_check_does_no_harm(tmp_path):
    began = time.monotonic()
    code = f'''import os,sys,time; sys.path.insert(0, {str(files.__file__)!r}.rsplit('/core/', 1)[0])
from core.builder.syntax import look
print(look(lambda: time.sleep(60), .5), look(lambda: os.abort()), look(lambda: 1/0), look(lambda: {{'a': 'x' * 200000}})['a'][:3])'''
    done = subprocess.run([sys.executable, '-c', code], capture_output=True, text=True, timeout=30, env=os.environ)
    assert done.stdout.split() == ['{}', '{}', '{}', 'xxx'], done.stderr
    assert time.monotonic() - began < 10


def test_the_check_runs_none_of_the_code(tmp_path):
    mark = tmp_path / 'ran'
    write(tmp_path, 'a.py', f'open({str(mark)!r}, "w")\n')
    write(tmp_path, 'a.sh', f'touch {mark}\n$(touch {mark})\n')
    write(tmp_path, 'a.yaml', f'a: !!python/object/apply:os.system ["touch {mark}"]\n')
    assert not mark.exists()


async def test_bob_hears_of_the_error_in_the_answer_of_the_edit(h):
    await mode(h, 'auto')
    result = await tool(h, 'fs_write', path='a.py', content='def f():\n    return (1\n')
    assert result['status'] == 'completed' and result['new_errors'][0]['line'] == 2


# --------------------------------------------------------------- the tests of a file (row 54)

def test_the_tests_of_a_file_are_named(tmp_path):
    for name, text in {'src/budget.py': 'x = 1\n', 'src/other.py': 'y = 1\n', 'tests/test_budget.py': 'import x\n',
                       'tests/test_all.py': 'from src import budget\n', 'tests/test_none.py': 'budget = 1\n',
                       'node_modules/a/budget.test.js': '', 'web/cart.ts': '', 'web/cart.test.ts': '', 'main.go': '', 'main_test.go': ''}.items():
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(text)
    assert edit(tmp_path, 'src/budget.py', 'x = 1', 'x = 2')['tests'] == ['tests/test_budget.py', 'tests/test_all.py']
    assert write(tmp_path, 'web/cart.ts', 'let a = 1;\n')['tests'] == ['web/cart.test.ts']
    assert 'tests' not in edit(tmp_path, 'src/other.py', 'y = 1', 'y = 2')
    assert 'tests' not in write(tmp_path, 'tests/test_budget.py', 'import y\n')


# ----------------------------------------------------- a place that was guessed (row 29)

async def test_an_edit_placed_by_guess_shows_its_diff(h):
    await mode(h, 'auto')
    (h.root / 'a.txt').write_text('one\n    two  \nthree\n')
    result = await tool(h, 'fs_edit', path='a.txt', old='two', new='2')
    assert 'placed' not in result and 'diff' not in result
    (h.root / 'a.txt').write_text('def f():\n    x = 1\n    y = 2\n' + 'z\n' * 5)
    await tool(h, 'fs_read', path='a.txt')
    result = await tool(h, 'fs_edit', path='a.txt', old='x = 1\ny = 2', new='x = 1\n' + 'y = 3\n' * 900 + 'y = 2')
    assert 'indentation' in result['placed'] and '+    y = 3' in result['diff'] and len(result['diff']) < 4100


# --------------------------------------------------------------------- a missed edit (row 30)

async def test_a_missed_edit_shows_the_nearest_lines(h):
    await mode(h, 'auto')
    (h.root / 'a.py').write_text(''.join(f'line_{n} = {n}\n' for n in range(200)) + 'def total(rows):\n    return sum(rows)\n')
    detail = await refused(h, 'fs_edit', 'edit_match_not_unique', path='a.py', old='def total(rows):\n    return max(rows)', new='x')
    assert '201|def total(rows):\n202|    return sum(rows)' in detail and 'Nothing was changed' in detail
    detail = await refused(h, 'fs_edit', 'edit_match_not_unique', path='a.py', old='def totals(row):\n    return max(rows)', new='x')
    assert '201|def total(rows):' in detail


async def test_text_that_is_there_already_is_told(h):
    await mode(h, 'auto')
    (h.root / 'a.py').write_text('a = 1\nrate = 0.07  # VAT\n')
    detail = await refused(h, 'fs_edit', 'edit_match_not_unique', path='a.py', old='rate = 0.05', new='rate = 0.07  # VAT')
    assert 'there already, at line 2' in detail


async def test_the_second_miss_in_a_short_file_offers_another_way(h):
    await mode(h, 'auto')
    (h.root / 'a.py').write_text('a = 1\n')
    first = await refused(h, 'fs_edit', 'edit_match_not_unique', path='a.py', old='zzzz', new='x')
    second = await refused(h, 'fs_edit', 'edit_match_not_unique', path='a.py', old='yyyy', new='x')
    assert 'fs_write' not in first and 'write the whole file with fs_write' in second
    await tool(h, 'fs_edit', path='a.py', old='a = 1', new='a = 2')
    assert 'fs_write' not in await refused(h, 'fs_edit', 'edit_match_not_unique', path='a.py', old='zzzz', new='x')


# --------------------------------------------- several edits, all places, a move (row 32)

async def test_several_edits_are_one_step_all_or_none(h):
    await mode(h, 'auto')
    (h.root / 'a.txt').write_text('one\ntwo\nthree\nthree\n')
    detail = await refused(h, 'fs_edit', 'edit_match_not_unique', path='a.txt',
                           edits=[{'old': 'one', 'new': '1'}, {'old': 'four', 'new': '4'}])
    assert detail.startswith('Edit 2 of 2:') and (h.root / 'a.txt').read_text() == 'one\ntwo\nthree\nthree\n'
    result = await tool(h, 'fs_edit', path='a.txt', edits=[
        {'old': 'one', 'new': 'eins'}, {'old': 'eins\ntwo', 'new': 'eins\nzwei'}, {'old': 'three', 'new': 'drei', 'replace_all': True}])
    assert result['status'] == 'completed' and (h.root / 'a.txt').read_text() == 'eins\nzwei\ndrei\ndrei\n'
    assert await h.service.pool.fetchval("SELECT count(*) FROM builder_approvals WHERE execution_state='completed'") == 1
    from core.tools import builder_tools
    given = builder_tools.fs_edit.args_schema.model_validate({'path': 'a.txt', 'edits': '[{"old": "a", "new": "b"}]'})
    assert given.edits == [{'old': 'a', 'new': 'b'}], 'A list that came as its text is read.'
    detail = await refused(h, 'fs_edit', 'edit_match_not_unique', path='a.txt', old='drei', new='x')
    assert 'lines 3, 4' in detail and 'replace_all' in detail
    await tool(h, 'fs_edit', path='a.txt', old='drei', new='3', replace_all=True)
    assert (h.root / 'a.txt').read_text() == 'eins\nzwei\n3\n3\n'


@pytest.mark.parametrize('args', [
    {'old': 'a', 'new': 'b', 'edits': [{'old': 'a', 'new': 'b'}]}, {'edits': [{'old': 'a'}]}, {'edits': ['a']}, {'old': 'a'},
    {'edits': [{'old': 'a', 'new': 'b', 'where': 1}]}, {'edits': [{'old': 'a', 'new': 'b'}] * 201}, {'edits': [{'old': 'a', 'new': 'b\0'}]}])
async def test_a_wrong_list_of_edits_changes_nothing(h, args):
    await mode(h, 'auto')
    (h.root / 'a.txt').write_text('a')
    assert 'Nothing was changed' in await refused(h, 'fs_edit', 'invalid_tool_arguments', path='a.txt', **args)
    assert (h.root / 'a.txt').read_text() == 'a'


async def test_an_edit_of_a_file_that_changed_while_it_waited_is_refused(h):
    """The second look directly before the file is replaced also holds for several edits."""
    (h.root / 'a.txt').write_text('one two')
    before = files.hashlib.sha256(b'one').hexdigest()
    with pytest.raises(ExecutionError) as error:
        execute({'operation': 'fs_edit', 'args': {'path': 'a.txt', 'edits': [{'old': 'one', 'new': '1'}], '_preimage': before}}, h.root)
    assert error.value.code == 'builder_preimage_changed' and (h.root / 'a.txt').read_text() == 'one two'


async def go_back(h, turn='turn-1'):
    row = await h.service.pool.fetchrow('SELECT id FROM builder_checkpoints WHERE turn_id=$1 ORDER BY created_at LIMIT 1', turn)
    return await tool(h, 'checkpoint_restore', turn='turn-back', checkpoint_id=row['id'])


async def test_a_file_is_moved_and_undo_takes_it_back(h):
    await mode(h, 'auto')
    (h.root / 'a.txt').write_text('mine')
    await tool(h, 'fs_read', path='a.txt')
    result = await tool(h, 'fs_move', path='a.txt', to='docs/b.txt')
    assert result['status'] == 'completed' and result['to'] == 'docs/b.txt'
    assert not (h.root / 'a.txt').exists() and (h.root / 'docs/b.txt').read_text() == 'mine'
    assert (await tool(h, 'fs_write', path='docs/b.txt', content='new'))['status'] == 'completed', 'What he read moved with the file.'
    back = await go_back(h)
    assert back['status'] == 'completed', back  # Without a card: all of it was his own work.
    assert (h.root / 'a.txt').read_text() == 'mine' and not (h.root / 'docs/b.txt').exists()


async def test_going_back_names_a_moved_file_that_somebody_else_changed(h):
    await mode(h, 'auto')
    (h.root / 'a.txt').write_text('mine')
    await tool(h, 'fs_move', path='a.txt', to='b.txt')
    (h.root / 'b.txt').write_text('typed by the person')
    task = asyncio.create_task(go_back(h))
    while not (row := await h.service.pool.fetchrow("SELECT detail FROM builder_approvals WHERE summary='checkpoint_restore'")):
        await asyncio.sleep(.02)
    detail = json.loads(row['detail']) if isinstance(row['detail'], str) else row['detail']
    assert detail['restore']['foreign'] == ['b.txt']
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    assert (h.root / 'b.txt').read_text() == 'typed by the person'


async def test_a_folder_moves_whole_or_not_at_all(h):
    await mode(h, 'auto')
    (h.root / 'src/deep').mkdir(parents=True)
    (h.root / 'src/deep/a.txt').write_text('a')
    assert (await tool(h, 'fs_move', path='src', to='lib'))['status'] == 'completed'
    assert (h.root / 'lib/deep/a.txt').read_text() == 'a' and not (h.root / 'src').exists()
    assert (await go_back(h))['status'] == 'completed'
    assert (h.root / 'src/deep/a.txt').read_text() == 'a' and not (h.root / 'lib').exists()
    (h.root / 'src/.env').write_text('KEY=1')
    assert 'no copy is kept' in await refused(h, 'fs_move', 'move_not_kept', path='src', to='lib')
    await refused(h, 'fs_move', 'invalid_tool_arguments', path='src', to='src/deep/src')
    assert (h.root / 'src/.env').exists()


async def test_a_move_never_overwrites_and_never_leaves_the_project(h):
    await mode(h, 'auto')
    (h.root / 'a.txt').write_text('a')
    (h.root / 'b.txt').write_text('b')
    (h.root / 'docs').mkdir()
    await refused(h, 'fs_move', 'move_target_exists', path='a.txt', to='b.txt')
    assert 'docs/a.txt' in await refused(h, 'fs_move', 'move_target_exists', path='a.txt', to='docs')
    for to in ('../a.txt', '/tmp/a.txt', '.env', 'x/.git/hooks/pre-commit', 'node_modules/a'):
        with pytest.raises((ExecutionError, ResourceError)):
            await tool(h, 'fs_move', path='a.txt', to=to)
    (h.root / 'link').symlink_to('/tmp')
    result = await asyncio.gather(tool(h, 'fs_move', path='a.txt', to='link/a.txt'), return_exceptions=True)
    assert isinstance(result[0], Exception) or result[0]['status'] != 'completed'
    assert (h.root / 'a.txt').read_text() == 'a' and (h.root / 'b.txt').read_text() == 'b'
    # Somebody makes the target while the step waits: the last look sees it.
    preimage = files.moving(h.root, 'a.txt', 'c.txt')
    (h.root / 'c.txt').write_text('theirs')
    with pytest.raises(ExecutionError):
        execute({'operation': 'fs_move', 'args': {'path': 'a.txt', 'to': 'c.txt', '_preimage': preimage}}, h.root)
    assert (h.root / 'c.txt').read_text() == 'theirs' and (h.root / 'a.txt').exists()


async def test_a_move_asks_like_an_edit_and_says_what_it_does(h):
    from core.builder.display import approval_display
    from core.builder.policy import decide, session_allowed, task_allowance
    from core.execution.attention import describe
    detail = {'operation': 'fs_move', 'path': 'a.txt', 'to': 'b.txt', 'diff': '', 'workspace': '/w'}
    assert decide('approve', 'edit', detail) == 'ask' and decide('auto', 'edit', detail) == 'run' and decide('suggest', 'edit', detail) == 'propose'
    assert session_allowed('edit', detail, {task_allowance('/w')})
    assert not session_allowed('edit', {**detail, 'to': '.env'}, {task_allowance('/w')})
    assert approval_display({'kind': 'edit'}, detail)['title'] == 'Move a.txt to b.txt'
    assert describe('builder', {'detail': detail})['title'] == 'Move a file?'


# ------------------------------------------------------- what may be opened, and how big (row 36)

async def test_gitignore_and_github_open_and_secrets_stay_closed(h):
    await mode(h, 'auto')
    for path in ('.gitignore', '.github/workflows/test.yml'):
        assert (await tool(h, 'fs_write', path=path, content='a: 1\n'))['status'] == 'completed'
        assert (await tool(h, 'fs_read', path=path))['content'] == 'a: 1\n'
    assert '.github' in (await tool(h, 'fs_list'))['items']
    for path in ('.env', '.git/config', '.github/.env', '.github/deploy.key', '.github/secrets.pem', '.npmrc', '.gitignore/.ssh', '.githubx', '.GITHUB/x'):
        for op, args in (('fs_write', {'content': 'x'}), ('fs_read', {}), ('fs_edit', {'old': 'a', 'new': 'b'})):
            with pytest.raises((ExecutionError, ResourceError)) as error:
                await tool(h, op, path=path, **args)
            assert error.value.code == 'scope_denied', path
    assert (await go_back(h))['status'] == 'completed'
    assert not (h.root / '.gitignore').exists() and not (h.root / '.github/workflows/test.yml').exists()


async def test_a_version_from_before_leaves_these_files_alone(h, monkeypatch):
    """Versions made before .gitignore was open do not hold it. Going back to one must not remove it."""
    from core.builder import version_paths
    await mode(h, 'yolo')
    (h.root / '.github').mkdir()
    for name in ('.gitignore', '.github/a.yml', 'a.txt'):
        (h.root / name).write_text('old')
    with monkeypatch.context() as before:
        before.setattr(version_paths, 'OPEN_NAMES', frozenset())
        await tool(h, 'fs_edit', path='a.txt', old='old', new='new')
    for name in ('.gitignore', '.github/a.yml'):
        (h.root / name).write_text('changed since')
    await go_back(h)
    assert (h.root / 'a.txt').read_text() == 'old'
    assert [(h.root / name).read_text() for name in ('.gitignore', '.github/a.yml')] == ['changed since'] * 2


async def test_a_file_of_two_megabytes_is_edited_quickly(h):
    await mode(h, 'auto')
    text = ''.join(f'row {n} of a long table with some words in it\n' for n in range(42_000))
    assert 1_900_000 < len(text) < files.EDIT_CAP
    (h.root / 'big.csv').write_text(text)
    began = time.monotonic()
    result = await tool(h, 'fs_edit', path='big.csv', edits=[{'old': 'row 5 of', 'new': 'line 5 of'}, {'old': 'row 41000 of', 'new': 'line 41000 of'}])
    assert result['status'] == 'completed' and time.monotonic() - began < 8
    assert (h.root / 'big.csv').read_text() == text.replace('row 5 of', 'line 5 of').replace('row 41000 of', 'line 41000 of')
    (h.root / 'big.csv').write_text(text + text)
    assert 'larger than 2 MB' in await refused(h, 'fs_edit', 'change_too_large', path='big.csv', old='row 5 of', new='x')


def test_the_quick_diff_is_a_true_diff(tmp_path):
    """git applies it, whatever changed."""
    rng = random.Random(5)
    for number in range(60):
        old = [f'{rng.randrange(40)}\n' for _ in range(rng.choice([0, 1, 5, 60, 3000]))]
        new = list(old)
        for _ in range(rng.randrange(1, 6)):
            at = rng.randrange(len(new) + 1)
            new[at:at + rng.randrange(3)] = [f'new {rng.random()}\n' for _ in range(rng.randrange(3))]
        if number % 3 == 0:
            new = [line.replace('7', 'seven') for line in new]
        folder = tmp_path / str(number)
        folder.mkdir()
        (folder / 'f').write_text(''.join(old))
        text = diff(''.join(old), ''.join(new), 'f')
        if old == new:
            assert text == ''
            continue
        done = subprocess.run(['patch', '-p1', '-s', '-i', '-'], input=text, cwd=folder, text=True, capture_output=True)
        assert done.returncode == 0, done.stdout + text[:500]
        assert ((folder / 'f').read_text() if (folder / 'f').exists() else '') == ''.join(new)
    old = 'a\nb\nc\nd\ne\nf\n'
    assert diff(old, old.replace('d', 'D'), 'f') == ''.join(difflib.unified_diff(
        old.splitlines(True), old.replace('d', 'D').splitlines(True), 'a/f', 'b/f'))


# ---------------------------------------------------------- a stand-in for left out code (row 39)

async def test_a_stand_in_for_left_out_code_is_refused_once(h):
    await mode(h, 'auto')
    (h.root / 'a.py').write_text('a = 1\nb = 2\nc = 3\n')
    await tool(h, 'fs_read', path='a.py')
    lazy = 'a = 5\n# ... rest of the code ...\n'
    detail = await refused(h, 'fs_write', 'placeholder_text', path='a.py', content=lazy)
    assert 'Line 2' in detail and 'rest of the code' in detail and (h.root / 'a.py').read_text() == 'a = 1\nb = 2\nc = 3\n'
    await refused(h, 'fs_edit', 'placeholder_text', path='a.py', old='b = 2', new='b = 3\n# ... existing code ...')
    await refused(h, 'fs_write', 'placeholder_text', path='a.py', content=lazy)
    assert (await tool(h, 'fs_write', path='a.py', content=lazy))['status'] == 'completed', 'The same words again are meant.'
    assert (await tool(h, 'fs_edit', path='a.py', old='a = 5', new='a = 6'))['status'] == 'completed'
    assert (await tool(h, 'fs_write', path='a.py', content=lazy.replace('5', '7')))['status'] == 'completed', 'The line was there before.'


@pytest.mark.parametrize('line,found', [
    ('// ... rest of code', True), ('/* rest of the file unchanged */', True), ('<!-- ... rest of the page ... -->', True),
    ('{/* ... other props */}', True), ('// remaining methods stay the same', True), ('# … existing code …', True),
    ('# Loading existing users...', False), ('# the same as before', False), ('const [a, ...rest] = b', False), ('# rest of the owl', False)])
def test_what_counts_as_a_stand_in(line, found):
    assert bool(stand_in('a.py', '', 'x\n    ' + line + '\n')) is found
