"""Transactional wake storage for verified callers.

Mutations use the caller's open transaction on one connection. Acquire source
rows first, then the conversation and its wake state, then wake child rows.
Lane scans and claims lock at most one conversation per transaction and read
run predicates without taking source locks. Dispatch happens after commit.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import json
from uuid import UUID, uuid4, uuid5

from .limits import value
from .models import TERMINAL, ExecutionError, canonical, digest, integer


WORKFLOW_TERMINAL = TERMINAL | {"stopped", "expired", "blocked", "unknown"}
FAILURE_REASONS = frozenset({
    "archived", "scope_changed", "credential_epoch_changed", "source_missing",
    "provider_unavailable", "invalid_pin", "dispatch_unknown", "cancelled",
    "retry_exhausted", "interrupted", "suppressed", "failed",
})
SCOPE = "lane=$1 AND owner=$2 AND conversation_id=$3"


@dataclass(frozen=True)
class WakeScope:
    lane: str
    owner: str
    conversation_id: UUID
    credential_epoch: int

    @property
    def key(self):
        return self.lane, self.owner, self.conversation_id


@dataclass(frozen=True)
class TimerSpec:
    note: str
    after_seconds: int | None = None
    at: datetime | None = None
    every_seconds: int | None = None
    until_at: datetime | None = None
    max_fires: int | None = None
    run_kind: str | None = None
    run_id: str | None = None


@dataclass(frozen=True)
class TimerTick:
    scheduled_at: datetime | None
    next_due_at: datetime | None = None
    skipped_ticks: int = 0
    reason: str | None = None


def _utc(timestamp):
    if timestamp is None:
        return None
    if timestamp.utcoffset() is None:
        raise ExecutionError("timer_timezone_required")
    try:
        return timestamp.astimezone(timezone.utc)
    except OverflowError:
        raise ExecutionError("timer_time_overflow") from None


def timer_payload_digest(spec):
    """Hash the requested schedule, independent of the DB clock and offset spelling."""
    at = _utc(spec.at)
    until = _utc(spec.until_at)
    return digest({
        "note": spec.note, "after_seconds": spec.after_seconds,
        "at": at.isoformat() if at is not None else None,
        "every_seconds": spec.every_seconds, "max_fires": spec.max_fires,
        "until_at": until.isoformat() if until is not None else None,
        "until_run_terminal": [spec.run_kind, spec.run_id],
    })


def timer_tick(now, next_due_at, *, every_seconds=None, until_at=None,
               max_fires=None, occurrence_index=0, run_state=None, pending=False):
    """Return the latest due tick and the next anchored time, with no elapsed loop."""
    if run_state in {"condition_met", "source_missing"}:
        return TimerTick(None, reason=run_state)
    if until_at is not None and now > until_at:
        return TimerTick(None, reason="expired")
    if max_fires is not None and occurrence_index >= max_fires:
        return TimerTick(None, reason="max_fires")
    if now < next_due_at:
        return TimerTick(None, next_due_at)
    if every_seconds is None:
        return TimerTick(next_due_at)
    # Integer timedelta arithmetic preserves subsecond anchors.
    elapsed_seconds = (now - next_due_at) // timedelta(seconds=1)
    skipped = elapsed_seconds // every_seconds
    scheduled = next_due_at + timedelta(seconds=skipped * every_seconds)
    if max_fires is not None and occurrence_index + int(not pending) >= max_fires:
        return TimerTick(scheduled, skipped_ticks=skipped, reason="max_fires")
    try:
        future = scheduled + timedelta(seconds=every_seconds)
    except OverflowError:
        return TimerTick(scheduled, skipped_ticks=skipped, reason="time_overflow")
    if until_at is not None and future > until_at:
        return TimerTick(scheduled, skipped_ticks=skipped, reason="expired")
    return TimerTick(scheduled, future, skipped)


def turn_message_id(request_id, segment):
    """Stable message ID for the note, final reply or any named continuation segment."""
    return uuid5(request_id, "wake/" + segment)


def clip_note(text, max_bytes):
    """Keep complete UTF-8 characters when the batch envelope has less space."""
    return text.encode("utf-8")[:max_bytes].decode("utf-8", errors="ignore")


def _event_header_bytes(source_key, source_kind, source_id, encoded_refs):
    return sum(len(part.encode("utf-8")) for part in (source_key, source_kind, source_id, encoded_refs))


def event_reference(event):
    return {
        "event_id": str(event["id"]), "kind": event["source_kind"], "source_id": event["source_id"],
        "revision": event["source_revision"], "refs": json.loads(event["refs"]),
    }


def batch_note(events, remaining):
    return canonical({
        "events": [_event_note(event, event["summary"]) for event in events],
        "remaining": remaining,
    })


def time_text(timestamp):
    return timestamp.astimezone(timezone.utc).isoformat().replace("+00:00", "Z") if timestamp is not None else None


def repeat_fields(timer):
    if timer["every_seconds"] is None:
        return None
    result = {"every_seconds": timer["every_seconds"]}
    if timer["until_at"] is not None:
        result["until_at"] = time_text(timer["until_at"])
    if timer["max_fires"] is not None:
        result["max_fires"] = timer["max_fires"]
    if timer["run_id"] is not None:
        result["until_run_terminal"] = {"kind": timer["run_kind"], "id": timer["run_id"]}
    return result


def _event_note(event, summary):
    if event["source_kind"] != "timer" or event["scheduled_at"] is None:
        return dict(event_reference(event), summary=summary)
    refs = json.loads(event["refs"])
    note = {
        "version": 1, "kind": "timer_due",
        "source": {"kind": "timer", "id": event["source_id"], "occurrence": refs["occurrence"]},
        "state": "due", "scheduled_at": time_text(event["scheduled_at"]),
        "observed_at": time_text(event["happened_at"]), "late": refs["late"],
        "late_reason": refs.get("late_reason", "overdue" if refs["late"] else None),
        "skipped_ticks": event["skipped_ticks"], "agent_note": summary, "repeat": refs.get("repeat"),
    }
    condition = (note["repeat"] or {}).get("until_run_terminal")
    if condition and condition["kind"] == "workflow":
        note["inspect"] = {"tool": "workflow_run_status", "args": {"run_id": condition["id"]}}
    return note


def fit_summary(summary, space):
    """Fit the escaped JSON string content without cutting a character or escape."""
    if len(canonical(summary)) - 2 <= space:
        return summary
    low, high = 0, len(summary)
    while low < high:
        middle = (low + high + 1) // 2
        if len(canonical(summary[:middle])) - 2 <= space:
            low = middle
        else:
            high = middle - 1
    return summary[:low]


def _require_transaction(conn):
    if not conn.is_in_transaction():
        raise RuntimeError("wake mutation requires a caller-owned transaction")


def _check_timer(spec):
    if (spec.after_seconds is None) == (spec.at is None):
        raise ExecutionError("timer_schedule_required")
    if spec.after_seconds is not None:
        if type(spec.after_seconds) is int and spec.after_seconds < 5:
            raise ExecutionError("timer_delay_too_short")
        integer(spec.after_seconds, 5)
    if spec.every_seconds is not None:
        if type(spec.every_seconds) is int and spec.every_seconds < 30:
            raise ExecutionError("timer_repeat_too_short")
        integer(spec.every_seconds, 30)
    if spec.max_fires is not None:
        integer(spec.max_fires)
    if (spec.run_kind is None) != (spec.run_id is None):
        raise ExecutionError("invalid_timer_run_condition")
    if spec.run_kind is not None and (spec.run_kind not in {"workflow", "durable_run"} or not spec.run_id):
        raise ExecutionError("invalid_timer_run_condition")
    has_end = any(x is not None for x in (spec.until_at, spec.max_fires, spec.run_id))
    if (spec.every_seconds is not None) != has_end:
        raise ExecutionError("timer_repeat_end_required")


class WakeStore:
    async def workflow_origin(self, conn, scope, project_id):
        """Lock and verify the workflow's admission-time conversation scope."""
        conversation = await self._conversation(conn, scope)
        if conversation['project_id'] != project_id:
            return False
        await self.lock_conversation(conn, scope)
        return True

    async def _conversation(self, conn, scope, *, allow_archived=False):
        _require_transaction(conn)
        conversation = await conn.fetchrow(
            """SELECT project_id, is_archived FROM conversations
               WHERE id=$1 AND user_id=$2 FOR NO KEY UPDATE""",
            scope.conversation_id, scope.owner,
        )
        if conversation is None or (conversation["is_archived"] and not allow_archived):
            raise ExecutionError("wake_conversation_not_found", 404)
        return conversation

    async def lock_conversation(self, conn, scope):
        """Lazily initialize verified scope and hold its lock for this transaction."""
        conversation = await self._conversation(conn, scope)
        await conn.execute(
            """INSERT INTO conversation_wake_state (lane,owner,conversation_id,credential_epoch,project_id)
               VALUES ($1,$2,$3,$4,$5) ON CONFLICT (lane,owner,conversation_id) DO NOTHING""",
            *scope.key, scope.credential_epoch, conversation["project_id"],
        )
        state = await conn.fetchrow(
            f"SELECT * FROM conversation_wake_state WHERE {SCOPE} FOR UPDATE", *scope.key,
        )
        if state["credential_epoch"] != scope.credential_epoch:
            raise ExecutionError("credential_epoch_changed", 403)
        if state["project_id"] != conversation["project_id"]:
            raise ExecutionError("wake_scope_changed", 409)
        return state

    async def enqueue_event(self, conn, scope, *, source_key, source_kind, source_id,
                            source_revision, refs, summary="", happened_at=None, due_at=None):
        """Enqueue in the producer transaction. Only a newer revision updates a pointer."""
        await self.lock_conversation(conn, scope)
        if source_kind == "timer":
            raise ExecutionError("reserved_wake_source_kind")
        return await self._enqueue(
            conn, scope, source_key, source_kind, source_id, source_revision,
            refs, summary, _utc(happened_at), _utc(due_at),
        )

    async def _enqueue(self, conn, scope, source_key, source_kind, source_id, source_revision,
                       refs, summary, happened_at, due_at, *, timer_id=None, scheduled_at=None, skipped=0):
        if not isinstance(refs, dict):
            raise ExecutionError("invalid_wake_references")
        encoded = canonical(refs)
        if timer_id is None and (
            _event_header_bytes(source_key, source_kind, source_id, encoded) + len(summary.encode("utf-8"))
            > value("wake.turn_note_bytes")
        ):
            raise ExecutionError("wake_event_too_large")
        row = await conn.fetchrow(
            """INSERT INTO conversation_wake_events AS e
               (lane,owner,conversation_id,id,credential_epoch,source_key,source_kind,source_id,
                source_revision,refs,summary,happened_at,due_at,timer_id,scheduled_at,skipped_ticks)
               VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10::jsonb,$11,COALESCE($12,clock_timestamp()),
                       COALESCE($13,$12,clock_timestamp()),$14,$15,$16)
               ON CONFLICT (lane,owner,conversation_id,source_key) DO UPDATE
               SET source_revision=EXCLUDED.source_revision, refs=EXCLUDED.refs,
                   summary=CASE WHEN e.state='pending' THEN EXCLUDED.summary ELSE e.summary END
               WHERE e.source_kind=EXCLUDED.source_kind AND e.source_id=EXCLUDED.source_id
                 AND e.credential_epoch=EXCLUDED.credential_epoch AND e.source_revision<EXCLUDED.source_revision
               RETURNING *""",
            *scope.key, uuid4(), scope.credential_epoch, source_key, source_kind, source_id,
            source_revision, encoded, summary, happened_at, due_at, timer_id, scheduled_at, skipped,
        )
        if row is None:
            row = await conn.fetchrow(
                f"SELECT * FROM conversation_wake_events WHERE {SCOPE} AND source_key=$4",
                *scope.key, source_key,
            )
            if (row["source_kind"], row["source_id"]) != (source_kind, source_id):
                raise ExecutionError("wake_source_key_conflict", 409)
        return dict(row)

    async def _run_condition(self, conn, scope, kind, run_id):
        if run_id is None:
            return None
        run = await conn.fetchrow(
            "SELECT status,topology FROM agent_runs WHERE lane=$1 AND owner=$2 AND id=$3",
            scope.lane, scope.owner, run_id,
        )
        if run is None or (run["topology"] == "workflow/v1") != (kind == "workflow"):
            return "source_missing"
        terminal = WORKFLOW_TERMINAL if kind == "workflow" else TERMINAL
        return "condition_met" if run["status"] in terminal else None

    async def create_timer(self, conn, scope, *, request_key, creator_ref, spec):
        """Check key replay before current limits and persist before releasing the cap lock."""
        state = await self.lock_conversation(conn, scope)
        request_digest = timer_payload_digest(spec)
        existing = await conn.fetchrow(
            f"SELECT * FROM conversation_wake_timers WHERE {SCOPE} AND request_key=$4",
            *scope.key, request_key,
        )
        if existing is not None:
            if existing["credential_epoch"] != scope.credential_epoch:
                raise ExecutionError("credential_epoch_changed", 403)
            if existing["request_digest"] != request_digest or existing["creator_ref"] != creator_ref:
                raise ExecutionError("idempotency_conflict", 409)
            return dict(existing, replayed=True)

        _check_timer(spec)
        note_limit = value("wake.timer_note_bytes")
        try:
            note_bytes = len(spec.note.encode("utf-8"))
        except UnicodeEncodeError:
            raise ExecutionError("invalid_timer_note") from None
        if not spec.note.strip() or "\x00" in spec.note or note_bytes > note_limit:
            raise ExecutionError("invalid_timer_note")
        now = await conn.fetchval("SELECT clock_timestamp()")
        try:
            first_due = _utc(spec.at) if spec.at is not None else now + timedelta(seconds=spec.after_seconds)
        except OverflowError:
            raise ExecutionError("timer_time_overflow") from None
        if first_due <= now:
            raise ExecutionError("time_in_past")
        if first_due - now < timedelta(seconds=5):
            raise ExecutionError("timer_delay_too_short")
        until = _utc(spec.until_at)
        reason = await self._run_condition(conn, scope, spec.run_kind, spec.run_id)
        if reason == "source_missing":
            raise ExecutionError(reason, 404)
        if until is not None and first_due > until:
            reason = reason or "expired"
        count = await conn.fetchval(
            f"""SELECT count(*) FROM conversation_wake_timers AS t WHERE {SCOPE}
                AND (state IN ('scheduled','paused','staged') OR
                  (every_seconds IS NULL AND EXISTS (SELECT FROM conversation_wake_events AS e
                   WHERE (e.lane,e.owner,e.conversation_id,e.timer_id)=(t.lane,t.owner,t.conversation_id,t.id)
                     AND e.state='claimed')))""",
            *scope.key,
        )
        if reason is None and count >= value("wake.pending_timers_per_conversation"):
            raise ExecutionError("wake_timer_cap", 409)
        timer_state = "retired" if reason else "scheduled" if state["waking"] == "on" else "paused"
        row = await conn.fetchrow(
            """INSERT INTO conversation_wake_timers
               (lane,owner,conversation_id,id,credential_epoch,policy_epoch,creator_ref,request_key,
                request_digest,note,note_limit_bytes,first_due_at,next_due_at,every_seconds,until_at,
                max_fires,run_kind,run_id,state,reason)
               VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14,$15,$16,$17,$18,$19,$20)
               RETURNING *""",
            *scope.key, uuid4(), scope.credential_epoch, state["policy_epoch"], creator_ref,
            request_key, request_digest, spec.note, note_limit, first_due, None if reason else first_due,
            spec.every_seconds, until, spec.max_fires, spec.run_kind, spec.run_id,
            timer_state, reason or state["pause_reason"],
        )
        return dict(row, replayed=False)

    async def list_timers(self, conn, scope, *, cursor=None, limit=50, include_inactive=False):
        """Page a verified conversation, with control state and current queue size."""
        state = await self.lock_conversation(conn, scope)
        rows = await conn.fetch(
            f"""SELECT t.*, fire.fire_event_id, fire.fire_scheduled_at, fire.fire_state
                FROM conversation_wake_timers t
                LEFT JOIN LATERAL (
                    SELECT e.id AS fire_event_id, e.scheduled_at AS fire_scheduled_at, e.state AS fire_state
                    FROM conversation_wake_events e
                    WHERE (e.lane,e.owner,e.conversation_id,e.timer_id)=(t.lane,t.owner,t.conversation_id,t.id)
                    ORDER BY e.source_revision DESC LIMIT 1
                ) fire ON true
                WHERE {SCOPE}
                AND ($4 OR state IN ('scheduled','paused','staged'))
                AND ($5::timestamptz IS NULL OR (created_at,id)>($5,$6::uuid))
                ORDER BY created_at,id LIMIT $7""",
            *scope.key, include_inactive, *(cursor or (None, None)), integer(limit, 1, 500) + 1,
        )
        next_cursor = (rows[limit - 1]["created_at"], rows[limit - 1]["id"]) if len(rows) > limit else None
        pending = await conn.fetchval(
            f"SELECT count(*) FROM conversation_wake_events WHERE {SCOPE} AND state='pending'", *scope.key,
        )
        return dict(items=[dict(row) for row in rows[:limit]], next_cursor=next_cursor,
                    waking=state["waking"], pause_reason=state["pause_reason"], pending_count=pending,
                    revision=state["policy_epoch"])

    async def cancel_timer(self, conn, scope, timer_id):
        """Cancel future and pending occurrences, leaving an admitted turn intact."""
        await self.lock_conversation(conn, scope)
        timer = await conn.fetchrow(
            f"SELECT * FROM conversation_wake_timers WHERE {SCOPE} AND id=$4", *scope.key, timer_id,
        )
        if timer is None:
            raise ExecutionError("wake_timer_not_found", 404)
        removed = await conn.fetchval(
            f"""WITH cancelled AS (UPDATE conversation_wake_events SET state='suppressed',last_reason='cancelled'
                WHERE {SCOPE} AND timer_id=$4 AND state='pending' RETURNING 1)
                SELECT count(*) FROM cancelled""",
            *scope.key, timer_id,
        )
        running = await conn.fetchval(
            f"""SELECT EXISTS (SELECT FROM conversation_wake_events
                WHERE {SCOPE} AND timer_id=$4 AND state='claimed')""",
            *scope.key, timer_id,
        )
        await conn.execute(
            f"""UPDATE conversation_wake_timers SET state='cancelled',reason='cancelled',next_due_at=NULL
                WHERE {SCOPE} AND id=$4 AND state<>'cancelled'""",
            *scope.key, timer_id,
        )
        return dict(timer_id=timer_id, state="cancelled", cancelled_pending=removed, already_running=running)

    async def due_conversations(self, conn, lane, *, limit=50):
        """Return candidate keys from the lane due index for fresh authority resolution."""
        rows = await conn.fetch(
            """SELECT t.owner,t.conversation_id,min(t.next_due_at) AS first_due
               FROM conversation_wake_timers AS t JOIN conversation_wake_state AS s
                 USING (lane,owner,conversation_id)
               JOIN conversations AS c ON c.id=t.conversation_id
               WHERE t.lane=$1 AND t.state='scheduled' AND t.next_due_at<=statement_timestamp()
                 AND s.waking='on' AND t.credential_epoch=s.credential_epoch
                 AND c.user_id=t.owner AND c.is_archived IS NOT TRUE
                 AND c.project_id IS NOT DISTINCT FROM s.project_id
               GROUP BY t.owner,t.conversation_id ORDER BY first_due,t.owner,t.conversation_id LIMIT $2""",
            lane, integer(limit, 1, 500),
        )
        return [dict(row) for row in rows]

    async def _end_reason(self, conn, scope, timer, now):
        if timer["until_at"] is not None and now > timer["until_at"]:
            return "expired"
        return await self._run_condition(conn, scope, timer["run_kind"], timer["run_id"])

    async def _retire_timer(self, conn, scope, timer_id, reason):
        await conn.execute(
            f"""UPDATE conversation_wake_timers SET state='retired',reason=$5,next_due_at=NULL
                WHERE {SCOPE} AND id=$4 AND state IN ('scheduled','paused','staged','finished')""",
            *scope.key, timer_id, reason,
        )
        await conn.execute(
            f"""UPDATE conversation_wake_events SET state='suppressed',last_reason=$5
                WHERE {SCOPE} AND timer_id=$4 AND state='pending'""",
            *scope.key, timer_id, reason,
        )

    async def scan_due(self, conn, scope, *, limit=50, startup_at=None):
        """Scan one verified conversation by DB time, under its admission lock."""
        limit = integer(limit, 1, 500)
        state = await self.lock_conversation(conn, scope)
        if state["waking"] == "off":
            return []
        now = await conn.fetchval("SELECT clock_timestamp()")
        timers = await conn.fetch(
            f"""SELECT * FROM conversation_wake_timers AS t WHERE {SCOPE} AND credential_epoch=$4
                AND ((state='scheduled' AND next_due_at<=$5) OR
                    (every_seconds IS NOT NULL AND (until_at IS NOT NULL OR run_id IS NOT NULL) AND
                      (state='scheduled' OR EXISTS (SELECT FROM conversation_wake_events AS e
                        WHERE (e.lane,e.owner,e.conversation_id,e.timer_id)=(t.lane,t.owner,t.conversation_id,t.id)
                          AND e.state='pending'))))
                ORDER BY CASE WHEN next_due_at<=$5 THEN 0 ELSE 1 END,next_due_at,id""",
            *scope.key, scope.credential_epoch, now,
        )
        changed = []
        for timer in timers:
            if len(changed) >= limit:
                break
            reason = await self._end_reason(conn, scope, timer, now)
            if reason:
                await self._retire_timer(conn, scope, timer["id"], reason)
                changed.append(dict(timer_id=timer["id"], reason=reason, event=None))
            elif timer["state"] == "scheduled" and timer["next_due_at"] <= now:
                changed.append(await self._stage_timer(conn, scope, timer, now, startup_at))
        return changed

    async def _stage_timer(self, conn, scope, timer, now, startup_at):
        timer_id = timer["id"]
        pending = await conn.fetchrow(
            f"""SELECT id FROM conversation_wake_events
                WHERE {SCOPE} AND timer_id=$4 AND state='pending'""",
            *scope.key, timer_id,
        )
        tick = timer_tick(
            now, timer["next_due_at"], every_seconds=timer["every_seconds"], until_at=timer["until_at"],
            max_fires=timer["max_fires"], occurrence_index=timer["occurrence_index"], pending=pending is not None,
        )
        occurrence = timer["occurrence_index"] + int(pending is None)
        late_reason = None
        if timer["reason"] == "manual_stop":
            late_reason = "waking_was_stopped"
        elif startup_at is not None and timer["next_due_at"] <= startup_at:
            late_reason = "runtime_was_down"
        if late_reason is None and (now - tick.scheduled_at >= timedelta(seconds=1) or tick.skipped_ticks):
            late_reason = "overdue"
        repeat = repeat_fields(timer)
        if repeat is not None:
            repeat["next_due_at"] = time_text(tick.next_due_at)
        refs = {"occurrence": occurrence, "late": late_reason is not None,
                "late_reason": late_reason, "repeat": repeat}
        if pending is None:
            event = await self._enqueue(
                conn, scope, f"timer/{timer_id}/{occurrence}", "timer", str(timer_id), occurrence,
                refs, timer["note"], now, tick.scheduled_at, timer_id=timer_id,
                scheduled_at=tick.scheduled_at, skipped=tick.skipped_ticks,
            )
        else:
            event = dict(await conn.fetchrow(
                f"""UPDATE conversation_wake_events SET happened_at=$5,due_at=$6,scheduled_at=$6,
                    skipped_ticks=skipped_ticks+$7,refs=$8::jsonb WHERE {SCOPE} AND id=$4 RETURNING *""",
                *scope.key, pending["id"], now, tick.scheduled_at, tick.skipped_ticks + 1, canonical(refs),
            ))
        state = "scheduled" if tick.next_due_at is not None else "finished" if timer["every_seconds"] else "staged"
        await conn.execute(
            f"""UPDATE conversation_wake_timers SET next_due_at=$5,occurrence_index=$6,
                last_fired_at=$7,state=$8,reason=$9 WHERE {SCOPE} AND id=$4""",
            *scope.key, timer_id, tick.next_due_at, occurrence, now, state, tick.reason,
        )
        return dict(timer_id=timer_id, reason=tick.reason, event=event)

    async def rate_counts(self, conn, scope):
        """Count charged dispatches within the current, durable owner activity epoch."""
        row = await conn.fetchrow(
            """SELECT count(t.request_id) AS starts_since_owner_activity,
                      count(t.request_id) FILTER (WHERE t.dispatched_at>statement_timestamp()-interval '1 hour')
                        AS starts_last_hour
               FROM conversation_wake_state AS s LEFT JOIN conversation_wake_turns AS t
                 ON (t.lane,t.owner,t.conversation_id,t.owner_activity_epoch)=
                    (s.lane,s.owner,s.conversation_id,s.owner_activity_epoch) AND t.charged
               WHERE s.lane=$1 AND s.owner=$2 AND s.conversation_id=$3 AND s.credential_epoch=$4""",
            *scope.key, scope.credential_epoch,
        )
        return dict(row)

    async def claim_ready(self, conn, lane, *, credential_epochs, scope=None, autonomous=True, gateway_id=None):
        """Claim one conversation and persist its batch receipt before dispatch.

        credential_epochs maps verified owners to their current epochs. A scoped
        owner fold can take pending notes without autonomous debounce or charge.
        """
        _require_transaction(conn)
        if scope is not None and (scope.lane != lane or credential_epochs.get(scope.owner) != scope.credential_epoch):
            raise ExecutionError("wake_scope_changed", 403)
        if not autonomous and scope is None:
            raise ValueError("an owner fold requires an explicit wake scope")
        if autonomous and gateway_id is not None:
            # Count and reserve lane capacity in the same short transaction.
            await conn.execute("SELECT pg_advisory_xact_lock(hashtextextended('wake-lane:' || $1, 0))", lane)
            active = await conn.fetchval(
                """SELECT count(*) FROM conversation_wake_state s JOIN conversation_wake_turns t
                       ON t.request_id=s.active_request_id
                   WHERE s.lane=$1 AND t.autonomous""", lane,
            )
            if active >= value("wake.concurrent_turns_per_lane"):
                return None
        now = await conn.fetchval("SELECT clock_timestamp()")
        max_debounce = (now - datetime.min.replace(tzinfo=timezone.utc)) // timedelta(seconds=1)
        debounce = min(value("wake.coalesce_seconds"), max_debounce) if autonomous else 0
        ready_before = now - timedelta(seconds=debounce)
        state = await conn.fetchrow(
            """SELECT s.* FROM conversations AS c JOIN conversation_wake_state AS s ON c.id=s.conversation_id
               JOIN LATERAL (
                   SELECT min(GREATEST(e.due_at,e.queued_at,e.retry_at)) AS ready
                   FROM conversation_wake_events AS e
                   WHERE (e.lane,e.owner,e.conversation_id,e.credential_epoch)=
                         (s.lane,s.owner,s.conversation_id,s.credential_epoch) AND e.state='pending'
               ) AS candidate ON candidate.ready<=$3
               WHERE s.lane=$1 AND c.user_id=s.owner AND c.is_archived IS NOT TRUE
                 AND c.project_id IS NOT DISTINCT FROM s.project_id
                 AND s.credential_epoch=($2::jsonb->>s.owner)::bigint AND s.waking='on'
                 AND s.active_request_id IS NULL
                  AND (NOT $4 OR NOT EXISTS (
                      SELECT FROM conversation_owner_turn_queue q
                      WHERE (q.lane,q.owner,q.conversation_id)=(s.lane,s.owner,s.conversation_id)))
                 AND (NOT $4 OR s.available_at<=$3)
                 AND (NOT $4 OR (SELECT count(*) FROM conversation_wake_turns AS t
                      WHERE (t.lane,t.owner,t.conversation_id,t.owner_activity_epoch)=
                            (s.lane,s.owner,s.conversation_id,s.owner_activity_epoch)
                        AND t.charged AND t.dispatched_at>$7::timestamptz-interval '1 hour')<$8)
                 AND ($5::uuid IS NULL OR (c.id=$5 AND s.owner=$6))
               ORDER BY candidate.ready,s.conversation_id LIMIT 1
               FOR NO KEY UPDATE OF c SKIP LOCKED FOR UPDATE OF s SKIP LOCKED""",
            lane, canonical(credential_epochs), ready_before, autonomous,
            scope.conversation_id if scope else None, scope.owner if scope else None,
            now, value("wake.autonomous_turns_per_hour"),
        )
        if state is None:
            return None
        scope = WakeScope(lane, state["owner"], state["conversation_id"], state["credential_epoch"])
        if autonomous:
            rate = await self.rate_counts(conn, scope)
            if rate["starts_since_owner_activity"] >= value("wake.autonomous_turns_per_owner_epoch"):
                await self._pause_for_rate(conn, scope)
                return None
        events = await conn.fetch(
            f"""SELECT * FROM conversation_wake_events WHERE {SCOPE} AND credential_epoch=$4
                AND state='pending' AND GREATEST(due_at,queued_at,retry_at)<=$5
                ORDER BY GREATEST(due_at,queued_at,retry_at),id""",
            *scope.key, scope.credential_epoch, ready_before,
        )
        selected, used, remaining = [], 0, 0
        # Account for the actual signed note, including JSON escapes, delimiters
        # and the largest possible remaining count for this scan.
        cap = value("wake.turn_note_bytes") - len(batch_note([], len(events)))
        for event in events:
            if await self._close_expired_workflow_wait(conn, scope, event, now):
                continue
            if await self._check_event_timer(conn, scope, event, now):
                continue
            header = len(canonical(_event_note(event, "")))
            if header > cap:
                # A lowered cap can make a previously stored pointer too large to admit.
                await conn.execute(
                    f"""UPDATE conversation_wake_events SET state='suppressed',last_reason='note_too_large'
                        WHERE {SCOPE} AND id=$4""", *scope.key, event["id"],
                )
                if event["timer_id"] is not None:
                    await self._retire_timer(conn, scope, event["timer_id"], "note_too_large")
                continue
            summary_cap = cap - header
            summary = event["summary"]
            if event["source_kind"] == "timer":
                summary = clip_note(summary, value("wake.timer_note_bytes"))
            summary = fit_summary(summary, summary_cap)
            size = header + len(canonical(summary)) - 2 + bool(selected)
            if used + size > cap:
                remaining += 1
                continue
            used += size
            selected.append(dict(event, summary=summary))
        if not selected:
            return None
        request_id, fence = uuid4(), uuid4()
        generation = state["generation"] + 1
        trigger_ids = [event["id"] for event in selected]
        turn = await conn.fetchrow(
            """INSERT INTO conversation_wake_turns
               (lane,owner,conversation_id,request_id,credential_epoch,policy_epoch,owner_activity_epoch,
                generation,session_fence,trigger_ids,reason,autonomous,note_message_id,reply_message_id)
               VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14) RETURNING *""",
            *scope.key, request_id, scope.credential_epoch, state["policy_epoch"], state["owner_activity_epoch"],
            generation, fence, trigger_ids, "wake" if autonomous else "owner_fold", autonomous,
            turn_message_id(request_id, "note"), turn_message_id(request_id, "reply"),
        )
        await conn.execute(
            f"""UPDATE conversation_wake_state SET active_request_id=$4,generation=$5,
                heartbeat_at=clock_timestamp(),session_fence=$6,gateway_id=$7 WHERE {SCOPE}""",
            *scope.key, request_id, generation, fence, gateway_id,
        )
        await conn.execute(
            f"""UPDATE conversation_wake_events SET state='claimed',batch_request_id=$4,
                claimed_at=clock_timestamp(),attempts=attempts+1 WHERE {SCOPE} AND id=ANY($5::uuid[])""",
            *scope.key, request_id, trigger_ids,
        )
        for event in selected:
            event.update(state="claimed", batch_request_id=request_id, attempts=event["attempts"] + 1)
        return dict(turn=dict(turn), events=selected, remaining=remaining)

    async def _check_event_timer(self, conn, scope, event, now):
        if event["timer_id"] is None:
            return None
        timer = await conn.fetchrow(
            f"SELECT * FROM conversation_wake_timers WHERE {SCOPE} AND id=$4", *scope.key, event["timer_id"],
        )
        reason = await self._end_reason(conn, scope, timer, now) if timer is not None else "source_missing"
        if reason:
            await self._retire_timer(conn, scope, event["timer_id"], reason)
        return reason

    @staticmethod
    def _expired_workflow_wait(event, now):
        if event['source_kind'] == 'workflow':
            refs = json.loads(event['refs'])
            expiry = refs.get('wait_expires_at')
            if isinstance(expiry, str) and refs.get('wait_id'):
                try:
                    return datetime.fromisoformat(expiry) <= now
                except (ValueError, TypeError):
                    pass
        return False

    async def _close_expired_workflow_wait(self, conn, scope, event, now):
        if not self._expired_workflow_wait(event, now):
            return False
        await conn.execute('SELECT close_workflow_wait_wake($1,$2,$3,$4)', scope.lane, scope.owner,
                           event['source_id'], json.loads(event['refs'])['wait_id'])
        return True

    async def _active_turn(self, conn, scope, state, request_id):
        row = await conn.fetchrow(
            f"""SELECT * FROM conversation_wake_turns WHERE {SCOPE}
                AND request_id=$4 AND credential_epoch=$5""",
            *scope.key, request_id, scope.credential_epoch,
        )
        if row is None:
            raise ExecutionError("wake_turn_not_found", 404)
        if row["outcome"] == "claimed" and (
            row["request_id"], row["generation"], row["session_fence"]
        ) != (state["active_request_id"], state["generation"], state["session_fence"]):
            raise ExecutionError("wake_turn_fenced", 409)
        return row

    async def _pause_for_rate(self, conn, scope):
        await conn.execute(
            f"""UPDATE conversation_wake_state SET waking='off',pause_reason='owner_epoch_limit',
                policy_epoch=policy_epoch+1 WHERE {SCOPE} AND waking='on'""",
            *scope.key,
        )

    async def mark_dispatched(self, conn, scope, request_id):
        """Record one charged start immediately before dispatch. Replay grants no dispatch."""
        state = await self.lock_conversation(conn, scope)
        turn = await self._active_turn(conn, scope, state, request_id)
        if turn["outcome"] != "claimed" or turn["dispatched_at"] is not None:
            return dict(turn, dispatch=False)
        if state["waking"] == "off" or state["policy_epoch"] != turn["policy_epoch"]:
            raise ExecutionError("wake_turn_fenced", 409)
        events = await conn.fetch(
            f"SELECT * FROM conversation_wake_events WHERE {SCOPE} AND id=ANY($4::uuid[])",
            *scope.key, turn["trigger_ids"],
        )
        now = await conn.fetchval("SELECT clock_timestamp()")
        for event in events:
            if (event["state"] != "claimed" or event["batch_request_id"] != request_id
                    or (turn['autonomous'] and self._expired_workflow_wait(event, now))
                    or await self._check_event_timer(conn, scope, event, now)):
                raise ExecutionError("wake_source_unavailable", 409)
        if len(events) != len(turn["trigger_ids"]):
            raise ExecutionError("wake_source_unavailable", 409)
        if turn["autonomous"]:
            rate = await self.rate_counts(conn, scope)
            if (rate["starts_last_hour"] >= value("wake.autonomous_turns_per_hour")
                    or rate["starts_since_owner_activity"] >= value("wake.autonomous_turns_per_owner_epoch")):
                raise ExecutionError("wake_rate_limited", 409)
        updated = await conn.fetchrow(
            """UPDATE conversation_wake_turns SET dispatched_at=clock_timestamp(),charged=autonomous
               WHERE request_id=$1 RETURNING *""",
            request_id,
        )
        if turn["autonomous"] and rate["starts_since_owner_activity"] + 1 >= value("wake.autonomous_turns_per_owner_epoch"):
            await self._pause_for_rate(conn, scope)
        return dict(updated, dispatch=True)

    async def open_turns(self, conn, lane):
        """List the lane's open leases, including owner turns with no wake batch."""
        return await conn.fetch(
            """SELECT s.*, t.autonomous, t.credential_epoch AS turn_credential_epoch
               FROM conversation_wake_state s
               LEFT JOIN conversation_wake_turns t ON t.request_id=s.active_request_id
               WHERE s.lane=$1 AND s.active_request_id IS NOT NULL""", lane,
        )

    async def acquire_owner_turn(self, conn, scope, request_id, gateway_id):
        state = await self.lock_conversation(conn, scope)
        if state["active_request_id"] is not None:
            raise ExecutionError("wake_turn_fenced", 409)
        return await conn.fetchrow(
            f"""UPDATE conversation_wake_state SET active_request_id=$4,generation=generation+1,
                session_fence=$5,heartbeat_at=clock_timestamp(),gateway_id=$6,supersede_requested=FALSE
                WHERE {SCOPE} RETURNING *""", *scope.key, request_id, uuid4(), gateway_id,
        )

    async def heartbeat(self, conn, scope, request_id, fence):
        return await conn.fetchval(
            f"""UPDATE conversation_wake_state SET heartbeat_at=clock_timestamp()
                WHERE {SCOPE} AND active_request_id=$4 AND session_fence=$5
                RETURNING supersede_requested""", *scope.key, request_id, fence,
        )

    async def release_owner_turn(self, conn, scope, request_id, fence):
        return await conn.fetchval(
            f"""UPDATE conversation_wake_state SET active_request_id=NULL,session_fence=NULL,heartbeat_at=NULL,
                gateway_id=NULL,supersede_requested=FALSE,available_at=clock_timestamp()
                WHERE {SCOPE} AND active_request_id=$4 AND session_fence=$5 RETURNING TRUE""",
            *scope.key, request_id, fence,
        )

    async def abandon_batch(self, conn, scope, request_id, fence, *, outcome, reason):
        """Close a still-owned batch even if its authorization was withdrawn."""
        await self._conversation(conn, scope, allow_archived=True)
        state = await conn.fetchrow(f"SELECT * FROM conversation_wake_state WHERE {SCOPE} FOR UPDATE", *scope.key)
        if state and (state["active_request_id"], state["session_fence"]) == (request_id, fence):
            turn = await self._active_turn(conn, scope, state, request_id)
            return await self._settle(conn, scope, turn, outcome, reason)
        return None

    async def recover_turn(self, conn, scope, snapshot, *, retry_delay=0):
        """Recover an abandoned lease while holding its conversation lock.

        The caller proves its gateway session ended before asking to recover it.
        """
        await self._conversation(conn, scope, allow_archived=True)
        state = await conn.fetchrow(f"SELECT * FROM conversation_wake_state WHERE {SCOPE} FOR UPDATE", *scope.key)
        if not state or (state["active_request_id"], state["session_fence"]) != (
                snapshot["active_request_id"], snapshot["session_fence"]):
            return None
        request_id = state["active_request_id"]
        if snapshot["autonomous"] is None:
            await self.release_owner_turn(conn, scope, request_id, state["session_fence"])
            return None
        turn = await self._active_turn(conn, scope, state, request_id)
        if turn["dispatched_at"] is not None:
            return await self._settle(conn, scope, turn, "interrupted", "dispatch_unknown")
        await conn.execute(
            f"""UPDATE conversation_wake_events SET state='pending',batch_request_id=NULL,claimed_at=NULL,
                retry_at=CASE WHEN $5::bigint>0 THEN clock_timestamp()+make_interval(secs=>$5::double precision)
                              ELSE retry_at END
                WHERE {SCOPE} AND batch_request_id=$4 AND state='claimed'""",
            *scope.key, request_id, retry_delay,
        )
        await conn.execute(
            """UPDATE conversation_wake_turns SET outcome='interrupted',failure_reason='interrupted',
               settled_at=clock_timestamp() WHERE request_id=$1""", request_id,
        )
        await self.release_owner_turn(conn, scope, request_id, state["session_fence"])
        return None

    async def settle_turn(self, conn, scope, request_id, *, outcome, reason=None):
        """Settle and acknowledge a batch; a reply requires the caller's persisted message row."""
        state = await self.lock_conversation(conn, scope)
        turn = await self._active_turn(conn, scope, state, request_id)
        if turn["outcome"] != "claimed":
            return dict(turn)
        if outcome not in {"replied", "interrupted", "failed", "suppressed"}:
            raise ValueError("invalid wake turn outcome")
        if outcome == "replied":
            exists = await conn.fetchval(
                """SELECT EXISTS (SELECT FROM messages WHERE conversation_id=$1 AND id=$2
                   AND role='assistant')""",
                scope.conversation_id, turn["reply_message_id"],
            )
            if not exists:
                raise ExecutionError("wake_reply_message_required", 409)
            reason = None
        elif not isinstance(reason, str) or reason not in FAILURE_REASONS:
            reason = outcome
        return await self._settle(conn, scope, turn, outcome, reason)

    async def _settle(self, conn, scope, turn, outcome, reason):
        request_id = turn["request_id"]
        if outcome == 'suppressed' and reason == 'source_missing' and turn['autonomous'] and turn['dispatched_at'] is None:
            await self._close_expired_workflow_batch(conn, scope, request_id)
        row = await conn.fetchrow(
            """UPDATE conversation_wake_turns SET outcome=$2,failure_reason=$3,settled_at=clock_timestamp()
               WHERE request_id=$1 AND outcome='claimed' RETURNING *""",
            request_id, outcome, reason,
        )
        await conn.execute(
            f"""WITH acknowledged AS (
                  UPDATE conversation_wake_events SET state=$5,last_reason=$6
                  WHERE {SCOPE} AND batch_request_id=$4 AND state='claimed'
                    AND id=ANY($7::uuid[]) RETURNING timer_id
                )
                UPDATE conversation_wake_timers SET state='finished',reason=$6
                WHERE {SCOPE} AND state='staged' AND id IN (SELECT timer_id FROM acknowledged)""",
            *scope.key, request_id, "suppressed" if outcome == "suppressed" else "consumed", reason, turn["trigger_ids"],
        )
        await conn.execute(
            f"""UPDATE conversation_wake_state SET active_request_id=NULL,session_fence=NULL,heartbeat_at=NULL,
                gateway_id=NULL,supersede_requested=FALSE,available_at=clock_timestamp()
                WHERE {SCOPE} AND active_request_id=$4""",
            *scope.key, request_id,
        )
        return dict(row)

    async def _close_expired_workflow_batch(self, conn, scope, request_id):
        events = await conn.fetch(f"""SELECT * FROM conversation_wake_events WHERE {SCOPE}
            AND batch_request_id=$4 AND state='claimed' AND source_kind='workflow'""", *scope.key, request_id)
        now = await conn.fetchval('SELECT clock_timestamp()')
        for event in events:
            await self._close_expired_workflow_wait(conn, scope, event, now)

    async def set_waking(self, conn, scope, *, enabled):
        """Manual Stop clears pending timer occurrences. Resume opens a fresh owner budget."""
        state = await self.lock_conversation(conn, scope)
        if (enabled and state["waking"] == "on") or (not enabled and state["pause_reason"] == "manual_stop"):
            return dict(state)
        if enabled:
            await self._resume_timers(conn, scope)
        else:
            await conn.execute(
                f"""WITH cleared AS (
                      UPDATE conversation_wake_events SET state='suppressed',last_reason='manual_stop'
                      WHERE {SCOPE} AND timer_id IS NOT NULL AND state='pending' RETURNING timer_id
                    )
                    UPDATE conversation_wake_timers AS timer SET state='paused',reason='manual_stop',
                      next_due_at=COALESCE(next_due_at,first_due_at)
                    WHERE {SCOPE} AND (state IN ('scheduled','paused') OR
                      (state='staged' AND (id IN (SELECT timer_id FROM cleared) OR EXISTS (
                        SELECT FROM conversation_wake_events AS e
                        JOIN conversation_wake_turns AS turn ON turn.request_id=e.batch_request_id
                        WHERE (e.lane,e.owner,e.conversation_id,e.timer_id)=
                              (timer.lane,timer.owner,timer.conversation_id,timer.id)
                          AND e.state='claimed' AND turn.dispatched_at IS NULL))))""",
                *scope.key,
            )
        row = await conn.fetchrow(
            f"""UPDATE conversation_wake_state SET waking=$4,pause_reason=$5,policy_epoch=policy_epoch+1,
                owner_activity_epoch=owner_activity_epoch+$6,available_at=clock_timestamp()
                WHERE {SCOPE} RETURNING *""",
            *scope.key, "on" if enabled else "off", None if enabled else "manual_stop", int(enabled),
        )
        return dict(row)

    async def _resume_timers(self, conn, scope):
        await conn.execute(
            f"""UPDATE conversation_wake_timers SET state='scheduled',
                reason=CASE WHEN reason='manual_stop' AND next_due_at<=clock_timestamp() THEN reason END
                WHERE {SCOPE} AND state='paused' AND credential_epoch=$4""",
            *scope.key, scope.credential_epoch,
        )

    async def mark_owner_activity(self, conn, scope):
        """Call in the transaction that records a genuine, verified owner utterance."""
        state = await self.lock_conversation(conn, scope)
        throttle = state["pause_reason"] == "owner_epoch_limit"
        if throttle:
            await self._resume_timers(conn, scope)
        row = await conn.fetchrow(
            f"""UPDATE conversation_wake_state SET last_owner_at=clock_timestamp(),
                owner_activity_epoch=owner_activity_epoch+1,
                waking=CASE WHEN $4 THEN 'on' ELSE waking END,
                pause_reason=CASE WHEN $4 THEN NULL ELSE pause_reason END,
                policy_epoch=policy_epoch+CASE WHEN $4 THEN 1 ELSE 0 END
                WHERE {SCOPE} RETURNING *""",
            *scope.key, throttle,
        )
        return dict(row)

    async def retire_conversation(self, conn, scope):
        """Retire an archived or project-reassigned conversation under the same lock."""
        conversation = await self._conversation(conn, scope, allow_archived=True)
        state = await conn.fetchrow(
            f"SELECT * FROM conversation_wake_state WHERE {SCOPE} FOR UPDATE", *scope.key,
        )
        if state is None:
            return False
        reason = "archived" if conversation["is_archived"] else "scope_changed"
        if (reason == "scope_changed" and conversation["project_id"] == state["project_id"]) or (
            reason == "archived" and state["pause_reason"] == "archived"
        ):
            return False
        await self._retire_scope(conn, scope, state, reason)
        await conn.execute(
            f"""UPDATE conversation_wake_state SET waking='off',pause_reason=$4,project_id=$5,
                policy_epoch=policy_epoch+1 WHERE {SCOPE}""",
            *scope.key, reason, conversation["project_id"],
        )
        return True

    async def owner_answered(self, conn, scope):
        """Waking goes on in the project the chat is in now: its owner just answered here. A Stop stays a Stop."""
        await self.retire_conversation(conn, scope)
        await conn.execute(
            f"""UPDATE conversation_wake_state SET waking='on',pause_reason=NULL,policy_epoch=policy_epoch+1
                WHERE {SCOPE} AND credential_epoch=$4 AND pause_reason='scope_changed'""",
            *scope.key, scope.credential_epoch,
        )

    async def retire_credential_epoch(self, conn, scope):
        """Bind trusted current credentials and fence all work from an older epoch."""
        await self._conversation(conn, scope, allow_archived=True)
        state = await conn.fetchrow(
            f"SELECT * FROM conversation_wake_state WHERE {SCOPE} FOR UPDATE", *scope.key,
        )
        if state is None or state["credential_epoch"] == scope.credential_epoch:
            return False
        if state["credential_epoch"] > scope.credential_epoch:
            raise ExecutionError("credential_epoch_changed", 403)
        await self._retire_scope(conn, scope, state, "credential_epoch_changed")
        pause = state["pause_reason"]
        if pause == "owner_epoch_limit":
            pause = None
        await conn.execute(
            f"""UPDATE conversation_wake_state SET credential_epoch=$4,policy_epoch=policy_epoch+1,
                owner_activity_epoch=owner_activity_epoch+1,waking=$5,pause_reason=$6
                WHERE {SCOPE}""",
            *scope.key, scope.credential_epoch, "off" if pause else "on", pause,
        )
        return True

    async def _retire_scope(self, conn, scope, state, reason):
        await conn.execute(
            f"""UPDATE conversation_wake_timers SET state='retired',reason=$4,next_due_at=NULL
                WHERE {SCOPE} AND (state IN ('scheduled','paused','staged') OR
                  (state='finished' AND id IN (SELECT timer_id FROM conversation_wake_events
                    WHERE {SCOPE} AND state IN ('pending','claimed'))))""",
            *scope.key, reason,
        )
        if state["active_request_id"] is not None:
            receipt_scope = WakeScope(*scope.key, state["credential_epoch"])
            try:
                turn = await self._active_turn(conn, receipt_scope, state, state["active_request_id"])
            except ExecutionError as exc:
                if exc.code != "wake_turn_not_found":
                    raise
                # An ordinary owner producer releases its own lease. It carries
                # no batch to retire here.
            else:
                if state["gateway_id"] is not None:
                    await conn.execute(
                        f"UPDATE conversation_wake_state SET supersede_requested=TRUE WHERE {SCOPE}", *scope.key,
                    )
                else:
                    await self._settle(conn, scope, turn, "interrupted", reason)
        await conn.execute(
            f"""UPDATE conversation_wake_events SET state='suppressed',last_reason=$4
                WHERE {SCOPE} AND state='pending'""",
            *scope.key, reason,
        )

    async def retire_missing_source(self, conn, scope, *, source_kind, source_id):
        """Suppress stale source events and retire repeats that refer to a vanished run."""
        await self.lock_conversation(conn, scope)
        rows = await conn.fetch(
            f"""UPDATE conversation_wake_timers SET state='retired',reason='source_missing',next_due_at=NULL
                WHERE {SCOPE} AND run_kind=$4 AND run_id=$5 AND (state IN ('scheduled','paused','staged')
                  OR (state='finished' AND id IN (SELECT timer_id FROM conversation_wake_events
                    WHERE {SCOPE} AND state='pending'))) RETURNING id""",
            *scope.key, source_kind, source_id,
        )
        return await conn.fetchval(
            f"""WITH stale AS (
                  UPDATE conversation_wake_events AS e SET state='suppressed',last_reason='source_missing'
                  WHERE {SCOPE} AND ((source_kind=$4 AND source_id=$5) OR timer_id=ANY($6::uuid[]))
                    AND (state='pending' OR (state='claimed' AND EXISTS (
                      SELECT FROM conversation_wake_turns AS t WHERE t.request_id=e.batch_request_id
                      AND t.dispatched_at IS NULL))) RETURNING 1
                ) SELECT count(*) FROM stale""",
            *scope.key, source_kind, source_id, [row["id"] for row in rows],
        )
