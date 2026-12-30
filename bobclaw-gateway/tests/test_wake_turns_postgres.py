"""Real conversation admission with an in-process core SSE endpoint."""
import asyncio
from contextlib import asynccontextmanager
from dataclasses import replace
import json
from unittest.mock import AsyncMock
from uuid import uuid4

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
import pytest
import pytest_asyncio

from app_state import CONVERSATION_STATE_KEY, POSTGRES_POOL_KEY, SESSION_STATE_KEY
import auth
import channel_auth
import owner_sessions
from config import config
from conversation_turns import QUEUED_MESSAGE, TURN_RUNTIME, TurnRuntime
from core.channel_origin import verified as verified_channel
from core.execution import owner, timer_context, wake_context
from core.execution.api import lane_id
from core.execution.models import Authority, ExecutionError
from core.execution.store import Store
from core.execution.wake_store import WakeScope, WakeStore
from core.tools import workflow_context
from routers import auth_routes, channels, chat, conversations, models
from test_wake_postgres import allow_claim, schema, seed_conversation


pytestmark = pytest.mark.asyncio


class CoreEndpoint:
    def __init__(self):
        self.calls = []
        self.holds = {}
        self.before_hold = {}
        self.before_reply = {}
        self.entered = asyncio.Queue()
        self.cancellations = asyncio.Queue()
        self.drain = asyncio.Event()
        self.drain.set()

    async def chat(self, request):
        body = await request.json()
        self.calls.append(body)
        response = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
        await response.prepare(request)
        for frame in self.before_hold.get(body["content"], ()):
            if isinstance(frame, asyncio.Event):
                await frame.wait()
                continue
            await response.write(("data: " + json.dumps(frame) + "\n\n").encode())
        self.entered.put_nowait(body)
        if hold := self.holds.get(body["content"]):
            try:
                await hold.wait()
            except asyncio.CancelledError:
                self.cancellations.put_nowait(body["content"])
                await self.drain.wait()
                raise
        try:
            for frame in (*self.before_reply.get(body["content"], ()),
                          {"type": "chunk", "content": "A reply."},
                          {"type": "message_complete", "tokens_in": 7, "tokens_out": 3}):
                await response.write(("data: " + json.dumps(frame) + "\n\n").encode())
        except ConnectionResetError:
            pass
        return response

    async def next(self):
        return await asyncio.wait_for(self.entered.get(), 5)


@pytest_asyncio.fixture
async def db(monkeypatch, channel_control):
    monkeypatch.setenv("BOB_DEFAULT_OWNER", "owner")
    monkeypatch.setenv("BOB_OWNER_WORK_APPROVAL", "signed_in_user")
    monkeypatch.setattr(owner, "owner_mapping", lambda user: user == "owner")
    monkeypatch.setattr(owner, "current_epoch", AsyncMock(return_value=7))
    monkeypatch.setattr(config, "BOBCLAW_SECRET", "wk3-fixture-secret")
    monkeypatch.setattr(chat, "index_after_turn", lambda *_: None)
    monkeypatch.setattr(models, "validate_chat_pin", AsyncMock())
    channel_control("telegram", "generation")
    async with schema() as pool:
        await Store(pool, lane_id()).initialize()
        async with pool.acquire() as conn:
            scope = WakeScope(lane_id(), "owner", await seed_conversation(conn), 7)
        yield pool, scope


@pytest_asyncio.fixture
async def core(monkeypatch):
    from api import server as core_api
    endpoint = CoreEndpoint()
    app = web.Application()
    app[core_api._LIVE_CHAT] = {}
    app[core_api._STOPPED_CHAT] = set()
    monkeypatch.setattr(core_api.config, "BOBCLAW_SECRET", "wk3-fixture-secret")
    monkeypatch.setattr(core_api, "chat", endpoint.chat)
    app.router.add_post("/api/chat", core_api.registered_chat)
    app.router.add_post("/api/chat/stop-live", core_api.stop_live_chat)
    app.router.add_post("/api/chat/questions/{question_id}/answer", core_api.chat_question_answer)
    async with TestServer(app) as server:
        monkeypatch.setattr(config, "CORE_URL", str(server.make_url("/")).rstrip("/"))
        try:
            yield endpoint
        finally:
            endpoint.drain.set()
            for hold in endpoint.holds.values():
                hold.set()


@asynccontextmanager
async def gateway(pool, *, runtime=True):
    app = web.Application(middlewares=[auth.auth_middleware])
    app[POSTGRES_POOL_KEY] = pool
    app[CONVERSATION_STATE_KEY] = {}
    app[SESSION_STATE_KEY] = {}
    worker = TurnRuntime(pool) if runtime else None
    if worker:
        app[TURN_RUNTIME] = worker
        worker.start()
        await asyncio.wait_for(worker.ready.wait(), 5)
    app.router.add_routes(chat.router)
    app.router.add_routes(conversations.router)
    app.router.add_routes(channels.router)
    app.router.add_routes(auth_routes.router)
    app.router.add_routes(owner_sessions.router)
    async with TestClient(TestServer(app)) as client:
        try:
            yield client, worker
        finally:
            if worker:
                await worker.stop()


def token_for(phone):
    return (channel_auth.create_channel_token("owner", {"may_touch": [], "may_not_touch": []},
                                              "telegram", "decide", "generation")
            if phone else auth.create_access_token("owner"))


async def socket(client, phone=False, token=None):
    return await client.ws_connect("/ws/chat", headers={
        "Authorization": "Bearer " + (token or token_for(phone)), "X-Bob-Channel-Account": "1234",
    })


async def send(ws, scope, content, *, phone=False, **fields):
    await ws.send_json({"type": "message", "conversation_id": str(scope.conversation_id),
                        "content": content, **({} if phone else {"request_id": str(uuid4())}), **fields})


async def receive(ws, kind):
    while True:
        frame = await ws.receive_json(timeout=5)
        if frame["type"] in {kind, "error"}:
            assert frame["type"] == kind, frame
            return frame


@asynccontextmanager
async def tx(pool):
    async with pool.acquire() as conn, conn.transaction():
        yield conn


async def seed_event(pool, scope, key="ready", *, ready=True):
    async with tx(pool) as conn:
        event = await WakeStore().enqueue_event(
            conn, scope, source_key=key, source_kind="workflow", source_id="run/one",
            source_revision=1, refs={"report_id": "report"}, summary="The run finished.",
        )
        if ready:
            await allow_claim(conn, scope)
        return event


async def rows(pool, scope):
    return [(record["role"], record["content"], json.loads(record["metadata"]))
            for record in await pool.fetch(
                "SELECT * FROM messages WHERE conversation_id=$1 ORDER BY created_at,id", scope.conversation_id)]


async def outcome(pool, *, expected="replied"):
    async with asyncio.timeout(6):
        while True:
            found = await pool.fetchrow("SELECT * FROM conversation_wake_turns WHERE outcome=$1", expected)
            if found:
                return found
            await asyncio.sleep(0.02)


async def test_wake_without_socket_persists_one_reply_and_consumes_batch(db, core):
    pool, scope = db
    event = await seed_event(pool, scope)
    async with gateway(pool):
        request = await core.next()
        receipt = await outcome(pool)
        assert request["request_id"] == str(receipt["request_id"])
        assert await pool.fetchval("SELECT state FROM conversation_wake_events WHERE id=$1", event["id"]) == "consumed"
        assert await pool.fetchval("SELECT owner_activity_epoch FROM conversation_wake_state") == 0
        assert await pool.fetchval("SELECT active_request_id FROM conversation_wake_state") is None
        note, reply = await rows(pool, scope)
        assert note[0] == "system" and note[2]["kind"] == "wake_note"
        assert reply[:2] == ("assistant", "A reply.")
        assert reply[2]["turn_origin"] == "wake" and reply[2]["wake_references"][0]["refs"] == {"report_id": "report"}
        assert await pool.fetchval("SELECT id FROM messages WHERE role='assistant'") == receipt["reply_message_id"]
    async with gateway(pool) as (_, restarted):
        assert await restarted._claim_wake() is None
    assert len(core.calls) == 1


@pytest.mark.parametrize("phone", [False, True], ids=["app", "phone"])
@pytest.mark.parametrize("disconnect", [False, True], ids=["connected", "disconnect"])
async def test_owner_send_during_wake_queues_and_runs_next(db, core, phone, disconnect):
    pool, scope = db
    await seed_event(pool, scope)
    hold = core.holds[wake_context.WAKE_TASK] = asyncio.Event()
    async with gateway(pool) as (client, _):
        await core.next()
        async with await socket(client, phone) as ws:
            text = "  preserve this\nsecond line  "
            await send(ws, scope, text, phone=phone)
            notice = await receive(ws, "queued")
            assert notice["code"] == "turn_queued" and notice["message"] == QUEUED_MESSAGE
            assert notice["conversation_id"] == str(scope.conversation_id)
            assert await pool.fetchval("SELECT count(*) FROM conversation_owner_turn_queue") == 1
            assert await pool.fetchval("SELECT count(*) FROM messages WHERE role='user'") == 0
            if disconnect:
                await ws.close()
            hold.set()
            owner_call = await core.next()
            assert owner_call["content"] == text and "source" not in owner_call
            assert [entry["role"] for entry in owner_call["history"]] == ["assistant"]
            if not disconnect:
                await receive(ws, "message_complete")
            async with asyncio.timeout(5):
                while await pool.fetchval("SELECT count(*) FROM messages WHERE role='assistant'") != 2:
                    await asyncio.sleep(0.02)
        assert (await rows(pool, scope))[2][1] == (text if phone else text.strip())
        assert await pool.fetchval("SELECT count(*) FROM conversation_owner_turn_queue") == 0


async def test_owner_phone_and_two_wake_consumers_serialize_one_conversation(db, core):
    pool, scope = db
    hold = core.holds["first owner"] = asyncio.Event()
    async with gateway(pool) as (client, worker):
        async with await socket(client) as app_ws, await socket(client, True) as phone_ws:
            await send(app_ws, scope, "first owner")
            await core.next()
            before = await pool.fetchval("SELECT heartbeat_at FROM conversation_wake_state")
            await seed_event(pool, scope)
            assert await asyncio.gather(worker._claim_wake(), TurnRuntime(pool)._claim_wake()) == [None, None]
            async with asyncio.timeout(4):
                while await pool.fetchval("SELECT heartbeat_at FROM conversation_wake_state") <= before:
                    await asyncio.sleep(0.05)
            core.drain.clear()
            try:
                await send(phone_ws, scope, "second owner", phone=True)
                assert await asyncio.wait_for(core.cancellations.get(), 3) == "first owner"
                assert len(core.calls) == 1
                assert await pool.fetchval("SELECT count(*) FROM messages WHERE role='user'") == 1
            finally:
                core.drain.set()
            assert (await receive(app_ws, "generation_stopped"))["code"] == "superseded"
            call = await core.next()
            assert call["content"] == "second owner" and call["source"] == "owner_fold"
            await receive(phone_ws, "message_complete")
        assert len(core.calls) == 2
        assert [role for role, *_ in await rows(pool, scope)].count("assistant") == 1
        assert await pool.fetchval("SELECT charged FROM conversation_wake_turns") is False


async def test_owner_draft_and_next_turn_fold_wake_once(db, core):
    pool, scope = db
    hold = core.holds["busy"] = asyncio.Event()
    async with gateway(pool) as (client, _):
        async with await socket(client) as ws:
            await send(ws, scope, "busy")
            await core.next()
            await seed_event(pool, scope)
            hold.set()
            await receive(ws, "message_complete")
            await send(ws, scope, "owner task", request_id="fold-request")
            folded = await core.next()
            assert folded["source"] == "owner_fold" and folded["content"] == "owner task"
            assert wake_context.verified(folded, config.BOBCLAW_SECRET)
            await receive(ws, "message_complete")
            await send(ws, scope, "again", request_id="after-fold")
            following = await core.next()
            assert "source" not in following
            assert "system" not in {x["role"] for x in following["history"]}
            await receive(ws, "message_complete")
    owner_row = next(row for row in await rows(pool, scope) if row[1] == "owner task")
    assert owner_row == ("user", "owner task", {"request_id": "fold-request"})
    assert await pool.fetchval("SELECT count(*) FROM conversation_wake_turns WHERE NOT charged") == 1


async def test_archive_rotation_and_foreign_lane_refuse_pending_wake(db, core):
    pool, scope = db
    await seed_event(pool, scope)
    runtime = TurnRuntime(pool)
    assert await pool.fetchval("SELECT current_setting('server_version_num')::integer") >= 160000
    async with tx(pool) as conn:
        await conn.execute("UPDATE conversations SET is_archived=TRUE WHERE id=$1", scope.conversation_id)
    assert await runtime._claim_wake() is None
    async with tx(pool) as conn:
        await conn.execute("UPDATE conversations SET is_archived=FALSE WHERE id=$1", scope.conversation_id)
    owner.current_epoch.return_value = 8
    assert await runtime._claim_wake() is None
    await seed_event(pool, replace(scope, lane="foreign"))
    assert await runtime._claim_wake() is None

    owner.current_epoch.return_value = 7
    turn, frame = await runtime._claim_wake()
    owner.current_epoch.return_value = 8
    await runtime.relay(turn, frame, {}, None)
    assert not core.calls
    assert (await outcome(pool, expected="suppressed"))["failure_reason"] == "credential_epoch_changed"


@pytest.mark.parametrize("change", ["archive", "rotate", "move"])
async def test_wake_rechecks_scope_at_reply_commit(db, core, change):
    pool, scope = db
    await seed_event(pool, scope)
    runtime = TurnRuntime(pool)
    turn, frame = await runtime._claim_wake()
    hold = core.holds[wake_context.WAKE_TASK] = asyncio.Event()
    producing = asyncio.create_task(runtime.relay(turn, frame, {}, None))
    await core.next()
    if change == "rotate":
        owner.current_epoch.return_value = 8
    elif change == "archive":
        await pool.execute("UPDATE conversations SET is_archived=TRUE WHERE id=$1", scope.conversation_id)
    else:
        project_id = await pool.fetchval("INSERT INTO projects(user_id,name) VALUES ('owner','new') RETURNING id")
        await pool.execute("UPDATE conversations SET project_id=$2 WHERE id=$1", scope.conversation_id, project_id)
    hold.set()
    await asyncio.wait_for(producing, 5)
    receipt = await outcome(pool, expected="suppressed")
    assert receipt["failure_reason"] == {"archive": "archived", "rotate": "credential_epoch_changed",
                                         "move": "scope_changed"}[change]
    assert await pool.fetchval("SELECT count(*) FROM messages WHERE role='assistant'") == 0


async def test_wake_retry_before_dispatch_and_unknown_after_dispatch(db, core):
    pool, scope = db
    first = await seed_event(pool, scope)
    crashed = TurnRuntime(pool)
    claimed, _ = await crashed._claim_wake()
    await TurnRuntime(pool)._recover()
    assert await pool.fetchval("SELECT state FROM conversation_wake_events WHERE id=$1", first["id"]) == "pending"
    assert await pool.fetchval("SELECT outcome FROM conversation_wake_turns WHERE request_id=$1",
                               claimed.request_id) == "interrupted"
    async with tx(pool) as conn:
        await allow_claim(conn, scope)
    in_flight, frame = await crashed._claim_wake()
    await in_flight.before_dispatch(frame)
    async with gateway(pool) as (_, restarted):
        await restarted._recover()
        assert await restarted._claim_wake() is None
    turns = await pool.fetch("SELECT * FROM conversation_wake_turns ORDER BY generation")
    assert [turn["failure_reason"] for turn in turns] == ["interrupted", "dispatch_unknown"]
    assert await pool.fetchval("SELECT state FROM conversation_wake_events WHERE id=$1", first["id"]) == "consumed"
    messages = await rows(pool, scope)
    assert sum(row[2].get("reason") == "dispatch_unknown" for row in messages) == 1
    assert all(row[0] == "system" for row in messages) and not core.calls


async def test_accepted_owner_queue_survives_wake_recovery(db, core):
    pool, scope = db
    await seed_event(pool, scope)
    crashed = TurnRuntime(pool)
    crashed.ready.set()
    turn, frame = await crashed._claim_wake()
    await turn.before_dispatch(frame)
    assert await crashed.admit_owner(
        str(scope.conversation_id), {"content": "still queued", "request_id": "kept"}, {},
        {"sub": "owner", "token_type": "human"}, uuid4(),
    ) == (None, None)
    async with gateway(pool):
        assert (await core.next())["content"] == "still queued"
        async with asyncio.timeout(5):
            while await pool.fetchval("SELECT count(*) FROM messages WHERE role='assistant'") != 1:
                await asyncio.sleep(0.02)
    assert await pool.fetchval("SELECT count(*) FROM conversation_owner_turn_queue") == 0
    assert (await outcome(pool, expected="interrupted"))["failure_reason"] == "dispatch_unknown"


async def test_due_wake_waits_for_owner_release_and_coalesce(db, core, monkeypatch):
    pool, scope = db
    monkeypatch.setenv("BOB_WAKE_COALESCE_SECONDS", "10")
    hold = core.holds["owner turn"] = asyncio.Event()
    async with gateway(pool) as (client, runtime):
        async with await socket(client) as ws:
            await send(ws, scope, "owner turn")
            await core.next()
            await seed_event(pool, scope, ready=False)
            assert await runtime._claim_wake() is None
            hold.set()
            await receive(ws, "message_complete")
        assert await runtime._claim_wake() is None
        async with tx(pool) as conn:
            await conn.execute(
                "UPDATE conversation_wake_events SET due_at=clock_timestamp()-interval '11 seconds',"
                " queued_at=clock_timestamp()-interval '11 seconds'")
        assert await runtime._claim_wake() is None  # availability has its own debounce
        async with tx(pool) as conn:
            await conn.execute("UPDATE conversation_wake_state SET available_at=clock_timestamp()-interval '11 seconds'")
        runtime.changed.set()
        assert (await core.next())["source"] == "wake"
        await outcome(pool)


async def test_stop_waking_races_claim_and_manual_send(db, core):
    pool, scope = db
    await seed_event(pool, scope)
    runtime = TurnRuntime(pool)
    async def stop_waking(started):
        async with tx(pool) as second:
            started.set()
            return await runtime.store.set_waking(second, scope, enabled=False)

    async with tx(pool) as first:
        claimed = await runtime.store.claim_ready(first, scope.lane, credential_epochs={"owner": 7})
        assert claimed is not None
        started = asyncio.Event()
        stop = asyncio.create_task(stop_waking(started))
        await started.wait()
        assert not stop.done()
    await stop
    async with tx(pool) as conn:
        state = await runtime.store.lock_conversation(conn, scope)
    from conversation_turns import TurnAdmission
    turn = TurnAdmission(runtime, scope, state, claimed)
    with pytest.raises(ExecutionError, match="wake_turn_fenced"):
        await turn.before_dispatch({"content": wake_context.WAKE_TASK})
    await runtime._finish(turn, "wake_turn_fenced")
    async with gateway(pool) as (client, _):
        async with await socket(client) as ws:
            await send(ws, scope, "manual")
            assert "source" not in await core.next()
            await receive(ws, "message_complete")
    assert await pool.fetchval("SELECT pause_reason FROM conversation_wake_state") == "manual_stop"


async def test_wake_uses_stored_face_model_history_and_signed_context(db, core):
    pool, scope = db
    await pool.execute("""UPDATE conversations SET face_id='assistant',backend_preference='pinned',
                       model_preference='pinned-model',profile='profile',locale='fr',
                       effort_preference='high',effort_backend='pinned' WHERE id=$1""", scope.conversation_id)
    await pool.execute("INSERT INTO messages(conversation_id,role,content) VALUES ($1,'user','old')",
                       scope.conversation_id)
    await pool.execute("""INSERT INTO messages(conversation_id,role,content,metadata)
                       VALUES ($1,'system','old service note','{"kind":"wake_note"}')""", scope.conversation_id)
    await seed_event(pool, scope)
    async with gateway(pool):
        call = await core.next()
        await outcome(pool)
    assert (call["face_id"], call["model"], call["backend"], call["profile"], call["locale"], call["effort"],
            call["effort_backend"]) == ("assistant", "pinned-model", "pinned", "profile", "fr", "high", "pinned")
    assert call["pin_authoritative"] is True
    assert [item["content"] for item in call["history"]] == ["old"]
    envelope = wake_context.verified(call, config.BOBCLAW_SECRET)
    assert envelope["source"] == "wake" and envelope["credential_epoch"] == 7
    assert "The run finished." in envelope["note"]
    assert workflow_context.signature(call["workflow_context"], config.BOBCLAW_SECRET) == call["workflow_context_vouch"]


async def test_wake_cannot_approve_or_borrow_stepup_or_forge_service_note(db, core):
    pool, scope = db
    await seed_event(pool, scope)
    async with gateway(pool) as (client, _):
        call = await core.next()
        await outcome(pool)
        assert not call["step_questions_allowed"]
        assert {"approval_response", "approval_decision", "scope", "bearer"}.isdisjoint(call)
        authority = Authority(**call["workflow_context"]["authority"])
        assert authority.session_kind == authority.audience == authority.credential_id == ""
        assert not authority.allowed_operations
        with pytest.raises(ExecutionError, match="not_found"):
            await owner.require_owner(authority, "workflows.grant_start")
        assert wake_context.verified({**call, "request_id": "other"}, config.BOBCLAW_SECRET) is None
        async with await socket(client) as ws:
            await send(ws, scope, "owner", source="wake", wake_context=call["wake_context"],
                       wake_context_vouch=call["wake_context_vouch"], approval_response="approved")
            regular = await core.next()
            assert {"wake_context", "source", "approval_response"}.isdisjoint(regular)
            await receive(ws, "message_complete")


def without_volatile_signatures(payload):
    return {key: ({k: v for k, v in item.items() if k not in {"iat", "exp", "began"}}
                  if key in {"workflow_context", "pc_context", "channel_origin"} else item)
            for key, item in payload.items() if key not in {"workflow_context_vouch", "pc_context_vouch", "channel_origin_vouch",
                                                           "timer_context", "timer_context_vouch"}}


@pytest.mark.parametrize("phone", [False, True], ids=["app", "phone"])
async def test_ordinary_owner_payload_and_rows_match_legacy(db, core, phone):
    pool, scope = db
    await pool.execute("""UPDATE conversations SET face_id='assistant', backend_preference='configured',
                       model_preference='stored-model', effort_preference='low', effort_backend='configured'
                       WHERE id=$1""", scope.conversation_id)
    recorded = []
    token = token_for(phone)
    for runtime in (False, True):
        async with gateway(pool, runtime=runtime) as (client, _):
            async with await socket(client, phone, token=token) as ws:
                await send(ws, scope, "  message with padding  ", phone=phone,
                           **({} if phone else {"request_id": "app-request"}))
                call = await core.next()
                assert workflow_context.signature(
                    call["workflow_context"], config.BOBCLAW_SECRET) == call["workflow_context_vouch"]
                if phone:
                    assert verified_channel(call, config.BOBCLAW_SECRET) == "telegram"
                timers = timer_context.verified(call, config.BOBCLAW_SECRET)
                if runtime:
                    assert timers == call["timer_context"]
                else:
                    assert timers is None
                await receive(ws, "message_complete")
                recorded.append((without_volatile_signatures(call), await rows(pool, scope)))
        await pool.execute("DELETE FROM messages WHERE conversation_id=$1", scope.conversation_id)
    assert recorded[0] == recorded[1]
