"""Finding and reading: a search names the files first, a long file comes as an outline, a wrong word is named.

Each test failed before its change.
"""
import json
import time

import pytest

from core.builder import files
from core.builder.textedit import outline
from core.tools.builder_tools import BUILDER_TOOLS
from core.worker.builder_runner import execute
from test_c1_losses import builder, fast_live_wait, h, mock_redis, mode, pg, tool  # noqa: F401
from test_c2_edits import refused

TOOLS = {t.name: t for t in BUILDER_TOOLS}


# ------------------------------------------------------------------------- search (row 34)

def look(root, pattern, glob='*'):
    return execute({'operation': 'fs_search', 'args': {'pattern': pattern, 'glob': glob}}, root)


def test_a_search_names_every_file_and_counts(tmp_path):
    for name, count in {'a.py': 300, 'b.py': 2, 'deep/er/c.py': 5}.items():
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text('needle here\nother\n' * count)
    result = look(tmp_path, 'needle')
    assert list(result)[:2] == ['total', 'files'], 'The files come first.'
    assert result['total'] == 307 and result['files'] == [
        {'path': 'a.py', 'count': 300}, {'path': 'deep/er/c.py', 'count': 5}, {'path': 'b.py', 'count': 2}]
    shown = [row['path'] for row in result['matches']]
    assert len(shown) == 100 and shown.count('b.py') == 2 and shown.count('deep/er/c.py') == 5 and result['truncated']
    assert 'Showing 100 of 307' in result['note']
    small = look(tmp_path, 'needle', 'b.py')
    assert small['total'] == 2 and small['truncated'] is False and 'note' not in small


def test_a_search_looks_into_every_file_and_into_long_ones(tmp_path):
    for n in range(2500):
        (tmp_path / f'f{n:04}.txt').write_text('x\n')
    (tmp_path / 'z.txt').write_text('needle\n')
    (tmp_path / 'z-long.txt').write_text('line\n' * 200_000 + 'needle\n')
    assert [row['path'] for row in look(tmp_path, 'needle')['matches']] == ['z-long.txt', 'z.txt']


def test_a_search_with_a_bad_expression_searches_the_words(tmp_path):
    (tmp_path / 'a.py').write_text('x = total(1)\n')
    result = look(tmp_path, 'total(')
    assert result['matches'][0]['line'] == 1 and 'not a valid regular expression' in result['note']


def test_two_stars_also_mean_the_top_folder(tmp_path):
    for name in ('a.py', 'src/a.py', 'src/x/a.py'):
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text('needle\n')
    assert look(tmp_path, 'needle', '**/*.py')['total'] == 3 and look(tmp_path, 'needle', 'src/**/*.py')['total'] == 2


def test_a_search_stays_small_and_ends_in_time(tmp_path, monkeypatch):
    for n in range(300):
        (tmp_path / f'{n:03}{"n" * 200}.txt').write_text(('needle ' + '\x01' * 600 + '\n') * 50)
    result = look(tmp_path, 'needle')
    assert len(json.dumps(result)) < 120_000 and result['matches'] and result['total'] == 15_000
    monkeypatch.setattr(files, 'SEARCH_SECONDS', 0)
    result = look(tmp_path, 'needle')
    assert result['truncated'] and 'time limit' in result['note']


def test_a_search_shows_no_secret(tmp_path):
    (tmp_path / '.github').mkdir()
    for name in ('.env', '.github/.env', '.github/a.key', '.github/a.yml', '.gitignore'):
        (tmp_path / name).write_text('needle\n')
    assert [row['path'] for row in look(tmp_path, 'needle')['matches']] == ['.github/a.yml', '.gitignore']


# ------------------------------------------------------------- a long file at a glance (row 35)

async def test_a_long_file_comes_as_an_outline(h):
    await mode(h, 'auto')
    text = ''.join(f'class Shop{n}:\n    def total(self):\n        return {n}\n\n' for n in range(1500))
    (h.root / 'shop.py').write_text(text)
    result = await tool(h, 'fs_read', path='shop.py')
    assert result['total_lines'] == 6000 and result['content'].startswith('1|class Shop0:') and result['next_line'] == 201
    assert '401|class Shop100:' in result['outline'] and len(json.dumps(result)) < 30_000 and 'line and lines' in result['note']
    # He saw only the outline. A new text for the whole file would lose what he never saw.
    refusal = await tool(h, 'fs_write', path='shop.py', content='x = 1\n')
    assert refusal['error']['code'] == 'file_not_read' and 'outline' in refusal['error']['detail']
    assert (await tool(h, 'fs_edit', path='shop.py', old='return 77\n', new='return 78\n'))['status'] == 'completed'
    page = await tool(h, 'fs_read', path='shop.py', line=401, lines=2)
    assert page['content'] == '401|class Shop100:\n402|    def total(self):'
    assert (await tool(h, 'fs_read', path='shop.py', offset=0, max_bytes=100))['next_offset'] == 100


async def test_a_short_file_comes_whole_as_before(h):
    (h.root / 'a.txt').write_text('hello')
    assert (await tool(h, 'fs_read', path='a.txt'))['content'] == 'hello'
    assert (await tool(h, 'fs_read', path='a.txt', offset=1, max_bytes=2))['content'] == 'el'


@pytest.mark.parametrize('name,text,lines', [
    ('a.md', '# One\ntext\n## Two\n', '1|# One\n3|## Two'),
    ('a.rs', 'use x;\npub(crate) async fn go() {}\nimpl A {\n', '2|pub(crate) async fn go() {}\n3|impl A {'),
    ('a.tsx', 'import x\nexport default function App() {\n  const y = 1\n}\nexport const Z = 1\n',
     '2|export default function App() {\n5|export const Z = 1'),
    ('a.kt', 'package a\nprivate suspend fun go() {\n  val a = 1\ndata class B(\n', '2|private suspend fun go() {\n4|data class B('),
    ('a.unknown', 'x\n', '')])
def test_outlines(name, text, lines):
    assert outline(name, text) == lines


def test_a_long_outline_keeps_the_outer_parts():
    text = ''.join(f'class C{n}:\n' + '    def f(self): pass\n' * 9 for n in range(60))
    assert outline('a.py', text).split('\n')[1] == '11|class C1:'


# ------------------------------------------------------------------ a wrong word (row 33)

@pytest.fixture
def called(monkeypatch):
    seen = []

    async def invoke(operation, args):
        seen.append((operation, args))
        return '{"status":"completed"}'
    monkeypatch.setattr('core.tools.builder_tools.invoke', invoke)
    return seen


@pytest.mark.parametrize('name,given,meant', [
    ('fs_edit', {'file_path': 'a', 'old_string': 'x', 'new_string': 'y'}, {'path': 'a', 'old': 'x', 'new': 'y'}),
    ('fs_write', {'path': 'a', 'contents': 'x'}, {'path': 'a', 'content': 'x'}),
    ('fs_read', {'path': 'a', 'start_line': 5}, {'path': 'a', 'line': 5, 'lines': 400}),
    ('fs_move', {'from': 'a', 'destination': 'b'}, {'path': 'a', 'to': 'b'}),
    ('fs_edit', {'path': 'a', 'file_path': 'a', 'old': 'x', 'new': ''}, {'path': 'a', 'old': 'x', 'new': ''})])
async def test_another_word_for_the_same_thing_is_understood(called, name, given, meant):
    assert json.loads(await TOOLS[name].ainvoke(given))['status'] == 'completed'
    assert called == [(name, meant)]


@pytest.mark.parametrize('name,given,words', [
    ('fs_read', {'path': 'a', 'limit': 5}, ['"limit"', 'line and lines']),
    ('fs_search', {'pattern': 'x', 'path': 'src'}, ['"path"', 'glob']),
    ('shell_run', {'command': 'x', 'timeout': 5}, ['timeout_s']),
    ('fs_edit', {'path': 'a', 'old': 'x'}, ['needs old and new']),
    ('fs_edit', {'path': 'a', 'file_path': 'b', 'old': 'x', 'new': 'y'}, ['path twice']),
    ('fs_write', {'path': 'a', 'content': 'x', 'contnt': 'y'}, ['"contnt"', 'Did you mean content?']),
    ('fs_write', {'path': 'a'}, ['content is missing']),
    ('fs_read', {'path': 'a', 'line': 'two'}, ['line'])])
async def test_a_wrong_word_is_named_and_nothing_is_done(called, name, given, words):
    answer = json.loads(await TOOLS[name].ainvoke(given))
    assert answer['status'] == 'refused' and answer['error']['code'] == 'invalid_tool_arguments' and not called
    assert all(word in answer['error']['detail'] for word in [*words, 'Nothing was done.']), answer


def test_in_a_workflow_the_word_is_named_and_not_repaired():
    """Its scope check reads the arguments as the model wrote them."""
    from pydantic import ValidationError
    from core.execution.workflow_context import current
    token = current.set(object())
    try:
        with pytest.raises(ValidationError, match='Did you mean path'):
            TOOLS['fs_write'].get_input_schema().model_validate({'file_path': '../a', 'content': 'x'})
    finally:
        current.reset(token)
