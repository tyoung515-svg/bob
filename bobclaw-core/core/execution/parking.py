"""O1: approvals, questions and PC requests wait live briefly, then park durably.

The life of a parked item:

1. Live wait (``approval.live_wait``). A quick answer is handled in the turn, as before.
2. Park. The stored row gets ``parked_at``, a ``resume_context`` and a long
   ``expires_at`` (``approval.park_seconds``; none means never). The tool returns
   ``status='parked'`` with ``end_turn``; the turn ends normally with a short
   "Waiting for you" line, so it holds no worker slot and no turn lease.
   Needs you lists it from the stored row; a linked phone gets the card again
   with its new deadline.
3. The owner answers (app, phone, Telegram/Discord). The decision path records
   ``park_outcome`` and ``wake_due_at`` in the same transaction as the decision.
4. A wake event is queued for the originating conversation (``deliver``). If that
   fails, ``wake_due_at`` stays set and ``sweep`` retries with the WK back-off.
   The decision, the answer and the action's receipt are already committed, so
   nothing the owner did is lost when a wake cannot be queued.
5. Unanswered at ``expires_at``: ``sweep`` denies it and queues a notice.

Parking never widens authority: an approved action still runs only through the
existing Builder executor with its preimage and workspace checks, and a PC
request still needs the PC app's signed claim.
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from uuid import UUID

from .limits import value
from .models import ExecutionError, canonical, digest

log = logging.getLogger(__name__)

# "Never" still stores a finite, JSON-safe deadline (year 3000).
NEVER = 32503680000.0
KINDS = ('approval', 'question', 'pc_request')
TABLES = {'approval': 'builder_approvals', 'question': 'chat_questions', 'pc_request': 'pc_requests'}
# A wake that can never be queued for this scope; retrying would not help.
TERMINAL_WAKE_ERRORS = frozenset({'wake_conversation_not_found', 'credential_epoch_changed',
                                  'wake_scope_changed', 'wake_source_key_conflict', 'wake_event_too_large'})
RESULT_NOTE_BYTES = 6000
AUTO_DENIED = ('Nobody answered this while it waited, so it was denied automatically. '
               'Nothing ran. Ask again if the work still needs it.')


def live_wait():
    return value('approval.live_wait')


def unparked_wait():
    return value('approval.unparked_wait')


def park_deadline(now=None):
    seconds = value('approval.park_seconds')
    now = time.time() if now is None else now
    return NEVER if seconds is None else min(NEVER, now + seconds)


def resume_context(tool, args, authority, conversation_id, **extra):
    """What a later wake needs to continue where the turn parked. No secrets."""
    from core.tools import delegate
    from . import chat_records
    from .pc_context import current as pc_current
    from .timer_context import caller
    parent = delegate.parent_turn.get() or {}
    authority = authority or {}
    return {
        'version': 1, 'conversation_id': str(conversation_id), 'lane': authority.get('lane'),
        'owner': authority.get('owner'), 'seat': parent.get('face_id'), 'backend': parent.get('backend'),
        'model': parent.get('model_override'), 'request_id': chat_records.request_id.get(),
        'tool': tool, 'tool_call_id': parent.get('tool_call_id'), 'args_digest': digest(args),
        'authority_scope': digest(authority.get('scope') or {}),
        'credential_epoch': authority.get('credential_epoch'), 'caller': caller(pc_current.get()), **extra,
    }


def decoded(value):
    return json.loads(value) if isinstance(value, str) else value


def parked_reply(kind, row_id, summary, expires_at):
    """The tool result for a parked item: the turn ends here and resumes on a wake."""
    return {'status': 'parked', 'end_turn': True, 'parked': {'kind': kind, 'id': row_id},
            'summary': summary, 'expires_at': None if expires_at >= NEVER else expires_at,
            'detail': ('Nobody answered yet, so this is parked in Needs you. End your turn now with one short '
                       '"Waiting for you" line. When the owner answers, Bob wakes this conversation with the '
                       'answer or the result. Do not ask again or repeat the action meanwhile.')}


def waiting_line(result):
    """The visible reply for a turn that ended on a parked item."""
    summary = str(result.get('summary') or 'your answer').strip()[:300]
    return ('Waiting for you: ' + summary + '. It is in Needs you; I will continue when you answer.')


async def _emit_builder_card(conn, approval_id):
    """Send the phone the card again with its new deadline. A failure never stops parking."""
    try:
        async with conn.transaction():
            await conn.execute('''SELECT channel_emit(owner,conversation_id::text,'builder',id,
                jsonb_build_object('summary',summary,'details',detail,'expires_at',expires_at,'status',state,
                'execution_state',execution_state,'result',channel_result_summary(result),
                'app_only',payload->>'operation'='network_request','parked',true))
                FROM builder_approvals WHERE id=$1 AND channel_followed(owner,conversation_id::text)''', approval_id)
    except Exception:
        log.warning('Parked Builder card not sent to the phone', exc_info=True)


async def park(pool, kind, row_id, context, *, now=None):
    """Park one still-unanswered item. Returns the parked row, or None when it was answered first."""
    now = time.time() if now is None else now
    deadline = park_deadline(now)
    sql = {
        'approval': '''UPDATE builder_approvals SET parked_at=$2,expires_at=$3,resume_context=$4::jsonb
            WHERE id=$1 AND state='pending' AND parked_at IS NULL RETURNING *''',
        # The channel trigger sends the question again because expires_at changes.
        'question': '''UPDATE chat_questions SET parked_at=$2,expires_at=$3,resume_context=$4::jsonb
            WHERE id=$1 AND answer IS NULL AND parked_at IS NULL RETURNING *''',
        # A phone decision waiting for the PC's claim stays pending, so it parks too.
        'pc_request': '''UPDATE pc_requests SET parked_at=$2,expires_at=$3,resume_context=$4::jsonb
            WHERE id=$1 AND state='pending' AND parked_at IS NULL RETURNING *''',
    }[kind]
    async with pool.acquire() as conn, conn.transaction():
        row = await conn.fetchrow(sql, row_id, now, deadline, canonical(context))
        if row is not None and kind == 'approval':
            await _emit_builder_card(conn, row_id)
    return dict(row) if row is not None else None


async def adopt(pool, lane):
    """At the start of Bob: cards that were open when he ended. No reply waits for them any more, so they are parked."""
    now = time.time()
    async with pool.acquire() as conn, conn.transaction():
        rows = await conn.fetch('''UPDATE builder_approvals SET parked_at=$2,expires_at=$3 WHERE lane=$1 AND state='pending'
            AND parked_at IS NULL AND decision_key IS NULL AND resume_context IS NOT NULL AND expires_at>$2 RETURNING id''',
            lane, now, park_deadline(now))
        for row in rows:
            await _emit_builder_card(conn, row['id'])
    return len(rows)


async def owe(pool, kind, row_id, context, outcome='allowed'):
    """Wake the chat for an item that is already done: the reply that did it cannot go on."""
    now = time.time()
    await pool.execute(f'''UPDATE {TABLES[kind]} SET parked_at=$2,resume_context=$3::jsonb,park_outcome=$4,wake_due_at=$2
        WHERE id=$1 AND parked_at IS NULL''', row_id, now, canonical(context), outcome)
    return await deliver_soon(pool, kind, row_id)


def compact(result, limit=RESULT_NOTE_BYTES):
    """A bounded copy of a receipt for the wake note; the full receipt stays stored."""
    if result is None or len(canonical(result).encode()) <= limit:
        return result
    if not isinstance(result, dict):
        return {'truncated_for_wake': True, 'text': canonical(result)[:limit // 2]}
    out = {'truncated_for_wake': True}
    room = limit - 200
    for key in ('status', 'exit_code', 'error', 'approval_id', 'path', 'termination', 'detail', 'stderr', 'stdout'):
        if key not in result or room <= 0:
            continue
        item = result[key]
        if isinstance(item, str) and len(item) > min(room, 2500):
            # Command output: the end is usually where the answer is.
            item = '...' + item[-min(room, 2500):]
        size = len(canonical(item).encode())
        if size <= room:
            out[key] = item
            room -= size + len(key) + 4
    return out


def _approval_note(row, outcome):
    result = decoded(row['result'])
    detail = decoded(row['detail']) or {}
    target = detail.get('path') or detail.get('command') or ''
    sentences = {
        'allowed': 'The owner approved your parked {op}{target}. It ran; its result is attached.',
        'denied': 'The owner denied your parked {op}{target}. Nothing ran.',
        'auto_denied': 'Your parked {op}{target} was not answered in time and was denied automatically. Nothing ran.',
        'voided': 'Your parked {op}{target} was voided: {why} Nothing ran.',
        'failed': 'The owner approved your parked {op}{target}, but it did not run: {why}',
    }
    if outcome == 'allowed' and row.get('decision_key', '') is None:
        sentences['allowed'] = 'Your {op}{target} ran without asking; its result is attached. Go on with the work.'
    if outcome == 'failed' and row.get('kind') == 'command' and isinstance(result, dict) and result.get('exit_code'):
        sentences['failed'] = ('The owner approved your parked {op}{target}. It ran and ended with exit code '
                               + str(result['exit_code']) + '; its output is attached.')
    why = ((result or {}).get('detail') or ((result or {}).get('error') or {}).get('code') or '') if isinstance(result, dict) else ''
    text = sentences.get(outcome, 'Your parked {op}{target} ended: ' + str(outcome) + '.').format(
        op=row['summary'], target=(' ' + str(target)[:200]) if target else '', why=why)
    if row['summary'] == 'checkpoint_restore' and outcome == 'allowed':
        from core.builder.summary import restore_note
        text = restore_note(result or {}) or text
    return text, {'operation': row['summary'], 'state': row['state'], 'execution_state': row['execution_state'],
                  'result': compact(result)}


def _question_note(row, outcome):
    question = str(row['question'])[:500]
    if row['answer'] is not None:
        answer = str(row['answer'])
        return ('The owner answered your parked question. Continue with this answer.',
                {'question': question, 'answer': answer[:4000], 'answer_truncated': len(answer) > 4000})
    if outcome == 'voided':
        return 'Your parked question was closed without an answer.', {'question': question}
    return ('Your parked question was not answered in time and was closed. Continue without it '
            'and say so, or ask again if you still need it.'), {'question': question}


def _pc_note(row, outcome):
    receipt = decoded(row['receipt'])
    result = (receipt or {}).get('payload', {}).get('result') if isinstance(receipt, dict) else None
    phone = decoded(row.get('phone_decision')) or {}
    texts = {
        'done': 'The owner allowed your parked PC request and the PC app ran it. Its receipt is attached.',
        'failed': 'The owner allowed your parked PC request; the PC app reported that it failed.',
        'denied': 'The owner denied your parked PC request' + (' in ' + str(phone['channel']).title() if phone.get('channel') else '') + '. Nothing ran.',
        'auto_denied': 'Your parked PC request was not answered in time and was denied automatically. Nothing ran.',
        'voided': 'Your parked PC request was voided because the sign-in or the PC task changed. Nothing ran.',
        'unknown': 'Your parked PC request started on the PC, but no final receipt arrived. Do not repeat it; inspect first.',
        'stopped': 'Your parked PC request was stopped before it ran.',
    }
    text = texts.get(outcome, 'Your parked PC request ended: ' + str(outcome) + '.')
    return text, {'operation': row['operation'], 'state': row['state'], 'result': compact(result)}


def _answered(kind, row, outcome):
    """The owner decided this item. It did not just run out, and nothing else closed it."""
    return (row['decision_key'] is not None if kind == 'approval' else row['answer'] is not None if kind == 'question'
            else outcome in {'done', 'failed', 'denied', 'unknown'})


async def _row(conn, kind, row_id):
    if kind == 'pc_request':
        return await conn.fetchrow('''SELECT r.*,t.lane,t.owner,t.conversation_id,t.agent,t.credential_epoch AS task_epoch
            FROM pc_requests r JOIN pc_tasks t ON t.id=r.task_id WHERE r.id=$1 FOR UPDATE OF r SKIP LOCKED''', row_id)
    return await conn.fetchrow(f'SELECT * FROM {TABLES[kind]} WHERE id=$1 FOR UPDATE SKIP LOCKED', row_id)


async def wake_epoch(lane, owner):
    """The same epoch the gateway's wake dispatcher claims with."""
    from .owner import current_epoch, owner_mapping
    return await current_epoch(lane, owner) if owner_mapping(owner) else 0


async def deliver(pool, kind, row_id, *, now=None):
    """Queue the wake owed for one parked item. True when queued, False when it stays owed."""
    from .wake_store import WakeScope, WakeStore
    now = time.time() if now is None else now
    async with pool.acquire() as conn, conn.transaction():
        row = await _row(conn, kind, row_id)
        if row is None or row['woken_at'] is not None or row['wake_due_at'] is None or row['parked_at'] is None:
            return False
        row = dict(row)
        context = decoded(row['resume_context']) or {}
        outcome = row['park_outcome'] or 'ended'
        if kind == 'approval':
            text, facts = _approval_note(row, outcome)
            lane, owner = row['lane'], row['owner']
        elif kind == 'question':
            text, facts = _question_note(row, outcome)
            lane, owner = context.get('lane'), row['user_id']
        else:
            text, facts = _pc_note(row, outcome)
            lane, owner = row['lane'], row['owner']
        conversation = UUID(str(row['conversation_id']))
        try:
            epoch = await wake_epoch(lane, owner)
            note = {'version': 1, 'kind': 'parked_answer', 'source': {'kind': kind, 'id': row_id},
                    'outcome': outcome, 'parked_at': row['parked_at'], 'text': text, **facts,
                    **({'sign_in_changed': True} if context.get('credential_epoch') not in (None, epoch) else {}),
                    'resume': {k: context.get(k) for k in ('seat', 'tool', 'tool_call_id', 'request_id', 'args_digest')}}
            summary = canonical(note)
            if len(summary.encode()) > value('wake.turn_note_bytes') - 512:
                # A lowered note cap: keep the outcome, point at the stored record.
                if 'result' in note:
                    note['result'] = {'truncated_for_wake': True}
                if 'answer' in note:
                    note['answer'], note['answer_truncated'] = note['answer'][:1000], True
                summary = canonical(note)
            async with conn.transaction():
                scope = WakeScope(lane, owner, conversation, epoch)
                if _answered(kind, row, outcome):
                    await WakeStore().owner_answered(conn, scope)
                await WakeStore().enqueue_event(
                    conn, scope,
                    source_key=f'parked:{kind}:{row_id}', source_kind=kind, source_id=row_id,
                    source_revision=1, refs={'id': row_id, 'outcome': outcome}, summary=summary)
        except Exception as exc:
            code = getattr(exc, 'code', None) or type(exc).__name__
            if code in TERMINAL_WAKE_ERRORS:
                retry = None
            else:
                delay = min(value('wake.retry_initial_seconds') * 2 ** min(row['wake_attempts'], 20),
                            value('wake.retry_max_seconds'))
                retry = now + delay
            log.warning('Could not queue the wake for parked %s %s (%s)', kind, row_id, code,
                        exc_info=not isinstance(exc, ExecutionError))
            await conn.execute(f'''UPDATE {TABLES[kind]} SET wake_due_at=$2,wake_attempts=wake_attempts+1,
                wake_error=$3 WHERE id=$1''', row_id, retry, str(code)[:200])
            return False
        await conn.execute(f'UPDATE {TABLES[kind]} SET woken_at=$2,wake_due_at=NULL,wake_error=NULL WHERE id=$1',
                           row_id, now)
        return True


async def deliver_soon(pool, kind, row_id):
    """Best effort right after a decision; the sweep retries anything left owed."""
    try:
        return await deliver(pool, kind, row_id)
    except Exception:
        log.warning('Parked %s %s wake left for the sweep', kind, row_id, exc_info=True)
        return False


async def sweep(pool, lane, *, now=None, limit=50):
    """Auto-deny expired parked items, adopt ended ones, and queue owed wakes."""
    now = time.time() if now is None else now
    auto = canonical({'status': 'expired', 'end_turn': True, 'error': {'code': 'approval_parked_expired'},
                      'detail': AUTO_DENIED})
    async with pool.acquire() as conn, conn.transaction():
        await conn.execute('''UPDATE builder_approvals SET state='expired',result=$3::jsonb,park_outcome='auto_denied',
            wake_due_at=$2 WHERE lane=$1 AND parked_at IS NOT NULL AND state='pending' AND expires_at<=$2''',
            lane, now, auto)
        await conn.execute('''UPDATE chat_questions SET park_outcome='auto_denied',wake_due_at=$2
            WHERE resume_context->>'lane'=$1 AND parked_at IS NOT NULL AND answer IS NULL
            AND park_outcome IS NULL AND expires_at<=$2''', lane, now)
        await conn.execute('''UPDATE pc_requests r SET state='expired',park_outcome='auto_denied',wake_due_at=$2
            FROM pc_tasks t WHERE t.id=r.task_id AND t.lane=$1 AND r.parked_at IS NOT NULL
            AND r.state='pending' AND r.expires_at<=$2''', lane, now)
        # Endings that did not pass through a decision path (Builder read-side expiry,
        # a stopped task, a PC claim that never sent its receipt) still owe one notice.
        await conn.execute('''UPDATE builder_approvals SET wake_due_at=$2,park_outcome=CASE
              WHEN execution_state IN ('completed','failed','stopped','unknown') THEN
                CASE WHEN execution_state='completed' THEN 'allowed' ELSE 'failed' END
              WHEN state='denied' THEN 'denied' ELSE 'voided' END
            WHERE lane=$1 AND parked_at IS NOT NULL AND park_outcome IS NULL AND woken_at IS NULL
            AND resume_context->>'stopped_by_user' IS DISTINCT FROM 'true'
            AND (state IN ('denied','expired') OR execution_state IN ('completed','failed','stopped','unknown'))''',
            lane, now)
        await conn.execute('''UPDATE pc_requests r SET wake_due_at=$2,park_outcome=CASE
              WHEN r.state IN ('done','failed','denied','unknown','stopped') THEN r.state ELSE 'voided' END
            FROM pc_tasks t WHERE t.id=r.task_id AND t.lane=$1 AND r.parked_at IS NOT NULL
            AND r.park_outcome IS NULL AND r.woken_at IS NULL AND r.state NOT IN ('pending','running')''', lane, now)
        due = await conn.fetch('''
            SELECT 'approval' AS kind,id FROM builder_approvals WHERE lane=$1 AND woken_at IS NULL AND wake_due_at<=$2
            UNION ALL
            SELECT 'question',id FROM chat_questions WHERE resume_context->>'lane'=$1 AND woken_at IS NULL AND wake_due_at<=$2
            UNION ALL
            SELECT 'pc_request',r.id FROM pc_requests r JOIN pc_tasks t ON t.id=r.task_id
              WHERE t.lane=$1 AND r.woken_at IS NULL AND r.wake_due_at<=$2
            LIMIT $3''', lane, now, limit)
    sent = 0
    for item in due:
        sent += bool(await deliver_soon(pool, item['kind'], item['id']))
    return {'due': len(due), 'sent': sent}


async def run_sweeper(pool, lane, *, interval=60):
    """Core's background loop. One failing pass never stops the next."""
    try:
        await adopt(pool, lane)
    except Exception:
        log.warning('Cards that were open before the restart were not kept', exc_info=True)
    while True:
        try:
            await sweep(pool, lane)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.warning('Parked-wait sweep failed; the next pass retries', exc_info=True)
        try:
            from .pc_link import tidy
            await tidy(pool, lane)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.warning('Old texts of PC steps were not cleaned', exc_info=True)
        await asyncio.sleep(interval)


async def parked_items(conn, lane, owner, *, now=None):
    """Needs-you view of everything parked and still waiting for this owner, plus owed notices."""
    now = time.time() if now is None else now
    from core.builder.display import approval_display
    questions = await conn.fetch('''SELECT q.id,q.conversation_id,q.question,q.choices,q.origin,q.parked_at,q.expires_at,
            q.created_at FROM chat_questions q JOIN conversations c ON c.id=q.conversation_id AND c.user_id=q.user_id
        WHERE q.user_id=$1 AND q.parked_at IS NOT NULL AND q.answer IS NULL AND q.park_outcome IS NULL
          AND q.expires_at>$2 ORDER BY q.parked_at LIMIT 100''', owner, now)
    approvals = await conn.fetch('''SELECT * FROM builder_approvals WHERE lane=$1 AND owner=$2
        AND parked_at IS NOT NULL AND state='pending' AND decision_key IS NULL AND expires_at>$3 ORDER BY parked_at LIMIT 100''', lane, owner, now)
    requests = await conn.fetch('''SELECT r.id,r.operation,r.parked_at,r.expires_at,r.created_at,t.conversation_id,t.agent
        FROM pc_requests r JOIN pc_tasks t ON t.id=r.task_id WHERE t.lane=$1 AND t.owner=$2
        AND r.parked_at IS NOT NULL AND r.state='pending' AND t.ended_at IS NULL AND r.expires_at>$3
        ORDER BY r.parked_at LIMIT 100''', lane, owner, now)
    owed = await conn.fetch('''
        SELECT 'approval' AS kind,id,conversation_id,park_outcome,wake_error,wake_attempts FROM builder_approvals
          WHERE lane=$1 AND owner=$2 AND parked_at IS NOT NULL AND woken_at IS NULL AND park_outcome IS NOT NULL
        UNION ALL
        SELECT 'question',id,conversation_id,park_outcome,wake_error,wake_attempts FROM chat_questions
          WHERE user_id=$2 AND parked_at IS NOT NULL AND woken_at IS NULL AND park_outcome IS NOT NULL
        UNION ALL
        SELECT 'pc_request',r.id,t.conversation_id,r.park_outcome,r.wake_error,r.wake_attempts FROM pc_requests r
          JOIN pc_tasks t ON t.id=r.task_id WHERE t.lane=$1 AND t.owner=$2 AND r.parked_at IS NOT NULL
          AND r.woken_at IS NULL AND r.park_outcome IS NOT NULL
        LIMIT 100''', lane, owner)

    def deadline(at):
        return None if at >= NEVER else at
    items = [{'kind': 'question', 'id': r['id'], 'conversation_id': str(r['conversation_id']),
              'question': r['question'], 'choices': decoded(r['choices']) or [], 'origin': r['origin'],
              'created_at': r['created_at'].isoformat(), 'parked_at': r['parked_at'],
              'expires_at': deadline(r['expires_at'])} for r in questions]
    for r in approvals:
        detail = decoded(r['detail'])
        items.append({'kind': 'approval', 'id': r['id'], 'conversation_id': str(r['conversation_id']),
                      'summary': r['summary'], 'approval_kind': r['kind'], 'display': approval_display(r, detail),
                      'created_at': r['created_at'].isoformat(), 'parked_at': r['parked_at'],
                      'expires_at': deadline(r['expires_at'])})
    items.extend({'kind': 'pc_request', 'id': r['id'], 'conversation_id': str(r['conversation_id']),
                  'operation': r['operation'], 'agent': r['agent'], 'created_at': r['created_at'],
                  'parked_at': r['parked_at'], 'expires_at': deadline(r['expires_at'])} for r in requests)
    notices = [{'kind': r['kind'], 'id': r['id'], 'conversation_id': str(r['conversation_id']),
                'outcome': r['park_outcome'], 'wake_error': r['wake_error'], 'wake_attempts': r['wake_attempts']}
               for r in owed]
    return {'items': items, 'undelivered': notices, 'park_seconds': value('approval.park_seconds'),
            'live_wait': live_wait()}
