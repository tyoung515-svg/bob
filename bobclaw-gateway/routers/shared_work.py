"""Authenticated app routes for the owner's shared work."""

import base64
import json
import logging

import asyncpg
from aiohttp import web
from app_state import POSTGRES_POOL_KEY
from channel_auth import is_app, refusal
from conversation_turns import TURN_RUNTIME
from core import owner_clock
from core.execution.api import lane_id
from core.work.pages import packed
from core.work.rules import BAD_TEXT
from core.work.run import run_now
from core.work.store import SCOPE, Work, decode, transaction
from core.work.validation import Problem, identifier, invalid, missing
from core.work.views import Views, activity_chats

from .channels import decided_card
from .chat_work import chat_rows, problem, stamped
from .execution import proxy
from .look import is_look_owner

logger = logging.getLogger(__name__)
router = web.RouteTableDef()
COLLECTIONS = {"tasks": "task", "calendar": "calendar", "library": "app"}


async def views(request, *, full=False):
    store = Work(request.app[POSTGRES_POOL_KEY], lane_id(), request["user"]["sub"])
    chats = await chat_rows(request, unfiltered=True) if full else await activity_chats(store)
    runtime = request.app.get(TURN_RUNTIME)
    if runtime:
        running = {
            r.ids["conversation_id"]: r for r in runtime.live.running.values() if r.owner == store.owner
        }
        for chat in chats:
            reply = running.get(chat["id"])
            if not reply:
                continue
            if not full:
                chat["running"] = reply.origin != "wake"
            if (chat["activity"] or {}).get("is") != "needs_you":
                chat["activity"] = {
                    "is": "working",
                    "text": reply.steps[-1]["text"] if reply.steps else None,
                    "since": reply.started,
                    "conversation_id": chat["id"],
                    "face_id": chat["face_id"] or "assistant",
                }
    return Views(store, chats)


async def project_files(request, id):
    from core.portal_resources import ResourceError

    from .portal_resources import folders

    try:
        roots = (await folders(request, "files.roots", {}))["items"]
        folder = next((r for r in roots if r["project_id"] == id), None)
        if folder:
            items = (await folders(request, "files.list", {"attachment_id": folder["attachment_id"]}))["items"]
            items.sort(key=lambda i: i["modified_at"], reverse=True)
            return dict(attachment_id=folder["attachment_id"], items=items[:20], more=len(items) > 20)
    except (OSError, ResourceError):
        return None


async def picture(request, pool, key, id, body):
    row = await pool.fetchrow(
        f"SELECT picture,revision FROM work_library WHERE {SCOPE} AND id=$3 AND NOT deleted", *key, id
    )
    if not row:
        missing()
    if request.method == "GET":
        if not row["picture"]:
            raise Problem(404, "not_found", "There is no picture yet.")
        return decode(row["picture"])
    try:
        raw = base64.b64decode(body["bytes_b64"], validate=True)
    except (KeyError, TypeError, ValueError):
        invalid("bytes_b64", "Choose a picture.")
    if len(raw) > 180 * 1024:
        raise Problem(413, "too_large", "The picture is too large. 180 KB at most.")
    mime = body.get("mime")
    if not (
        mime == "image/png"
        and raw.startswith(b"\x89PNG\r\n\x1a\n")
        or mime == "image/jpeg"
        and raw.startswith(b"\xff\xd8\xff")
        or mime == "image/webp"
        and raw.startswith(b"RIFF")
        and raw[8:12] == b"WEBP"
    ):
        invalid("mime", "Choose a PNG, JPEG or WebP picture.")
    sha = body.get("sha256")
    preview = await proxy(request, "builder.preview", {"library_id": id})
    if preview.status != 200:
        raise Problem(404, "not_found", "This page is no longer there.")
    if not sha or sha != json.loads(preview.body)["provenance"]["sha256"]:
        raise Problem(409, "changed", "The page has changed since this picture was made.")
    async with transaction(pool, *key) as store:
        await store.write(
            "app",
            "picture",
            id,
            dict(sha256=sha, mime=mime, bytes_b64=body["bytes_b64"]),
            strict=True,
            expected=row["revision"],
        )
    return {"picture_sha256": sha}


async def endpoint(request):
    claims = request.get("user", {})
    if not is_look_owner(claims):
        return refusal()
    phone = is_app(claims)
    route = request.match_info.route.resource.canonical
    if phone and route == "/work/import":
        return refusal()
    if phone and request.method != "GET" and claims.get("device_role") != "approve":
        return refusal("This phone can look but not change this.")
    pool = request.app.get(POSTGRES_POOL_KEY)
    key = (lane_id(), claims["sub"])
    kind = COLLECTIONS.get(route.split("/")[1])
    id = request.match_info.get("id") or request.match_info.get("project_id")
    try:
        if pool is None:
            raise Problem(
                503, "unavailable", "Bob cannot read your calendar right now. Try again in a moment."
            )
        body = await request.json() if request.can_read_body else {}
        if not isinstance(body, dict):
            invalid("body")
        if id is not None:
            identifier(id)
        if route.endswith("/picture"):
            return web.json_response(await picture(request, pool, key, id, body))
        if route.endswith("/run"):
            if phone and "run_id" in body:
                return refusal()

            async def start(operation, args):
                response = await proxy(request, operation, args, calendar=True)
                return response.status, json.loads(response.body)

            return web.json_response(await run_now(pool, key, id, body, start))
        if request.method == "GET":
            view = await views(request)
            if route == "/decided":
                answer = await view.decided(request.query, decided_card)
            elif route in ("/calendar", "/today"):
                answer = await view.calendar(request.query, today=route == "/today")
                owner_clock.remember(claims["sub"], claims, request.query["zone"])
            else:
                answer = await view.listed(kind, request.query)
            return stamped(request, answer)
        if kind == "app" and "page" in body:
            invalid("page", "Bob keeps the pages himself.")
        if kind == "app" and request.method == "PATCH" and "saved" in body:
            if len(body) > 1:
                invalid("saved", "Send what was typed on its own.")
            # Core alone has the files of a page. This is no change of the app, so nothing of it is in the history.
            args = dict(library_id=id, saved=packed(body["saved"]))
            return await proxy(request, "builder.app_saved", args, calendar=True)
        client = claims.get("channel_account_stated") if phone else claims.get("jti")
        async with transaction(pool, *key, client=client) as store:
            if route == "/work/import":
                return web.json_response(await store.move_in(body))
            if route == "/work/undo":
                r = await store.write(None, "undo", change_id=body.get("change_id"))
            elif route.endswith("/board"):
                r = await store.write("project", "move", id, body)
            elif route.endswith("/merge"):
                r = await store.write("project", "merge", id, body)
            else:
                action = {"POST": "create", "PATCH": "change", "DELETE": "delete"}[request.method]
                if action == "create":
                    id = body.pop("id", None)
                r = await store.write(kind, action, id, body)
        if route.endswith("/board"):
            return web.json_response(
                {k: r[k] for k in ("id", "revision", "change_id", "board_column", "board_position")}
            )
        if request.method == "DELETE":
            return web.json_response(dict(deleted=True, id=id, change_id=r["change_id"]))
        view = await views(request)
        if r.get("deleted"):
            item = None
        elif r["kind"] == "project":
            item = (await view.project(r["id"]))[0]
        else:
            rows = await view.items(r["kind"], r["id"])
            if not rows:
                missing()
            item = rows[0]
        if item and r["kind"] == "calendar":
            item.pop("activity", None)
        result = dict(item=item, change_id=r["change_id"])
        if route == "/work/undo":
            result.update(kind=r["kind"], left=r["left"])
        if "note" in r:
            result["note"] = r["note"]
        return web.json_response(result, status=201 if r["created"] else 200)
    except Problem as exc:
        if "fields" in exc.body:
            rows = await (await views(request)).items(kind, id)
            exc.body["item"] = next(iter(rows), None)
            if kind == "calendar" and exc.body["item"]:
                exc.body["item"].pop("activity", None)
        return web.json_response(exc.body, status=exc.status)
    except asyncpg.DataError:
        return problem(422, "invalid_args", BAD_TEXT, field="body")
    except web.HTTPRequestEntityTooLarge:
        if kind != "app" or request.method != "PATCH":
            raise
        return problem(413, "saved_too_large", "This app has no room left for more data.")
    except (TypeError, ValueError, OverflowError, RecursionError) as exc:
        logger.warning("Work request failed (%s)", type(exc).__name__)
        return problem(422, "invalid_args", "Check these values and try again.", field="body")
    except Exception as exc:
        # Database errors and unexpected faults can contain private input.
        logger.error("Work request failed (%s)", type(exc).__name__)
        return problem(503, "unavailable", "Bob cannot read your calendar right now. Try again in a moment.")


for collection in COLLECTIONS:
    for method in ("GET", "POST"):
        router.route(method, "/" + collection)(endpoint)
    for method in ("PATCH", "DELETE"):
        router.route(method, "/" + collection + "/{id}")(endpoint)
router.patch("/projects/{project_id}/board")(endpoint)
router.post("/projects/{project_id}/merge")(endpoint)
router.get("/today")(endpoint)
router.get("/decided")(endpoint)
router.post("/calendar/{id}/run")(endpoint)
router.get("/library/{id}/picture")(endpoint)
router.put("/library/{id}/picture")(endpoint)
router.post("/work/undo")(endpoint)
router.post("/work/import")(endpoint)
