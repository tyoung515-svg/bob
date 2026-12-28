"""Bounded workflow notices for the verified origin conversation."""
from datetime import datetime
import logging
from uuid import NAMESPACE_URL, UUID, uuid5

from .models import ExecutionError, canonical
from .wake_store import WakeScope, WakeStore
from .workflow_views import short


logger = logging.getLogger(__name__)

WAIT_SURFACES = {
    'approval': ('Builder approval', 'Use the Builder approval card in Needs you.'),
    'question': ('question', 'Answer in the stage conversation or on its question card.'),
    'gate': ('workflow gate', 'Use the workflow gate card in Needs you.'),
    'task_approval': ('task approval', 'Use the workflow task approval card in Needs you.'),
    'recovery': ('recovery decision', 'Use Resume or Stop on the recovery card in Needs you.'),
}


def notification_mode(mode):
    if mode == 'per_unit':
        raise ExecutionError('per_unit_notifications_unavailable', 422)
    if mode not in ('default', 'quiet'):
        raise ExecutionError('invalid_notification_mode', 422)
    return mode


def report_message_id(run_id):
    return uuid5(NAMESPACE_URL, run_id + '/report')


def _applied(run):
    units = (run.get('history') or {}).get('units', {})
    return sum(bool(unit.get('progress', {}).get('applied')) for unit in units.values())


async def _enqueue(conn, auth, record, kind, state, key, revision, refs, **note):
    enrollment = record['wake_enrollment']
    run = record['run']
    conversation = UUID(run['origin_conversation_id'])
    scope = WakeScope(auth.lane, auth.owner, conversation, enrollment['credential_epoch'])
    wakes = WakeStore()
    try:
        # Scope moved or retired while this run was active. Its verified report
        # still publishes through the existing workflow path.
        project = enrollment['project_id']
        origin = await wakes.workflow_origin(conn, scope, UUID(project) if project else None)
    except ExecutionError as exc:
        if exc.code in {'wake_conversation_not_found', 'wake_scope_changed', 'credential_epoch_changed'}:
            return False
        raise
    if not origin:
        return False
    summary = canonical({
        'version': 1, 'kind': kind, 'source': {'kind': 'workflow', 'id': run['id'], 'revision': revision},
        'happened_at': run['updated_at'], 'state': state,
        'inspect': {'tool': 'workflow_run_status', 'args': {'run_id': run['id']}}, **note,
    })
    await wakes.enqueue_event(conn, scope, source_key=key, source_kind='workflow', source_id=run['id'],
                              source_revision=revision, refs={'run_id': run['id'], **refs},
                              summary=summary, happened_at=datetime.fromisoformat(run['updated_at']))
    return True


async def _guarded(conn, step, *args):
    """A notice that cannot be queued must never stop the run from recording its own fact.

    The notice is written in the run's transaction, behind a savepoint: if the run's
    write is rolled back the notice goes with it, and if the notice fails only the
    notice is lost. The report, the card and the lights do not depend on it.
    """
    try:
        async with conn.transaction():
            return await step(conn, *args)
    except Exception:
        logger.exception("Could not queue the wake for workflow run %s", args[1]['run'].get('id'))
        return None


async def opened_wait(conn, auth, record, wait):
    return await _guarded(conn, _opened_wait, auth, record, wait)


async def settled_run(conn, auth, record, revision):
    return await _guarded(conn, _settled_run, auth, record, revision)


async def _opened_wait(conn, auth, record, wait):
    run = record['run']
    kind = 'task_approval' if wait['kind'] == 'gate' and wait['record_id'] == 'task-approval' else wait['kind']
    if kind not in WAIT_SURFACES or not wait.get('requires_owner'):
        return
    # Lock the underlying card before the wake scope. A decision committed
    # before this row became visible is caught here by its durable state.
    card = None
    if kind == 'approval':
        card = await conn.fetchrow('''SELECT state <> 'pending' AS closed, to_timestamp(expires_at) AS expiry
            FROM builder_approvals WHERE lane=$1 AND owner=$2 AND id=$3 AND conversation_id=$4 FOR SHARE''',
            auth.lane, auth.owner, wait['record_id'], UUID(wait['conversation_id']) if wait['conversation_id'] else None)
    elif kind == 'question':
        card = await conn.fetchrow('''SELECT answer IS NOT NULL AS closed, to_timestamp(expires_at) AS expiry
            FROM chat_questions WHERE user_id=$1 AND id=$2 AND conversation_id=$3 FOR SHARE''',
            auth.owner, wait['record_id'], UUID(wait['conversation_id']) if wait['conversation_id'] else None)
    expiry = card['expiry'].isoformat() if card else wait['expires_at']
    label, surface = WAIT_SURFACES[kind]
    applied = _applied(run)
    enqueued = await _enqueue(conn, auth, record, 'needs_you', 'needs_you',
        f"workflow:{run['id']}:wait:{wait['wait_id']}", run['revision'],
        {'wait_id': wait['wait_id'], 'record_id': wait['record_id'], 'wait_expires_at': expiry},
        summary=f"{short(run['name'], 120)} needs you for a {label}. Units applied: {applied}.",
        waiting=[{'kind': kind, 'stage_key': short(wait['stage_key'], 150), 'wait_id': wait['wait_id'],
                  'record_id': short(wait['record_id'], 100), 'expires_at': expiry, 'how_to_answer': surface}])
    if enqueued and card and card['closed']:
        await conn.execute('SELECT close_workflow_wait_wake($1,$2,$3,$4)',
                           auth.lane, auth.owner, run['id'], wait['wait_id'])


async def _settled_run(conn, auth, record, revision):
    run = record['run']
    state = run['status']
    report = run['report']
    reference = {'artifact_id': report['artifact_id'], 'digest': report['digest'],
                 'message_id': str(report_message_id(run['id']))}
    outcome = {'unknown': 'could not establish outcome', 'paused': 'paused and needs you to resume'}.get(state, state)
    summary = f"{short(run['name'], 120)} {outcome}. Units applied: {_applied(run)}."
    if state in {'blocked','failed','unknown'} and report.get('files'):
        summary += ' The files stay changed. Say "undo" in a chat in this project to go back.'
    checks = report['checks']
    if checks and all(check.get('passed') is True for check in checks):
        summary += ' Recorded deterministic checks passed.'
    waiting = ['Use Resume on the workflow in the app.'] if state == 'paused' else []
    await _enqueue(conn, auth, record, 'work_finished', state, f"workflow:{run['id']}:state:{revision}",
                   revision, reference, summary=summary, waiting=waiting,
                   report={'kind': 'workflow_report', **reference})
