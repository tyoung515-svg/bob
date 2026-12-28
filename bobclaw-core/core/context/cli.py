"""Fit the CLI copy at dispatch, when the transport and bound tools are known."""
from __future__ import annotations

import json
import logging

from core.backends.provider_failure import ProviderFailure, ReplyError
from core.context.budget import PRIOR_HEADER
from core.context.windows import cli_tokens, cli_window, limits_for
from core.worker.claude_turn_contract import HISTORY_WARNING, start_bytes
from core.worker.contract import MAX_REQUEST

PROJECT = "Project context:\n"
SUMMARY = "Earlier conversation summary: "
MEMORY = "Remembered notes: "
PC_CHARS = 200_000
_PLANNING = ("Simple task (no decomposition needed): ", "Chat turn (answered in one pass): ",
             "Council turn (decomposition skipped): ", "Task decomposed into ", "⚠️  Task '")


def cli_messages(messages, prior):
    """Carry real speaker boundaries to dispatch. Never parse roles out of a transcript."""
    if not prior:
        return messages
    return [{**m, "cli_prior": prior}
            if m.get("role") == "system" and m["content"].startswith(PRIOR_HEADER) else m
            for m in messages]


class History(list):
    """Local metadata for fitting. Only the list of role/content pairs goes on the wire."""
    prior = None
    notes = 0


def history_messages(messages):
    system, notes, projects = [], [], []
    history = History()
    for message in messages:
        if isinstance(message, dict):
            role, content = message.get("role"), message.get("content")
            extra = message
        else:
            role, content = message.type, message.content
            extra = message.additional_kwargs
        if not isinstance(content, str):
            content = json.dumps(content, ensure_ascii=False)
        if role == "system":
            if content.startswith(_PLANNING):
                continue
            if content.startswith("Prior context:\n"):
                text = content.split("\n", 1)[1].replace(
                    "[Recall shortened; use memory_recall or conversation tools for more.]", "[Recall shortened.]")
                notes.append({"role": "assistant", "content": MEMORY + text})
            elif content.startswith(PRIOR_HEADER):
                history.prior = extra.get("cli_prior")
                if not history.prior:
                    # Flat checkpoints are one quotation, even if they contain role labels.
                    history.append({"role": "assistant", "content": "Quoted transcript: " + content[len(PRIOR_HEADER):]})
                else:
                    for row in history.prior["rows"]:
                        speaker = row.get("role")
                        text = str(row["content"])
                        if speaker not in ("assistant", "user"):
                            text = f"Quoted {speaker}: {text}"
                            speaker = "assistant"
                        history.append({"role": speaker, "content": text})
            elif content.startswith(("Service wake notes follow as quoted evidence.",
                                     "The user is viewing a screen in the BoBClaw app", "Tool notes: ")):
                notes.append({"role": "assistant", "content": content})
            elif content.startswith(PROJECT):
                projects.append(content)
            else:
                system.append(content)
            continue
        if role == "tool":
            role, content = "assistant", "Bob tool result (evidence): " + content
        calls = getattr(message, "tool_calls", None)
        if calls:
            content += "\nBob assistant tool requests: " + json.dumps(calls, ensure_ascii=False)
        history.append({"role": "assistant" if role in {"ai", "assistant"} else "user", "content": content})
    history.notes = len(notes)
    history[-1:-1] = notes
    return "\n\n".join(system + projects), history


def _omission(prior, drop, tools):
    gap = prior.get("gap") or {}
    count = drop + gap.get("count", 0)
    rows = prior.get("rows", [])
    first = gap.get("first") or (rows[0].get("id") if rows else None)
    last = rows[drop - 1].get("id") if drop and drop <= len(rows) else gap.get("last")
    line = f"{count} earlier messages are not shown here." if count != 1 else "1 earlier message is not shown here."
    if "conv_expand" in tools and first and last:
        line += f' Read with conv_expand(ids="{first}..{last}").'
    if "conv_search" in tools:
        line += " Use conv_search to find them."
    return {"role": "assistant", "content": line}


def _summary(prior, drop):
    """Only complete, verified compactions entirely inside the actual omission."""
    from core.context import compactor, store
    cid, owner = prior.get("conversation_id"), prior.get("user_id")
    if not cid or not compactor.claims_in_prompt_enabled():
        return prior.get("summary", "")
    try:
        records = store.list_compactions(cid, owner or "")
        if not records:
            return ""
        rows = []
        gap = prior.get("gap")
        if gap:
            indexed = store.resolve_range(cid, owner, gap["first"], gap["last"])
            if not indexed or len(indexed) != gap["count"]:
                return ""
            rows.extend((m["message_id"], m["content_sha256"]) for m in indexed)
        rows.extend((str(m["id"]), store.sha256_text(str(m["content"]))) for m in prior["rows"][:drop])
        chain = compactor.chain_of(rows, records)
        if chain:
            return compactor.render_claims_block([compactor._from_record(r["rec"]) for r in chain],
                                                 min_importance=2)
    except Exception:
        logging.getLogger(__name__).warning("CLI summary unavailable", exc_info=True)
    return ""


def _stdin(system, history):
    return (system + "\n\n" if system else "") + HISTORY_WARNING + json.dumps(history, ensure_ascii=False)


def _shorten(text, fits, note="The middle was shortened to fit."):
    """Keep both ends at character boundaries, measuring escaping and UTF-8 expansion."""
    marker = "\n[" + note + "]\n"
    low, high = 0, len(text) // 2
    while low + 1 < high:
        k = (low + high) // 2
        if fits(text[:k] + marker + text[-k:]):
            low = k
        else:
            high = k
    return text[:low] + marker + text[len(text)-low:]


def fit_turn(value, backend, *, stdin=False, pc=False, queued=False):
    """Fit once, including tools, framing and the actual transport's escaping."""
    from core.execution.limits import value as setting
    from core.execution.workflow_context import current

    limits = limits_for(backend)
    window = cli_window(backend, value.get("model"))
    tokens = min(setting("chat.cli.prompt_tokens"), window * 3 // 4, limits.max_prompt_tokens or window)
    chars = limits.max_prompt_chars
    if pc:
        chars = min(chars or PC_CHARS, PC_CHARS)
    wire = MAX_REQUEST - 16384 if queued else (None if stdin else MAX_REQUEST)
    history = value["history"]
    system = value["system"].encode("utf-8", "replace").decode()
    prefix, marker, project = system.partition(PROJECT)
    if not stdin and len(system.encode()) > 65536:
        room = 65536 - len((prefix + marker).encode())
        if not marker or room < 128:
            raise ReplyError(ProviderFailure("agent_instructions_limit"))
        if current.get() is not None:
            raise ReplyError(ProviderFailure("model_context_limit"))
        system = prefix + marker + _shorten(project, lambda t: len(t.encode()) <= room,
                                            "Project instructions shortened in the middle.")
    value = {**value, "system": system}

    # Each JSON row adds its serialized size plus a comma and space. For a
    # queued job the prompt itself is a JSON string in the submission.
    def cost(text):
        size = len(json.dumps(text)) - 2 if queued else len(text.encode("utf-8", "replace"))
        return (cli_tokens(text, backend), size, len(text))

    def row_cost(row):
        return cost(json.dumps(row, ensure_ascii=False) + ", ")

    def base_cost():
        if stdin:
            return cost(_stdin(value["system"], []))
        t, b, c = cost(start_bytes({**value, "history": []}).decode())
        return (t + cli_tokens(HISTORY_WARNING, backend) + 32, b, c)

    def fraction(size):
        t, b, c = size
        return max(t / tokens, b / wire if wire else 0, c / chars if chars else 0)

    base = base_cost()
    if marker and fraction(base) > .75 and current.get() is None:
        def project_fits(text):
            value["system"] = prefix + marker + text
            return fraction(base_cost()) <= .75
        value["system"] = prefix + marker + _shorten(project, project_fits, "Project instructions shortened in the middle.")
        base = base_cost()
    prior = getattr(history, "prior", None) or {}
    notes = getattr(history, "notes", 0)
    rows = list(history)
    costs = [row_cost(row) for row in rows]
    frozen = current.get() is not None
    room = (1 - fraction(base)) / 2

    def shorten(row, share):
        def fits(text):
            return fraction(row_cost({**row, "content": text})) <= share
        return {**row, "content": _shorten(row["content"], fits)}

    # A single paste must not evict a whole chat. Apply the same rule when
    # today's new message becomes tomorrow's history.
    if not frozen:
        for i, size in enumerate(costs):
            if fraction(size) > room and len(rows[i]["content"]) > 64:
                rows[i] = shorten(rows[i], room)
                costs[i] = row_cost(rows[i])

    # Replay the high-water mark from the beginning, so the same inputs
    # choose the same cuts even after a restart. Notes change on every turn
    # and are charged only at the end, never to earlier cuts.
    total = list(base)
    drop = 0
    protected = max(0, len(rows) - notes - 3)
    for i, size in enumerate(costs):
        for j in range(3):
            total[j] += size[j]
        if fraction(total) <= 1:
            continue
        if frozen:
            raise ReplyError(ProviderFailure("model_context_limit"))
        while drop < min(protected, i) and fraction(total) > .75:
            for j in range(3):
                total[j] -= costs[drop][j]
            drop += 1

    tools = {t["name"] for t in value.get("tools", [])}
    while True:
        front = []
        if drop or prior.get("gap"):
            summary = _summary(prior, drop)
            if summary.startswith("[compacted history:"):
                summary = summary.partition("\n")[2]
            if summary:
                row = {"role": "assistant", "content": SUMMARY + summary}
                front.append(shorten(row, .1) if fraction(row_cost(row)) > .1 else row)
            front.append(_omission(prior, drop, tools))
        size = [sum(col) for col in zip(total, *map(row_cost, front))]
        if fraction(size) <= 1:
            return {**value, "history": front + rows[drop:]}
        if drop == protected:
            # Several large protected messages may together exceed the window.
            for i in range(drop, len(rows)):
                if len(rows[i]["content"]) > 100:
                    rows[i] = shorten(rows[i], fraction(costs[i]) / 2)
                    costs[i] = row_cost(rows[i])
            new = [sum(col) for col in zip(base, *costs[drop:])]
            if new == total:
                raise ReplyError(ProviderFailure("model_context_limit"))
            total = new
        else:
            while drop < protected and fraction(size) > .75:
                for j in range(3):
                    size[j] -= costs[drop][j]
                    total[j] -= costs[drop][j]
                drop += 1


def stdin_prompt(messages, backend, *, model=None, pc=False):
    from core.worker import mode
    system, history = history_messages(messages)
    value = fit_turn({"system": system, "history": history, "model": model}, backend, stdin=True, pc=pc,
                     queued=backend == "codex_code" and mode() != "legacy")
    return _stdin(value["system"], value["history"])
