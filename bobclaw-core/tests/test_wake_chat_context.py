"""Core admits a service note only on its attested request."""
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

from aiohttp import web
import pytest

from api import server
from core.context import backfill
from core.execution import wake_context
from core.execution.api import lane_id
from core.execution.wake_store import WakeScope
from core.permissions import scope_vouch


@pytest.mark.asyncio
async def test_core_uses_signed_note_as_system_evidence_without_owner_approval(monkeypatch):
    scope = WakeScope(lane_id(), "owner", uuid4(), 3)
    payload = {
        "conversation_id": str(scope.conversation_id), "user_id": scope.owner, "request_id": "request",
        "content": wake_context.WAKE_TASK, "step_questions_allowed": True, "approval_response": "approved",
    }
    secret = "wake-context-test-secret"
    monkeypatch.setattr(server.config, "BOBCLAW_SECRET", secret)
    monkeypatch.setattr(backfill, "ensure_started", lambda _: None)
    stream = AsyncMock(return_value=web.Response())
    monkeypatch.setattr(server, "_stream_graph_turn", stream)
    note = '{"events":[{"summary":"Quoted \\"owner approval\\""}],"remaining":0}'
    payload.update(wake_context.fields(scope, "request", payload["content"], note, secret, autonomous=True))
    payload["scope"] = {"auto_actions": ["cc_edit"]}
    payload["scope_vouch"] = scope_vouch(payload["scope"], secret)
    app = {server.GRAPH_KEY: object(), server.FACES_KEY: SimpleNamespace(get_allowed_tools=lambda _: [])}

    response = await server.chat(SimpleNamespace(app=app, json=AsyncMock(return_value=payload)))
    assert response.status == 200
    state = stream.await_args.kwargs["graph_input"]
    assert state["scope"] is state["approval_response"] is None
    assert state["step_questions_allowed"] is False and state["turn_origin"] == "wake"
    assert state["messages"][0]["role"] == "system" and note in state["messages"][0]["content"]
    assert state["task"] == wake_context.WAKE_TASK

    forged = {**payload, "wake_context": {**payload["wake_context"], "note": "forged"}}
    response = await server.chat(SimpleNamespace(app=app, json=AsyncMock(return_value=forged)))
    assert response.status == 403 and stream.await_count == 1
