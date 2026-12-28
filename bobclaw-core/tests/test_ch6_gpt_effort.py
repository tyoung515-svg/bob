"""Conversation effort through model enrollment, Responses, and the Codex CLI."""
import json
from unittest.mock import AsyncMock

import httpx
import pytest

from core import lane_config as lc
from core.backends.codex_code import CodexCodeClient
from core.backends.openai_codex import OpenAICodexClient, ReasoningEffort
from core.backends.openai_codex_auth import CodexProviderError
from core.backends.openai_codex_models import visible_model_catalog
from core.model_choices import effort_choices
from core.nodes import execute as ex
from test_bu8_openai_models import signed_in
from test_openai_codex_auth import auth_lane, NOW
from test_openai_codex_transport import pinned, sse, text_item
from test_runtime_model_configured import runtime, mock_redis, tmp_path


def test_catalog_effort_levels_survive_model_enrollment(runtime, monkeypatch):
    setup, root = signed_in(runtime)
    catalog = {'models': [
        {'slug': 'listed', 'is_default': True, 'supported_reasoning_levels': [
            {'effort': 'high', 'description': 'discard'}, {'effort': 'ultra'},
            {'effort': 'high'}, {'effort': 'invalid\nname'}]},
        {'slug': 'legacy'},
        {'slug': 'unsupported', 'supported_reasoning_levels': []},
        {'slug': 'hidden', 'visibility': 'hide', 'supported_reasoning_levels': [{'effort': 'low'}]},
    ]}
    monkeypatch.setattr(setup, 'visible_openai_models', lambda root: visible_model_catalog(catalog))
    assert setup.set_openai_model('new-lane', 'listed')['ok']
    lane = lc.read_lane(root)
    row = lane.backends['openai_codex'].row()
    assert row['reasoning_efforts'] == {'listed': ('high', 'ultra'), 'unsupported': ()}
    assert effort_choices('openai_codex', 'listed', row=row) == ('high', 'ultra')
    assert effort_choices('openai_codex', 'legacy', row=row) == ('low', 'medium', 'high', 'xhigh', 'max', 'ultra')
    assert effort_choices('openai_codex', 'unsupported', row=row) == ()
    assert effort_choices('codex_code', 'listed', row=lane.backends['codex_code'].row()) == ('high', 'ultra')


def old_payload():
    return {'model': 'lane-selected-model', 'instructions': 'Keep it short.',
            'input': [{'role': 'user', 'content': [{'type': 'input_text', 'text': 'Hello'}]}],
            'store': False, 'stream': True, 'include': ['reasoning.encrypted_content']}


MESSAGES = [{'role': 'system', 'content': 'Keep it short.'}, {'role': 'user', 'content': 'Hello'}]


@pytest.mark.parametrize('level', [None, 'ultra'])
async def test_responses_effort_payload_bytes(auth_lane, level):
    lane, _ = auth_lane
    bodies = []

    def endpoint(request):
        bodies.append(request.content)
        return sse([text_item()])

    client = OpenAICodexClient(lane=pinned(lane), clock=lambda: NOW, transport=httpx.MockTransport(endpoint))
    result = await client.complete(MESSAGES, effort=level)
    expected = old_payload()
    if level:
        expected['reasoning'] = {'effort': level}
        assert result['reasoning_effort'] == {'requested': level, 'applied': True}
    else:
        assert 'reasoning_effort' not in result
    assert [json.loads(body) for body in bodies] == [expected]
    assert bodies == [json.dumps(expected, separators=(',', ':')).encode()]


@pytest.mark.parametrize('refusal', ['reasoning.effort', 'reasoning', 'plain-text', 'unrelated', 'twice'])
async def test_responses_effort_refusal_retries_once(auth_lane, refusal):
    lane, _ = auth_lane
    bodies = []

    def endpoint(request):
        bodies.append(json.loads(request.content))
        if len(bodies) == 1 or refusal == 'twice':
            if refusal == 'plain-text':
                return httpx.Response(400, text='Unsupported reasoning effort')
            param = 'input' if refusal == 'unrelated' else 'reasoning.effort' if refusal == 'twice' else refusal
            return httpx.Response(400, json={'error': {'param': param, 'message': 'private provider detail'}})
        return sse([text_item()])

    client = OpenAICodexClient(lane=pinned(lane), clock=lambda: NOW, transport=httpx.MockTransport(endpoint))
    effort = ReasoningEffort('high')
    if refusal in {'unrelated', 'twice'}:
        with pytest.raises(CodexProviderError) as error:
            await client.complete(MESSAGES, effort=effort)
        assert error.value.status == 400
    else:
        result = await client.complete(MESSAGES, effort=effort)
        assert result['content'] == 'Final answer'
        assert result['reasoning_effort'] == {'requested': 'high', 'applied': False}
    first = {**old_payload(), 'reasoning': {'effort': 'high'}}
    assert bodies == ([first] if refusal == 'unrelated' else [first, old_payload()])


@pytest.mark.parametrize('stored_backend', ['openai_codex', 'claude_code'])
async def test_streaming_turn_uses_effort_only_for_its_backend(auth_lane, monkeypatch, stored_backend):
    lane, _ = auth_lane
    pinned(lane)
    requests, events = [], []

    def endpoint(request):
        requests.append(json.loads(request.content))
        if 'reasoning' in requests[-1]:
            return httpx.Response(400, json={'error': {'param': 'reasoning'}})
        return sse([text_item()])

    client = OpenAICodexClient(lane=lane, clock=lambda: NOW, transport=httpx.MockTransport(endpoint))
    monkeypatch.setattr(lc, 'get_lane', lambda: lane)
    monkeypatch.setattr(ex, 'get_lane', lambda: lane)
    monkeypatch.setattr(ex, '_get_stream_writer', lambda: events.append)
    monkeypatch.setattr(ex, '_is_tool_enabled', lambda *args: False)
    monkeypatch.setattr(ex, '_append_agent_turn_event', AsyncMock())
    monkeypatch.setattr('core.backends.openai_codex.OpenAICodexClient', lambda: client)
    state = {'backend': 'openai_codex', 'messages': MESSAGES, 'model_effort_backend': stored_backend,
             'model_effort': 'high'}
    result = await ex.execute_node(state)
    assert result['error'] is None and result['messages'][-1]['content'] == 'Final answer'
    observation = next(event for event in events if event['type'] == 'model_observation')
    if stored_backend == 'openai_codex':
        assert [request.get('reasoning') for request in requests] == [{'effort': 'high'}, None]
        assert observation['reasoning_effort'] == {'requested': 'high', 'applied': False}
        assert state['model_effort'] == 'high'
    else:
        assert len(requests) == 1 and 'reasoning' not in requests[0]
        assert 'reasoning_effort' not in observation


@pytest.mark.parametrize('thread', [None, 'prior-thread'])
def test_codex_cli_passes_effort_on_start_and_resume(thread):
    client = CodexCodeClient(cli_path='codex', cwd='repo')
    args = dict(outfile='output.txt', work_dir='scratch', resume_thread=thread)
    base = client._build_argv(posture={'model': 'gpt-6.1-sol'}, **args)
    with_effort = client._build_argv(posture={'model': 'gpt-6.1-sol', 'effort': 'ultra'}, **args)
    assert with_effort == base + ['-c', 'model_reasoning_effort="ultra"']
