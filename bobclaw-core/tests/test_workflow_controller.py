"""Fake models, real face tool loop/Builder/file operations and controller.

The DB and isolated-worker transports are deterministic test adapters. These
tests establish controller behavior, not PostgreSQL or Linux confinement.
"""
import asyncio
from contextlib import asynccontextmanager
from copy import deepcopy
from dataclasses import replace
from datetime import datetime,timedelta,timezone
import json
import os
from pathlib import Path
from types import SimpleNamespace
import uuid

import pytest
from langchain_core.messages import AIMessage

from core.execution.models import Authority,ExecutionError,canonical,digest
from core.execution.executor import Executor
from core.execution.workflow_store import WorkflowStore
from core.execution.workflow_children import WorkflowChildren
from core.execution.workflow_context import current
from core.execution.workflows import WorkflowService,WorkflowRuntime,PREMADES,LIMITS
from core.builder.service import Builder
from core.worker.builder_runner import execute as execute_file_operation
from test_workflow_authority import MemoryStore,call,start


@pytest.fixture(autouse=True)
def mock_redis(): yield


class Database:
    """Only persistence is substituted. Unknown SQL fails the test."""
    def __init__(self,store):
        self.store=store; self.modes={}; self.approvals={}; self.conversations={}; self.history=[]
        self.consumed={}; self.attempts={}; self.hold_by_run={}; self.leases={}; self.questions={}
        self.children={}; self.allocations={}
        self.message_writes=0

    @property
    def holds(self): return sum(self.hold_by_run.values())

    @asynccontextmanager
    async def acquire(self): yield self
    @asynccontextmanager
    async def transaction(self): yield self

    async def execute(self,sql,*a):
        sql=' '.join(sql.split())
        if sql.startswith('SELECT pg_advisory'): return 'SELECT 1'
        if sql.startswith('INSERT INTO conversations'):
            self.conversations[str(a[0])]={'project_id':a[4],'owner':a[1]}; return 'INSERT 1'
        if sql.startswith('INSERT INTO messages'):
            role,content,raw=(a[2],a[3],a[4]) if len(a)==5 else ('user',a[2],a[3])
            metadata=json.loads(raw)
            existing=next((m for m in self.history if m['id']==str(a[0])),None)
            if existing:
                if ("DO UPDATE" not in sql or not existing['metadata'].get('workflow_streaming')
                        or not content.startswith(existing['content'])
                        or (content==existing['content'] and metadata['workflow_streaming'])):
                    return 'INSERT 0 0'
                existing.update(content=content,metadata=metadata)
            else:
                self.history.append({'id':str(a[0]),'conversation':str(a[1]),'role':role,
                                     'content':content,'metadata':metadata})
            self.message_writes+=1
            return 'INSERT 0 1'
        if sql.startswith('UPDATE messages SET metadata='):
            for message in self.history:
                if message['conversation']==str(a[0]) and message['metadata'].get('request_id')==a[1]:
                    if message['metadata'].get('workflow_streaming'):
                        message['metadata']['workflow_streaming']=False
                        self.message_writes+=1
            return 'UPDATE 1'
        if sql.startswith('INSERT INTO builder_modes'):
            if 'workflow_run_id' in sql:
                self.modes[str(a[2])]=dict(conversation_id=a[2],project_id=a[3],session_id=a[4],session_until=a[5],mode=a[6],
                    authority_scope=a[7],credential_epoch=a[8],workflow_run_id=a[9],workflow_generation=a[10],expires_at=None,revision=1)
            elif str(a[2]) not in self.modes:
                self.modes[str(a[2])]=dict(conversation_id=a[2],project_id=a[3],session_id=a[4],
                    session_until=a[5],mode='approve',authority_scope=None,credential_epoch=None,expires_at=None,revision=1)
            return 'INSERT 1'
        if sql.startswith('INSERT INTO builder_approvals'):
            keys=['id','lane','owner','conversation_id','project_id','session_id','turn_id','kind','mode','summary','detail','payload','expires_at','state','session_until']
            self.approvals[a[0]]={**dict(zip(keys,a)), 'execution_state':'pending','result':None,'decision_key':None,'decision_hash':None}
            return 'INSERT 1'
        if sql.startswith('UPDATE builder_approvals SET execution_until='):
            self.approvals[a[0]]['execution_until']=a[1]
            return 'UPDATE 1'
        if sql.startswith("UPDATE builder_approvals SET state='pending',execution_state='pending'"):
            self.approvals[a[0]].update(state='pending',execution_state='pending',detail=a[1])
            return 'UPDATE 1'
        if sql.startswith('UPDATE builder_approvals SET execution_state=$3'):
            self.approvals[a[0]].update(result=a[1],execution_state=a[2]); return 'UPDATE 1'
        if sql.startswith("UPDATE builder_approvals SET execution_state='failed'"):
            self.approvals[a[0]].update(result=a[1],execution_state='failed'); return 'UPDATE 1'
        if sql.startswith('UPDATE builder_approvals SET state=$2'):
            self.approvals[a[0]].update(state=a[1],decision_key=a[2],decision_hash=a[3]); return 'UPDATE 1'
        if sql.startswith("UPDATE builder_approvals SET state='expired'"):
            for v in self.approvals.values():
                if v['state']=='pending' and ('expires_at<=$4' not in sql or v['expires_at']<=a[3] or v['session_id']!=a[4]): v['state']='expired'
            return 'UPDATE 1'
        if sql.startswith("UPDATE builder_approvals SET execution_state='unknown'"): return 'UPDATE 0'
        if sql.startswith("UPDATE builder_approvals SET execution_state='stopped'"): return 'UPDATE 0'
        if sql.startswith('UPDATE builder_approvals SET task_authorized'): return 'UPDATE 1'
        if sql.startswith(('UPDATE pc_tasks','UPDATE pc_requests')): return 'UPDATE 1'
        if sql.startswith("UPDATE builder_approvals SET state='stopped'"): return 'UPDATE 1'
        if sql.startswith('INSERT INTO agent_attempts'):
            self.attempts[a[3]]={'id':a[3],'run_id':a[2],'state':'dispatched','binding':json.loads(a[6]),'allocation_id':a[9]}; return 'INSERT 1'
        if sql.startswith('UPDATE agent_attempts'):
            self.attempts[a[3]]['state']='failed' if "state='failed'" in sql else 'completed'
            if "state='failed'" in sql: self.attempts[a[3]]['failure_detail']=json.loads(a[4])
            return 'UPDATE 1'
        if sql.startswith('INSERT INTO agent_budget_allocations'):
            self.allocations[a[2],a[3]]=dict(id=a[3],parent_id='root',allowance=a[4],consumed=0,reserved=0,delegated=0); return 'INSERT 1'
        if sql.startswith('UPDATE agent_budget_allocations'):
            identifier='root' if "id='root'" in sql else a[3]
            account=self.allocations[a[2],identifier]
            if 'consumed=consumed+1' in sql:
                account['consumed']+=1; account['delegated']-=a[4]
                if identifier=='root': self.consumed[a[2]]=self.consumed.get(a[2],0)+1
            elif 'delegated=delegated+$4' in sql: account['delegated']+=a[3]
            elif 'delegated=delegated-$5' in sql: account['delegated']-=a[4]
            elif 'allowance=allowance-$5' in sql: account['allowance']-=a[4]
            else: raise AssertionError(sql)
            assert min(account['consumed'],account['delegated'],account['reserved'])>=0
            assert sum(account[k] for k in ('consumed','delegated','reserved'))<=account['allowance']
            return 'UPDATE 1'
        if sql.startswith('INSERT INTO workflow_children'):
            names=['lane','owner','run_id','id','ordinal','stage_key','parent_step','depth','unit_id','attempt','task_digest',
                'task_artifact_id','acceptance_digest','evidence_digest','agent_alias','face','binding','authority','authority_digest',
                'grant_id','grant_revision','generation','allocation','expires_at','request_key','request_digest','spawn_receipt']
            ch=dict(zip(names,a))
            for k in ('binding','authority','allocation','spawn_receipt'): ch[k]=json.loads(ch[k])
            ch.update(allocation_id=ch['id'],state='queued',reason=None,parent_child_id=None,
                created_at=datetime.now(timezone.utc),updated_at=datetime.now(timezone.utc),started_at=None,finished_at=None,
                released_at=None,wait_reserved=True,terminal_receipt=None,output_artifact_id=None,output_digest=None,
                workspace_handle=None,base_digest=None,result_digest=None,job_attempts=0,job_seconds_used=0,job_seconds_held=0,active_seconds=0)
            self.children[ch['id']]=ch; return 'INSERT 1'
        if sql.startswith('UPDATE workflow_children'):
            ch=self.children[a[3]]
            if 'SET workspace_handle=$5' in sql:
                ch.update(workspace_handle=a[4],base_digest=a[5],result_digest=a[6])
            elif 'SET state=$5' in sql:
                ch.update(state=a[4],reason=a[5],output_artifact_id=a[7],output_digest=a[8])
                if a[4]=='running': ch['started_at']=ch['started_at'] or datetime.now(timezone.utc)
                if a[6]: ch['finished_at']=datetime.now(timezone.utc)
            elif 'SET released_at=' in sql: ch.update(released_at=datetime.now(timezone.utc),wait_reserved=a[4],cleanup=a[5])
            elif 'SET terminal_receipt=' in sql: ch['terminal_receipt']=json.loads(a[4])
            elif 'SET active_seconds=' in sql: ch['active_seconds']+=a[4]
            elif 'SET wait_reserved=FALSE' in sql: ch['wait_reserved']=False
            else: raise AssertionError(sql)
            return 'UPDATE 1'
        if sql.startswith('UPDATE agent_budget_accounts'): return 'UPDATE 1'
        if sql.startswith('UPDATE agent_pool_holds'): self.hold_by_run[a[2]]-=1; return 'UPDATE 1'
        if sql.startswith('UPDATE agent_call_pools'): return 'UPDATE 1'
        if sql.startswith('INSERT INTO workflow_workspace_leases'):
            self.leases[a[2]]={'run_id':a[3],'stage_key':a[4],'generation':a[5],'quarantined':False}; return 'INSERT 1'
        if sql.startswith('DELETE FROM workflow_workspace_leases'):
            self.leases={k:v for k,v in self.leases.items() if v['run_id']!=a[2]}; return 'DELETE 1'
        if sql.startswith('UPDATE agent_execution_grants'): self.store.revoked.add(a[2]); return 'UPDATE 1'
        if sql.startswith('INSERT INTO chat_questions'):
            self.questions[a[0]]={'id':a[0],'conversation_id':a[1],'user_id':a[2],'question':a[3],'choices':a[4],'expires_at':a[5],'answer':None}; return 'INSERT 1'
        if sql.startswith('UPDATE chat_questions'): self.questions[a[0]]['answer']=a[1]; return 'UPDATE 1'
        if sql.startswith(('INSERT INTO agent_run_steps','UPDATE agent_runs','UPDATE workflow_workspace_leases',
                           'INSERT INTO workflow_waits','INSERT INTO builder_allowances','UPDATE builder_modes')): return 'UPDATE 1'
        if sql.startswith('UPDATE workflow_waits'): return 'UPDATE 1'
        raise AssertionError('Unexpected test SQL: '+sql)

    async def fetchrow(self,sql,*a):
        sql=' '.join(sql.split())
        if 'FROM agent_execution_grants' in sql: return dict(id=a[2],revision=1)
        if 'FROM builder_network_projects' in sql: return None
        if 'FROM agent_budget_accounts' in sql:
            root=self.allocations[a[2],'root']; r=self.store.record(a[2])
            return dict(call_limit=root['allowance'],consumed=root['consumed'],unknown_calls=r['run']['budget']['unknown_calls'])
        if 'FROM agent_budget_allocations' in sql: return deepcopy(self.allocations[a[2],'root'])
        if 'FROM worker_job_attempts WHERE lane=$1 AND owner=$2 AND run_id=$3' in sql:
            return dict(attempts=0,seconds=0,queued=0)
        if 'FROM workflow_children' in sql:
            children=[ch for ch in self.children.values() if ch['run_id']==a[2]]
            if sql.startswith('SELECT coalesce(sum('):
                return dict(seconds=sum(ch['allocation']['job_seconds']-ch['job_seconds_used']-ch['job_seconds_held'] for ch in children if ch['released_at'] is None),
                    attempts=sum(ch['allocation']['job_attempts']-ch['job_attempts'] for ch in children if ch['released_at'] is None))
            if 'request_key=$4' in sql: return deepcopy(next((ch for ch in children if ch['request_key']==a[3]),None))
            return deepcopy(self.children.get(a[3]))
        if 'FROM run_job_accounts' in sql:
            r=self.store.record(a[2]); b=r['run']['budget']
            return dict(job_seconds_budget=b['limit']['job_seconds'],seconds_used=b['job_seconds'],seconds_held=0,max_job_attempts=b['limit']['max_job_attempts'],dispatched=b['job_attempts'])
        if 'FROM conversations c' in sql and 'SELECT c.project_id' in sql:
            return self.conversations.get(str(a[0]))
        if 'FROM builder_modes' in sql:
            conversation=a[2] if len(a)>2 else a[0]
            return deepcopy(self.modes.get(str(conversation)))
        if 'FROM builder_approvals' in sql: return deepcopy(self.approvals.get(a[0]))
        if 'FROM workflow_workspace_leases' in sql:
            return next((v for v in self.leases.values() if self.store.project_for(v['run_id'])==a[2]),None)
        if 'FROM chat_questions' in sql: return deepcopy(self.questions.get(a[0]))
        raise AssertionError('Unexpected test SQL: '+sql)

    async def fetchval(self,sql,*a):
        sql=' '.join(sql.split())
        if sql.startswith('SELECT revision FROM agent_runs'):
            row=self.store.record(a[2])['run']
            return row['revision'] if a[3]==self.store.generations.get(a[2],a[3]) else None
        if sql.startswith('SELECT coalesce(max(seq),0) FROM agent_run_events'):
            events=self.store.events.get(tuple(a),[])
            return events[-1]['seq'] if events else 0
        if sql.startswith('UPDATE workflow_children SET generation='):
            if any(t['allocation_id']==a[3] for t in self.attempts.values()): return None
            self.children[a[3]]['generation']=a[4]; return a[4]
        if 'SELECT EXISTS(SELECT 1 FROM agent_attempts' in sql:
            return any(t['run_id']==a[2] and t['allocation_id']==a[3] and t['state'] in {'reserved','dispatched','unknown'} for t in self.attempts.values())
        if 'coalesce(max(attempt),0)+1' in sql:
            return max((ch['attempt'] for ch in self.children.values() if ch['run_id']==a[2] and ch['stage_key']==a[3]),default=0)+1
        if sql.startswith('SELECT (SELECT count(*) FROM workflow_children'):
            r=self.store.record(a[2]); reserved=[ch for ch in self.children.values() if ch['run_id']==a[2] and ch['wait_reserved']]
            return len(reserved)+sum(not any(ch['stage_key']==w['stage_key'] for ch in reserved) for w in r['run']['needs_you'])
        if 'SELECT EXISTS(SELECT 1 FROM workflow_children' in sql:
            return bool(a[3] and self.children[a[3]]['wait_reserved'])
        if 'FROM workflow_waits' in sql and 'ordinal=$4' in sql:
            r=self.store.record(a[2]); stage=next(s for s in r['run']['stages'] if s['ordinal']==a[3])
            return any(w['stage_key']==stage['key'] for w in r['run']['needs_you'])
        if sql.startswith("UPDATE builder_approvals SET execution_state='running'"):
            r=self.approvals[a[0]]
            if r['state']=='allowed' and r['execution_state']=='pending': r['execution_state']='running'; return a[0]
            return None
        if 'FROM builder_checkpoints' in sql: return None
        if sql.startswith('INSERT INTO builder_checkpoints'): return a[0]
        if 'SELECT EXISTS' in sql and 'worker_job_attempts' in sql: return self.store.unresolved
        if 'SELECT EXISTS' in sql and 'work_publications' in sql: return False  # BU14: registered workspaces
        if "detail->>'no_backup'" in sql:
            return any(r['turn_id']==a[3] and r['conversation_id']==a[4] and
                       (json.loads(r['detail']).get('no_backup') or
                        json.loads(r['result'] or '{}').get('warning','').startswith('There is no way back'))
                       for r in self.approvals.values())
        if "detail->>'version_run'" in sql:
            return any(json.loads(r['detail']).get('version_run')==a[2] and r['state']=='allowed'
                       and r['decision_key'] for r in self.approvals.values())
        if 'SELECT EXISTS' in sql and 'builder_approvals' in sql:
            return any(v['execution_state'] in {'running','unknown'} and v['project_id']==a[2] for v in self.approvals.values())
        if 'FROM conversations' in sql: return a[0] if str(a[0]) in self.conversations else None
        if sql=='SELECT clock_timestamp()': return datetime.now(timezone.utc)
        if 'SELECT count(*) FROM agent_runs' in sql: return 0
        raise AssertionError('Unexpected test SQL: '+sql)

    async def fetch(self,sql,*a):
        if 'FROM workflow_children' in sql:
            children=[deepcopy(ch) for ch in self.children.values() if ch['run_id']==a[2]]
            if 'GROUP BY state' in sql:
                return [dict(state=state,n=sum(ch['state']==state for ch in children)) for state in {ch['state'] for ch in children}]
            out=[]
            for ch in sorted(children,key=lambda ch:ch['id']):
                if ch['id']<=(a[3] or ''): continue
                ch.update(self.allocations[a[2],ch['allocation_id']]); ch['id']=ch['allocation_id']
                ch['unknown_calls']=sum(t['allocation_id']==ch['allocation_id'] and t['state']=='unknown' for t in self.attempts.values())
                ch['unknown_jobs']=0; out.append(ch)
            return out[:a[4]]
        if 'FROM builder_allowances' in sql: return []
        if 'FROM agent_pool_holds' in sql:
            return [{'kind':'project','pool_id':'fixture','remaining':self.hold_by_run[a[2]]}]
        raise AssertionError('Unexpected test SQL: '+sql)


class ControllerStore(MemoryStore,WorkflowChildren):
    wf_run_spend=WorkflowChildren.wf_run_spend
    wf_children=WorkflowChildren.wf_children
    wf_child_active=WorkflowChildren.wf_child_active
    wf_child_checkpoint=WorkflowChildren.wf_child_checkpoint
    wf_clock=WorkflowStore.wf_clock
    wf_stage=WorkflowStore.wf_stage
    wf_open_wait=WorkflowStore.wf_open_wait
    wf_charge=WorkflowStore.wf_charge
    wf_model_result=WorkflowStore.wf_model_result
    wf_model_failure=WorkflowStore.wf_model_failure
    wf_conversation=WorkflowStore.wf_conversation
    wf_history=WorkflowStore.wf_history
    wf_reply_piece=WorkflowStore.wf_reply_piece
    wf_finish_interrupted_reply=WorkflowStore.wf_finish_interrupted_reply
    wf_event_position=WorkflowStore.wf_event_position
    wf_stream_position=WorkflowStore.wf_stream_position
    wf_writer=WorkflowStore.wf_writer
    wf_cleanup=WorkflowStore.wf_cleanup
    wf_recovery_ready=WorkflowStore.wf_recovery_ready
    wf_wait=WorkflowStore.wf_wait

    def __init__(self):
        super().__init__(); self.pool=Database(self); self.revoked=set(); self.unresolved=False; self.generations={}
        self.run_writes=0

    async def wf_run(self,c,auth,record):
        self.run_writes+=1
        await super().wf_run(c,auth,record)

    @asynccontextmanager
    async def transaction(self,**kw):
        async with self.lock: yield self.pool

    async def _fenced(self,c,row):
        if row['generation']!=self.generations.get(row['id'],row['generation']): raise ExecutionError('stale_controller',409)
        return row
    async def check_policy(self,*args): pass
    async def _grant(self,c,row):
        return None if row['id'] in self.revoked else {**self.record(row['id'])['run']['grant'],'revision':1}
    async def wf_grant_active(self,c,auth,id):
        return not any(r['run']['id'] in self.revoked for (lane,owner,kind,key),r in self.data.items() if kind=='run' and r['run']['grant']['id']==id)
    async def _lock_pools(self,*args): pass
    async def wf_start(self,c,auth,r,proposal):
        self.pool.hold_by_run[r['run']['id']]=r['run']['budget']['limit']['calls']
        self.pool.allocations[r['run']['id'],'root']=dict(id='root',parent_id=None,allowance=r['run']['budget']['limit']['calls'],consumed=0,reserved=0,delegated=0)
        await super().wf_start(c,auth,r,proposal)
    async def wf_interrupted_calls(self,c,row):
        attempts=[v for v in self.pool.attempts.values() if v['state']=='dispatched' and v['run_id']==row['id']]
        for v in attempts: v['state']='unknown'
        return len(attempts)
    async def wf_job_usage(self,c,auth,run_id):
        r=self.record(run_id)
        receipts=[x['result'] for s in r['run']['stages'] for x in s.get('receipts',[]) if x['result'].get('execution_id')]
        receipts.extend(x for s in r['run']['stages'] for x in s.get('checks',[]))
        return {'job_seconds':sum(x.get('duration',0) for x in receipts),'job_attempts':len(receipts)}
    async def wf_take_messages(self,c,auth,run_id,stage): return []
    async def _chain(self,c,keys,id):
        result=[]
        while id:
            account=deepcopy(self.pool.allocations[keys[2],id]); result.append(account); id=account['parent_id']
        return result
    async def _release_holds(self,c,keys): self.pool.hold_by_run[keys[2]]=0
    async def wf_release(self,*args): pass
    async def wf_stop(self,c,auth,r,**kw):
        self.revoked.add(r['run']['id'])
        if kw.get('release_holds',True): self.pool.hold_by_run[r['run']['id']]=0
    async def wf_request_stop(self,c,auth,r): self.revoked.add(r['run']['id'])
    def record(self,id): return next(deepcopy(v) for (lane,owner,kind,key),v in self.data.items() if kind=='run' and key==id)
    def project_for(self,id): return self.record(id)['run']['project_id']


class Runtime(WorkflowRuntime):
    def __init__(self,store,root,registry):
        self.store,self.root,self.registry=store,root,registry
    async def bindings(self,auth):
        return [{'binding_id':str(i),'backend':'deepseek_v4_flash','model':'frozen-'+str(i),'model_identity':'canonical-'+str(i),
                 'family':'family-'+str(i),'face_ids':['assistant','builder','orchestrator','reviewer'],
                 'tool_capable':True,'runnable':True,'reasons':[]} for i in range(6)]
    async def resolve(self,c,auth,args,d,planned_project):
        faces={}
        for face in {s['face_id'] for s in d['agents'].values()}|{'assistant'}:
            data=self.registry.get_face(face).model_dump(mode='json'); faces[face]={'definition':data,'digest':digest(data)}
        return {'workspace':{'registration_digest':digest('registration'),'path_label':'Test workspace'},
                'registration':{},'evidence':{},'skills':{},'faces':faces,
                **({'assistant_binding':(await self.bindings(auth))[5]} if args.get('origin_conversation_id') else {})}
    async def create_workspace(self,*args): pass


class ScriptedModel:
    def __init__(self,harness,model): self.harness,self.model=harness,model; self.round=0
    def bind_tools(self,tools): self.tools=tools; return self
    async def ainvoke(self,messages):
        ctx=current.get(); h=self.harness; self.round+=1
        assert self.model==ctx.binding['model'], 'The lane default replaced the frozen model.'
        h.calls.append({'stage':ctx.stage['key'],'model':self.model,'messages':messages})
        h.model_started.set()
        if (h.hang is True and 'build' in ctx.stage['key'] or h.hang=='all' or
                h.hang=='after-write' and ctx.face=='builder' and self.round>=2):
            await h.release.wait()
        if ctx.summary: return AIMessage(content='The workflow report records the files, checks and remaining uncertainty.')
        if ctx.spec['output']=='units':
            return AIMessage(content=canonical({'units':[{'id':id,'title':id,'brief':'Build '+id,'acceptance':'Create the file.', 'depends_on':deps}
                for id,deps in [('one',[]),('two',[])]]}))
        if ctx.spec['output']=='verdict':
            evidence=ctx.stage['envelope']['review_evidence']; h.reviews.append(evidence)
            verdict='changes' if h.fail_review and '/review-0' in ctx.stage['key'] else 'pass'
            if h.bad_review: return AIMessage(content='It looks good to me.')
            return AIMessage(content=canonical({'verdict':verdict,'summary':'Review '+verdict,
                'findings':[{'id':'fix','detail':'Replace the broken content.','evidence_ids':[]}] if verdict=='changes' else [],
                'question':None,'snapshot_digest':evidence['snapshot']['digest']}))
        if ctx.face=='builder':
            if h.ask and self.round==1:
                return AIMessage(content='I need the file label before writing.',tool_calls=[{'name':'ask_operator','args':{'question':'Which label should I use?','choices':['Ready','Done']},'id':'ask'}])
            write_round=2 if h.ask else 1
            if self.round==write_round:
                path=(ctx.stage.get('unit_id') or 'app')+'.py'
                content='value = "ready"\n' if '/fix-' in ctx.stage['key'] or not h.fail_review else 'value = "broken"\n'
                return AIMessage(content='I will write the file.',tool_calls=[{'name':'fs_write','args':{'path':path,'content':content},'id':'write'}])
            return AIMessage(content='',tool_calls=[{'name':'task_finish','args':{'report':'The file was written. See deterministic check receipts for verification.'},'id':'finish'}])
        return AIMessage(content='The plan preserves the supplied task and acceptance criteria.')


@pytest.fixture
def harness(monkeypatch,tmp_path):
    import core.faces.registry as registry_module
    import core.nodes.execute as execute_module
    import core.worker.client as worker_client
    from core.execution import chat_records
    registry=registry_module.FaceRegistry(Path(__file__).parents[1]/'core/faces/templates')
    monkeypatch.setattr(registry_module,'get_default_registry',lambda:registry)
    monkeypatch.setattr(registry_module,'get_registry',lambda:registry)
    store=ControllerStore()
    h=SimpleNamespace(store=store,calls=[],reviews=[],ask=False,hang=False,fail_review=False,bad_review=False,
                      model_started=asyncio.Event(),release=asyncio.Event(),roots={})
    runtime=Runtime(store,tmp_path,registry)
    admission=SimpleNamespace(store=store)
    executor=Executor(store,admission,None,poll=.005)
    executor.workflow.running=True
    executor.workflow.service.runtime=runtime
    h.controller=executor.workflow; h.executor=executor
    service=WorkflowService(admission,runtime=runtime)
    h.service=service
    h.auth=Authority('lane','owner','owner',{'auto_actions':['read','write','model_call'],
        'escalate_actions':[],'may_touch':[str(tmp_path)+'/**'],'may_not_touch':[]},'human')
    h.click=replace(h.auth,session_kind='owner_stepup',allowed_operations=('workflows.grant_start','workflows.resume','workflows.gate','builder.approve'))
    async def require(auth,op):
        if auth.session_kind!='owner_stepup' or op not in auth.allowed_operations: raise ExecutionError('not_found',404)
    monkeypatch.setattr('core.execution.owner.require_owner',require)
    monkeypatch.setattr('core.execution.owner.check_epoch',lambda auth:asyncio.sleep(0))
    monkeypatch.setattr(execute_module,'_build_tool_model',lambda backend,model_override=None: ScriptedModel(h,model_override or 'lane-default'))
    monkeypatch.setattr(execute_module,'require_backend',lambda *args:None)
    monkeypatch.setattr(chat_records,'POOL',store.pool)
    def workspace(self,auth,row):
        ctx=current.get()
        if ctx and ctx.stage.get('workspace_handle'): return h.controller.stage_root(ctx.record,ctx.stage)
        return h.roots.get(str(row['project_id']))
    monkeypatch.setattr(Builder,'workspace',workspace)
    monkeypatch.setattr(h.controller,'root',lambda r:h.roots.get(r['run']['project_id']))
    run_root=tmp_path/'run-workspaces'; run_root.mkdir()
    monkeypatch.setattr(worker_client,'configuration',lambda:{'workspaces':{'projects':str(tmp_path/'projects')},'run_workspace_root':str(run_root),'worker_gid':None})
    async def worker(profile,*,cwd,input,**kwargs):
        payload=json.loads(input)
        if payload['operation']=='shell_run':
            # Real deterministic compileall work in the frozen scratch copy.
            # The production Linux shell/queue boundary is separately gated.
            import compileall
            passed=compileall.compile_dir(cwd,quiet=2)
            return {'returncode':0 if passed else 1,'stdout':b'compileall completed','stderr':b'',
                    'cleanup':'idle_proved','execution_id':uuid.uuid4().hex,'execution_seconds':.01}
        result=execute_file_operation(payload,cwd)
        return {'returncode':0,'stdout':canonical({'adapter':'builder-command/1','result':result}).encode(),'stderr':b'',
                'cleanup':'idle_proved','execution_id':uuid.uuid4().hex,'execution_seconds':.01}
    monkeypatch.setattr(worker_client,'execute_async',worker)
    async def new(id='premade-plan-build-review-fix',*,mode='auto',budget=None,origin=False,checks=True,same=False,definition=None):
        d=deepcopy(definition if definition is not None else PREMADES[id])
        if budget: d['budget']['calls']=budget
        if checks:
            d['authority']['checks']=[{'id':'compile','command':'python -m compileall -q .','cwd':'','timeout_seconds':120}]
            for _,s in __import__('core.execution.workflow_schema',fromlist=['stages']).stages(d):
                if s['kind']=='repair': s['check_ids']=['compile']
        project=str(uuid.uuid4()); directory=tmp_path/project; directory.mkdir()
        h.roots[project]=directory
        bindings={alias:str(i) for i,alias in enumerate(d['agents'])}
        if same:
            for alias in bindings: bindings[alias]='0'
            d['distinct_models']=[]
        origin_id=str(uuid.uuid4()) if origin else None
        if origin_id: store.pool.conversations[origin_id]={'project_id':uuid.UUID(project),'owner':'owner'}
        p=(await call(service,h.auth,'propose',definition=d,inputs={'task':'Build the granted files.'},bindings=bindings,project_id=project,
            origin_conversation_id=origin_id,expires_at=(datetime.now(timezone.utc)+timedelta(hours=2)).isoformat(),
            run_mode=mode,request_key=uuid.uuid4().hex))['proposal']
        w=(await start(service,h.click,p,key=uuid.uuid4().hex,allow_same_model_review=same))['run']
        r=store.record(w['id']); row={'lane':'lane','owner':'owner','id':w['id'],'generation':1,'controller':'test',
            'run_authority':r['initiator'],'boundary':r['boundary'],'snapshot':{'team':{'topology':'workflow/v1'}},'topology':'workflow/v1'}
        store.generations[row['id']]=1
        return row
    h.new=new
    return h


async def wait_for(h,row,predicate):
    async with asyncio.timeout(5):
        while not predicate(h.store.record(row['id'])['run']): await asyncio.sleep(.005)
    return h.store.record(row['id'])['run']


async def test_sw4_serial_units_see_joined_work_and_workspace_changes_only_on_apply(harness,monkeypatch):
    h=harness;row=await h.new('premade-sprint-board');seen=[]
    original=ScriptedModel.ainvoke
    async def observe(model,messages):
        ctx=current.get();project=h.roots[ctx.record['run']['project_id']]
        if ctx.stage.get('child_id') and ctx.spec.get('access')=='write' and model.round==0:
            root=ctx.controller.stage_root(ctx.record,ctx.stage)
            assert root!=project, 'Writing child resolved to the registered workspace'
            assert not list(project.glob('*.py')), 'Registered workspace changed before foreach apply'
            if ctx.stage['unit_id']=='two':
                assert (root/'one.py').read_text()=='value = "ready"\n', 'Second serial unit did not start from the first accepted join'
            seen.append(root)
        if ctx.spec.get('output')=='verdict':
            assert ctx.stage['base_snapshot']['kind']=='commit', 'Reviewer was given live workspace evidence'
            path=ctx.stage['unit_id']+'.py'
            paged=await ctx.controller.frozen_read(ctx,'fs_read',dict(path=path,offset=0,max_bytes=5))
            assert paged['content']=='value' and paged['truncated'], 'Reviewer did not read a page from its frozen commit'
        return await original(model,messages)
    monkeypatch.setattr(ScriptedModel,'ainvoke',observe)
    w=await drive(h,row)
    assert w['status']=='completed', 'Serial child-tree workflow failed: '+str(w.get('reason'))
    assert len(seen)==2 and seen[0]!=seen[1], 'Serial writing children shared a working directory'
    assert all(not p.exists() for p in seen), 'Idle committed writing child tree was retained'
    history=w['history'];frozen=h.controller.history(h.store.record(row['id'])).frozen(history['joined_commit'])
    project=h.roots[w['project_id']]
    for item in frozen['manifest']:
        if item['kind']=='file': assert (project/item['path']).read_bytes()==frozen['blobs'][item['sha256']], 'Applied workspace differs from joined commit at '+item['path']
    assert len(history['joins'])==2 and len(history['applies'])==1, 'Join/apply durable receipts were not retained'
    children=w['report']['children']
    assert all(c['base_digest'] and c['result_digest'] and c['workspace_handle'] is None for c in children if c['face']=='builder'), 'Writing child read omitted its commits or retained removed tree handle'


async def test_sw4_no_writing_child_and_historical_runs_make_no_repository(harness):
    h=harness;row=await h.new()
    w=await drive(h,row)
    assert w['status']=='completed' and not w.get('history'), 'A run without a writing child made a repository'
    row=await h.new('premade-sprint-board')
    async def historical(c,r): r.pop('child_trees_version')
    await h.controller.change(row,historical)
    w=await drive(h,row)
    assert w['status']=='completed' and not w.get('history'), 'Historical run was silently upgraded to child worktrees'


async def test_sw4_unknown_check_job_keeps_its_tree_and_lists_it(harness,monkeypatch):
    h=harness;row=await h.new()
    async def freeze(c,r):
        r['run']['status']='running'
        return await h.controller.freeze(c,r,h.controller.root(r))
    ref=await h.controller.change(row,freeze)
    async def unknown(*args,**kwargs):
        h.store.unresolved=True
        raise ExecutionError('worker_outcome_unknown',409)
    monkeypatch.setattr(Builder,'worker',unknown)
    with pytest.raises(ExecutionError,match='worker_outcome_unknown'):
        await h.controller.checks(row,'unknown-check',['compile'],ref)
    read=(await call(h.service,h.auth,'run',run_id=row['id']))['run']
    assert len(read['retained_check_trees'])==1, 'Run read omitted a check tree with unknown cleanup'
    from core.worker.client import configuration
    handle=next(iter(read['retained_check_trees']))
    assert (Path(configuration()['run_workspace_root'])/handle[4:]).exists(), 'Unknown check job tree was deleted'


async def test_sw4_canonical_scope_root_stays_registered_inside_child_context(harness,monkeypatch):
    from core.execution.workflow_controller import WorkflowController
    from core.worker.client import configuration
    h=harness;row=await h.new();record=h.store.record(row['id']);project=h.roots[record['run']['project_id']]
    identifier=uuid.uuid4().hex;tree=Path(configuration()['run_workspace_root'])/identifier;tree.mkdir()
    folder=dict(owner=h.auth.owner,project_id=record['run']['project_id'],path='projects/'+record['run']['project_id'])
    record['coverage']['workspace']['registration_digest']=digest(folder)
    monkeypatch.setattr(Builder,'registered_workspace',lambda self,auth,row:project)
    monkeypatch.setattr('core.portal_resources.load_folders',lambda root:[folder])
    monkeypatch.setattr('core.tool_jobs.service.lane_root',lambda:project.parent)
    ctx=SimpleNamespace(record=record,stage=dict(workspace_handle='run_'+identifier),controller=h.controller)
    token=current.set(ctx)
    try:
        assert WorkflowController.root(h.controller,record)==project, 'Child context redirected canonical scope checks or apply into its derived tree'
        assert Builder(h.store.pool).workspace(h.auth,record['run'])==tree, 'Builder child operations were not directed into the derived tree'
    finally: current.reset(token)


async def test_sw4_preparatory_planner_does_not_use_bounded_database_snapshot(harness,monkeypatch):
    h=harness;row=await h.new('premade-sprint-board');record=h.store.record(row['id'])
    spec=next(s for s in record['coverage']['definition']['stages'] if s.get('output')=='units')
    async def forbid_snapshot(*args,**kwargs):
        raise AssertionError('Preparatory planner imposed old snapshot limits before Git import')
    monkeypatch.setattr(h.controller,'freeze',forbid_snapshot)
    result=await h.controller.agent(row,spec['id'],spec,{})
    assert result['units'], 'Preparatory planner did not return units from supplied evidence'
    saved=h.store.record(row['id'])
    assert not saved['run'].get('history'), 'Preparatory read turn made the private repository before a writing child'


async def test_sw4_interrupted_attempt_commits_and_resume_starts_from_version(harness):
    h=harness;h.hang='after-write';row=await h.new('premade-sprint-board')
    task=asyncio.create_task(h.controller.tick(row))
    async with asyncio.timeout(60):
        while True:
            r=h.store.record(row['id'])
            s=next((s for s in r['run']['stages'] if s.get('workspace_handle') and s['state']=='running'),None)
            if s and (h.controller.stage_root(r,s)/'one.py').exists(): break
            await asyncio.sleep(.01)
    task.cancel();await asyncio.gather(task,return_exceptions=True)
    row['generation']+=1;h.store.generations[row['id']]=row['generation']
    await h.controller.tick(row);r=h.store.record(row['id']);s=h.controller.stage(r,s['key'])
    version=s['result_digest']
    assert version and not s['workspace_handle'], 'Idle interrupted child was not committed before tree removal'
    assert h.controller.history(r).journal()['children'][s['child_id']]['state']=='interrupted', 'Interrupted child commit was mislabelled accepted'
    wait=next(w for w in r['run']['needs_you'] if w['stage_key']==s['key'])
    await call(h.service,h.click,'resume',run_id=row['id'],wait_id=wait['wait_id'],expected_revision=r['run']['revision'],request_key=uuid.uuid4().hex)
    h.hang=False
    w=await drive(h,row)
    assert w['status']=='completed', 'Resumed child-tree workflow did not complete: '+str(w.get('reason'))
    resumed=next(c for c in w['report']['children'] if c['stage_key']==s['key'] and c['attempt']==2)
    assert resumed['base_digest']==version, 'Resumed attempt did not start from its interrupted version'


async def drive(h,row):
    from core.execution.chat_records import accept
    task=asyncio.create_task(h.controller.tick(row))
    async with asyncio.timeout(60):
        while not task.done():
            w=h.store.record(row['id'])['run']
            for wait in w['needs_you']:
                if getattr(h,'on_wait',None): await h.on_wait(row,w,wait)
                if wait['kind']=='approval':
                    await Builder(h.store.pool).approve(h.click,{'approval_id':wait['record_id'],'decision':'allow_once','request_key':wait['wait_id']})
                elif wait['kind']=='question':
                    await accept({'question_id':wait['record_id'],'user_id':'owner','answer':'Ready'})
            await asyncio.sleep(.005)
        await task
    w=h.store.record(row['id'])['run']
    if w['status']=='needs_you' and any(x['kind']=='gate' for x in w['needs_you']):
        wait=next(x for x in w['needs_you'] if x['kind']=='gate')
        await call(h.service,h.click,'gate',run_id=row['id'],wait_id=wait['wait_id'],decision='approve',expected_revision=w['revision'],request_key=uuid.uuid4().hex)
        row['generation']+=1; h.store.generations[row['id']]=row['generation']
        return await drive(h,row)
    return h.store.record(row['id'])['run']


@pytest.mark.parametrize('premade',list(PREMADES))
async def test_each_premade_executes_real_tools_checks_and_report(harness,premade):
    h=harness; h.fail_review=True
    row=await h.new(premade)
    w=await drive(h,row)
    assert w['status']=='completed',(w.get('reason'),[(s['key'],s.get('reason'),s.get('output')) for s in w['stages'] if s['state'] in {'blocked','failed'}])
    assert w['report']['checks'] and all(c['passed'] for c in w['report']['checks'])
    assert w['budget']['consumed_calls']==len(h.calls)
    assert any('/fix-1' in s['key'] for s in w['stages'])
    assert h.reviews and any('content' in f for f in h.reviews[-1]['files'])
    assert all('ready' in p.read_text() for p in h.roots[w['project_id']].glob('*.py'))
    assert not list(h.roots[w['project_id']].glob('__pycache__/*')), 'Checks modified the live workspace.'
    assert w['report']['files'] and h.store.pool.holds==0


async def test_approve_and_question_use_existing_in_process_paths(harness):
    h=harness; h.ask=True
    row=await h.new(mode='approve')
    w=await drive(h,row)
    assert w['status']=='completed',w['reason']
    events=h.store.events['lane','owner',row['id']]
    kinds=[e['payload']['wait']['kind'] for e in events if e['kind']=='wait']
    assert 'question' in kinds and 'approval' in kinds
    assert any(q['answer']=='Ready' for q in h.store.pool.questions.values())
    assert all(a['mode']=='approve' for a in h.store.pool.approvals.values())
    assert all(a['expires_at']>__import__('time').time()+600 for a in h.store.pool.approvals.values())


async def test_frozen_model_reaches_builder_not_lane_default(harness):
    h=harness; row=await h.new()
    w=await drive(h,row)
    assert w['status']=='completed'
    assert all(c['model'].startswith('frozen-') for c in h.calls)
    builder=next(c for c in h.calls if '/build' in c['stage'])
    assert builder['model']=='frozen-1'


def script_reported_names(h,monkeypatch,report,declared=None,metadata_key='model_name'):
    original=ScriptedModel.ainvoke
    async def invoke(model,messages):
        response=await original(model,messages)
        actual=report(current.get(),model.round)
        response.response_metadata={} if actual is None else {metadata_key:actual}
        return response
    monkeypatch.setattr(ScriptedModel,'ainvoke',invoke)
    if declared is not None:
        runtime=h.service.runtime
        bindings=runtime.bindings
        async def with_names(auth):
            return [{**b,'reported_model_names':list(declared)} for b in await bindings(auth)]
        monkeypatch.setattr(runtime,'bindings',with_names)


@pytest.mark.parametrize('reported,declared',[
    ('requested',None),('requested',['alias']),('alias',['alias']), (None,None), (None,['alias'])])
async def test_reported_name_equal_declared_alias_or_missing(harness,monkeypatch,reported,declared):
    h=harness
    script_reported_names(h,monkeypatch,lambda ctx,round:ctx.binding['model'] if reported=='requested' else reported,declared)
    row=await h.new(); w=await drive(h,row)
    assert w['status']=='completed',w['reason']
    for stage in w['stages']:
        for model in stage['actual_models']:
            assert model['provider_reported_model']==(model['model'] if reported=='requested' else reported)
    assert not any('could not confirm' in c for c in w['report']['caveats'])
    if reported is None: assert not w.get('model_coverage')
    if declared:
        assert all(b['reported_model_names']==declared for b in h.store.record(row['id'])['coverage']['bindings'].values())


async def test_declared_alias_rejects_third_name_with_owner_reason(harness,monkeypatch):
    h=harness
    script_reported_names(h,monkeypatch,lambda ctx,round:'third-name',['alias'])
    row=await h.new(); w=await drive(h,row)
    assert w['status']=='failed' and w['reason_code']=='binding_mismatch'
    assert w['reason']=="The provider answered as 'third-name' but this run was set up for 'frozen-0'."
    stage=next(s for s in w['stages'] if s['key']=='plan')
    assert stage['reason']==w['reason'] and stage['actual_models'][0]['provider_reported_model']=='third-name'
    assert w['report']['reason']==w['reason'] and w['report']['reason_code']=='binding_mismatch'
    assert all(a['state']=='completed' for a in h.store.pool.attempts.values())


async def test_declared_names_can_alternate_and_model_metadata_is_checked(harness,monkeypatch):
    h=harness
    script_reported_names(h,monkeypatch,lambda ctx,round:ctx.binding['model'] if round==1 else 'alias',
                          ['alias'],metadata_key='model')
    row=await h.new(); w=await drive(h,row)
    assert w['status']=='completed',w['reason']
    assert any(m['provider_reported_model']=='alias' for s in w['stages'] for m in s['actual_models'])
    assert not w.get('model_coverage')


async def test_parallel_unit_mismatch_keeps_names_and_failure_code(harness,monkeypatch):
    h=harness
    script_reported_names(h,monkeypatch,
        lambda ctx,round:'third-name' if ctx.stage.get('unit_id') else ctx.binding['model'], ['alias'])
    row=await h.new('premade-sprint-board')
    w=await drive(h,row)
    assert w['status']=='failed' and w['reason_code']=='binding_mismatch'
    failed=[s for s in w['stages'] if s['state']=='failed' and s.get('unit_id') and s['actual_models']]
    assert failed
    assert all(s['reason']==w['reason'] for s in failed)
    assert 'third-name' in w['reason'] and failed[0]['binding']['model'] in w['reason']
    assert w['report']['reason']==w['reason']


async def test_parallel_units_share_undeclared_binding_observation(harness,monkeypatch):
    h=harness
    script_reported_names(h,monkeypatch,
        lambda ctx,round:ctx.stage['unit_id'] if ctx.stage.get('unit_id') else ctx.binding['model'])
    row=await h.new('premade-sprint-board')
    w=await drive(h,row)
    assert w['status']=='failed' and w['reason_code']=='binding_mismatch'
    assert w['model_coverage']['1']['provider_reported_model']=='one'
    assert all(name in w['reason'] for name in ('one','two','frozen-1'))
    assert w['report']['model_coverage']==w['model_coverage']


@pytest.mark.parametrize('reported,declared,summary_state',[
    ('alias',['alias'],'delivered'),('third-name',['alias'],'skipped'),
    ('provider-name',None,'delivered')])
async def test_assistant_summary_uses_frozen_reported_name_rule(harness,monkeypatch,reported,declared,summary_state):
    h=harness
    script_reported_names(h,monkeypatch,
        lambda ctx,round:reported if ctx.summary else ctx.binding['model'],declared)
    row=await h.new(origin=True); w=await drive(h,row)
    assert w['status']=='completed' and w['report']['assistant_summary']==summary_state
    stage=next(s for s in w['stages'] if s['key']=='assistant-summary')
    assert stage['actual_models'][0]['provider_reported_model']==reported
    if summary_state=='skipped':
        assert all(name in stage['reason'] for name in (reported,'frozen-5'))
        assert stage['reason'] in ' '.join(w['report']['caveats'])
    elif declared is None:
        assert w['model_coverage']['5']['provider_reported_model']==reported
        assert any('could not confirm' in caveat and reported in caveat for caveat in w['report']['caveats'])


async def test_undeclared_name_change_in_tool_loop_is_refused(harness,monkeypatch):
    h=harness
    script_reported_names(h,monkeypatch,lambda ctx,round:'first' if round==1 else 'second')
    row=await h.new(); w=await drive(h,row)
    assert w['status']=='failed' and w['reason_code']=='binding_mismatch'
    stage=next(s for s in w['stages'] if s['key'].endswith('/build'))
    assert stage['calls']==2
    assert [m['provider_reported_model'] for m in stage['actual_models']]==['first','second']
    assert stage['reason']==w['reason'] and all(name in w['reason'] for name in ('first','second',stage['binding']['model']))


async def test_undeclared_name_is_recorded_shared_across_stages_and_reported(harness,monkeypatch):
    h=harness
    script_reported_names(h,monkeypatch,lambda ctx,round:'provider-name')
    row=await h.new(same=True); w=await drive(h,row)
    assert w['status']=='completed',w['reason']
    observed=w['model_coverage']['0']
    sentence="The provider reported the model as 'provider-name' for the requested model 'frozen-0', and BoB could not confirm it is the same model."
    assert observed=={'model':'frozen-0','provider_reported_model':'provider-name','note':sentence}
    assert w['report']['model_coverage']==w['model_coverage'] and sentence in w['report']['caveats']
    artifact=h.store.artifacts['lane','owner',row['id'],w['report']['artifact_id']]
    assert sentence in json.loads(artifact['bytes'])['caveats']
    assert 'model_coverage' not in h.store.record(row['id'])['coverage'], 'The frozen grant must not change.'


@pytest.mark.parametrize('first,later', [('provider-name','other-name'),('provider-name','requested'),('requested','other-name')])
async def test_undeclared_name_cannot_change_on_a_later_call(harness,monkeypatch,first,later):
    h=harness
    def report(ctx,round):
        name=first if ctx.stage['key']=='plan' else later
        return ctx.binding['model'] if name=='requested' else name
    script_reported_names(h,monkeypatch,report)
    row=await h.new(same=True); w=await drive(h,row)
    assert w['status']=='failed' and w['reason_code']=='binding_mismatch'
    expected_first='frozen-0' if first=='requested' else first
    expected_later='frozen-0' if later=='requested' else later
    assert w['model_coverage']['0']['provider_reported_model']==expected_first
    assert all(name in w['reason'] for name in (expected_first,expected_later,'frozen-0'))
    assert any(s['state']=='failed' and s['reason']==w['reason'] for s in w['stages'])


async def test_missing_name_does_not_clear_observation_and_runs_are_isolated(harness,monkeypatch):
    h=harness
    script_reported_names(h,monkeypatch,lambda ctx,round:'first-name' if ctx.stage['key']=='plan' else None)
    row=await h.new(same=True); w=await drive(h,row)
    assert w['status']=='completed' and w['model_coverage']['0']['provider_reported_model']=='first-name'
    script_reported_names(h,monkeypatch,lambda ctx,round:'new-run-name')
    other=await h.new(same=True); second=await drive(h,other)
    assert second['status']=='completed' and second['model_coverage']['0']['provider_reported_model']=='new-run-name'


async def test_stop_cancels_inflight_and_revokes_and_releases(harness):
    h=harness; h.hang='after-write'
    row=await h.new(); task=asyncio.create_task(h.controller.tick(row))
    await wait_for(h,row,lambda w:any(s['state']=='running' and '/build' in s['key'] and s.get('receipts') for s in w['stages']))
    await call(h.service,h.auth,'stop',run_id=row['id'],request_key='stop')
    await asyncio.wait_for(task,5)
    w=h.store.record(row['id'])['run']
    assert w['status']=='stopped' and not w['grant']['active']
    assert row['id'] in h.store.revoked and h.store.pool.holds==0
    assert not h.store.pool.leases and w['report']
    assert w['report']['files'] and w['budget']['unknown_calls']==1


async def test_stop_during_question_closes_wait_and_future(harness):
    h=harness; h.ask=True
    row=await h.new(); task=asyncio.create_task(h.controller.tick(row))
    w=await wait_for(h,row,lambda w:any(x['kind']=='question' for x in w['needs_you']))
    wait=next(x for x in w['needs_you'] if x['kind']=='question')
    await call(h.service,h.auth,'stop',run_id=row['id'],request_key='stop-question')
    await asyncio.wait_for(task,5)
    w=h.store.record(row['id'])['run']
    from core.tools.ask import pending_questions
    assert w['status']=='stopped' and not w['needs_you']
    assert wait['record_id'] not in pending_questions()
    assert any(e['kind']=='wait' and e['payload']['wait']['wait_id']==wait['wait_id'] and e['payload']['wait']['state']=='expired'
        for e in h.store.events['lane','owner',row['id']])


async def test_pause_then_resume_at_stage_boundary(harness):
    h=harness; h.hang='all'
    row=await h.new(); task=asyncio.create_task(h.controller.tick(row))
    await h.model_started.wait()
    w=h.store.record(row['id'])['run']
    await call(h.service,h.auth,'pause',run_id=row['id'],expected_revision=w['revision'],request_key='pause')
    h.hang=False; h.release.set(); await asyncio.wait_for(task,5)
    w=h.store.record(row['id'])['run']; assert w['status']=='paused'
    assert len(h.calls)==1
    await call(h.service,h.click,'resume',run_id=row['id'],expected_revision=w['revision'],request_key='resume')
    row['generation']+=1; h.store.generations[row['id']]=row['generation']
    assert (await drive(h,row))['status']=='completed'


async def test_restart_interrupts_then_owner_resumes_without_refund(harness):
    h=harness; h.hang=True
    row=await h.new(); task=asyncio.create_task(h.controller.tick(row))
    await wait_for(h,row,lambda w:any(s['state']=='running' and '/build' in s['key'] for s in w['stages']))
    await asyncio.sleep(.02); task.cancel(); await asyncio.gather(task,return_exceptions=True)
    spent=h.store.record(row['id'])['run']['budget']['consumed_calls']
    row['generation']+=1; h.store.generations[row['id']]=row['generation']
    await h.controller.tick(row)
    w=h.store.record(row['id'])['run']; assert w['status']=='needs_you'
    wait=next(x for x in w['needs_you'] if x['kind']=='recovery')
    assert any(s['state']=='interrupted' for s in w['stages'])
    assert w['budget']['consumed_calls']==spent
    await call(h.service,h.click,'resume',run_id=row['id'],wait_id=wait['wait_id'],expected_revision=w['revision'],request_key='resume-stage')
    h.hang=False; h.release.set()
    w=await drive(h,row)
    assert w['status']=='completed',w['reason']
    assert w['budget']['consumed_calls']>spent
    assert any('earlier attempt was interrupted' in str(c['messages']) for c in h.calls)


async def test_exhausted_budget_and_invalid_review_are_distinct(harness):
    h=harness; row=await h.new(budget=1)
    w=await drive(h,row)
    assert w['status']=='expired' and w['reason_code']=='call_budget_exhausted'
    assert w['budget']['consumed_calls']==1 and w['report']


async def test_invalid_review_never_passes(harness):
    h=harness; h.bad_review=True; row=await h.new()
    w=await drive(h,row)
    assert w['status']=='failed' and w['reason_code']=='invalid_review_verdict'
    assert not w['report']['checks']


async def test_same_model_downgrade_and_no_checks_reported(harness):
    h=harness; row=await h.new(same=True,checks=False)
    w=await drive(h,row)
    assert w['status']=='completed' and w['report']['review_downgraded']
    assert 'No deterministic check ran.' in w['report']['caveats']


async def test_busy_workspace_waits_with_plain_reason(harness):
    h=harness; h.hang=True
    first=await h.new(); task=asyncio.create_task(h.controller.tick(first))
    await wait_for(h,first,lambda w:any('/build' in s['key'] and s['state']=='running' for s in w['stages']))
    second=await h.new(); record=h.store.record(second['id'])
    first_record=h.store.record(first['id'])
    record['run']['project_id']=first_record['run']['project_id']
    record['coverage']['project_id']=record['run']['project_id']
    await h.store.wf_run(None,h.auth,record)
    await asyncio.wait_for(h.controller.tick(second),5)
    w=h.store.record(second['id'])['run']
    assert w['status']=='queued' and 'busy' in w['reason']
    await call(h.service,h.auth,'stop',run_id=first['id'],request_key='stop')
    await asyncio.wait_for(task,5)


async def test_assistant_summary_is_after_deterministic_report_and_charged(harness):
    h=harness; row=await h.new(origin=True)
    w=await drive(h,row)
    assert w['status']=='completed' and w['report']['assistant_summary']=='delivered'
    assert h.calls[-1]['stage']=='assistant-summary'
    assert w['report']['calls_used']==len(h.calls)
    assert 'workflow_controller' in str(h.calls[-1]['messages'])


async def test_running_catalog_tracks_process_lifecycle(harness):
    h=harness
    assert (await call(h.service,h.auth,'catalog'))['available']
    h.controller.running=False
    result=await call(h.service,h.auth,'catalog')
    assert not result['available'] and result['reasons']


async def test_unknown_cleanup_retains_workspace_exclusion(harness):
    h=harness; row=await h.new(); h.store.unresolved=True
    w=await drive(h,row)
    assert w['status']=='unknown' and h.store.pool.leases
    assert 'could not be proved' in w['reason']


async def test_summary_skips_when_budget_spent_and_report_still_exists(harness):
    h=harness; row=await h.new(origin=True,budget=1)
    w=await drive(h,row)
    assert w['status']=='expired' and w['report']['assistant_summary']=='skipped'
    assert w['report']['artifact_id'] and len(h.calls)==1


async def test_last_allowed_call_can_finish_assistant_summary(harness):
    h=harness; row=await h.new(origin=True,budget=5)
    w=await drive(h,row)
    assert w['status']=='completed' and w['budget']['consumed_calls']==5
    assert w['report']['assistant_summary']=='delivered'


async def test_database_clock_excludes_human_wait_time(harness):
    h=harness; h.ask=True
    now=[datetime.now(timezone.utc)]
    async def database_clock(c): return now[0]
    h.store.wf_clock=database_clock
    row=await h.new(); task=asyncio.create_task(h.controller.tick(row))
    w=await wait_for(h,row,lambda w:any(x['kind']=='question' for x in w['needs_you']))
    before=w['budget']['active_seconds']
    now[0]+=timedelta(minutes=20)
    assert (await h.controller.load(row))['run']['budget']['active_seconds']==before
    question=next(x for x in w['needs_you'] if x['kind']=='question')
    from core.execution.chat_records import accept
    await accept({'question_id':question['record_id'],'user_id':'owner','answer':'Ready'})
    await asyncio.wait_for(task,5)
    w=await drive(h,row)
    assert w['status']=='completed' and w['budget']['active_seconds']==before


def test_real_tool_model_builder_uses_frozen_model_and_zero_retries(monkeypatch):
    import core.backends._lc_openai as wrapper
    captured={}
    monkeypatch.setitem(wrapper._LC_OPENAI_BACKENDS,'deepseek_v4_flash',lambda:{'base_url':'http://fixture.invalid','api_key':'fixture','model':'lane-default'})
    monkeypatch.setattr(wrapper,'ChatOpenAI',lambda **kwargs:captured.update(kwargs) or captured)
    wrapper.build_chat_openai('deepseek_v4_flash',model_override='frozen-model')
    assert captured['model']=='frozen-model' and captured['max_retries']==0


def test_builder_checks_use_protected_run_root_and_reject_escape(tmp_path,monkeypatch):
    from core.worker.builder_profile import project_root
    from core.worker.client import request
    import core.worker.client as client
    parent=tmp_path/'run-workspaces'; parent.mkdir()
    identifier=uuid.uuid4().hex; target=parent/identifier; target.mkdir()
    cfg={'run_workspace_root':str(parent),'workspaces':{'projects':str(tmp_path/'projects'),'scratch':str(tmp_path/'scratch')}}
    monkeypatch.setattr(client,'configuration',lambda:cfg)
    value=request('builder',cwd=target,input='{}')
    assert value['workspace']=='run_'+identifier and value['cwd']==''
    assert project_root(cfg,value)==target
    for invalid in ['run_../escape','run_'+identifier+'/child','run_'+'f'*32]:
        with pytest.raises(Exception): project_root(cfg,{'workspace':invalid,'cwd':''})
    with pytest.raises(Exception): project_root(cfg,{'workspace':'run_'+identifier,'cwd':'child'})


async def test_controller_golden_fixtures(harness):
    """Extend the WB1 golden manifest with execution-produced wire records."""
    h=harness; fixtures={}
    async def capture(label,row):
        request={'contract_version':1,'run_id':row['id']}
        result=await h.service.command(h.auth,'workflows.run',request)
        fixtures[label]={'operation':'workflows.run','request':request,'result':result}
        event_request={**request,'after_seq':0,'limit':100}
        fixtures[label+'-events']={'operation':'workflows.events','request':event_request,
            'result':await h.service.command(h.auth,'workflows.events',event_request)}
        return result['run']
    async def question_and_approval(row,w,wait):
        label='run-executed-'+wait['kind']
        if label not in fixtures: await capture(label,row)
    h.on_wait=question_and_approval
    h.ask=True
    completed=await h.new(mode='approve')
    w=await drive(h,completed)
    assert w['status']=='completed'
    await capture('run-executed-completed',completed)
    request={'contract_version':1,'run_id':completed['id'],'artifact_id':w['report']['artifact_id']}
    fixtures['report-executed']={'operation':'workflows.artifact','request':request,
        'result':await h.service.command(h.auth,'workflows.artifact',request)}
    h.ask=False; h.hang=True
    interrupted=await h.new()
    task=asyncio.create_task(h.controller.tick(interrupted))
    await wait_for(h,interrupted,lambda w:any('/build' in s['key'] and s['state']=='running' for s in w['stages']))
    await capture('run-executed-running',interrupted)
    task.cancel(); await asyncio.gather(task,return_exceptions=True)
    interrupted['generation']+=1; h.store.generations[interrupted['id']]=interrupted['generation']
    await h.controller.tick(interrupted)
    w=await capture('run-executed-interrupted',interrupted)
    wait=next(x for x in w['needs_you'] if x['kind']=='recovery')
    request={'contract_version':1,'run_id':interrupted['id'],'wait_id':wait['wait_id'],
        'expected_revision':w['revision'],'request_key':'fixture-resume-interrupted'}
    fixtures['resume-executed-stage']={'operation':'workflows.resume','request':request,
        'result':await h.service.command(h.click,'workflows.resume',request)}
    h.hang=False; h.release.set()
    assert (await drive(h,interrupted))['status']=='completed'
    h.hang='after-write'; h.release.clear()
    stopped=await h.new(); task=asyncio.create_task(h.controller.tick(stopped))
    await wait_for(h,stopped,lambda w:any('/build' in s['key'] and s['state']=='running' and s.get('receipts') for s in w['stages']))
    request={'contract_version':1,'run_id':stopped['id'],'request_key':'fixture-stop-inflight'}
    fixtures['stop-executed-stage']={'operation':'workflows.stop','request':request,
        'result':await h.service.command(h.auth,'workflows.stop',request)}
    await asyncio.wait_for(task,5)
    assert (await capture('run-executed-stopped-mid-stage',stopped))['status']=='stopped'
    h.hang=False
    expired=await h.new(budget=1)
    assert (await drive(h,expired))['status']=='expired'
    await capture('run-executed-over-budget',expired)
    if os.environ.get('WORKFLOW_WRITE_FIXTURES')=='1':
        destination=Path(__file__).resolve().parents[2]/'portal/shell/harness/fixtures/workflow'
        manifest_path=destination/'manifest.json'
        manifest=json.loads(manifest_path.read_text(encoding='utf8'))
        for name,fixture in fixtures.items():
            (destination/(name+'.request.json')).write_text(json.dumps(fixture['request'],indent=2,ensure_ascii=False)+'\n',encoding='utf8')
            (destination/(name+'.result.json')).write_text(json.dumps(fixture['result'],indent=2,ensure_ascii=False)+'\n',encoding='utf8')
            manifest[name]={'operation':fixture['operation'],'status':200}
        manifest_path.write_text(json.dumps(manifest,indent=2)+'\n',encoding='utf8')
    assert {'run-executed-running','run-executed-question','run-executed-approval','run-executed-interrupted',
            'run-executed-completed','run-executed-stopped-mid-stage','run-executed-over-budget'}<=fixtures.keys()


async def test_sw4_stop_is_recorded_while_import_is_open(harness, monkeypatch):
    import threading
    from core.execution.child_workspaces import History
    h = harness; row = await h.new('premade-sprint-board')
    entered, release = threading.Event(), threading.Event()
    original = History.create
    def held(self, *args, **kwargs):
        entered.set()
        assert release.wait(15), 'Test import was never released after Stop'
        return original(self, *args, **kwargs)
    monkeypatch.setattr(History, 'create', held)
    task = asyncio.create_task(drive(h, row))
    try:
        assert await asyncio.to_thread(entered.wait, 10), 'Writing child never reached its import'
        await asyncio.wait_for(call(h.service, h.auth, 'stop', run_id=row['id'], request_key='stop-during-import'), 2)
        run = h.store.record(row['id'])['run']
        assert run['status'] == 'stopping', 'Owner Stop waited behind the import row lock'
        assert not release.is_set(), 'Import finished before Stop was recorded; test did not exercise the lock'
    finally:
        release.set()
        await asyncio.wait_for(task, 15)
    run = h.store.record(row['id'])['run']
    assert run['status'] == 'stopped', 'Run dispatched work or failed after Stop during import'


async def test_sw4_hidden_result_tools_and_child_left_out_are_projected(harness, monkeypatch):
    from core.tools.builder_tools import fs_list, fs_read, fs_search
    h = harness; row = await h.new('premade-sprint-board')
    original = ScriptedModel.ainvoke
    async def edit_and_review(model, messages):
        ctx = current.get()
        if ctx.stage.get('child_id') and ctx.spec.get('access') == 'write' and model.round == 0:
            tree = ctx.controller.stage_root(ctx.record, ctx.stage)
            hidden = tree/'.github/workflows/ci.yml'; hidden.parent.mkdir(parents=True, exist_ok=True)
            hidden.write_bytes(b'changed hidden output\n')
            (tree/'.env').write_bytes(b'private output')
            (tree/'.pytest_cache').mkdir(exist_ok=True)
        if ctx.spec.get('output') == 'verdict' and ctx.stage.get('child_id'):
            ctx.filter_tools([fs_list, fs_read, fs_search])
            assert 'fs_search' in ctx.bound_names, 'Commit reviewer lost its search tool'
            result = await ctx.builder_tool('fs_read', {'path': '.github/workflows/ci.yml'}, None)
            assert result['content'] == 'changed hidden output\n', 'Reviewer hidden read failed through the actual tool guard'
            found = await ctx.builder_tool('fs_search', {'pattern': 'hidden output'}, None)
            assert found['matches'][0]['path'] == '.github/workflows/ci.yml', 'Reviewer search did not read its immutable commit'
            evidence = ctx.stage['envelope']['review_evidence']
            assert evidence['left_out']['credential']['paths'] == ['.env'], 'Reviewer evidence omitted excluded child credentials'
        return await original(model, messages)
    monkeypatch.setattr(ScriptedModel, 'ainvoke', edit_and_review)
    run = await drive(h, row)
    assert run['status'] == 'completed', 'Hidden-file child workflow failed: ' + str(run.get('reason'))
    builders = [c for c in run['report']['children'] if c['face'] == 'builder']
    assert builders and all(c['left_out']['credential']['paths'] == ['.env'] for c in builders), 'Run child read omitted left_out receipts'
    project = h.roots[run['project_id']]
    assert (project/'.github/workflows/ci.yml').exists(), 'Joined hidden output was not applied'
    assert not (project/'.env').exists(), 'Child credential output reached the owner project'


async def test_wf1_eight_stages_have_bounded_prompt_and_linear_state(harness,monkeypatch):
    from core.execution.workflow_views import size
    h=harness
    definition=deepcopy(PREMADES['premade-plan-build-review-fix'])
    template=definition['stages'][0]
    definition['stages']=[{**template,'id':f'plan-{i}','depends_on':[f'plan-{i-1}'] if i else []}
                          for i in range(8)]
    definition['stages'].append({'id':'report','kind':'report','depends_on':['plan-7']})
    definition['distinct_models']=[]
    row=await h.new(definition=definition,checks=False)
    prompts=[]; states=[]; receipts=[]

    async def answer(model,messages):
        ctx=current.get()
        prompt=next(m.content for m in messages if getattr(m,'type',None)=='human')
        evidence=json.loads(prompt.split('Input evidence:\n',1)[1])
        prompts.append(len(prompt))
        states.append(len(canonical(h.store.record(row['id']))))
        receipts.append(evidence['prior_receipts'])
        await ctx.controller.receipt(ctx,'fs_edit',{'path':'index.html','status':'completed',
            'diff':'+'+('html line of evidence\n'*1300)})
        return AIMessage(content='A numbered acceptance item with supporting evidence.\n'*150)

    monkeypatch.setattr(ScriptedModel,'ainvoke',answer)
    w=await drive(h,row)
    assert w['status']=='completed',w['reason']
    current_state=len(canonical(h.store.record(row['id'])))
    reader=await call(h.service,h.auth,'run',run_id=row['id'])
    summary=await call(h.service,h.auth,'run',run_id=row['id'],view='summary')
    print('WF1 eight-stage current',{'prompts':prompts,'states':states,'final_state':current_state,
        'app_read':size(reader),'summary':size(summary)})
    assert len(prompts)==8 and all(0 < b-a < 10_000 for a,b in zip(prompts,prompts[1:]))
    assert all(0 < b-a < 43_000 for a,b in zip(states,states[1:]))
    assert current_state < states[0] + 8 * 83_000  # includes the final report
    assert [len(x) for x in receipts]==list(range(8))
    latest=receipts[-1][0]['receipts']
    assert latest[0]['target']=='index.html' and latest[0]['body_omitted']
    assert latest[-1]['full_receipts']['artifact_id'].startswith('receipts-')
    assert all('prior_receipts' not in s.get('envelope',{}) for s in w['stages'])


async def test_wf1_600_tokens_are_one_row_and_replay_is_idempotent(harness):
    from core.execution.agent_turn import StageContext
    h=harness; row=await h.new(); record=h.store.record(row['id'])
    stage={**record['run']['stages'][0],'request_id':str(uuid.uuid4()),
           'conversation_id':str(uuid.uuid4())}
    ctx=StageContext(h.controller,row,record,stage,{},None,'planner')
    run_writes=h.store.run_writes
    saved=[]
    for i in range(600):
        event={'type':'token','content':f'{i:04d} incoming token '}
        await h.controller.stream(ctx,event)
        if i in {0,599}:
            await h.controller.stream(ctx,event)
        saved.append(event['content'])
        if i==0:
            assert h.store.pool.history[0]['metadata']['workflow_streaming']
            message_id=h.store.pool.history[0]['id']
    await ctx.finish_piece()
    assert len(h.store.pool.history)==1
    message=h.store.pool.history[0]
    assert message['content']==''.join(saved) and message['id']==message_id
    assert not message['metadata']['workflow_streaming']
    assert 2 <= h.store.pool.message_writes <= 6
    assert h.store.run_writes==run_writes
    events=await call(h.service,h.auth,'events',run_id=row['id'],after_seq=0)
    assert ''.join(e['payload']['content'] for e in events['events'] if e['kind']=='token')==message['content']
    assert [e['seq'] for e in events['events']]==list(range(1,events['next_seq']+1))
    print('WF1 600 tokens current',{'rows':len(h.store.pool.history),'message_writes':h.store.pool.message_writes,
        'run_writes':h.store.run_writes-run_writes,'token_events':len(events['events'])-1})


async def test_old_receipt_shape_loads_and_continues(harness):
    from core.execution.workflow_receipts import prior_receipt
    def old_stage(key,earlier):
        return {'key':key,'state':'succeeded','output':{'text':'output'},
                'envelope':{'prior_receipts':earlier,'review_evidence':{'snapshot':{'digest':'frozen'}}},
                'receipts':[{'tool':'fs_edit','result':{'path':'index.html','diff':'diff\n'*10000}}]}
    first=old_stage('first',[])
    old={'prior_receipts':[first,old_stage('second',[first])]}
    h=harness; row=await h.new()
    record=h.store.data['lane','owner','run',row['id']]
    previous=deepcopy(old['prior_receipts'])
    for stage in previous:
        stage['kind']='agent'
    record['run']['stages'].extend(previous)
    faces=record['coverage']['definition']['agents']
    receipts=[prior_receipt(s,faces,row['id']) for s in previous]
    assert all('envelope' not in canonical(r) for r in receipts)
    assert any(s.get('envelope',{}).get('prior_receipts') for s in previous)
    read=(await call(h.service,h.auth,'run',run_id=row['id']))['run']
    assert all('prior_receipts' not in s.get('envelope',{}) for s in read['stages'])
    continued=await h.controller.agent(row,'plan',record['coverage']['definition']['stages'][0],{})
    assert continued['text']
    assert h.store.record(row['id'])['run']['stages'][0]['output']==continued
    print('WF1 prior receipt chars',len(canonical(old['prior_receipts'])),len(canonical(receipts)))


async def test_wf1_cancelled_stream_keeps_both_ordered_pieces(harness,monkeypatch):
    from core.execution.agent_turn import AgentTurn,StageContext
    h=harness; row=await h.new(); record=h.store.record(row['id'])
    original=record['run']['stages'][0]
    spec=record['coverage']['definition']['stages'][0]
    stage={**original,'request_id':str(uuid.uuid4()),'conversation_id':str(uuid.uuid4())}
    binding=record['coverage']['bindings']['planner']
    ctx=StageContext(h.controller,row,record,stage,spec,binding,'orchestrator')
    partial=asyncio.Event()

    async def run_loop(messages,backend,face,writer,**kwargs):
        for content in ('Before ','the tool.'):
            writer({'type':'token','content':content})
        writer({'type':'tool_activity','phase':'start','tool':'bob_guide'})
        await ctx.flush()
        writer({'type':'tool_activity','phase':'result','tool':'bob_guide'})
        writer({'type':'token','content':'Partial'})
        await ctx.flush()
        writer({'type':'token','content':' after tool.'})
        partial.set()
        await asyncio.Event().wait()

    monkeypatch.setattr('core.nodes.execute._run_tool_loop',run_loop)
    task=asyncio.create_task(AgentTurn().start(ctx,{}))
    async with asyncio.timeout(5):
        await partial.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    messages=h.store.pool.history
    assert [m['content'] for m in messages]==['Before the tool.','Partial after tool.']
    assert len({m['id'] for m in messages})==2
    assert all(not m['metadata']['workflow_streaming'] for m in messages)


async def test_wf1_quiet_stream_flushes_pending_text(harness,monkeypatch):
    from core.execution.agent_turn import StageContext
    monkeypatch.setattr('core.execution.workflow_controller.REPLY_FLUSH_SECONDS',.02)
    h=harness; row=await h.new(); record=h.store.record(row['id'])
    stage={**record['run']['stages'][0],'request_id':str(uuid.uuid4()),
           'conversation_id':str(uuid.uuid4())}
    ctx=StageContext(h.controller,row,record,stage,{},record['coverage']['bindings']['planner'],'orchestrator')
    ctx.writer({'type':'token','content':'First.'})
    await ctx.flush()
    pending={'type':'token','content':' Still streaming.'}
    ctx.writer(pending); ctx.writer(pending)
    await ctx.flush()
    try:
        async with asyncio.timeout(2):
            while h.store.pool.history[0]['content']=='First.':
                await asyncio.sleep(.005)
        message,=h.store.pool.history
        assert message['content']=='First. Still streaming.' and message['metadata']['workflow_streaming']
    finally:
        await ctx.finish_piece()


@pytest.mark.parametrize('mode,cwd,network,revoked,asks',[
    ('auto','',False,False,False),('approve','',False,False,True),
    ('auto','../outside',False,False,True),('auto','',True,False,True),
    ('auto','',False,True,False),('auto','',False,False,True)])
async def test_wf1_workflow_shell_admission(harness,monkeypatch,mode,cwd,network,revoked,asks):
    from test_builder_session import NODE_HTML_CHECKS
    h=harness; row=await h.new('premade-sprint-board',mode=mode,checks=False)
    missing = mode=='auto' and not cwd and not network and asks
    if missing:
        from core.builder.versions import Versions
        def no_storage(*args,**kwargs):
            raise OSError(28,'full')
        monkeypatch.setattr(Versions, 'git', no_storage)
    worker_calls=[]
    original_answer=ScriptedModel.ainvoke
    original_worker=Builder.worker

    async def answer(model,messages):
        ctx=current.get()
        if ctx.face!='builder':
            return await original_answer(model,messages)
        if model.round==0:
            (ctx.controller.stage_root(ctx.record,ctx.stage)/'index.html').write_text('<script>1</script>',encoding='utf-8')
        model.round+=1
        if revoked:
            h.store.revoked.add(row['id'])
        if model.round<=len(NODE_HTML_CHECKS)+(mode=='approve'):
            if mode=='approve' and model.round==1:  # Exercise a write card and three command cards.
                return AIMessage(content='',tool_calls=[{'name':'fs_write','args':{
                    'path':'note.txt','content':'Note'},'id':'write'}])
            command=NODE_HTML_CHECKS[model.round-1-(mode=='approve')]
            return AIMessage(content='I will check the HTML.',tool_calls=[{'name':'shell_run','args':{
                'command':command,'cwd':cwd,'network':network},'id':f'check-{model.round}'}])
        return AIMessage(content='Finished checks.')

    async def worker(self,auth,root,operation,args):
        if operation=='shell_run':
            assert (root/'index.html').is_file()
            worker_calls.append((root,args))
            if cwd:
                raise ExecutionError('scope_denied',403)
            return {'status':'completed','exit_code':0,'cleanup':'idle_proved','stdout':'HTML passed'}
        return await original_worker(self,auth,root,operation,args)

    monkeypatch.setattr(ScriptedModel,'ainvoke',answer)
    monkeypatch.setattr(Builder,'worker',worker)
    run=await drive(h,row)
    events=h.store.events['lane','owner',row['id']]
    approvals={a['id']:a for a in h.store.pool.approvals.values() if a['kind']=='command'}
    waits=[e['payload']['wait'] for e in events if e['kind']=='wait' and e['payload']['wait']['record_id'] in approvals]
    assert bool(waits)==asks
    if revoked:
        assert not worker_calls and not approvals
    elif mode=='auto' and not cwd and not network:
        assert run['status']=='completed',run['reason']
        assert len(worker_calls)==6 and all(root!=h.roots[run['project_id']] for root,_ in worker_calls)
        if missing:
            assert len({wait['wait_id'] for wait in waits})==1
            assert json.loads(approvals[waits[0]['record_id']]['detail'])['no_backup']
        else:
            assert all(a['state']=='allowed' and a['mode']=='auto' and
                       json.loads(a['detail'])['allowed_by']=='workflow_auto' for a in approvals.values())


async def test_wf1_interactive_auto_runs_node_checks_with_a_version_or_asks(harness):
    from time import time
    from test_builder_session import NODE_HTML_CHECKS
    h=harness
    row=await h.new()
    project_id=h.store.record(row['id'])['run']['project_id']
    (h.roots[project_id]/'index.html').write_text('<script>1</script>',encoding='utf-8')
    conversation=uuid.uuid4()
    h.store.pool.conversations[str(conversation)]={'project_id':uuid.UUID(project_id),'owner':h.auth.owner}
    h.store.pool.modes[str(conversation)]=dict(conversation_id=conversation,project_id=uuid.UUID(project_id),
        mode='auto',session_id='interactive',session_until=time()+600,
        authority_scope=digest(h.auth.scope),credential_epoch=h.auth.credential_epoch,expires_at=None,revision=1)
    builder=Builder(h.store.pool)
    for count,command in enumerate(NODE_HTML_CHECKS,1):
        task=asyncio.create_task(builder.tool(h.auth,str(conversation),'shell_run',{'command':command}))
        try:
            async with asyncio.timeout(2):
                while len(h.store.pool.approvals)<count and not task.done():
                    await asyncio.sleep(.005)
            card=list(h.store.pool.approvals.values())[-1]
            assert card['mode']=='auto' and json.loads(card['detail'])['allowed_by']=='auto', 'A command inside the project needs no card.'
        finally:
            task.cancel()
            await asyncio.gather(task,return_exceptions=True)
