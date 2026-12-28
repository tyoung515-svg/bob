"""Background helper handoff. A stale or unavailable suggestion is simply omitted."""

import asyncio
import json
import logging
import time
from datetime import UTC, datetime
from uuid import UUID

import aiohttp
from core.context import suggestion
from core.context.windows import LOCAL_BACKENDS, is_cloud_backend
from core.execution import pc_modes
from core.inspection import redact

from config import config

logger = logging.getLogger(__name__)
TIMEOUT = 8


async def may_send(conn, lane, owner, epoch, cid):
    mode = await conn.fetchval(
        "SELECT mode FROM builder_modes WHERE lane=$1 AND owner=$2 AND conversation_id=$3",
        lane, owner, cid,
    )
    _, local = await pc_modes.status(conn, lane, owner, epoch, cid)
    return not {mode, (local.get("grant") or {}).get("mode")}.intersection({"auto", "yolo"})


async def eligible(conn, scope, message_id, app):
    from routers.channels import waiting_items
    from routers.conversations import workflow_owner

    lane, owner, cid = scope.key
    if not await conn.fetchval(
        """SELECT id FROM conversations WHERE id=$1 AND user_id=$2
                                AND NOT is_archived FOR NO KEY UPDATE""",
        cid,
        owner,
    ):
        return None
    row = await conn.fetchrow(
        """SELECT id,role,content,metadata FROM messages WHERE conversation_id=$1
                                 ORDER BY created_at DESC,id DESC LIMIT 1""",
        cid,
    )
    if not row or row["id"] != message_id or row["role"] != "assistant":
        return None
    meta = json.loads(row["metadata"] or "{}")
    backend = meta.get("backend")
    if not (is_cloud_backend(backend) or backend in LOCAL_BACKENDS) or meta.get("suggestion"):
        return None
    show = await conn.fetchval(
        """SELECT patch#>>'{composer,suggest,show}' FROM owner_looks
                                  WHERE lane=$1 AND owner=$2 ORDER BY revision DESC LIMIT 1""",
        lane,
        owner,
    )
    busy = await conn.fetchval(
        """SELECT EXISTS(SELECT FROM conversation_wake_state
                WHERE lane=$1 AND owner=$2 AND conversation_id=$3 AND active_request_id IS NOT NULL)
             OR EXISTS(SELECT FROM conversation_owner_turn_queue WHERE lane=$1 AND owner=$2 AND conversation_id=$3)""",
        *scope.key,
    )
    if show == "false" or busy:
        return None
    waiting = await waiting_items(conn, owner, decide=False, app=True)
    context = dict(
        show=True,
        started_by="person",
        app=app,
        ended=meta.get("stopped_reason") or "complete",
        newest=True,
        busy=False,
        workflow=await workflow_owner(conn, owner, str(cid)),
        waiting_for_person=any(i["needs_you"] and i.get("conversation_id") == str(cid) for i in waiting),
        local_chat=backend in LOCAL_BACKENDS,
        same_local_model=True,
        reply=row["content"],
    )
    # Core alone knows the enrolled helper. It checks local model equality before dispatch.
    if meta.get("error") or not suggestion.suggestion_wanted(context):
        return None
    return row["content"], backend, meta.get("model")


async def ask(data):
    data["iat"] = int(time.time())
    body = dict(envelope=data, vouch=suggestion.signature(data, config.BOBCLAW_SECRET))
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=TIMEOUT)) as session:
        async with session.post(config.CORE_URL.rstrip("/") + "/api/chat/suggest", json=body) as response:
            return await response.json() if response.status == 200 else {}


async def suggest(runtime, scope, identifier, app):
    try:
        async with asyncio.timeout(TIMEOUT):
            await _suggest(runtime, scope, identifier, app)
    except Exception as exc:
        logger.warning("No suggested reply: %s", type(exc).__name__)


async def _suggest(runtime, scope, identifier, app):
    mid = UUID(identifier)
    lane, owner, cid = scope.key
    async with runtime.transaction() as conn:
        current = await eligible(conn, scope, mid, app)
        if not current:
            return
        reply, backend, model = current
        rows = await conn.fetch(
            """SELECT left(content,1000) AS content,metadata->>'from_suggestion' AS suggested
                FROM messages WHERE conversation_id=$1 AND role='user'
                  AND metadata->>'kind' IS DISTINCT FROM 'operator_answer'
                  AND metadata->>'sender_kind' IS DISTINCT FROM 'agent'
                ORDER BY created_at DESC,id DESC LIMIT 7""",
            cid,
        )
    samples = dict(
        recent=[r["content"] for r in reversed(rows[:2])],
        voice=[r["content"] for r in rows if not r["suggested"]][:5],
        reply=reply if len(reply) <= 2000 else reply[:500] + "…" + reply[-1500:],
    )
    result = await ask(
        dict(
            samples=samples,
            lane=lane,
            owner=owner,
            conversation_id=str(cid),
            message_id=identifier,
            backend=backend,
            model=model,
        )
    )
    line = suggestion.suggestion_ok(result.get("text"))
    if not line or redact(line) != line:
        return
    async with runtime.transaction() as conn:
        if (
            await runtime.epoch(owner) != scope.credential_epoch
            or await eligible(conn, scope, mid, app) != current
        ):
            return
        send = await may_send(conn, lane, owner, scope.credential_epoch, cid)
        saved = dict(
            v=1,
            text=line,
            send=send,
            at=datetime.now(UTC).isoformat(),
            backend=result.get("backend"),
            model=result.get("model"),
        )
        await conn.execute(
            """UPDATE messages SET metadata=jsonb_set(metadata,'{suggestion}',$2::jsonb)
                              WHERE id=$1""",
            mid,
            json.dumps(saved),
        )
    await runtime.publish(
        owner,
        dict(type="reply_suggestion", conversation_id=str(cid), message_id=identifier, text=line, send=send),
    )
