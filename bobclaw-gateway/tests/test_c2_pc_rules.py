"""The rules of a project on the owner's PC come with every later reply of the chat, not only with the first result."""
import uuid

from core.builder import rules
from core.execution import chat_records, pc_link
from tests.test_ch7_pc_phone import phone_pc  # noqa: F401
from tests.test_pc_link import linked, waiting  # noqa: F401


async def reply(h):
    context = {'authority': h.portal.as_dict(), 'face_id': 'assistant', 'conversation_id': h.followed}
    await pc_link.warm(h.portal.owner, context)
    return [m['content'] for m in rules.messages({'pc_read'})]


async def step(h, path, **space):
    turn = h.ask(args={'path': path})
    row = await waiting(h, turn)
    await h.app.claim(row)
    await h.app.finish(row, content='x', **({'workspace': space} if space else {}))
    return await turn


def project(folder, text):
    return dict(start_folder='/home/fixture', project_folder=folder, mode='auto', platform='linux',
                instructions={'file': folder + '/AGENTS.md', 'text': text, 'shortened': False})


async def test_the_rules_of_the_folder_on_the_pc_come_with_every_reply(linked, monkeypatch):  # noqa: F811
    h = linked
    monkeypatch.setattr(chat_records, 'POOL', h.pool)
    monkeypatch.setattr('core.execution.api.lane_id', lambda: h.portal.lane)
    await h.app.check(mode='auto')
    assert await reply(h) == []
    await step(h, '/home/fixture/garden/a.py', **project('/home/fixture/garden', 'Water twice.'))
    await step(h, '/home/fixture/garden/b.py')
    for _ in range(2):
        [text] = await reply(h)
        assert 'Water twice.' in text and '/home/fixture/garden' in text and 'cannot allow a command' in text
    await step(h, '/home/fixture/shop/a.py', **project('/home/fixture/shop', 'Count twice.'))
    [text] = await reply(h)
    assert 'Count twice.' in text and 'Water twice.' not in text
    await step(h, '/home/fixture/garden/a.py')
    [text] = await reply(h)
    assert 'Water twice.' in text, 'The app sends the rules of a folder once; the last step tells which ones count.'
    await h.app.check(on=False)
    assert await reply(h) == [], 'No work on the PC now, so no rules.'


# ------------------------------------------------- changes that can be undone, and the right place

async def test_several_edits_of_one_file_are_one_step_and_an_older_app_says_so(linked):  # noqa: F811
    from core.execution.models import ExecutionError
    import pytest
    h = linked
    edits = [{'old': 'a', 'new': 'b'}, {'old': 'c\n', 'new': 'd\ne\n', 'replace_all': True}]
    await h.app.check(mode='auto')
    old = await h.ask('pc.edit', {'path': 'a.py', 'edits': edits})
    assert old['error']['code'] == 'pc_app_too_old' and old['instead'] == 'Send the edits one by one, each with old and new.'
    await h.app.check(can=['edits'])
    turn = h.ask('pc.edit', {'path': 'a.py', 'edits': edits})
    row = await waiting(h, turn)
    assert row['args'] == {'path': 'a.py', 'edits': edits}
    await h.app.claim(row)
    await h.app.finish(row, path='/home/fixture/a.py')
    assert (await turn)['status'] in ('completed', 'done')
    for wrong in ([], [{'old': 'a'}], [{'old': 'a', 'new': 'b', 'path': 'x'}], edits * 101, 'a'):
        with pytest.raises(ExecutionError):
            await h.ask('pc.edit', {'path': 'a.py', 'edits': wrong})


async def test_a_project_on_the_server_that_the_owner_names_is_meant(linked, monkeypatch):  # noqa: F811
    h = linked
    monkeypatch.setattr(chat_records, 'POOL', h.pool)
    monkeypatch.setattr('core.execution.api.lane_id', lambda: h.portal.lane)
    await h.app.check(mode='auto')
    await h.pool.execute("INSERT INTO projects(user_id,name) VALUES($1,'Tally'),($1,'Garden'),($2,'Till')", h.portal.owner, 'somebody-else')

    async def told(words):
        await h.pool.execute("INSERT INTO messages(conversation_id,role,content,created_at) VALUES($1,'user',$2,clock_timestamp())", uuid.UUID(str(h.followed)), words)
        await reply(h)
        return pc_link.line(pc_link.LIVE[(h.portal.lane, h.portal.owner)], tools=tools)
    tools = ('workspace_mount',)
    text = await told('In the project tally: add a total to the till.')
    number = await h.pool.fetchval("SELECT id FROM projects WHERE name='Tally'")
    assert f'a project on the server has: "Tally" (project_id {number}).' in text and 'use it only when he says the PC' in text
    assert 'Open it with workspace_mount' in text and 'look before you say what is in it' in text and 'one question' not in text
    link = pc_link.LIVE[(h.portal.lane, h.portal.owner)]['link']
    monkeypatch.setitem(link, 'start_folder', '/home/me/tally')
    assert 'your whole reply is one question' in await told('In tally: add a total.'), 'the two cannot be told apart'
    monkeypatch.setitem(link, 'start_folder', '/home/me/Projects')
    tools = ()
    assert 'workspace_mount' not in await told('In tally: add a total.')
    assert 'Garden' not in text and 'Till' not in text
    assert 'His message has a name' not in await told('Tallying up my PC folder.')
    assert 'what you did and where' in text and 'never with sed, python or > in pc_run' in text
