"""AR1: Researcher hand-offs and the read-only handoff_status tool.

Postgres cases use the real init.sql plus execution migrations in a disposable
schema (WORKFLOW_TEST_POSTGRES_URL), like the WK2 tests.
"""
import json
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock
import uuid

import aiohttp
import pytest
import pytest_asyncio

from core.execution import live_progress
from core.execution.models import Authority, ExecutionError
from core.execution.store import Store
from core.guide import TOPICS
from core.handoff_status import HandoffStatus, NOT_FOUND
from core.nodes import execute
from core.tools.handoffs import handoff_status
from core.tools.registry import NATIVE_TOOLS
from test_configured_catalog import configure, lane
from test_small_tool_core import CodexPeer, MESSAGES, call, configured
from test_wake_postgres import schema

FACES = ['assistant', 'planner', 'builder', 'fixer', 'orchestrator', 'researcher', 'reviewer']
REPORT = ('Researcher report: Compare quantizers\nsession: {session}\noutcome: finished\nsteps: 7 (1 failed)\n'
          '--- report ---\nRead three pages; one could not be opened.')


# ── prompt card: Researcher is a hand-off agent when installed ───────────────

def _card(registry, monkeypatch, face, available=()):
    import core.faces.prompt as prompt
    from core.tools.surface import ToolSurface
    monkeypatch.setenv('BOB_FACE_PROMPTS', '1')
    monkeypatch.setattr('core.faces.registry.get_default_registry', lambda: registry)
    monkeypatch.setattr(prompt, 'installation_context', lambda *a: 'install')
    tools = {name: NATIVE_TOOLS[name] for name in available}
    surface = ToolSurface(face, 'openai_codex', tuple(tools.values()), {}, tools)
    messages = prompt.interactive_messages([], face, 'openai_codex', surface=surface)
    return json.loads(messages[1]['content'].split('\n', 1)[1])


@pytest.mark.parametrize('face', ['assistant', 'planner'])
def test_researcher_is_offered_only_when_installed(lane, monkeypatch, face):
    from core.faces.registry import FaceRegistry
    configure(lane, 'c')
    registry = FaceRegistry()
    handoff = _card(registry, monkeypatch, face)['action_suggestions']['handoff']
    assert handoff['fields']['agent'] == ['builder', 'fixer', 'orchestrator', 'researcher']
    assert 'Agent is Builder, Fixer, Orchestrator or Researcher.' in (TOPICS / 'agents.md').read_text()
    assert 'The Builder works' not in handoff['wording'] and '<Agent>' in handoff['wording']
    assert "deep research is the Researcher's" in registry.get_system_prompt(face)
    # The Builder's workspace rule stays Builder-only.
    assert 'tell Builder to create its own workspace' in handoff['workspace']
    assert 'status' not in handoff  # no claim about a tool this turn lacks
    monkeypatch.delitem(registry._faces, 'researcher')
    handoff = _card(registry, monkeypatch, face)['action_suggestions']['handoff']
    assert handoff['fields']['agent'] == ['builder', 'fixer', 'orchestrator']
    for agent in ('builder', 'fixer', 'orchestrator'):
        monkeypatch.delitem(registry._faces, agent)
    handoff = _card(registry, monkeypatch, face)['action_suggestions']['handoff']
    assert handoff['fields']['agent'] == []


@pytest.mark.parametrize('face', ['assistant', 'planner'])
def test_card_names_handoff_status_when_the_turn_has_it(lane, monkeypatch, face):
    from core.faces.registry import FaceRegistry
    configure(lane, 'c')
    registry = FaceRegistry()
    assert 'handoff_status' in registry.get_allowed_tools(face)
    handoff = _card(registry, monkeypatch, face, ['handoff_status'])['action_suggestions']['handoff']
    assert 'handoff_status' in handoff['status'] and 'read only' in handoff['status']
    assert 'app-side' in handoff['status'] and 'session id' in handoff['status']


def test_only_assistant_and_planner_get_handoff_status_and_it_is_a_work_catalog_tool(lane):
    from core.faces.registry import FaceRegistry
    from core.tools.surface import folder_of
    configure(lane, 'c')
    registry = FaceRegistry()
    for face in registry.list_faces():
        assert ('handoff_status' in registry.get_allowed_tools(face.id)) == (face.id in {'assistant', 'planner'})
        assert 'handoff_status' not in (registry.get_face(face.id).core_tools or ())
    assert folder_of('handoff_status') == 'work'
    assert set(handoff_status.args) == {'session'}


async def test_guide_topic_covers_handoff_status_and_researcher(lane, monkeypatch):
    from core.faces.registry import FaceRegistry
    from core.guide import render
    configure(lane, 'c')
    registry = FaceRegistry()
    content = (await render('agents', registry=registry, face_id='assistant'))['content']
    assert '## Hand-offs' in content and 'handoff_status' in content and 'Researcher' in content
    assert 'desktop app' in content


# ── live progress registry ───────────────────────────────────────────────────

def test_live_progress_counts_steps_by_owner_and_is_bounded():
    live_progress.reset()
    live_progress.begin('c1:abcd', 'owner', 'researcher', 'r1')
    for frame in ({'type': 'tool_activity', 'phase': 'start', 'tool': 'web_search'},
                  {'type': 'tool_activity', 'phase': 'result', 'tool': 'web_search', 'ok': True},
                  {'type': 'tool_activity', 'phase': 'start', 'tool': 'model_wait'},
                  {'type': 'tool_activity', 'phase': 'start', 'tool': 'web_fetch'}):
        live_progress.observe('c1', frame)
    row = live_progress.snapshot('c1', 'owner')
    assert (row['steps'], row['failed'], row['current_tool'], row['ended']) == (2, 0, 'web_fetch', None)
    live_progress.observe('c1', {'type': 'tool_activity', 'phase': 'result', 'tool': 'web_fetch', 'ok': False})
    live_progress.end('c1', 'complete')
    row = live_progress.snapshot('c1', 'owner')
    assert (row['steps'], row['failed'], row['ended'], row['current_tool']) == (2, 1, 'complete', None)
    assert live_progress.snapshot('c1', 'someone-else') is None
    for n in range(live_progress.LIMIT + 5):
        live_progress.begin(f'x{n}', 'owner', 'builder')
    assert live_progress.snapshot('c1', 'owner') is None and len(live_progress._TURNS) == live_progress.LIMIT
    live_progress.reset()


# ── Postgres: real records, scope and unknown ids ────────────────────────────

@pytest_asyncio.fixture
async def db():
    async with schema() as pool:
        await Store(pool, 'lane').initialize()
        async with pool.acquire() as c:
            async def conversation(owner, face, title, archived=False):
                return await c.fetchval('INSERT INTO conversations(user_id,face_id,title,is_archived) '
                                        'VALUES($1,$2,$3,$4) RETURNING id', owner, face, title, archived)
            origin = await conversation('owner', 'assistant', 'Chat')
            session = await conversation('owner', 'researcher', 'Compare quantizers')
            builder = await conversation('owner', 'builder', 'Dayline')
            foreign = await conversation('intruder', 'researcher', 'Secret research')
            archived = await conversation('owner', 'fixer', 'Old fix', True)
            for role, text in (('user', 'Compare IQ3 and Q4 quantizers; cite sources.'),
                               ('assistant', 'Q4 keeps more accuracy; sources: a, b.')):
                await c.execute('INSERT INTO messages(conversation_id,role,content,metadata) VALUES($1,$2,$3,$4)',
                                session, role, text, json.dumps({'request_id': 'r1'}))
                await c.execute('INSERT INTO messages(conversation_id,role,content) VALUES($1,$2,$3)',
                                foreign, role, 'intruder text ' + text)
            await c.execute("INSERT INTO messages(conversation_id,role,content) VALUES($1,'user',$2)",
                            builder, 'Build Dayline.')
            await c.execute("INSERT INTO messages(conversation_id,role,content) VALUES($1,'user',$2)",
                            origin, REPORT.format(session=session))
            await c.execute("INSERT INTO messages(conversation_id,role,content) VALUES($1,'user',$2)",
                            origin, REPORT.format(session=foreign).replace('Compare', 'Foreign'))
        auth = Authority('lane', 'owner', 'owner', {}, 'portal')
        yield SimpleNamespace(pool=pool, auth=auth, origin=origin, session=session, builder=builder,
                              foreign=foreign, archived=archived, service=HandoffStatus(pool))
    live_progress.reset()


async def _status(db, session, faces=FACES, auth=None):
    return await db.service.command(auth or db.auth, str(db.origin), faces, {'session': str(session)})


async def test_finished_session_reports_server_facts(db):
    out = await _status(db, db.session)
    status = out['session_status']
    assert status['agent'] == 'researcher' and status['title'] == 'Compare quantizers'
    assert status['running_now'] is False and status['outcome'] == 'finished'
    assert status['messages'] == {'from_user': 1, 'from_agent': 1}
    assert status['latest_agent_message']['excerpt'] == 'Q4 keeps more accuracy; sources: a, b.'
    assert status['latest_request']['excerpt'].startswith('Compare IQ3')
    assert status['steps'] is None and 'not stored' in out['step_note']
    assert 'desktop app only' in out['app_side_only'] and status['last_activity_at']
    assert status['unanswered_questions'] == status['pending_approvals'] == status['pending_pc_requests'] == []
    json.dumps(out)  # the route sends it as JSON


@pytest.mark.parametrize('which', ['foreign', 'unknown', 'malformed', 'archived', 'hidden_face', 'other_lane_owner'])
async def test_other_owner_unknown_and_hidden_sessions_reveal_nothing(db, which):
    session = {'foreign': db.foreign, 'unknown': uuid.uuid4(), 'malformed': 'not-an-id; DROP TABLE x',
               'archived': db.archived, 'hidden_face': db.session, 'other_lane_owner': db.session}[which]
    faces = [f for f in FACES if f != 'researcher'] if which == 'hidden_face' else FACES
    auth = Authority('lane', 'intruder2', 'intruder2', {}, 'portal') if which == 'other_lane_owner' else None
    with pytest.raises(ExecutionError) as error:
        await _status(db, session, faces, auth)
    assert (error.value.code, error.value.status, error.value.detail) == ('session_not_found', 404, NOT_FOUND)
    assert 'intruder' not in str(error.value.detail) and 'Secret' not in str(error.value.detail)


async def test_own_conversation_is_refused_and_unknown_fields_rejected(db):
    with pytest.raises(ExecutionError, match='session_is_this_conversation'):
        await _status(db, db.origin)
    with pytest.raises(ExecutionError, match='unsupported_fields'):
        await db.service.command(db.auth, str(db.origin), FACES, {'session': str(db.session), 'owner': 'intruder'})


async def test_running_turn_with_question_approval_and_live_steps(db):
    request = uuid.uuid4()
    async with db.pool.acquire() as c:
        await c.execute('''INSERT INTO conversation_wake_state(lane,owner,conversation_id,credential_epoch,
                           active_request_id,heartbeat_at,session_fence) VALUES('lane','owner',$1,1,$2,now(),$3)''',
                        db.builder, request, uuid.uuid4())
        await c.execute('''INSERT INTO chat_questions(id,conversation_id,user_id,question,choices,expires_at)
                           VALUES('q1',$1,'owner','Which folder name?','["a","b"]'::jsonb,$2)''',
                        db.builder, time.time() + 300)
        await c.execute('''INSERT INTO chat_questions(id,conversation_id,user_id,question,choices,expires_at)
                           VALUES('q0',$1,'owner','Expired question','[]'::jsonb,$2)''', db.builder, time.time() - 5)
        await c.execute('''INSERT INTO builder_approvals(id,lane,owner,conversation_id,project_id,session_id,turn_id,
                           kind,mode,summary,detail,payload,expires_at) VALUES('a1','lane','owner',$1,$2,'s','t',
                           'fs_delete','approve','Delete old.html','{}','{}',$3)''',
                        db.builder, uuid.uuid4(), time.time() + 300)
        # Another owner's approval on a forged copy of the same conversation id stays invisible.
        await c.execute('''INSERT INTO builder_approvals(id,lane,owner,conversation_id,project_id,session_id,turn_id,
                           kind,mode,summary,detail,payload,expires_at) VALUES('a2','lane','intruder',$1,$2,'s','t',
                           'fs_delete','approve','Intruder approval','{}','{}',$3)''',
                        db.builder, uuid.uuid4(), time.time() + 300)
    live_progress.begin(str(db.builder), 'owner', 'builder', str(request))
    live_progress.observe(str(db.builder), {'type': 'tool_activity', 'phase': 'start', 'tool': 'fs_write'})
    status = (await _status(db, db.builder))['session_status']
    assert status['running_now'] is True and status['outcome'] == 'running_waiting_for_answer'
    assert [q['question'] for q in status['unanswered_questions']] == ['Which folder name?']
    assert [a['summary'] for a in status['pending_approvals']] == ['Delete old.html']
    assert status['steps']['counted'] == 1 and status['steps']['current_tool'] == 'fs_write'
    assert status['latest_request']['excerpt'] == 'Build Dayline.' and 'latest_agent_message' not in status


async def test_stopped_and_error_outcomes_come_from_stored_reply_metadata(db):
    async with db.pool.acquire() as c:
        await c.execute('''INSERT INTO messages(conversation_id,role,content,metadata,created_at)
                           VALUES($1,'assistant','Partial.',$2,now()+interval '1 second')''',
                        db.builder, json.dumps({'stopped_reason': 'stream_deadline'}))
    assert (await _status(db, db.builder))['session_status']['outcome'] == 'ran_out_of_time'
    async with db.pool.acquire() as c:
        await c.execute('''INSERT INTO messages(conversation_id,role,content,metadata,created_at)
                           VALUES($1,'assistant','Execution failed.',$2,now()+interval '2 second')''',
                        db.builder, json.dumps({'error_type': 'ProviderError', 'turn_id': 't'}))
    assert (await _status(db, db.builder))['session_status']['outcome'] == 'error'


async def test_overview_lists_reported_and_recent_own_sessions_only(db):
    out = await db.service.command(db.auth, str(db.origin), FACES, {})
    reported = out['reported_here']
    assert [r['session'] for r in reported] == [str(db.session)]
    assert reported[0]['report'] == {'received_at': reported[0]['report']['received_at'], 'outcome': 'finished',
                                     'steps': 7, 'failed': 1}
    recent = {r['session'] for r in out['recent_agent_sessions']}
    assert recent == {str(db.builder)}  # reported one de-duplicated, archived and foreign never listed
    text = json.dumps(out)
    assert str(db.foreign) not in text and 'Secret' not in text and 'intruder' not in text
    assert 'cannot tell which ones this conversation started' in out['note']


# ── signed route: owner context, fault paths ─────────────────────────────────

@pytest_asyncio.fixture
async def route(db, lane, monkeypatch):
    configure(lane, 'c')
    from core.config import config
    from core.execution.api import SERVICE_KEY, lane_id, policy_epoch
    monkeypatch.setattr(config, 'BOBCLAW_SECRET', 'ar1-test-signing-fixture')
    monkeypatch.setattr('core.execution.owner.owner_mapping', lambda owner: owner in {'owner', 'intruder'})
    monkeypatch.setattr('core.execution.owner.check_epoch', AsyncMock())
    async with db.pool.acquire() as c:
        await c.execute("UPDATE conversation_wake_state SET lane=$1", lane_id())

    def request(owner, conversation, args, faces=FACES, pool=None):
        from core.tools.workflow_context import signature
        now = int(time.time())
        auth = Authority(lane_id(), owner, owner, {}, 'portal', policy_epoch=policy_epoch(config.BOBCLAW_SECRET))
        value = {'authority': auth.as_dict(), 'conversation_id': str(conversation), 'face_id': 'assistant',
                 'inspection_faces': faces, 'iat': now, 'exp': now + 60}
        body = {'context': value, 'vouch': signature(value, config.BOBCLAW_SECRET), 'args': args}
        app = {SERVICE_KEY: SimpleNamespace(store=SimpleNamespace(pool=pool or db.pool))}
        return SimpleNamespace(app=app, match_info={'operation': 'handoff_status'}, json=AsyncMock(return_value=body))
    return request


async def test_route_binds_the_signed_owner(db, route):
    from core.inspection_api import chat_command
    response = await chat_command(route('owner', db.origin, {'session': str(db.session)}))
    assert response.status == 200
    assert json.loads(response.text)['session_status']['agent'] == 'researcher'
    # The intruder signs for its own conversation and names the owner's session.
    async with db.pool.acquire() as c:
        mine = await c.fetchval("INSERT INTO conversations(user_id,face_id) VALUES('intruder','assistant') RETURNING id")
    response = await chat_command(route('intruder', mine, {'session': str(db.session)}))
    assert response.status == 404 and json.loads(response.text)['error']['code'] == 'session_not_found'
    unknown = await chat_command(route('intruder', mine, {'session': str(uuid.uuid4())}))
    assert json.loads(unknown.text) == json.loads(response.text)
    # The intruder cannot use the owner's conversation as its signed origin either.
    assert (await chat_command(route('intruder', db.origin, {}))).status == 404


async def test_route_database_fault_is_a_bounded_error(db, route):
    from core.inspection_api import chat_command
    class Broken:
        async def fetchval(self, *a, **k):
            return db.origin
        async def fetchrow(self, *a, **k):
            raise OSError('database went away')
        fetch = fetchrow
    response = await chat_command(route('owner', db.origin, {'session': str(db.session)}, pool=Broken()))
    assert response.status == 503 and json.loads(response.text) == {'error': {'code': 'inspection_unavailable'}}


# ── the tool inside a real tool loop: faults never cost the turn ─────────────

@pytest.mark.parametrize('fault', ['raises', 'transport', 'no_context'])
async def test_tool_fault_still_completes_the_assistant_turn(configured, monkeypatch, fault):
    from core.tools import inspection
    if fault == 'raises':
        monkeypatch.setattr(inspection, 'call', AsyncMock(side_effect=RuntimeError('boom')))
    elif fault == 'transport':
        class Session:
            def __init__(self, **kwargs):
                pass
            async def __aenter__(self):
                raise aiohttp.ClientConnectionError('refused')
            async def __aexit__(self, *args):
                pass
        monkeypatch.setattr('aiohttp.ClientSession', Session)
        from core.tools import workflow_context
        token = workflow_context.current.set(({'face_id': 'assistant', 'exp': time.time() + 60}, 'proof'))
    peer = CodexPeer(monkeypatch, [call('handoff_status', {'session': str(uuid.uuid4())}, dispatched=True)])
    events = []
    try:
        assert await execute._run_tool_loop(MESSAGES, 'openai_codex', 'assistant', events.append) == 'Finished.'
    finally:
        if fault == 'transport':
            workflow_context.current.reset(token)
    result = peer.results[0]
    expected = {'raises': 'boom', 'transport': 'inspection_unavailable',
                'no_context': 'inspection_context_unavailable'}[fault]
    assert expected in result
    assert [(e['phase'], e['tool']) for e in events if e['type'] == 'tool_activity'] == [
        ('start', 'handoff_status'), ('result', 'handoff_status')]


# ── SSE relay feeds the registry; a registry fault never costs the turn ─────

@pytest.fixture
def offline_server(monkeypatch):
    """Import api.server without downloading a tokenizer; leave no stub module behind."""
    import sys
    import tiktoken
    before = set(sys.modules)
    if 'api.server' not in sys.modules:
        monkeypatch.setattr(tiktoken, 'get_encoding', lambda name: SimpleNamespace(
            encode=lambda text, **kw: list(str(text)), decode=lambda tokens: ''.join(tokens)))
    from api import server
    yield server
    # Forget every source module imported under the stub, so later tests see the real tokenizer.
    from pathlib import Path
    source = str(Path(__file__).resolve().parents[1])
    for name in set(sys.modules) - before:
        if str(getattr(sys.modules[name], '__file__', None) or '').startswith(source):
            del sys.modules[name]


@pytest.mark.parametrize('broken', [False, True])
async def test_relay_counts_tool_frames_and_survives_registry_fault(offline_server, monkeypatch, broken):
    server_mod = offline_server
    from test_server_ground_suppression import _FakeGraph, _FakeRequest, _FakeResponse
    live_progress.reset()
    if broken:
        monkeypatch.setattr(live_progress, 'observe', lambda *a: (_ for _ in ()).throw(RuntimeError('registry')))
    response = _FakeResponse()
    monkeypatch.setattr(server_mod.web, 'StreamResponse', lambda *a, **k: response)
    monkeypatch.setattr(server_mod, '_rough_tokens', len)  # no tokenizer download offline
    conversation = str(uuid.uuid4())
    frames = [('custom', {'type': 'tool_activity', 'phase': 'start', 'tool': 'web_search'}),
              ('custom', {'type': 'tool_activity', 'phase': 'result', 'tool': 'web_search', 'ok': False}),
              ('custom', {'type': 'token', 'content': 'Done.'})]
    await server_mod._stream_graph_turn(
        request=_FakeRequest(), graph=_FakeGraph(frames),
        graph_input={'conversation_id': conversation, 'user_id': 'owner', 'request_id': 'r1'},
        thread_id=conversation + ':abcd1234', approvals={}, face_id='researcher', user_content='q',
        model_override=None, backend_override=None)
    events = response.events()
    assert events[-1]['type'] == 'message_complete'
    assert [e['type'] for e in events].count('tool_activity') == 2
    row = live_progress.snapshot(conversation, 'owner')
    assert row['ended'] == 'complete' and row['face_id'] == 'researcher'
    assert (row['steps'], row['failed']) == ((0, 0) if broken else (1, 1))
    assert live_progress.snapshot(conversation, 'intruder') is None
    live_progress.reset()
