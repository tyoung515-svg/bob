"""Controller-only child records. All methods use their caller's transaction.

The run lock serializes admission, charge and finish; no transport is called here.
Calls use Budgets._chain, including its durable delegated arithmetic.
"""
from copy import deepcopy
from datetime import datetime
import json
import uuid

from .limits import value, SPECS
from .models import ExecutionError, canonical, digest


SENTENCES = {
    'run_required': 'Start a workflow run before changing files or running commands.',
    'spawn_role_denied': 'This agent cannot start children in this run.',
    'child_not_granted': "That child agent was not included in this run's grant.",
    'binding_unavailable': 'The granted child model is unavailable; choose a new proposal.',
    'child_scope_denied': "The child workspace exceeds the parent's granted scope.",
    'child_mode_denied': 'A child cannot use a more permissive Builder mode than its parent.',
    'child_tool_denied': "That tool is outside this child's grant.",
    'child_network_denied': 'The child requested network access its parent does not have.',
    'allocation_shortfall': 'The parent has insufficient remaining budget for this child.',
    'grant_expired': 'The run grant has expired.',
    'grant_revoked': 'The run grant was revoked.',
    'run_paused': 'Resume the run before starting more work.',
    'run_stopped': 'This run has been stopped; no further child work can start.',
    'receipt_storage_unavailable': 'The child could not start because its execution record could not be saved.',
    'wait_capacity': 'Waiting for an existing question to be resolved before starting another child.',
}


def refuse(code):
    raise ExecutionError(code, 409, SENTENCES[code])


def decode(row):
    if row is None: return None
    row = dict(row)
    for k in ('binding','authority','allocation','spawn_receipt','terminal_receipt','worker_execution_ids'):
        if isinstance(row.get(k), str): row[k] = json.loads(row[k])
    return row


def child_authority(record, spec, face):
    """Derive, never accept child-supplied authority or a different identity."""
    from .agent_turn import READ_TOOLS, REVIEWER_READ_TOOLS, BUILDER_EFFECTS
    coverage = record['coverage']
    tools = set(READ_TOOLS)
    if face == 'reviewer': tools = set(REVIEWER_READ_TOOLS) | {'bob_guide','ask_operator','skill_list','skill_view'}
    if face == 'researcher': tools -= {'fs_list','fs_read','fs_search','preview_file','checkpoint_list'}
    if face == 'builder' and spec.get('access') == 'write':
        tools |= BUILDER_EFFECTS
    ops = coverage['authority']['workspace_ops']
    for name, op in [('fs_write','write'),('fs_edit','edit'),('fs_delete','write'),('fs_move','write'),('checkpoint_restore','write'),('shell_run','check')]:
        if op not in ops: tools.discard(name)
    frozen = record['resolved']['faces'][face]['definition']
    tools &= set(frozen.get('allowed_tools', []))
    if face=='reviewer': tools.add('ask_operator')
    return dict(scope=deepcopy(record['initiator']['scope']), workspace=deepcopy(coverage['workspace']),
                mode=coverage['run_mode'], tools=sorted(tools),
                # A child follows the project's current network settings, as a stage does.
                network={'policy':'project'},
                workspace_ops=list(ops), access=spec.get('access','read'))


def validate_child(record, child, spec, *, binding=None, now=None):
    w = record['run']; coverage = record['coverage']
    if not w.get('grant'): refuse('run_required')
    if w['status'] in {'stopping','stopped'}: refuse('run_stopped')
    if w['status'] in {'pausing','paused'}: refuse('run_paused')
    if w['status'] in {'completed','expired','failed','blocked','unknown'}: refuse('run_stopped')
    if not w['grant']['active']: refuse('grant_revoked')
    now = now or datetime.now(child['expires_at'].tzinfo)
    if child['expires_at'] <= now: refuse('grant_expired')
    limit = min(value('workflow.child_depth'), coverage['limits'].get('child_depth', SPECS['workflow.child_depth']['old_default']))
    if child['depth'] > limit:
        raise ExecutionError('spawn_depth_limit',409,f'This run allows children only to depth {limit}.')
    alias = child['agent_alias']
    if alias not in coverage['bindings'] or alias != spec['agent']: refuse('child_not_granted')
    if child['face'] != coverage['definition']['agents'][alias]['face_id']: refuse('child_not_granted')
    frozen = coverage['bindings'][alias]
    for candidate in (child['binding'], binding if binding is not None else frozen):
        if not candidate or not candidate.get('runnable') or any(candidate.get(k) != frozen.get(k)
                for k in ('binding_id','backend','model','model_identity','family')):
            refuse('binding_unavailable')
    expected = child_authority(record, spec, child['face']); actual = child['authority']
    if actual['scope'] != expected['scope'] or actual['workspace'] != expected['workspace']:
        refuse('child_scope_denied')
    if actual['mode'] != expected['mode'] or actual['mode'] not in {'auto','approve'}: refuse('child_mode_denied')
    if not set(actual['tools']) <= set(expected['tools']) or not set(actual['workspace_ops']) <= set(expected['workspace_ops']):
        refuse('child_tool_denied')
    if actual['access'] == 'write' and expected['access'] != 'write': refuse('child_scope_denied')
    if actual['network'] != expected['network']: refuse('child_network_denied')
    run_expiry = datetime.fromisoformat(w['grant']['expires_at'].replace('Z','+00:00'))
    if child['expires_at'] > run_expiry: refuse('grant_expired')
    if child['grant_id'] != w['grant']['id'] or child['grant_revision'] != w['grant'].get('revision',1):
        refuse('grant_revoked')
    if digest(actual) != child['authority_digest']: refuse('child_scope_denied')
    if not child.get('spawn_receipt'): refuse('receipt_storage_unavailable')


class WorkflowChildren:
    async def wf_run_spend(self,c,auth,record):
        keys=(auth.lane,auth.owner,record['run']['id'])
        calls=await c.fetchrow('SELECT * FROM agent_budget_accounts WHERE lane=$1 AND owner=$2 AND run_id=$3',*keys)
        root=await c.fetchrow("SELECT * FROM agent_budget_allocations WHERE lane=$1 AND owner=$2 AND run_id=$3 AND id='root'",*keys)
        jobs=await c.fetchrow('SELECT * FROM run_job_accounts WHERE lane=$1 AND owner=$2 AND run_id=$3',*keys)
        holds=await c.fetchrow('''SELECT coalesce(sum((allocation->>'job_seconds')::double precision-job_seconds_used-job_seconds_held),0) AS seconds,
            coalesce(sum((allocation->>'job_attempts')::bigint-job_attempts),0)::bigint AS attempts
            FROM workflow_children WHERE lane=$1 AND owner=$2 AND run_id=$3 AND released_at IS NULL''',*keys)
        unknown=await c.fetchrow('''SELECT count(*) FILTER(WHERE outcome='unknown') AS attempts,
            coalesce(sum(coalesce(budget_hold_seconds,effective_seconds)) FILTER(WHERE outcome='unknown'),0) AS seconds,
            count(*) FILTER(WHERE outcome='queued' AND workflow_child_id IS NULL) AS queued
            FROM worker_job_attempts WHERE lane=$1 AND owner=$2 AND run_id=$3''',*keys)
        def resource(allocated,spent,reserved,uncertain):
            return dict(allocated=allocated,spent=spent,reserved=reserved,unknown=uncertain,
                        available=allocated-spent-reserved-uncertain,returned=0)
        return dict(calls=resource(calls['call_limit'],calls['consumed']-calls['unknown_calls'],root['reserved']+root['delegated'],calls['unknown_calls']),
            job_attempts=resource(jobs['max_job_attempts'],jobs['dispatched']-unknown['attempts'],holds['attempts']+unknown['queued'],unknown['attempts']),
            job_seconds=resource(jobs['job_seconds_budget'],jobs['seconds_used'],jobs['seconds_held']-unknown['seconds']+holds['seconds'],unknown['seconds']),
            active_seconds=resource(record['run']['budget']['limit']['active_seconds'],record['run']['budget']['active_seconds'],0,0))

    async def wf_child(self,c,keys,identifier):
        return decode(await c.fetchrow('SELECT * FROM workflow_children WHERE lane=$1 AND owner=$2 AND run_id=$3 AND id=$4',*keys,identifier))

    async def wf_spawn_child(self,c,row,record,stage,spec,unit,binding,request_key,task_inputs=None):
        """Called under fence -> pools -> fenced run, then grant -> budgets.

        Every request, including a replay, is serialized by that run row. The
        receipt is an outbox intent, not permission to replay an in-flight call.
        """
        keys = (row['lane'],row['owner'],row['id'])
        payload = dict(stage=stage['key'],spec=spec,unit=unit,binding=binding,inputs=task_inputs or {},
                       original_inputs=record['coverage']['inputs'],evidence_digests=record['coverage'].get('evidence_digests',{}))
        previous = decode(await c.fetchrow('SELECT * FROM workflow_children WHERE lane=$1 AND owner=$2 AND run_id=$3 AND request_key=$4',*keys,request_key))
        if previous:
            if previous['request_digest'] != digest(payload): raise ExecutionError('idempotency_conflict',409)
            return previous
        grant = await self._grant(c,row)
        if not grant: refuse('grant_revoked')
        await c.fetchrow('SELECT id,revision FROM agent_execution_grants WHERE lane=$1 AND owner=$2 AND id=$3 FOR UPDATE',keys[0],keys[1],grant['id'])
        await self.check_policy(c,row)
        root = (await self._chain(c,keys,'root'))[0]
        jobs = await c.fetchrow('SELECT * FROM run_job_accounts WHERE lane=$1 AND owner=$2 AND run_id=$3 FOR UPDATE',*keys)
        # Occupancy is open waits plus unused per-child reservations. An open
        # child question uses its reservation, rather than counting twice.
        occupied = await self.wf_wait_occupancy(c,keys)
        if occupied >= value('workflow.wait_capacity'): return None
        holds = await c.fetchrow('''SELECT coalesce(sum((allocation->>'job_seconds')::double precision-job_seconds_used-job_seconds_held),0) AS seconds,
            coalesce(sum((allocation->>'job_attempts')::bigint-job_attempts),0)::bigint AS attempts
            FROM workflow_children WHERE lane=$1 AND owner=$2 AND run_id=$3 AND released_at IS NULL''',*keys)
        allocation = dict(calls=root['allowance']-root['consumed']-root['reserved']-root['delegated'],
            job_seconds=max(0,jobs['job_seconds_budget']-jobs['seconds_used']-jobs['seconds_held']-holds['seconds']),
            job_attempts=max(0,jobs['max_job_attempts']-jobs['dispatched']-holds['attempts']),
            active_seconds=max(0,record['run']['budget']['limit']['active_seconds']-record['run']['budget']['active_seconds']))
        if allocation['calls'] <= 0 or allocation['active_seconds'] <= 0: refuse('allocation_shortfall')
        identifier = uuid.uuid4().hex
        attempt = await c.fetchval('SELECT coalesce(max(attempt),0)+1 FROM workflow_children WHERE lane=$1 AND owner=$2 AND run_id=$3 AND stage_key=$4',*keys,stage['key'])
        face = record['coverage']['definition']['agents'][spec['agent']]['face_id']
        authority = child_authority(record,spec,face)
        parent = next(s for s in record['run']['stages'] if s['key']==stage['foreach_parent'])
        receipt = dict(id=uuid.uuid4().hex,child_id=identifier,request_key=request_key,state='queued',spawn_source='controller',
                       agent=spec['agent'],binding=binding,task_digest=digest(payload),allocation=allocation,
                       grant_id=grant['id'],grant_revision=grant['revision'])
        child = dict(id=identifier,stage_key=stage['key'],ordinal=stage['ordinal'],parent_step=parent['ordinal'],
            parent_child_id=None,depth=1,unit_id=unit['id'],attempt=attempt,agent_alias=spec['agent'],face=face,
            binding=binding,authority=authority,authority_digest=digest(authority),allocation=allocation,
            grant_id=grant['id'],grant_revision=grant['revision'],generation=row['generation'],
            expires_at=datetime.fromisoformat(record['run']['grant']['expires_at'].replace('Z','+00:00')),spawn_receipt=receipt)
        validate_child(record,child,spec,binding=binding,now=await self.wf_clock(c))
        # Same arithmetic as Budgets.suballocate; transaction is the caller's.
        await c.execute('UPDATE agent_budget_allocations SET delegated=delegated+$4 WHERE lane=$1 AND owner=$2 AND run_id=$3 AND id=\'root\'',*keys,allocation['calls'])
        await c.execute('INSERT INTO agent_budget_allocations(lane,owner,run_id,id,parent_id,allowance) VALUES($1,$2,$3,$4,\'root\',$5)',*keys,identifier,allocation['calls'])
        await c.execute('''INSERT INTO workflow_children(lane,owner,run_id,id,ordinal,stage_key,parent_step,depth,unit_id,attempt,
            task_digest,task_artifact_id,acceptance_digest,evidence_digest,agent_alias,face,binding,authority,authority_digest,
            grant_id,grant_revision,generation,allocation_id,allocation,state,expires_at,request_key,request_digest,spawn_receipt)
            VALUES($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14,$15,$16,$17::jsonb,$18::jsonb,$19,$20,$21,$22,$4,$23::jsonb,'queued',$24,$25,$26,$27::jsonb)''',
            *keys,identifier,stage['ordinal'],stage['key'],parent['ordinal'],child['depth'],unit['id'],attempt,digest(payload),
            'child-task-'+identifier,digest(unit.get('acceptance')),digest(record['coverage'].get('evidence_digests',{})),
            spec['agent'],face,canonical(binding),canonical(authority),digest(authority),grant['id'],grant['revision'],row['generation'],
            canonical(allocation),child['expires_at'],request_key,digest(payload),canonical(receipt))
        await self.wf_artifact(c,self._child_auth(record),row['id'],'child-task-'+identifier,canonical(payload).encode())
        stage.update(child_id=identifier,allocation_id=identifier,child_attempt=attempt)
        await self.wf_stage(c,self._child_auth(record),row['id'],stage)
        return await self.wf_child(c,keys,identifier)

    @staticmethod
    def _child_auth(record):
        from .models import Authority
        return Authority(**record['initiator'])

    async def wf_wait_occupancy(self,c,keys):
        return await c.fetchval('''SELECT
            (SELECT count(*) FROM workflow_children WHERE lane=$1 AND owner=$2 AND run_id=$3 AND wait_reserved)
            +(SELECT count(*) FROM workflow_waits w WHERE w.lane=$1 AND w.owner=$2 AND w.run_id=$3 AND w.state='open'
              AND NOT EXISTS(SELECT 1 FROM workflow_children ch WHERE ch.lane=w.lane AND ch.owner=w.owner AND ch.run_id=w.run_id
                AND ch.ordinal=w.ordinal AND ch.wait_reserved))''',*keys)

    async def wf_validate_child(self,c,row,record,stage,spec,binding=None):
        child = await self.wf_child(c,(row['lane'],row['owner'],row['id']),stage['child_id'])
        if not child: refuse('receipt_storage_unavailable')
        validate_child(record,child,spec,binding=binding,now=await self.wf_clock(c))
        if child['generation']!=row['generation'] and child['state']=='queued' and child['started_at'] is None:
            # A task approval can release the controller lease before any turn
            # starts. Adopt that unsent intent, rather than spend another child
            # allocation or mistake an owner approval for an interrupted call.
            adopted=await c.fetchval('''UPDATE workflow_children SET generation=$5 WHERE lane=$1 AND owner=$2 AND run_id=$3 AND id=$4
                AND NOT EXISTS(SELECT 1 FROM agent_attempts WHERE lane=$1 AND owner=$2 AND run_id=$3 AND allocation_id=$4) RETURNING generation''',
                row['lane'],row['owner'],row['id'],child['id'],row['generation'])
            if adopted is not None: child['generation']=adopted
        if child['state'] not in {'queued','running','waiting'} or child['generation'] != row['generation']:
            refuse('run_stopped')
        grant = await self._grant(c,row)
        if not grant or grant['id'] != child['grant_id'] or grant['revision'] != child['grant_revision']: refuse('grant_revoked')
        return child

    async def wf_child_checkpoint(self,c,auth,run_id,stage):
        identifier = stage.get('child_id')
        if not identifier: return
        keys = (auth.lane,auth.owner,run_id)
        child = await self.wf_child(c,keys,identifier)
        if stage.get('tree_bound'):
            await c.execute('''UPDATE workflow_children SET workspace_handle=$5,base_digest=$6,result_digest=$7
                WHERE lane=$1 AND owner=$2 AND run_id=$3 AND id=$4''',*keys,identifier,
                stage.get('workspace_handle'),stage.get('base_digest'),stage.get('result_digest'))
        if child['terminal_receipt']: return
        state = stage['state']
        if state=='pending' and child['state']=='interrupted': return
        if state=='pending': state='queued'
        terminal = state in {'succeeded','failed','stopped','expired','blocked','unknown','skipped'}
        await c.execute('''UPDATE workflow_children SET state=$5,reason=$6,updated_at=clock_timestamp(),
            started_at=CASE WHEN $5='running' THEN coalesce(started_at,clock_timestamp()) ELSE started_at END,
            finished_at=CASE WHEN $7 THEN clock_timestamp() ELSE finished_at END,
            output_artifact_id=$8,output_digest=$9 WHERE lane=$1 AND owner=$2 AND run_id=$3 AND id=$4''',
            *keys,identifier,state,stage.get('reason'),terminal,stage.get('output_artifact_id'),
            digest(stage['output']) if 'output' in stage else None)
        if terminal or state == 'interrupted':
            await self.wf_finish_child(c,keys,identifier,state,stage.get('reason'),terminal=terminal)

    async def wf_finish_child(self,c,keys,identifier,state,reason=None,*,terminal=True):
        child = await self.wf_child(c,keys,identifier)
        if child['terminal_receipt']: return
        unknown = await c.fetchval('''SELECT EXISTS(SELECT 1 FROM agent_attempts WHERE lane=$1 AND owner=$2 AND run_id=$3
            AND allocation_id=$4 AND state IN ('dispatched','unknown','reserved')) OR EXISTS(
            SELECT 1 FROM worker_job_attempts WHERE lane=$1 AND owner=$2 AND run_id=$3 AND workflow_child_id=$4
            AND (outcome NOT IN ('succeeded','failed','timed_out','cancelled') OR cleanup IS DISTINCT FROM 'idle_proved'))''',*keys,identifier)
        if child['released_at'] is None:
            chain = await self._chain(c,keys,child['allocation_id'])
            leaf = chain[0]; unused = leaf['allowance']-leaf['consumed']-leaf['reserved']-leaf['delegated']
            for ancestor in chain[1:]:
                await c.execute('UPDATE agent_budget_allocations SET delegated=delegated-$5 WHERE lane=$1 AND owner=$2 AND run_id=$3 AND id=$4',*keys,ancestor['id'],unused)
            await c.execute('UPDATE agent_budget_allocations SET allowance=allowance-$5 WHERE lane=$1 AND owner=$2 AND run_id=$3 AND id=$4',*keys,child['allocation_id'],unused)
            await c.execute('''UPDATE workflow_children SET released_at=clock_timestamp(),wait_reserved=$5,cleanup=$6
                WHERE lane=$1 AND owner=$2 AND run_id=$3 AND id=$4''',*keys,identifier,not terminal,'unknown' if unknown else 'idle_proved')
        # Unknown charges/holds stay allocated. Interruption is a checkpoint,
        # not a success receipt; recovery always creates a new child attempt.
        if terminal:
            receipt = dict(id=uuid.uuid4().hex,child_id=identifier,state=state,reason=reason,unsettled=bool(unknown))
            await c.execute('UPDATE workflow_children SET terminal_receipt=$5::jsonb WHERE lane=$1 AND owner=$2 AND run_id=$3 AND id=$4 AND terminal_receipt IS NULL',*keys,identifier,canonical(receipt))

    async def wf_children(self,c,auth,run_id,cursor=None,limit=None):
        limit = value('workflow.child_page') if limit is None else limit
        if type(limit) is not int or not 1 <= limit <= value('workflow.child_page'): raise ExecutionError('invalid_limit')
        keys = (auth.lane,auth.owner,run_id)
        if cursor is not None and not await self.wf_child(c,keys,cursor): raise ExecutionError('invalid_cursor')
        rows = await c.fetch('''SELECT ch.*,a.allowance,a.consumed,a.reserved,a.delegated,
            (SELECT count(*) FROM agent_attempts t WHERE t.lane=ch.lane AND t.owner=ch.owner AND t.run_id=ch.run_id
                AND t.allocation_id=ch.allocation_id AND t.state='unknown') AS unknown_calls,
            (SELECT count(*) FROM worker_job_attempts j WHERE j.lane=ch.lane AND j.owner=ch.owner AND j.run_id=ch.run_id
                AND j.workflow_child_id=ch.id AND j.outcome='unknown') AS unknown_jobs
            FROM workflow_children ch JOIN agent_budget_allocations a ON (a.lane,a.owner,a.run_id,a.id)=(ch.lane,ch.owner,ch.run_id,ch.allocation_id)
            WHERE ch.lane=$1 AND ch.owner=$2 AND ch.run_id=$3 AND ($4::text IS NULL OR (ch.ordinal,ch.attempt,ch.id) >
                (SELECT o.ordinal,o.attempt,o.id FROM workflow_children o WHERE o.lane=$1 AND o.owner=$2 AND o.run_id=$3 AND o.id=$4::text))
            ORDER BY ch.ordinal,ch.attempt,ch.id LIMIT $5''',*keys,cursor,limit+1)
        counts = {r['state']:r['n'] for r in await c.fetch('SELECT state,count(*) AS n FROM workflow_children WHERE lane=$1 AND owner=$2 AND run_id=$3 GROUP BY state',*keys)}
        items = [child_view(decode(r)) for r in rows[:limit]]
        return dict(items=items,next_cursor=items[-1]['id'] if len(rows)>limit else None,total=sum(counts.values()),counts=counts)

    async def wf_child_active(self,c,record,elapsed):
        keys=(record['run']['lane'],record['run']['owner'],record['run']['id']) if 'lane' in record['run'] else (
            record['initiator']['lane'],record['initiator']['owner'],record['run']['id'])
        for stage in record['run']['stages']:
            if stage.get('child_id') and stage['state']=='running':
                await c.execute('UPDATE workflow_children SET active_seconds=active_seconds+$5 WHERE lane=$1 AND owner=$2 AND run_id=$3 AND id=$4',*keys,stage['child_id'],elapsed)


def child_view(ch):
    calls = dict(allocated=ch['allocation']['calls'],consumed=ch['consumed'],spent=ch['consumed']-ch['unknown_calls'],
                 reserved=ch['reserved']+ch['delegated'],unknown=ch['unknown_calls'],
                 available=ch['allowance']-ch['consumed']-ch['reserved']-ch['delegated'],
                 returned=ch['allocation']['calls']-ch['allowance'])
    def resource(allocated,spent,held,unknown=0):
        free = max(0,allocated-spent-held)
        return dict(allocated=allocated,spent=spent,reserved=held-unknown,unknown=unknown,
                    available=0 if ch['released_at'] else free,returned=free if ch['released_at'] else 0)
    return dict(id=ch['id'],parent=dict(step=ch['parent_step'],child_id=ch['parent_child_id']),stage_key=ch['stage_key'],
        depth=ch['depth'],unit=ch['unit_id'],attempt=ch['attempt'],agent=ch['agent_alias'],face=ch['face'],model=ch['binding'],
        state=ch['state'],reason=ch['reason'],task_digest=ch['task_digest'],authority_digest=ch['authority_digest'],
        allocation_id=ch['allocation_id'],spend=dict(calls=calls,
            job_attempts=resource(ch['allocation']['job_attempts'],ch['job_attempts']-ch['unknown_jobs'],ch['unknown_jobs'],ch['unknown_jobs']),
            job_seconds=resource(ch['allocation']['job_seconds'],ch['job_seconds_used'],ch['job_seconds_held'],ch['job_seconds_held'] if ch['unknown_jobs'] else 0),
            active_seconds=resource(ch['allocation']['active_seconds'],ch['active_seconds'],0)),
        times={k:ch[k].isoformat() if ch[k] else None for k in ('created_at','started_at','updated_at','finished_at','expires_at','released_at')},
        workspace_handle=ch['workspace_handle'],base_digest=ch['base_digest'],result_digest=ch['result_digest'],
        output_artifact_id=ch['output_artifact_id'],output_digest=ch['output_digest'],
        spawn_receipt=ch['spawn_receipt'],terminal_receipt=ch['terminal_receipt'])
