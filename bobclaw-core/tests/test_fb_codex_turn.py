"""FB F4: a codex_code seat in Bob's tool loop over the CC2 turn bridge.

The fake link speaks the real wire: it sends the start frame's tools back as
MCP tools/list, makes MCP tools/call requests like Codex 0.171 does (with
_meta.x-codex-turn-metadata.model), and emits `codex exec --json` events
(thread.started, item.started/completed mcp_tool_call + agent_message,
turn.completed with usage) checked against a live no-spend Codex 0.171 run.
"""
import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from langchain_core.tools import tool

from core.backends.codex_turn import CodexTurn, CodexTurnError, failure
from core.nodes import execute

MODEL = 'gpt-6.2-sol'


class CodexLink:
    """In-process peer for the worker turn socket, scripted like `codex exec --json`."""

    def __init__(self, steps):
        self.steps = steps
        self.reader = asyncio.StreamReader(limit=4 * 1024 * 1024 + 1)
        self.responses, self.pending, self.calls = [], {}, []
        self.value, self.task, self.stopped, self.serial = None, None, False, 0

    async def connect(self):
        return self.reader, self

    def feed(self, kind, event):
        self.reader.feed_data((json.dumps({'type': kind, 'event': event}) + '\n').encode())

    def write(self, data):
        value = json.loads(data)
        if 'version' in value:
            self.value = value
            self.task = asyncio.create_task(self.run())
        elif value['type'] == 'mcp':
            response = value['response']
            self.responses.append(response)
            future = self.pending.pop(response['id'], None)
            if future and not future.done():
                future.set_result(response)
        elif value['type'] == 'stop':
            self.stopped = True
            if self.task and not self.task.done():
                self.task.cancel()

    async def rpc(self, method, params):
        self.serial += 1
        future = asyncio.get_running_loop().create_future()
        self.pending[self.serial] = future
        self.feed('mcp', {'jsonrpc': '2.0', 'id': self.serial, 'method': method, 'params': params})
        return await future

    async def run(self):
        try:
            self.feed('cli', {'type': 'thread.started', 'thread_id': 'thread-fixture'})
            await self.rpc('initialize', {'protocolVersion': '2025-06-18'})
            listed = await self.rpc('tools/list', {})
            self.listed = listed['result']['tools']
            self.feed('cli', {'type': 'turn.started'})
            self.feed('cli', {'type': 'item.completed', 'item': {'id': 'w', 'type': 'error',
                                                                 'message': 'a warning, not a failure'}})
            for n, step in enumerate(self.steps):
                if 'fail' in step:
                    self.feed('cli', {'type': 'turn.failed', 'error': {'message': step['fail'], 'status': step.get('status')}})
                    return
                if 'text' in step:
                    self.feed('cli', {'type': 'item.completed', 'item': {'id': f'm{n}', 'type': 'agent_message',
                                                                         'text': step['text']}})
                    continue
                name, args = step['tool'], step.get('args', {})
                item = {'id': f't{n}', 'type': 'mcp_tool_call', 'server': 'bob', 'tool': name,
                        'arguments': args, 'result': None, 'error': None, 'status': 'in_progress'}
                self.feed('cli', {'type': 'item.started', 'item': item})
                response = await self.rpc('tools/call', {'name': name, 'arguments': args, '_meta': {
                    'callId': f'call_{n}', 'x-codex-turn-metadata': {'model': MODEL, 'turn_id': 'x'}}})
                self.calls.append((name, response))
                self.feed('cli', {'type': 'item.completed', 'item': {**item, 'status': 'completed',
                                                                     'result': response.get('result')}})
            self.feed('cli', {'type': 'turn.completed', 'usage': {
                'input_tokens': 1200, 'cached_input_tokens': 1000, 'output_tokens': 30,
                'reasoning_output_tokens': 4}})
        except asyncio.CancelledError:
            pass
        finally:
            self.reader.feed_data((json.dumps({'type': 'terminal', 'returncode': 0,
                'reason': 'cancelled' if self.stopped else None, 'cleanup': 'idle_proved'}) + '\n').encode())

    async def drain(self):
        await asyncio.sleep(0)

    def close(self):
        if self.task and not self.task.done():
            self.task.cancel()

    async def wait_closed(self):
        if self.task:
            await asyncio.gather(self.task, return_exceptions=True)


@pytest.fixture
def rig(monkeypatch):
    monkeypatch.setenv('BOB_EXECUTION_BOUNDARY', 'worker')
    # As in the CC2 rig: the suite's legacy roster stands in for a Bob-configured lane.
    monkeypatch.setattr('core.backends._lc_openai.claude_turns_enabled', lambda: True)
    monkeypatch.setattr('core.backends._lc_openai.codex_turns_enabled', lambda: True)
    monkeypatch.setattr(execute, 'require_backend', lambda *a: None)
    monkeypatch.setattr('core.lane_config.require_backend', lambda *a: None)
    records, frames, links, effects = [], [], [], []

    @tool
    async def get_server_time() -> str:
        """Return the fixed test time through the real tool loop."""
        effects.append('time')
        return 'fixed time'

    monkeypatch.setattr(execute, 'get_all_tools', AsyncMock(return_value=[get_server_time]))

    def install(steps):
        def factory(**kwargs):
            link = CodexLink(steps)
            links.append(link)
            return CodexTurn(**kwargs, connector=link.connect,
                             recorder=lambda tid, kind, payload: records.append((kind, payload)))
        monkeypatch.setattr('core.backends.codex_turn.CodexTurn', factory)

    async def run(steps, **kwargs):
        install(steps)
        return await execute._run_tool_loop([{'role': 'user', 'content': 'Read the time'}],
                                            'codex_code', 'assistant-tools', frames.append,
                                            model_override=MODEL, **kwargs)
    return SimpleNamespace(run=run, records=records, frames=frames, links=links, effects=effects)


async def test_codex_turn_runs_a_bob_tool_and_answers(rig):
    answer = await rig.run([{'tool': 'get_server_time'}, {'text': 'It is fixed time.'}])
    link = rig.links[0]
    assert answer == 'It is fixed time.'
    assert link.value['cli'] == 'codex' and link.value['profile'] == 'gpt' and link.value['model'] == MODEL
    assert [t['name'] for t in link.value['tools']] == ['get_server_time']
    assert link.listed == link.value['tools']
    assert rig.effects == ['time']
    assert link.calls[0][1]['result']['content'][0]['text'] == 'fixed time'
    kinds = [kind for kind, _ in rig.records]
    assert kinds.index('tool_intent') < kinds.index('tool_dispatch') < kinds.index('tool_result')
    assert ('start', {'selection': MODEL, 'tool_names': ['get_server_time'], 'cli': 'codex'}) in rig.records
    usage = next(e for e in rig.frames if e['type'] == 'model_usage')
    assert usage['backend'] == 'codex_code' and usage['input_tokens'] == 1200 and usage['output_tokens'] == 30
    assert usage['input_breakdown'] == {'fresh': 200, 'cache_read': 1000, 'cache_write': 0, 'model_calls': 0}
    observed = next(e for e in rig.frames if e['type'] == 'model_observation')
    assert observed['provider_reported_model'] == MODEL
    assert [e['tool'] for e in rig.frames if e['type'] == 'tool_activity'] == ['get_server_time'] * 2
    assert not any(kind == 'tool_unreached' for kind, _ in rig.records)


async def test_codex_failure_is_reported_in_plain_words(rig):
    answer = await rig.run([{'fail': 'unexpected status 401 Unauthorized: please log in again'}])
    assert 'sign-in' in answer
    assert ('signed_out', {}) not in rig.records


def test_failure_ignores_unrelated_text():
    assert failure('You have hit your usage limit').code == 'model_stopped'
    assert failure({'status': 429}).code == 'model_rate_limited'
    assert failure('stream disconnected before completion').code == 'model_stopped'
    assert failure(None).code == 'model_stopped'
    assert 'sign-in' in str(CodexTurnError(failure({'status': 401})))


def test_start_frame_and_invocation_contract(tmp_path):
    from core.worker import codex_turn_contract as contract
    turn = CodexTurn(model=MODEL, effort='high')
    value = turn.start_value('system text', [{'role': 'user', 'content': 'hi'}],
                             [{'name': 'get_server_time', 'description': 'd', 'inputSchema': {'type': 'object'}}], None)
    assert value['effort'] == 'high'
    argv = contract.invocation(value, tmp_path / 'requests', tmp_path / 'responses', tmp_path)
    joined = ' '.join(argv)
    assert argv[:2] == ['/usr/local/bin/codex', 'exec'] and argv[-1] == '-'
    assert '-s read-only' in joined and '--ephemeral' in joined and f'-m {MODEL}' in joined
    assert 'mcp_servers.bob.default_tools_approval_mode="approve"' in argv
    assert 'mcp_servers.bob.supports_parallel_tool_calls=false' in argv
    assert 'model_reasoning_effort="high"' in argv
    assert 'danger' not in joined and 'bypass' not in joined
    # Current Codex refuses -p gpt beside the lane's [profiles.gpt] table.
    assert 'model_provider="openai"' in argv and '-p' not in argv
    assert contract.profile_words('other') == ['-p', 'other']
    assert 'system text' in contract.input_text(value['system'], value['history'])
    for bad in ({**value, 'cli': 'claude'}, {**value, 'model': 'x y'}, {**value, 'profile': '../p'},
                {**value, 'effort': 'turbo'}, {**value, 'extra': 1}):
        with pytest.raises(ValueError):
            contract.validate_start(bad)
    assert 'effort' not in CodexTurn(model=MODEL, effort='bogus').start_value(
        's', [{'role': 'user', 'content': 'hi'}], [], None)


@pytest.mark.parametrize('mode, turn_reason, capable', [
    ('worker', None, True),
    ('worker', 'Codex turn service not provisioned; run the runtime upgrade', False),
    ('legacy', None, False)])
def test_lane_row_reports_tool_capable(monkeypatch, mode, turn_reason, capable):
    from core.lane_config import LaneBackend
    monkeypatch.setattr('core.lane_config.execution_mode', lambda: mode)
    row = LaneBackend('codex_code', 'cli', MODEL, turn_reason=turn_reason).row()
    assert row['tool_capable'] is capable
    assert ('tool_unavailable_reason' in row) is not capable
    if turn_reason:
        assert row['tool_unavailable_reason'] == turn_reason
    # Default construction never claims tools.
    assert LaneBackend('codex_code', 'cli', MODEL).row()['tool_capable'] is False


def test_turn_reason_follows_worker_provisioning(monkeypatch, tmp_path):
    from core import lane_config
    socket = tmp_path / 'claude-turn.sock'
    cfg = {'profiles': {'codex': {'argv': ['/usr/local/bin/codex']}}, 'codex_turns': True,
           'claude_turn_socket': str(socket)}
    monkeypatch.setattr('core.worker.contract.root_json', lambda path: cfg)
    monkeypatch.setattr(lane_config.Path, 'is_socket', lambda self: str(self) == str(socket))
    monkeypatch.setattr(lane_config, 'execution_mode', lambda: 'worker')
    values = {'BOB_WORKER_ID': 'fixture'}
    assert lane_config.codex_turn_reason(values) is None
    assert 'worker boundary' in lane_config.codex_turn_reason({})
    cfg['claude_turn_socket'] = '/run/bob-workers/fixture/migration-disabled-claude'
    assert 'turn service' in lane_config.codex_turn_reason(values)
    cfg['claude_turn_socket'] = str(socket)
    del cfg['codex_turns']
    assert 'not provisioned' in lane_config.codex_turn_reason(values)
    cfg['codex_turns'] = True
    cfg['profiles'] = {}
    assert 'profile missing' in lane_config.codex_turn_reason(values)
    monkeypatch.setattr(lane_config, 'execution_mode', lambda: 'legacy')
    assert 'worker boundary' in lane_config.codex_turn_reason(values)


def test_tool_gate_and_model_names(monkeypatch):
    from core.backends import _lc_openai
    from core.tools.surface import ToolSurface
    monkeypatch.setattr(_lc_openai, 'claude_turns_enabled', lambda: True)
    reason = [None]
    monkeypatch.setattr('core.lane_config.get_lane', lambda: type('Lane', (), {'values': {}})())
    monkeypatch.setattr('core.lane_config.codex_turn_reason', lambda values: reason[0])
    assert _lc_openai.tool_backend('codex_code') is True
    reason[0] = 'Codex turn service not provisioned; run the runtime upgrade'
    assert _lc_openai.tool_backend('codex_code') is False
    reason[0] = None
    monkeypatch.setattr(_lc_openai, 'claude_turns_enabled', lambda: False)
    assert _lc_openai.tool_backend('codex_code') is False
    surface = ToolSurface('assistant', 'codex_code', (), {}, {})
    assert surface.model_name('bob_tool_call') == 'mcp__bob__bob_tool_call'


from test_configured_catalog import lane  # noqa: E402,F401  (fixture)
from test_small_tool_core import ASSISTANT_CORE, HELPERS, MESSAGES, configured  # noqa: E402,F401


async def test_codex_seat_gets_the_bound_surface_and_a_catalog_call_runs(configured, monkeypatch):
    """Configured lane, real assistant face: the small core plus helpers is what Codex lists,
    and a catalog tool reached through bob_tool_call is dispatched by Bob."""
    import ast
    monkeypatch.setenv('BOB_EXECUTION_BOUNDARY', 'worker')
    monkeypatch.setattr('core.backends._lc_openai.codex_turns_enabled', lambda: True)
    inspect = AsyncMock(return_value={'project_id': 'fixture'})
    monkeypatch.setattr('core.tools.inspection.call', inspect)
    links, events = [], []
    steps = [{'tool': 'bob_tool_call', 'args': {'name': 'project_read', 'arguments': {'project_id': 'fixture'}}},
             {'tool': 'bob_tool_call', 'args': {'name': 'fs_delete', 'arguments': {}}},
             {'tool': 'get_server_time'},
             {'text': 'Finished.'}]

    def factory(**kwargs):
        link = CodexLink(steps)
        links.append(link)
        return CodexTurn(**kwargs, connector=link.connect, recorder=lambda *a: None)

    monkeypatch.setattr('core.backends.codex_turn.CodexTurn', factory)
    answer = await execute._run_tool_loop(MESSAGES, 'codex_code', 'assistant', events.append,
                                          model_override=MODEL)
    link = links[0]
    assert answer == 'Finished.'
    assert {t['name'] for t in link.value['tools']} == ASSISTANT_CORE | HELPERS
    assert link.listed == link.value['tools']
    assert 'mcp__bob__bob_tool_call' in link.value['system']
    texts = [response['result']['content'][0]['text'] for _, response in link.calls]
    assert ast.literal_eval(texts[0]) == {'project_id': 'fixture'}
    assert "tool 'fs_delete' is not available" in texts[1]
    assert inspect.await_args_list[0].args == ('project_read', {'project_id': 'fixture'})
    assert [e['tool'] for e in events if e['type'] == 'tool_activity' and e['phase'] == 'start'] == [
        'project_read', 'fs_delete', 'get_server_time']


@pytest.mark.parametrize('message,code', [
    ('Unexpected status 401: usage limit', 'model_auth_rejected'),
    ('Please log in again', 'model_auth_rejected'),
    ('You have hit your usage limit', 'model_usage_limit'),
    ('Quota exceeded', 'model_usage_limit'),
    ('Input exceeds the context window', 'model_context_limit'),
    ('Unexpected status: 429', 'model_rate_limited'),
    ('Rate limit reached', 'model_rate_limited'),
    ('stream disconnected before completion', 'model_provider_error'),
    ('High demand', 'model_provider_error'),
    ('The service is at capacity', 'model_provider_error'),
    ('Unexpected status 503', 'model_provider_error'),
    ('Model does not exist or you do not have access', 'model_missing'),
    ('Model is not supported', 'model_missing'),
])
def test_sentence_only_errors(message, code):
    for event in ({'type': 'error', 'message': message},
                  {'type': 'turn.failed', 'error': {'message': message}}):
        problem = failure(event)
        assert problem.code == code and message not in repr(problem)
    assert failure({'type': 'item.completed', 'message': message}).code == 'model_stopped'


async def test_reconnect_allows_success_or_retry(rig, monkeypatch):
    from core.backends.codex_code import _parse_events
    notice = {'type': 'error', 'message': 'Reconnecting... 1/1 (stream disconnected)'}
    assert not _parse_events(json.dumps(notice))['failed']
    class ReconnectingLink(CodexLink):
        async def run(self):
            self.feed('cli', notice)
            if len(rig.links) == 1:
                self.reader.feed_data(b'{"type":"terminal","returncode":1,"cleanup":"idle_proved"}\n')
            else:
                await super().run()

    async def connect():
        link = ReconnectingLink([{'text': 'Recovered'}])
        rig.links.append(link)
        return await link.connect()

    from core.execution import provider_retry
    from langchain_core.messages import HumanMessage
    monkeypatch.setattr(provider_retry, 'sleep', AsyncMock())
    turn = CodexTurn(model=MODEL, connector=connect, recorder=lambda *a: None)
    try:
        reply = await provider_retry.model_call(lambda: turn.ainvoke([HumanMessage(content='Hi')]))
        assert reply.content == 'Recovered' and len(rig.links) == 2
    finally:
        await turn.close()


async def test_codex_tool_before_failure_is_in_next_history(rig):
    reply = await rig.run([{'tool': 'get_server_time'}, {'fail': 'usage limit'}])
    assert reply.stopped_reason == 'model_usage_limit'
    ledger, = [f['text'] for f in rig.frames if f['type'] == 'tool_ledger']
    await rig.run([{'text': 'Done'}], ledgers=[ledger])
    assert json.dumps(rig.links[-1].value['history']).count('get_server_time | {} | ok') == 1
