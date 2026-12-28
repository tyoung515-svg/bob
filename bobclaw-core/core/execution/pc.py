"""Durable Windows requests and one-time channel decisions. Grants and execution stay native."""
import asyncio
import hashlib
import json
import logging
from pathlib import Path
import re
import stat
import struct
import time
import uuid

from .attention import describe
from .models import Authority, ExecutionError, only, request_key
from .store import decoded

log = logging.getLogger(__name__)
OPERATIONS = frozenset({'pc.run', 'pc.read', 'pc.write', 'pc.list', 'pc.open', 'pc.info', 'pc.local',
                        'pc.search', 'pc.edit'})
# Folder-free operations: the app's own fixed functions, no task folder scope.
NO_FOLDER = frozenset({'pc.info', 'pc.local'})
LOCAL_ACTIONS = {'status': ((), ()), 'start': (('engine',), ('model',)), 'stop': (('engine',), ()),
                 'test': (('engine', 'model'), ()), 'bench': (('engine', 'model', 'bench'), ()), 'install': (('flavour',), ()),
                 # LT6-C: without plugin, read the OpenDeck engines; with one, link it.
                 'link': ((), ('plugin',))}
# Seconds a claimed request may run before core stops waiting (pc.run uses its own timeout_s).
LOCAL_TIMEOUTS = {'status': 30, 'start': 180, 'stop': 30, 'test': 180, 'bench': 600, 'install': 60, 'link': 30}
PHONE_OPERATIONS = OPERATIONS
NATIVE_DECISIONS = frozenset({'automatic', 'allow_once', 'allow_task', 'deny', 'phone_once'})
NATIVE_MODES = frozenset({'suggest', 'approve', 'auto', 'yolo'})
PHONE_DETAILS_LIMIT = 1400
SUMMARIES = {'pc.run': 'Run a command', 'pc.read': 'Read a file', 'pc.info': 'Read the hardware summary',
             'pc.list': 'List a folder', 'pc.write': 'Write a file', 'pc.open': 'Open a file or link',
             'pc.local': 'Use a local model engine', 'pc.search': 'Search files', 'pc.edit': 'Change part of a file'}


def phone_details(row):
    operation = row['operation']
    if operation not in PHONE_OPERATIONS:
        return None
    args = decoded(row['args'])
    if args is None:
        return None
    # The owner must be able to review the entire operation before deciding.
    # JSON escapes line breaks, control characters and directional overrides.
    if operation == 'pc.run':
        details = '\n'.join((f"Shell: {args['shell']}", 'Arguments: ' + json.dumps(args['argv']),
                            'Working folder: ' + json.dumps(args['cwd']), f"Timeout: {args['timeout_s']} seconds"))
    elif operation == 'pc.local':
        if args.get('action') == 'install':
            return None  # installing software is decided at the PC, never by phone
        details = '\n'.join(f'{k.capitalize()}: ' + json.dumps(args[k])
                            for k in ('action', 'engine', 'model', 'bench', 'flavour') if k in args)
    elif operation == 'pc.search':
        details = 'Folder: ' + json.dumps(args['path']) + '\nSearch for: ' + json.dumps(args['pattern'])
        if 'glob' in args:
            details += '\nFiles: ' + json.dumps(args['glob'])
    elif operation == 'pc.edit':
        # The whole change must fit the phone card, or it is decided at the PC.
        details = '\n'.join(('File: ' + json.dumps(args['path']), 'Replace: ' + json.dumps(args['old']),
                             'With: ' + json.dumps(args['new'])) + (('Every match',) if args.get('replace_all') else ()))
    elif operation != 'pc.info':
        details = ('File: ' if operation == 'pc.read' else 'Path: ') + json.dumps(args['path'])
        if operation == 'pc.write':
            size = args.get('size_bytes')
            if size is None:
                size = len(args['content'].encode('utf-8'))
            details += f'\nWrite size: {size} bytes'
    else:
        details = 'Processor, graphics, memory, disk space and Windows version.'
    details = details.replace('`', r'\u0060')
    return details if len(details) <= PHONE_DETAILS_LIMIT else None


def result_authorization(row):
    receipt = decoded(row.get('receipt')) or {}
    authorization = receipt.get('payload', {}).get('authorization')
    phone = decoded(row.get('phone_decision')) or {}
    if valid_receipt_authorization(authorization, row):
        decision = authorization['decision']
        channel = authorization['channel']
        decided = authorization['decided_at_ms']
        mode = authorization['mode']
    elif row['state'] == 'denied' and phone.get('decision') == 'deny':
        decision, channel, decided, mode = 'deny', phone['channel'], round(phone['decided_at'] * 1000), 'unknown'
    else:
        return {'decision': 'unknown', 'mode': 'unknown', 'channel': None, 'waited_ms': None}
    return {'decision': decision, 'mode': mode, 'channel': channel,
            'waited_ms': max(0, decided - round(row['created_at'] * 1000))}


def valid_receipt_authorization(value, row):
    if not isinstance(value, dict) or set(value) != {'decision', 'mode', 'channel', 'decided_at_ms'}:
        return False
    decision, mode, channel, decided = (value[k] for k in ('decision', 'mode', 'channel', 'decided_at_ms'))
    if (not isinstance(decision, str) or decision not in NATIVE_DECISIONS
            or not isinstance(mode, str) or mode not in NATIVE_MODES
            or type(decided) is not int or not 0 < decided < 2**53):
        return False
    if decision != 'phone_once':
        return channel is None or (decision == 'automatic' and channel in ('telegram', 'discord', 'app'))
    phone = decoded(row.get('phone_decision')) or {}
    return (phone.get('decision') == 'allow_once' and channel in ('telegram', 'discord', 'app')
            and phone.get('channel') == channel and abs(phone.get('decided_at', 0) * 1000 - decided) <= 1)


async def end_conversation(connection,lane,owner,conversation):
    await connection.execute('''UPDATE pc_tasks SET ended_at=$4 WHERE lane=$1 AND owner=$2
        AND conversation_id=$3 AND ended_at IS NULL''',lane,owner,conversation,time.time())
    await connection.execute('''UPDATE pc_requests r SET state=CASE WHEN r.state='running' THEN 'unknown' ELSE 'stopped' END
        FROM pc_tasks t WHERE r.task_id=t.id AND t.lane=$1 AND t.owner=$2
        AND t.conversation_id=$3 AND r.state IN('pending','running')''',lane,owner,conversation)


def canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(',', ':'), allow_nan=False)


def digest(value):
    return hashlib.sha256(canonical(value).encode()).hexdigest()


def validate(operation, args):
    fields = {'pc.run': {'shell', 'argv', 'cwd', 'timeout_s'}, 'pc.read': {'path', 'offset', 'limit'},
              'pc.search': {'path', 'pattern', 'literal', 'glob', 'mode', 'context', 'case_insensitive', 'offset', 'limit'},
              'pc.edit': {'path', 'old', 'new', 'replace_all'},
              'pc.write': {'path', 'content', 'preimage_sha256'}, 'pc.list': {'path'}, 'pc.open': {'path'},
              'pc.info': set(), 'pc.local': {'action', 'engine', 'model', 'bench', 'flavour', 'plugin'}}
    if operation not in fields:
        raise ExecutionError('unsupported_pc_operation')
    only(args, fields[operation])
    if operation == 'pc.info':
        return args
    if operation == 'pc.local':
        return validate_local(args)
    if operation == 'pc.run':
        if (args.get('shell') not in {'powershell', 'cmd'} or not isinstance(args.get('argv'), list)
                or not 1 <= len(args['argv']) <= 64
                or any(not isinstance(s, str) or len(s) > 8192 or '\x00' in s for s in args['argv'])
                or type(args.get('timeout_s')) is not int or not 1 <= args['timeout_s'] <= 600):
            raise ExecutionError('invalid_pc_command')
        path = args.get('cwd')
    else:
        path = args.get('path')
    if not isinstance(path, str) or not path.strip() or len(path) > 4096 or any(ord(c) < 32 for c in path):
        raise ExecutionError('invalid_pc_path')
    def number(key, low, high):
        value = args.get(key)
        if value is not None and (type(value) is not int or not low <= value <= high):
            raise ExecutionError('invalid_pc_arguments')

    def flag(key):
        if args.get(key) is not None and type(args[key]) is not bool:
            raise ExecutionError('invalid_pc_arguments')
    # The same shapes the Windows app checks (pc.rs args_ok).
    if operation == 'pc.read':
        number('offset', 1, 2**32 - 1)
        number('limit', 1, 2000)
    if operation == 'pc.search':
        pattern, glob = args.get('pattern'), args.get('glob')
        if not isinstance(pattern, str) or not 0 < len(pattern) <= 1000:
            raise ExecutionError('invalid_pc_arguments')
        if glob is not None and (not isinstance(glob, str) or not 0 < len(glob) <= 200):
            raise ExecutionError('invalid_pc_arguments')
        if args.get('mode') not in (None, 'content', 'files', 'count'):
            raise ExecutionError('invalid_pc_arguments')
        flag('literal')
        flag('case_insensitive')
        number('context', 0, 5)
        number('offset', 0, 2**32 - 1)
        number('limit', 1, 2000)
    if operation == 'pc.edit':
        if (not isinstance(args.get('old'), str) or not args['old'] or not isinstance(args.get('new'), str)
                or len(args['old'].encode()) + len(args['new'].encode()) > 128 * 1024):
            raise ExecutionError('invalid_pc_arguments')
        flag('replace_all')
    if operation == 'pc.write':
        if not isinstance(args.get('content'), str) or len(args['content'].encode()) > 128 * 1024:
            raise ExecutionError('pc_write_too_large')
        preimage = args.get('preimage_sha256')
        if preimage is not None and (not isinstance(preimage, str) or not re.fullmatch('[0-9a-f]{64}', preimage)):
            raise ExecutionError('invalid_pc_preimage')
    return args


def validate_local(args):
    """The same rules the Windows app checks (local_pc.rs): one action and only its fields."""
    if any(not isinstance(v, str) or not v or len(v) > 1024 or any(ord(c) < 32 or ord(c) == 127 for c in v)
           for v in args.values()):
        raise ExecutionError('invalid_pc_local')
    shape = LOCAL_ACTIONS.get(args.get('action'))
    if shape is None:
        raise ExecutionError('invalid_pc_local')
    need, optional = shape
    if any(k not in args for k in need) or set(args) - {'action', *need, *optional}:
        raise ExecutionError('invalid_pc_local')
    return args


def claim_timeout(operation, args):
    if operation == 'pc.run':
        return args.get('timeout_s', 30)
    if operation == 'pc.local':
        return LOCAL_TIMEOUTS.get(args.get('action'), 30)
    return 30


def verify_native(payload, signature, *, key_path=Path('/etc/bob/pc-host-public.json')):
    """RSA/SHA256 PKCS#1 v1.5, verifying a root-owned native-enrolled public key.

    The private key never leaves the Windows process. No runtime crypto provider
    or key-enrollment endpoint is needed in core, gateway or broker.
    """
    try:
        info = key_path.lstat()
        parent = key_path.parent.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022 or info.st_nlink != 1 or info.st_size > 8192:
            return False
        if not stat.S_ISDIR(parent.st_mode) or parent.st_uid != 0 or parent.st_mode & 0o022:
            return False
        key = json.loads(key_path.read_text())
        blob = bytes.fromhex(key['public_blob'])
        magic, bits, exponent_size, modulus_size, p, q = struct.unpack('<6I', blob[:24])
        if (magic != 0x31415352 or bits != 2048 or modulus_size != 256 or not 1 <= exponent_size <= 8
                or p or q or len(blob) != 24 + exponent_size + modulus_size):
            return False
        if payload.get('host_id') != hashlib.sha256(blob).hexdigest():
            return False
        now = time.time()
        if (type(payload.get('iat')) is not int or type(payload.get('exp')) is not int
                or not 0 < payload['exp'] - payload['iat'] <= 60 or not payload['iat'] <= now < payload['exp']):
            return False
        e = int.from_bytes(blob[24:24+exponent_size], 'big')
        n = int.from_bytes(blob[24+exponent_size:], 'big')
        signed = bytes.fromhex(signature)
        if len(signed) != modulus_size or int.from_bytes(signed, 'big') >= n or e < 3 or e % 2 == 0:
            return False
        result = pow(int.from_bytes(signed, 'big'), e, n).to_bytes(modulus_size, 'big')
        expected_digest = bytes.fromhex('3031300d060960864801650304020105000420') + hashlib.sha256(canonical(payload).encode()).digest()
        expected = b'\x00\x01' + b'\xff' * (modulus_size - len(expected_digest) - 3) + b'\x00' + expected_digest
        import hmac
        return hmac.compare_digest(result, expected)
    except (OSError, ValueError, KeyError, TypeError, struct.error, OverflowError):
        return False


class PC:
    def __init__(self, pool):
        self.pool = pool

    async def task(self, auth, agent, conversation, *, phone=None):
        from .pc_modes import followed, live_origin
        principal = auth.owner if phone else auth.actor
        conversation = uuid.UUID(conversation)
        async with self.pool.acquire() as c, c.transaction():
            if not await c.fetchval('SELECT id FROM conversations WHERE id=$1 AND user_id=$2', conversation, auth.owner):
                raise ExecutionError('conversation_not_found', 404)
            if phone and (not live_origin(auth.owner, phone)
                          or not await followed(c, auth.owner, conversation, phone)):
                raise ExecutionError('pc_phone_conversation_unavailable', 403)
            await c.execute('SELECT pg_advisory_xact_lock($1::bigint)', int(digest([auth.lane, auth.owner, agent, str(conversation)])[:15], 16))
            row = await c.fetchrow('''SELECT * FROM pc_tasks WHERE lane=$1 AND owner=$2 AND agent=$3
                AND principal=$4 AND conversation_id=$5 AND credential_epoch=$6 AND ended_at IS NULL''',
                auth.lane, auth.owner, agent, principal, conversation, auth.credential_epoch)
            if row:
                return dict(row)
            return dict(await c.fetchrow('''INSERT INTO pc_tasks
                (id,lane,owner,agent,principal,conversation_id,credential_epoch,created_at)
                VALUES($1,$2,$3,$4,$5,$6,$7,$8) RETURNING *''', uuid.uuid4().hex, auth.lane, auth.owner,
                agent, principal, conversation, auth.credential_epoch, time.time()))

    async def request(self, context, operation, args, key, writer=None):
        auth = Authority(**context['authority'])
        validate(operation, args)
        from .pc_modes import turn_origin
        phone = turn_origin(auth)
        task = await self.task(auth, context['face_id'], context['conversation_id'], phone=phone)
        key = request_key(key)
        sent = time.time()
        row = await self.pool.fetchrow('''INSERT INTO pc_requests
            (id,task_id,operation,args,args_sha256,request_key,created_at,expires_at,pc_phone_origin)
            VALUES($1,$2,$3,$4::jsonb,$5,$6,$7,$9,$8::jsonb) ON CONFLICT(task_id,request_key)
            DO UPDATE SET request_key=EXCLUDED.request_key RETURNING *''', uuid.uuid4().hex, task['id'],
            operation, canonical(args), digest([operation,args]), key, sent,
            canonical(phone) if phone else None, sent+600)
        if row['args_sha256'] != digest([operation,args]):
            raise ExecutionError('pc_request_key_conflict',409)
        ticks = 0
        last_phase = None
        def wait_frame(waiting, phase=None, **extra):
            writer({'type':'builder_wait','approval_id':row['id'],'waiting':waiting,'expires_at':row['expires_at'],
                    'conversation_id':context['conversation_id'],'agent':context['face_id'],
                    'wait_kind':'pc','summary':SUMMARIES[operation], 'phase':phase, **extra})
        # O1: wait live briefly for the PC's decision, then park the durable request.
        from . import parking
        live_until = None if row.get('parked_at') is not None else min(row['expires_at']-1, sent+parking.live_wait())
        fallback = None
        try:
            while row['state'] in {'pending','running'}:
                now = time.time()
                if live_until is not None and now >= live_until and row['state'] == 'pending':
                    try:
                        parked = await parking.park(self.pool, 'pc_request', row['id'], parking.resume_context(
                            'pc.' + operation.split('.', 1)[1], args, auth.as_dict(), context['conversation_id'],
                            task_id=task['id'], request_key=key))
                    except Exception:
                        log.warning('PC request could not park; waiting live', exc_info=True)
                        parked, fallback = None, 'Parking was unavailable, so this request waited live as before and was not kept for later.'
                    live_until = None
                    if parked:
                        row = parked
                        if writer:
                            wait_frame(False, 'parked', parked=True)
                        return {'request_id':row['id'],'task_id':task['id'],'host_execution':'native_windows_only',
                                **parking.parked_reply('pc_request', row['id'],
                                    SUMMARIES[operation].lower() + ' on your PC', row['expires_at'])}
                    row = await self.pool.fetchrow('SELECT * FROM pc_requests WHERE id=$1', row['id'])
                    continue
                if row['expires_at'] <= now:
                    expired = await self.pool.fetchrow('''UPDATE pc_requests
                        SET state=CASE WHEN state='running' THEN 'unknown' ELSE 'expired' END
                        WHERE id=$1 AND state IN ('pending','running') AND expires_at<=$2 RETURNING *''', row['id'], now)
                    if expired:
                        row = expired
                        break
                else:
                    phase = ('running' if row['state'] == 'running' else
                             'native_claim' if row.get('phone_decision') else 'approval')
                    if writer and (phase != last_phase or ticks % 10 == 0):
                        wait_frame(True, phase)
                        last_phase = phase
                    await asyncio.sleep(.5)
                row = await self.pool.fetchrow('SELECT * FROM pc_requests WHERE id=$1', row['id'])
                ticks += 1
            detail = None
            decision = decoded(row.get('phone_decision')) or {}
            if row['state'] == 'unknown':
                detail = 'Unknown mutations are never replayed; inspect the native receipt before proposing another action.'
            elif row['state'] == 'denied' and decision.get('decision') == 'deny':
                detail = 'The owner rejected the request in ' + decision['channel'].title() + '. Nothing ran.'
            elif row['state'] == 'expired' and not row.get('host_id'):
                detail = ('The one-time decision was recorded, but the Windows app did not claim the request before expiry. Nothing ran.'
                          if decision else
                          'The PC request expired after 10 minutes without a native claim. Nothing ran. Review PC requests in Needs you.')
                if fallback:
                    detail += ' ' + fallback
            return {'request_id':row['id'],'task_id':task['id'],'status':row['state'],
                    'result':decoded(row['receipt']), 'host_execution':'native_windows_only',
                    'detail':detail, 'authorization':result_authorization(row)}
        finally:
            if writer:
                wait_frame(False)

    async def phone_cards(self, lane, owner, epoch, *, decide, app=False):
        now = time.time()
        rows = await self.pool.fetch('''SELECT r.id,r.operation,r.state,r.created_at,r.expires_at,r.phone_decision,
                CASE WHEN r.operation='pc.write' AND length(r.args->>'path')<=$6
                     THEN jsonb_build_object('path',r.args->>'path','size_bytes',octet_length(r.args->>'content'))
                     WHEN r.operation=ANY($5::text[]) AND length(r.args::text)<=$6
                     THEN r.args END AS args,t.agent,t.conversation_id,t.ended_at
            FROM pc_requests r JOIN pc_tasks t ON t.id=r.task_id
            JOIN conversations c ON c.id=t.conversation_id AND c.user_id=t.owner
            WHERE t.lane=$1 AND t.owner=$2 AND t.credential_epoch=$3
              AND ($7::boolean OR channel_followed(t.owner,t.conversation_id::text))
              AND ((r.state='pending' AND r.expires_at>$4 AND t.ended_at IS NULL) OR r.created_at>$4-3600)
            ORDER BY (r.state='pending' AND r.expires_at>$4 AND t.ended_at IS NULL) DESC,
                r.created_at DESC,r.id LIMIT 100''', lane, owner, epoch, now,
                sorted(PHONE_OPERATIONS), PHONE_DETAILS_LIMIT + 200, app)
        cards = []
        for row in rows:
            details = phone_details(row)
            decision = decoded(row['phone_decision']) or {}
            status = row['state']
            if status == 'pending':
                status = ('stopped' if row['ended_at'] is not None else
                          'expired' if row['expires_at'] <= now else
                          'awaiting_pc' if decision else 'pending')
            data = {'summary': SUMMARIES.get(row['operation'], 'Review this PC request'), 'details': details,
                    'status': status, 'agent': row['agent'], 'host': 'the enrolled Windows PC for this Bob lane',
                    'expires_at': row['expires_at'], 'app_only': details is None,
                    'needs_folder_scope': row['operation'] not in NO_FOLDER,
                    'decidable': decide and details is not None and status == 'pending',
                    'decision_channel': decision.get('channel')}
            about = describe('pc', {'operation': row['operation'], 'args': decoded(row['args'])})
            if details is None:
                about['raw'] = False
            cards.append({'about': about, 'kind': 'pc', 'id': row['id'], 'status': status, 'summary': data['summary'],
                          'conversation_id': str(row['conversation_id']), 'at': row['created_at'], 'data': data})
        return cards

    async def decide_from_channel(self, lane, owner, epoch, origin, request_id, decision):
        """Record a channel-authorized decision. Native claims still require a signature."""
        if not re.fullmatch('[a-f0-9]{32}', request_id) or decision not in ('allow_once', 'deny'):
            raise ExecutionError('invalid_args')
        async with self.pool.acquire() as c, c.transaction():
            row = await c.fetchrow('''SELECT r.*,t.ended_at FROM pc_requests r JOIN pc_tasks t ON t.id=r.task_id
                JOIN conversations v ON v.id=t.conversation_id AND v.user_id=t.owner
                WHERE r.id=$1 AND t.lane=$2 AND t.owner=$3 AND t.credential_epoch=$4
                  AND ($5::boolean OR channel_followed(t.owner,t.conversation_id::text)) FOR UPDATE OF r''',
                request_id, lane, owner, epoch, origin['kind'] == 'app')
            if not row:
                raise ExecutionError('pc_request_not_found', 404)
            now = time.time()
            if row['state'] == 'expired' or (row['state'] == 'pending' and row['expires_at'] <= now):
                raise ExecutionError('pc_request_expired', 409)
            if row['state'] != 'pending' or row['phone_decision'] or row['ended_at'] is not None:
                raise ExecutionError('pc_request_already_decided', 409)
            if phone_details(row) is None:
                raise ExecutionError('pc_request_app_only', 403)
            receipt = {'decision': decision, 'channel': origin['kind'], 'principal': origin['principal'],
                       'account_id_stated': origin['account_id_stated'], 'decided_at': now}
            await c.execute('UPDATE pc_requests SET phone_decision=$2::jsonb,state=$3 WHERE id=$1',
                            request_id, canonical(receipt), 'denied' if decision == 'deny' else 'pending')
            parked_deny = decision == 'deny' and row.get('parked_at') is not None
            if parked_deny:
                await c.execute("UPDATE pc_requests SET park_outcome='denied',wake_due_at=$2 WHERE id=$1", request_id, now)
        if parked_deny:
            from .parking import deliver_soon
            await deliver_soon(self.pool, 'pc_request', request_id)
        return {'request_id': request_id, 'status': 'denied' if decision == 'deny' else 'awaiting_pc',
                'decision_channel': receipt['channel']}

    async def command(self, auth, operation, args):
        # These collection/control operations belong to the native portal's
        # existing scoped connection. A delegated agent may propose its own PC
        # request through vouched chat, but must not enumerate other tasks.
        if auth.token_type!='portal' or auth.actor!=auth.owner:
            raise ExecutionError('native_portal_required',403)
        if operation=='pc.end':
            only(args,{'conversation_id'})
            conversation=uuid.UUID(args['conversation_id'])
            async with self.pool.acquire() as c,c.transaction():
                if not await c.fetchval('SELECT id FROM conversations WHERE id=$1 AND user_id=$2',conversation,auth.owner):
                    raise ExecutionError('conversation_not_found',404)
                await c.execute('''UPDATE pc_tasks SET ended_at=$4 WHERE lane=$1 AND owner=$2
                    AND conversation_id=$3 AND ended_at IS NULL''',auth.lane,auth.owner,conversation,time.time())
                await c.execute('''UPDATE pc_requests r SET state=CASE WHEN r.state='running' THEN 'unknown' ELSE 'stopped' END
                    FROM pc_tasks t WHERE r.task_id=t.id AND t.lane=$1 AND t.owner=$2
                    AND t.conversation_id=$3 AND r.state IN('pending','running')''',auth.lane,auth.owner,conversation)
            return {'stopped':True}
        if operation == 'pc.pending':
            only(args,{'mode_sync'})
            await self.pool.execute('''UPDATE pc_requests r SET state=CASE WHEN r.state='running' THEN 'unknown' ELSE 'expired' END
                FROM pc_tasks t WHERE r.task_id=t.id AND t.lane=$1 AND t.owner=$2
                AND r.state IN('pending','running') AND r.expires_at<=$3''',auth.lane,auth.owner,time.time())
            rows=await self.pool.fetch('''SELECT r.*,t.lane,t.owner,t.agent,t.principal,t.conversation_id,t.credential_epoch
                FROM pc_requests r JOIN pc_tasks t ON t.id=r.task_id WHERE t.lane=$1 AND t.owner=$2
                AND r.state='pending' AND t.ended_at IS NULL AND t.credential_epoch=$3 ORDER BY r.created_at LIMIT 50''',auth.lane,auth.owner,auth.credential_epoch)
            ended=await self.pool.fetch('''SELECT id FROM pc_tasks WHERE lane=$1 AND owner=$2
                AND (ended_at IS NOT NULL OR credential_epoch<>$3) ORDER BY created_at DESC LIMIT 1000''',auth.lane,auth.owner,auth.credential_epoch)
            try:
                decisions = await self.pool.fetch('''SELECT r.id,r.task_id,r.args_sha256,r.operation,r.state,r.expires_at,r.args,
                        r.phone_decision,t.agent,t.conversation_id
                    FROM pc_requests r JOIN pc_tasks t ON t.id=r.task_id
                    WHERE t.lane=$1 AND t.owner=$2 AND t.credential_epoch=$3 AND r.phone_decision IS NOT NULL
                      AND r.created_at>$4 ORDER BY r.created_at DESC,r.id LIMIT 100''',
                    auth.lane,auth.owner,auth.credential_epoch,time.time()-3600)
            except Exception:
                # The Windows app's own queue must keep working when phone decisions cannot be read.
                log.warning('Phone decisions left out of the PC queue', exc_info=True)
                decisions = []
            # The installed Windows client rejects extra fields on individual requests.
            requests = [self.wire(r) for r in rows]
            result = {'requests': requests, 'request_about': {r['id']: describe('pc', r) for r in requests},
                    'ended_tasks':[r['id'] for r in ended],
                    'request_decisions': [self.decision_wire(r) for r in decisions],
                    'credential_epoch':auth.credential_epoch,'lane':auth.lane,'owner':auth.owner,
                    'receipt_authorization': True}
            if 'mode_sync' in args:
                from .pc_modes import sync
                try:
                    result['mode_sync'] = await sync(self.pool, auth, args['mode_sync'])
                except Exception:
                    log.warning('Phone mode state left out of the PC queue')
            return result
        if operation not in {'pc.claim','pc.receipt'}:
            raise ExecutionError('native_approval_required',403)
        only(args,{'payload','signature'})
        payload=args.get('payload')
        if not isinstance(payload,dict) or not verify_native(payload,args.get('signature')):
            raise ExecutionError('native_signature_required',403)
        fields={'kind','request_id','task_id','args_sha256','host_id','iat','exp','nonce'}
        only(payload, fields | ({'result', 'authorization'} if operation=='pc.receipt' else {'authorization', 'grant_decision_id'}))
        if payload.get('kind') != operation or not re.fullmatch('[0-9a-f]{32}',str(payload.get('nonce',''))):
            raise ExecutionError('invalid_native_receipt',403)
        async with self.pool.acquire() as c,c.transaction():
            row=await c.fetchrow('''SELECT r.*,t.lane,t.owner,t.agent,t.principal,t.conversation_id,t.credential_epoch,t.ended_at
                FROM pc_requests r JOIN pc_tasks t ON t.id=r.task_id WHERE r.id=$1 AND t.lane=$2 AND t.owner=$3 FOR UPDATE OF r''',
                payload.get('request_id'),auth.lane,auth.owner)
            if (not row or row['task_id']!=payload.get('task_id') or row['args_sha256']!=payload.get('args_sha256')
                    or row['ended_at'] is not None or row['credential_epoch']!=auth.credential_epoch):
                raise ExecutionError('pc_task_ended',409)
            if operation=='pc.claim':
                if row['state']!='pending' or row['expires_at']<=time.time():
                    raise ExecutionError('pc_request_not_pending',409)
                if 'authorization' in payload and (payload['authorization'] != 'phone_once'
                        or row['operation'] not in PHONE_OPERATIONS
                        or (decoded(row['phone_decision']) or {}).get('decision') != 'allow_once'):
                    raise ExecutionError('pc_phone_approval_required',403)
                from .pc_modes import claim_allowed
                if not await claim_allowed(c, row, payload):
                    raise ExecutionError('pc_phone_authority_ended', 403)
                timeout=claim_timeout(row['operation'],decoded(row['args']))
                await c.execute("UPDATE pc_requests SET state='running',host_id=$2,claim_nonce=$3,expires_at=$4 WHERE id=$1",row['id'],payload['host_id'],payload['nonce'],time.time()+timeout+60)
                return {'claimed':True,'request_id':row['id']}
            if 'authorization' in payload and not valid_receipt_authorization(payload['authorization'], row):
                raise ExecutionError('invalid_native_receipt')
            result=payload.get('result')
            if (not isinstance(result,dict) or result.get('status') not in {'done','failed','denied','expired','stopped','unknown'}
                    or len(canonical(result).encode())>192*1024):
                raise ExecutionError('invalid_native_receipt')
            if row['host_id']!=payload['host_id']:
                raise ExecutionError('native_host_changed',403)
            if row['state']!='running':
                if decoded(row['receipt'])==args:
                    return {'recorded':True,'request_id':row['id']}
                raise ExecutionError('pc_request_terminal',409)
            await c.execute('UPDATE pc_requests SET state=$2,receipt=$3::jsonb WHERE id=$1',row['id'],result['status'],canonical(args))
            if row.get('parked_at') is not None:
                await c.execute('UPDATE pc_requests SET park_outcome=$2,wake_due_at=$3 WHERE id=$1 AND park_outcome IS NULL',
                                row['id'],result['status'],time.time())
        if row.get('parked_at') is not None:
            from .parking import deliver_soon
            await deliver_soon(self.pool,'pc_request',row['id'])
        return {'recorded':True,'request_id':row['id']}

    @staticmethod
    def decision_wire(row):
        data = dict(row)
        args = decoded(data.pop('args'))
        return {**data, 'conversation_id': str(row['conversation_id']),
                'phone_decision': decoded(row['phone_decision']),
                'about': describe('pc', {'operation': row['operation'], 'args': args})}

    @staticmethod
    def wire(row):
        data = {key:(str(value) if key=='conversation_id' else decoded(value) if key=='args' else value)
                for key,value in dict(row).items() if key in {'id','task_id','operation','args','args_sha256','expires_at',
                    'lane','owner','agent','principal','conversation_id','credential_epoch'}}
        return data
