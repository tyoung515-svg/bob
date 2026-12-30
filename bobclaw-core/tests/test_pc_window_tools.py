"""Showing, programs and files on the PC: the shapes that are sent, the phone's words, and who has the tools."""
import json
from unittest.mock import AsyncMock

import pytest

from core.execution import pc
from core.execution.agent_turn import changes_something
from core.execution.models import ExecutionError
from core.faces.registry import FaceRegistry
from core.guide import MAX_TOPIC_CHARS, TOPICS
from core.tools import pc_tools
from core.tools.registry import NATIVE_TOOLS, get_tools
from test_configured_catalog import lane, configure  # noqa: F401

P = 'C:/photos/a.jpg'


@pytest.mark.parametrize('operation,args', [
    ('pc.window', {'action': 'show', 'page': 'https://example.com'}),
    ('pc.window', {'action': 'show', 'page': 'app:a1', 'width': 'phone'}),
    ('pc.window', {'action': 'close'}),
    ('pc.app', {'action': 'open', 'name': 'Spotify'}),
    ('pc.app', {'action': 'close', 'id': 'a1'}),
    ('pc.files', {'action': 'move', 'paths': [P] * 200, 'to': 'C:/doubles'}),
    ('pc.files', {'action': 'move', 'paths': [P], 'name': 'b.jpg'}),
    ('pc.files', {'action': 'copy', 'list': 'C:/list.txt', 'to': 'C:/doubles'}),
    ('pc.files', {'action': 'delete', 'list': 'C:/list.txt'})])
def test_the_shapes_the_pc_app_knows(operation, args):
    assert pc.validate(operation, args) == args


@pytest.mark.parametrize('operation,args', [
    ('pc.window', {'action': 'show'}), ('pc.window', {'action': 'show', 'page': ' '}),
    ('pc.window', {'action': 'show', 'page': 'a\nb'}), ('pc.window', {'action': 'show', 'page': 'a', 'width': 'wide'}),
    ('pc.window', {'action': 'close', 'page': 'a'}), ('pc.window', {'action': 'look'}),
    ('pc.app', {'action': 'open'}), ('pc.app', {'action': 'open', 'id': 'a1'}), ('pc.app', {'action': 'close', 'name': 'Spotify'}),
    ('pc.app', {'action': 'open', 'name': 'x' * 201}), ('pc.app', {'action': 'open', 'name': 'a', 'id': None}),
    ('pc.files', {'action': 'move', 'paths': [P]}), ('pc.files', {'action': 'move', 'paths': [], 'to': 'C:/b'}),
    ('pc.files', {'action': 'move', 'paths': [P] * 201, 'to': 'C:/b'}), ('pc.files', {'action': 'move', 'paths': P, 'to': 'C:/b'}),
    ('pc.files', {'action': 'move', 'paths': [P], 'list': 'C:/l.txt', 'to': 'C:/b'}),
    ('pc.files', {'action': 'move', 'paths': [P, 'C:/b.jpg'], 'name': 'c.jpg'}),
    ('pc.files', {'action': 'move', 'paths': [P], 'name': 'sub/c.jpg'}), ('pc.files', {'action': 'copy', 'paths': [P], 'name': '..'}),
    ('pc.files', {'action': 'delete', 'paths': [P], 'to': 'C:/b'}), ('pc.files', {'action': 'burn', 'paths': [P]})])
def test_other_shapes_are_refused_with_the_reason(operation, args):
    with pytest.raises(ExecutionError) as error:
        pc.validate(operation, args)
    assert error.value.code == 'invalid_pc_arguments' and error.value.detail.endswith('Nothing ran.')


@pytest.mark.parametrize('tool,args,action', [
    (pc_tools.pc_window, {'action': 'open', 'page': 'https://example.com'}, 'show'),
    (pc_tools.pc_files, {'action': 'rename', 'paths': [P], 'name': 'b.jpg'}, 'move'),
    (pc_tools.pc_files, {'action': 'trash', 'paths': [P]}, 'delete')])
async def test_the_words_a_model_tries_first_mean_the_same(monkeypatch, tool, args, action):
    sent = AsyncMock(return_value={'status': 'done'})
    monkeypatch.setattr(pc_tools, 'step', sent)
    monkeypatch.setattr('core.execution.pc_link.server_install', lambda: True)
    await tool.ainvoke(args)
    assert sent.await_args.args[1]['action'] == action and args['action'] not in json.dumps(tool.args['action'])
    with pytest.raises(ValueError):
        await tool.ainvoke({**args, 'action': 'burn'})


@pytest.mark.parametrize('paths,sent_paths', [
    (json.dumps([P, 'C:/b [1].jpg']), [P, 'C:/b [1].jpg']), ([P], [P]), (P, [P]), ('["C:/half', ['["C:/half'])])
async def test_a_list_of_paths_written_as_text_is_a_list(monkeypatch, paths, sent_paths):
    sent = AsyncMock(return_value='receipt')
    monkeypatch.setattr(pc_tools, 'invoke', sent)
    await pc_tools.pc_files.ainvoke({'action': 'delete', 'paths': paths})
    assert sent.await_args.args[1] == {'action': 'delete', 'paths': sent_paths}
    with pytest.raises(ValueError):
        await pc_tools.pc_files.ainvoke({'action': 'delete', 'paths': [{'path': P}]})


def test_the_catalog_says_in_its_one_line_that_files_are_moved_with_a_way_back():
    from core.tools.surface import catalog_row
    row = catalog_row(pc_tools.pc_files)
    assert 'paths?:' in row and 'The owner can undo it: use this, never mv, cp or rm in pc_run.' in row and '\n' not in row


def test_the_catalog_says_that_a_library_app_can_be_shown():
    from core.tools.surface import catalog_row
    assert 'app:<Library name>' in catalog_row(pc_tools.pc_window)


def test_an_unknown_field_is_refused():
    with pytest.raises(ExecutionError):
        pc.validate('pc.files', {'action': 'delete', 'paths': [P], 'force': 'yes'})


@pytest.mark.parametrize('operation,args,text', [
    ('pc.window', {'action': 'show', 'page': 'https://example.com'}, 'Show: "https://example.com"'),
    ('pc.window', {'action': 'close'}, 'Close the window'),
    ('pc.app', {'action': 'open', 'name': 'Spotify'}, 'Open: "Spotify"'),
    ('pc.app', {'action': 'close', 'id': 'a1'}, 'Close: "a1"'),
    ('pc.files', {'action': 'copy', 'paths': [P], 'name': 'b.jpg'}, 'Copy: 1 item\nNew name: "b.jpg"\nFirst: "a.jpg"')])
def test_the_phone_says_it_in_words(operation, args, text):
    assert pc.phone_details({'operation': operation, 'args': json.dumps(args)}) == text


def test_the_pc_gets_time_for_many_files():
    assert [pc.claim_timeout(f'pc.{name}', {}) for name in ('window', 'app', 'files')] == [30, 60, 600]


async def test_only_given_fields_are_sent(monkeypatch):
    sent = AsyncMock(return_value='receipt')
    monkeypatch.setattr(pc_tools, 'invoke', sent)
    monkeypatch.setattr(pc_tools, 'opened', AsyncMock(return_value=None))
    for tool, args, step in (
            (pc_tools.pc_open_app, {'path': 'a.docx'}, ('pc.open', {'path': 'a.docx'})),
            (pc_tools.pc_open_app, {'app': 'Spotify'}, ('pc.app', {'action': 'open', 'name': 'Spotify'})),
            (pc_tools.pc_close, {'id': 'a1'}, ('pc.app', {'action': 'close', 'id': 'a1'})),
            (pc_tools.pc_files, {'action': 'delete', 'paths': [P]}, ('pc.files', {'action': 'delete', 'paths': [P]})),
            (pc_tools.pc_files, {'action': 'move', 'list': 'l.txt', 'to': 'b'}, ('pc.files', {'action': 'move', 'list': 'l.txt', 'to': 'b'}))):
        await tool.ainvoke(args)
        sent.assert_awaited_once_with(*step, None)
        sent.reset_mock()
    for args in ({}, {'path': 'a', 'app': 'b'}):
        assert json.loads(await pc_tools.pc_open_app.ainvoke(args))['error']['code'] == 'invalid_pc_arguments'
    sent.assert_not_awaited()


def test_only_the_assistant_and_the_builder_have_the_new_tools(lane):  # noqa: F811
    configure(lane, 'c', BOB_LANE_DEFAULT_BACKEND='deepseek_v4_flash')
    registry = FaceRegistry()
    for face in ('assistant', 'builder', 'planner', 'fixer', 'orchestrator', 'researcher', 'reviewer'):
        allowed = registry.get_allowed_tools(face)
        has = face in ('assistant', 'builder')
        assert set(pc_tools.WINDOW_TOOL_NAMES) & set(allowed) == (set(pc_tools.WINDOW_TOOL_NAMES) if has else set()), face
        opener = [t for t in get_tools(allowed) if t.name == 'pc_open']
        assert all(('app' in t.args) == has for t in opener), face
    assert 'app' not in NATIVE_TOOLS['pc_open'].args


def test_showing_changes_nothing_and_files_do():
    assert not changes_something('pc_window')
    assert all(map(changes_something, ('pc_files', 'pc_close', 'pc_open')))


def test_the_topic_names_what_to_do_for_every_wish():
    text = (TOPICS / 'window-and-apps.md').read_text()
    assert len(text) <= min(MAX_TOPIC_CHARS, 5000)
    for wish in ('page app:<id>', 'how do I open this?', 'page_html', 'page_file', 'pc_open with app', 'pc_close', 'pc_files',
                 'Recycle Bin', 'pc_app_too_old', 'waiting', "I can't look at your screen yet", 'find ~ -iname'):
        assert wish in text, wish


@pytest.mark.parametrize('path', ['guide/topics/window-and-apps.md', 'guide/topics/workspaces-and-files.md', 'faces/templates/builder.yaml'])
def test_who_makes_a_page_reads_that_it_has_no_dialogs(path):
    text = ' '.join((TOPICS.parents[1] / path).read_text().split())
    assert 'Inside Bob a page has no confirm(), prompt() or print(); alert() is only a line in the page and does not stop the script.' in text
    assert "Ask questions in the page's own HTML." in text


def test_words_for_all_agents_do_not_promise_what_only_two_can_do():
    text = (TOPICS / 'window-and-apps.md').read_text()
    assert 'Moves can be undone' not in text and 'What pc_files moved can be undone' in text
    skill = (TOPICS.parents[1] / 'skills/bob.orientation/SKILL.md').read_text()
    assert 'faces: all' in skill and 'pc_window' not in skill and 'pc_files' not in skill and 'window-and-apps' in skill


@pytest.mark.parametrize('face', ['assistant', 'builder'])
def test_the_rule_against_a_false_no_is_in_the_prompt(face):
    rule = 'use the tool now. Say you cannot only after it said so.'
    assert rule in ' '.join((TOPICS.parents[1] / 'faces/templates' / f'{face}.yaml').read_text().split())
