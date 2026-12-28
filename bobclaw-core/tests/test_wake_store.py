from dataclasses import replace
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
from uuid import uuid4

import pytest

from core.execution import limits
from core.execution.models import ExecutionError
from core.execution.wake_store import TimerSpec, TimerTick, clip_note, timer_payload_digest, timer_tick, turn_message_id


DUE = datetime(2026, 11, 23, 12, 0, 0, 123456, tzinfo=timezone.utc)


def test_timer_tick_one_shot_and_future():
    assert timer_tick(DUE - timedelta(microseconds=1), DUE) == TimerTick(None, DUE)
    assert timer_tick(DUE, DUE) == TimerTick(DUE)
    assert timer_tick(DUE + timedelta(days=10), DUE) == TimerTick(DUE)


def test_timer_tick_repeat_catch_up_and_preserve_anchor():
    latest = DUE + timedelta(seconds=90)
    next_due = DUE + timedelta(seconds=120)
    assert timer_tick(DUE, DUE, every_seconds=30) == TimerTick(DUE, DUE + timedelta(seconds=30))
    assert timer_tick(next_due - timedelta(microseconds=1), DUE, every_seconds=30) == TimerTick(latest, next_due, 3)


def test_timer_tick_count_is_emitted_occurrences():
    now = DUE + timedelta(seconds=90)
    assert timer_tick(now, DUE, every_seconds=30, max_fires=2, occurrence_index=1) == TimerTick(
        now, skipped_ticks=3, reason="max_fires",
    )
    assert timer_tick(now, DUE, every_seconds=30, max_fires=2, occurrence_index=1, pending=True) == TimerTick(
        now, now + timedelta(seconds=30), 3,
    )
    assert timer_tick(now, DUE, every_seconds=30, max_fires=2, occurrence_index=2) == TimerTick(
        None, reason="max_fires",
    )


@pytest.mark.parametrize("reason", ["condition_met", "source_missing"])
def test_timer_tick_run_end_precedes_even_an_overdue_tick(reason):
    assert timer_tick(DUE + timedelta(days=1), DUE, every_seconds=30, run_state=reason) == TimerTick(
        None, reason=reason,
    )


def test_timer_tick_expiry_and_timestamp_overflow():
    until = DUE + timedelta(seconds=30)
    assert timer_tick(until, DUE, every_seconds=30, until_at=until) == TimerTick(
        until, skipped_ticks=1, reason="expired",
    )
    assert timer_tick(until + timedelta(microseconds=1), DUE, every_seconds=30, until_at=until) == TimerTick(
        None, reason="expired",
    )
    assert timer_tick(DUE, DUE, every_seconds=2**63 - 1) == TimerTick(DUE, reason="time_overflow")


def test_timer_payload_digest_keeps_relative_requests_and_normalizes_offsets():
    relative = TimerSpec("ตรวจเวลา", after_seconds=5)
    assert timer_payload_digest(relative) == timer_payload_digest(replace(relative))
    assert timer_payload_digest(relative) != timer_payload_digest(replace(relative, after_seconds=6))
    assert timer_payload_digest(relative) != timer_payload_digest(replace(relative, note="different"))
    absolute = TimerSpec("reminder", at=DUE, every_seconds=30, until_at=DUE + timedelta(days=1))
    offset = timezone(timedelta(hours=7))
    equivalent = replace(absolute, at=DUE.astimezone(offset), until_at=absolute.until_at.astimezone(offset))
    assert timer_payload_digest(absolute) == timer_payload_digest(equivalent)
    assert timer_payload_digest(absolute) != timer_payload_digest(replace(absolute, max_fires=2))
    with pytest.raises(ExecutionError, match="timer_timezone_required"):
        timer_payload_digest(replace(absolute, at=DUE.replace(tzinfo=None)))


def test_wake_turn_message_ids_are_stable_per_segment():
    request = uuid4()
    assert turn_message_id(request, "reply") == turn_message_id(request, "reply")
    assert len({turn_message_id(request, part) for part in ("note", "reply", "pre-wait/1")}) == 3


def test_wake_clip_note_preserves_complete_utf8_characters():
    assert clip_note("A✓B", 0) == ""
    assert clip_note("A✓B", 3) == "A"
    assert clip_note("A✓B", 4) == "A✓"
    assert clip_note("A✓B", 5) == "A✓B"


def test_wake_limits_effective_values_and_inventory(monkeypatch):
    expected = {
        "pending_timers_per_conversation": 128,
        "autonomous_turns_per_hour": 60,
        "autonomous_turns_per_owner_epoch": 200,
        "timer_note_bytes": 2048,
        "turn_note_bytes": 12288,
        "poll_seconds": 1,
        "coalesce_seconds": 2,
        "compose_lease_seconds": 20,
        "retry_attempts": 5,
        "retry_initial_seconds": 30,
        "retry_max_seconds": 900,
        "concurrent_turns_per_lane": 8,
    }
    raw = json.loads(Path(limits.__file__).with_name("limits_inventory.json").read_text(encoding="utf-8"))
    inventory = {item["name"]: item for item in raw if item["name"].startswith("wake.")}
    assert set(inventory) == {"wake." + key for key in expected}
    for key, default in expected.items():
        name, env = "wake." + key, "BOB_WAKE_" + key.upper()
        monkeypatch.delenv(env, raising=False)
        spec = limits.SPECS[name]
        assert limits.value(name) == default
        for field, saved in inventory[name].items():
            assert spec[field] == saved
        assert limits.value(name, {env: str(default + 1)}) == default + 1
        with pytest.raises(ValueError, match=env):
            limits.value(name, {env: "0"})
    monkeypatch.setenv("BOB_WAKE_AUTONOMOUS_TURNS_PER_HOUR", "72")
    entries = {entry["name"]: entry for entry in limits.catalog()["subsystems"]["wake"]}
    assert entries["wake.autonomous_turns_per_hour"]["effective"] == 72
    assert entries["wake.autonomous_turns_per_hour"]["source"]["kind"] == "explicit_setting"
    assert entries["wake.autonomous_turns_per_owner_epoch"]["effective"] == 200
