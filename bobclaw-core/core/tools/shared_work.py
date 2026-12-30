"""Owner work tools. Only verified person turns may apply a change immediately."""

import asyncio
import hashlib
import json
import logging
from datetime import UTC, datetime
from typing import Annotated, Literal
from uuid import uuid4

import asyncpg
from langchain_core.tools import tool
from pydantic import BaseModel, BeforeValidator, ConfigDict, Field

from core import owner_clock
from core.execution import chat_records, owner, timer_context, wake_surface
from core.execution.models import ExecutionError
from core.execution.wake_store import WakeStore
from core.execution.workflow_context import current as workflow_stage
from core.work import pages
from core.work.rules import BAD_TEXT
from core.work.store import SCOPE, check_action, decode, transaction
from core.work.validation import ALLOWED, DEFAULTS, Problem, canonical, flatten, invalid, missing, zone
from core.work.views import Views, activity_chats, agent_name
from core.work.words import no_way_in, way_in

logger = logging.getLogger(__name__)


class ReadArgs(BaseModel):
    model_config = ConfigDict(populate_by_name=True)
    kind: Literal["project", "board", "tasks", "calendar", "today", "library"]
    start: str | None = Field(None, alias="from")
    to: str | None = None
    date: str | None = None
    zone: str | None = Field(None, description="IANA name; left out, the owner's")
    week_from: str | None = None
    project_id: str | None = None
    done: bool | None = None
    archived: bool | None = Field(None, description="true: the archived projects")
    q: str | None = None
    limit: int | None = Field(None, description="At most 100; left out, 100 projects or 50 of anything else")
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
        if kind in ("project", "board"):
            query.setdefault("limit", 100)
        archived = kind in ("project", "board") and bool(query.get("archived"))
        answer = await view.listed({"tasks": "task", "library": "app"}.get(kind, kind), query, archived=archived)
        end = answer["offset"] + len(answer["items"])
        if end < answer["total"]:
            answer["more"] = f"This is not the whole list: {end} of {answer['total']}. Read on with offset {end}."
        for row in answer["items"]:
            if "found_url" in row:
                row["hint"] = "Set url to this address with work_change if the person wants to open it."
    project = dict(kind="project", action="change", id="project-id", fields=dict(priority="medium"))
    example = {
        "project": project,
        "board": dict(kind="project", action="move", id="project-id", fields=dict(column="review")),
        "library": dict(
            kind="app", action="create", fields=dict(name="Recipes", url="https://example.com", summary="Our recipes")
        ),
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
        dict(kind="project", action="merge", id="project-id", fields={"into": "other-project-id"})
        if kind == "project"
        else project
        if kind == "board"
        else dict(kind="app", action="change", id="app-id", fields=dict(url="https://example.com"))
        if kind == "library"
        else dict(kind="task", action="change", id="task-id", fields={"done": True}),
    ]
    if query.get("archived") and kind in ("project", "board"):
        answer["examples"] = [dict(kind="project", action=a, id="project-id") for a in ("restore", "undo")]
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
        if kind == "project":
            before["place"] = dict(column=None, before_id=None)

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
        if key == "page":
            return f"a page of {max(1, round(value['size'] / 1024))} KB"
        if key == "place":
            column = (value["column"] or "backlog").replace("_", " ").capitalize()
            card = store.projects.get(value["before_id"])
            return column + (", above " + card["name"] if card else ", at the end")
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
        if key in ("deleted", "merged") or (key.startswith("agent.") and key not in plan):
            continue
        old, new = before.get(key), after.get(key)
        if old != new or (key in plan and new is not None):
            changes[key] = [await label(key, old), await label(key, new)]
    if merged := after.get("merged") or before.get("merged"):
        # Nothing of this is in a field, so the card says it in words.
        moves = "chats, tasks and calendar entries" if merged.get("stay") else "chats, tasks, calendar entries and apps"
        said = f"{merged['name']} comes back with its {moves}."
        if after.get("merged"):
            said = f"{merged['name']} is archived. Its {moves} move to {after['name']}."
        changes["merged"] = [None, " ".join(filter(None, (said, result.get("note"))))]
    # A card also needs what stays: "every 2 weeks" when only the 2 is new, or which day a deleted entry was on.
    kept = ("start", "zone", "minutes", "repeat", "every", "until", "remind")
    item = {k: after.get(k) for k in kept} if kind == "calendar" else None
    return changes, item


def completed(result):
    told = dict(done=True, **{k: result[k] for k in ("id", "revision", "change_id", "summary", "left")})
    return dict(told, note=result["note"]) if "note" in result else told


async def opens(store, kind, id):
    """How this agent shows an app that was just saved, when it has something to show."""
    from core.tools.pc_tools import WINDOW_FACES

    app = next(iter(await Views(store).items(kind, id)), None) if kind == "app" else None
    if not app or app["opens"] != "anywhere":
        return {}
    return {"open": way_in(app, store.author.get("face_id") in WINDOW_FACES) or no_way_in(app)}


async def page_text(kind, action, fields):
    """Take the page out of the fields. It is read and checked here, before anything of the owner's work is held."""
    if kind != "app" or "page_html" not in fields and "page_file" not in fields:
        return None
    text, path = fields.pop("page_html", None), fields.pop("page_file", None)
    if text is None and path is None:
        return None
    if action not in ("create", "change"):
        invalid("action")
    if text is not None and path is not None or fields.get("url"):
        invalid("fields", "Send one of url, page_html and page_file.")
    if text is not None:
        return await pages.whole(text, pages.alone, "page_html")
    from core.tools.pc_tools import invoke

    return await pages.from_pc(path, lambda target: invoke("pc.read", {"path": target}, None))


async def change(store, may_change, kind, action, id, fields, note, *, page=None, clock=None):
    check_action(kind, action, fields)
    if kind == "app" and "page" in fields:
        invalid("page")
    here = owner_clock.current.get()
    if action == "create":
        id = id or str(uuid4())
        if kind == "calendar":
            fields = dict(dict(zone=here), **fields)
    fields = {
        k: owner_clock.local(v, fields.get("zone")) if k in ("start", "due") else v for k, v in fields.items()
    }
    change_id = None
    if action == "undo":
        # A project's id finds its last change wherever it was made, also that it was merged into another.
        row = await store.conn.fetchrow(
            f"""SELECT change_id,kind,id FROM work_changes c WHERE {SCOPE} AND ($4::text IS NULL AND chat_id=$3
                OR kind='project' AND $4 IN (id,after_item->'merged'->>'id'))
            AND undoes IS NULL AND NOT EXISTS (SELECT FROM work_changes u
                WHERE u.lane=$1 AND u.owner=$2 AND u.undoes=c.change_id)
            ORDER BY revision DESC LIMIT 1""",
            *store.key,
            store.chat,
            canonical(id) if kind == "project" and id else None,
        )
        if not row:
            missing()
        change_id, kind, id = row["change_id"], row["kind"], row["id"]
    if not isinstance(id, str) or not id:
        invalid("id")
    now, revision = await store.current(kind, id)
    write_page = None
    if page is not None and bool(now) == (action == "change"):
        fields["page"], write_page = await pages.keep(store, id, page)
    if action == "merge":
        revision = max(revision or 0, (await store.current(kind, fields.get("into")))[1] or 0)
    if kind == "calendar" and action == "change" and now and isinstance(fields.get("start"), str) and "remind" not in fields:
        # A reminder counts from midnight on an all-day entry and from the start on any other, so the old number would
        # mean something else. The same new one as in the apps when a person switches "All day".
        whole = len(fields["start"]) == 10
        if now.get("remind") is not None and whole != (len(now["start"]) == 10):
            fields["remind"] = -540 if whole else 0

    async def write():
        result = await store.write(kind, action, id, fields, change_id=change_id)
        if write_page:
            await write_page()
        back = (await store.current(kind, id))[0].get("page") if action == "undo" and kind == "app" else None
        if back and back != now.get("page") and await asyncio.to_thread(pages.load, store.owner, id, back) is None:
            raise Problem(409, "nothing_to_undo", "Bob no longer keeps that version of the page. Nothing was changed.")
        return result

    if may_change:
        return dict(completed(await write()), **await opens(store, kind, id))
    # Validate with exactly the same code and constraints as a real change.
    preview = store.conn.transaction()
    await preview.start()
    try:
        result = await write()
        if result["change_id"] is None:
            return completed(result)
        changes, item = await proposal_changes(store, kind, action, result)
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
        "Archived": "Archive",
        "Merged": "Merge",
        "Renamed": "Rename",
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
        # For the words on the card. They stay the same on every device and on every read.
        item=item,
        zone=here,
        day=str(datetime.now(owner_clock.tz(here) or UTC).date()),
        clock=clock,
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
        if operation == "change":
            args["fields"] = dict(args["fields"])
            args["page"] = await page_text(args["kind"], args["action"], args["fields"])
        async with transaction(
            chat_records.POOL,
            scope.lane,
            scope.owner,
            author=dict(kind="agent", name=agent_name(face), face_id=face),
            chat=scope.conversation_id,
        ) as store:
            await wake_surface.verify_scope(store.conn, WakeStore(), scope)
            look = await store.conn.fetchrow(
                """SELECT patch->'agents'->($3::text)->>'name' AS name,patch#>>'{thread,clock}' AS clock FROM owner_looks
                WHERE lane=$1 AND owner=$2 ORDER BY revision DESC LIMIT 1""",
                scope.lane,
                scope.owner,
                face,
            )
            if look and look["name"]:
                store.author["name"] = look["name"]
            if operation == "read":
                return await read(store, **args)
            return await change(
                store,
                context.get("may_change") is True and turn_origin.get() != "wake",
                **args,
                clock=look and look["clock"],
            )
    except pages.NotRead as exc:
        return exc.said
    except Problem as exc:
        told = dict(done=False, **exc.body)
        if operation == "change" and (exc.body["error"]["code"] == "invalid_args" or args["action"] == "undo"):
            told["allowed"] = ALLOWED.get(args["kind"], "Use kind project, task, calendar or app.")
        return told
    except asyncpg.DataError:
        return dict(done=False, error=dict(code="invalid_args", detail=BAD_TEXT), field="body")
    except ExecutionError:
        return dict(done=False, error="This conversation is no longer available.")
    except Exception as exc:
        logger.error("Work tool failed (%s)", type(exc).__name__)
        return dict(done=False, error="Bob cannot reach your work right now. Try again in a moment.")


@tool(args_schema=ReadArgs)
async def work_read(kind: str, **query) -> dict:
    """Read the owner's shared projects (kind project), board, calendar, today, tasks or library. calendar needs from and to (YYYY-MM-DD); today can take a date."""
    q = ReadArgs(kind=kind, **query).model_dump(by_alias=True, exclude_none=True)
    q.pop("kind")
    return await call("read", kind=kind, query=q)


def as_fields(value):
    """Models often send an object as its JSON text. That says the same."""
    try:
        return json.loads(value) if isinstance(value, str) else value
    except ValueError:
        return value


@tool
async def work_change(
    kind: str, action: str, id: str | None = None, fields: Annotated[dict | None, BeforeValidator(as_fields)] = None, note: str = ""
) -> dict:
    """Change the owner's work. kind: project, task, calendar or app (in the Library). action: create, change, move, delete or undo; projects also merge (fields.into) and restore. Project fields: name, description, instructions, priority (high, medium, low, none), column. App fields: name, summary, icon, and url (a website) or page_html (a whole page) or page_file (.html on the PC). undo takes back this chat's last change, or with a project's id that project's last change, also one made in an app. Send only changed fields. Read first and check whether approval is pending."""
    return await call("change", kind=kind, action=action, id=id, fields=fields or {}, note=note)


WORK_TOOLS = (work_read, work_change)
WORK_NAMES = frozenset(t.name for t in WORK_TOOLS)
