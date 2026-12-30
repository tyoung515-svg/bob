"""Owner-facing slash command routes."""
import json
import logging
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from uuid import UUID

from aiohttp import web

from channel_auth import check
from routers import conversations, execution, faces
from routers.conversation_preferences import PreferenceError, conversation_preferences

# Both phone transports run from this sibling package in the source tree and
# in the packaged installation. The catalog has no transport dependencies.
sys.path.append(str(Path(__file__).resolve().parents[1] / 'bobclaw-telegram'))
from bobclaw_telegram.command_catalog import BY_NAME, CATALOG, help_text
from bobclaw_telegram.preference_text import (
    CardChoice, EFFORT_UNSUPPORTED, agent_name, effort_choice, effort_summary,
    model_choice, model_pin, model_summary,
)

logger = logging.getLogger(__name__)
router = web.RouteTableDef()
SESSION_MENUS = web.AppKey('command_session_menus', dict)
SESSION_MENU_SECONDS = 600
SURFACES = ('app', 'phone')
UNKNOWN = 'Unknown command. /help lists them.'
FAILED = 'That command failed; nothing changed.'
NO_CONVERSATION = 'No conversation yet — send me a message first.'
TURN_RUNNING = 'A turn is running. Try again after it finishes.'


def reply(text, *, choices=(), action=None, handled=True):
    return web.json_response(dict(handled=handled, reply=text, choices=list(choices), action=action))


def pick(label, command):
    return dict(label=label, command=command)


def usage(command, detail=None):
    return reply(f'{detail}\nUse {command.usage}.' if detail else f'Use {command.usage}.')


def help_command(surface, selection):
    if not selection:
        return reply(help_text(surface))
    command = BY_NAME.get(selection.lstrip('/!').casefold())
    if command is None or command.route(surface) is None:
        return usage(BY_NAME['help'], UNKNOWN)
    return reply(f'{command.usage_for(surface)} — {command.description}')


async def preference_command(request, identifier, command, selection):
    name = command.name

    def change(value):
        if name == 'model':
            model = None if selection.casefold() == 'default' else model_pin(model_choice(value['choices'], selection))
            return {'model': model}
        levels = value['effort']['choices']
        if not levels:
            raise CardChoice(EFFORT_UNSUPPORTED)
        return {'effort': effort_choice(levels, selection)}

    try:
        value = await conversation_preferences(request, identifier, change if selection else None)
    except CardChoice as exc:
        return usage(command, str(exc))
    except PreferenceError as exc:
        return usage(command, exc.detail) if exc.status == 400 else reply(exc.detail)

    if name == 'effort':
        levels = value['effort']['choices']
        if not levels:
            return reply(EFFORT_UNSUPPORTED)
        choices = [pick(level, f'/effort {level}') for level in levels]
        summary = effort_summary(value)
    else:
        choices = [pick(option['label'], f"/model {option['backend']}/{option['model']}")
                   for option in value['choices'] if option['available']]
        summary = model_summary(value)
    return reply(summary, choices=[] if selection else [*choices, pick('Default', f'/{name} default')])


async def agent_command(conversation, selection):
    roster = await faces._proxy_json('GET', '/api/faces')
    agents = {'assistant': 'Assistant'}
    agents.update({item['id']: item.get('name') or agent_name(item['id']) for item in roster})
    if selection:
        identifier = selection.casefold()
        identifier = 'assistant' if identifier == 'default' else identifier
        if identifier not in agents:
            return usage(BY_NAME['agent'], 'That agent is not installed.')
        return reply(f'A new conversation will start with {agents[identifier]}.',
                     action={'type': 'new_conversation', 'agent': identifier})
    current = (conversation['face_id'] if conversation else None) or 'assistant'
    summary = (f'Current agent: {agents.get(current, agent_name(current))}.' if conversation
               else 'No conversation is open.')
    available = ', '.join(agents.values())
    return reply(f'{summary} Available agents: {available}.',
                 choices=[pick(label, f'/agent {identifier}') for identifier, label in agents.items()])


async def title_command(pool, owner, conversation, selection):
    if not selection:
        return reply(f"The title is “{conversation['title']}”.")
    try:
        updated = await conversations.set_conversation_title(pool, owner, conversation['id'], selection)
    except ValueError as exc:
        return usage(BY_NAME['title'], str(exc))
    return reply(f"The title is now “{updated['title']}”.")


async def usage_command(pool, conversation):
    # Only final assistant messages carry a whole turn's token counts. A
    # pre-question segment may carry the same observation as the final reply.
    totals = await pool.fetchrow(
        """WITH counts AS (
             SELECT role, metadata,
                    CASE WHEN jsonb_typeof(metadata->'model_usage'->'input_tokens')='number'
                              AND metadata->'model_usage'->'available' IS DISTINCT FROM 'false'::jsonb
                         THEN (metadata->'model_usage'->>'input_tokens')::numeric
                         WHEN jsonb_typeof(metadata->'tokens_in')='number'
                         THEN NULLIF((metadata->>'tokens_in')::numeric, 0) END AS tokens_in,
                    CASE WHEN jsonb_typeof(metadata->'model_usage'->'output_tokens')='number'
                              AND metadata->'model_usage'->'available' IS DISTINCT FROM 'false'::jsonb
                         THEN (metadata->'model_usage'->>'output_tokens')::numeric
                         WHEN jsonb_typeof(metadata->'tokens_out')='number'
                         THEN NULLIF((metadata->>'tokens_out')::numeric, 0) END AS tokens_out
               FROM messages WHERE conversation_id=$1
                AND metadata->>'kind' IS DISTINCT FROM 'pre_question'
           )
           SELECT count(*) FILTER (WHERE role='user' OR
                       (role='assistant' AND metadata->>'turn_origin'='wake')) AS turns,
                  sum(tokens_in) FILTER (WHERE role='assistant' AND tokens_in >= 0) AS tokens_in,
                  sum(tokens_out) FILTER (WHERE role='assistant' AND tokens_out >= 0) AS tokens_out
           FROM counts""", conversation['id'],
    )
    turns = totals['turns']
    text = f'This conversation has {turns} recorded turn' + ('.' if turns == 1 else 's.')
    counts = [f'{int(totals[key]):,} tokens {direction}' for key, direction in
              (('tokens_in', 'in'), ('tokens_out', 'out')) if totals[key] is not None]
    if counts:
        return reply(f"{text} The backend reported {' and '.join(counts)}.")
    return reply(f'{text} Bob does not keep token counts for this conversation yet.')


async def pc_command(request, pool, owner, conversation, selection, surface):
    import time

    import channel_auth
    from core.execution import pc_modes
    from core.execution.api import lane_id
    from core.execution.models import ExecutionError
    from core.execution.owner import current_epoch, owner_mapping

    claims = request['user']
    is_phone = claims.get('token_type') == 'channel'
    identifier = str(conversation['id'])
    lane = lane_id()
    if not owner_mapping(owner):
        return reply('PC access is unavailable for this account.')
    if is_phone != (surface == 'phone'):
        return reply('Open PC access in the PC app or from a paired phone.')
    origin = None
    if is_phone:
        origin = pc_modes.phone_origin(claims, channel_auth.account(request))
        if origin is None:
            return reply('A paired decide link is required. Set PC access in the PC app.')
        if not await pc_modes.followed(pool, owner, identifier, origin):
            return reply('Open this conversation on the phone first.')
    epoch = await current_epoch(lane, owner)
    from core.execution import pc_link
    entry = await pc_link.stored(pool, lane, owner)
    if not is_phone and selection and selection.split()[0].casefold() not in ('ask', 'approve', 'auto', 'yolo', 'off', 'on'):
        return reply('Use /pc, or /pc ask, auto, yolo, off or on.')
    if entry and (not selection or not is_phone):
        link, problem = entry['link'], pc_link.refusal(entry, epoch)
        text = (pc_link.OWNER_HEARS[problem[1]] if problem else
                f"Your agents can work on {link['name']}. Mode {pc_link.MODES[link['mode']]}. Start folder: {link['start_folder']}.")
        if selection:
            # The PC app acts on these words itself; here they arrive only when it could not.
            text += ' Nothing was changed. Use "On this PC" beside the message box, or Settings, This PC.'
        action = None if is_phone else {'type': 'open_pc_access'}
        choices = ([pick(label, f'/pc {key}') for key, label in (('ask', 'Ask'), ('auto', 'Auto'), ('yolo', 'Yolo'), ('off', 'Pause'))]
                   if is_phone and (not problem or link['paused_by']) else None)
        return reply(text, action=action, **({'choices': choices} if choices else {}))
    if not entry and not is_phone and pc_link.server_install():
        return reply(pc_link.OWNER_HEARS[pc_link.NEVER], action={'type': 'open_pc_access'})
    if not selection or not is_phone:
        native, local = await pc_modes.status(pool, lane, owner, epoch, identifier)
        facts = await execution.proxy(request, 'installation.status', {})
        connected = (facts.status == 200 and json.loads(facts.body)['pc']['connected']) or native is not None
        action = None if is_phone else {'type': 'open_pc_access'}
        grant = local.get('grant')
        if grant and grant.get('origin_id') and not await pc_modes.grant_origin_live(pool, lane, owner, epoch, grant['origin_id']):
            grant = None
        remaining = max(0, int(grant['until'] - time.time())) if grant else 0
        mode = grant['mode'].title() if remaining else 'Off'
        root = (grant['folder'] if remaining else local.get('last_folder')) or 'None'
        window = 'connected' if connected else 'disconnected'
        if native is None:
            return reply(f'PC mode: unknown. Folder: {root}. Time left: unknown. Windows app: {window}.', action=action)
        return reply(f'PC mode: {mode}. Folder: {root}. Time left: {remaining // 60}m {remaining % 60}s. '
                     f'Windows app: {window}.', action=action)

    parts = selection.split(None, 1)
    mode = parts[0].casefold()
    mode = 'approve' if mode == 'ask' else mode
    folder = parts[1] if len(parts) == 2 else None
    if folder and len(folder) > 1 and folder[0] == folder[-1] == '"':
        folder = folder[1:-1]
    is_confirmation = mode in ('confirm', 'cancel')
    if ((mode not in pc_modes.MODES and not is_confirmation)
            or (is_confirmation and not folder) or (mode == 'off' and folder is not None)):
        return reply('Use /pc, or /pc ask, auto, yolo or off.' if entry else 'Use /pc, /pc approve|auto|yolo [folder], or /pc off.')
    journal = await channel_auth.audit(request, 'pc.mode', {'conversation_id': identifier, 'decision': mode})
    try:
        result = await pc_modes.record(pool, lane, owner, epoch, identifier, origin, mode,
                                       None if is_confirmation else folder,
                                       confirmation=folder if is_confirmation else None)
    except ExecutionError as exc:
        await channel_auth.audit_result(journal, exc.code)
        messages = {
            'pc_folder_required': 'A task folder is needed. Use /pc approve|auto|yolo <Windows folder>.',
            'pc_never_connected': pc_link.OWNER_HEARS[pc_link.NEVER],
            'pc_access_off': pc_link.OWNER_HEARS[pc_link.OFF],
            'pc_app_closed': 'Your PC app is closed. Open Bob on the PC first.',
            'pc_app_disconnected': 'The PC app is disconnected or cannot receive PC mode decisions.',
            'pc_phone_switch_off': 'Phone approvals are turned off on this PC.',
            'pc_confirmation_unavailable': 'That PC Yolo confirmation expired or is no longer available.',
            'pc_phone_decide_required': 'A paired decide link is required. Set PC access in the PC app.',
            'pc_phone_conversation_unavailable': 'Open this conversation on the phone first.',
            'pc_mode_pending': 'The PC app is still picking up the previous choice. Try again shortly.',
        }
        return reply(messages.get(exc.code, 'The PC task changed. Send /pc and try again.'))
    await channel_auth.audit_result(journal, result['status'])
    if result['status'] == 'confirm':
        key = result['id']
        if entry:
            return reply(f"With Yolo your agents do anything on {entry['link']['name']} without asking, also outside the allowed "
                         'folders, until you switch it off or the PC app closes. Wiping disks, deleting backups, boot settings, '
                         'shutting down and stores of keys and passwords still ask at the PC. Bob reads commands as text; it cannot '
                         f'see everything a script does. Type /pc confirm {key} or /pc cancel {key} within 90 seconds.',
                         choices=[pick('Confirm', f'/pc confirm {key}'), pick('Cancel', f'/pc cancel {key}')])
        return reply(f"PC Yolo can automatically run commands and act on files in {result['folder']} for "
                     '30 minutes. Protected actions still ask on Windows. Confirm or cancel within 90 seconds. '
                     f'Type /pc confirm {key} or /pc cancel {key}.',
                     choices=[pick('Confirm', f'/pc confirm {key}'), pick('Cancel', f'/pc cancel {key}')])
    if result['status'] == 'cancelled':
        return reply('PC Yolo cancelled.')
    label = 'Yolo' if is_confirmation else mode.title()
    if entry:
        return reply('Work on the PC is paused. Send /pc ask to go on.' if mode == 'off' else
                     f"{'Ask' if mode == 'approve' else label} is sent to the PC app. Send /pc to see what is active.")
    return reply(f'PC {label} recorded. The Windows app will check and apply it. Send /pc to see the active mode.')


async def installation_command(request, command):
    # The heartbeat is in the core process that receives native broker polls.
    response = await execution.proxy(request, 'installation.status', {})
    if response.status != 200:
        raise RuntimeError(f'Installation status returned HTTP {response.status}')
    facts = json.loads(response.body)
    install = facts['profile']
    windows = 'The Windows app is ' + ('connected.' if facts['pc']['connected'] else 'disconnected.')
    if command == 'version':
        kind = 'PC' if install['kind'] == 'pc' else 'server'
        return reply(f"Bob build {install['build_id']} is running on this {kind}, {install['host']}. {windows}")
    lines = []
    for kind, link in facts['channels'].items():
        enrollment = 'is enrolled' if link['enrolled'] else 'is not enrolled'
        count = link['paired_count']
        accounts = '1 account is paired.' if count == 1 else f'{count} accounts are paired.'
        authority = {'decide': 'This link can decide.', 'notify': 'This link is told only.'}
        mode = authority.get(link['approvals'], 'No approvals mode is set.')
        lines.append(f'{kind.title()} {enrollment}. {accounts} {mode}')
    return reply('\n'.join([*lines, windows]))


def age(updated):
    seconds = max(0, int((datetime.now(timezone.utc) - updated).total_seconds()))
    for unit, duration in (('day', 86400), ('hour', 3600), ('minute', 60)):
        if seconds >= duration:
            value = seconds // duration
            return f'{value} {unit}' + ('s ago' if value != 1 else ' ago')
    return 'just now'


async def sessions_command(request, owner, surface, selection):
    pool = conversations._get_pool(request)
    now = time.monotonic()
    menus = request.app[SESSION_MENUS]
    for key, (expires, _) in list(menus.items()):
        if expires <= now:
            del menus[key]
    key = (owner, surface)
    if selection:
        if selection not in {str(number) for number in range(1, 11)}:
            return usage(BY_NAME['sessions'], 'Choose a number from the list.')
        if key not in menus:
            return reply('Send /sessions first.')
        shown = menus[key][1]
        if int(selection) > len(shown):
            return usage(BY_NAME['sessions'], 'Choose a number from the list.')
        row = await conversations.owned_conversation(pool, owner, shown[int(selection) - 1])
        return reply(f"Opening “{row['title']}”.",
                     action={'type': 'open_conversation', 'conversation_id': str(row['id'])})
    recent = await pool.fetch(
        'SELECT id, title, updated_at FROM conversations WHERE user_id=$1 AND NOT is_archived '
        'ORDER BY updated_at DESC, id DESC LIMIT 10', owner,
    )
    menus[key] = (time.monotonic() + SESSION_MENU_SECONDS, [row['id'] for row in recent])
    lines = [f"{i}. {row['title']} — {age(row['updated_at'])}" for i, row in enumerate(recent, 1)]
    return reply('\n'.join(lines) if lines else 'You have no conversations yet.')


async def retry_command(request, pool, owner, conversation):
    identifier = conversation['id']
    await conversations.require_unowned(pool, owner, str(identifier))
    if await conversations.turn_running(request.app, pool, owner, identifier):
        return reply(TURN_RUNNING)
    content = await pool.fetchval(
        """SELECT content FROM messages WHERE conversation_id=$1 AND role='user'
           AND metadata->>'question_id' IS NULL
           AND metadata->>'sender_kind' IS DISTINCT FROM 'agent' AND btrim(content) <> ''
           ORDER BY created_at DESC, id DESC LIMIT 1""", identifier,
    )
    if content is None:
        return reply('There is no owner message in this conversation yet.')
    return reply('Sending your last message again.', action={'type': 'send', 'content': content})


def allowed(request):
    if request.get('user', {}).get('token_type', 'human') not in {'human', 'portal', 'channel'}:
        raise web.HTTPForbidden()
    return check(request)


@router.get('/commands')
async def list_commands(request):
    if (denied := allowed(request)) is not None:
        return denied
    surface = request.query.get('surface')
    if surface not in SURFACES:
        raise web.HTTPBadRequest(text='Choose app or phone as the command surface.')
    return web.json_response([command.listing(surface) for command in CATALOG if command.route(surface)])


@router.post('/commands/run')
async def run_command(request):
    if (denied := allowed(request)) is not None:
        return denied
    try:
        body = await request.json()
    except (ValueError, TypeError):
        body = None
    if (not isinstance(body, dict) or body.get('surface') not in SURFACES
            or not isinstance(body.get('text'), str)):
        return reply('Send a command and choose app or phone as its surface.', handled=False)
    surface = body['surface']
    parts = body['text'].strip().split(None, 1)
    name = parts[0] if parts else ''
    command = BY_NAME.get(name[1:].casefold()) if name.startswith('/') else None
    if command is None or command.route(surface) is None:
        return reply(UNKNOWN, handled=False)
    selection = parts[1].strip() if len(parts) == 2 else ''
    identifier = body.get('conversation_id')
    if identifier is not None:
        try:
            identifier = str(UUID(identifier))
        except (TypeError, AttributeError, ValueError):
            raise web.HTTPNotFound() from None
    owner = conversations._get_user_id(request)
    try:
        conversation = None
        pool = None
        if identifier is not None:
            pool = conversations._get_pool(request)
            conversation = await conversations.owned_conversation(pool, owner, identifier)
        arity = command.argument_for(surface)
        if (arity == 'none' and selection) or (arity == 'required' and not selection):
            return usage(command)
        if command.route(surface) != 'service':
            return reply(f'Use this command directly in the {surface}. {command.usage_for(surface)}')
        if command.requires_conversation and conversation is None:
            return reply(NO_CONVERSATION)
        match command.name:
            case 'help':
                return help_command(surface, selection)
            case 'pc':
                return await pc_command(request, pool, owner, conversation, selection, surface)
            case 'model' | 'effort':
                return await preference_command(request, identifier, command, selection)
            case 'agent':
                return await agent_command(conversation, selection)
            case 'title':
                return await title_command(pool, owner, conversation, selection)
            case 'usage':
                return await usage_command(pool, conversation)
            case 'version' | 'platforms':
                return await installation_command(request, command.name)
            case 'sessions':
                return await sessions_command(request, owner, surface, selection)
            case 'retry':
                return await retry_command(request, pool, owner, conversation)
        raise RuntimeError('Missing command handler')
    except web.HTTPNotFound:
        return web.json_response({'error': {'code': 'conversation_not_found',
                                             'detail': 'This conversation is no longer available.'}}, status=404)
    except web.HTTPConflict:
        return reply('This conversation belongs to a workflow. Use its run view.')
    except Exception:
        logger.exception('Slash command /%s failed', command.name)
        return reply(FAILED)
