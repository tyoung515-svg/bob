"""Real WK2 DDL and transaction tests for a disposable WORKFLOW_TEST_POSTGRES_URL."""

import asyncio
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import timedelta
import json
import os
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
import pytest_asyncio

from postgres_schema import install_schema

from core.execution.models import ExecutionError
from core.execution.store import Store
from core.execution.wake_store import TimerSpec, WakeScope, WakeStore


ROOT = Path(__file__).resolve().parents[2]
MIGRATION = "2026-11-23_conversation_wakes.sql"
TURN_ADMISSION_MIGRATION = "2026-11-24_conversation_turn_admission.sql"
TABLES = {
    "conversation_wake_state", "conversation_wake_timers",
    "conversation_wake_events", "conversation_wake_turns",
}


def sql(path):
    return (ROOT / path).read_text(encoding="utf-8")


@asynccontextmanager
async def schema():
    url = os.environ.get("WORKFLOW_TEST_POSTGRES_URL")
    if not url:
        pytest.skip("WORKFLOW_TEST_POSTGRES_URL not configured; WK2 Postgres gate")
    import asyncpg

    admin = await asyncpg.connect(url)
    name = "wk2_" + uuid4().hex
    pool = None
    try:
        await admin.execute(f"CREATE SCHEMA {name}")

        async def configure(conn):
            await conn.execute(f"SET search_path TO {name}")

        pool = await asyncpg.create_pool(url, min_size=2, max_size=4, setup=configure)
        async with pool.acquire() as conn:
            await install_schema(conn)
        yield pool
    finally:
        if pool is not None:
            await pool.close()
        await admin.execute(f"DROP SCHEMA IF EXISTS {name} CASCADE")
        await admin.close()


async def seed_conversation(conn, owner="owner"):
    return await conn.fetchval("INSERT INTO conversations(user_id) VALUES ($1) RETURNING id", owner)


async def seed_run(conn, scope, run_id, *, status="running", topology="workflow/v1"):
    await conn.execute(
        """INSERT INTO agent_team_heads(lane,owner,id,revision) VALUES($1,$2,'test-team',1)
           ON CONFLICT DO NOTHING""", scope.lane, scope.owner,
    )
    await conn.execute(
        """INSERT INTO agent_team_versions(lane,owner,id,revision,actor,boundary,definition)
           VALUES($1,$2,'test-team',1,$2,'test','{}') ON CONFLICT DO NOTHING""",
        scope.lane, scope.owner,
    )
    await conn.execute(
        """INSERT INTO agent_runs(lane,owner,id,actor,boundary,run_authority,team,team_revision,
           snapshot,request,status,topology) VALUES($1,$2,$3,$2,'test','{}','test-team',1,'{}','{}',$4,$5)""",
        scope.lane, scope.owner, run_id, status, topology,
    )


async def insert_message(conn, scope, message_id, text):
    await conn.execute(
        """INSERT INTO messages(id,conversation_id,role,content)
           VALUES($1,$2,'assistant',$3)""", message_id, scope.conversation_id, text,
    )


@pytest.mark.parametrize("path", ["packaged_fresh", "core_upgrade"])
async def test_wake_migration_fresh_and_existing_db(path):
    async with schema() as pool:
        async with pool.acquire() as conn:
            migrations = sorted((ROOT / "migrations").glob("*.sql"))
            for migration in migrations:
                if path == "packaged_fresh" or migration.name not in {
                        MIGRATION, TURN_ADMISSION_MIGRATION, "2026-12-27_work_1.sql"}:
                    await conn.execute(migration.read_text(encoding="utf-8"))
            scope = WakeScope("lane", "owner", await seed_conversation(conn), 1)
            await seed_run(conn, scope, "old-run", status="completed")
            message = uuid4()
            await insert_message(conn, scope, message, "Historical workflow report")
            await conn.execute(
                """INSERT INTO workflow_report_outbox(lane,owner,run_id,report_digest,message_id,conversation_id,state)
                   VALUES($1,$2,'old-run','original-report',$4,$3,'delivered')""", *scope.key, message,
            )
        store = Store(pool, "lane")
        await store.initialize()
        await store.initialize()
        async with pool.acquire() as conn:
            tables = await conn.fetch("SELECT tablename FROM pg_tables WHERE schemaname=current_schema()")
            assert TABLES | {"channel_events", "workflow_children", "conversation_owner_turn_queue"} <= {
                row["tablename"] for row in tables}
            indexes = await conn.fetch(
                """SELECT indexname,indexdef FROM pg_indexes
                   WHERE schemaname=current_schema() AND tablename=ANY($1::text[])""", list(TABLES),
            )
            partial = {row["indexname"] for row in indexes if " WHERE " in row["indexdef"]}
            assert {
                "conversation_wake_timers_due", "conversation_wake_events_due",
                "conversation_wake_events_pending", "conversation_wake_events_pending_timer",
                "conversation_wake_turns_autonomous_starts",
            } <= partial
            assert await conn.fetchval("SELECT count(*) FROM conversation_wake_events") == 0
            report = await conn.fetchrow(
                """SELECT r.report_digest,r.state,m.content FROM workflow_report_outbox AS r
                   JOIN messages AS m ON m.id=r.message_id WHERE r.run_id='old-run'""",
            )
            assert tuple(report.values()) == ("original-report", "delivered", "Historical workflow report")


@pytest_asyncio.fixture
async def db():
    async with schema() as pool:
        await Store(pool, "lane").initialize()
        async with pool.acquire() as conn:
            scope = WakeScope("lane", "owner", await seed_conversation(conn), 1)
        yield SimpleNamespace(pool=pool, scope=scope, wakes=WakeStore())


@asynccontextmanager
async def tx(db):
    async with db.pool.acquire() as conn:
        async with conn.transaction():
            yield conn


async def enqueue(db, conn, *, key="run/one/finished", revision=1, pointer="artifact-one", scope=None):
    return await db.wakes.enqueue_event(
        conn, scope or db.scope, source_key=key, source_kind="workflow", source_id="run/one",
        source_revision=revision, refs={"report": pointer}, summary="The run finished.",
    )


async def create_timer(db, conn, key, spec=None):
    return await db.wakes.create_timer(
        conn, db.scope, request_key=key, creator_ref="owner-chat",
        spec=spec or TimerSpec("Follow up", after_seconds=5),
    )


async def make_due(conn, timer, seconds):
    return await conn.fetchval(
        """UPDATE conversation_wake_timers
           SET first_due_at=clock_timestamp()-$2::interval,next_due_at=clock_timestamp()-$2::interval
           WHERE id=$1 RETURNING next_due_at""", timer["id"], timedelta(seconds=seconds),
    )


async def allow_claim(conn, scope):
    await conn.execute(
        """UPDATE conversation_wake_events SET queued_at=clock_timestamp()-interval '5 seconds',
           due_at=LEAST(due_at,clock_timestamp()-interval '5 seconds')
           WHERE conversation_id=$1 AND state='pending'""", scope.conversation_id,
    )
    await conn.execute(
        """UPDATE conversation_wake_state SET available_at=clock_timestamp()-interval '5 seconds'
           WHERE conversation_id=$1""", scope.conversation_id,
    )


async def claim(db, conn, **kwargs):
    return await db.wakes.claim_ready(
        conn, db.scope.lane, credential_epochs={db.scope.owner: db.scope.credential_epoch}, **kwargs,
    )


async def test_wake_source_rollback_and_duplicate_commit(db):
    async with db.pool.acquire() as conn:
        with pytest.raises(RuntimeError, match="caller-owned"):
            await enqueue(db, conn)
        with pytest.raises(RuntimeError, match="rollback source"):
            async with conn.transaction():
                await seed_run(conn, db.scope, "rolled-back")
                await enqueue(db, conn)
                raise RuntimeError("rollback source")
        assert await conn.fetchval("SELECT count(*) FROM agent_runs") == 0
        assert await conn.fetchval("SELECT count(*) FROM conversation_wake_state") == 0
        assert await conn.fetchval("SELECT count(*) FROM conversation_wake_events") == 0
    async with tx(db) as conn:
        first = await enqueue(db, conn)
    async with tx(db) as conn:
        same = await enqueue(db, conn, pointer="ignored")
        assert same == first
        newer = await enqueue(db, conn, revision=2, pointer="artifact-two")
        assert newer["id"] == first["id"]
        assert json.loads(newer["refs"]) == {"report": "artifact-two"}
        assert await enqueue(db, conn) == newer
        other = replace(db.scope, conversation_id=await seed_conversation(conn))
        assert (await enqueue(db, conn, scope=other))["id"] != first["id"]
        with pytest.raises(ExecutionError, match="wake_conversation_not_found"):
            await enqueue(db, conn, scope=replace(db.scope, owner="different-owner"))
        assert await conn.fetchval("SELECT count(*) FROM conversation_wake_events") == 2


async def test_timer_admission_concurrent_cap_and_key_replay(db, monkeypatch):
    monkeypatch.setenv("BOB_WAKE_PENDING_TIMERS_PER_CONVERSATION", "1")
    async with tx(db) as conn:
        await db.wakes.lock_conversation(conn, db.scope)
    async with tx(db) as second_conn:
        second_pid = await second_conn.fetchval("SELECT pg_backend_pid()")
        async with tx(db) as first_conn:
            first_pid = await first_conn.fetchval("SELECT pg_backend_pid()")
            assert first_pid != second_pid
            timer = await create_timer(db, first_conn, "first")
            racer = asyncio.create_task(create_timer(db, second_conn, "second"))
            try:
                async with asyncio.timeout(5):
                    async with db.pool.acquire() as observer:
                        while first_pid not in await observer.fetchval("SELECT pg_blocking_pids($1)", second_pid):
                            assert not racer.done()
                            await asyncio.sleep(0.01)
            except BaseException:
                racer.cancel()
                await asyncio.gather(racer, return_exceptions=True)
                raise
        with pytest.raises(ExecutionError, match="wake_timer_cap"):
            await asyncio.wait_for(racer, 5)
    async with tx(db) as conn:
        replay = await create_timer(db, conn, timer["request_key"])
        assert replay == dict(timer, replayed=True)
        with pytest.raises(ExecutionError, match="idempotency_conflict"):
            await create_timer(db, conn, timer["request_key"], TimerSpec("Changed", after_seconds=5))
        listed = await db.wakes.list_timers(conn, db.scope, limit=1)
        assert [row["id"] for row in listed["items"]] == [timer["id"]]
        await db.wakes.cancel_timer(conn, db.scope, timer["id"])
        replacement = await create_timer(db, conn, "replacement")
        all_rows = await db.wakes.list_timers(conn, db.scope, limit=1, include_inactive=True)
        next_page = await db.wakes.list_timers(conn, db.scope, cursor=all_rows["next_cursor"], include_inactive=True)
        assert [all_rows["items"][0]["id"], next_page["items"][0]["id"]] == [timer["id"], replacement["id"]]


async def test_wake_receipt_survives_producer_replay(db):
    async with tx(db) as conn:
        event = await enqueue(db, conn)
        await allow_claim(conn, db.scope)
        batch = await claim(db, conn)
        assert batch["turn"]["trigger_ids"] == [event["id"]]
    request_id, message_id = batch["turn"]["request_id"], batch["turn"]["reply_message_id"]
    async with tx(db) as conn:
        assert (await db.wakes.mark_dispatched(conn, db.scope, request_id))["dispatch"]
        assert not (await db.wakes.mark_dispatched(conn, db.scope, request_id))["dispatch"]
        with pytest.raises(ExecutionError, match="wake_reply_message_required"):
            await db.wakes.settle_turn(conn, db.scope, request_id, outcome="replied")
    with pytest.raises(RuntimeError, match="rollback reply"):
        async with tx(db) as conn:
            await insert_message(conn, db.scope, message_id, "Wake reply")
            await db.wakes.settle_turn(conn, db.scope, request_id, outcome="replied")
            raise RuntimeError("rollback reply")
    async with tx(db) as conn:
        assert await conn.fetchval("SELECT count(*) FROM messages") == 0
        assert await conn.fetchval("SELECT outcome FROM conversation_wake_turns") == "claimed"
        assert await conn.fetchval("SELECT state FROM conversation_wake_events") == "claimed"
        await insert_message(conn, db.scope, message_id, "Wake reply")
        receipt = await db.wakes.settle_turn(conn, db.scope, request_id, outcome="replied")
    async with tx(db) as conn:
        replay = await enqueue(db, conn, revision=2, pointer="better-pointer")
        assert (replay["id"], replay["state"], replay["batch_request_id"]) == (event["id"], "consumed", request_id)
        assert json.loads(replay["refs"]) == {"report": "better-pointer"}
        assert await claim(db, conn) is None
        assert await db.wakes.settle_turn(conn, db.scope, request_id, outcome="replied") == receipt
        await conn.execute("DELETE FROM conversations WHERE id=$1", db.scope.conversation_id)
        assert await conn.fetchval("SELECT count(*) FROM conversation_wake_state") == 0
        assert await conn.fetchval("SELECT count(*) FROM conversation_wake_events") == 1
        assert await conn.fetchval("SELECT count(*) FROM conversation_wake_turns") == 1


async def test_wake_due_one_shot_uses_db_time_and_completes_after_ack(db, monkeypatch):
    monkeypatch.setenv("BOB_WAKE_PENDING_TIMERS_PER_CONVERSATION", "1")
    async with tx(db) as conn:
        timer = await create_timer(db, conn, "one-shot")
        assert await db.wakes.scan_due(conn, db.scope) == []
        due = await make_due(conn, timer, 90)
        assert (await db.wakes.due_conversations(conn, db.scope.lane))[0]["first_due"] == due
        changed, = await db.wakes.scan_due(conn, db.scope)
        event = changed["event"]
        assert event["scheduled_at"] == due < event["happened_at"]
        assert event["skipped_ticks"] == 0 and json.loads(event["refs"])["late"]
        assert await db.wakes.scan_due(conn, db.scope) == []
        with pytest.raises(ExecutionError, match="wake_timer_cap"):
            await create_timer(db, conn, "cannot-admit-yet")
        await allow_claim(conn, db.scope)
        batch = await claim(db, conn)
        turn = batch["turn"]
        failure = await db.wakes.settle_turn(
            conn, db.scope, turn["request_id"], outcome="failed", reason="provider raw text",
        )
        assert failure["failure_reason"] == "failed"
        assert await conn.fetchval("SELECT state FROM conversation_wake_timers WHERE id=$1", timer["id"]) == "finished"
        assert await conn.fetchval("SELECT state FROM conversation_wake_events WHERE id=$1", event["id"]) == "consumed"
        assert (await create_timer(db, conn, "now-fits"))["state"] == "scheduled"


async def test_wake_due_repeat_catches_up_once_and_coalesces_busy_ticks(db):
    async with tx(db) as conn:
        timer = await create_timer(db, conn, "repeat", TimerSpec("Repeat", after_seconds=5, every_seconds=30, max_fires=3))
        anchor = await make_due(conn, timer, 95)
        first, = await db.wakes.scan_due(conn, db.scope)
        event = first["event"]
        assert event["scheduled_at"] == anchor + timedelta(seconds=90)
        assert event["skipped_ticks"] == 3
        assert await conn.fetchval("SELECT next_due_at FROM conversation_wake_timers WHERE id=$1", timer["id"]) == (
            anchor + timedelta(seconds=120)
        )
        await conn.execute(
            "UPDATE conversation_wake_timers SET next_due_at=clock_timestamp()-interval '65 seconds' WHERE id=$1",
            timer["id"],
        )
        second, = await db.wakes.scan_due(conn, db.scope)
        latest = second["event"]
        assert (latest["id"], latest["source_key"], latest["skipped_ticks"]) == (event["id"], event["source_key"], 6)
        assert await conn.fetchval("SELECT occurrence_index FROM conversation_wake_timers WHERE id=$1", timer["id"]) == 1
        assert await conn.fetchval("SELECT count(*) FROM conversation_wake_events WHERE state='pending'") == 1


async def test_wake_due_repeat_count_uses_emitted_occurrences(db):
    async with tx(db) as conn:
        timer = await create_timer(db, conn, "count", TimerSpec("Repeat", after_seconds=5, every_seconds=30, max_fires=2))
        await make_due(conn, timer, 95)
        first, = await db.wakes.scan_due(conn, db.scope)
        assert first["event"]["skipped_ticks"] == 3 and first["reason"] is None
        await allow_claim(conn, db.scope)
        turn = (await claim(db, conn))["turn"]
        await db.wakes.settle_turn(conn, db.scope, turn["request_id"], outcome="suppressed")
        await conn.execute(
            "UPDATE conversation_wake_timers SET next_due_at=clock_timestamp()-interval '5 seconds' WHERE id=$1",
            timer["id"],
        )
        second, = await db.wakes.scan_due(conn, db.scope)
        assert second["event"]["id"] != first["event"]["id"]
        assert second["reason"] == "max_fires"
        row = await conn.fetchrow("SELECT state,next_due_at,occurrence_index FROM conversation_wake_timers WHERE id=$1", timer["id"])
        assert tuple(row.values()) == ("finished", None, 2)
        assert await db.wakes.scan_due(conn, db.scope) == []


async def test_wake_due_repeat_retires_by_time_finished_run_and_missing_run(db):
    async with tx(db) as conn:
        now = await conn.fetchval("SELECT clock_timestamp()")
        await seed_run(conn, db.scope, "finishes")
        await seed_run(conn, db.scope, "vanishes", topology="legacy")
        expiry = await create_timer(
            db, conn, "expires", TimerSpec("Expires", after_seconds=5, every_seconds=30, until_at=now + timedelta(hours=1)),
        )
        finished = await create_timer(
            db, conn, "finishes", TimerSpec("Finishes", after_seconds=5, every_seconds=30, run_kind="workflow", run_id="finishes"),
        )
        missing = await create_timer(
            db, conn, "vanishes", TimerSpec("Vanishes", after_seconds=5, every_seconds=30, run_kind="durable_run", run_id="vanishes"),
        )
        await make_due(conn, expiry, 60)
        await conn.execute("UPDATE conversation_wake_timers SET until_at=clock_timestamp()-interval '1 second' WHERE id=$1", expiry["id"])
        await conn.execute("UPDATE agent_runs SET status='completed' WHERE id='finishes'")
        await conn.execute("DELETE FROM agent_runs WHERE id='vanishes'")
        changed = await db.wakes.scan_due(conn, db.scope)
        assert {row["timer_id"]: row["reason"] for row in changed} == {
            expiry["id"]: "expired", finished["id"]: "condition_met", missing["id"]: "source_missing",
        }
        assert all(row["event"] is None for row in changed)
        assert await conn.fetchval("SELECT count(*) FROM conversation_wake_timers WHERE state='retired'") == 3
        assert await conn.fetchval("SELECT count(*) FROM conversation_wake_events") == 0
        already_finished = await create_timer(
            db, conn, "finished-at-create", TimerSpec("Done", after_seconds=5, every_seconds=30, run_kind="workflow", run_id="finishes"),
        )
        assert (already_finished["state"], already_finished["reason"]) == ("retired", "condition_met")


@pytest.mark.parametrize("running", [False, True], ids=["queued", "running"])
async def test_wake_cancel_timer_occurrence(db, running):
    async with tx(db) as conn:
        timer = await create_timer(db, conn, "cancel")
        await make_due(conn, timer, 60)
        await db.wakes.scan_due(conn, db.scope)
        await allow_claim(conn, db.scope)
        if running:
            batch = await claim(db, conn)
            request_id = batch["turn"]["request_id"]
            await db.wakes.mark_dispatched(conn, db.scope, request_id)
        result = await db.wakes.cancel_timer(conn, db.scope, timer["id"])
        assert result == dict(timer_id=timer["id"], state="cancelled", cancelled_pending=int(not running), already_running=running)
        assert (await db.wakes.cancel_timer(conn, db.scope, timer["id"]))["cancelled_pending"] == 0
        if running:
            assert (await db.wakes.settle_turn(conn, db.scope, request_id, outcome="interrupted"))["outcome"] == "interrupted"
            assert not (await db.wakes.cancel_timer(conn, db.scope, timer["id"]))["already_running"]
        else:
            assert await claim(db, conn) is None
        with pytest.raises(ExecutionError, match="wake_timer_not_found"):
            await db.wakes.cancel_timer(conn, db.scope, uuid4())


async def test_wake_two_workers_skip_locked_and_claim_once(db):
    async with tx(db) as conn:
        event = await enqueue(db, conn)
        await allow_claim(conn, db.scope)
    async with tx(db) as first_conn, tx(db) as second_conn:
        assert await first_conn.fetchval("SELECT pg_backend_pid()") != await second_conn.fetchval("SELECT pg_backend_pid()")
        first = await claim(db, first_conn)
        assert first["turn"]["trigger_ids"] == [event["id"]]
        assert await asyncio.wait_for(claim(db, second_conn), 3) is None
    async with tx(db) as conn:
        assert await claim(db, conn) is None
        assert await conn.fetchval("SELECT count(*) FROM conversation_wake_turns") == 1


async def test_wake_rate_hour_and_owner_epoch_persist_across_restart(db, monkeypatch):
    monkeypatch.setenv("BOB_WAKE_AUTONOMOUS_TURNS_PER_HOUR", "1")
    monkeypatch.setenv("BOB_WAKE_AUTONOMOUS_TURNS_PER_OWNER_EPOCH", "2")
    async with tx(db) as conn:
        await enqueue(db, conn)
        await allow_claim(conn, db.scope)
        first = (await claim(db, conn))["turn"]["request_id"]
        await db.wakes.mark_dispatched(conn, db.scope, first)
        await db.wakes.settle_turn(conn, db.scope, first, outcome="interrupted", reason="dispatch_unknown")
    db.wakes = WakeStore()
    async with tx(db) as conn:
        assert await db.wakes.rate_counts(conn, db.scope) == dict(starts_last_hour=1, starts_since_owner_activity=1)
        await enqueue(db, conn, key="next")
        await allow_claim(conn, db.scope)
        assert await claim(db, conn) is None
        await conn.execute(
            """UPDATE conversation_wake_turns SET dispatched_at=clock_timestamp()-interval '61 minutes'
               WHERE request_id=$1""", first,
        )
        assert await db.wakes.rate_counts(conn, db.scope) == dict(starts_last_hour=0, starts_since_owner_activity=1)
        second = (await claim(db, conn))["turn"]["request_id"]
        await db.wakes.mark_dispatched(conn, db.scope, second)
        await db.wakes.settle_turn(conn, db.scope, second, outcome="failed", reason="provider_unavailable")
    db.wakes = WakeStore()
    async with tx(db) as conn:
        assert await db.wakes.rate_counts(conn, db.scope) == dict(starts_last_hour=1, starts_since_owner_activity=2)
        assert (await db.wakes.list_timers(conn, db.scope))["pause_reason"] == "owner_epoch_limit"
        owner = await db.wakes.mark_owner_activity(conn, db.scope)
        assert owner["waking"] == "on" and owner["last_owner_at"] is not None
        assert await db.wakes.rate_counts(conn, db.scope) == dict(starts_last_hour=0, starts_since_owner_activity=0)
        await enqueue(db, conn, key="fold")
        fold = (await claim(db, conn, scope=db.scope, autonomous=False))["turn"]
        assert fold["reason"] == "owner_fold"
        assert not (await db.wakes.mark_dispatched(conn, db.scope, fold["request_id"]))["charged"]
        assert await db.wakes.rate_counts(conn, db.scope) == dict(starts_last_hour=0, starts_since_owner_activity=0)


async def test_wake_stop_resume_archive_rotation_and_source_retirement(db):
    async with tx(db) as conn:
        await seed_run(conn, db.scope, "run/one")
        run_timer = await create_timer(
            db, conn, "run-based", TimerSpec("Remind", after_seconds=5, every_seconds=30, run_kind="workflow", run_id="run/one"),
        )
        await enqueue(db, conn)
        await conn.execute("DELETE FROM agent_runs WHERE id='run/one'")
        assert await db.wakes.retire_missing_source(conn, db.scope, source_kind="workflow", source_id="run/one") == 1
        assert await conn.fetchval("SELECT reason FROM conversation_wake_timers WHERE id=$1", run_timer["id"]) == "source_missing"
        timer = await create_timer(db, conn, "pause")
        await make_due(conn, timer, 60)
        queued = (await db.wakes.scan_due(conn, db.scope))[0]["event"]
        stopped = await db.wakes.set_waking(conn, db.scope, enabled=False)
        assert stopped["pause_reason"] == "manual_stop"
        assert (await db.wakes.mark_owner_activity(conn, db.scope))["waking"] == "off"
        assert (await db.wakes.list_timers(conn, db.scope))["items"][0]["state"] == "paused"
        assert await conn.fetchval("SELECT state FROM conversation_wake_events WHERE id=$1", queued["id"]) == "suppressed"
        resumed = await db.wakes.set_waking(conn, db.scope, enabled=True)
        assert resumed["waking"] == "on" and resumed["owner_activity_epoch"] == stopped["owner_activity_epoch"] + 2
        restaged = (await db.wakes.scan_due(conn, db.scope))[0]["event"]
        assert restaged["id"] != queued["id"]
        await allow_claim(conn, db.scope)
        active = (await claim(db, conn))["turn"]
        rotated = replace(db.scope, credential_epoch=2)
        assert await db.wakes.retire_credential_epoch(conn, rotated)
        assert await conn.fetchval("SELECT outcome FROM conversation_wake_turns WHERE request_id=$1", active["request_id"]) == "interrupted"
        with pytest.raises(ExecutionError, match="credential_epoch_changed"):
            await enqueue(db, conn, key="stale-epoch")
        live = await enqueue(db, conn, key="next-epoch", scope=rotated)
        await conn.execute("UPDATE conversations SET is_archived=TRUE WHERE id=$1", db.scope.conversation_id)
        assert await db.wakes.retire_conversation(conn, rotated)
        assert await conn.fetchval("SELECT last_reason FROM conversation_wake_events WHERE id=$1", live["id"]) == "archived"
        with pytest.raises(ExecutionError, match="wake_conversation_not_found"):
            await enqueue(db, conn, key="archived", scope=rotated)
