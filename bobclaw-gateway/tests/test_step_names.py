"""The steps list: every tool an agent can call has words of its own."""
import json

import pytest

from core.execution.pc import OPERATIONS as PC_OPERATIONS
from core.tools import surface
from core.tools.registry import NATIVE_TOOLS
from live_replies import _FAMILIES, _LABELS, _PRESENT, Reply, tool_label

BUILDER_WAITS = {'fs_write', 'fs_edit', 'fs_delete', 'shell_run', 'checkpoint_restore', 'network_request',
                 'workspace_create', 'workspace_mount'}
TOOLS = sorted({*NATIVE_TOOLS, *PC_OPERATIONS, *BUILDER_WAITS, surface.bob_tool_call.name,
                surface.bob_tool_definitions.name, 'claude_bridge', 'mcp__bob__memory_save',
                'mcp__filesystem__read_text_file', 'mcp__browser__sequence', 'linked__notes_search'})


def step(tool, args=None, preview='', ok=True):
    reply = Reply('owner', 'c', 'r', 'owner', 'assistant')
    running = reply.tool(dict(type='tool_activity', phase='start', tool=tool, args=json.dumps(args or {})))
    done = reply.tool(dict(type='tool_activity', phase='result', tool=tool, ok=ok, elapsed_ms=5, preview=preview))
    assert reply.steps[-1]['text'] == done['step'] and reply.steps[-1]['ok'] == done['ok'] and not reply.kinds
    return running['step'], done['step'], done['ok']


@pytest.mark.parametrize('tool', TOOLS)
def test_every_tool_has_a_name(tool):
    """A new tool fails here until live_replies._LABELS says in plain words what it does."""
    label = tool_label(tool)
    assert label, f'{tool} has no label in live_replies._LABELS'
    assert label.split(' ')[0] in _PRESENT, f'{label!r} starts with a word that has no running form in _PRESENT'
    running, _, _ = step(tool)
    assert running and '_' not in running and running != 'Used a tool'


def test_labels_are_plain():
    for label in {*_LABELS.values(), *_FAMILIES.values()}:
        assert len(label) <= 45 and not any(c in label for c in '_().:'), label
        assert not {'workspace', 'repository', 'schema', 'face', 'lane', 'query', 'run'} & set(label.casefold().split()), label
    assert set(_LABELS) <= set(TOOLS), set(_LABELS) - set(TOOLS)


@pytest.mark.parametrize('kind, what', [('calendar', 'your calendar'), ('task', 'your tasks'), ('project', 'your projects'),
                                        ('app', 'your Library'), ('odd', 'your calendar or tasks'), (['x'], 'your calendar or tasks')])
def test_a_change_says_what_came_of_it(kind, what):
    args = dict(kind=kind, action='change', id='x', fields=dict(notes='n' * 900))
    done = str(dict(done=True, id='x', revision=4))
    waits = str(dict(done=False, waiting=True, approval_id='0f6b', summary='Waiting for you under Needs you.'))
    fault = str(dict(done=False, error=dict(code='changed', detail='This was changed on another device.')))
    assert step('work_change', args, done) == ('Changing ' + what, 'Changed ' + what, True)
    assert step('work_change', args, waits) == ('Changing ' + what, 'Asked to change ' + what, True)
    assert step('work_change', args, fault) == ('Changing ' + what, 'Could not change ' + what, False)
    assert step('work_change', args, 'Error executing', ok=False)[1:] == ('Could not change ' + what, False)


def test_a_cut_preview_still_tells_the_kind_but_nothing_else():
    reply = Reply('owner', 'c', 'r', 'owner', 'assistant')
    cut = json.dumps(dict(kind='calendar', fields=dict(notes='x' * 900)))[:400] + '…'
    assert reply.tool(dict(phase='start', tool='work_change', args=cut))['step'] == 'Changing your calendar'
    odd = '{"fields": {"title": "\\"kind\\": \\"secret words\\"'
    assert reply.tool(dict(phase='start', tool='work_change', args=odd))['step'] == 'Changing your calendar or tasks'


def test_reading_and_the_look():
    assert step('work_read', dict(kind='today')) == ('Looking at your day', 'Looked at your day', True)
    assert step('work_read', dict(kind='board'))[1] == 'Looked at your board'
    assert step('look_change', {}, "{'status': 'pending', 'approval_id': '0f'}")[1] == 'Asked to change how your Bob looks'
    assert step('look_change', {}, "{'revision': 4}") == ('Changing how your Bob looks', 'Changed how your Bob looks', True)
    assert step('look_undo', {}, "{'error': 'There are no more agent changes to undo.'}")[1:] == (
        'Could not change how your Bob looks', False)
    assert step('mcp__bob__work_change', dict(kind='task'), 'This call did not reach Bob', ok=False)[1] == 'Could not change your tasks'


def test_a_tool_nobody_knows_still_has_a_step():
    assert step('unknown')[1:] == ('Used a tool', True)
