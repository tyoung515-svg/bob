"""Owner phone commands and native mode reports. Only Windows creates grants."""
import re
import time
import uuid

from core.channel_state import pc_pairing
from core.install_profile import PC_POLL_WINDOW_SECONDS

from .models import Authority, ExecutionError
from .pc import canonical
from .store import decoded

COMMAND_TTL = 90
MODES = {'approve', 'auto', 'yolo', 'off'}
DURATIONS = {'approve': 7200, 'auto': 7200, 'yolo': 1800}
ID = re.compile('[a-f0-9]{32}')


def phone_origin(claims, account):
    generation = pc_pairing(claims, account)
    if not generation:
        return None
    return {'channel': claims['channel_kind'], 'link_generation': claims['channel_generation'],
            'account_id_stated': account, 'pairing_generation': generation,
            'principal': f"channel:{claims['channel_kind']}:{claims['sub']}"}


def turn_origin(auth):
    if not auth.pc_pairing_generation:
        return None
    return {'channel': auth.channel_kind, 'link_generation': auth.channel_generation,
            'account_id_stated': auth.channel_account_stated, 'pairing_generation': auth.pc_pairing_generation,
            'principal': auth.channel_principal}


def live_origin(owner, origin):
    if not isinstance(origin, dict):
        return False
    current = phone_origin({'sub': owner, 'approvals': 'decide',
                            'channel_kind': origin.get('channel'),
                            'channel_generation': origin.get('link_generation')},
                           origin.get('account_id_stated'))
    return bool(current and current == origin)


async def follow(pool, owner, conversation, origin):
    await pool.execute("""INSERT INTO pc_phone_follows VALUES($1,$2,$3,clock_timestamp())
        ON CONFLICT(owner,conversation_id,pairing_generation) DO UPDATE SET last_read=EXCLUDED.last_read
        WHERE pc_phone_follows.last_read<clock_timestamp()-interval '1 hour'""",
        owner, uuid.UUID(str(conversation)), origin['pairing_generation'])
    await pool.execute("DELETE FROM pc_phone_follows WHERE last_read<clock_timestamp()-interval '30 days'")


async def device_may_decide(pool, owner, origin):
    if origin.get('channel') != 'app':
        return True
    from .api import lane_id
    return bool(await pool.fetchval("""SELECT 1 FROM phone_devices WHERE lane=$1 AND owner=$2 AND id=$3
            AND allowed_at IS NOT NULL AND removed_at IS NULL AND role='approve'""",
            lane_id(), owner, int(origin['account_id_stated'])))


async def followed(pool, owner, conversation, origin):
    if not await device_may_decide(pool, owner, origin):
        return False
    return await pool.fetchval("""SELECT channel_followed($1,$2) AND EXISTS(
        SELECT 1 FROM pc_phone_follows WHERE owner=$1 AND conversation_id=$2::uuid
        AND pairing_generation=$3 AND last_read>clock_timestamp()-interval '30 days')""",
        owner, str(conversation), origin['pairing_generation'])


def identifier(value):
    return isinstance(value, str) and ID.fullmatch(value) is not None


def folder_valid(value):
    return isinstance(value, str) and 0 < len(value) <= 4096 and not any(ord(c) < 32 for c in value)


def snapshot(value):
    if (not isinstance(value, dict) or not identifier(value.get('session'))
            or type(value.get('enabled')) is not bool
            or not isinstance(value.get('conversations'), dict) or len(value['conversations']) > 50
            or not isinstance(value.get('acks'), dict) or len(value['acks']) > 50):
        raise ExecutionError('invalid_pc_mode_report')
    entries = {}
    for conversation, row in value['conversations'].items():
        try:
            if str(uuid.UUID(conversation)) != conversation or not isinstance(row, dict):
                continue
        except (ValueError, AttributeError):
            continue
        if type(row.get('revision')) is not int or not 0 <= row['revision'] < 2**53:
            continue
        recent = row.get('last_folder')
        grant = row.get('grant')
        if (not isinstance(grant, dict) or grant.get('mode') not in ('suggest', 'approve', 'auto', 'yolo')
                or type(grant.get('until')) is not int or not 0 < grant['until'] < 2**53
                or (grant.get('folder') is not None and not folder_valid(grant['folder']))
                or (grant.get('origin_id') is not None and not identifier(grant['origin_id']))):
            grant = None
        entries[conversation] = {'revision': row['revision'], 'grant': grant,
                                 'last_folder': recent if folder_valid(recent) else None}
    return {'session': value['session'], 'enabled': value['enabled'], 'conversations': entries}


async def status(pool, lane, owner, epoch, conversation):
    report = await pool.fetchrow('''SELECT native_state, observed_at FROM pc_mode_reports
        WHERE lane=$1 AND owner=$2 AND credential_epoch=$3''', lane, owner, epoch)
    if not report:
        return None, {}
    native = decoded(report['native_state'])
    link = native.get('link')
    if link:
        # Over a server connection the mode is one for the whole PC, not one per conversation.
        native = native | {'link': link} if link['on'] and not link['closed'] else native | {'enabled': False}
    local = native['conversations'].get(str(conversation), {})
    if report['observed_at'] < time.time() - PC_POLL_WINDOW_SECONDS:
        return None, {'last_folder': local.get('last_folder')}
    return native, local


async def record(pool, lane, owner, epoch, conversation, origin, mode, folder, *, confirmation=None):
    from .pc import PC

    if not live_origin(owner, origin):
        raise ExecutionError('pc_phone_decide_required', 403)
    native, local = await status(pool, lane, owner, epoch, conversation)
    if native is None:
        raise ExecutionError('pc_app_disconnected', 409)
    link = native.get('link')
    if link:
        from .pc_link import refusal, stored
        entry = await stored(pool, lane, owner)
        # A paused PC may be resumed from the phone that may decide.
        problem = refusal(entry | {'link': entry['link'] | {'paused_by': None}}, epoch)
        if problem:
            raise ExecutionError(problem[0], 409)
        folder = None if mode == 'off' else link['start_folder']
    if not native['enabled']:
        raise ExecutionError('pc_phone_switch_off', 403)
    if confirmation:
        return await confirm(pool, lane, owner, epoch, conversation, origin, native, local, mode, confirmation)
    if mode not in MODES:
        raise ExecutionError('invalid_pc_mode')
    if mode != 'off':
        folder = folder or local.get('last_folder')
        if not folder_valid(folder):
            raise ExecutionError('pc_folder_required')
    auth = Authority(lane, owner, owner, {}, 'portal', credential_epoch=epoch)
    task = await PC(pool).task(auth, 'assistant', conversation, phone=origin)
    now = time.time()
    state = 'confirm' if mode == 'yolo' else 'pending'
    async with pool.acquire() as connection, connection.transaction():
        active = await connection.fetchrow('SELECT ended_at FROM pc_tasks WHERE id=$1 FOR UPDATE', task['id'])
        if not active or active['ended_at'] is not None:
            raise ExecutionError('pc_task_ended', 409)
        if await connection.fetchval("""SELECT 1 FROM pc_mode_decisions WHERE task_id=$1
                AND status='pending' AND native_session=$2 AND expires_at>$3 AND native_revision=$4""",
                task['id'], native['session'], now, local.get('revision', 0)):
            raise ExecutionError('pc_mode_pending', 409)
        await connection.execute("""UPDATE pc_mode_decisions SET status='cancelled'
            WHERE task_id=$1 AND status='confirm'""", task['id'])
        return dict(await connection.fetchrow('''INSERT INTO pc_mode_decisions
            (id,task_id,mode,folder,origin,native_session,native_revision,created_at,expires_at,status)
            VALUES($1,$2,$3,$4,$5::jsonb,$6,$7,$8,$9,$10) RETURNING id,status,folder''',
            uuid.uuid4().hex, task['id'], mode, folder, canonical(origin), native['session'],
            local.get('revision', 0), now, now + COMMAND_TTL, state))


async def confirm(pool, lane, owner, epoch, conversation, origin, native, local, action, command):
    if not identifier(command) or action not in ('confirm', 'cancel'):
        raise ExecutionError('pc_confirmation_unavailable', 409)
    if not await followed(pool, owner, conversation, origin):
        raise ExecutionError('pc_phone_conversation_unavailable', 403)
    now = time.time()
    row = await pool.fetchrow('''UPDATE pc_mode_decisions d SET status=$1,
            confirmed_at=CASE WHEN $1='pending' THEN $2 ELSE NULL END
        FROM pc_tasks t WHERE d.id=$3 AND d.task_id=t.id AND t.lane=$4 AND t.owner=$5
          AND t.credential_epoch=$6 AND t.conversation_id=$7 AND t.ended_at IS NULL
          AND channel_followed(t.owner,t.conversation_id::text)
          AND d.status='confirm' AND d.mode='yolo' AND d.expires_at>$2
          AND d.origin=$8::jsonb AND d.native_session=$9 AND d.native_revision=$10
        RETURNING d.id,d.status,d.folder''',
        'pending' if action == 'confirm' else 'cancelled', now, command, lane, owner, epoch,
        uuid.UUID(conversation), canonical(origin), native['session'], local.get('revision', 0))
    if not row:
        raise ExecutionError('pc_confirmation_unavailable', 409)
    return dict(row)


async def sync(pool, auth, value, link=None):
    """Optional poll extension. Its failures are isolated from the native request queue."""
    native = snapshot(value)
    if link:
        native['link'] = link
    scope = value.get('scope')
    if ((scope is None and native['conversations'])
            or (scope is not None and scope != canonical([auth.lane, auth.owner, auth.credential_epoch]))):
        raise ExecutionError('invalid_pc_mode_report')
    now = time.time()
    async with pool.acquire() as connection, connection.transaction():
        acks = {key: state for key, state in value['acks'].items()
                if identifier(key) and state in ('applied', 'refused')}
        for key, state in acks.items():
            await connection.execute('''UPDATE pc_mode_decisions d SET status=$1 FROM pc_tasks t
                WHERE d.id=$2 AND d.status='pending' AND d.task_id=t.id
                AND t.lane=$3 AND t.owner=$4 AND t.credential_epoch=$5 AND d.native_session=$6''',
                state, key, auth.lane, auth.owner, auth.credential_epoch, native['session'])
        await connection.execute("""UPDATE pc_mode_decisions d SET status='expired' FROM pc_tasks t
            WHERE d.task_id=t.id AND t.lane=$1 AND t.owner=$2
            AND d.status IN ('confirm','pending') AND d.expires_at<=$3""", auth.lane, auth.owner, now)
        reported_ids = [row['grant']['origin_id'] for row in native['conversations'].values()
                        if row['grant'] and row['grant'].get('origin_id')]
        current = await connection.fetch('''SELECT d.id,d.origin,t.conversation_id FROM pc_mode_decisions d
            JOIN pc_tasks t ON t.id=d.task_id WHERE d.id=ANY($1::text[]) AND t.lane=$2 AND t.owner=$3
            AND t.credential_epoch=$4 AND t.ended_at IS NULL AND d.native_session=$5
            AND d.status IN ('pending','applied') AND channel_followed(t.owner,t.conversation_id::text)''',
            reported_ids, auth.lane, auth.owner, auth.credential_epoch, native['session'])
        active = set()
        for row in current:
            origin = decoded(row['origin'])
            if (native['enabled'] and live_origin(auth.owner, origin)
                    and await followed(connection, auth.owner, row['conversation_id'], origin)):
                active.add(row['id'])
        revoked = set(reported_ids) - active
        for row in native['conversations'].values():
            if row['grant'] and row['grant'].get('origin_id') in revoked:
                row['grant'] = None
        prior = decoded(await connection.fetchval('''SELECT native_state FROM pc_mode_reports
            WHERE lane=$1 AND owner=$2 AND credential_epoch=$3''', auth.lane, auth.owner, auth.credential_epoch))
        # The prior folder is display/default metadata. Never restore an old grant or revision.
        if prior:
            for conversation, row in prior['conversations'].items():
                folder = row.get('last_folder')
                if folder and (conversation in native['conversations'] or len(native['conversations']) < 50):
                    entry = native['conversations'].setdefault(conversation, {'revision': 0, 'grant': None})
                    if not entry.get('last_folder'):
                        entry['last_folder'] = folder
        await connection.execute('''INSERT INTO pc_mode_reports
            (lane,owner,credential_epoch,observed_at,native_state) VALUES($1,$2,$3,$4,$5::jsonb)
            ON CONFLICT(lane,owner) DO UPDATE SET credential_epoch=EXCLUDED.credential_epoch,
            observed_at=EXCLUDED.observed_at,native_state=EXCLUDED.native_state''',
            auth.lane, auth.owner, auth.credential_epoch, now, canonical(native))
        rows = await connection.fetch('''SELECT d.*,t.conversation_id,t.agent,t.principal FROM pc_mode_decisions d
            JOIN pc_tasks t ON t.id=d.task_id WHERE t.lane=$1 AND t.owner=$2 AND t.credential_epoch=$3
            AND t.ended_at IS NULL AND t.agent='assistant' AND t.principal=t.owner
            AND d.native_session=$4 AND d.status='pending' AND d.expires_at>$5
            AND channel_followed(t.owner,t.conversation_id::text)
            ORDER BY d.created_at DESC LIMIT 50''',
            auth.lane, auth.owner, auth.credential_epoch, native['session'], now) if native['enabled'] else []
    from .attention import describe
    decisions = []
    tasks = {}
    for row in rows:
        origin = decoded(row['origin'])
        conversation = str(row['conversation_id'])
        if (row['native_revision'] != native['conversations'].get(conversation, {}).get('revision', 0)
                or not live_origin(auth.owner, origin)
                or not await followed(pool, auth.owner, conversation, origin)):
            continue
        tasks[row['task_id']] = {'conversation_id': conversation, 'agent': row['agent'], 'principal': row['principal']}
        decisions.append({key: row[key] for key in ('id','task_id','agent','principal','mode','folder',
                         'native_session','native_revision','created_at','expires_at','confirmed_at')}
                         | {'conversation_id': conversation, 'origin': origin})
    # ModeDecision also rejects extra fields. Only describe the decisions being sent.
    return {'decisions': decisions, 'about': {d['id']: describe('pc', d) for d in decisions},
            'tasks': tasks, 'revoked': sorted(revoked), 'acknowledged': list(acks)}


async def claim_allowed(connection, row, payload):
    """Recheck revocation at the point of claim, including app turns using a phone grant."""
    origin = decoded(row.get('pc_phone_origin'))
    grant = payload.get('grant_decision_id')
    if origin or grant is not None:
        if not await connection.fetchval('SELECT channel_followed($1,$2)', row['owner'], str(row['conversation_id'])):
            return False
        if origin and (not live_origin(row['owner'], origin)
                       or not await followed(connection, row['owner'], row['conversation_id'], origin)):
            return False
    if grant is None:
        return True
    if not identifier(grant):
        return False
    stored = await connection.fetchrow('''SELECT origin,mode,created_at,confirmed_at FROM pc_mode_decisions
        WHERE id=$1 AND task_id=$2 AND status IN ('pending','applied')''', grant, row['task_id'])
    origin = decoded(stored['origin']) if stored else None
    return bool(stored and stored['mode'] in DURATIONS
                and (stored['mode'] != 'yolo' or stored['confirmed_at'])
                and time.time() < stored['created_at'] + COMMAND_TTL + DURATIONS[stored['mode']]
                and live_origin(row['owner'], origin)
                and await followed(connection, row['owner'], row['conversation_id'], origin))


async def grant_origin_live(pool, lane, owner, epoch, decision):
    row = await pool.fetchrow('''SELECT d.origin,t.conversation_id FROM pc_mode_decisions d JOIN pc_tasks t ON t.id=d.task_id
        WHERE d.id=$1 AND t.lane=$2 AND t.owner=$3 AND t.credential_epoch=$4 AND t.ended_at IS NULL
        AND d.status IN ('pending','applied') AND channel_followed(t.owner,t.conversation_id::text)''',
        decision, lane, owner, epoch)
    origin = decoded(row['origin']) if row else None
    return bool(row and live_origin(owner, origin)
                and await followed(pool, owner, row['conversation_id'], origin))
