"""WK4 contracts through native tools, the gateway worker, sockets and phone capture."""
import asyncio
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sys
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

sys.path.insert(0, str(Path(__file__).resolve().parent))

import pytest
import pytest_asyncio

import auth
from config import config
from conversation_turns import TurnRuntime
from core import owner_clock
from core.execution import chat_records, timer_context, wake_context, wake_surface
from core.execution.models import ExecutionError
from core.execution.pc_context import TURN_SECONDS
from core.execution.workflow_context import current as workflow_stage
from core.faces.registry import FaceRegistry
from core.tools import wakes
from core.tools.wakes import WAKE_TOOL_NAMES, wake_timer_cancel, wake_timer_list, wake_timer_set
from test_wake_postgres import allow_claim, seed_run
from test_wake_turns_postgres import core, db, gateway, outcome, receive, rows, seed_event, send, socket, token_for

pytestmark = pytest.mark.asyncio


def context(scope):
    frame = {"content": "Check again", "conversation_id": str(scope.conversation_id), "user_id": scope.owner}
    frame.update(timer_context.fields(scope, uuid4(), frame, config.BOBCLAW_SECRET))
    return timer_context.verified(frame, config.BOBCLAW_SECRET)


@pytest_asyncio.fixture
async def tools(db, monkeypatch):
    pool, scope = db
    monkeypatch.setattr(chat_records, "POOL", pool)
    verify = wake_surface.verify_scope
    async def running(*args):  # These tests call the tools without a chat turn around them.
        return {**await verify(*args), "active_request_id": timer_context.current.get()["admission_id"]}
    monkeypatch.setattr(wake_surface, "verify_scope", running)
    token = timer_context.current.set(context(scope))
    call = timer_context.call_id.set("test-call")
    try:
        yield
    finally:
        timer_context.call_id.reset(call)
        timer_context.current.reset(token)


def code(result):
    assert result["now"].endswith("Z")
    assert result["error"]["detail"].endswith(".")
    return result["error"]["code"]


async def set_timer(note="Check the build.", **kwargs):
    result = await wake_timer_set.ainvoke({"note": note, "after_seconds": 5, **kwargs})
    assert "error" not in result, result
    return result


async def due(pool, timer):
    return await pool.fetchval(
        """UPDATE conversation_wake_timers SET first_due_at=clock_timestamp()-interval '2 minutes',
           next_due_at=clock_timestamp()-interval '2 minutes' WHERE id=$1 RETURNING next_due_at""",
        UUID(timer["timer_id"]),
    )


def report(label, value):
    print(label, json.dumps(value, ensure_ascii=True, sort_keys=True))


async def test_timer_tools_examples_idempotency_and_verified_scope(db, tools):
    pool, scope = db
    request = {"note": "Check the build.", "after_seconds": 5, "request_key": "build"}
    saved = await wake_timer_set.ainvoke(request)
    listed = await wake_timer_list.ainvoke({})
    cancelled = await wake_timer_cancel.ainvoke({"timer_id": saved["timer_id"]})
    report("wake_timer_set", {"args": request, "result": saved})
    report("wake_timer_list", {"args": {}, "result": listed})
    report("wake_timer_cancel", {"args": {"timer_id": saved["timer_id"]}, "result": cancelled})
    assert saved["state"] == "scheduled" and not saved["replayed"]
    delay = datetime.fromisoformat(saved["next_due_at"]) - datetime.fromisoformat(saved["now"])
    assert timedelta(seconds=5) <= delay <= timedelta(seconds=6)
    assert [t["timer_id"] for t in listed["items"]] == [saved["timer_id"]]
    assert cancelled == {"now": cancelled["now"], "timer_id": saved["timer_id"], "state": "cancelled",
                         "cancelled_pending": 0, "already_running": False}
    assert (await wake_timer_cancel.ainvoke({"timer_id": saved["timer_id"]}))["cancelled_pending"] == 0
    replay = await wake_timer_set.ainvoke(request)
    assert replay["replayed"] and replay["timer_id"] == saved["timer_id"]
    assert code(await wake_timer_set.ainvoke({**request, "note": "Changed."})) == "idempotency_conflict"
    implicit = await set_timer()
    assert (await set_timer())["timer_id"] == implicit["timer_id"]

    other_id = await pool.fetchval("INSERT INTO conversations(user_id) VALUES ('owner') RETURNING id")
    assert code(await wake_timer_set.ainvoke({**request, "conversation_id": str(other_id)})) == "invalid_timer_args"
    assert await pool.fetchval("SELECT count(*) FROM conversation_wake_timers WHERE conversation_id=$1", other_id) == 0
    other = timer_context.current.set(context(replace(scope, conversation_id=other_id)))
    try:
        assert code(await wake_timer_cancel.ainvoke({"timer_id": saved["timer_id"]})) == "wake_timer_not_found"
    finally:
        timer_context.current.reset(other)

    registry = FaceRegistry(Path(__file__).resolve().parents[2] / "bobclaw-core/core/faces/templates")
    assert WAKE_TOOL_NAMES <= set(registry.get_allowed_tools("assistant"))
    assert WAKE_TOOL_NAMES <= set(registry.get_allowed_tools("planner"))
    stage = workflow_stage.set(object())
    try:
        assert not WAKE_TOOL_NAMES & set(registry.get_allowed_tools("assistant"))
        for tool, args in ((wake_timer_set, request), (wake_timer_list, {}),
                           (wake_timer_cancel, {"timer_id": saved["timer_id"]})):
            assert code(await tool.ainvoke(args)) == "timer_stage_denied"
    finally:
        workflow_stage.reset(stage)

    assert (await wake_timer_list.ainvoke({"include_inactive": True, "limit": 1}))["next_cursor"]
    first = await wake_timer_list.ainvoke({"include_inactive": True, "limit": 1})
    second = await wake_timer_list.ainvoke({"include_inactive": True, "limit": 1, "cursor": first["next_cursor"]})
    assert [item["timer_id"] for item in first["items"] + second["items"]] == [saved["timer_id"], implicit["timer_id"]]
    assert second["next_cursor"] is None
    assert code(await wake_timer_list.ainvoke({"cursor": "bogus"})) == "invalid_timer_cursor"


async def in_turn(call, tool, args):
    """Use a timer tool with the right that the gateway gave this turn."""
    envelope = timer_context.verified(call, config.BOBCLAW_SECRET)
    tokens = timer_context.current.set(envelope), timer_context.call_id.set("call")
    try:
        return await tool.ainvoke(args)
    finally:
        timer_context.current.reset(tokens[0])
        timer_context.call_id.reset(tokens[1])


async def test_timer_right_lasts_as_long_as_the_pc_right_and_no_longer(db, core, monkeypatch):
    pool, scope = db
    monkeypatch.setattr(chat_records, "POOL", pool)
    monkeypatch.setattr(config, "ACCESS_TOKEN_MINUTES", 24 * 60)
    core.holds["Long work"] = asyncio.Event()
    async with gateway(pool) as (client, _), await socket(client) as ws:
        await send(ws, scope, "Long work")
        call = await core.next()
        ends = call["timer_context"]["exp"]
        assert ends == call["pc_context"]["exp"] and TURN_SECONDS - 60 < ends - time.time() <= TURN_SECONDS
        clock = SimpleNamespace(time=lambda: ends - 1)
        monkeypatch.setattr(wakes, "time", clock)
        timer = await in_turn(call, wake_timer_set, {"note": "Look at the job.", "after_seconds": 60})
        assert timer["state"] == "scheduled", timer
        assert (await in_turn(call, wake_timer_cancel, {"timer_id": timer["timer_id"]}))["state"] == "cancelled"
        clock.time = lambda: ends
        for tool, args in ((wake_timer_set, {"note": "Too late.", "after_seconds": 60}),
                           (wake_timer_cancel, {"timer_id": timer["timer_id"]})):
            assert code(await in_turn(call, tool, args)) == "timer_turn_ended"
        core.holds["Long work"].set()
        await receive(ws, "message_complete")
    assert await pool.fetchval("SELECT count(*) FROM conversation_wake_timers") == 1
    monkeypatch.setattr(timer_context, "time", SimpleNamespace(time=lambda: ends))
    assert timer_context.verified(call, config.BOBCLAW_SECRET) is None


@pytest.mark.parametrize("end", ["stop", "finish"])
async def test_a_turn_that_ended_cannot_change_timers(db, core, monkeypatch, end):
    pool, scope = db
    monkeypatch.setattr(chat_records, "POOL", pool)
    first, second = (core.holds.setdefault(text, asyncio.Event()) for text in ("First", "Second"))
    async with gateway(pool) as (client, _), await socket(client) as ws:
        await send(ws, scope, "First")
        old = await core.next()
        timer = await in_turn(old, wake_timer_set, {"note": "Look at the job.", "after_seconds": 600})
        if end == "stop":
            await ws.send_json({"type": "stop_generation", "conversation_id": str(scope.conversation_id)})
            await receive(ws, "generation_stopped")
            async with asyncio.timeout(5):
                while await pool.fetchval("SELECT active_request_id FROM conversation_wake_state"):
                    await asyncio.sleep(0.02)
        else:
            first.set()
            await receive(ws, "message_complete")
        async def refused():
            for tool, args in ((wake_timer_set, {"note": "After the end.", "after_seconds": 60, "request_key": "late"}),
                               (wake_timer_cancel, {"timer_id": timer["timer_id"]})):
                assert code(await in_turn(old, tool, args)) == "timer_turn_ended"
        await refused()
        await send(ws, scope, "Second")
        new = await core.next()
        await refused()  # Not on the back of the next turn either.
        assert (await in_turn(new, wake_timer_cancel, {"timer_id": timer["timer_id"]}))["state"] == "cancelled"
        second.set()
        await receive(ws, "message_complete")


async def test_the_reply_that_a_timer_woke_can_cancel_it(db, core, monkeypatch):
    pool, scope = db
    monkeypatch.setattr(chat_records, "POOL", pool)
    core.holds[wake_context.WAKE_TASK] = asyncio.Event()
    async with gateway(pool) as (client, worker), await socket(client) as ws:
        core.holds["Start the job"] = asyncio.Event()
        await send(ws, scope, "Start the job")
        call = await core.next()
        timer = await in_turn(call, wake_timer_set, {"note": "Look at the job.", "after_seconds": 1500,
                                                     "repeat": {"every_seconds": 1800, "max_fires": 8}})
        core.holds["Start the job"].set()
        await receive(ws, "message_complete")
        await due(pool, timer)
        worker.changed.set()
        woken = await core.next()
        assert woken["source"] == "wake" and woken["timer_context"]["exp"] == woken["pc_context"]["exp"]
        result = await in_turn(woken, wake_timer_cancel, {"timer_id": timer["timer_id"]})
        assert result["state"] == "cancelled", result
        core.holds[wake_context.WAKE_TASK].set()
        await outcome(pool)
        assert code(await in_turn(woken, wake_timer_set, {"note": "Again.", "after_seconds": 60})) == "timer_turn_ended"


async def test_timer_right_is_for_one_chat_and_one_lane(db, core, monkeypatch):
    pool, scope = db
    monkeypatch.setattr(chat_records, "POOL", pool)
    other = await pool.fetchval("INSERT INTO conversations(user_id) VALUES ('owner') RETURNING id")
    core.holds["Here"] = asyncio.Event()
    async with gateway(pool) as (client, _), await socket(client) as ws:
        await send(ws, scope, "Here")
        call = await core.next()
        envelope = call["timer_context"]
        assert timer_context.verified(call, config.BOBCLAW_SECRET) == envelope
        elsewhere = {**envelope, "conversation_id": str(other)}
        assert timer_context.verified({**call, "conversation_id": str(other)}, config.BOBCLAW_SECRET) is None
        assert timer_context.verified({**call, "conversation_id": str(other), "timer_context": elsewhere},
                                      config.BOBCLAW_SECRET) is None
        longer = {**envelope, "exp": envelope["exp"] + 60}
        assert timer_context.verified({**call, "timer_context": longer}, config.BOBCLAW_SECRET) is None
        # Even a well-signed right for the other chat is worth nothing: no turn runs there.
        forged = {**call, "conversation_id": str(other), "timer_context": elsewhere,
                  "timer_context_vouch": timer_context._signature(elsewhere, config.BOBCLAW_SECRET)}
        assert code(await in_turn(forged, wake_timer_set, {"note": "Elsewhere.", "after_seconds": 60})) == "timer_turn_ended"
        with monkeypatch.context() as patch:
            patch.setattr(timer_context, "lane_id", lambda: "another-lane")
            assert timer_context.verified(call, config.BOBCLAW_SECRET) is None
        core.holds["Here"].set()
        await receive(ws, "message_complete")
    assert await pool.fetchval("SELECT count(*) FROM conversation_wake_timers") == 0


@pytest.mark.parametrize(("args", "expected"), [
    ({}, "timer_schedule_required"),
    ({"after_seconds": 5, "at": "2090-01-01T00:00:00Z"}, "timer_schedule_required"),
    ({"after_seconds": 4}, "timer_delay_too_short"),
    ({"after_seconds": True}, "invalid_timer_args"),
    ({"at": "2090-01-01T08:00:00"}, "timer_timezone_required"),
    ({"at": "2090-01-01T08:00:00-00:00"}, "timer_timezone_required"),
    ({"at": "2000-01-01T08:00:00+07:00"}, "time_in_past"),
    ({"after_seconds": 5, "repeat": {"every_seconds": 29, "max_fires": 1}}, "timer_repeat_too_short"),
    ({"after_seconds": 5, "repeat": {"every_seconds": 30}}, "timer_repeat_end_required"),
    ({"after_seconds": 5, "repeat": {"every_seconds": 30, "until_at": "2090-01-01T00:00:00"}}, "timer_timezone_required"),
])
async def test_timer_validation(db, tools, args, expected):
    assert code(await wake_timer_set.ainvoke({"note": "Check.", **args})) == expected


async def test_timer_run_conditions_offsets_and_limits(db, tools, monkeypatch):
    pool, scope = db
    async with pool.acquire() as conn:
        await seed_run(conn, scope, "workflow-active")
        await seed_run(conn, scope, "workflow-done", status="completed")
        await seed_run(conn, scope, "durable-active", topology="serial")
        await seed_run(conn, replace(scope, owner="other"), "private-run")
    for kind, run in (("workflow", "workflow-active"), ("durable_run", "durable-active"),
                      ("workflow", "workflow-done"), ("workflow", "private-run"),
                      ("durable_run", "workflow-active")):
        args = {"note": "Read its status.", "at": "2090-12-01T18:00:00+07:00", "request_key": kind + run,
                "repeat": {"every_seconds": 30, "until_run_terminal": {"kind": kind, "id": run}}}
        result = await wake_timer_set.ainvoke(args)
        if run == "private-run" or (kind == "durable_run" and run == "workflow-active"):
            assert code(result) == "source_missing"
        elif run == "workflow-done":
            assert result["state"] == "retired" and result["reason"] == "condition_met"
        else:
            assert result["next_due_at"] == "2090-12-01T11:00:00Z"
            assert result["next_due_at_local"] == "2090-12-01T18:00:00+07:00"
            assert result["repeat"] == args["repeat"]
    monkeypatch.setenv("BOB_WAKE_TIMER_NOTE_BYTES", "8")
    monkeypatch.setenv("BOB_WAKE_PENDING_TIMERS_PER_CONVERSATION", "3")
    assert code(await wake_timer_set.ainvoke({"note": "🧭🧭a", "after_seconds": 5})) == "invalid_timer_note"
    assert (await set_timer("🧭🧭", request_key="fits"))["state"] == "scheduled"
    assert code(await wake_timer_set.ainvoke({"note": "another", "after_seconds": 5})) == "wake_timer_cap"


async def test_a_timer_without_offset_is_the_owners_local_time(db, tools):
    owner_clock.current.set("Europe/London")
    args = {"note": "Tea.", "at": "2027-07-01T09:00:00"}
    timer = await wake_timer_set.ainvoke(args)
    assert timer["next_due_at"].startswith("2027-07-01T08:00:00") and timer["next_due_at_local"] == "2027-07-01T09:00:00+01:00", timer
    owner_clock.current.set(None)
    assert code(await wake_timer_set.ainvoke(args)) == "timer_timezone_required"


async def test_timer_due_after_restart_runs_without_sockets_once(db, core, tools):
    pool, scope = db
    async with gateway(pool):
        timer = await set_timer("Read the build summary.")
    scheduled = await due(pool, timer)
    before = await pool.fetchval("SELECT updated_at FROM conversations WHERE id=$1", scope.conversation_id)
    async with gateway(pool) as (client, _):
        call = await core.next()
        receipt = await outcome(pool)
        signed = wake_context.verified(call, config.BOBCLAW_SECRET)
        assert timer_context.verified(call, config.BOBCLAW_SECRET)["conversation_id"] == str(scope.conversation_id)
        note = json.loads(signed["note"])["events"][0]
        report("timer_due", note)
        assert note == {"version": 1, "kind": "timer_due", "state": "due",
                        "source": {"kind": "timer", "id": timer["timer_id"], "occurrence": 1},
                        "scheduled_at": scheduled.isoformat().replace("+00:00", "Z"),
                        "observed_at": note["observed_at"], "late": True,
                        "late_reason": "runtime_was_down", "skipped_ticks": 0,
                        "agent_note": "Read the build summary.", "repeat": None}
        assert datetime.fromisoformat(note["observed_at"]) > scheduled
        assert (await rows(pool, scope))[1][:2] == ("assistant", "A reply.")
        assert await pool.fetchval("SELECT id FROM messages WHERE role='assistant'") == receipt["reply_message_id"]
        conversations = await (await client.get("/conversations", headers=headers())).json()
        conversation = next(item for item in conversations["items"] if item["id"] == str(scope.conversation_id))
        assert conversation["last_message_preview"] == "A reply."
        assert datetime.fromisoformat(conversation["updated_at"]) > before
    async with gateway(pool) as (_, worker):
        await worker._scan_due(None)
        assert await worker._claim_wake() is None
    assert len(core.calls) == 1


def headers(token=None):
    return {"Authorization": "Bearer " + (token or token_for(False)), "X-Bob-Channel-Account": "1234"}


async def test_waking_routes_stop_resume_and_cancel(db, core, tools):
    pool, scope = db
    resume_timer = await set_timer("Resume me.", request_key="resume")
    cancel_timer = await set_timer("Cancel me.", request_key="cancel")
    path = f"/conversations/{scope.conversation_id}/waking"
    portal = headers(auth.create_portal_token("owner", {"may_touch": [], "may_not_touch": []}))
    phone = headers(token_for(True))
    async with gateway(pool) as (client, worker):
        response = await client.get(path, headers=portal)
        initial = await response.json()
        assert response.status == 200 and initial["waking"] == "on"
        report("GET " + path, initial)
        response = await client.post(path, headers=phone, json={"waking": "off"})
        stopped = await response.json()
        report("POST " + path, {"body": {"waking": "off"}, "result": stopped})
        assert response.status == 200 and stopped["pause_reason"] == "manual_stop"
        assert all(timer["state"] == "paused" for timer in stopped["timers"])
        assert (await set_timer("Created while stopped.", request_key="new"))["state"] == "paused"
        await due(pool, resume_timer)
        await due(pool, cancel_timer)
        await worker._scan_due(None)
        assert not core.calls
        assert await pool.fetchval("SELECT count(*) FROM conversation_wake_events") == 0
        delete_path = path + "/timers/" + cancel_timer["timer_id"]
        response = await client.delete(delete_path, headers=phone)
        deleted = await response.json()
        assert response.status == 200 and deleted["state"] == "cancelled"
        report("DELETE " + delete_path, deleted)
        assert (await client.post(path, headers=portal, json={"waking": "on",
                       "expected_revision": initial["revision"]})).status == 409
        assert (await client.get(path, headers=headers(auth.create_access_token("other")))).status == 404
        assert (await client.get(path.replace(str(scope.conversation_id), str(uuid4())), headers=phone)).status == 404
        for timer in (await wake_timer_list.ainvoke({}))["items"]:
            if timer["note"] == "Created while stopped.":
                await wake_timer_cancel.ainvoke({"timer_id": timer["timer_id"]})
        response = await client.post(path, headers=portal, json={"waking": "on"})
        resumed = await response.json()
        report("POST resume", resumed)
        assert response.status == 200 and resumed["waking"] == "on"
        call = await core.next()
        await outcome(pool)
        note = json.loads(call["wake_context"]["note"])["events"][0]
        assert note["source"]["id"] == resume_timer["timer_id"]
        assert note["late"] and note["late_reason"] == "waking_was_stopped"
        await worker._scan_due(None)
        assert await worker._claim_wake() is None
        assert await pool.fetchval("SELECT count(*) FROM conversation_wake_events") == 1
    assert len(core.calls) == 1


async def test_stop_keeps_a_claimed_timer_paused_before_dispatch(db, core, tools):
    pool, scope = db
    worker = TurnRuntime(pool)
    timer = await set_timer()
    await due(pool, timer)
    await worker._scan_due(None)
    async with worker.transaction() as conn:
        await allow_claim(conn, scope)
    turn, frame = await worker._claim_wake()
    async with worker.transaction() as conn:
        await worker.store.set_waking(conn, scope, enabled=False)
    with pytest.raises(ExecutionError, match="wake_turn_fenced"):
        await turn.before_dispatch(frame)
    await worker._finish(turn, "wake_turn_fenced")
    assert not core.calls
    paused = (await wake_timer_list.ainvoke({}))["items"]
    assert [(item["timer_id"], item["state"]) for item in paused] == [(timer["timer_id"], "paused")]


async def test_stop_leaves_an_already_dispatched_wake_reply_intact(db, core, tools):
    pool, scope = db
    hold = core.holds[wake_context.WAKE_TASK] = asyncio.Event()
    timer = await set_timer()
    await due(pool, timer)
    async with gateway(pool) as (client, _):
        await core.next()
        path = f"/conversations/{scope.conversation_id}/waking"
        response = await client.post(path, headers=headers(), json={"waking": "off"})
        assert response.status == 200
        hold.set()
        await outcome(pool)
        assert (await rows(pool, scope))[1][:2] == ("assistant", "A reply.")
        assert (await (await client.get(path, headers=headers())).json())["waking"] == "off"


async def test_wake_frames_reach_idle_owner_sockets_and_reconnected_queue(db, core):
    pool, scope = db
    hold = core.holds[wake_context.WAKE_TASK] = asyncio.Event()
    core.before_reply[wake_context.WAKE_TASK] = [
        {"type": "question", "question_id": "not-allowed"},
        {"type": "approval_request", "approval_id": str(uuid4())},
        {"type": "builder_wait", "approval_id": str(uuid4()), "waiting": True},
        {"type": "tool_activity", "phase": "start", "tool": "wake_timer_list", "args": "{}"},
        {"type": "model_observation", "backend": "openai_codex", "model": "alias",
         "provider_reported_model": "actual", "billing": "subscription"},
        {"type": "model_usage", "backend": "openai_codex", "model": "actual", "available": True,
         "billing": "subscription", "input_tokens": 7, "output_tokens": 3, "total_tokens": 10},
    ]
    await seed_event(pool, scope)
    async with gateway(pool) as (client, worker):
        await core.next()
        async with await socket(client) as sender:
            await send(sender, scope, "Queued before reconnect.", request_id="queued-request")
            await receive(sender, "queued")
        async with await socket(client) as idle, await socket(client) as reconnected:
            async with asyncio.timeout(5):
                while len(worker.app_sockets.get("owner", ())) != 2:
                    await asyncio.sleep(0.01)
            for ws in (idle, reconnected):
                await ws.send_json({"type": "follow", "chats": [str(scope.conversation_id)]})
                await receive(ws, "following")
                assert (await receive(ws, "reply_so_far"))["turn_origin"] == "wake"
            hold.set()
            for ws in (idle, reconnected):
                frames = [await ws.receive_json(timeout=5) for _ in range(9)]
                assert [frames[i]["type"] for i in (5, 6)] == ["reply_so_far", "work_changed"]
                del frames[5:7]
                assert [frame["type"] for frame in frames] == [
                    "tool_activity", "model_observation", "model_usage", "chunk", "message_complete",
                    "chunk", "message_complete",
                ]
                assert [frame["turn_origin"] for frame in frames] == ["wake"] * 5 + ["owner"] * 2
                assert all(frame["conversation_id"] == str(scope.conversation_id) for frame in frames)
                assert frames[4]["message_id"] == str((await outcome(pool))["reply_message_id"])
                assert frames[5]["request_id"] == frames[6]["request_id"] == "queued-request"
                assert frames[6]["message_id"]
            report("WS frames", frames)


async def test_default_hourly_and_owner_epoch_budget_visible_and_reset(db, core):
    pool, scope = db
    await seed_event(pool, scope)
    statement = """INSERT INTO conversation_wake_turns
        (request_id,lane,owner,conversation_id,credential_epoch,policy_epoch,owner_activity_epoch,generation,
         session_fence,trigger_ids,reason,outcome,autonomous,charged,dispatched_at,settled_at,note_message_id,reply_message_id)
        SELECT gen_random_uuid(),$1,$2,$3,$4,0,0,-i,gen_random_uuid(),ARRAY[gen_random_uuid()],
               'wake','replied',TRUE,TRUE,clock_timestamp()-$5::interval,clock_timestamp(),
               gen_random_uuid(),gen_random_uuid()
        FROM generate_series($6::int,$7::int) AS i"""
    await pool.execute(statement, *scope.key, scope.credential_epoch, timedelta(minutes=1), 1, 60)
    path = f"/conversations/{scope.conversation_id}/waking"
    async with gateway(pool) as (client, worker):
        assert await worker._claim_wake() is None
        hourly = await (await client.get(path, headers=headers())).json()
        assert hourly["usage"]["starts_last_hour"] == 60 and hourly["next_eligible_at"]
        assert not core.calls
        await pool.execute("UPDATE conversation_wake_turns SET dispatched_at=clock_timestamp()-interval '61 minutes'")
        await pool.execute(statement, *scope.key, scope.credential_epoch, timedelta(minutes=61), 61, 199)
        worker.changed.set()
        await core.next()
        async with asyncio.timeout(5):
            while not await pool.fetchval("SELECT count(*) FROM messages WHERE role='assistant'"):
                await asyncio.sleep(0.02)
        paused = await (await client.get(path, headers=headers())).json()
        report("GET epoch pause", paused)
        assert paused["usage"]["starts_since_owner_activity"] == 200
        assert paused["waking"] == "off" and paused["pause_reason"] == "owner_epoch_limit"
        async with await socket(client) as ws:
            await send(ws, scope, "Builder report: Build\nsession: abc\noutcome: finished\n"
                                  "steps: 1 (0 failed)\n--- report ---\nAn automatic handoff.")
            await receive(ws, "message_complete")
            unchanged = await (await client.get(path, headers=headers())).json()
            assert unchanged["pause_reason"] == "owner_epoch_limit"
            await send(ws, scope, "A genuine owner message.")
            await receive(ws, "message_complete")
        reset = await (await client.get(path, headers=headers())).json()
        assert reset["waking"] == "on" and reset["usage"] == {
            "starts_last_hour": 0, "starts_since_owner_activity": 0,
        }


@pytest.mark.parametrize("live_phone", [False, True], ids=["idle-phone", "queued-phone-turn"])
async def test_phone_started_conversation_delivers_wake_once(db, core, tools, tmp_path, monkeypatch, live_phone):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "bobclaw-telegram"))
    from bobclaw_telegram import gateway_client
    from bobclaw_telegram.channel_state import ChannelState
    from bobclaw_telegram.phone_surface import Announcer, Gateway

    pool, scope = db
    state = ChannelState(tmp_path / "phone")
    pair, _ = state.pair()
    assert state.redeem(1234, pair)
    hold = core.holds[wake_context.WAKE_TASK] = asyncio.Event()
    queued_hold = core.holds["Live phone turn"] = asyncio.Event()
    monkeypatch.setattr(gateway_client, "get_access_token", AsyncMock(return_value=token_for(True)))
    sent = AsyncMock()
    try:
        async with gateway(pool) as (client, worker):
            phone = Gateway(SimpleNamespace(gateway=str(client.make_url("/")).rstrip("/")), state)
            installed = phone.for_chat(1234)
            identifier = await installed.create_conversation("Phone started")
            new_scope = replace(scope, conversation_id=UUID(identifier))
            context_token = timer_context.current.set(context(new_scope))
            task = None
            try:
                async def live_turn(text):
                    result = "".join([part async for part in installed.stream_turn(identifier, text)])
                    installed.delivered(identifier)
                    return result

                assert await live_turn("Start on the phone") == "A reply."
                await core.next()
                announcer = Announcer(state, phone, sent, "decide")
                await announcer.poll_once()
                sent.assert_not_called()
                timer = await set_timer("Send the timer answer to this phone.")
                await due(pool, timer)
                worker.changed.set()
                wake = await core.next()
                assert wake["source"] == "wake"
                if live_phone:
                    task = asyncio.create_task(live_turn("Live phone turn"))
                    async with asyncio.timeout(5):
                        while not await pool.fetchval("SELECT count(*) FROM conversation_owner_turn_queue"):
                            await asyncio.sleep(0.02)
                hold.set()
                wake_receipt = await outcome(pool)
                if live_phone:
                    await core.next()
                    await announcer.poll_once()
                    sent.assert_not_called()
                    queued_hold.set()
                    assert await asyncio.wait_for(task, 5) == "A reply."
                first_page = await installed.events(identifier, 0, state.since(1234))
                captured = [item for item in first_page["events"] if item["id"] == str(wake_receipt["reply_message_id"])]
                assert len(captured) == 1 and captured[0]["kind"] == "reply"
                await announcer.poll_once()
                await announcer.poll_once()
                sent.assert_awaited_once()
                assert sent.await_args.args[:2] == (1234, "A reply.")
                assert state.delivery(1234, "source:reply:" + str(wake_receipt["reply_message_id"]))[0]
                report("phone wake", {"live_phone": live_phone, "captured": captured[0], "delivered": sent.await_count})
            finally:
                timer_context.current.reset(context_token)
                if task is not None and not task.done():
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)
    finally:
        state.close()
