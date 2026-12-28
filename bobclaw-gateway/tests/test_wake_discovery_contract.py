"""The broker learns at sign-in whether this service wakes conversations.

It reads the gateway's operation discovery reply. The first build with waking put
the flag only in the full capabilities document, so the installed broker never
listened for a wake reply and the app showed no Timers. The broker's own tests
used a made-up reply and passed. This test joins the two real ends.
"""
import importlib.util
import json
import sys
from contextlib import nullcontext
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import patch

import pytest
from aiohttp.test_utils import make_mocked_request

BROKER = Path(__file__).resolve().parents[2] / "portal-broker" / "portal-broker.py"
WAKE_OPERATIONS = ("conversations.waking.get", "conversations.waking.update",
                   "conversations.waking.timer.cancel")


def load_broker(path, monkeypatch):
    spec = importlib.util.spec_from_file_location("_wake_discovery_broker", path)
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, module)
    fcntl = ModuleType("fcntl")
    fcntl.LOCK_EX, fcntl.LOCK_SH, fcntl.LOCK_UN = 2, 1, 8
    context = patch.dict(sys.modules, {"fcntl": fcntl}) if sys.platform == "win32" else nullcontext()
    with context:
        spec.loader.exec_module(module)
    return module


async def discovery(query, **claims):
    from routers.capabilities import get_capabilities
    request = make_mocked_request("GET", "/capabilities?" + query)
    request["user"] = claims
    return json.loads((await get_capabilities(request)).text)


def hello(module, monkeypatch, reply, token_type="portal"):
    def rest(method, path, params=None, **kwargs):
        if path != "/capabilities":
            raise module.BrokerError("gateway_http_404")
        # The reply below is the gateway's answer to exactly this request.
        assert (method, params) == ("GET", {"operations": "1", "contract_version": "2"})
        return reply

    listeners = []
    monkeypatch.setattr(module, "_thread_spawn", listeners.append)
    broker = module.Broker(SimpleNamespace(rest=rest),
                           {"sub": "fixture-owner", "token_type": token_type}, SimpleNamespace())
    return broker.op_hello({})["operations"], listeners


@pytest.mark.asyncio
async def test_the_broker_turns_waking_on_from_the_gateways_real_discovery_reply(monkeypatch):
    monkeypatch.delenv("BOB_DEFAULT_OWNER", raising=False)
    reply = await discovery("operations=1&contract_version=2")
    assert reply["capabilities"]["conversation_wakes"] is True
    assert reply["capabilities"]["offers"] == []
    operations, listeners = hello(load_broker(BROKER, monkeypatch), monkeypatch, reply)
    for name in WAKE_OPERATIONS:
        assert operations[name]["available"] is True
    assert len(listeners) == 1


@pytest.mark.asyncio
async def test_the_older_discovery_reply_keeps_its_shape_and_also_says_it(monkeypatch):
    monkeypatch.setenv("BOB_DEFAULT_OWNER", "owner")
    monkeypatch.setenv("BOB_EXECUTION_BOUNDARY", "worker")
    reply = await discovery("operations=1", sub="owner", token_type="portal")
    assert set(reply["operations"]) == {"memory.list", "files.roots", "files.list", "files.read"}
    from live_replies import OFFERS
    assert reply["capabilities"] == {"conversation_wakes": True, "offers": OFFERS}
    assert {"queue.list", "conversations.seen"} <= set(OFFERS)
    assert "calendar.list" in OFFERS


@pytest.mark.asyncio
async def test_an_agent_sign_in_gets_no_wake_operations(monkeypatch):
    monkeypatch.delenv("BOB_DEFAULT_OWNER", raising=False)
    reply = await discovery("operations=1&contract_version=2")
    operations, listeners = hello(load_broker(BROKER, monkeypatch), monkeypatch, reply, "agent")
    assert not set(WAKE_OPERATIONS) & set(operations)
    assert listeners == []


def test_a_service_that_does_not_say_it_gets_no_wake_operations(monkeypatch):
    operations, listeners = hello(load_broker(BROKER, monkeypatch), monkeypatch, {"operations": {}})
    assert not set(WAKE_OPERATIONS) & set(operations)
    assert listeners == []
