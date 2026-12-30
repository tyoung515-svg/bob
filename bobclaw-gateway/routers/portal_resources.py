"""Portal-only owner reads. Domain code runs in-process where the gateway may open the files.

The gateway derives owner/lane from deployment configuration and passes verified
scope to the core library, which re-evaluates scope for each resource on every
request. On an installed server project folders are open to core alone, so those
reads go through the signed envelope of routers/execution.py and are judged there.
"""
import asyncio
import json
import os
from pathlib import Path
import re

from aiohttp import web

from app_state import POSTGRES_POOL_KEY
from core.paths import family_root, memory_sqlite_path
from core.permissions import Scope
from core.portal_resources import (ResourceError, Snapshots, integer, owned_memory,
                                   project_folders, scope_allows, KINDS)

router = web.RouteTableDef()
SNAPSHOTS = web.AppKey('portal_read_snapshots', Snapshots)


def setup(app):
    app[SNAPSHOTS] = Snapshots()


def authority(request):
    claims = request.get('user', {})
    owner = os.environ.get('BOB_DEFAULT_OWNER', '')
    lane = os.environ.get('BOB_LANE_ROOT', '')
    from channel_auth import is_app
    from .look import is_look_owner
    phone = is_app(claims) and is_look_owner(claims) and request.path.startswith(('/files/', '/projects/'))
    if ((claims.get('token_type') != 'portal' and not phone) or claims.get('sub') != owner
            or not re.fullmatch(r'[a-z][a-z0-9-]{0,31}', owner) or owner == 'shared'):
        raise ResourceError('scope_denied', 403)
    if not lane or not Path(lane).is_absolute():
        raise ResourceError('lane_unavailable', 503)
    try:
        scope = Scope.model_validate(claims.get('scope')).model_dump()
    except Exception:
        raise ResourceError('scope_denied', 403) from None
    # Both resource selection and cursor binding use the configured lane.
    return owner, Path(lane), scope


async def arguments(request, fields):
    try:
        value = await request.json()
        if not isinstance(value, dict) or set(value) - set(fields):
            raise ValueError()
        return value
    except (ValueError, TypeError):
        raise ResourceError('invalid_args') from None


def binding(owner, lane, scope, operation, args):
    return json.dumps([owner, str(lane), scope, operation, args], sort_keys=True)


def endpoint(fn):
    async def handle(request):
        try:
            return web.json_response(await fn(request))
        except ResourceError as exc:
            return web.json_response({'error': {'code': exc.code, 'detail': exc.code}}, status=exc.status)
    return handle


@router.post('/agent-memory/list')
@endpoint
async def memory_list(request):
    owner, lane, scope = authority(request)
    if family_root() is None:
        raise web.HTTPServiceUnavailable(text='Personal memory is unavailable: set BOB_FAMILY_ROOT.')
    if not scope_allows(scope, family_root() / owner / 'MEMORY.md'):
        raise ResourceError('scope_denied', 403)
    args = await arguments(request, ('limit', 'cursor', 'kind'))
    limit = integer(args.get('limit'), 50, 50, 1)
    kind = args.get('kind')
    if kind is not None and (not isinstance(kind, str) or kind not in KINDS):
        raise ResourceError('invalid_args')
    key = binding(owner, lane, scope, 'memory.list', kind)
    rows = coverage = None
    if args.get('cursor') is None:
        rows, coverage = await asyncio.to_thread(owned_memory, family_root(), memory_sqlite_path(), owner, scope)
        if kind:
            rows = [r for r in rows if r['kind'] == kind]
        coverage = dict(coverage, filter_kind=kind, matched_records=len(rows))
        rows = [{k: v for k, v in row.items() if k != 'content'} |
                {'excerpt': row['content'][:600], 'truncated': len(row['content']) > 600} for row in rows]
    # Scope/policy is re-evaluated in the binding; a changed token cannot resume.
    return request.app[SNAPSHOTS].page(key, rows, coverage, args.get('cursor'), limit)


async def folders(request, operation, args):
    owner, lane, scope = authority(request)
    try:
        return await project_folders(request.app.get(POSTGRES_POOL_KEY), lane, owner, scope, operation, args)
    except ResourceError as exc:
        if exc.code != 'permission_denied':
            raise
    # Where every service has its own user, only core may open these folders. It checks owner and scope again.
    from .execution import proxy
    response = await proxy(request, operation, args)
    result = json.loads(response.body)
    if response.status != 200:
        raise ResourceError(result['error']['code'], response.status)
    return result


@router.get('/files/roots')
@endpoint
async def files_roots(request):
    return await folders(request, 'files.roots', {})


@router.post('/files/list')
@endpoint
async def files_list(request):
    owner, lane, scope = authority(request)
    args = await arguments(request, ('attachment_id', 'path', 'cursor'))
    cursor, place = args.pop('cursor', None), [args.get('attachment_id'), args.get('path', '')]
    # Re-open/recheck the registered root even when continuing a directory snapshot.
    entries = (await folders(request, 'files.list', args))['items']
    page = request.app[SNAPSHOTS].page(binding(owner, lane, scope, 'files.list', place), entries, {}, cursor, 100)
    return {k: page[k] for k in ('items', 'next_cursor')}


@router.post('/files/read')
@endpoint
async def files_read(request):
    authority(request)
    return await folders(request, 'files.read', await arguments(request, ('attachment_id', 'path', 'offset', 'max_bytes')))
