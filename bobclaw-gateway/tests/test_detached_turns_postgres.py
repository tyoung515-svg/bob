"""Owner reply lifetime across app connections, with a real gateway and disposable Postgres."""
import asyncio
import time
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

import auth
import conversation_turns
import db as gateway_db
from config import config
from core import credential_state
from core.execution import chat_records, owner, wake_context
from core.execution.models import ExecutionError
from core.tools import ask
from routers import chat
from tests.test_day_one_broker_sync import BACKEND, load_broker
from tests.test_wake_turns_postgres import (  # noqa: F401
    core, db, gateway, receive, rows, seed_event, send, socket, token_for,
)

pytestmark = pytest.mark.asyncio


async def released(pool):
    async with asyncio.timeout(4):
        while await pool.fetchval("SELECT active_request_id FROM conversation_wake_state") is not None:
            await asyncio.sleep(.02)


def small_budget(monkeypatch):
    policy = conversation_turns.value
    monkeypatch.setattr(conversation_turns, "value", lambda key: .4 if key == "portal.chat_active" else policy(key))


def new_broker(client, monkeypatch, tmp_path):
    monkeypatch.setenv("BOB_PORTAL_STATE_DIR", str(tmp_path))
    module = load_broker(BACKEND / "portal-broker/portal-broker.py", monkeypatch)
    transport = module.LiveTransport(str(client.make_url("/")), auth.create_portal_token("owner", {}))
    return module.Broker(transport, {"sub": "owner", "token_type": "portal"}, None)


@pytest.mark.parametrize("portal", [True, False])
async def test_disconnect_retry_and_running_history(db, core, portal, monkeypatch, tmp_path):
    pool, scope = db
    cid = str(scope.conversation_id)
    core.before_hold["first"] = [{"type": "chunk", "content": "Start. "}]
    hold = core.holds["first"] = asyncio.Event()
    async with gateway(pool) as (client, runtime):
        broker = new_broker(client, monkeypatch, tmp_path)

        async def read(running):
            listing = await asyncio.to_thread(broker.op_conversations_list, {})
            detail = await asyncio.to_thread(broker.op_conversations_get, {"id": cid})
            assert listing["items"][0]["running"] is detail["conversation"]["running"] is running
            return detail["conversation"]["updated_at"]

        token = auth.create_portal_token("owner", {}) if portal else token_for(False)
        async with await socket(client, token=token) as ws:
            await send(ws, scope, "first", request_id="same")
            await receive(ws, "chunk")
        before = await read(True)
        async with await socket(client, token=token) as ws:
            await send(ws, scope, "first", request_id="same")
            assert (await receive(ws, "turn_state"))["running"] is True
            hold.set()
            await released(pool)
            assert await read(False) > before
            await send(ws, scope, "first", request_id="same")
            finished = await receive(ws, "message_complete")
            assert finished["running"] is False
            assert finished["message_id"] == str(await pool.fetchval("SELECT id FROM messages WHERE role='assistant'"))
        assert not runtime.observers
        assert len(core.calls) == 1
        assert [row[:2] for row in await rows(pool, scope)] == [("user", "first"), ("assistant", "Start. A reply.")]
        broker.shutdown()


async def test_retry_after_core_restarting_reuses_question(db, core, monkeypatch, unused_tcp_port):
    pool, scope = db
    async with gateway(pool) as (client, _):
        async with await socket(client) as ws:
            with monkeypatch.context() as temporarily:
                temporarily.setattr(config, "CORE_URL", f"http://127.0.0.1:{unused_tcp_port}")
                await send(ws, scope, "retry", request_id="same")
                assert (await receive(ws, "error"))["code"] == "core_restarting"
                await released(pool)
            original = await pool.fetchval("SELECT id FROM messages WHERE role='user'")
            await send(ws, scope, "retry", request_id="same")
            assert (await receive(ws, "message_complete"))["request_id"] == "same"
            assert len(core.calls) == 1
            assert core.calls[0]["history"] == []
            assert await pool.fetchval("SELECT id FROM messages WHERE role='user'") == original
            assert [row[:2] for row in await rows(pool, scope)] == [("user", "retry"), ("assistant", "A reply.")]


async def test_stalled_socket_is_skipped_after_one_timeout(db, core, monkeypatch):
    pool, scope = db
    core.before_reply["slow"] = [{"type": "chunk", "content": "Start. "}]
    monkeypatch.setattr(chat, "OWNER_SEND_TIMEOUT", .05)

    async def block(event):
        await asyncio.Event().wait()

    async with gateway(pool) as (client, _):
        async with await socket(client) as ws:
            stalled = AsyncMock(side_effect=block)
            monkeypatch.setattr(auth.CredentialWebSocketResponse, "send_json", stalled)
            await send(ws, scope, "slow")
            await core.next()
            await released(pool)
            assert (await rows(pool, scope))[-1][:2] == ("assistant", "Start. A reply.")
            stalled.assert_awaited_once()


async def test_dead_gateway_lease_does_not_report_running(db, monkeypatch):
    pool, scope = db
    async with gateway(pool) as (client, runtime):
        # Leave the abandoned row in place across both reads.
        monkeypatch.setattr(runtime, "_recover", AsyncMock())
        async with runtime.transaction() as conn:
            await runtime.store.acquire_owner_turn(conn, scope, uuid4(), uuid4())
        headers = {"Authorization": "Bearer " + token_for(False)}
        listing = await client.get("/conversations", headers=headers)
        detail = await client.get(f"/conversations/{scope.conversation_id}", headers=headers)
        assert (await listing.json())["items"][0]["running"] is False
        assert (await detail.json())["running"] is False
        assert await pool.fetchval("SELECT active_request_id FROM conversation_wake_state")


async def test_new_message_supersedes_but_retry_of_previous_does_not(db, core):
    pool, scope = db
    core.holds["first"] = asyncio.Event()
    hold = core.holds["last"] = asyncio.Event()
    async with gateway(pool) as (client, _):
        async with await socket(client) as ws:
            await send(ws, scope, "first", request_id="one")
            await core.next()
        async with await socket(client) as ws:
            await send(ws, scope, "second", request_id="two")
            assert await asyncio.wait_for(core.cancellations.get(), 2) == "first"
            await receive(ws, "message_complete")
            await send(ws, scope, "last", request_id="three")
            await core.next()
            await core.next()
            await send(ws, scope, "second", request_id="two")
            assert (await receive(ws, "message_complete"))["request_id"] == "two"
            hold.set()
            assert (await receive(ws, "message_complete"))["request_id"] == "three"
        assert len(core.calls) == 3


async def test_superseded_partial_saved_before_next_question(db, core):
    pool, scope = db
    core.before_hold["first"] = [{"type": "chunk", "content": "Half an answer"}]
    core.holds["first"] = asyncio.Event()
    async with gateway(pool) as (client, _):
        async with await socket(client) as ws:
            await send(ws, scope, "first", request_id="one")
            await receive(ws, "chunk")
        async with await socket(client) as ws:
            await send(ws, scope, "second", request_id="two")
            await receive(ws, "message_complete")
        transcript = await rows(pool, scope)
        assert [row[:2] for row in transcript] == [
            ("user", "first"), ("assistant", "Half an answer"), ("user", "second"), ("assistant", "A reply."),
        ]
        assert transcript[1][2]["stopped_reason"] == "superseded"
        assert transcript[1][2]["request_id"] == "one"


async def test_queue_retry_is_not_a_second_send(db, core):
    pool, scope = db
    await seed_event(pool, scope)
    hold = core.holds[wake_context.WAKE_TASK] = asyncio.Event()
    async with gateway(pool) as (client, _):
        await core.next()
        for _ in range(2):
            async with await socket(client) as ws:
                await send(ws, scope, "queued once", request_id="same")
                await receive(ws, "queued")
        assert await pool.fetchval("SELECT count(*) FROM conversation_owner_turn_queue") == 1
        hold.set()
        await core.next()
        await released(pool)
        assert len(core.calls) == 2


async def test_stop_from_replacement_broker_without_job(db, core, monkeypatch, tmp_path):
    pool, scope = db
    core.holds["stop"] = asyncio.Event()
    core.before_hold["stop"] = [{"type": "chunk", "content": "Partial"}]
    async with gateway(pool) as (client, _):
        async with await socket(client) as ws:
            await send(ws, scope, "stop")
            await receive(ws, "chunk")
        broker = new_broker(client, monkeypatch, tmp_path)
        args = {"conversation_id": str(scope.conversation_id)}
        assert await asyncio.to_thread(broker.op_chat_stop, args) == {"stopped": True, "code": "stopped"}
        assert await asyncio.wait_for(core.cancellations.get(), 2) == "stop"
        await released(pool)
        reply = (await rows(pool, scope))[-1]
        assert reply[:2] == ("assistant", "Partial")
        assert reply[2]["stopped_reason"] == "user"
        assert await asyncio.to_thread(broker.op_chat_stop, args) == {"stopped": False, "code": "no_active_generation"}
        broker.shutdown()


@pytest.mark.parametrize("silent", [True, False])
async def test_active_deadline_cancels_core_and_saves_text(db, core, monkeypatch, silent):
    pool, scope = db
    small_budget(monkeypatch)
    core.holds["stall"] = asyncio.Event()
    if not silent:
        core.before_hold["stall"] = [{"type": "chunk", "content": "Partial"}]
    async with gateway(pool) as (client, _):
        async with await socket(client) as ws:
            await send(ws, scope, "stall")
            await core.next()
            if silent:
                await ws.close()
            else:
                assert (await receive(ws, "error"))["code"] == "stream_deadline"
            assert await asyncio.wait_for(core.cancellations.get(), 2) == "stall"
            await released(pool)
            user, reply = await rows(pool, scope)
            assert reply[:2] == ("assistant", 'I ran out of time for one reply before finishing. Reply "continue" to carry on.' if silent else "Partial")
            assert reply[2]["failure"]["partial"] == (not silent)
            assert reply[2]["failure"]["action"] == "continue" and reply[2]["failure"]["code"] == "time_limit"
            assert reply[2]["stopped_reason"] == "stream_deadline"


async def test_question_answer_after_disconnect_pauses_active_time(db, core, monkeypatch):
    pool, scope = db
    small_budget(monkeypatch)
    monkeypatch.setattr(chat_records, "POOL", pool)
    qid = uuid4().hex
    future = asyncio.get_running_loop().create_future()
    monkeypatch.setitem(ask._PENDING, qid, future)
    hold = core.holds["ask"] = asyncio.Event()
    future.add_done_callback(lambda _: hold.set())
    core.before_hold["ask"] = [{"type": "question", "question": "Which?", "question_id": qid}]
    core.before_reply["ask"] = [{"type": "tool_activity", "tool": "ask_operator", "phase": "result"}]
    async with gateway(pool) as (client, _):
        async with await socket(client) as ws:
            await send(ws, scope, "ask")
            question = await receive(ws, "question")
            await chat_records.question(qid, "owner", str(scope.conversation_id), "Which?", [], time.time() + 10)
        await asyncio.sleep(.6)
        async with await socket(client):
            answer = await client.post(f"/chat/questions/{question['question_id']}/answer",
                                       headers={"Authorization": "Bearer " + token_for(False)}, json={"answer": "B"})
            assert (await answer.json())["delivered_to_turn"]
            await released(pool)
        assert future.result() == "B"
        assert (await rows(pool, scope))[-1][:2] == ("assistant", "A reply.")


async def test_approval_wait_pauses_then_resumes_deadline(db, core, monkeypatch):
    pool, scope = db
    small_budget(monkeypatch)
    approved = asyncio.Event()
    core.holds["approve"] = asyncio.Event()
    core.before_hold["approve"] = [
        {"type": "builder_wait", "waiting": True, "expires_at": time.time() + 10},
        approved,
        {"type": "builder_wait", "waiting": False},
    ]
    async with gateway(pool) as (client, _):
        async with await socket(client) as ws:
            await send(ws, scope, "approve")
            await receive(ws, "builder_wait")
        await asyncio.sleep(.6)
        assert await pool.fetchval("SELECT active_request_id FROM conversation_wake_state")
        approved.set()
        assert await asyncio.wait_for(core.cancellations.get(), 2) == "approve"
        await released(pool)
        assert (await rows(pool, scope))[-1][2]["stopped_reason"] == "stream_deadline"


async def test_heartbeat_requires_consecutive_read_failures(db, monkeypatch):
    pool, scope = db
    runtime = conversation_turns.TurnRuntime(pool)
    failure = ExecutionError("owner_state_unavailable", 503)
    reads = AsyncMock(side_effect=[failure, scope.credential_epoch, failure, failure])
    renew = AsyncMock(return_value=False)
    monkeypatch.setattr(runtime, "epoch", reads)
    monkeypatch.setattr(runtime.store, "heartbeat", renew)
    monkeypatch.setattr(credential_state, "enabled", lambda: False)
    producer = asyncio.create_task(asyncio.Event().wait())
    turn = conversation_turns.TurnAdmission(runtime, scope, {"active_request_id": uuid4(), "session_fence": uuid4()})
    turn.budget = conversation_turns.ActiveBudget(producer)
    try:
        await asyncio.wait_for(runtime._heartbeat(turn, producer, {}), 6)
        assert producer.cancelling()
        assert reads.await_count == 4
        assert renew.await_count == 3
    finally:
        turn.budget.timer.cancel()
        producer.cancel()
        await asyncio.gather(producer, return_exceptions=True)


async def test_owner_logout_keeps_reply_running(db, core, monkeypatch, tmp_path):
    import owner_sessions
    pool, scope = db
    hold = core.holds["private"] = asyncio.Event()
    core.before_hold["private"] = [{"type": "chunk", "content": "Start. "}]
    monkeypatch.setenv("GATEWAY_SQLITE_PATH", str(tmp_path / "gateway.db"))
    await gateway_db.init_db()
    monkeypatch.setattr(owner_sessions, "authenticate", AsyncMock(return_value={"sub": "owner", "jti": "fixture"}))
    async with gateway(pool) as (client, _):
        async with await socket(client, token=auth.create_portal_token("owner", {})) as ws:
            await send(ws, scope, "private")
            await receive(ws, "chunk")
            assert (await client.post("/auth/owner/logout", json={})).status == 200
            hold.set()
            await receive(ws, "message_complete")
            assert (await rows(pool, scope))[-1][:2] == ("assistant", "Start. A reply.")


@pytest.mark.parametrize("reason", ["epoch", "revoked", "logout"])
async def test_sign_out_stops_detached_turn(db, core, reason, monkeypatch, tmp_path):
    pool, scope = db
    core.holds["private"] = asyncio.Event()
    monkeypatch.setenv("GATEWAY_SQLITE_PATH", str(tmp_path / "gateway.db"))
    await gateway_db.init_db()
    async with gateway(pool) as (client, _):
        token = auth.create_portal_token("owner", {}) if reason == "revoked" else token_for(False)
        async with await socket(client, token=token) as ws:
            await send(ws, scope, "private")
            await core.next()
        if reason == "epoch":
            owner.current_epoch.return_value += 1
        elif reason == "revoked":
            monkeypatch.setattr(credential_state, "enabled", lambda: True)
            monkeypatch.setattr(credential_state, "loaded_epoch", lambda: 7)
            monkeypatch.setattr(credential_state, "active", lambda: {"epoch": 7, "revocation_epoch": 1})
        elif reason == "logout":
            refresh = await gateway_db.create_refresh_token("owner")
            assert (await client.post("/auth/logout", json={"refresh_token": refresh})).status == 200
        assert await asyncio.wait_for(core.cancellations.get(), 2) == "private"
        await released(pool)
        if reason == "logout":
            assert (await rows(pool, scope))[-1][2]["stopped_reason"] == "signed_out"


@pytest.mark.parametrize("kind", ["channel", "agent", "no_runtime"])
async def test_other_sockets_still_cancel(db, core, kind):
    pool, scope = db
    core.holds["bound"] = asyncio.Event()
    token = auth.create_agent_token("owner") if kind == "agent" else token_for(kind == "channel")
    async with gateway(pool, runtime=kind != "no_runtime") as (client, _):
        async with await socket(client, token=token) as ws:
            await send(ws, scope, "bound", phone=kind == "channel")
            await core.next()
        assert await asyncio.wait_for(core.cancellations.get(), 2) == "bound"
        await released(pool)
