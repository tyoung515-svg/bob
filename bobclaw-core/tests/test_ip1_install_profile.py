import json
import os
import time
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

from aiohttp import web
from langchain_core.messages import AIMessage
import pytest
import tiktoken

from core import inspection, install_profile
from core.execution import api, wake_context, workflow_context
from core.execution.models import Authority
from core.execution.wake_store import WakeScope
from test_configured_catalog import configure, lane


@pytest.mark.parametrize('environment,version,interop,expected', [
    ({}, 'Linux version 6.6.1-microsoft-standard-WSL2', False, ('pc', 'detection')),
    ({'WSL_DISTRO_NAME': 'Bob'}, '', False, ('pc', 'detection')),
    ({}, '', True, ('pc', 'detection')),
    ({}, 'Linux version 6.8.0-generic', False, ('server', 'detection')),
    ({'BOB_INSTALL_KIND': 'server'}, 'microsoft-standard-WSL2', True, ('server', 'deployment')),
    ({'BOB_INSTALL_KIND': 'pc'}, 'Linux version 6.8.0-generic', False, ('pc', 'deployment')),
])
def test_detect_kind(environment, version, interop, expected):
    read_version = Mock(return_value=version)
    has_interop = Mock(return_value=interop)
    assert install_profile.detect_kind(environment, read_version, has_interop) == expected
    if expected[1] == 'deployment':
        read_version.assert_not_called()
        has_interop.assert_not_called()


@pytest.fixture
def runtime(lane, monkeypatch):
    configure(lane, 'c', BOB_LANE_DEFAULT_BACKEND='deepseek_v4_flash')
    monkeypatch.setattr(install_profile, '_last_poll', {})
    monkeypatch.setattr(install_profile, '_host_profile', lambda: ('pc', 'detection', 'bob-pc'))
    monkeypatch.setattr(install_profile, 'build_version', lambda: {'build_id': '0.99.2', 'git_rev': 'fixture'})
    monkeypatch.setattr('core.linked_server.current_snapshot', lambda: None)
    return api.lane_id()


def test_profile_uses_live_enrollment_without_exposing_snapshot(runtime, monkeypatch):
    first = install_profile.profile()
    assert first == {'kind': 'pc', 'kind_source': 'detection', 'host': 'bob-pc',
                     'lane': runtime, 'build_id': '0.99.2', 'linked_server_enrolled': False}
    monkeypatch.setattr('core.linked_server.current_snapshot', lambda: {'url': 'private-endpoint'})
    assert install_profile.profile() == {**first, 'linked_server_enrolled': True}


async def test_vouched_native_poll_ages_and_stays_owner_scoped(runtime, monkeypatch):
    from core.config import config
    from core.permissions import execution_vouch

    secret = 'ip1-test-only'
    now, monotonic = time.time(), 1000
    monkeypatch.setattr(config, 'BOBCLAW_SECRET', secret)
    monkeypatch.setattr('core.execution.owner.owner_mapping', lambda owner: owner in {'owner', 'other'})
    monkeypatch.setattr('core.execution.owner.check_epoch', AsyncMock())
    monkeypatch.setattr(install_profile, 'time', SimpleNamespace(time=lambda: now, monotonic=lambda: monotonic))
    pool = SimpleNamespace(execute=AsyncMock(), fetch=AsyncMock(return_value=[]))

    async def ask(owner, *, token_type='portal', args=None, signed=True):
        auth = Authority(runtime, owner, owner, {}, token_type, policy_epoch=api.policy_epoch(secret))
        envelope = {'operation': 'pc.pending', 'authority': auth.as_dict(), 'args': args or {},
                    'iat': int(now), 'exp': int(now)+30}
        proof = execution_vouch(envelope, secret) if signed else '0'*64
        return await api.command(SimpleNamespace(
            app={api.SERVICE_KEY: SimpleNamespace(store=SimpleNamespace(pool=pool))},
            match_info={'operation': 'pc.pending'}, json=AsyncMock(return_value={'envelope': envelope, 'vouch': proof})))

    status = lambda owner: install_profile.pc_connection(runtime, owner)
    assert status('owner')['connected'] is False and status('owner')['last_seen'] is None
    assert status(None)['connected'] is None
    assert (await ask('owner', token_type='human')).status == 403
    assert (await ask('owner', signed=False)).status == 403
    assert (await ask('owner', args={'unexpected': True})).status != 200
    assert status('owner')['last_seen'] is None
    assert (await ask('other')).status == 200
    assert status('other')['connected'] is True and status('owner')['connected'] is False
    assert (await ask('owner')).status == 200
    assert install_profile.pc_connection('another-lane', 'owner')['connected'] is False
    seen = datetime.fromtimestamp(now, timezone.utc).isoformat()
    monotonic += 45
    assert status('owner')['connected'] is True and status('owner')['last_seen'] == seen
    monotonic += 1
    assert status('owner')['connected'] is False and status('owner')['last_seen'] == seen


@pytest.fixture
def phone_links(monkeypatch):
    def channels():
        return {'telegram': {'enrolled': True, 'paired_count': 1},
                'discord': {'enrolled': False, 'paired_count': 0},
                'app': {'enrolled': True, 'paired_count': 1}}
    monkeypatch.setattr('core.channel_state.installation_channels', channels)


@pytest.mark.parametrize('face', ['assistant', 'planner'])
@pytest.mark.parametrize('origin', ['chat', 'wake'])
async def test_chat_and_signed_wake_send_invocation_only_block(runtime, phone_links, monkeypatch, face, origin):
    from api import server
    from core.context import backfill
    from core.faces.registry import get_default_registry
    from core.nodes import execute

    owner, secret = 'owner-private-canary', 'ip1-fixture-secret'
    conversation = uuid4()
    registry = get_default_registry()
    captured = []
    install_profile.record_pc_poll(runtime, owner)
    monkeypatch.setattr(server.config, 'BOBCLAW_SECRET', secret)
    monkeypatch.setattr(backfill, 'ensure_started', lambda _: None)
    monkeypatch.setattr(execute, '_append_agent_turn_event', AsyncMock())
    monkeypatch.setattr(execute, '_get_stream_writer', lambda: None)
    monkeypatch.setattr(execute, 'task_requires_approval', lambda _: False)
    monkeypatch.setattr(execute, '_is_tool_enabled', lambda *_: origin == 'chat')

    class Transport:
        def bind_tools(self, _):
            return self

        async def ainvoke(self, messages):
            captured.extend(m.content for m in messages if m.type == 'system')
            return AIMessage(content='answer')

    monkeypatch.setattr(execute, '_build_tool_model', lambda *_: Transport())

    async def collect(messages, *_):
        captured.extend(m['content'] for m in messages if m['role'] == 'system')
        return 'answer'

    monkeypatch.setattr(execute, '_stream_and_collect', collect)

    async def relay(*_, graph_input, **__):
        assert graph_input.get('turn_origin') == ('wake' if origin == 'wake' else None)
        result = await execute.execute_node({**graph_input, 'backend': 'deepseek_v4_flash'})
        assert result.get('error') is None and 'answer' in str(result)
        assert 'Install profile:' not in str(result)
        return web.Response()

    monkeypatch.setattr(server, '_stream_graph_turn', relay)
    payload = {'conversation_id': str(conversation), 'user_id': owner, 'face_id': face,
               'request_id': 'ip1-request', 'content': 'Is my phone linked?'}
    if origin == 'wake':
        payload['content'] = wake_context.WAKE_TASK
        payload.update(wake_context.fields(WakeScope(runtime, owner, conversation, 1),
            payload['request_id'], payload['content'], 'Scheduled timer is due.', secret, autonomous=True))
    app = {server.GRAPH_KEY: object(), server.FACES_KEY: registry}
    reply = await server.chat(SimpleNamespace(app=app, json=AsyncMock(return_value=payload)))
    assert reply.status == 200
    block = captured[-1]
    assert block.startswith('Install profile:') and sum(s.startswith('Install profile:') for s in captured) == 1
    assert block.endswith('Windows app: connected (recent broker poll).')
    assert owner not in block and 'Install profile:' not in str(execute._append_agent_turn_event.call_args)


@pytest.mark.parametrize('face', ['assistant', 'planner'])
async def test_workflow_stage_omits_installation_block(runtime, monkeypatch, face):
    from core.nodes import execute

    captured = []

    async def call(model, messages):
        captured.extend(m.content for m in messages)
        return AIMessage(content='stage answer')

    stage = SimpleNamespace(filter_tools=lambda _: [], messages=lambda messages, _: messages,
                            skill_summaries=lambda _: [], round_limit=1, model_call=call,
                            begin_tool_reply=lambda: None)
    monkeypatch.setattr(execute, '_build_tool_model', lambda *_: object())
    token = workflow_context.current.set(stage)
    try:
        result = await execute._run_tool_loop([{'role': 'user', 'content': 'Stage brief'}],
                                              'deepseek_v4_flash', face, None)
    finally:
        workflow_context.current.reset(token)
    assert str(result) == 'stage answer' and captured == ['Stage brief']


@pytest.mark.parametrize('kind,connected', [('pc', True), ('pc', False), ('server', False)])
def test_block_text_and_size_in_claude_and_codex(runtime, phone_links, monkeypatch, kind, connected):
    from core.backends.claude_turn import history_messages
    from core.backends.openai_codex import responses_input
    from core.faces.prompt import interactive_messages

    host = 'bob-pc' if kind == 'pc' else 'bob-server'
    monkeypatch.setattr(install_profile, '_host_profile', lambda: (kind, 'detection', host))
    owner = 'owner-private-canary'
    if connected:
        install_profile.record_pc_poll(runtime, owner)
    messages = interactive_messages([{'role': 'system', 'content': 'Other system context'},
        {'role': 'user', 'content': 'Is everything up?'}], 'assistant', 'deepseek_v4_flash', owner=owner)
    block = messages[-1]['content']
    topology = 'PC (Windows/WSL)' if kind == 'pc' else 'server (Linux)'
    app = 'connected (recent broker poll)' if connected else 'not connected (no recent broker poll)'
    if kind == 'server':
        app = 'remote chat status unknown; PC broker ' + app
    assert block == (f'Install profile: {topology}; host {host}; build 0.99.2.\n'
                     'Messenger links: Telegram enrolled, 1 paired; Discord not enrolled.\nBob phone app: 1 phone linked.\n'
                     'Agent models: Assistant, Builder, Fixer, Orchestrator, Planner, Researcher, Reviewer use lane-deepseek-model.\n'
                     f'Windows app: {app}.')
    count = len(tiktoken.get_encoding('cl100k_base').encode(block))
    assert count < 200
    print(f'PROMPT {kind} {connected} {count} tokens\n{block}')
    for encode in (history_messages, lambda seq: responses_input(seq, {})):
        system, history = encode(messages)
        assert "Other system context\n\nOwner's date: " in system and system.endswith('\n\n' + block)
        assert block not in json.dumps(history)


def test_block_names_assignment_and_current_conversation_model(runtime, phone_links, monkeypatch):
    from core.faces.prompt import interactive_messages

    monkeypatch.setattr('core.agent_models.snapshot', lambda: (1, {
        'planner': {'backend': 'claude_api', 'model': 'lane-anthropic-model'}}))
    messages = interactive_messages([], 'assistant', 'openai_codex', owner='owner', model='gpt-5.6-sol')
    block = messages[-1]['content']
    assert 'Assistant uses gpt-5.6-sol' in block and 'Planner uses lane-anthropic-model' in block


@pytest.fixture
def source_tree(tmp_path):
    if os.name == 'posix' and os.getuid() != 0:
        pytest.skip('installed source ownership fixture requires root')
    return tmp_path


def test_source_search_whole_files_beyond_old_entry_and_byte_limits(source_tree):
    for n in range(2050):
        (source_tree / f'{n:04}.py').write_bytes(b'# filler\n' * 256)
    last = source_tree / 'zz-last.py'
    last.write_bytes(b'# filler\n' * 8000 + b'found-after-old-limits\n')
    out = inspection.source_search(source_tree, 'found-after-old-limits')
    assert out['matches'] == [{'path': last.name, 'line': 8001, 'text': 'found-after-old-limits'}]
    assert out['truncated'] is False and out['search_incomplete'] is None
    assert inspection.source_search(source_tree, 'not present')['search_incomplete'] is None


@pytest.mark.parametrize('limit,amount,reason', [('ENTRIES', 1, 'entry_limit'), ('BYTES', 4, 'byte_limit'),
    ('FILE_BYTES', 4, 'file_size_limit'), ('MATCHES', 1, 'match_limit')])
def test_source_search_early_stop_and_path_continuation(source_tree, monkeypatch, limit, amount, reason):
    folder = source_tree / 'z'
    folder.mkdir()
    (source_tree / 'a.py').write_bytes(b'hit\n' if limit == 'MATCHES' else b'a\n')
    (folder / 'last.py').write_bytes(b'hit\n' * 2)
    with monkeypatch.context() as patch:
        patch.setattr(inspection, f'SOURCE_SEARCH_{limit}', amount)
        out = inspection.source_search(source_tree, 'hit')
        coverage = out['search_incomplete']
        assert out['truncated'] is True and reason in coverage['reasons']
        assert 'Search stopped after' in coverage['message'] and coverage['unsearched_examples']
        assert bool(out['matches']) == (limit == 'MATCHES')
    out = inspection.source_search(source_tree, 'hit\nhit', path='z', glob='z/*.py')
    assert out['matches'][0]['path'] == 'z/last.py' and out['search_incomplete'] is None


@pytest.mark.parametrize('target', ['core.channel_state.installation_channels',
                                    'core.install_profile.profile', 'core.install_profile.pc_connection'])
def test_a_fault_in_the_install_block_does_not_cost_the_owner_the_turn(runtime, monkeypatch, target):
    # Review, 2026-11-23: as delivered, any of these three raising failed the whole turn.
    from core.faces import prompt

    turn = [{'role': 'user', 'content': 'hello'}]
    healthy = prompt.interactive_messages(turn, 'assistant', 'claude_code', owner='owner')
    assert healthy[-1]['content'].startswith('Install profile:')

    def broken(*args, **kwargs):
        raise RuntimeError('injected fault')

    monkeypatch.setattr(target, broken)
    warned = Mock()
    monkeypatch.setattr(prompt.logger, 'warning', warned)
    sent = prompt.interactive_messages(turn, 'assistant', 'claude_code', owner='owner')
    assert sent[-2] == turn[0] and sent[-1]['content'].startswith("Owner's date: ")
    assert not any(m['content'].startswith('Install profile:') for m in sent if m['role'] == 'system')
    warned.assert_called_once()


def test_legacy_deployment_gets_no_install_block(monkeypatch):
    from core.faces import prompt

    monkeypatch.setattr(prompt, 'configured_mode', lambda: False)
    monkeypatch.delenv('BOB_FACE_PROMPTS', raising=False)
    turn = [{'role': 'user', 'content': 'hello'}]
    assert prompt.interactive_messages(turn, 'assistant', 'claude_code', owner='owner') is turn
