"""The owner's own date in the prompt and the clock tools, and what the card says about the shared calendar."""
import json
from contextvars import copy_context
from datetime import datetime, timedelta, timezone

import pytest

from core import owner_clock
from core.execution import wake_surface
from core.faces.registry import FaceRegistry
from core.tools.compute import datetime_calc
from core.tools.registry import NATIVE_TOOLS, get_server_time
from core.tools.shared_work import WORK_TOOLS
from core.tools.surface import ToolSurface, folder_of
from test_configured_catalog import configure, lane  # noqa: F401


@pytest.fixture
def clock(monkeypatch):
    class Clock(datetime):
        at = datetime(2026, 12, 28, 18, 58, tzinfo=timezone.utc)

        @classmethod
        def now(cls, tz=None):
            return cls.at.astimezone(tz)
    for module in ("core.owner_clock", "core.tools.compute", "core.tools.registry"):
        monkeypatch.setattr(module + ".datetime", Clock)
    return Clock


def as_owner(name, action, *args):
    def run():
        owner_clock.current.set(name)
        return action(*args)
    return copy_context().run(run)


def test_two_owners_on_one_server_each_get_their_own_day(clock):
    line = as_owner("Asia/Jakarta", owner_clock.line)
    assert "Tuesday 2026-12-29" in line and "Asia/Jakarta" in line and "UTC+07:00" in line
    assert "Monday 2026-12-28" in as_owner("America/New_York", owner_clock.line)
    unknown = as_owner(None, owner_clock.line)
    assert "unknown" in unknown and "Monday 2026-12-28 in UTC" in unknown and "Ask" in unknown


def test_the_line_changes_at_the_owners_midnight_and_not_before(clock):
    clock.at = datetime(2026, 12, 28, 16, 59, 59, tzinfo=timezone.utc)
    before = as_owner("Asia/Jakarta", owner_clock.line)
    assert "2026-12-28" in before
    clock.at -= timedelta(hours=16)
    assert as_owner("Asia/Jakarta", owner_clock.line) == before  # no time of day: the prompt cache survives
    clock.at += timedelta(hours=16, seconds=1)
    assert "Tuesday 2026-12-29" in as_owner("Asia/Jakarta", owner_clock.line)


async def test_clock_tools_answer_where_the_owner_is(clock):
    def server_time():
        return get_server_time.invoke({})
    assert as_owner("Asia/Jakarta", server_time).startswith("2026-12-29T01:58:00+07:00 (Tuesday) for the owner in Asia/Jakarta; 2026-12-28T18:58:00+00:00 (Monday)")
    assert as_owner(None, server_time) == "2026-12-28T18:58:00+00:00 (Monday)"

    def calc(**args):
        return json.loads(datetime_calc.invoke({"op": "now", **args}))
    assert as_owner("Asia/Jakarta", calc)["iso"] == "2026-12-29T01:58:00+07:00"
    assert as_owner("Asia/Jakarta", lambda: calc(zone="UTC"))["date"] == "2026-12-28"
    assert as_owner(None, calc)["date"] == "2026-12-28"
    # The tool loop awaits its tools; the zone must reach their thread.
    token = owner_clock.current.set("Asia/Jakarta")
    try:
        assert "2026-12-29" in await get_server_time.ainvoke({})
    finally:
        owner_clock.current.reset(token)


def test_a_time_without_offset_is_the_owners_also_across_a_clock_change():
    def local(*args):
        return as_owner("Europe/London", owner_clock.local, *args)
    assert local("2026-12-29T09:00:00") == "2026-12-29T09:00:00+00:00"
    assert local("2027-07-01T09:00") == "2027-07-01T09:00:00+01:00"
    assert local("2027-07-01T09:00", "Asia/Jakarta") == "2027-07-01T09:00:00+07:00"
    for same in ("2027-07-01T09:00:00+02:00", "2027-07-01T09:00:00Z", "2027-07-01", "soon", None, 5):
        assert local(same) == same
    assert as_owner(None, owner_clock.local, "2027-07-01T09:00") == "2027-07-01T09:00"
    assert not any(owner_clock.valid(bad) for bad in (None, "", "Mars/Olympus", "../etc/passwd", 7))


def test_a_timer_shows_the_owners_time():
    due = datetime(2026, 12, 29, 1, 0, tzinfo=timezone.utc)
    timer = dict(id="t", state="scheduled", reason=None, note="n", next_due_at=due, last_fired_at=None,
                 occurrence_index=0, every_seconds=None)
    timer = {**{k: None for k in ("until_at", "max_fires", "run_kind", "run_id")}, **timer}
    assert as_owner("Asia/Jakarta", wake_surface.timer_view, timer)["next_due_at_local"] == "2026-12-29T08:00:00+07:00"
    assert "next_due_at_local" not in as_owner(None, wake_surface.timer_view, timer)


@pytest.mark.parametrize("face", ["assistant", "planner", "researcher"])
def test_the_card_uses_the_shared_calendar_when_the_turn_has_it(lane, monkeypatch, face):  # noqa: F811
    import core.faces.prompt as prompt
    configure(lane, "c")
    registry = FaceRegistry()
    monkeypatch.setattr("core.faces.registry.get_default_registry", lambda: registry)
    monkeypatch.setattr(prompt, "installation_context", lambda *a: "install")

    def messages(tools):
        tools = {t.name: t for t in tools}
        return prompt.interactive_messages([{"role": "user", "content": "hi"}], face, "claude_code",
                                           surface=ToolSurface(face, "claude_code", tuple(tools.values()), {}, tools))

    def card(tools):
        return json.loads(messages(tools)[1]["content"].split("\n", 1)[1])
    shared, old = card(WORK_TOOLS), card([NATIVE_TOOLS["get_server_time"]])
    rules = shared["shared_work"]
    assert "work_read first, then work_change" in rules["use"] and "Under Needs you".lower() in rules["result"].lower()
    assert "linked phone" in rules["remind"] and "Without remind nothing rings" in rules["remind"]
    assert "Add to Tasks" not in json.dumps(shared) and "shared_work" not in old
    if face != "researcher":
        assert "calendar" not in shared["action_suggestions"]
        assert "PC app" in old["action_suggestions"]["calendar"]["authority"]
        assert messages(WORK_TOOLS)[-1]["content"] == "install"
    sent = messages(WORK_TOOLS)
    # Everything above it, the chat included, keeps its prompt cache when the day changes.
    assert [m["content"].startswith("Owner's date: ") for m in sent].index(True) > [m["role"] for m in sent].index("user")
    assert {folder_of(t.name) for t in WORK_TOOLS} == {"calendar"}
