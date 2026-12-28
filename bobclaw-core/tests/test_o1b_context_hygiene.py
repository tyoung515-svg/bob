"""OPEN1 O1b: context hygiene (cache-aware stubs, argument stubs, ledger, tagged handles, regret metric)."""
import asyncio
import json
from unittest.mock import AsyncMock

import pytest
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_core.tools import tool

from core.nodes import execute
from core.tools import results, telemetry
from core.tools.projects import _current_conversation_id, _current_user_id
from test_cc2_claude_turn import rig  # noqa: F401


@pytest.fixture(autouse=True)
def lane(tmp_path, monkeypatch):
    monkeypatch.setenv("BOB_LANE_ROOT", str(tmp_path))
    monkeypatch.setattr(execute, "require_backend", lambda *a, **k: None)
    results._SWEPT.clear()
    telemetry._MEDIANS.clear()
    yield tmp_path


@pytest.fixture
def conv():
    tokens = _current_conversation_id.set("conv-a"), _current_user_id.set("owner-1")
    yield
    _current_conversation_id.reset(tokens[0])
    _current_user_id.reset(tokens[1])


# ── stored content ───────────────────────────────────────────────────────────

def test_handles_read_back_byte_identical(conv):
    content = "first\r\nsecond ünïcödé ✓\n\n  trailing  \r\n" + "z" * 5000
    handle = results.save(content)
    assert results.load(handle) == content
    # Deterministic: the same content in the same conversation keeps its handle.
    assert results.save(content) == handle


def test_stubbed_results_and_arguments_read_back_exactly(conv):
    raw_result = "result line\r\n" + "r" * 9000
    raw_arg = "def f():\r\n    return 1\n" + "a" * 5000
    msgs = [SystemMessage("s"), HumanMessage("task"),
            AIMessage("", tool_calls=[{"name": "fs_write", "args": {"path": "x.py", "content": raw_arg}, "id": "c0"}]),
            ToolMessage(raw_result, tool_call_id="c0", name="fs_write")]
    for n in range(1, 6):
        msgs += [AIMessage("", tool_calls=[{"name": "pc_read", "args": {"n": n}, "id": f"c{n}"}]),
                 ToolMessage("ok", tool_call_id=f"c{n}", name="pc_read")]
    report = results.hygiene(msgs, policy=results.Policy(threshold_chars=100, keep_rounds=4), can_page=True)
    assert report["results"] == 1 and report["arguments"] == 1 and report["reason"] == "window"
    stub = msgs[3].content
    assert stub.startswith("[Earlier fs_write") and results.load(results.HANDLE.search(stub).group(0)) == raw_result
    arg = msgs[2].tool_calls[0]["args"]["content"]
    assert results.ARG_STUB.fullmatch(arg)
    assert results.load(results.HANDLE.search(arg).group(0)) == raw_arg
    assert msgs[2].tool_calls[0]["args"]["path"] == "x.py"


# ── argument stubs: valid JSON, ids paired ───────────────────────────────────

def _openai_and_anthropic_round(n, body):
    args = {"path": f"f{n}.txt", "content": body, "nested": {"lines": [body, "short"]}}
    return AIMessage(
        content=[{"type": "text", "text": "writing"},
                 {"type": "tool_use", "id": f"c{n}", "name": "fs_write", "input": args}],
        tool_calls=[{"name": "fs_write", "args": args, "id": f"c{n}"}],
        additional_kwargs={"tool_calls": [{"id": f"c{n}", "type": "function",
                                           "function": {"name": "fs_write", "arguments": json.dumps(args)}}]})


def test_argument_stubs_stay_valid_json_and_keep_ids(conv):
    body = "q" * 4000
    msgs = [SystemMessage("s"), HumanMessage("t")]
    for n in range(6):
        msgs += [_openai_and_anthropic_round(n, body), ToolMessage("written", tool_call_id=f"c{n}", name="fs_write")]
    report = results.hygiene(msgs, policy=results.Policy(threshold_chars=1000, keep_rounds=4), can_page=True)
    assert report["arguments"] == 4  # two strings in each of the two old rounds
    for n, message in enumerate(m for m in msgs if isinstance(m, AIMessage)):
        call = message.tool_calls[0]
        assert call["id"] == f"c{n}"
        openai_args = json.loads(message.additional_kwargs["tool_calls"][0]["function"]["arguments"])
        anthropic_args = next(b for b in message.content if isinstance(b, dict) and b.get("type") == "tool_use")
        assert openai_args == call["args"] == anthropic_args["input"]
        assert set(call["args"]) == {"path", "content", "nested"}
        stubbed = n < 2
        assert bool(results.ARG_STUB.fullmatch(call["args"]["content"])) is stubbed
        assert call["args"]["nested"]["lines"][1] == "short"
    # Every result still pairs with exactly one call.
    ids = [c["id"] for m in msgs if isinstance(m, AIMessage) for c in m.tool_calls]
    assert [m.tool_call_id for m in msgs if isinstance(m, ToolMessage)] == ids
    from langchain_openai.chat_models.base import _convert_message_to_dict
    for message in msgs:
        if isinstance(message, AIMessage):
            wire = _convert_message_to_dict(message)
            for item in wire["tool_calls"]:
                json.loads(item["function"]["arguments"])
    # A second pass leaves stubs alone (no double stubbing, prefix unchanged).
    snapshot = [m.model_dump() for m in msgs]
    results.hygiene(msgs, policy=results.Policy(threshold_chars=1000, keep_rounds=4), can_page=True)
    assert [m.model_dump() for m in msgs] == snapshot


# ── exclude list ─────────────────────────────────────────────────────────────

def _rounds(names, size=6000):
    msgs = [SystemMessage("s"), HumanMessage("t")]
    for n, name in enumerate(names):
        msgs += [AIMessage("", tool_calls=[{"name": name, "args": {"n": n}, "id": f"c{n}"}]),
                 ToolMessage(f"{name} {n}\n" + "d" * size, tool_call_id=f"c{n}", name=name)]
    return msgs


def test_exclude_list_is_honoured(conv, monkeypatch):
    msgs = _rounds(["bob_tool_definitions", "skill_view", "pc_read", "memory_recall"] + ["pc_read"] * 4)
    results.hygiene(msgs, policy=results.Policy(threshold_chars=1000, keep_rounds=4), can_page=True)
    tool_msgs = [m for m in msgs if isinstance(m, ToolMessage)]
    assert tool_msgs[0].content.startswith("bob_tool_definitions 0")  # never stubbed
    assert tool_msgs[1].content == ("[Earlier skill_view result, 6,013 characters, cleared to save context. "
                                    "Run skill_view again to see it.]")
    assert "result_read" in tool_msgs[2].content
    monkeypatch.setenv("BOB_CONTEXT_NEVER_STUB", "memory_recall")
    msgs = _rounds(["memory_recall"] + ["pc_read"] * 4)
    results.hygiene(msgs, policy=results.Policy(threshold_chars=1000, keep_rounds=4), can_page=True)
    assert msgs[3].content.startswith("memory_recall 0")


# ── per-provider trigger and thresholds ──────────────────────────────────────

def test_policy_per_provider_class():
    local, deepseek, claude = (results.policy_for(b) for b in ("qwen_research", "deepseek_v4_flash", "claude_api"))
    assert local.price is None and deepseek.price is None and claude.price is not None
    # Leave room for a full local result before the 60K turn cap.
    assert local.threshold_chars == 48000 and local.keep_rounds == 2
    assert deepseek.threshold_chars == 160000 and deepseek.keep_rounds == 4
    assert results.fit("pc_run", "x" * 20000, can_page=False, backend="qwen_research") != "x" * 20000
    assert results.fit("pc_run", "x" * 20000, can_page=False, backend="deepseek_v4_flash") == "x" * 20000
    budget = results.TurnBudget("qwen_research")
    assert "budget" in [budget.admit("w", "y" * 11000, can_page=False) for _ in range(6)][-1]
    from core.context.prices import provider_class
    assert [provider_class(b) for b in ("claude_code", "codex_code", "local_strata", "deepseek_v4", "glm_5_3")] == \
        ["cli", "cli", "local", "deepseek", "api"]


def test_cost_trigger_only_where_prices_are_known(conv, tmp_path):
    folder = tmp_path / "telemetry"
    folder.mkdir()
    (folder / "tool-stats-2026-12.jsonl").write_text(
        "\n".join(json.dumps({"face": "assistant", "model_calls": 40}) for _ in range(5)) + "\n")
    for backend, fires in (("deepseek_v4_flash", False), ("qwen_research", False), ("claude_api", True)):
        msgs = _rounds(["pc_read"] * 10, size=4000)  # 40K of tool text: under every window threshold
        policy = results.policy_for(backend, "assistant", rounds_done=10)
        policy.threshold_chars = 100000
        report = results.hygiene(msgs, policy=policy, can_page=True)
        assert (report["reason"] == "cost") is fires, backend
    # Without telemetry the claude seat expects one more round: not worth a cache rewrite.
    telemetry._MEDIANS.clear()
    (folder / "tool-stats-2026-12.jsonl").unlink()
    msgs = _rounds(["pc_read"] * 10, size=4000)
    policy = results.policy_for("claude_api", "assistant", rounds_done=10)
    assert results.hygiene(msgs, policy=policy, can_page=True)["reason"] is None


# ── handles: lifetime, cap, conversation tag ─────────────────────────────────

def test_cross_conversation_handle_refused(conv):
    handle = results.save("secret result")
    assert results.result_read.invoke({"handle": handle}).startswith("1|secret result")
    token = _current_conversation_id.set("conv-b")
    try:
        assert "another conversation" in results.result_read.invoke({"handle": handle})
        assert results.load(handle) is None
    finally:
        _current_conversation_id.reset(token)
    token = _current_user_id.set("owner-2")
    try:
        assert "another conversation" in results.result_read.invoke({"handle": handle})
    finally:
        _current_user_id.reset(token)


def test_untagged_and_legacy_handles_stay_lane_readable(lane):
    legacy = lane / "cache" / "tool-results"
    legacy.mkdir(parents=True)
    (legacy / "r-00000000000000aa.txt").write_text("old style")
    assert results.load("r-00000000000000aa") == "old style"


@pytest.mark.asyncio
async def test_helper_tasks_inherit_the_conversation(conv):
    handle = results.save("parent result")

    async def helper():
        return results.load(handle)
    assert await asyncio.gather(helper(), asyncio.create_task(helper())) == ["parent result"] * 2


def test_handles_kept_seven_days_and_lane_capped(conv, lane, monkeypatch):
    import os
    import time
    from core.execution import limits
    assert limits.value("chat.result_handles.keep_seconds") == 604800
    root = lane / "cache" / "tool-results"
    old = results.save("eight days old")
    week = results.save("six days old")
    for handle, age in ((old, 8), (week, 6)):
        stamp = time.time() - age * 86400
        os.utime(root / f"{handle}.txt", (stamp, stamp))
    results._sweep(root, force=True)
    assert results.load(old) is None and results.load(week) == "six days old"
    assert not (root / f"{old}.meta").exists()
    monkeypatch.setenv("BOB_RESULT_HANDLE_LANE_BYTES", "3000")
    newer = [results.save(f"{n}" + "k" * 1000) for n in range(4)]
    for n, handle in enumerate(newer):
        os.utime(root / f"{handle}.txt", (time.time() + n, time.time() + n))
    results._sweep(root, force=True)
    assert results.load(newer[-1]) is not None and results.load(week) is None
    assert sum(p.stat().st_size for p in root.iterdir()) <= 3000


# ── the tool loop: prefix stability, ledger, faults, CLI ─────────────────────

def _snap(message):
    content = message.content if isinstance(message.content, str) else json.dumps(message.content)
    return json.dumps([type(message).__name__, content, getattr(message, "tool_calls", None) or [],
                       getattr(message, "tool_call_id", None)], sort_keys=True, default=str)


class Recorder:
    """Fake provider: *rounds* tool calls (each with a long argument), then an answer."""

    def __init__(self, rounds, arg_chars, script=None):
        self.rounds, self.arg_chars, self.script = rounds, arg_chars, script
        self.calls = []

    def bind_tools(self, tools):
        return self

    async def ainvoke(self, messages):
        self.calls.append([_snap(m) for m in messages])
        k = len(self.calls)
        if self.script and k in self.script:
            return self.script[k]
        if k <= self.rounds:
            return AIMessage("", tool_calls=[{"name": "big", "args": {"n": k, "body": f"b{k}" + "x" * self.arg_chars},
                                              "id": f"c{k}"}])
        return AIMessage("done")

    def prefix_changes(self):
        return sum(1 for prev, cur in zip(self.calls, self.calls[1:]) if cur[:len(prev)] != prev)


def _big_tool(result_chars):
    @tool
    async def big(n: int, body: str = "") -> str:
        """Return a large result."""
        return f"result {n}\n" + "y" * result_chars
    return big


async def _turn(monkeypatch, backend, *, rounds=30, result_chars=6000, arg_chars=3000, ledgers=None, script=None):
    from core.config import config
    monkeypatch.setattr(config, "TOOL_LOOP_MAX_ROUNDS", 100)
    recorder = Recorder(rounds, arg_chars, script)
    monkeypatch.setattr(execute, "get_all_tools", AsyncMock(return_value=[_big_tool(result_chars), results.result_read]))
    monkeypatch.setattr(execute, "_build_tool_model", lambda *a, **k: recorder)
    events = []
    reply = await execute._run_tool_loop([{"role": "user", "content": "do the work"}], backend, "assistant-tools",
                                         events.append, **({"ledgers": ledgers} if ledgers else {}))
    return reply, recorder, events


def _fires(events):
    return [e for e in events if e.get("type") == "context_pruned"]


@pytest.mark.asyncio
@pytest.mark.parametrize("backend,rounds,size", [("deepseek_v4_flash", 30, 4000), ("qwen_research", 25, 1500),
                                                 ("claude_api", 30, 4000)])
async def test_no_prefix_change_below_window_fit_without_cost_trigger(conv, monkeypatch, backend, rounds, size):
    # Stub-sized results that stay under the class's window threshold. No telemetry, so the
    # claude seat expects no further rounds and its cost trigger stays quiet too.
    monkeypatch.setenv("BOB_TELEMETRY", "0")
    reply, recorder, events = await _turn(monkeypatch, backend, rounds=rounds, result_chars=size, arg_chars=100)
    assert reply == "done" and len(recorder.calls) == rounds + 1
    assert recorder.prefix_changes() == 0 and not _fires(events)


@pytest.mark.asyncio
@pytest.mark.parametrize("backend,median", [("deepseek_v4_flash", None), ("qwen_research", None),
                                            ("claude_api", None), ("claude_api", 40)])
async def test_thirty_round_prefix_changes_only_when_the_trigger_fires(conv, monkeypatch, lane, backend, median):
    monkeypatch.setenv("BOB_TELEMETRY", "0")  # the second run must see the same telemetry
    if median:
        (lane / "telemetry").mkdir()
        (lane / "telemetry" / "tool-stats-2026-12.jsonl").write_text(
            json.dumps({"face": "assistant-tools", "model_calls": median}) + "\n")
    reply, recorder, events = await _turn(monkeypatch, backend)
    fires = _fires(events)
    print(f"O1B-PREFIX {backend} median={median} calls={len(recorder.calls)} "
          f"prefix_changes={recorder.prefix_changes()} fires={len(fires)} "
          f"reasons={[f['reason'] for f in fires]} last_call_chars={sum(len(s) for s in recorder.calls[-1])}")
    assert reply == "done"
    assert recorder.prefix_changes() == len(fires)
    if backend != "qwen_research":  # local's 12K/60K caps keep this turn under its window share
        assert fires
    if backend != "claude_api":
        assert {f["reason"] for f in fires} <= {"window"}
    # Deterministic: the same turn again sends byte-identical requests.
    telemetry._MEDIANS.clear()
    _, again, _ = await _turn(monkeypatch, backend)
    assert again.calls == recorder.calls


@pytest.mark.asyncio
async def test_ledger_reaches_the_next_turn_bounded(conv, monkeypatch):
    reply, _, events = await _turn(monkeypatch, "deepseek_v4_flash", rounds=40, result_chars=2000, arg_chars=200)
    ledger = next(e["text"] for e in events if e.get("type") == "tool_ledger")
    assert len(ledger) <= 2000 and ledger.startswith("big | ") and "more calls" in ledger
    latest = ledger.splitlines()[-2].split(" | ")
    assert latest[2:4] == ["ok", "2,010 chars"] and results.load(latest[4]) == "result 40\n" + "y" * 2000
    _, recorder, events = await _turn(monkeypatch, "deepseek_v4_flash", rounds=1, result_chars=10,
                                      ledgers=["old " * 900, "x" * 2500, ledger, "big | {} | ok | 3 chars | -"])
    sent = [json.loads(s) for s in recorder.calls[0]]
    newest_user = [s for s in sent if s[0] == "HumanMessage"][-1][1]
    assert newest_user.startswith("do the work\n\n[Tool calls from your last replies")
    assert ledger in newest_user and "old old" not in newest_user and "x" * 2001 not in newest_user
    assert newest_user.count("Reply ") == 3
    assert not any(ledger[:60] in s[1] for s in sent if s[0] == "SystemMessage")
    # The ledger list is the newest message; it never moves the cached prefix inside the turn.
    assert recorder.prefix_changes() == 0
    history = [{"role": "assistant", "content": "a", "tool_ledger": "one"}, {"role": "user", "content": "q"},
               {"role": "assistant", "content": "b", "tool_ledger": "two"}, {"role": "assistant", "content": "c"},
               {"role": "assistant", "content": "d", "tool_ledger": "y" * 5000}]
    assert results.recent_ledgers(history) == ["two", "y" * 2000]


@pytest.mark.asyncio
async def test_rereads_are_counted(conv, monkeypatch):
    reply, recorder, events = await _turn(monkeypatch, "deepseek_v4_flash", rounds=20, result_chars=12000,
                                          arg_chars=10)
    fires = _fires(events)
    assert fires
    # Re-read the first stubbed result and re-run the second stubbed call in one more turn.
    first_stub = next(json.loads(s)[1] for s in recorder.calls[-1] if "[Earlier big" in s)
    handle = results.HANDLE.search(first_stub).group(0)
    script = {21: AIMessage("", tool_calls=[{"name": "result_read", "args": {"handle": handle}, "id": "rr"}]),
              22: AIMessage("", tool_calls=[{"name": "big", "args": {"n": 2, "body": "b2" + "x" * 10}, "id": "again"}])}
    reply, recorder, events = await _turn(monkeypatch, "deepseek_v4_flash", rounds=20, result_chars=12000,
                                          arg_chars=10, script=script)
    stats = next(e for e in events if e.get("type") == "tool_stats")
    assert stats["stub_rereads"] == 1 and stats["stub_recalls"] == 1 and stats["pruned_results"] >= 2
    rates = telemetry.reread_rates(stats)
    assert 0 < rates["stub_reread_rate"] <= 1
    saved = telemetry.summarize(telemetry._dir())["assistant-tools"]["hygiene"]
    assert saved["stub_rereads"] == 1 and saved["stub_reread_rate"] is not None
    assert handle not in json.dumps(saved)


@pytest.mark.asyncio
async def test_ledger_handle_reread_counted_next_turn(conv, monkeypatch):
    _, _, events = await _turn(monkeypatch, "deepseek_v4_flash", rounds=2, result_chars=3000, arg_chars=10)
    ledger = next(e["text"] for e in events if e.get("type") == "tool_ledger")
    handle = ledger.splitlines()[0].split(" | ")[4]
    script = {1: AIMessage("", tool_calls=[{"name": "result_read", "args": {"handle": handle}, "id": "rr"}])}
    _, recorder, events = await _turn(monkeypatch, "deepseek_v4_flash", rounds=0, ledgers=[ledger], script=script)
    stats = next(e for e in events if e.get("type") == "tool_stats")
    assert stats["ledger_rereads"] == 1 and stats["ledger_handles"] == 2
    tool_result = json.loads(recorder.calls[-1][-1])
    assert tool_result[1].startswith("1|result 1")


# ── faults never cost the turn ───────────────────────────────────────────────

@pytest.mark.asyncio
async def test_save_failure_stubs_without_handle(conv, monkeypatch):
    def broken(content):
        raise OSError("disk full")
    monkeypatch.setattr(results, "save", broken)
    msgs = _rounds(["pc_read"] * 6)
    results.hygiene(msgs, policy=results.Policy(threshold_chars=1000, keep_rounds=4), can_page=True)
    assert msgs[3].content.endswith("Call the tool again if you need it.]")
    reply, _, events = await _turn(monkeypatch, "deepseek_v4_flash", rounds=3, result_chars=2000, arg_chars=10)
    assert reply == "done"
    assert next(e["text"] for e in events if e.get("type") == "tool_ledger").splitlines()[0].endswith("| -")


@pytest.mark.asyncio
async def test_hygiene_fault_completes_the_turn_unpruned(conv, monkeypatch):
    def explode(*a, **k):
        raise RuntimeError("bug")
    monkeypatch.setattr(results, "hygiene", explode)
    reply, recorder, events = await _turn(monkeypatch, "qwen_research", rounds=12)
    assert reply == "done" and len(recorder.calls) == 13 and recorder.prefix_changes() == 0
    assert all("[Earlier" not in s for s in recorder.calls[-1])
    stats = next(e for e in events if e.get("type") == "tool_stats")
    assert stats["prune_failed"] == 13 and stats["pruned_results"] == 0


@pytest.mark.asyncio
async def test_ledger_fault_keeps_the_reply(conv, monkeypatch):
    def explode(self, **k):
        raise RuntimeError("bug")
    monkeypatch.setattr(results.Ledger, "render", explode)
    reply, _, events = await _turn(monkeypatch, "deepseek_v4_flash", rounds=2)
    assert reply == "done" and not [e for e in events if e.get("type") == "tool_ledger"]
    assert next(e for e in events if e.get("type") == "tool_stats")["ledger_failed"] == 1


@pytest.mark.asyncio
async def test_raw_result_reaches_audit_unchanged(conv, monkeypatch):
    seen = []
    original = telemetry.ToolStats.tool

    def record(self, name, ok, ms, result_chars, model_chars, via_catalog):
        seen.append((name, result_chars, model_chars))
        return original(self, name, ok, ms, result_chars, model_chars, via_catalog)
    monkeypatch.setattr(telemetry.ToolStats, "tool", record)
    await _turn(monkeypatch, "qwen_research", rounds=1, result_chars=30000)
    # The model gets the capped copy (local cap 12,000); the raw result is untouched.
    assert seen[0][1] == len("result 1\n") + 30000 and seen[0][2] < 13000


# ── CLI turns untouched ──────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_cli_turns_share_only_the_ledger(rig, monkeypatch):  # noqa: F811
    monkeypatch.setattr('core.backends._lc_openai.claude_turns_enabled', lambda: True)
    called = []
    monkeypatch.setattr(results, "hygiene", lambda *a, **k: called.append("hygiene") or {})
    answer = await rig.run([{'tools': [{'name': 'get_server_time'}]}, {'text': 'Done'}], ledgers=["big | {} | ok"])
    assert answer == 'Done' and rig.effects == ['time']
    assert called == [] and not [f for f in rig.frames if f.get('type') == 'context_pruned']
    assert [f for f in rig.frames if f.get('type') == 'tool_ledger']
    assert "Tool calls from your last replies" in json.dumps(rig.links[0].value)


@pytest.mark.asyncio
async def test_cli_failed_after_write_continues_once_with_bounded_ledger(rig, monkeypatch):
    from core.faces.registry import get_default_registry
    monkeypatch.setattr(get_default_registry(), "get_allowed_tools", lambda face: ["memory_save"])
    monkeypatch.setattr(execute, "check_tool_access", lambda face, name: name == "memory_save")
    monkeypatch.setattr("core.backends._lc_openai.claude_turns_enabled", lambda: True)
    @tool
    async def memory_save(content: str) -> str:
        """Save one note."""
        rig.effects.append(content)
        return "private result"

    monkeypatch.setattr(execute, 'get_all_tools', AsyncMock(return_value=[memory_save]))
    args = {"content": "Birthday 3 May"}
    reply = await rig.run([{'tools': [{'name': 'memory_save', 'args': args}]},
                           {'failure': {'error': {'type': 'api_error'}}}])
    assert reply.stopped_reason == 'model_provider_error'
    text, = [f['text'] for f in rig.frames if f['type'] == 'tool_ledger']
    expected = results.Ledger()
    expected.add("memory_save", args, True, "private result", "private result")
    assert text == expected.render(can_page=False)
    assert "private result" not in text and rig.effects == [args['content']]
    await rig.run([{'text': 'Done'}], ledgers=["x" * 100000] * 100 + [text])
    note = rig.links[-1].value["history"][-2]["content"]
    assert note.count(text) == note.count("Tool calls from your last replies") == 1
    assert len(note) <= 300 + results._limit("chat.history.ledger_turns") * (results._limit("chat.history.ledger_chars") + 30)


@pytest.mark.asyncio
async def test_delegate_helper_reads_the_parent_turns_handle(conv, monkeypatch):
    from core.tools import delegate
    handle = results.save("parent's spilled result")
    script = {1: AIMessage("", tool_calls=[{"name": "result_read", "args": {"handle": handle}, "id": "rr"}])}
    token = delegate.depth.set(1)
    try:
        reply, recorder, events = await _turn(monkeypatch, "deepseek_v4_flash", rounds=0, script=script)
    finally:
        delegate.depth.reset(token)
    assert json.loads(recorder.calls[-1][-1])[1].startswith("1|parent's spilled result")
    # Helpers hand no ledger of their own to the gateway.
    assert not [e for e in events if e.get("type") == "tool_ledger"]


def test_trim_skipped_when_it_frees_less_than_it_re_prefills(conv):
    # One old 2,000-char result behind 4 large kept rounds: stubbing it would force a
    # re-prefill of everything after it for little gain.
    msgs = _rounds(["pc_read"] + ["pc_read"] * 4, size=2000)
    for m in msgs[4:]:
        if isinstance(m, ToolMessage):
            m.content = m.content + "k" * 20000
    total = sum(len(str(m.content)) for m in msgs if isinstance(m, ToolMessage))
    policy = results.Policy(threshold_chars=total - 1, keep_rounds=4)
    assert results.hygiene(msgs, policy=policy, can_page=True)["reason"] is None
    # Far past the threshold the window wins over the guard.
    policy = results.Policy(threshold_chars=total // 2, keep_rounds=4)
    assert results.hygiene(msgs, policy=policy, can_page=True)["reason"] == "window"
