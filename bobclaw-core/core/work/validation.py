import re
from datetime import date, datetime, timedelta
from urllib.parse import urlsplit
from uuid import UUID
from zoneinfo import ZoneInfo

from .rules import COLUMNS, begins

TABLES = {"task": "work_tasks", "app": "work_library", "calendar": "work_entries"}
PRIORITIES = ("high", "medium", "low")
DEFAULTS = {
    "project": dict(
        name="", description=None, instructions=None, priority=None, default_face_id=None, default_backend=None
    ),
    "task": dict(title="", notes="", due=None, done=False, project_id=None, conversation_id=None),
    "app": dict(
        name="",
        kind="app",
        status="ready",
        summary="",
        icon=None,
        project_id=None,
        has_command=False,
        url=None,
        page=None,
    ),
    "calendar": dict(
        title="",
        who="person",
        start=None,
        zone=None,
        minutes=0,
        repeat="none",
        every=1,
        until=None,
        remind=None,
        notes="",
        agent=None,
        conversation_id=None,
        project_id=None,
    ),
}
AGENT = dict(team=None, workflow=None, task="", max_calls=50)
# What a refused change is told, so that the next try is right.
ALLOWED = {
    "project": "A project can be: create, change, move, merge, delete (archives it), restore or undo. Fields: name, "
    "description, instructions, priority (high, medium, low or none), column (backlog, planned, in_progress, review or "
    "done), before_id. merge also needs into, the id of the project that id goes into. undo with an id takes back the last "
    "change to that project, wherever it was made; for a merge, use the id of the archived project.",
    "task": "A task can be: create, change, move, delete or undo. Fields: title, notes, due, done, project_id, "
    "conversation_id, before_id.",
    "calendar": "A calendar entry can be: create, change, delete or undo. Fields: title, start, zone, minutes, repeat, "
    "every, until, remind, notes, who, agent, project_id, conversation_id.",
    "app": "An app can be: create, change, delete or undo. Fields: name, kind, status, summary, icon, project_id, "
    "url (the address of a website), page_html (a whole web page as text), page_file (an .html file on the PC). "
    "An app has a url or a page.",
}


class Problem(Exception):
    def __init__(self, status, code, detail, **extra):
        super().__init__(detail)
        self.status = status
        self.body = dict(error=dict(code=code, detail=detail), **extra)


def missing():
    raise Problem(404, "not_found", "This was deleted or never existed.")


def invalid(field, detail="Check this value and try again."):
    raise Problem(422, "invalid_args", detail, field=field)


def identifier(value, field="id"):
    if not isinstance(value, str) or not 1 <= len(value) <= 80 or "\0" in value:
        invalid(field, "Choose a valid item.")
    return value


def uuid(value):
    try:
        return UUID(str(value))
    except ValueError:
        return None


def canonical(value):
    """A project id as the database writes it. In capitals it is the same id."""
    return str(uuid(value) or value)


def zone(value):
    try:
        ZoneInfo(value)
    except (ValueError, TypeError, KeyError):
        invalid("zone", "The time zone is not known.")
    return value


def day(value, field="date"):
    try:
        d = date.fromisoformat(value)
        if str(d) == value:
            return d
    except (ValueError, TypeError):
        pass
    invalid(field, "That date does not exist.")


def web_address(value):
    """The address as Bob keeps it. Without http:// or https:// in front it is https, as in a browser."""
    text = value.strip() if isinstance(value, str) else value
    if text in (None, ""):
        return None
    try:
        whole = re.match("https?://", text, re.I)
        text = text if whole else "https://" + text
        parts = urlsplit(text)
        host, _ = parts.hostname or "", parts.port
        labels = [host] if ":" in host else host.removesuffix(".").split(".")
        if (
            not (whole or len(labels) > 1)
            or any(not x or any(c.isascii() and not c.isalnum() and c not in "-_:" for c in x) for x in labels)
            or parts.username is not None
            or " " in text
            or text.endswith(("…", "..."))  # somebody cut it
            or not text.isprintable()
            or len(text) > 2000
        ):
            raise ValueError
        return parts.geturl()
    except (TypeError, ValueError):
        raise Problem(
            422, "url_not_valid", "This is not a web address. Paste the whole link.", field="url"
        ) from None


def site(url):
    return urlsplit(url).netloc.lower().removeprefix("www.")


def found_address(text):
    """The web address a text names, when it names exactly one."""
    found = {}
    for match in re.findall(r"(?:https?://|\bwww\.)[^\s<>\"'`]+", text, re.I):
        address = match.rstrip(".,;:!?*_]}" + ("" if "(" in match else ")"))
        try:
            found[address.rstrip("/")] = web_address(address)
        except Problem:
            continue
    return next(iter(found.values())) if len(found) == 1 else None


def moment(value, field, whole=True):
    if whole and isinstance(value, str) and len(value) == 10:
        return day(value, field)
    try:
        if not re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d(?::\d\d(?:\.\d+)?)?(?:Z|[+-]\d\d:\d\d)", value):
            raise ValueError
        return datetime.fromisoformat(value)
    except (ValueError, TypeError):
        invalid(field, "That date does not exist.")


def column(value):
    if not isinstance(value, str) or value not in COLUMNS:
        invalid("column", "Choose Backlog, Planned, In progress, Review or Done.")


def flatten(data):
    result = dict(data)
    agent = result.pop("agent", None)
    if agent is not None:
        if not isinstance(agent, dict):
            invalid("agent")
        result.update({"agent." + k: v for k, v in agent.items()})
    return result


def expand(data):
    fields = {k: v for k, v in data.items() if not k.startswith("agent.")}
    agent = {k[6:]: v for k, v in data.items() if k.startswith("agent.") and v is not None}
    if agent:
        fields["agent"] = agent
    return fields


async def validate(store, kind, data, fields, *, imported=False):
    for key in fields:
        if key not in DEFAULTS[kind] and not (
            kind == "calendar" and key.startswith("agent.") and (imported or key[6:] in AGENT)
        ):
            invalid(key)
    if kind == "project":
        for key in fields:
            if data[key] is not None and not isinstance(data[key], str):
                invalid(key)
        if data["priority"] not in (None, *PRIORITIES):
            invalid("priority", "Choose high, medium, low or none.")
    for key, n in (("title", 200), ("name", 200), ("summary", 500), ("notes", 10000)):
        if key in data and key in fields:
            value = data[key]
            if not isinstance(value, str) or (not imported and len(value) > n):
                invalid(key)
    for key in ("title", "name"):
        if key in data and not data[key].strip():
            invalid(key, "Give it a title." if key == "title" else "Give it a name.")
    for key, table, label in (
        ("project_id", "projects", "project"),
        ("conversation_id", "conversations", "chat"),
    ):
        if key in fields and data.get(key) is not None:
            ref = uuid(data[key])
            if not ref or not await store.conn.fetchval(
                f"SELECT id FROM {table} WHERE id=$1 AND user_id=$2 AND NOT is_archived FOR SHARE",
                ref,
                store.owner,
            ):
                invalid(key, f"That {label} was not found.")
            data[key] = str(ref)
    if kind == "task":
        if type(data["done"]) is not bool:
            invalid("done")
        if data["due"] is not None:
            moment(data["due"], "due")
    if kind == "app":
        if type(data["has_command"]) is not bool:
            invalid("has_command")
        if data["icon"] is not None and not isinstance(data["icon"], str):
            invalid("icon")
        if data["kind"] not in ("app", "workflow", "tool"):
            invalid("kind")
        if data["status"] not in ("planned", "building", "ready", "retired"):
            invalid("status")
        page = data["page"]
        if page is not None and not (
            isinstance(page, dict)
            and page.keys() == {"version", "sha256", "size", "at"}
            and type(page["version"]) is type(page["size"]) is int
            and isinstance(page["at"], str)
            and isinstance(page["sha256"], str)
            and re.fullmatch("[0-9a-f]{64}", page["sha256"])
        ):
            invalid("page")
    if kind == "calendar":
        zone(data["zone"])
        start = moment(data["start"], "start")
        if data["until"] is not None and day(data["until"], "until") < begins(data)[0]:
            invalid("until", "Choose the first day or a later date.")
        if data["repeat"] not in ("none", "daily", "weekdays", "weekly", "monthly"):
            invalid("repeat")
        if data["who"] not in ("person", "agent"):
            invalid("who")
        for key, lo, hi in (("minutes", 0, 10080), ("every", 1, 99)):
            if type(data[key]) is not int or not lo <= data[key] <= hi:
                invalid(key)
        if data["remind"] is not None:
            if type(data["remind"]) is not int:
                invalid("remind")
            try:
                start - timedelta(minutes=data["remind"])
            except OverflowError:
                invalid("remind")
        if not imported:
            agent = data["agent"] or {}
            for k in ("team", "task"):
                if agent.get(k) is not None and not isinstance(agent[k], str):
                    invalid("agent." + k)
            if "agent.task" in fields and len(agent.get("task", "")) > 20000:
                invalid("agent.task")
            if "max_calls" in agent and type(agent["max_calls"]) is not int:
                invalid("agent.max_calls")
            wf = agent.get("workflow")
            if wf is not None and (not isinstance(wf, dict) or not isinstance(wf.get("id"), str)):
                invalid("agent.workflow")
