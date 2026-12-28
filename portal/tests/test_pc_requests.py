"""Offline JSON-line transport exercised while the fake gateway is busy."""
import importlib.util
import io
import json
import queue
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

spec = importlib.util.spec_from_file_location("pc", Path(__file__).parents[1]/"portal-broker.py")
pc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pc)


def test_stop_overtakes_approval(tmp_path, monkeypatch):
    monkeypatch.setenv("BOB_PORTAL_STATE_DIR", str(tmp_path))
    started = threading.Event()
    stopped = threading.Event()
    decisions = []
    def rest(method, path, **kwargs):
        if path == "/capabilities":
            return {"operations": {"builder.approve": {"contract_versions": [2]}}}
        assert path == "/api/builder/approve"
        decisions.append(kwargs["body"]["decision"])
        if len(decisions) == 1:
            started.set()
            time.sleep(20)
            assert stopped.is_set()
        return {"state": "stopped"}

    class Socket:
        def send_json(self, data):
            assert data["type"] == "stop_generation"
            stopped.set()
        def recv(self):
            return "text", b'{"type":"generation_stopped"}', None
        def close(self):
            pass

    output, requests = queue.Queue(), queue.Queue()
    sink = pc.JsonLineSink(SimpleNamespace(write=output.put, flush=lambda: None))
    fake = SimpleNamespace(rest=rest, ws_connect=lambda *a, **kw: Socket())
    broker = pc.Broker(fake, {"sub": "fixture", "token_type": "portal"}, sink)
    broker._owner_transport = fake
    broker._owner_session = {"active": True, "expires_at": time.time()+60}
    reader = threading.Thread(target=pc.serve, args=(broker, sink, SimpleNamespace(readline=lambda n: requests.get())), daemon=True)
    reader.start()
    def send(i, op, **args):
        requests.put(json.dumps(dict(id=i, op=op, args=args)).encode()+b"\n")
    send(1,"builder.approve",approval_id="card",request_key="a",decision="allow_once")
    assert started.wait(1)
    send(2,"builder.approve",approval_id="card",request_key="b",decision="deny")
    now = time.monotonic()
    send(3,"chat.stop",conversation_id="chat",request_id="r")
    send(4,"ping")
    fast = {row["id"]: row["value"] for row in (json.loads(output.get(timeout=.5)) for _ in range(2))}
    elapsed = time.monotonic()-now
    print(f"Stop and ping in {elapsed:.4f}s")
    assert elapsed < .5 and fast[3]["stopped"] and fast[4]["ts"]
    assert decisions == ["allow_once"]
    assert [json.loads(output.get(timeout=22))["id"] for _ in range(2)] == [1,2]
    assert decisions == ["allow_once","deny"]
    requests.put(b"")
    reader.join(1)
    assert not reader.is_alive()
    sink.event("late", {})
    assert output.empty()


def test_chat_order_and_limits():
    calls = []
    def handle(frame):
        if frame["id"] == 1:
            time.sleep(.02)
        calls.append(frame["id"])
        return pc.HandlerResult({})
    frames = [dict(id=i, op="chat.send", args={"conversation_id":"same"}) for i in (1,2)]
    pc.serve(SimpleNamespace(handle=handle), pc.JsonLineSink(io.BytesIO()),
             io.BytesIO(b"".join(json.dumps(f).encode()+b"\n" for f in frames)))
    assert calls == [1,2]
    broker = SimpleNamespace(identity={}, _start=lambda job: None)
    args = dict(content="ก"*349525+"a", conversation_id="chat")
    assert pc.Broker.op_chat_send(broker,args).value["accepted"]
    with pytest.raises(pc.BrokerError):
        pc.Broker.op_chat_send(broker,dict(args,content=args["content"]+"a"))
    assert pc.MAX_REQUEST_BYTES == 4194304
    assert pc.read_request_line(io.BytesIO(b"x"*8+b"\n"), 8) == b"x"*8+b"\n"
    with pytest.raises(pc._Oversize):
        pc.read_request_line(io.BytesIO(b"x"*9), 8)
    with pytest.raises(pc.BrokerError):
        pc._text_arg({"answer":"x"*131073}, "answer")


def test_close_during_approval():
    started, finish, released = threading.Event(), threading.Event(), threading.Event()
    def handle(frame):
        started.set()
        assert finish.wait(2)
        return pc.HandlerResult({}, released.set)
    def frames():
        yield b'{"id":1,"op":"builder.approve","args":{"approval_id":"a"}}\n'
        assert started.wait(1)
        yield b""
    lines = frames()
    output = io.BytesIO()
    sink = pc.JsonLineSink(output)
    pc.serve(SimpleNamespace(handle=handle), sink, SimpleNamespace(readline=lambda n: next(lines)))
    output.close()
    finish.set()
    assert released.wait(1)
