"""Owner work tools. Only verified person turns may apply a change immediately."""

import hashlib
import json
import logging
from datetime import datetime
from typing import Literal
from uuid import uuid4

import asyncpg
from langchain_core.tools import tool
from pydantic import BaseModel, ConfigDict, Field

from core import owner_clock
from core.execution import chat_records, owner, timer_context, wake_surface
from core.execution.models import ExecutionError
from core.execution.wake_store import WakeStore
from core.execution.workflow_context import current as workflow_stage
from core.work.rules import BAD_TEXT
from core.work.store import SCOPE, check_action, decode, transaction
from core.work.validation import DEFAULTS, Problem, flatten, invalid, missing, zone
from core.work.views import Views, activity_chats

logger = logging.getLogger(__name__)


class ReadArgs(BaseModel):
    model_config = ConfigDict(populate_by_name=True)
    kind: Literal["board", "tasks", "calendar", "today", "library"]
    start: str | None = Field(None, alias="from")
    to: str | None = None
    date: str | None = None
    zone: str | None = Field(None, description="IANA name; left out, the owner's")
    week_from: str | None = None
    project_id: str | None = None
    done: bool | None = None
    q: str | None = None
    limit: int = 50
    offset: int = 0


async def read(store, kind, query):
    query = dict(query, zone=zone(query.get("zone") or owner_clock.current.get() or "UTC"))
    here = owner_clock.tz(query["zone"])
    if kind == "today":
        query.setdefault("date", str(datetime.now(here).date()))
    chats = await activity_chats(store)
    view = Views(store, chats)
    if kind in ("calendar", "today"):
        answer = await view.calendar(query, today=kind == "today")
    else:
        answer = await view.listed({"tasks": "task", "board": "board", "library": "app"}[kind], query)
    example = {
        "board": dict(kind="project", action="move", id="project-id", fields=dict(column="review")),
        "library": dict(kind="app", action="create", fields=dict(name="Shopping list")),
        "tasks": dict(kind="task", action="create", fields=dict(title="Buy basil")),
    }
    answer["examples"] = [
        example.get(kind)
        or dict(
            kind="calendar",
            action="create",
            fields=dict(
                title="Lunch",
                start=(query.get("from") or query["date"]) + "T12:00:00",
                zone=query["zone"],
                minutes=60,
                remind=10,
            ),
        ),
        dict(kind="task", action="change", id="task-id", fields={"done": True}),
    ]
    answer["stamp"] = hashlib.sha256(
        json.dumps(
            {k: v for k, v in answer.items() if k != "examples"}, sort_keys=True, separators=(",", ":")
        ).encode()
    ).hexdigest()
    answer["now"] = f"{datetime.now(here):%A %Y-%m-%d %H:%M} {query['zone']}"
    return answer


async def proposal_changes(store, kind, action, result):
    """Describe the resolved preview, without copying private PC plan fields."""
    row = await store.undo_target(result["change_id"])
    before, after = decode(row["before_item"]), decode(row["after_item"])
    if action == "create":
        before = flatten(DEFAULTS[kind])

    async def label(key, value):
        if value is None:
            return None
        if key in ("project_id", "conversation_id"):
            source = "name FROM projects" if key == "project_id" else "title FROM conversations"
            return await store.conn.fetchval(
                f"SELECT {source} WHERE id::text=$1 AND user_id=$2", value, store.owner
            ) or ("Archived project" if key == "project_id" else "Untitled chat")
        if key == "before_id":
            return await store.conn.fetchval(
                f"SELECT data->>'title' FROM work_tasks WHERE {SCOPE} AND id=$3", *store.key, value
            )
        if key == "place":
            column = (value["column"] or "backlog").replace("_", " ").capitalize()
            card = store.projects.get(value["before_id"])
            return column + (" before " + card["name"] if card else " at the end")
        if key == "agent.workflow" and isinstance(value, dict):
            name = await store.conn.fetchval(
                """SELECT v.definition->>'name' FROM workflow_heads h JOIN workflow_versions v
                USING(lane,owner,id) WHERE h.lane=$1 AND h.owner=$2 AND h.id=$3
                AND v.revision::text=coalesce($4,h.revision::text)""",
                *store.key,
                value.get("id"),
                str(value["revision"]) if value.get("revision") else None,
            )
            return name or value.get("name") or "Unnamed workflow"
        return value

    changes = {}
    if kind == "calendar":
        for item in (before, after):
            item["agent.workflow"] = item.get("agent.workflow") or item.get("agent.workflow_ref")
            if item.get("agent.task") and item.get("agent.max_calls") is None:
                item["agent.max_calls"] = 50
    plan = {"agent.task", "agent.team", "agent.workflow", "agent.max_calls"}
    for key in before.keys() | after.keys():
        if key == "deleted" or (key.startswith("agent.") and key not in plan):
            continue
        old, new = before.get(key), after.get(key)
        if old != new or (key in plan and new is not None):
            changes[key] = [await label(key, old), await label(key, new)]
    return changes


def completed(result):
    return dict(done=True, **{k: result[k] for k in ("id", "revision", "change_id", "summary", "left")})


async def change(store, may_change, kind, action, id, fields, note):
    check_action(kind, action, fields)
    if action == "create":
        id = id or str(uuid4())
        if kind == "calendar":
            fields = dict(dict(zone=owner_clock.current.get()), **fields)
    fields = {
        k: owner_clock.local(v, fields.get("zone")) if k in ("start", "due") else v for k, v in fields.items()
    }
    change_id = None
    if action == "undo":
        row = await store.conn.fetchrow(
            f"""SELECT change_id,kind,id FROM work_changes c WHERE {SCOPE} AND chat_id=$3
            AND undoes IS NULL AND NOT EXISTS (SELECT FROM work_changes u
                WHERE u.lane=$1 AND u.owner=$2 AND u.undoes=c.change_id)
            ORDER BY revision DESC LIMIT 1""",
            *store.key,
            store.chat,
        )
        if not row:
            missing()
        change_id, kind, id = row["change_id"], row["kind"], row["id"]
    if not isinstance(id, str) or not id:
        invalid("id")
    _, revision = await store.current(kind, id)
    if may_change:
        result = await store.write(kind, action, id, fields, change_id=change_id)
        return completed(result)
    # Validate with exactly the same code and constraints as a real change.
    preview = store.conn.transaction()
    await preview.start()
    try:
        result = await store.write(kind, action, id, fields, change_id=change_id)
        if result["change_id"] is None:
            return completed(result)
        changes = await proposal_changes(store, kind, action, result)
    finally:
        await preview.rollback()
    verb, _, rest = result["summary"].partition(" ")
    proposed = {
        "Added": "Add",
        "Changed": "Change",
        "Moved": "Move",
        "Deleted": "Delete",
        "Marked": "Mark",
        "Restored": "Restore",
        "Removed": "Remove",
        "Undid": "Undo",
        "Updated": "Update",
    }
    summary = proposed.get(verb, verb) + " " + rest
    detail = dict(
        kind=kind,
        action=action,
        id=id,
        fields=fields,
        changes=changes,
        revision=revision,
        note=note,
        summary=summary,
        author=store.author,
        change_id=change_id,
    )
    aid = await store.conn.fetchval(
        """INSERT INTO approvals(user_id,conversation_id,action_type,details)
        VALUES($1,$2,'work_change',$3) RETURNING id""",
        store.owner,
        store.chat,
        json.dumps(detail),
    )
    return dict(
        done=False, waiting=True, approval_id=str(aid), summary="Waiting for you under Needs you. " + summary
    )


async def call(operation, **args):
    from core.tools.delegate import depth
    from core.tools.look import turn_origin
    from core.tools.memory_tools import memory_tool_face_id

    context = timer_context.current.get()
    if (
        not context
        or workflow_stage.get() is not None
        or (operation == "change" and depth.get() > 0)
        or chat_records.POOL is None
    ):
        return dict(done=False, error="Use this in the owner's own conversation.")
    scope = timer_context.scope_from_context(context)
    try:
        if scope.credential_epoch != await owner.current_epoch(scope.lane, scope.owner):
            return dict(done=False, error="Please sign in again.")
        face = memory_tool_face_id.get() or "assistant"
        name = face.replace("_", " ").replace("-", " ").title()
        async with transaction(
            chat_records.POOL,
            scope.lane,
            scope.owner,
            author=dict(kind="agent", name=name),
            chat=scope.conversation_id,
        ) as store:
            await wake_surface.verify_scope(store.conn, WakeStore(), scope)
            chosen = await store.conn.fetchval(
                """SELECT patch->'agents'->($3::text)->>'name' FROM owner_looks
                WHERE lane=$1 AND owner=$2 ORDER BY revision DESC LIMIT 1""",
                scope.lane,
                scope.owner,
                face,
            )
            if chosen:
                store.author["name"] = chosen
            if operation == "read":
                return await read(store, **args)
            return await change(
                store, context.get("may_change") is True and turn_origin.get() != "wake", **args
            )
    except Problem as exc:
        return dict(done=False, **exc.body)
    except asyncpg.DataError:
        return dict(done=False, error=dict(code="invalid_args", detail=BAD_TEXT), field="body")
    except ExecutionError:
        return dict(done=False, error="This conversation is no longer available.")
    except Exception as exc:
        logger.error("Work tool failed (%s)", type(exc).__name__)
        return dict(done=False, error="Bob cannot reach your work right now. Try again in a moment.")


@tool(args_schema=ReadArgs)
async def work_read(kind: str, **query) -> dict:
    """Read the owner's shared calendar, today, tasks, project board or library. calendar needs from and to (YYYY-MM-DD); today can take a date."""
    q = ReadArgs(kind=kind, **query).model_dump(by_alias=True, exclude_none=True)
    q.pop("kind")
    return await call("read", kind=kind, query=q)


@tool
async def work_change(
    kind: str, action: str, id: str | None = None, fields: dict | None = None, note: str = ""
) -> dict:
    """Create, change or delete a task, calendar entry or app, move a project or task, or undo the last change in this chat. Use kind task, calendar, app or project. Send only changed fields. Read first and check whether approval is pending."""
    return await call("change", kind=kind, action=action, id=id, fields=fields or {}, note=note)


WORK_TOOLS = (work_read, work_change)
WORK_NAMES = frozenset(t.name for t in WORK_TOOLS)
