import io
import json
import queue
import threading
from types import SimpleNamespace
from urllib.error import HTTPError

import pytest

from test_catalog_degrade import make
from test_queued_chat_broker import CID, broker_module, chat, load_broker  # noqa: F401


GET = "conversations.waking.get"
UPDATE = "conversations.waking.update"
CANCEL = "conversations.waking.timer.cancel"
BASE = "http://127.0.0.1:1"
URL = f"{BASE}/conversations/{CID}/waking"
TIMER = "22222222-2222-2222-2222-222222222222"
FOREIGN = "33333333-3333-3333-3333-333333333333"
UNKNOWN = "44444444-4444-4444-4444-444444444444"


def call(broker, op, **args):
    return broker.handle({"id": 1, "op": op, "args": args}).value


@pytest.fixture
def routes(broker_module, monkeypatch):
    broker = make(broker_module, {})
    broker.identity["token_type"] = "portal"
    broker.transport = broker_module.LiveTransport(BASE, "fixture-token")
    started, requests = [], []
    monkeypatch.setattr(broker_module, "_thread_spawn", started.append)
    status = {"waking": "on", "revision": 7, "timers": []}

    class Gateway:
        wakes = True
        failure = None

        def open(self, request, **kwargs):
            method, url = request.get_method(), request.full_url
            body = json.loads(request.data) if request.data else None
            requests.append((method, url, body))
            assert request.get_header("Authorization") == "Bearer fixture-token"
            if url.startswith(BASE + "/capabilities?"):
                return io.BytesIO(json.dumps({"capabilities": {"conversation_wakes": self.wakes}}).encode())
            if self.failure:
                status_code, code = self.failure
                payload = json.dumps({"error": {"code": code, "detail": "The gateway refused the change."}}).encode()
                raise HTTPError(url, status_code, "Refused", {}, io.BytesIO(payload))
            return io.BytesIO(json.dumps({"state": "cancelled"} if method == "DELETE" else status).encode())

    gateway = Gateway()
    monkeypatch.setattr(broker_module.urllib.request, "build_opener", lambda *args: gateway)
    yield broker, gateway, started, requests, status
    broker.shutdown()


def test_waking_capability_and_exact_gateway_routes(routes):
    broker, _, started, requests, status = routes
    for _ in range(2):
        operations = call(broker, "hello")["operations"]
        for op in (GET, UPDATE, CANCEL):
            assert operations[op] == {"version": 1, "implemented": True, "available": True, "contract_versions": [1]}
    assert len(started) == 1
    assert call(broker, GET, id=CID) == status
    assert call(broker, UPDATE, id=CID, waking="off", expected_revision=7) == status
    assert call(broker, UPDATE, id=CID, waking="on") == status
    assert call(broker, CANCEL, id=CID, timer_id=TIMER) == {"state": "cancelled"}
    assert requests[2:] == [
        ("GET", URL, None),
        ("POST", URL, {"waking": "off", "expected_revision": 7}),
        ("POST", URL, {"waking": "on"}),
        ("DELETE", f"{URL}/timers/{TIMER}", None),
    ]


@pytest.mark.parametrize("token_type,wakes", [("portal", False), ("agent", True)])
def test_waking_requires_capability_and_portal_identity(routes, broker_module, token_type, wakes):
    broker, gateway, started, requests, _ = routes
    broker.identity["token_type"] = token_type
    gateway.wakes = wakes
    assert not {GET, UPDATE, CANCEL}.intersection(call(broker, "hello")["operations"])
    assert not started
    with pytest.raises(broker_module.BrokerError, match="unavailable"):
        call(broker, GET, id=CID)
    assert len(requests) == 1


def test_waking_validation_and_revision_conflict(routes, broker_module):
    broker, gateway, _, requests, _ = routes
    call(broker, "hello")
    for op, args in [
        (GET, {"id": "../another-conversation"}),
        (UPDATE, {"id": CID, "waking": "paused"}),
        (UPDATE, {"id": CID, "waking": "on", "expected_revision": True}),
        (UPDATE, {"id": CID, "waking": "on", "expected_revision": None}),
        (CANCEL, {"id": CID, "timer_id": "a/b"}),
    ]:
        with pytest.raises(broker_module.BrokerError) as refused:
            call(broker, op, **args)
        assert refused.value.code == "invalid_args"
    assert len(requests) == 1
    gateway.failure = (409, "waking_changed")
    with pytest.raises(broker_module.BrokerError) as conflict:
        call(broker, UPDATE, id=CID, waking="off", expected_revision=7)
    assert conflict.value.code == "gateway_http_409"
    assert requests[-1] == ("POST", URL, {"waking": "off", "expected_revision": 7})


def frame(kind, **fields):
    return {"type": kind, "conversation_id": CID, "request_id": "scheduled-1", "turn_origin": "wake", **fields}


def test_idle_listener_reconnect_filters_owner_and_stops_wake(broker_module, monkeypatch):
    broker = make(broker_module, {
        "/capabilities": {"capabilities": {"conversation_wakes": True}},
        f"/conversations/{CID}": {"id": CID, "user_id": "dad"},
        f"/conversations/{FOREIGN}": {"id": FOREIGN, "user_id": "someone-else"},
        f"/conversations/{UNKNOWN}": "gateway_http_404",
    })
    broker.identity["token_type"] = "portal"
    received, threads, connected, sent = [], [], [], []
    first_saved, second_live, stopped = (threading.Event() for _ in range(3))

    def event(name, data):
        received.append((name, data))
        if data.get("message_id") == "saved-1":
            first_saved.set()
        if data.get("content") == "Reconnected":
            second_live.set()
        if data.get("type") == "stopped":
            stopped.set()

    class Socket:
        def __init__(self, *messages):
            self.messages = queue.Queue()
            for message in messages:
                self.messages.put(message)

        def recv(self):
            message = self.messages.get(timeout=5)
            return ("close", b"", 1000) if message is None else ("text", json.dumps(message).encode(), None)

        def send_json(self, message):
            sent.append(message)
            self.messages.put({"type": "generation_stopped", "code": "stopped"})

        def close(self):
            self.messages.put(None)

    first = Socket(
        frame("chunk", conversation_id=FOREIGN, content="foreign owner"),
        frame("chunk", conversation_id=UNKNOWN, content="not visible"),
        frame("chunk", user_id="someone-else", content="foreign tag"),
        frame("question", question="not a wake frame"),
        frame("approval_request", action="not a wake frame"),
        frame("chunk", turn_origin="owner_fold", content="other socket's send"),
        frame("tool_activity", tool="wake_timer_list", phase="start"),
        frame("model_observation", model="test"),
        frame("model_usage", output_tokens=3),
        frame("chunk", content="Background reply"),
        frame("message_complete", message_id="saved-1", wake_references=[{"kind": "timer"}]),
        None,
    )
    second = Socket(frame("chunk", request_id="scheduled-2", content="Reconnected"))
    sockets = iter((first, second))

    def connect(path, **kwargs):
        connected.append(path)
        return next(sockets)

    def spawn(target):
        thread = threading.Thread(target=target, daemon=True)
        threads.append(thread)
        thread.start()

    broker.sink = SimpleNamespace(event=event)
    monkeypatch.setattr(broker_module, "_thread_spawn", spawn)
    monkeypatch.setattr(broker.transport, "ws_connect", connect, raising=False)
    try:
        call(broker, "hello")
        assert first_saved.wait(3)
        assert second_live.wait(3)
        call(broker, "hello")
        assert len(threads) == 1
        assert connected == ["/ws/chat", "/ws/chat"]
        assert call(broker, "chat.stop", conversation_id=CID) == {"stopped": True, "code": "stop_requested"}
        assert stopped.wait(3)
        assert sent == [{"type": "stop_generation", "conversation_id": CID}]
        frames = [data for name, data in received if name == "wake_turn"]
        assert [data["type"] for data in frames] == [
            "tool_activity", "model_observation", "model_usage", "chunk", "message_complete", "chunk", "stopped",
        ]
        assert all(data["conversation_id"] == CID and data["turn_origin"] == "wake" for data in frames)
        assert frames[4]["wake_references"] == [{"kind": "timer"}]
        assert frames[-1]["request_id"] == "scheduled-2"
        assert [data["connected"] for name, data in received if name == "wake_listener"] == [True, False, True]
    finally:
        broker.shutdown()
        for thread in threads:
            thread.join(2)
            assert not thread.is_alive()


def test_sending_socket_ignores_broadcast_wake_and_other_owner_turns(chat):
    _, sent, events = chat([
        (1, {"type": "queued"}),
        (1, frame("chunk", content="Autonomous text")),
        (1, frame("message_complete", message_id="autonomous")),
        (1, frame("error", turn_origin="owner_fold", request_id="other-request", code="turn_scope_changed")),
        (1, {"type": "chunk", "content": "My answer"}),
        (1, {"type": "message_complete", "message_id": "my-answer"}),
    ])
    assert len(sent) == 1
    assert [name for name, _ in events] == ["pins", "queued", "chunk", "complete"]
    assert events[-2][1]["content"] == "My answer"
    assert events[-1][1]["message_id"] == "my-answer"
