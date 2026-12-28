"""Conversation-only model and effort preferences for phone and portal chat."""
import asyncio
from dataclasses import dataclass
from uuid import UUID

from aiohttp import web

from app_state import get_conversation_session
from channel_auth import check
from core.lane_config import normalize_backend
from core.context.windows import LOCAL_BACKENDS, is_cloud_backend
from core.model_choices import effort_choices, provider_label, validate_pin, with_choices
from .conversations import _get_pool, _get_user_id, require_unowned
from .models import _proxy_json


def error(code, detail, status=400):
    return web.json_response({'error': {'code': code, 'detail': detail}}, status=status)


@dataclass
class PreferenceError(Exception):
    code: str
    detail: str
    status: int = 400


def plain_reason(reason):
    if not reason:
        return None
    low = reason.lower()
    if "entitlement_lapsed" in low:
        return "This subscription has ended."
    if "sign in to claude" in low:
        return "Sign in to Claude again."
    if "sign in" in low:
        return "Sign in again on the PC."
    if "no model is running" in low:
        return "No model is running on your PC. Start one in the Local tab."
    if "sign-in expired" in low:
        return reason.split(": ")[-1].rstrip(".") + "."
    if "subscription" in low and any(word in low for word in ("ended", "expired", "lapsed")):
        return "This subscription has ended."
    if "no model" in reason or "no default" in reason:
        return "No model is set up."
    return "This model is unavailable right now."


def model_options(rows):
    options = []
    for row in rows:
        if not row.get('backend'):
            continue
        row = with_choices(row)
        reason = row.get('reason') or row.get('unavailable_reason') or 'provider unavailable'
        if row.get('available'):
            if not row.get('model'):
                reason = 'the server reported no model string'
            elif not any(choice.get('default') and choice.get('model') for choice in row['choices']):
                reason = 'no default model offered'
            else:
                reason = None
        for choice in row['choices']:
            if not isinstance(choice.get('model'), str) or not choice['model'].strip():
                continue
            options.append({
                'backend': row['backend'], 'model': choice['model'],
                'label': provider_label(row) + ' / ' + (choice.get('label') or choice['model']),
                'available': reason is None, 'reason': plain_reason(reason),
                'name': choice.get('label') or choice['model'],
                'where': 'home' if row['backend'] in LOCAL_BACKENDS else
                         'online' if is_cloud_backend(row['backend']) else None,
            })
    return options


def effective_model(agent, rows, backend, model, lane_default=None):
    if backend or model:
        if not backend:
            backend = lane_default or (agent.get('effective') or {}).get('backend') or agent.get('resolved_backend')
        source = 'conversation'
    else:
        value = agent.get('effective') or {}
        backend = value.get('backend') or agent.get('resolved_backend')
        model = value.get('model')
        source = agent.get('source') or 'default'
    backend = normalize_backend(backend) if backend else None
    row = next((item for item in rows if item.get('backend') == backend), {})
    model = model or row.get('model')
    option = next((v for v in model_options([row]) if v['model'] == model), None)
    label = option['label'] if option else ' / '.join(filter(None, (backend, model))) or 'No model set up'
    reason = None
    if source == 'agent' and agent.get('runnable') is False:
        reason = agent.get('reason')
    if backend and not reason:
        try:
            validate_pin(rows, backend, model)
        except ValueError as exc:
            reason = str(exc)
    return {'backend': backend, 'model': model, 'source': source, 'label': label, 'reason': plain_reason(reason),
            'name': option['name'] if option else model or label}


async def preferences(request):
    denied = check(request)
    if denied is not None:
        return denied
    try:
        identifier = str(UUID(request.match_info['conv_id']))
    except ValueError:
        raise web.HTTPNotFound() from None
    if set(request.query) - {'face_id'} or len(request.query.getall('face_id', [])) > 1:
        return error('invalid_preferences', 'Only the agent may be specified.')
    change = None
    if request.method == 'PATCH':
        try:
            change = await request.json()
        except (ValueError, TypeError):
            pass
        if not isinstance(change, dict) or set(change) not in ({'model'}, {'effort'}):
            return error('invalid_preferences', 'Choose a model or an effort for this conversation.')
    try:
        value = await conversation_preferences(request, identifier, change, face_id=request.query.get('face_id'))
    except PreferenceError as exc:
        return error(exc.code, exc.detail, exc.status)
    return web.json_response(value)


async def conversation_preferences(request, identifier, change=None, *, face_id=None):
    pool, user_id = _get_pool(request), _get_user_id(request)
    row = await pool.fetchrow(
        'SELECT face_id, backend_preference, model_preference, effort_backend, effort_preference '
        'FROM conversations WHERE id=$1 AND user_id=$2 AND NOT is_archived',
        identifier, user_id)
    if row is None:
        raise web.HTTPNotFound()
    face = face_id or row['face_id'] or 'assistant'
    rows, routing = await asyncio.gather(_proxy_json('GET', '/api/models/available'),
                                         _proxy_json('GET', '/api/routing-view?include_lane_default=1'))
    agent = next((item for item in routing['faces'] if item['id'] == face), None)
    if agent is None:
        raise PreferenceError('invalid_preferences', 'That agent is no longer available.')
    backend, model = row['backend_preference'], row['model_preference']
    effort_backend, effort = row['effort_backend'], row['effort_preference']
    lane_default = routing.get('lane_default_backend')
    effective = effective_model(agent, rows, backend, model, lane_default)
    options = model_options(rows)

    def current_levels():
        provider = next((item for item in rows if item.get('backend') == effective['backend']), None)
        return effort_choices(effective['backend'], effective['model'], row=provider)

    def result():
        levels = current_levels()
        return {'face_id': face, 'effective': effective, 'choices': options,
                'automatic': effective_model(agent, rows, None, None, lane_default),
                'effort': {'choices': levels,
                           'value': effort if effort_backend == effective['backend'] and effort in levels else None}}

    if change is not None:
        # A change made while a turn is running is allowed, as it always was: it applies to the next turn.
        await require_unowned(pool, user_id, identifier)
        body = change(result()) if callable(change) else change
        session = get_conversation_session(request.app, user_id, identifier) if 'model' in body else None
        if 'model' in body:
            choice = body['model']
            if choice is None:
                backend = model = None
            elif (isinstance(choice, dict) and set(choice) == {'backend', 'model'}
                    and all(isinstance(v, str) and 0 < len(v) <= 200 for v in choice.values())):
                backend, model = normalize_backend(choice['backend']), choice['model']
                try:
                    offered = validate_pin(rows, backend, model)
                    candidates = model_options([offered])
                    option = next((item for item in candidates if item['model'] == model), None)
                    if option is None:
                        raise ValueError('Choose a named model from the current catalog.')
                    if not option['available']:
                        raise ValueError(option['reason'])
                except ValueError as exc:
                    raise PreferenceError('invalid_pin', plain_reason(str(exc))) from None
            else:
                raise PreferenceError('invalid_pin', 'Choose a provider and model from the current catalog.')
            effective = effective_model(agent, rows, backend, model, lane_default)
        else:
            levels = current_levels()
            if not levels:
                raise PreferenceError('invalid_effort', 'This model has no reasoning effort setting.')
            effort = body['effort']
            if effort is not None and effort not in levels:
                raise PreferenceError('invalid_effort', 'Choose default or one of: ' + ', '.join(levels) + '.')
            effort_backend = effective['backend'] if effort else None
        value = result()
        changed = await pool.fetchrow(
            'UPDATE conversations SET backend_preference=$3, model_preference=$4, '
            'effort_backend=$5, effort_preference=$6, updated_at=NOW() '
            'WHERE id=$1 AND user_id=$2 AND NOT is_archived '
            'AND backend_preference IS NOT DISTINCT FROM $7 AND model_preference IS NOT DISTINCT FROM $8 '
            'AND effort_backend IS NOT DISTINCT FROM $9 AND effort_preference IS NOT DISTINCT FROM $10 '
            'AND face_id IS NOT DISTINCT FROM $11 RETURNING id',
            identifier, user_id, backend, model, effort_backend, effort,
            row['backend_preference'], row['model_preference'], row['effort_backend'], row['effort_preference'],
            row['face_id'])
        if changed is None:
            raise PreferenceError('preferences_changed', 'These preferences changed. Open the menu and try again.', 409)
        if session is not None:
            session.update(backend=backend, model=model)
        from .chat_work import changed as notify
        await notify(request, identifier, "Chat model changed")
        return value
    return result()
