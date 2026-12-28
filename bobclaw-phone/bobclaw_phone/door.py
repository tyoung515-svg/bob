"""One lane, one endpoint. The gateway owns all pairing and device state."""

import asyncio
import json
import time
from contextlib import suppress

import aiohttp
import iroh

from .wire import ALPN, MAX_BYTES, TooLarge, load_key, read, write

GATEWAY_ERRORS = (aiohttp.ClientError, OSError, ValueError, TimeoutError)


def error(code, detail):
    return {"status": 0, "body": {"error": {"code": code, "detail": detail}}}


def public(device):
    return {field: device[field] for field in ("id", "name", "role")}


class Door:
    def __init__(self, folder, gateway, relays=None, *, offline=False):
        self.folder = folder
        self.gateway = gateway.rstrip("/")
        self.mode = (
            iroh.RelayMode.disabled()
            if offline
            else iroh.RelayMode.custom_from_urls(relays)
            if relays
            else iroh.RelayMode.default_mode()
        )
        self.options = iroh.EndpointOptions(
            preset=iroh.preset_minimal() if offline else iroh.preset_n0(),
            relay_mode=self.mode,
            secret_key=load_key(folder / "state").to_bytes(),
            alpns=[ALPN],
        )
        self.server = None
        self.relays = []
        self.connections = {}
        self.devices = {}
        self.checked = None
        self.published_count = None
        self.changed = asyncio.Condition()
        self.refresh_lock = asyncio.Lock()
        self.tasks = set()

    def headers(self, device=None):
        # Root replaces the short-lived bearer on renewal.
        headers = {"Authorization": "Bearer " + (self.folder / "bearer").read_text().strip()}
        if device:
            headers["X-Bob-Channel-Account"] = str(device["id"])
        return headers

    async def control(self, method, path, body=None):
        async with self.http.request(
            method,
            self.gateway + "/channel/app/" + path,
            json=body,
            headers=self.headers(),
            allow_redirects=False,
            timeout=aiohttp.ClientTimeout(total=5),
        ) as response:
            if path == "pair" and response.status in (400, 403, 409):
                return None
            response.raise_for_status()
            if response.status != 200:
                raise aiohttp.ClientError("Unexpected gateway response")
            return await response.json()

    def publish_count(self):
        count = sum(row["state"] == "allowed" for row in self.devices.values())
        if count != self.published_count:
            # As with messengers, root precreates this nonsecret summary for core.
            with suppress(OSError):
                (self.folder / "paired-count.json").write_text(json.dumps({"paired_count": count}))
                self.published_count = count

    async def refresh(self, *, if_stale=False):
        async with self.refresh_lock:
            if if_stale and self.checked is not None and time.monotonic() - self.checked <= 2:
                return True
            try:
                rows = (await self.control("GET", "devices"))["items"]
                if not isinstance(rows, list):
                    raise TypeError
                devices = {}
                for row in rows:
                    if row["state"] not in ("allowed", "waiting") or row["role"] not in ("chat", "approve"):
                        raise ValueError
                    key = row["endpoint_id"]
                    if (
                        not isinstance(key, str)
                        or len(key) != 64
                        or key in devices
                        or type(row["id"]) is not int
                    ):
                        raise ValueError
                    devices[key] = dict(public(row), state=row["state"])
            except (*GATEWAY_ERRORS, KeyError, TypeError):
                self.checked = None
                return False
            async with self.changed:
                previous = self.devices
                self.devices = devices
                self.checked = time.monotonic()
                for conn, (key, number) in self.connections.items():
                    device = self.allowed(key)
                    if number and (not device or number != device["id"]):
                        conn.close(403, b"Phone removed")
                    elif number and previous.get(key, device)["role"] != device["role"]:
                        conn.close(0, b"Phone changed")
                    elif device and not number:
                        self.connections[conn] = (key, device["id"])
                self.changed.notify_all()
            self.publish_count()
            return True

    async def register(self):
        home = self.endpoint.addr().relay_url()
        urls = self.mode.relay_map().urls()
        relays = list(dict.fromkeys(([home] if home else []) + urls))
        if self.server is None or relays != self.relays:
            self.server = await self.control(
                "PUT", "door", {"endpoint_id": str(self.endpoint.id()), "relays": relays}
            )
            self.relays = relays

    async def poll(self):
        while True:
            await asyncio.sleep(1)
            await self.refresh()
            with suppress(*GATEWAY_ERRORS):
                await self.register()

    def start_task(self, job):
        task = asyncio.create_task(job)
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)
        return task

    async def __aenter__(self):
        port_file = self.folder / "state" / "port"
        with suppress(OSError, ValueError):
            port = int(port_file.read_text())
            if 0 < port < 65536:
                self.options.bind_addr = f"0.0.0.0:{port}"
        try:
            self.endpoint = await iroh.Endpoint.bind(self.options)
        except iroh.IrohError:
            if not self.options.bind_addr:
                raise
            self.options.bind_addr = None
            self.endpoint = await iroh.Endpoint.bind(self.options)
        self.http = aiohttp.ClientSession(cookie_jar=aiohttp.DummyCookieJar())
        try:
            for address in self.endpoint.bound_sockets():
                if address.startswith("0.0.0.0:"):
                    port_file.write_text(address.split(":")[1])
                    break
            while True:
                with suppress(*GATEWAY_ERRORS):
                    await self.register()
                    if await self.refresh():
                        break
                await asyncio.sleep(1)
            self.poller = self.start_task(self.poll())
            self.listener = self.start_task(self.listen())
            return self
        except BaseException:
            await self.__aexit__()
            raise

    async def __aexit__(self, *exc):
        for task in self.tasks:
            task.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)
        await self.http.close()
        await self.endpoint.close()
        self.endpoint = None  # The binding holds its sockets until the handle is dropped.

    async def listen(self):
        while incoming := await self.endpoint.accept_next():
            self.start_task(self.accept(incoming))

    def allowed(self, key):
        row = self.devices.get(key)
        return row if row and row["state"] == "allowed" else None

    async def accept(self, incoming):
        streams = set()
        try:
            conn = await (await incoming.accept()).connect()
            key = str(conn.remote_id())
            device = self.allowed(key)
            self.connections[conn] = (key, device and device["id"])
            try:
                while True:
                    stream = await conn.accept_bi()
                    task = self.start_task(self.serve(conn, key, stream))
                    streams.add(task)
                    task.add_done_callback(streams.discard)
            finally:
                self.connections.pop(conn, None)
                for task in streams:
                    task.cancel()
        except iroh.IrohError:
            pass

    async def pair(self, key, msg, send):
        if self.allowed(key):
            return self.allowed(key)
        result = await self.control(
            "POST", "pair", {"endpoint_id": key, "secret": msg.get("s"), "name": msg.get("name")}
        )
        if not result:
            return None
        await write(send, {"state": "waiting"})

        def done():
            row = self.devices.get(key)
            return not row or row["id"] != result["id"] or row["state"] != "waiting"

        try:
            async with asyncio.timeout(600):
                # The pre-pair snapshot cannot establish that the owner refused.
                while not await self.refresh():
                    await asyncio.sleep(1)
                async with self.changed:
                    await self.changed.wait_for(done)
                    return self.allowed(key)
        except TimeoutError:
            return None

    async def serve(self, conn, key, stream):
        send, recv = stream.send(), stream.recv()
        try:
            try:
                msg = await read(recv)
                if not isinstance(msg, dict):
                    raise TypeError
                kind = msg.get("t")
                device = self.allowed(key)
                if kind == "pair" and msg.get("v") == 1:
                    device = await self.pair(key, msg, send)
                    if not device:
                        await write(send, {"state": "refused"})
                        return
                if not device:
                    if not await self.refresh(if_stale=True):
                        await write(send, error("offline_server", "Bob's server is offline."))
                        return
                    device = self.allowed(key)
                if not device:
                    conn.close(403, b"Phone not allowed")
                    return
                self.connections[conn] = (key, device["id"])
                if kind == "pair" and msg.get("v") == 1:
                    result = {"state": "allowed", "device": public(device)}
                elif kind == "hello" and msg.get("v") == 1:
                    result = {
                        "v": 1,
                        "server": self.server,
                        "device": public(device),
                        "relays": self.relays,
                        "now": int(time.time()),
                    }
                elif kind == "call":
                    result = await self.call(msg, device)
                elif kind == "socket":
                    await self.socket(recv, send, device)
                    return
                else:
                    raise ValueError
                await write(send, result)
            except TooLarge:
                await write(send, error("too_large", "This message is too large."))
            except (TypeError, ValueError, RecursionError):
                await write(send, error("bad_request", "Check the request and try again."))
            except aiohttp.WSServerHandshakeError as exc:
                if exc.status in (401, 403):
                    await write(send, error("not_allowed", "This phone cannot open chat."))
                else:
                    await write(send, error("offline_server", "Bob's server is offline."))
            except (aiohttp.ClientError, OSError, TimeoutError):
                await write(send, error("offline_server", "Bob's server is offline."))
        except iroh.IrohError:
            pass
        finally:
            with suppress(iroh.IrohError):
                await send.finish()

    async def call(self, msg, device):
        method, path = msg.get("method"), msg.get("path")
        if (
            method not in ("GET", "POST", "PATCH", "DELETE", "PUT")
            or not isinstance(path, str)
            or not path.startswith("/")
            or path.startswith("//")
            or "#" in path
        ):
            raise ValueError
        async with self.http.request(
            method,
            self.gateway + path,
            json=msg.get("body"),
            headers=self.headers(device),
            allow_redirects=False,
            # Allowing a command runs it before the answer comes, up to ten minutes.
            timeout=aiohttp.ClientTimeout(total=660),
        ) as response:
            data = bytearray()
            async for part in response.content.iter_chunked(65536):
                data.extend(part)
                if len(data) > MAX_BYTES:
                    raise TooLarge
            try:
                body = json.loads(data) if data else None
            except ValueError:
                body = data.decode(errors="replace")
            return {"status": response.status, "body": body}

    async def socket(self, recv, send, device):
        async with self.http.ws_connect(
            self.gateway + "/ws/chat", headers=self.headers(device), max_msg_size=0
        ) as ws:

            async def upstream():
                while True:
                    frame = await read(recv)
                    if not isinstance(frame, dict):
                        raise TypeError
                    await ws.send_str(json.dumps(frame, ensure_ascii=False, separators=(",", ":")))

            async def downstream():
                async for frame in ws:
                    if frame.type == aiohttp.WSMsgType.TEXT:
                        await write(send, frame.json())

            tasks = [asyncio.create_task(job()) for job in (upstream, downstream)]
            try:
                done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                for task in done:
                    task.result()
            finally:
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
