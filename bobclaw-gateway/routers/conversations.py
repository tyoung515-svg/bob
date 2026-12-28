import json
import logging
from core.chat_preview import preview
from datetime import date, datetime
from decimal import Decimal
from unicodedata import category
from uuid import UUID

from aiohttp import web

from app_state import CONVERSATION_STATE_KEY, POSTGRES_POOL_KEY

logger = logging.getLogger(__name__)

from . import chat_work
from .look import is_look_owner

router = web.RouteTableDef()
for method, path in (("GET", "queued"), ("PATCH", "queued/{request_id}"),
                     ("DELETE", "queued/{request_id}"), ("PUT", "seen")):
    router.route(method, "/conversations/{conv_id}/" + path)(chat_work.queue_or_seen)


def _jsonable(value):
    if isinstance(value, dict):
        return {key: _jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(item) for item in value]
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, UUID):
        return str(value)
    return value


def _record_to_dict(record):
    row = _jsonable(dict(record))
    if 'last_message_preview' in row:
        row['last_message_preview'] = preview(row['last_message_preview'])
    return row


def _get_pool(request: web.Request):
    pool = request.app[POSTGRES_POOL_KEY]
    if pool is None:
        raise web.HTTPServiceUnavailable(text='{"error": "Postgres unavailable"}', content_type="application/json")
    return pool


def _get_user_id(request: web.Request) -> str:
    return request.get("user", {}).get("sub", "admin")


async def workflow_owner(pool,user_id,conversation_id):
    if pool is None: return None
    try: identifier=UUID(conversation_id)
    except (ValueError,TypeError,AttributeError): return None
    row=await pool.fetchrow('''SELECT r.id AS run_id,r.topology FROM agent_run_steps s JOIN agent_runs r
        ON (r.lane,r.owner,r.id)=(s.lane,s.owner,s.run_id) WHERE s.conversation_id=$1 AND r.owner=$2
        AND r.topology='workflow/v1' AND r.status NOT IN ('completed','stopped','expired','failed','blocked','unknown') LIMIT 1''',identifier,user_id)
    return row['run_id'] if row and row.get('topology')=='workflow/v1' else None


async def require_unowned(pool,user_id,conversation_id):
    import json
    run=await workflow_owner(pool,user_id,conversation_id)
    if run:
        raise web.HTTPConflict(text=json.dumps({'error':'conversation_owned_by_run','run_id':run}),content_type='application/json')


def _running_field(app, lane_param):
    from conversation_turns import TURN_RUNTIME

    runtime = app.get(TURN_RUNTIME) if app is not None else None
    if runtime is None or not runtime.ready.is_set():
        return "", ()
    # Recovery uses the gateway session lock, not the age of a heartbeat.
    # pg_locks exposes a bigint advisory key as two unsigned 32-bit halves.
    return f""", EXISTS (
        SELECT FROM conversation_wake_state s
        JOIN pg_locks l ON (l.classid::bigint << 32 | l.objid::bigint)
                         = hashtextextended('turn-gateway:' || s.gateway_id::text, 0)
        WHERE s.lane={lane_param} AND s.owner=c.user_id AND s.conversation_id=c.id
          AND s.active_request_id IS NOT NULL AND l.locktype='advisory'
          AND l.objsubid=1 AND l.granted AND l.mode='ExclusiveLock'
          AND l.database=(SELECT oid FROM pg_database WHERE datname=current_database())
    ) AS running""", (runtime.lane,)


async def owned_conversation(pool, user_id, conv_id, *, lock=False, app=None):
    extra, args = _running_field(app, "$3")
    row = await pool.fetchrow(
        f"""SELECT id, title, face_id, model_preference, backend_preference, profile, locale,
                  project_id, updated_at, is_archived, user_id{extra}
           FROM conversations c WHERE id = $1 AND user_id = $2 AND NOT is_archived"""
        + (" FOR NO KEY UPDATE" if lock else ""), conv_id, user_id, *args,
    )
    if row is None:
        raise web.HTTPNotFound()
    return row


async def turn_running(app, pool, user_id, conv_id):
    from conversation_turns import TURN_RUNTIME

    session = app.get(CONVERSATION_STATE_KEY, {}).get(f"{user_id}:{conv_id}", {})
    task = session.get("active_stream")
    if task is not None and not task.done():
        return True
    runtime = app.get(TURN_RUNTIME)
    if runtime is None:
        return False
    return await pool.fetchval(
        """SELECT EXISTS (SELECT 1 FROM conversation_wake_state
           WHERE lane=$1 AND owner=$2 AND conversation_id=$3 AND active_request_id IS NOT NULL)""",
        runtime.lane, user_id, conv_id,
    )


@router.get("/conversations/{conv_id}/waking")
@router.post("/conversations/{conv_id}/waking")
@router.delete("/conversations/{conv_id}/waking/timers/{timer_id}")
async def conversation_waking(request):
    if request.method == "DELETE":
        chat_work.require_chat_access(request, messengers=True)
    import asyncpg
    from channel_auth import check
    from conversation_turns import TURN_RUNTIME
    from core.execution import owner, wake_surface
    from core.execution.models import ExecutionError
    from core.execution.wake_store import WakeScope

    denied = check(request)
    if denied is not None:
        return denied
    claims = request.get("user", {})
    user_id = claims.get("sub")
    runtime = request.app.get(TURN_RUNTIME)
    try:
        if (claims.get("token_type", "human") not in {"human", "portal", "channel"}
                or not owner.owner_mapping(user_id)):
            raise ExecutionError("wake_conversation_not_found", 404)
        if runtime is None or not runtime.ready.is_set():
            raise ExecutionError("wake_storage_unavailable", 503)
        try:
            conversation = UUID(request.match_info["conv_id"])
        except ValueError:
            raise ExecutionError("wake_conversation_not_found", 404) from None
        body = {}
        if request.method == "POST":
            try:
                body = await request.json()
            except ValueError:
                raise ExecutionError("invalid_waking") from None
            if (not isinstance(body, dict) or set(body) - {"waking", "expected_revision"}
                    or body.get("waking") not in ("on", "off")
                    or ("expected_revision" in body and type(body["expected_revision"]) is not int)):
                raise ExecutionError("invalid_waking")
        epoch = await runtime.epoch(user_id)
        if claims.get("credential_epoch", epoch) != epoch:
            raise ExecutionError("credential_epoch_changed", 403)
        scope = WakeScope(runtime.lane, user_id, conversation, epoch)
        async with runtime.transaction() as conn:
            state = await wake_surface.verify_scope(conn, runtime.store, scope)
            if request.method == "DELETE":
                data = await runtime.store.cancel_timer(conn, scope, wake_surface.timer_id(request.match_info["timer_id"]))
                data["timer_id"] = str(data["timer_id"])
            else:
                if request.method == "POST":
                    if body.get("expected_revision", state["policy_epoch"]) != state["policy_epoch"]:
                        raise ExecutionError("waking_changed", 409)
                    await runtime.store.set_waking(conn, scope, enabled=body["waking"] == "on")
                data = await wake_surface.status(conn, runtime.store, scope)
                data["timers"] = data.pop("items")
        if request.method != "GET":
            runtime.changed.set()
        return web.json_response(data)
    except ExecutionError as exc:
        return web.json_response(wake_surface.error_result(exc), status=exc.status)
    except (asyncpg.PostgresError, asyncpg.InterfaceError, OSError, TimeoutError):
        exc = ExecutionError("wake_storage_unavailable", 503)
        return web.json_response(wake_surface.error_result(exc), status=exc.status)


@router.get("/parked")
async def parked_waits(request: web.Request) -> web.Response:
    """O1: approvals, questions and PC requests parked for this owner, from the stored rows.

    Read-only. Answering still goes through the existing routes (question answer,
    Builder approve, the Windows app's PC queue).
    """
    from core.execution import parking
    from core.execution.api import lane_id
    claims = request.get("user", {})
    if claims.get("token_type", "human") not in {"human", "portal"} or not claims.get("sub"):
        raise web.HTTPNotFound()
    pool = _get_pool(request)
    async with pool.acquire() as conn:
        data = await parking.parked_items(conn, lane_id(), claims["sub"])
    return web.json_response(_jsonable(data))


@router.get("/conversations")
async def list_conversations(request: web.Request) -> web.Response:
    chat_work.require_chat_access(request, messengers=True)
    if is_look_owner(request["user"]):
        return await chat_work.chat_page(request)
    limit = max(1, min(int(request.query.get("limit", "20")), 100))
    offset = max(0, int(request.query.get("offset", "0")))
    pool = _get_pool(request)
    user_id = _get_user_id(request)

    extra, args = _running_field(request.app, "$4")
    rows = await pool.fetch(
        f"""
        SELECT c.id, c.title, c.face_id, c.model_preference, c.backend_preference, c.profile, c.locale, c.project_id, c.updated_at{extra},
               (
                   SELECT CASE WHEN m.metadata->'failure' IS NOT NULL THEN 'Could not finish' ELSE LEFT(m.content, CASE WHEN strpos(left(m.content,128),'```bob-')>0 THEN 8192 ELSE 120 END) END
                   FROM messages m
                   WHERE m.conversation_id = c.id
                   ORDER BY m.created_at DESC, m.id DESC
                   LIMIT 1
               ) AS last_message_preview
        FROM conversations c
        WHERE c.is_archived = FALSE
          AND c.user_id = $3
        ORDER BY c.updated_at DESC, c.id DESC
        LIMIT $1 OFFSET $2
        """,
        limit, offset, user_id, *args,
    )
    return web.json_response({
        "items": [{"running": False, **_record_to_dict(row)} for row in rows],
        "limit": limit,
        "offset": offset,
    })


@router.post("/conversations")
async def create_conversation(request: web.Request) -> web.Response:
    chat_work.require_chat_access(request, messengers=True, agents=True)
    body = await request.json()
    if request.get('user', {}).get('token_type') == 'channel':
        from channel_auth import refusal
        allowed = {"title", "face_id"}
        if is_look_owner(request["user"]):
            allowed.update({"id", "project_id"})
        if not isinstance(body, dict) or set(body) - allowed:
            return refusal()
        kind = request['user'].get('channel_kind')
        if kind != 'app':
            label = 'Discord' if kind == 'discord' else 'Telegram'
            body['title'] = f"[{label}] " + str(body.get('title') or 'Conversation')
        body['face_id'] = body.get('face_id') or 'assistant'
    title = (body.get("title") or "New Conversation").strip() or "New Conversation"
    face_id = body.get("face_id")
    model_preference = body.get("model_preference")
    project_id = body.get("project_id") or None
    pool = _get_pool(request)
    user_id = _get_user_id(request)

    identifier = None
    if "id" in body:
        if not is_look_owner(request["user"]):
            raise web.HTTPForbidden()
        try:
            identifier = UUID(str(body["id"]))
        except ValueError:
            return chat_work.problem(422, "invalid_args", "Choose a valid chat ID.", field="id")
        existing = await pool.fetchrow(
            "SELECT is_archived FROM conversations WHERE id=$1 AND user_id=$2", identifier, user_id)
        if existing:
            if existing["is_archived"]:
                return chat_work.problem(409, "id_taken", "This chat was archived. Start a new chat.")
            return web.json_response(_record_to_dict(await owned_conversation(pool, user_id, identifier)))
        if len(title) > 200:
            return chat_work.problem(422, "invalid_args", "Use a title of up to 200 characters.", field="title")

    backend_preference = None
    if project_id is not None:
        project = await pool.fetchrow(
            "SELECT default_face_id, default_backend FROM projects WHERE id = $1 AND user_id = $2 AND is_archived = FALSE",
            project_id,
            user_id,
        )
        if project is None:
            raise web.HTTPBadRequest(text='{"error": "unknown project_id"}', content_type="application/json")
        # Inherit the project's defaults: only fall back to the project face when
        # the request didn't pin one; backend always follows the project default.
        if not face_id:
            face_id = project["default_face_id"]
        backend_preference = project["default_backend"]

    if identifier is not None:
        row = await pool.fetchrow("""INSERT INTO conversations
             (id,user_id,title,face_id,model_preference,backend_preference,project_id)
             VALUES ($1,$2,$3,$4,$5,$6,$7) ON CONFLICT DO NOTHING
             RETURNING id,user_id,title,face_id,model_preference,backend_preference,project_id,updated_at,is_archived""",
             identifier,user_id,title,face_id,model_preference,backend_preference,project_id)
        if not row:
            if await pool.fetchval("SELECT is_archived FROM conversations WHERE id=$1 AND user_id=$2", identifier, user_id):
                return chat_work.problem(409, "id_taken", "This chat was archived. Start a new chat.")
            return web.json_response(_record_to_dict(await owned_conversation(pool, user_id, identifier)))
        await chat_work.changed(request, identifier, "Chat created")
        return web.json_response(_record_to_dict(row), status=201)
    row = await pool.fetchrow(
        """
        INSERT INTO conversations (user_id, title, face_id, model_preference, backend_preference, project_id)
        VALUES ($1, $2, $3, $4, $5, $6)
        RETURNING id, user_id, title, face_id, model_preference, backend_preference, project_id, updated_at, is_archived
        """,
        user_id,
        title,
        face_id,
        model_preference,
        backend_preference,
        project_id,
    )
    await chat_work.changed(request, row["id"], "Chat created")
    return web.json_response(_record_to_dict(row), status=201)


@router.get('/conversations/{conv_id}/preferences')
@router.patch('/conversations/{conv_id}/preferences')
async def chat_preferences(request: web.Request) -> web.Response:
    chat_work.require_chat_access(request, messengers=True)
    from routers.conversation_preferences import preferences
    return await preferences(request)


@router.get("/conversations/{conv_id}")
async def get_conversation(request: web.Request) -> web.Response:
    chat_work.require_chat_access(request, messengers=True, agents="full" not in request.query)
    conv_id = request.match_info["conv_id"]
    pool = _get_pool(request)
    user_id = _get_user_id(request)
    row = await owned_conversation(pool, user_id, conv_id, app=request.app)
    if request.query.get("full") == "1":
        if not is_look_owner(request["user"]):
            raise web.HTTPForbidden()
        return await chat_work.full_chat(request, _record_to_dict(row))
    return web.json_response({"running": False, **_record_to_dict(row)})


@router.get("/conversations/{conv_id}/messages")
async def list_messages(request: web.Request) -> web.Response:
    chat_work.require_chat_access(request, messengers=True, agents=True)
    conv_id = request.match_info["conv_id"]
    limit = max(1, min(int(request.query.get("limit", "50")), 100))
    return web.json_response(await message_page(request, limit, request.query.get("before")))


async def message_page(request, limit, before):
    conv_id = request.match_info["conv_id"]
    pool = _get_pool(request)
    user_id = _get_user_id(request)

    # Verify conversation ownership before returning messages
    conv = await pool.fetchrow(
        "SELECT id FROM conversations WHERE id = $1 AND user_id = $2",
        conv_id,
        user_id,
    )
    if conv is None:
        raise web.HTTPNotFound()

    # The app reads history on open instead of polling the messenger event feed.
    # Record the same follow so PC decisions remain bound to the open conversation.
    from channel_auth import account, is_app
    claims = request.get('user', {})
    if is_app(claims) and claims.get('device_role') == 'approve':
        from core.execution.pc_modes import follow, phone_origin
        from routers.channels import follow_conversation
        origin = phone_origin(claims, account(request))
        if origin:
            async with pool.acquire() as conn, conn.transaction():
                await follow_conversation(conn, conv["id"], user_id)
                await follow(conn, user_id, conv["id"], origin)

    cursor_created_at = None
    if before:
        cursor = await pool.fetchrow(
            "SELECT id, created_at FROM messages WHERE conversation_id = $1 AND id = $2",
            conv_id,
            before,
        )
        if cursor is None:
            raise web.HTTPBadRequest(text='{"error": "Invalid cursor"}', content_type="application/json")
        cursor_created_at = cursor["created_at"]

    rows = await pool.fetch(
        """
        SELECT id, conversation_id, role, content, created_at, metadata
        FROM messages
        WHERE conversation_id = $1
          AND (
              $2::timestamptz IS NULL
              OR created_at < $2
              OR (created_at = $2 AND id < $3)
          )
        ORDER BY created_at DESC, id DESC
        LIMIT $4
        """,
        conv_id,
        cursor_created_at,
        before,
        limit + 1,
    )
    has_more = len(rows) > limit
    items = rows[:limit]
    result = []
    for record in items:
        item = _record_to_dict(record)
        meta = item.get("metadata") or {}
        if isinstance(meta, str):
            meta = json.loads(meta)
        if not isinstance(meta, dict):
            meta = {}
        if is_app(claims):
            meta = {key: meta[key] for key in ("request_id", "turn_origin", "stopped_reason", "steps", "failure",
                    "suggestion", "question_id", "question", "choices", "kind", "wake_references", "not_answered") if key in meta}
            if isinstance(meta.get("suggestion"), dict):
                meta["suggestion"] = {k: v for k, v in meta["suggestion"].items()
                                      if k in {"v", "text", "send", "at"}}
        elif len(json.dumps(meta).encode()) > 8192:
            meta.pop("tool_ledger", None)
        item["metadata"] = meta
        result.append(item)
    suggestion = result[0]["metadata"].get("suggestion") if result else None
    if isinstance(suggestion, dict) and suggestion.get("send"):
        from core.execution.api import lane_id
        from core.execution.models import ExecutionError
        from core.execution.owner import current_epoch
        from reply_suggestions import may_send

        lane = lane_id()
        try:
            epoch = await current_epoch(lane, user_id)
            suggestion["send"] = await may_send(pool, lane, user_id, epoch, conv["id"])
        except ExecutionError:
            # History stays readable if the current PC mode cannot be checked.
            suggestion["send"] = False
    return {"items": result, "has_more": has_more}


@router.delete("/conversations/{conv_id}")
async def archive_conversation(request: web.Request) -> web.Response:
    chat_work.require_chat_access(request, messengers=True)
    conv_id = request.match_info["conv_id"]
    pool = _get_pool(request)
    user_id = _get_user_id(request)
    await require_unowned(pool,user_id,conv_id)
    result = await pool.execute(
        "UPDATE conversations SET is_archived = TRUE, updated_at = NOW() WHERE id = $1 AND user_id = $2 AND is_archived = FALSE",
        conv_id,
        user_id,
    )
    if result.endswith("0"):
        raise web.HTTPNotFound()
    await chat_work.changed(request, conv_id, "Chat archived")
    return web.json_response({"status": "archived", "conversation_id": conv_id})


@router.post("/conversations/{conv_id}/rename")
async def rename_conversation(request: web.Request) -> web.Response:
    chat_work.require_chat_access(request, messengers=True)
    conv_id = request.match_info["conv_id"]
    body = await request.json()
    title = body.get("title") if isinstance(body, dict) else None
    try:
        # The app's rename box has always been free to send any non-empty title.
        row = await set_conversation_title(_get_pool(request), _get_user_id(request), conv_id, title, limit=None)
    except ValueError:
        raise web.HTTPBadRequest(text='{"error": "title is required"}', content_type="application/json") from None
    await chat_work.changed(request, conv_id, "Chat renamed")
    return web.json_response(_record_to_dict(row))


async def set_conversation_title(pool, user_id, conv_id, title, *, limit=120):
    title = title.strip() if isinstance(title, str) else ""
    if not title:
        raise ValueError("A title is required.")
    if limit is not None and (len(title) > limit or any(category(ch) in {"Cc", "Cs"} for ch in title)):
        raise ValueError(f"Use a title of 1 to {limit} characters with no control characters.")
    row = await pool.fetchrow(
        """
        UPDATE conversations
        SET title = $2, updated_at = NOW()
        WHERE id = $1 AND user_id = $3 AND is_archived = FALSE
        RETURNING id, user_id, title, face_id, model_preference, backend_preference, project_id, updated_at, is_archived
        """,
        conv_id,
        title,
        user_id,
    )
    if row is None:
        raise web.HTTPNotFound()
    return row


_PATCHABLE_FIELDS = ("face_id", "model_preference", "backend_preference", "profile", "locale")


@router.patch("/conversations/{conv_id}")
async def update_conversation(request: web.Request) -> web.Response:
    chat_work.require_chat_access(request, messengers=True)
    conv_id = request.match_info["conv_id"]
    body = await request.json()

    unknown = sorted(set(body) - set(_PATCHABLE_FIELDS))
    if unknown:
        raise web.HTTPBadRequest(
            text=f'{{"error": "unknown field(s): {", ".join(unknown)}"}}',
            content_type="application/json",
        )
    present = [key for key in _PATCHABLE_FIELDS if key in body]
    if not present:
        raise web.HTTPBadRequest(text='{"error": "no updatable fields provided"}', content_type="application/json")

    pool = _get_pool(request)
    user_id = _get_user_id(request)
    await require_unowned(pool,user_id,conv_id)

    args = [conv_id]
    set_clauses = []
    for key in present:
        # Normalize empty strings to NULL, matching the switch_* handlers'
        # "empty clears the pin" semantics for the same columns.
        args.append(body[key] or None)
        set_clauses.append(f"{key} = ${len(args)}")
    set_clauses.append("updated_at = NOW()")
    args.append(user_id)

    row = await pool.fetchrow(
        f"""
        UPDATE conversations
        SET {", ".join(set_clauses)}
        WHERE id = $1 AND user_id = ${len(args)} AND is_archived = FALSE
        RETURNING id, user_id, title, face_id, model_preference, backend_preference, profile, locale, project_id, updated_at, is_archived
        """,
        *args,
    )
    if row is None:
        raise web.HTTPNotFound()
    await chat_work.changed(request, conv_id, "Chat changed")
    return web.json_response(_record_to_dict(row))


@router.post("/conversations/{conv_id}/project")
async def assign_conversation_project(request: web.Request) -> web.Response:
    chat_work.require_chat_access(request, decide=True)
    conv_id = request.match_info["conv_id"]
    body = await request.json()
    # null or "" means unassign (back to no project).
    project_id = body.get("project_id") or None
    pool = _get_pool(request)
    user_id = _get_user_id(request)
    await require_unowned(pool,user_id,conv_id)

    # Verify the conversation exists and is owned by the caller.
    conv = await pool.fetchrow(
        "SELECT id FROM conversations WHERE id = $1 AND user_id = $2 AND is_archived = FALSE",
        conv_id,
        user_id,
    )
    if conv is None:
        raise web.HTTPNotFound()

    # When assigning, the target project must exist and be owned by the caller.
    if project_id is not None:
        project = await pool.fetchrow(
            "SELECT id FROM projects WHERE id = $1 AND user_id = $2 AND is_archived = FALSE",
            project_id,
            user_id,
        )
        if project is None:
            raise web.HTTPBadRequest(text='{"error": "unknown project_id"}', content_type="application/json")

    row = await pool.fetchrow(
        """
        UPDATE conversations
        SET project_id = $2, updated_at = NOW()
        WHERE id = $1 AND user_id = $3 AND is_archived = FALSE
        RETURNING id, user_id, title, face_id, model_preference, backend_preference, project_id, updated_at, is_archived
        """,
        conv_id,
        project_id,
        user_id,
    )
    if row is None:
        raise web.HTTPNotFound()
    await chat_work.changed(request, conv_id, "Chat moved")
    return web.json_response(_record_to_dict(row))
