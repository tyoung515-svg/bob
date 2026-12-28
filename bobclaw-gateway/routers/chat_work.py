"""Owner chat views and mutations shared by the two apps."""

import asyncio
import hashlib
import json
from datetime import UTC, datetime
from uuid import UUID

from aiohttp import web
from core.execution.api import lane_id
from core.execution.wake_store import SCOPE, WakeScope

from app_state import POSTGRES_POOL_KEY
from channel_auth import account, is_app
from conversation_turns import TURN_RUNTIME

from .look import is_look_owner


def require_chat_access(request, *, messengers=False, agents=False, decide=False):
    """Keep standalone human chat and the two existing messenger lists intact."""
    claims = request.get("user", {})
    if is_look_owner(claims):
        if decide and is_app(claims) and claims.get("device_role") != "approve":
            raise web.HTTPForbidden()
        return
    if agents and claims.get("token_type") == "agent":
        return
    if (
        messengers
        and claims.get("token_type") == "channel"
        and claims.get("channel_kind", "telegram") in {"telegram", "discord"}
    ):
        return
    if (
        claims.get("token_type", "human") in {"human", "portal"}
        and not claims.get("session_kind")
        and not claims.get("audience")
    ):
        return
    raise web.HTTPForbidden()


def problem(status, code, detail, **extra):
    return web.json_response({"error": {"code": code, "detail": detail}, **extra}, status=status)


def stamped(request, answer):
    packed = json.dumps(answer, sort_keys=True, separators=(",", ":")).encode()
    stamp = hashlib.sha256(packed).hexdigest()
    return web.json_response(
        dict(stamp=stamp, **({"unchanged": True} if request.query.get("known") == stamp else answer))
    )


def paging(request, default=50):
    try:
        return max(1, min(int(request.query.get("limit", default)), 100)), max(
            0, int(request.query.get("offset", 0))
        )
    except ValueError:
        raise web.HTTPBadRequest(text="Choose a page number.") from None


async def changed(request, identifier, summary, kind="chat"):
    runtime = request.app.get(TURN_RUNTIME)
    if runtime:
        await runtime.work_changed(request["user"]["sub"], kind, identifier, summary)


def owns(request, caller):
    user = request["user"]
    if is_app(user):
        return (
            is_app(caller)
            and bool(account(request))
            and caller.get("channel_account_stated") == account(request)
        )
    return bool(user.get("jti")) and caller.get("jti") == user["jti"]


async def queue_rows(conn, request, key):
    rows = await conn.fetch(
        f"""SELECT * FROM conversation_owner_turn_queue WHERE {SCOPE}
                               ORDER BY position NULLS LAST,id""",
        *key,
    )
    result = {}
    for n, row in enumerate(rows, 1):
        data = json.loads(row["frame"])
        frame = data["frame"]
        rid = frame.get("request_id") or str(row["request_id"])
        item = dict(
            request_id=rid,
            conversation_id=str(key[2]),
            content=frame["content"],
            face_id=frame.get("face_id") or data["session"].get("face_id"),
            position=n,
            mine=owns(request, json.loads(row["caller"])),
            created_at=row["created_at"].isoformat(),
        )
        result[rid] = (item, row["request_id"])
    return result


async def queue_items(conn, request, key):
    return [item for item, _ in (await queue_rows(conn, request, key)).values()]


async def queue_or_seen(request):
    claims = request.get("user", {})
    if not is_look_owner(claims):
        return problem(403, "forbidden", "Only the owner can do this.")
    missing = problem(404, "not_found", "This message was removed or never waited here.")
    try:
        cid = UUID(request.match_info["conv_id"])
    except ValueError:
        return missing
    owner = claims["sub"]
    key = lane_id(), owner, cid
    runtime = request.app.get(TURN_RUNTIME)
    rid = request.match_info.get("request_id")
    cut = removed = None
    try:
        body = await request.json() if request.method in {"PUT", "PATCH"} else {}
        if not isinstance(body, dict):
            raise ValueError()
    except ValueError:
        return problem(422, "invalid_args", "Check the message.")
    async with request.app[POSTGRES_POOL_KEY].acquire() as conn, conn.transaction():
        if not await conn.fetchval(
            """SELECT id FROM conversations WHERE id=$1 AND user_id=$2
                                      AND NOT is_archived FOR NO KEY UPDATE""",
            cid,
            owner,
        ):
            return missing
        if request.method == "PUT":
            if set(body) != {"message_id"}:
                return problem(422, "invalid_args", "Choose a reply.", field="message_id")
            at = None
            if body["message_id"] is not None:
                try:
                    mid = UUID(str(body["message_id"]))
                except ValueError:
                    return missing
                at = await conn.fetchval(
                    """SELECT created_at FROM messages
                                            WHERE id=$1 AND conversation_id=$2 AND role='assistant'""",
                    mid,
                    cid,
                )
                if at is None:
                    return missing
            unread = await conn.fetchval(
                """UPDATE conversations c SET seen_at=CASE WHEN $2::timestamptz IS NULL
                    THEN NULL ELSE greatest(seen_at,$2) END WHERE id=$1 RETURNING EXISTS(
                    SELECT FROM messages WHERE conversation_id=c.id AND role='assistant'
                    AND (c.seen_at IS NULL OR created_at>c.seen_at))""",
                cid,
                at,
            )
            result = dict(unread=unread, conversation_id=str(cid))
        elif request.method == "GET":
            items = await queue_items(conn, request, key)
            limit, offset = paging(request, 20)
            return stamped(
                request,
                dict(items=items[offset : offset + limit], limit=limit, offset=offset, total=len(items)),
            )
        else:
            state = await conn.fetchrow(
                f"SELECT * FROM conversation_wake_state WHERE {SCOPE} FOR UPDATE", *key
            )
            rows = await queue_rows(conn, request, key)
            if rid not in rows:
                if await conn.fetchval(
                    """SELECT 1 FROM messages WHERE conversation_id=$1 AND role='user'
                                          AND metadata->>'request_id'=$2""",
                    cid,
                    rid,
                ):
                    return problem(409, "already_started", "Bob has already started on this message.")
                if request.method == "DELETE" and await conn.fetchval(
                    f"SELECT 1 FROM removed_messages WHERE {SCOPE} AND request_id=$4", *key, rid
                ):
                    return web.json_response(dict(removed=True, request_id=rid))
                return missing
            item, queue_id = rows[rid]
            if is_app(claims) and claims.get("device_role") != "approve" and not item["mine"]:
                return problem(403, "channel_not_allowed", "This phone can only change its own messages.")
            if request.method == "DELETE":
                await conn.execute("DELETE FROM conversation_owner_turn_queue WHERE request_id=$1", queue_id)
                await conn.execute(
                    """INSERT INTO removed_messages(lane,owner,conversation_id,request_id)
                    VALUES($1,$2,$3,$4) ON CONFLICT(lane,owner,conversation_id,request_id)
                    DO UPDATE SET removed_at=now()""",
                    *key,
                    rid,
                )
                removed = queue_id
                result = dict(removed=True, request_id=rid)
            elif set(body) == {"now"} and body["now"] is True:
                cut = await runtime.move_first(
                    conn, WakeScope(*key, state["credential_epoch"]), queue_id, state
                )
                result = dict(item=dict(item, position=1))
            elif set(body) == {"content"} and isinstance(body["content"], str) and body["content"].strip():
                await conn.execute(
                    """UPDATE conversation_owner_turn_queue SET
                    frame=jsonb_set(frame,'{frame,content}',to_jsonb($2::text)) WHERE request_id=$1""",
                    queue_id,
                    body["content"],
                )
                result = dict(item=dict(item, content=body["content"]))
            else:
                return problem(422, "invalid_args", "Write a message or choose Send now.", field="content")
    if rid:
        if runtime:
            runtime.observers.pop(removed, None)
            runtime.interrupt(cut)
        await changed(request, cid, "A waiting message changed", "queue")
    else:
        await changed(request, cid, "Marked unread" if unread else "Read on another device")
    return web.json_response(result)


async def chat_rows(request, cid=None, *, unfiltered=False):
    from .channels import waiting_items
    from .conversations import _record_to_dict, _running_field

    user = request["user"]["sub"]
    pool = request.app[POSTGRES_POOL_KEY]
    runtime = request.app.get(TURN_RUNTIME)
    activity = {}
    for item in await waiting_items(pool, user, decide=False, app=True):
        identifier = item.get("conversation_id")
        if not identifier:
            continue
        if item["needs_you"]:
            state = "needs_you"
        elif item["kind"] == "run" and item["status"] in ("running", "accepted", "queued", "recovering"):
            state = "working"
        else:
            continue
        if activity.get(identifier, {}).get("is") == "needs_you":
            continue
        title = (item.get("about") or {}).get("title")
        if not title and item["kind"] in ("question", "builder"):
            title = item.get("summary")
        activity[identifier] = {
            "is": state,
            "text": title,
            "conversation_id": identifier,
            "since": datetime.fromtimestamp(item["at"], UTC).isoformat() if item.get("at") else None,
        }
    if runtime:
        for reply in list(runtime.live.running.values()):
            identifier = reply.ids["conversation_id"]
            if reply.owner == user:
                activity.setdefault(
                    identifier,
                    {
                        "is": "working",
                        "since": reply.started,
                        "conversation_id": identifier,
                        "text": reply.steps[-1]["text"] if reply.steps else None,
                    },
                )
    extra, args = _running_field(request.app, "$4")
    query = {} if unfiltered else request.query
    rows = await pool.fetch(
        f"""
        SELECT c.id,c.title,c.face_id,c.model_preference,c.backend_preference,c.profile,c.locale,
               c.project_id,p.name AS project_name,to_jsonb(c)->>'archived_project_id' AS archived_project_id,c.updated_at{extra},
               EXISTS(SELECT FROM messages WHERE conversation_id=c.id AND role='assistant'
                     AND (c.seen_at IS NULL OR created_at>c.seen_at)) AS unread,
               (SELECT CASE WHEN metadata->'failure' IS NOT NULL THEN 'Could not finish' ELSE left(content, CASE WHEN strpos(left(content,128),'```bob-')>0 THEN 8192 ELSE 120 END) END
                FROM messages WHERE conversation_id=c.id
                ORDER BY created_at DESC,id DESC LIMIT 1) AS last_message_preview
        FROM conversations c LEFT JOIN projects p ON p.id=c.project_id AND p.user_id=c.user_id AND NOT p.is_archived
        WHERE c.user_id=$1 AND NOT c.is_archived AND ($2::uuid IS NULL OR c.id=$2)
          AND strpos(lower(coalesce(c.title,'')),lower($3))>0
        ORDER BY c.updated_at DESC,c.id DESC
        """,
        user,
        cid,
        "" if cid else query.get("q", ""),
        *args,
    )
    items = []
    for record in rows:
        row = {"running": False, **_record_to_dict(record)}
        if row["archived_project_id"] is None:
            del row["archived_project_id"]
        identifier = row["id"]
        face = row["face_id"] or "assistant"
        current = activity.get(identifier)
        if not current and row["running"]:
            current = {
                "is": "working",
                "text": None,
                "since": row["updated_at"],
                "conversation_id": identifier,
            }
        row["activity"] = dict(current, face_id=face) if current else None
        if not cid and (
            (query.get("face_id") and query["face_id"] != face)
            or (query.get("project_id") and query["project_id"] != row["project_id"])
            or (query.get("unread") == "1" and not row["unread"])
            or (query.get("running") == "1" and not row["running"])
            or (query.get("needs_you") == "1" and (current or {}).get("is") != "needs_you")
        ):
            continue
        items.append(row)
    return items


async def chat_page(request):
    limit, offset = paging(request)
    rows = await chat_rows(request)
    answer = dict(items=rows[offset : offset + limit], limit=limit, offset=offset, total=len(rows))
    if not offset and not set(request.query).intersection(
        {"q", "face_id", "project_id", "running", "needs_you", "unread"}
    ):
        agents = {}
        for row in rows:
            face = row["face_id"] or "assistant"
            agent = agents.setdefault(
                face, dict(face_id=face, chats=0, working=0, unread=0, needs_you=0, newest=row)
            )
            agent["chats"] += 1
            agent["unread"] += int(row["unread"])
            agent["working"] += int(row["running"])
            agent["needs_you"] += int((row["activity"] or {}).get("is") == "needs_you")
        answer["agents"] = sorted(agents.values(), key=lambda a: (not a["needs_you"], not a["working"]))
    return stamped(request, answer)


async def full_chat(request, row):
    from .conversation_preferences import PreferenceError, conversation_preferences
    from .conversations import message_page

    cid = row["id"]
    rows = await chat_rows(request, cid)
    if not rows:
        raise web.HTTPNotFound()
    row.update(rows[0])
    page = await message_page(request, 50, None)
    try:
        effective = (await asyncio.wait_for(conversation_preferences(request, cid), 2))["effective"]
        model = dict(name=effective["name"], automatic=effective["source"] != "conversation")
    except (web.HTTPException, PreferenceError, TimeoutError):
        model = dict(name=row.get("model_preference"), automatic=not row.get("model_preference"))
    project = app = None
    if row["project_id"] and row["project_name"]:
        from .shared_work import views
        stage, app = await (await views(request)).project(row["project_id"])
        project = {k: stage[k] for k in ("id","name","board_column","due")}
    queued = await queue_items(
        request.app[POSTGRES_POOL_KEY], request, (lane_id(), row["user_id"], UUID(cid))
    )
    return stamped(
        request,
        dict(
            row,
            model=model,
            project=project,
            app=app,
            queued=queued,
            messages=page["items"],
            has_more=page["has_more"],
        ),
    )
