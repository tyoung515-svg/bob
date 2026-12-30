"""Reading and saving for outside agents: the guide, memory, work notes, projects, files, Bob's own source.

The names are the old ones. `limit`, `offset`, `max_chars` and `max_bytes` of before are still taken, but not
shown any more: a page always fits, and `cursor` opens the next one.
"""
import json

from mcp.types import ToolAnnotations as Marks

from core.mcp import answers
from core.mcp.answers import Refused, answer, drop_empty
from core.mcp.runs import V2, key_of

READS = Marks(readOnlyHint=True, idempotentHint=True, openWorldHint=False)
ADDS = Marks(readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=False)
KEYED = Marks(readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False)
FILE_BYTES = 20_000


def register(mcp, cfg, call):
    def inspect(name, **args):
        return call('POST', '/bob-inspection/' + name, body=args, timeout=100)

    @mcp.tool(annotations=READS)
    async def bob_guide(topic: str = 'index', face_id: str = '', cursor: str = '') -> str:
        """How Bob works, one topic at a time; "index" lists them, "connect" is for outside agents. With topic "tools", face_id shows the tools of one agent."""
        if face_id and not cfg.face_allowed(face_id):
            raise Refused(f"Your access does not cover the agent '{face_id[:60]}'.", "bob_map(area='agents') lists yours.")
        try:
            page = await call('GET', '/bob-guide', params={'topic': topic, 'face_id': face_id})
        except Refused as no:
            if no.status == 400:
                raise Refused(f'There is no topic {topic[:60]!r}.', 'bob_guide() lists them.') from no
            raise
        return answers.text(page.pop('content', ''), cursor, head=drop_empty(page))

    # ---- memory

    def hits(value, start, reader):
        rows = [drop_empty({'source_id': r['source_id'], 'title': r.get('title'), 'text': r.get('excerpt'), 'cut': r.get('truncated') or None}) for r in value['items']]
        return answers.items(rows, head={'found': value['matched_records']}, cursor=lambda n: str(start + n), after=after(value),
                             next=f'{reader}(source_id=...) before you rely on one' if rows else 'fewer or other words; the search is literal')

    def note(value, start):
        origin = value.get('provenance') or {}
        return answers.piece(value['content'], start, after=after(value), head=drop_empty({
            'source_id': value.get('source_id'), 'kind': value.get('kind'), 'when': origin.get('ts') or origin.get('timestamp'),
            'from': origin.get('source_path') or origin.get('path')}))

    def after(value):
        return str(value['next_offset']) if value.get('next_offset') is not None else None

    @mcp.tool(annotations=READS)
    async def bob_memory_search(query: str, cursor: str = '', limit: int = 10, offset: int = 0) -> str:
        """Search what the owner and Bob wrote down: facts, decisions, preferences, projects. Literal words, no agent is asked. An empty query lists everything."""
        start = answers.place(cursor) or offset
        return hits(await call('POST', '/agent-memory/search', body={'query': query, 'limit': limit, 'offset': start}), start, 'bob_memory_read')

    @mcp.tool(annotations=READS)
    async def bob_memory_read(source_id: str, cursor: str = '', offset: int = 0, max_chars: int = 12000) -> str:
        """Read one note whole, by the source_id a search gave."""
        start = answers.place(cursor) or offset
        return note(await call('POST', '/agent-memory/read', body={'source_id': source_id, 'offset': start, 'max_chars': max_chars}), start)

    @mcp.tool(annotations=ADDS)
    async def bob_memory_save(content: str, category: str = 'fact') -> str:
        """Add one lasting note for the owner. category: fact, preference, project or note. A second call writes it twice; after an error, search before you repeat."""
        try:
            saved = await call('POST', '/agent-memory/save', body={'content': content, 'category': category})
        except Refused as no:
            if no.status == 0 or no.status >= 500:
                raise Refused('Nobody knows whether the note was saved.', 'bob_memory_search with its first words, then decide.',
                              'Repeat: only if it is not there.') from no
            raise
        return answer({'source_id': saved['source_id'], 'saved_for': saved['owner']})

    if cfg.work_read_allowed:
        @mcp.tool(annotations=READS)
        async def bob_work_search(query: str, cursor: str = '', limit: int = 10, offset: int = 0) -> str:
            """Search the work notes and documents, by meaning and by words. Only reading; work is a separate person in Bob, so use it only for questions about work."""
            start = answers.place(cursor) or offset
            return hits(await call('POST', '/work-memory/search', body={'query': query, 'limit': limit, 'offset': start}, timeout=180), start, 'bob_work_read')

        @mcp.tool(annotations=READS)
        async def bob_work_read(source_id: str, cursor: str = '', offset: int = 0, max_chars: int = 12000) -> str:
            """Read one work note or document whole, by the source_id a work search gave."""
            start = answers.place(cursor) or offset
            return note(await call('POST', '/work-memory/read', body={'source_id': source_id, 'offset': start, 'max_chars': max_chars}, timeout=60), start)

    # ---- projects, their files, Bob's own source

    async def file(name, args, cursor, offset, max_bytes):
        """One page of a file. The cursor counts bytes; a character is never cut in two."""
        start, size = answers.place(cursor) or offset, min(max_bytes, FILE_BYTES)
        value = await inspect(name, **args, offset=start, max_bytes=size)
        if start and start >= value['size']:
            raise Refused('There is no page after the end of this file.', 'leave the cursor out to begin again.')
        while size > 1000 and len(answers.dump(value)) > answers.MAX_CHARS - answers.ROOM:
            size //= 2
            value = await inspect(name, **args, offset=start, max_bytes=size)
        for less in (1, 2, 3):
            if not value['truncated'] or not value['content'].endswith('\ufffd') or size <= 4:
                break
            shorter = await inspect(name, **args, offset=start, max_bytes=size - less)
            if not shorter['content'].endswith('\ufffd'):
                value = shorter
        head = drop_empty({'path': value['path'], 'size': value['size'], 'version': value.get('version'),
                           'hidden': 'secrets in it were blacked out' if value.get('redacted') else None})
        return answer({**head, 'text': value['content']}, more=str(value['next_offset']) if value['truncated'] else None)

    def found(value, cursor, what):
        rows = value['matches']
        cut = value.get('search_incomplete') or value.get('truncated')
        head = {'not_all': answers.clip(cut['message'] if isinstance(cut, dict) else 'the search stopped early; narrow glob or pattern', 1000)} if cut else {}
        return answers.listed(rows, cursor, head=head, next=what if rows else None)

    if any(map(cfg.face_allowed, ('assistant', 'planner'))):
        @mcp.tool(annotations=READS)
        async def projects_list(cursor: str = '', offset: int = 0, limit: int = 100) -> str:
            """The owner's projects, most important first."""
            start = answers.place(cursor) or offset
            value = await inspect('projects_list', offset=start, limit=limit)
            rows = [drop_empty({'id': p['id'], 'name': p['name'], 'priority': p.get('priority'), 'column': p.get('column'), 'about': p.get('description'),
                                'files': p.get('has_managed_workspace') or None, 'chats': p.get('conversation_count'), 'changed': p.get('last_activity')}) for p in value['items']]
            return answers.items(rows, head={'found': value['total']}, cursor=lambda n: str(start + n), after=after(value), next='project_read(project_id=...)' if rows else None)

        @mcp.tool(annotations=READS)
        async def project_read(project_id: str, cursor: str = '') -> str:
            """One project: description, instructions, names of its newest chats."""
            p = await inspect('project_read', project_id=project_id)
            whole = '\n\n'.join(filter(None, (p.get('description'), p.get('instructions') and 'Instructions:\n' + p['instructions'])))
            head = drop_empty({'id': p['id'], 'name': p['name'], 'priority': p.get('priority'), 'column': p.get('column'), 'files': p.get('has_managed_workspace'),
                               'changed': p.get('last_activity'), 'chats': [answers.clip(c, 200) for c in p['conversations'][:10]]})
            return answers.text(whole, cursor, head=head, next=f"project_files_list(project_id='{p['id']}')" if p.get('has_managed_workspace') else None)

        @mcp.tool(annotations=READS)
        async def project_files_list(project_id: str, path: str = '', cursor: str = '') -> str:
            """Names in one folder of a project. path is relative, empty for the top."""
            value = await inspect('project_files_list', project_id=project_id, path=path)
            return answers.listed(value['items'], cursor, head={'path': value['path']})

        @mcp.tool(annotations=READS)
        async def project_files_read(project_id: str, path: str, cursor: str = '', offset: int = 0, max_bytes: int = FILE_BYTES) -> str:
            """Read a project file."""
            return await file('project_files_read', {'project_id': project_id, 'path': path}, cursor, offset, max_bytes)

        @mcp.tool(annotations=READS)
        async def project_files_search(project_id: str, pattern: str, glob: str = '*', cursor: str = '') -> str:
            """Search the files of a project with a regular expression."""
            return found(await inspect('project_files_search', project_id=project_id, pattern=pattern, glob=glob), cursor, 'project_files_read(path=...)')

        @mcp.tool(annotations=READS)
        async def project_git(project_id: str) -> str:
            """Branch, last ten commits and unsaved changes of a project."""
            return answer(await inspect('project_git', project_id=project_id))

        @mcp.tool(annotations=READS)
        async def bob_source_list(component: str, path: str = '', cursor: str = '') -> str:
            """Names in one folder of Bob's own program. component: bobclaw-core, bobclaw-gateway, portal-broker, deploy-runtime or runtime-library."""
            value = await inspect('bob_source_list', component=component, path=path)
            return answers.listed(value['items'], cursor, head={'component': component, 'path': value['path']})

        @mcp.tool(annotations=READS)
        async def bob_source_read(component: str, path: str, cursor: str = '', offset: int = 0, max_bytes: int = FILE_BYTES) -> str:
            """Read a file of Bob's own installed program."""
            return await file('bob_source_read', {'component': component, 'path': path}, cursor, offset, max_bytes)

        @mcp.tool(annotations=READS)
        async def bob_source_search(component: str, pattern: str, glob: str = '*', path: str = '', cursor: str = '') -> str:
            """Search Bob's own program for exact words."""
            return found(await inspect('bob_source_search', component=component, pattern=pattern, glob=glob, path=path), cursor, 'bob_source_read(path=...)')

    # ---- what the owner starts

    if cfg.face_allowed('researcher'):
        @mcp.tool(annotations=KEYED)
        async def save_team(definition: dict, expected_revision: int | None = None, request_key: str = '') -> str:
            """Save a team, without starting it. definition: {"schema_version": 1, "id": "...", "topology": "four-step-readonly/v1", "roles": {"manager": m, "worker": m, "critic": m}} with models from bob_map(area="models"). To change one, give its revision as expected_revision."""
            value = await call('POST', '/teams', body={**V2, 'definition': definition, 'expected_revision': expected_revision,
                                                       'request_key': request_key or key_of('team', definition, expected_revision)})
            team = value['team']
            return answer(drop_empty({'id': team['id'], 'revision': value['revision'], 'ready': bool(value.get('runnable')), 'why': value.get('blocked_reasons')}),
                          next=f"run_start(team='{team['id']}', task=...)" if value.get('runnable') else "bob_map(area='models')")


def proposing(send):
    """workflows_propose answers in the same shape as the rest: the few lines an agent needs of a long record."""
    async def workflows_propose(**args):
        raw = await send(**args)
        if raw.startswith('[error:'):
            fault, body = raw[7:].split('] ', 1)
            raise answers.refusal(int(fault[5:]), body) if fault.startswith('http_') else answers.offline(None)
        p = json.loads(raw)['proposal']
        run, coverage = 'flow-' + p['planned_run_id'], p.get('coverage') or {}
        return answer(drop_empty({'id': run, 'state': p['state'], 'name': (coverage.get('definition') or {}).get('name'), 'until': p['expires_at'],
                                  'calls': (coverage.get('budget') or {}).get('calls'), 'why_not_yet': p.get('reasons'), 'waits_for_the_owner': 'the Start button in the app, under Needs you'}),
                      next=f"tell the owner what it will do; run_read(id='{run}') after the click")
    return workflows_propose
