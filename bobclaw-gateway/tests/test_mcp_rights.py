"""The door for outside agents uses only what the gateway already gives an agent's token, never a new route."""
import inspect
import json
import re

import pytest

import auth
from core.mcp import runs
from core.mcp.server import MCPConfig, build_server

RUN = '00000000-0000-0000-0000-00000000000a'
# Reads no tool used before. The gateway gives them to every agent's token, for the same person and the same access only.
NEW_READS = {('GET', '/conversations/{conv_id}'), ('GET', '/conversations/{conv_id}/messages'), ('GET', '/workflow-runs'),
             ('GET', '/workflow-proposals')}
ARGS = {'id': 'x', 'run_id': RUN, 'team': 'pair', 'message': 'm', 'task': 't', 'text': 't', 'query': 'q', 'source_id': 's', 'content': 'c', 'project_id': 'p',
        'path': 'a', 'pattern': 'a', 'component': 'bobclaw-core', 'definition': {'id': 'd'}, 'request_key': 'k', 'expected_revision': 1, 'team_revision': 1,
        'call_limit': 5, 'stage_key': 's', 'step': 's', 'inputs': {}, 'bindings': {}, 'expires_at': 'x'}


def pattern(route):
    return re.compile(re.sub(r'\{[^}]*\}', '[^/]+', route[1]))


ALLOWED = {r: pattern(r) for r in auth._AGENT_ALLOWED_ROUTES | auth._EXECUTION_V2_ROUTES}


def route(method, path):
    found = [r for r, p in ALLOWED.items() if r[0] == method and p.fullmatch(path)]
    assert found, f'{method} {path} is not open to agents'
    return min(found, key=lambda r: r[1].count('{'))


class Session:
    """Says yes to everything with an empty record, so every tool goes on as far as it can."""
    hits = []
    status = 200

    def __init__(self, **kwargs):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        pass

    async def close(self):
        pass

    def request(self, method, url, **kwargs):
        self.hits.append((method, url.removeprefix('http://gateway'), kwargs))
        return Answer(url)

    def ws_connect(self, url, headers=None):
        self.hits.append(('GET', '/ws/chat', {'headers': headers}))
        raise RuntimeError('no chat here')


class Answer:
    def __init__(self, url):
        self.status, self.url = Session.status, url

    async def text(self):
        run = {'id': RUN, 'team': 'pair', 'status': 'completed', 'reason': None, 'receipts': [], 'max_model_calls': 4, 'conversation_id': RUN, 'result': '',
               'needs_you': [], 'counts': {'stages': 1}, 'budget': {}, 'stages': [['s', 'running']], 'stage_fields': ['key', 'state']}
        if self.url.endswith(('/faces', '/backends/catalog')):
            return json.dumps([{'id': 'reviewer', 'backend': 'one'}])
        return json.dumps({**run, 'run': run, 'title': 'mcp:reviewer', 'items': [{'id': 'pair', 'revision': 1, 'runnable': True, 'name': 'pair', 'status': 'completed'}] if self.url.endswith('/teams') else [],
                           'teams': [], 'model_faces': [], 'counts_by_kind': {}, 'total': 0, 'templates': [], 'bindings': [], 'definition': {}, 'receipts': [], 'events': [], 'report': None, 'content': ''})

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        pass


async def reach(faces, monkeypatch, old):
    from core.mcp.door import OLD
    monkeypatch.setattr('core.mcp.server.aiohttp.ClientSession', Session)
    monkeypatch.setattr(runs, 'WAIT', 0)
    monkeypatch.setattr(MCPConfig, 'personal_memory_allowed', property(lambda self: True))
    Session.hits = []
    mcp = build_server(MCPConfig('t.t.t', 'http://gateway', faces))
    kinds = ('', 'team-' + RUN, 'oldteam-' + RUN, 'flow-' + RUN, 'chat-' + RUN)
    for name, tool in mcp._tool_manager._tools.items():
        if (name in OLD) != old or name in ('resume_team_run', 'set_project_call_budget'):  # refused for agents, always
            continue
        wants = inspect.signature(tool.fn).parameters
        full = tool.fn if name != 'workflows_propose' else None
        args = {k: ARGS[k] for k in (wants if full else ('inputs', 'bindings', 'expires_at', 'request_key', 'definition')) if k in ARGS}
        ways = [args]
        if name == 'bob_map':
            ways = [{'area': a, 'id': i} for a in ('', 'agents', 'models', 'teams', 'workflows', 'memory', 'install') for i in ('', 'x')]
        elif name.startswith('run_') and 'id' in wants:
            ways = [{**args, 'id': kind or RUN, **({'part': part} if 'part' in wants else {})} for kind in kinds for part in ('', 'steps', 'step:s', 'events')]
        elif name == 'chat_with_face':
            ways = [{'message': 'm', 'face_id': 'reviewer'}, {'message': 'm', 'face_id': 'assistant'}]
        elif name == 'bob_guide':
            ways = [{}, {'topic': 'tools', 'face_id': 'reviewer'}, {'topic': 'tools', 'face_id': 'assistant'}]
        for way in ways:
            try:
                await mcp.call_tool(name, way)
            except Exception:
                pass  # The made-up answers do not fit every tool; what it asked for is what counts here.
    assert all(h[2]['headers'] == {'Authorization': 'Bearer t.t.t'} for h in Session.hits)
    return {route(m, p) for m, p, _ in Session.hits if p != '/ws/chat'}


@pytest.mark.parametrize('faces', [[], ['assistant'], ['reviewer'], ['researcher'], ['planner', 'researcher']])
async def test_new_tools_reach_nothing_the_old_ones_did_not(faces, monkeypatch):
    old, new = await reach(faces, monkeypatch, True), await reach(faces, monkeypatch, False)
    kept = {('POST', '/agent-memory/search'), ('POST', '/agent-memory/read'), ('POST', '/agent-memory/save'), ('POST', '/work-memory/search'), ('POST', '/work-memory/read'),
            ('GET', '/bob-guide'), ('POST', '/workflow-proposals'), ('POST', '/conversations')}
    if not faces or 'researcher' in faces:
        kept |= {('POST', '/teams')}
    if not faces or {'assistant', 'planner'} & set(faces):
        kept |= {('POST', '/bob-inspection/{operation}')}
    assert ('GET', '/faces') in new and len(new) > 10
    assert new - old - kept <= NEW_READS


async def test_no_tool_gives_an_agent_what_only_the_owner_may_do():
    owner = re.compile(r'approv|decide|start_workflow|grant_start|resolve|delete|settings|answer')
    mcp = build_server(MCPConfig('t.t.t', 'http://gateway', []))
    assert not [n for n in mcp._tool_manager._tools if owner.search(n)]
    for path in ('/auth/agent-token', '/approvals/{approval_id}/decide', '/workflow-proposals/{proposal_id}/start', '/agent-services/grants'):
        assert not [r for r in ALLOWED if r[1] == path]


def test_the_faces_filter_is_the_same_for_the_new_names():
    def names(*faces):
        return set(build_server(MCPConfig('t.t.t', 'http://gateway', list(faces)))._tool_manager._tools)
    starts = {'run_start', 'run_list', 'run_message', 'run_stop', 'save_team', 'start_team_run_v2'}
    files = {'projects_list', 'project_files_read', 'bob_source_read', 'bob_installation'}
    assert starts <= names('researcher') and not starts & names('assistant')
    assert files <= names('planner') and not files & names('researcher') and not files & names('reviewer')
    assert not {'bob_work_search', 'bob_work_read'} & names()
