"""Server round trips with a disposable project and a local worker."""
import json
from types import SimpleNamespace
from uuid import UUID

import pytest
import pytest_asyncio

from core.builder import service, versions
from live_replies import Reply, phone_frame
from tests.test_builder_postgres import builder, mode
from tests.test_builder_versions_postgres import tool
from tests.test_builder_w1_postgres import approve, second_chat
from tests.test_durable_runs_v2 import pg
from tests.test_workflow_wakes_postgres import workflow, admit, claim, call

pytestmark = pytest.mark.asyncio


@pytest_asyncio.fixture
async def db(builder):
    return builder.pg, SimpleNamespace(lane='lane', owner='owner', credential_epoch=7,
                                      conversation_id=UUID(builder.conversation))


async def gate(h, project):
    _, run = await admit(h, origin=False, gate=True, project_id=project)
    row = await claim(h, run)
    async def lease(c, record):
        await h.store.wf_writer(c,row,h.auth,record,record['run']['stages'][0])
    await h.controller.change(row,lease)
    await h.controller.tick(row)
    async with h.store.transaction() as c:
        return (await h.service.run_record(c,h.auth,run['id']))['run']


async def test_b3_deny_then_use_project(builder, workflow, monkeypatch):
    h = builder
    current = await gate(workflow,h.project)
    wait, = current['needs_you']
    await call(workflow.service, workflow.click,'gate',run_id=current['id'],wait_id=wait['wait_id'],
               decision='reject',expected_revision=current['revision'],request_key='reject')
    await mode(h,'auto')
    assert (await tool(h,'fs_write',path='hello',content='test'))['status']=='completed'
    version, = (await tool(h,'checkpoint_list'))['items']
    worker = h.service.worker
    async def local(auth,root,operation,args):
        if operation == 'shell_run':
            import subprocess
            assert args['command']=='pwd'
            return {'exit_code':subprocess.run(['pwd'],cwd=root,check=True).returncode}
        return await worker(auth,root,operation,args)
    monkeypatch.setattr(h.service,'worker',local)
    assert (await tool(h,'shell_run',command='pwd'))['exit_code']==0
    assert (await tool(h,'checkpoint_restore',checkpoint_id=version['checkpoint_id']))['restored']
    assert not (h.root/'hello').exists()
    assert (await gate(workflow,h.project))['status']=='needs_you'


async def test_b3_startup_and_quarantine(builder,workflow):
    h = workflow
    await gate(h,builder.project)
    await h.pool.execute("UPDATE agent_runs SET status='blocked',workflow_state=jsonb_set(workflow_state,'{run,status}','\"blocked\"')")
    await h.pool.execute("""UPDATE agent_runs SET workflow_state=jsonb_set(workflow_state,'{run,history}',
                          '{"apply_intent":{"state":"intent"}}')""")
    await h.store.initialize()
    assert await h.pool.fetchval("SELECT quarantined FROM workflow_workspace_leases")
    await h.pool.execute("""UPDATE agent_runs SET workflow_state=workflow_state #- '{run,history}'""")
    await h.pool.execute("UPDATE workflow_workspace_leases SET quarantined=false")
    await h.store.initialize()
    assert not await h.pool.fetchval("SELECT count(*) FROM workflow_workspace_leases")


async def test_b4_delete_warning(builder,monkeypatch):
    h = builder
    await mode(h,'suggest')
    monkeypatch.setattr(versions,'MAX_FILE',10)
    name = 'Birthday 2026.mp4'
    (h.root/name).write_bytes(b'x'*20)
    card = (await tool(h,'fs_delete',path=name))['approval']
    line = 'No copy of Birthday 2026.mp4 is kept. It cannot come back.'
    assert card['detail']['copy_warning']==line
    assert line in card['display']['lines'] and line in str(card['about'])
    (h.root/'small').touch()
    assert 'copy_warning' not in (await tool(h,'fs_delete',path='small'))['approval']['detail']


async def test_b6_hidden_receipt(builder):
    h = builder
    await mode(h,'auto')
    (h.root/'.hidden').mkdir()
    note = h.root/'.hidden/file'
    note.touch()
    await tool(h,'fs_write',path='normal',content='one')
    version, = (await tool(h,'checkpoint_list'))['items']
    note.unlink()
    result = await tool(h,'checkpoint_restore',checkpoint_id=version['checkpoint_id'])
    assert 'Cannot check: .hidden (changed since, no copy)' in result['detail']


@pytest.mark.parametrize('stopped',[False,True])
async def test_b11_and_b8_single_change(builder,monkeypatch,stopped):
    h = builder
    other = await second_chat(h)
    if stopped:
        async def interrupted(*args):
            (h.root/'started').touch()
            return dict(status='stopped',cleanup='idle_proved',execution_ids=['job'],end_turn=True)
        monkeypatch.setattr(h.service,'worker_for_task',interrupted)
        await mode(other,'suggest')
        result = await approve(other,await tool(other,'shell_run',command='touch started'))
        assert result['status']=='stopped'
    else:
        await tool(other,'fs_write',path='one',content='one')
    await mode(h,'suggest')
    version, = (await tool(h,'checkpoint_list'))['items']
    card = (await tool(h,'checkpoint_restore',checkpoint_id=version['checkpoint_id']))['approval']
    assert 'Garden plan' in str(card['about'])
    if stopped:
        assert 'The command had already started. It may have changed files. Say "go back" to undo.' in result['detail']
        assert '1 file' in result['detail']


async def test_b12_b14_steps(builder,monkeypatch):
    monkeypatch.setattr('core.builder.private_copies.Private.expected', lambda *a: set())  # As when there is no room for a copy of hidden files.
    from core.builder.summary import activity
    h = builder
    await mode(h,'auto')
    (h.root/'.hidden').touch()
    path = 'dir/hello.txt'
    result = await tool(h,'fs_write',path=path,content='private data')
    reply = Reply('owner','cid','rid','owner','builder')
    for op,receipt,label in [
        ('fs_write',result,'Changed hello.txt'),
        ('fs_delete',{'status':'completed','path':'dir/Trip.jpg'},'Deleted Trip.jpg'),
        ('fs_read',{'path':'dir/notes.md','content':'private data'},'Read notes.md'),
        ('shell_run',{'status':'completed'},'Ran a command'),
        ('shell_run',{'status':'proposed'},'Asked to run a command'),
        ('shell_run',{'status':'parked'},'Asked to run a command'),
        ('shell_run',{'status':'denied'},'Not done, you said no'),
        ('shell_run',{'status':'expired'},'Not done, the card expired'),
        ('checkpoint_restore',{'status':'completed'},'Went back to an earlier version'),
        ('checkpoint_restore',{'status':'refused'},'Could not go back')]:
        frame = dict(type='tool_activity',tool=op)
        start = reply.tool(dict(frame,phase='start'))
        event = reply.tool(dict(frame,phase='result',ok=True,**activity(op,json.dumps(receipt))))
        assert start['n']==event['n'] and event['step']==label
        assert 'private data' not in str(phone_frame(event))
        if op=='fs_write':
            assert event['warning']==reply.saved_steps()[0]['warning']==result['warning']
    assert 'dir/' not in str(reply.saved_steps()) and 'private data' not in str(reply.saved_steps())


async def test_b16_archived_message(builder,monkeypatch):
    from core.execution import chat_context,chat_records
    from unittest.mock import AsyncMock
    monkeypatch.setattr('core.execution.owner.check_epoch',AsyncMock())
    import time
    h = builder
    await mode(h,'auto')
    await h.pg.execute('ALTER TABLE conversations ADD COLUMN IF NOT EXISTS archived_project_id uuid')
    await h.pg.execute('UPDATE projects SET is_archived=true')
    await h.pg.execute('UPDATE conversations SET archived_project_id=project_id,project_id=NULL')
    monkeypatch.setattr(chat_records,'POOL',h.pg)
    token = chat_context.current.set(dict(face_id='builder',exp=time.time()+60,
        authority=h.auth.as_dict(),conversation_id=h.conversation))
    try:
        result = json.loads(await service.invoke('checkpoint_restore',{'checkpoint_id':'x'}))
    finally:
        chat_context.current.reset(token)
    assert result['error']['code']=='builder_project_binding_changed'
    assert result['message']=='This project is archived. Bring it back to change files or go back.'


async def test_b17g_halfway_copy(builder):
    h = builder
    await mode(h,'auto')
    await tool(h,'fs_write',path='one',content='first')
    version, = (await tool(h,'checkpoint_list'))['items']
    await tool(h,'checkpoint_restore',checkpoint_id=version['checkpoint_id'])
    await h.pg.execute("UPDATE builder_approvals SET execution_state='unknown' WHERE summary='checkpoint_restore'")
    normal, complete = (await tool(h,'checkpoint_list'))['items']
    assert normal==version
    assert complete['first_change']=='Everything as it was before going back'
    # The next going back saves what is there now, which may be a mix.
    await tool(h,'checkpoint_restore',checkpoint_id=version['checkpoint_id'])
    again, normal, mixed = (await tool(h,'checkpoint_list'))['items']
    assert (again['checkpoint_id'],normal)==(complete['checkpoint_id'],version)
    assert mixed['first_change']=='Half-way state, made while going back was interrupted'


async def test_b3_expired_question_and_live_lease(builder,workflow):
    from datetime import timedelta
    h = workflow
    current = await gate(h,builder.project)
    await h.store.initialize()
    assert await h.pool.fetchval('SELECT count(*) FROM workflow_workspace_leases')==1
    await h.pool.execute("UPDATE agent_runs SET grant_expires_at=clock_timestamp()-interval '1 minute'")
    h.controller.executor.clock = lambda: h.clock + timedelta(hours=2)
    await h.controller.tick(await claim(h,current))
    assert await h.pool.fetchval("SELECT status FROM agent_runs")=='expired'
    assert not await h.pool.fetchval("SELECT count(*) FROM workflow_workspace_leases")


async def test_b4_other_omissions(builder,monkeypatch):
    h = builder
    await mode(h,'suggest')
    monkeypatch.setenv('BOB_BUILDER_VERSION_BYTES','8')
    (h.root/'small').write_bytes(b'1234')
    (h.root/'large').write_bytes(b'1234567')
    generated = h.root/'cache'
    generated.mkdir()
    (generated/'CACHEDIR.TAG').touch()
    (generated/'item').touch()
    for path in ('large','cache/item'):
        card = (await tool(h,'fs_delete',path=path))['approval']
        assert 'No copy of ' in card['detail']['copy_warning']


async def test_b7_service_round_trip(builder):
    h = builder
    await mode(h,'auto')
    path = r'Budget 50%/Bills: March\2026.txt'
    await tool(h,'fs_write',path=path,content='first')
    await tool(h,'fs_edit',path=path,old='first',new='second')
    assert (await tool(h,'fs_list',path='Budget 50%'))['items']==[path.split('/')[1]]
    assert (await tool(h,'fs_search',pattern='second'))['matches'][0]['path']==path
    assert (await tool(h,'fs_read',path=path))['content']=='second'
    assert (await tool(h,'preview_file',path=path))['size']==6
    assert (await tool(h,'fs_delete',path=path))['deleted']


@pytest.mark.parametrize('started',[True,False])
async def test_b8_stop_receipt_after_cancellation(builder,monkeypatch,started):
    import asyncio
    h = builder
    await mode(h,'suggest')
    entered = asyncio.Event()
    async def running(auth,root,op,args):
        if started:
            (root/'first').touch()
            (root/'second').touch()
        entered.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError as exc:
            exc.worker_cleanup = 'idle_proved'
            exc.worker_started = started
            exc.execution_ids = ['attempt']
            raise
    monkeypatch.setattr(h.service,'worker',running)
    proposal = await tool(h,'shell_run',command='touch first second')
    async with asyncio.timeout(5):
        task = asyncio.create_task(approve(h,proposal))
        await entered.wait()
        await h.service.command(h.auth,'builder.task.end',{'conversation_id':h.conversation})
        result = await task
    saved = json.loads(await h.pg.fetchval("SELECT result FROM builder_approvals"))
    assert saved == result and result['status']=='stopped'
    if started:
        assert 'already started' in result['detail'] and '2 files differ' in result['detail']
    else:
        assert 'already started' not in result.get('detail','')


async def test_b14_live_warning_and_name_limits():
    from core.builder.summary import activity
    reply = Reply('owner','cid','rid','owner','builder')
    for card in (False,True):
        result = json.dumps(dict(path='dir/'+'x'*120, status='completed',had_card=card,
                                 warning='y'*700,stdout='private'))
        event = reply.tool(dict(type='tool_activity',tool='fs_write',phase='result',
                                ok=True,**activity('fs_write',result)))
        step = reply.saved_steps()[-1]
        assert event['step']==step['text']=='Changed '+'x'*60
        assert event.get('warning')==step.get('warning')==(None if card else 'y'*500)
        assert 'private' not in str(event)


async def test_b12_existing_activity_frames():
    reply = Reply('owner','cid','rid','owner','builder')
    start = reply.tool(dict(tool='fs_delete',phase='start',args='{"path":"dir/photo.jpg"}'))
    assert start['step']=='Deleting photo.jpg'
    done = reply.tool(dict(tool='fs_delete',phase='result',ok=True,preview='{"status":"denied"}'))
    assert done['step']=='Not done, you said no'


@pytest.mark.parametrize('proof',[True,False])
async def test_b8_stop_of_the_whole_reply_without_a_card(builder,monkeypatch,proof):
    import asyncio
    h = builder
    await mode(h,'yolo',yolo_acknowledged=True)
    entered = asyncio.Event()
    async def running(auth,root,op,args):
        from core.builder.service import execution
        execution.get()['dispatched'] = True
        (root/'first').touch()
        entered.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError as exc:
            if proof:
                exc.worker_cleanup, exc.worker_started, exc.execution_ids = 'idle_proved', True, ['attempt']
            raise
    monkeypatch.setattr(h.service,'worker',running)
    async with asyncio.timeout(5):
        task = asyncio.create_task(tool(h,'shell_run',command='touch first'))
        await entered.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    row = await h.pg.fetchrow("SELECT execution_state,result FROM builder_approvals")
    saved = json.loads(row['result'])
    if proof:
        assert row['execution_state']==saved['status']=='stopped'
        assert 'already started' in saved['detail'] and '1 file differs' in saved['detail']
    else:
        assert row['execution_state']==saved['status']=='unknown'


@pytest.mark.parametrize('tool,action,running', [
    ('fs_delete', 'delete Plan.md', 'Deleting Plan.md'),
    ('fs_write', 'change Plan.md', 'Changing Plan.md'),
    ('fs_edit', 'change Plan.md', 'Changing Plan.md'),
    ('fs_move', 'move Plan.md', 'Moving Plan.md'),
    ('shell_run', 'run a command', 'Running a command'),
    ('checkpoint_restore', 'go back to an earlier version', 'Going back to an earlier version')])
async def test_w6_approval_steps(tool, action, running):
    reply = Reply('owner','cid','rid','owner','builder')
    frame = dict(type='tool_activity', phase='start', tool=tool, filename='Plan.md')
    first = reply.tool(dict(frame, outcome='asking'))
    assert first['step'] == 'Asks to ' + action
    stopped, = reply.saved_steps("user")
    assert stopped['text'] == 'Not done, you stopped it' and stopped['ok']
    began = reply.tool(dict(frame, outcome='running'))
    assert began['n'] == first['n'] and began['step'] == running
    done = reply.tool(dict(frame, phase='result', ok=True, outcome='completed'))
    assert done['n'] == began['n'] and len(reply.saved_steps()) == 1
    for outcome, reason in [('denied','you said no'), ('expired','the card expired'), ('stopped','you stopped it')]:
        reply.tool(dict(frame, outcome='asking'))
        end = reply.tool(dict(frame, phase='result', ok=True, outcome=outcome))
        assert end['step'] == reply.saved_steps()[-1]['text'] == 'Not done, ' + reason
        assert reply.saved_steps()[-1]['ok']


async def test_w6_restore_step_keeps_reason_even_with_clipped_preview():
    from core.builder.summary import activity
    reply = Reply('owner','cid','rid','owner','builder')
    reason = 'Cannot check: .hidden (changed since, no copy).'
    data = json.dumps(dict(status='completed', restored=False, detail=reason, names=['private']*100))
    for fields in (activity('checkpoint_restore', data), {}):
        event = reply.tool(dict(tool='checkpoint_restore', phase='result', ok=True,
                                preview=data[:400] if fields else data, **fields))
        assert event['step'] == reply.saved_steps()[-1]['text'] == 'Nothing could be brought back. ' + reason
        assert 'private' not in event['step']
