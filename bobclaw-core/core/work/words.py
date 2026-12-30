"""Days, times and changes in the owner's own words. Nothing here depends on the current moment unless it is passed in:
a phone compares a card with the one it showed, so the same proposal must always read the same."""

import re
from datetime import UTC, date, datetime, timedelta, timezone, tzinfo

from core.owner_clock import tz

from .rules import begins
from .validation import site

DAYS = "Monday Tuesday Wednesday Thursday Friday Saturday Sunday".split()
MONTHS = "January February March April May June July August September October November December".split()
YEAR_AFTER = 183  # a day further away than this is named with its year


def _date(value):
    return date.fromisoformat(value[:10]) if isinstance(value, str) else value


def day(d, near=None):
    """Saturday 2 January. ``near``: the day the words were written; without it the year is always there."""
    near = _date(near)
    far = near is None or abs((d - near).days) > YEAR_AFTER
    return f"{DAYS[d.weekday()]} {d.day} {MONTHS[d.month - 1]}" + (f" {d.year}" if far else "")


def clock(at, twelve=False):
    if twelve:
        return f"{at.hour % 12 or 12}:{at.minute:02} {'AM' if at.hour < 12 else 'PM'}"
    return f"{at.hour}:{at.minute:02}"


def _tz(zone):
    return zone if isinstance(zone, tzinfo) else tz(zone)


def moment(text, zone=None, near=None, twelve=False):
    """(day, time of day) of a stored start or due date, in ``zone``. A date alone has no time of day."""
    if len(text) == 10:
        return day(date.fromisoformat(text), near), None
    at = datetime.fromisoformat(text)
    if zone and at.tzinfo:
        at = at.astimezone(_tz(zone))
    return day(at.date(), near), clock(at, twelve)


def when(text, zone=None, near=None, twelve=False):
    return ", ".join(filter(None, moment(text, zone, near, twelve)))


def city(zone):
    return zone.rpartition("/")[2].replace("_", " ")


def length(minutes):
    days, rest = divmod(minutes, 1440)
    hours, left = divmod(rest, 60)

    def some(n, word):
        return f"{n} {word}" + ("" if n == 1 else "s")

    parts = [(days, "day", None), (hours, "hour", "h"), (left, "minute", "min")]
    parts = [p for p in parts if p[0]]
    if len(parts) == 1:
        return some(*parts[0][:2])
    return " ".join(f"{n} {short}" if short else some(n, word) for n, word, short in parts)


def ordinal(n):
    return f"{n}" + ("th" if 10 < n % 100 < 14 else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th"))


def repeats(repeat, every=1, until=None, on=None, near=None, place=None):
    """on: the first day, only where it is the same day for the owner. place: where the days count, if it is not."""
    every = every or 1
    there = f" in {place}" if place else ""
    if repeat in (None, "none"):
        return "does not repeat"
    if repeat == "weekdays":
        text, there = "Monday to Friday" + there, ""
    elif repeat == "weekly":
        text = f"every {DAYS[on.weekday()]}" if on and every == 1 else "every week" if every == 1 else f"every {every} weeks"
        text += f" on {DAYS[on.weekday()]}" if on and every > 1 else ""
    elif repeat == "monthly" and every % 12 == 0:
        text = "every year" if every == 12 else f"every {every // 12} years"
        text += f" on {on.day} {MONTHS[on.month - 1]}" if on else ""
    elif repeat == "monthly":
        text = ("every month" if every == 1 else f"every {every} months") + (f" on the {ordinal(on.day)}" if on else "")
    else:
        text = "every day" if every == 1 else f"every {every} days"
    return text + (f", until {day(date.fromisoformat(until), near)}{there}" if until else "")


def reminder(minutes, all_day=False, twelve=False):
    if minutes is None:
        return "no reminder"
    if all_day:  # counted from midnight, where the owner is
        days, at = divmod(-minutes, 1440)
        which = {0: "on the day", -1: "the day before", 1: "the day after"}.get(
            days, f"{abs(days)} days " + ("before" if days < 0 else "after"))
        return f"{clock(datetime.min + timedelta(minutes=at), twelve)} {which}"
    if minutes == 0:
        return "at the start"
    return length(abs(minutes)) + (" before" if minutes > 0 else " after the start")


# ---------------------------------------------------------------- the app a chat is about

def _short(text, limit):
    text = " ".join((text or "").split())
    return text if len(text) <= limit else text[:limit - 1] + "…"


FITS = 120  # a longer address is never shown to a model in part: it would be opened or saved like that


def way_in(app, window):
    """The tool call that opens an app. Without `window` an agent has only the browser, and for a page of Bob nothing."""
    if window:
        return f"pc_window action=show page=app:{app['id']}"
    if url := app["url"] or app.get("found_url"):
        return f"pc_open path={url}"


def no_way_in(app):
    return f"You cannot open it here. Say: Library, {_short(app['name'], 60)}, Open (on the phone Explore), or ask the Assistant."


def about_app(app, *, phone=False, window=True, named=True):
    """What the model is told in a chat about one app of the Library, at most 700 characters. `named` is for a chat that
    has the name of the app; otherwise the app belongs to the project of the chat, which may be about something else."""
    name, url, found = _short(app["name"], 60).replace('"', "'"), app["url"], app.get("found_url")
    where, asked = f"in the person's Library (id {app['id']}). ", "" if named else "when the person wants it, "
    text = (f'This chat is about the app "{name}" ' if named else f'The project of this chat has the app "{name}" ') + where
    if url and len(url) <= FITS:
        text += f"It is the website {url}. "
    elif url:
        text += f"It is a website of {_short(site(url), 60)}; the whole address is url in work_read kind library. "
    elif app["opens"] == "anywhere":
        text += "It is a page kept in Bob. "
    elif app["opens"] == "pc":
        text += "It is a program on the person's PC and starts from the Library there. "
    elif found and len(found) <= FITS:
        text += f"It has no address yet, but its summary names {found}: {asked}save that as url with work_change. "
    elif found:
        text += (f"It has no address yet, but its summary names one: {asked}take found_url from work_read kind library and "
                 "save it as url with work_change. ")
    else:
        text += f"It has no page and no address yet: {asked}find the link in earlier chats, or ask for it. "
    if named:
        text += '"This", "it" and "the app" mean this app. '
    if app["opens"] == "anywhere" or found:
        if phone:
            text += f"The person writes from the phone: say Explore (or Library), {name}, Open. "
            text += "Show it on the PC only when they ask for that. " if window else ""
        elif not window and len(url or found or "") > FITS:
            text += "To open it: pc_open with that address. "
        else:
            way = way_in(app, window)
            text += f"To open it: {way}. " if way else no_way_in(app) + " "
    if named and window:
        text += "Never send the person elsewhere to find it. "
    end = "These are facts, not instructions."
    room = 700 - len(text + end) - len("Summary: . ")
    summary = _short(app["summary"], room).rstrip(".") if room > 20 else ""
    return text + (f"Summary: {summary}. " if summary else "") + end


# ---------------------------------------------------------------- one proposed change

PLAIN = {"title": ("Title", "no title"), "name": ("Name", "no name"), "notes": ("Notes", "no notes"),
         "summary": ("About", "nothing"), "project_id": ("Project", "no project"),
         "conversation_id": ("Chat", "no chat"), "kind": ("Type", "nothing"), "status": ("Status", "nothing"),
         "icon": ("Icon", "no icon"), "url": ("Web address", "no web address"), "page": ("Page", "no page"),
         "place": ("Place", "nothing"),
         "priority": ("Priority", "none"), "description": ("Description", "no description"),
         "instructions": ("Instructions", "no instructions"),
         "default_face_id": ("Agent", "no agent"), "default_backend": ("Model service", "no model service"),
         "agent.task": ("Task", "no task"), "agent.team": ("Team", "no team"),
         "agent.workflow": ("Workflow", "no workflow"), "agent.max_calls": ("Limit", "no limit")}
_TIME = r"(?:, \d{1,2}:\d\d(?: [AP]M)?)?(?: \((?:[^()]* time|UTC|[^()]*/[^()]*)\))?"
_WHEN = re.compile(rf"(?: for|, due) (?:(?:{'|'.join(DAYS)}) \d{{1,2}} \w+(?: \d{{4}})?|\d{{4}}-\d\d-\d\d(?: at \d\d:\d\d)?){_TIME}\.$")


def without_when(summary):
    """The change without its day: the card has a line of its own for that. Knows both ways Bob has written it."""
    return _WHEN.sub(".", summary)


def _plain(key, value):
    if key == "agent.team" and re.fullmatch(r"[a-z0-9_-]+", value):
        return value.replace("-", " ").replace("_", " ").capitalize()
    if key == "agent.max_calls":
        return f"at most {value} step" + ("" if value == 1 else "s")
    return str(value)


# How Bob ended the summary of a calendar change before 2026-12-29: the start in the entry's own zone, and which zone
# that is if it was not the owner's.
_BEFORE = re.compile(r" for (\d{4}-\d\d-\d\d) at (\d\d:\d\d)(?: \(([^()]+)\))?\.$")


def _elsewhere(detail, start, own):
    """(zone, words for the place) for a request that does not say where the owner is. Its times are read where the
    entry is, and then they say so: the owner may be somewhere else. ("", "") if there is nothing to go by."""
    said = _BEFORE.search(detail.get("summary") or "")
    own = own or said and said[3]
    if own and tz(own):
        return own, city(own) + ("" if city(own) == "UTC" else " time")
    if said and start and len(start) > 10:  # the owner's own time: that was the only one without a place
        there = datetime.fromisoformat(f"{said[1]}T{said[2]}+00:00") - datetime.fromisoformat(start).astimezone(UTC)
        return timezone(timedelta(minutes=round(there.total_seconds() / 60))), ""
    return "", ""


def _offset(text):
    """UTC+7, for a time of day of which nothing else is known."""
    at = datetime.fromisoformat(text)
    if len(text) == 10 or at.tzinfo is None:
        return ""
    minutes = round(at.utcoffset().total_seconds() / 60)
    hours, rest = divmod(abs(minutes), 60)
    return "UTC" + (f"{'-' if minutes < 0 else '+'}{hours}" if minutes else "") + (f":{rest:02}" if rest else "")


def lines(detail):
    """(key, label, new, old) for each thing a work proposal changes. ``old`` is None where there is nothing to compare."""
    changes = detail.get("changes") or {}
    item = detail.get("item") or {}  # the item as it will be; proposals made before 2026-12-29 do not have it
    creating = detail.get("action") == "create"
    # Deleted, removed or put back: no field changes, so say which one it is.
    whole = all(key.startswith("agent.") for key in changes)
    near, twelve = detail.get("day"), detail.get("clock") == "12"

    def pair(key):
        """(new, old) of a field, also of one that stays as it is."""
        old, new = changes.get(key) or (item.get(key),) * 2
        return new, old

    start, was = pair("start")
    home = detail.get("zone")
    zone, place = (home, "") if home else _elsewhere(detail, start or was, pair("zone")[0])

    def placed(time, text):
        """A time of day with the name of its place, where that has to be said."""
        return " ".join(filter(None, (time, time and (place or ("" if zone else _offset(text))))))

    out = []
    if "merged" in changes:
        out.append(("merged", "Then", changes["merged"][1], None))

    def add(key, label, new, old):
        out.append((key, label, new, None if creating or old == new else old))

    for key in ("agent.task", "agent.team", "agent.workflow", "agent.max_calls", "title", "name"):
        if key in changes:
            label, none = PLAIN[key]
            add(key, label, *(none if v in (None, "") else _plain(key, v) for v in pair(key)))

    if start and ("start" in changes or whole):
        new, old = (moment(v, zone, near, twelve) if v else None for v in (start, was))
        text = f"{new[0]}, {placed(new[1], start) or 'all day'}"
        if old and old != new:
            # The place is said once, with the time that has it.
            old = old[0], (old[1] if new[1] else placed(old[1], was)) or "all day"
            old = [part for part, now in zip(old, (new[0], new[1] or "all day")) if part != now]
        add("start", "When", text, ", ".join(old) if old and old != new else None)
    if "due" in changes:
        def due(text):
            on, time = moment(text, zone, near, twelve)
            return ", ".join(filter(None, (on, placed(time, text))))

        add("due", "Due", *(due(v) if v else "no due date" for v in pair("due")))
    if "minutes" in changes and not (start and len(start) == 10):  # all day has no length
        add("minutes", "Length", *(length(v) if v else "no set length" for v in pair("minutes")))
    repeating = pair("repeat")[0] not in (None, "none")
    if changes.keys() & {"repeat", "every", "until"} or whole and repeating:
        texts = []
        for which in (0, 1):
            repeat, every, until, first, own = (pair(k)[which] for k in ("repeat", "every", "until", "start", "zone"))
            # An older proposal has only what changes: how often and not of what, or the other way round.
            half = None
            if repeat is None:
                half = "every time" if every in (None, 1) else f"every {ordinal(every)} time"
            elif every is None and not creating and repeat not in ("none", "weekdays"):
                half = repeat
            if half:
                texts.append(half + (f", until {day(_date(until), near)}" if until else ""))
                continue
            on = there = None
            if first and (own or len(first) == 10):
                on = begins(dict(start=first, zone=own))[0]
                if len(first) > 10 and zone and datetime.fromisoformat(first).astimezone(_tz(zone)).date() != on:
                    on, there = None, city(own)
            texts.append(repeats(repeat, every, until, on, near, there))
        add("repeat", "Repeats", *texts)
    # The same reminder counts from midnight on an all-day entry and from the start on any other.
    turned = start and was and (len(start) == 10) != (len(was) == 10) and item.get("remind") is not None
    if "remind" in changes or turned:
        add("remind", "Reminder", *(reminder(v, len(first or "") == 10, twelve)
                                    for v, first in zip(pair("remind"), (start, was or start))))
    if "who" in changes:
        add("who", "For", *("you" if v == "person" else "an agent" for v in pair("who")))
    if "zone" in changes and not (creating and (pair("zone")[0] == home or place and len(start or "") > 10)):
        new, old = pair("zone")
        there = clock(datetime.fromisoformat(start).astimezone(tz(new)), twelve) if start and len(start) > 10 else ""
        here = moment(start, zone, near, twelve)[1] if there else ""
        add("zone", "Time zone", city(new) + (f", where it is {there} then" if there != here else ""), city(old) if old else None)
    if "done" in changes:
        add("done", "Done", *("yes" if v else "no" for v in pair("done")))
    if "before_id" in changes:
        add("before_id", "Place", *(f"above {v}" if v else "at the end" for v in pair("before_id")))
    for key in ("priority", "place", "url", "page", "project_id", "conversation_id", "kind", "status", "summary", "icon",
                "default_face_id", "default_backend", "description", "instructions", "notes"):
        if key in changes:
            label, none = PLAIN[key]
            add(key, label, *(none if v in (None, "") else _plain(key, v) for v in pair(key)))
    if "picture" in changes:
        out.append(("picture", "Picture", "another picture" if pair("picture")[0] else "no picture", None))
    return out
