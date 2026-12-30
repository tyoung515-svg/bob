"""Postgres admission and lifetime for owner chat and headless wake turns."""
import asyncio
from contextlib import asynccontextmanager
from dataclasses import dataclass
import json
import logging
import os
import re
import time
from uuid import UUID, uuid4

import aiohttp
import asyncpg
from aiohttp import web

from config import config
from live_replies import LiveReplies, Reply, following, deliver
from channel_auth import is_app
from core.execution import chat_cancel, owner, pc_link, timer_context, wake_context
from core.execution.api import lane_id, policy_epoch
from core.execution.limits import value
from core.execution.models import Authority, ExecutionError
from core.execution.wake_store import SCOPE, WakeScope, WakeStore, batch_note, event_reference, turn_message_id

logger = logging.getLogger(__name__)
TURN_RUNTIME = web.AppKey("conversation_turn_runtime")
QUEUED_MESSAGE = "Bob is working; your message is queued for the next turn."
# The longest an owner send waits for a lease that this gateway cannot end itself
# (one another gateway still holds). Its own earlier turn is awaited without this limit.
ADMISSION_WAIT_SECONDS = 30

_FRAME_FIELDS = frozenset({
    "content", "request_id", "face_id", "profile", "locale", "model", "backend",
    "page_context", "emit_events", "research", "shared_room",
})
_CALLER_FIELDS = frozenset({
    "sub", "token_type", "scope", "jti", "faces", "credential_epoch",
    "channel_kind", "channel_generation", "channel_account_stated", "approvals", "service_epoch",
})
_SESSION_FIELDS = frozenset({"face_id", "model", "backend", "profile", "locale"})
_MANAGED_REPORT = re.compile(
    r"[^\n]+ report: [^\n]+\nsession: [^\n]+\n"
    r"outcome: (?:finished|stopped|ran_out_of_time|approval_expired|question_unanswered|error)\n"
    r"steps: \d+ \(\d+ failed\)\n--- report ---\n"
)


async def _ignore(_event):
    pass


class ActiveBudget:
    """One timer for active work or the earliest outstanding operator wait."""

    def __init__(self, task):
        self.task = task
        self.loop = asyncio.get_running_loop()
        self.remaining = value("portal.chat_active")
        self.started = self.loop.time()
        self.waits = {}
        self.expired = None
        self.timer = self.loop.call_at(self.started + self.remaining, self._expire, "stream_deadline")

    def _expire(self, code):
        if not self.task.cancelling():
            self.expired = code
            self.task.cancel()

    def error_event(self):
        return {"type": "error", "code": self.expired, "message": "The reply timed out."}

    def observe(self, event):
        kind = event["type"]
        now = self.loop.time()
        if kind == "question":
            code, until = "question_unanswered", now + value("approval.unparked_wait")
        elif kind == "tool_activity" and event.get("tool") == "ask_operator" and event.get("phase") == "result":
            code, until = "question_unanswered", None
        elif kind == "builder_wait":
            code, until = "approval_expired", None
            expiry = event.get("expires_at")
            if event.get("waiting") is True and type(expiry) in (int, float):
                until = now + max(0, min(expiry - time.time(), value("approval.unparked_wait")))
        else:
            return
        if not self.waits:
            self.remaining -= now - self.started
        if until is None:
            self.waits.pop(code, None)
        else:
            self.waits[code] = min(until, self.waits.get(code, until))
        self.timer.cancel()
        if self.waits:
            code = min(self.waits, key=self.waits.get)
            self.timer = self.loop.call_at(self.waits[code], self._expire, code)
        else:
            self.started = now
            self.timer = self.loop.call_at(now + self.remaining, self._expire, "stream_deadline")


async def _insert_message(conn, scope, message_id, role, text, metadata):
    return await conn.fetchrow(
        """INSERT INTO messages (id, conversation_id, role, content, metadata)
           VALUES ($1,$2,$3,$4,$5) RETURNING id""",
        message_id, scope.conversation_id, role, text, json.dumps(metadata),
    )


@dataclass
class ExistingTurn:
    event: dict


@dataclass
class TurnAdmission:
    runtime: "TurnRuntime"
    scope: WakeScope
    state: dict
    batch: dict | None = None
    dispatched: bool = False
    finished: bool = False
    saving: bool = False
    budget: ActiveBudget | None = None
    live: Reply | None = None
    face_id: str | None = None

    @property
    def request_id(self):
        return self.state["active_request_id"]

    @property
    def fence(self):
        return self.state["session_fence"]

    @property
    def relay_headers(self):
        return {chat_cancel.HEADER: chat_cancel.proof(self.fence, config.BOBCLAW_SECRET)}

    async def stop_live_relay(self):
        """Wait for core to finish cancelling while this gateway owns the lease."""
        url = config.CORE_URL.rstrip("/") + "/api/chat/stop-live"
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=5)) as session:
            while True:
                try:
                    async with session.post(url, headers=self.relay_headers) as response:
                        if response.status == 204:
                            return
                except (aiohttp.ClientError, TimeoutError):
                    pass
                if self.runtime.stopping:
                    return
                await asyncio.sleep(value("wake.poll_seconds"))

    @property
    def autonomous(self):
        return bool(self.batch and self.batch["turn"]["autonomous"])

    @property
    def metadata(self):
        if self.batch is None:
            return {}
        return {
            "turn_origin": "wake" if self.autonomous else "owner_fold",
            "wake_references": [event_reference(event) for event in self.batch["events"]],
        }

    @property
    def note(self):
        return batch_note(self.batch["events"], self.batch["remaining"])

    def wake_authority(self):
        scope = self.scope
        auth = Authority(scope.lane, scope.owner, scope.owner, {}, "portal", "",
                         policy_epoch(config.BOBCLAW_SECRET), scope.credential_epoch)
        return {"sub": scope.owner, "exp": int(time.time()) + 600}, auth

    async def wake_pc_authority(self, auth):
        """What this wake may do on the owner's PC, and when the owner last wrote in this chat."""
        async with self.runtime.transaction() as conn:
            origins = await timer_context.wake_origins(conn, self.scope, self.batch["events"])
            began = await conn.fetchval(
                """SELECT extract(epoch FROM max(created_at))::float8 FROM messages WHERE conversation_id=$1 AND role='user'
                    AND metadata->>'sender_kind' IS DISTINCT FROM 'agent' AND metadata->>'pc_voice' IS DISTINCT FROM 'false'""",
                self.scope.conversation_id)
            return await timer_context.wake_rights(conn, auth, origins), round(began or 0.0, 3)

    async def before_dispatch(self, payload):
        timers = (timer_context.fields(self.scope, self.request_id, payload, config.BOBCLAW_SECRET)
                  if owner.owner_mapping(self.scope.owner) else {})
        if self.batch is None:
            return timers
        async with self.runtime.transaction() as conn:
            await self.runtime.verify_lease(conn, self)
            receipt = await self.runtime.store.mark_dispatched(conn, self.scope, self.request_id)
            if not receipt["dispatch"]:
                raise ExecutionError("wake_turn_fenced", 409)
            if self.autonomous:
                await self.save_note(conn)
        self.dispatched = True
        return timers | wake_context.fields(
            self.scope, payload.get("request_id") or str(self.request_id), payload["content"], self.note,
            config.BOBCLAW_SECRET, autonomous=self.autonomous,
        )

    async def save_note(self, conn, request_id=None):
        return await _insert_message(
            conn, self.scope, self.batch["turn"]["note_message_id"], "system",
            self.note,
            {**self.metadata, "kind": "wake_note", "request_id": request_id or str(self.request_id)},
        )

    async def save_segment(self, text, metadata, question_id):
        async with self.runtime.transaction() as conn:
            await self.runtime.verify_lease(conn, self)
            return await _insert_message(
                conn, self.scope, turn_message_id(self.request_id, "question/" + str(question_id)),
                "assistant", text, metadata,
            )

    async def save_reply(self, text, metadata):
        # Stop and replacement can arrive during commit. Finish the insert once
        # and return its id to the final frame even if cancellation won the race.
        self.saving = True
        save = asyncio.create_task(self._save_reply(text, metadata))
        try:
            return await asyncio.shield(save)
        except asyncio.CancelledError:
            return await save

    async def _save_reply(self, text, metadata):
        from routers.chat import _save_message
        if self.budget and self.budget.expired:
            metadata = dict(metadata, stopped_reason=self.budget.expired)
        if self.live and self.live.steps:
            metadata = dict(metadata, steps=self.live.saved_steps(metadata.get("stopped_reason")))
        async with self.runtime.transaction() as conn:
            # Lock in admission order (conversation, then wake state).
            await conn.execute("UPDATE conversations SET updated_at=clock_timestamp() WHERE id=$1 AND user_id=$2",
                               self.scope.conversation_id, self.scope.owner)
            if self.batch is None:
                if not await self.runtime.store.release_owner_turn(conn, self.scope, self.request_id, self.fence):
                    raise ExecutionError("wake_turn_fenced", 409)
                saved = await _save_message(conn, str(self.scope.conversation_id), "assistant", text, metadata)
            else:
                # Only the still-owned fold may save its interrupted tail.
                await self.runtime.verify_lease(conn, self, saving_cut=not self.autonomous)
                saved = await _insert_message(
                    conn, self.scope, self.batch["turn"]["reply_message_id"], "assistant", text, metadata,
                )
                await self.runtime.store.settle_turn(
                    conn, self.scope, self.request_id,
                    outcome="failed" if metadata.get("failure") else "replied",
                    reason="provider_unavailable" if metadata.get("failure") else None,
                )
        self.finished = True
        return saved


class TurnRuntime:
    def __init__(self, pool):
        self.pool = pool
        self.lane = lane_id()
        self.id = uuid4()
        self.store = WakeStore()
        self.ready = asyncio.Event()
        self.changed = asyncio.Event()
        self.tasks = set()
        self.active = {}
        self.conversation_streams = {}
        self.owner_streams = {}
        self.abandoned = set()
        self.observers = {}
        self.look_revisions = {}
        self.waiting_snapshots = {}
        self.app_sockets = {}
        self.live = LiveReplies(self.app_sockets)
        self.runner = None
        self.stopping = False

    @asynccontextmanager
    async def transaction(self):
        async with self.pool.acquire() as conn:
            async with conn.transaction():
                yield conn

    async def epoch(self, user_id):
        return await owner.current_epoch(self.lane, user_id) if owner.owner_mapping(user_id) else 0

    async def verify_lease(self, conn, turn, *, saving_cut=False):
        scope = turn.scope
        state = await self.store.lock_conversation(conn, scope)
        if (state["active_request_id"], state["session_fence"]) != (turn.request_id, turn.fence):
            raise ExecutionError("wake_turn_fenced", 409)
        if (state["supersede_requested"] and not (saving_cut and not turn.autonomous
                and state["project_id"] == turn.state["project_id"])) or (turn.autonomous and not owner.owner_mapping(scope.owner)):
            raise ExecutionError("wake_turn_fenced", 409)
        if scope.credential_epoch != await self.epoch(scope.owner):
            raise ExecutionError("credential_epoch_changed", 403)
        if turn.autonomous:
            await self.verify_wake_scope(conn, scope, state)
            if state["project_id"] != turn.state["project_id"]:
                raise ExecutionError("wake_scope_changed", 409)
            # Stop fences new dispatch. A reply that was already dispatched may
            # commit under the same conversation, project, and credential lease.
            if not turn.dispatched and state["policy_epoch"] != turn.batch["turn"]["policy_epoch"]:
                raise ExecutionError("wake_turn_fenced", 409)
        return state

    async def verify_wake_scope(self, conn, scope, state):
        if state["project_id"] is not None:
            project = await conn.fetchval(
                "SELECT id FROM projects WHERE id=$1 AND user_id=$2 AND NOT is_archived",
                state["project_id"], scope.owner,
            )
            if project is None:
                raise ExecutionError("wake_scope_changed", 409)
        from routers.conversations import workflow_owner
        if await workflow_owner(conn, scope.owner, str(scope.conversation_id)):
            raise ExecutionError("wake_scope_changed", 409)

    async def _owner_state(self, conn, scope):
        try:
            return await self.store.lock_conversation(conn, scope)
        except ExecutionError as exc:
            if exc.code == "credential_epoch_changed":
                await self.store.retire_credential_epoch(conn, scope)
            elif exc.code == "wake_scope_changed":
                await self.store.retire_conversation(conn, scope)
            else:
                raise
            return await self._owner_state(conn, scope)

    async def _existing_request(self, conn, scope, request_id, *, running, queued):
        # All checks and admission share the conversation lock.
        if queued:
            position = await conn.fetchval(
                f"""SELECT n FROM (SELECT row_number() OVER (ORDER BY position NULLS LAST,id) n,
                       coalesce(nullif(frame->'frame'->>'request_id',''),request_id::text) rid
                       FROM conversation_owner_turn_queue WHERE {SCOPE}) q WHERE rid=$4""",
                *scope.key, request_id)
            if position:
                return dict(type="queued", code="turn_queued", message=QUEUED_MESSAGE, position=position), None
        if await conn.fetchval(f"""SELECT 1 FROM removed_messages WHERE {SCOPE} AND request_id=$4
                                  AND removed_at > now()-interval '30 days'""", *scope.key, request_id):
            return dict(type="error", code="message_removed", message="This message was removed before Bob read it.", final=True), None
        if running == request_id:
            return dict(type="turn_state", state="running", running=True), None
        question = await conn.fetchrow(
            """SELECT id, metadata->>'not_answered' AS skipped FROM messages
               WHERE conversation_id=$1 AND role='user' AND metadata->>'request_id'=$2
               ORDER BY created_at DESC,id DESC LIMIT 1""", scope.conversation_id, request_id)
        if not question:
            return None, None
        reply = await conn.fetchrow(
            """SELECT id, metadata->>'stopped_reason' AS reason, metadata->>'turn_origin' AS origin,
                      metadata->>'failure' AS failure
               FROM messages WHERE conversation_id=$1 AND role='assistant' AND metadata->>'request_id'=$2
               ORDER BY created_at DESC,id DESC LIMIT 1""", scope.conversation_id, request_id)
        if not reply and not question["skipped"] and not running:
            latest = await conn.fetchval(
                """SELECT id FROM messages WHERE conversation_id=$1 AND role IN ('user','assistant')
                   ORDER BY created_at DESC,id DESC LIMIT 1""", scope.conversation_id)
            if latest == question["id"]:
                return None, latest
        return dict(type="message_complete", state="finished", running=False,
                    stopped_reason=reply and reply["reason"], turn_origin=(reply and reply["origin"]) or "owner",
                    message_id=str(reply["id"]) if reply else None,
                    **({"failure": json.loads(reply["failure"])} if reply and reply["failure"] else {})), None

    async def move_first(self, conn, scope, queue_id, state):
        await conn.execute(
            f"""UPDATE conversation_owner_turn_queue SET position=(
                  SELECT coalesce(min(position),0)-1 FROM conversation_owner_turn_queue WHERE {SCOPE})
                WHERE request_id=$4""", *scope.key, queue_id)
        active = state["active_request_id"] if state else None
        if active and not await conn.fetchval(
                "SELECT autonomous FROM conversation_wake_turns WHERE request_id=$1", active):
            await conn.execute(f"UPDATE conversation_wake_state SET supersede_requested=TRUE WHERE {SCOPE}",
                               *scope.key)
            return active

    def interrupt(self, active):
        if active in self.active:
            self._cancel(self.active[active], superseded=True)
        self.changed.set()

    async def admit_owner(self, conversation_id, frame, session, caller, queue_id, *, at_capacity=False):
        """Return a lease and history, an existing turn, or (None, None) for a new queue entry."""
        await asyncio.wait_for(self.ready.wait(), timeout=10)
        scope = WakeScope(self.lane, caller["sub"], UUID(conversation_id), await self.epoch(caller["sub"]))
        if caller.get("credential_epoch", scope.credential_epoch) != scope.credential_epoch:
            raise ExecutionError("credential_epoch_changed", 403)
        deadline = time.monotonic() + ADMISSION_WAIT_SECONDS
        while self.ready.is_set() and time.monotonic() < deadline:
            async with self.transaction() as conn:
                state = await self._owner_state(conn, scope)
                await conn.execute(f"""DELETE FROM removed_messages WHERE {SCOPE}
                                    AND removed_at<=now()-interval '30 days'""", *scope.key)
                active = state["active_request_id"]
                autonomous = active is not None and await conn.fetchval(
                    "SELECT autonomous FROM conversation_wake_turns WHERE request_id=$1", active,
                )
                queued = await conn.fetchval(
                    f"SELECT count(*) FROM conversation_owner_turn_queue WHERE {SCOPE}", *scope.key,
                )
                request_id = frame.get("request_id")
                retry_user_id = None
                if ((is_app(caller) or caller.get("token_type", "human") in {"human", "portal"})
                        and isinstance(request_id, str) and request_id):
                    existing, retry_user_id = await self._existing_request(
                        conn, scope, request_id, running=state["wire_request_id"] if active and not autonomous else None, queued=queued,
                    )
                    if existing:
                        return ExistingTurn(dict(existing, conversation_id=conversation_id, request_id=request_id)), None
                mode = frame.get("when_busy")
                if queued or (active and (autonomous or mode in ("queue", "replace"))):
                    if queued >= 20:
                        raise ExecutionError("queue_full", 409)
                    if not request_id:
                        frame["request_id"] = str(queue_id)
                    await conn.execute(
                        """INSERT INTO conversation_owner_turn_queue
                           (request_id,lane,owner,conversation_id,gateway_id,credential_epoch,project_id,frame,caller)
                           VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9)""",
                        queue_id, *scope.key, self.id, scope.credential_epoch, state["project_id"],
                        json.dumps({"frame": {k: frame[k] for k in _FRAME_FIELDS if k in frame},
                                    **({"retry_user_id": str(retry_user_id)} if retry_user_id else {}),
                                    "session": {k: session[k] for k in _SESSION_FIELDS if k in session}}),
                        json.dumps({k: caller[k] for k in _CALLER_FIELDS if k in caller}),
                    )
                    cut = None
                    if mode == "replace":
                        cut = await self.move_first(conn, scope, queue_id, state)
                    frame["_position"] = 1 if mode == "replace" else queued + 1
                    break
                if at_capacity:
                    raise ExecutionError("concurrency_limit", 429)
                if active is None:
                    return await self._begin_owner(conn, scope, frame, caller, queue_id, retry_user_id=retry_user_id)
                await conn.execute(
                    f"UPDATE conversation_wake_state SET supersede_requested=TRUE WHERE {SCOPE}", *scope.key,
                )
            previous = self.active.get(active)
            if previous is not None:
                self._cancel(previous, superseded=True)
                await asyncio.gather(previous, return_exceptions=True)
            else:
                await asyncio.sleep(0.1)
        else:
            raise ExecutionError("turn_storage_unavailable", 503)
        self.interrupt(cut)
        return None, None

    async def _begin_owner(self, conn, scope, frame, caller, request_id, *, retry_user_id=None):
        from routers.chat import _get_conversation_history, _save_message, owner_message
        content, metadata = owner_message(frame, caller)
        if (caller.get("token_type") == "channel" and await pc_link.stored(conn, scope.lane, scope.owner)
                and not await timer_context.may_decide(conn, scope.owner, caller)):
            metadata["pc_voice"] = False  # a phone that may only chat does not end a Stop on the PC
        if not _MANAGED_REPORT.match(content):
            await self.store.mark_owner_activity(conn, scope)
        batch = await self.store.claim_ready(
            conn, self.lane, credential_epochs={scope.owner: scope.credential_epoch},
            scope=scope, autonomous=False, gateway_id=self.id,
        )
        if batch:
            state = await self.store.lock_conversation(conn, scope)
        else:
            state = await self.store.acquire_owner_turn(conn, scope, request_id, self.id)
        turn = TurnAdmission(self, scope, state, batch)
        turn.face_id = await conn.fetchval("SELECT face_id FROM conversations WHERE id=$1", scope.conversation_id)
        await conn.execute(f"UPDATE conversation_wake_state SET wire_request_id=$4 WHERE {SCOPE}",
                           *scope.key, frame.get("request_id") or str(turn.request_id))
        conversation_id = str(scope.conversation_id)
        # The current question goes to core as content, never twice as history too.
        history = await _get_conversation_history(conn, conversation_id, config.HISTORY_MESSAGE_COUNT,
                                                  config.HISTORY_MAX_CHARS, exclude_id=retry_user_id)
        if batch:
            # A phone turn normally has no wire request ID. A fold needs one to
            # bind its additional context and transcript rows to this batch.
            if not isinstance(frame.get("request_id"), str) or not frame["request_id"]:
                frame["request_id"] = str(turn.request_id)
            await turn.save_note(conn, frame["request_id"])
        if retry_user_id is None:
            if frame.get("request_id"):
                metadata["request_id"] = frame["request_id"]
            suggested = await conn.fetchval("""SELECT metadata->'suggestion'->>'text' FROM messages
                WHERE conversation_id=$1 ORDER BY created_at DESC,id DESC LIMIT 1""", scope.conversation_id)
            if suggested and suggested == content:
                metadata["from_suggestion"] = True
            await _save_message(conn, conversation_id, "user", content, metadata)
        return turn, history

    def _cancel(self, task, *, superseded=False, reason=None):
        if not task.done() and not task.cancelling():
            if superseded:
                task._superseded = True
            task._stopped_reason = reason
            task.cancel()

    def sign_out(self, user_id):
        for task, owner_id in self.owner_streams.items():
            if owner_id == user_id:
                self._cancel(task, reason="signed_out")

    async def _heartbeat(self, turn, producer, caller):
        from core import credential_state
        from core.settings_contract import SettingsError

        failed_checks = 0
        while True:
            await asyncio.sleep(1)
            if turn.budget:
                try:
                    valid = await self.epoch(turn.scope.owner) == turn.scope.credential_epoch
                    if valid and is_app(caller):
                        from routers.phones import device_role
                        from core.channel_state import channel_current
                        valid = channel_current(caller) and await device_role(
                            self.pool, turn.scope.owner, caller.get("channel_account_stated"))
                    if valid and credential_state.enabled():
                        snapshot = await asyncio.to_thread(credential_state.active)
                        valid = snapshot["epoch"] == turn.scope.credential_epoch == credential_state.loaded_epoch()
                        if is_app(caller) or caller.get("token_type") == "portal":
                            valid = valid and caller.get("service_epoch", 0) == snapshot.get("revocation_epoch", 0)
                except (ExecutionError, SettingsError, asyncpg.PostgresError, OSError):
                    failed_checks += 1
                    valid = failed_checks < 2
                else:
                    failed_checks = 0
                if not valid:
                    self._cancel(producer)
                    return
            try:
                supersede = await self.store.heartbeat(self.pool, turn.scope, turn.request_id, turn.fence)
            except Exception:
                # Nothing takes a lease over because a heartbeat is late: recovery is
                # keyed on the gateway's session lock, and losing that lock stops every
                # task in run(). So a failed write is retried, never a reason to cancel.
                logger.warning("Could not renew a conversation turn lease; trying again", exc_info=True)
                continue
            if supersede is None or supersede:
                self._cancel(producer, superseded=not turn.autonomous)
                return

    async def relay(self, turn, frame, session, caller, history=None, emit=_ignore, *, queued=False, origin_socket=None):
        from routers.chat import run_conversation_turn, index_after_turn, fail_reply
        worker = asyncio.current_task()
        self.active[turn.request_id] = worker
        self.conversation_streams[turn.scope.key] = worker
        if not turn.autonomous and (is_app(caller) or caller.get("token_type", "human") in {"portal", "human"}):
            self.owner_streams[worker] = turn.scope.owner
            turn.budget = ActiveBudget(worker)
        heartbeat = asyncio.create_task(self._heartbeat(turn, worker, caller))
        error = None
        cid = str(turn.scope.conversation_id)
        rid = frame.get("request_id") or str(turn.request_id)
        worker._wire_id = rid
        reply = turn.live = Reply(turn.scope.owner, cid, rid, turn.metadata.get("turn_origin", "owner"),
                                  frame.get("face_id") or session.get("face_id") or turn.face_id or "assistant")
        terminal = notice = None

        async def observe(event):
            nonlocal error, terminal, notice
            if turn.budget:
                turn.budget.observe(event)
                if turn.budget.expired and event["type"] == "message_complete":
                    event = dict(event, **turn.budget.error_event())
                    if event.get("failure"):
                        event["message"] = event["failure"]["text"]
            kind = event["type"]
            # An error followed by more output is a notice. At EOF it is the
            # terminal frame itself, and must only be delivered once.
            if notice:
                await self.live.broadcast(reply, notice)
                notice = None
            if kind == "error":
                error = event["code"]
                notice = event
            elif kind in {"message_complete", "generation_stopped"}:
                terminal = event
            elif kind != "tool_activity" or event.get("tool") != "model_wait":
                if kind == "builder_wait" and event.get("activity") in ("asking", "running"):
                    # Following clients replace a step by number. Keep the original
                    # wait frame for the approval clock and older clients.
                    await self.live.broadcast(reply, dict(type="tool_activity", phase="start",
                        tool=event["operation"], outcome=event["activity"], filename=event.get("filename")))
                await self.live.broadcast(reply, event)
            if kind != "segment_saved":
                if queued or turn.autonomous:
                    event = dict(event, **reply.ids, turn_origin=reply.origin)
                    await self.publish(turn.scope.owner, event, exclude=origin_socket, older=True)
                if not following(origin_socket):
                    await emit(event)

        async def end_reply():
            last = terminal or notice
            if turn.budget and turn.budget.expired:
                last = notice or turn.budget.error_event()
            elif getattr(worker, "_superseded", False):
                last = {"type": "generation_stopped", "code": "superseded"}
            elif reason := getattr(worker, "_stopped_reason", None):
                last = dict(terminal or {"type": "message_complete", "message_id": None}, stopped_reason=reason)
            if not last:
                last = {"type": "error", "code": error or "upstream_error",
                        "message": "The reply was interrupted."}
            try:
                await self._finish(turn, error)
            finally:
                await self.live.broadcast(reply, last, final=True)
            if (turn.finished and turn.budget and not error and last["type"] == "message_complete"
                    and last.get("message_id") and not last.get("stopped_reason") and not last.get("failure")
                    and owner.owner_mapping(turn.scope.owner)):
                from reply_suggestions import suggest
                self.start_task(suggest(self, turn.scope, last["message_id"], "phone" if is_app(caller) else "pc"))

        try:
            await self.live.broadcast(reply)
            if queued:
                await self.work_changed(turn.scope.owner, "queue", cid, "A waiting message changed")
            await run_conversation_turn(
                observe, str(turn.scope.conversation_id), frame, session, self.pool,
                turn.scope.owner, history, caller, admission=turn,
            )
        except ExecutionError as exc:
            error = exc.code
            await observe({"type": "error", "code": exc.code, "message": "Conversation turn is no longer authorized."})
        except asyncio.CancelledError:
            if not turn.budget or not turn.budget.expired:
                error = "cancelled"
                raise
            await observe(turn.budget.error_event())
        except Exception as exc:
            if turn.saving or turn.finished:
                raise  # never replay an uncertain write
            from core.backends.provider_failure import reply_failure
            from core.execution.agent_turn import changes_something
            tid = uuid4().hex
            safe = RuntimeError(type(exc).__name__)
            logger.error("Reply failed conversation_id=%s turn_id=%s", cid, tid,
                         exc_info=(type(safe), safe, exc.__traceback__))
            text = "".join(reply.parts)
            problem = reply_failure("internal_error", partial=bool(text.strip()),
                changed=any(s["ms"] is not None and changes_something(s["tool"]) for s in reply.steps))
            await fail_reply(observe, cid, self.pool, turn, dict(turn.metadata, turn_id=tid, request_id=rid),
                             problem, code="upstream_error", partial=text)
        finally:
            if turn.budget:
                turn.budget.timer.cancel()
                self.owner_streams.pop(worker, None)
            heartbeat.cancel()
            cleanup = asyncio.create_task(end_reply())
            try:
                await asyncio.shield(cleanup)
            except asyncio.CancelledError:
                await cleanup
                raise
            except Exception:
                self.abandoned.add(turn.request_id)
                raise
            finally:
                await asyncio.gather(heartbeat, return_exceptions=True)
                self.active.pop(turn.request_id, None)
                if self.conversation_streams.get(turn.scope.key) is worker:
                    self.conversation_streams.pop(turn.scope.key)
                self.changed.set()
                if not turn.autonomous or turn.finished:
                    index_after_turn(self.pool, str(turn.scope.conversation_id), turn.scope.owner)

    async def _finish(self, turn, error):
        if turn.finished:
            return
        async with self.transaction() as conn:
            if not turn.batch:
                await self.store._conversation(conn, turn.scope, allow_archived=True)
                await self.store.release_owner_turn(conn, turn.scope, turn.request_id, turn.fence)
                return
            if error in {"wake_scope_changed", "wake_conversation_not_found", "credential_epoch_changed",
                         "wake_turn_fenced", "wake_source_unavailable", "wake_rate_limited"}:
                outcome, reason = "suppressed", {
                    "wake_scope_changed": "scope_changed", "wake_conversation_not_found": "archived",
                    "credential_epoch_changed": "credential_epoch_changed", "wake_source_unavailable": "source_missing",
                }.get(error, "suppressed")
            elif error == "invalid_pin":
                outcome, reason = "failed", "invalid_pin"
            elif turn.autonomous and not turn.dispatched:
                await self.store.recover_turn(
                    conn, turn.scope, dict(turn.state, autonomous=True),
                    retry_delay=0 if error == "cancelled" else value("wake.poll_seconds"),
                )
                return
            elif error in {"upstream_error", "core_restarting"}:
                outcome, reason = "failed", "provider_unavailable"
            else:
                outcome, reason = "interrupted", "dispatch_unknown" if turn.dispatched else "cancelled"
            try:
                receipt = await self.store.abandon_batch(
                    conn, turn.scope, turn.request_id, turn.fence, outcome=outcome, reason=reason,
                )
                if receipt and turn.autonomous and reason == "dispatch_unknown":
                    await self._interruption_note(conn, turn.scope, receipt)
            except ExecutionError as exc:
                if exc.code != "wake_conversation_not_found":
                    raise

    async def _interruption_note(self, conn, scope, receipt):
        visible = await conn.fetchval(
            """SELECT c.id FROM conversations c JOIN conversation_wake_state s ON s.conversation_id=c.id
               WHERE (s.lane,s.owner,s.conversation_id)=($1,$2,$3)
                 AND c.user_id=s.owner AND NOT c.is_archived AND s.credential_epoch=$4
                 AND c.project_id IS NOT DISTINCT FROM s.project_id
                 AND (c.project_id IS NULL OR EXISTS (
                     SELECT FROM projects p WHERE p.id=c.project_id AND p.user_id=s.owner AND NOT p.is_archived))""",
            *scope.key, scope.credential_epoch,
        )
        if visible is not None and owner.owner_mapping(scope.owner) and await self.epoch(scope.owner) == scope.credential_epoch:
            await _insert_message(
                conn, scope, turn_message_id(receipt["request_id"], "interrupted"), "system",
                "Bob's wake turn was interrupted before its outcome could be recorded.",
                {"kind": "wake_note", "turn_origin": "wake", "reason": "dispatch_unknown",
                 "request_id": str(receipt["request_id"]), "wake_references": [str(i) for i in receipt["trigger_ids"]]},
            )

    async def _recover(self):
        for row in await self.store.open_turns(self.pool, self.lane):
            owned = row["gateway_id"] == self.id
            if owned and row["active_request_id"] not in self.abandoned:
                continue
            epoch = row["turn_credential_epoch"] if row["autonomous"] is not None else row["credential_epoch"]
            scope = WakeScope(self.lane, row["owner"], row["conversation_id"], epoch)
            try:
                async with self.transaction() as conn:
                    if not owned and row["gateway_id"] and not await conn.fetchval(
                        "SELECT pg_try_advisory_xact_lock(hashtextextended('turn-gateway:' || $1::uuid::text, 0))",
                        row["gateway_id"],
                    ):
                        continue
                    try:
                        receipt = await self.store.recover_turn(conn, scope, row)
                    except ExecutionError as exc:
                        if exc.code == "wake_conversation_not_found":
                            continue
                        raise
                    if receipt and row["autonomous"]:
                        await self._interruption_note(conn, scope, receipt)
            except Exception:
                logger.exception("Could not recover the open turn of conversation %s", row["conversation_id"])
                continue
            self.abandoned.discard(row["active_request_id"])

    async def _retire_stale_wakes(self, user_id, epoch):
        rows = await self.pool.fetch(
            """SELECT s.conversation_id, s.credential_epoch, c.is_archived,
                      c.project_id IS DISTINCT FROM s.project_id AS moved
               FROM conversation_wake_state s JOIN conversations c ON c.id=s.conversation_id
               WHERE s.lane=$1 AND s.owner=$2 AND c.user_id=s.owner
                 AND (s.credential_epoch<>$3 OR c.project_id IS DISTINCT FROM s.project_id
                      OR (c.is_archived AND s.pause_reason IS DISTINCT FROM 'archived'))""", self.lane, user_id, epoch,
        )
        for row in rows:
            scope = WakeScope(self.lane, user_id, row["conversation_id"], epoch)
            async with self.transaction() as conn:
                try:
                    if row["credential_epoch"] < epoch:
                        await self.store.retire_credential_epoch(conn, scope)
                    if row["is_archived"] or row["moved"]:
                        await self.store.retire_conversation(conn, scope)
                except ExecutionError as exc:
                    if exc.code not in {"wake_conversation_not_found", "credential_epoch_changed"}:
                        raise

    async def _claim_wake(self):
        user_id = os.environ.get("BOB_DEFAULT_OWNER", "").strip()
        if not owner.owner_mapping(user_id):
            return None
        epoch = await self.epoch(user_id)
        async with self.transaction() as conn:
            batch = await self.store.claim_ready(
                conn, self.lane, credential_epochs={user_id: epoch}, gateway_id=self.id,
            )
            if not batch:
                return None
            scope = WakeScope(self.lane, user_id, batch["turn"]["conversation_id"], epoch)
            state = await self.store.lock_conversation(conn, scope)
            face = await conn.fetchval("SELECT face_id FROM conversations WHERE id=$1", scope.conversation_id)
        turn = TurnAdmission(self, scope, state, batch, face_id=face)
        return turn, {"content": wake_context.WAKE_TASK, "request_id": str(turn.request_id)}

    async def _claim_queued_owner(self):
        from core import credential_state
        from core.channel_state import channel_current
        from routers.conversations import workflow_owner
        async with self.transaction() as conn:
            row = await conn.fetchrow(
                """SELECT q.* FROM conversation_owner_turn_queue q JOIN conversation_wake_state s
                         USING (lane,owner,conversation_id)
                   JOIN conversations c ON c.id=s.conversation_id
                   WHERE q.lane=$1 AND s.active_request_id IS NULL
                     AND q.id=(SELECT older.id FROM conversation_owner_turn_queue older
                               WHERE (older.lane,older.owner,older.conversation_id)=(q.lane,q.owner,q.conversation_id)
                               ORDER BY older.position NULLS LAST,older.id LIMIT 1)
                     AND (q.gateway_id=$2 OR pg_try_advisory_xact_lock(
                          hashtextextended('turn-gateway:' || q.gateway_id::text, 0)))
                   ORDER BY q.id LIMIT 1
                   FOR NO KEY UPDATE OF c SKIP LOCKED FOR UPDATE OF s SKIP LOCKED""", self.lane, self.id,
            )
            if row is None:
                return None
            # A delete, edit or Send now could have committed between the
            # candidate scan and the conversation lock. Read the head again
            # under both locks so an old snapshot cannot undo the change.
            current = await conn.fetchrow(
                f"""SELECT * FROM conversation_owner_turn_queue WHERE {SCOPE}
                    ORDER BY position NULLS LAST,id LIMIT 1""",
                self.lane, row["owner"], row["conversation_id"])
            if current is None or current["request_id"] != row["request_id"]:
                self.changed.set()
                return None
            row = current
            queue_id = row["request_id"]
            scope = WakeScope(self.lane, row["owner"], row["conversation_id"], row["credential_epoch"])
            caller = json.loads(row["caller"])
            valid = scope.credential_epoch == await self.epoch(scope.owner)
            if valid and caller.get("token_type") == "channel":
                valid = channel_current(caller) and (
                    not credential_state.enabled()
                    or caller.get("service_epoch", 0) == credential_state.active().get("revocation_epoch", 0)
                )
            if valid and is_app(caller):
                from routers.phones import device_role
                caller["device_role"] = await device_role(conn, scope.owner, caller.get("channel_account_stated"))
                valid = bool(caller["device_role"])
            valid = valid and not await workflow_owner(conn, scope.owner, str(scope.conversation_id))
            request = json.loads(row["frame"])
            request["conversation_id"] = str(scope.conversation_id)
            if not request["frame"].get("request_id"):
                request["frame"]["request_id"] = str(queue_id)
            # The picker is durable. A queued turn may have waited through a model change.
            for key in ("backend", "model"):
                request["session"].pop(key, None)
            turn = history = None
            if valid:
                try:
                    state = await self.store.lock_conversation(conn, scope)
                    if state["project_id"] == row["project_id"]:
                        caller["exp"] = int(time.time()) + 600
                        turn, history = await self._begin_owner(
                            conn, scope, request["frame"], caller, queue_id, retry_user_id=request.get("retry_user_id"),
                        )
                except ExecutionError as exc:
                    if exc.code not in {"wake_conversation_not_found", "wake_scope_changed", "credential_epoch_changed"}:
                        raise
            if turn is None:
                from routers.chat import owner_message, _save_message
                content, metadata = owner_message(request["frame"], caller)
                if request.get("retry_user_id"):
                    await conn.execute("""UPDATE messages SET metadata=metadata || '{"not_answered":true}'::jsonb
                                          WHERE id=$1 AND conversation_id=$2""",
                                       UUID(request["retry_user_id"]), scope.conversation_id)
                else:
                    await _save_message(conn, request["conversation_id"], "user", content,
                                        dict(metadata, not_answered=True))
            await conn.execute("DELETE FROM conversation_owner_turn_queue WHERE request_id=$1", queue_id)
        return queue_id, turn, history, request, caller

    async def _run_queued_owner(self, queue_id, turn, history, request, caller):
        observer, socket = self.observers.pop(queue_id, (_ignore, None))
        cid = request["conversation_id"]
        if turn is None:
            await self.work_changed(caller["sub"], "queue", cid, "A waiting message changed")
            reply = Reply(caller["sub"], cid, request["frame"]["request_id"], "owner", request["frame"].get("face_id"))
            event = dict(type="error", code="turn_scope_changed",
                         message="The chat or sign-in changed before Bob could answer this message.")
            await self.live.broadcast(reply)
            await self.live.broadcast(reply, event, final=True)
            if not following(socket):
                await observer(dict(event, **reply.ids))
            return
        await self.relay(turn, request["frame"], request["session"], caller, history, observer,
                         queued=True, origin_socket=socket)

    def start_task(self, coroutine):
        task = asyncio.create_task(coroutine)
        self.tasks.add(task)

        def done(finished):
            self.tasks.discard(finished)
            if not finished.cancelled() and (error := finished.exception()) is not None:
                safe = RuntimeError(type(error).__name__)
                logger.error("Conversation turn failed", exc_info=(type(safe), safe, error.__traceback__))
        task.add_done_callback(done)
        return task

    async def _serve(self, guard):
        startup_at = await guard.fetchval("SELECT clock_timestamp()")
        while True:
            self.changed.clear()
            await guard.fetchval("SELECT 1")
            await self._step(self._publish_looks, startup_at)
            await self._step(self._publish_work)
            await self._step(self._publish_waiting)
            if await guard.fetchval("SELECT to_regclass('conversation_owner_turn_queue')") is not None:
                # Only the loss of the guard connection above ends this gateway's
                # session and its tasks. A fault in one step below is logged and the
                # step runs again on the next poll, so a bad wake row can never cancel
                # or block an owner's turn.
                await self._step(self._recover)
                self.ready.set()
                await self._admit_ready_turns(startup_at)
            try:
                await asyncio.wait_for(self.changed.wait(), timeout=value("wake.poll_seconds"))
            except TimeoutError:
                pass

    async def _step(self, step, *args):
        """Run one worker step; report a fault and return None so the next poll retries it."""
        try:
            return await step(*args)
        except ExecutionError as exc:
            if exc.status != 503:
                logger.exception("Conversation turn worker step %s failed", step.__name__)
            else:
                logger.warning("Conversation turn worker is waiting for authority: %s", exc.code)
        except Exception:
            logger.exception("Conversation turn worker step %s failed", step.__name__)
        return None

    async def _retire_stale(self):
        user_id = os.environ.get("BOB_DEFAULT_OWNER", "").strip()
        if owner.owner_mapping(user_id):
            await self._retire_stale_wakes(user_id, await self.epoch(user_id))

    async def _scan_due(self, startup_at):
        candidates = await self.store.due_conversations(self.pool, self.lane)
        for candidate in candidates:
            await self._step(self._scan_conversation, candidate, startup_at)

    async def _scan_conversation(self, candidate, startup_at):
        user_id = candidate["owner"]
        if not owner.owner_mapping(user_id):
            return
        scope = WakeScope(self.lane, user_id, candidate["conversation_id"], await self.epoch(user_id))
        async with self.transaction() as conn:
            state = await self.store.lock_conversation(conn, scope)
            await self.verify_wake_scope(conn, scope, state)
            await self.store.scan_due(conn, scope, startup_at=startup_at)

    async def _admit_ready_turns(self, startup_at):
        await self._step(self._retire_stale)
        await self._step(self._scan_due, startup_at)
        limit = value("wake.concurrent_turns_per_lane")
        for _ in range(limit):
            queued = await self._step(self._claim_queued_owner)
            if queued is None:
                break
            self.start_task(self._run_queued_owner(*queued))
        for _ in range(limit):
            claimed = await self._step(self._claim_wake)
            if claimed is None:
                break
            turn, frame = claimed
            self.start_task(self.relay(turn, frame, {}, None))

    async def run(self):
        while True:
            try:
                async with self.pool.acquire() as guard:
                    await guard.execute(
                        "SELECT pg_advisory_lock(hashtextextended('turn-gateway:' || $1::uuid::text, 0))", self.id)
                    try:
                        await self._serve(guard)
                    finally:
                        self.ready.clear()
                        tasks = tuple(self.tasks)
                        for task in tasks:
                            self._cancel(task, reason="restarted")
                        await asyncio.gather(*tasks, return_exceptions=True)
            except Exception:
                logger.exception("Conversation turn worker will retry")
                self.id = uuid4()
                await asyncio.sleep(value("wake.poll_seconds"))

    def start(self):
        self.runner = asyncio.create_task(self.run(), name="conversation-turn-worker")

    def conversation_stream(self, owner_id, conversation_id):
        return self.conversation_streams.get((self.lane, owner_id, UUID(conversation_id)))

    async def _publish_waiting(self):
        # A change notice carries no private card data. Each phone re-reads
        # the feed under its own current role. Poll once per connected owner.
        from routers.channels import waiting_items
        owners = {user for user, sockets in self.app_sockets.items()
                  if any(following(ws) or is_app(getattr(ws, "_channel_claims", {})) for ws in sockets)}
        for user in self.waiting_snapshots.keys() - owners:
            del self.waiting_snapshots[user]
        for user in owners:
            items = await waiting_items(self.pool, user, decide=False, app=True)
            snapshot = sorted((item["kind"], item["id"], item.get("status")) for item in items)
            previous = self.waiting_snapshots.get(user, [])
            self.waiting_snapshots[user] = snapshot
            if previous != snapshot:
                await self.publish(user, {"type": "waiting_changed"})

    async def _publish_work(self):
        # The undo log reflects both gateway and core commits. Keep a separate
        # cursor per subscriber so a new device never replays old changes.
        for user, sockets in tuple(self.app_sockets.items()):
            followers = [ws for ws in sockets if following(ws) and hasattr(ws, "_work_revision")]
            if not followers:
                continue
            rows = await self.pool.fetch(
                """SELECT kind,id,revision,change_id,summary,author,author_kind FROM work_changes
                   WHERE lane=$1 AND owner=$2 AND revision>$3 ORDER BY revision""",
                self.lane, user, min(ws._work_revision for ws in followers))
            for row in rows:
                targets = [ws for ws in followers if ws._work_revision < row["revision"]]
                event = {"type": "work_changed", **row}
                await asyncio.gather(*(deliver(ws, event) for ws in targets), return_exceptions=True)
                for ws in targets:
                    ws._work_revision = row["revision"]

    async def _publish_looks(self, startup_at):
        owners = list(self.app_sockets)
        if not owners:
            return
        rows = await self.pool.fetch(
            """SELECT DISTINCT ON (owner) owner,revision,author,author_kind,summary,note
               FROM owner_looks WHERE lane=$1 AND owner=ANY($2::text[])
                 AND created_at > $3 AND summary <> 'no changes'
               ORDER BY owner,revision DESC""", self.lane, owners, startup_at)
        for row in rows:
            event = dict(row)
            user = event.pop("owner")
            if self.look_revisions.get(user, 0) < event["revision"]:
                await self.publish(user, {"type": "look_changed", **event})
                self.look_revisions[user] = event["revision"]

    async def publish(self, owner_id, event, *, exclude=None, older=False):
        sockets = tuple(self.app_sockets.get(owner_id, ()))

        def subscribed(ws):
            if older:
                return not following(ws)
            if event["type"] == "look_changed" or following(ws):
                return True
            return event["type"] == "waiting_changed" and is_app(getattr(ws, "_channel_claims", {}))

        await asyncio.gather(*(deliver(ws, event) for ws in sockets if ws is not exclude and subscribed(ws)),
                             return_exceptions=True)

    async def work_changed(self, owner, kind, identifier, summary):
        await self.publish(owner, dict(type="work_changed", kind=kind, id=str(identifier), summary=summary,
                                       revision=None, change_id=None, author="You", author_kind="person"))

    async def stop(self):
        if self.runner is not None:
            self.stopping = True
            self.ready.clear()
            self.runner.cancel()
            await asyncio.gather(self.runner, return_exceptions=True)
