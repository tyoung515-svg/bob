"""FB F8: context breakdown per model call and tool stats per turn."""
import json

import pytest
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage

from core.nodes import execute
from core.tools import telemetry
from test_small_tool_core import CodexPeer, MESSAGES, call, configured  # noqa: F401
from test_configured_catalog import lane  # noqa: F401


def test_breakdown_splits_the_context():
    messages = [SystemMessage(content="s" * 100), HumanMessage(content="h" * 40),
                AIMessage(content="", tool_calls=[{"name": "calc", "args": {"expression": "1+1"}, "id": "a"}]),
                ToolMessage(content="r" * 300, tool_call_id="a", name="calc"), AIMessage(content="done")]
    parts = telemetry.breakdown(messages, 1000)
    assert parts["system_chars"] == 100 and parts["tool_result_chars"] == 300
    assert parts["conversation_chars"] == 44 and parts["tool_call_chars"] > 0
    assert parts["total_chars"] == sum(v for k, v in parts.items() if k.endswith("_chars") and k != "total_chars")
    assert parts["estimated_tokens"] == parts["total_chars"] // 4


@pytest.mark.asyncio
async def test_turn_emits_breakdown_and_saves_stats(configured, monkeypatch, tmp_path):
    monkeypatch.setenv("BOB_LANE_ROOT", str(tmp_path))
    CodexPeer(monkeypatch, [call('calc', {'expression': '2+2'}),
                            call('bob_tool_call', {'name': 'project_list', 'arguments': {}})])
    events = []
    await execute._run_tool_loop(MESSAGES, 'openai_codex', 'assistant', events.append)
    breakdowns = [e for e in events if e.get('type') == 'context_breakdown']
    # Both calls come in one round: two model calls.
    assert len(breakdowns) == 2 and breakdowns[0]['tool_schema_chars'] > 1000
    assert breakdowns[-1]['tool_result_chars'] > breakdowns[0]['tool_result_chars']
    stats = next(e for e in events if e.get('type') == 'tool_stats')
    assert stats['model_calls'] == 2 and stats['face'] == 'assistant'
    assert stats['tools']['calc']['calls'] == 1 and stats['tools']['calc']['via_catalog'] == 0
    assert stats['tools']['project_list']['via_catalog'] == 1
    assert 'calc' in stats['hot'] and 'project_list' not in stats['hot']
    saved = [json.loads(line) for f in (tmp_path / 'telemetry').glob('*.jsonl') for line in f.read_text().splitlines()]
    assert saved and saved[0]['tools'] == stats['tools']
    # Names and numbers only: no arguments or results.
    assert '2+2' not in json.dumps(saved)


def test_summary_suggests_hot_set_changes(tmp_path):
    folder = tmp_path / 'telemetry'
    folder.mkdir()
    rows = []
    for n in range(25):
        tools = {'memory_recall': {'calls': 1, 'failed': 0, 'ms': 5, 'result_chars': 10, 'model_chars': 10,
                                   'via_catalog': 0}}
        if n % 2:
            tools['project_list'] = {'calls': 1, 'failed': 0, 'ms': 5, 'result_chars': 10, 'model_chars': 10,
                                     'via_catalog': 1}
        rows.append({'face': 'assistant', 'model_calls': 2, 'peak_estimated_tokens': 7000 + n,
                     'hot': ['memory_recall', 'conv_expand'], 'tools': tools})
    (folder / 'tool-stats-2026-12.jsonl').write_text('\n'.join(json.dumps(r) for r in rows) + '\n')
    out = telemetry.summarize(folder)['assistant']
    assert out['turns'] == 25 and out['median_peak_tokens'] == 7012
    assert any(s.startswith('make project_list hot') for s in out['suggestions'])
    assert any(s.startswith('conv_expand is hot but unused') for s in out['suggestions'])
    assert not any('memory_recall' in s for s in out['suggestions'])


def test_save_is_off_without_a_lane_or_when_disabled(monkeypatch, tmp_path):
    monkeypatch.delenv("BOB_LANE_ROOT", raising=False)
    telemetry.save({'at': 0, 'tools': {}})
    monkeypatch.setenv("BOB_LANE_ROOT", str(tmp_path))
    monkeypatch.setenv("BOB_TELEMETRY", "0")
    telemetry.save({'at': 0, 'tools': {}})
    assert not (tmp_path / 'telemetry').exists()
