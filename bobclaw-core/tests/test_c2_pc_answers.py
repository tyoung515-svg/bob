"""What a model gets from the PC: the answer, not the signed envelope; and the mode that is in force."""
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from core.execution import pc_link
from core.tools import pc_tools, results


@pytest.fixture(autouse=True)
def lane(monkeypatch, tmp_path):
    monkeypatch.setenv('BOB_LANE_ROOT', str(tmp_path))


def answer(inner, **more):
    ids = {'request_id': 'a' * 32, 'task_id': 'b' * 32}
    return pc_tools.pc_result({**ids, 'status': 'done', 'host_execution': 'pc_app', 'detail': None,
        'result': {'payload': {'kind': 'pc.receipt', **ids, 'nonce': 'c' * 64, 'args_sha256': 'd' * 64, 'host_id': 'e' * 64, 'iat': 1, 'exp': 2,
                               'result': {**ids, 'agent': 'builder', 'operation': 'pc.read', 'conversation_id': 'f' * 36, **inner},
                               'authorization': {'decision': 'automatic', 'mode': 'yolo', 'channel': None, 'decided_at_ms': 5}}, 'signature': 's' * 600},
        'authorization': {'decision': 'automatic', 'mode': 'yolo', 'channel': None, 'waited_ms': 3}, **more})


@pytest.mark.parametrize('name', ['pc_read', 'pc_edit', 'pc_write', 'pc_search', 'pc_files', 'pc_list', 'pc_run', 'pc_open'])
def test_a_model_gets_the_answer_without_the_envelope(name):
    inner = {'status': 'done', 'text': 'hello\n' * 90, 'path': '/home/x/a.txt', 'sha256': '9' * 64, 'undo': 'possible'}
    raw = answer(inner, earlier_steps='The owner undid it.')
    shown = results.TurnBudget('deepseek_v4_flash').admit(name, raw, can_page=True)
    assert json.loads(shown) == {'status': 'done', 'earlier_steps': 'The owner undid it.', 'result': inner}
    assert len(raw) - len(shown) > 1000


def test_a_long_answer_is_shortened_and_the_whole_one_is_kept():
    raw = answer({'status': 'done', 'text': 'x' * 90000, 'sha256': '9' * 64})
    shown = results.fit('pc_read', raw, can_page=True, backend='deepseek_v4_flash')
    assert 'signature' not in shown and 's' * 100 not in shown and len(shown) < 51000
    assert results.load(results.HANDLE.search(shown)[0]) == raw
    # A long command keeps what Bob says beside it.
    raw = answer({'status': 'done', 'stdout': 'x' * 3000, 'exit_code': 0}, mode_now='yolo', earlier_steps='The owner undid it.')
    shown = results.fit('pc_run', raw, can_page=True)
    assert '"mode_now": "yolo"' in shown and 'The owner undid it.' in shown and 'signature' not in shown


def test_what_is_no_receipt_stays_whole():
    for value in (pc_tools.failed('pc_stopped', 'The owner pressed Stop on the PC.', instead='x'), {'status': 'parked', 'request_id': 'a', 'end_turn': True},
                  {'status': 'denied', 'result': None, 'detail': 'The owner rejected the request.'}):
        raw = pc_tools.pc_result(dict(value))
        assert results.fit('pc_edit', raw, can_page=True) == raw
    raw = answer({'status': 'failed', 'reason': 'preimage_conflict'}, status='failed')
    assert json.loads(results.fit('pc_edit', raw, can_page=True)) == {'status': 'failed', 'result': {'status': 'failed', 'reason': 'preimage_conflict'}}
    assert results.fit('fs_read', answer({}), can_page=True) == answer({}), 'Only answers of the PC.'


def test_the_list_of_steps_reads_the_whole_answer():
    ledger = results.Ledger()
    raw = answer({'status': 'failed', 'text': 'r-0123456789abcdef is only text'}, status='failed')
    ledger.add('pc_read', {'path': 'a'}, True, raw, results.fit('pc_read', raw, can_page=True))
    line = ledger.render(can_page=True)
    assert 'failed' in line and f'{len(raw):,} chars' in line and 'r-0123456789abcdef' not in line


def test_the_mode_that_is_in_force_now(monkeypatch):
    monkeypatch.setattr(pc_link, 'reachable', lambda entry, epoch=None: bool(entry))
    monkeypatch.setattr(pc_link, 'refusal', lambda entry, epoch=None: None)
    entry = {'link': {'mode': 'ask', 'start_folder': '/home/x', 'folders': ['/home/x'], 'platform': 'linux', 'name': 'pc', 'can': []}}
    turn = pc_link.Turn()
    token = pc_link.TURN.set(turn)
    try:
        assert pc_link.mode_now(entry) == {}, 'Nothing was said yet.'
        assert 'Ask: reading' in pc_link.line(entry)
        assert pc_link.mode_now(entry) == {}
        entry['link']['mode'] = 'yolo'
        assert pc_link.mode_now(entry)['mode_now'].startswith('The owner switched while you work. Now Yolo: everything runs')
        assert pc_link.mode_now(entry) == {'mode_now': 'yolo'}
        entry['link']['mode'] = 'ask'
        assert pc_link.mode_now(entry)['mode_now'].startswith('The owner switched while you work. Now Ask: ')
        assert pc_link.mode_now(entry) == {} == pc_link.mode_now(None)
    finally:
        pc_link.TURN.reset(token)
    assert pc_link.mode_now(entry) == {}


@pytest.mark.parametrize('path,to,sent', [
    ('docs/plan.txt', 'plan-old.txt', {'name': 'plan-old.txt'}), ('docs/plan.txt', 'docs/plan-old.txt', {'name': 'plan-old.txt'}),
    ('/home/x/a.txt', '/home/x/b.txt', {'name': 'b.txt'}), ('a.txt', './b.txt', {'name': 'b.txt'}), ('a.txt', 'old/b.txt', {'name': 'b.txt', 'to': 'old'}),
    ('/home/x/a.txt', '/b.txt', {'name': 'b.txt', 'to': '/'}), ('C:\\x\\a.txt', 'C:\\x\\b.txt', {'name': 'b.txt'}), ('C:\\x\\a.txt', 'D:\\b.txt', {'name': 'b.txt', 'to': 'D:\\'}),
    ('C:\\x\\a.txt', 'D:\\y\\b.txt', {'name': 'b.txt', 'to': 'D:\\y'}), ('photos', 'pictures', {'name': 'pictures'}), ('a.txt', 'old/', {'to': 'old/'}),
])
async def test_rename_to_a_new_name_makes_no_folder(monkeypatch, path, to, sent):
    invoke = AsyncMock(return_value='{}')
    monkeypatch.setattr(pc_tools, 'invoke', invoke)
    await pc_tools.pc_files.ainvoke({'action': 'rename', 'paths': [path], 'to': to})
    assert invoke.await_args.args[1] == {'action': 'move', 'paths': [path], **sent}
    for action in ('move', 'copy'):  # A name with an ending is a file, everything else a folder, as before.
        await pc_tools.pc_files.ainvoke({'action': action, 'paths': [path], 'to': to})
        assert invoke.await_args.args[1] == {'action': action, 'paths': [path], **(sent if path != 'photos' else {'to': to})}
    await pc_tools.pc_files.ainvoke({'action': 'rename', 'paths': [path], 'name': 'n', 'to': to})
    assert invoke.await_args.args[1] == {'action': 'move', 'paths': [path], 'name': 'n', 'to': to}


@pytest.mark.parametrize('args', [
    {'paths': ['a.txt'], 'to': 'old'}, {'paths': ['a.txt'], 'to': 'v1.2'}, {'paths': ['Makefile'], 'to': 'old.d'}, {'paths': ['a.txt', 'b.txt'], 'to': 'c.txt'},
    {'paths': ['a.txt'], 'to': 'old.d/'}, {'paths': ['a.txt'], 'to': 'old', 'name': 'b.txt'}, {'list': 'all.txt', 'to': 'c.txt'},
])
async def test_a_move_into_a_folder_stays_one(monkeypatch, args):
    invoke = AsyncMock(return_value='{}')
    monkeypatch.setattr(pc_tools, 'invoke', invoke)
    await pc_tools.pc_files.ainvoke({'action': 'move', **args})
    assert invoke.await_args.args[1] == {'action': 'move', **args}


@pytest.mark.parametrize('args,more,now', [
    ({'paths': ['docs/a.md'], 'to': 'docs/b.md'}, {}, ['docs/b.md']), ({'paths': ['src/old'], 'to': 'src/new'}, {}, ['src/new/old']),
    ({'paths': ['C:\\x\\a.txt'], 'to': 'D:\\y'}, {}, ['D:\\y\\a.txt']), ({'paths': ['a', 'b'], 'to': 'c'}, {'done': 2}, ['c/a', 'c/b']),
    ({'paths': ['a', 'b'], 'to': 'c'}, {'done': 1, 'skipped': [{'path': 'b', 'reason': 'gone'}]}, None), ({'paths': ['a'], 'to': 'c'}, {'renamed': [{'path': 'a', 'to': 'c/a (2)'}]}, None),
    ({'paths': ['a'], 'to': 'c'}, {'status': 'failed', 'done': 0}, None), ({'list': 'all.txt', 'to': 'c'}, {}, None), ({'paths': ['a'], 'action': 'delete'}, {}, None),
])
async def test_the_model_hears_where_a_file_is_now(monkeypatch, args, more, now):
    said = {'status': 'done', 'done': 1, 'undo': 'possible', 'skipped': [], 'skipped_total': 0, **more}
    monkeypatch.setattr(pc_tools, 'invoke', AsyncMock(return_value=json.dumps({'status': said['status'], 'result': {'payload': {'result': said}, 'signature': 'x'}})))
    answer = await pc_tools.pc_files.ainvoke({'action': 'move', **args})
    kept = json.loads(results._pc_answer('pc_files', answer))
    assert kept.get('now_at') == now and kept['result'] == said


async def test_an_answer_without_a_receipt_stays_as_it_is(monkeypatch):
    for text in ('{"status": "pending"}', '{"status": "failed", "error": {"code": "x"}}', 'no json'):
        monkeypatch.setattr(pc_tools, 'invoke', AsyncMock(return_value=text))
        assert await pc_tools.pc_files.ainvoke({'action': 'move', 'paths': ['a'], 'to': 'b'}) == text
