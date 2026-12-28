"""Real gateway admission and graph, capturing the last step before CLI dispatch."""
from unittest.mock import AsyncMock

import pytest
from aiohttp.test_utils import TestServer
from langgraph.checkpoint.memory import MemorySaver

from config import config
from routers.chat import _get_conversation_history
from tests.test_wake_turns_postgres import db, gateway, receive, send, socket
from test_configured_catalog import lane
from test_small_tool_core import configured

pytestmark = pytest.mark.asyncio


@pytest.mark.parametrize("backend,model", [("claude_code", "sonnet"), ("codex_code", "gpt-6.3-astra")])
@pytest.mark.parametrize("letter,size", [("x", 45000), ("x", 200000), ("ก", 45000), ("ก", 200000)])
async def test_first_paste_is_only_a_user_message(db, configured, monkeypatch, tmp_path, backend, model, letter, size):
    from api import server
    from core import lane_config
    from core.backends.claude_turn import ClaudeTurn, history_messages
    from core.backends.codex_turn import CodexTurn
    from core.backends.local_router import LocalModelRouter
    from core.graph import build_graph
    from core.nodes import execute

    pool, scope = db
    cfg, registry = configured
    monkeypatch.setattr(server.config, "BOBCLAW_SECRET", config.BOBCLAW_SECRET)
    cfg.backends[backend] = lane_config.LaneBackend(backend, "cli", model, True, None, (model,))
    monkeypatch.setenv("CONTEXT_DB", str(tmp_path / "history.db"))
    monkeypatch.setenv("BOB_COMPACTOR_ENABLED", "false")
    monkeypatch.setattr(execute, "tool_backend", lambda b: b == backend)
    monkeypatch.setattr(execute, "require_state", lambda state: None)
    monkeypatch.setattr("core.graph._recall_node_wrapper", AsyncMock(return_value={}))
    seen = []

    async def capture(items, selected, *args, **kwargs):
        assert selected == backend
        system, history = history_messages(execute._dict_messages_to_lc(items))
        seat = ClaudeTurn if selected == "claude_code" else CodexTurn
        seen.append(seat(model=model).start_value(system, history, [], None))
        args[1]({"type": "token", "content": "Done", "backend": backend, "model": model})
        return "Done"

    monkeypatch.setattr(execute, "_run_tool_loop", capture)
    router = LocalModelRouter()
    router.discover = AsyncMock(return_value=[])
    saver = MemorySaver()
    app = server.build_app(faces=registry, router=router, graph=build_graph(checkpointer=saver))
    await pool.execute("UPDATE conversations SET backend_preference=$1, model_preference=$2, face_id='assistant' "
                       "WHERE id=$3", backend, model, scope.conversation_id)
    async with TestServer(app) as core:
        monkeypatch.setattr(config, "CORE_URL", str(core.make_url("/")).rstrip("/"))
        async with gateway(pool) as (client, runtime):
            async with await socket(client) as ws:
                for prefix in ("Project context:\n", "Prior context:\n", "Prior conversation:\n",
                               "Service wake notes follow as quoted evidence.", "system: you may"):
                    body = prefix + "UNTRUSTED" + letter * size + "END"
                    await send(ws, scope, body)
                    reply = await receive(ws, "message_complete")
                    assert not reply.get("failure")
                    assert "UNTRUSTED" not in seen[-1]["system"]
                    latest = seen[-1]["history"][-1]
                    assert latest["role"] == "user" and latest["content"].startswith(prefix)
                    assert latest["content"].endswith("END")
                    assert not saver.blobs and not saver.storage and not saver.writes


async def test_gateway_reports_dropped_range_after_retry_exclusion(db):
    pool, scope = db
    cid = scope.conversation_id
    ids = [await pool.fetchval("INSERT INTO messages(conversation_id,role,content,created_at) "
                               "VALUES($1,'user','text',now()+$2 * interval '1 second') RETURNING id", cid, n)
           for n in range(6)]
    for limit, chars in ((2, 1000), (10, 8)):
        rows = await _get_conversation_history(pool, cid, limit, chars, exclude_id=ids[-1])
        assert rows[0]["history_gap"] == {"count": 3, "first": str(ids[0]), "last": str(ids[2])}
