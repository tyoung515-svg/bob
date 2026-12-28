"""Bridge the approved version to a sequence of ordinary isolated jobs."""
import asyncio
import time

from core.execution.models import ExecutionError, canonical
from core.execution.store import decoded
from .versions import Versions, label, listed


INTERRUPTED = 'Going back was interrupted. Some files are not back yet. Say "go back" again to finish.'


async def recover_interrupted(pool, lane):
    """Claim and announce abandoned restores together, once, before accepting work."""
    await pool.execute("""
        WITH stopped AS (
            UPDATE builder_approvals SET execution_state='unknown',execution_until=NULL,
                result=COALESCE(result,'{}'::jsonb) || $2::jsonb
            WHERE lane=$1 AND summary='checkpoint_restore' AND execution_state='running'
            RETURNING id,conversation_id,owner
        ), notices AS (
            INSERT INTO messages(id,conversation_id,role,content,metadata)
            SELECT gen_random_uuid(),c.id,'assistant',$3,jsonb_build_object('kind','restore_interrupted','approval_id',s.id)
            FROM stopped s JOIN conversations c ON c.id=s.conversation_id AND c.user_id=s.owner
            RETURNING conversation_id
        )
        UPDATE conversations SET updated_at=now() WHERE id IN (SELECT conversation_id FROM notices)
        """, lane, canonical({'status':'unknown','end_turn':True,'detail':INTERRUPTED,
                              'error':{'code':'builder_outcome_unknown'}}), INTERRUPTED)


async def preview(store, auth, row, root, identifier):
    ref = await store.snapshot(auth, row, identifier)

    changed_paths = set()

    def inspect():
        return Versions.project(auth.lane, auth.owner, row['project_id']).preview(root, ref, changed_paths=changed_paths)

    try:
        summary = await asyncio.to_thread(inspect)
        if changed_paths:
            summary['other_changes'] = await store.other_changes(auth, row, identifier, changed_paths)
        return summary
    except (OSError, RuntimeError, ValueError, KeyError):
        raise ExecutionError('checkpoint_unavailable', 503, 'Could not read this version.') from None


def interrupted(receipt):
    return INTERRUPTED


async def prepare(builder, auth, row, approval, receipt, ref, spool):
    expected = decoded(approval['detail']).get('restore', {}).get('preimage')
    versions = Versions.project(auth.lane, auth.owner, row['project_id'])
    plan = await asyncio.to_thread(versions.prepare, ref, receipt.pop('current'), expected, spool)
    summary = plan.summary()
    receipt.update(applied=0, requests=0, counts=summary['counts'], names=summary['names'],
                   cannot_restore=summary['cannot_restore'], cannot_restore_count=len(plan.missing),
                   cannot_check=summary['cannot_check'], cannot_check_count=summary['cannot_check_count'],
                   kept=summary['kept'], not_restored=summary['not_restored'], moved={})
    await progress(builder, approval, receipt)
    return plan


async def progress(builder, approval, receipt):
    # Persist the rollback ID before the first worker can touch a file.
    await builder.pool.execute("""UPDATE builder_approvals SET result=$2::jsonb,execution_until=$3
        WHERE id=$1 AND execution_state='running'""", approval['id'],
        canonical({'status':'running', **receipt}), time.time()+120)


async def restore(builder, auth, row, root, approval, receipt, ref, plan, spool):
    batches = plan.batches(spool)
    skipped = receipt['not_restored']
    blocked = set()
    while (batch := await asyncio.to_thread(next, batches, None)):
        if blocked:
            # A later chunk or a child operation must not retry a conflict.
            pending = []
            for op in batch:
                path = op['path']
                if path in blocked or any(path.startswith(p+'/') for p in blocked):
                    skipped.setdefault(label(path), 'changed while going back')
                else:
                    pending.append(op)
            batch = pending
            if not batch:
                continue
        live = await builder.pool.fetchval('''SELECT session_id=$4 AND session_until>$5
            FROM builder_modes WHERE lane=$1 AND owner=$2 AND conversation_id=$3''',
            auth.lane, auth.owner, row['conversation_id'], row['session_id'], time.time())
        if not live:
            return {'status':'stopped', 'error':{'code':'task_stopped'}, 'detail':interrupted(receipt)}
        result = await builder.worker_for_task(auth, root, 'checkpoint_restore', {'operations':batch}, row)
        receipt['requests'] += 1
        receipt['applied'] += result.get('applied', 0)
        for index, reason in result.get('skipped', {}).items():
            path = batch[int(index)]['path']
            blocked.add(path)
            skipped[label(path)] = reason
        for index in result.get('moved', []):
            op = batch[index]
            receipt['moved'][label(op['path'])] = label(op['to'])
        if result.get('error') or result.get('exit_code') or result.get('status') == 'stopped':
            return {**result, 'detail':interrupted(receipt)}
        if 'applied' not in result:
            raise ExecutionError('invalid_builder_receipt', 503)
        await progress(builder, approval, receipt)
    total = len(plan.changes)
    noun = 'item' if total == 1 else 'items'
    if skipped:
        detail = 'Not brought back: ' + listed(f'{p} ({reason})' for p, reason in skipped.items()) + '.'
    elif total:
        detail = f'Restored {total} {noun}.'
    elif plan.missing or plan.kept:
        detail = ''
    else:
        detail = 'Nothing to change, the files are already like this.'
    if plan.missing:
        from .display import missing_lines
        detail = ('. '.join(missing_lines(receipt)) + '. ' + detail).strip()
    if plan.kept:
        detail = (detail + ' These new items stay: ' + receipt['kept'] + '.').strip()
    if receipt['moved']:
        detail += ' Kept ' + listed(f'{path} as {dest}' for path, dest in receipt['moved'].items()) + '.'
    return {'restored':not (skipped or plan.missing), 'digest':ref['digest'], 'detail':detail}
