"""W1 server regressions with the real store and a local writer fixture."""
import asyncio
from copy import copy
from dataclasses import replace
import json
import os
import uuid

import pytest

from core.execution.models import ExecutionError
from tests.test_builder_postgres import builder, mode
from tests.test_builder_versions_postgres import tool
from tests.test_durable_runs_v2 import pg

pytestmark = pytest.mark.asyncio


async def approve(h, proposal):
    return (await h.service.approve(h.owner,dict(approval_id=proposal['approval']['approval_id'],
        decision='allow_once',request_key=uuid.uuid4().hex)))['result']


async def test_w1_01_only_missing_video(builder):
    h = builder
    await mode(h,'suggest')
    movie = h.root/'Birthday 2026.mp4'
    with movie.open('wb') as f:
        f.truncate(70*1024**2)
    row = await h.service.store.mode(h.auth,h.conversation)
    ref = await h.service.store.checkpoint(h.auth,row,'first',h.root)
    movie.unlink()
    proposal = await tool(h,'checkpoint_restore',checkpoint_id=ref)
    problem = 'Birthday 2026.mp4 (70 MB, deleted, no copy)'
    assert problem in proposal['cannot_restore']
    assert problem in str(proposal['approval']['about'])
    result = await approve(h,proposal)
    assert problem in result['detail'] and not result['restored']
    assert 'already like this' not in str(result)


async def test_w1_02_command_before_approval(builder):
    h = builder
    await mode(h,'suggest')
    folder = h.root/'Videos'
    folder.mkdir()
    with (folder/'Birthday 2026.mp4').open('wb') as f:
        f.truncate(501*1024**2)  # Up to 500 MB get a copy of their own before a command.
    (folder/'.private').mkdir()
    (folder/'link').symlink_to('somewhere')
    (folder/'shared').touch()
    os.link(folder/'shared',folder/'copy')
    result = await tool(h,'shell_run',cwd='Videos',command='rm "Birthday 2026.mp4" .private shared link')
    for view in ('about','display'):
        text = str(result['approval'][view])
        assert 'No copy of Videos/Birthday 2026.mp4' in text
        assert all('Videos/'+name in text for name in ('link','shared'))
        assert 'Videos/.private,' not in text and 'Videos/.private is' not in text, 'A hidden folder has a copy.'
    assert not h.calls
    assert (await tool(h,'shell_run',command="echo '"))['status']=='proposed'


async def second_chat(h):
    other = copy(h)
    other.conversation = str(uuid.uuid4())
    await h.pg.execute("INSERT INTO conversations(id,user_id,project_id,title) VALUES($1,'owner',$2,'Garden plan')",
                       uuid.UUID(other.conversation),h.project)
    await mode(other,'auto')
    return other


async def test_w1_04_other_chat_and_workflow(builder):
    h = builder
    other = await second_chat(h)
    await tool(other,'fs_write',path='one',content='first')
    await mode(h,'auto')
    version, = (await tool(h,'checkpoint_list'))['items']
    assert 'Garden plan' in version['source'] and 'one' in version['first_change']
    await h.pg.execute("UPDATE builder_modes SET workflow_run_id='old-run' WHERE conversation_id=$1",
                       uuid.UUID(other.conversation))
    assert 'workflow' in (await tool(h,'checkpoint_list'))['items'][0]['source']
    for auth in (replace(h.auth,lane='other'),replace(h.auth,owner='other')):
        with pytest.raises(ExecutionError,match='checkpoint_not_found'):
            await h.service.store.snapshot(auth, {'project_id':h.project}, version['checkpoint_id'])
    assert (await tool(h,'checkpoint_restore',checkpoint_id=version['checkpoint_id']))['restored']
    assert not (h.root/'one').exists()


async def test_w1_05_other_changes(builder):
    h = builder
    await mode(h,'auto')
    await tool(h,'fs_write',path='one',content='first')
    ref = (await tool(h,'checkpoint_list'))['items'][0]
    await tool(await second_chat(h),'fs_write',path='two',content='second')
    await mode(h,'suggest')
    card = (await tool(h,'checkpoint_restore',checkpoint_id=ref['checkpoint_id']))['approval']
    assert "This also takes back changes from the chat 'Garden plan'." in card['display']['lines']
    assert 'Garden plan' in str(card['about'])


async def test_w1_06_delete_binary_and_recheck(builder):
    h = builder
    await mode(h,'suggest')
    path = h.root/'photo.jpg'
    with path.open('wb') as f:
        f.truncate(70*1024**2)
    proposal = await tool(h,'fs_delete',path=path.name)
    assert '70 MB' in str(proposal['approval']['about']) and not proposal['approval']['detail']['diff']
    with path.open('r+b') as f:
        f.seek(-1,2)
        f.write(b'!')
    assert (await approve(h,proposal))['error']['code']=='builder_preimage_changed'
    proposal = await tool(h,'fs_delete',path=path.name)
    result = await approve(h,proposal)
    assert result['deleted'] and not path.exists()
    (h.root/'.hidden').touch()
    os.link(h.root/'.hidden',path)
    for name in ('.hidden',path.name):
        with pytest.raises(ExecutionError) as exc:
            await tool(h,'fs_delete',path=name)
        assert name in exc.value.detail


async def test_w1_11_two_restarts_one_notice(builder):
    from core.builder import restore
    h = builder
    await mode(h,'auto')
    await tool(h,'fs_write',path='one',content='changed')
    await h.pg.execute("""UPDATE builder_approvals SET summary='checkpoint_restore',execution_state='running',
        result='{"rollback_checkpoint_id":"safe"}'::jsonb""")
    for _ in range(2):
        await restore.recover_interrupted(h.pg,'lane')
    row = await h.pg.fetchrow('SELECT * FROM builder_approvals')
    assert row['execution_state']=='unknown' and json.loads(row['result'])['rollback_checkpoint_id']=='safe'
    notices = await h.pg.fetch("SELECT content FROM messages WHERE conversation_id=$1",uuid.UUID(h.conversation))
    assert [n['content'] for n in notices]==['Going back was interrupted. Some files are not back yet. Say "go back" again to finish.']


async def test_w1_12_waiting_title(builder,monkeypatch):
    from core.execution import parking
    h = builder
    monkeypatch.setattr(parking,'live_wait',lambda:0)
    frames = []
    result = await asyncio.wait_for(h.service.tool(h.auth,h.conversation,'fs_write',
        dict(path='Trip.md',content='test'),writer=frames.append),5)
    title = json.loads(frames[0]['content'].splitlines()[1])['display']['title']
    assert title in parking.waiting_line(result) and 'fs_write' not in parking.waiting_line(result)


async def test_w1_14_expired_event_and_progress(builder,monkeypatch):
    from routers.channels import _attach_about
    from core.builder import versions
    import time
    h = builder
    await mode(h,'auto')
    scan = versions.scan
    def delayed(*args):
        time.sleep(2.4)
        yield from scan(*args)
    monkeypatch.setattr(versions,'scan',delayed)
    frames = []
    await h.service.tool(h.auth,h.conversation,'fs_write',dict(path='one',content='test'),writer=frames.append)
    assert [f['waiting'] for f in frames if f['type']=='builder_wait' and f.get('detail')=='Saving a version first'] == [False]
    assert not any(f['type']=='token' for f in frames)
    item = _attach_about(dict(kind='builder',decidable=True,
        data=dict(status='pending',expires_at=1,details=dict(operation='fs_edit',path='one'))))
    assert item['status']=='expired' and not item['decidable']
