"""Failure copy and adapter boundaries. No real accounts, CLIs or providers."""
import json
import socket
from unittest.mock import AsyncMock

import aiohttp
from aiohttp import web
from aiohttp.test_utils import TestServer
import httpx
import pytest
import openai

from core.backends import claude, claude_pc, claude_turn, codex_turn, glm, local_strata
from core.backends import agy_code, claude_code, codex_code, pi_code
from core.backends.local_router import LocalModelRouter, LocalBackendInfo
from core.backends.opencode_serve import OpenCodeServeClient
from core.backends.provider_failure import (
    ProviderFailure, REPLIES, describe_failure, from_payload, reply_failure,
)
from core.execution import attention, provider_retry
from core.execution.agent_turn import changes_something
from core.execution.failure import classify

ACTIONS = dict(agent_instructions_limit='settings', model_rate_limited='later', model_usage_limit='model', model_context_limit='new_chat',
               model_output_limit='continue', model_provider_error='retry', model_content_rules='none',
               model_auth_rejected='settings', model_stopped='retry', model_unreachable='retry',
               model_timeout='retry', model_offline='model', model_missing='model', model_not_set_up='settings', steps_limit='continue',
               time_limit='continue', budget_used='none', internal_error='retry')
PRIVATE = 'http://192.0.2.44/ sk-fixture RuntimeError secret-model'


@pytest.mark.parametrize('code,action', ACTIONS.items())
def test_public_contract(code, action):
    assert REPLIES.keys() == ACTIONS.keys()
    failure = ProviderFailure(code, provider_code=PRIVATE)
    message = failure.public()
    assert message == dict(code=code, action=action, text=failure.sentence, retry_at=None, partial=False)
    assert 1 <= message['text'].count('.') <= (3 if code == 'model_not_set_up' else 2)
    assert not any(s in message['text'] for s in [*PRIVATE.split(), 'UTC', '_', code, '://'])
    assert attention._reason(code) == message['text']
    changed = failure.public(changed=True, partial=True)
    assert changed['partial'] and changed['action'] == ('continue' if action in {'retry', 'later'} else action)


def test_time_status_and_code_precedence(monkeypatch):
    monkeypatch.setattr('core.backends.provider_failure.time.time', lambda: 1900000000)
    assert from_payload(status=429, headers={'Retry-After': '2'}).public()['retry_at'] == '2030-03-17T17:46:42+00:00'
    assert from_payload(status=429, headers={'Retry-After': PRIVATE}).public()['retry_at'] is None
    assert reply_failure('model_usage_limit', retry_at='2029-01-01T01:00:00+01:00')['retry_at'] == '2029-01-01T00:00:00+00:00'
    assert from_payload({'error': {'code': 'usage_limit_reached'}}, status=401).code == 'model_auth_rejected'
    assert from_payload({'error': {'code': 'invalid_api_key'}}, status=429).code == 'model_auth_rejected'
    assert from_payload({'error': {'message': 'model not found'}}, status=404).code == 'model_stopped'
    assert from_payload({'error': {'code': 'model_not_found'}}, status=404).code == 'model_missing'
    assert from_payload({'error': {'code': '1113'}}, status=429).code == 'model_usage_limit'
    for parse in (claude_turn.failure, codex_turn.failure):
        assert parse({'error': {'code': 'usage_limit_reached'}, 'api_error_status': 401}).code == 'model_auth_rejected'
        assert parse({'error': {'code': 'usage_limit_reached'}, 'api_error_status': 'authentication_error'}).code == 'model_auth_rejected'
        assert parse({'error': {'message': '401 arbitrary quota'}}).code == 'model_stopped'
        assert parse({'error': {'message': '401 rate limit quota'}}).code == (
            'model_rate_limited' if parse is codex_turn.failure else 'model_stopped')
        assert parse({'error': {'code': 'model_not_found'}}).code == 'model_missing'
    assert claude_turn.failure({'subtype': 'error_max_turns'}).code == 'steps_limit'
    assert claude_turn.failure({'subtype': 'error_max_budget_usd'}).code == 'budget_used'


def test_steps():
    for name in ('fs_read', 'ask_operator', 'pc_read', 'project_read', 'get_server_time',
                 'mcp__filesystem__read_file', 'model_wait'):
        assert not changes_something(name)
    for name in ('fs_write', 'pc_edit', 'shell_run', 'unknown', 'mcp__other__read_file'):
        assert changes_something(name)


@pytest.mark.parametrize('exc,code', [
    (socket.gaierror(PRIVATE), 'model_unreachable'), (ConnectionResetError(PRIVATE), 'model_unreachable'),
    (aiohttp.ServerTimeoutError(PRIVATE), 'model_timeout'), (httpx.ReadTimeout(PRIVATE), 'model_timeout'),
    (httpx.ConnectError(PRIVATE), 'model_unreachable'), (aiohttp.ClientPayloadError(PRIVATE), 'model_unreachable'),
    (openai.APIConnectionError(request=httpx.Request('POST', 'http://fixture.invalid')), 'model_unreachable'),
    (openai.APITimeoutError(request=httpx.Request('POST', 'http://fixture.invalid')), 'model_timeout'),
    (openai.BadRequestError(PRIVATE, response=httpx.Response(400, request=httpx.Request('POST', 'http://fixture.invalid')),
                            body={'code': 'context_length_exceeded'}), 'model_context_limit'),
])
def test_transport_types(exc, code):
    assert describe_failure(exc).code == code
    assert not describe_failure(exc).retryable


async def test_http_adapters(monkeypatch):
    monkeypatch.setattr('core.settings_client.provider_key', lambda name, value: 'fixture')
    async def handler(request):
        if request.path.endswith('messages'):
            return web.Response(text='data: {"type":"error","error":{"type":"authentication_error"}}\n\n')
        if request.path.endswith('/message'):
            return web.json_response({'info': {'error': {'data': {'statusCode': 401}}}})
        data = await request.json()
        if data['model'] == 'openrouter':
            return web.Response(text='data: {"error":{"code":429,"message":"private"}}\n\n')
        return web.json_response({'error': {'code': 1113, 'message': PRIVATE}}, status=429)

    app = web.Application()
    app.router.add_post('/{path:.*}', handler)
    async with TestServer(app) as server:
        base = str(server.make_url('/')).rstrip('/')
        async def collect(stream):
            return [part async for part in stream]
        for call, code in (
            (lambda: glm.GLMClient(base, 'fixture').chat([]), 'model_usage_limit'),
            (lambda: collect(glm.GLMClient(base, 'fixture', None).stream_chat([], 'openrouter')), 'model_rate_limited'),
            (lambda: collect(claude.ClaudeClient(base, 'fixture').stream_chat([])), 'model_auth_rejected'),
            (lambda: OpenCodeServeClient(server.host, server.port).prompt('example', 'hello'), 'model_auth_rejected'),
            (lambda: collect(LocalModelRouter().chat([], backend=LocalBackendInfo('local', base))), 'model_offline'),
        ):
            with pytest.raises(Exception) as caught:
                await call()
            assert describe_failure(caught.value).code == code
            assert PRIVATE not in str(caught.value)


def test_pc_cli_and_local_failure():
    for parse in (codex_code._parse_events, pi_code._parse_pi_events):
        problem = parse(json.dumps(dict(type='error', error={'code': 'model_not_found'})))
        assert problem['failed'] and problem['failure'].code == 'model_missing'
    with pytest.raises(local_strata.LocalStrataError) as caught:
        local_strata.LocalStrataClient.parse(json.dumps({'error': PRIVATE}), 0)
    assert describe_failure(caught.value).code == 'model_stopped'
    client = claude_code.ClaudeCodeClient()
    with pytest.raises(claude_code.ClaudeCodeError) as caught:
        client._handle_stream_event(json.dumps(dict(type='assistant', error='authentication_error',
            message={'content': [dict(type='text', text=PRIVATE)]})))
    assert describe_failure(caught.value).code == 'model_auth_rejected'
    with pytest.raises(claude_code.ClaudeCodeThrottled) as caught:
        client._handle_stream_event(json.dumps(dict(type='rate_limit_event', rate_limit_info=dict(
            status='rejected', rateLimitType='five_hour', resetsAt=1900000000))))
    assert describe_failure(caught.value).public()['retry_at'] == '2030-03-17T17:46:40+00:00'
    assert describe_failure(caught.value).code == 'model_usage_limit'
    with pytest.raises(claude_pc.ClaudePCError) as caught:
        claude_pc.ClaudePCClient.parse(json.dumps({'is_error': True, 'api_error_status': 401}), 1)
    assert describe_failure(caught.value).code == 'model_auth_rejected'
    with pytest.raises(local_strata.LocalStrataOffline) as caught:
        local_strata.LocalStrataClient.parse('{"available":false}', 0, 'status')
    assert describe_failure(caught.value).code == 'model_offline'
    for cls in (claude_code.ClaudeCodeError, agy_code.AgyError, codex_code.CodexError, pi_code.PiError):
        assert describe_failure(cls('exit 401 quota ' + PRIVATE)).code == 'model_stopped'


async def test_retry_policy_unchanged(monkeypatch):
    from core.backends.openai_codex_auth import CodexProviderError
    wait = AsyncMock()
    monkeypatch.setattr(provider_retry, 'sleep', wait)
    call = AsyncMock(side_effect=ConnectionRefusedError(PRIVATE))
    with pytest.raises(ConnectionRefusedError):
        await provider_retry.model_call(call)
    assert call.await_count == 1
    assert classify(ConnectionResetError())[0] == 'transient'
    auth = AsyncMock(side_effect=CodexProviderError('refresh', 429))
    with pytest.raises(CodexProviderError):
        await provider_retry.model_call(auth)
    auth.assert_awaited_once()
    wait.assert_not_awaited()


@pytest.mark.parametrize('backend,reason,code', [
    ('claude_code', 'Sign in to Claude again', 'model_auth_rejected'),
    ('codex_code', 'Sign in to Codex again', 'model_auth_rejected'),
    ('openai_codex', 'Sign in to ChatGPT again', 'model_auth_rejected'),
    ('glm_5_3', 'Missing key', 'model_missing'),
    ('absent', None, 'model_missing'),
])
def test_unavailable_seat(tmp_path, monkeypatch, backend, reason, code):
    from core import lane_config as lane, model_choices
    monkeypatch.setattr(lane, 'execution_mode', lambda: 'local')
    row = lane.LaneBackend(backend, 'api', 'm', False, reason, ('m',))
    config = lane.LaneConfiguration(tmp_path, {}, {backend: row} if reason else {}, None)
    for check in (config.require, lambda b, m: model_choices.validate_pin(
            [row.row()] if reason else [], b, m)):
        with pytest.raises(ValueError) as caught:
            check(backend, 'm')
        assert describe_failure(caught.value).code == code


@pytest.mark.parametrize('status,error,expected', [
    (429, {'code': '1302'}, 'model_rate_limited'),
    (429, {'code': 1305}, 'model_rate_limited'),
    (429, {'code': '1308'}, 'model_usage_limit'),
    (402, {'type': 'unknown'}, 'model_usage_limit'),
    (503, {'code': 'unrecognized'}, 'model_provider_error'),
    (400, {'code': 400, 'type': 'exceed_context_size_error'}, 'model_context_limit'),
])
async def test_coded_http_error(status, error, expected):
    from core.backends.provider_failure import http_failure
    from types import SimpleNamespace
    headers = {'Retry-After': '7'}
    data = {'error': dict(error, message=PRIVATE)}
    raw = SimpleNamespace(status=status, headers=headers, text=AsyncMock(return_value=json.dumps(data)))
    response = httpx.Response(status, headers=headers, json=data,
                              request=httpx.Request('POST', 'http://fixture.invalid'))
    with pytest.raises(httpx.HTTPStatusError) as caught:
        response.raise_for_status()
    for failure in (await http_failure(raw), describe_failure(caught.value),
                    describe_failure(openai.APIStatusError(PRIVATE, response=response, body=data['error']))):
        assert (failure.code, failure.retry_after, failure.status) == (expected, 7, status)
        assert PRIVATE not in repr(failure)


@pytest.mark.parametrize('anthropic', [True, False])
async def test_buffered_length_limit_keeps_only_usable_text(anthropic):
    from core.backends.provider_failure import read_reply, ReplyError
    from unittest.mock import Mock
    def response(text, reason):
        data = ({'content': [{'type': 'text', 'text': text}], 'stop_reason': reason}
                if anthropic else {'choices': [{'message': {'content': text}, 'finish_reason': reason}]})
        return Mock(status=200, json=AsyncMock(return_value=data))
    limit = 'max_tokens' if anthropic else 'length'
    assert 'First words' in str(await read_reply(response('First words', limit)))
    for text, reason in [(' ', limit), ('blocked', 'content_filter'), ('failed', 'error')]:
        with pytest.raises(ReplyError):
            await read_reply(response(text, reason))


async def test_gateway_timeout_retries_buffered_call(monkeypatch):
    monkeypatch.setattr(provider_retry, 'sleep', AsyncMock())
    response = httpx.Response(504, request=httpx.Request('POST', 'http://fixture.invalid'))
    with pytest.raises(httpx.HTTPStatusError) as caught:
        response.raise_for_status()
    call = AsyncMock(side_effect=[caught.value, caught.value, 'Recovered'])
    assert await provider_retry.model_call(call) == 'Recovered'
    assert call.await_count == 3
    assert not ProviderFailure('model_timeout').retryable


@pytest.mark.parametrize('backend,key,client_path', [
    ('claude_code', 'cc_resume_session_id', 'core.backends.claude_code.ClaudeCodeClient'),
    ('codex_code', 'codex_resume_session_id', 'core.backends.codex_code.CodexCodeClient'),
])
async def test_native_cli_resume_does_not_copy_a_ledger_into_session(monkeypatch, backend, key, client_path):
    from core.nodes import execute
    from unittest.mock import MagicMock
    client = MagicMock()
    client.chat = AsyncMock(return_value={'text': 'Done', 'session_id': 'existing'})
    client.last_session_id = 'existing'
    monkeypatch.setattr(client_path, lambda **kwargs: client)
    result = await execute.execute_node({'backend': backend, 'task': 'continue', key: 'existing',
                                        'messages': [{'role': 'user', 'content': 'continue'}],
                                        'tool_ledgers': ['memory_save | {} | ok']})
    assert result['messages'][-1]['content'] == 'Done'
    assert client.chat.call_args.kwargs['resume_session_id'] == 'existing'
    assert 'memory_save' not in client.chat.call_args.kwargs['prompt']
