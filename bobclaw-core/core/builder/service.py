"""Builder policy, durable approval suspension and isolated worker dispatch."""
import asyncio
import difflib
import hashlib
import json
import time
import uuid
from contextvars import ContextVar
from contextlib import AsyncExitStack, asynccontextmanager

from core.execution.models import Authority, ExecutionError, canonical, digest, only, request_key
from core.execution.store import decoded
from core.portal_resources import load_folders, relative_parts, safe_open, ResourceError
from .store import ARCHIVED, BuilderStore
from .policy import decide, allowance_keys
from . import files

SAVING = 'Saving a version first'
NO_VERSION_ALLOWANCE = digest(['builder-session', 'without-version'])
turn_id = ContextVar('builder_turn_id', default=None)
execution = ContextVar('builder_execution', default=None)
# Today's live wait, kept where parking is unavailable (approval.unparked_wait).
# Ordinary chat approvals wait live for approval.live_wait, then park (O1).
from core.execution.limits import value as _limit
APPROVAL_WAIT = _limit('approval.unparked_wait')
COMMAND_DEFAULT_TIMEOUT = 120
COMMAND_MAX_TIMEOUT = 600
READS = {'fs_list','fs_read','fs_search','preview_file','checkpoint_list'}
LINE_VIEW_BYTES = 8 * 1024 * 1024  # numbered line reads scan at most this much of a file
FIELDS = {'fs_list':{'path','offset'}, 'fs_read':{'path','offset','max_bytes','line','lines'}, 'fs_search':{'pattern','glob'},
          'fs_write':{'path','content'}, 'fs_edit':{'path','old','new'}, 'fs_delete':{'path'},
          'shell_run':{'command','cwd','timeout_s','network'}, 'preview_file':{'path'},
          'workspace_create':{'name','purpose'}, 'workspace_mount':{'project_id'},
          'checkpoint_list':set(), 'checkpoint_restore':{'checkpoint_id'}, 'task_finish':{'report'}}


def approval_progress(writer, approval, activity):
    if writer and approval['kind'] != 'workspace':
        from .summary import filename
        writer({'type':'builder_wait', 'approval_id':approval['id'], 'agent':'builder',
                'conversation_id':str(approval['conversation_id']), 'expires_at':approval['expires_at'],
                'waiting':activity == 'asking', 'activity':activity, 'operation':approval['summary'],
                'filename':filename(decoded(approval['detail']).get('path'))})


class Builder:
    def __init__(self, pool):
        self.pool, self.store = pool, BuilderStore(pool)
        from .network_store import NetworkStore
        self.network = NetworkStore(self)

    def workspace(self, auth, row):
        from core.execution.workflow_context import current
        workflow=current.get()
        if workflow and workflow.stage.get('workspace_handle'):
            if workflow.record['initiator']['owner']!=auth.owner or workflow.record['initiator']['lane']!=auth.lane:
                raise ExecutionError('child_scope_denied',403)
            return workflow.controller.stage_root(workflow.record,workflow.stage)
        if row.get('workflow_run_id') and workflow is None:
            # Workflow approvals are executed only by their live stage waiter.
            raise ExecutionError('workflow_context_required',409)
        return self.registered_workspace(auth,row)

    def registered_workspace(self, auth, row):
        """Canonical registration, also used by the controller scope/apply path."""
        from core.tool_jobs.service import lane_root
        root = lane_root()
        folder = next((f for f in load_folders(root) if f['owner']==auth.owner
                       and f['project_id']==str(row['project_id'])
                       and f['path']=='projects/'+str(row['project_id'])), None)
        if not folder:
            return None
        with safe_open(root, relative_parts(folder['path']), directory=True) as (_, path, _):
            return path

    async def command(self, auth, op, args):
        if op == 'builder.project.result':
            only(args,{'project_id'})
            try: project=uuid.UUID(args.get('project_id'))
            except (ValueError,TypeError,AttributeError): raise ExecutionError('project_not_found',404) from None
            if not await self.pool.fetchval('SELECT id FROM projects WHERE id=$1 AND user_id=$2 AND is_archived=FALSE',project,auth.owner):
                raise ExecutionError('project_not_found',404)
            row=await self.pool.fetchrow('''SELECT a.conversation_id,a.payload->'args'->>'path' AS path
                FROM builder_approvals a JOIN conversations c ON c.id=a.conversation_id AND c.user_id=a.owner AND c.project_id=a.project_id
                WHERE a.lane=$1 AND a.owner=$2 AND a.project_id=$3 AND a.summary IN('fs_write','fs_edit')
                AND a.execution_state='completed' AND lower(a.payload->'args'->>'path') LIKE '%.html'
                ORDER BY a.created_at DESC,a.id DESC LIMIT 1''',auth.lane,auth.owner,project)
            if not row: raise ExecutionError('project_result_unavailable',404)
            return {'project_id':str(project),'conversation_id':str(row['conversation_id']),'path':row['path']}
        if op == 'workspace.browse':
            from .workspace import browse
            return await browse(self,auth,args)
        if op == 'builder.network.set':
            return await self.network.set_project(auth,args)
        if op == 'builder.network_log':
            return await self.network.logs(auth,args)
        if op == 'builder.mode.set':
            only(args, {'conversation_id','mode','expected_revision','request_key','yolo_acknowledged'})
            result = await self.store.set_mode(auth, args)
            return {**result,'network':await self.network.project(auth,result['project_id'])}
        if op == 'builder.approve':
            only(args, {'approval_id','decision','request_key'})
            return await self.approve(auth, args)
        if op == 'builder.approval.get':
            only(args, {'approval_id'})
            row = await self.store.approval(auth, args.get('approval_id'))
            return self.approval_record(row)
        if op == 'builder.task.end':
            only(args, {'conversation_id'})
            row = await self.store.mode(auth,args.get('conversation_id'))
            if row.get('workflow_run_id'):
                from core.execution.store import Store
                store=Store(self.pool,auth.lane)
                async with store.transaction(exclusive_grants=True) as c:
                    await store.wf_end_session(c,auth,row['workflow_run_id'],'The owner ended this workflow Builder task.')
            from .lifecycle import end_sessions
            await end_sessions(self.pool,auth.lane,auth.owner,[row['conversation_id']],reason='task_ended_by_you')
            return {'status':'stopped','conversation_id':str(row['conversation_id'])}
        if op == 'builder.approvals.get':
            only(args, {'conversation_id', 'ids'})
            ids = args.get('ids')
            if (not isinstance(ids, list) or len(ids) > 100 or
                    any(not isinstance(i, str) or not i or len(i) > 128 for i in ids)):
                raise ExecutionError('invalid_args', 422)
            mode = await self.command(auth, 'builder.mode.get', {'conversation_id':args.get('conversation_id')})
            records = []
            rows = await self.pool.fetch('''SELECT * FROM builder_approvals WHERE lane=$1 AND owner=$2
                AND conversation_id=$3 AND id=ANY($4::text[])''',
                auth.lane, auth.owner, uuid.UUID(mode['conversation_id']), list(dict.fromkeys(ids)))
            if {r['id'] for r in rows} != set(ids):
                raise ExecutionError('approval_not_found', 404)
            for row in rows:
                records.append(self.approval_record(row))
            if len(canonical(records).encode()) > 2*1024*1024:
                raise ExecutionError('approval_batch_too_large', 413)
            return {'conversation_id':mode['conversation_id'], 'records':records, 'mode':mode}
        if op == 'builder.mode.get':
            only(args, {'conversation_id'})
            row = await self.store.mode(auth, args.get('conversation_id'))
            await self.store.reconcile(auth,row)
            pending = await self.pool.fetch('''SELECT * FROM builder_approvals WHERE lane=$1 AND owner=$2
                AND conversation_id=$3 AND state='pending' AND expires_at>$4 ORDER BY created_at LIMIT 100''',
                auth.lane, auth.owner, row['conversation_id'], time.time())
            cards, records, total = [], [], 0
            for item in pending:
                if item['expires_at'] <= time.time():
                    continue
                card=self.store.card(item)
                total += len(canonical(card).encode())
                if total > 512*1024:break
                cards.append(card)
                records.append(self.approval_record(item))
            # Compatibility batch for the shipping broker's mode.get opcode.
            # Include recent resolved records so a pending card converges after
            # another client decides it, without per-card polling.
            recent = await self.pool.fetch('''SELECT * FROM builder_approvals WHERE lane=$1 AND owner=$2
                AND conversation_id=$3 AND (state<>'pending' OR expires_at<=$4)
                ORDER BY created_at DESC LIMIT 100''', auth.lane, auth.owner, row['conversation_id'], time.time())
            for item in recent:
                record = self.approval_record(item)
                total += len(canonical(record).encode())
                if total > 1024*1024: break
                records.append(record)
            return {**self.store.mode_wire(row), 'network':await self.network.project(auth,row['project_id']),
                    'result_path':await self.pool.fetchval('''SELECT payload->'args'->>'path' FROM builder_approvals
                        WHERE lane=$1 AND owner=$2 AND conversation_id=$3 AND project_id=$4
                        AND summary IN ('fs_write','fs_edit') AND execution_state='completed'
                        AND lower(payload->'args'->>'path') LIKE '%.html' ORDER BY created_at DESC LIMIT 1''',
                        auth.lane,auth.owner,row['conversation_id'],row['project_id']),
                    'workspace_receipt':decoded(await self.pool.fetchval('''SELECT result FROM builder_approvals
                        WHERE lane=$1 AND owner=$2 AND conversation_id=$3 AND kind='workspace'
                        AND execution_state='completed' ORDER BY created_at DESC LIMIT 1''',auth.lane,auth.owner,row['conversation_id'])) or None,
                    'approvals':cards,'approval_records':records,'approvals_truncated':len(cards)<len(pending)}
        if op == 'builder.preview' and 'library_id' in args:
            from core.work.views import pages
            only(args, {'library_id'})
            if not isinstance(args['library_id'], str):
                raise ExecutionError('invalid_args',422)
            pid = await self.pool.fetchval("""SELECT data->>'project_id' FROM work_library
                WHERE lane=$1 AND owner=$2 AND id=$3 AND NOT deleted""",auth.lane,auth.owner,args['library_id'])
            page = (await pages(self.pool,(auth.lane,auth.owner))).get(pid)
            if page:
                try:
                    root = self.registered_workspace(auth, {'project_id':pid})
                    if root:
                        return await asyncio.to_thread(files.preview,root,page['path'])
                except (ResourceError, OSError):
                    pass
            raise ExecutionError('not_found',404,'This page is no longer there.')
        if op == 'builder.preview':
            only(args, {'conversation_id','path'})
            return await self.tool(auth, args.get('conversation_id'), 'preview_file', {'path':args.get('path')})
        raise ExecutionError('unsupported_operation',404)

    def approval_record(self, row):
        state = 'expired' if row['state'] == 'pending' and row['expires_at'] <= time.time() else row['state']
        result = decoded(row['result'])
        execution_state = row['execution_state']
        if execution_state == 'completed' and isinstance(result,dict) and (result.get('error') or result.get('exit_code',0)!=0):
            execution_state = 'failed'
        outcome = (state if state in {'denied','expired','stopped'} else
                   'waiting_for_you' if state=='pending' else
                   'done' if execution_state=='completed' else execution_state)
        return {**self.store.card(row), 'state':state, 'execution_state':execution_state,
                'outcome':outcome,'result':result, **({'decidable':False} if state=='expired' else {})}

    async def tool(self, auth, conversation, operation, args, *, writer=None):
        from core.execution.workflow_context import current as workflow_current
        workflow = workflow_current.get()
        if workflow:
            await workflow.controller.validate(workflow,tools=True)
        if operation not in FIELDS:
            raise ExecutionError('unsupported_builder_operation')
        only(args, FIELDS[operation])
        row = await self.store.mode(auth, conversation)
        # The live workflow controller has already checked its grant and fence.
        # BuilderStore checks that this conversation belongs to that generation.
        run_id = row.get('workflow_run_id')
        active_workflow = bool(workflow and run_id and run_id==workflow.row['id']
                               and row['mode']==workflow.record['coverage'].get('run_mode'))
        workflow_auto = active_workflow and row['mode']=='auto'
        if workflow and workflow.stage.get('child_id') and row['mode']!=workflow.record['coverage']['run_mode']:
            from core.execution.workflow_children import refuse
            refuse('child_mode_denied')
        if operation == 'task_finish':
            report = args.get('report')
            if report is not None and (not isinstance(report,str) or not report.strip() or len(report)>6000):
                raise ExecutionError('invalid_task_report')
            from .lifecycle import end_sessions
            await end_sessions(self.pool,auth.lane,auth.owner,[row['conversation_id']],reason='task_completed')
            return {'status':'completed','end_turn':True,'report':report,
                    'detail':'Task ended. Its write, edit and check allowance is closed.'}
        root = self.workspace(auth, row)
        is_workspace = operation in {'workspace_create','workspace_mount'}
        if root is None and not is_workspace:
            if row['project_id'] is None:
                return {'status':'needs_workspace','error':{'code':'workspace_missing'},
                        'tools':['workspace_create','workspace_mount'],
                        'detail':'Request a workspace through a workspace tool; approval is required.'}
            return {'status':'needs_workspace','error':{'code':'workspace_missing'},
                    'tools':['workspace_create','workspace_mount'],
                    'detail':'This project has no workspace yet; call workspace_create with the app name (owner approval required). Do not retry workspace_mount or ask the owner to create folders.',
                    'action':{'schema_version':1,'operation':'work.workspace.create',
                    'resource':{'project_id':str(row['project_id'])},'request_key':'builder-workspace:'+str(row['project_id'])}}
        if 'path' in args:
            try:
                if operation != 'fs_list' or args['path'] != '':
                    files.file_parts(args['path'])
            except (ResourceError, ExecutionError) as exc:
                if operation == 'fs_delete' and exc.code == 'scope_denied':
                    raise ExecutionError(exc.code, 403, f"{args['path']} is hidden or private. I cannot delete it here.") from None
                raise
        if operation == 'fs_list':
            result=await asyncio.to_thread(files.listing, root, args.get('path',''))
            if 'offset' in args:
                from core.execution.models import integer
                result['items']=result['items'][integer(args['offset'],0,2**40):]
            return result
        if operation == 'fs_read' and ('line' in args or 'lines' in args):
            from .textedit import numbered
            data, size = await asyncio.to_thread(files.read, root, args['path'], 0, LINE_VIEW_BYTES)
            view = numbered(data.decode('utf-8','replace'), args.get('line',1), args.get('lines',400))
            return {'path':args['path'],'size':size,**view,
                    **({'scanned_bytes':len(data)} if size > len(data) else {})}
        if operation == 'fs_read':
            data, size = await asyncio.to_thread(files.read, root, args['path'], args.get('offset',0), args.get('max_bytes',65536))
            return {'path':args['path'],'content':data.decode('utf-8','replace'),'size':size,
                    'next_offset':args.get('offset',0)+len(data),'truncated':args.get('offset',0)+len(data)<size}
        if operation == 'preview_file':
            return await asyncio.to_thread(files.preview, root, args['path'])
        if operation == 'checkpoint_list':
            from .store import source_label, first_change
            rows = await self.store.versions(auth, row)
            from .versions import Versions, DAMAGED, KIND
            generation = Versions.project(auth.lane,auth.owner,row['project_id']).generation() if rows else None
            return {'items':[{'checkpoint_id':r['id'],'turn_id':r['turn_id'],'created_at':r['created_at'].isoformat(),
                'source':source_label(r, row['conversation_id']), 'first_change':first_change(r),
                **({'damaged':True,'detail':DAMAGED} if r['kind']==KIND and generation!=r['generation'] else {})}
                for r in rows]}
        if operation == 'fs_search':
            return await self.worker(auth, root, operation, args)
        if is_workspace:
            from .workspace import proposal
            try:
                args, detail = await proposal(self,auth,row,operation,args)
            except ExecutionError as exc:
                if operation != 'workspace_mount' or exc.code != 'workspace_unavailable':
                    raise
                return {'status':'needs_workspace','error':{'code':'workspace_unavailable'},
                        'tools':['workspace_create'],
                        'detail':'This project has no registered workspace in this lane yet. Call workspace_create with the app name next (owner approval required). Do not retry workspace_mount or stop to ask the owner to create folders.'}
            kind = 'workspace'
        elif operation == 'shell_run':
            if not workflow_auto:
                relative_parts(args.get('cwd',''), empty=True)
            if not isinstance(args.get('command'),str) or not args['command'].strip() or len(args['command'].encode())>65536:
                raise ExecutionError('invalid_command')
            timeout = args.get('timeout_s',COMMAND_DEFAULT_TIMEOUT)
            if type(timeout) is not int or not 1 <= timeout <= COMMAND_MAX_TIMEOUT or type(args.get('network',False)) is not bool:
                raise ExecutionError('invalid_command_options')
            kind = 'command'
            detail = {'command':args['command'],'cwd':args.get('cwd',''),'network':args.get('network',False)}
        else:
            kind = 'write' if operation == 'fs_write' else 'edit'
            detail = {'path':args.get('path',''), 'operation':operation, 'diff':canonical({'operation':operation,**args})}
            if operation == 'checkpoint_restore':
                from .restore import preview
                detail = {'operation': operation, 'path':'this project', 'restore': await preview(
                    self.store, auth, row, root, args.get('checkpoint_id'))}
            preimage = None
            if operation == 'fs_delete':
                preimage, old = await asyncio.to_thread(files.deletion, root, args['path'])
                detail['size'] = preimage['size']
                from .versions import delete_warning
                warning = await asyncio.to_thread(delete_warning, root, args['path'], preimage['size'])
                if warning:
                    detail['copy_warning'] = warning
                detail['diff'] = ''.join(difflib.unified_diff(old.splitlines(True), [],
                    fromfile='a/'+args['path'], tofile='b/'+args['path'])) if old else ''
                if len(canonical(detail).encode()) > 350000:
                    detail['diff'] = ''
            elif operation in {'fs_write','fs_edit'}:
                try:
                    before, size = await asyncio.to_thread(files.read,root,args['path'])
                    if size > len(before):raise ExecutionError('change_too_large',413)
                    preimage = hashlib.sha256(before).hexdigest()
                except ResourceError as exc:
                    if exc.status != 404 or operation != 'fs_write':raise
                    before = b''
                old = before.decode('utf-8','replace')
                if operation == 'fs_edit':
                    # Tolerant matches become the file's exact text here, so the card,
                    # the stored payload and the worker apply the same replacement.
                    from .textedit import resolve_edit
                    args['old'], args['new'], strategy = resolve_edit(old, args['old'], args['new'])
                    if strategy != 'exact':
                        detail['match'] = strategy
                    new = old.replace(args['old'],args['new'],1)
                else:
                    new = args['content'] if operation=='fs_write' else ''
                detail['diff']=''.join(difflib.unified_diff(old.splitlines(True),new.splitlines(True),
                    fromfile='a/'+args['path'],tofile='b/'+args['path']))
            if len(canonical(detail).encode()) > 350000:
                raise ExecutionError('change_too_large',413)
        if not is_workspace:
            detail['workspace'] = str(root)
        if kind == 'command':
            from .policy import command_scope_reason
            from .versions import command_warning
            warning = await asyncio.to_thread(command_warning, root, detail['command'], detail['cwd'])
            if warning:
                detail['copy_warning'] = warning
            reason = await asyncio.to_thread(command_scope_reason, root, detail, workflow_auto=workflow_auto)
            if reason:
                detail['exact_only_reason'] = reason
            if workflow_auto and not reason and not detail['network']:
                detail['allowed_by'] = 'workflow_auto'
        action = decide(row, kind, detail, await self.store.allowances(auth,row),active_workflow=active_workflow)
        if action == 'refuse':
            raise ExecutionError('builder_policy_refused',403)
        identifier = uuid.uuid4().hex
        tid = turn_id.get() or uuid.uuid4().hex
        state = 'allowed' if action == 'run' else 'pending'
        expiry = min(workflow.expires if workflow else time.time()+APPROVAL_WAIT,row['session_until'])
        await self.pool.execute('''INSERT INTO builder_approvals
            (id,lane,owner,conversation_id,project_id,session_id,turn_id,kind,mode,summary,detail,payload,expires_at,state,session_until)
            VALUES($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11::jsonb,$12::jsonb,$13,$14,$15)''',
            identifier,auth.lane,auth.owner,row['conversation_id'],row['project_id'],row['session_id'],tid,
            kind,row['mode'],operation,canonical(detail),canonical({'operation':operation,'args':args,
                **({'preimage':preimage} if operation in {'fs_write','fs_edit','fs_delete'} else {})}),expiry,state,row['session_until'])
        approval = await self.store.approval(auth, identifier)
        if action == 'run':
            result = await self.execute(auth, approval, writer=writer)
            if result.get('status') != 'needs_approval':
                return result
            action = 'ask'
            approval = await self.store.approval(auth, identifier)
        card = self.store.card(approval)
        def emit_wait(waiting, **extra):
            if writer:
                writer({'type':'builder_wait','approval_id':identifier,'conversation_id':conversation,
                        'agent':'builder','waiting':waiting,**extra})

        if action in {'ask','propose'}:
            gaps = {key: detail['restore'][key] for key in ('cannot_restore', 'cannot_restore_count')} if 'restore' in detail else {}
            workflow_wait = await workflow.open_wait('approval',identifier,
                'Approve this Builder operation using its existing approval card.') if workflow else None
            block = '```bob-builder-approval\n'+canonical(card)+'\n```'
            if writer:
                writer({'type':'token','content':block+'\n'})
            if action == 'propose':
                return {'status':'proposed','approval':card,'block':block,**gaps}
            approval_progress(writer, approval, 'asking')
            last_wait = 0 if is_workspace else time.monotonic()
            saving_sent = False
            # O1: outside workflows, wait live briefly, then park the durable row and
            # end the turn. The owner's later decision wakes this conversation.
            park_context = None if workflow else self.park_context(auth,conversation,row,operation,args)
            live_until = expiry
            if park_context is not None:
                from core.execution import parking
                live_until = min(expiry-1, time.time()+parking.live_wait())
            fallback_note = None
            running = False
            while running or time.time() < expiry:
                current = await self.store.approval(auth,identifier)
                if not running and current['execution_state']=='running':
                    approval_progress(writer, current, 'running')
                running = current['execution_state']=='running'
                if writer and not saving_sent and (decoded(current['result']) or {}).get('detail') == SAVING:
                    emit_wait(False, detail=SAVING)
                    saving_sent = True
                if writer and time.monotonic()-last_wait >= 5:
                    emit_wait(current['state']=='pending',expires_at=expiry)
                    last_wait = time.monotonic()
                if current['state'] == 'denied':
                    if workflow_wait: await workflow.close_wait(workflow_wait,{'decision':'denied'})
                    emit_wait(False)
                    return {'status':'denied','approval_id':identifier,'end_turn':True,
                            **({'path':args['path']} if 'path' in args else {})}
                if current['execution_state'] in {'completed','failed','stopped'}:
                    if workflow_wait: await workflow.close_wait(workflow_wait,{'decision':current['state']})
                    emit_wait(False)
                    return {**decoded(current['result']), 'had_card':True}
                if current['execution_state'] == 'unknown':
                    emit_wait(False)
                    return decoded(current['result']) or {'status':'unknown','approval_id':identifier,'error':{'code':'builder_outcome_unknown'},'end_turn':True}
                if current['state'] == 'expired':
                    break
                if workflow and current['state']=='allowed' and current['execution_state']=='pending':
                    await workflow.close_wait(workflow_wait,{'decision':'allowed'})
                    approval_progress(writer, current, 'running')
                    return await self.execute(auth,current)
                if park_context is not None and current['state']=='pending' and time.time() >= live_until:
                    try:
                        parked = await parking.park(self.pool,'approval',identifier,park_context)
                    except Exception:
                        import logging
                        logging.getLogger(__name__).warning('Builder approval could not park; waiting live',exc_info=True)
                        parked, fallback_note = None, ('Parking was unavailable, so this approval waited live '
                                                       'as before and was not kept for later.')
                    if parked:
                        emit_wait(False,parked=True,expires_at=parked['expires_at'])
                        return {**parking.parked_reply('approval',identifier,
                                    card['display']['title'], parked['expires_at']),
                                'approval_id':identifier, **gaps}
                    # Decided at the same moment, or parking failed: keep the live wait.
                    park_context = None
                await asyncio.sleep(0.5)
            emit_wait(False)
            current = await self.store.approval(auth,identifier)
            if current['state'] == 'allowed':
                return {'status':current['execution_state'],'result_ref':identifier,'end_turn':True,
                        'detail':'Owner approved; execution has not supplied its final receipt. Read approval.get.'}
            return {'status':'expired','error':{'code':'approval_expired'},'approval_id':identifier,'end_turn':True,
                    **({'path':args['path']} if 'path' in args else {}),
                    **({'detail':fallback_note} if fallback_note else {})}
        return await self.execute(auth, approval)

    def park_context(self, auth, conversation, row, operation, args):
        """Resume facts for a parked approval, or None when this call cannot park."""
        if row.get('workflow_run_id') or not conversation:
            return None
        from core.execution.parking import resume_context
        return resume_context('builder.'+operation, args, auth.as_dict(), row['conversation_id'],
                              project_id=str(row['project_id']) if row['project_id'] else None,
                              session_id=row['session_id'], turn_id=turn_id.get())

    async def approve(self, auth, args):
        from core.execution.owner import require_owner
        await require_owner(auth, 'builder.approve')
        key = request_key(args.get('request_key'))
        decision = args.get('decision')
        if decision not in {'allow_once','allow_session','allow_project','deny'}:
            raise ExecutionError('invalid_approval_decision')
        row = await self.store.approval(auth,args.get('approval_id'))
        mode = await self.store.mode(auth,str(row['conversation_id']))
        is_network = decoded(row['payload']).get('operation') == 'network_request'
        if auth.channel_principal and (decision not in {'allow_once','deny'} or is_network):
            raise ExecutionError('channel_not_allowed',403)
        if row['kind'] == 'workspace' and decision not in {'allow_once','allow_session','deny'}:
            raise ExecutionError('workspace_requires_allow_once',422)
        if decoded(row['payload']).get('operation') in {'fs_delete','checkpoint_restore'} and decision=='allow_session':
            raise ExecutionError('destructive_action_requires_allow_once',422)
        if decision == 'allow_project' and not is_network:
            raise ExecutionError('invalid_approval_decision')
        if is_network and (row['project_id'] != mode['project_id'] or row['session_id'] != mode['session_id']):
            raise ExecutionError('builder_session_expired',409)
        async with self.pool.acquire() as c, c.transaction():
            from .workspace import lock_id
            await c.execute('SELECT pg_advisory_xact_lock($1::bigint)',lock_id(auth,row['conversation_id']))
            mode = await self.store.mode(auth,str(row['conversation_id']),connection=c)
            row = dict(await c.fetchrow('SELECT * FROM builder_approvals WHERE id=$1 FOR UPDATE',row['id']))
            parked = row.get('parked_at') is not None
            if parked and row['state'] == 'pending' and not row['decision_key']:
                # O1: a parked approval outlives its Builder session, but not a project
                # switch or a sign-in change. Void it with a notice; nothing runs.
                void = await self.parked_void(row, mode, auth)
                if void:
                    result = {'status':'expired','approval_id':row['id'],'error':{'code':void[0]},'detail':void[1],'end_turn':True}
                    await c.execute('''UPDATE builder_approvals SET state='expired',result=$2::jsonb,decision_key=$3,
                        decision_hash=$4,park_outcome='voided',wake_due_at=$5 WHERE id=$1''',
                        row['id'],canonical(result),key,digest(args),time.time())
                    row.update(state='expired',result=result,decision_key=key,decision_hash=digest(args))
            # A workspace switch always invalidates pending approvals. A session end
            # keeps allow_once/deny usable (preimage checks guard stale diffs), but a
            # session allowance may only be granted inside the live session.
            if row['state'] == 'pending' and (row['project_id'] != mode['project_id'] or
                    (decision == 'allow_session' and row['session_id'] != mode['session_id'])):
                raise ExecutionError('builder_session_expired',409)
            if row['decision_key']:
                if row['decision_key'] != key or row['decision_hash'] != digest(args):
                    raise ExecutionError('idempotency_conflict',409)
            elif row['state'] == 'pending':
                state = 'denied' if decision=='deny' else 'allowed'
                if row['expires_at'] <= time.time():
                    state = 'expired'
                await c.execute('''UPDATE builder_approvals SET state=$2,decision_key=$3,decision_hash=$4,decided_at=CASE WHEN $2 <> 'expired' THEN now() END
                    WHERE id=$1''',row['id'],state,key,digest(args))
                row.update(state=state, decision_key=key, decision_hash=digest(args))
                if parked and state != 'allowed':
                    # Denied (or answered after its deadline): the decision itself owes the wake.
                    await c.execute('''UPDATE builder_approvals SET park_outcome=$2,wake_due_at=$3,
                        result=COALESCE(result,$4::jsonb) WHERE id=$1''',row['id'],
                        'denied' if state=='denied' else 'auto_denied',time.time(),
                        canonical({'status':state,'approval_id':row['id'],'end_turn':True,
                                   **({'error':{'code':'approval_parked_expired'}} if state=='expired' else {})}))
                if state == 'allowed' and decision == 'allow_session' and row['kind']=='workspace':
                    await c.execute('UPDATE builder_approvals SET task_authorized=TRUE WHERE id=$1',row['id'])
                    row['task_authorized']=True
                elif state == 'allowed' and decision == 'allow_session':
                    from .network import network_key
                    detail = decoded(row['detail'])
                    keys = [network_key(detail['domain'],detail['method'])] if is_network else allowance_keys(row['kind'],detail)
                    if row['kind']=='command':
                        # This marker suppresses only the extra no-version question.
                        # decide() still requires the normal command scope.
                        keys.append(NO_VERSION_ALLOWANCE)
                    for key_value in set(keys):
                        await c.execute('''INSERT INTO builder_allowances VALUES($1,$2,$3,$4,$5) ON CONFLICT DO NOTHING''',
                            auth.lane,auth.owner,row['conversation_id'],mode['session_id'],key_value)
                if state == 'allowed' and decision == 'allow_project':
                    await self.network.update_project(c,auth,row['project_id'],[decoded(row['detail'])['domain']])
        if is_network:
            return {'approval_id':row['id'],'state':row['state'],'result_ref':row['id']}
        if row['state'] == 'allowed' and mode.get('workflow_run_id'):
            # Persist the owner's decision here. Only the live controller may
            # dispatch, after revalidating its run, stage, mode and generation.
            return {'approval_id':row['id'],'state':'allowed','result_ref':row['id']}
        if row['state'] == 'allowed':
            if parked:
                result = await self.execute_parked(auth,row)
            else:
                result = await self.execute(auth,row)
            return {'approval_id':row['id'],'state':'allowed','result_ref':row['id'],'result':result,
                    'execution_state':'failed' if result.get('status') in {'failed','refused'} else
                    'completed' if result.get('status') in {'completed','succeeded'} else result.get('status','unknown')}
        if parked:
            from core.execution.parking import deliver_soon
            await deliver_soon(self.pool,'approval',row['id'])
        return {'approval_id':row['id'],'state':row['state']}

    async def parked_void(self, row, mode, auth):
        if row['project_id'] != mode['project_id']:
            return ('builder_project_changed','This conversation moved to another project while the approval waited. Nothing ran; ask again.')
        context = decoded(row.get('resume_context')) or {}
        if context.get('credential_epoch') is not None and context['credential_epoch'] != auth.credential_epoch:
            return ('credential_epoch_changed','Your sign-in changed while this waited. Nothing ran; ask again.')
        return None

    async def execute_parked(self, auth, row):
        """Run an approved parked action through the normal executor, then wake its conversation.

        Only an explicit Stop cancels the wake. A refusal before
        dispatch (workspace gone, project changed, preimage changed) never runs
        anything, and an unknown outcome is never replayed.
        """
        from core.execution.parking import deliver_soon
        try:
            result = await self.execute(auth,row)
        except ExecutionError as exc:
            result = {'approval_id':row['id'],'status':'refused','error':{'code':exc.code},
                      'detail':'Approved, but it could not start; nothing ran.'}
            await self.pool.execute("""UPDATE builder_approvals SET execution_state='failed',result=$2::jsonb
                WHERE id=$1 AND execution_state='pending'""",row['id'],canonical(result))
        status = result.get('status')
        owed = await self.pool.fetchval('''UPDATE builder_approvals SET park_outcome=$2,wake_due_at=$3
            WHERE id=$1 AND parked_at IS NOT NULL AND park_outcome IS NULL
            AND resume_context->>'stopped_by_user' IS DISTINCT FROM 'true' RETURNING id''',row['id'],
            'allowed' if status in {'completed','succeeded'} else 'failed',time.time())
        if owed:
            await deliver_soon(self.pool,'approval',row['id'])
        return result

    @asynccontextmanager
    async def dispatch_scope(self, auth, approval, row, root):
        from .workspace import lock_id
        from core.execution.workflow_context import current, mutation_lock, writer_guard
        workflow = current.get()
        async with self.pool.acquire() as c, c.transaction():
            await c.execute('SELECT pg_advisory_xact_lock($1::bigint)',lock_id(auth,approval['conversation_id']))
            await c.execute('SELECT pg_advisory_xact_lock($1::bigint)',mutation_lock(auth,row['project_id']))
            live = await c.fetchrow('''SELECT * FROM builder_modes WHERE lane=$1 AND owner=$2
                AND conversation_id=$3''',auth.lane,auth.owner,approval['conversation_id'])
            if (not live or live['project_id'] != approval['project_id'] or live['session_id'] != row['session_id']
                    or live['session_until'] <= time.time() or self.workspace(auth,live) != root):
                raise ExecutionError('builder_session_expired',409)
            await writer_guard(c,auth,row['project_id'],run_id=workflow.row['id'] if workflow else None,
                               generation=workflow.row['generation'] if workflow else None)
            if workflow:
                await workflow.controller.validate(workflow,tools=True)
            yield c

    @asynccontextmanager
    async def saving(self, auth, row, approval, writer):
        import threading
        from .versions import cancelled
        event = threading.Event()
        token = cancelled.set(event)

        async def monitor():
            start = time.monotonic()
            refresh = start + 2
            while True:
                await asyncio.sleep(.5)
                lease = await self.pool.fetchrow('''SELECT session_id,session_until FROM builder_modes
                    WHERE lane=$1 AND owner=$2 AND conversation_id=$3''',auth.lane,auth.owner,row['conversation_id'])
                if not lease or lease['session_id'] != row['session_id'] or lease['session_until'] <= time.time():
                    event.set()
                    return
                if time.monotonic() >= refresh:
                    if refresh == start + 2 and writer:
                        # A frame every app version knows. A new tool phase would end the running step.
                        writer({'type':'builder_wait','approval_id':approval['id'],'conversation_id':str(row['conversation_id']),
                                'agent':'builder','waiting':False,'detail':SAVING})
                    await self.pool.execute("""UPDATE builder_approvals SET execution_until=$2,
                        result=COALESCE(result,$3::jsonb) WHERE id=$1 AND execution_state='running'""",
                        approval['id'],time.time()+120,canonical({'status':'running','detail':SAVING}))
                    refresh = time.monotonic()+20

        task = asyncio.create_task(monitor())
        try:
            yield
        finally:
            event.set()
            cancelled.reset(token)
            task.cancel()
            await asyncio.gather(task,return_exceptions=True)

    async def ask_without_version(self, auth, row, approval, command):
        from .policy import read_only_command
        if approval.get('decision_key') or row['mode']=='yolo' or read_only_command(command):
            return False
        if NO_VERSION_ALLOWANCE in await self.store.allowances(auth,row):
            return False
        run = row.get('workflow_run_id')
        if run and await self.pool.fetchval("""SELECT EXISTS(SELECT 1 FROM builder_approvals
                WHERE lane=$1 AND owner=$2 AND detail->>'version_run'=$3
                AND decision_key IS NOT NULL AND state='allowed')""",auth.lane,auth.owner,str(run)):
            return False
        return True

    async def execute(self, auth, approval, *, writer=None):
        if approval['execution_state'] in {'completed','failed','stopped','unknown'}:
            return decoded(approval['result']) or {'status':'unknown','approval_id':approval['id'],'end_turn':True}
        if approval.get('kind') == 'workspace':
            from .workspace import execute
            return await execute(self,auth,approval)
        row = await self.store.mode(auth,str(approval['conversation_id']))
        # A parked approval carries its own authority snapshot (O1): a Builder
        # session rotation while it waited does not void it; a project switch does.
        same_session = approval.get('parked_at') is not None or row['session_id'] == approval['session_id']
        if row['project_id'] != approval['project_id'] or not same_session:
            raise ExecutionError('builder_session_expired',409)
        if approval['expires_at'] <= time.time() and approval['execution_state'] == 'pending':
            raise ExecutionError('approval_expired',409)
        root = self.workspace(auth,row)
        if root is None:
            raise ExecutionError('workspace_unavailable',409)
        # Serialize all Builder mutations of the same project, across sessions.
        # Claim commits before dispatch; a crash leaves running/unknown and is
        # never automatically replayed as a second command.
        payload = decoded(approval['payload'])
        bound = payload['args'].get('timeout_s',COMMAND_DEFAULT_TIMEOUT) if payload['operation']=='shell_run' else 30
        claimed = await self.pool.fetchval("UPDATE builder_approvals SET execution_state='running',execution_until=$2 WHERE id=$1 AND state='allowed' AND execution_state='pending' RETURNING id",approval['id'],time.time()+bound+90)
        if not claimed:
            current = await self.store.approval(auth,approval['id'])
            return decoded(current['result']) or {'status':current['execution_state'],'approval_id':approval['id']}
        context = {'row':row,'approval_id':approval['id'],'dispatched':False}
        receipt = {}
        from .version_lock import project_lock
        from .versions import Versions, DAMAGED
        from .restore import prepare, restore, interrupted
        restoring = payload['operation'] == 'checkpoint_restore'
        try:
            async with AsyncExitStack() as stack:
                async with self.saving(auth, row, approval, writer):
                    await stack.enter_async_context(project_lock(auth.lane,auth.owner,row['project_id']))
                    # Check the binding before reading and again under the dispatch
                    # locks. A Stop or workspace switch during capture revokes it.
                    async with self.dispatch_scope(auth, approval, row, root):
                        pass
                    ref = spool = plan = None
                    if restoring:
                        import tempfile
                        ref = await self.store.snapshot(auth,row,payload['args']['checkpoint_id'])
                        versions = Versions.project(auth.lane,auth.owner,row['project_id'])
                        spool = stack.enter_context(tempfile.TemporaryFile(dir=versions.directory))
                    saved = await self.store.checkpoint(auth,row,approval['turn_id'],root,
                        restore=restoring,receipt=receipt,target=ref)
                    if restoring:
                        plan = await prepare(self,auth,row,approval,receipt,ref,spool)
                if saved is None and payload['operation']=='shell_run' and await self.ask_without_version(
                        auth,row,approval,payload['args']['command']):
                    detail = decoded(approval['detail'])
                    detail['no_backup'] = True
                    detail.pop('allowed_by', None)
                    if row.get('workflow_run_id'):
                        detail['version_run'] = row['workflow_run_id']
                    if receipt.get('warning'):
                        detail['version_notice'] = receipt['warning']
                    await self.pool.execute("""UPDATE builder_approvals SET state='pending',execution_state='pending',
                        execution_until=NULL,result=NULL,detail=$2::jsonb
                        WHERE id=$1 AND execution_state='running' AND decision_key IS NULL""",
                        approval['id'],canonical(detail))
                    return {'status':'needs_approval'}
                if 'preimage' in payload:
                    await asyncio.to_thread(files.check_preimage, root, payload['operation'],
                                            payload['args']['path'], payload['preimage'])
                    payload['args'] = {**payload['args'],'_preimage':payload['preimage']}
                await self.pool.execute("""UPDATE builder_approvals SET execution_until=$2
                    WHERE id=$1 AND execution_state='running'""",approval['id'],time.time()+bound+90)
                async with self.dispatch_scope(auth, approval, row, root) as c:
                    approval_progress(writer, approval, 'running')
                    token = execution.set(context)
                    try:
                        if restoring:
                            result = await restore(self,auth,row,root,approval,receipt,ref,plan,spool)
                        else:
                            result = await self.worker_for_task(auth,root,payload['operation'],payload['args'],row)
                    finally:
                        execution.reset(token)
                    failed = result.get('exit_code',0)!=0 or bool(result.get('error'))
                    state = 'stopped' if result.get('status')=='stopped' else 'failed' if failed else 'completed'
                    if state == 'stopped' and payload['operation'] == 'shell_run' and result.get(
                            'started', bool(result.get('execution_ids'))):
                        result['detail'] = 'The command had already started. It may have changed files. Say "go back" to undo.'
                        if saved:
                            try:
                                ref = await self.store.snapshot(auth,row,saved,connection=c)
                                def compare():
                                    history = Versions.project(auth.lane,auth.owner,row['project_id'])
                                    return history.difference_count(root,ref)
                                count = await asyncio.to_thread(compare)
                            except Exception:
                                count = None  # Optional evidence must never replace the stop receipt.
                            if count is not None:
                                noun = 'file differs' if count == 1 else 'files differ'
                                result['detail'] += f' {count} {noun} from the saved version.'
                    result = {'approval_id':approval['id'],**result,**receipt,'status':state}
                    await c.execute("UPDATE builder_approvals SET execution_state=$3,result=$2::jsonb WHERE id=$1",approval['id'],canonical(result),state)
                if context.get('stopped'):
                    context['stored'] = True
                    raise context['stopped']
                return result
        except BaseException as exc:
            if context.get('stored'):
                raise  # The reply was stopped. What really happened is already in the record.
            receipt.pop('current', None)
            if not context['dispatched'] and isinstance(exc,asyncio.CancelledError):
                stopped = {'status':'stopped','detail':'Stopped before changing the files.',**receipt}
                await self.pool.execute("UPDATE builder_approvals SET execution_state=$3,result=$2::jsonb WHERE id=$1",
                                        approval['id'],canonical(stopped),'stopped')
                raise
            if not context['dispatched'] and isinstance(exc,(ExecutionError,ResourceError)):
                result={'approval_id':approval['id'],'status':'refused','error':{'code':exc.code},**receipt}
                if getattr(exc,'diagnostics',None):result['diagnostics']=exc.diagnostics
                if exc.code == 'checkpoint_unavailable':
                    result['detail'] = (exc.detail or 'Could not save the current files.') + ' Nothing was restored.'
                if exc.code in ('checkpoint_damaged','history_git_failed','history_special_file','checkpoint_digest_conflict'):
                    result['detail'] = DAMAGED
                if exc.code == 'task_stopped':
                    result.update(status='stopped',started=False,detail='Stopped before changing the files.')
                if exc.code == 'builder_preimage_changed' and payload['operation']=='checkpoint_restore':
                    result['detail'] = 'The files changed since the preview. Review the changes again.'
                if exc.code == 'task_stopped':
                    await self.pool.execute("UPDATE builder_approvals SET execution_state=$3,result=$2::jsonb WHERE id=$1",
                                            approval['id'],canonical(result),'stopped')
                else:
                    await self.pool.execute("UPDATE builder_approvals SET execution_state='failed',result=$2::jsonb WHERE id=$1",approval['id'],canonical(result))
                return result
            unknown = {**receipt,'status':'unknown','approval_id':approval['id'],'error':{'code':'builder_outcome_unknown'},
                    'end_turn':True,'detail':'Execution receipt unavailable. Inspect this approval; do not repeat the action.'}
            if 'rollback_checkpoint_id' in receipt:
                unknown['detail'] = interrupted(receipt)
            await self.pool.execute("UPDATE builder_approvals SET execution_state='unknown',result=$2::jsonb WHERE id=$1",approval['id'],canonical(unknown))
            if not isinstance(exc,Exception):
                raise
            return unknown

    async def worker_for_task(self, auth, root, operation, args, row):
        task = asyncio.create_task(self.worker(auth,root,operation,args))

        async def stop():
            task.cancel()
            try:
                # If completion won the race, retain its actual receipt.
                return await task
            except asyncio.CancelledError as exc:
                if getattr(exc,'worker_cleanup',None)!='idle_proved':
                    raise ExecutionError('builder_stop_outcome_unknown',503) from None
                return {'status':'stopped','end_turn':True,'cleanup':'idle_proved',
                        'started':getattr(exc,'worker_started',bool(exc.execution_ids)),
                        'execution_ids':exc.execution_ids,'error':{'code':'task_stopped'}}
        try:
            while True:
                done, _ = await asyncio.wait({task},timeout=.5)
                if done:
                    return await task
                lease = await self.pool.fetchrow('''SELECT session_id,session_until FROM builder_modes
                    WHERE lane=$1 AND owner=$2 AND conversation_id=$3''',auth.lane,auth.owner,row['conversation_id'])
                live = lease and lease['session_id']==row['session_id'] and lease['session_until']>time.time()
                from core.execution.owner import owner_mapping, check_epoch
                if live and owner_mapping(auth.owner):
                    try:await check_epoch(auth)
                    except ExecutionError:live=False
                if not live:
                    return await stop()
        except asyncio.CancelledError as exc:
            # Stop ended the whole reply. Store what the worker proves first, then end.
            context = execution.get()
            if context is None or task.done():
                raise
            try:
                result = await stop()
            except Exception:
                raise exc from None
            context['stopped'] = exc
            return result
        finally:
            if not task.done():
                task.cancel()
                await asyncio.gather(task,return_exceptions=True)

    async def worker(self, auth, root, operation, args):
        from core.execution.workflow_context import current as workflow_current
        workflow = workflow_current.get()
        from core.worker.client import execute_async
        from core.execution.jobs import JobContext, job_context
        from contextlib import AsyncExitStack
        network = None
        async with AsyncExitStack() as stack:
            if operation == 'shell_run' and not (workflow and workflow.spec.get('deterministic_check')):
                from core.worker.client import configuration
                from core.worker.contract import WorkerUnavailable
                from .network_client import JobNetwork
                context = execution.get()
                if context is None:
                    raise ExecutionError('builder_context_unavailable',503)
                try:
                    network = await stack.enter_async_context(JobNetwork(self,auth,context['row'],args['command'],
                        context['approval_id'],configuration(),args.get('timeout_s',COMMAND_DEFAULT_TIMEOUT)))
                except (OSError,ValueError,KeyError,asyncio.TimeoutError,WorkerUnavailable):
                    raise ExecutionError('builder_proxy_unavailable',503) from None
            payload = canonical({'adapter':'builder-command/1','operation':operation,'args':args,
                'network':bool(network),**({'proxy_url':network.url} if network else {})})
            if len(payload.encode()) > 900000:
                raise ExecutionError('builder_request_too_large',413)
            from core.execution.workflow_context import current as workflow_current
            workflow = workflow_current.get()
            with job_context(JobContext(auth.owner,auth.actor,'builder:'+auth.owner,auth.boundary,
                    workflow.row['id'] if workflow else None,workflow.row['generation'] if workflow else None,
                    workflow_child_id=workflow.stage.get('child_id') if workflow else None)):
                # Proxy setup and payload validation cannot have run the command.
                # Once submission begins, failures still require an unknown receipt.
                context = execution.get()
                if context is not None:
                    context['dispatched'] = True
                receipt = await execute_async('builder',cwd=root,input=payload,
                            timeout=args.get('timeout_s',COMMAND_DEFAULT_TIMEOUT) if operation=='shell_run' else 30, output_limit=128*1024)
        if not isinstance(receipt, dict) or receipt.get('cleanup') != 'idle_proved':
            raise ExecutionError('builder_cleanup_unproved',503)
        out = receipt.get('stdout',b'')
        err = receipt.get('stderr',b'')
        if isinstance(out,bytes): out=out.decode('utf-8','replace')
        if isinstance(err,bytes): err=err.decode('utf-8','replace')
        if network:
            out, err = out.replace(network.token,'[job-token]'), err.replace(network.token,'[job-token]')
        result = {'exit_code':receipt['returncode'],'stdout':out,'stderr':err,
                  'duration':receipt.get('execution_seconds',0),'truncated':receipt.get('reason')=='output_limit',
                  'network':bool(network),'execution_id':receipt.get('execution_id'),'cleanup':receipt['cleanup']}
        if receipt.get('reason') in {'timeout','cancelled','output_limit'}:
            result['termination']=receipt['reason']
            if receipt['reason']=='cancelled' and operation=='shell_run':
                result.update(status='stopped',started=result['duration']>0,end_turn=True)
            if receipt['reason']=='timeout':result['error']={'code':'execution_timed_out'}
        if network:
            result.update(job_id=network.job_id,network_log=network.events,approvals=network.approvals)
        if operation != 'shell_run':
            try:
                value = json.loads(out)
                if not isinstance(value, dict) or value.get('adapter') != 'builder-command/1': raise ValueError()
                data = value.get('result', {})
                if not isinstance(data, dict): raise ValueError()
                result.update(data)
                if value.get('error'):result['error']={'code':value['error']}
                if isinstance(value.get('diagnostics'),dict):result['diagnostics']=value['diagnostics']
            except (ValueError,TypeError):
                result['error']={'code':'invalid_builder_receipt'}
        return result


async def invoke(operation, args):
    from core.execution.chat_context import current
    from core.execution.chat_records import POOL
    from core.tools.ask import _writer
    from core.execution.workflow_context import current as workflow_current
    workflow = workflow_current.get()
    if workflow:
        return canonical(await workflow.builder_tool(operation,args,_writer.get()))
    context = current.get()
    if not context or context['face_id']!='builder' or context['exp'] <= time.time() or POOL is None:
        return canonical({'status':'refused','error':{'code':'builder_context_unavailable'}})
    auth = Authority(**context['authority'])
    from core.execution.owner import check_epoch
    try:
        await check_epoch(auth)
        result = await Builder(POOL).tool(auth,context['conversation_id'],operation,args,writer=_writer.get())
        return canonical(result)
    except (ExecutionError,ResourceError) as exc:
        detail = getattr(exc,'detail',None)
        return canonical({'status':'refused', **({'message':ARCHIVED} if detail == ARCHIVED else {}),
            'error':{'code':exc.code,
            **({'detail':detail} if isinstance(detail,str) else {})}})
