"""What the joined server repairs: a card that outlives a restart, `cat` as reading, notes that say where they come from."""
import asyncio
import json
import types
import uuid

import pytest

from core.execution import chat_records, parking
from core.memory.exceptions import L0AppendFailed
from core.memory.models import ConfidenceStub, Fact, RetrievedChunk
from core.nodes.recall import place_notes
from core.tools import results
from test_c1_losses import h, mode, tool  # noqa: F401
from test_o1_parked_waits import builder, fast_live_wait, mock_redis, pg, wake_events  # noqa: F401


# ------------------------------------------------- a card and a restart

async def waiting_card(h, monkeypatch, **file):
    monkeypatch.setattr(parking, 'live_wait', lambda: 60)
    reply = asyncio.create_task(tool(h, 'fs_write', **file))
    for _ in range(100):
        if card := await h.pg.fetchval("SELECT id FROM builder_approvals WHERE state='pending' AND resume_context IS NOT NULL"):
            return reply, card
        await asyncio.sleep(.05)
    reply.cancel()
    raise AssertionError('The card does not say how the chat goes on.')


@pytest.mark.parametrize('decision,outcome', [('allow_once', 'allowed'), ('deny', 'denied')])
async def test_the_answer_to_a_card_after_a_restart_wakes_the_chat(h, monkeypatch, decision, outcome):
    reply, card = await waiting_card(h, monkeypatch, path='a.txt', content='one')
    reply.cancel()  # The process ends: nobody waits for the answer any more.
    await asyncio.gather(reply, return_exceptions=True)
    before = await h.pg.fetchval('SELECT expires_at FROM builder_approvals WHERE id=$1', card)
    assert await parking.adopt(h.pg, 'lane') == 1 and await parking.adopt(h.pg, 'lane') == 0  # Bob starts again.
    async with h.pg.acquire() as c:
        kept = (await parking.parked_items(c, 'lane', 'owner'))['items']
    assert [i['id'] for i in kept] == [card] and kept[0]['expires_at'] > before + 86400
    answer = await h.service.approve(h.owner, {'approval_id': card, 'decision': decision, 'request_key': 'k1'})
    assert answer['state'] == ('allowed' if outcome == 'allowed' else 'denied')
    assert (h.root / 'a.txt').exists() is (outcome == 'allowed')
    events = await wake_events(h.pg, h.conversation_id)
    assert [(e['source_id'], e['summary']['outcome']) for e in events] == [(card, outcome)]


async def test_a_card_whose_reply_still_waits_wakes_nothing(h, monkeypatch):
    reply, card = await waiting_card(h, monkeypatch, path='a.txt', content='one')
    await h.service.approve(h.owner, {'approval_id': card, 'decision': 'allow_once', 'request_key': 'k1'})
    assert (await reply)['status'] == 'completed'
    assert await wake_events(h.pg, h.conversation_id) == []


# ------------------------------------------------- reading with cat

def hears(result, shown=None):
    content = json.dumps(result)
    results.Ledger().add('shell_run', {}, True, content, content if shown is None else shown)


async def test_a_file_printed_whole_counts_as_read(h):
    await mode(h, 'auto')
    (h.root / 'a.txt').write_text('one\ntwo\n')
    (h.root / 'b.txt').write_text('three\n')
    hears(await tool(h, 'shell_run', command='cat a.txt b.txt'))
    for name in ('a.txt', 'b.txt'):
        assert (await tool(h, 'fs_write', path=name, content='new\n'))['status'] == 'completed'


@pytest.mark.parametrize('command', ['cat a.txt | head -1', 'cat -n a.txt', 'cat a.txt; echo x', 'head -5 a.txt'])
async def test_a_part_of_a_file_does_not_count_as_read(h, command):
    await mode(h, 'auto')
    (h.root / 'a.txt').write_text('one\ntwo\n')
    hears(await tool(h, 'shell_run', command=command))
    refused = await tool(h, 'fs_write', path='a.txt', content='new\n')
    assert refused['error']['code'] == 'file_not_read' and (h.root / 'a.txt').read_text() == 'one\ntwo\n'


async def test_a_printed_file_that_was_shortened_on_the_way_does_not_count(h):
    await mode(h, 'auto')
    (h.root / 'a.txt').write_text('one\n' * 20000)
    result = await tool(h, 'shell_run', command='cat a.txt')
    shown = results.fit('shell_run', json.dumps(result), can_page=False)
    assert shown.startswith('[Shortened')
    hears(result, shown)
    assert (await tool(h, 'fs_write', path='a.txt', content='new\n'))['error']['code'] == 'file_not_read'
    (h.root / 'b.txt').write_text('one\n')
    await tool(h, 'shell_run', command='cat b.txt')  # The model never got this answer.
    assert (await tool(h, 'fs_write', path='b.txt', content='new\n'))['error']['code'] == 'file_not_read'


# ------------------------------------------------- notes of earlier chats

class Events:
    def __init__(self, chats):
        self.chats = chats

    async def get(self, event):
        if event not in self.chats:
            raise L0AppendFailed(event, 'event not found')
        return types.SimpleNamespace(body={'conversation_id': self.chats[event]})


@pytest.fixture
async def chats(builder, monkeypatch):
    monkeypatch.setattr(chat_records, 'POOL', builder.pg)
    other, new = uuid.uuid4(), {}
    await builder.pg.execute("INSERT INTO projects(id,user_id,name) VALUES($1,'owner','Shop')", other)
    for name, project, title in (('same', builder.project, 'Colours'), ('shop', other, 'Prices'), ('free', None, 'Dinner')):
        new[name] = str(uuid.uuid4())
        await builder.pg.execute('INSERT INTO conversations(id,user_id,project_id,title) VALUES($1,$2,$3,$4)',
                                 uuid.UUID(new[name]), 'owner', project, title)
    stranger = str(uuid.uuid4())
    await builder.pg.execute("INSERT INTO conversations(id,user_id,title) VALUES($1,'someone','Secret')", uuid.UUID(stranger))
    return {**new, 'here': builder.conversation, 'stranger': stranger}


def recalled(*names):
    return {'recalled_facts': [Fact('f', 'face_memory_save:v1', {'text': 'Use tabs.', 'face_id': 'assistant'}, 'shop', 'x', ConfidenceStub(), 't')],
            'recalled_chunks': [RetrievedChunk(f'words of {n}', .9, None, f'event://{n}', []) for n in names]}


async def test_every_note_says_its_chat_and_project(chats):
    names = ('here', 'same', 'shop', 'free', 'stranger', 'unknown')
    out = await place_notes(recalled(*names), {'user_id': 'owner', 'conversation_id': chats['here'], 'face_id': 'assistant'}, Events(chats))
    assert [c.content for c in out['recalled_chunks']] == [
        '(Earlier in this chat) words of here',
        '(From another chat, "Colours", project "Fixture") words of same',
        '(From another chat, "Prices", project "Shop") words of shop',
        '(From another chat, "Dinner") words of free',
        '(From an earlier chat) words of stranger', '(From an earlier chat) words of unknown']
    assert out['recalled_facts'][0].body == {'face_id': 'assistant', 'text': '(Saved note, from another chat, "Prices", project "Shop") Use tabs.'}


async def test_a_builder_chat_gets_no_words_of_another_project(chats):
    names = ('here', 'same', 'shop', 'free', 'stranger', 'unknown')
    out = await place_notes(recalled(*names), {'user_id': 'owner', 'conversation_id': chats['here'], 'face_id': 'builder'}, Events(chats))
    assert [c.content.split('words of ')[1] for c in out['recalled_chunks']] == ['here', 'same', 'free']
    assert 'Use tabs.' in out['recalled_facts'][0].body['text'], 'What the owner asked Bob to remember comes everywhere.'
    assert await place_notes({'recalled_facts': []}, {}, Events({})) == {'recalled_facts': []}


# ------------------------------------------------- the names of the tools

def test_the_claude_program_is_told_the_full_names():
    from core.tools.builder_tools import BUILDER_TOOLS
    from core.tools.surface import ToolSurface
    said = {}
    for backend in ('claude_code', 'glm'):
        said[backend] = ToolSurface('builder', backend, tuple(BUILDER_TOOLS), {}, {}).describe()
    assert 'mcp__bob__task_finish' in said['claude_code']['names'] and 'full name' in said['claude_code']['names']
    assert 'names' not in said['glm']
