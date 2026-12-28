"""FB F6: delegate runs helpers in parallel on the parent's seat with a reduced tool set."""
import json

import pytest

from core.nodes import execute
from core.tools import delegate as delegation
from test_small_tool_core import CodexPeer, MESSAGES, call, configured  # noqa: F401
from test_configured_catalog import lane  # noqa: F401

pytestmark = pytest.mark.asyncio


def names(tools):
    return {t['function']['name'] for t in tools}


async def test_delegate_runs_helpers_and_returns_their_results(configured, monkeypatch):
    peer = CodexPeer(monkeypatch, [call('delegate', {'tasks': [
        {'goal': 'Find where the config is read'}, {'goal': 'List the tests', 'context': 'repo at C:/work/app'}]})])
    reply = await execute._run_tool_loop(MESSAGES, 'openai_codex', 'assistant', None)
    assert str(reply).endswith('Finished.')
    parent_first, *helpers, parent_last = peer.requests
    assert len(helpers) == 2
    for messages, tools in helpers:
        prompt = next(m['content'] for m in messages if m['role'] == 'user')
        assert prompt.startswith(delegation.HELPER_NOTE)
        assert not names(tools) & {'delegate', 'ask_operator', 'memory_save'}
        # A helper starts fresh: no parent conversation.
        assert not any(m['content'] == MESSAGES[0]['content'] for m in messages)
    contexts = [next(m['content'] for m in h[0] if m['role'] == 'user') for h in helpers]
    assert any('repo at C:/work/app' in c for c in contexts)
    result = json.loads(peer.results[0])
    assert result['ok'] and [r['status'] for r in result['results']] == ['finished', 'finished']
    assert all(r['result'] == 'Finished.' for r in result['results'])
    assert 'delegate' in names(parent_first[1])


async def test_helpers_are_limited_to_the_parallel_setting(configured, monkeypatch):
    running = []
    peak = []
    original = execute._run_tool_loop

    async def tracked(*args, **kwargs):
        if delegation.depth.get() > 0:
            running.append(1)
            peak.append(len(running))
            import asyncio
            await asyncio.sleep(0.01)
            running.pop()
            return 'helper done'
        return await original(*args, **kwargs)
    monkeypatch.setattr(execute, '_run_tool_loop', tracked)
    monkeypatch.setattr(delegation, 'parallel_limit', lambda: 2)
    token = delegation.parent_turn.set(dict(face_id='assistant', backend='openai_codex', model_override=None,
                                            effort=None, writer=None))
    try:
        out = json.loads(await delegation.delegate.ainvoke({'tasks': [{'goal': f't{n}'} for n in range(5)]}))
    finally:
        delegation.parent_turn.reset(token)
    assert out['helpers'] == 5 and max(peak) == 2


async def test_helpers_cannot_delegate_again():
    token = delegation.parent_turn.set(dict(face_id='assistant', backend='x', writer=None))
    depth = delegation.depth.set(1)
    try:
        out = json.loads(await delegation.delegate.ainvoke({'tasks': [{'goal': 'x'}]}))
    finally:
        delegation.depth.reset(depth)
        delegation.parent_turn.reset(token)
    assert not out['ok'] and 'cannot delegate' in out['error']


async def test_one_failing_helper_keeps_the_others(configured, monkeypatch):
    async def flaky(messages, *args, **kwargs):
        if 'boom' in messages[0]['content']:
            raise RuntimeError('provider fell over')
        return 'fine'
    monkeypatch.setattr(execute, '_run_tool_loop', flaky)
    token = delegation.parent_turn.set(dict(face_id='assistant', backend='openai_codex', writer=None))
    try:
        out = json.loads(await delegation.delegate.ainvoke({'tasks': [{'goal': 'boom'}, {'goal': 'ok'}]}))
    finally:
        delegation.parent_turn.reset(token)
    assert [r['status'] for r in out['results']] == ['error', 'finished']
    assert 'provider fell over' in out['results'][0]['result']


# ── 2026-12-13: a task may choose another backend/model this lane can already run ──

from core import lane_config as lc  # noqa: E402
from core.backends.openai_codex import ReasoningEffort  # noqa: E402
from test_configured_catalog import configure, env_file  # noqa: E402


@pytest.fixture
def seats(lane, monkeypatch):
    """Real lane catalog: ChatGPT sign-in with three models (per-model efforts), DeepSeek
    (tool-capable, no effort) and Claude API (enrolled but not tool-capable)."""
    env_file(lane / 'providers.env', {'ANTHROPIC_API_KEY': 'fake-a', 'DEEPSEEK_API_KEY': 'fake-d'})
    cfg = configure(lane, 'b', ANTHROPIC_MODEL='lane-anthropic-model', DEEPSEEK_MODEL='lane-deepseek-model',
                    OPENAI_CODEX_MODEL='gpt-a', OPENAI_CODEX_MODELS=json.dumps(['gpt-a', 'gpt-b', 'gpt-c']),
                    OPENAI_CODEX_REASONING_EFFORTS=json.dumps({'gpt-a': ['low', 'high'], 'gpt-b': ['low', 'high'],
                                                               'gpt-c': ['low']}))
    rows = {name: row.row() for name, row in cfg.backends.items()}
    # The shapes delegate validates against, as the catalog publishes them.
    assert rows['openai_codex']['models'] == ['gpt-a', 'gpt-b', 'gpt-c'] and rows['openai_codex']['available']
    assert rows['openai_codex']['reasoning_efforts'] == {'gpt-a': ('low', 'high'), 'gpt-b': ('low', 'high'),
                                                         'gpt-c': ('low',)}
    assert rows['deepseek_v4_flash']['tool_capable'] and rows['deepseek_v4_flash']['models'] == ['lane-deepseek-model']
    assert not rows['claude_api']['tool_capable'] and rows['claude_api']['available']
    calls = []

    async def recorded(messages, backend, face_id, writer, **kwargs):
        goal = messages[0]['content'].split('Task: ', 1)[1].split('\n', 1)[0]
        calls.append(dict(goal=goal, backend=backend, face_id=face_id, **kwargs))
        if goal == 'boom':
            raise RuntimeError('provider fell over')
        return f'{goal} done on {backend}/{kwargs.get("model_override")}'
    monkeypatch.setattr(execute, '_run_tool_loop', recorded)

    async def plain(messages, backend, model_override, writer, **kwargs):
        # The tool-less path: one plain model call, no tools bound.
        goal = messages[0]['content'].split('Task: ', 1)[1].split('\n', 1)[0]
        calls.append(dict(goal=goal, backend=backend, plain=True, model_override=model_override,
                          prompt=messages[0]['content'], **kwargs))
        if goal == 'boom':
            raise RuntimeError('plain provider fell over')
        return f'{goal} answered plainly on {backend}/{model_override}'
    monkeypatch.setattr(execute, '_stream_and_collect', plain)
    return calls


async def run_delegate(tasks, **parent):
    seat = dict(face_id='assistant', backend='openai_codex', model_override='gpt-a',
                effort=ReasoningEffort('high'), writer=None)
    seat.update(parent)
    token = delegation.parent_turn.set(seat)
    try:
        return seat, json.loads(await delegation.delegate.ainvoke({'tasks': tasks}))
    finally:
        delegation.parent_turn.reset(token)


async def test_chosen_seats_reach_the_tool_loop_and_are_reported(seats):
    parent, out = await run_delegate([
        {'goal': 'mine'}, {'goal': 'cheap', 'backend': 'deepseek_v4_flash'},
        {'goal': 'other gpt', 'model': 'gpt-b'}, {'goal': 'small gpt', 'backend': 'openai_codex', 'model': 'gpt-c'}])
    by_goal = {c['goal']: c for c in seats}
    assert by_goal['mine']['backend'] == 'openai_codex' and by_goal['mine']['model_override'] == 'gpt-a'
    assert by_goal['mine']['effort'] is parent['effort']
    cheap = by_goal['cheap']
    assert (cheap['backend'], cheap['model_override'], cheap['face_id']) == ('deepseek_v4_flash', 'lane-deepseek-model', 'assistant')
    assert 'effort' not in cheap  # DeepSeek has no effort levels
    other = by_goal['other gpt']
    assert (other['backend'], other['model_override']) == ('openai_codex', 'gpt-b')
    assert isinstance(other['effort'], ReasoningEffort) and other['effort'].requested == 'high'
    assert other['effort'] is not parent['effort']
    small = by_goal['small gpt']
    assert small['model_override'] == 'gpt-c' and 'effort' not in small  # gpt-c offers only low
    results = out['results']
    assert [r['status'] for r in results] == ['finished'] * 4
    assert [(r['backend'], r['model']) for r in results] == [
        ('openai_codex', 'gpt-a'), ('deepseek_v4_flash', 'lane-deepseek-model'),
        ('openai_codex', 'gpt-b'), ('openai_codex', 'gpt-c')]
    assert results[0]['effort'] == 'high' and results[2]['effort'] == 'high'
    assert results[1]['effort_dropped'] == 'high' and results[3]['effort_dropped'] == 'high'
    assert results[1]['result'] == 'cheap done on deepseek_v4_flash/lane-deepseek-model'


async def test_omitted_choice_is_exactly_the_parent_seat(seats):
    writer_events = []
    for parent in (dict(model_override=None, effort=None, backend='deepseek_v4_flash'),
                   dict(model_override='gpt-a', effort=ReasoningEffort('low'), writer=writer_events.append)):
        seats.clear()
        seat, out = await run_delegate([{'goal': 'a'}, {'goal': 'b', 'context': 'c'}], **parent)
        for call_ in seats:
            assert call_['backend'] == seat['backend'] and call_['model_override'] == seat['model_override']
            if seat['effort']:
                assert call_['effort'] is seat['effort']
            else:
                assert 'effort' not in call_
            assert set(call_) == {'goal', 'backend', 'face_id', 'model_override'} | ({'effort'} if seat['effort'] else set())
        assert [r['status'] for r in out['results']] == ['finished', 'finished']
    # With no parent override, the reported model is the lane row's model for that backend.
    seats.clear()
    _, out = await run_delegate([{'goal': 'x'}], model_override=None, effort=None, backend='deepseek_v4_flash')
    assert out['results'][0]['model'] == 'lane-deepseek-model' and 'effort' not in out['results'][0]


async def test_unrunnable_choice_fails_only_that_task(seats, lane):
    _, out = await run_delegate([
        {'goal': 'unknown', 'backend': 'gemini_pro'}, {'goal': 'bad model', 'model': 'gpt-z'},
        {'goal': 'fine', 'backend': 'deepseek_v4_flash'}, {'goal': 'mine'}])
    assert [c['goal'] for c in seats] == ['fine', 'mine']  # refused tasks never reach a model
    statuses = [r['status'] for r in out['results']]
    assert statuses == ['error', 'error', 'finished', 'finished']
    unknown, bad = (r['result'] for r in out['results'][:2])
    assert 'gemini_pro' in unknown and 'not configured' in unknown
    assert 'gpt-z' in bad
    for text in (unknown, bad):
        assert 'deepseek_v4_flash (lane-deepseek-model)' in text and 'openai_codex (gpt-a, gpt-b, gpt-c)' in text
        assert 'claude_api (lane-anthropic-model; no tools)' in text
    assert out['results'][0]['requested'] == {'backend': 'gemini_pro'}
    assert out['results'][2]['result'] == 'fine done on deepseek_v4_flash/lane-deepseek-model'
    # An entitlement the owner switched off is unavailable, not substituted.
    configure(lane, 'b', ANTHROPIC_MODEL='m', DEEPSEEK_MODEL='lane-deepseek-model', OPENAI_CODEX_MODEL='gpt-a',
              BOB_UNAVAILABLE_BACKENDS='deepseek_v4_flash')
    seats.clear()
    _, out = await run_delegate([{'goal': 'lapsed', 'backend': 'deepseek_v4_flash'}, {'goal': 'mine'}])
    assert [r['status'] for r in out['results']] == ['error', 'finished']
    assert 'entitlement_lapsed' in out['results'][0]['result'] and [c['goal'] for c in seats] == ['mine']


async def test_choice_needs_a_configured_lane(seats, monkeypatch):
    monkeypatch.setenv('BOB_ROSTER_FILE', '/nonexistent/roster.yaml')
    _, out = await run_delegate([{'goal': 'cheap', 'backend': 'deepseek_v4_flash'}, {'goal': 'mine'}])
    assert [r['status'] for r in out['results']] == ['error', 'finished']
    assert 'configured lane' in out['results'][0]['result']
    assert [c['goal'] for c in seats] == ['mine'] and seats[0]['model_override'] == 'gpt-a'


async def test_a_faulting_chosen_helper_keeps_the_others(seats):
    _, out = await run_delegate([
        {'goal': 'boom', 'backend': 'deepseek_v4_flash'}, {'goal': 'kept', 'model': 'gpt-b'},
        {'goal': 'also kept'}, {'goal': 'refused', 'backend': 'nope'}])
    results = out['results']
    assert [r['status'] for r in results] == ['error', 'finished', 'finished', 'error']
    assert results[0]['result'] == 'RuntimeError: provider fell over'
    assert (results[0]['backend'], results[0]['model']) == ('deepseek_v4_flash', 'lane-deepseek-model')
    assert results[1]['result'] == 'kept done on openai_codex/gpt-b' and results[1]['model'] == 'gpt-b'
    assert results[2]['result'] == 'also kept done on openai_codex/gpt-a'
    assert 'nope' in results[3]['result']


async def test_chosen_seat_through_the_real_tool_loop(configured, monkeypatch):
    """End to end: the parent's real loop dispatches delegate; the helper's loop builds DeepSeek."""
    peer = CodexPeer(monkeypatch, [call('delegate', {'tasks': [
        {'goal': 'Look it up cheaply', 'backend': 'deepseek_v4_flash'}, {'goal': 'Mine'}]})])
    built = []
    model = execute._build_tool_model()
    monkeypatch.setattr(execute, '_build_tool_model', lambda *a, **kw: built.append((a, kw)) or model)
    reply = await execute._run_tool_loop(MESSAGES, 'openai_codex', 'assistant', None)
    assert str(reply).endswith('Finished.')
    assert sorted(built, key=str) == sorted([(('openai_codex',), {}), (('deepseek_v4_flash',), {'model_override': 'lane-deepseek-model'}),
                                            (('openai_codex',), {})], key=str)
    result = json.loads(peer.results[0])
    assert [(r['backend'], r['model'], r['status']) for r in result['results']] == [
        ('deepseek_v4_flash', 'lane-deepseek-model', 'finished'), ('openai_codex', None, 'finished')]


async def test_models_topic_shows_which_choices_can_run_helpers(seats, monkeypatch):
    from core.faces.registry import FaceRegistry
    from core.guide import render
    registry = FaceRegistry()
    monkeypatch.setattr('core.faces.registry.get_default_registry', lambda: registry)
    text = (await render('models', registry=registry, face_id='assistant'))['content']
    assert 'deepseek_v4_flash: model=lane-deepseek-model, kind=cloud, available=true, tools=true' in text
    assert 'claude_api: model=lane-anthropic-model, kind=cloud, available=true, tools=false' in text
    agents = (await render('agents', registry=registry, face_id='assistant'))['content']
    assert 'unless the task names a backend and/or model' in agents


async def test_tool_less_choice_runs_without_tools_and_says_so(seats):
    _, out = await run_delegate([{'goal': 'summarise', 'backend': 'claude_api', 'context': 'the facts'},
                                 {'goal': 'mine'}])
    plain, mine = sorted(seats, key=lambda c: c['goal'] != 'summarise')
    assert plain['plain'] and (plain['backend'], plain['model_override']) == ('claude_api', 'lane-anthropic-model')
    assert 'effort' not in plain  # the plain call carries effort only for openai_codex
    assert 'the facts' in plain['prompt'] and delegation.TOOLLESS_NOTE in plain['prompt']
    assert 'plain' not in mine and mine['backend'] == 'openai_codex'
    first, second = out['results']
    assert first['status'] == 'finished' and first['tools'] is False
    assert first['note'] == "ran without tools: this provider cannot run Bob's tools"
    assert first['result'] == 'summarise answered plainly on claude_api/lane-anthropic-model'
    assert first['effort_dropped'] == 'high' and (first['backend'], first['model']) == ('claude_api', 'lane-anthropic-model')
    assert 'tools' not in second and second['result'] == 'mine done on openai_codex/gpt-a'


async def test_a_faulting_tool_less_helper_keeps_the_others(seats):
    _, out = await run_delegate([{'goal': 'boom', 'backend': 'claude_api'}, {'goal': 'kept', 'backend': 'deepseek_v4_flash'},
                                 {'goal': 'plain kept', 'backend': 'claude_api'}])
    results = out['results']
    assert [r['status'] for r in results] == ['error', 'finished', 'finished']
    assert results[0]['result'] == 'RuntimeError: plain provider fell over' and results[0]['tools'] is False
    assert results[1]['result'] == 'kept done on deepseek_v4_flash/lane-deepseek-model' and 'tools' not in results[1]
    assert results[2]['result'] == 'plain kept answered plainly on claude_api/lane-anthropic-model'
