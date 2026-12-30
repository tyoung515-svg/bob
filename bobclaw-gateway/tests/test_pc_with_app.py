"""Bob's reply, the server's queue and the real engine of the PC app, together.

The engine is the app's own code without a window. Build it once and name it:
    cd <app>/portal/shell/src-tauri && cargo test --lib --no-run     (prints the file)
    BOB_PC_ENGINE=<that file> pytest tests/test_pc_with_app.py
Without BOB_PC_ENGINE these tests are left out. All folders are made up, and everything stays on 127.0.0.1.
"""
import asyncio
import json
import os
from pathlib import Path
import signal
import time
import uuid

from langchain_core.messages import AIMessage
import pytest

from core.execution import chat_records, pc_link
from core.execution.models import ExecutionError
from core.execution.pc import verify_native
from core.execution.pc_context import signature
from core.nodes import execute
from tests.test_ch7_pc_phone import phone_pc  # noqa: F401

ENGINE = os.environ.get('BOB_PC_ENGINE')
pytestmark = pytest.mark.skipif(not ENGINE, reason='BOB_PC_ENGINE names no built PC engine')


def tool(name, **args):
    return AIMessage(content='', tool_calls=[{'name': name, 'args': args, 'id': 'call_' + uuid.uuid4().hex[:12]}])


def run(command, **more):
    return tool('pc_run', command=command, timeout_s=60, **more)


class Model:
    """Says what the test wrote down; keeps every text it was given."""
    def __init__(self, *answers):
        self.answers, self.seen = list(answers), []

    def bind_tools(self, tools, **_):
        return self

    async def ainvoke(self, messages, **_):
        self.seen.append('\n'.join(str(m.content) for m in messages))
        answer = self.answers.pop(0) if self.answers else 'Done.'
        if callable(answer):
            answer = await answer()
        return AIMessage(content=answer) if isinstance(answer, str) else answer


class World:
    def __init__(self, h, home):
        self.h, self.home, self.tree = h, home, home / 'bob-tree'
        self.lost, self.engines, self.seen = set(), [], []  # lost: operations whose answer or frame gets lost
        self.replies = []
        self.ahead = 0  # seconds the server's clock is ahead of the PC's

    async def door(self, reader, writer):
        """The broker's place: one line in, one line out."""
        try:
            asked = json.loads(await reader.readline())
            if 'line' in self.lost or asked['op'] in self.lost:
                return
            assert asked['args'].pop('contract_version') == 2  # the broker checks and removes it
            self.seen.append(asked)
            try:
                answer = {'ok': await self.h.service.command(self.h.portal, asked['op'], asked['args'])}
                if 'server_time' in answer['ok']:
                    answer['ok']['server_time'] += self.ahead
            except ExecutionError as error:
                answer = {'error': error.code}
            if asked['op'] + ' answer' not in self.lost:
                writer.write(json.dumps(answer).encode() + b'\n')
                await writer.drain()
        except (ValueError, ConnectionError):
            pass
        finally:
            writer.close()

    async def start(self):
        """Open the app. A second time after `crash` it is the same PC with the same files."""
        environment = {k: v for k, v in os.environ.items() if not k.startswith(('BOB_', 'XDG_')) and k in ('PATH', 'LANG', 'TMPDIR')}
        self.engine = await asyncio.create_subprocess_exec(
            ENGINE, '--ignored', '--exact', 'pc_link::engine::engine_for_the_joint_tests', '--nocapture',
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL, limit=8 * 1024 * 1024,
            env=environment | {'HOME': str(self.home), 'BOB_PORTAL_DATA_ROOT': str(self.home / 'app-data'), 'BOB_PC_TEST_DOOR': str(self.port),
                               'BOB_PORTAL_USER': 'fixture', 'BOB_PORTAL_TARGET': '127.0.0.1', 'BOB_PORTAL_BROKER': '/fixture/broker.py',
                               'BOB_PORTAL_MODE': 'server'})
        self.engines.append(self.engine)

    async def app(self, do, **more):
        self.engine.stdin.write(json.dumps({'do': do, **more}).encode() + b'\n')
        await self.engine.stdin.drain()
        async with asyncio.timeout(15):
            while line := await self.engine.stdout.readline():
                if line.startswith(b'##'):
                    answer = json.loads(line[2:])
                    if 'error' in answer:
                        raise RuntimeError(answer['error'])
                    return answer['ok']
        raise RuntimeError('the app is gone')

    async def set(self, do, **more):
        return await self.app('set', change={'do': do, **more})

    async def crash(self):
        """The app is killed; nothing can be said to anybody."""
        self.engine.send_signal(signal.SIGKILL)
        await self.engine.wait()

    async def restart_server(self, monkeypatch):
        """Bob on the server is killed: every reply is gone and its memory too, only the database stays."""
        self.lost.add('line')
        service = type(self.h.service)
        with monkeypatch.context() as m:
            async def nothing(*a, **k):
                return None
            m.setattr(service, 'end_task', nothing)
            m.setattr(pc_link, 'finish', nothing)
            for task in self.replies:
                task.cancel()
            await asyncio.gather(*self.replies, return_exceptions=True)
        self.replies.clear()
        for memory in ('LIVE', '_met', 'WAITING', 'TURNS', 'REFUSED', 'STEPS'):
            if hasattr(pc_link, memory):
                getattr(pc_link, memory).clear()
        await asyncio.sleep(.2)
        self.lost.discard('line')

    async def reply(self, model, message='Please go on.', *, began=None, wait=True, chat=None):
        """The owner writes, and the real chat turn answers him."""
        h = self.h
        at, chat = time.time(), chat or h.followed
        await h.pool.execute("INSERT INTO messages(id,conversation_id,role,content) VALUES($1,$2,'user',$3)",
                             uuid.uuid4(), uuid.UUID(chat), message)
        context = {'authority': h.portal.as_dict(), 'conversation_id': chat, 'face_id': 'assistant',
                   'iat': int(at), 'exp': int(at) + 3600, 'began': began or at}
        state = dict(task=message, messages=[], backend='deepseek_v4_flash', face_id='assistant', user_id='owner',
                     conversation_id=chat, request_id=uuid.uuid4().hex, pc_context=context,
                     pc_context_vouch=signature(context, execute.config.BOBCLAW_SECRET))
        self.model = model
        task = asyncio.create_task(execute.execute_node(state))
        self.replies.append(task)
        if not wait:
            return task
        result = await asyncio.wait_for(task, 30)
        assert result.get('error') is None, result
        await self.saved(result['messages'][-1]['content'])
        return model.seen

    async def saved(self, text='', reason=None):
        await self.h.pool.execute("INSERT INTO messages(id,conversation_id,role,content,metadata) VALUES($1,$2,'assistant',$3,$4::jsonb)",
                                  uuid.uuid4(), uuid.UUID(self.h.followed), text, json.dumps({'stopped_reason': reason} if reason else {}))

    async def until(self, true, what, limit=12):
        async with asyncio.timeout(limit):
            while not (found := await true()):
                await asyncio.sleep(.05)
            return found

    async def ready(self):
        """The server has heard this run of the app."""
        async def heard():
            entry = pc_link.LIVE.get((self.h.portal.lane, 'owner'))
            return entry if pc_link.reachable(entry) else None
        return await self.until(heard, 'the app reports')

    async def rows(self):
        return [dict(r) for r in await self.h.pool.fetch('SELECT * FROM pc_requests ORDER BY created_at')]

    async def running(self):
        return await self.until(lambda: self.h.pool.fetchrow("SELECT * FROM pc_requests WHERE state='running'"), 'a step runs')

    def file(self, name):
        path = self.tree / name
        return path.read_text() if path.exists() else None


@pytest.fixture
async def world(phone_pc, monkeypatch, tmp_path):  # noqa: F811
    h = phone_pc
    monkeypatch.setattr(pc_link, 'server_install', lambda: True)
    monkeypatch.setattr('core.execution.pc.verify_native', verify_native)
    monkeypatch.setattr(chat_records, 'POOL', h.pool)
    monkeypatch.setattr(execute.config, 'BOBCLAW_SECRET', execute.config.BOBCLAW_SECRET or 'made-up-secret-for-this-test-only')

    from core.faces.registry import FaceRegistry
    from core.tools.pc_tools import PC_TOOL_NAMES
    allowed = FaceRegistry.get_allowed_tools
    monkeypatch.setattr(FaceRegistry, 'get_allowed_tools', lambda self, face: [*allowed(self, face), *PC_TOOL_NAMES])
    monkeypatch.setenv('BOB_FACE_PROMPTS', '1')

    async def nothing(*a, **k):
        return None
    monkeypatch.setattr(execute, '_append_agent_turn_event', nothing)
    monkeypatch.setattr(execute, '_get_stream_writer', lambda: None)
    for memory in ('LIVE', '_met', 'WAITING', 'TURNS', 'REFUSED', 'STEPS'):
        if hasattr(pc_link, memory):
            getattr(pc_link, memory).clear()
    home = Path(tmp_path) / 'home'
    (home / 'bob-tree').mkdir(parents=True)
    w = World(h, home)
    monkeypatch.setattr(execute, '_build_tool_model', lambda *a, **k: w.model)
    door = await asyncio.start_server(w.door, '127.0.0.1', 0, limit=8 * 1024 * 1024)
    w.port = door.sockets[0].getsockname()[1]
    await w.start()
    await w.set('on')
    await w.set('mode', mode='auto')
    yield w
    for task in w.replies:
        task.cancel()
    await asyncio.gather(*w.replies, return_exceptions=True)
    for engine in w.engines:
        if engine.returncode is None:
            engine.kill()
            await engine.wait()
    door.close()


async def test_a_step_runs_in_the_app_and_its_result_reaches_the_reply(world):
    seen = await world.reply(Model(run('echo hello > made.txt; echo done well')))
    assert world.file('made.txt') == 'hello\n' and 'done well' in seen[-1]


async def test_stop_survives_a_restart_of_the_app_and_of_the_server(world, monkeypatch):
    w = world
    began = time.time()
    await w.reply(Model(run('echo one >> log.txt')))
    await w.app('stop', chat=w.h.followed)
    await w.crash()
    await w.restart_server(monkeypatch)
    await w.start()
    await w.ready()
    # What began before the Stop, for example a timer or a sub-agent of that reply, does not go on.
    seen = await w.reply(Model(run('echo two >> log.txt')), began=began)
    assert w.file('log.txt') == 'one\n' and 'pc_stopped' in seen[-1]
    # The app keeps it itself as well, not only by what the server remembers.
    assert w.h.followed in (await w.app('view'))['link']['stopped']
    # The owner writes again: that works.
    await w.reply(Model(run('echo three >> log.txt')))
    assert w.file('log.txt') == 'one\nthree\n'


async def test_go_on_ends_a_stop_for_good_also_after_a_restart(world):
    w = world
    began = time.time()
    await w.set('stop')
    await w.set('go_on')
    await w.crash()
    await w.start()
    await w.ready()
    await w.reply(Model(run('echo on >> log.txt')), began=began)
    assert w.file('log.txt') == 'on\n'


async def test_the_way_out_of_a_stop_stays_while_timers_wait_behind_it(world):
    w, began = world, time.time()  # A timer counts from when the owner last wrote in its chat.
    await w.set('stop')
    other = str(uuid.uuid4())
    await w.h.pool.execute("INSERT INTO conversations(id,user_id,face_id) VALUES($1,'owner','assistant')", uuid.UUID(other))
    await w.reply(Model(run('echo other >> log.txt')), chat=other)
    seen = await w.reply(Model(run('echo timer >> log.txt')), began=began)
    assert w.file('log.txt') == 'other\n' and 'pc_stopped' in seen[-1]
    assert abs((await w.app('settings'))['stopped_at'] - began) < 5  # Settings still says so, with the way out.
    await w.set('go_on')
    assert (await w.app('settings'))['stopped_at'] is None
    await w.reply(Model(run('echo timer >> log.txt')), began=began)
    assert w.file('log.txt') == 'other\ntimer\n'


async def test_a_stop_pressed_after_the_clock_was_set_right_can_be_ended(world):
    w = world

    async def clock(ahead):
        """The server's clock seen from this PC: the same as setting the PC's clock the other way."""
        w.ahead = ahead

        async def heard():
            return abs((await w.app('view'))['link']['clock_ms'] - ahead * 1000) < 900
        await w.until(heard, 'the app knows the clock', 40)
    # The PC was 7 hours behind, so the app adds 7 hours. Then its clock is set right and Stop comes at once.
    await clock(7 * 3600)
    await w.set('stop')
    await clock(0)
    held = await w.app('settings')
    assert held['stopped_at'] <= time.time() + 1, 'no Stop lies in the future'
    # What the owner writes now works, and "Go on" ends the Stop for a timer too.
    await w.reply(Model(run('echo new >> log.txt')), began=time.time() + 1)
    await w.set('go_on')
    await w.reply(Model(run('echo timer >> log.txt')), began=time.time() - 3)
    assert w.file('log.txt') == 'new\ntimer\n' and (await w.app('settings'))['stopped_at'] is None


async def test_switching_off_leaves_no_chat_hanging_also_when_nobody_heard_it(world):
    w = world
    task = await w.reply(Model(run('echo $$ > pid.txt; sleep 40')), wait=False)
    row = await w.running()
    await w.until(lambda: asyncio.sleep(0, w.file('pid.txt')), 'the command runs')
    # The line is cut in the moment of switching off: neither the report nor the result arrive.
    w.lost.add('line')
    await w.set('off')
    await w.crash()
    w.lost.discard('line')
    await w.start()
    await w.until(lambda: w.h.pool.fetchval('SELECT ended_at FROM pc_tasks WHERE id=$1', row['task_id']), 'the off arrives')
    assert (await asyncio.wait_for(task, 10)).get('error') is None
    assert 'switched off' in w.model.seen[-1]
    await w.set('on')
    await w.set('mode', mode='auto')
    before = time.monotonic()
    await w.reply(Model(run('echo again > again.txt')))
    assert w.file('again.txt') == 'again\n' and time.monotonic() - before < 8


async def test_a_stop_whose_message_is_lost_ends_the_work_and_the_next_message_works_at_once(world):
    w = world
    await w.reply(Model(run('echo first')))
    task = await w.reply(Model(run('sleep 40')), wait=False)
    row = await w.running()
    w.lost.add('line')
    await w.app('stop', chat=w.h.followed)
    await asyncio.sleep(.3)
    w.lost.discard('line')
    await w.until(lambda: w.h.pool.fetchval('SELECT ended_at FROM pc_tasks WHERE id=$1', row['task_id']), 'the end arrives')
    await asyncio.wait_for(task, 10)
    before = time.monotonic()
    await w.reply(Model(run('echo again > again.txt')))
    assert w.file('again.txt') == 'again\n' and time.monotonic() - before < 5


async def test_a_step_for_work_the_app_has_ended_is_answered_at_once(world):
    w = world
    task = await w.reply(Model(run('sleep 40')), wait=False)
    row = await w.running()
    await w.app('stop', chat=w.h.followed)
    await asyncio.wait_for(task, 10)
    await w.until(lambda: w.h.pool.fetchval('SELECT ended_at FROM pc_tasks WHERE id=$1', row['task_id']), 'the end arrives')
    await asyncio.sleep(.5)
    # A server that missed the end: the same work goes on there, the app refuses it.
    await w.h.pool.execute('UPDATE pc_tasks SET ended_at=NULL WHERE id=$1', row['task_id'])
    before = time.monotonic()
    await w.reply(Model(run('echo lost'), run('echo again > again.txt')))
    assert time.monotonic() - before < 8 and w.file('again.txt') == 'again\n'


async def test_an_undo_by_the_owner_is_told_in_the_next_reply_and_only_there(world):
    w = world
    (w.tree / 'discount.py').write_text('rate = 0.1\n')
    await w.reply(Model(tool('pc_edit', path='discount.py', old='0.1', new='0.2')))
    assert w.file('discount.py') == 'rate = 0.2\n'
    [row] = await w.rows()
    await w.app('undo', id=row['id'])
    assert w.file('discount.py') == 'rate = 0.1\n'
    await asyncio.sleep(.5)
    seen = await w.reply(Model('I will not repeat it.'))
    assert 'The owner undid it at' in seen[0] and 'discount.py' in seen[0] and 'Do not make this change again' in seen[0]
    assert 'The owner undid it at' not in (await w.reply(Model('Hello.')))[0]


async def test_an_undo_made_while_the_line_was_cut_is_told_too(world):
    w = world
    await w.reply(Model(tool('pc_write', path='list.txt', content='milk\n')))
    [row] = await w.rows()
    w.lost.add('line')
    await w.app('undo', id=row['id'])
    await w.crash()
    w.lost.discard('line')
    await w.start()
    await w.until(lambda: w.h.pool.fetchval('SELECT undone_at FROM pc_requests WHERE id=$1', row['id']), 'the undo arrives')
    assert 'The owner undid it at' in (await w.reply(Model('Fine.')))[0] and w.file('list.txt') is None


@pytest.mark.parametrize('cut', ['server restart', 'lost model', 'stop'])
async def test_a_cut_reply_leaves_the_exact_record_with_results_that_come_later(world, monkeypatch, cut):
    w = world

    async def lost():
        raise ConnectionError('the model is gone')

    async def thinks():
        await asyncio.sleep(60)
    steps = [run('echo sale 17 >> sales.txt; echo booked')]
    steps += [lost] if cut == 'lost model' else [run('sleep 1.5; echo sale 18 >> sales.txt; echo booked too'), thinks]
    task = await w.reply(Model(*steps), 'Book the two sales.', wait=False)
    if cut == 'lost model':
        await asyncio.wait_for(asyncio.gather(task, return_exceptions=True), 15)
        await w.saved('', 'model_unreachable')
    else:
        await w.until(lambda: w.h.pool.fetchval("SELECT count(*) FROM pc_requests WHERE state='running' AND args::text LIKE '%sale 18%'"), 'the second step runs')
        if cut == 'stop':
            await w.app('stop', chat=w.h.followed)
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            await w.saved('', 'user')
        else:
            await w.restart_server(monkeypatch)
            await w.until(lambda: asyncio.sleep(0, 'sale 18' in (w.file('sales.txt') or '')), 'the command goes on by itself')
        await asyncio.sleep(1)
    seen = (await w.reply(Model('The first sale is booked already.'), 'Book the two sales.'))[0]
    assert "The PC's own record of its steps" in seen
    assert 'sale 17' in seen and 'exit code 0, its output ends "booked"' in seen
    if cut == 'stop':
        assert 'The owner stopped your reply' in seen and 'sale 18' in seen and 'the owner stopped it after' in seen
        assert w.file('sales.txt') == 'sale 17\n'
    else:
        assert 'the owner did not stop it' in seen and 'The owner stopped' not in seen
    if cut == 'server restart':
        assert w.file('sales.txt') == 'sale 17\nsale 18\n' and 'its output ends "booked too"' in seen
    # Told once; the reply after that is not bothered with it.
    assert "The PC's own record" not in (await w.reply(Model('Hello.')))[0]


async def test_a_result_whose_receipt_was_lost_still_arrives(world):
    w = world
    w.lost.add('pc.receipt')
    task = await w.reply(Model(run('echo made > made.txt; echo the answer is 42')), wait=False)
    await w.until(lambda: asyncio.sleep(0, w.file('made.txt')), 'the command ran')
    await asyncio.sleep(.3)
    w.lost.discard('pc.receipt')
    await asyncio.wait_for(task, 20)
    assert 'the answer is 42' in w.model.seen[-1]


async def test_a_step_that_could_not_start_does_not_hang(world):
    w = world
    w.lost.add('pc.claim')
    task = await w.reply(Model(run('echo made > made.txt')), wait=False)
    await w.until(lambda: asyncio.sleep(0, any((w.home / 'app-data' / 'pc-receipts').glob('*.json'))), 'the app tried')
    await asyncio.sleep(.2)
    w.lost.discard('pc.claim')
    await asyncio.wait_for(task, 15)
    assert 'nothing ran on this PC' in w.model.seen[-1] and w.file('made.txt') is None


async def test_after_a_crash_of_the_app_its_programs_are_ended_and_the_result_is_said(world):
    w = world
    task = await w.reply(Model(run('setsid -f bash -c \'echo $$ > away.pid; exec sleep 300\' > /dev/null 2>&1 < /dev/null; echo $$ > here.pid; sleep 300')), wait=False)
    await w.running()
    pids = [int(await w.until(lambda name=name: asyncio.sleep(0, w.file(name)), name)) for name in ('away.pid', 'here.pid')]
    await w.crash()

    def alive(pid):
        try:
            return ') Z ' not in Path(f'/proc/{pid}/stat').read_text()
        except OSError:
            return False
    assert alive(pids[0])
    await w.start()
    await w.ready()
    await w.until(lambda: asyncio.sleep(0, not any(map(alive, pids))), 'the programs end', 5)
    await asyncio.wait_for(task, 10)
    assert (await w.app('view'))['link']['left_running'] == []
    await w.until(lambda: w.h.pool.fetchval('SELECT receipt FROM pc_requests'), 'the result arrives')
    seen = (await w.reply(Model('It was cut.')))[0]
    assert 'closed in the middle of this step' in seen


async def test_a_damaged_step_harms_only_itself(world):
    w = world

    async def ask(args):
        context = {'authority': w.h.portal.as_dict(), 'face_id': 'assistant', 'conversation_id': w.h.followed, 'began': time.time()}
        return await w.h.service.request(context, 'pc.read', args, None, None)
    row = asyncio.create_task(ask({'path': 'a.txt'}))
    w.replies.append(row)
    (w.tree / 'a.txt').write_text('fine\n')
    assert (await asyncio.wait_for(row, 10))['status'] == 'done'
    w.lost.add('line')
    bad = asyncio.create_task(ask({'path': 'a.txt'}))
    w.replies.append(bad)
    await w.until(lambda: w.h.pool.fetchval("UPDATE pc_requests SET args_sha256=repeat('0',64) WHERE state='pending' RETURNING id"), 'the bad step waits')
    good = asyncio.create_task(ask({'path': 'a.txt', 'limit': 5}))
    w.replies.append(good)
    await asyncio.sleep(.3)
    w.lost.discard('line')
    assert (await asyncio.wait_for(good, 10))['status'] == 'done'
    said = await asyncio.wait_for(bad, 10)
    assert said['status'] == 'failed' and 'Nothing ran' in said['detail']


async def cards(w):
    return (await w.app('view'))['requests']


async def test_an_edit_that_cannot_apply_goes_back_to_the_agent_and_a_new_file_shows_its_text(world):
    w = world
    await w.set('mode', mode='ask')
    (w.tree / 'a.txt').write_text('one\n')
    seen = await w.reply(Model(tool('pc_edit', path='a.txt', old='not there', new='x')))
    assert 'not' in seen[-1] and '"status": "failed"' in seen[-1]
    task = await w.reply(Model(tool('pc_write', path='new.txt', content='hello\n')), wait=False)
    [card] = await w.until(lambda: cards(w), 'the card')
    assert card['file'] == {'kind': 'new', 'bytes': 6, 'text': 'hello\n', 'cut': False} and not card.get('preview')
    await w.app('decide', id=card['request']['id'], decision='allow_once')
    await asyncio.wait_for(task, 10)
    assert w.file('new.txt') == 'hello\n'


async def test_the_window_gets_every_time_in_bobs_clock(world):
    """Messages carry the server's time, so a PC with a wrong clock must not put a step under another answer."""
    w = world
    w.ahead = -5  # behind: a signature from the future is refused, and only the reported clock is moved here

    async def link():
        return (await w.app('view'))['link']
    async def heard():
        return (await link())['clock_ms'] < -4_500
    await w.reply(Model(run('echo one')))
    await w.until(heard, 'the app knows the clock')
    before = (time.time() - 5) * 1000
    task = await w.reply(Model(run('sleep 1.2')), wait=False)
    await w.running()
    [step] = await w.until(lambda: running(w), 'the step runs in the app')
    await asyncio.wait_for(task, 10)
    assert before - 500 < step['started'] * 1000 < before + 4000
    last = max((await w.app('view'))['outcomes'].values(), key=lambda row: row['time_ms'])
    assert before - 500 < last['time_ms'] - last['elapsed_ms'] < before + 4000 and last['status'] == 'done'


async def running(w):
    return [row for row in (await w.app('view'))['running'] if row['started']]


async def test_settings_and_chat_name_the_same_left_over_programs(world):
    assert (await world.app('settings'))['left_running'] == (await world.app('view'))['link']['left_running'] == []


async def test_a_step_cut_by_a_crash_stays_under_the_message_that_started_it(world):
    w = world
    await asyncio.sleep(1.6 - time.time() % 1)  # the message comes in the middle of a second
    asked = time.time() * 1000
    await w.reply(Model(run('sleep 40')), wait=False)
    row = await w.running()
    await w.until(lambda: running(w), 'the step runs in the app')
    await w.crash()
    await w.start()
    await w.ready()

    async def known():
        return (await w.app('view'))['outcomes'].get(row['id'])
    cut = await w.until(known, 'the app remembers the step')
    assert cut['status'] == 'unknown' and cut['time_ms'] - (cut.get('elapsed_ms') or 0) >= asked
