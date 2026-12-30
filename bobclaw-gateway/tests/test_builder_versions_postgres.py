"""Builder version acceptance with real projects, local Git and disposable Postgres."""
import asyncio
import base64
import json
from uuid import uuid4
import os
import uuid
import zlib

from tests.test_builder_postgres import builder, mode
from tests.test_durable_runs_v2 import pg
from core.builder.files import checkpoint_snapshot
from core.builder.retention import sweep
from core.builder.service import turn_id
from core.builder.versions import Versions
from core.execution.models import canonical


async def tool(h, op, **args):
    return await h.service.tool(h.auth, h.conversation, op, args)


async def test_preview_stale_restore_and_legacy_rollback(builder):
    h = builder
    await mode(h,'suggest')
    path = h.root/'file'
    path.write_bytes(b'old')
    (h.root/'deleted').touch()
    legacy = checkpoint_snapshot(h.root)
    legacy['encoding'] = 'zlib-base64'
    legacy['blobs'] = {k:base64.b64encode(zlib.compress(raw)).decode() for k,raw in legacy['blobs'].items()}
    await h.pg.execute("""INSERT INTO builder_checkpoints
        (id,lane,owner,conversation_id,project_id,turn_id,snapshot)
        VALUES('legacy','lane','owner',$1,$2,'first',$3::jsonb)""",
        uuid.UUID(h.conversation), h.project, canonical(legacy))
    path.write_bytes(b'now')
    (h.root/'deleted').unlink()
    (h.root/'new').touch()
    card = (await tool(h,'checkpoint_restore',checkpoint_id='legacy'))['approval']
    assert card['detail']['restore']['counts'] == {'change':1,'appear':1,'disappear':1}
    assert {f['value'] for f in card['about']['facts']} == {'1 new file goes away: new','1 file comes back: deleted','1 file changes: file',
        'Not made in that reply, but they change or go away too: file, new'}
    path.write_bytes(b'owner')
    (h.root/'new-after-preview').touch()
    result = await h.service.approve(h.owner,dict(approval_id=card['approval_id'],
                                                decision='allow_once',request_key='stale'))
    assert result['result']['error']['code'] == 'builder_preimage_changed'
    assert path.read_bytes() == b'owner' and (h.root/'new').exists() and not h.calls
    await mode(h,'yolo',yolo_acknowledged=True)
    token = turn_id.set('one')
    try:
        restored = await tool(h,'checkpoint_restore',checkpoint_id='legacy')
        assert restored['restored'] and path.read_bytes() == b'old'
        assert not (h.root/'new').exists() and (h.root/'deleted').exists()
        rollback = await tool(h,'checkpoint_restore',checkpoint_id=restored['rollback_checkpoint_id'])
        assert rollback['restored'] and path.read_bytes() == b'owner'
        assert (h.root/'new').exists() and not (h.root/'deleted').exists()
        assert restored['rollback_checkpoint_id'] != rollback['rollback_checkpoint_id']
    finally:
        turn_id.reset(token)


async def test_no_git_keeps_edits_and_requires_command_decision(builder, monkeypatch):
    h = builder
    await mode(h,'auto')
    def missing(*a,**kw):
        raise FileNotFoundError
    monkeypatch.setattr(Versions, 'git', missing)
    result = await tool(h,'fs_write',path='x',content='saved')
    assert 'no way back' in result['warning'] and (h.root/'x').read_text() == 'saved'
    frames = []
    task = asyncio.create_task(h.service.tool(h.auth,h.conversation,'shell_run',{'command':'npm test'},writer=frames.append))
    async with asyncio.timeout(5):
        while not frames:
            await asyncio.sleep(.01)
        card = json.loads(frames[0]['content'].split('\n')[1])
        assert any('no way back' in line for line in card['display']['lines'])
        assert len(h.calls)==1
        await h.service.approve(h.owner,dict(approval_id=card['approval_id'],decision='deny',request_key='no'))
        assert (await task)['status']=='denied' and len(h.calls)==1


async def test_project_fence_and_per_reply_warning(builder,monkeypatch):
    h = builder
    monkeypatch.setattr('core.builder.private_copies.Private.expected', lambda *a: set())  # As when there is no room for a copy of hidden files.
    await mode(h,'auto')
    from copy import copy
    other = copy(h)
    other.conversation = str(uuid.uuid4())
    await h.pg.execute("INSERT INTO conversations(id,user_id,project_id) VALUES($1,'owner',$2)",
                       uuid.UUID(other.conversation),h.project)
    await mode(other,'auto')
    (h.root/'venv').mkdir()
    (h.root/'.private.txt').touch()
    await tool(h,'fs_list')
    assert not (await tool(h,'checkpoint_list'))['items']
    async def reply(h, name):
        token = turn_id.set(name)
        try:
            first = await tool(h,'fs_write',path=name,content=name)
            second = await tool(h,'fs_write',path=name+'2',content=name)
            assert '.private.txt' in first['warning'] and 'venv' not in first['warning'] and 'warning' not in second
        finally:
            turn_id.reset(token)
    await asyncio.gather(reply(h,'a'),reply(other,'b'))
    rows = await h.pg.fetch("SELECT turn_id,snapshot FROM builder_checkpoints ORDER BY created_at")
    assert len(rows) == 2 and rows[0]['turn_id'] != rows[1]['turn_id']
    store = Versions.project('lane','owner',h.project)
    before, after = [store.load(json.loads(row['snapshot']))['entries'] for row in rows]
    assert not before and rows[0]['turn_id'] in after and rows[1]['turn_id'] not in after
    assert all((h.root/name).is_file() for name in ('a','b','a2','b2'))


async def test_expire_only_old_excess_versions_and_collect_deleted_project(builder):
    h = builder
    await mode(h,'auto')
    for i in range(22):
        await tool(h,'fs_write',path='item',content=str(i))
    await h.pg.execute("UPDATE builder_checkpoints SET created_at=created_at-interval '31 days'")
    await sweep(h.pg,'lane')
    store = Versions.project('lane','owner',h.project)
    refs = await h.pg.fetch('SELECT snapshot FROM builder_checkpoints')
    assert len(refs) == 20
    for row in refs:
        assert store.load(json.loads(row['snapshot']))['entries']
    assert len(store.git('for-each-ref','refs/heads').stdout.splitlines()) == 20
    await tool(h,'fs_write',path='item',content='recent')
    await sweep(h.pg,'lane')
    assert await h.pg.fetchval('SELECT count(*) FROM builder_checkpoints') == 21
    os.utime(store.directory/'last-cleanup',(1,1))
    await h.pg.execute("UPDATE projects SET is_archived=TRUE,updated_at=now() WHERE id=$1", h.project)
    await sweep(h.pg,'lane')
    assert store.directory.is_dir() and await h.pg.fetchval('SELECT count(*) FROM builder_checkpoints') == 20
    await h.pg.execute("UPDATE projects SET updated_at=now()-interval '31 days' WHERE id=$1", h.project)
    os.utime(store.directory/'last-cleanup',(1,1))
    await sweep(h.pg,'lane')
    assert not store.directory.exists()
    assert not await h.pg.fetchval('SELECT count(*) FROM builder_checkpoints')
    # A folder that this database does not know waits a week, in case the database is the wrong one.
    lost = Versions.project('lane','owner',uuid4())
    lost.directory.mkdir(exist_ok=True)
    await sweep(h.pg,'lane')
    assert lost.directory.is_dir()
    os.utime(lost.directory,(1,1))
    await sweep(h.pg,'lane')
    assert not lost.directory.exists()


async def test_interrupted_restore_receipt_and_retry(builder, monkeypatch):
    h = builder
    await mode(h,'auto')
    original = os.urandom(1500000)
    (h.root/'file').write_bytes(original)
    await tool(h,'fs_write',path='added',content='new')
    checkpoint = (await tool(h,'checkpoint_list'))['items'][0]['checkpoint_id']
    (h.root/'file').write_bytes(b'newer')
    await mode(h,'yolo',yolo_acknowledged=True)  # Auto asks first: Bob did not make the newer file.
    from core.worker import client
    worker = client.execute_async
    count = 0
    async def interrupt(*a,**kw):
        nonlocal count
        count += 1
        if count == 2:
            raise ConnectionError
        return await worker(*a,**kw)
    with monkeypatch.context() as patch:
        patch.setattr(client,'execute_async',interrupt)
        failed = await tool(h,'checkpoint_restore',checkpoint_id=checkpoint)
    assert failed['status']=='unknown' and failed['applied']==1 and failed['requests']==1
    assert not (h.root/'added').exists() and (h.root/'file').read_bytes()==b'newer'
    result = await tool(h,'checkpoint_restore',checkpoint_id=checkpoint)
    assert result['requests']==3 and result['applied']==1 and result['restored']
    assert (h.root/'file').read_bytes()==original
    result = await tool(h,'checkpoint_restore',checkpoint_id=failed['rollback_checkpoint_id'])
    assert result['restored'] and (h.root/'file').read_bytes()==b'newer' and (h.root/'added').is_file()


async def test_conflicts_and_uncovered_originals_round_trip(builder):
    h = builder
    await mode(h,'auto')
    root = h.root
    for path in ('hard','link','big','other','blocked'):
        (root/path).write_text('old')
    (root/'src').mkdir()
    (root/'src/main.py').write_text('code')
    (root/'api').mkdir()
    (root/'api/main.py').write_text('old')
    await tool(h,'fs_read',path='other')
    await tool(h,'fs_write',path='other',content='new')
    ref = (await tool(h,'checkpoint_list'))['items'][0]['checkpoint_id']
    os.link(root/'hard',root/'same')
    (root/'hard').write_text('broken')
    (root/'link').unlink()
    (root/'link').symlink_to('other')
    (root/'link (before going back)').write_text('already here')
    (root/'src/main.py').unlink()
    (root/'src').rmdir()
    (root/'src').symlink_to('api')
    (root/'api/pyvenv.cfg').touch()
    (root/'api/main.py').write_text('broken')
    with (root/'big').open('wb') as f:
        f.truncate(70*1024**2)
    (root/'blocked').unlink()
    (root/'blocked').mkdir()
    (root/'blocked/.env').touch()
    (root/'blocked/sub').write_text('mine')
    await mode(h,'suggest')
    card = (await tool(h,'checkpoint_restore',checkpoint_id=ref))['approval']
    assert card['detail']['path']=='this project'
    assert any('Not brought back: blocked' in line for line in card['display']['lines'])
    (root/'other').write_text('edited after preview')
    result = (await h.service.approve(h.owner,dict(approval_id=card['approval_id'],
                                       decision='allow_once',request_key='apply')))['result']
    assert not result['restored'] and 'Not brought back: blocked' in result['detail']
    assert (root/'blocked/sub').read_text()=='mine'
    assert (root/'src/main.py').read_text()=='code' and (root/'api/main.py').read_text()=='old'
    assert result['moved']['link']=='link (before going back) 2'
    assert set(result['moved'])=={'hard','link','src','big'}
    for name in ('hard','link','big','other'):
        assert (root/name).read_text()=='old'
    await mode(h,'auto')
    undo=await tool(h,'checkpoint_restore',checkpoint_id=result['rollback_checkpoint_id'])
    assert undo['restored'],undo
    assert (root/'link').is_symlink() and (root/'src').is_symlink()
    assert (root/'hard').samefile(root/'same') and (root/'hard').read_text()=='broken'
    assert (root/'big').stat().st_size==70*1024**2
    assert (root/'other').read_text()=='edited after preview'
    assert (root/'link (before going back)').read_text()=='already here'
    assert not (root/'link (before going back) 2').is_symlink()


async def test_missing_git_one_attempt_per_reply_and_session_allowance(builder, monkeypatch):
    h=builder
    await mode(h,'auto')
    attempts, commands = [], []
    def unavailable(*a,**kw):
        attempts.append(1)
        raise FileNotFoundError
    async def run(auth,root,operation,args):
        commands.append(args['command'])
        return {'exit_code':0}
    monkeypatch.setattr(Versions,'git',unavailable)
    monkeypatch.setattr(h.service,'worker',run)
    token=turn_id.set('one')
    try:
        assert 'no way back' in (await tool(h,'shell_run',command='ls'))['warning']
        assert 'warning' not in await tool(h,'shell_run',command='cat readme')
        frames=[]
        task=asyncio.create_task(h.service.tool(h.auth,h.conversation,'shell_run',{'command':'npm test'},writer=frames.append))
        async with asyncio.timeout(5):
            while not frames:
                await asyncio.sleep(.01)
            card=json.loads(frames[0]['content'].split('\n')[1])
            assert any('no way back' in line for line in card['display']['lines'])
            await h.service.approve(h.owner,dict(approval_id=card['approval_id'],decision='allow_session',request_key='yes'))
            assert (await task)['status']=='completed'
            assert (await tool(h,'shell_run',command='python -m pytest'))['status']=='completed'
        assert len(attempts)==1 and len(commands)==4
    finally:
        turn_id.reset(token)
    assert 'no way back' in (await tool(h,'shell_run',command='npm test'))['warning']
    assert len(attempts)==2


async def test_no_version_single_and_concurrent_approvals(builder,monkeypatch):
    h=builder
    def full(*a,**kw):
        raise OSError(28,'full')
    calls=[]
    async def run(auth,root,operation,args):
        calls.append(args['command'])
        await asyncio.sleep(.05)
        return {'exit_code':0}
    monkeypatch.setattr(Versions,'git',full)
    monkeypatch.setattr(h.service,'worker',run)
    for policy in ('approve','auto','yolo'):
        await mode(h,policy,yolo_acknowledged=True)
        for clicks in (1,3):
            command = f'touch x-{policy}-{clicks}'
            frames=[]
            task=asyncio.create_task(h.service.tool(h.auth,h.conversation,'shell_run',{'command':command},writer=frames.append))
            async with asyncio.timeout(5):
                if policy!='yolo':
                    while not frames:
                        await asyncio.sleep(.01)
                    card=json.loads(frames[0]['content'].split('\n')[1])
                    args=dict(approval_id=card['approval_id'],decision='allow_once',request_key='go')
                    await asyncio.gather(*(h.service.approve(h.owner,args) for _ in range(clicks)))
                result=await task
                assert result['status']=='completed' and calls.count(command)==1
                assert 'no way back' in result['warning']
                assert not (await h.service.command(h.auth,'builder.mode.get',{'conversation_id':h.conversation}))['approvals']
                if policy=='yolo':
                    assert [(f['type'], f['waiting'], f['activity']) for f in frames] == [('builder_wait', False, 'running')]


async def test_failed_decision_and_expired_card_leave_needs_you(builder):
    h=builder
    await mode(h,'suggest')
    for i in range(2):
        result=await tool(h,'fs_write',path='x',content='a')
        aid=result['approval']['approval_id']
        if i:
            await h.pg.execute("UPDATE builder_approvals SET decision_key='old',parked_at=1 WHERE id=$1",aid)
        else:
            await h.pg.execute("UPDATE builder_approvals SET expires_at=1 WHERE id=$1",aid)
        view=await h.service.command(h.auth,'builder.mode.get',{'conversation_id':h.conversation})
        assert not view['approvals']
        assert await h.pg.fetchval('SELECT state FROM builder_approvals WHERE id=$1',aid)=='expired'


async def test_warning_once_per_chat_and_rollback_on_worker_conflict(builder,monkeypatch):
    h=builder
    monkeypatch.setattr('core.builder.private_copies.Private.expected', lambda *a: set())  # As when there is no room for a copy of hidden files.
    await mode(h,'auto')
    (h.root/'.private.txt').touch()
    (h.root/'a').write_text('old')
    (h.root/'z').write_text('old')
    for path in 'az':
        await tool(h,'fs_read',path=path)
    assert '.private.txt' in (await tool(h,'fs_write',path='z',content='new'))['warning']
    checkpoint=(await tool(h,'checkpoint_list'))['items'][0]['checkpoint_id']
    assert 'warning' not in await tool(h,'fs_write',path='a',content='changed')
    (h.root/'.notes').touch()
    assert '.notes' in (await tool(h,'fs_write',path='b',content='new'))['warning']
    original=h.service.worker
    async def race(auth,root,operation,args):
        (root/'a').write_text('mine')
        return await original(auth,root,operation,args)
    monkeypatch.setattr(h.service,'worker',race)
    await mode(h,'yolo',yolo_acknowledged=True)  # Auto asks first: a and b came with later replies.
    result=await tool(h,'checkpoint_restore',checkpoint_id=checkpoint)
    assert result['status']=='completed' and not result['restored']
    assert 'Not brought back: a' in result['detail']
    assert (h.root/'a').read_text()=='mine' and (h.root/'z').read_text()=='old'
    assert not (h.root/'b').exists()


async def test_stop_during_capture_releases_lock_and_keeps_row_alive(builder,monkeypatch):
    import threading
    from core.builder import versions
    h=builder
    await mode(h,'auto')
    entered, stopped = threading.Event(), threading.Event()
    original=versions.scan
    def wait(*args):
        entered.set()
        try:
            while not versions.cancelled.get().wait(.02):
                pass
            versions.check_stop()
        finally:
            stopped.set()
        yield from original(*args)
    frames=[]
    with monkeypatch.context() as patch:
        patch.setattr(versions,'scan',wait)
        task=asyncio.create_task(h.service.tool(h.auth,h.conversation,'fs_write',{'path':'x','content':'x'},writer=frames.append))
        async with asyncio.timeout(6):
            while not entered.is_set():
                await asyncio.sleep(.02)
            assert h.pg.get_idle_size()==h.pg.get_size()
            while not frames:
                await asyncio.sleep(.02)
            assert [f.get('detail') for f in frames]==['Saving a version first']
            # The pulse may be committing at exactly the instant the line arrives.
            while h.pg.get_idle_size()!=h.pg.get_size():
                await asyncio.sleep(.01)
            await h.service.command(h.owner,'builder.task.end',{'conversation_id':h.conversation})
            assert (await task)['status']=='stopped'
            assert stopped.is_set()
    assert not (h.root/'x').exists()
    await mode(h,'auto')
    assert 'warning' not in await tool(h,'fs_write',path='x',content='next')
    assert len((await tool(h,'checkpoint_list'))['items'])==1
