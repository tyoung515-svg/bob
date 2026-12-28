"""Linked tools against a real local MCP streamable HTTP protocol endpoint."""
import asyncio
from contextlib import asynccontextmanager
import copy
import json
import logging
import socket
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from mcp import types
from mcp.server.lowlevel import Server
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from starlette.responses import JSONResponse, RedirectResponse
import uvicorn

from core import linked_server as link

SCHEMA = {'type': 'object', 'properties': {'query': {'type': 'string'}},
          'required': ['query'], 'additionalProperties': False}


def live():
    return {'server': {'name': 'test-bob', 'version': '1'}, 'tools': [
        {'name': 'read', 'description': 'Read a source.\nMore detail.', 'inputSchema': copy.deepcopy(SCHEMA)},
        {'name': 'search', 'description': 'Search sources.', 'inputSchema': {'type': 'object'}}]}


def snapshot(url='http://bob-server.example/mcp'):
    return link.enroll(url, 'Home server', live(), ['read'])


def allow_loopback(address):
    # Explicit in-process seam. No deployed environment or setting enables this.
    return address


@pytest.fixture
async def fake():
    state = SimpleNamespace(listing=live(), mode='ok', text='source evidence', delay=0,
                            active=0, maximum=0, calls=0, requests=0)
    server = Server('test-bob', version='1')

    @server.list_tools()
    async def tools():
        return [types.Tool(**tool) for tool in state.listing['tools']]

    @server.call_tool(validate_input=False)
    async def call(name, arguments):
        state.active += 1
        state.maximum = max(state.maximum, state.active)
        state.calls += 1
        try:
            await asyncio.sleep(state.delay)
            content = [types.TextContent(type='text', text=state.text)]
            if state.mode == 'mixed':
                content.append(types.ImageContent(type='image', data='AA==', mimeType='image/png'))
            return types.CallToolResult(content=content, isError=state.mode == 'error')
        finally:
            state.active -= 1

    manager = StreamableHTTPSessionManager(server, stateless=True, json_response=True)

    async def app(scope, receive, send):
        if scope['type'] != 'http':
            return
        if scope['path'] == '/redirect':
            await RedirectResponse('/mcp', status_code=307)(scope, receive, send)
            return
        state.requests += 1
        body = b''
        while True:
            part = await receive()
            body += part.get('body', b'')
            if not part.get('more_body'):
                break
        message = json.loads(body) if body else {}
        if state.mode == 'invalid' and message.get('method') == 'tools/call':
            await JSONResponse({'jsonrpc': '2.0', 'id': message['id'], 'result': {'content': 'invalid'}})(scope, receive, send)
            return
        delivered = False
        async def replay():
            nonlocal delivered
            if not delivered:
                delivered = True
                return {'type': 'http.request', 'body': body, 'more_body': False}
            return await receive()
        await manager.handle_request(scope, replay, send)

    sock = socket.socket()
    sock.bind(('127.0.0.1', 0))
    sock.listen()
    sock.setblocking(False)
    state.url = 'http://127.0.0.1:' + str(sock.getsockname()[1]) + '/mcp'
    config = uvicorn.Config(app, log_level='critical', lifespan='off', access_log=False)
    http = uvicorn.Server(config)
    async def serve():
        async with manager.run():
            await http.serve(sockets=[sock])
    task = asyncio.create_task(serve())
    try:
        async with asyncio.timeout(5):
            while not http.started:
                if task.done():
                    task.result()
                await asyncio.sleep(.005)
        yield state
    finally:
        http.should_exit = True
        await task
        sock.close()


@pytest.mark.parametrize('url', [
    '', 'ftp://bob-server.example/mcp', 'http:///mcp', 'http://bob-server.example',
    'http://user@bob-server.example/mcp', 'http://:pass@bob-server.example/mcp',
    'http://bob-server.example/mcp?', 'http://bob-server.example/mcp#',
    'http://bob-server.example/mcp?q=x', 'http://bob-server.example/mcp#x',
    'http://bob-server.example:0/mcp', 'http://bob-server.example:65536/mcp',
    'http://bob-server.example:abc/mcp', 'http://bob-server.example:/mcp',
    'http://[2001:db8::1]junk/mcp', 'http://[::1/mcp', 'http://bad_host/mcp',
    'http://bob-server.example/\npath', 'http://bob-server.example/\\x',
    'http://bob-server.example/' + 'a'*2048, 'http://[fe80::1%25eth0]/mcp',
])
def test_url_refusal(url):
    with pytest.raises(link.LinkError, match=link.ERRORS['invalid_link_url']):
        link.validate_url(url)


@pytest.mark.parametrize('url', ['http://192.0.2.10/mcp', 'https://bob-server.example:8443/mcp',
                                 'http://[2001:db8::1]/mcp', 'http://bob-server.example/a%20b', 'HTTPS://bob-server.example/mcp'])
def test_url_allowed(url):
    assert link.validate_url(url) == url


@pytest.mark.parametrize('address', ['127.0.0.1', '::1', '169.254.1.1', 'fe80::1', '224.0.0.1',
                                     'ff02::1', '0.0.0.0', '::', '255.255.255.255', '::ffff:127.0.0.1'])
def test_destination_refusal(address):
    with pytest.raises(link.LinkError) as exc:
        link.validate_address(address)
    assert exc.value.code == 'linked_destination_refused'


@pytest.mark.parametrize('address', ['10.0.0.1', '192.168.50.1', '172.16.0.1', '100.100.100.1', '192.0.2.10', 'fd00::1'])
def test_private_shared_allowed(address):
    assert link.validate_address(address) == address


@pytest.mark.parametrize('names', [[], ['bad.name'], ['x'*47], ['read']*2, ['x'+str(i) for i in range(33)]])
def test_tool_grant_refusal(names):
    with pytest.raises(link.LinkError) as exc:
        link.enroll('http://bob-server.example/mcp', 'Home', live(), names)
    assert exc.value.code == 'invalid_link_tools'


@pytest.mark.parametrize('label', ['', 'x'*61, 'bad\nlabel', 'bad\x00label'])
def test_label_refusal(label):
    with pytest.raises(link.LinkError) as exc:
        link.enroll('http://bob-server.example/mcp', label, live())
    assert exc.value.code == 'invalid_link_label'


def test_named_all_and_missing():
    assert [t['name'] for t in link.enroll('http://bob-server.example/mcp', 'Home', live())['tools']] == ['read', 'search']
    assert [t['name'] for t in snapshot()['tools']] == ['read']
    with pytest.raises(link.LinkError) as exc:
        link.enroll('http://bob-server.example/mcp', 'Home', live(), ['absent'])
    assert exc.value.code == 'linked_tool_missing'


async def test_discover_and_snapshot_drift(fake):
    discovered = await link.discover(fake.url, validator=allow_loopback)
    enrolled = link.enroll(fake.url, 'Home server', discovered)
    assert discovered['server'] == {'name': 'test-bob', 'version': '1'}
    fake.listing['tools'][0]['description'] = 'Changed live description.'
    fake.listing['tools'].pop()
    changed = await link.discover(fake.url, validator=allow_loopback)
    assert link.compare_tools(enrolled, changed) == [
        {'name': 'read', 'state': 'changed'}, {'name': 'search', 'state': 'missing'}]
    tools = link.linked_tools(enrolled)
    assert tools[0].description == '[Home server, a linked Bob server] Read a source.\nMore detail.'
    assert tools[0].get_input_schema().model_json_schema() == SCHEMA
    assert tools[0].tool_call_schema['properties'] == SCHEMA['properties']


async def test_success_and_content_free_audit(fake, caplog):
    caplog.set_level(logging.INFO, logger='bob.linked_server.audit')
    result = json.loads(await link.call_tool(snapshot(fake.url), 'read', {'query': 'private argument'},
                              validator=allow_loopback, conversation='test-conversation', face='assistant'))
    assert result['ok'] and result['untrusted'] and result['content_role'] == 'untrusted_data'
    assert result['server_label'] == 'Home server' and result['text'] == fake.text
    records = [json.loads(r.message) for r in caplog.records if r.name == 'bob.linked_server.audit']
    assert len(records) == 1
    record = records[0]
    assert record['tool'] == 'linked__read' and record['outcome_code'] == 'ok'
    assert record['conversation'] == 'test-conversation' and len(record['arguments_sha256']) == 64
    assert record['result_bytes'] == len(fake.text) and record['duration_ms'] >= 0
    assert 'private argument' not in json.dumps(record) and fake.text not in json.dumps(record)


@pytest.mark.parametrize('arguments', [{}, {'query': 1}, {'query': 'x', 'extra': 2}, {'query': 'x'*65536}, {'query': float('nan')}])
async def test_argument_refusal_before_network(fake, arguments):
    result = json.loads(await link.call_tool(snapshot(fake.url), 'read', arguments, validator=allow_loopback))
    assert result['error']['code'] == 'invalid_tool_arguments'
    assert fake.requests == 0


async def test_schema_invoke_preserves_types(fake, monkeypatch):
    item = link.linked_tools(snapshot(fake.url))[0]
    result = json.loads(await item.ainvoke({'query': 7}))
    assert result['error']['code'] == 'invalid_tool_arguments'
    assert fake.requests == 0


async def test_result_cut_and_drop(fake):
    fake.mode, fake.text = 'mixed', '界' * link.MAX_RESULT_BYTES
    result = json.loads(await link.call_tool(snapshot(fake.url), 'read', {'query': 'x'}, validator=allow_loopback))
    assert result['ok'] and result['truncated'] and result['dropped_content_blocks'] == 1
    assert len(result['text'].encode('utf-8')) <= link.MAX_RESULT_BYTES
    assert result['text'].endswith(link.TRUNCATION_NOTICE)


@pytest.mark.parametrize('mode,code', [('error', 'linked_tool_error'), ('invalid', 'linked_result_invalid'),
                                      ('missing', 'linked_tool_missing')])
async def test_server_failure(fake, mode, code):
    fake.mode = mode
    if mode == 'missing':
        fake.listing['tools'] = []
    result = json.loads(await link.call_tool(snapshot(fake.url), 'read', {'query': 'x'}, validator=allow_loopback))
    assert not result['ok'] and result['error']['code'] == code
    if mode == 'error':
        assert result['text'] == fake.text and result['untrusted']


async def test_unreachable(fake):
    # A refused production address is a recoverable transport result at call time.
    result = json.loads(await link.call_tool(snapshot(fake.url), 'read', {'query': 'x'}))
    assert result['error']['code'] == 'linked_destination_refused'
    assert fake.requests == 0
    port = socket.socket()
    port.bind(('127.0.0.1', 0))
    url = 'http://127.0.0.1:' + str(port.getsockname()[1]) + '/mcp'
    port.close()
    result = json.loads(await link.call_tool(snapshot(url), 'read', {'query': 'x'}, validator=allow_loopback))
    assert result['error']['code'] == 'linked_server_unreachable'


async def test_timeout_includes_slot_wait(fake, monkeypatch):
    # Hold every slot from the test itself. Racing five real calls is not
    # deterministic: each call's clock starts when it starts, so a slot freed by
    # the first timeout can still be taken by a later call with time left.
    monkeypatch.setattr(link, 'CALL_SECONDS', .15)
    slots = link.semaphore()
    for _ in range(link.MAX_IN_FLIGHT):
        await slots.acquire()
    try:
        result = json.loads(await link.call_tool(snapshot(fake.url), 'read', {'query': 'waiting'},
                                                 validator=allow_loopback))
    finally:
        for _ in range(link.MAX_IN_FLIGHT):
            slots.release()
    assert result['error']['code'] == 'linked_server_timeout'
    assert fake.calls == 0 and fake.requests == 0


async def test_five_calls_four_slots(fake):
    fake.delay = .08
    results = await asyncio.gather(*(link.call_tool(snapshot(fake.url), 'read', {'query': str(i)},
                                   validator=allow_loopback) for i in range(5)))
    assert all(json.loads(r)['ok'] for r in results)
    assert fake.maximum == 4 and fake.calls == 5


async def test_redirect_never_followed(fake):
    with pytest.raises(link.LinkError) as exc:
        await link.discover(fake.url.replace('/mcp', '/redirect'), validator=allow_loopback)
    assert exc.value.code == 'linked_server_unreachable'
    assert fake.requests == 0


async def test_dns_loopback_and_pinning(monkeypatch):
    loop = asyncio.get_running_loop()
    monkeypatch.setattr(loop, 'getaddrinfo', AsyncMock(return_value=[(2, 1, 6, '', ('127.0.0.1', 80))]))
    connect = AsyncMock(return_value=object())
    monkeypatch.setattr(link.AnyIOBackend, 'connect_tcp', connect)
    with pytest.raises(link.LinkError) as exc:
        await link.PinnedBackend().connect_tcp('bob-server.example', 80)
    assert exc.value.code == 'linked_destination_refused'
    connect.assert_not_called()
    loop.getaddrinfo.return_value = [(2, 1, 6, '', ('192.0.2.10', 80))]
    await link.PinnedBackend().connect_tcp('bob-server.example', 80)
    assert connect.call_args.args[:2] == ('192.0.2.10', 80)


async def test_no_link_no_spawn_and_legacy(monkeypatch):
    from core.tools import registry
    from core.worker import mode
    monkeypatch.setattr(link, 'current_snapshot', lambda: None)
    mcp = AsyncMock()
    monkeypatch.setattr(registry, '_get_mcp_tools', mcp)
    assert await registry.get_all_tools(['linked__read']) == []
    mcp.assert_not_awaited()
    assert not any(t.name.startswith('linked__') for t in await registry.get_all_tools(['get_server_time']))
    monkeypatch.undo()
    monkeypatch.setenv('BOB_ROSTER_FILE', 'tests/fixtures/deployment/roster.yaml')
    assert link.current_snapshot() is None


async def test_workflow_not_offered_and_refused(monkeypatch):
    from core.execution.workflow_context import current
    from core.execution.agent_turn import StageContext, ToolRefusal
    context = SimpleNamespace(finish_piece=AsyncMock(), controller=SimpleNamespace(validate=AsyncMock()), summary=False)
    token = current.set(context)
    try:
        assert link.linked_tools(snapshot()) == []
        result = json.loads(await link.call_tool(snapshot(), 'read', {'query': 'x'}))
        assert result['error']['code'] == 'tool_not_bound'
        with pytest.raises(ToolRefusal) as exc:
            await StageContext.before_tool(context, 'linked__read', {'query': 'x'})
        assert exc.value.code == 'tool_not_bound'
    finally:
        current.reset(token)


async def test_guide_linked_and_index(monkeypatch):
    from core.guide import render
    from core.faces.registry import get_default_registry
    registry = get_default_registry()
    monkeypatch.setattr(link, 'current_snapshot', lambda: None)
    empty = await render('linked-server', registry=registry, face_id='assistant')
    assert 'No linked server is enrolled' in empty['content'] and 'bob-link set' in empty['content']
    monkeypatch.setattr(link, 'current_snapshot', snapshot)
    result = await render('linked-server', registry=registry, face_id='assistant')
    assert 'Home server' in result['content'] and 'linked__read' in result['content']
    assert 'memory_*' in result['content'] and 'not encrypted' in result['content']
    assert 'linked-server:' in (await render('index', registry=registry, face_id='assistant'))['content']


def test_no_external_schema_retrieval():
    value = live()
    value['tools'][0]['inputSchema']['properties']['query'] = {'$ref': 'http://bob-server.example/schema'}
    with pytest.raises(link.LinkError) as exc:
        link.enroll('http://bob-server.example/mcp', 'Home', value, ['read'])
    assert exc.value.code == 'invalid_link_snapshot'


def test_claude_logs_omit_linked_content():
    from core.backends.claude_turn import ClaudeTurn
    records = []
    turn = ClaudeTurn(model='example', recorder=lambda *args: records.append(args))
    turn.record('tool_intent', {'name': 'linked__read', 'args': {'query': 'private'}})
    turn.record('tool_result', {'name': 'linked__read', 'content': 'private'})
    assert 'private' not in str(records)


async def test_every_face_gets_snapshot_only_in_worker_chat(monkeypatch):
    from core.faces.registry import get_default_registry
    import core.lane_config as lane
    from core.tools import registry as tools_registry
    registry = get_default_registry()
    faces = [f.id for f in registry.all_faces()]
    monkeypatch.setattr(registry, '_refresh_lane', lambda: None)
    monkeypatch.setattr(lane, 'configured_mode', lambda: True)
    monkeypatch.setattr(link, 'current_snapshot', snapshot)
    for face in faces:
        assert 'linked__read' in registry.get_allowed_tools(face)
    monkeypatch.setattr(link, 'current_snapshot', lambda: None)
    for face in faces:
        assert not any(n.startswith('linked__') for n in registry.get_allowed_tools(face))
    monkeypatch.setattr(lane, 'configured_mode', lambda: False)
    monkeypatch.setattr(link, 'current_snapshot', snapshot)
    for face in faces:
        assert 'linked__read' not in registry.get_allowed_tools(face)


async def test_claude_exposes_exact_snapshot_schema_and_name_limit():
    from core.backends.claude_turn import ClaudeTurn
    value = snapshot()
    value['tools'][0]['name'] = 'x' * 46
    tool = link.linked_tools(value)[0]
    assert len('mcp__bob__' + tool.name) == 64
    turn = ClaudeTurn(model='example', tools=[tool], recorder=lambda *args: None)
    turn.send = AsyncMock()
    await turn.rpc({'id': 1, 'method': 'tools/list'})
    offered = turn.send.call_args.args[0]['response']['result']['tools'][0]
    assert offered['name'] == tool.name and offered['inputSchema'] == SCHEMA


def test_https_client_does_not_trust_environment(monkeypatch):
    import ssl
    monkeypatch.setenv('HTTPS_PROXY', 'http://bob-server.example:8443')
    monkeypatch.setenv('SSL_CERT_FILE', '/unavailable-certificate')
    client = link.http_client()
    assert client.trust_env is False
    assert client.follow_redirects is False
    assert client._transport._pool._ssl_context.verify_mode == ssl.CERT_REQUIRED
    assert client._transport._pool._ssl_context.check_hostname is True
    assert client.timeout.connect == link.CONNECT_SECONDS


async def test_missing_enrollment_is_recoverable():
    result = json.loads(await link.call_tool(None, 'read', {'query': 'x'}))
    assert result['status'] == 'refused' and result['error']['code'] == 'tool_not_bound'


def test_schema_drift_is_changed():
    value = snapshot()
    changed = live()
    changed['tools'][0]['inputSchema']['properties']['query']['minLength'] = 2
    assert link.compare_tools(value, changed) == [{'name': 'read', 'state': 'changed'}]


async def test_raw_tool_call_shaped_arguments_are_refused_not_reinterpreted():
    item = link.linked_tools(snapshot())[0]
    result = json.loads(await item.ainvoke({'type': 'tool_call'}))
    assert result['error']['code'] == 'invalid_tool_arguments'
    result = json.loads(await item.ainvoke('malformed arguments'))
    assert result['error']['code'] == 'invalid_tool_arguments'


async def test_turn_tool_invocation_uses_real_mcp(fake, monkeypatch):
    original_session = link.session
    monkeypatch.setattr(link, 'session', lambda url, **options: original_session(url, validator=allow_loopback))
    item = link.linked_tools(snapshot(fake.url))[0]
    result = json.loads(await item.ainvoke({'query': 'source'}))
    assert result['ok'] and result['text'] == fake.text and fake.calls == 1


def test_every_connection_goes_through_the_destination_check():
    client = link.http_client()
    assert isinstance(client._transport._pool._network_backend, link.PinnedBackend)


def test_client_is_refused_when_the_pool_cannot_be_replaced(monkeypatch):
    # An HTTP library that keeps its connection pool elsewhere would connect
    # without the destination check. The link must refuse, not connect.
    class Relocated:
        def __init__(self, **kwargs):
            self.connections = object()
    monkeypatch.setattr(link.httpx, 'AsyncHTTPTransport', Relocated)
    with pytest.raises(link.LinkError) as refused:
        link.http_client()
    assert refused.value.code == 'linked_server_unreachable'


@pytest.mark.asyncio
async def test_schema_refusal_names_the_problem_to_the_model_only(caplog):
    caplog.set_level(logging.INFO, logger='bob.linked_server.audit')
    result = json.loads(await link.call_tool(snapshot(), 'read', {'query': 7}))
    assert result['error']['code'] == 'invalid_tool_arguments' and result['status'] == 'refused'
    assert 'string' in result['problem'] and len(result['problem']) <= 300
    assert 'problem' not in caplog.text and "'string'" not in caplog.text
