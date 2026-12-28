"""Phone Builder boundary and opt-in transactional PostgreSQL journal gate."""
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock
import os
import uuid
import pytest
from core.execution.models import Authority,ExecutionError


@pytest.fixture(autouse=True)
def mock_redis():
    yield


@pytest.mark.asyncio
@pytest.mark.parametrize('decision,network',[('allow_session',False),('allow_project',False),('allow_once',True),('deny',True)])
async def test_phone_builder_never_adds_standing_or_network_permission(monkeypatch,decision,network):
    from core.builder.service import Builder
    from core.execution import owner
    monkeypatch.setattr(owner,'require_owner',AsyncMock())
    builder=Builder(None)
    builder.store.approval=AsyncMock(return_value={'conversation_id':'conversation','kind':'write',
        'payload':{'operation':'network_request' if network else 'fs_write'}})
    builder.store.mode=AsyncMock(return_value={})
    auth=Authority('lane','owner','owner',{},'human',channel_principal='channel:kind:owner')
    with pytest.raises(ExecutionError) as exc:
        await builder.approve(auth,{'approval_id':'id','decision':decision,'request_key':'once'})
    assert exc.value.code=='channel_not_allowed'


@pytest.mark.asyncio
@pytest.mark.parametrize('obligation', [
    'unfollowed-nine-tables', 'invalid-conversation', 'parallel-open-writers',
    'late-commit-delivered-once', 'irrelevant-updates', 'retention-hourly',
    'migration-twice', 'written-order', 'quiet-restart', 'follow-renewal', 'observer-error-cannot-fail-source', 'source-rollback',
])
async def test_channel_journal_real_postgres(obligation):
    """Isolated full-schema gate. Each failed parameter names the broken promise.

    DDL/setup commits before opening independent writers; a single outer test
    transaction would hide the schema and could not exercise commit visibility.
    Only this random schema is ever removed. No live service/model is called.
    """
    url=os.environ.get('WORKFLOW_TEST_POSTGRES_URL')
    if not url: pytest.skip('WORKFLOW_TEST_POSTGRES_URL not configured; real channel journal DDL not run')
    import asyncio
    import json
    import asyncpg
    from core.execution.store import Store
    conn=await asyncpg.connect(url)
    schema='ch2b_'+uuid.uuid4().hex
    peers=[]
    try:
        await conn.execute('CREATE SCHEMA '+schema)
        await conn.execute('SET search_path TO '+schema)
        root=Path(__file__).resolve().parents[2]
        initial=(root/'init.sql').read_text(encoding='utf-8').replace('CREATE EXTENSION IF NOT EXISTS "uuid-ossp";','')
        await conn.execute(initial)
        class Pool:
            @asynccontextmanager
            async def acquire(self): yield conn
        await Store(Pool(),'lane').initialize()
        migration=(root/'migrations/2026-11-20_channel_events.sql').read_text(encoding='utf-8')
        conversation=uuid.uuid4()
        await conn.execute("INSERT INTO conversations(id,user_id) VALUES($1,'owner')",conversation)
        await conn.execute("INSERT INTO agent_team_heads VALUES('lane','owner','test',1)")
        await conn.execute("INSERT INTO agent_team_versions(lane,owner,id,revision,actor,boundary,definition) VALUES('lane','owner','test',1,'owner','test','{}')")
        async def run(identifier, reference):
            await conn.execute("""INSERT INTO agent_runs(lane,owner,id,actor,boundary,run_authority,team,team_revision,snapshot,request,status)
                VALUES('lane','owner',$1,'owner','test','{}','test',1,'{}',$2::jsonb,'running')""",
                identifier,json.dumps({'conversation_id':reference}))
        await run('seed',str(conversation))
        job='1'*32
        await conn.execute("""INSERT INTO tool_jobs(lane,owner,id,run_id,actor,boundary,attachment_id,project_id,registration,
            workspace_id,role,request,base_digest,operation_id)
            VALUES('lane','owner',$1,'seed','owner','test','test','test','{}','test','proposer','{}','test','test')""",job)
        statements={
            'messages': ("INSERT INTO messages(conversation_id,role,content) VALUES($1,'assistant','Reply text')",[conversation]),
            'chat_questions': ("INSERT INTO chat_questions(id,conversation_id,user_id,question,choices,expires_at) VALUES('question',$1,'owner','Continue?','[\"Yes\",\"No\"]',2000000000)",[conversation]),
            'approvals': ("INSERT INTO approvals(conversation_id,user_id,action_type,details) VALUES($1,'owner','task_approval','{}')",[conversation]),
            'builder_approvals': ("""INSERT INTO builder_approvals(id,lane,owner,conversation_id,project_id,session_id,turn_id,kind,mode,summary,detail,payload,expires_at)
                VALUES('builder','lane','owner',$1,$2,'test','test','command','approve','Run checks','{}','{}',2000000000)""",[conversation,uuid.uuid4()]),
            'agent_admission_intents': ("""INSERT INTO agent_admission_intents(lane,owner,id,run_id,boundary,authority,request,snapshot,proposal_digest,workflow_coverage)
                VALUES('lane','owner','proposal','seed','test','{}','{}','{}','digest',$1::jsonb)""",[json.dumps({'proposal':{'id':'proposal','origin_conversation_id':str(conversation),'state':'proposed'}})]),
            'agent_runs': ("UPDATE agent_runs SET status='completed' WHERE id='seed'",[]),
            'chat_work_receipts': ("INSERT INTO chat_work_receipts(conversation_id,user_id,tool,payload) VALUES($1,'owner','workflows.status','{}')",[conversation]),
            'agent_flags': ("INSERT INTO agent_flags(lane,owner,run_id,id,episode_key,cause,phase) VALUES('lane','owner','seed','flag','test','worker_outcome_unknown','dispatch')",[]),
            'job_proposals': ("INSERT INTO job_proposals(lane,owner,job_id,digest,payload) VALUES('lane','owner',$1,'digest','{}')",[job]),
        }
        async def write_all():
            for table,(sql,args) in statements.items():
                try: await conn.execute(sql,*args)
                except Exception as exc: pytest.fail(obligation+': source write to '+table+' failed: '+str(exc))
                if obligation=='unfollowed-nine-tables':
                    assert await conn.fetchval('SELECT count(*) FROM channel_events')==0, 'unfollowed '+table+' recorded an event'
        async def follow(c=conversation,age='0 days'):
            await conn.execute("INSERT INTO channel_follows(conversation_id,owner,last_read) VALUES($1,'owner',clock_timestamp()-($2::text)::interval)",c,age)
        async def peer():
            c=await asyncpg.connect(url); peers.append(c)
            await c.execute('SET search_path TO '+schema)
            await c.execute("SET statement_timeout='2000ms'")
            return c
        async def reply(c,text):
            return await asyncio.wait_for(c.fetchval("INSERT INTO messages(conversation_id,role,content) VALUES($1,'assistant',$2) RETURNING id",conversation,text),3)
        async def number(): await conn.execute('SELECT channel_number_events()')
        async def read(after=0):
            await number()
            return await conn.fetch('SELECT seq,source_id FROM channel_events WHERE seq>$1 ORDER BY seq LIMIT 100',after)

        if obligation=='unfollowed-nine-tables':
            await write_all()
        elif obligation=='invalid-conversation':
            await follow()
            for i,ref in enumerate((None,'','not-a-uuid',str(uuid.uuid4()))):
                await run('invalid'+str(i),ref)
                sql,_=statements['agent_admission_intents']
                await conn.execute(sql.replace("'proposal'","'invalid-proposal-"+str(i)+"'"),
                    json.dumps({'proposal':{'origin_conversation_id':ref}}))
            await conn.execute("INSERT INTO approvals(conversation_id,user_id,action_type,details) VALUES(NULL,'owner','task_approval','{}')")
            await conn.execute("INSERT INTO messages(conversation_id,role,content) VALUES(NULL,'assistant','No conversation')")
            assert await conn.fetchval('SELECT count(*) FROM channel_events')==0, 'invalid reference emitted an event'
        elif obligation in {'parallel-open-writers','late-commit-delivered-once'}:
            await follow()
            left,right=await peer(),await peer()
            t1,t2=left.transaction(),right.transaction()
            await t1.start(); await t2.start()
            try:
                first=await reply(left,'inserted first; committed last')
                second=await reply(right,'inserted second; committed first')
                assert not left.is_closed() and left.is_in_transaction() and right.is_in_transaction(), 'both statements must return with both transactions open'
                assert await conn.fetchval('SELECT count(*) FROM channel_events')==0, 'uncommitted event leaked'
                if obligation=='late-commit-delivered-once':
                    await t2.commit()
                    rows=await read()
                    assert [r['source_id'] for r in rows]==[str(second)], 'reader missed the earlier commit'
                    cursor=rows[-1]['seq']
                    await t1.commit()
                    rows=await read(cursor)
                    assert [r['source_id'] for r in rows]==[str(first)], 'late commit landed behind the cursor or replayed another event'
                    assert not await read(rows[-1]['seq']), 'late commit was delivered twice'
                else:
                    await t1.commit(); await t2.commit()
            finally:
                if left.is_in_transaction(): await t1.rollback()
                if right.is_in_transaction(): await t2.rollback()
        elif obligation=='irrelevant-updates':
            await follow(); await write_all()
            count=await conn.fetchval('SELECT count(*) FROM channel_events')
            assert count==9, 'followed writes must exercise all nine trigger functions'
            assert json.loads(await conn.fetchval("SELECT payload FROM channel_events WHERE kind='reply'"))=={}, 'reply text was copied into the journal'
            payload=json.loads(await conn.fetchval("SELECT payload FROM channel_events WHERE kind='run'"))
            assert not {'stages','budget','workflow_state','request'} & payload.keys(), 'run journal copied the whole run'
            payload=json.loads(await conn.fetchval("SELECT payload FROM channel_events WHERE kind='receipt'"))
            assert set(payload['result'])=={'status','summary'}, 'work receipt copied an unbounded tool result'
            for sql in ("UPDATE messages SET content=content", "UPDATE chat_questions SET question=question",
                        "UPDATE approvals SET details=details", "UPDATE builder_approvals SET summary=summary",
                        "UPDATE agent_admission_intents SET revision=revision+1",
                        "UPDATE agent_runs SET revision=revision+1,workflow_state=jsonb_build_object('unrelated',true)",
                        "UPDATE agent_flags SET revision=revision+1"):
                await conn.execute(sql)
                assert await conn.fetchval('SELECT count(*) FROM channel_events')==count, 'irrelevant update emitted an event: '+sql
            # Receipts and tool-job proposals are immutable in the full schema.
            await conn.execute("UPDATE chat_questions SET answer='Yes' WHERE id='question'")
            assert await conn.fetchval('SELECT count(*) FROM channel_events')==count, 'answering a question replayed it'
        elif obligation=='retention-hourly':
            await follow(); await reply(conn,'fresh')
            stale=uuid.uuid4(); await conn.execute("INSERT INTO conversations(id,user_id) VALUES($1,'owner')",stale)
            await follow(stale,'31 days')
            await conn.execute("INSERT INTO channel_events(owner,conversation_id,kind,source_id,payload,created_at) VALUES('owner',$1,'reply','old','{}',clock_timestamp()-interval '15 days')",conversation)
            await number()
            assert await conn.fetchval("SELECT count(*) FROM channel_events WHERE source_id='old'")==0, '14-day event cleanup failed'
            assert await conn.fetchval('SELECT count(*) FROM channel_follows WHERE conversation_id=$1',stale)==0, '30-day follower cleanup failed'
            assert await conn.fetchval('SELECT count(*) FROM channel_events')==1, 'cleanup deleted a fresh event'
            await follow(stale,'31 days')
            count=await conn.fetchval('SELECT count(*) FROM channel_events')
            await conn.execute("INSERT INTO messages(conversation_id,role,content) VALUES($1,'assistant','inactive phone')",stale)
            assert await conn.fetchval('SELECT count(*) FROM channel_events')==count, 'inactive phone kept journaling without a reader'
            await number()
            assert await conn.fetchval('SELECT count(*) FROM channel_follows WHERE conversation_id=$1',stale)==1, 'cleanup ran twice in one hour'
            await conn.execute("UPDATE channel_maintenance SET last_clean=clock_timestamp()-interval '2 hours'"); await number()
            assert await conn.fetchval('SELECT count(*) FROM channel_follows WHERE conversation_id=$1',stale)==0, 'cleanup did not resume next hour'
        elif obligation=='migration-twice':
            await follow(); source=await reply(conn,'kept through reapplication'); await number()
            old=await conn.fetchval('SELECT seq FROM channel_events')
            await conn.execute(migration); await conn.execute(migration)
            assert await conn.fetchval('SELECT seq FROM channel_events WHERE source_id=$1',str(source))==old, 'reapplication changed an existing cursor'
            await reply(conn,'after reapplication'); rows=await read(old)
            assert len(rows)==1 and rows[0]['seq']>old, 'reapplication duplicated triggers or delivery numbers'
        elif obligation=='written-order':
            await follow()
            sources=[str(await reply(conn,'reply '+str(i))) for i in range(40)]
            rows=await read()
            assert [r['source_id'] for r in rows]==sources, 'events of one batch were not numbered in the order written'
        elif obligation=='quiet-restart':
            await follow(); await reply(conn,'before the quiet period'); rows=await read()
            cursor=rows[-1]['seq']
            await conn.execute('DELETE FROM channel_events')
            await conn.execute(migration)
            await reply(conn,'after the restart'); rows=await read(cursor)
            assert len(rows)==1 and rows[0]['seq']>cursor, 'a start after every event was deleted numbered the next one at or below the cursor'
        elif obligation=='follow-renewal':
            await follow(age='10 minutes')
            before=await conn.fetchval('SELECT last_read FROM channel_follows WHERE conversation_id=$1',conversation)
            renew="""INSERT INTO channel_follows(conversation_id,owner,last_read) VALUES($1,$2,clock_timestamp())
                ON CONFLICT(conversation_id) DO UPDATE SET owner=EXCLUDED.owner,last_read=EXCLUDED.last_read
                WHERE channel_follows.owner<>EXCLUDED.owner
                   OR channel_follows.last_read<clock_timestamp()-interval '1 hour'"""
            source=(root/'bobclaw-gateway/routers/channels.py').read_text(encoding='utf-8')
            assert ' '.join(renew.split()) in ' '.join(source.split()), 'this test no longer runs the statement the events route ships'
            await conn.execute(renew,conversation,'owner')
            assert await conn.fetchval('SELECT last_read FROM channel_follows WHERE conversation_id=$1',conversation)==before, 'a recent follow was rewritten on a poll'
            await conn.execute("UPDATE channel_follows SET last_read=clock_timestamp()-interval '2 hours'")
            await conn.execute(renew,conversation,'owner')
            assert await conn.fetchval('SELECT last_read FROM channel_follows WHERE conversation_id=$1',conversation)>before, 'a follow older than an hour was not renewed'
            await conn.execute(renew,conversation,'someone-else')
            assert await conn.fetchval('SELECT owner FROM channel_follows WHERE conversation_id=$1',conversation)=='someone-else', 'a changed owner was not recorded'
        elif obligation=='observer-error-cannot-fail-source':
            await follow()
            await conn.execute("ALTER TABLE channel_events ADD CONSTRAINT test_observer_fault CHECK(kind<>'reply')")
            source=await reply(conn,'must survive a journal fault')
            assert await conn.fetchval('SELECT content FROM messages WHERE id=$1',source)=='must survive a journal fault', 'observer failed source write'
            assert await conn.fetchval('SELECT count(*) FROM channel_events')==0, 'fault injection did not lose only the event'
        elif obligation=='source-rollback':
            await follow(); t=conn.transaction(); await t.start(); await reply(conn,'rolled back'); await t.rollback()
            assert not await read(), 'rolled-back source left a delivery event'
    finally:
        for c in peers: await c.close()
        try: await conn.execute('DROP SCHEMA IF EXISTS '+schema+' CASCADE')
        finally: await conn.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('operation,args',[('runs.resume',{'budget':{'start_calls':100}}),
    ('flags.resolve',{'decision':'authorize_budget'})])
async def test_core_phone_cannot_change_budget_through_work_operation(monkeypatch,operation,args):
    import json,time
    from core.execution import api,owner
    from core.config import config
    from core.permissions import execution_vouch
    monkeypatch.setattr(owner,'require_owner',AsyncMock())
    monkeypatch.setattr(config,'BOBCLAW_SECRET','channel-test-secret')
    auth=Authority(api.lane_id(),'owner','owner',{},'human',policy_epoch=api.policy_epoch(config.BOBCLAW_SECRET),
        channel_principal='channel:kind:owner')
    now=int(time.time());envelope={'operation':operation,'args':args,'authority':auth.as_dict(),'iat':now,'exp':now+30}
    class Request:
        match_info={'operation':operation}
        app={api.SERVICE_KEY:NS()}
        async def json(self):return {'envelope':envelope,'vouch':execution_vouch(envelope,config.BOBCLAW_SECRET)}
    result=await api.command(Request())
    assert result.status==403
    assert json.loads(result.text)['error']['code']=='channel_not_allowed'
