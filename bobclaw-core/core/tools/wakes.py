"""Native chat tools for timers in the caller's verified conversation."""
from datetime import datetime, timezone
import logging
import time
from typing import Literal

import asyncpg
from langchain_core.tools import tool
from pydantic import BaseModel, ConfigDict, Field

from core import owner_clock
from core.execution import chat_records, owner, timer_context, wake_surface
from core.execution.models import ExecutionError, digest, request_key as validate_key
from core.execution.wake_store import TimerSpec, WakeStore
from core.execution.workflow_context import current as workflow_stage

logger = logging.getLogger(__name__)
STORE = WakeStore()


class Args(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class RunCondition(Args):
    kind: Literal["workflow", "durable_run"]
    id: str = Field(min_length=1, max_length=128)


class Repeat(Args):
    every_seconds: int
    until_at: str | None = None
    max_fires: int | None = Field(default=None, ge=1, le=9223372036854775807)
    until_run_terminal: RunCondition | None = None


class SetArgs(Args):
    note: str
    after_seconds: int | None = None
    at: str | None = None
    repeat: Repeat | None = None
    request_key: str | None = Field(default=None, min_length=1, max_length=128)


class ListArgs(Args):
    cursor: str | None = None
    limit: int = Field(default=50, ge=1, le=50)
    include_inactive: bool = False


class CancelArgs(Args):
    timer_id: str


def _error(exc, now=None):
    return {"now": now or wake_surface.iso(datetime.now(timezone.utc)), **wake_surface.error_result(exc)}


def _invalid_args(_exc):
    return _error(ExecutionError("invalid_timer_args"))


async def _call(operation):
    context = timer_context.current.get()
    now = None
    try:
        if workflow_stage.get() is not None:
            raise ExecutionError("timer_stage_denied", 403)
        if context is None:
            raise ExecutionError("timer_context_unavailable", 403)
        if context["exp"] <= time.time():
            raise ExecutionError("timer_turn_ended", 403)
        scope = timer_context.scope_from_context(context)
        if scope.credential_epoch != await owner.current_epoch(scope.lane, scope.owner):
            raise ExecutionError("credential_epoch_changed", 403)
        if chat_records.POOL is None:
            raise ExecutionError("wake_storage_unavailable", 503)
        async with chat_records.POOL.acquire() as conn, conn.transaction():
            now = wake_surface.iso(await conn.fetchval("SELECT clock_timestamp()"))
            state = await wake_surface.verify_scope(conn, STORE, scope)
            if str(state["active_request_id"]) != context["admission_id"]:  # Stopped, or another turn runs now.
                raise ExecutionError("timer_turn_ended", 403)
            return {"now": now, **await operation(conn, scope, state, context)}
    except ExecutionError as exc:
        return _error(exc, now)
    except (asyncpg.PostgresError, asyncpg.InterfaceError, OSError, TimeoutError):
        logger.exception("Conversation timer tool storage failed")
        return _error(ExecutionError("wake_storage_unavailable"), now)


@tool(args_schema=SetArgs)
async def wake_timer_set(note: str, after_seconds: int | None = None, at: str | None = None,
                         repeat: Repeat | dict | None = None, request_key: str | None = None) -> dict:
    """Set a timer to wake in this conversation. Use a delay of at least five seconds or an RFC 3339 time; without an offset it is the owner's local time. Repeats need an interval of at least thirty seconds and an end condition."""
    async def apply(conn, scope, state, context):
        absolute = wake_surface.parse_time(owner_clock.local(at))
        recurring = Repeat.model_validate(repeat) if repeat is not None else None
        condition = recurring.until_run_terminal if recurring is not None else None
        key = ("tool/" + digest([context["request_id"] or context["admission_id"], timer_context.call_id.get()])
               if request_key is None else "caller/" + validate_key(request_key))
        spec = TimerSpec(
            note, after_seconds=after_seconds, at=absolute,
            every_seconds=recurring.every_seconds if recurring else None,
            until_at=wake_surface.parse_time(owner_clock.local(recurring.until_at)) if recurring else None,
            max_fires=recurring.max_fires if recurring else None,
            run_kind=condition.kind if condition else None, run_id=condition.id if condition else None,
        )
        timer = await STORE.create_timer(conn, scope, request_key=key, creator_ref=context["caller"], spec=spec)
        return {**wake_surface.timer_view(timer, waking=state["waking"], pause_reason=state["pause_reason"],
                                         offset=absolute.tzinfo if absolute is not None and not at.upper().endswith("Z") else None),
                "replayed": timer["replayed"]}

    return await _call(apply)


@tool(args_schema=ListArgs)
async def wake_timer_list(cursor: str | None = None, limit: int = 50, include_inactive: bool = False) -> dict:
    """List this conversation's timers, waking state, and eligibility. Use next_cursor to see more."""
    async def read(conn, scope, _state, _context):
        return await wake_surface.status(conn, STORE, scope, cursor=cursor, limit=limit,
                                         include_inactive=include_inactive)

    return await _call(read)


@tool(args_schema=CancelArgs)
async def wake_timer_cancel(timer_id: str) -> dict:
    """Cancel future and queued occurrences of this conversation's timer by ID."""
    async def apply(conn, scope, _state, _context):
        result = await STORE.cancel_timer(conn, scope, wake_surface.timer_id(timer_id))
        return {**result, "timer_id": str(result["timer_id"])}

    return await _call(apply)


WAKE_TOOLS = (wake_timer_set, wake_timer_list, wake_timer_cancel)
WAKE_TOOL_NAMES = frozenset(timer.name for timer in WAKE_TOOLS)
for timer in WAKE_TOOLS:
    timer.handle_validation_error = _invalid_args
