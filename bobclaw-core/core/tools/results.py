"""One budget for tool results entering model history (FB F1), and context hygiene (OPEN1 O1b).

Every tool caps its own output, but nothing capped what a turn carries: each
result stayed in history at full size and was resent on every later round.
This module gives all tools one per-result budget, spills what does not fit to
a lane file the model can page with ``result_read``, and lets the tool loop
replace old results (and large old tool-call arguments) with short stubs.

When stubs are written is chosen per provider class (``hygiene``): every
class stubs once its tool text no longer fits its window share; API providers
with known cache prices also stub when the input saved on the rounds still to
come pays for rewriting the cached prefix. Local models and DeepSeek stub only
for window fit. Stubs are deterministic (same content, same stub), so a replay
is byte-identical, and they are written in one batch so the prefix changes
rarely. At turn end a short ledger of the calls is handed to the gateway,
which stores it with the reply; the next turns see the last few ledgers in
their newest user message, or just before it on CLI turns.

Nothing is lost: a spilled or stubbed result stays readable by its handle for
``chat.result_handles.keep_seconds`` (7 days), from the conversation that made
it. Audit records and workflow receipts keep the raw result; only the copy
sent to the model is shortened.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

from langchain_core.tools import tool
from pydantic import BaseModel, ConfigDict, Field

logger = logging.getLogger(__name__)

HANDLE = re.compile(r"r-[0-9a-f]{16}")
# Reads that already page themselves. Only a file read may need a smaller preview.
SELF_PAGING = frozenset({"result_read", "fs_read"})
# Never stubbed: losing a tool schema invites malformed calls.
NEVER_STUB = frozenset({"bob_tool_definitions"})
# Stubbed to one line without a saved copy: running them again is the way back.
RERUN_STUB = frozenset({"skill_view", "ask_operator", "result_read"})
STUB_PREFIX = "[Earlier "
ARG_STUB = re.compile(r"\[[\d,]+ chars (?:saved as r-[0-9a-f]{16}; result_read shows it|cleared to save context)\]")
SWEEP_EVERY = 60.0
_SWEPT: dict[str, float] = {}


def _limit(name, backend=None):
    from core.execution.limits import SPECS, value
    from core.context.prices import provider_class
    if backend is not None and provider_class(backend) == "local":
        local = "chat.local." + name.split(".", 1)[1]
        if local in SPECS:
            return value(local)
    return value(name)


def never_stub() -> frozenset:
    """The exclude list; ``BOB_CONTEXT_NEVER_STUB`` (comma separated) adds names."""
    extra = {n.strip() for n in os.environ.get("BOB_CONTEXT_NEVER_STUB", "").split(",") if n.strip()}
    return NEVER_STUB | extra


def _root() -> Path:
    base = Path(os.environ.get("BOB_LANE_ROOT", "")) if os.environ.get("BOB_LANE_ROOT") else None
    for candidate in ([base / "cache" / "tool-results"] if base else []) + [
            Path(tempfile.gettempdir()) / "bob-tool-results"]:
        try:
            candidate.mkdir(parents=True, exist_ok=True)
            return candidate
        except OSError:
            continue
    raise OSError("no writable tool-result cache")


def _sweep(root: Path, *, force: bool = False):
    """Drop expired handles, then the oldest ones while the lane is over its byte cap."""
    now = time.time()
    key = str(root)
    if not force and now - _SWEPT.get(key, 0.0) < SWEEP_EVERY:
        return
    _SWEPT[key] = now
    cutoff = now - _limit("chat.result_handles.keep_seconds")
    kept = []
    for item in root.glob("r-*.txt"):
        meta = item.with_suffix(".meta")
        try:
            stat = item.stat()
            if stat.st_mtime < cutoff:
                item.unlink()
                meta.unlink(missing_ok=True)
                continue
            size = stat.st_size + (meta.stat().st_size if meta.exists() else 0)
            kept.append((stat.st_mtime, size, item, meta))
        except OSError:
            pass
    for meta in root.glob("r-*.meta"):
        try:
            if not meta.with_suffix(".txt").exists() and meta.stat().st_mtime < cutoff:
                meta.unlink()
        except OSError:
            pass
    total = sum(size for _, size, _, _ in kept)
    cap = _limit("chat.result_handles.lane_bytes")
    for _, size, item, meta in sorted(kept, key=lambda row: row[0]):
        if total <= cap:
            break
        try:
            item.unlink()
            meta.unlink(missing_ok=True)
            total -= size
        except OSError:
            pass


def _tag() -> tuple[str | None, str | None]:
    """The conversation and owner of the running turn (helpers inherit both)."""
    try:
        from core.tools.projects import _current_conversation_id, _current_user_id
        conversation, owner = _current_conversation_id.get(), _current_user_id.get()
    except Exception:
        return None, None
    return (str(conversation) if conversation else None), (str(owner) if owner else None)


def handle_for(content: str, conversation: str | None = None, owner: str | None = None) -> str:
    """Deterministic: the same content in the same conversation always gets the same handle."""
    digest = hashlib.sha256()
    digest.update(f"{owner or ''}\x00{conversation or ''}\x00".encode())
    digest.update(content.encode("utf-8", "surrogatepass"))
    return "r-" + digest.hexdigest()[:16]


def save(content: str) -> str:
    """Save *content* under a handle tagged to this turn's conversation. Raises OSError."""
    root = _root()
    _sweep(root)
    conversation, owner = _tag()
    handle = handle_for(content, conversation, owner)
    try:
        if conversation or owner:
            # Tag first: a copy must never exist without its owner tag.
            (root / f"{handle}.meta").write_text(json.dumps({"conversation": conversation, "owner": owner}),
                                                 encoding="utf-8")
        (root / f"{handle}.txt").write_text(content, encoding="utf-8", newline="")
    except UnicodeError as exc:
        raise OSError(f"result not saved: {exc}") from None
    return handle


def load_checked(handle: str) -> tuple[str | None, str | None]:
    """``(text, None)``, or ``(None, "missing"|"foreign")``."""
    if not HANDLE.fullmatch(handle or ""):
        return None, "missing"
    try:
        root = _root()
        path = root / f"{handle}.txt"
        if not path.exists():
            return None, "missing"
        meta_path = root / f"{handle}.meta"
        if meta_path.exists():
            try:
                meta = json.loads(meta_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                return None, "foreign"  # unreadable tag: refuse rather than guess
            conversation, owner = _tag()
            if not isinstance(meta, dict) or (meta.get("conversation") and meta["conversation"] != conversation) \
                    or (meta.get("owner") and meta["owner"] != owner):
                return None, "foreign"
        with path.open(encoding="utf-8", newline="") as fh:  # byte-identical, \r\n kept
            return fh.read(), None
    except (OSError, UnicodeDecodeError):
        return None, "missing"


def load(handle: str) -> str | None:
    return load_checked(handle)[0]


def _receipt(content: str) -> dict:
    if content.lstrip().startswith("{"):
        try:
            value = json.loads(content)
            if isinstance(value, dict):
                return value
        except (ValueError, RecursionError):
            pass
    return {}


def _fields(value):
    """Shell results may be direct, nested or inside a signed PC receipt."""
    result = value.get("result")
    if not isinstance(result, dict):
        return value
    payload = result.get("payload")
    if isinstance(payload, dict) and isinstance(payload.get("result"), dict):
        return payload["result"]
    return result


# Who asked, which step and how it was signed: in the stored record and the audit, no help to a model.
_RECORD_ONLY = frozenset({"request_id", "task_id", "conversation_id", "agent", "operation", "host_execution", "authorization"})


def _pc_answer(name: str, content: str) -> str:
    """What the PC said, without the signed envelope around it (about 1,000 characters per step)."""
    if not name.startswith("pc_"):
        return content
    value = _receipt(content)
    fields = _fields(value)
    if fields is value or fields is value.get("result"):
        return content  # No receipt: a refusal, a waiting card or an answer of Bob himself.
    short = {k: v for k, v in value.items() if k not in _RECORD_ONLY and k != "result" and v is not None}
    return json.dumps({**short, "result": {k: v for k, v in fields.items() if k not in _RECORD_ONLY}}, ensure_ascii=False)


def _command_text(content: str) -> tuple[str, int]:
    """Readable receipt and the boundary between streams. The handle retains the original."""
    value = _receipt(content)
    fields = _fields(value)
    streams = [f"{key}:\n{fields.pop(key)}" for key in ("stdout", "stderr")
               if isinstance(fields.get(key), str) and fields[key]]
    if not streams:
        return content, 0
    if fields is not value and fields is not value.get("result"):
        value = {k: value[k] for k in ("status", "ok", "error", "detail", "earlier_steps", "mode_now") if value.get(k) is not None}
        value.update(fields)
    header = json.dumps(value, ensure_ascii=False)
    text = "\n".join([header, *streams])
    return text, len(header) + 1 + len(streams[0]) if len(streams) == 2 else 0


_ANSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
_ERROR = re.compile(
    r"(?:^\s*(?:E  |Killed\b|npm ERR!|error\[E|e: |ข้อผิดพลาด:|[\w.]+(?:Error|Exception):)"
    r"|\bpanicked at\b|\bpanic:|\berror TS\d+|\b(?:ERROR|FATAL|FAILED)\b(?!::))"
)


def _detail(text):
    """Find a diagnostic even before a long teardown. Keep a little following context."""
    fallback = None
    for line in re.finditer(r"[^\r\n]+", text):
        raw = line[0]
        clean = _ANSI.sub("", raw)
        if clean.rstrip().endswith((" ... ok", " PASSED")):
            continue
        match = _ERROR.search(clean)
        if match:
            # Preserve original colour sequences and offsets in the output.
            start = line.start() + max(0, raw.find(match[0]) - 80)
            if match[0] == "FAILED":
                fallback = fallback or (start, min(len(text), start + 260))
                continue
            return start, min(len(text), start + (480 if clean.startswith("E  ") else 300))
    return fallback


def _preview(text, split, room, command):
    """Allocate a fifth to the head, then share the rest between the two stream ends."""
    if len(text) <= room:
        return text
    gap = "\n…\n"
    head = room // 5
    ends = [split, len(text)] if head < split else [len(text)]

    def tails(space):
        if len(ends) == 1:
            return [(len(text) - space, len(text))]
        stderr = min(len(text) - split, max(space // 2, space - (split - head)))
        return [(split - (space - stderr), split), (len(text) - stderr, len(text))]

    space = room - head - len(gap) * len(ends)
    spans = [(0, head), *tails(space)]
    if command:
        detail = _detail(text)
        if detail and not any(a <= detail[0] < b for a, b in spans):
            # Reserve only the missing part. Extend the nearest edge if
            # the diagnostic already overlaps a visible stream end.
            start, end = detail
            end = min([end] + [a for a, _ in spans if a > start])
            spans = [(0, head), (start, end), *tails(space - (end - start) - len(gap))]
    pieces = []
    end = 0
    for a, b in sorted(spans):
        if a > end:
            pieces.append(gap)
        if b > end:
            pieces.append(text[max(end, a):b])
            end = b
    return "".join(pieces)


def fit(name: str, content: str, *, can_page: bool, backend: str | None = None,
        pressure: bool = False, ceiling: int | None = None) -> str:
    """Shorten once, so a handle always opens the original, even over budget."""
    plain = _pc_answer(name, content)
    if len(plain) <= 2000 or (name in SELF_PAGING and not ceiling):
        return plain
    cap = max(2000, _limit("chat.tool_result.chars", backend))
    if pressure:
        from core.context.prices import provider_class
        cap = min(cap, 2500 if provider_class(backend) == "local" else 6000)
    if ceiling:
        cap = min(cap, ceiling)
    command = name in {"shell_run", "pc_run"}
    text, split = _command_text(content) if command else (plain, 0)
    if len(plain) <= cap and len(text) <= cap and content.count("\n") < _limit("chat.tool_result.lines"):
        return text
    handle = None
    if can_page:
        try:
            handle = save(content)
        except OSError:
            pass
    reason = "turn budget" if pressure or ceiling else "result size"
    more = (f'result_read(handle="{handle}") pages or searches the original.' if handle else
            "Ask for a narrower range to see the rest.")
    note = f"[Shortened {name} result ({reason}, {len(content):,} characters). {more}]\n"
    return note + _preview(text, split, cap - len(note), command)


class TurnBudget:
    """Count visible characters and, for unprunable CLI turns, estimated tokens."""

    def __init__(self, backend: str | None = None, model=None):
        from core.context.windows import cli_window
        self.used = self.tokens = 0
        self.backend = backend
        self.window = cli_window(backend, model) if backend in ("claude_code", "codex_code") else None

    def sync(self, messages) -> None:
        """Recount after a batch of stubs, including the stubs themselves."""
        from langchain_core.messages import ToolMessage
        self.used = sum(len(str(m.content)) for m in messages if isinstance(m, ToolMessage))

    def ceiling(self, name):
        if self.window:
            if name == "fs_read":
                return 6000 if self.tokens > self.window * .75 else None
            if self.tokens > self.window * .5:
                return 2000
        return None

    def admit(self, name: str, content: str, *, can_page: bool) -> str:
        from core.context.windows import cli_tokens
        if self.window and not content.isascii():
            content = content.encode("utf-8", "replace").decode()
        total = _limit("chat.tool_results.turn_chars", self.backend)
        size = min(len(content), _limit("chat.tool_result.chars", self.backend))
        shown = fit(name, content, can_page=can_page, backend=self.backend,
                    pressure=self.used + size > total, ceiling=self.ceiling(name))
        self.used += len(shown)
        if self.window:
            self.tokens += cli_tokens(shown, self.backend)
        return shown


def stub(name: str, content: str, *, can_page: bool, compact=False) -> str:
    """One-line stand-in for an old result in a long turn. Deterministic for the same input."""
    if content.startswith(STUB_PREFIX):
        return content
    if compact and name in RERUN_STUB:
        return f"{STUB_PREFIX}{name} cleared. Run again.]"
    if name in RERUN_STUB:
        return (f"{STUB_PREFIX}{name} result, {len(content):,} characters, cleared to save context. "
                f"Run {name} again to see it.]")
    # A preview already points at the unabridged result. Avoid a second
    # handle that would only reopen the preview.
    original = re.match(r'\[Shortened [^\n]*?result_read\(handle="(r-[0-9a-f]{16})"', content)
    handle = original[1] if original and can_page and load(original[1]) is not None else None
    if can_page and not handle and not content.startswith(STUB_PREFIX):
        try:
            handle = save(content)
        except OSError:
            pass
    body = content.partition("\n")[2] if content.startswith("[Shortened ") else content
    first = body.strip().split("\n", 1)[0][:160]
    if compact:
        read = f'result_read(handle="{handle}")' if handle else "run again"
        return f"{STUB_PREFIX}{name}: {first[:32]}… {read}]"
    tail = f" result_read(handle=\"{handle}\") shows it again." if handle else " Call the tool again if you need it."
    return f"{STUB_PREFIX}{name} result, {len(content):,} characters, cleared to save context. It began: {first!r}.{tail}]"


def _big_strings(value, limit: int):
    if isinstance(value, str):
        if len(value) > limit and not ARG_STUB.fullmatch(value):
            yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from _big_strings(item, limit)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from _big_strings(item, limit)


def _stub_value(value, limit: int, can_page: bool, handles: list):
    if isinstance(value, str):
        if len(value) <= limit or ARG_STUB.fullmatch(value):
            return value
        handle = None
        if can_page:
            try:
                handle = save(value)
            except OSError:
                pass
        handles.append(handle)
        return (f"[{len(value):,} chars saved as {handle}; result_read shows it]" if handle
                else f"[{len(value):,} chars cleared to save context]")
    if isinstance(value, dict):
        return {key: _stub_value(item, limit, can_page, handles) for key, item in value.items()}
    if isinstance(value, list):
        return [_stub_value(item, limit, can_page, handles) for item in value]
    return value


def stub_arguments(message, *, limit: int, can_page: bool):
    """``(copy, count, handles)``: the assistant message with long string arguments stubbed.

    The copy is None when nothing is long enough. Keys, call ids and order are
    kept, so every argument set stays valid JSON and every tool result still
    pairs with its call. Covers LangChain ``tool_calls``, the OpenAI
    ``additional_kwargs`` copy and Anthropic ``tool_use`` content blocks.
    """
    calls = list(getattr(message, "tool_calls", None) or [])
    handles: list = []
    new_args = {}
    new_calls = []
    for call in calls:
        args = call.get("args") or {}
        stubbed = _stub_value(args, limit, can_page, handles)
        if stubbed != args:
            new_args[call.get("id")] = stubbed
            call = {**call, "args": stubbed}
        new_calls.append(call)
    if not new_args:
        return None, 0, []
    update = {"tool_calls": new_calls}
    extra = dict(getattr(message, "additional_kwargs", None) or {})
    if isinstance(extra.get("tool_calls"), list):
        rewritten = []
        for item in extra["tool_calls"]:
            if isinstance(item, dict) and item.get("id") in new_args and isinstance(item.get("function"), dict):
                item = {**item, "function": {**item["function"],
                                             "arguments": json.dumps(new_args[item["id"]], ensure_ascii=False)}}
            rewritten.append(item)
        extra["tool_calls"] = rewritten
        update["additional_kwargs"] = extra
    if isinstance(message.content, list):
        blocks = []
        for block in message.content:
            if isinstance(block, dict) and block.get("type") == "tool_use" and block.get("id") in new_args:
                block = {**block, "input": new_args[block["id"]]}
            elif isinstance(block, dict) and block.get("type") == "function_call" and block.get("call_id") in new_args:
                block = {**block, "arguments": json.dumps(new_args[block["call_id"]], ensure_ascii=False)}
            blocks.append(block)
        update["content"] = blocks
    return message.model_copy(update=update), len(handles), [h for h in handles if h]


@dataclass
class Policy:
    """When and how far one provider class trims old tool text."""
    threshold_chars: int
    keep_rounds: int
    stub_min: int = 1200
    stub_arg: int = 2000
    clear_at_least: int = 16000  # cost trigger only: smallest batch worth a cache rewrite
    price: object = None  # core.context.prices.CachePrice; None means window fit only
    remaining_rounds: int = 1
    provider: str = "api"
    median_rounds: int | None = None  # the face's median model calls per turn, from telemetry

    def at(self, rounds_done: int) -> "Policy":
        """This policy for the next model call of a turn that has made *rounds_done* calls."""
        from dataclasses import replace
        return replace(self, remaining_rounds=max(1, (self.median_rounds or 0) - rounds_done))


def policy_for(backend: str | None, face_id: str | None = None, rounds_done: int = 0) -> Policy:
    """Read once per turn; ``Policy.at`` moves it along the turn."""
    from core.context.prices import cache_price, provider_class
    price = cache_price(backend)
    median = None
    if price is not None and face_id:
        try:
            from core.tools.telemetry import median_model_calls
            median = median_model_calls(face_id)
        except Exception:
            median = None
    provider = provider_class(backend)
    stub_min = _limit("chat.history.stub_min_chars")
    return Policy(threshold_chars=prune_threshold(backend),
                  keep_rounds=max(1, int(_limit("chat.history.keep_rounds", backend))),
                  stub_min=min(300, stub_min) if provider == "local" else stub_min,
                  stub_arg=_limit("chat.history.stub_arg_chars"),
                  clear_at_least=_limit("chat.history.clear_at_least_chars"),
                  price=price, provider=provider, median_rounds=median).at(rounds_done)


def _size(message) -> int:
    from core.tools.telemetry import _chars
    return _chars(message)


def call_key(name, args) -> str:
    return name + ":" + json.dumps(args, sort_keys=True, default=str, ensure_ascii=False)


def hygiene(messages, *, policy: Policy, can_page: bool) -> dict:
    """Stub consumed old results and large old arguments in one batch, when the trigger fires.

    A candidate result is older than the newest ``keep_rounds`` assistant
    rounds (so the model has answered after it), at least ``stub_min``
    characters, not stubbed yet and not on the exclude list. Old assistant
    rounds with string arguments over ``stub_arg`` are candidates too.

    The batch fires when tool text passes ``threshold_chars`` (window fit), or,
    with known cache prices, when what the kept text would cost as cached input
    on the rounds still to come exceeds the premium for rewriting the cache
    behind the cut:

        freed × remaining_rounds × read > prefix_after_cut × (write − read)

    The cost trigger also waits for at least ``clear_at_least`` freed
    characters, so a batch is never smaller than one cache rewrite is worth
    in latency (Anthropic's ``clear_at_least``).

    On non-local seats a batch that frees fewer characters than the
    prefix after the cut (which the provider must re-prefill or re-write) is
    skipped, unless tool text is already half again past the threshold.

    (OPEN1 §3.8 item 2 wrote ``input − read`` on the left. Kept text is cached
    after its first round, so it costs ``read`` per round, not ``input``; with
    ``input − read`` a 0.05x-read provider stubbed on nearly every round, the
    opposite of the "larger, rarer chunks" the design asks for.)

    All candidates are replaced at once; nothing is changed unless every
    replacement was built, so a failure leaves the messages as they were.
    """
    from langchain_core.messages import AIMessage, ToolMessage

    report = {"results": 0, "arguments": 0, "reason": None, "handles": [], "calls": []}
    rounds = [i for i, m in enumerate(messages) if isinstance(m, AIMessage)]
    keep = max(1, policy.keep_rounds)
    if len(rounds) < keep:
        return report
    protect_from = rounds[-keep]
    excluded = never_stub()
    total = 0
    results, arguments = [], []
    freed = 0
    for i, message in enumerate(messages):
        if isinstance(message, ToolMessage):
            text = str(message.content)
            total += len(text)
            if (i < protect_from and not text.startswith(STUB_PREFIX) and len(text) >= policy.stub_min
                    and (message.name or "") not in excluded):
                results.append(i)
                freed += len(text) - 300
        elif isinstance(message, AIMessage) and message.tool_calls:
            total += len(json.dumps(message.tool_calls, default=str))
            if i < protect_from:
                big = [len(s) for call in message.tool_calls for s in _big_strings(call.get("args") or {}, policy.stub_arg)]
                if big:
                    arguments.append(i)
                    freed += sum(n - 60 for n in big)
    if not results and not arguments:
        return report
    first = min(results + arguments)
    after_cut = max(0, sum(_size(m) for m in messages[first:]) - freed)
    if total > policy.threshold_chars:
        # Worth it only if it frees more than the provider must re-prefill or re-write after the
        # cut, unless the window is near full (half again past the threshold): then it must go.
        worth = policy.provider == "local" or freed >= after_cut or total > policy.threshold_chars * 3 // 2
        reason = "window" if worth else None
    elif policy.price is not None and freed >= max(policy.stub_min, policy.clear_at_least, after_cut):
        price = policy.price
        saved = freed * max(1, policy.remaining_rounds) * price.read
        cost = after_cut * (price.write - price.read)
        reason = "cost" if saved > cost else None
    else:
        reason = None
    if reason is None:
        return report
    calls = {}
    for i in rounds:
        for call in messages[i].tool_calls or []:
            calls[call.get("id")] = (call.get("name") or "", call.get("args") or {})
    replacements = {}
    for i in results:
        message = messages[i]
        text = str(message.content)
        replacement = stub(message.name or "tool", text, can_page=can_page, compact=policy.provider == "local")
        handle = re.search(r'handle="(r-[0-9a-f]{16})"', replacement)
        if handle:
            report["handles"].append(handle.group(1))
        name, args = calls.get(message.tool_call_id, (message.name or "", None))
        if args is not None:
            report["calls"].append(call_key(name, args))
        replacements[i] = ToolMessage(content=replacement, tool_call_id=message.tool_call_id, name=message.name)
        report["results"] += 1
    for i in arguments:
        new, count, handles = stub_arguments(messages[i], limit=policy.stub_arg, can_page=can_page)
        if new is not None:
            replacements[i] = new
            report["arguments"] += count
            report["handles"].extend(handles)
    for i, message in replacements.items():
        messages[i] = message
    report["reason"] = reason
    return report


def prune(messages, *, threshold_chars: int, keep_rounds: int, can_page: bool) -> int:
    """Window-fit-only hygiene (the FB F1 entry point). Returns the number of results stubbed."""
    policy = Policy(threshold_chars=threshold_chars, keep_rounds=keep_rounds,
                    stub_min=_limit("chat.history.stub_min_chars"), stub_arg=_limit("chat.history.stub_arg_chars"))
    return hygiene(messages, policy=policy, can_page=can_page)["results"]


def prune_threshold(backend: str | None) -> int:
    """Chars of tool output a turn may hold before old results are stubbed."""
    from core.context.windows import CHARS_PER_TOKEN, limits_for
    limits = limits_for(backend)
    window = limits.max_prompt_tokens or limits.window_tokens
    # Every class, local included, trims for window fit against its own configured window.
    from core.context.prices import provider_class
    threshold = int(min(window * CHARS_PER_TOKEN * 0.5, _limit("chat.history.tool_chars")))
    if provider_class(backend) == "local":
        room = _limit("chat.tool_results.turn_chars", backend) - _limit("chat.tool_result.chars", backend)
        threshold = min(threshold, max(0, room))
    return threshold


class Ledger:
    """One short line per tool call of a turn: what ran, how it went, where the result is kept."""

    def __init__(self):
        self.rows = []

    def add(self, name: str, args, ok: bool, content: str, model_content: str) -> None:
        from core.tools.builder_tools import BUILDER_TOOLS
        value = _receipt(content)
        # Tools returning a dict (including pipe_call) pass through str(result).
        if not value and (match := re.match(r"\{'ok': (True|False)[,}]", content)):
            value = {"ok": match[1] == "True"}
        elif not value and re.match(r"\{(?:'done': False, )?'error': (?!None)", content):
            value = {"error": True}
        if isinstance(value.get("ok"), bool):
            ok = value["ok"]
        elif name.startswith("pc_") or any(tool.name == name for tool in BUILDER_TOOLS):
            for row in (value, value.get("result"), _fields(value)):
                if isinstance(row, dict) and (row.get("error") or row.get("exit_code") not in (None, 0)
                        or row.get("status") in ("failed", "refused", "denied", "expired", "stopped",
                                                 "cancelled", "unknown")):
                    ok = False
        elif value.get("error") or content.startswith("Error:"):
            ok = False
        if name == "shell_run":
            from core.builder.seen import reached
            reached(content, model_content)
        self.rows.append((name, args, ok, content, model_content))

    def render(self, *, can_page: bool) -> str:
        from collections import Counter
        limit = _limit("chat.history.ledger_chars")
        excluded = never_stub() | RERUN_STUB | SELF_PAGING
        counts = Counter()
        latest = {}
        # A later read of the same path must not replace its pre-edit bytes.
        changed, originals = set(), set()
        may_have_changed_project = False
        for i in reversed(range(len(self.rows))):
            name, args, ok, *_ = self.rows[i]
            path = args.get("path") if isinstance(args, dict) else None
            if name == "shell_run" and isinstance(args, dict):
                from core.builder.policy import read_only_command
                may_have_changed_project |= not read_only_command(args.get("command"))
            elif name == "checkpoint_restore" and ok:
                may_have_changed_project = True
            elif ok and isinstance(path, str):
                if name in ("fs_edit", "fs_write", "fs_delete", "fs_move"):
                    changed.add(path)
                elif name == "fs_read" and (path in changed or may_have_changed_project):
                    originals.add(i)
        for i, (name, args, *_) in enumerate(self.rows):
            if i in originals:
                continue
            key = call_key(name, args)
            latest[key] = i
            counts[key] += 1
        # Group consecutive numbered files, even when reads and writes alternate.
        # A range is exact. Handles correspond to its files in ascending order.
        groups = {}
        for i in sorted(originals | set(latest.values())):
            name, args, ok, *_ = self.rows[i]
            if not ok or name not in ("fs_read", "fs_edit", "fs_write", "fs_delete") or not isinstance(args, dict):
                continue
            match = re.fullmatch(r"(.*?)([0-9]{1,12})([^0-9]*)", str(args.get("path", "")))
            if match:
                prefix, digits, suffix = match.groups()
                key = (name, prefix, suffix, len(digits), i in originals)
                groups.setdefault(key, []).append((int(digits), i))
        grouped, ranges = set(), {}
        for group in groups.values():
            start = 0
            for end in range(1, len(group)+1):
                if end < len(group) and group[end][0] == group[end-1][0]+1:
                    continue
                if end-start >= 3:
                    indices = [idx for _, idx in group[start:end]]
                    ranges[indices[0]] = indices
                    grouped.update(indices[1:])
                start = end
        newest = sorted((set(latest.values()) | originals) - grouped, reverse=True)
        failures = [i for i in newest if not self.rows[i][2]]
        chosen = {}
        used = 0
        saved = {}
        def original_handle(index):
            if not can_page:
                return "-"
            if index not in saved:
                try:
                    saved[index] = save(self.rows[index][3])
                except OSError:
                    saved[index] = "-"
            return saved[index]

        priority = [i for i in reversed(newest) if i in originals]
        for order, budget in ((priority, limit), (newest, limit // 2), (failures, limit), (newest, limit)):
            for i in order:
                if i in chosen:
                    continue
                name, args, ok, content, model_content = self.rows[i]
                if i in ranges or i in originals:
                    indices = ranges.get(i, [i])
                    verb = {"fs_read":"read", "fs_edit":"edited", "fs_write":"wrote", "fs_delete":"deleted"}[name]
                    line = f"{verb} {args['path']}"
                    if len(indices) > 1:
                        line += " to " + self.rows[indices[-1]][1]["path"]
                    if i in originals and can_page:
                        room = max(0, (budget - used - len(line) - 60) // 19)
                        if not room:
                            break
                        line += " | before changes, in order: " + " ".join(original_handle(k) for k in indices[:room])
                        if room < len(indices):
                            line += " …"
                    if used + len(line) + 25 > budget:
                        break
                    chosen[i] = line
                    used += len(line) + 1
                    continue
                count = counts[call_key(name, args)]
                found = HANDLE.search(model_content) if model_content not in (content, _pc_answer(name, content)) else None
                handle = found[0] if found else None
                if (handle is None and can_page and name not in excluded
                        and len(content) >= _limit("chat.history.stub_min_chars")):
                    try:
                        handle = save(content)
                    except OSError:
                        pass
                short = json.dumps(args, ensure_ascii=False, default=str, separators=(",", ":"))
                if len(short) > 120:
                    short = short[:119] + "…"
                times = f" ({count} calls)" if count > 1 else ""
                line = f"{name} | {short} | {'ok' if ok else 'failed'}{times} | {len(content):,} chars | {handle or '-'}"
                reserve = len(f"… {len(newest)} more calls") if len(chosen) + 1 < len(newest) else 0
                if used + len(line) + 1 + reserve > budget:
                    break
                chosen[i] = line
                used += len(line) + 1
        lines = [chosen[i] for i in sorted(chosen)]
        if len(chosen) < len(newest):
            lines.append(f"… {len(newest) - len(chosen)} more calls")
        return "\n".join(lines)[:limit]


def ledger_note(ledgers) -> str | None:
    """The note for the newest user message: the last ``ledger_turns`` ledgers, oldest first."""
    limit = _limit("chat.history.ledger_chars")
    texts = [t[:limit] for t in (ledgers or []) if isinstance(t, str) and t.strip()]
    texts = texts[-_limit("chat.history.ledger_turns"):]
    if not texts:
        return None
    body = "\n".join(f"Reply {k} of {len(texts)}:\n{text}" for k, text in enumerate(texts, 1))
    return ("[Tool calls from your last replies (tool | arguments | outcome | size | handle). Their results are "
            "not repeated here; result_read(handle=\"...\") reads a kept one.]\n" + body)


def with_ledger(messages: list, ledgers) -> list:
    """*messages* with the ledger note added to the newest user message (never the system prompt)."""
    note = ledger_note(ledgers)
    if not note:
        return messages
    for i in range(len(messages) - 1, -1, -1):
        message = messages[i]
        if isinstance(message, dict) and message.get("role") == "user" and isinstance(message.get("content"), str):
            return [*messages[:i], {**message, "content": message["content"] + "\n\n" + note}, *messages[i + 1:]]
    return messages


def recent_ledgers(history) -> list[str]:
    """The ledgers of the last ``ledger_turns`` replies in gateway *history*, oldest first."""
    turns, chars = _limit("chat.history.ledger_turns"), _limit("chat.history.ledger_chars")
    replies = [item for item in history or [] if isinstance(item, dict) and item.get("role") == "assistant"]
    return [item["tool_ledger"][:chars] for item in replies[-turns:]
            if isinstance(item.get("tool_ledger"), str) and item["tool_ledger"].strip()]


def ledger_handles(ledgers) -> set:
    return {h for text in (ledgers or []) if isinstance(text, str) for h in HANDLE.findall(text)}


class ResultReadArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    handle: str
    offset: int = Field(default=1, ge=1)
    limit: int | None = Field(default=None, ge=1, le=20000)
    pattern: str | None = Field(default=None, max_length=500)
    char_offset: int = Field(default=1, ge=1)


@tool(args_schema=ResultReadArgs)
def result_read(handle: str, offset: int = 1, limit: int | None = None, pattern: str | None = None,
                char_offset: int = 1) -> str:
    """Page or regex-search a saved result. Count lines (characters for one long line) from 1."""
    import subprocess
    import sys
    from core.context.prices import provider_class
    from core.tools import result_page
    from core.tools.surface import current_surface

    text, problem = load_checked(handle)
    if problem == "foreign":
        return f"Error: saved result {handle!r} belongs to another conversation."
    if text is None:
        return f"Error: no saved result {handle!r} (results are kept for 7 days)."
    text, _ = _command_text(text)
    surface = current_surface.get()
    cap = 8000 if surface and provider_class(surface.backend) == "local" else 20000
    cap = min(cap, getattr(surface, "result_page_cap", None) or cap)
    args = [text, offset, char_offset, limit, cap, min(2000, _limit("chat.tool_result.line_chars"))]
    if not pattern:
        return result_page.page(*args)
    # A worker thread alone cannot contain Python re: a slow match holds
    # the interpreter lock. The child receives text, never a path or handle.
    try:
        proc = subprocess.run([sys.executable, "-I", "-S", result_page.__file__],
                              input=json.dumps([pattern, args]).encode(), timeout=3, env={},
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        return "The search took too long. Try a simpler pattern."
    except OSError:
        return "The search could not start. Read the result a page at a time."
    if proc.returncode:
        return "The search could not finish. Try a simpler pattern."
    return proc.stdout.decode("utf-8", "replace")
