"""Lane-owned model preferences. SQLite commits revision, receipt and audit together."""
from contextlib import contextmanager
from datetime import datetime, timezone
import json
import os
import re
import sqlite3

from core.lane_config import configured_mode, get_lane, LaneConfigurationError
from core.model_choices import validate_pin
from core.execution.models import ExecutionError

OPERATIONS = {'agents.models.get', 'agents.models.set', 'agents.models.clear'}
TOOL_NAMES = {'agents_models', 'agent_model_set', 'agent_model_clear'}
SENTENCES = {
    'invalid_args': 'Provide an agent, an expected revision and a request key; setting also requires a provider and model.',
    'revision_conflict': 'The agents’ models changed. Read them again before making this change.',
    'request_key_used': 'This request key was already used for a different change. Use a new request key.',
    'agent_models_unavailable': 'The lane’s agent model preferences are unavailable. No model was substituted.',
    'configured_lane_required': 'Agent model assignments are available only in a configured lane.',
    'owner_required': 'Only the signed-in owner or the Assistant in the owner’s conversation can change agent models.',
}


def refuse(code, status=422, detail=None):
    raise ExecutionError(code, status, detail or SENTENCES[code])


def public_error(exc):
    """Keep the new public operation contract small across inherited boundaries."""
    if exc.code in {*SENTENCES, 'unknown_agent', 'model_unavailable'}:
        return exc.status, {'error':{'code':exc.code, 'detail':exc.detail or SENTENCES.get(exc.code)}}
    code = 'agent_models_unavailable' if exc.status >= 500 else 'owner_required' if exc.status in {401,403,404} else 'invalid_args'
    return (503 if code == 'agent_models_unavailable' else 403 if code == 'owner_required' else 422), {'error':{'code':code,'detail':SENTENCES[code]}}


def preference_path():
    if not configured_mode():
        refuse('configured_lane_required', 409)
    try:
        target = get_lane().owned_path('agent-models.sqlite3')
        if target is None or target.is_symlink() or (target.exists() and (not target.is_file() or target.stat().st_nlink != 1)):
            refuse('agent_models_unavailable', 503)
        return target
    except OSError:
        refuse('agent_models_unavailable', 503)


READY = "SELECT 1 FROM sqlite_master WHERE type='table' AND name='changes'"


@contextmanager
def database():
    target = preference_path()
    db = None
    try:
        db = sqlite3.connect(target, timeout=5)
        db.execute('PRAGMA journal_mode=DELETE')
        db.execute('PRAGMA synchronous=FULL')
        # The tables appear together or not at all, so a reader never meets half of them.
        if not db.execute(READY).fetchone():
            db.executescript('''
            BEGIN IMMEDIATE;
            CREATE TABLE IF NOT EXISTS model_state (id INTEGER PRIMARY KEY CHECK(id=1), revision INTEGER NOT NULL);
            INSERT OR IGNORE INTO model_state VALUES (1,0);
            CREATE TABLE IF NOT EXISTS assignments (agent TEXT PRIMARY KEY, value TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS changes (revision INTEGER PRIMARY KEY, time TEXT NOT NULL,
                actor TEXT NOT NULL, agent TEXT NOT NULL, old_value TEXT, new_value TEXT,
                request_key TEXT NOT NULL, request TEXT NOT NULL, result TEXT NOT NULL,
                UNIQUE(actor, request_key));
            COMMIT;
            ''')
        yield db
    except (sqlite3.Error, OSError, ValueError, TypeError):
        refuse('agent_models_unavailable', 503)
    finally:
        if db is not None:
            db.close()


def snapshot(db=None):
    if db is None:
        # Only core resolves models. Other service identities use core's catalogs;
        # they must not create or gain access to its private preference database.
        if os.environ.get('BOB_SERVICE_ROLE') in {'gateway','bridge'}:
            return 0, {}
        target = preference_path()
        if not target.exists():
            return 0, {}
        try:
            with sqlite3.connect(target.resolve().as_uri() + '?mode=ro', uri=True, timeout=5) as connection:
                connection.execute('BEGIN')
                if not connection.execute(READY).fetchone():
                    # The first change on this lane is creating the file right now.
                    # Nothing is assigned yet, exactly as when the file is absent.
                    return 0, {}
                return snapshot(connection)
        except (sqlite3.Error, OSError, ValueError, TypeError):
            refuse('agent_models_unavailable', 503)
    revision = db.execute('SELECT revision FROM model_state WHERE id=1').fetchone()[0]
    assignments = {k: json.loads(v) for k, v in db.execute('SELECT agent,value FROM assignments')}
    return revision, assignments


def selection(agent, *, backend=None, model=None, assignments=None):
    """Conversation choice wins; assignments never silently fall back."""
    lane = get_lane()
    if backend or model:
        row = lane.require(backend or lane.default_backend, model)
        return {'backend': row.backend, 'model': model or row.model}, 'conversation'
    if assignments is None:
        _, assignments = snapshot()
    assigned = assignments.get(agent)
    if assigned:
        return dict(assigned), 'agent'
    row = lane.backends.get(lane.default_backend)
    return {'backend': lane.default_backend, 'model': model or (row.model if row else None)}, 'default'


def named(value):
    """Provider and model for a sentence; a provider with no named model stands alone."""
    return ' / '.join(str(v) for v in (value.get('backend'), value.get('model')) if v) or 'default'


def require_selection(agent, value, *, refresh=False):
    try:
        lane = get_lane()
        if not value['backend'] or not lane.backends:
            raise LaneConfigurationError(lane.default_error() or 'Setup required: select a configured lane default backend',
                                         failure_code='model_not_set_up')
        if refresh and value['backend'] != 'local':
            # Re-read enrollment/auth metadata for preferences, without a probe,
            # token refresh, key write or provider call. Local uses this turn's
            # permitted-model discovery from catalog(). Conversation pins retain
            # their existing admission path.
            from core.lane_config import read_lane
            lane = read_lane(lane.root)
        lane.require(value['backend'], value['model'])
    except ValueError as exc:
        raise LaneConfigurationError(f'Agent "{agent}" model "{named(value)}" is unavailable: {exc}',
                                     failure_code=getattr(exc, "failure_code", None)) from None
    except OSError:
        raise LaneConfigurationError(f'Agent "{agent}" model "{named(value)}" is unavailable: lane configuration unavailable') from None


def view(choices, registry, *, state=None):
    revision, assignments = state if state is not None else snapshot()
    agents = []
    for face in registry.all_faces():
        value, source = selection(face.id, assignments=assignments)
        reason = None
        try:
            validate_pin(choices, value['backend'], value['model'])
            require_selection(face.id, value, refresh=source == 'agent')
        except ValueError as exc:
            reason = str(exc)
            if not reason.startswith(f'Agent "{face.id}" model '):
                reason = f'Agent "{face.id}" model "{named(value)}" is unavailable: {exc}'
        agents.append({'id': face.id, 'label': face.display_name or face.name,
            'assignment': assignments.get(face.id), 'effective': value, 'source': source,
            'runnable': reason is None, 'reason': reason})
    return {'revision': revision, 'agents': agents, 'choices': choices}


def read(choices, registry):
    from core.model_lists import summary
    return {**view(choices, registry), 'lists': summary(get_lane())}


def available_pairs(choices):
    """Refusal alternatives must be runnable now, even if catalog metadata lags."""
    from core.lane_config import read_lane
    try:
        live = read_lane(get_lane().root)
    except (OSError, ValueError):
        live = None
    result = []
    for row in choices:
        if not row.get('available'):
            continue
        lane = get_lane() if row['backend'] == 'local' else live
        if lane is None:
            continue
        for choice in row['choices']:
            try:
                lane.require(row['backend'], choice['model'])
            except ValueError:
                continue
            result.append({'backend':row['backend'], 'model':choice['model']})
    return result


def change(operation, args, actor, choices, registry):
    allowed = {'agent_id', 'expected_revision', 'request_key'} | ({'backend', 'model'} if operation == 'set' else set())
    if (not isinstance(args, dict) or set(args) != allowed
            or type(args.get('expected_revision')) is not int or args['expected_revision'] < 0
            or not isinstance(args.get('request_key'), str)
            or not re.fullmatch(r'[A-Za-z0-9_-]{8,128}', args['request_key'])
            or not isinstance(args.get('agent_id'), str)
            or (operation == 'set' and any(not isinstance(args.get(k), str) or not args[k] for k in ('backend','model')))):
        refuse('invalid_args')
    agent = args['agent_id']
    available = available_pairs(choices)
    options = ', '.join(v['backend'] + ' / ' + v['model'] for v in available) or 'none'
    if agent not in registry:
        refuse('unknown_agent', 404, 'Unknown agent "' + agent + '". Available agents: ' + ', '.join(f.id for f in registry.all_faces()) + '. Available models: ' + options + '.')
    new = {'backend': args['backend'], 'model': args['model']} if operation == 'set' else None
    request = json.dumps({'operation': operation, **args}, sort_keys=True)
    identity = json.dumps(actor, sort_keys=True)
    with database() as db:
        db.execute('BEGIN IMMEDIATE')
        previous = db.execute('SELECT request,result FROM changes WHERE actor=? AND request_key=?', (identity,args['request_key'])).fetchone()
        if previous:
            if previous[0] != request:
                refuse('request_key_used', 409)
            result = json.loads(previous[1])
            db.rollback()
            return {**view(choices, registry), 'change': result, 'replayed': True}
        revision, assignments = snapshot(db)
        if revision != args['expected_revision']:
            refuse('revision_conflict', 409)
        if new:
            try:
                validate_pin(choices, new['backend'], new['model'])
                require_selection(agent, new, refresh=True)
            except ValueError as exc:
                refuse('model_unavailable', 409, str(exc) + ' Available models: ' + options + '. The owner manages providers under Settings, Keys and sign-ins.')
        old = assignments.get(agent)
        if new:
            db.execute('INSERT OR REPLACE INTO assignments VALUES (?,?)', (agent,json.dumps(new)))
            assignments[agent] = new
        else:
            db.execute('DELETE FROM assignments WHERE agent=?', (agent,))
            assignments.pop(agent, None)
        revision += 1
        result = {'revision': revision, 'time': datetime.now(timezone.utc).isoformat(), 'actor': actor,
            'agent_id': agent, 'old': old, 'new': new, 'applies': 'next_reply' if actor.get('agent_id') == agent else 'next_turn',
            'sentence': 'The change applies from the next reply.' if actor.get('agent_id') == agent else 'The change applies on the agent’s next turn.'}
        db.execute('UPDATE model_state SET revision=? WHERE id=1', (revision,))
        db.execute('INSERT INTO changes VALUES (?,?,?,?,?,?,?,?,?)', (revision,result['time'],identity,agent,
            json.dumps(old),json.dumps(new),args['request_key'],request,json.dumps(result)))
        db.commit()
    return {**view(choices, registry, state=(revision,assignments)), 'change': result, 'replayed': False}


async def command(auth, operation, args, router):
    from core.execution.owner import owner_mapping
    from core.faces.registry import get_registry
    from core.lane_config import catalog
    if not owner_mapping(auth.owner) or auth.token_type not in {'human','portal'} or auth.session_kind or auth.audience:
        refuse('owner_required', 403)
    if operation not in {'get','set','clear'}:
        refuse('invalid_args')
    choices = await catalog(router)
    if operation == 'get':
        if args != {}:
            refuse('invalid_args')
        return read(choices, get_registry())
    return change(operation, args, {'kind':'owner_app', 'owner':auth.owner}, choices, get_registry())
