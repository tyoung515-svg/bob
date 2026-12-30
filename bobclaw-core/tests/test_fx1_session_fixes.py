"""Faults found while using a 0.99.2 development build."""
import os

import pytest

from core import inspection


def root_only():
    if os.name == 'posix' and os.getuid() != 0:
        pytest.skip('installed source ownership fixture requires root')


def test_source_search_says_so_when_it_leaves_unprotected_files_out(tmp_path):
    # On one install all source files were mode 0664, every one was left out
    # without a word and each search answered "no matches, nothing incomplete".
    root_only()
    (tmp_path / 'good.py').write_bytes(b'nothing here\n')
    bad = tmp_path / 'shared.py'
    bad.write_bytes(b'needle\n')
    os.link(bad, tmp_path / 'twin.py')  # a second name: the one unprotected state Windows can make
    out = inspection.source_search(tmp_path, 'needle')
    coverage = out['search_incomplete']
    assert out['matches'] == [] and out['truncated'] is True
    assert coverage['reasons'] == ['source_protection_required']
    assert coverage['searched_files'] == 1 and coverage['known_candidate_files'] == 3
    assert set(coverage['unsearched_examples']) == {'shared.py', 'twin.py'}
    assert '2 files were not searched' in coverage['message']
    assert 'does not mean the text is absent' in coverage['message']
    assert 'Narrow the folder' not in coverage['message']


@pytest.mark.skipif(os.name != 'posix', reason='file modes')
def test_source_search_reports_group_writable_files_as_unsearched(tmp_path):
    root_only()
    for name in ('a.py', 'b.py'):
        (tmp_path / name).write_bytes(b'needle\n')
        os.chmod(tmp_path / name, 0o664)
    (tmp_path / 'c.py').write_bytes(b'needle\n')
    os.chmod(tmp_path / 'c.py', 0o644)
    out = inspection.source_search(tmp_path, 'needle')
    assert [match['path'] for match in out['matches']] == ['c.py']
    assert out['search_incomplete']['reasons'] == ['source_protection_required']
    assert out['search_incomplete']['searched_files'] == 1


def test_source_search_keeps_the_narrowing_advice_for_a_limit(tmp_path, monkeypatch):
    root_only()
    (tmp_path / 'a.py').write_bytes(b'hit\n')
    (tmp_path / 'b.py').write_bytes(b'hit\n')
    os.link(tmp_path / 'b.py', tmp_path / 'c.py')
    (tmp_path / 'd.py').write_bytes(b'x' * 64)
    monkeypatch.setattr(inspection, 'SOURCE_SEARCH_FILE_BYTES', 8)
    message = inspection.source_search(tmp_path, 'hit')['search_incomplete']['message']
    assert 'not protected' in message and 'Narrow the folder path or glob' in message


# --- the Claude turn: tool uses the CLI answered itself, and what the input count is made of ---

from test_cc2_claude_turn import rig, _lane_configured_by_bob  # noqa: E402,F401  (the scripted CLI rig)
from cc2_fake_cli import MODEL  # noqa: E402


def announced(identity, name, args=None):
    return {'raw': {'type': 'assistant', 'message': {'model': MODEL, 'content': [
        {'type': 'tool_use', 'id': identity, 'name': name, 'input': args or {}}]}}}


def cli_answer(identity, text, **extra):
    # The shape Claude Code prints for a tool use it rejects before any MCP request.
    return {'raw': {'type': 'user', 'message': {'role': 'user', 'content': [
        {'type': 'tool_result', 'tool_use_id': identity, 'is_error': True, 'content': text, **extra}]}}}


@pytest.mark.asyncio
async def test_a_tool_use_the_cli_rejects_is_recorded_and_shown(rig):
    refusal = '<tool_use_error>Error: No such tool available: memory_save</tool_use_error>'
    answer = await rig.run([announced('toolu_1', 'memory_save', {'content': 'the owner said so'}),
                            cli_answer('toolu_1', refusal),
                            announced('toolu_2', 'mcp__bob__get_server_time'),
                            cli_answer('toolu_2', [{'type': 'text', 'text': 'Input\x07 validation failed'}]),
                            {'text': 'The memory tool was not available.'}])
    assert answer == 'The memory tool was not available.' and not rig.effects
    unreached = [p for _, kind, p in rig.records if kind == 'tool_unreached']
    assert unreached == [
        {'id': 'toolu_1', 'cli_name': 'memory_save', 'bound': False, 'reason': 'refused_by_cli', 'cli_answer': refusal},
        {'id': 'toolu_2', 'cli_name': 'mcp__bob__get_server_time', 'bound': True, 'reason': 'refused_by_cli',
         'cli_answer': 'Input  validation failed'}]
    assert 'the owner said so' not in str(unreached)
    shown = [e for e in rig.frames if e['type'] == 'tool_activity']
    assert [(e['tool'], e['ok']) for e in shown] == [('memory_save', False), ('mcp__bob__get_server_time', False)]
    assert 'did not reach Bob (refused by cli): <tool_use_error>' in shown[0]['preview']
    ended = next(p for _, kind, p in rig.records if kind == 'ended')
    assert ended['unreached_tools'] == 2 and ended['had_tool'] is False and ended['status'] == 'completed'


@pytest.mark.asyncio
async def test_a_wrong_name_for_a_tool_that_ran_is_recorded_but_no_failed_step(rig):
    refusal = '<tool_use_error>Error: No such tool available: get_server_time</tool_use_error>'
    await rig.run([announced('toolu_1', 'get_server_time', {'zone': 'x'}), cli_answer('toolu_1', refusal),
                   {'tools': [{'name': 'get_server_time'}]}, {'text': 'Done'}])
    assert [p['cli_answer'] for _, kind, p in rig.records if kind == 'tool_unreached'] == [refusal]
    assert all(e.get('ok') is not False for e in rig.frames if e['type'] == 'tool_activity')


@pytest.mark.asyncio
async def test_a_denied_and_an_unanswered_tool_use_are_told_apart(rig):
    answer = await rig.run([announced('toolu_d', 'mcp__bob__get_server_time'), announced('toolu_n', 'Bash'),
                            {'text': 'Done'}])
    assert answer == 'Done'
    # The scripted result carries no permission_denials; feed one through the same method.
    turn = rig.turns[-1]
    turn.remaining_tools = [{'name': 'get_server_time', 'args': {}, 'id': 'toolu_d', 'cli_name': 'mcp__bob__get_server_time'}]
    turn.report_unreached({'permission_denials': [{'tool_name': 'mcp__bob__get_server_time', 'tool_use_id': 'toolu_d'}]})
    reasons = [(p['cli_name'], p['reason']) for _, kind, p in rig.records if kind == 'tool_unreached']
    assert reasons == [('mcp__bob__get_server_time', 'not_sent'), ('Bash', 'not_sent'),
                       ('mcp__bob__get_server_time', 'permission_denied')]


@pytest.mark.asyncio
async def test_tools_that_ran_are_never_reported_as_unreached(rig):
    answer = await rig.run([{'tools': [{'name': 'get_server_time'}, {'name': 'get_server_time'}]},
                            {'tools': [{'name': 'get_server_time'}]}, {'text': 'Done'}])
    assert answer == 'Done' and rig.effects == ['time'] * 3
    assert not [p for _, kind, p in rig.records if kind == 'tool_unreached']
    assert next(p for _, kind, p in rig.records if kind == 'ended')['unreached_tools'] == 0
    assert all(e.get('ok') is not False for e in rig.frames if e['type'] == 'tool_activity')


@pytest.mark.asyncio
async def test_a_bridge_call_that_arrives_before_its_announcement_is_not_reported(rig):
    await rig.run([{'text': 'x'}])
    turn = rig.turns[-1]
    turn.unmatched_calls = ['get_server_time']
    turn.remaining_tools = [{'name': 'get_server_time', 'args': {}, 'id': 'late', 'cli_name': 'mcp__bob__get_server_time'}]
    before = len(rig.records)
    turn.report_unreached({'permission_denials': [{'tool_use_id': ['unhashable']}, 'x']})
    turn.report_unreached({'permission_denials': 'not a list'})
    assert len(rig.records) == before and turn.unmatched_calls == [] and turn.remaining_tools == []


@pytest.mark.asyncio
async def test_usage_keeps_what_the_input_count_is_made_of(rig):
    await rig.run([{'text': 'Hello'}])
    usage = next(p for _, kind, p in rig.records if kind == 'usage')
    assert usage['input_tokens'] == 14 and usage['output_tokens'] == 7 and usage['total_tokens'] == 21
    assert usage['input_breakdown'] == {'fresh': 11, 'cache_read': 3, 'cache_write': 0, 'model_calls': 0}
    frame = next(e for e in rig.frames if e['type'] == 'model_usage')
    assert frame['input_breakdown']['cache_read'] == 3 and frame['input_tokens'] == 14


@pytest.mark.asyncio
async def test_a_broken_cli_answer_does_not_cost_the_reply(rig):
    answer = await rig.run([announced('toolu_x', 'memory_save'),
                            {'raw': {'type': 'user', 'message': 'not a dict'}} ,
                            {'raw': {'type': 'user', 'message': {'content': [{'type': 'tool_result', 'is_error': True,
                                                                                'tool_use_id': 7, 'content': {'a': 1}}, 'x', None]}}},
                            {'text': 'Still answered'}])
    assert answer == 'Still answered'
    assert [p['reason'] for _, kind, p in rig.records if kind == 'tool_unreached'] == ['not_sent']
