"""Many services start together on one database. No start may clash, and a half start heals and says so."""
import asyncio
from concurrent.futures import Future
import hashlib
from types import SimpleNamespace
from unittest.mock import AsyncMock

from aiohttp.test_utils import TestClient, TestServer
import asyncpg
import pytest
import pytest_asyncio

from api.server import build_app
from core import db
from core.execution import api, chat_records, policy
from core.execution.job_store import JobStore
from core.execution.models import Authority
from core.execution.store import Store
from core.worker import client
from test_wake_postgres import ROOT, schema


JOURNAL = 'CREATE TABLE bob_runtime_migrations(filename text PRIMARY KEY,sha256 text NOT NULL)'


@pytest_asyncio.fixture
async def pool():
    """A database as the installer leaves it: every file ran and is in the journal."""
    async with schema() as pool:
        async with pool.acquire() as conn:
            files = sorted((ROOT / 'migrations').glob('*.sql'))
            for path in files:
                await conn.execute(path.read_text(encoding='utf-8'))
            await conn.execute(JOURNAL)
            await conn.executemany('INSERT INTO bob_runtime_migrations VALUES($1,$2)', [
                (path.relative_to(ROOT).as_posix(), hashlib.sha256(path.read_bytes()).hexdigest())
                for path in (ROOT / 'init.sql', *files)])
        yield pool


@pytest.fixture
def start(pool, monkeypatch):
    monkeypatch.setattr(db, '_pg_pool', None)
    monkeypatch.setattr(db.asyncpg, 'create_pool', AsyncMock(return_value=pool))
    return {'init.sql': db.init_postgres, 'storage': Store(pool, 'lane').initialize, 'worker queue': JobStore(pool, 'lane').initialize}


async def test_a_start_does_not_deadlock_with_a_gateway_at_work(pool, start):
    async with pool.acquire() as gateway:
        async with gateway.transaction():
            await gateway.execute('SELECT FROM builder_modes')
            starting = asyncio.create_task(start['storage']())
            await asyncio.wait([starting], timeout=.5)  # Before the repair it now holds agent_runs and waits for builder_modes.
            await gateway.execute('SELECT FROM agent_runs')
        await asyncio.wait_for(starting, 5)


@pytest.mark.parametrize('step', ['init.sql', 'storage', 'worker queue'])
async def test_nothing_new_means_no_table_locks(pool, start, step):
    async with pool.acquire() as conn, conn.transaction():
        for row in await conn.fetch('SELECT quote_ident(tablename) AS name FROM pg_tables WHERE schemaname=current_schema()'):
            await conn.execute('LOCK TABLE ' + row['name'] + ' IN ACCESS SHARE MODE')
        await asyncio.wait_for(start[step](), 5)


@pytest.mark.parametrize('change', [
    "DELETE FROM bob_runtime_migrations WHERE filename='migrations/2026-12-29_pc_steps.sql'",
    "UPDATE bob_runtime_migrations SET sha256='old' WHERE filename='migrations/2026-12-29_pc_steps.sql'",
    'DROP TABLE bob_runtime_migrations'])
async def test_what_the_journal_does_not_name_still_runs(pool, start, change):
    async with pool.acquire() as conn:
        await conn.execute(change)
        await conn.execute('ALTER TABLE pc_requests DROP COLUMN told')
        await start['storage']()
        assert await conn.fetchval("""SELECT count(*) FROM information_schema.columns WHERE table_schema=current_schema()
                                      AND table_name='pc_requests' AND column_name='told'""") == 1


@pytest_asyncio.fixture
async def core(pool, monkeypatch):
    """The real opening of a core, with a health answer over HTTP."""
    monkeypatch.setattr(api, 'PAUSE', .05, raising=False)
    monkeypatch.setattr(chat_records, 'POOL', None)
    monkeypatch.setattr(policy, 'POOL', None)
    monkeypatch.setattr('core.worker.mode', lambda: 'legacy')
    app = build_app(faces=object(), router=object(), graph=object(), pg_pool=pool)

    async def begin(app):
        await api.initialize(app, pool, None)
    app.on_startup.append(begin)
    app.on_cleanup.append(api.cleanup)
    async with TestClient(TestServer(app)) as http:
        async def health():
            async with http.get('/health') as response:
                assert response.status == 200
                return await response.json()

        async def well():
            async with asyncio.timeout(5):
                while await health() != {'status': 'ok'}:
                    await asyncio.sleep(.02)
        yield SimpleNamespace(app=app, health=health, well=well)


def failing(monkeypatch, target, name, gate):
    """The real thing, but it hits a deadlock until the gate opens."""
    real = getattr(target, name)

    async def flaky(*args, **kwargs):
        if not gate.is_set():
            raise asyncpg.DeadlockDetectedError('deadlock detected')
        return await real(*args, **kwargs)
    monkeypatch.setattr(target, name, flaky)


@pytest.fixture
def clash(monkeypatch):
    gate = asyncio.Event()
    failing(monkeypatch, Store, 'initialize', gate)
    return gate


async def test_a_failed_start_says_so_and_heals_by_itself(clash, core, pool):
    assert await core.health() == {'status': 'starting', 'ready': False, 'waiting_for': ['storage']}
    assert chat_records.POOL is None and core.app[api.SERVICE_KEY].enabled is False
    await asyncio.sleep(.2)
    assert (await core.health())['ready'] is False
    clash.set()
    await core.well()
    assert chat_records.POOL is pool and policy.POOL is pool and core.app[api.SERVICE_KEY].enabled is True
    names = [task.get_name() for task in core.app[api.STARTUP_KEY].tasks]
    assert names.count('parked-waits-sweep') == 1


async def test_a_good_start_answers_as_always(core):
    assert await core.health() == {'status': 'ok'}


@pytest.mark.parametrize('works_after', [3, 63, 100])
async def test_the_next_try_comes_long_before_an_update_gives_up(monkeypatch, works_after):
    """The update engine goes back to the old version after 120 s."""
    clock = 0

    async def sleep(seconds):
        nonlocal clock
        clock += seconds

    async def storage():
        if clock < works_after:
            raise asyncpg.DeadlockDetectedError('deadlock detected')
    monkeypatch.setattr(asyncio, 'sleep', sleep)
    startup = api.Startup(storage=storage)
    await startup.keep_opening()
    assert not startup.waiting and clock <= works_after + 15


async def test_the_builder_waits_for_the_storage(clash, core, monkeypatch):
    # Opening marks a cut-off "go back" as cut off, so none may begin before.
    monkeypatch.setattr('core.permissions.verify_execution_vouch', lambda *_: True)
    monkeypatch.setattr('core.execution.owner.owner_mapping', lambda _: True)
    monkeypatch.setattr('core.execution.owner.check_epoch', AsyncMock())
    monkeypatch.setattr('core.config.config.BOBCLAW_SECRET', 'clash-test-only')
    ran = AsyncMock(return_value={})
    monkeypatch.setattr('core.builder.service.Builder.command', ran)

    async def ask():
        auth = Authority(api.lane_id(), 'owner', 'owner', {}, 'human', policy_epoch=api.policy_epoch('clash-test-only'))
        return await api.command(SimpleNamespace(app=core.app, match_info={'operation': 'builder.mode.get'}, json=AsyncMock(
            return_value={'envelope': {'operation': 'builder.mode.get', 'authority': auth.as_dict(), 'args': {}}, 'vouch': 'x'})))
    answer = await ask()
    assert answer.status == 503 and b'execution_storage_unavailable' in answer.body and not ran.await_count
    clash.set()
    await core.well()
    assert (await ask()).status == 200 and ran.await_count == 1


class Bridge:
    """A worker queue whose storage opens only while `works`."""
    works, made = False, 0

    def __init__(self, *_):
        type(self).made += 1
        self.ready = Future()
        if self.works:
            self.ready.set_result(True)
        else:
            self.ready.set_exception(client.WorkerUnavailable('worker queue storage unavailable'))

    def close(self):
        pass


@pytest.fixture
def queue(monkeypatch):
    class Queue(Bridge):
        pass
    monkeypatch.setattr('core.execution.worker_queue.QueueBridge', Queue)
    monkeypatch.setattr(client, 'configuration', lambda: {'lane_id': 'lane'})
    monkeypatch.setattr(client, '_bridges', {})
    return Queue


def test_a_failed_worker_queue_is_opened_anew(queue):
    client.queue_bridge()
    queue.works = True
    good = client.queue_bridge()
    assert good.ready.result() and client.queue_bridge() is good and queue.made == 2


async def test_a_core_without_its_worker_queue_says_so_and_heals(queue, pool, monkeypatch):
    startup = api.Startup(**{'worker queue': api.open_queue})
    assert await startup.open() is False
    assert api.not_open({api.STARTUP_KEY: startup}) == ['worker queue']
    queue.works = True
    monkeypatch.setattr(api, 'PAUSE', .01)
    await asyncio.wait_for(startup.keep_opening(), 5)
    assert api.not_open({api.STARTUP_KEY: startup}) == []
