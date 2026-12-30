from __future__ import annotations

import logging
import uuid
from dataclasses import replace
from typing import TYPE_CHECKING

from core.memory.exceptions import L0AppendFailed

if TYPE_CHECKING:
    from core.graph import AgentState
    from core.memory import FactStore
    from core.memory.models import Fact
    from core.memory.retriever import MemoryRetriever

log = logging.getLogger(__name__)


async def recall_node(
    state: AgentState,
    retriever: MemoryRetriever,
    fact_store: FactStore,
    *,
    enabled: bool,
    top_k: int = 5,
    include_t0: bool = False,
) -> dict:
    if not enabled:
        return {"recalled_facts": []}

    query_text = _last_user_message(state)
    if not query_text:
        return {"recalled_facts": []}

    chunks = await retriever.search(query_text, top_k=top_k)

    facts: list[Fact] = []
    for chunk in chunks:
        if chunk.source_fact_id:
            fact = await fact_store.get(chunk.source_fact_id)
            facts.append(fact)

    result = {"recalled_facts": facts}
    if include_t0:
        result["recalled_chunks"] = [
            chunk for chunk in chunks if not chunk.source_fact_id
        ]
    return result


async def place_notes(result: dict, state: AgentState, event_log) -> dict:
    """Every note names the chat and the project it comes from, so nobody takes it for words of this chat.

    A Builder chat gets no words from chats of another project. What the owner asked Bob to remember comes everywhere.
    """
    from core.execution import chat_records

    chunks, facts = result.get("recalled_chunks") or [], result.get("recalled_facts") or []
    if not (chunks or facts) or chat_records.POOL is None:
        return result
    here = str(state.get("conversation_id") or "")

    async def chat_of(event_id):
        try:
            return str((await event_log.get(event_id)).body.get("conversation_id") or "") if event_id else ""
        except L0AppendFailed:
            return ""

    chunk_chats = [await chat_of((c.source_path or "").removeprefix("event://") if (c.source_path or "").startswith("event://") else "") for c in chunks]
    fact_chats = [await chat_of(f.source_event_id) for f in facts]
    ids = []
    for value in {here, *chunk_chats, *fact_chats}:
        try:
            ids.append(uuid.UUID(value))
        except ValueError:
            continue
    rows = {str(row["id"]): row for row in await chat_records.POOL.fetch(
        """SELECT c.id,c.title,c.project_id,p.name FROM conversations c LEFT JOIN projects p ON p.id=c.project_id
           WHERE c.user_id=$1 AND c.id=ANY($2::uuid[])""", state.get("user_id"), ids, timeout=5)}
    project = rows[here]["project_id"] if here in rows else None

    def where(chat):
        if chat and chat == here:
            return "earlier in this chat"
        if chat not in rows:
            return "from an earlier chat"
        name = rows[chat]["name"]
        return f'from another chat, "{(rows[chat]["title"] or "Untitled")[:80]}"' + (f', project "{name[:80]}"' if name else "")

    foreign = lambda chat: state.get("face_id") == "builder" and (chat not in rows or rows[chat]["project_id"] not in (None, project))
    named = {**result, "recalled_facts": [
        replace(f, body={**f.body, "text": f"(Saved note, {where(chat)}) {f.body.get('text', '')}"}) for f, chat in zip(facts, fact_chats)]}
    if "recalled_chunks" in result:
        named["recalled_chunks"] = [replace(c, content=f"({where(chat)[0].upper()}{where(chat)[1:]}) {c.content}")
                                    for c, chat in zip(chunks, chunk_chats) if not foreign(chat)]
    return named


def _last_user_message(state: AgentState) -> str | None:
    messages = state.get("messages", [])
    for msg in reversed(messages):
        if isinstance(msg, dict):
            if msg.get("role") == "user":
                return msg.get("content", "") or ""
        elif hasattr(msg, "role") and msg.role == "user":
            return getattr(msg, "content", "") or ""
    return None
