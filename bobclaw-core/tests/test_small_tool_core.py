"""Windows-safe exercises of the registered tool loop and both tool adapters."""
import ast
import json
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from core.backends.claude_turn import ClaudeTurn
from core.backends.openai_codex import ChatOpenAICodex, wire_tools
from core.execution import pc_context, timer_context, workflow_context
from core.execution.agent_turn import StageContext
from core.execution.models import Authority
from core.faces.registry import FaceRegistry
from core.guide import effective_tools
from core.nodes import execute
from core.tools.registry import NATIVE_TOOLS
from core.tools.surface import tool_definition
from core.tools.wakes import WAKE_TOOL_NAMES
from test_cc2_claude_turn import FakeLink
from test_configured_catalog import configure, lane
from test_workflow_tools import model_args, native, proposing_face, setup


ASSISTANT_TOOLS = frozenset("""
    agents_models agent_model_set agent_model_clear projects_list project_read
    project_files_list project_files_read project_files_search project_git
    bob_installation bob_source_list bob_source_read bob_source_search workflows_catalog
    workflows_list workflows_get workflows_propose workflow_run_status workflow_run_events
    workflow_run_report workflow_run_message workflow_run_stop workflow_run_notifications
    wake_timer_set wake_timer_list wake_timer_cancel pc_run pc_read pc_write pc_list pc_open
    pc_info pc_local pc_task_finish pipe_call bob_guide skill_list skill_view get_server_time
    create_project list_backends create_team memory_save memory_recall memory_notebook memory_retire
    memory_correct conv_expand conv_search conversations_find conversations_read web_fetch
    web_search ask_operator result_read skill_manage pc_search pc_edit delegate pc_window pc_files pc_close
    calc units datetime_calc count handoff_status
""".split())
ASSISTANT_CORE = frozenset("""
    memory_save memory_recall memory_notebook memory_retire memory_correct bob_guide conv_search conv_expand
    ask_operator get_server_time skill_list skill_view bob_installation agents_models result_read
    delegate calc units datetime_calc count
""".split())
PLANNER_CORE = ASSISTANT_CORE - {'memory_correct', 'memory_retire', 'agents_models', 'delegate'}
HELPERS = {'bob_tool_call', 'bob_tool_definitions'}
MESSAGES = [{'role': 'user', 'content': 'Test the local tool path.'}]


@pytest.fixture
def configured(lane, monkeypatch):
    config = configure(lane, 'c')
    registry = FaceRegistry()
    monkeypatch.setattr('core.faces.registry.get_default_registry', lambda: registry)
    monkeypatch.setattr(execute, 'require_backend', lambda *args: None)
    monkeypatch.setattr('core.lane_config.require_backend', lambda *args: None)
    return config, registry


def call(name, arguments=None, *, dispatched=False):
    args = arguments if arguments is not None else {}
    if dispatched:
        name, args = 'bob_tool_call', {'name': name, 'arguments': args}
    return {'name': name, 'args': args, 'id': uuid4().hex}


class CodexPeer:
    def __init__(self, monkeypatch, calls=()):
        self.calls = calls
        self.requests = []
        model = ChatOpenAICodex(client=self)
        monkeypatch.setattr(execute, '_build_tool_model', lambda *a, **kw: model)

    async def complete(self, messages, *, tools, **kwargs):
        self.requests.append((messages, tools))
        first = len(self.requests) == 1
        return {'content': '' if first and self.calls else 'Finished.',
                'tool_calls': self.calls if first else [], 'reasoning': [],
                'model': 'fixture', 'requested_model': 'fixture', 'usage': {}}

    @property
    def results(self):
        return [row['content'] for row in self.requests[-1][0] if row['role'] == 'tool']

    @property
    def card(self):
        return json.loads(next(row['content'].split('\n', 1)[1] for row in self.requests[0][0]
                               if row['content'].startswith('Current runtime capability card:\n')))


@pytest.mark.parametrize('face, core', [('assistant', ASSISTANT_CORE), ('planner', PLANNER_CORE)])
@pytest.mark.parametrize('switch', ['on', 'off'])
async def test_chat_gpt_bindings_and_catalog(configured, monkeypatch, face, core, switch):
    lane_config, registry = configured
    if switch == 'off':
        configure(lane_config.root, 'c', BOB_SMALL_TOOL_CORE='0')
    peer = CodexPeer(monkeypatch)
    await execute._run_tool_loop(MESSAGES, 'openai_codex', face, None)
    permitted = {t.name for t in await effective_tools(registry, face)}
    assert not permitted & WAKE_TOOL_NAMES
    if face == 'assistant':
        assert permitted == ASSISTANT_TOOLS - WAKE_TOOL_NAMES
    definitions = peer.requests[0][1]
    wire, aliases = wire_tools(definitions)
    logical = {t['function']['name'] for t in definitions}
    assert logical == (core | HELPERS if switch == 'on' else permitted)
    card = peer.card
    assert 'native_tools' not in card and 'tool_glance' not in card
    tools = card['tools']
    assert tools['bound_count'] == len(logical)
    rows = [r for r in tools.get('catalog', '').splitlines() if not r.startswith('## ')]
    catalog = {row.split('(', 1)[0] for row in rows}
    assert len(rows) == len(catalog) == tools['catalog_count']
    assert (logical - HELPERS) | catalog == permitted
    assert not logical & catalog
    if switch == 'on':
        assert tools['mode'] == 'small_core'
        assert {tools['dispatcher'], tools['definitions']} <= {t['name'] for t in wire}
        assert not aliases
        assert 'project_files_read(project_id:str,path:str,offset?:int,max_bytes?:int)' in tools['catalog']
    else:
        assert tools['mode'] == 'direct' and not catalog
        assert aliases['bob_web_search'] == 'web_search'


@pytest.mark.parametrize('switch', ['on', 'off'])
async def test_workflow_stage_binding_still_uses_filter(configured, monkeypatch, switch):
    lane_config, _ = configured
    if switch == 'off':
        lane_config.values['BOB_SMALL_TOOL_CORE'] = '0'
    stage = StageContext(None, {}, {'coverage': {'limits': {'workflow_tool_rounds': 2}}},
                         {}, {'access': 'read'}, {}, 'planner')
    monkeypatch.setattr(stage, 'messages', lambda messages, tools: messages)
    async def model_call(model, messages):
        return await model.ainvoke(messages)
    monkeypatch.setattr(stage, 'model_call', model_call)
    peer = CodexPeer(monkeypatch)
    token = workflow_context.current.set(stage)
    try:
        assert await execute._run_tool_loop(MESSAGES, 'openai_codex', 'planner', None) == 'Finished.'
    finally:
        workflow_context.current.reset(token)
    names = {t['function']['name'] for t in peer.requests[0][1]}
    assert names == stage.bound_names == {
        'ask_operator', 'bob_guide', 'get_server_time', 'list_backends', 'memory_recall', 'skill_list', 'skill_view',
        'web_fetch', 'web_search', 'result_read', 'calc', 'units', 'datetime_calc', 'count',
    }


def example(schema, root):
    """Create neutral, schema-valid values before replacing the tool's side effects."""
    if '$ref' in schema:
        return example(root['$defs'][schema['$ref'].split('/')[-1]], root)
    if 'const' in schema:
        return schema['const']
    if 'enum' in schema:
        return schema['enum'][0]
    if 'anyOf' in schema:
        return example(schema['anyOf'][0], root)
    kind = schema.get('type')
    if kind == 'object':
        return {name: example(schema['properties'][name], root) for name in schema.get('required', ())}
    if kind == 'array':
        return [example(schema['items'], root) for _ in range(schema.get('minItems', 1))]
    if kind in {'integer', 'number'}:
        return schema.get('minimum', 1)
    return {'string': 'fixture', 'boolean': True, 'null': None}[kind]


@pytest.mark.parametrize('name', sorted(ASSISTANT_TOOLS))
async def test_all_52_tools_keep_arguments_and_outcome_in_both_modes(configured, monkeypatch, name):
    lane_config, registry = configured
    original = NATIVE_TOOLS[name]
    schema = tool_definition(original)['inputSchema']
    arguments = example(schema, schema)
    invoked = []

    async def receipt(**normalized):
        invoked.append((normalized, timer_context.call_id.get() is not None))
        return {'status': 'fixture_receipt', 'tool': name}

    monkeypatch.setitem(NATIVE_TOOLS, name, original.model_copy(update={'coroutine': receipt}))
    monkeypatch.setattr('core.tools.registry.pc_open_app', NATIVE_TOOLS['pc_open'])
    token = timer_context.current.set({'fixture': True})
    try:
        results = []
        for switch in ('0', '1'):
            lane_config.values['BOB_SMALL_TOOL_CORE'] = switch
            dispatched = switch == '1' and name not in ASSISTANT_CORE | WAKE_TOOL_NAMES
            peer = CodexPeer(monkeypatch, [call(name, arguments, dispatched=dispatched)])
            events = []
            assert await execute._run_tool_loop(MESSAGES, 'openai_codex', 'assistant', events.append) == 'Finished.'
            results.append(peer.results[0])
            assert [(e['phase'], e['tool']) for e in events if e['type'] == 'tool_activity'] == [
                ('start', name), ('result', name)]
            assert name in registry.get_allowed_tools('assistant')
        assert results[0] == results[1]
        assert len(invoked) == 2 and invoked[0] == invoked[1]
        assert invoked[0][1] == (name in WAKE_TOOL_NAMES)
    finally:
        timer_context.current.reset(token)


@pytest.mark.parametrize('name', sorted(ASSISTANT_CORE))
async def test_a_core_tool_sent_through_the_dispatcher_still_runs(configured, monkeypatch, name):
    original = NATIVE_TOOLS[name]
    schema = tool_definition(original)['inputSchema']
    arguments = example(schema, schema)
    invoked = []

    async def receipt(**normalized):
        invoked.append(normalized)
        return {'status': 'fixture_receipt', 'tool': name}

    monkeypatch.setitem(NATIVE_TOOLS, name, original.model_copy(update={'coroutine': receipt}))
    peer = CodexPeer(monkeypatch, [call(name, arguments, dispatched=True), call(name, arguments)])
    events = []
    assert await execute._run_tool_loop(MESSAGES, 'openai_codex', 'assistant', events.append) == 'Finished.'
    assert 'not available' not in peer.results[0] and peer.results[0] == peer.results[1]
    assert len(invoked) == 2 and invoked[0] == invoked[1]
    assert [(e['phase'], e['tool']) for e in events if e['type'] == 'tool_activity'] == [
        ('start', name), ('result', name)] * 2


async def test_dispatch_read_definition_validation_and_refusals(configured, monkeypatch):
    inspect = AsyncMock(return_value={'project_id': 'fixture'})
    monkeypatch.setattr('core.tools.inspection.call', inspect)
    peer = CodexPeer(monkeypatch, [
        call('project_read', {'project_id': 'fixture'}, dispatched=True),
        call('project_read', {'project_id': 123}, dispatched=True),
        call('project_read', [], dispatched=True),
        call('projec_read', dispatched=True),
        call('fs_delete', dispatched=True),
        call('wake_timer_set', dispatched=True),
        call('pc_run', dict(shell='cmd', argv=['/C', 'echo test'], cwd='C:/fixture',
                           timeout_s=5, request_key='tc1'), dispatched=True),
        call('bob_tool_definitions', {'names': ['project_read', 'fs_delete']}),
        call('bob_guide', {'topic': 'tools'}), call('bob_installation'),
    ])
    await execute._run_tool_loop(MESSAGES, 'openai_codex', 'assistant', None)
    read, invalid, invalid_object, unknown, denied, timer_denied, pc, definitions, guide, install = peer.results
    assert ast.literal_eval(read) == {'project_id': 'fixture'}
    assert json.loads(invalid.split('\nTool definition: ', 1)[1]) == tool_definition(NATIVE_TOOLS['project_read'])
    assert json.loads(invalid_object.split('\nTool definition: ', 1)[1]) == tool_definition(NATIVE_TOOLS['project_read'])
    assert 'Closest catalog names: project_read' in unknown
    assert denied == "Error: tool 'fs_delete' is not available"
    assert timer_denied == "Error: tool 'wake_timer_set' is not available"
    assert json.loads(pc)['error']['code'] == 'pc_context_unavailable'
    assert ast.literal_eval(definitions) == {'project_read': tool_definition(NATIVE_TOOLS['project_read']),
                                             'fs_delete': denied}
    assert 'project_read: [catalog]' in guide and 'bob_tool_definitions' in guide
    assert ast.literal_eval(install)['tool_surface']['catalog_count'] == 44
    assert [c.args for c in inspect.await_args_list] == [('project_read', {'project_id': 'fixture'}),
                                                        ('bob_installation', {})]

    configured[0].values['BOB_SMALL_TOOL_CORE'] = '0'
    direct = CodexPeer(monkeypatch, [call('fs_delete'), call('wake_timer_set'),
        call('pc_run', dict(shell='cmd', argv=['/C', 'echo test'], cwd='C:/fixture',
                           timeout_s=5, request_key='tc1'))])
    await execute._run_tool_loop(MESSAGES, 'openai_codex', 'assistant', None)
    assert direct.results == [denied, timer_denied, pc]


@pytest.mark.parametrize('dispatched', [False, True])
async def test_live_permission_refusal_after_binding(configured, monkeypatch, dispatched):
    lane_config, _ = configured
    lane_config.values['BOB_SMALL_TOOL_CORE'] = '1' if dispatched else '0'
    inspect = AsyncMock()
    monkeypatch.setattr('core.tools.inspection.call', inspect)
    peer = CodexPeer(monkeypatch, [call('project_read', {'project_id': 'fixture'}, dispatched=dispatched)])
    gate = execute.check_tool_access
    monkeypatch.setattr(execute, 'check_tool_access',
                        lambda face, name: gate(face, name) and not (peer.requests and name == 'project_read'))
    await execute._run_tool_loop(MESSAGES, 'openai_codex', 'assistant', None)
    assert peer.results == ["Error: tool 'project_read' is not available"]
    inspect.assert_not_awaited()


async def test_dispatched_workflow_proposal_keeps_owner_approval_card(configured, native, proposing_face, monkeypatch):
    runtime, _, _, _, _ = native
    peer = CodexPeer(monkeypatch, [call('workflows_propose', model_args(), dispatched=True)])
    await execute._run_tool_loop(MESSAGES, 'openai_codex', proposing_face, None)
    result = ast.literal_eval(peer.results[0])
    assert result['action']['proposal_digest'] == result['proposal']['digest']
    assert result['action']['proposal_id'] == result['proposal']['id']
    assert runtime.store.starts == 0


@pytest.mark.parametrize('mismatch', [False, True])
async def test_claude_exact_advertised_set_and_real_pc_wait(configured, monkeypatch, tmp_path, mismatch):
    from core.execution import pc

    monkeypatch.setenv('BOB_EXECUTION_BOUNDARY', 'worker')
    monkeypatch.setattr(pc.PC, 'task', AsyncMock(return_value={'id': 'fixture-task'}))
    monkeypatch.setattr('core.execution.owner.check_epoch', AsyncMock())
    row = {'id': 'fixture-approval', 'state': 'pending', 'expires_at': time.time() + 60,
           'receipt': None}

    async def fetchrow(sql, *args):
        if 'INSERT' in sql:
            return {**row, 'args_sha256': args[4]}
        return {**row, 'state': 'done', 'receipt': '{"stdout":"fixture"}'}

    pool = SimpleNamespace(fetchrow=AsyncMock(side_effect=fetchrow))
    monkeypatch.setattr('core.execution.chat_records.POOL', pool)
    transcript = tmp_path / 'claude-turns'
    transcript.mkdir()
    events, links = [], []
    arguments = dict(shell='cmd', argv=['/C', 'echo test'], cwd='C:/fixture',
                     timeout_s=5, request_key='tc1')

    def factory(**kwargs):
        # The catalogued tools are advertised by name too; anything else is a different surface.
        names = {'mcp__bob__' + name for name in ASSISTANT_TOOLS - WAKE_TOOL_NAMES | HELPERS}
        if mismatch:
            names.add('mcp__bob__shell_run')
        operations = [
            {'raw': {'type': 'system', 'subtype': 'init', 'tools': sorted(names)}},
            {'tools': [call('pc_run', arguments, dispatched=True)]},
            {'text': 'Finished.'},
        ]
        link = FakeLink(operations)
        links.append(link)

        def record(turn_id, kind, payload):
            with (transcript / (turn_id + '.jsonl')).open('a', encoding='utf-8') as stream:
                stream.write(json.dumps({'kind': kind, 'payload': payload}) + '\n')

        return ClaudeTurn(**kwargs, connector=link.connect, recorder=record)

    monkeypatch.setattr('core.backends.claude_turn.ClaudeTurn', factory)
    auth = Authority('lane', 'owner', 'owner', {}, 'portal', credential_epoch=1)
    token = pc_context.current.set({'authority': auth.as_dict(), 'face_id': 'assistant',
                                    'conversation_id': str(uuid4()), 'exp': time.time() + 60})
    try:
        answer = await execute._run_tool_loop(
            MESSAGES, 'claude_code', 'assistant', events.append, model_override='sonnet')
    finally:
        pc_context.current.reset(token)
    sent = {t['name']: t for t in links[0].value['tools']}
    assert set(sent) == ASSISTANT_TOOLS - WAKE_TOOL_NAMES | HELPERS
    listed = [t for name, t in sent.items() if name not in ASSISTANT_CORE | HELPERS]
    assert all(t['description'] == 'See the catalog.' and t['inputSchema'] == {'type': 'object'} for t in listed)
    assert len(json.dumps(listed)) < 6000
    assert links[0].responses[1]['result']['tools'] == links[0].value['tools']
    assert 'mcp__bob__bob_tool_call' in links[0].value['system']
    if mismatch:
        assert answer != 'Finished.'
        pool.fetchrow.assert_not_awaited()
    else:
        assert answer == 'Finished.'
        assert pool.fetchrow.await_count == 2
        waits = [e for e in events if e['type'] == 'builder_wait']
        assert [(e['waiting'], e['approval_id']) for e in waits] == [
            (True, 'fixture-approval'), (False, 'fixture-approval')]
        assert waits[0]['phase'] == 'approval'
        assert [e['tool'] for e in events if e['type'] == 'tool_activity'] == ['pc_run', 'pc_run']
        rows = [json.loads(line) for line in next(transcript.glob('*.jsonl')).read_text().splitlines()]
        calls = [r for r in rows if r['kind'] in {'tool_intent', 'tool_dispatch', 'tool_result'}]
        assert [r['payload']['name'] for r in calls] == ['pc_run'] * 3
        assert len({r['payload']['id'] for r in calls}) == 1
        assert json.loads(calls[-1]['payload']['content'])['result'] == {'stdout': 'fixture'}


async def test_dispatched_exception_still_stores_reply(configured, monkeypatch, tmp_path):
    from core.config import config
    from core.memory._db import init_schema
    from core.memory.event_log import SQLiteEventLog

    database = tmp_path / 'memory.sqlite'
    await init_schema(database)
    log = SQLiteEventLog(database)
    monkeypatch.setattr('core.memory.bootstrap.get_memory', lambda: SimpleNamespace(event_log=log))
    monkeypatch.setattr(config, 'MEMORY_ENABLED', True)
    monkeypatch.setattr(config, 'MEMORY_L1_EXTRACTION_ENABLED', False)
    monkeypatch.setattr(config, 'MEMORY_WRITER_ENABLED', False)
    monkeypatch.setattr('core.context.compactor.maybe_schedule_compaction', lambda state: None)
    monkeypatch.setattr(execute, '_check_escalation_pin', AsyncMock(return_value=None))
    monkeypatch.setattr('core.tools.inspection.call', AsyncMock(side_effect=RuntimeError('fixture fault')))
    peer = CodexPeer(monkeypatch, [call('project_read', {'project_id': 'fixture'}, dispatched=True)])
    result = await execute.execute_node(dict(task='Read the fixture.', backend='openai_codex',
        face_id='assistant', messages=[], user_id='fixture-owner', conversation_id='fixture-conversation'))
    assert result['error'] is None
    assert peer.results == ["Error executing 'project_read': fixture fault"]
    saved = [event.body async for event in log.replay()]
    assert len(saved) == 1 and saved[0]['assistant_response'] == 'Finished.'


@pytest.mark.parametrize('backend', ['claude_code', 'openai_codex'])
async def test_a_catalogued_tool_called_by_its_own_name_runs(configured, monkeypatch, backend):
    """On 2026-12-29 the Claude command line answered three such calls itself with "No such tool available"."""
    inspect = AsyncMock(return_value={'items': []})
    monkeypatch.setattr('core.tools.inspection.call', inspect)
    calls = [call('projects_list', {'limit': 5}), call('project_read', {}), call('fs_delete', {'path': 'x'})]
    events = []
    if backend == 'claude_code':
        monkeypatch.setenv('BOB_EXECUTION_BOUNDARY', 'worker')
        link = FakeLink([{'tools': [c]} for c in calls[:2]] + [{'text': 'Finished.'}])
        monkeypatch.setattr('core.backends.claude_turn.ClaudeTurn', lambda **kwargs: ClaudeTurn(
            **kwargs, connector=link.connect, recorder=lambda *a: None))
    else:
        peer = CodexPeer(monkeypatch, calls)
    assert await execute._run_tool_loop(MESSAGES, backend, 'assistant', events.append, **(
        {'model_override': 'sonnet'} if backend == 'claude_code' else {})) == 'Finished.'
    inspect.assert_awaited_once_with('projects_list', {'offset': 0, 'limit': 5})
    results = [e for e in events if e['type'] == 'tool_activity' and e['phase'] == 'result']
    assert [(e['tool'], e['ok']) for e in results][:2] == [('projects_list', True), ('project_read', False)]
    if backend == 'openai_codex':
        assert 'Tool definition: ' in peer.results[1]  # a wrong argument gets the schema, as through the dispatcher
        assert peer.results[2] == "Error: tool 'fs_delete' is not available"
