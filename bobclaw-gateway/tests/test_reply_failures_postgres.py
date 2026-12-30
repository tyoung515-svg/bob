"""A real execute node, core SSE, gateway WebSockets and isolated Postgres schemas.

A one-node graph substitutes for routing and memory. All providers are local doubles.
"""
import asyncio
import json
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import aiohttp
from aiohttp import web
from aiohttp.test_utils import TestServer
import pytest
import pytest_asyncio

from api import server
from core.backends import claude_code, claude_pc, deepseek, local_strata
from core.backends.provider_failure import SENTENCES
from core.execution import provider_retry
from core.nodes import execute
from test_configured_catalog_worker import configure, lane
from tests import test_wake_turns_postgres as turns
from tests.test_work_1_postgres import follow, headers, phone_token, take
from tests.test_wake_turns_postgres import gateway, rows, send, socket, seed_event, token_for
import reply_suggestions

db = turns.db
pytestmark = pytest.mark.asyncio
PRIVATE = 'RuntimeError sk-fixture zz-model 192.0.2.44'


@pytest_asyncio.fixture
async def provider(monkeypatch, tmp_path, unused_tcp_port):
    state = SimpleNamespace(entered=asyncio.Event(), release=asyncio.Event(), case='', calls=0)
    state.release.set()

    async def endpoint(request):
        state.calls += 1
        case = state.case
        state.entered.set()
        await state.release.wait()
        if case == 'timeout':
            await asyncio.sleep(.2)
        if case == 'reset':
            response = web.StreamResponse()
            await response.prepare(request)
            await response.write(b'data: {"choices":[{"delta":{"content":"First words"}}]}\n\n')
            await asyncio.sleep(.015)
            request.transport.abort()
            return response
        if case == 'html':
            return web.Response(text='<html>' + PRIVATE + '</html>', content_type='text/html')
        if case == 'empty':
            if state.raw:
                return web.json_response({'choices': []})
            return web.Response(text='data: [DONE]\n\n')
        if case == 'ok':
            return web.Response(text='data: {"choices":[{"delta":{"content":"Done"}}]}\n\ndata: [DONE]\n\n')
        if case in ('retry', 'retry-504'):
            case = ('500' if case == 'retry' else '504') if state.calls < 3 else '401'
        status = int(case.split('-')[0])
        error = {'message': PRIVATE}
        if status == 404:
            error['code'] = 'model_not_found'
        if case == '429-coded':
            error['code'] = '1305'
        if case == '429-usage':
            error['code'] = '1308'
        if case == '429-quota':
            error.update(code='insufficient_quota', resets_at=2000000000)
        return web.json_response({'error': error}, status=status,
                                 headers={'Retry-After': '120'} if case == '429-wait' else {})

    app = web.Application()
    app.router.add_post('/chat/completions', endpoint)
    async with TestServer(app) as http:
        url = str(http.make_url('/')).rstrip('/')
        client = deepseek.DeepSeekClient
        def build():
            base = f'http://127.0.0.1:{unused_tcp_port}' if state.case == 'refused' else url
            obj = client(base_url=base, api_key='fixture')
            obj._timeout = aiohttp.ClientTimeout(total=.06 if state.case == 'timeout' else 3)
            return obj

        monkeypatch.setattr(deepseek, 'DeepSeekClient', build)
        monkeypatch.setattr('core.settings_client.provider_key', lambda provider, key: key)
        monkeypatch.setattr(execute, '_append_agent_turn_event', AsyncMock())
        monkeypatch.setattr(execute, '_is_tool_enabled', lambda *a: False)
        monkeypatch.setattr(execute, 'tool_backend', lambda *a: False)
        monkeypatch.setattr(execute, '_check_escalation_pin', AsyncMock(return_value=None))
        monkeypatch.setattr('core.faces.prompt.interactive_messages', lambda m, *a, **kw: m)
        monkeypatch.setattr('core.cc_sessions._lookup_cc_session', AsyncMock(return_value=None))
        monkeypatch.setattr(claude_code, 'execution_mode', lambda: 'legacy')
        monkeypatch.setattr(claude_code.config, 'CC_PROJECT_DIR', str(tmp_path))
        monkeypatch.setattr(claude_pc, 'LINUX_HOST', 'fixture')
        monkeypatch.setattr(claude_pc, '_HOST_CACHE', {})
        monkeypatch.setattr(claude_pc, '_host_up', AsyncMock(return_value=False))
        monkeypatch.setattr(local_strata.LocalStrataClient, 'chat',
                            lambda self, messages: self.parse('{"available":false}', 0, 'status'))
        monkeypatch.setattr(reply_suggestions, 'suggest', AsyncMock())
        monkeypatch.setattr(provider_retry, 'sleep', AsyncMock())
        monkeypatch.setattr('core.execution.provider_retry.sleep', AsyncMock())
        binary = tmp_path / 'fixture-cli'
        binary.write_text('#!/bin/sh\ncat >/dev/null\necho "' + PRIVATE + '" >&2\nexit 9\n')
        binary.chmod(0o700)
        default_stream = execute._stream_to_backend

        async def stream(*args, **kwargs):
            if state.case == 'internal':
                raise RuntimeError(PRIVATE)
            if state.case in ('retry', 'retry-504'):
                async def buffered():
                    if state.raw or state.case == 'retry':
                        return await build().chat(args[0])
                    return [part async for part in build().stream_chat(args[0])]
                await provider_retry.model_call(buffered, writer=execute._get_stream_writer())
                return
            if state.raw:
                # Exercise the non-streaming transport through the same collection seam.
                result = await build().chat(args[0])
                yield result['choices'][0]['message']['content']
                return
            async for part in default_stream(*args, **kwargs):
                yield part

        monkeypatch.setattr(execute, '_stream_to_backend', stream)
        state.raw = False
        state.prelude = []
        class Graph:
            async def astream(self, graph_input, config, stream_mode):
                for event in state.prelude:
                    yield 'custom', event
                events = []
                monkeypatch.setattr(execute, '_get_stream_writer', lambda: events.append)
                inputs = dict(task='Hello', face_id='assistant', messages=[], backend='deepseek_v4_flash')
                if state.case in {'cli-missing', 'cli-exit'}:
                    monkeypatch.setattr(claude_code.config, 'CC_CLI_PATH',
                                        str(binary if state.case == 'cli-exit' else tmp_path / 'absent'))
                    inputs.update(backend='claude_code')
                if state.case == 'pc-off':
                    inputs.update(agent_service_single_turn=True, backend='claude_code',
                                  model_override=claude_pc.ClaudePCClient.MODEL)
                if state.case == 'not-loaded':
                    inputs.update(agent_service_single_turn=True, backend='qwen_research',
                                  model_override=local_strata.MODEL)
                update = await execute.execute_node(inputs)
                for event in events:
                    yield 'custom', event
                yield 'updates', {'execute': update}
                yield 'updates', {'after': {'messages': []}}

        async def chat(self, request):
            body = await request.json()
            return await server._stream_graph_turn(
                request=request, graph=Graph(), graph_input=body, thread_id=body['conversation_id'],
                approvals={}, user_content=body['content'], face_id='assistant',
                backend_override=None, model_override=None)

        monkeypatch.setattr(turns.CoreEndpoint, 'chat', chat)
        yield state
        state.release.set()


core = turns.core


async def finish(ws):
    events = []
    async with asyncio.timeout(6):
        while True:
            event = await ws.receive_json()
            if event.get('final'):
                assert event['type'] in {'message_complete', 'error'}
                return event, ''.join(e['content'] for e in events if e['type'] == 'chunk')
            assert event['type'] not in {'reply_suggestion', 'error', 'message_complete'}
            events.append(event)


CASES = {
    'refused': 'model_unreachable', 'timeout': 'model_timeout', 'reset': 'model_unreachable',
    '401': 'model_auth_rejected', '404': 'model_missing', '429': 'model_rate_limited',
    '429-wait': 'model_rate_limited', '429-quota': 'model_usage_limit', '500': 'model_provider_error',
    'html': 'model_stopped', 'empty': 'model_stopped', 'cli-missing': 'model_stopped',
    'cli-exit': 'model_stopped', 'pc-off': 'model_offline', 'not-loaded': 'model_offline',
    'internal': 'internal_error', 'retry': 'model_auth_rejected', 'retry-504': 'model_auth_rejected',
    '429-coded': 'model_rate_limited', '429-usage': 'model_usage_limit',
}


@pytest.mark.parametrize('case,raw', [(c, False) for c in CASES] + [
    (c, True) for c in ('refused', 'timeout', '401', '404', '429', '429-wait', '429-quota', '500', 'html', 'empty',
                       'retry-504', '429-coded', '429-usage')])
async def test_failure_and_next_turn(db, provider, core, channel_control, caplog, case, raw):
    pool, scope = db
    cid = str(scope.conversation_id)
    token = await phone_token(pool, scope, channel_control)
    provider.case, provider.raw = case, raw
    async with gateway(pool) as (client, runtime), await socket(client) as pc, await socket(client, token=token) as phone:
        for ws in (pc, phone):
            assert not await follow(ws, cid)
        await send(pc, scope, 'Hello', request_id='failed')
        done, words = await finish(pc)
        assert (done, words) == await finish(phone)
        failure = done['failure']
        assert failure['code'] == CASES[case]
        assert failure['text'] == SENTENCES[CASES[case]]
        assert not any(word in failure['text'] for word in PRIVATE.split())
        assert failure['partial'] == (case == 'reset')
        if case in ('429-wait', '429-quota'):
            assert datetime.fromisoformat(failure['retry_at']).tzinfo
        else:
            assert failure['retry_at'] is None
        assert words == ('First words' if case == 'reset' else failure['text'])
        role, content, meta = (await rows(pool, scope))[-1]
        assert (role, content, meta['failure']) == ('assistant', words, failure)
        if case in ('retry', 'retry-504'):
            assert provider.calls == 3 and provider_retry.sleep.await_count == 2
            assert len(await rows(pool, scope)) == 2
        if case == 'internal':
            assert meta['turn_id'] in caplog.text and 'Traceback' in caplog.text
            assert PRIVATE not in caplog.text and meta['turn_id'] not in words
        assert not runtime.live.running
        assert not await follow(pc, cid)
        chats = await (await client.get('/conversations', headers=headers(token_for(False)))).json()
        chat = chats['items'][0]
        assert chat['last_message_preview'] == 'Could not finish' and not chat['running'] and not chat['activity']
        reply_suggestions.suggest.assert_not_called()
        provider.case, provider.raw = 'ok', False
        await send(pc, scope, 'Next', request_id='next')
        next_done, next_text = await finish(pc)
        assert next_text == 'Done' and not next_done.get('failure')
    # Nothing in memory from the previous runtime is needed for history or idempotent replay.
    async with gateway(pool) as (client, _), await socket(client, token=token) as again:
        for auth in (headers(token, 1234), headers(token_for(False))):
            page = await (await client.get(f'/conversations/{cid}/messages', headers=auth)).json()
            saved = next(row for row in page['items'] if row['id'] == done['message_id'])
            assert saved['metadata']['failure'] == failure and saved['content'] == words
        assert not await follow(again, cid)
        await send(again, scope, 'Hello', request_id='failed')
        replay, text = await finish(again)
        assert replay['failure'] == failure and replay['message_id'] == done['message_id'] and not text


@pytest.mark.parametrize('tool,action', [('fs_read', 'later'), ('fs_write', 'continue'), ('unknown', 'continue')])
@pytest.mark.parametrize('tail', ['', 'More words'])
async def test_failure_after_question(db, provider, core, tool, action, tail):
    pool, scope = db
    provider.case = '429'
    provider.prelude = [
        dict(type='tool_activity', tool=tool, phase='start'),
        dict(type='tool_activity', tool=tool, phase='result', ok=True),
        dict(type='token', content='Before asking'), dict(type='question', question_id='q'),
        dict(type='token', content=tail),
    ]
    async with gateway(pool) as (client, _), await socket(client) as ws:
        await follow(ws, str(scope.conversation_id))
        await send(ws, scope, 'Hello', request_id='first')
        done, _ = await finish(ws)
        _, before, after = await rows(pool, scope)
        assert before[1] == 'Before asking' and 'failure' not in before[2]
        problem = done['failure']
        assert problem == after[2]['failure'] and problem['action'] == action
        assert after[1] == (tail or problem['text']) and problem['partial'] == bool(tail)


async def test_wake_and_queued_failures(db, provider, core):
    pool, scope = db
    provider.case = '500'
    provider.release.clear()
    async with gateway(pool) as (client, runtime), await socket(client) as ws, asyncio.timeout(10):
        await follow(ws, str(scope.conversation_id))
        await seed_event(pool, scope)
        await take(ws, 'reply_so_far')
        await provider.entered.wait()
        await send(ws, scope, 'Later', request_id='later', when_busy='queue')
        await take(ws, 'queued')
        provider.release.set()
        wake, _ = await finish(ws)
        queued, _ = await finish(ws)
        assert wake['turn_origin'] == 'wake' and queued['request_id'] == 'later'
        assert wake['failure'] == queued['failure']
        assert wake['failure']['code'] == 'model_provider_error'
        saved = [meta for role, _, meta in await rows(pool, scope) if role == 'assistant']
        assert [m['failure'] for m in saved] == [wake['failure'], queued['failure']]
        assert await pool.fetchval('SELECT outcome FROM conversation_wake_turns') == 'failed'
        assert not runtime.live.running and not await follow(ws)
        assert provider.calls == 2
        reply_suggestions.suggest.assert_not_called()


@pytest.mark.parametrize('kind', ['pin', 'unexpected', 'deadline'])
async def test_terminal_error_is_saved(db, core, monkeypatch, kind):
    from core.backends.provider_failure import ModelChoiceError
    from routers import chat, models
    from tests.test_detached_turns_postgres import small_budget

    pool, scope = db
    if kind == 'pin':
        await pool.execute("UPDATE conversations SET backend_preference='local', model_preference='withdrawn'")
        monkeypatch.setattr(models, 'validate_chat_pin',
                            AsyncMock(side_effect=ModelChoiceError(PRIVATE, failure_code='model_missing')))
    elif kind == 'unexpected':
        monkeypatch.setattr(chat, 'run_conversation_turn', AsyncMock(side_effect=ValueError(PRIVATE)))
    else:
        small_budget(monkeypatch)
        core.holds['ask'] = asyncio.Event()
        core.before_hold['ask'] = [dict(type='chunk', content='Partial')]
    async with gateway(pool) as (client, runtime), await socket(client) as ws:
        await follow(ws, str(scope.conversation_id))
        await send(ws, scope, 'ask', request_id='id')
        done, _ = await finish(ws)
        assert done['type'] == 'error' and PRIVATE not in json.dumps(done)
        code = dict(pin='model_missing', unexpected='internal_error', deadline='time_limit')[kind]
        assert done['failure']['code'] == code
        _, text, meta = (await rows(pool, scope))[-1]
        assert text == ('Partial' if kind == 'deadline' else SENTENCES[code])
        assert meta['failure'] == done['failure'] and not runtime.live.running
        if kind != 'deadline':
            assert not core.calls


async def test_an_agent_without_a_model_says_where_to_set_one(db, lane, monkeypatch, tmp_path):
    from config import config
    from core.backends.local_router import LocalModelRouter
    from core.faces.registry import FaceRegistry
    from core.graph import build_graph
    pool, scope = db
    configure(lane, 'a')
    registry = FaceRegistry()
    monkeypatch.setattr('core.faces.registry.get_default_registry', lambda: registry)
    monkeypatch.setattr(server.config, 'BOBCLAW_SECRET', 'wk3-fixture-secret')
    monkeypatch.setattr('core.graph._recall_node_wrapper', AsyncMock(return_value={'recalled_facts': []}))
    monkeypatch.setenv('CONTEXT_DB', str(tmp_path / 'context.db'))
    router = LocalModelRouter()
    router.discover = AsyncMock(return_value=[])
    app = server.build_app(faces=registry, router=router, graph=build_graph())
    async with TestServer(app) as core:
        monkeypatch.setattr(config, 'CORE_URL', str(core.make_url('/')).rstrip('/'))
        async with gateway(pool) as (client, _), await socket(client) as ws:
            await send(ws, scope, 'hello')
            frame = await turns.receive(ws, 'message_complete')
    text = ('Bob needs a model before he can answer. On the PC open Settings, Models and connect one, for example with your '
            'ChatGPT or Claude sign-in. Then send your message again.')
    assert (frame['failure']['text'], frame['failure']['action']) == (text, 'settings')
    role, content, metadata = (await rows(pool, scope))[-1]
    assert (role, content) == ('assistant', text) and metadata['failure']['code'] == 'model_not_set_up'
