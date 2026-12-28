"""Owner enrollment and the lane's authenticated phone transport."""

import base64
import hashlib
import re
import secrets
import time
from urllib.parse import urlencode

from aiohttp import web
from app_state import POSTGRES_POOL_KEY
from channel_auth import account, is_app
from core.execution import owner
from core.execution.api import lane_id
from core.install_profile import build_version

router = web.RouteTableDef()
DOOR_CHECKS = web.AppKey("door_checks", dict)
LIVE = """lane=$1 AND owner=$2 AND removed_at IS NULL
          AND (allowed_at IS NOT NULL OR added_at > now() - interval '10 minutes')"""


def scope(request, *, door=False):
    claims = request.get("user", {})
    if door:
        if not is_app(claims) or "X-Bob-Channel-Account" in request.headers:
            raise web.HTTPForbidden()
    elif claims.get("token_type") != "portal" or not owner.owner_mapping(claims["sub"]):
        raise web.HTTPForbidden()
    pool = request.app[POSTGRES_POOL_KEY]
    if pool is None:
        raise web.HTTPServiceUnavailable()
    return pool, (lane_id(), claims["sub"])


async def body(request, fields):
    try:
        data = await request.json()
        if not isinstance(data, dict) or data.keys() - fields:
            raise ValueError
        if "role" in data and data["role"] not in ("chat", "approve"):
            raise ValueError
        if "name" in data and (
            not isinstance(data["name"], str) or not data["name"].strip() or not data["name"].isprintable()
        ):
            raise ValueError
        if "endpoint_id" in fields and not re.fullmatch("[0-9a-f]{64}", data.get("endpoint_id", "")):
            raise ValueError
        return data
    except (TypeError, ValueError):
        raise web.HTTPBadRequest(text="Check the phone details.") from None


def device(row):
    return {key: row[key] for key in ("id", "name", "role")}


async def device_role(pool, user, number, *, touch=False):
    if not number or not number.isdecimal() or not 0 < int(number) < 2**53:
        return None
    where = "WHERE lane=$1 AND owner=$2 AND id=$3 AND allowed_at IS NOT NULL AND removed_at IS NULL"
    sql = (
        "UPDATE phone_devices SET last_seen_at=now() " + where + " RETURNING role"
        if touch
        else "SELECT role FROM phone_devices " + where
    )
    return await pool.fetchval(sql, lane_id(), user, int(number))


async def authenticate_device(request, claims):
    pool = request.app.get(POSTGRES_POOL_KEY)
    if pool is None:
        raise web.HTTPServiceUnavailable()
    role = await device_role(pool, claims["sub"], account(request), touch=True)
    if role:
        claims["device_role"] = role
    return role


@router.put("/channel/app/door")
async def register(request):
    pool, key = scope(request, door=True)
    data = await body(request, {"endpoint_id", "relays"})
    relays = data.get("relays")
    if not isinstance(relays, list) or not all(isinstance(r, str) for r in relays):
        raise web.HTTPBadRequest()
    await pool.execute(
        """INSERT INTO phone_doors VALUES ($1,$2,$3,$4)
        ON CONFLICT (lane,owner) DO UPDATE SET endpoint_id=excluded.endpoint_id, relays=excluded.relays""",
        *key,
        data["endpoint_id"],
        relays,
    )
    return web.json_response({"name": "Bob", "version": build_version()["build_id"]})


@router.post("/phones/invite")
async def invite(request):
    pool, key = scope(request)
    args = await body(request, {"role"})
    door = await pool.fetchrow("SELECT * FROM phone_doors WHERE lane=$1 AND owner=$2", *key)
    checked = request.app[DOOR_CHECKS].get(key)
    if not door or checked is None or time.monotonic() - checked > 10:
        raise web.HTTPServiceUnavailable(text="The phone link is offline.")
    secret = secrets.token_bytes(16)
    expires = await pool.fetchval(
        """INSERT INTO phone_invites
        (lane,owner,server_key,secret_hash,role,expires_at) VALUES ($1,$2,$3,$4,$5,now()+interval '10 minutes')
        RETURNING expires_at""",
        *key,
        door["endpoint_id"],
        hashlib.sha256(secret).digest(),
        args.get("role", "approve"),
    )
    query = urlencode(
        {
            "v": 1,
            "k": door["endpoint_id"],
            "r": next(iter(door["relays"]), ""),
            "s": base64.urlsafe_b64encode(secret).decode().rstrip("="),
            "n": "Bob",
        }
    )
    return web.json_response(
        {"link": "bob://pair?" + query, "expires_at": expires.isoformat()},
        headers={"Cache-Control": "no-store"},
    )


@router.post("/channel/app/pair")
async def pair(request):
    pool, key = scope(request, door=True)
    data = await body(request, {"secret", "endpoint_id", "name"})
    secret = data.get("secret")
    if (
        not isinstance(secret, str)
        or not re.fullmatch(r"[\w-]{21}[AQgw]", secret, re.ASCII)
        or not data.get("name")
    ):
        raise web.HTTPBadRequest()
    raw = base64.urlsafe_b64decode(secret + "==")
    endpoint = data["endpoint_id"]
    async with pool.acquire() as conn, conn.transaction():
        invitation = await conn.fetchrow(
            """SELECT i.* FROM phone_invites i JOIN phone_doors d
            ON (i.lane,i.owner,i.server_key)=(d.lane,d.owner,d.endpoint_id)
            WHERE i.lane=$1 AND i.owner=$2 AND i.secret_hash=$3 AND i.expires_at>now()
            FOR UPDATE OF i""",
            *key,
            hashlib.sha256(raw).digest(),
        )
        if not invitation:
            raise web.HTTPForbidden(text="This link is no longer valid.")
        digest = hashlib.sha256(
            b"bob-pair-v1" + raw + bytes.fromhex(invitation["server_key"] + endpoint)
        ).digest()
        digits = f"{int.from_bytes(digest[:4], 'big') % 10000:04}"
        if invitation["used_at"] is not None:
            number = await conn.fetchval(
                """SELECT id FROM phone_devices WHERE lane=$1 AND owner=$2 AND id=$3
                AND endpoint_id=$4 AND digits=$5 AND allowed_at IS NULL AND removed_at IS NULL""",
                *key,
                invitation["device_id"],
                endpoint,
                digits,
            )
            if number is None:
                raise web.HTTPForbidden(text="This link is no longer valid.")
            return web.json_response({"id": number})
        await conn.execute(
            """UPDATE phone_devices SET removed_at=now(),digits=NULL
            WHERE lane=$1 AND owner=$2 AND endpoint_id=$3 AND removed_at IS NULL AND allowed_at IS NULL
            AND added_at<=now()-interval '10 minutes'""",
            *key,
            endpoint,
        )
        number = await conn.fetchval(
            """INSERT INTO phone_devices(lane,owner,endpoint_id,id,name,role,digits)
            VALUES ($1,$2,$3,$4,$5,$6,$7) ON CONFLICT DO NOTHING RETURNING id""",
            *key,
            endpoint,
            secrets.randbelow(2**53 - 1) + 1,
            data["name"],
            invitation["role"],
            digits,
        )
        if not number:
            raise web.HTTPConflict()
        await conn.execute(
            "UPDATE phone_invites SET used_at=now(), device_id=$2 WHERE id=$1",
            invitation["id"],
            number,
        )
    return web.json_response({"id": number})


@router.get("/channel/app/devices")
@router.get("/phones")
async def listing(request):
    door = request.path == "/channel/app/devices"
    pool, key = scope(request, door=door)
    rows = await pool.fetch(f"SELECT * FROM phone_devices WHERE {LIVE} ORDER BY added_at", *key)
    if door:
        request.app[DOOR_CHECKS][key] = time.monotonic()
    items = []
    for row in rows:
        item = dict(device(row), state="allowed" if row["allowed_at"] else "waiting")
        if door:
            item["endpoint_id"] = row["endpoint_id"]
        else:
            for field in ("added_at", "last_seen_at"):
                item[field] = row[field].isoformat() if row[field] else None
            if row["digits"]:
                item["digits"] = row["digits"]
        items.append(item)
    return web.json_response({"items": items})


@router.post("/phones/{id}/allow")
@router.patch("/phones/{id}")
@router.delete("/phones/{id}")
async def change(request):
    pool, key = scope(request)
    value = request.match_info["id"]
    if not re.fullmatch("[0-9]{1,16}", value):
        raise web.HTTPNotFound()
    params = [*key, int(value)]
    if request.method == "POST":
        update = "allowed_at=coalesce(allowed_at,now()), digits=NULL"
    elif request.method == "DELETE":
        update = "removed_at=now(), digits=NULL"
    else:
        args = await body(request, {"name", "role"})
        update = "name=coalesce($4,name), role=coalesce($5,role)"
        params.extend([args.get("name"), args.get("role")])
    row = await pool.fetchrow(f"UPDATE phone_devices SET {update} WHERE {LIVE} AND id=$3 RETURNING *", *params)
    if not row:
        raise web.HTTPNotFound()
    return web.json_response(device(row))
