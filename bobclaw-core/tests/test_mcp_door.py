"""The door for outside agents: one list, one answer shape, errors with a next step, long work, old names."""
import asyncio
import json
import re

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer
from mcp.shared.memory import create_connected_server_and_client_session as connect

from core.mcp import answers, runs
from core.mcp.answers import MAX_CHARS, Refused
from core.mcp.door import INSTRUCTIONS, OLD
from core.mcp.server import MCPConfig, build_server
from core.workflow_surface import WorkflowSurface
from test_workflow_authority import setup, start

RUN = '00000000-0000-0000-0000-00000000000a'
CHAT = '00000000-0000-0000-0000-00000000000c'
LONG = 'ä"\n' * 30_000


@pytest.fixture(autouse=True)
def mock_redis():
    yield


class Gateway:
    """Answers like the real one, as far as the door reads it. `say` replaces one route."""
    def __init__(self):
        self.hits, self.say, self.chats, self.frames = [], {}, 0, []

    async def handle(self, request):
        body = await request.json() if request.can_read_body else dict(request.query)
        self.hits.append((request.method, request.path, body))
        if request.path == '/ws/chat':
            return await self.chat(request)
        for path, value in self.say.items():
            if re.fullmatch(path, request.path):
                value = value(body) if callable(value) else value
                return value if isinstance(value, web.Response) else web.json_response(value)
        if (request.method, request.path) == ('POST', '/conversations'):
            self.chats += 1
            return web.json_response({'id': f'00000000-0000-0000-0000-{self.chats:012d}'})
        return web.json_response(DEFAULT.get(request.path, {'items': [], 'next_cursor': None}))

    async def chat(self, request):
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        self.frames.append(await ws.receive_json())
        for step in self.say.get('chat', [{'type': 'chunk', 'content': 'Three.'}, {'type': 'message_complete'}]):
            if isinstance(step, asyncio.Event):
                await step.wait()
            else:
                await ws.send_json(step)
        await ws.close()
        return ws


DEFAULT = {
    '/faces': [{'id': 'assistant', 'preferred_backend': 'one'}, {'id': 'reviewer', 'preferred_backend': 'one'}],
    '/backends/catalog': [{'backend': 'one', 'kind': 'cloud', 'available': True, 'model': 'm', 'models': ['m']}],
    '/agent-services/catalog': {'teams': [], 'model_faces': [], 'worker_choices': {}},
    '/agent-memory/status': {'counts_by_kind': {'family_memory': 3}},
    '/bob-inspection/projects_list': {'items': [], 'total': 2, 'next_offset': None},
    '/teams': {'items': [{'id': 'pair', 'revision': 4, 'topology': 'four-step-readonly/v1', 'runnable': True}], 'next_cursor': None},
}


@pytest.fixture
async def gateway():
    fake, app = Gateway(), web.Application()
    app.router.add_route('*', '/{tail:.*}', fake.handle)
    server = TestServer(app)
    await server.start_server()
    fake.url = str(server.make_url('/')).rstrip('/')
    yield fake
    await server.close()


def door(gateway=None, faces=(), work=False):
    cfg = MCPConfig('t.t.t', gateway.url if gateway else 'http://unused', list(faces), work_read_tools=work)
    if work:
        type(cfg).personal_memory_allowed, before = property(lambda self: True), type(cfg).personal_memory_allowed
        try:
            return build_server(cfg)
        finally:
            type(cfg).personal_memory_allowed = before
    return build_server(cfg)


async def ask(mcp, name, **args):
    async with connect(mcp._mcp_server) as client:
        result = await client.call_tool(name, args)
        assert len(result.content[0].text) <= MAX_CHARS and result.structuredContent is None
        return result.isError, result.content[0].text


async def good(mcp, name, **args):
    error, text = await ask(mcp, name, **args)
    assert not error, text
    return json.loads(text)


async def bad(mcp, name, **args):
    error, text = await ask(mcp, name, **args)
    assert error and 'Next: ' in text and 'Repeat: ' in text, text
    return text


# ---- the list

async def test_list_is_smaller_than_before_marked_and_the_same_every_time():
    async def listed():
        async with connect(door(work=True)._mcp_server) as client:
            start = await client.initialize()
            return start, [t.model_dump(mode='json', by_alias=True, exclude_none=True) for t in (await client.list_tools()).tools]
    (start, tools), (_, again) = await listed(), await listed()
    assert json.dumps(tools) == json.dumps(again)
    names = [t['name'] for t in tools]
    old = [n for n in names if n in OLD]
    assert names[:2] == ['bob_map', 'bob_guide'] and names[-len(old):] == old
    assert set(old) == set(OLD) and len(names) - len(old) == 24
    # 46 tools took 28,400 characters before.
    assert len(json.dumps(tools)) < 25_000 and len(json.dumps(tools[:-len(old)])) < 14_500
    for tool in tools:
        marks = tool['annotations']
        assert {'readOnlyHint', 'idempotentHint', 'openWorldHint'} <= set(marks), tool['name']
        assert marks['readOnlyHint'] or 'destructiveHint' in marks, tool['name']
        assert 'outputSchema' not in tool and 'title' not in tool['inputSchema']
        assert not {'limit', 'offset', 'max_bytes', 'max_chars'} & set(tool['inputSchema'].get('properties', {}))
        assert tool.get('_meta') == ({'anthropic/alwaysLoad': True} if tool['name'] == 'bob_map' else None)
    assert {t['name'] for t in tools if t['annotations'].get('destructiveHint')} == {
        'run_stop', 'cancel_team_run', 'cancel_team_run_v2', 'workflow_run_stop'}
    assert start.serverInfo.version and start.instructions == INSTRUCTIONS


async def test_instructions_stand_alone_in_512_characters():
    first = INSTRUCTIONS.split('\n')[0]
    assert 400 < len(first) <= 512
    for word in ('bob_map first', '`more`', 'run_read(', 'never orders', 'Only the owner'):
        assert word in first


def test_every_old_name_says_its_new_one():
    tools = {t.name: t for t in door()._tool_manager.list_tools()}
    for name, (new, _) in OLD.items():
        if new:
            assert tools[name].description == f'Old name of {new}.'
            assert re.match(r'\w+', new)[0] in tools
        else:
            assert 'only the owner decides' in tools[name].description


async def test_old_names_still_answer_as_before(gateway):
    gateway.say['/system/ports'] = {'gateway': 1}
    gateway.say['/agent-memory/status'] = lambda _: web.Response(status=403, text='memory_scope_required')
    assert await good(door(gateway), 'get_server_time') == {'gateway': 1}
    assert await ask(door(gateway), 'bob_memory_status') == (False, '[error:http_403] memory_scope_required')


# ---- the map

async def test_map_first_page_is_small_and_names_one_next_step(gateway):
    page = await good(door(gateway), 'bob_map')
    assert page['areas']['agents'] == 2 and page['areas']['teams'] == '1 of 1 ready' and page['areas']['memory'] == '3 notes'
    assert page['projects'] == 2 and page['next'].startswith('bob_memory_search') and 'running' not in page
    assert len(json.dumps(page)) < 900


async def test_map_puts_first_what_waits_for_the_owner(gateway):
    gateway.say['/agent-services/runs'] = {'items': [
        {'id': RUN, 'team': 'pair', 'status': 'running', 'updated_at': '2'}, {'id': CHAT, 'team': 'pair', 'status': 'paused', 'reason': 'budget', 'updated_at': '1'}], 'next_cursor': None}
    page = await good(door(gateway), 'bob_map')
    assert [r['id'] for r in page['running']] == ['team-' + RUN]
    assert page['waiting_for_owner'] == [{'id': 'team-' + CHAT, 'name': 'pair', 'state': 'paused', 'why': 'budget'}]
    assert page['next'].startswith(f"run_read(id='team-{CHAT}')")


async def test_map_says_what_a_small_access_may_not_do(gateway):
    def no(_):
        return web.json_response({'error': {'code': 'researcher_face_not_authorized'}}, status=403)
    gateway.say = {'/agent-memory/status': lambda _: web.Response(status=403, text='memory_scope_required'),
                   '/teams': no, '/workflows': no, '/workflow-runs': no, '/bob-inspection/projects_list': no}
    page = await good(door(gateway, ['reviewer']), 'bob_map')
    assert page['may'] == ['chat with agents'] and page['areas']['agents'] == 1
    assert {'read projects and files', 'read and save memory', 'start teams, propose workflows'} <= set(page['may_not'])
    assert page['areas']['memory'] == page['areas']['teams'] == 'off for you'
    assert not [h for h in gateway.hits if h[1] in ('/workflow-runs', '/agent-services/runs')]
    agents = await good(door(gateway, ['reviewer']), 'bob_map', area='agents')
    assert [a['id'] for a in agents['items']] == ['reviewer'] and agents['not_yours'].startswith('1 more')
    assert 'does not cover' in await bad(door(gateway, ['reviewer']), 'bob_map', area='agents', id='assistant')


async def test_map_is_not_a_lie_when_bob_is_away():
    assert 'cannot be reached' in await bad(door(type('Off', (), {'url': 'http://127.0.0.1:1'})), 'bob_map')


# ---- answers

async def test_long_texts_come_in_pages_that_join_without_a_gap(gateway):
    gateway.say['/bob-guide'] = lambda _: {'topic': 'tools', 'content': LONG}
    text, cursor, pages = '', '', 0
    while cursor is not None:
        page = await good(door(gateway), 'bob_guide', cursor=cursor)
        text, cursor, pages = text + page['text'], page['more'], pages + 1
    assert text == LONG and pages > 3


async def test_file_pages_never_cut_a_character(gateway):
    data = ('ก"\n' * 9000).encode()

    def read(body):
        part = data[body['offset']:body['offset'] + body['max_bytes']]
        end = body['offset'] + len(part)
        return {'path': 'a', 'content': part.decode('utf-8', 'replace'), 'redacted': False, 'size': len(data), 'next_offset': end, 'truncated': end < len(data)}
    gateway.say['/bob-inspection/project_files_read'] = read
    text, cursor = '', ''
    while cursor is not None:
        page = await good(door(gateway), 'project_files_read', project_id='p', path='a', cursor=cursor)
        text, cursor = text + page['text'], page['more']
    assert text.encode() == data


async def test_lists_keep_whole_entries_and_lose_none(gateway):
    notes = [{'source_id': f'n{i}', 'excerpt': '"' * 600, 'truncated': False} for i in range(60)]
    gateway.say['/agent-memory/search'] = lambda b: {'items': notes[b['offset']:b['offset'] + b['limit']], 'matched_records': 60,
        'next_offset': b['offset'] + b['limit'] if b['offset'] + b['limit'] < 60 else None}
    seen, cursor = [], ''
    while cursor is not None:
        page = await good(door(gateway), 'bob_memory_search', query='', cursor=cursor, limit=50)
        seen, cursor = seen + page['items'], page['more']
    assert [r['source_id'] for r in seen] == [n['source_id'] for n in notes]
    assert all(r['text'] == '"' * 600 for r in seen)


async def test_no_answer_is_ever_too_long(gateway):
    big = {'id': 'x' * 9, 'name': LONG, 'description': LONG, 'instructions': LONG, 'has_managed_workspace': True,
           'conversations': [{'id': 'c', 'title': LONG}] * 100}
    gateway.say = {'/bob-inspection/project_read': big, '/bob-inspection/projects_list': {'items': [big] * 20, 'total': 20, 'next_offset': None},
                   '/bob-inspection/project_git': {'is_repository': True, 'branches': [LONG] * 20, 'commits': [{'subject': LONG}] * 10},
                   '/bob-inspection/project_files_list': {'path': '', 'items': [f'file {i} ' + 'x' * 200 for i in range(2000)]},
                   '/bob-inspection/bob_installation': {'version': 1, 'agents': [LONG] * 9},
                   '/agent-memory/read': {'source_id': 'n', 'content': LONG[:12000], 'next_offset': 12000, 'total_chars': len(LONG), 'provenance': {'path': LONG}},
                   '/faces': [{'id': 'assistant', 'blurb': LONG}] * 50}
    mcp = door(gateway)
    for name, args in (('project_read', {'project_id': 'p'}), ('projects_list', {}), ('project_git', {'project_id': 'p'}), ('project_files_list', {'project_id': 'p'}),
                       ('bob_memory_read', {'source_id': 'n'}), ('bob_map', {'area': 'agents'}), ('bob_map', {'area': 'install'}),
                       ('bob_map', {'area': 'install', 'id': 'agents'})):
        assert 'more' in await good(mcp, name, **args), name


# ---- errors

async def test_errors_say_what_to_do(gateway):
    mcp = door(gateway)
    assert "There is no tool 'nope'" in await bad(mcp, 'nope')
    said = await bad(mcp, 'run_start', team='pair', tusk='x')
    assert 'task is missing' in said and 'tusk is not an argument, there are: team, task' in said
    assert "Team 'budget' does not exist. You may use: pair." in await bad(mcp, 'run_start', team='budget', task='x')
    assert 'is not from this tool' in await bad(mcp, 'bob_memory_search', query='', cursor='abc')
    assert "bob_guide() lists them" in await bad(door(await saying(gateway, '/bob-guide', 400, 'invalid')), 'bob_guide', topic='nope')
    assert 'Bob had a fault of its own in project_git' in await bad(door(await saying(gateway, '/bob-inspection/project_git', 200, '[]')), 'project_git', project_id='p')
    assert 'wait 15 seconds' in await bad(door(await saying(gateway, '/agent-memory/search', 503, 'x')), 'bob_memory_search', query='a')
    assert 'does not accept this sign-in' in await bad(door(await saying(gateway, '/faces', 401, '')), 'bob_map')


async def saying(gateway, path, status, text):
    gateway.say[path] = lambda _: web.Response(status=status, text=text)
    return gateway


@pytest.mark.parametrize('body', ['', 'memory_scope_required', '{"error":{"code":"x","detail":{"a":1}}}', '{"error":"text"}', '[]', '{}', '"x"', '<html>', '{"code":"y"}'])
@pytest.mark.parametrize('status', [400, 401, 403, 404, 409, 413, 418, 422, 429, 500, 503])
def test_every_refusal_has_a_next_step(status, body):
    no = answers.refusal(status, body)
    assert ' Next: ' in str(no) and ' Repeat: ' in str(no) and no.status == status


async def test_an_unsure_save_is_not_simply_repeated(gateway):
    said = await bad(door(await saying(gateway, '/agent-memory/save', 502, '')), 'bob_memory_save', content='x')
    assert 'Nobody knows whether the note was saved' in said and 'only if it is not there' in said


# ---- chats and long work

async def test_chat_gives_its_id_after_the_wait_and_the_answer_later(gateway, monkeypatch):
    monkeypatch.setattr(runs, 'WAIT', 0.2)
    ready = asyncio.Event()
    gateway.say['chat'] = [{'type': 'chunk', 'content': 'Three '}, ready, {'type': 'chunk', 'content': 'beds.'}, {'type': 'message_complete'}]
    async with connect(door(gateway)._mcp_server) as client:
        async def call(name, **args):
            result = await client.call_tool(name, args)
            return result.isError, json.loads(result.content[0].text) if not result.isError else result.content[0].text
        _, page = await call('chat_with_face', message='How many?')
        assert page['state'] == 'working' and page['id'] == 'chat-' + page['conversation_id'] and page['next'].startswith('run_read')
        error, said = await call('chat_with_face', message='And now?', conversation_id=page['id'])
        assert error and 'still works on your last message' in said
        _, listed = await call('run_list')
        assert [r['id'] for r in listed['items']] == [page['id']]
        ready.set()
        _, done = await call('run_read', id=page['id'], wait=5)
        assert (done['state'], done['text'], done['more']) == ('done', 'Three beds.', None)
        _, more = await call('chat_with_face', message='And now?', conversation_id=page['id'])
        assert more['conversation_id'] == page['conversation_id'] and gateway.chats == 1


async def test_two_agents_never_share_a_hidden_conversation(gateway):
    mcp = door(gateway)
    one, two = await good(mcp, 'chat_with_face', message='a'), await good(mcp, 'chat_with_face', message='b')
    assert one['conversation_id'] != two['conversation_id']
    assert [f['conversation_id'] for f in gateway.frames] == [one['conversation_id'], two['conversation_id']]


async def test_a_chat_that_asks_says_so_at_once_and_a_late_answer_is_read(gateway):
    over, mcp = asyncio.Event(), door(gateway)
    gateway.say['chat'] = [{'type': 'question', 'question': 'Which bed?', 'choices': ['a', 'b']}, over, {'type': 'chunk', 'content': 'I wait.'}, {'type': 'message_complete'}]
    page = await asyncio.wait_for(good(mcp, 'chat_with_face', message='x'), 5)
    assert page['state'] == 'asks' and page['waits_for_the_owner']['question'] == 'Which bed?' and 'tell the owner' in page['next']
    over.set()
    await asyncio.sleep(0.1)
    # The question was answered later in the app, and the agent went on without anybody listening.
    gateway.say['/conversations/' + page['conversation_id']] = {'title': 'mcp:assistant'}
    gateway.say[f"/conversations/{page['conversation_id']}/messages"] = {'items': [{'role': 'assistant', 'content': 'Bed a is dry.'}]}
    assert (await good(mcp, 'run_read', id=page['id']))['text'] == 'Bed a is dry.'


async def test_a_failed_chat_is_an_error_and_keeps_the_words(gateway):
    gateway.say['chat'] = [{'type': 'chunk', 'content': 'Half'}, {'type': 'error', 'code': 'state_error', 'message': 'boom'}]
    assert 'boom [state_error]' in await bad(door(gateway), 'chat_with_face', message='x')


async def test_a_private_chat_of_the_owner_is_not_read(gateway):
    gateway.say = {f'/conversations/{CHAT}': {'title': 'Doctor'}, f'/conversations/{CHAT}/messages': {'items': [{'role': 'assistant', 'content': 'SECRET'}]}}
    assert 'SECRET' not in await bad(door(gateway), 'run_read', id='chat-' + CHAT)
    gateway.say[f'/conversations/{CHAT}'] = {'title': 'mcp:assistant'}
    assert (await good(door(gateway), 'run_read', id='chat-' + CHAT))['text'] == 'SECRET'
    assert 'was not opened by' in await bad(door(gateway, ['reviewer']), 'run_read', id='chat-' + CHAT)


async def test_after_a_restart_an_old_answer_is_not_told_as_the_new_one(gateway):
    gateway.say[f'/conversations/{CHAT}'] = {'title': 'mcp:assistant'}
    for newest, state in (({'role': 'user', 'content': 'Second?'}, 'working'), ({'role': 'assistant', 'content': ''}, 'broken off'), ({'role': 'assistant', 'content': 'Two.'}, 'done')):
        gateway.say[f'/conversations/{CHAT}/messages'] = {'items': [newest, {'role': 'assistant', 'content': 'One.'}]}
        page = await good(door(gateway), 'run_read', id='chat-' + CHAT)
        assert page['state'] == state and page.get('text', '') == (newest['content'] if state == 'done' else '')


# ---- teams

def team_run(**more):
    return {'run': {'id': RUN, 'team': 'pair', 'status': 'completed', 'result': 'Three.', 'planned_calls': 4, 'completed_steps': 4, 'calls_used': 4,
                    'effective_call_limit': 10, 'flags': [], **more}, 'events': [], 'receipts': [{'step': 1, 'role': 'worker', 'output': 'x' * 2000}],
            'next_receipt_cursor': None, 'next_cursor': None}


async def test_same_start_is_the_same_run_and_a_new_key_another(gateway):
    gateway.say['/agent-services/runs'] = team_run(status='accepted')
    mcp = door(gateway)
    for args in ({}, {}, {'request_key': 'two'}, {'calls': 20}):
        page = await good(mcp, 'run_start', team='pair', task='Count.', **args)
        assert page['id'] == 'team-' + RUN and page['next'].startswith('run_read')
    keys = [h[2]['request_key'] for h in gateway.hits if h[0] == 'POST']
    assert keys[0] == keys[1] and len(set(keys)) == 3 and keys[2] == 'two'


async def test_a_run_that_needs_the_owner_is_refused_with_the_way_out(gateway):
    def no(code, status):
        return lambda body: web.json_response({'error': {'code': code}}, status=status)
    mcp = door(gateway)
    for args, say in (({'calls': 300}, no('confirmation_required', 409)), ({'project_id': 'p'}, no('resource_not_found', 404))):
        gateway.say['/agent-services/runs'] = say
        assert 'needs the owner first' in await bad(mcp, 'run_start', team='pair', task='Much.', **args)
    gateway.say['/agent-services/runs'] = no('resource_not_found', 404)
    assert 'not yours' in await bad(mcp, 'run_start', team='pair', task='Much.', conversation_id=CHAT)
    assert not [h for h in gateway.hits if 'grant' in h[1]]


async def test_run_read_knows_the_kind_from_the_id_and_asks_around_without_it(gateway):
    gateway.say[f'/agent-services/runs/{RUN}'] = lambda b: team_run() if b.get('contract_version') else web.json_response({}, status=404)
    mcp = door(gateway)
    page = await good(mcp, 'run_read', id='team-' + RUN)
    assert (page['state'], page['text'], page['calls']) == ('completed', 'Three.', '4 of 10') and 'nobody ran it' in page['checked']
    assert (await good(mcp, 'run_read', id=RUN))['id'] == 'team-' + RUN
    steps = await good(mcp, 'run_read', id=RUN, part='steps')
    assert len(steps['items'][0]['text']) == 1500 and steps['items'][0]['whole'] == "part='step:1'"
    assert len((await good(mcp, 'run_read', id=RUN, part='step:1'))['text']) == 2000
    gateway.say[f'/agent-services/runs/{RUN}'] = lambda b: web.json_response({'error': {'code': 'run_not_found'}}, status=404)
    assert 'not yours' in await bad(mcp, 'run_read', id='team-' + RUN)


async def test_run_read_waits_for_the_end_but_not_longer_than_asked(gateway, monkeypatch):
    looks = []
    gateway.say[f'/agent-services/runs/{RUN}'] = lambda b: looks.append(1) or team_run(status='running' if len(looks) < 3 else 'completed')
    assert (await good(door(gateway), 'run_read', id='team-' + RUN, wait=20))['state'] == 'completed'
    gateway.say[f'/agent-services/runs/{RUN}'] = team_run(status='running')
    page = await asyncio.wait_for(good(door(gateway), 'run_read', id='team-' + RUN, wait=1), 5)
    assert page['state'] == 'running' and 'wait=' in page['next']


async def test_a_finished_old_team_answers_words_and_a_new_one_takes_none(gateway):
    gateway.say = {f'/agent-services/runs/{RUN}': {'id': RUN, 'team': 'old', 'status': 'completed', 'receipts': [], 'max_model_calls': 4, 'conversation_id': CHAT},
                   f'/agent-services/runs/{RUN}/messages': {'text': 'Because.'}}
    mcp = door(gateway)
    page = await good(mcp, 'run_message', id='oldteam-' + RUN, text='Why?')
    assert page['text'] == 'Because.' and page['conversation_id'] == CHAT
    assert 'takes no messages' in await bad(mcp, 'run_message', id='team-' + RUN, text='Why?')
    gateway.say[f'/agent-services/runs/{RUN}'] = {'id': RUN, 'status': 'running'}
    assert 'takes no message now' in await bad(mcp, 'run_message', id='oldteam-' + RUN, text='Why?')


# ---- workflows, through Bob's own workflow service

@pytest.fixture
async def flows(setup, gateway):
    from dataclasses import replace
    from types import SimpleNamespace
    from core.execution.models import ExecutionError
    s, auth, click = setup
    surface = WorkflowSurface(SimpleNamespace(store=s.store), runtime=s.runtime, clock=s.clock)
    agent = replace(auth, token_type='agent', actor='mcp-token', scope={'may_touch': ['fixture/**']})

    def route(op):
        async def handle(request):
            args = await request.json() if request.can_read_body else dict(request.query)
            args.pop('wait', None)
            args |= {k: v for k, v in request.match_info.items()}
            for key in ('contract_version', 'limit', 'revision'):
                if key in args:
                    args[key] = int(args[key])
            try:
                return web.json_response(await surface.command(agent, 'workflows.' + op, args))
            except ExecutionError as exc:
                return web.json_response({'error': {'code': exc.code, 'detail': exc.detail}}, status=exc.status)
        return handle

    async def open_ones(request):
        rows = [r['proposal'] for (_, _, kind, _), r in s.store.data.items() if kind == 'proposal' and r['proposal']['state'] == 'proposed']
        return web.json_response({'items': rows, 'next_cursor': None})
    app = web.Application()
    app.router.add_get('/workflows/catalog', route('catalog'))
    app.router.add_get('/workflows', route('list'))
    app.router.add_get('/workflows/{id}', route('get'))
    app.router.add_get('/workflow-proposals', open_ones)
    app.router.add_post('/workflow-proposals', route('propose'))
    app.router.add_get('/workflow-runs', route('runs'))
    app.router.add_get('/workflow-runs/{run_id}', route('run'))
    app.router.add_get('/workflow-runs/{run_id}/events', route('events'))
    app.router.add_post('/workflow-runs/{run_id}/messages', route('message'))
    app.router.add_post('/workflow-runs/{run_id}/stop', route('stop'))
    app.router.add_route('*', '/{tail:.*}', gateway.handle)
    server = TestServer(app)
    await server.start_server()
    gateway.url = str(server.make_url('/')).rstrip('/')
    yield s, click
    await server.close()


async def test_every_run_can_be_stopped_not_only_the_first(gateway):
    # The store keeps a key once for a person and an operation, whatever the run.
    kept = {}

    def stop(run):
        def ask(body):
            if kept.setdefault(body['request_key'], run) != run:
                return web.json_response({'error': {'code': 'idempotency_conflict'}}, status=409)
            return {'run': {'id': run, 'status': 'cancelling'}}
        return ask
    runs, mcp = [RUN, CHAT], door(gateway)
    for run in runs:
        gateway.say[f'/agent-services/runs/{run}/cancel'] = gateway.say[f'/workflow-runs/{run}/stop'] = stop(run)
    for kind in ('team-', 'flow-'):
        kept.clear()
        for run in runs + runs:
            assert (await good(mcp, 'run_stop', id=kind + run))['state'] == 'cancelling'


async def test_an_old_name_takes_the_new_id(gateway):
    gateway.say['/agent-services/runs/' + RUN] = {'run': {'id': RUN}}
    gateway.say['/workflow-runs/' + RUN] = {'run': {'id': RUN}}
    for name, id in (('get_team_run', 'oldteam-'), ('get_team_run_v2', 'team-'), ('workflow_run_status', 'flow-')):
        error, text = await ask(door(gateway), name, run_id=id + RUN)
        assert not error and RUN in text and gateway.hits[-1][1].endswith('/' + RUN), text



async def test_a_workflow_from_wish_to_stop(flows, gateway):
    from test_workflow_tools import model_args
    s, click = flows
    mcp = door(gateway)
    shop = await good(mcp, 'bob_map', area='workflows')
    assert any(r.get('id') == 'premade-plan-build-review-fix' and r['inputs'] for r in shop['items']) and any('binding' in r for r in shop['items'])
    whole = await good(mcp, 'bob_map', area='workflows', id='premade-plan-build-review-fix')
    assert json.loads(whole['text'])['definition']['stages']
    wish = await good(mcp, 'workflows_propose', **model_args('door'))
    assert wish['id'].startswith('flow-') and wish['waits_for_the_owner'] and len(json.dumps(wish)) < 1500 and s.store.starts == 0
    assert (await good(mcp, 'run_read', id=wish['id']))['state'] == 'proposed'
    assert [r['id'] for r in (await good(mcp, 'bob_map'))['waiting_for_owner']] == [wish['id']]
    proposal = next(r['proposal'] for (_, _, kind, _), r in s.store.data.items() if kind == 'proposal')
    await start(s, click, proposal)
    steps = await good(mcp, 'run_read', id=wish['id'], part='steps')
    assert [r['step'] for r in steps['items']][0] == 'plan' and all(r['state'] for r in steps['items'])
    assert (await good(mcp, 'run_read', id=wish['id'], part='events'))['items']
    assert 'text' in await good(mcp, 'run_read', id=wish['id'], part='step:plan')
    assert [r['id'] for r in (await good(mcp, 'run_list'))['items']] == [wish['id']]
    assert (await good(mcp, 'run_message', id=wish['id'], step='plan', text='Keep it short.'))['step'] == 'plan'
    assert s.store.messages
    assert (await good(mcp, 'run_stop', id=wish['id']))['id'] == wish['id']
    assert (await good(mcp, 'run_read', id=wish['id'], wait=1))['state'] in ('stopping', 'stopped')
    assert 'Next:' in await bad(mcp, 'run_read', id='flow-' + RUN)
