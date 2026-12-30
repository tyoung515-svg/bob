"""Shared conversation-scoped timer results for native tools and gateway controls."""
import base64
import binascii
from datetime import datetime, timedelta
import re
from uuid import UUID

from core import owner_clock

from .limits import value
from .models import ExecutionError, canonical
from .wake_store import SCOPE, fit_summary, repeat_fields, time_text as iso

_RFC3339 = re.compile(r"\d{4}-\d\d-\d\d[Tt]\d\d:\d\d:\d\d(?:\.\d+)?(?:[Zz]|[+-]\d\d:\d\d)")
_LIMITS = ("pending_timers_per_conversation", "autonomous_turns_per_hour",
           "autonomous_turns_per_owner_epoch", "timer_note_bytes")
_DETAILS = {
    "invalid_timer_args": "Use the timer tool's listed arguments.",
    "invalid_waking": "Set waking to on or off.",
    "waking_changed": "Waking changed since you opened the control.",
    "timer_context_unavailable": "Timers require a verified owner conversation.",
    "timer_turn_ended": "This reply was stopped or has run too long to change timers. After the owner's next message it works again.",
    "timer_stage_denied": "Workflow stages cannot manage conversation timers.",
    "wake_storage_unavailable": "Timer storage is temporarily unavailable.",
    "wake_conversation_not_found": "This conversation is unavailable.",
    "wake_timer_not_found": "This timer was not found in the conversation.",
    "wake_scope_changed": "The conversation's scope has changed.",
    "credential_epoch_changed": "Your sign-in changed during this turn.",
    "invalid_timer_cursor": "Use a cursor returned by the timer list.",
    "timer_schedule_required": "Supply exactly one of after_seconds or at.",
    "timer_delay_too_short": "A timer must be at least five seconds away.",
    "timer_repeat_too_short": "A repeat must be at least thirty seconds apart.",
    "timer_repeat_end_required": "A repeat needs an end condition.",
    "invalid_timer_run_condition": "Specify a workflow or durable run and its ID.",
    "timer_timezone_required": "Use an RFC 3339 time with an explicit offset.",
    "time_in_past": "The requested time has already passed.",
    "timer_time_overflow": "The requested time is outside the supported range.",
    "invalid_timer_note": "Use nonempty text within the timer note byte limit.",
    "wake_timer_cap": "This conversation is at its pending timer limit.",
    "idempotency_conflict": "This request key already has a different timer.",
    "source_missing": "That run is unavailable in this owner scope.",
}


def error_result(exc):
    return {"error": {"code": exc.code, "detail": _DETAILS.get(exc.code, "The timer request was refused.")}}


def parse_time(raw):
    if raw is None:
        return None
    if not _RFC3339.fullmatch(raw) or raw.endswith("-00:00"):
        raise ExecutionError("timer_timezone_required")
    try:
        return datetime.fromisoformat(raw.upper())
    except ValueError:
        raise ExecutionError("timer_timezone_required") from None


def timer_id(raw):
    try:
        return UUID(raw)
    except (ValueError, TypeError, AttributeError):
        raise ExecutionError("wake_timer_not_found", 404) from None


def encode_cursor(cursor):
    if cursor is None:
        return None
    timestamp, identifier = cursor
    return base64.urlsafe_b64encode(f"{iso(timestamp)}/{identifier}".encode()).decode()


def decode_cursor(cursor):
    if cursor is None:
        return None
    try:
        if len(cursor) > 128:
            raise ValueError
        timestamp, identifier = base64.b64decode(cursor, altchars=b"-_", validate=True).decode().split("/")
        return parse_time(timestamp), UUID(identifier)
    except (ValueError, ExecutionError, binascii.Error):
        raise ExecutionError("invalid_timer_cursor") from None


def timer_view(timer, *, waking="on", pause_reason=None, offset=None):
    due = timer["next_due_at"]
    offset = offset or owner_clock.tz()
    paused = waking == "off" and timer["state"] in {"scheduled", "staged", "paused"}
    result = {
        "timer_id": str(timer["id"]), "state": "paused" if paused else timer["state"],
        "reason": pause_reason if paused else None if timer["reason"] == "manual_stop" else timer["reason"],
        "note": timer["note"], "next_due_at": iso(due), "repeat": repeat_fields(timer),
        "last_fire": {"observed_at": iso(timer["last_fired_at"]), "occurrence": timer["occurrence_index"]}
        if timer["last_fired_at"] is not None else None,
    }
    if result["last_fire"] is not None and timer.get("fire_event_id"):
        result["last_fire"].update(event_id=str(timer["fire_event_id"]),
                                   scheduled_at=iso(timer["fire_scheduled_at"]), state=timer["fire_state"])
    if due is not None and offset is not None:
        result["next_due_at_local"] = due.astimezone(offset).isoformat()
    return result


async def verify_scope(conn, store, scope):
    state = await store.lock_conversation(conn, scope)
    if state["project_id"] is not None and not await conn.fetchval(
        "SELECT id FROM projects WHERE id=$1 AND user_id=$2 AND NOT is_archived",
        state["project_id"], scope.owner,
    ):
        raise ExecutionError("wake_scope_changed", 409)
    if await conn.fetchval(
        """SELECT 1 FROM agent_run_steps s JOIN agent_runs r
           ON (r.lane,r.owner,r.id)=(s.lane,s.owner,s.run_id)
           WHERE s.lane=$1 AND s.owner=$2 AND s.conversation_id=$3 AND r.topology='workflow/v1'
           LIMIT 1""", *scope.key,
    ):
        raise ExecutionError("timer_stage_denied", 403)
    return state


async def status(conn, store, scope, *, cursor=None, limit=50, include_inactive=False):
    page = await store.list_timers(conn, scope, cursor=decode_cursor(cursor),
                                  limit=limit, include_inactive=include_inactive)
    rows = page.pop("items")
    next_cursor = page.pop("next_cursor")
    now = await conn.fetchval("SELECT clock_timestamp()")
    usage = await store.rate_counts(conn, scope)
    limits = {name: value("wake." + name) for name in _LIMITS}
    next_eligible = None
    if page["waking"] == "on" and usage["starts_last_hour"] >= limits["autonomous_turns_per_hour"]:
        next_eligible = await conn.fetchval(
            """SELECT t.dispatched_at+interval '1 hour'
               FROM conversation_wake_state s JOIN conversation_wake_turns t
                 USING (lane,owner,conversation_id,owner_activity_epoch)
               WHERE s.lane=$1 AND s.owner=$2 AND s.conversation_id=$3 AND t.charged
                 AND t.dispatched_at>$4::timestamptz-interval '1 hour'
               ORDER BY t.dispatched_at DESC OFFSET $5 LIMIT 1""",
            *scope.key, now, limits["autonomous_turns_per_hour"] - 1,
        )
    if page["waking"] == "on" and page["pending_count"]:
        ready = await conn.fetchval(
            """SELECT GREATEST(s.available_at, min(GREATEST(e.due_at,e.queued_at,e.retry_at)))
               FROM conversation_wake_state s JOIN conversation_wake_events e
                 USING (lane,owner,conversation_id,credential_epoch)
               WHERE s.lane=$1 AND s.owner=$2 AND s.conversation_id=$3 AND e.state='pending'
               GROUP BY s.available_at""", *scope.key,
        )
        if ready is not None:
            ready += timedelta(seconds=value("wake.coalesce_seconds"))
            next_eligible = max(next_eligible or now, ready)
    if next_eligible is not None and next_eligible <= now:
        next_eligible = None
    last = await conn.fetchrow(
        f"""SELECT request_id,reply_message_id,dispatched_at,outcome
            FROM conversation_wake_turns WHERE {SCOPE} AND credential_epoch=$4
              AND autonomous AND dispatched_at IS NOT NULL
            ORDER BY dispatched_at DESC,request_id DESC LIMIT 1""", *scope.key, scope.credential_epoch,
    )
    items = []
    used = 0
    for timer in rows:
        item = timer_view(timer, waking=page["waking"], pause_reason=page["pause_reason"])
        if len(canonical(item)) >= 48_000:
            header = len(canonical({**item, "note": "", "note_truncated": True}))
            item["note"] = fit_summary(item["note"], 47_999 - header)
            item["note_truncated"] = True
        size = len(canonical(item)) + 1
        if items and used + size > 48_000:
            previous = rows[len(items) - 1]
            next_cursor = previous["created_at"], previous["id"]
            break
        used += size
        items.append(item)
    return {**page, "now": iso(now), "items": items, "next_cursor": encode_cursor(next_cursor),
            "limits": limits, "usage": usage, "next_eligible_at": iso(next_eligible),
            "last_wake": {"request_id": str(last["request_id"]), "dispatched_at": iso(last["dispatched_at"]),
                          "outcome": last["outcome"],
                          "message_id": str(last["reply_message_id"]) if last["outcome"] == "replied" else None}
            if last else None}
