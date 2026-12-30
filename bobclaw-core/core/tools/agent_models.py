"""Assistant-only preferences, using the existing signed chat context."""
import time
from aiohttp import web
from langchain_core.tools import tool
from pydantic import BaseModel, ConfigDict, StrictBool, StrictInt, StrictStr
from core.agent_models import SENTENCES, refuse
from core.execution.models import Authority, ExecutionError, only

router = web.RouteTableDef()


class ReadArgs(BaseModel):
    model_config = ConfigDict(extra='forbid')
    refresh: StrictBool = False


class ClearArgs(BaseModel):
    model_config = ConfigDict(extra='forbid')
    agent_id: StrictStr
    expected_revision: StrictInt
    request_key: StrictStr


class SetArgs(ClearArgs):
    backend: StrictStr
    model: StrictStr


async def call(operation, args):
    import aiohttp
    from core.config import config
    from core.tools.workflow_context import current
    from core.execution.workflow_context import current as stage
    bound = current.get()
    if stage.get() is not None or not bound or bound[0]['face_id'] != 'assistant' or bound[0]['exp'] <= time.time():
        return {'error': {'code':'owner_required', 'detail':SENTENCES['owner_required']}}
    value, proof = bound
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=70)) as session:
            async with session.post(f'http://127.0.0.1:{config.PORT}/api/chat-agent-models/{operation}',
                    json={'context':value, 'vouch':proof, 'args':args}) as response:
                return await response.json()
    except (aiohttp.ClientError, TimeoutError, ValueError):
        return {'error':{'code':'agent_models_outcome_unknown', 'detail':'Read the agents’ models or replay the exact request key and arguments to check whether the change was recorded.'}}


@tool(args_schema=ReadArgs)
async def agents_models(refresh: bool = False) -> dict:
    """Agents' models, choices, revision; age and news of model lists. refresh rereads."""
    return await call('get', {'refresh': True} if refresh else {})


@tool(args_schema=SetArgs)
async def agent_model_set(agent_id: str, backend: str, model: str, expected_revision: int, request_key: str) -> dict:
    """When the owner asks, assign an agent a runnable provider/model. Read agents_models first. Use a unique request key."""
    return await call('set', dict(agent_id=agent_id,backend=backend,model=model,expected_revision=expected_revision,request_key=request_key))


@tool(args_schema=ClearArgs)
async def agent_model_clear(agent_id: str, expected_revision: int, request_key: str) -> dict:
    """When the owner asks, clear an agent's assignment: it uses the lane default. Conversation choices still win."""
    return await call('clear', dict(agent_id=agent_id,expected_revision=expected_revision,request_key=request_key))


@router.post('/api/chat-agent-models/{operation}')
async def command(request):
    from core.config import config
    from core.tools.workflow_context import valid
    from core.execution.api import SERVICE_KEY, lane_id, policy_epoch, check_resources
    from core.execution.owner import owner_mapping, check_epoch
    from core.agent_models import change, read
    from core.faces.registry import get_registry
    from core.lane_config import catalog
    from api.server import ROUTER_KEY
    try:
        body = await request.json()
        only(body, {'context','vouch','args'})
        value = body.get('context') or {}
        authority = value.get('authority', {})
        if value.get('face_id') != 'assistant' or not valid(value,body.get('vouch'),config.BOBCLAW_SECRET,
                owner=authority.get('owner'),conversation=value.get('conversation_id'),face=value.get('face_id')):
            refuse('owner_required',403)
        auth = Authority(**authority)
        if (not owner_mapping(auth.owner) or auth.token_type not in {'human','portal'}
                or auth.lane != lane_id() or auth.policy_epoch != policy_epoch(config.BOBCLAW_SECRET)):
            refuse('owner_required',403)
        await check_epoch(auth)
        service = request.app.get(SERVICE_KEY)
        if service is None:
            refuse('agent_models_unavailable',503)
        await check_resources(service.store.pool,auth,{'conversation_id':value['conversation_id']})
        operation = request.match_info['operation']
        args = body.get('args')
        if operation == 'get' and args == {'refresh': True}:
            from core.model_lists import refresh
            args = {}
            await refresh()
        choices = await catalog(request.app[ROUTER_KEY])
        if operation == 'get' and args == {}:
            result = read(choices,get_registry())
        elif operation in {'set','clear'}:
            result = change(operation,args,{'kind':'assistant_chat','owner':auth.owner,
                'agent_id':'assistant','conversation_id':value['conversation_id']},choices,get_registry())
        else:
            refuse('invalid_args')
        return web.json_response(result)
    except ExecutionError as exc:
        from core.agent_models import public_error
        status, result = public_error(exc)
        return web.json_response(result,status=status)
    except (ValueError,TypeError,KeyError):
        return web.json_response({'error':{'code':'invalid_args','detail':SENTENCES['invalid_args']}},status=422)
    except Exception:
        return web.json_response({'error':{'code':'agent_models_unavailable','detail':SENTENCES['agent_models_unavailable']}},status=503)


MODEL_TOOLS = [agents_models, agent_model_set, agent_model_clear]
