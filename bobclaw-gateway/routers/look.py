"""Direct access to the signed-in owner's shared look."""

from aiohttp import web
from app_state import POSTGRES_POOL_KEY
from auth import lane_from_scope
from channel_auth import is_app
from core import look
from core.execution import owner
from core.execution.api import lane_id

router = web.RouteTableDef()


def is_look_owner(claims):
    return (
        (claims.get("token_type", "human") in {"human", "portal"} or is_app(claims))
        and not claims.get("session_kind")
        and not claims.get("audience")
        and lane_from_scope(claims.get("scope")) is None
        and owner.owner_mapping(claims.get("sub"))
    )


def problem(exc):
    if isinstance(exc, look.Conflict):
        return web.json_response(
            {"error": {"code": "look_conflict", "revision": exc.revision, "detail": str(exc)}}, status=409
        )
    detail = str(exc) if isinstance(exc, look.LookError) else "Check the look settings."
    return web.json_response({"error": {"code": "invalid_args", "detail": detail}}, status=422)


async def command(request, operation):
    claims = request.get("user", {})
    if not is_look_owner(claims):
        raise web.HTTPForbidden(text="Only the signed-in owner can use these settings.")
    if operation == "catalog":
        return web.json_response(look.CATALOG)
    pool = request.app[POSTGRES_POOL_KEY]
    if pool is None:
        raise web.HTTPServiceUnavailable()
    try:
        args = await request.json() if request.can_read_body else {}
        fields = {
            "update": {"base_revision", "patch", "note"},
            "save": {"name"},
            "undo": {"revision"},
            "restore": {"revision"},
        }
        if (
            not isinstance(args, dict)
            or set(args) != fields.get(operation, set())
            or ("revision" in args and type(args["revision"]) is not int)
        ):
            raise look.LookError("Check the look settings.")
        async with look.transaction(pool, lane_id(), claims["sub"]) as store:
            if operation == "get":
                result = await store.read()
            elif operation == "history":
                result = await store.history()
            else:
                result = await store.write(operation, **args)
        return web.json_response(result)
    except (ValueError, RecursionError) as exc:
        return problem(exc)


@router.get("/look")
async def read(request):
    return await command(request, "get")


@router.patch("/look")
async def update(request):
    return await command(request, "update")


@router.get("/look/history")
async def history(request):
    return await command(request, "history")


@router.get("/look/catalog")
async def catalog(request):
    return await command(request, "catalog")


@router.post("/look/undo")
async def undo(request):
    return await command(request, "undo")


@router.post("/look/restore")
async def restore(request):
    return await command(request, "restore")


@router.post("/look/reset")
async def reset(request):
    return await command(request, "reset")


@router.post("/look/save")
async def save(request):
    return await command(request, "save")
