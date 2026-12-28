"""HTTP contracts through real portal/channel authentication and command dispatch."""
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
import json
import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import UUID

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
import pytest
import pytest_asyncio

import auth
import channel_auth
import commands
from app_state import CONVERSATION_STATE_KEY, POSTGRES_POOL_KEY
from config import config
from conversation_turns import TURN_RUNTIME
from core import channel_state, install_profile
from core.execution import api as core_api
from routers import chat, conversation_preferences, conversations, faces

FIRST = '00000000-0000-4000-8000-000000000001'
SECOND = '00000000-0000-4000-8000-000000000002'
FOREIGN = '00000000-0000-4000-8000-000000000003'
SCOPE = {'may_touch': [], 'may_not_touch': []}


class Pool:
    def __init__(self):
        now = datetime.now(timezone.utc)
        self.rows = {
            identifier: dict(id=UUID(identifier), title=title, updated_at=when, user_id=owner,
                             face_id='assistant', backend_preference=None, model_preference=None,
                             effort_backend=None, effort_preference=None, is_archived=False)
            for identifier, title, when, owner in (
                (FIRST, 'Dinner', now, 'owner'),
                (SECOND, 'Weekend', now - timedelta(days=2), 'owner'),
                (FOREIGN, 'Other owner', now, 'someone-else'))
        }
        self.last_message = 'Make a shopping list.'
        self.totals = dict(turns=3, tokens_in=1024, tokens_out=100)
        self.busy = False
        self.locked = False

    async def fetchrow(self, sql, *args):
        if 'FROM agent_run_steps' in sql:
            return None
        if 'WITH counts AS' in sql:
            assert str(args[0]) == FIRST
            return self.totals
        row = self.rows.get(str(args[0]))
        owner = args[2] if 'SET title' in sql else args[1]
        if row is None or row['user_id'] != owner or row['is_archived']:
            return None
        if 'FOR NO KEY UPDATE' in sql:
            assert self.locked
        if 'SET title' in sql:
            row['title'] = args[1]
        if sql.startswith('UPDATE conversations SET backend_preference'):
            keys = ('backend_preference', 'model_preference', 'effort_backend', 'effort_preference')
            assert (*[row[k] for k in keys], row['face_id']) == args[6:]
            row.update(zip(keys, args[2:6]))
        return dict(row)

    async def fetch(self, sql, owner):
        assert 'LIMIT 10' in sql
        return sorted((r for r in self.rows.values() if r['user_id'] == owner and not r['is_archived']),
                      key=lambda r: r['updated_at'], reverse=True)

    async def fetchval(self, sql, *args):
        if 'conversation_wake_state' in sql:
            assert args[:2] == ('lane', 'owner')
            return self.busy
        assert 'role=\'user\'' in sql and str(args[0]) == FIRST
        return self.last_message

    @asynccontextmanager
    async def transaction(self):
        self.locked = True
        try:
            yield self
        finally:
            self.locked = False


@pytest_asyncio.fixture
async def routes(monkeypatch):
    import credential_auth
    from core.execution import owner

    monkeypatch.setattr(credential_auth, 'require_loaded', lambda: None)
    monkeypatch.setattr(channel_state, 'channel_current', lambda claims: claims['channel_generation'] == 'valid')
    monkeypatch.setattr(owner, 'owner_mapping', lambda name: name == 'owner')
    monkeypatch.setattr(owner, 'current_epoch', AsyncMock(return_value=1))
    monkeypatch.setattr(config, 'BOBCLAW_SECRET', 'cmd1-fixture-secret')
    from core.config import config as core_config
    monkeypatch.setattr(core_config, 'BOBCLAW_SECRET', 'cmd1-fixture-secret')
    monkeypatch.setattr(install_profile, 'profile',
                        lambda: {'kind': 'pc', 'host': 'bob-pc', 'build_id': '0.99.2'})
    monkeypatch.setattr(install_profile, 'pc_connection', lambda lane, owner: {'connected': owner == 'owner'})
    monkeypatch.setattr(channel_state, 'installation_channels', lambda: {
        'telegram': {'enrolled': True, 'paired_count': 2, 'approvals': 'notify'},
        'discord': {'enrolled': True, 'paired_count': 1, 'approvals': 'decide'},
    })
    available = [
        {'backend': 'openai_codex', 'available': True, 'model': 'gpt-first',
         'reasoning_efforts': {'gpt-first': ['low', 'high']},
         'choices': [{'model': 'gpt-first', 'label': 'GPT First', 'default': True}]},
        {'backend': 'deepseek_v4_flash', 'available': True, 'model': 'flash',
         'choices': [{'model': 'flash', 'label': 'Flash', 'default': True}]},
    ]
    async def catalog(method, path):
        if path == '/api/models/available':
            return available
        return {'faces': [{'id': 'assistant', 'source': 'agent', 'runnable': True,
                           'effective': {'backend': 'openai_codex', 'model': 'gpt-first'}}]}

    monkeypatch.setattr(conversation_preferences, '_proxy_json', catalog)
    monkeypatch.setattr(faces, '_proxy_json', AsyncMock(return_value=[
        {'id': 'assistant', 'name': 'Assistant'}, {'id': 'planner', 'name': 'Planner'}]))

    app = web.Application(middlewares=[auth.auth_middleware])
    pool = Pool()
    app[POSTGRES_POOL_KEY] = pool
    app[CONVERSATION_STATE_KEY] = {}
    app[TURN_RUNTIME] = SimpleNamespace(lane='lane', transaction=pool.transaction, work_changed=AsyncMock())
    app[commands.SESSION_MENUS] = {}
    app.add_routes(commands.router)
    app.add_routes(conversations.router)
    core = web.Application()
    core.add_routes(core_api.router)
    portal = auth.create_portal_token('owner', SCOPE)
    channel = channel_auth.create_channel_token('owner', SCOPE, 'telegram', 'notify', 'valid')
    async with TestServer(core) as server, TestClient(TestServer(app)) as client:
        monkeypatch.setattr(config, 'CORE_URL', str(server.make_url('/')).rstrip('/'))

        async def request(method, path, *, phone=False, **kwargs):
            headers = {'Authorization': 'Bearer ' + (channel if phone else portal)}
            async with client.request(method, path, headers=headers, **kwargs) as response:
                payload = await response.json() if response.content_type == 'application/json' else await response.text()
                return response.status, payload

        async def run(text, surface='app', conversation_id=FIRST, *, phone=False):
            return await request('POST', '/commands/run', phone=phone,
                                 json=dict(text=text, surface=surface, conversation_id=conversation_id))

        yield SimpleNamespace(request=request, run=run, pool=pool)


@pytest.mark.asyncio
@pytest.mark.parametrize('phone', [False, True], ids=['portal', 'notify'])
@pytest.mark.parametrize('surface', ['app', 'phone'])
async def test_catalog_surfaces_and_credentials(routes, phone, surface):
    status, data = await routes.request('GET', f'/commands?surface={surface}', phone=phone)
    assert status == 200
    expected = [command for command in commands.CATALOG if command.route(surface)]
    assert [item['name'] for item in data] == [command.name for command in expected]
    for item, command in zip(data, expected):
        assert item == {**command.listing(surface), 'aliases': list(command.aliases)}
    assert data[0]['action'] == 'new_conversation'
    assert data[1]['action'] == 'stop'


@pytest.mark.asyncio
async def test_assistant_effort_round_trip_and_report_examples(routes):
    status, listing = await routes.request('GET', '/commands?surface=app')
    assert status == 200
    print('GET /commands?surface=app', json.dumps(listing))
    for text, before in [
        ('/help', 'Chatting'), ('/effort', 'default reasoning effort'),
        ('/effort high', 'high (pinned here)'), ('/title Kitchen plan', 'Kitchen plan'),
        ('/title', 'The title is “Kitchen plan”.'),
        ('/sessions', '2. Weekend'), ('/sessions 2', 'Opening “Weekend”'),
        ('/retry', 'Sending your last message again.'), ('/unknown', commands.UNKNOWN),
    ]:
        status, body = await routes.run(text)
        assert status == 200
        assert body['handled'] == (text != '/unknown')
        assert before in body['reply']
        print('POST /commands/run', json.dumps(dict(text=text, conversation_id=FIRST, surface='app')),
              json.dumps(body))
        if text == '/effort':
            assert body['choices'] == [{'label': level, 'command': '/effort ' + level}
                                       for level in ('low', 'high')] + [
                                           {'label': 'Default', 'command': '/effort default'}]
        if text == '/sessions 2':
            assert body['action'] == {'type': 'open_conversation', 'conversation_id': SECOND}
        if text == '/retry':
            assert body['action'] == {'type': 'send', 'content': routes.pool.last_message}
    status, body = await routes.request('GET', f'/conversations/{FIRST}/preferences')
    assert status == 200 and body['effort']['value'] == 'high' and body['face_id'] == 'assistant'
    print(f'GET /conversations/{FIRST}/preferences', json.dumps(body))


@pytest.mark.asyncio
@pytest.mark.parametrize('text', [
    '/help nonsense', '/model nonsense', '/effort extreme', '/agent missing', '/title ' + 'x' * 121,
    '/title A\x00B', '/usage extra', '/version extra', '/platforms extra', '/sessions -1', '/retry again',
])
async def test_bad_arguments_return_usage(routes, text):
    status, result = await routes.run(text)
    assert status == 200 and result['handled']
    assert 'Use ' + commands.BY_NAME[text.split()[0][1:]].usage in result['reply']
    assert result['action'] is None


@pytest.mark.asyncio
@pytest.mark.parametrize('text', [
    '/help', '/model GPT First', '/effort high', '/agent planner', '/title New title',
    '/usage', '/version', '/platforms', '/sessions', '/retry',
])
async def test_foreign_conversation_is_404(routes, text):
    assert (await routes.run(text, conversation_id=FOREIGN))[0] == 404
    assert (await routes.run(text, 'phone', FOREIGN, phone=True))[0] == 404
    row = routes.pool.rows[FOREIGN]
    assert row['title'] == 'Other owner' and row['effort_preference'] is None and row['model_preference'] is None


@pytest.mark.asyncio
@pytest.mark.parametrize('text', ['/model', '/effort high', '/title Dinner', '/usage', '/retry'])
async def test_missing_conversation(routes, text):
    status, result = await routes.run(text, conversation_id=None)
    assert status == 200 and result['reply'] == commands.NO_CONVERSATION and result['action'] is None


@pytest.mark.asyncio
async def test_running_turn_refuses_retry(routes):
    routes.pool.busy = True
    status, result = await routes.run('/retry')
    assert status == 200 and result['action'] is None
    assert 'A turn is running.' in result['reply']


@pytest.mark.asyncio
@pytest.mark.parametrize('text,column,value', [('/effort high', 'effort_preference', 'high'),
                                               ('/model flash', 'model_preference', 'flash')])
async def test_a_preference_change_during_a_running_turn_applies_to_the_next_turn(routes, text, column, value):
    # Review, 2026-11-23: as delivered this was refused, also on the existing PATCH route the
    # app's pickers and the phone use, where it had always been allowed.
    routes.pool.busy = True
    status, result = await routes.run(text)
    assert status == 200 and 'A turn is running.' not in result['reply']
    assert routes.pool.rows[FIRST][column] == value


@pytest.mark.asyncio
async def test_model_and_agent_choices_and_effort_support(routes):
    _, model = await routes.run('/model')
    assert 'GPT First' in model['reply']
    selected = next(choice for choice in model['choices'] if choice['command'].endswith('/flash'))
    _, pinned = await routes.run(selected['command'])
    assert 'pinned here' in pinned['reply']
    for effort in ('/reasoning', '/effort high'):
        _, unsupported = await routes.run(effort)
        assert 'This model has no reasoning effort setting.' in unsupported['reply']
        assert not unsupported['choices']
    _, cleared = await routes.run('/model default')
    assert 'GPT First' in cleared['reply']
    _, agents = await routes.run('/agents')
    assert 'Current agent: Assistant' in agents['reply']
    assert {'label': 'Planner', 'command': '/agent planner'} in agents['choices']
    _, changed = await routes.run('/agent planner', conversation_id=None)
    assert changed['action'] == {'type': 'new_conversation', 'agent': 'planner'}
    assert routes.pool.rows[FIRST]['face_id'] == 'assistant'


@pytest.mark.asyncio
async def test_notify_mode_reads_and_keeps_decisions_outside_runner(routes):
    for text, part in (
        ('/commands', 'Deciding'), ('/help deny', '/reject [id]'),
        ('/title', 'Dinner'), ('/usage', '1,024 tokens in and 100 tokens out'),
        ('/version', 'PC, bob-pc. The Windows app is connected.'),
        ('/platforms', 'This link is told only.'), ('/platforms', 'This link can decide.'),
        ('/sessions', 'Dinner'),
    ):
        status, result = await routes.run(text, 'phone', phone=True)
        assert status == 200 and part in result['reply']
    for surface in ('app', 'phone'):
        for text in ('/approve x', '/deny x', '/answer x yes', '/start x', '/resolve x cancel no',
                     '/pause x', '/resume x', '/message x hello', '/stop x', '/wake stop'):
            status, result = await routes.run(text, surface, phone=True)
            assert status == 200 and result['action'] is None
    routes.pool.totals.update(tokens_in=None, tokens_out=None)
    _, missing = await routes.run('/usage', 'phone', phone=True)
    assert 'Bob does not keep token counts for this conversation yet.' in missing['reply']


@pytest.mark.asyncio
async def test_session_number_uses_last_owner_surface_list_and_expires(routes, monkeypatch):
    clock = iter([100, 100, 101, 102, 103, 701])
    monkeypatch.setattr(commands, 'time', SimpleNamespace(monotonic=lambda: next(clock)))
    _, last = await routes.run('/sessions')
    assert '2. Weekend — 2 days ago' in last['reply']
    routes.pool.rows[SECOND]['updated_at'] += timedelta(days=4)
    _, changed = await routes.run('/conversations 2')
    assert changed['action']['conversation_id'] == SECOND
    _, separate = await routes.run('/sessions 2', 'phone', phone=True)
    assert separate['reply'] == 'Send /sessions first.'
    routes.pool.rows[SECOND]['is_archived'] = True
    assert (await routes.run('/sessions 2'))[0] == 404
    _, expired = await routes.run('/sessions 2')
    assert expired['reply'] == 'Send /sessions first.'


@pytest.mark.asyncio
async def test_title_shared_with_rename_and_retry_without_owner_message(routes):
    status, result = await routes.run('/title  Kitchen   plan  ', 'phone', phone=True)
    assert status == 200 and result['reply'] == 'The title is now “Kitchen   plan”.'
    path = f'/conversations/{FIRST}/rename'
    assert (await routes.request('POST', path, json={'title': '   '}))[0] == 400
    status, row = await routes.request('POST', path, json={'title': '  Garden  '})
    assert status == 200 and row['title'] == 'Garden'
    routes.pool.last_message = None
    _, missing = await routes.run('/retry', 'phone', phone=True)
    assert missing['action'] is None and 'no owner message' in missing['reply']


@pytest.mark.asyncio
async def test_handler_fault_is_logged_once_and_next_command_works(routes, monkeypatch, caplog):
    monkeypatch.setattr(commands, 'usage_command', AsyncMock(side_effect=RuntimeError('fixture fault')))
    status, result = await routes.run('/usage')
    assert status == 200 and result == {
        'handled': True, 'reply': 'That command failed; nothing changed.', 'choices': [], 'action': None}
    logged = [record for record in caplog.records if record.name == commands.__name__ and record.levelno >= logging.ERROR]
    assert len(logged) == 1 and logged[0].exc_info[0] is RuntimeError
    assert (await routes.run('/help effort'))[1]['reply'].startswith('/effort [')


@pytest.mark.asyncio
async def test_usage_aggregates_persisted_metadata_in_postgres():
    from test_wake_postgres import schema, seed_conversation

    async with schema() as pool:
        async with pool.acquire() as conn:
            owner = await seed_conversation(conn)
            foreign = await seed_conversation(conn, owner='someone-else')
            rows = [
                (owner, 'user', {}),
                (owner, 'assistant', {'kind': 'pre_question', 'model_usage': {'input_tokens': 10, 'output_tokens': 2}}),
                (owner, 'assistant', {'model_usage': {'input_tokens': 10, 'output_tokens': 2},
                                     'tokens_in': 10, 'tokens_out': 2}),
                (owner, 'user', {}),
                (owner, 'assistant', {'model_usage': {'available': False}, 'tokens_in': 0, 'tokens_out': 0}),
                (owner, 'system', {'kind': 'wake_note', 'turn_origin': 'wake'}),
                (owner, 'assistant', {'turn_origin': 'wake', 'tokens_in': 4, 'tokens_out': 3}),
                (foreign, 'assistant', {'tokens_in': 999, 'tokens_out': 999}),
            ]
            await conn.executemany(
                "INSERT INTO messages (conversation_id,role,metadata,content) VALUES ($1,$2,$3,'test')",
                [(identifier, role, json.dumps(metadata)) for identifier, role, metadata in rows],
            )
        result = await commands.usage_command(pool, {'id': owner})
        assert json.loads(result.body)['reply'] == (
            'This conversation has 3 recorded turns. The backend reported 14 tokens in and 5 tokens out.')


def test_delegated_sends_are_distinguishable_from_owner_messages():
    assert chat.owner_message({'content': 'One'}, {'token_type': 'agent'}) == (
        'One', {'sender_kind': 'agent'})
    assert chat.owner_message({'content': 'Two'}, {'token_type': 'portal'}) == ('Two', {})


@pytest.mark.asyncio
async def test_the_rename_route_keeps_its_old_rule_and_the_command_has_the_limit(routes):
    # Review, 2026-11-23: the app's rename box allows 160 characters and always could.
    long_title = 'k' * 150
    status, row = await routes.request('POST', f'/conversations/{FIRST}/rename', json={'title': long_title})
    assert status == 200 and row['title'] == long_title
    status, result = await routes.run('/title ' + 'k' * 121)
    assert status == 200 and '1 to 120 characters' in result['reply']
    assert routes.pool.rows[FIRST]['title'] == long_title


def test_the_gateway_starts_without_the_command_list(monkeypatch):
    # Review, 2026-11-23: the list is imported from the phone package beside the gateway.
    # A tree without it must lose slash commands only.
    import gateway
    from app_state import POSTGRES_POOL_KEY

    monkeypatch.setattr(gateway, 'commands_router', None)
    app = gateway.build_app({POSTGRES_POOL_KEY: None})
    paths = {route.resource.canonical for route in app.router.routes() if route.resource is not None}
    assert '/conversations' in paths and '/commands' not in paths and '/commands/run' not in paths
