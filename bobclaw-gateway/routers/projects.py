import logging
from datetime import date, datetime
from decimal import Decimal
from uuid import UUID

from aiohttp import web
from app_state import POSTGRES_POOL_KEY
from channel_auth import is_app
from core.execution.api import lane_id
from core.work.store import transaction
from core.work.validation import Problem, uuid

from .chat_work import changed, require_chat_access, stamped
from .look import is_look_owner

logger = logging.getLogger(__name__)

router = web.RouteTableDef()
FIELDS = ("name", "description", "instructions", "priority", "default_face_id", "default_backend")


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
    return _jsonable(dict(record))


def _get_pool(request: web.Request):
    pool = request.app[POSTGRES_POOL_KEY]
    if pool is None:
        raise web.HTTPServiceUnavailable(
            text='{"error": "Postgres unavailable"}', content_type="application/json"
        )
    return pool


def _get_user_id(request: web.Request) -> str:
    return request.get("user", {}).get("sub", "admin")


async def work(request, action, identifier, fields=None):
    """The owner's change to a project: the same transaction, history and undo as every other shared work."""
    claims = request["user"]
    identifier = str(uuid(identifier) or identifier)
    client = claims.get("channel_account_stated") if is_app(claims) else claims.get("jti")
    try:
        async with transaction(_get_pool(request), lane_id(), claims["sub"], client=client) as store:
            done = await store.write("project", action, identifier, fields)
            row = await store.conn.fetchrow(
                f"SELECT id,user_id,{','.join(FIELDS)},is_archived,created_at,updated_at FROM projects WHERE id=$1",
                uuid(identifier),
            )
    except Problem as exc:
        if exc.status == 404:
            raise web.HTTPNotFound() from None
        return web.json_response(exc.body, status=400 if exc.status == 422 else exc.status)
    if action in ("delete", "restore"):
        status = "archived" if action == "delete" else "restored"
        return web.json_response(dict(status=status, project_id=identifier, change_id=done["change_id"]))
    return web.json_response(
        dict(_record_to_dict(row), change_id=done["change_id"]), status=201 if done["created"] else 200
    )


@router.get("/projects")
async def list_projects(request: web.Request) -> web.Response:
    require_chat_access(request)
    archived = request.query.get("archived", "").lower() == "true"
    if is_look_owner(request["user"]):
        from .shared_work import views

        try:
            return stamped(request, await (await views(request)).listed("board", request.query, archived=archived))
        except Problem as exc:
            return web.json_response(exc.body, status=exc.status)
    limit = max(1, min(int(request.query.get("limit", "20")), 100))
    offset = max(0, int(request.query.get("offset", "0")))
    pool = _get_pool(request)
    user_id = _get_user_id(request)

    rows = await pool.fetch(
        f"""
        SELECT p.id, p.name, p.description, p.priority, p.default_face_id, p.default_backend, p.updated_at,
               (
                   SELECT COUNT(*)
                   FROM conversations c
                   WHERE c.project_id = p.id AND c.is_archived = FALSE
               ) AS conversation_count
        FROM projects p
        WHERE p.user_id = $3 AND p.is_archived = {"TRUE" if archived else "FALSE"}
        ORDER BY p.updated_at DESC
        LIMIT $1 OFFSET $2
        """,
        limit,
        offset,
        user_id,
    )
    return web.json_response(
        {
            "items": [dict(_record_to_dict(row), is_archived=True) if archived else _record_to_dict(row) for row in rows],
            "limit": limit,
            "offset": offset,
        }
    )


@router.post("/projects")
async def create_project(request: web.Request) -> web.Response:
    require_chat_access(request, decide=True)
    body = await request.json()
    name = (body.get("name") or "").strip()
    if not name or len(name) > 200:
        raise web.HTTPBadRequest(text='{"error": "name is required"}', content_type="application/json")
    description = body.get("description")
    instructions = body.get("instructions")
    default_face_id = body.get("default_face_id")
    default_backend = body.get("default_backend")
    pool = _get_pool(request)
    user_id = _get_user_id(request)

    if is_look_owner(request["user"]):
        from uuid import uuid4

        fields = {k: body[k] for k in FIELDS if k in body}
        if body.get("board_column") is not None:
            fields["column"] = body["board_column"]
        return await work(request, "create", body.get("id", str(uuid4())), fields)
    if "id" in body or "board_column" in body:
        raise web.HTTPForbidden()
    row = await pool.fetchrow(
        """
        INSERT INTO projects (user_id, name, description, instructions, default_face_id, default_backend)
        VALUES ($1, $2, $3, $4, $5, $6)
        RETURNING id, user_id, name, description, instructions, default_face_id, default_backend, is_archived, created_at, updated_at
        """,
        user_id,
        name,
        description,
        instructions,
        default_face_id,
        default_backend,
    )
    await changed(request, row["id"], "Project created", "project")
    return web.json_response(_record_to_dict(row), status=201)


@router.get("/projects/{project_id}")
async def get_project(request: web.Request) -> web.Response:
    require_chat_access(request)
    project_id = request.match_info["project_id"]
    pool = _get_pool(request)
    user_id = _get_user_id(request)
    row = await pool.fetchrow(
        """
        SELECT id, user_id, name, description, instructions, priority, default_face_id, default_backend, is_archived, created_at, updated_at
        FROM projects
        WHERE id = $1 AND user_id = $2
        """,
        project_id,
        user_id,
    )
    if row is None or row["is_archived"]:
        raise web.HTTPNotFound()
    if request.query.get("full") == "1":
        if not is_look_owner(request["user"]):
            raise web.HTTPForbidden()
        from .shared_work import project_files, views

        view = await views(request, full=True)
        stage, app = await view.project(project_id)
        tasks = await view.listed("task", dict(project_id=project_id))
        return stamped(
            request,
            {
                **_record_to_dict(row),
                **stage,
                "app": app,
                "task_items": tasks["items"],
                "chats": view.group[project_id][:20],
                "files": await project_files(request, project_id),
            },
        )
    return web.json_response(_record_to_dict(row))


@router.post("/projects/{project_id}")
async def update_project(request: web.Request) -> web.Response:
    require_chat_access(request, decide=True)
    project_id = request.match_info["project_id"]
    body = await request.json()
    if is_look_owner(request["user"]):
        if "name" in body and not str(body["name"] or "").strip():
            raise web.HTTPBadRequest(
                text='{"error": "name cannot be blank"}', content_type="application/json"
            )
        return await work(request, "change", project_id, {k: body[k] for k in FIELDS if k in body})
    pool = _get_pool(request)
    user_id = _get_user_id(request)

    updatable = ("name", "description", "instructions", "default_face_id", "default_backend")
    set_clauses = []
    args = [project_id]
    for key in updatable:
        if key in body:
            value = body[key]
            if key == "name":
                value = (value or "").strip()
                if not value or len(value) > 200:
                    raise web.HTTPBadRequest(
                        text='{"error": "name cannot be blank"}', content_type="application/json"
                    )
            args.append(value)
            set_clauses.append(f"{key} = ${len(args)}")

    set_clauses.append("updated_at = NOW()")
    args.append(user_id)
    user_id_param = len(args)

    row = await pool.fetchrow(
        f"""
        UPDATE projects
        SET {", ".join(set_clauses)}
        WHERE id = $1 AND user_id = ${user_id_param} AND is_archived = FALSE
        RETURNING id, user_id, name, description, instructions, default_face_id, default_backend, is_archived, created_at, updated_at
        """,
        *args,
    )
    if row is None:
        raise web.HTTPNotFound()
    await changed(request, row["id"], "Project changed", "project")
    return web.json_response(_record_to_dict(row))


@router.delete("/projects/{project_id}")
async def archive_project(request: web.Request) -> web.Response:
    require_chat_access(request, decide=True)
    project_id = request.match_info["project_id"]
    if is_look_owner(request["user"]):
        return await work(request, "delete", project_id)
    pool = _get_pool(request)
    user_id = _get_user_id(request)
    async with pool.acquire() as con:
        async with con.transaction():
            result = await con.execute(
                "UPDATE projects SET is_archived=TRUE, updated_at=NOW() WHERE id=$1 AND user_id=$2 AND is_archived=FALSE",
                project_id,
                user_id,
            )
            if result.endswith("0"):
                raise web.HTTPNotFound()
            # The chats go on as ordinary chats and remember where they belong.
            await con.execute(
                "UPDATE conversations SET project_id=NULL, archived_project_id=$1, updated_at=NOW() WHERE project_id=$1 AND user_id=$2",
                project_id,
                user_id,
            )
    await changed(request, project_id, "Project archived", "project")
    return web.json_response({"status": "archived", "project_id": project_id})


@router.post("/projects/{project_id}/restore")
async def restore_project(request: web.Request) -> web.Response:
    require_chat_access(request, decide=True)
    project_id = request.match_info["project_id"]
    if is_look_owner(request["user"]):
        return await work(request, "restore", project_id)
    pool = _get_pool(request)
    user_id = _get_user_id(request)
    async with pool.acquire() as con, con.transaction():
        restored = await con.fetchval(
            """UPDATE projects SET is_archived=FALSE,updated_at=NOW()
               WHERE id=$1 AND user_id=$2 AND is_archived RETURNING id""", project_id, user_id)
        if restored:  # A chat that was given another project meanwhile stays there.
            await con.execute(
                """UPDATE conversations SET project_id=COALESCE(project_id,$1),archived_project_id=NULL
                   WHERE archived_project_id=$1 AND user_id=$2""", project_id, user_id)
    if restored:
        await changed(request, project_id, "Project restored", "project")
    elif not await pool.fetchval(
            "SELECT id FROM projects WHERE id=$1 AND user_id=$2 AND NOT is_archived", project_id, user_id):
        raise web.HTTPNotFound()
    return web.json_response({"status": "restored", "project_id": project_id})
