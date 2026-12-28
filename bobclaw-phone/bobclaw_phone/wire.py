"""One length-prefixed UTF-8 JSON value per message."""

import json
import os
import struct

import iroh

ALPN = b"bob/phone/1"
MAX_BYTES = 8 * 1024 * 1024


class TooLarge(Exception):
    pass


def load_key(folder):
    path = folder / "endpoint.key"
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        path.chmod(0o600)
        return iroh.SecretKey.from_bytes(path.read_bytes())
    key = iroh.SecretKey.generate()
    with os.fdopen(fd, "wb") as file:
        file.write(key.to_bytes())
    return key


async def read(stream):
    size = int.from_bytes(await stream.read_exact(4), "big")
    if size > MAX_BYTES:
        raise TooLarge
    return json.loads((await stream.read_exact(size)).decode("utf-8"))


async def write(stream, value):
    raw = json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()
    if len(raw) > MAX_BYTES:
        raise TooLarge
    await stream.write_all(struct.pack(">I", len(raw)) + raw)
