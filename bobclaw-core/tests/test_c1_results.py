import json
import re
from unittest.mock import AsyncMock

import pytest
from langchain_core.messages import AIMessage, ToolMessage

from core.backends.codex_turn import CodexTurn
from core.nodes import execute
from core.tools import results, web
from test_cc2_claude_turn import rig  # noqa: F401
from test_fb_codex_turn import CodexLink


@pytest.fixture(autouse=True)
def isolated(monkeypatch, tmp_path):
    monkeypatch.setenv("BOB_LANE_ROOT", str(tmp_path))


@pytest.mark.parametrize("backend,cap", [("deepseek_v4_flash", 6000), ("qwen_research", 2500), ("claude_code", 6000)])
def test_visible_budget(backend, cap):
    budget = results.TurnBudget(backend)
    policy = results.policy_for(backend)
    messages = []
    hidden = sent = repeated = refunds = 0
    for i in range(150):
        raw = "ok" if i % 5 == 4 else f"log{i:03}:" + "x"*9979 + "FAILED at end!"
        shown = budget.admit("shell_run", raw, can_page=True)
        hidden += int("FAILED at end!" not in shown if raw != "ok" else shown != "ok")
        if raw != shown:
            assert len(shown) <= cap and results.load(results.HANDLE.search(shown)[0]) == raw
        sent += len(shown)
        messages.extend([AIMessage("", tool_calls=[{"name": "shell_run", "args": {}, "id": str(i)}]),
                         ToolMessage(content=shown, name="shell_run", tool_call_id=str(i))])
        if backend != "claude_code":
            report = results.hygiene(messages, policy=policy.at(i+1), can_page=True)
            if report["results"]:
                before = budget.used
                budget.sync(messages)
                assert budget.used < before
                refunds += 1
            visible = sum(len(m.content) for m in messages if isinstance(m, ToolMessage))
            assert budget.used == visible
            repeated += visible
    print(backend, hidden, sent, repeated, refunds)
    assert hidden == 0
    assert refunds or backend == "claude_code"
    budget.used = 999999
    assert budget.admit("fs_edit", "x"*2000, can_page=True) == "x"*2000
    shown = budget.admit("fs_edit", "first" + "x"*9000 + "error", can_page=True)
    assert "first" in shown and "error" in shown and len(shown) <= cap


def test_log_and_single_line_paging():
    log = "START\n" + "row\n"*22522 + "FAILED test_edge!\n"
    assert len(log) == 90112
    raw = json.dumps({"exit_code": 1, "stdout": log, "stderr": "last error"})
    shown = results.fit("shell_run", raw, can_page=True)
    assert shown.count("START") == 1 and "row\nFAILED test_edge!" in shown and "last error" in shown
    handle = results.HANDLE.search(shown)[0]
    assert results.load(handle) == raw
    hits = results.result_read.invoke(dict(handle=handle, pattern="test_edge"))
    assert "FAILED test_edge!" in hits and len(hits) <= 2500
    raw = json.dumps({"key": "x" * 100000})
    handle = results.save(raw)
    parts = []
    offset = 1
    while True:
        page = results.result_read.invoke(dict(handle=handle, offset=offset, limit=2000))
        assert len(page) <= 20000
        parts.append(page.splitlines()[0].split("|", 1)[1])
        if "next offset" not in page:
            break
        offset = int(re.search(r"next offset (\d+)", page)[1])
    assert "".join(parts) == raw


def test_bounded_multiline_and_nonoverlap():
    text = "start" + "x"*90000 + "end"
    shown = results.fit("web_fetch", text, can_page=True)
    assert shown.count("start") == 1 and shown.endswith("end")
    handle = results.save("x"*5000 + "needle\n" + ("row\n"*10000))
    for pattern in (None, "needle", "row"):
        page = results.result_read.invoke(dict(handle=handle, pattern=pattern, limit=2000))
        assert len(page) <= 20000
        if pattern:
            assert pattern in page


def test_ledger_prefers_latest_and_failure():
    ledger = results.Ledger()
    for n in range(150):
        ledger.add("shell_run", {"n": n}, True, json.dumps({"exit_code": int(n == 2)}), "")
    text = ledger.render(can_page=True)
    assert '{"n":149}' in text and '{"n":2} | failed' in text and '{"n":0}' not in text
    assert len(text) <= 2000 and "more calls" in text


def test_ledger_tells_a_refusal_from_a_change():
    ledger = results.Ledger()
    refused = dict(done=False, error=dict(code="invalid_args", detail="Check this value and try again."), field="action")
    for n, answer in enumerate((refused, dict(error=dict(code="invalid_arguments")), dict(done=False, error="Please sign in again."),
                                dict(done=False, waiting=True, approval_id="a"), dict(done=True, id="x"), dict(error=None))):
        ledger.add("work_change", {"n": n}, True, str(answer), "")
    lines = ledger.render(can_page=False).splitlines()
    assert [line.split(" | ")[2] for line in lines] == ["failed"] * 3 + ["ok"] * 3


@pytest.mark.parametrize("backend", ["deepseek_v4_flash", "qwen_research"])
async def test_real_loop_150(monkeypatch, backend):
    from langchain_core.tools import tool
    from core.faces.registry import get_default_registry

    @tool
    async def log_line(n: int) -> str:
        """Produce deterministic output with an identifiable end."""
        return "ok" if n % 5 == 4 else f"log{n:03}:" + "x"*9979 + "FAILED at end!"

    class Offline:
        calls = hidden = sent = repeated = 0

        def bind_tools(self, tools):
            return self

        async def ainvoke(self, messages):
            if self.calls:
                last = messages[-1].content
                self.sent += len(last)
                self.repeated += sum(len(m.content) for m in messages if isinstance(m, ToolMessage))
                self.hidden += int(last != "ok" if self.calls % 5 == 0 else "FAILED at end!" not in last)
            if self.calls == 150:
                return AIMessage("done")
            n = self.calls
            self.calls += 1
            return AIMessage("", tool_calls=[{"name": "log_line", "args": {"n": n}, "id": str(n)}])

    model = Offline()
    monkeypatch.setattr(get_default_registry().get_face("assistant-tools"), "tool_loop_max_rounds", 151)
    monkeypatch.setattr(execute, "_build_tool_model", lambda *a, **kw: model)
    monkeypatch.setattr(execute, "require_backend", lambda *a: None)
    monkeypatch.setattr(execute, "get_all_tools", AsyncMock(return_value=[log_line, results.result_read]))
    reply = await execute._run_tool_loop([{"role": "user", "content": "test"}], backend, "assistant-tools", None)
    print(backend, model.hidden, model.sent, model.repeated)
    assert reply == "done" and model.calls == 150 and model.hidden == 0


def test_old_handle_and_stub_reopen_and_follow_character_cursor():
    original = "first\n" + "a"*23000 + "last"
    handle = results.save(original)
    old = f'[Earlier pc_read result, cleared to save context. result_read(handle="{handle}") shows it again.]'
    args = {"handle": results.HANDLE.search(old)[0], "offset": 2}
    first_page = results.result_read.invoke(args)
    assert first_page.startswith("2|aaa") and "next offset 2, char_offset" in first_page
    cursor = int(re.search(r"char_offset (\d+)", first_page)[1])
    assert cursor > 19000 and "last" in results.result_read.invoke(dict(args, char_offset=cursor))
    raw = "start" + "z"*100000 + "error"
    preview = results.fit("pc_edit", raw, can_page=True)
    stub = results.stub("pc_edit", preview, can_page=True)
    assert results.load(results.HANDLE.search(stub)[0]) == raw


def test_command_failure_before_teardown_and_full_receipt():
    data = {"stdout": "first\n" + "running\n"*12000 + "FAILED sample\n" + "cleanup\n"*100 + "end",
            "exit_code": 1}
    raw = json.dumps(data)
    preview = results.fit("shell_run", raw, can_page=True, backend="local")
    assert preview.count("FAILED sample") == 1 and preview.endswith("end")
    assert results.load(results.HANDLE.search(preview)[0]) == raw


@pytest.mark.parametrize("backend", ["claude_code", "codex_code"])
def test_cli_pressure_only_after_the_window_threshold(backend):
    b = results.TurnBudget(backend, "claude-haiku-5-5" if backend == "claude_code" else "gpt-6.3-astra")
    raw = "first" + "ก"*9000 + "last"
    b.used = 900000
    assert b.admit("fs_read", raw, can_page=True) == raw
    b.tokens = b.window // 2 + 1
    assert len(b.admit("web_fetch", raw, can_page=True)) <= 2000
    assert b.admit("fs_read", raw, can_page=True) == raw
    b.tokens = b.window * 3 // 4 + 1
    shown = b.admit("fs_read", raw, can_page=True)
    assert len(shown) <= 6000 and results.load(results.HANDLE.search(shown)[0]) == raw


@pytest.mark.parametrize("marker", ["ValueError: bad", "panicked at location", "npm ERR! failed",
                                    "error[E0308]", "E  assertion", "Killed", "ERROR: full"])
def test_diagnostic_and_both_stream_ends(marker):
    raw = json.dumps({"stdout": "test parse::error::empty ... ok\n" + "noise\n"*500
                      + "\x1b[31m" + marker + "\x1b[0m\n" + "cleanup\n"*500 + "OUT END",
                      "stderr": "warnings\n"*1000 + "ERR END"})
    shown = results.fit("shell_run", raw, can_page=True, backend="qwen_research", pressure=True)
    assert all(shown.count(part) == 1 for part in (marker, "OUT END", "ERR END"))
    assert 2400 <= len(shown) <= 2500


def test_receipt_search_including_old_windows_handles():
    from core.tools.pc_tools import pc_result

    value = {"result": {"payload": {"result": {"stdout": "test\nFAILED ข้อผิดพลาด\nE  why",
                                               "stderr": "error[E]: no"}}, "signature": "hidden"}}
    assert "ข้อผิดพลาด" in pc_result(value)
    raw = json.dumps(value)
    handle = results.save(raw)
    read = lambda **kwargs: results.result_read.invoke(dict(handle=handle, **kwargs))
    assert "signature" not in read()
    assert "ข้อผิดพลาด" in read(pattern="^FAILED")
    assert "E  why" in read(pattern="^E ")
    assert "FAILED" in read(pattern="FAILED .*\nE  why")
    assert "error[E]" in read(pattern="^error")
    long = results.save(json.dumps({"stdout": "x"*75000}))
    page = results.result_read.invoke({"handle": long})
    assert 19000 < len(page) <= 20000 and "char_offset" in page
    assert read(pattern="absent") == "[No match]"
    assert read(pattern="absent", offset=2) == "[No more matches]"
    assert results.load(handle) == raw


async def test_slow_search_has_a_deadline():
    import asyncio
    handle = results.save("a"*5000 + "b")
    task = asyncio.create_task(results.result_read.ainvoke({"handle": handle, "pattern": "(a+)+$"}))
    await asyncio.sleep(.1)
    assert not task.done()
    assert "simpler pattern" in await asyncio.wait_for(task, timeout=6)


@pytest.mark.parametrize("backend,cap", [("qwen_research", 8000), ("claude_code", 20000),
                                          ("codex_code", 20000), ("deepseek_v4_flash", 20000)])
def test_long_line_default_page_and_char_offset(backend, cap):
    from core.tools.surface import ToolSurface, current_surface

    handle = results.save("a"*2000 + "START" + "b"*30000)
    token = current_surface.set(ToolSurface("assistant", backend, (), {}, {}))
    try:
        page = results.result_read.invoke({"handle": handle, "char_offset": 2001})
        assert page.startswith("2001|START") and cap - 150 < len(page) <= cap
    finally:
        current_surface.reset(token)


def test_ledger_merges_resolved_failures_and_respects_status():
    ledger = results.Ledger()
    for k in range(20):
        ledger.add("fs_edit", {"path": f"file{k}"}, True, "done", "done")
        ledger.add("shell_run", {"command": "pytest"}, True, json.dumps({"exit_code": int(k != 19)}), "")
    ledger.add("work_status", {}, True, '{"ok":true,"status":"failed","error":"deadline"}', "")
    text = ledger.render(can_page=True)
    assert "file19" in text and "failed" not in text and "20 calls" in text and text.count("pytest") == 1
    for status in ("unknown", "expired", "denied", "stopped"):
        ledger.add("pc_run", {"key": status}, True, json.dumps({"status": status}), "")
    ledger.add("memory_save", {}, True, '{"ok":false}', "")
    assert ledger.render(can_page=True).count("| failed") == 5


def test_local_small_results_and_compact_stub():
    policy = results.policy_for("qwen_research")
    assert policy.stub_min == 300 and policy.threshold_chars <= 48000
    raw = "The actual title\n" + "x"*50000
    shown = results.fit("web_fetch", raw, can_page=True, backend="qwen_research")
    note = results.stub("web_fetch", shown, can_page=True, compact=True)
    assert "The actual title" in note and note.count("r-") == 1
    assert results.load(results.HANDLE.search(note)[0]) == raw


def test_raw_surrogate_is_escaped_in_observations(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from core.backends import claude_state
    monkeypatch.setattr("core.lane_config.get_lane", lambda: SimpleNamespace(root=tmp_path))
    claude_state.record("a"*32, "tool_result", {"content": "snippet \ud83d"})
    assert json.loads(next((tmp_path / "claude-turns").glob("*.jsonl")).read_text())["payload"]["content"] == "snippet \ud83d"


@pytest.mark.asyncio
@pytest.mark.parametrize('seat', ['claude_code', 'codex_code'])
async def test_real_web_search_with_incomplete_emoji(rig, monkeypatch, seat):
    snippet = {"url": "https://example.com/a", "title": "News", "content": "A cut snippet \ud83d"}
    body = json.dumps({"results": [snippet]}).encode()
    monkeypatch.setattr(web, '_open', lambda url: (body, 'application/json', 200))
    monkeypatch.setattr(execute, 'get_all_tools', AsyncMock(return_value=[web.web_search]))
    monkeypatch.setattr(execute, 'tool_backend', lambda b: True)
    monkeypatch.setattr(execute, 'check_tool_access', lambda *a: True)
    from core.faces.registry import get_default_registry
    reg = get_default_registry()
    monkeypatch.setattr(type(reg), 'get_allowed_tools', lambda self, f: ['web_search'])
    if seat == 'claude_code':
        rig.install([{'tools': [{'name': 'web_search', 'args': {'query': 'news'}}]}, {'text': 'Done'}])
    else:
        def factory(**kw):
            link = CodexLink([{'tool': 'web_search', 'args': {'query': 'news'}}, {'text': 'Done'}])
            return CodexTurn(**kw, connector=link.connect, recorder=lambda *a: None)
        monkeypatch.setattr('core.backends.codex_turn.CodexTurn', factory)
    answer = await execute._run_tool_loop([{"role": "user", "content": "x"}], seat, "assistant-tools",
                                          rig.frames.append, model_override="sonnet")
    assert answer == "Done"
