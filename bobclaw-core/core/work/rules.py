"""Pure rules from the frozen shared work contract v1."""

from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

UTC, DAY = timezone.utc, timedelta(days=1)


def change(now, base, wanted, revision=None, seen=None):
    """now: the item today, at `revision`. seen: the revision the app sent, or null. base: the item at `seen`, null when the log no
    longer goes back that far. wanted: only the fields to change ("done" as true or false, "agent.task" for a part of agent).
    Nobody changed the item since, or no revision was sent: nothing to compare. One clash and nothing is saved."""
    if seen in (None, revision):
        base = now
    clash = [f for f, v in wanted.items() if now.get(f) != v and (base is None or now.get(f) != base.get(f))]
    return {"conflict": clash} if clash else {"set": {f: v for f, v in wanted.items() if now.get(f) != v}}


def undo(now, before, after):
    """Put back what one change changed, where it still holds. "deleted" is a field like any other, so undoing a
    create deletes and undoing a delete brings back. A board move is one field, {column, before_id}, put back with place().
    May be repeated: what is already back is neither set nor left. Refused only when set is empty and left is not."""
    touched = [f for f in after if before.get(f) != after[f]]
    return {
        "set": {f: before.get(f) for f in touched if now.get(f) == after[f]},
        "left": [f for f in touched if now.get(f) not in (after[f], before.get(f))],
    }


# ---------------------------------------------------------------- board
COLUMNS = ["backlog", "planned", "in_progress", "review", "done"]


def place(columns, card, to, before=None, loose=()):
    """Put a card in a column, above `before`; at the end when `before` is null or no longer there. loose: the never
    placed cards in the order they are drawn below Backlog; dropping above one of them places those before it too."""
    if to == "backlog" and before in loose:
        columns = {**columns, "backlog": columns.get("backlog", []) + list(loose[: loose.index(before) + 1])}
    if before == card and card in columns.get(to, []):
        return columns
    out = {c: [i for i in columns.get(c, []) if i != card] for c in COLUMNS}
    out[to].insert(out[to].index(before) if before in out[to] else len(out[to]), card)
    return out


# ---------------------------------------------------------------- time
def at(text):
    return datetime.fromisoformat(text)


def iso(moment, zone):
    return moment.astimezone(ZoneInfo(zone)).isoformat(timespec="seconds")


def day_start(day, zone):
    return datetime.combine(day, time(), ZoneInfo(zone)).astimezone(UTC)


def begins(entry):
    """First day and clock time in the entry's own zone. The moment wins when offset and zone disagree. fold=0: of a
    time that comes twice, the first."""
    if len(entry["start"]) == 10:
        return date.fromisoformat(entry["start"]), None  # all day
    local = at(entry["start"]).astimezone(ZoneInfo(entry["zone"]))
    return local.date(), local.time().replace(fold=0)


def occurs(entry, day):
    first, _ = begins(entry)
    repeat, every = entry.get("repeat") or "none", entry.get("every") or 1
    if day < first or (entry.get("until") and day > date.fromisoformat(entry["until"])):
        return False
    days, months = (day - first).days, (day.year - first.year) * 12 + day.month - first.month
    return (
        day == first
        or {
            "none": False,
            "daily": days % every == 0,
            "weekdays": day.weekday() < 5,
            "weekly": days % (7 * every) == 0,
            "monthly": day.day == first.day and months % every == 0,
        }[repeat]
    )


def occurrences(entry, first, last, zone):
    """Every time the entry touches the days first..last of the person looking (zone). Repeats keep their clock time
    across a clock change; a time the clock skips moves forward, a time it repeats is used once, the first. The first
    time is always exactly `start`. All day is the same day everywhere, and its reminder follows the viewer's clock."""
    lo, hi, (start, clock) = day_start(first, zone), day_start(last + DAY, zone), begins(entry)
    out, day, remind = [], first - (2 + entry["minutes"] // 1440) * DAY, entry.get("remind")
    while day <= last + 2 * DAY:
        if occurs(entry, day):
            early = timedelta(minutes=remind or 0)
            if clock is None:
                inside, ring = (
                    first <= day <= last,
                    (datetime.combine(day, time()) - early).replace(tzinfo=ZoneInfo(zone)),
                )
            else:
                a = (
                    at(entry["start"])
                    if day == start
                    else datetime.combine(day, clock, ZoneInfo(entry["zone"])).astimezone(UTC)
                )
                b = a + timedelta(minutes=entry["minutes"])
                inside, ring = a < hi and (b > lo or a >= lo), a - early
            if inside:
                out.append(
                    {
                        "date": day.isoformat(),
                        "start": iso(a, zone) if clock else day.isoformat(),
                        "end": iso(b, zone) if clock else None,
                        "remind_at": None if remind is None else iso(ring, zone),
                    }
                )
        day += DAY
    return out


# ---------------------------------------------------------------- calendar and Today
RUN = {
    "completed": "finished",
    "needs_you": "needs_you",
    "paused": "paused",
    "cancelled": "stopped",
    "stopped": "stopped",
    "failed": "failed",
    "expired": "failed",
    "blocked": "failed",
    "unknown": "failed",  # did not finish
    "replied": "finished",
    "interrupted": "failed",
    "suppressed": "stopped",
    "claimed": "working",
}  # Bob woke himself
OVER, RESTING = {"finished", "failed", "stopped"}, {"paused", "needs_you"}


def item(kind, row, **more):
    keys = (
        "title",
        "who",
        "face_id",
        "conversation_id",
        "project_id",
        "project_name",
        "run_id",
        "proposal_id",
        "run_kind",
        "text",
        "activity",
    )
    return {
        "kind": kind,
        "id": row["id"],
        "date": None,
        "start": None,
        "end": None,
        "state": None,
        "remind_at": None,
        **{k: row.get(k) for k in keys},
        **more,
    }


def entry_state(i, zone, now):
    """i: an entry's item. Apps work this out again each minute, also offline, with the phone's own zone. An agent entry is
    due from its start until the end of that day where the person is, and at least 12 hours when it has a clock time."""
    if i["run_id"]:
        return "ran"
    if i["proposal_id"]:
        return "waiting"
    day = str(now.astimezone(ZoneInfo(zone)).date())
    if i["end"]:
        come, over = at(i["start"]) <= now, at(i["end"]) <= now
    else:
        come, over = i["start"] <= day, i["start"] < day
    if i["who"] == "person" or not come:
        return "past" if over else "planned"
    if not i["end"]:
        return "past" if over else "due"
    return (
        "due"
        if iso(at(i["start"]), zone)[:10] == day or now - at(i["start"]) < timedelta(hours=12)
        else "past"
    )


def calendar(data, first, last, zone, now):
    """data: entries, entry_runs (what Run now started, by entry and date), tasks, runs, timers, chats as the server holds them.
    A run's ended_at: when it first reached an end state, or when it stopped to rest. Returns sorted items for first..last."""
    lo, hi, today_ = (
        day_start(first, zone),
        day_start(last + DAY, zone),
        now.astimezone(ZoneInfo(zone)).date(),
    )

    def inside(start, end=None):
        if len(start) == 10:
            return first <= date.fromisoformat(start) <= last
        a = at(start)
        b = at(end) if end else a
        return a < hi and (b > lo or a >= lo)

    out, started = [], {(r["entry_id"], r["date"]): r for r in data.get("entry_runs", [])}
    for e in data.get("entries", []):
        for o in occurrences(e, first, last, zone):
            run = started.get((e["id"], o["date"]), {})
            i = item("entry", e, **o, run_id=run.get("run_id"), proposal_id=run.get("proposal_id"))
            out.append({**i, "state": entry_state(i, zone, now)})
    for t in data.get("tasks", []):
        if t["due"] and inside(t["due"]):
            out.append(item("task", t, who="person", start=t["due"], state=task_state(t, zone, now)))
    for r in data.get("runs", []):
        state = RUN.get(r["status"], "failed" if r["ended_at"] else "working")
        end = (r["ended_at"] or r["started_at"]) if state in OVER | RESTING else None
        if inside(r["started_at"], end or now.isoformat()) or state in RESTING and first <= today_ <= last:
            out.append(
                item(
                    "run",
                    r,
                    who="agent",
                    start=iso(at(r["started_at"]), zone),
                    end=end and iso(at(end), zone),
                    state=state,
                )
            )
    for t in data.get("timers", []):
        if inside(t["next_due_at"]):
            out.append(item("timer", t, who="agent", start=iso(at(t["next_due_at"]), zone), state=t["state"]))
    return sorted(out, key=lambda i: order(i, zone))


def order(i, zone):
    whole = len(i["start"]) == 10
    return (
        i["start"] if whole else iso(at(i["start"]), zone)[:10],
        not whole,
        0 if whole else at(i["start"]).timestamp(),
        i["title"],
        i["id"],
    )


def task_state(task, zone, now):
    if task["done_at"]:
        return "done"
    due = task["due"]
    if not due:
        return "open"
    late = due < str(now.astimezone(ZoneInfo(zone)).date()) if len(due) == 10 else at(due) < now
    return "late" if late else "open"


def dots(data, first, last, zone, now):
    """The dots under each day: you, and agents or tasks."""
    out = []
    for n in range((last - first).days + 1):
        d = first + n * DAY
        items = calendar(data, d, d, zone, now)
        own = [i for i in items if i["kind"] == "entry" and i["who"] == "person"]
        out.append({"date": str(d), "you": bool(own), "agents": len(items) > len(own)})
    return out


def today(data, day, zone, now, week_from=None):
    """The whole Today screen for one day. week_from: the first of the seven days in the week strip."""
    lo, hi = day_start(day, zone), day_start(day + DAY, zone)
    items = calendar(data, day, day, zone, now)
    week = dots(data, week_from or day, (week_from or day) + 6 * DAY, zone, now)
    ended = [i["state"] for i in items if i["kind"] == "run" and i["end"] and lo <= at(i["end"]) < hi]
    if day == now.astimezone(ZoneInfo(zone)).date():
        have = {i["id"] for i in items if i["kind"] == "task"}
        items += [
            item("task", t, who="person", start=t["due"], state="late")
            for t in data.get("tasks", [])
            if t["id"] not in have and task_state(t, zone, now) == "late"
        ]
        items += [
            item("chat", c, who="agent", start=iso(at(c["since"]), zone), state="working")
            for c in data.get("chats", [])
        ]
        items.sort(key=lambda i: order(i, zone))
    bars = []
    for (
        i
    ) in items:  # no bar: all day, a started entry (its run has one), what ended or rested before this day
        if (
            len(i["start"]) == 10
            or i["state"] == "ran"
            or not at(i["start"]) < hi
            or at(i["end"] or i["start"]) < lo
            and (i["end"] or i["kind"] == "task")
        ):
            continue
        going = (
            i["kind"] in ("run", "chat") and not i["end"]
        )  # "to": null means still going, draw it up to now
        end = at(i["end"]) if i["end"] else now if going else at(i["start"])
        bars.append(
            {
                "who": i["who"],
                "face_id": i["face_id"],
                "kind": i["kind"],
                "id": i["id"],
                "state": i["state"],
                "from": iso(max(at(i["start"]), lo), zone),
                "to": None if going and now < hi else iso(min(end, hi), zone),
            }
        )
    return {
        "date": str(day),
        "zone": zone,
        "from": iso(lo, zone),
        "to": iso(hi, zone),
        "week": week,
        "map": bars,
        "earlier": {s: ended.count(s) for s in ("finished", "failed", "stopped")},
        "items": items,
        "total": len(items),
    }


# ---------------------------------------------------------------- moving one PC's files in
BAD_TEXT = "This text has a character Bob cannot keep."


def bad_text(value):
    if isinstance(value, str):
        return "\0" in value or any("\ud800" <= c <= "\udfff" for c in value)
    if isinstance(value, dict):
        return any(bad_text(k) or bad_text(v) for k, v in value.items())
    if isinstance(value, list):
        return any(map(bad_text, value))
    return False


def move_in(files, server):
    """files: {zone, calendar, board, library} as the PC has them, any of the three. server, all of this person only: {ids: every id
    ever held, deleted ones too, projects: {id: column or null}, pages: {project id: library entry that opens its page}}.
    What the server has always wins, so running it twice changes nothing. Something missing gets its default, something wrong
    is skipped with the reason. A missing created_at becomes the time of the import."""
    entries, entry_runs, apps, kept, skipped, taken, zone = [], [], [], [], [], set(), files["zone"]
    ZoneInfo(zone)  # an unknown zone is refused (422) before anything moves

    def skip(kind, i, why):
        skipped.append({"kind": kind, "id": i, "why": why})

    def usable(kind, row):
        i = row.get("id") if isinstance(row, dict) else None
        if not isinstance(i, str) or not 0 < len(i) <= 80:
            skip(kind, None, "It has no usable id.")
        elif i in taken:
            skip(kind, i, "It is in the file twice.")
        elif i in server["ids"]:
            kept.append({"kind": kind, "id": i})
        else:
            return True

    def pick(row, key, default, *allowed):
        value = row.get(key) or default
        if isinstance(value, str):
            value = value.strip() or default
        if type(value) is not type(default) or allowed and value not in allowed:
            raise ValueError(key)
        return value

    for r in files.get("calendar") or []:
        if not usable("calendar", r):
            continue
        try:
            day, clock, agent = date.fromisoformat(r["date"]), r.get("start"), r.get("agent")
            if agent is not None and not isinstance(agent, dict) or not 0 <= pick(r, "minutes", 0) <= 10080:
                raise ValueError
            row = {
                "id": r["id"],
                "title": pick(r, "title", "Untitled"),
                "who": pick(r, "who", "person", "person", "agent"),
                "start": iso(
                    datetime.combine(day, time.fromisoformat(clock), ZoneInfo(zone)).astimezone(UTC), zone
                )
                if clock
                else str(day),
                "zone": zone,
                "minutes": pick(r, "minutes", 0),
                "repeat": pick(r, "repeat", "none", "none", "daily", "weekdays", "weekly", "monthly"),
                "every": 1,
                "until": None,
                "remind": None,
                "notes": pick(r, "notes", ""),
                "agent": agent,
                "created_at": r.get("created_at"),
            }
            runs = [
                {"entry_id": r["id"], "date": x["date"], "run_id": x["run_id"]} for x in r.get("runs") or []
            ]
        except (KeyError, TypeError, ValueError, OverflowError):
            skip("calendar", r["id"], "This entry could not be read.")
            continue
        if bad_text([row, runs]):
            skip("calendar", r["id"], BAD_TEXT)
            continue
        taken.add(r["id"])
        entries.append(row)
        entry_runs += runs
    for r in (
        files.get("library") or []
    ):  # command, folder, sketch and launch count stay on that PC, under the same id
        if not usable("app", r):
            continue
        project = (
            r["project_id"]
            if isinstance(r.get("project_id"), str) and r["project_id"] in server["projects"]
            else None
        )
        if (
            r.get("launch") == "open_result" and project in server["pages"]
        ):  # another PC saved the same page before
            kept.append({"kind": "app", "id": r["id"], "same_as": server["pages"][project]})
            continue
        try:
            row = {
                "id": r["id"],
                "name": pick(r, "name", "Untitled"),
                "kind": pick(r, "kind", "app", "app", "workflow", "tool"),
                "status": pick(r, "status", "ready", "planned", "building", "ready", "retired"),
                "summary": pick(r, "summary", ""),
                "project_id": project,
                "has_command": bool(r.get("command")),
                "created_at": r.get("created_at"),
                "used_at": r.get("last_launched"),
            }
        except (TypeError, ValueError):
            skip("app", r["id"], "This entry could not be read.")
            continue
        if bad_text(row):
            skip("app", r["id"], BAD_TEXT)
            continue
        taken.add(r["id"])
        apps.append(row)
    board, cards = files.get("board") or {}, []
    columns = board.get("columns") or {}
    for i in dict.fromkeys(
        [i for i in board.get("order") or [] if isinstance(i, str) and i in columns] + list(columns)
    ):
        column = "in_progress" if columns[i] == "doing" else columns[i]
        if i not in server["projects"]:
            skip("board", i, "That project is gone.")
        elif server["projects"][i]:
            kept.append({"kind": "board", "id": i})
        elif column not in COLUMNS:
            skip("board", i, "That column is not known.")
        else:
            cards.append({"id": i, "column": column})  # each goes to the end of its column, in this order
    return {
        "calendar": entries,
        "entry_runs": entry_runs,
        "library": apps,
        "board": cards,
        "kept": kept,
        "skipped": skipped,
    }
