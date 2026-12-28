"""FB F1: one budget for tool results, spill + result_read, in-turn pruning."""
import pytest
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage

from core.tools import results


@pytest.fixture(autouse=True)
def lane(tmp_path, monkeypatch):
    monkeypatch.setenv("BOB_LANE_ROOT", str(tmp_path))
    yield tmp_path


def big(lines=5000, width=40):
    return "\n".join(f"line {n:05d} " + "x" * width for n in range(1, lines + 1))


def handle_in(text):
    import re
    return re.search(r'handle="(r-[0-9a-f]{16})"', text).group(1)


def test_small_result_passes_unchanged():
    assert results.fit("pc_run", "hello\nworld", can_page=True) == "hello\nworld"


def test_one_long_json_line_that_fits_is_never_cut():
    line = "{'k': '" + "a" * 30000 + "'}"
    assert results.fit("bob_guide", line, can_page=True) == line


def test_large_result_spills_and_pages(lane):
    content = big()
    out = results.fit("pc_run", content, can_page=True)
    assert 49000 < len(out) <= 50000 and "line 00001" in out and "line 05000" in out
    handle = handle_in(out)
    assert (lane / "cache" / "tool-results" / f"{handle}.txt").read_text(encoding="utf-8") == content
    page = results.result_read.invoke({"handle": handle, "offset": 2500, "limit": 3})
    assert page.splitlines()[0].startswith("2500|line 02500")
    assert "next offset 2503" in page
    hits = results.result_read.invoke({"handle": handle, "pattern": "line 0499[0-9]"})
    assert "[10 matching lines of 5000]" in hits and "4990|" in hits


def test_without_pager_says_narrow_the_request():
    out = results.fit("pc_run", big(), can_page=False)
    assert "result_read" not in out and "narrower range" in out


def test_self_paging_tools_are_not_spilled():
    content = big()
    assert results.fit("fs_read", content, can_page=True) == content


def test_result_read_rejects_bad_handles():
    assert results.result_read.invoke({"handle": "../../etc/passwd"}).startswith("Error")
    assert results.result_read.invoke({"handle": "r-0000000000000000"}).startswith("Error")


def test_turn_budget_withholds_past_the_total(monkeypatch):
    budget = results.TurnBudget()
    chunk = "y" * 45000
    shown = [budget.admit("web_fetch", chunk, can_page=True) for _ in range(6)]
    assert shown[:4] == [chunk] * 4
    assert "budget" in shown[4] and "result_read" in shown[4]


def conversation(rounds, size=30000):
    msgs = [SystemMessage("system prompt"), HumanMessage("task")]
    for n in range(rounds):
        msgs.append(AIMessage("", tool_calls=[{"name": "pc_read", "args": {"path": f"f{n}"}, "id": f"c{n}"}]))
        msgs.append(ToolMessage(content=f"file {n}\n" + "z" * size, tool_call_id=f"c{n}", name="pc_read"))
    return msgs


def test_prune_stubs_old_results_and_keeps_recent_rounds():
    msgs = conversation(10)
    before_prefix = msgs[:2]
    count = results.prune(msgs, threshold_chars=160000, keep_rounds=4, can_page=True)
    tools = [m for m in msgs if isinstance(m, ToolMessage)]
    assert count > 0
    assert all(m.content.startswith("[Earlier pc_read") for m in tools[:count])
    assert all(len(m.content) > 30000 for m in tools[-4:])
    assert sum(len(m.content) for m in tools) <= 160000
    assert msgs[:2] == before_prefix
    # The stub keeps the result reachable.
    again = results.result_read.invoke({"handle": handle_in(tools[0].content), "limit": 1})
    assert again.startswith("1|file 0")


def test_prune_is_batched_so_the_prefix_stays_stable():
    msgs = conversation(10)
    results.prune(msgs, threshold_chars=160000, keep_rounds=4, can_page=True)
    snapshot = [m.content for m in msgs]
    msgs.append(AIMessage("", tool_calls=[{"name": "pc_read", "args": {}, "id": "cx"}]))
    msgs.append(ToolMessage(content="small", tool_call_id="cx", name="pc_read"))
    assert results.prune(msgs, threshold_chars=160000, keep_rounds=4, can_page=True) == 0
    assert [m.content for m in msgs[:len(snapshot)]] == snapshot


def test_under_threshold_nothing_changes():
    msgs = conversation(3, size=1000)
    assert results.prune(msgs, threshold_chars=160000, keep_rounds=4, can_page=True) == 0


def test_threshold_follows_small_windows(monkeypatch):
    from core.context import windows
    monkeypatch.setattr(windows, "limits_for", lambda backend: windows.BackendLimits(32000))
    assert results.prune_threshold("tiny") < 160000


def test_every_face_can_read_results():
    from core.faces.registry import get_default_registry
    registry = get_default_registry()
    for face in registry.all_faces():
        tools = registry.get_allowed_tools(face.id)
        # Guide-only chat faces have no tool loop and get nothing extra.
        assert ("result_read" in tools) == any(t not in ("bob_guide", "result_read") for t in tools), face.id


def test_limits_are_registered():
    from core.execution import limits
    for name in ("chat.tool_result.chars", "chat.tool_result.lines", "chat.tool_result.line_chars",
                 "chat.tool_results.turn_chars", "chat.history.tool_chars", "chat.history.keep_rounds"):
        assert name in limits.SPECS
