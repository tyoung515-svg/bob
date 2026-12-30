"""Channel-only JWT minting and a closed transport surface."""
import asyncio
from datetime import datetime, timedelta, timezone
import uuid

from aiohttp import web
import jwt

from config import config
from core.channel_state import channel_current
from core.permissions import Scope

ALLOWED = frozenset({
    ('GET', '/conversations'), ('POST', '/conversations'),
    ('GET', '/conversations/{conv_id}'), ('GET', '/conversations/{conv_id}/messages'),
    ('GET', '/conversations/{conv_id}/preferences'), ('PATCH', '/conversations/{conv_id}/preferences'),
    ('GET', '/commands'), ('POST', '/commands/run'),
    ('GET', '/conversations/{conv_id}/waking'), ('POST', '/conversations/{conv_id}/waking'),
    ('DELETE', '/conversations/{conv_id}/waking/timers/{timer_id}'),
    ('GET', '/faces'),
    ('GET', '/approvals'), ('GET', '/approvals/{approval_id}'),
    ('GET', '/agent-services/runs'), ('GET', '/agent-services/runs/{run_id}'),
    ('GET', '/agent-services/flags'), ('GET', '/agent-services/flags/{flag_id}'),
    ('GET', '/workflow-runs'), ('GET', '/workflow-runs/{run_id}'),
    ('GET', '/channel/waiting'), ('GET', '/ws/chat'),
})
DECIDE = ('POST', '/approvals/{approval_id}/decide')
PC_DECIDE = ('POST', '/channel/pc-requests/{request_id}/decide')
# Route and core-operation lists are deliberately separate. Neither an open lane
# nor a dynamic /{operation} route can widen this surface.
DECIDE_ROUTES = frozenset({DECIDE,
    ('POST', '/chat/questions/{question_id}/answer'),
    ('POST', '/api/builder/approve'),
    ('POST', '/api/tool-jobs/{job_id}/proposal/decision'),
    ('POST', '/workflow-proposals/{proposal_id}/start'),
    ('POST', '/workflow-runs/{run_id}/pause'), ('POST', '/workflow-runs/{run_id}/stop'),
    ('POST', '/workflow-runs/{run_id}/resume'), ('POST', '/workflow-runs/{run_id}/messages'),
    ('POST', '/workflow-runs/{run_id}/gates/{wait_id}'),
    ('POST', '/agent-services/runs/{run_id}/cancel'),
    ('POST', '/agent-services/runs/{run_id}/resume'),
    ('POST', '/agent-services/runs/{run_id}/messages'),
    ('POST', '/agent-services/flags/{flag_id}/resolve'),
})
READ_ROUTES = frozenset({
    ('GET', '/channel/events'),
    ('GET', '/workflow-proposals'), ('GET', '/workflow-proposals/{proposal_id}'),
    ('GET', '/workflow-runs/{run_id}/events'),
    ('GET', '/workflow-runs/{run_id}/artifacts/{artifact_id}'),
    ('GET', '/api/tool-jobs'), ('GET', '/api/tool-jobs/{job_id}/proposal'),
    ('GET', '/api/tool-jobs/{job_id}/audit'),
    ('POST', '/api/builder/{operation}'),
})
READ_OPERATIONS = frozenset({'workflows.proposals','workflows.proposal','workflows.runs','workflows.run',
    'workflows.events','workflows.artifact','runs.list','runs.get','flags.list','flags.get',
    'jobs.list','jobs.proposal','jobs.audit','builder.approval.get','builder.approvals.get','installation.status'})
WRITE_OPERATIONS = frozenset({'workflows.grant_start','workflows.pause','workflows.stop',
    'workflows.resume','workflows.message','workflows.gate','runs.cancel','runs.resume',
    'flags.resolve','builder.approve','jobs.decide'})
OWNER_OPERATIONS = frozenset({'workflows.grant_start','workflows.resume','workflows.gate',
    'runs.resume','flags.resolve','builder.approve','jobs.decide'})


DOOR_ROUTES = frozenset({
    ('PUT', '/channel/app/door'), ('POST', '/channel/app/pair'), ('GET', '/channel/app/devices'),
})
APP_READ_OPERATIONS = frozenset({"builder.preview", "builder.project.result"})
APP_DECIDE_ROUTES = frozenset({
    ('PATCH', '/projects/{project_id}/board'),
    ('POST', '/projects/{project_id}/merge'),
    ('POST', '/work/undo'),
    ('POST', '/calendar/{id}/run'),
    ('PUT', '/library/{id}/picture'),
    ('POST', '/tasks'),
    ('PATCH', '/tasks/{id}'),
    ('DELETE', '/tasks/{id}'),
    ('POST', '/calendar'),
    ('PATCH', '/calendar/{id}'),
    ('DELETE', '/calendar/{id}'),
    ('POST', '/library'),
    ('PATCH', '/library/{id}'),
    ('DELETE', '/library/{id}'),
    ("POST", "/projects"), ("POST", "/projects/{project_id}"), ("DELETE", "/projects/{project_id}"), ("POST", "/projects/{project_id}/restore"),
    ("POST", "/conversations/{conv_id}/project"),
})
APP_ROUTES = frozenset({
    ('GET', '/tasks'),
    ('GET', '/calendar'),
    ('GET', '/library'),
    ('GET', '/today'),
    ('GET', '/decided'),
    ('GET', '/library/{id}/picture'),
    ("GET", "/conversations/{conv_id}/queued"),
    ("PATCH", "/conversations/{conv_id}/queued/{request_id}"),
    ("DELETE", "/conversations/{conv_id}/queued/{request_id}"),
    ("PUT", "/conversations/{conv_id}/seen"),
    ("GET", "/projects"), ("GET", "/projects/{project_id}"),
    ("GET", "/files/roots"), ("POST", "/files/list"), ("POST", "/files/read"),
    ('GET', '/look'), ('PATCH', '/look'), ('GET', '/look/history'), ('GET', '/look/catalog'),
    ('POST', '/look/undo'), ('POST', '/look/restore'), ('POST', '/look/reset'), ('POST', '/look/save'),
    ('DELETE', '/conversations/{conv_id}'), ('POST', '/conversations/{conv_id}/rename'),
    ('PATCH', '/conversations/{conv_id}'),
})


def is_app(claims):
    return claims.get('token_type') == 'channel' and claims.get('channel_kind') == 'app'


def work_enabled(claims):
    import os
    if is_app(claims) and claims.get('device_role') != 'approve':
        return False
    return claims.get('approvals') == 'decide' and os.environ.get('BOB_OWNER_WORK_APPROVAL') == 'signed_in_user'


def principal(claims):
    return 'channel:' + str(claims['channel_kind']) + ':' + str(claims['sub'])


def origin(claims, account=None):
    return {'kind': claims['channel_kind'], 'principal': principal(claims),
            'account_id_stated': account, 'account_verified_by_gateway': False}


def account(request):
    value = request.headers.get('X-Bob-Channel-Account', '')
    if len(value) > 19 or not value.isascii() or not value.isdecimal() or not 0 < int(value) < 2**63:
        return None
    return value


def check(request, operation=None, *, write=False):
    """Second guard at handlers, including routers mounted without middleware."""
    claims = request.get('user', {})
    if claims.get('token_type') != 'channel':
        return None
    from core.channel_state import channel_current
    if not channel_current(claims):
        return refusal()
    if is_app(claims) and operation in APP_READ_OPERATIONS:
        return None
    if operation is not None and operation not in READ_OPERATIONS | WRITE_OPERATIONS:
        return refusal()
    if operation in WRITE_OPERATIONS:
        write = True
    if write and not work_enabled(claims):
        return refusal('Decide this in the app.' if claims.get('approvals') != 'decide'
                       else 'This lane requires an authenticator; decide this in the app.')
    if write and account(request) is None:
        return refusal('This request has no paired account number; decide this in the app.')
    return None

FRAMES = frozenset({'follow', 'message', 'stop_generation', 'switch_face'})


def create_channel_token(user_id, scope, kind, approvals, generation):
    if kind not in {'telegram', 'discord', 'app'} or approvals not in {'notify', 'decide'} or not generation:
        raise ValueError('invalid channel authority')
    Scope.model_validate(scope)
    from core import credential_state
    credential_state.require_loaded()
    epoch = {}
    if credential_state.enabled():
        snapshot = credential_state.active()
        if snapshot['epoch'] != credential_state.loaded_epoch():
            raise ValueError('credential generation mismatch')
        epoch['service_epoch'] = snapshot.get('revocation_epoch', 0)
    now = datetime.now(timezone.utc)
    return jwt.encode({**epoch, 'sub': user_id, 'iat': now, 'exp': now + timedelta(days=config.PORTAL_TOKEN_DAYS),
        'token_type': 'channel', 'scope': scope, 'jti': uuid.uuid4().hex,
        'channel_kind': kind, 'approvals': approvals, 'channel_generation': generation},
        config.JWT_SECRET, algorithm='HS256')


def allowed(claims, method, canonical):
    if is_app(claims):
        if (method, canonical) in APP_DECIDE_ROUTES:
            return claims.get("device_role") == "approve"
        if (method, canonical) in DOOR_ROUTES | APP_ROUTES:
            return True
        if (method, canonical) == PC_DECIDE and claims.get('device_role') != 'approve':
            return False
    return ((method, canonical) in ALLOWED | READ_ROUTES
            or ((method, canonical) == PC_DECIDE and claims.get('approvals') == 'decide')
            or ((method, canonical) in DECIDE_ROUTES and work_enabled(claims)))


def refusal(detail=None):
    return web.json_response({'error': {'code': 'channel_not_allowed',
        'detail': detail or 'This action is not available from this channel.'}}, status=403)


async def audit(request, operation, args):
    if request.get('user', {}).get('token_type') != 'channel':
        return None
    from db import _sqlite_connection
    import json, time
    identifier = uuid.uuid4().hex
    resource = {k:v for k,v in args.items() if k.endswith('_id') or k in
        {'decision','answer','expected_revision','proposal_revision','request_key'}}
    async with _sqlite_connection() as db:
        await db.execute('INSERT INTO channel_decisions VALUES (?,?,?,0,?,?,?,?)',
            (identifier,principal(request['user']),account(request),operation,json.dumps(resource),time.time(),'submitted'))
        await db.commit()
    return identifier


async def audit_result(identifier, outcome):
    if identifier:
        from db import _sqlite_connection
        async with _sqlite_connection() as db:
            await db.execute('UPDATE channel_decisions SET outcome=? WHERE id=?',(str(outcome),identifier))
            await db.commit()


def watch(ws, claims):
    """Revoke idle sockets and active streams without restarting any lane service."""
    ws._channel_claims = claims
    async def monitor():
        from core import credential_state
        try:
            while not ws.closed:
                current = channel_current(claims)
                if credential_state.enabled():
                    current = current and claims.get('service_epoch', 0) == credential_state.active().get('revocation_epoch', 0)
                if not current:
                    await ws.close(code=4401, message=b'channel_revoked')
                    return
                await asyncio.sleep(.2)
        except Exception:
            await ws.close(code=4401, message=b'channel_revoked')
    task = asyncio.create_task(monitor())
    # aiohttp closes the socket on disconnect; the next monitor iteration exits.
    ws._channel_watch = task
