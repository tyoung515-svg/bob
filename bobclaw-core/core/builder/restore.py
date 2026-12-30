"""Bridge the approved version to a sequence of ordinary isolated jobs."""
import asyncio
import time

from core.execution.models import ExecutionError, canonical
from core.execution.store import decoded
from .versions import Versions, label, listed


INTERRUPTED = 'Going back was interrupted. Some files are not back yet. Say "go back" again to finish.'


async def recover_interrupted(pool, lane):
    """Claim and announce abandoned restores together, once, before accepting work."""
    from .changes import CUT_OFF, UNDO
    await pool.execute("""UPDATE builder_approvals SET execution_state='unknown',execution_until=NULL,result=jsonb_build_object(
            'status','unknown','files','[]'::jsonb,'error',jsonb_build_object('code','builder_outcome_unknown'),
            'detail',CASE WHEN payload#>>'{undo,back}'='true' THEN $4 ELSE $3 END)
        WHERE lane=$1 AND summary=$2 AND execution_state='running'""", lane, UNDO, CUT_OFF[False], CUT_OFF[True])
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


async def preview(store, auth, row, root, identifier, *, keep=False, named=False):
    ref = await store.snapshot(auth, row, identifier)

    changed_paths, plans = {}, []  # path: (as it is now, as it was then)

    def inspect():
        return Versions.project(auth.lane, auth.owner, row['project_id']).preview(root, ref, changed_paths=changed_paths, plans=plans)

    try:
        summary = await asyncio.to_thread(inspect)
        if changed_paths:
            summary['other_changes'] = await store.other_changes(auth, row, identifier, changed_paths)
            foreign, during = await store.foreign_files(auth, row, identifier, changed_paths)
            from .undo import not_bobs
            *others, chats = await not_bobs(store, auth, row, identifier, changed_paths, foreign, during)
            if named:
                summary['not_bobs'] = (*others, chats)
            if any(others):
                summary['others'] = left(*others)
            if keep and any(others):
                plans[0].leave([*others[0], *others[1]])
                # The answer is still bound to the files as they are now, also to those that stay.
                return {**summary, **plans[0].summary(), 'preimage':summary['preimage'], 'staying':left(*others)}
            if foreign:
                summary.update(foreign=[label(p) for p in foreign[:8]], foreign_count=len(foreign))
            if during:
                summary.update(during=[label(p) for p in during[:8]], during_count=len(during))
        return summary
    except (OSError, RuntimeError, ValueError, KeyError):
        raise ExecutionError('checkpoint_unavailable', 503, 'Could not read this version.') from None


def left(foreign, during):
    names = sorted([*foreign, *during])
    return {'names':[label(p) for p in names[:8]], 'count':len(names)}


def interrupted(receipt):
    return INTERRUPTED


async def prepare(builder, auth, row, approval, receipt, ref, spool):
    expected = decoded(approval['detail']).get('restore', {}).get('preimage')
    versions = Versions.project(auth.lane, auth.owner, row['project_id'])
    plan = await asyncio.to_thread(versions.prepare, ref, receipt.pop('current'), expected, spool)
    args = decoded(approval['payload'])['args']
    if args.get('keep'):
        from .undo import not_bobs
        foreign = await builder.store.foreign_files(auth, row, args['checkpoint_id'], plan.changes)
        others = (await not_bobs(builder.store, auth, row, args['checkpoint_id'], dict(plan.changes), *foreign))[:2]
        plan.leave([*others[0], *others[1]])
        if any(others):
            receipt['staying'] = left(*others)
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
    others = {} if 'staying' in receipt else decoded(approval['detail']).get('restore', {})
    told = []
    if 'staying' in receipt:
        count = receipt['staying']['count']
        detail += f' {count} {"file stays as it is" if count == 1 else "files stay as they are"}: ' + listed(
            receipt['staying']['names'], 8, total=count) + '.'
    if others.get('foreign_count') and not approval.get('decision_key'):
        told.append('These files were not made in that reply and were taken back too: '
                    + listed(others['foreign'], 8, total=others['foreign_count']) + '.')
    if others.get('during_count'):
        told.append('These files changed while a command of that reply ran, so some may be the work of somebody else: '
                    + listed(others['during'], 8, total=others['during_count']) + '.')
    if told and receipt['applied']:
        detail = ' '.join([detail, *told, 'Going back to the version saved just before brings them back.']).strip()
    return {'restored':not (skipped or plan.missing), 'digest':ref['digest'], 'detail':detail}
