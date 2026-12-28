"""A fault in the wake machinery must never cost the owner an ordinary turn (WK3 review)."""
import asyncio
import os
import sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import time
from uuid import uuid4

import pytest

import auth
from core.execution.wake_store import TimerSpec, WakeScope
from core.execution.api import lane_id
from test_wake_turns_postgres import (  # noqa: F401  (fixtures)
    core, db, gateway, receive, rows, seed_event, send, socket,
)

pytestmark = pytest.mark.asyncio


async def test_wake_claim_fault_leaves_owner_chat_working(db, core):
    """A fault while claiming a wake (a bad row, a bug) must not cancel or block owner turns."""
    pool, scope = db
    hold = core.holds["long owner turn"] = asyncio.Event()
    async with gateway(pool) as (client, worker):
        original = worker.store.claim_ready

        async def poisoned(conn, lane, **kwargs):
            if kwargs.get("autonomous", True):
                raise RuntimeError("poisoned wake row")
            return await original(conn, lane, **kwargs)

        worker.store.claim_ready = poisoned
        async with await socket(client) as ws:
            await send(ws, scope, "long owner turn")
            await core.next()
            await asyncio.sleep(3.5)          # three polls of the worker
            hold.set()
            frame = await receive(ws, "message_complete")
            assert frame["type"] == "message_complete"
            await send(ws, scope, "second owner turn")
            await receive(ws, "message_complete")
    assert [(r[0], r[1]) for r in await rows(pool, scope)][1] == ("assistant", "A reply.")


async def test_one_failed_heartbeat_does_not_kill_the_owner_turn(db, core):
    pool, scope = db
    hold = core.holds["heartbeat turn"] = asyncio.Event()
    async with gateway(pool) as (client, worker):
        original, failed = worker.store.heartbeat, []

        async def flaky(*args, **kwargs):
            if not failed:
                failed.append(1)
                raise ConnectionResetError("one dropped pooled connection")
            return await original(*args, **kwargs)

        worker.store.heartbeat = flaky
        async with await socket(client) as ws:
            await send(ws, scope, "heartbeat turn")
            await core.next()
            await asyncio.sleep(2.5)
            hold.set()
            await receive(ws, "message_complete")
    assert [(r[0], r[1]) for r in await rows(pool, scope)][1] == ("assistant", "A reply.")


async def test_due_scan_fault_leaves_owner_turn_in_flight_untouched(db, core):
    pool, scope = db
    hold = core.holds["Owner during scan fault"] = asyncio.Event()
    faulted = asyncio.Event()
    async with gateway(pool) as (client, worker):
        async def poisoned(*_args, **_kwargs):
            faulted.set()
            raise RuntimeError("injected due scan fault")

        worker.store.scan_due = poisoned
        async with await socket(client) as ws:
            await send(ws, scope, "Owner during scan fault")
            await core.next()
            async with worker.transaction() as conn:
                await worker.store.create_timer(
                    conn, scope, request_key="fault", creator_ref="test", spec=TimerSpec("Check.", after_seconds=5),
                )
                await conn.execute(
                    """UPDATE conversation_wake_timers SET first_due_at=clock_timestamp()-interval '1 minute',
                       next_due_at=clock_timestamp()-interval '1 minute'""",
                )
            worker.changed.set()
            await asyncio.wait_for(faulted.wait(), 5)
            hold.set()
            await receive(ws, "message_complete")
        assert [(r[0], r[1]) for r in await rows(pool, scope)] == [
            ("user", "Owner during scan fault"), ("assistant", "A reply."),
        ]


async def test_user_who_is_not_the_mapped_owner_can_chat(db, core):
    pool, _ = db
    conversation = await pool.fetchval("INSERT INTO conversations(user_id) VALUES ('guest') RETURNING id")
    scope = WakeScope(lane_id(), "guest", conversation, 0)
    async with gateway(pool) as (client, _):
        async with await socket(client, token=auth.create_access_token("guest")) as ws:
            await send(ws, scope, "hello from guest")
            await receive(ws, "message_complete")
    assert [r[0] for r in await rows(pool, scope)] == ["user", "assistant"]


async def test_stop_and_disconnect_release_the_lease(db, core):
    pool, scope = db
    core.holds["stop me"] = asyncio.Event()
    core.holds["drop me"] = asyncio.Event()
    async with gateway(pool) as (client, _):
        async with await socket(client) as ws:
            await send(ws, scope, "stop me")
            await core.next()
            await ws.send_json({"type": "stop_generation", "conversation_id": str(scope.conversation_id)})
            await receive(ws, "generation_stopped")
            async with asyncio.timeout(5):
                while await pool.fetchval("SELECT active_request_id FROM conversation_wake_state") is not None:
                    await asyncio.sleep(0.05)
            await send(ws, scope, "drop me")
            await core.next()
        await asyncio.sleep(0.1)
        assert await pool.fetchval("SELECT active_request_id FROM conversation_wake_state") is not None
        core.holds["drop me"].set()
        async with asyncio.timeout(5):
            while await pool.fetchval("SELECT active_request_id FROM conversation_wake_state") is not None:
                await asyncio.sleep(0.05)
        assert (await rows(pool, scope))[-1][:2] == ("assistant", "A reply.")
        async with await socket(client) as ws:
            started = time.monotonic()
            await send(ws, scope, "after both")
            await receive(ws, "message_complete")
            assert time.monotonic() - started < 3


async def test_lease_left_by_a_dead_gateway_is_recovered_for_the_owner(db, core):
    pool, scope = db
    async with gateway(pool) as (client, _):
        async with await socket(client) as ws:
            await send(ws, scope, "make the state row")
            await receive(ws, "message_complete")
            await pool.execute(
                """UPDATE conversation_wake_state SET active_request_id=$1, session_fence=$2,
                   gateway_id=$3, heartbeat_at=clock_timestamp()-interval '1 hour'""", uuid4(), uuid4(), uuid4())
            started = time.monotonic()
            await send(ws, scope, "after a crash")
            await receive(ws, "message_complete")
            assert time.monotonic() - started < 4


async def test_send_behind_a_lease_another_live_gateway_holds_ends_with_an_error(db, core, monkeypatch):
    """Not possible with one gateway; the send must still end, never wait without a word."""
    import conversation_turns
    monkeypatch.setattr(conversation_turns, "ADMISSION_WAIT_SECONDS", 2)
    pool, scope = db
    async with gateway(pool) as (client, _):
        async with await socket(client) as ws:
            await send(ws, scope, "make the state row")
            await receive(ws, "message_complete")
            other = uuid4()
            async with pool.acquire() as holder:
                await holder.execute(
                    "SELECT pg_advisory_lock(hashtextextended($1, 0))", "turn-gateway:" + str(other))
                try:
                    await pool.execute(
                        """UPDATE conversation_wake_state SET active_request_id=$1, session_fence=$2,
                           gateway_id=$3, heartbeat_at=clock_timestamp()""", uuid4(), uuid4(), other)
                    await send(ws, scope, "stuck behind another gateway")
                    frame = await ws.receive_json(timeout=8)
                    assert (frame["type"], frame["code"]) == ("error", "turn_storage_unavailable")
                finally:
                    await holder.execute(
                        "SELECT pg_advisory_unlock(hashtextextended($1, 0))", "turn-gateway:" + str(other))


async def test_subscriber_that_stops_reading_is_dropped_and_the_wake_reply_is_saved(db, core):
    """A hung app window may cost a wake turn one second, never one second per frame."""
    pool, scope = db
    async with gateway(pool) as (client, worker):
        async with await socket(client) as ws:
            await send(ws, scope, "open the conversation")
            await receive(ws, "message_complete")
            await ws.send_json({"type": "follow", "chats": [str(scope.conversation_id)]})
            await receive(ws, "following")
            registered = tuple(worker.app_sockets["owner"])
            assert len(registered) == 1

            async def never(_event):
                await asyncio.Event().wait()

            registered[0].send_json = never
            started = time.monotonic()
            await seed_event(pool, scope)
            async with asyncio.timeout(8):
                while await pool.fetchval(
                        "SELECT count(*) FROM conversation_wake_turns WHERE outcome='replied'") != 1:
                    await asyncio.sleep(0.05)
            assert registered[0].closed
            assert registered[0] not in worker.app_sockets.get("owner", set())
            print("WAKE_WITH_HUNG_SUBSCRIBER_SECONDS", round(time.monotonic() - started, 2))
    assert [(r[0], r[1]) for r in await rows(pool, scope)][-1] == ("assistant", "A reply.")
