"""Durable conversation modes, exact approvals, session allowances and undo bytes."""
import asyncio
from contextlib import suppress
import time
import uuid
import logging

from core.execution.attention import describe
from core.execution.models import ExecutionError, canonical, digest, integer, request_key
from core.execution.store import decoded
from core.portal_resources import ResourceError
from .policy import MODES, YOLO_NOTICE

LISTED = ("id,conversation_id,project_id,turn_id,kind,mode,summary,detail,(payload-'change') AS payload,created_at,expires_at,state,"
          'execution_state,session_until,parked_at,decision_key')
SHORT = {}  # Long results as the lists show them. A result is final once its step has ended.
ARCHIVED = 'This project is archived. Bring it back to change files or go back.'


def source_label(row, current=None):
    if row['workflow_run_id']:
        return "the workflow '" + (row['workflow'] or row['title'] or 'Untitled')[:100] + "'"
    if row['conversation_id'] == current:
        return 'this chat'
    return "the chat '" + (row['title'] or 'Untitled')[:100] + "'"


def first_change(row):
    if row.get('interrupted'):
        return row['interrupted']
    op = row['summary']
    if op in ('fs_edit','fs_write','fs_delete','fs_move'):
        return {'fs_edit':'Edit ', 'fs_write':'Write ', 'fs_delete':'Delete ', 'fs_move':'Move '}[op] + (row['path'] or 'a file')
    if op == 'checkpoint_restore' or row['turn_id'].startswith('restore-'):
        return 'Go back to a version'
    if op == 'shell_run':
        return describe('builder', {'detail':{'command':row['command']}})['title'].rstrip('?')
    return 'Earlier version'


def interrupted_last(rows, undone):
    """Newest first, as given, but copies around a going back that broke off come last.

    Its own copy was made before it began and is complete. A copy made after it broke off
    holds a mix, until something else is changed or another going back gets to its end.
    """
    ordered, half, open_ = [], [], []
    mixed = False
    for row in map(dict, reversed(rows)):
        undo = undone.get(row['id'])
        if mixed:
            row['interrupted'] = 'Half-way state, made while going back was interrupted'
            half.append(row)
        else:
            ordered.append(row)
        if undo is None:
            mixed = False
        elif undo['execution_state'] == 'completed':
            mixed = False
            open_.clear()
        elif undo['execution_state'] == 'unknown' or undo['requests']:
            if not mixed:
                row['interrupted'] = 'Everything as it was before going back'
                open_.append(row['id'])
            mixed = True
        # A going back that changed nothing leaves everything as it was.
    ordered.sort(key=lambda row: row['id'] not in open_)
    return ordered[::-1] + half[::-1]


# The mode in which this person's new chats start: a row of its own among the modes, with the id of no chat.
NEW_CHATS, NO_CHAT = 'new-chats', uuid.UUID(int=0)
START, STARTS = 'auto', ('approve', 'auto')


class BuilderStore:
    def __init__(self, pool):
        self.pool = pool

    async def start(self, auth, *, connection=None):
        if auth.token_type == 'agent':
            raise ExecutionError('not_found', 404)
        row = await (connection or self.pool).fetchrow(
            'SELECT mode,revision FROM builder_modes WHERE lane=$1 AND owner=$2 AND conversation_id=$3',
            auth.lane, auth.owner, NO_CHAT)
        return {'conversation_id':NEW_CHATS, 'mode':row['mode'] if row else START, 'revision':row['revision'] if row else 1}

    async def set_start(self, c, auth, mode, expected):
        now = await self.start(auth, connection=c)
        if now['revision'] != expected:
            raise ExecutionError('revision_conflict', 409)
        row = await c.fetchrow('''INSERT INTO builder_modes(lane,owner,conversation_id,mode,revision,session_id,session_until)
            VALUES($1,$2,$3,$4,$5,'',0) ON CONFLICT(lane,owner,conversation_id)
            DO UPDATE SET mode=EXCLUDED.mode,revision=EXCLUDED.revision RETURNING mode,revision''',
            auth.lane, auth.owner, NO_CHAT, mode, expected+1)
        return {'conversation_id':NEW_CHATS, **dict(row)}

    async def binding(self, auth, conversation_id, *, connection=None):
        try:
            conversation = uuid.UUID(conversation_id)
        except (ValueError, TypeError, AttributeError):
            raise ExecutionError('conversation_not_found', 404) from None
        from core.execution.workflow_context import current
        workflow = current.get()
        run_bound = workflow and workflow.stage['conversation_id']==str(conversation) and workflow.record['initiator']==auth.as_dict()
        if auth.token_type == 'agent' and not run_bound:
            raise ExecutionError('not_found', 404, 'Messages from a phone cannot work in projects yet. Say so, and that '
                                 'the same message works when it is written on the PC.' if auth.channel_principal else None)
        row = await (connection or self.pool).fetchrow('''SELECT c.project_id,p.is_archived FROM conversations c
            LEFT JOIN projects p ON p.id=COALESCE(c.project_id,(to_jsonb(c)->>'archived_project_id')::uuid)
                AND p.user_id=$2 WHERE c.id=$1 AND c.user_id=$2
            AND (c.project_id IS NULL OR p.id IS NOT NULL)
            AND COALESCE(to_jsonb(c)->>'is_archived','false')='false' ''', conversation, auth.owner)
        if not row:
            raise ExecutionError('conversation_project_required', 404)
        if row.get('is_archived'):
            raise ExecutionError('builder_project_binding_changed', 409, ARCHIVED)
        return conversation, row['project_id']

    async def mode(self, auth, conversation_id, *, connection=None):
        try:
            return await self._mode(auth, conversation_id, connection=connection)
        except ExecutionError as exc:
            if exc.code != 'builder_project_binding_changed' or exc.detail == ARCHIVED:
                raise
        # The chat got its new project between two of the reads. The next look sees both sides.
        return await self._mode(auth, conversation_id, connection=connection)

    async def _mode(self, auth, conversation_id, *, connection=None):
        conversation, project = await self.binding(auth, conversation_id, connection=connection)
        c = connection or self.pool
        now = time.time()
        await c.execute('''INSERT INTO builder_modes(lane,owner,conversation_id,project_id,session_id,session_until,mode)
            VALUES($1,$2,$3,$4,$5,$6,COALESCE((SELECT mode FROM builder_modes WHERE lane=$1 AND owner=$2 AND conversation_id=$7),$8))
            ON CONFLICT DO NOTHING''',
            auth.lane, auth.owner, conversation, project, uuid.uuid4().hex, now + 7200, NO_CHAT, START)
        row = await c.fetchrow('SELECT * FROM builder_modes WHERE lane=$1 AND owner=$2 AND conversation_id=$3',
                               auth.lane, auth.owner, conversation)
        if row is None:
            raise ExecutionError('builder_mode_unavailable', 409)
        if row['project_id'] != project:
            raise ExecutionError('builder_project_binding_changed', 409)
        if dict(row).get('workflow_run_id'):
            from core.execution.workflow_context import current
            workflow = current.get()
            if workflow and (workflow.row['id'] != row['workflow_run_id'] or
                             workflow.row['generation'] != row['workflow_generation']):
                raise ExecutionError('stale_controller',409)
            # No ordinary 7200-second rotation can renew or widen a run lease.
            if row['session_until']<=now:
                raise ExecutionError('builder_session_expired',409)
            return dict(row)
        # Owner calls carry a separate, deliberately empty scope. Only ordinary
        # authenticated calls establish/change the task's effective scope. A reply that Bob
        # started by himself carries none: it goes on in the session of its chat.
        from core.tools.look import turn_origin
        own = not auth.session_kind and turn_origin.get() != 'wake'
        scope = digest(auth.scope) if own else row['authority_scope']
        scope_changed = row['authority_scope'] is not None and row['authority_scope'] != scope
        epoch_changed = row['credential_epoch'] is not None and row['credential_epoch'] != auth.credential_epoch
        if row['session_until'] <= now or scope_changed or epoch_changed:
            await c.execute('''UPDATE builder_modes SET session_id=$4,session_until=$5,
                mode=CASE WHEN mode='yolo' THEN 'auto' ELSE mode END,expires_at=NULL,revision=revision+1,
                authority_scope=$7,credential_epoch=$8
                WHERE lane=$1 AND owner=$2 AND conversation_id=$3 AND session_id=$6''',
                auth.lane, auth.owner, conversation, uuid.uuid4().hex, now+7200, row['session_id'],scope,auth.credential_epoch)
        else:
            await c.execute('''UPDATE builder_modes SET authority_scope=COALESCE(authority_scope,$4),
                credential_epoch=COALESCE(credential_epoch,$5)
                WHERE lane=$1 AND owner=$2 AND conversation_id=$3''',
                auth.lane,auth.owner,conversation,scope,auth.credential_epoch)
        await c.execute('''UPDATE builder_modes SET mode='auto',expires_at=NULL,revision=revision+1
            WHERE lane=$1 AND owner=$2 AND conversation_id=$3 AND mode='yolo' AND expires_at<=$4''',
            auth.lane, auth.owner, conversation, now)
        row = await c.fetchrow('SELECT * FROM builder_modes WHERE lane=$1 AND owner=$2 AND conversation_id=$3',
                              auth.lane, auth.owner, conversation)
        if row is None:
            raise ExecutionError('builder_mode_unavailable', 409)
        if row['project_id'] != project:
            raise ExecutionError('builder_project_binding_changed', 409)
        return dict(row)

    async def extend(self, auth, row):
        """Work keeps its session open: two hours from every step, at most as long as the reply itself may go on.

        An ended session stays ended: sign-out, Stop, another mode or project give the next step a new one."""
        from core.execution.chat_context import current
        context = current.get()
        if not context or row.get('workflow_run_id') or context['conversation_id'] != str(row['conversation_id']):
            return row
        until = min(time.time()+7200, context['exp'])
        if until <= row['session_until']:
            return row
        longer = await self.pool.fetchrow('''UPDATE builder_modes SET session_until=$5
            WHERE lane=$1 AND owner=$2 AND conversation_id=$3 AND session_id=$4 AND session_until>$6 RETURNING *''',
            auth.lane,auth.owner,row['conversation_id'],row['session_id'],until,time.time())
        return dict(longer) if longer else await self.mode(auth,str(row['conversation_id']))

    @staticmethod
    def mode_wire(row):
        return {k: str(row[k]) if k in {'conversation_id','project_id'} and row[k] is not None else row[k]
                for k in ('conversation_id','project_id','mode','expires_at','revision','session_until')}

    async def set_mode(self, auth, args):
        from core.execution.owner import require_owner
        await require_owner(auth, 'builder.mode.set')
        mode = args.get('mode')
        starting = args.get('conversation_id') == NEW_CHATS
        if mode not in MODES or starting and mode not in STARTS:
            raise ExecutionError('invalid_builder_mode')
        if mode == 'yolo' and args.get('yolo_acknowledged') is not True:
            raise ExecutionError('yolo_ack_required', 422, YOLO_NOTICE)
        key = request_key(args.get('request_key'))
        integer(args.get('expected_revision'))
        async with self.pool.acquire() as c, c.transaction():
            await c.execute('SELECT pg_advisory_xact_lock($1::bigint)',int(digest([auth.lane,'grant-fence'])[:15],16))
            row = None if starting else await self.mode(auth, args.get('conversation_id'), connection=c)
            await c.execute('SELECT pg_advisory_xact_lock($1::bigint)', int(digest([auth.lane,auth.owner,key])[:15],16))
            # Reuse the existing server mutation ledger, including payload hash.
            from core.execution.store import Store
            store = Store(self.pool, auth.lane)
            previous = await store._mutation(c, auth, 'builder.mode.set', key, args)
            if previous:
                return previous['result']
            if starting:
                return await store._remember(c, auth, 'builder.mode.set', key, args, NEW_CHATS,
                                             await self.set_start(c, auth, mode, args['expected_revision']))
            expiry = min(time.time()+7200, row['session_until']) if mode == 'yolo' else None
            updated = await c.fetchrow('''UPDATE builder_modes SET mode=$4,expires_at=$5,revision=revision+1,
                session_id=CASE WHEN mode<>$4 THEN $7 ELSE session_id END,
                session_until=CASE WHEN mode<>$4 THEN $8 ELSE session_until END
                WHERE lane=$1 AND owner=$2 AND conversation_id=$3 AND revision=$6 RETURNING *''',
                auth.lane, auth.owner, row['conversation_id'], mode, expiry, args['expected_revision'],uuid.uuid4().hex,time.time()+7200)
            if not updated:
                raise ExecutionError('revision_conflict', 409)
            if row['mode']!=mode:
                if row.get('workflow_run_id'):
                    await store.wf_end_session(c,auth,row['workflow_run_id'],'The owner changed this workflow Builder session mode.')
                from core.execution.pc import end_conversation
                await end_conversation(c,auth.lane,auth.owner,row['conversation_id'])
            await self.reconcile(auth,dict(updated),connection=c)
            return await store._remember(c, auth, 'builder.mode.set', key, args,
                                         str(row['conversation_id']), self.mode_wire(updated))

    async def approval(self, auth, approval_id):
        row = await self.pool.fetchrow('SELECT * FROM builder_approvals WHERE id=$1 AND lane=$2 AND owner=$3',
                                       approval_id, auth.lane, auth.owner)
        if not row:
            raise ExecutionError('approval_not_found', 404)
        mode = await self.mode(auth, str(row['conversation_id']))
        await self.reconcile(auth,mode)
        row = await self.pool.fetchrow('SELECT * FROM builder_approvals WHERE id=$1 AND lane=$2 AND owner=$3',
                                       approval_id,auth.lane,auth.owner)
        if row is None:
            raise ExecutionError('approval_not_found', 404)
        return dict(row)

    async def reply_checks(self, auth, conversation, turns):
        """How the commands of these replies ended, also those that ran without a card: the last run of each counts."""
        from .policy import check_key
        ended = {}
        for row in await self.pool.fetch("""SELECT turn_id,detail->>'command' AS command,execution_state FROM builder_approvals
                WHERE lane=$1 AND owner=$2 AND conversation_id=$3 AND turn_id=ANY($4::text[]) AND summary='shell_run'
                AND execution_state IN ('completed','failed') ORDER BY created_at,id""",
                auth.lane, auth.owner, uuid.UUID(str(conversation)), list(turns)):
            if (key := check_key(row['command'])) is not None:
                ended.setdefault(row['turn_id'], {})[key] = row['execution_state']
        return {turn: 'failed' if 'failed' in states.values() else 'passed' for turn, states in ended.items()}

    async def listed(self, auth, conversation, where, value):
        """Rows for a list. A chat is asked for them every second, so a long result is read once, not each time."""
        from .service import shorter, LIST_TEXT
        rows = [dict(r) for r in await self.pool.fetch(f'''SELECT {LISTED},pg_column_size(result) AS size,
            CASE WHEN pg_column_size(result)<={4*LIST_TEXT} THEN result END AS result
            FROM builder_approvals WHERE lane=$1 AND owner=$2 AND conversation_id=$3 AND {where}''',
            auth.lane, auth.owner, uuid.UUID(str(conversation)), value)]
        for row in rows:
            size = row.pop('size', 0) or 0
            if size <= 4*LIST_TEXT:
                continue
            key = row['id'], row['execution_state'], size
            if key not in SHORT:
                full = await self.pool.fetchval('SELECT result FROM builder_approvals WHERE id=$1', row['id'])
                SHORT[key] = canonical(shorter(decoded(full), LIST_TEXT))
                while len(SHORT) > 500:
                    del SHORT[next(iter(SHORT))]
            row['result'] = SHORT[key]
        return rows

    async def reconcile(self, auth, mode, *, connection=None):
        """Read-side convergence never approves or dispatches an old proposal."""
        c = connection or self.pool
        # A parked approval (O1) outlives its Builder session; the parked-wait sweep
        # owns its deadline so its notice is queued with it.
        await c.execute('''UPDATE builder_approvals SET state='expired',result=$6::jsonb
            WHERE lane=$1 AND owner=$2 AND conversation_id=$3 AND state='pending'
            AND (decision_key IS NOT NULL OR (parked_at IS NULL AND (expires_at<=$4 OR session_id<>$5)))''',auth.lane,auth.owner,mode['conversation_id'],
            time.time(),mode['session_id'],canonical({'status':'expired','error':{'code':'approval_expired_or_scope_ended'},
                'detail':'This proposal expired or its task scope ended. Request a fresh proposal; nothing was replayed.'}))
        await c.execute('''UPDATE builder_approvals SET execution_state='unknown',result=COALESCE(result,'{}'::jsonb)||$5::jsonb||
            CASE WHEN result ? 'rollback_checkpoint_id' THEN jsonb_build_object('detail',
                'Going back was interrupted. Some files are not back yet. Say "go back" again to finish.') ELSE '{}'::jsonb END
            WHERE lane=$1 AND owner=$2 AND conversation_id=$3 AND execution_state='running'
            AND COALESCE(execution_until,extract(epoch FROM created_at)+690)<=$4''',
            auth.lane,auth.owner,mode['conversation_id'],time.time(),canonical({'status':'unknown','end_turn':True,
                'error':{'code':'builder_outcome_unknown'},'detail':'The worker deadline passed without a final receipt. Inspect diagnostics; nothing was replayed.'}))

    @staticmethod
    def card(row):
        from .display import approval_display
        detail = decoded(row['detail'])
        if detail.get('operation') == 'checkpoint_restore':
            detail['path'] = 'this project'
        return {'schema_version':1, 'approval_id':row['id'], 'conversation_id':str(row['conversation_id']),
                'agent':'builder',
                'kind':row['kind'], 'summary':row['summary'], 'detail':detail,
                'display':approval_display(row, detail),
                'about':describe('builder', {'payload':decoded(row.get('payload')) or {}, 'detail':detail}),
                'mode':row['mode'], 'expires_at':row['expires_at'],
                'session_until':row.get('session_until'),
                **({'parked_at':row['parked_at']} if row.get('parked_at') is not None else {})}

    async def allowances(self, auth, row):
        values = await self.pool.fetch('''SELECT allowance FROM builder_allowances WHERE lane=$1
            AND owner=$2 AND conversation_id=$3 AND session_id=$4''',
            auth.lane, auth.owner, row['conversation_id'], row['session_id'])
        return [v['allowance'] for v in values]

    async def versions(self, auth, row):
        rows = await self.pool.fetch("""
            SELECT b.id,b.turn_id,b.created_at,b.conversation_id,c.title,
                   b.snapshot->>'generation' AS generation,b.snapshot->>'kind' AS kind,
                   m.workflow_run_id,r.workflow_state->'run'->>'name' AS workflow,
                   a.summary,a.detail->>'path' AS path,a.detail->>'command' AS command
            FROM builder_checkpoints b
            LEFT JOIN conversations c ON c.id=b.conversation_id AND c.user_id=b.owner
            LEFT JOIN builder_modes m USING(lane,owner,conversation_id)
            LEFT JOIN agent_runs r ON (r.lane,r.owner,r.id)=(b.lane,b.owner,m.workflow_run_id)
            LEFT JOIN LATERAL (
                SELECT summary,detail FROM builder_approvals
                WHERE lane=b.lane AND owner=b.owner AND project_id=b.project_id
                  AND conversation_id=b.conversation_id AND turn_id=b.turn_id AND state='allowed'
                ORDER BY created_at,id LIMIT 1
            ) a ON true
            WHERE b.lane=$1 AND b.owner=$2 AND b.project_id=$3
            ORDER BY b.created_at DESC,b.id DESC LIMIT 100""", auth.lane,auth.owner,row['project_id'])
        undone = await self.pool.fetch("""
            SELECT result->>'rollback_checkpoint_id' AS id,execution_state,
                   COALESCE((result->>'requests')::int,0) AS requests FROM builder_approvals
            WHERE lane=$1 AND owner=$2 AND project_id=$3 AND summary='checkpoint_restore'
              AND execution_state IN ('completed','unknown','stopped','failed')
              AND result ? 'rollback_checkpoint_id'""", auth.lane,auth.owner,row['project_id'])
        return interrupted_last(rows, {r['id']:r for r in undone})

    async def other_changes(self, auth, row, identifier, changed_paths):
        # A reply can alternate writes with another chat after its first checkpoint.
        rows = await self.pool.fetch("""
            SELECT DISTINCT a.conversation_id,c.title,m.workflow_run_id,a.detail->>'command' AS command,
                   a.payload->'args'->>'path' AS path,a.payload->'args'->>'to' AS to_path,
                   r.workflow_state->'run'->>'name' AS workflow
            FROM builder_checkpoints b
            JOIN builder_approvals a ON (a.lane,a.owner,a.project_id)=(b.lane,b.owner,b.project_id)
            LEFT JOIN conversations c ON c.id=a.conversation_id AND c.user_id=a.owner
            LEFT JOIN builder_modes m ON (m.lane,m.owner,m.conversation_id)=(a.lane,a.owner,a.conversation_id)
            LEFT JOIN agent_runs r ON (r.lane,r.owner,r.id)=(a.lane,a.owner,m.workflow_run_id)
            WHERE b.id=$1 AND b.lane=$2 AND b.owner=$3 AND b.project_id=$4
              AND a.conversation_id<>$5 AND (a.execution_state='completed' OR
                  (a.summary='shell_run' AND a.execution_state='stopped' AND
                   (a.result @> '{"started":true}' OR (NOT a.result ? 'started' AND a.result->'execution_ids'->>0 IS NOT NULL))) OR
                  (a.summary='shell_run' AND a.execution_state='failed' AND a.result ? 'exit_code'))
              AND a.summary IN ('fs_edit','fs_write','fs_delete','fs_move','shell_run','checkpoint_restore')
              AND (a.created_at>b.created_at OR (a.turn_id=b.turn_id AND a.conversation_id=b.conversation_id) OR EXISTS(
                  SELECT 1 FROM builder_checkpoints later WHERE later.lane=b.lane AND later.owner=b.owner
                    AND later.project_id=b.project_id AND later.turn_id=a.turn_id AND later.created_at>b.created_at))
            ORDER BY a.conversation_id""", identifier,auth.lane,auth.owner,row['project_id'],row['conversation_id'])
        from .policy import read_only_command
        return list(dict.fromkeys(source_label(r) for r in rows
                                  if (not r['path'] or r['path'] in changed_paths or r['to_path'] and any(
                                      p == r['to_path'] or p.startswith((r['path'] + '/', r['to_path'] + '/')) for p in changed_paths))
                                  and (not r['command'] or not read_only_command(r['command']))))

    async def foreign_files(self, auth, row, identifier, changes):
        """Files that going back changes or removes, although the reply of that version did not make them as they are.
        And files of which nobody can tell: they were last touched while a command of that reply ran.

        A file is surely that reply's work when it still holds what its last write or edit left, with nothing of
        somebody else in between."""
        here = {path: old for path, (old, _) in changes.items() if old and old['kind'] != 'directory'}
        if not here:
            return [], []
        steps = await self.pool.fetch("""
            SELECT a.summary,a.execution_state,a.detail->'ran' AS ran,a.payload->'args'->>'path' AS path,a.payload->'args'->>'to' AS to_path,
                   a.payload->>'preimage' AS before,a.payload->>'after' AS after
            FROM builder_checkpoints b JOIN builder_approvals a ON (a.lane,a.owner,a.project_id)=(b.lane,b.owner,b.project_id)
            WHERE b.id=$1 AND b.lane=$2 AND b.owner=$3 AND b.project_id=$4 AND a.state='allowed'
              AND (a.turn_id=b.turn_id AND a.conversation_id=b.conversation_id OR a.result->>'rollback_checkpoint_id'=b.id)
            ORDER BY a.created_at,a.id""", identifier,auth.lane,auth.owner,row['project_id'])
        holds = {path: (new or {}).get('sha256') for path, (_, new) in changes.items()}
        written, foreign, windows, seen = set(), set(), [], {}
        for step in steps:
            path = step['path']
            if step['ran']:
                windows.append((step['summary'], *decoded(step['ran'])))
            elif step['execution_state'] != 'completed':
                continue
            elif step['summary'] == 'fs_move':
                # A moved file is still the reply's work when it holds what it held under its old name.
                for to in [p for p in here if p == step['to_path'] or p.startswith(step['to_path'] + '/')]:
                    old = path + to[len(step['to_path']):]
                    holds[to], seen[to] = holds.get(old), len(windows)
                    written.add(to)
            elif step['summary'] in ('fs_write','fs_edit','fs_delete'):
                if path in here and step['summary'] != 'fs_delete' and step['before'] != holds.get(path) and seen.get(path, 0) == len(windows):
                    foreign.add(path)
                holds[path], seen[path] = step['after'], len(windows)
                written.add(path)
        def touched(old):
            changed = old['stamp'][3] / 1e9
            return {kind for kind, start, end in windows if start - .02 <= changed <= end + .02}
        rest = sorted(path for path, old in here.items()
                      if path in foreign or not (path in written and old.get('sha256') == holds[path]))
        ran = {path: touched(here[path]) for path in rest if path not in foreign}
        return ([path for path in rest if not ran.get(path)],
                [path for path in rest if ran.get(path) == {'shell_run'}])  # What going back itself wrote is known.

    async def snapshot(self, auth, row, identifier, *, connection=None):
        frozen = await (connection or self.pool).fetchval('''SELECT snapshot FROM builder_checkpoints WHERE id=$1
            AND lane=$2 AND owner=$3 AND project_id=$4''',
            identifier, auth.lane, auth.owner, row['project_id'])
        if frozen is None:
            raise ExecutionError('checkpoint_not_found', 404)
        return decoded(frozen)

    async def checkpoint(self, auth, row, turn_id, root, *, restore=False, receipt=None, target=None):
        """The caller serializes this project without borrowing a database connection."""
        from .versions import Versions, warning, NO_BACKUP, LOW_SPACE
        receipt = receipt if receipt is not None else {}
        scope = (auth.lane, auth.owner, row['project_id'], turn_id)
        existing = await self.pool.fetchval('''SELECT id FROM builder_checkpoints WHERE lane=$1
            AND owner=$2 AND project_id=$3 AND turn_id=$4''', *scope)
        if existing and not restore:
            return existing
        if existing:
            turn_id = 'restore-' + uuid.uuid4().hex
        if not restore and await self.pool.fetchval('''SELECT EXISTS(SELECT 1 FROM builder_approvals
            WHERE lane=$1 AND owner=$2 AND project_id=$3 AND turn_id=$4 AND conversation_id=$5
            AND (detail->>'no_backup'='true' OR result->>'warning' LIKE 'There is no way back%'))''',
            *scope, row['conversation_id']):
            return None

        def capture():
            versions = Versions.project(*scope[:3])
            ref, manifest = versions.capture(root, target) if target else versions.capture(root)
            ref['entry_count'] = len(manifest['entries']) + len(manifest['omitted'])
            kept = set()
            if not row.get('workflow_run_id'):
                from .private_copies import Private
                with suppress(Exception):  # No place for copies: name everything, as before.
                    private = Private.project(*scope[:3])
                    kept = private.expected(root, private.units(manifest))
            notice = warning({path: reason for path, reason in manifest['omitted'].items() if path not in kept})
            if notice:
                ref['coverage'] = digest(notice)
            return ref, manifest, notice

        try:
            ref, manifest, notice = await asyncio.to_thread(capture)
            previous = None
            if notice:
                previous = await self.pool.fetchval('''SELECT snapshot->>'coverage' FROM builder_checkpoints
                    WHERE lane=$1 AND owner=$2 AND conversation_id=$3 AND project_id=$4
                    ORDER BY created_at DESC LIMIT 1''', auth.lane, auth.owner, row['conversation_id'], row['project_id'])
            identifier = uuid.uuid4().hex
            saved = await self.pool.fetchval('''INSERT INTO builder_checkpoints
                (id,lane,owner,conversation_id,project_id,turn_id,snapshot) VALUES($1,$2,$3,$4,$5,$6,$7::jsonb)
                ON CONFLICT(lane,owner,project_id,turn_id) DO UPDATE SET turn_id=EXCLUDED.turn_id RETURNING id''',
                identifier,auth.lane,auth.owner,row['conversation_id'],row['project_id'],turn_id,canonical(ref))
        except Exception as exc:
            if getattr(exc, 'code', '') in ('task_stopped','checkpoint_damaged'):
                raise
            logging.getLogger(__name__).warning('Builder checkpoint unavailable (%s)', type(exc).__name__)
            message = NO_BACKUP
            if getattr(exc, 'code', '') == 'version_disk_space' or getattr(exc, 'errno', None) == 28:
                message += ' ' + LOW_SPACE
            if restore:
                raise ExecutionError('checkpoint_unavailable', 503, message) from None
            receipt['warning'] = message
            return None
        if notice and previous != ref['coverage']:
            receipt['warning'] = notice
        if restore:
            receipt.update(current=manifest, rollback_checkpoint_id=saved)
        return saved
