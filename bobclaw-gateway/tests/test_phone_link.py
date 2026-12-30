"""Real local QUIC, HTTP, websocket and disposable Postgres. No relay or provider."""

import asyncio
import base64
import hashlib
import secrets
import socket
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import auth
import channel_auth as ca
import gateway
import pytest
import pytest_asyncio
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from app_state import POSTGRES_POOL_KEY
from config import config
from conversation_turns import TURN_RUNTIME
from tests import test_wake_turns_postgres as turns
from tests.test_detached_turns_postgres import new_broker, released

db = turns.db
core = turns.core

iroh = pytest.importorskip("iroh")
PHONE = Path(__file__).resolve().parents[2] / "bobclaw-phone"
sys.path.insert(0, str(PHONE))
from bobclaw_phone.door import Door
from bobclaw_phone.wire import ALPN, load_key, read, write

SCOPE = {"may_touch": [], "may_not_touch": []}


@pytest.fixture
def checks():
    return asyncio.Queue()


@pytest_asyncio.fixture
async def server(db, monkeypatch, tmp_path, channel_control, checks):
    monkeypatch.setenv("HOME", str(tmp_path))
    channel_control("app", "generation")
    token = ca.create_channel_token("owner", SCOPE, "app", "decide", "generation")
    (tmp_path / "bearer").write_text(token)
    (tmp_path / "state").mkdir()
    app = gateway.build_app({POSTGRES_POOL_KEY: db[0]})

    @web.middleware
    async def delayed_devices(request, handler):
        if request.path == "/channel/app/devices" and not checks.empty():
            delay, status = checks.get_nowait()
            await asyncio.sleep(delay)
            if status:
                return web.Response(status=status)
        return await handler(request)

    app.middlewares.append(delayed_devices)
    async with TestClient(TestServer(app)) as client:
        await asyncio.wait_for(app[TURN_RUNTIME].ready.wait(), 5)
        yield client, token


async def stream(conn, **msg):
    bi = await conn.open_bi()
    await write(bi.send(), msg)
    return bi


async def request(conn, **msg):
    bi = await stream(conn, **msg)
    return await asyncio.wait_for(read(bi.recv()), 8)


async def event(bi, kind):
    async with asyncio.timeout(5):
        while True:
            item = await read(bi.recv())
            if item.get("type") == kind:
                return item
            assert item.get("type") != "error", item


async def test_link(server, db, core, monkeypatch, tmp_path):
    client, _ = server
    pool, scope = db
    cid = str(scope.conversation_id)
    broker = new_broker(client, monkeypatch, tmp_path)

    async def desktop(op, **args):
        response = await asyncio.to_thread(broker.handle, {"id": 1, "op": "phones." + op, "args": args})
        return response.value

    async def invite():
        data = await desktop("invite", role="approve")
        assert data["link"].startswith("bob://pair?")
        query = parse_qs(urlsplit(data["link"]).query, keep_blank_values=True)
        assert query["k"] == [str(door.endpoint.id())] and query["r"] == [""]
        return query["s"][0]

    async def call(path, method="GET", body=None):
        return await request(conn, t="call", method=method, path=path, body=body)

    phone = await iroh.Endpoint.bind(
        iroh.EndpointOptions(preset=iroh.preset_minimal(), relay_mode=iroh.RelayMode.disabled())
    )
    try:
        async with Door(tmp_path, str(client.make_url("/")), offline=True) as door:
            assert (tmp_path / "state/endpoint.key").stat().st_mode & 0o777 == 0o600
            assert str(load_key(tmp_path / "state").public()) == str(door.endpoint.id())
            conn = await phone.connect(door.endpoint.addr(), ALPN)
            with monkeypatch.context() as local:
                local.setattr(broker, "_rest", lambda *a, **kw: {})
                ops = broker.op_hello({})["operations"]
                for op in ("list", "allow", "invite", "update", "remove"):
                    assert ops["phones." + op]["available"]
            handshake = {"t": "pair", "v": 1, "name": "My phone"}
            assert await request(conn, **handshake, s=secrets.token_urlsafe(16)) == {"state": "refused"}
            expired = await invite()
            await pool.execute("UPDATE phone_invites SET expires_at=now()")
            assert await request(conn, **handshake, s=expired) == {"state": "refused"}
            secret = await invite()
            bi = await stream(conn, **handshake, s=secret)
            assert await read(bi.recv()) == {"state": "waiting"}
            (device,) = (await desktop("list"))["items"]
            number = device["id"]
            assert 0 < number < 2**53 and device["state"] == "waiting"
            raw = base64.urlsafe_b64decode(secret + "==")
            digest = hashlib.sha256(
                b"bob-pair-v1" + raw + door.endpoint.id().to_bytes() + phone.id().to_bytes()
            )
            assert device["digits"] == f"{int(digest.hexdigest()[:8], 16) % 10000:04}"
            retry = await stream(conn, **handshake, s=secret)
            assert await read(retry.recv()) == {"state": "waiting"}
            assert (await desktop("list"))["items"] == [device]
            allowed = await desktop("allow", id=number)
            assert await asyncio.wait_for(read(bi.recv()), 3) == {"state": "allowed", "device": allowed}
            assert await read(retry.recv()) == {"state": "allowed", "device": allowed}
            assert (await request(conn, **handshake, s=secret))["state"] == "allowed"
            hello = await request(conn, t="hello", v=1, app="0.2.0")
            assert hello["device"] == allowed and hello["v"] == 1 and hello["relays"] == []
            assert (await call("/conversations?limit=50"))["body"]["items"][0]["id"] == cid
            assert (await call("/channel/app/devices"))["status"] == 403
            assert (await call("/phones"))["status"] == 403
            assert (await call("/look"))["status"] == 200
            assert (await call(f"/conversations/{cid}/rename", "POST", {"title": "Hello"}))["status"] == 200
            core.before_hold["first"] = [{"type": "chunk", "content": "Start. "}]
            hold = core.holds["first"] = asyncio.Event()
            chat = await stream(conn, t="socket")
            frame = {"type": "message", "conversation_id": cid, "content": "first", "request_id": "same"}
            await write(chat.send(), frame)
            assert (await event(chat, "chunk"))["content"] == "Start. "
            conn.close(0, b"")
            await asyncio.sleep(0.15)
            conn = await phone.connect(door.endpoint.addr(), ALPN)
            chat = await stream(conn, t="socket")
            await write(chat.send(), frame)
            assert (await event(chat, "turn_state"))["running"]
            hold.set()
            await released(pool)
            messages = f"/conversations/{cid}/messages"
            assert (await call(messages))["body"]["items"][0]["content"] == "Start. A reply."
            assert await pool.fetchval("SELECT count(*) FROM pc_phone_follows WHERE owner='owner'") == 1
            await write(chat.send(), frame)
            assert not (await event(chat, "message_complete"))["running"]
            assert len(core.calls) == 1
            approval = await pool.fetchval(
                """INSERT INTO approvals(user_id,conversation_id,action_type,details)
                VALUES ('owner',$1,'look_change',
                '{"base_revision":0,"patch":{"theme":"dark"},"note":"Change the theme","agent":"planner"}')
                RETURNING id""",
                scope.conversation_id,
            )
            await event(chat, "waiting_changed")
            assert (await call("/channel/waiting"))["body"]["items"][0]["id"] == str(approval)
            result = await call(f"/approvals/{approval}/decide", "POST", {"decision": "approve"})
            assert result["status"] == 200, result
            assert (await event(chat, "look_changed"))["revision"] == 1
            await desktop("update", id=number, name="Renamed", role="chat")
            reason = await asyncio.wait_for(conn.closed(), 2)
            assert "Phone changed" in reason and "code 0" in reason
            conn = await phone.connect(door.endpoint.addr(), ALPN)
            assert (await request(conn, t="hello", v=1))["device"]["role"] == "chat"
            chat = await stream(conn, t="socket")
            assert (await call("/approvals/1/decide", "POST", {"decision": "approve"}))["status"] == 403
            assert (await call("/channel/pc-requests/1/decide", "POST", {"decision": "deny"}))["status"] == 403
            large = await pool.fetchval("INSERT INTO conversations(user_id) VALUES ('owner') RETURNING id")
            for size in (7, 9):
                await pool.execute(
                    """INSERT INTO messages(conversation_id,role,content)
                    VALUES ($1,'user',repeat('x',$2))""",
                    large,
                    size * 1024**2,
                )
                result = await call(f"/conversations/{large}/messages?limit=1")
                if size == 7:
                    assert len(result["body"]["items"][0]["content"]) == 7 * 1024**2
                else:
                    assert result["status"] == 0 and result["body"]["error"]["code"] == "too_large"
            assert (await call("/look"))["status"] == 200
            core.holds["stop"] = asyncio.Event()
            core.before_hold["stop"] = [{"type": "chunk", "content": "Working"}]
            await write(chat.send(), dict(frame, request_id="stop", content="stop"))
            # Keep the second turn alive until the device is removed.
            await event(chat, "chunk")
            await core.next()
            await core.next()
            before = time.monotonic()
            await desktop("remove", id=number)
            await asyncio.wait_for(conn.closed(), 2)
            assert time.monotonic() - before < 2
            assert await asyncio.wait_for(core.cancellations.get(), 3) == "stop"
            await released(pool)
            conn = await phone.connect(door.endpoint.addr(), ALPN)
            assert await request(conn, **handshake, s=secret) == {"state": "refused"}
            assert await request(conn, **handshake, s=await invite()) == {"state": "refused"}
            await stream(conn, t="hello", v=1)
            assert "403" in await asyncio.wait_for(conn.closed(), 2)
    finally:
        await phone.close()
        broker.shutdown()


@pytest.mark.parametrize("mode", ["strict", "open"])
async def test_route_matrix(server, mode, monkeypatch):
    client, token = server
    monkeypatch.setattr(config, "AGENT_INNER_GATES", mode)
    monkeypatch.setitem(auth._LANE_SCOPE_ROOTS, "test", "/work/example")
    work = {"may_touch": ["/work/example/**"]}
    routes = {(r.method, r.resource.canonical) for r in client.app.router.routes()}
    baseline = ca.ALLOWED | ca.READ_ROUTES | ca.DECIDE_ROUTES | {ca.PC_DECIDE}
    extra = {
        *auth.CHAT_WORK_ROUTES,
        *((method, "/" + name + suffix) for name in ("tasks", "calendar", "library")
          for method, suffix in (("GET", ""), ("POST", ""), ("PATCH", "/{id}"), ("DELETE", "/{id}"))),
        ("GET", "/today"), ("GET", "/decided"), ("POST", "/work/undo"),
        ("PATCH", "/projects/{project_id}/board"), ("POST", "/projects/{project_id}/merge"), ("POST", "/calendar/{id}/run"),
        ("GET", "/library/{id}/picture"), ("PUT", "/library/{id}/picture"),
        ("GET", "/projects"), ("GET", "/projects/{project_id}"),
        ("POST", "/projects"), ("POST", "/projects/{project_id}"), ("DELETE", "/projects/{project_id}"), ("POST", "/projects/{project_id}/restore"),
        ("POST", "/conversations/{conv_id}/project"),
        ("GET", "/files/roots"), ("POST", "/files/list"), ("POST", "/files/read"),
        ("GET", "/look"),
        ("GET", "/look/history"),
        ("GET", "/look/catalog"),
        ("PATCH", "/look"),
        ("POST", "/look/save"),
        ("POST", "/look/reset"),
        ("POST", "/look/restore"),
        ("POST", "/look/undo"),
        ("DELETE", "/conversations/{conv_id}"),
        ("PATCH", "/conversations/{conv_id}"),
        ("POST", "/conversations/{conv_id}/rename"),
    }
    assert extra | ca.DOOR_ROUTES | auth._PHONE_ROUTES <= routes
    for kind in ("telegram", "discord", "app"):
        claims = {
            "token_type": "channel",
            "channel_kind": kind,
            "approvals": "decide",
            "device_role": "approve",
        }
        actual = {route for route in routes if ca.allowed(claims, *route)}
        assert actual == (baseline & routes) | (extra | ca.DOOR_ROUTES if kind == "app" else set())
        if kind == "app":
            claims["device_role"] = "chat"
            assert all(not ca.allowed(claims, *r) for r in ca.DECIDE_ROUTES | ca.APP_DECIDE_ROUTES | {ca.PC_DECIDE})
    for bearer in (
        auth.create_agent_token("owner", scope=SCOPE),
        auth.create_agent_token("owner", scope=work),
        auth.create_portal_token("owner", work),
        auth.create_access_token("owner"),
        token,
    ):
        for method, path in auth._PHONE_ROUTES | ca.DOOR_ROUTES:
            if bearer == token and (method, path) in ca.DOOR_ROUTES:
                continue
            response = await client.request(
                method, path.format(id=1), headers={"Authorization": "Bearer " + bearer}
            )
            assert response.status == 403, (method, path, response.status)
    for number in (None, "1"):
        headers = {"Authorization": "Bearer " + token}
        if number:
            headers["X-Bob-Channel-Account"] = number
        for path in ("/look", "/conversations", "/ws/chat"):
            assert (await client.get(path, headers=headers)).status == 403
    # A first-frame token cannot skip the device check on the HTTP upgrade.
    async with await client.ws_connect("/ws/chat") as ws:
        await ws.send_json({"type": "auth", "token": token})
        assert (await ws.receive_json())["code"] == "channel_not_allowed"


async def test_manual_phone(server, db, core, tmp_path):
    import sys
    from pathlib import Path

    client, _ = server
    cli = Path(__file__).resolve().parents[2] / "tools/test_phone.py"
    headers = {"Authorization": "Bearer " + auth.create_portal_token("owner", SCOPE)}

    async with Door(tmp_path, str(client.make_url("/")), offline=True) as door:

        async def command(*args, link=None):
            proc = await asyncio.create_subprocess_exec(
                sys.executable,
                str(cli),
                "--state",
                str(tmp_path / "cli"),
                "--address",
                door.endpoint.addr().direct_addresses()[0],
                *args,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
            )
            try:
                output, _ = await asyncio.wait_for(proc.communicate(link), 15)
                assert proc.returncode == 0
                return output.decode()
            finally:
                if proc.returncode is None:
                    proc.kill()
                    await proc.wait()

        data = await (await client.post("/phones/invite", json={}, headers=headers)).json()
        task = asyncio.create_task(command("pair", "-", link=data["link"].encode()))
        async with asyncio.timeout(6):
            while not (items := (await (await client.get("/phones", headers=headers)).json())["items"]):
                await asyncio.sleep(0.05)
        (item,) = items
        assert item["role"] == "approve"
        assert (await client.post(f"/phones/{item['id']}/allow", headers=headers)).status == 200
        assert item["digits"] in await task
        cid = str(db[1].conversation_id)
        assert cid in await command("call", "GET", "/conversations")
        assert "A reply." in await command("chat", cid, "hello")
        from core.backends.provider_failure import reply_failure
        problem = reply_failure("model_unreachable", partial=True)
        core.before_reply["cut"] = [{"type": "error", "failure": problem}]
        assert await command("chat", cid, "cut") == "A reply.\n" + problem["text"] + "\n"


@pytest_asyncio.fixture
async def phone():
    endpoint = await iroh.Endpoint.bind(
        iroh.EndpointOptions(preset=iroh.preset_minimal(), relay_mode=iroh.RelayMode.disabled())
    )
    try:
        yield endpoint
    finally:
        await endpoint.close()


def owner_headers():
    return {"Authorization": "Bearer " + auth.create_portal_token("owner", SCOPE)}


async def enroll(pool, scope, phone, role="approve"):
    await pool.execute(
        """INSERT INTO phone_devices(lane,owner,endpoint_id,id,name,role,allowed_at)
        VALUES ($1,$2,$3,123,'Phone',$4,now())""",
        scope.lane,
        scope.owner,
        str(phone.id()),
        role,
    )


@pytest.mark.parametrize("reconnect", [False, True])
async def test_restart_during_use_and_reconnect(server, db, phone, tmp_path, reconnect):
    client, _ = server
    await enroll(*db, phone)
    url = str(client.make_url("/"))
    port = client.server.port
    async with Door(tmp_path, url, offline=True) as door:
        conn = await phone.connect(door.endpoint.addr(), ALPN)
        assert (await request(conn, t="hello", v=1))["device"]["id"] == 123
        await client.close()
        async with asyncio.timeout(3):
            while door.checked is not None:
                await asyncio.sleep(0.05)
        call = {"t": "call", "method": "GET", "path": "/look"}
        for msg in (call, {"t": "socket"}):
            assert (await request(conn, **msg))["body"]["error"]["code"] == "offline_server"
        if reconnect:
            conn.close(0, b"")
            conn = await phone.connect(door.endpoint.addr(), ALPN)
        assert (await request(conn, t="hello", v=1))["device"]["id"] == 123
        assert (await request(conn, **call))["body"]["error"]["code"] == "offline_server"
        app = gateway.build_app({POSTGRES_POOL_KEY: db[0]})
        async with TestClient(TestServer(app, port=port)) as restarted:
            assert (await request(conn, **call))["status"] == 200
            async with asyncio.timeout(3):
                while door.checked is None:
                    await asyncio.sleep(0.05)
            before = time.monotonic()
            assert (await restarted.delete("/phones/123", headers=owner_headers())).status == 200
            assert "403" in await asyncio.wait_for(conn.closed(), 2)
            assert time.monotonic() - before < 2


async def test_unknown_key_needs_fresh_success_and_survives_errors(server, db, phone, tmp_path, checks):
    client, _ = server
    async with Door(tmp_path, str(client.make_url("/")), offline=True) as door:
        conn = await phone.connect(door.endpoint.addr(), ALPN)
        door.checked -= 3
        for status in (429, 500):
            checks.put_nowait((0, status))
            result = await request(conn, t="hello", v=1)
            assert result["body"]["error"]["code"] == "offline_server"
        await enroll(*db, phone)
        assert (await request(conn, t="hello", v=1))["device"]["id"] == 123
        for delay, status in ((0, 429), (0, 500), (1.5, 0)):
            checks.put_nowait((delay, status))
            async with asyncio.timeout(4):
                while not checks.empty() or door.refresh_lock.locked():
                    await asyncio.sleep(0.05)
            assert (await request(conn, t="hello", v=1))["device"]["id"] == 123


async def test_slow_pair_retry_only_same_waiting_device(server, db, phone, tmp_path, checks):
    client, token = server
    pool, _ = db
    headers = owner_headers()
    async with Door(tmp_path, str(client.make_url("/")), offline=True) as door:
        conn = await phone.connect(door.endpoint.addr(), ALPN)
        link = (await (await client.post("/phones/invite", headers=headers, json={})).json())["link"]
        secret = parse_qs(urlsplit(link).query)["s"][0]
        checks.put_nowait((0, 500))
        checks.put_nowait((1.5, 0))
        bi = await stream(conn, t="pair", v=1, s=secret, name="My phone")
        assert await read(bi.recv()) == {"state": "waiting"}
        row = await pool.fetchrow("SELECT * FROM phone_devices")

        async def retry(key):
            return await client.post(
                "/channel/app/pair",
                headers={"Authorization": "Bearer " + token},
                json={"secret": secret, "endpoint_id": key, "name": "Retry"},
            )

        # Replay the migration as on an upgrade from the original schema.
        from core.execution.store import MIGRATION

        migration = MIGRATION.with_name("2026-12-27_phone_retry.sql").read_text()
        await pool.execute("UPDATE phone_invites SET device_id=NULL")
        await pool.execute(migration)
        await pool.execute(migration)
        assert (await retry("a" * 64)).status == 403
        assert await (await retry(str(phone.id()))).json() == {"id": row["id"]}
        await pool.execute("UPDATE phone_devices SET digits='wrong'")
        assert (await retry(str(phone.id()))).status == 403
        await pool.execute("UPDATE phone_devices SET digits=$1", row["digits"])
        await pool.execute("UPDATE phone_invites SET expires_at=now()")
        assert (await retry(str(phone.id()))).status == 403
        await asyncio.sleep(2)
        assert (await client.post(f"/phones/{row['id']}/allow", headers=headers)).status == 200
        assert (await asyncio.wait_for(read(bi.recv()), 4))["state"] == "allowed"


async def test_port_reuse_and_busy_fallback(server, phone, tmp_path):
    url = str(server[0].make_url("/"))
    async with Door(tmp_path, url, offline=True) as door:
        addr = door.endpoint.addr()
        port = int((tmp_path / "state/port").read_text())
    async with Door(tmp_path, url, offline=True) as door:
        assert f"0.0.0.0:{port}" in door.endpoint.bound_sockets()
        conn = await asyncio.wait_for(phone.connect(addr, ALPN), 4)
        assert str(conn.remote_id()) == str(door.endpoint.id())
        conn.close(0, b"")
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as busy:
        busy.bind(("0.0.0.0", 0))
        port = busy.getsockname()[1]
        (tmp_path / "state/port").write_text(str(port))
        async with Door(tmp_path, url, offline=True) as door:
            new_port = int((tmp_path / "state/port").read_text())
            assert new_port != port and f"0.0.0.0:{new_port}" in door.endpoint.bound_sockets()


async def test_gateway_late_start_and_offline_invites(server, db, tmp_path):
    from routers.phones import DOOR_CHECKS

    client, _ = server
    url, port = str(client.make_url("/")), client.server.port
    await client.close()

    async def start():
        async with Door(tmp_path, url, offline=True):
            return True

    starting = asyncio.create_task(start())
    await asyncio.sleep(0.3)
    assert not starting.done()
    app = gateway.build_app({POSTGRES_POOL_KEY: db[0]})
    async with TestClient(TestServer(app, port=port)) as restarted:
        assert await asyncio.wait_for(starting, 4)
        headers = owner_headers()
        assert (await restarted.post("/phones/invite", headers=headers, json={})).status == 200
        app[DOOR_CHECKS][db[1].lane, "owner"] -= 11
        assert (await restarted.get("/phones", headers=headers)).status == 200
        result = await restarted.post("/phones/invite", headers=headers, json={})
        assert result.status == 503 and await result.text() == "The phone link is offline."


async def test_door_routes_leave_owner_burst_intact(server, db, tmp_path, monkeypatch):
    monkeypatch.setattr(config, "RATE_LIMIT_PER_MINUTE", 1)
    monkeypatch.setattr(config, "RATE_LIMIT_BURST", 1)
    app = gateway.build_app({POSTGRES_POOL_KEY: db[0]})
    async with (
        TestClient(TestServer(app)) as client,
        Door(tmp_path, str(client.make_url("/")), offline=True) as door,
    ):
        headers = owner_headers()
        assert (await client.get("/phones", headers=headers)).status == 200
        assert (await client.get("/phones", headers=headers)).status == 429
        assert await door.refresh()


async def test_desktop_request_notifies_app_and_needs_approve(server, db, phone, tmp_path, monkeypatch):
    from routers import channels

    client, _ = server
    pool, scope = db
    monkeypatch.setattr(channels, "owner_mapping", turns.owner.owner_mapping)
    monkeypatch.setattr(channels, "current_epoch", turns.owner.current_epoch)
    await enroll(*db, phone, role="chat")
    async with Door(tmp_path, str(client.make_url("/")), offline=True) as door:
        conn = await phone.connect(door.endpoint.addr(), ALPN)
        chat = await stream(conn, t="socket")
        await pool.execute(
            """INSERT INTO pc_tasks(id,lane,owner,agent,principal,conversation_id,credential_epoch,created_at)
            VALUES ('desktop',$1,$2,'assistant','owner',$3,$4,$5)""",
            *scope.key,
            scope.credential_epoch,
            time.time(),
        )
        rid = "a" * 32
        await pool.execute(
            """INSERT INTO pc_requests(id,task_id,operation,args,args_sha256,request_key,created_at,expires_at)
            VALUES ($1,'desktop','pc.info','{}','fixture','fixture',$2,$3)""",
            rid,
            time.time(),
            time.time() + 60,
        )
        assert not await pool.fetchval("SELECT channel_followed('owner',$1)", str(scope.conversation_id))
        await event(chat, "waiting_changed")
        feed = {"t": "call", "method": "GET", "path": "/channel/waiting"}
        decision = {
            "t": "call",
            "method": "POST",
            "path": f"/channel/pc-requests/{rid}/decide",
            "body": {"decision": "allow_once"},
        }
        (item,) = (await request(conn, **feed))["body"]["items"]
        assert item["id"] == rid and not item["data"]["decidable"]
        assert (await request(conn, **decision))["status"] == 403
        response = await client.patch("/phones/123", headers=owner_headers(), json={"role": "approve"})
        assert response.status == 200
        closed = await asyncio.wait_for(conn.closed(), 2)
        assert "Phone changed" in closed and "code 0" in closed
        conn = await phone.connect(door.endpoint.addr(), ALPN)
        assert (await request(conn, t="hello", v=1))["device"]["role"] == "approve"
        (item,) = (await request(conn, **feed))["body"]["items"]
        assert item["id"] == rid and item["data"]["decidable"]
        assert (await request(conn, **decision))["body"]["status"] == "awaiting_pc"


async def test_phone_title(server, db, phone, tmp_path):
    await enroll(*db, phone)
    async with Door(tmp_path, str(server[0].make_url("/")), offline=True) as door:
        conn = await phone.connect(door.endpoint.addr(), ALPN)
        reply = await request(
            conn,
            t="call",
            method="POST",
            path="/conversations",
            body={"title": "New conversation", "face_id": "assistant"},
        )
        assert reply["status"] == 201 and reply["body"]["title"] == "New conversation"


async def test_only_linked_phones_are_counted(server, db, phone, tmp_path, monkeypatch):
    from core import channel_state

    pool, scope = db
    monkeypatch.setattr(channel_state, "STATE", tmp_path)
    folder = tmp_path / "owner/app"
    folder.mkdir()
    (folder / "state").mkdir()
    (folder / "bearer").write_text(server[1])
    await enroll(*db, phone)
    async with Door(folder, str(server[0].make_url("/")), offline=True) as door:

        def count():
            return channel_state.installation_channels("owner")["app"]["paired_count"]

        assert count() == 1
        await pool.execute(
            """INSERT INTO phone_devices(lane,owner,endpoint_id,id,name,role,allowed_at)
            SELECT $1,$2,lpad(n::text,64,'0'),n,'Phone','chat',CASE WHEN n>1 THEN now() END FROM generate_series(1,6) n""",
            scope.lane,
            scope.owner,
        )
        assert await door.refresh() and count() == 6
        await pool.execute("UPDATE phone_devices SET removed_at=now()")
        assert await door.refresh() and count() == 0


@pytest.mark.parametrize("ending", ["sigterm", "poll_died"])
def test_door_process_says_goodbye_and_never_stops_silently(tmp_path, ending):
    # A restart must close connections properly; a dead poll must restart the service.
    program = '''
import asyncio, os, pathlib, signal, sys
import bobclaw_phone.__main__ as door_main
class Door:
    def __init__(self, *args): pass
    async def __aenter__(self):
        async def forever(): await asyncio.sleep(60)
        async def died(): raise KeyError("role")
        self.listener = asyncio.create_task(forever())
        self.poller = asyncio.create_task(died() if sys.argv[1] == "poll_died" else forever())
        if sys.argv[1] == "sigterm":
            asyncio.get_running_loop().call_later(0.1, os.kill, os.getpid(), signal.SIGTERM)
        return self
    async def __aexit__(self, *exc): print("closed", flush=True)
door_main.Door = Door
door_main.json.loads = lambda text: {"gateway_port": 1}
door_main.Path.read_text = lambda self: ""
os.environ["BOB_CHANNEL_LANE"] = "test"
with door_main.suppress(asyncio.CancelledError):
    asyncio.run(door_main.main())
'''
    result = subprocess.run([sys.executable, "-c", program, ending], capture_output=True, text=True, timeout=20,
                            cwd=PHONE)
    assert result.stdout == "closed\n"
    assert (result.returncode == 0) is (ending == "sigterm")


def test_gateway_log_leaves_out_successful_phone_polls():
    def keep(line, status):
        return gateway.not_a_phone_poll(SimpleNamespace(first_request_line=line, response_status=status))

    assert not keep("GET /channel/app/devices HTTP/1.1", 200)
    assert keep("GET /channel/app/devices HTTP/1.1", 401)
    assert keep("GET /conversations HTTP/1.1", 200)


async def test_audit_log_leaves_out_successful_phone_polls(server, caplog):
    client, token = server
    with caplog.at_level("INFO", logger="bobclaw.gateway.audit"):
        good = await client.get("/channel/app/devices", headers={"Authorization": f"Bearer {token}"})
        assert good.status == 200
        assert "/channel/app/devices" not in caplog.text
        assert (await client.get("/channel/app/devices")).status == 401
        assert '"status":401' in caplog.text


async def test_idle_phone_does_not_hold_up_a_restart(server, db, phone, tmp_path):
    client, _ = server
    await enroll(*db, phone)
    async with Door(tmp_path, str(client.make_url("/")), offline=True) as door:
        conn = await phone.connect(door.endpoint.addr(), ALPN)
        chat = await stream(conn, t="socket")
        runtime = client.app[TURN_RUNTIME]
        async with asyncio.timeout(5):
            while not runtime.app_sockets:
                await asyncio.sleep(0.01)
            (ws,) = next(iter(runtime.app_sockets.values()))
            await gateway._on_shutdown(client.app)
            while runtime.app_sockets:
                await asyncio.sleep(0.01)
        assert ws.closed and chat
