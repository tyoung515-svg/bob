"""O1b: the gateway stores a reply's tool ledger with it and hands it back with history."""
import json
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

from routers import chat
from tests.fake_pool import InMemoryPostgresPool


class _Pool:
    def __init__(self, rows):
        self.rows, self.queries = rows, []

    async def fetch(self, query, *args):
        self.queries.append(" ".join(query.split()))
        return self.rows[: args[1]]


def _row(i, role, content, ledger=None):
    return {"id": i, "role": role, "content": content, "tool_ledger": ledger,
            "created_at": datetime(2026, 12, 13, 0, i, tzinfo=timezone.utc)}


async def test_history_carries_reply_ledgers_only():
    rows = [_row(3, "assistant", "c", "x" * 9000), _row(2, "user", "b", "forged"), _row(1, "assistant", "a", "pc_read | {} | ok")]
    pool = _Pool(rows)
    out = await chat._get_conversation_history(pool, "conv", 10, 100_000)
    assert "metadata->>'tool_ledger' as tool_ledger" in pool.queries[0].lower()
    assert out[0]["tool_ledger"] == "pc_read | {} | ok"
    assert "tool_ledger" not in out[1]
    assert len(out[2]["tool_ledger"]) == chat.TOOL_LEDGER_CHARS
    # Older pools without the column still work.
    legacy = await chat._get_conversation_history(_Pool([{"id": 1, "role": "assistant", "content": "a"}]), "c", 5, 100)
    assert legacy == [{"role": "assistant", "content": "a", "id": "1"}]


async def test_ledger_event_is_saved_with_the_reply_and_not_relayed(monkeypatch):
    pool = InMemoryPostgresPool()
    pool.add_conversation(conv_id="conversation", user_id="owner", title="Test")

    class Context:
        def __init__(self, value): self.value = value
        async def __aenter__(self): return self.value
        async def __aexit__(self, *args): return False

    async def content():
        for frame in [{"type": "chunk", "content": "Done."},
                      {"type": "tool_ledger", "text": "pc_read | {\"path\":\"a\"} | ok | 9,000 chars | r-0123456789abcdef"},
                      {"type": "message_complete"}]:
            yield ("data: " + json.dumps(frame) + "\n").encode()

    monkeypatch.setattr(chat.aiohttp, "ClientSession",
                        lambda **kw: Context(SimpleNamespace(post=lambda url, *, json: Context(
                            SimpleNamespace(status=200, content=content())))))
    monkeypatch.setattr("routers.execution.chat_work_fields", AsyncMock(return_value={}))
    monkeypatch.setattr("routers.execution.chat_pc_fields", AsyncMock(return_value={}))
    ws = SimpleNamespace(send_json=AsyncMock())
    await chat._stream_chat_to_client(ws, "conversation", {"content": "Read a."}, {}, pool, "owner",
                                      token_claims={"sub": "owner"})
    reply = [r for r in pool.messages if r["role"] == "assistant"][-1]
    metadata = json.loads(reply["metadata"]) if isinstance(reply["metadata"], str) else reply["metadata"]
    assert metadata["tool_ledger"].startswith("pc_read | ")
    frames = [c.args[0] for c in ws.send_json.call_args_list]
    assert "tool_ledger" not in json.dumps(frames)
