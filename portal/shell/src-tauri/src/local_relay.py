# BoB local-model relay, the half that runs INSIDE the runtime distro (LT3).
#
# The desktop app starts this through wsl.exe as an unprivileged user. It listens on the
# distro's own 127.0.0.1 only and hands each HTTP request to the app over this process's
# stdin/stdout; the app answers from the model engines on Windows. No port is opened on any
# network adapter, on Windows or in the distro. One JSON object per line:
#   to the app:   {"t":"hello","port":P}  {"t":"req","id":N,"m":METHOD,"p":PATH,"b":B64}  {"t":"cancel","id":N}
#   from the app: {"t":"head","id":N,"s":STATUS,"ct":TYPE}  {"t":"data","id":N,"b":B64}  {"t":"end","id":N}  {"t":"err","id":N,"msg":TEXT}
# When the app goes away (stdin closes) the relay exits.
import asyncio
import base64
import itertools
import json
import os
import sys

PORT = int(sys.argv[1]) if len(sys.argv) > 1 else 11500
MAX_HEAD = 64 * 1024
MAX_BODY = 32 << 20
pending = {}
ids = itertools.count(1)


def send(obj):
    sys.stdout.write(json.dumps(obj, separators=(",", ":")) + "\n")
    sys.stdout.flush()


async def from_app():
    loop = asyncio.get_running_loop()
    reader = asyncio.StreamReader(limit=64 << 20)
    await loop.connect_read_pipe(lambda: asyncio.StreamReaderProtocol(reader), sys.stdin)
    while True:
        line = await reader.readline()
        if not line:
            os._exit(0)
        try:
            frame = json.loads(line)
        except ValueError:
            continue
        queue = pending.get(frame.get("id"))
        if queue is not None:
            queue.put_nowait(frame)


def simple(writer, status, reason, payload):
    body = json.dumps(payload).encode()
    writer.write(b"HTTP/1.1 %d %s\r\nContent-Type: application/json\r\nContent-Length: %d\r\nConnection: close\r\n\r\n"
                 % (status, reason.encode(), len(body)) + body)


async def handle(reader, writer):
    rid = None
    try:
        try:
            head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 30)
        except (asyncio.IncompleteReadError, asyncio.LimitOverrunError, asyncio.TimeoutError):
            return
        if len(head) > MAX_HEAD:
            return simple(writer, 431, "Request Header Fields Too Large", {"error": {"message": "header too large"}})
        lines = head.decode("latin-1").split("\r\n")
        try:
            method, path, _ = lines[0].split(" ", 2)
        except ValueError:
            return simple(writer, 400, "Bad Request", {"error": {"message": "bad request line"}})
        headers = {}
        for line in lines[1:]:
            if ":" in line:
                key, value = line.split(":", 1)
                headers[key.strip().lower()] = value.strip()
        if "chunked" in headers.get("transfer-encoding", "").lower():
            return simple(writer, 411, "Length Required", {"error": {"message": "send a Content-Length"}})
        try:
            length = int(headers.get("content-length") or 0)
        except ValueError:
            length = -1
        if length < 0 or length > MAX_BODY:
            return simple(writer, 413, "Payload Too Large", {"error": {"message": "body too large"}})
        body = await reader.readexactly(length) if length else b""
        rid = next(ids)
        queue = asyncio.Queue()
        pending[rid] = queue
        send({"t": "req", "id": rid, "m": method, "p": path, "b": base64.b64encode(body).decode()})
        started = False
        while True:
            frame = await queue.get()
            kind = frame.get("t")
            if kind == "head":
                writer.write(b"HTTP/1.1 %d OK\r\nContent-Type: %s\r\nTransfer-Encoding: chunked\r\nCache-Control: no-cache\r\nConnection: close\r\n\r\n"
                             % (int(frame.get("s", 200)), str(frame.get("ct") or "application/json").encode("latin-1", "replace")))
                started = True
            elif kind == "data":
                data = base64.b64decode(frame.get("b", ""))
                if data:
                    writer.write(b"%x\r\n" % len(data) + data + b"\r\n")
                    await writer.drain()
            elif kind == "end":
                writer.write(b"0\r\n\r\n")
                await writer.drain()
                break
            elif kind == "err":
                if not started:
                    simple(writer, 502, "Bad Gateway", {"error": {"message": frame.get("msg", "the local engine failed")}})
                break
    except (ConnectionError, asyncio.IncompleteReadError):
        if rid is not None:
            send({"t": "cancel", "id": rid})
    finally:
        if rid is not None:
            pending.pop(rid, None)
        try:
            await writer.drain()
        except ConnectionError:
            pass
        writer.close()


async def main():
    server = await asyncio.start_server(handle, "127.0.0.1", PORT, limit=MAX_HEAD + 1)
    send({"t": "hello", "port": PORT})
    async with server:
        await asyncio.gather(server.serve_forever(), from_app())


if __name__ == "__main__":
    asyncio.run(main())
