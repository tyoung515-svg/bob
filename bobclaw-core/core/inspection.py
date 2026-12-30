"""Read-only install/project inspection. No conversation binding or mutation API.

The core account already reads installed source and registered lane workspaces.
Only regex search and fixed git commands cross the existing isolated worker.
"""
import asyncio
import fnmatch
import json
import logging
import os
import re
import sqlite3
from contextlib import closing
from pathlib import Path
import uuid

from core.execution.models import Authority, ExecutionError, integer, only
from core.install_profile import build_version, pc_connection, profile
from core.portal_resources import ResourceError, relative_parts, safe_open, scope_allows
from core.builder import files

logger = logging.getLogger(__name__)

# One answer holds at most this many projects, and this much text so that no model gets it cut.
LIST_PROJECTS, LIST_CHARS = 100, 40000
OPERATIONS = frozenset({'projects_list', 'project_read', 'project_files_list',
    'project_files_read', 'project_files_search', 'project_git', 'bob_installation',
    'bob_source_list', 'bob_source_read', 'bob_source_search'})
PROGRAM_ROOT = Path(__file__).resolve().parents[2]
SOURCE_ROOTS = {
    'bobclaw-core': PROGRAM_ROOT / 'bobclaw-core',
    'bobclaw-gateway': PROGRAM_ROOT / 'bobclaw-gateway',
    'portal-broker': PROGRAM_ROOT / 'portal-broker',
    'deploy-runtime': PROGRAM_ROOT / 'deploy/runtime',
    'runtime-library': Path('/usr/local/lib/bob_runtime'),
}
SOURCE_SUFFIXES = {'.py', '.md', '.yaml', '.yml', '.toml', '.json', '.sh', '.ps1',
                   '.service', '.socket', '.timer', '.conf', '.txt', '.ini', '.sql', '.j2', '.Dockerfile'}
SOURCE_NAMES = {'Containerfile', 'Makefile', 'bob-firstboot', 'bob-lane', 'bob-health',
    'bob-embedder', 'bob-broker', 'bob-model', 'bob-settings', 'bob-token-renew',
    'bob-project-folder', 'bob-runtime'}
SOURCE_SEARCH_ENTRIES = 4096
SOURCE_SEARCH_BYTES = 24 * 1024 * 1024
SOURCE_SEARCH_FILE_BYTES = 4 * 1024 * 1024
SOURCE_SEARCH_MATCHES = 100


def redact(value):
    """Defence in depth for accidental embedded credentials in allowed text."""
    value = re.sub(r'(?i)bearer\s+[A-Za-z0-9_./+\-=]+|(?:sk-|ghp_|eyJ)[A-Za-z0-9_./+\-=]{12,}', '[redacted]', str(value or ''))
    return re.sub(r'''(?im)((?:api[_-]?key|access[_-]?token|refresh[_-]?token|password|client[_-]?secret)["']?\s*[:=]\s*)["'][^"'\r\n]+["']''', r'\1"[redacted]"', value)


def read_parts(path, *, empty=False):
    parts = relative_parts(path, empty=empty)
    for part in parts:
        name = part.casefold()
        if (name in {'vault','vaults','auth.json','signin.json','sign-in.json','sign_in.json',
                'auth-store.json','auth_store.json','credentials.json','credential-journal.json'}
                or name.endswith(('.db','.sqlite','.sqlite3','.db-wal','.db-shm','.env.local'))
                or name.endswith(('.p12','.pfx','.jks'))):
            raise ResourceError('scope_denied',403)
    return parts


def source_parts(path, *, empty=False):
    parts = read_parts(path, empty=empty)
    for part in parts:
        name = part.casefold()
        if (any(word in name for word in ('credential', 'secret', 'vault', 'journal',
                'signin', 'sign-in', 'sign_in', 'auth-store', 'auth_store',
                'oauth', 'cookie', 'token', 'password', 'private', 'account'))
                and name not in {'credentials.py', 'credential_state.py', 'credential_auth.py',
                                 'journal.py', 'bob-token-renew', 'bob-credentials@.service'}) or name in {
                'data', 'logs', 'runs', 'test-db', 'auth.json', 'sessions', 'state',
                'env', 'environment', 'family', 'lanes', 'codex-home'}:
            raise ResourceError('scope_denied', 403)
    return parts


def source_listing(root, path='', scope=None):
    source_parts(path, empty=True)
    result = files.listing(root, path)
    items = []
    for name in result['items']:
        child = '/'.join(filter(None, (path, name)))
        if scope is not None and not scope_allows(scope, root/child):
            continue
        try:
            parts = source_parts(child)
            with safe_open(root, parts, directory=True):
                pass
        except ResourceError:
            try:
                source_parts(child)
                if Path(name).suffix not in SOURCE_SUFFIXES and name not in SOURCE_NAMES:
                    continue
                with safe_open(root, relative_parts(child)) as (_, _, info):
                    if info.st_nlink != 1:
                        continue
            except ResourceError:
                continue
        items.append(name)
    return {'path': path, 'items': items}


def source_read(root, path, offset=0, max_bytes=65536):
    source_parts(path)
    if Path(path).suffix not in SOURCE_SUFFIXES and Path(path).name not in SOURCE_NAMES:
        raise ResourceError('scope_denied', 403)
    integer(max_bytes, 1, files.READ_CAP)
    with safe_open(root, source_parts(path)) as (_, _, info):
        if os.name == 'posix' and (info.st_uid != 0 or info.st_mode & 0o022):
            raise ResourceError('installed_source_protection_required',403)
    data, size = files.read(root, path, offset, max_bytes)
    # Source is text. Reject binaries even when disguised by an allowed suffix.
    if b'\x00' in data:
        raise ResourceError('source_text_required', 403)
    text = data.decode('utf-8', 'replace')
    return {'path': path, 'content': redact(text), 'redacted':redact(text)!=text, 'size': size,
            'next_offset': offset + len(data), 'truncated': offset + len(data) < size}


def source_candidates(root, path, glob, scope):
    pending = [(path, source_parts(path, empty=True))]
    candidates, missed = [], []
    visited = 0
    while pending:
        folder, parts = pending.pop()
        try:
            with safe_open(root, parts, directory=True) as (fd, target, _):
                with os.scandir(fd if fd is not None else target) as entries:
                    for entry in entries:
                        if visited == SOURCE_SEARCH_ENTRIES:
                            missed.append(('entry_limit', folder or '.'))
                            missed.extend(('entry_limit', name) for name, _ in pending)
                            return sorted(candidates), missed
                        visited += 1
                        child = '/'.join((*parts, entry.name))
                        try:
                            child_parts = source_parts(child)
                        except ResourceError:
                            continue
                        if scope is not None and not scope_allows(scope, root / child):
                            continue
                        if entry.is_dir(follow_symlinks=False):
                            pending.append((child, child_parts))
                        elif (Path(entry.name).suffix in SOURCE_SUFFIXES or entry.name in SOURCE_NAMES):
                            if fnmatch.fnmatchcase(child, glob) and entry.is_file(follow_symlinks=False):
                                candidates.append((child, child_parts))
        except ResourceError:
            if folder == path:
                raise
            missed.append(('directory_unavailable', folder))
    return sorted(candidates), missed


def source_search(root, pattern, glob='*', scope=None, *, path=''):
    """Bounded literal search over whole, permitted source files."""
    if (not isinstance(pattern, str) or not 1 <= len(pattern) <= 512
            or not isinstance(glob, str) or len(glob) > 512):
        raise ExecutionError('invalid_search')
    candidates, missed = source_candidates(root, path, glob, scope)
    inventory_complete = not missed
    matches, searched, bytes_read = [], 0, 0
    for index, (child, parts) in enumerate(candidates):
        if bytes_read == SOURCE_SEARCH_BYTES:
            missed.extend(('byte_limit', name) for name, _ in candidates[index:])
            break
        try:
            with safe_open(root, parts) as (fd, _, info):
                if info.st_nlink != 1 or (os.name == 'posix' and (info.st_uid != 0 or info.st_mode & 0o022)):
                    # source_read refuses these files. Leaving them out without a word made a
                    # search of an install whose files were all group-writable answer "no matches".
                    missed.append(('source_protection_required', child))
                    continue
                if info.st_size > SOURCE_SEARCH_FILE_BYTES:
                    missed.append(('file_size_limit', child))
                    continue
                if info.st_size > SOURCE_SEARCH_BYTES - bytes_read:
                    missed.append(('byte_limit', child))
                    continue
                data = os.read(fd, info.st_size)
                bytes_read += len(data)
                if len(data) != info.st_size or os.fstat(fd).st_size != info.st_size:
                    missed.append(('file_changed', child))
                    continue
        except ResourceError:
            missed.append(('file_unavailable', child))
            continue
        if b'\x00' in data:
            continue
        text = redact(data.decode('utf-8', 'replace'))
        hit = text.find(pattern)
        if hit >= 0:
            offset = 0
            for number, line in enumerate(text.splitlines(keepends=True), 1):
                column = hit - offset
                offset += len(line)
                if hit < offset:
                    start = max(0, column - 80) if column + len(pattern) > 500 else 0
                    matches.append({'path': child, 'line': number, 'text': line.rstrip('\r\n')[start:start+500]})
                    hit = text.find(pattern, offset)
                    if hit < 0:
                        break
                    if len(matches) == SOURCE_SEARCH_MATCHES:
                        break
        if len(matches) == SOURCE_SEARCH_MATCHES:
            if hit >= 0:
                missed.append(('match_limit', child))
            else:
                searched += 1
            missed.extend(('match_limit', name) for name, _ in candidates[index+1:])
            break
        searched += 1
    result = {'matches': matches, 'truncated': bool(missed), 'search_kind': 'literal',
              'search_incomplete': None}
    if missed:
        total = str(len(candidates)) if inventory_complete else f'at least {len(candidates)}'
        reasons = {reason for reason, _ in missed}
        advice = 'Narrow the folder path or glob and rerun, or use bob_source_read for a known file.'
        if 'source_protection_required' in reasons:
            unprotected = sum(reason == 'source_protection_required' for reason, _ in missed)
            advice = (f'{unprotected} files were not searched because the installed copy is not protected '
                      '(not owned by root, writable by group or others, or hard-linked), so their content '
                      'cannot be trusted as the installed source. An empty result here does not mean the '
                      'text is absent. This is a fault of the installation, not of the query: report it '
                      'instead of retrying.' + ('' if reasons == {'source_protection_required'} else ' ' + advice))
        result['search_incomplete'] = {
            'message': f'Search stopped after fully searching {searched} of {total} candidate files. ' + advice,
            'searched_files': searched, 'known_candidate_files': len(candidates),
            'inventory_complete': inventory_complete,
            'reasons': sorted(reasons),
            'unsearched_examples': list(dict.fromkeys(name for _, name in missed))[:8],
        }
    return result


async def authorize(auth):
    from core.execution.api import lane_id, policy_epoch
    from core.execution.owner import owner_mapping, check_epoch
    from core.config import config
    if (auth.lane != lane_id() or not auth.owner or not auth.actor
            or not isinstance(auth.scope, dict) or auth.token_type not in {'human', 'portal', 'agent'}
            or auth.session_kind or auth.audience or not owner_mapping(auth.owner)
            or not auth.policy_epoch or auth.policy_epoch != policy_epoch(config.BOBCLAW_SECRET)):
        raise ExecutionError('inspection_not_authorized', 403)
    await check_epoch(auth)


def scoped(auth, root):
    # Native owner sessions retain this install's read entitlement. Delegated
    # credentials must explicitly cover each resource with their existing scope.
    if auth.token_type == 'agent' and not scope_allows(auth.scope, root):
        raise ExecutionError('not_found', 404)


async def git_summary(auth, root):
    from core.worker.client import execute_async
    from core.execution.jobs import JobContext, job_context
    # A repository belongs to this exact workspace, never an ancestor repository
    # or a gitdir indirection to another project. No .git content is returned.
    try:
        with safe_open(root, ('.git',), directory=True):
            pass
    except ResourceError as exc:
        if exc.status == 404:
            return {'is_repository': False}
        raise ExecutionError('git_directory_refused', 403) from None

    async def run(*args, unborn=False):
        fixed = ['--no-optional-locks', '-c', 'core.fsmonitor=false', '-c',
                 'core.hooksPath=/dev/null', '-c', 'log.showSignature=false',
                 '-c', 'core.untrackedCache=false', *args]
        with job_context(JobContext(auth.owner, auth.actor, 'inspection:'+auth.owner, auth.boundary)):
            receipt = await execute_async('git', cwd=root, args=fixed, timeout=15, output_limit=65536)
        if (receipt.get('cleanup') != 'idle_proved' or receipt.get('reason') in {'timeout','output_limit','cancelled'}):
            raise ExecutionError('git_observation_incomplete', 503)
        if receipt.get('returncode') != 0:
            if unborn and receipt.get('returncode') in {1,128}:
                return ''
            raise ExecutionError('git_observation_failed', 409)
        data = receipt.get('stdout', '')
        return data.decode('utf-8', 'replace') if isinstance(data, bytes) else data

    branch = (await run('symbolic-ref', '--quiet', '--short', 'HEAD', unborn=True)).strip()
    # An unborn branch still has a symbolic name; a detached HEAD has none.
    branches = (await run('for-each-ref', '--count=101', '--format=%(refname:short)', 'refs/heads', 'refs/remotes')).splitlines()
    log = await run('log', '-10', '--format=%h%x09%cI%x09%s', unborn=True)
    changes = await run('status', '--porcelain=v1', '--untracked-files=normal')
    return {'is_repository': True, 'branch': branch or 'detached', 'branches': branches[:100],
        'branches_truncated': len(branches)>100,
        'commits': [dict(zip(('commit','date','subject'), [redact(v) for v in line.split('\t', 2)])) for line in log.splitlines()],
        'has_uncommitted_changes': bool(changes.strip()), 'layout': 'This registered project workspace has its own repository.'}


class Inspection:
    def __init__(self, admission):
        self.admission = admission
        self.pool = admission.store.pool

    async def project(self, auth, value, *, workspace=False):
        try:
            identifier = uuid.UUID(value)
        except (ValueError, TypeError, AttributeError):
            raise ExecutionError('project_not_found', 404) from None
        from core.tool_jobs.service import lane_root
        scoped(auth, lane_root()/'projects'/str(identifier))
        row = await self.pool.fetchrow('''SELECT id,name,description,instructions,priority,board_column,updated_at FROM projects
            WHERE id=$1 AND user_id=$2 AND is_archived=FALSE''', identifier, auth.owner)
        if not row:
            raise ExecutionError('project_not_found', 404)
        from core.builder.service import Builder
        root = Builder(self.pool).workspace(auth, {'project_id': identifier})
        if workspace and root is None:
            raise ExecutionError('workspace_unavailable', 409)
        return row, root

    async def command(self, auth, operation, args, *, visible_faces):
        await authorize(auth)
        if operation not in OPERATIONS:
            raise ExecutionError('unsupported_inspection', 404)
        fields = {
            'projects_list': {'offset','limit'}, 'project_read': {'project_id'},
            'project_files_list': {'project_id','path'},
            'project_files_read': {'project_id','path','offset','max_bytes'},
            'project_files_search': {'project_id','pattern','glob'}, 'project_git': {'project_id'},
            'bob_installation': set(), 'bob_source_list': {'component','path'},
            'bob_source_read': {'component','path','offset','max_bytes'},
            'bob_source_search': {'component','pattern','glob','path'},
        }
        only(args, fields[operation])
        if operation == 'projects_list':
            from core.tool_jobs.service import lane_root
            offset, limit = integer(args.get('offset', 0), 0, 1000000), integer(args.get('limit', LIST_PROJECTS), 1, 1000000)
            rows = await self.pool.fetch('''SELECT id FROM projects WHERE user_id=$1 AND is_archived=FALSE
                ORDER BY array_position(ARRAY['high','medium','low'],priority),updated_at DESC,id''', auth.owner)
            items, size, end, seen = [], 0, offset, []
            for row in rows:
                try:
                    scoped(auth, lane_root()/'projects'/str(row['id']))
                    seen.append(str(row['id']))
                except ExecutionError as exc:
                    if exc.status != 404:
                        raise
            for identifier in seen[offset:offset+min(limit, LIST_PROJECTS)]:
                try:
                    record = await self.project_record(auth, identifier, listed=True)
                except ExecutionError as exc:
                    if exc.status != 404:
                        raise
                else:
                    size += len(str(record))
                    if items and size > LIST_CHARS:
                        break
                    items.append(record)
                end += 1
            result = {'items': items, 'total': len(seen), 'next_offset': end if end < len(seen) else None}
            if result['next_offset'] is not None:
                result['more'] = (f'This is not the whole list: it ends at {end} of {len(seen)} projects. '
                                  f'Call projects_list with offset {end} for the rest before you say what is on the list.')
            return result
        if operation == 'project_read':
            return await self.project_record(auth, args.get('project_id'), brief=True)
        if operation.startswith('project_'):
            _, root = await self.project(auth, args.get('project_id'), workspace=True)
            if operation == 'project_git':
                scoped(auth, root/'.git')
                # Git itself walks metadata and the worktree. A partial file
                # grant cannot safely authorize that traversal, so refuse it.
                if auth.token_type=='agent' and (auth.scope.get('may_not_touch')
                        or not scope_allows(auth.scope,root/'*')):
                    raise ExecutionError('not_found',404)
                return await git_summary(auth, root)
            path = args.get('path', '')
            if operation == 'project_files_list':
                read_parts(path,empty=True)
                scoped(auth,root/path)
                result = await asyncio.to_thread(files.listing, root, path)
                permitted = []
                for name in result['items']:
                    try:
                        read_parts('/'.join(filter(None,(path,name))))
                        scoped(auth,root/path/name)
                    except (ResourceError,ExecutionError):
                        continue
                    permitted.append(name)
                return {**result,'items':permitted}
            if operation == 'project_files_read':
                read_parts(path)
                scoped(auth,root/path)
                integer(args.get('max_bytes', 65536), 1, files.READ_CAP)
                data, size = await asyncio.to_thread(files.read, root, path, args.get('offset', 0), args.get('max_bytes', 65536))
                end = args.get('offset', 0)+len(data)
                text = data.decode('utf-8','replace')
                return {'path': path, 'content': redact(text), 'redacted':redact(text)!=text, 'size': size, 'next_offset': end, 'truncated': end<size}
            from core.builder.service import Builder
            # Only this fixed read operation reaches Builder.worker. No mode(),
            # tool(), approval, mount or conversation binding is involved.
            result = await Builder(self.pool).worker(auth, root, 'fs_search', args={
                **{k:v for k,v in args.items() if k!='project_id'}, '_inspection':True,
                '_read_scope':auth.scope if auth.token_type=='agent' else None})
            if result.get('error') or result.get('exit_code')!=0:
                raise ExecutionError('project_search_incomplete',503)
            return {'matches':[{**m,'text':redact(m['text'])} for m in result.get('matches',[])],
                    'truncated':result.get('truncated',False)}
        if operation.startswith('bob_source_'):
            component = args.get('component')
            if component not in SOURCE_ROOTS:
                raise ExecutionError('unknown_source_component', 404)
            root = SOURCE_ROOTS[component]
            scoped(auth, root)
            scope = auth.scope if auth.token_type=='agent' else None
            if operation == 'bob_source_list':
                source_parts(args.get('path',''),empty=True)
                scoped(auth,root/args.get('path',''))
                result = await asyncio.to_thread(source_listing, root, args.get('path',''),scope)
            elif operation == 'bob_source_read':
                source_parts(args.get('path'))
                scoped(auth,root/args['path'])
                result = await asyncio.to_thread(source_read, root, args.get('path'), args.get('offset',0), args.get('max_bytes',65536))
            else:
                path = args.get('path', '')
                source_parts(path, empty=True)
                scoped(auth, root / path)
                result = await asyncio.to_thread(source_search, root, args.get('pattern'),
                                                 args.get('glob', '*'), scope, path=path)
            return {'component': component, 'version': build_version(), **result}
        return await self.installation(auth, visible_faces)

    async def project_record(self, auth, identifier, brief=False, listed=False):
        row, root = await self.project(auth, identifier)
        conversations = await self.pool.fetch('''SELECT id,title,updated_at FROM conversations
            WHERE project_id=$1 AND user_id=$2 ORDER BY updated_at DESC,id LIMIT 101''', row['id'], auth.owner)
        text, shown = redact(row['description']), 3 if listed else 100
        if listed and text and len(text) > 400:
            text = text[:400] + '…'
        result = {'id': str(row['id']), 'name': redact(row['name']), 'priority': row.get('priority'),
            'column': row.get('board_column'), 'description': text,
            'has_managed_workspace': root is not None,
            'conversations': [{'id':str(c['id']), 'title':redact(c['title']), 'updated_at':c['updated_at'].isoformat()} for c in conversations[:shown]],
            'conversation_count': min(len(conversations), 100),
            'conversations_truncated':len(conversations)>shown,
            'last_activity':max([row['updated_at'], *(c['updated_at'] for c in conversations)]).isoformat()}
        if brief:
            result['instructions'] = redact(row['instructions'])
        return result

    async def contents(self, auth):
        """What this Bob holds: counts and dates, no content. Each part fails on its own."""
        from core import notebook
        from core.paths import memory_sqlite_path

        def day(value):
            return value.isoformat()[:10] if hasattr(value, 'isoformat') else (str(value)[:10] if value else None)

        def book():
            found = notebook.load(auth.owner, auth.scope if auth.token_type == 'agent' else None)
            if found is None:
                return {'entries': 0, 'detail': 'This owner has no notebook file on this Bob.'}
            return {'entries': len(found.entries), 'oldest': day(found.oldest), 'newest': day(found.newest),
                    'by_category': found.counts(), **({'problems': found.problems} if found.problems else {}),
                    'read_with': 'memory_notebook and memory_recall'}

        def facts():
            path = memory_sqlite_path()
            with closing(sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True, timeout=2)) as db:
                saved, newest = db.execute("""SELECT count(*), max(ts) FROM memory_facts
                    WHERE coalesce(json_extract(confidence_json, '$.rank'), '') != 'deprecated'""").fetchone()
                events, first, last = db.execute('SELECT count(*), min(ts), max(ts) FROM memory_events').fetchone()
            return {'saved_facts': {'count': saved, 'newest': day(newest)},
                    'chat_memory': {'events': events, 'oldest': day(first), 'newest': day(last)}}

        async def rows(sql, *args):
            return dict(await self.pool.fetchrow(sql, *args))

        async def chats():
            out = await rows('''SELECT count(*) AS count, min(created_at) AS oldest, max(updated_at) AS newest
                FROM conversations WHERE user_id=$1''', auth.owner)
            messages = await self.pool.fetchval('''SELECT count(*) FROM messages m JOIN conversations c
                ON c.id=m.conversation_id WHERE c.user_id=$1''', auth.owner)
            return {'count': out['count'], 'messages': messages, 'oldest': day(out['oldest']), 'newest': day(out['newest'])}

        async def projects():
            out = await rows('''SELECT count(*) FILTER (WHERE NOT is_archived) AS active,
                count(*) FILTER (WHERE is_archived) AS archived, max(updated_at) AS newest
                FROM projects WHERE user_id=$1''', auth.owner)
            return {**out, 'newest': day(out['newest'])}

        async def work(table, extra=''):
            out = await rows(f'''SELECT count(*) AS count{extra}, max(updated_at) AS newest_change FROM {table}
                WHERE lane=$1 AND owner=$2 AND NOT deleted''', auth.lane, auth.owner)
            return {**out, 'newest_change': day(out['newest_change'])}

        async def part(work):
            try:
                return await work
            except Exception as exc:
                logger.warning('Install overview: one count left out (%s)', type(exc).__name__)
                return 'could not be read'
        memory = await part(asyncio.to_thread(facts))
        return {'meaning': 'What is stored in this Bob for this owner, as counts and dates. The projects, board, tasks, '
                    'calendar and Library lists are kept apart from the notebook: they can be empty while the notebook '
                    'holds the projects.',
                'notebook': await part(asyncio.to_thread(book)), 'chats': await part(chats()),
                **(memory if isinstance(memory, dict) else {'saved_facts': memory}),
                'projects': await part(projects()),
                'tasks': await part(work('work_tasks', ", count(*) FILTER (WHERE data->>'done' IS DISTINCT FROM 'true') AS open")),
                'calendar': await part(work('work_entries')), 'library': await part(work('work_library')),
                'last_import': 'Not known to Bob: the import program keeps its record where only the server '
                    'administrator can read it. The oldest and newest dates here show what was brought over.'}

    async def installation(self, auth, visible_faces):
        from core.channel_state import installation_channels
        from core.faces.registry import get_default_registry
        from core.guide import public_id, public_text
        from core.execution.workflows import PREMADES
        registry = get_default_registry()
        faces = [f for f in registry.all_faces() if f.id in visible_faces]
        from core.lane_config import configured_mode, catalog
        from core.backends.local_router import LocalModelRouter
        if configured_mode():
            backends = await catalog(LocalModelRouter())
        else:
            from api.server import backends_catalog, ROUTER_KEY
            from types import SimpleNamespace
            backends = json.loads((await backends_catalog(SimpleNamespace(app={ROUTER_KEY:LocalModelRouter()}))).text)
        models = {b['backend']:b.get('model') for b in backends}
        assigned = {}
        if configured_mode():
            from core.agent_models import view
            assigned = {row['id']:row for row in view(backends,registry)['agents']}
        saved = await self.admission_workflows(auth)
        version = build_version()
        from core.notebook import readable_files
        # A delegated key sees the counts only if it may read the owner's notebook itself.
        may_count = auth.token_type != 'agent' or bool(readable_files(auth.owner, auth.scope))
        from core.execution import pc_link
        entry = pc_link.LIVE.get((auth.lane, auth.owner))
        return {'version':version, 'profile':profile(version),
                **({'contents': await self.contents(auth)} if may_count else {}),
                'agents':[{'id':public_id(f.id), 'default_backend':public_id(f.preferred_backend or 'automatic'),
                'default_model':public_id(assigned.get(f.id, {}).get('effective', {}).get('model') or models.get(f.preferred_backend) or 'configured-default'),
                 **({k:assigned[f.id][k] for k in ('assignment','effective','source','runnable','reason')} if f.id in assigned else {}),
                'pinned_models':{p:public_id(getattr(f,p,{}).get('model')) for p in ('cc_posture','agy_posture','codex_posture','pi_posture') if getattr(f,p,{}).get('model')}} for f in faces],
            'skills':{public_id(f.id):[{**s,'summary':public_text(redact(s['summary']),1000)} for s in registry.list_skills(f.id)] for f in faces},
            'premade_workflows':[{'id':k,'name':v['name']} for k,v in PREMADES.items()],
            'saved_workflows':{'items':[{'id':r['id'],'revision':r['revision'],
                'name':public_text(redact(r.get('definition',{}).get('name',r.get('name','')))),
                'available':r.get('available')} for r in saved['items']], 'next_cursor':saved.get('next_cursor')},
            'pc':{**pc_connection(auth.lane, auth.owner),
                'access':pc_link.line(entry) if entry or pc_link.server_install() else 'Native approval on the PC is required per agent and task. Grants last at most two hours, or thirty minutes in PC Yolo. Stop, task end, mode change, logout or revoke ends access sooner. Reconnecting does not renew it. Pending requests expire after 600 seconds; commands are limited to 600 seconds.'},
            'guide_topics':['models','permissions','workflows','tasks-library-runs','extending-bob'],
            'channels':installation_channels()}

    async def admission_workflows(self, auth):
        from core.workflow_surface import WorkflowSurface
        return await WorkflowSurface(self.admission).command(auth, 'workflows.list', {'contract_version':1,'limit':50})
