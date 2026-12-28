"""Signed-in owner preference operations; no credential helper or approval card."""
from aiohttp import web
from core.agent_models import OPERATIONS, SENTENCES, public_error
from core.execution.models import ExecutionError

router = web.RouteTableDef()


def capabilities():
    from core.execution.owner import unavailable_reason
    from core.lane_config import configured_mode
    reason = unavailable_reason() or (None if configured_mode() else 'configured_lane_required')
    return {op: {'version':1,'contract_versions':[1], 'implemented':True, 'available':reason is None,
        'reason':reason,'owner_context_required':True,'owner_session_required':False,
        'request_key_required':op != 'agents.models.get'} for op in sorted(OPERATIONS)}


async def command(request, operation):
    from auth import decode_access_token, lane_from_scope
    from core.execution.owner import owner_mapping
    from routers.execution import proxy
    try:
        header = request.headers.get('Authorization','')
        claims = decode_access_token(header[7:]) if header.startswith('Bearer ') else None
        if (not claims or claims.get('token_type','human') not in {'human','portal'}
                or not owner_mapping(claims.get('sub')) or lane_from_scope(claims.get('scope'))
                or claims.get('session_kind') or claims.get('audience')):
            raise ExecutionError('owner_required',403,SENTENCES['owner_required'])
        request['user'] = claims
        if request.query:
            raise ExecutionError('invalid_args',422,SENTENCES['invalid_args'])
        args = {} if operation == 'get' else await request.json()
        response = await proxy(request, 'agents.models.' + operation, args)
        if response.status >= 400:
            import json
            try:
                error = json.loads(response.text).get('error') or {}
                if not isinstance(error,dict):
                    error = {}
            except (ValueError,TypeError):
                error = {}
            raise ExecutionError(error.get('code','agent_models_unavailable'),response.status,error.get('detail'))
        return response
    except ExecutionError as exc:
        status, result = public_error(exc)
        return web.json_response(result,status=status)
    except (ValueError,TypeError):
        return web.json_response({'error':{'code':'invalid_args','detail':SENTENCES['invalid_args']}},status=422)


@router.get('/agents/models')
async def get(request):
    return await command(request,'get')


@router.post('/agents/models/set')
async def set_model(request):
    return await command(request,'set')


@router.post('/agents/models/clear')
async def clear(request):
    return await command(request,'clear')
