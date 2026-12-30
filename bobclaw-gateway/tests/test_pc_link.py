"""The owner's PC over a server connection: the queue, the real signature check, phones and other people."""
import asyncio
from dataclasses import replace
import hashlib
import json
import math
import secrets
import struct
import time
import uuid

import pytest

from core.execution import pc_context, pc_link
from core.execution.models import ExecutionError
from core.execution.pc import PC, canonical, verify_native
from tests.test_ch7_pc_phone import phone_pc  # noqa: F401
from tests.test_pc1_conversation_modes import command


SMALL = [n for n in range(3, 2000, 2) if all(n % d for d in range(3, int(n ** .5) + 1, 2))]


def prime():
    while True:
        n = secrets.randbits(1024) | 3 << 1022 | 1
        if n % 65537 != 1 and all(n % p for p in SMALL) and all(pow(a, n - 1, n) == 1 for a in (2, 3, 5)):
            return n


class Key:
    """A throwaway key that signs like the PC app does (RSA 2048, SHA-256, PKCS#1 v1.5)."""
    def __init__(self):
        p, q = prime(), prime()
        self.n, self.d = p * q, pow(65537, -1, math.lcm(p - 1, q - 1))

    def sign(self, data):
        digest = bytes.fromhex('3031300d060960864801650304020105000420') + hashlib.sha256(data).digest()
        block = b'\0\1' + b'\xff' * (256 - len(digest) - 3) + b'\0' + digest
        return pow(int.from_bytes(block, 'big'), self.d, self.n).to_bytes(256, 'big').hex()


KEYS = []


class App:
    """What the PC app sends: reports, claims and signed results. It runs nothing."""
    def __init__(self, h, auth=None):
        self.h, self.auth = h, auth or h.portal
        h.apps = getattr(h, 'apps', 0) + 1
        while len(KEYS) < h.apps:
            KEYS.append(Key())
        self.key = KEYS[h.apps - 1]
        blob = struct.pack('<6I', 0x31415352, 2048, 3, 256, 0, 0) + (65537).to_bytes(3, 'big') + self.key.n.to_bytes(256, 'big')
        self.blob, self.host = blob.hex(), hashlib.sha256(blob).hexdigest()
        self.link = dict(v=1, on=True, closed=False, pc=uuid.uuid4().hex, host_id=self.host, public_blob=self.blob,
                         name='garden-pc', platform='linux', start_folder='/home/fixture/bob-tree', folders=[],
                         mode='ask', paused_by=None, mode_origin=None, asks={})

    async def check(self, auth=None, **more):
        args = {k: more.pop(k) for k in ('cursor', 'wait_s') if k in more}
        report = {k: more.pop(k) for k in ('take', 'news') if k in more}
        self.link.update(more)
        auth = auth or self.auth
        return await self.h.service.command(auth, 'pc.pending', {**args, 'link': self.link | report, 'mode_sync': {
            'scope': canonical([auth.lane, auth.owner, auth.credential_epoch]), 'session': 'e' * 32, 'enabled': True,
            'conversations': {}, 'acks': more.get('acks', {})}})

    def signed(self, kind, row, **more):
        now = int(time.time())
        payload = dict(kind=kind, request_id=row['id'], task_id=row['task_id'], args_sha256=row['args_sha256'],
                       host_id=self.host, iat=now, exp=now + 60, nonce=uuid.uuid4().hex, **more)
        return {'payload': payload, 'signature': self.key.sign(canonical(payload).encode())}

    async def claim(self, row, **more):
        return await self.h.service.command(self.auth, 'pc.claim', self.signed('pc.claim', row, **more))

    async def finish(self, row, **result):
        return await self.h.service.command(self.auth, 'pc.receipt', self.signed('pc.receipt', row, result={'status': 'done', **result}))


@pytest.fixture
async def linked(phone_pc, monkeypatch):  # noqa: F811
    h = phone_pc
    monkeypatch.setattr(pc_link, 'server_install', lambda: True)
    monkeypatch.setattr('core.execution.pc.verify_native', verify_native)
    pc_link.LIVE.clear()
    pc_link._met.clear(), pc_link.TURNS.clear(), pc_link.REFUSED.clear(), pc_link.TURN.set(None)
    h.frames, turns = [], []

    def ask(operation='pc.read', args=None, *, actor=None, conversation=None, **more):
        context = {'authority': (actor or h.portal).as_dict(), 'face_id': 'assistant',
                   'conversation_id': conversation or h.followed, **more}
        turns.append(asyncio.create_task(h.service.request(context, operation,
            {'path': 'garden/water.py'} if args is None else args, None, h.frames.append)))
        return turns[-1]
    h.ask, h.app = ask, App(h)
    yield h
    for turn in turns:
        turn.cancel()
    await asyncio.gather(*turns, return_exceptions=True)


async def waiting(h, turn):
    async with asyncio.timeout(5):
        while True:
            rows = (await h.app.check())['requests']
            if rows:
                return rows[0]
            assert not turn.done(), turn.result()
            await asyncio.sleep(.01)


async def test_a_step_runs_without_a_question_and_the_agent_gets_the_result_at_once(linked):
    h = linked
    first = await h.app.check()
    assert first['link'] == {'v': 1, 'active': True, 'used_by': None}
    assert (first['lane'], first['owner']) == (h.portal.lane, 'owner')
    check = asyncio.create_task(h.app.check(cursor=first['cursor'], wait_s=10))
    await asyncio.sleep(.1)
    started = time.monotonic()
    turn = h.ask()
    row = (await asyncio.wait_for(check, 2))['requests'][0]
    assert row['args'] == {'path': 'garden/water.py'}
    assert (await h.app.claim(row))['claimed']
    assert (await h.app.finish(row, content='12 litres'))['recorded']
    result = await asyncio.wait_for(turn, 2)
    assert time.monotonic() - started < 1  # no poll interval in a step
    assert result['status'] == 'done' and result['host_execution'] == 'pc_app'
    assert result['result']['payload']['result']['content'] == '12 litres'
    assert h.frames == []  # nobody was asked, so nothing says that somebody is


async def test_nothing_to_do_ends_a_long_check_without_new_facts(linked):
    mark = (await linked.app.check())['cursor']
    idle = await linked.app.check(cursor=mark, wait_s=.2)
    assert idle['unchanged'] is True and idle['cursor'] == mark and 'requests' not in idle


@pytest.mark.parametrize('report,code,words', [
    (None, 'pc_never_connected', 'switches on'),
    ({'on': False}, 'pc_access_off', 'switched off'),
    ({'closed': True}, 'pc_app_closed', 'Your PC app is closed. Open Bob on the PC'),
    ({'paused_by': 'phone'}, 'pc_access_off', 'paused'),
])
async def test_a_pc_that_cannot_answer_is_said_at_once_and_nothing_is_queued(linked, report, code, words):
    h = linked
    if report:
        await h.app.check()
        await h.app.check(**report)
    result = await asyncio.wait_for(h.ask(), 1)
    assert result['status'] == 'failed' and result['error']['code'] == code
    assert words in result['error']['detail'] and 'Nothing ran' in result['error']['detail']
    assert await h.pool.fetchval('SELECT count(*) FROM pc_requests') == 0


async def test_a_pc_that_went_silent_counts_as_closed_also_in_the_middle_of_a_step(linked, monkeypatch):
    h = linked
    turn = h.ask() if await h.app.check() else None
    row = await waiting(h, turn)
    await h.app.claim(row)
    pc_link.LIVE[h.portal.lane, 'owner']['at'] -= 60
    result = await asyncio.wait_for(turn, 3)
    assert result['status'] == 'unknown' and 'PC app is closed' in result['detail'] and 'unknown' in result['detail']
    assert (await h.ask())['error']['code'] == 'pc_app_closed'
    # The result that comes when the line is back is the true one, and it is kept.
    assert (await h.app.finish(row, content='late'))['recorded'] and (await h.app.finish(row, content='late'))['recorded']
    with pytest.raises(ExecutionError, match='pc_request_terminal'):
        await h.app.finish(row, content='something else')
    assert await h.pool.fetchval('SELECT state FROM pc_requests WHERE id=$1', row['id']) == 'done'


async def test_closing_or_switching_off_ends_what_waits_and_what_runs(linked):
    h = linked
    await h.app.check()
    running = h.ask()
    row = await waiting(h, running)
    await h.app.claim(row)
    queued = h.ask(args={'path': 'AGENTS.md'})
    await asyncio.sleep(.1)
    await h.app.check(closed=True)
    ran, never = await asyncio.wait_for(asyncio.gather(running, queued), 2)
    assert (ran['status'], never['status']) == ('unknown', 'stopped')
    assert 'Nothing ran' in never['detail'] and 'Look before doing it again' in ran['detail']


async def test_only_the_key_of_this_pc_and_every_step_only_once(linked):
    h = linked
    await h.app.check()
    turn = h.ask()
    row = await waiting(h, turn)
    stranger = App(h)
    with pytest.raises(ExecutionError, match='native_signature_required'):
        await stranger.claim(row)
    changed = h.app.signed('pc.claim', row)
    changed['payload']['args_sha256'] = '0' * 64
    with pytest.raises(ExecutionError, match='native_signature_required'):
        await h.service.command(h.portal, 'pc.claim', changed)
    old = h.app.signed('pc.claim', row)
    await h.service.command(h.portal, 'pc.claim', old)
    for again in (old, h.app.signed('pc.claim', row)):
        with pytest.raises(ExecutionError, match='pc_request_not_pending'):
            await h.service.command(h.portal, 'pc.claim', again)
    await h.app.finish(row, content='first')
    with pytest.raises(ExecutionError, match='pc_request_terminal'):
        await h.app.finish(row, content='second')
    assert (await turn)['result']['payload']['result']['content'] == 'first'


async def test_another_person_or_lane_never_reaches_this_pc(linked):
    h = linked
    await h.app.check()
    other = replace(h.portal, owner='other', actor='other')
    result = await h.ask(actor=other, conversation=h.foreign)
    assert result['error']['code'] == 'pc_never_connected'
    elsewhere = replace(h.portal, lane='f' * 64)
    assert (await h.ask(actor=elsewhere))['error']['code'] == 'pc_never_connected'
    turn = h.ask()
    row = await waiting(h, turn)
    theirs = App(h, other)
    assert (await theirs.check())['requests'] == []
    with pytest.raises(ExecutionError, match='pc_task_ended'):
        await theirs.claim(row)
    for claims in (replace(h.portal, token_type='human'), replace(h.portal, actor='helper')):
        with pytest.raises(ExecutionError, match='native_portal_required'):
            await h.app.check(auth=claims)
    turn.cancel()


async def test_a_new_sign_in_ends_the_old_link_until_the_app_reports_again(linked):
    h = linked
    await h.app.check()
    newer = replace(h.portal, credential_epoch=4)
    assert (await h.ask(actor=newer))['error']['code'] == 'pc_app_closed'
    await h.app.check(auth=newer)
    turn = h.ask(actor=newer)
    await asyncio.sleep(.1)
    assert not turn.done()
    turn.cancel()


async def test_a_second_pc_waits_until_the_owner_switches_it_on_there(linked):
    h, second = linked, App(linked)
    second.link['name'] = 'kitchen-pc'
    await h.app.check()
    refused = await second.check()
    assert refused['link'] == {'v': 1, 'active': False, 'used_by': 'garden-pc'} and refused['requests'] == []
    assert (await second.check(closed=True))['link']['active'] is False  # its goodbye is not ours
    assert pc_link.reachable(pc_link.LIVE[h.portal.lane, 'owner'])
    second.link['closed'] = False
    assert (await second.check(take=True))['link']['active'] is True
    assert (await h.app.check())['link'] == {'v': 1, 'active': False, 'used_by': 'kitchen-pc'}


async def test_a_card_and_the_phone_only_when_the_pc_asks(linked):
    h = linked
    await h.app.check()
    turn = h.ask(args={'path': '../recipes/soup.txt'})
    row = await waiting(h, turn)
    quiet = await (await h.client.get('/channel/waiting', headers=h.headers())).json()
    assert [i for i in quiet['items'] if i['data']['decidable']] == [] and h.frames == []
    assert quiet['pc'] == {'on': True, 'reachable': True, 'mode': 'ask', 'paused': False, 'name': 'garden-pc'}
    await h.app.check(asks={row['id']: {'reason': 'outside', 'path': '/home/fixture/recipes/soup.txt',
                                        'folder': '/home/fixture/recipes', 'note': None}})
    async with asyncio.timeout(3):
        while not h.frames:
            await asyncio.sleep(.01)
    [card] = [i for i in (await (await h.client.get('/channel/waiting', headers=h.headers())).json())['items'] if i['data']['decidable']]
    assert card['data']['choices'] == ['allow_once', 'allow_chat', 'allow_folder', 'deny']
    assert card['data']['folder'] == '/home/fixture/recipes'
    assert (await h.decide(row['id'], 'allow_folder'))[0] == 200
    assert (await h.decide(row['id'], 'allow_once'))[1]['error']['code'] == 'pc_request_already_decided'
    [decision] = (await h.app.check())['request_decisions']
    assert decision['phone_decision']['decision'] == 'allow_folder'
    assert (await h.app.claim(row, authorization='phone_once'))['claimed']
    await h.app.finish(row, content='pumpkin')
    assert (await turn)['status'] == 'done'


@pytest.mark.parametrize('reason,allowed', [('change', ['allow_once']), ('protected', []), ('system', [])])
async def test_what_is_always_asked_is_not_decided_on_the_phone(linked, reason, allowed):
    h = linked
    await h.app.check()
    turn = h.ask('pc.write', {'path': 'notes.txt', 'content': 'x', 'preimage_sha256': None})
    row = await waiting(h, turn)
    await h.app.check(asks={row['id']: {'reason': reason, 'path': '/home/fixture/bob-tree/notes.txt', 'folder': None, 'note': None}})
    for decision in ('allow_folder', 'allow_chat', 'allow_once'):
        status, answer = await h.decide(row['id'], decision)
        assert (status == 200) == (decision in allowed), answer
    turn.cancel()


async def test_stop_ends_the_step_on_the_pc_and_the_next_message_works(linked):
    h = linked
    await h.app.check()
    turn = h.ask('pc.run', {'command': 'sleep 60', 'cwd': '.', 'timeout_s': 120})
    row = await waiting(h, turn)
    await h.app.claim(row)
    mark = (await h.app.check())['cursor']
    check = asyncio.create_task(h.app.check(cursor=mark, wait_s=10))
    await asyncio.sleep(.1)
    turn.cancel()
    assert row['task_id'] in (await asyncio.wait_for(check, 2))['ended_tasks']
    again = h.ask()
    assert (await waiting(h, again))['task_id'] != row['task_id']
    again.cancel()


async def test_the_phone_switches_yolo_after_a_question_and_pauses(linked):
    h = linked
    await h.app.check()
    assert 'garden-pc' in (await command(h, '/pc'))[1]['reply']
    _, question = await command(h, '/pc yolo')
    assert 'without asking' in question['reply'] and '30 minutes' not in question['reply']
    assert (await h.app.check())['mode_sync']['decisions'] == []
    await command(h, question['choices'][0]['command'])
    [decision] = (await h.app.check())['mode_sync']['decisions']
    assert decision['mode'] == 'yolo' and decision['confirmed_at']
    assert 'mode_revoked' not in (await h.app.check(mode='yolo', mode_origin=decision['id']))['link']
    projection = json.loads(h.pair_projection.read_text())
    projection['pc_pairings'] = {}
    h.pair_projection.write_text(json.dumps(projection))
    assert (await h.app.check())['link']['mode_revoked'] == decision['id']  # an unpaired phone loses its Yolo


async def test_texts_and_output_are_kept_for_a_week_also_while_the_pc_is_off(linked):
    h = linked
    await h.app.check()
    steps = [('pc.read', {'path': 'garden/water.py'}, {'content': '12 litres', 'sha256': 'a' * 64}),
             ('pc.write', {'path': 'n.txt', 'content': 'SECRET one'}, {'sha256': 'b' * 64}),
             ('pc.edit', {'path': 'n.txt', 'old': 'SECRET one', 'new': 'SECRET two'}, {'diff': '+SECRET two'}),
             ('pc.run', {'command': 'echo ' + 'SECRET ' * 60, 'cwd': '.', 'timeout_s': 20}, {'stdout': 'SECRET', 'exit_code': 0})]
    ids = []
    for operation, args, result in steps:
        turn = h.ask(operation, args)
        row = await waiting(h, turn)
        await h.app.claim(row)
        await h.app.finish(row, **result)
        await turn
        ids.append(row['id'])
    never = h.ask('pc.write', {'path': 'never.txt', 'content': 'SECRET three'})
    ids.append((await waiting(h, never))['id'])
    await h.app.check(on=False)
    await never

    async def kept():
        pc_link._tidied.clear()
        await pc_link.tidy(h.pool, h.portal.lane)
        return [(json.loads(r['args']), (json.loads(r['receipt'] or '{}').get('payload') or {}).get('result')) for r in
                await h.pool.fetch('SELECT args,receipt FROM pc_requests ORDER BY array_position($1::text[],id)', ids)]
    before = await kept()
    assert before[0][1]['content'] == '12 litres' and before[4][0]['content'] == 'SECRET three'
    await h.pool.execute('UPDATE pc_requests SET created_at=created_at-8*86400')
    after = await kept()
    assert after[0][1] == {'status': 'done', 'sha256': 'a' * 64}
    assert after[1][0] == {'path': 'n.txt', 'preimage_sha256': None} or after[1][0] == {'path': 'n.txt'}
    assert 'SECRET one' not in str(after) and 'SECRET two' not in str(after) and 'SECRET three' not in str(after)
    assert len(after[3][0]['argv'][1]) < 210 and after[3][1] == {'status': 'done', 'exit_code': 0}
    assert await kept() == after  # and nothing is written again and again


@pytest.mark.parametrize('bad', [{'v': 2}, {'host_id': 'a' * 64}, {'mode': 'root'}, {'name': 'a\nb'}, {'folders': 'all'},
                                 {'asks': 'all'}, {'start_folder': ''}, {'platform': 'mac'}])
async def test_a_wrong_report_is_refused_and_changes_nothing(linked, bad):
    h = linked
    with pytest.raises(ExecutionError, match='pc_link_refused'):
        await h.app.check(**bad)
    assert (h.portal.lane, 'owner') not in pc_link.LIVE


async def test_an_app_without_the_link_keeps_the_older_way(linked, monkeypatch):
    h = linked
    monkeypatch.setattr(pc_link, 'server_install', lambda: False)
    answer = await h.service.command(h.portal, 'pc.pending', {})
    assert 'link' not in answer and 'cursor' not in answer
    turn = h.ask('pc.info', {})
    async with asyncio.timeout(3):
        while not h.frames:
            await asyncio.sleep(.01)
    assert h.frames[0]['type'] == 'builder_wait'
    turn.cancel()


async def test_a_turn_may_use_the_pc_as_long_as_the_work_takes():
    assert pc_context.TURN_SECONDS >= 2 * 3600


# ---- Stop, restarts, odd names (security review of 2026-12-29) ----

async def test_after_stop_the_reply_cannot_go_on_with_a_new_task(linked):
    h = linked
    await h.app.check(mode='yolo')
    began = time.time() - 3
    turn = h.ask('pc.run', {'command': 'sleep 60', 'cwd': '.', 'timeout_s': 120}, began=began)
    row = await waiting(h, turn)
    assert (await h.app.check())['request_turns'] == {row['id']: began}
    await h.app.claim(row)
    # What the PC app sends for "Stop": its hold, then the end of the tasks.
    await h.app.check(holds={h.followed: time.time()})
    await h.service.command(h.portal, 'pc.end', {'conversation_id': h.followed})
    assert (await asyncio.wait_for(turn, 2))['status'] == 'unknown'
    again = await asyncio.wait_for(h.ask('pc.run', {'command': 'echo next', 'cwd': '.', 'timeout_s': 20}, began=began), 2)
    assert (again['error']['code'], again['status']) == ('pc_stopped', 'failed')
    assert not (await h.app.check())['requests'] and await h.pool.fetchval('SELECT count(*) FROM pc_requests') == 1
    # A Stop for everything holds the replies in every chat.
    await h.app.check(holds={'': time.time()})
    assert (await h.ask(began=began))['error']['code'] == 'pc_stopped'
    # What the owner writes afterwards works at once.
    later = h.ask(args={'path': 'a.txt'}, began=time.time() + .1)
    assert (await waiting(h, later))['args'] == {'path': 'a.txt'}


async def turn_begins(h, **more):
    """What core does before a reply: the record of the steps, and the line in the prompt."""
    context = {'authority': h.portal.as_dict(), 'conversation_id': h.followed, 'face_id': 'assistant'} | more
    await pc_link.begin(h.pool, context)
    entry = pc_link.LIVE.get((h.portal.lane, 'owner'))
    return pc_link.line(entry) if entry else pc_link.TURN.get().text


async def reply_saved(h, reason=None, text='...'):
    await h.pool.execute("INSERT INTO messages(id,conversation_id,role,content,metadata) VALUES($1,$2,'assistant',$3,$4::jsonb)",
                         uuid.uuid4(), uuid.UUID(h.followed), text, json.dumps({'stopped_reason': reason} if reason else {}))


async def step(h, operation, args, *, wait=True, **result):
    turn = h.ask(operation, args)
    row = await waiting(h, turn)
    await h.app.claim(row)
    if wait:
        await h.app.finish(row, **result)
        await turn
    return row, turn


async def end(h, *, normally):
    turn = pc_link.TURN.get()
    pc_link.TURNS.discard(turn)
    pc_link.TURN.set(None)
    if normally:
        await pc_link._remember_told(h.pool, turn)


async def test_the_reply_after_a_stop_knows_what_ran(linked):
    h = linked
    await h.app.check(mode='yolo')
    await turn_begins(h)
    await step(h, 'pc.write', {'path': 'long_check.sh', 'content': 'x'}, sha256='a' * 64)
    row, turn = await step(h, 'pc.run', {'command': 'bash long_check.sh', 'cwd': '.', 'timeout_s': 120}, wait=False)
    turn.cancel()
    await asyncio.gather(turn, return_exceptions=True)
    await reply_saved(h, 'user')
    await end(h, normally=False)
    # The PC's own result of the stopped command arrives a moment after the reply is gone.
    await h.app.finish(row, status='stopped', elapsed_ms=5100, reason='Stopped by the owner')
    said = await turn_begins(h)
    assert 'The owner stopped your reply before this one.' in said
    assert '(1) write "long_check.sh" ran at' in said and '(2) command "bash long_check.sh" was started at' in said and 'the owner stopped it after 5 s' in said
    assert 'If he now says to go on' in said
    # Said in every reply until one reaches its end, then never again; other chats hear nothing.
    await end(h, normally=False)
    assert 'long_check.sh' in await turn_begins(h)
    await end(h, normally=True)
    assert 'long_check.sh' not in await turn_begins(h)
    await end(h, normally=True)
    assert 'long_check.sh' not in await turn_begins(h, conversation_id=str(uuid.uuid4()))


@pytest.mark.parametrize('reason', [None, 'model_unreachable', 'gateway gone'])
async def test_a_cut_reply_leaves_the_exact_record_and_blames_nobody(linked, monkeypatch, reason):
    h = linked
    await h.app.check(mode='yolo')
    await turn_begins(h)
    await step(h, 'pc.run', {'command': 'python3 sale.py', 'cwd': '.', 'timeout_s': 120}, exit_code=0, stdout='sale 17 booked\n', elapsed_ms=900)
    row, turn = await step(h, 'pc.run', {'command': 'bash check.sh', 'cwd': '.', 'timeout_s': 120}, wait=False)
    if reason != 'gateway gone':
        await reply_saved(h, reason)
    await end(h, normally=False)
    # A killed core: the waiting step and all memory are gone, the command on the PC goes on.
    with monkeypatch.context() as killed:
        async def nothing(*a, **k):
            return None
        killed.setattr(PC, 'end_task', nothing)
        turn.cancel()
        await asyncio.gather(turn, return_exceptions=True)
    pc_link.LIVE.clear(), pc_link._met.clear(), pc_link.TURNS.clear()
    await h.app.check()
    said = await turn_begins(h)
    assert 'the owner did not stop it' in said and 'The owner stopped' not in said
    assert 'command "python3 sale.py" ran at' in said and 'exit code 0, its output ends "sale 17 booked"' in said
    assert 'command "bash check.sh" is still running since' in said
    assert 'ask before you repeat' in said
    # The result that comes during this reply is told with its next step.
    await h.app.finish(row, exit_code=3, status='failed', stdout='two checks failed')
    next_row, next_turn = await step(h, 'pc.read', {'path': 'a.txt'}, wait=False)
    await h.app.finish(next_row, content='x')
    earlier = (await next_turn)['earlier_steps']
    assert 'command "bash check.sh" ran at' in earlier and 'error code 3' in earlier and 'two checks failed' in earlier
    await end(h, normally=True)
    assert 'check.sh' not in await turn_begins(h)


async def test_an_undo_is_told_once_with_the_time_and_not_to_do_it_again(linked):
    h = linked
    await h.app.check(mode='auto')
    await turn_begins(h)
    row, _ = await step(h, 'pc.edit', {'path': 'shop/discount.py', 'old': 'a', 'new': 'b'}, sha256='c' * 64)
    other, _ = await step(h, 'pc.edit', {'path': 'shop/list.md', 'old': 'a', 'new': 'b'}, sha256='c' * 64)
    # An undo while the reply still works is told with the next step.
    taken = (await h.app.check(news={'undone': {other['id']: time.time()}}))['link']['taken']
    assert taken['undone'] == [other['id']]
    turn = h.ask(args={'path': 'a.txt'})
    last = await waiting(h, turn)
    await h.app.claim(last)
    await h.app.finish(last, content='x')
    assert 'edit "shop/list.md": The owner undid it at' in (await turn)['earlier_steps']
    await end(h, normally=True)
    await h.app.check(news={'undone': {row['id']: time.time()}})
    said = await turn_begins(h)
    assert 'edit "shop/discount.py": The owner undid it at' in said and 'Do not make this change again unless the owner asks' in said
    assert 'list.md' not in said and 'did not reach its end' not in said
    await end(h, normally=True)
    assert 'discount.py' not in await turn_begins(h)


async def test_a_second_agent_at_work_in_the_chat_is_not_called_a_cut_reply(linked):
    h = linked
    await h.app.check(mode='auto')
    await turn_begins(h)
    first = pc_link.TURN.get()
    await step(h, 'pc.read', {'path': 'a.txt'}, content='x')
    assert 'a.txt' not in await turn_begins(h, face_id='builder')
    pc_link.TURNS.discard(first)


async def test_switching_off_ends_the_work_of_every_chat_so_the_next_message_starts_anew(linked):
    h = linked
    await h.app.check(mode='auto')
    row, _ = await step(h, 'pc.read', {'path': 'a.txt'}, content='x')
    await h.app.check(on=False)
    await h.app.check(on=True)
    turn = h.ask()
    assert (await waiting(h, turn))['task_id'] != row['task_id']
    turn.cancel()


async def test_ends_of_the_pc_are_taken_over_and_confirmed_as_often_as_they_come(linked):
    h = linked
    await h.app.check(mode='auto')
    turn = h.ask('pc.run', {'command': 'sleep 60', 'cwd': '.', 'timeout_s': 120})
    row = await waiting(h, turn)
    await h.app.claim(row)
    for _ in range(2):
        assert (await h.app.check(news={'ends': [row['task_id'], 'f' * 32, 'bad']}))['link']['taken']['ends'] == [row['task_id'], 'f' * 32]
    assert (await asyncio.wait_for(turn, 2))['status'] == 'unknown'
    assert (await h.app.check(news={}))['link'].get('taken') is None


async def test_a_step_the_pc_cannot_take_fails_at_once_and_alone(linked):
    h = linked
    await h.app.check(mode='auto')
    bad = h.ask('pc.write', {'path': 'big.txt', 'content': 'x'})
    row = await waiting(h, bad)
    good = h.ask(args={'path': 'a.txt'})
    await h.app.check(news={'refused': {row['id']: 'It was damaged on the way.'}})
    said = await asyncio.wait_for(bad, 2)
    assert said['status'] == 'failed' and 'It was damaged on the way.' in said['detail'] and 'Nothing ran' in said['detail']
    assert (await waiting(h, good))['args'] == {'path': 'a.txt'}
    # What is too large as JSON does not leave the server.
    with pytest.raises(ExecutionError, match='pc_step_too_large'):
        await h.ask('pc.write', {'path': 'q.txt', 'content': '"' * 100_000})
    good.cancel()


async def test_a_stop_survives_a_restart_of_both_sides_until_go_on(linked):
    h = linked
    await h.app.check(mode='auto', released=0)
    began = time.time() - 3
    await h.app.check(holds={h.followed: time.time()})
    # The app starts anew without its settings, the server too.
    pc_link.LIVE.clear(), pc_link._met.clear()
    again = await h.app.check(holds={}, released=0)
    assert h.followed in again['link']['holds']
    assert (await h.ask(began=began))['error']['code'] == 'pc_stopped'
    assert h.followed in (await h.app.check(holds={}))['link']['holds']
    released = await h.app.check(holds={}, released=time.time() + .1)
    assert 'holds' not in released['link']
    turn = h.ask(began=began)
    await waiting(h, turn)
    turn.cancel()


@pytest.mark.parametrize('reason,said', [
    ('Stopped by the owner', 'and the owner stopped it after 4 s, so'),
    ('Stopped because Bob on this PC was closed', 'and stopped after 4 s (Stopped because Bob on this PC was closed), so'),
    (None, 'and stopped after 4 s, so')])
async def test_the_line_of_a_stopped_step_says_who_stopped_it(reason, said):
    row = {'id': 'a' * 32, 'operation': 'pc.run', 'args': {'argv': ['-lc', 'sleep 60'], 'timeout_s': 90}, 'state': 'stopped', 'host_id': 'h',
           'expires_at': time.time(), 'undone_at': None, 'receipt': {'payload': {'result': {'elapsed_ms': 4100, 'reason': reason}}}}
    assert said in pc_link.outcome(row)


async def test_a_stop_with_a_time_to_come_ends_like_any_other(linked):
    """The PC's clock was hours wrong when Stop was pressed."""
    h = linked
    await h.app.check(mode='auto', released=0)
    began, hours = time.time() - 3, 7 * 3600
    kept = (await h.app.check(holds={'': time.time() + hours}, released=0))['link']['holds']
    assert kept[''] <= time.time()
    assert (await h.ask(began=began))['error']['code'] == 'pc_stopped'
    # The app takes the time over. What the owner writes afterwards works, also after a restart of both sides.
    pc_link.LIVE.clear(), pc_link._met.clear()
    await h.app.check(holds=kept, released=0)
    turn = h.ask(began=time.time() + .1)
    await waiting(h, turn)
    turn.cancel()


async def test_go_on_ends_every_stop_whatever_its_time(linked):
    h = linked
    await h.app.check(mode='auto', released=0)
    began = time.time() - 3
    # What a server from before this change could have kept.
    pc_link.LIVE[h.portal.lane, 'owner']['link']['holds'] = {'': time.time() + 9e6, h.followed: time.time() + 9e5}
    assert 'holds' not in (await h.app.check(holds={}, released=time.time() - 1))['link']
    turn = h.ask(began=began)
    await waiting(h, turn)
    turn.cancel()
    # The next Stop holds again, also when "Go on" itself got a time to come.
    await h.app.check(holds={}, released=time.time() + 9e6)
    await h.app.check(holds={'': time.time()}, released=time.time() - .5)
    assert (await h.ask(began=began))['error']['code'] == 'pc_stopped'


async def test_a_result_of_an_earlier_run_of_the_same_app_is_taken(linked):
    h = linked
    await h.app.check(mode='auto')
    row, turn = await step(h, 'pc.run', {'command': 'bash x.sh', 'cwd': '.', 'timeout_s': 60}, wait=False)
    restarted, stranger = App(h), App(h)
    restarted.link['pc'] = h.app.link['pc']
    await restarted.check(mode='auto')
    said = await asyncio.wait_for(turn, 2)
    assert said['status'] == 'unknown' and 'closed and opened again' in said['detail']
    assert (await restarted.finish(row, status='stopped', elapsed_ms=1000))['recorded']
    assert await h.pool.fetchval('SELECT state FROM pc_requests WHERE id=$1', row['id']) == 'stopped'
    # Another PC cannot speak for this one.
    row, turn = None, h.ask('pc.run', {'command': 'bash y.sh', 'cwd': '.', 'timeout_s': 60})
    h.app = restarted
    row = await waiting(h, turn)
    await restarted.claim(row)
    await stranger.check(take=True)
    with pytest.raises(ExecutionError, match='native_host_changed'):
        await stranger.finish(row)


async def test_after_a_restart_of_bob_an_abandoned_step_does_not_run(linked, monkeypatch):
    h = linked
    await h.app.check(mode='yolo')
    turn = h.ask('pc.run', {'command': 'echo from a reply that is gone', 'cwd': '.', 'timeout_s': 20})
    row = await waiting(h, turn)

    async def nothing(*a, **k): pass
    monkeypatch.setattr(PC, 'end_task', nothing)   # a killed core cleans nothing up
    turn.cancel()
    await asyncio.gather(turn, return_exceptions=True)
    pc_link.LIVE.clear(), pc_link._met.clear(), pc_link._versions.clear()
    alive = h.ask(args={'path': 'a.txt'})  # already waiting when the PC reports again
    await asyncio.sleep(.1)
    rows = (await h.app.check())['requests']
    assert row['id'] not in [r['id'] for r in rows]
    assert await h.pool.fetchval('SELECT state FROM pc_requests WHERE id=$1', row['id']) == 'stopped'
    assert (await waiting(h, alive))['args'] == {'path': 'a.txt'}


async def test_one_odd_name_does_not_end_the_whole_report(linked):
    h = linked
    await h.app.check(mode='auto')
    turn = h.ask('pc.run', {'command': "cat '../a\x01b'", 'cwd': '.', 'timeout_s': 20})
    row = await waiting(h, turn)
    await h.app.check(asks={row['id']: {'reason': 'outside', 'path': '/home/fixture/a\x01\u202eb', 'folder': None, 'note': None},
                            'x': {}, 'a' * 32: {'reason': 'root'}})
    asks = pc_link.LIVE[h.portal.lane, 'owner']['link']['asks']
    assert asks == {row['id']: {'reason': 'outside', 'path': '/home/fixture/a\\u{1}\\u{202e}b', 'folder': None, 'note': None}}


async def test_the_phone_answer_carries_the_place_it_showed(linked):
    h = linked
    await h.app.check()
    turn = h.ask(args={'path': '../x/y'})
    row = await waiting(h, turn)
    await h.app.check(asks={row['id']: {'reason': 'outside', 'path': '/x/y', 'folder': '/x', 'note': 'n'}})
    await h.decide(row['id'], 'allow_chat')
    [decided] = (await h.app.check())['request_decisions']
    assert decided['phone_decision']['shown'] == {'reason': 'outside', 'path': '/x/y', 'folder': '/x'}


async def test_folders_from_a_removed_phone_are_named_to_the_pc(linked):
    h = linked
    await h.app.check()
    turn = h.ask(args={'path': '../x/y'})
    row = await waiting(h, turn)
    await h.pool.execute("""INSERT INTO phone_devices(id,lane,owner,endpoint_id,name,role,allowed_at)
        VALUES (123,$1,'owner','test','phone','approve',now())""", h.portal.lane)
    await h.pool.execute("UPDATE pc_requests SET phone_decision=$2::jsonb WHERE id=$1", row['id'],
                         json.dumps({'decision': 'allow_chat', 'channel': 'app', 'account_id_stated': '123', 'principal': 'x', 'decided_at': 1}))
    assert 'phone_folders_gone' not in (await h.app.check(phone_folders=[row['id']]))['link']
    await h.pool.execute('UPDATE phone_devices SET removed_at=now()')
    assert (await h.app.check(phone_folders=[row['id']]))['link']['phone_folders_gone'] == [row['id']]


async def test_a_chat_that_was_not_opened_on_the_phone_is_said_plainly(monkeypatch):
    from core.execution import chat_records
    from core.tools import pc_tools

    async def fine(_auth): pass

    async def refused(*_a, **_k): raise ExecutionError('pc_phone_conversation_unavailable', 403)
    monkeypatch.setattr(chat_records, 'POOL', object())
    monkeypatch.setattr('core.execution.owner.check_epoch', fine)
    monkeypatch.setattr(PC, 'request', refused)
    token = pc_context.current.set({'authority': {'lane': 'l', 'owner': 'o', 'actor': 'o', 'scope': {}, 'token_type': 'portal'}, 'exp': time.time() + 60})
    try:
        said = json.loads(await pc_tools.pc_list.ainvoke({}))
    finally:
        pc_context.current.reset(token)
    assert said['error']['detail'].startswith('Open this chat on the phone first')


async def test_the_agent_hears_where_the_files_are_also_when_the_pc_cannot_be_reached(linked):
    h = linked
    await h.app.check()
    entry, epoch = pc_link.LIVE[h.portal.lane, 'owner'], h.portal.credential_epoch
    now = pc_link.line(entry, epoch)
    assert '. Start folder ' + entry['link']['start_folder'] in now
    assert 'Change text in files only with pc_edit or pc_write' in now and 'open it directly' in now and 'without tool names' in now
    for report in ({'paused_by': 'pc'}, {'on': False}):
        closed = {**entry, 'link': entry['link'] | report}
        assert f"Files under {entry['link']['start_folder']} are on that PC, not here." in pc_link.line(closed, epoch), report


async def test_the_card_on_the_pc_has_the_label_for_what_the_pc_asks(linked):
    h = linked
    await h.app.check()
    turn = h.ask('pc.edit', {'path': 'garden/water.py', 'old': 'a', 'new': 'b'})
    row = await waiting(h, turn)
    first = await h.app.check()
    assert first['request_about'][row['id']]['risk'] == 'risky'  # the PC did not say yet what it asks
    seen = await h.app.check(asks={row['id']: {'reason': 'change', 'path': None, 'folder': None, 'note': None}},
                             cursor=first['cursor'], wait_s=5)
    assert seen['request_about'][row['id']]['risk'] == 'low'
    assert (await h.app.check(cursor=seen['cursor'], wait_s=0))['unchanged']  # and then it is quiet


async def test_a_protected_place_is_never_low_risk_on_the_pc_and_on_the_phone(linked):
    h = linked
    await h.app.check()
    turn = h.ask('pc.read', {'path': '/home/fixture/kept/ring'})
    row = await waiting(h, turn)
    first = await h.app.check()
    note = "This touches a place with keys, passwords, a browser profile or Bob's own settings."
    seen = await h.app.check(asks={row['id']: {'reason': 'protected', 'path': row['args']['path'], 'folder': None, 'note': note}},
                             cursor=first['cursor'], wait_s=5)
    # The PC writes its own sentence on the card, so it is not sent back.
    assert seen['request_about'][row['id']]['risk'] == 'risky' and note not in str(seen['request_about'])
    assert (await h.app.check(cursor=seen['cursor'], wait_s=0))['unchanged']

    async def phone():
        [card] = await h.service.phone_cards(h.portal.lane, 'owner', h.portal.credential_epoch, decide=True, app=True)
        return card['status'], card['about']['risk'], card['about']['risk_reason']
    assert await phone() == ('pending', 'risky', note)
    await h.app.claim(row)
    await h.app.finish(row, content='x')
    await turn
    await h.app.check(asks={})  # the PC names only what still waits
    assert (await phone())[:2] == ('done', 'risky')


def test_a_change_that_can_be_undone_has_the_milder_label():
    from core.execution.attention import describe as about
    edit = {'operation': 'pc.edit', 'args': {'path': 'garden/water.py', 'old': 'a', 'new': 'b'}}
    card = about('pc', edit | {'ask': {'reason': 'change'}})
    assert card['risk'] == 'low' and 'can be undone' in card['risk_reason']
    assert about('pc', edit | {'ask': {'reason': 'outside', 'path': '/x'}})['risk'] == 'risky'
    assert about('pc', edit)['risk'] == 'risky'  # the older way keeps no earlier version
    keys = {'operation': 'pc.write', 'args': {'path': '~/.ssh/config', 'content': 'x'}, 'ask': {'reason': 'change'}}
    assert about('pc', keys)['risk_reason'].startswith('This touches credentials')
    assert about('pc', {'operation': 'pc.run', 'args': {'shell': 'bash', 'argv': ['-lc', 'rm x'], 'cwd': '.'}, 'ask': {'reason': 'change'}})['risk'] == 'risky'


async def test_pc_words_typed_in_the_pc_app_get_a_plain_answer(linked):
    h = linked
    never = (await command(h, '/pc auto', h.portal_headers(), surface='app'))[1]
    assert 'switch on "Let my agents work on this PC"' in never['reply'] and never['action'] == {'type': 'open_pc_access'}
    await h.app.check(mode='auto')
    for word in ('ask', 'auto', 'yolo', 'off', 'on'):
        answer = (await command(h, f'/pc {word}', h.portal_headers(), surface='app'))[1]
        assert 'Mode Auto' in answer['reply'] and 'Nothing was changed' in answer['reply'] and answer['action'] == {'type': 'open_pc_access'}
    assert 'Nothing was changed' not in (await command(h, '/pc', h.portal_headers(), surface='app'))[1]['reply']
    assert (await command(h, '/pc quickly', h.portal_headers(), surface='app'))[1]['reply'] == 'Use /pc, or /pc ask, auto, yolo, off or on.'
    assert (await h.app.check())['mode_sync']['decisions'] == []  # nothing is changed behind the owner's back
    await h.app.check(on=False)
    said = (await command(h, '/pc', h.portal_headers(), surface='app'))[1]['reply']
    assert said.startswith('Working on the PC is switched off. You can') and 'ask the owner' not in said.lower()
