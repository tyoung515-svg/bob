"""Marks for errors in a code file that a person opens in the Workspace. Each test failed before its change."""
import base64
import hashlib
import json
import subprocess
import sys

import pytest

from core.builder import marks
from test_c1_losses import builder, fast_live_wait, h, mock_redis, pg  # noqa: F401
from test_c2_edits import reads_code


def of(path, text, **more):
    raw = text.encode()
    return marks.of_preview({'path': path, 'size': len(raw), 'bytes_b64': base64.b64encode(raw).decode(),
                             'provenance': {'sha256': hashlib.sha256(raw).hexdigest()}, **more}).get('marks')


@pytest.mark.parametrize('path,text,place', [
    ('a.py', 'x = 1\ny = (2\n', (2, 5, 2, 7)), ('a.json', '{"a": 1,}\n', (1, 8, 1, 10)),
    pytest.param('a.ts', "let s = '\U0001f600'; let a: number = ;\n", (1, 29, 1, 30), marks=reads_code),
    pytest.param('a.go', 'package a\nfunc f( {\n}\n', (2, 8, 2, 9), marks=reads_code),
    ('a.sh', 'if true\n', (2, 1, 2, 2)), ('a.kt', 'fun f() {\n', (1, 1, 1, 10))])
def test_a_mark_stands_where_an_editor_counts_it(path, text, place):
    [mark] = of(path, text)
    assert (mark['line'], mark['column'], mark['end_line'], mark['end_column']) == place and mark['message']


def test_a_good_file_has_no_marks_and_an_unknown_one_says_nothing():
    assert of('a.py', 'x = 1\n') == [] and of('a.unknown', 'x') is None and of('tsconfig.json', '{ // x\n}') is None
    assert of('a.py', 'x' * 100, size=3_000_000) is None and of('a.html', '<script>let = ;</script>') is None


async def test_the_answer_of_the_preview_has_the_marks(h):
    (h.root / 'a.py').write_text('x = (\n')
    told = await h.service.command(h.auth, 'builder.preview', {'conversation_id': h.conversation, 'path': 'a.py'})
    assert told['marks'][0]['line'] == 1 and base64.b64decode(told['bytes_b64']) == b'x = (\n'
    (h.root / 'a.txt').write_text('x = (\n')
    assert 'marks' not in await h.service.command(h.auth, 'builder.preview', {'conversation_id': h.conversation, 'path': 'a.txt'})


def test_a_slow_file_costs_no_more_than_its_seconds(monkeypatch):
    monkeypatch.setattr(marks, 'SECONDS', .01)
    marks.KNOWN.clear()
    assert of('a.py', 'x = (\n') is None
    marks.KNOWN.clear()


def test_the_same_file_is_read_once_and_a_fault_of_bob_is_not_kept(monkeypatch):
    marks.KNOWN.clear()
    real, calls = subprocess.run, []

    def run(*args, **more):
        calls.append(1)
        if len(calls) == 1:
            raise OSError('no process free')
        return real(*args, **more)
    monkeypatch.setattr(marks.subprocess, 'run', run)
    assert of('a.py', 'x = (\n') is None
    assert of('a.py', 'x = (\n') == of('b.py', 'x = (\n') != [] and len(calls) == 2


@pytest.mark.skipif(sys.platform != 'linux', reason='Linux confinement')
def test_the_reader_has_no_files_no_network_and_no_secrets(tmp_path):
    """What a harmful file could reach if it broke the reader: nothing."""
    empty = tmp_path / 'empty'
    empty.mkdir()
    (tmp_path / 'secret').write_text('SECRET')
    code = f'''import sys; sys.path[:] = {sys.path!r}
import core.builder.marks as m, os, socket
def tries(path, text):
    said = []
    for act in (lambda: open({str(tmp_path / 'secret')!r}).read(), lambda: open('/etc/passwd').read(), lambda: os.listdir('/'),
                lambda: open('/proc/{{}}/environ'.format(os.getppid())).read(), lambda: socket.socket(), lambda: os.execv('/bin/sh', ['sh', '-c', 'id'])):
        try: said.append(str(act()))
        except OSError as exc: said.append(type(exc).__name__)
    return said
m.marks = tries
m.main()'''
    done = subprocess.run([sys.executable, '-I', '-c', code], input=json.dumps({'end': '.py', 'text': ''}).encode(), cwd=empty,
                          capture_output=True, env={}, timeout=20)
    assert json.loads(done.stdout) == ['PermissionError'] * 6, done.stderr[-500:]


async def test_a_file_that_a_person_opens_is_not_read_by_bob(h):
    (h.root / 'a.txt').write_text('typed by the person')
    await h.service.command(h.auth, 'builder.preview', {'conversation_id': h.conversation, 'path': 'a.txt'})
    result = await h.service.tool(h.auth, h.conversation, 'fs_write', {'path': 'a.txt', 'content': 'b'})
    assert result['error']['code'] == 'file_not_read'
