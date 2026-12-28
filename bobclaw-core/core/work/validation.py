import re
from datetime import date, datetime, timedelta
from uuid import UUID
from zoneinfo import ZoneInfo

from .rules import COLUMNS, begins

TABLES = {"task": "work_tasks", "app": "work_library", "calendar": "work_entries"}
DEFAULTS = {
    "task": dict(title="", notes="", due=None, done=False, project_id=None, conversation_id=None),
    "app": dict(
        name="", kind="app", status="ready", summary="", icon=None, project_id=None, has_command=False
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
    if value not in COLUMNS:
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
