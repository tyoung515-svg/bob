"""Public work projections. Never return a stored agent plan or a run snapshot."""

import asyncio
import re
from collections import defaultdict
from datetime import UTC, datetime, timedelta

from . import rules
from .store import SCOPE, decode
from .validation import (
    AGENT,
    DEFAULTS,
    PRIORITIES,
    TABLES,
    day,
    found_address,
    identifier,
    invalid,
    missing,
    uuid,
    zone,
)

# What came of a decision, by its stored state.
SAID_NO = "You said no, so nothing ran."
BUILDER = {
    "pending": "You said yes, but it has not run.",
    "running": "It is still running.",
    "completed": "It finished without an error.",
    "failed": "It ended with an error.",
    "stopped": "It was stopped. Some of it may already have been done.",
    "unknown": "Bob lost track of this. It may or may not have finished.",
}
PC_STEP = {**BUILDER, "done": BUILDER["completed"], "expired": BUILDER["pending"], "denied": SAID_NO}
UNSURE = "Bob has no confirmation that the changes are in the project."
PUBLISHED = {
    "completed": "The changes were put in the project.",
    "conflict": "The changes could not be put in the project.",
    "intent": UNSURE,
    "unknown": UNSURE,
}


def page(items, query, maximum=100):
    try:
        limit = max(1, min(maximum, int(query.get("limit", 50))))
        offset = max(0, int(query.get("offset", 0)))
    except (TypeError, ValueError):
        invalid("limit", "Choose a page number.")
    return dict(items=items[offset : offset + limit], limit=limit, offset=offset, total=len(items))


def single_face(agents):
    faces = {v.get("face_id") for v in (agents or {}).values() if isinstance(v, dict) and v.get("face_id")}
    return next(iter(faces)) if len(faces) == 1 else None


def plain(row):
    return {k: v.isoformat() if isinstance(v, datetime) else v for k, v in row.items()}


def agent_name(face):
    return face.replace("_", " ").replace("-", " ").title()


async def agent_faces(conn, key):
    """{name: face id} for what an agent added before 2026-12-29, when only its name was kept."""
    from core.faces.registry import get_default_registry

    chosen = await conn.fetchval(
        f"SELECT patch->'agents' FROM owner_looks WHERE {SCOPE} ORDER BY revision DESC LIMIT 1", *key
    )
    names = {agent_name(face.id): face.id for face in get_default_registry().list_faces()}
    return names | {
        a["name"]: face for face, a in (decode(chosen) or {}).items() if isinstance(a, dict) and a.get("name")
    }


def title(text, default):
    return (text or "").strip().split("\n")[0][:80] or default


async def pages(conn, key):
    from core.portal_resources import ResourceError, relative_parts

    rows = await conn.fetch(
        """SELECT DISTINCT ON (a.project_id) a.project_id::text AS pid,a.conversation_id::text,
        COALESCE(a.payload->'args'->>'to',a.payload->'args'->>'path') AS path,a.created_at AS updated_at FROM builder_approvals a
        JOIN projects p ON p.user_id=a.owner AND p.id=a.project_id AND NOT p.is_archived
        WHERE a.lane=$1 AND a.owner=$2 AND a.summary IN ('fs_write','fs_edit','fs_move') AND a.execution_state='completed'
        AND lower(COALESCE(a.payload->'args'->>'to',a.payload->'args'->>'path')) LIKE '%.html'
        ORDER BY a.project_id,a.created_at DESC,a.id DESC""",
        *key,
    )
    result = {}
    for row in rows:
        try:
            relative_parts(row["path"])
        except ResourceError:
            continue
        result[row["pid"]] = {k: v for k, v in plain(row).items() if k != "pid"}
    return result


async def activity_chats(store):
    """Load the same owner links for tools and screens, without run histories or job contents."""
    from core.execution import owner
    from core.execution.models import ExecutionError

    try:
        epoch = await owner.current_epoch(*store.key) if owner.owner_mapping(store.owner) else None
    except ExecutionError:
        # PC decisions are unavailable until sign-in can be verified.
        epoch = None
    rows = await store.conn.fetch(
        """
      WITH busy AS (
        SELECT conversation_id::text cid,created_at since,true needs,'Review a request.' AS label
          FROM approvals WHERE user_id=$2 AND status='pending'
        UNION ALL SELECT conversation_id::text,created_at,true,question
          FROM chat_questions WHERE user_id=$2 AND answer IS NULL AND expires_at>extract(epoch FROM now())
        UNION ALL SELECT conversation_id::text,created_at,true,'Review a Builder request.'
          FROM builder_approvals WHERE owner=$2 AND lane=$1 AND state='pending' AND decision_key IS NULL AND expires_at>extract(epoch FROM now())
        UNION ALL SELECT t.conversation_id::text,to_timestamp(r.created_at),true,'Review a request on your PC.'
          FROM pc_requests r JOIN pc_tasks t ON t.id=r.task_id
          WHERE t.owner=$2 AND t.lane=$1 AND t.ended_at IS NULL
            AND t.credential_epoch=$3
            AND r.state='pending' AND r.phone_decision IS NULL AND r.expires_at>extract(epoch FROM now())
        UNION ALL SELECT coalesce(request->>'conversation_id',request->>'origin_conversation_id'),
          updated_at,status='needs_you',NULL FROM agent_runs WHERE owner=$2 AND lane=$1
          AND status IN ('needs_you','running','recovering','queued','accepted')
      ), current_activity AS (
        SELECT DISTINCT ON (cid) * FROM busy ORDER BY cid,needs DESC,since DESC
      )
      SELECT c.id::text,c.title,c.project_id::text,p.name AS project_name,c.face_id,
        s.active_request_id IS NOT NULL AND w.request_id IS NULL AS running,c.updated_at,
        a.needs,a.label,coalesce(a.since,s.last_owner_at,c.updated_at) AS since
        FROM conversations c LEFT JOIN projects p ON p.id=c.project_id AND p.user_id=c.user_id AND NOT p.is_archived
        LEFT JOIN conversation_wake_state s ON s.lane=$1 AND s.owner=$2 AND s.conversation_id=c.id
        LEFT JOIN conversation_wake_turns w ON w.request_id=s.active_request_id AND w.autonomous
        LEFT JOIN current_activity a ON a.cid=c.id::text
        WHERE c.user_id=$2 AND NOT c.is_archived ORDER BY c.updated_at DESC,c.id DESC""",
        *store.key,
        epoch,
    )
    chats = []
    for row in rows:
        activity = None
        if row["needs"] is not None or row["running"]:
            activity = {
                "is": "needs_you" if row["needs"] else "working",
                "text": row["label"],
                "since": row["since"].isoformat(),
                "conversation_id": row["id"],
                "face_id": row["face_id"] or "assistant",
            }
        chats.append(dict(row, activity=activity))
    return chats


class Views:
    def __init__(self, store, chats=None):
        self.conn, self.key, self.owner = store.conn, store.key, store.owner
        self.chats = {c["id"]: c for c in chats or []}
        self.group = defaultdict(list)
        for c in self.chats.values():
            self.group[c["project_id"]].append(c)

    async def load_project_activity(self):
        if hasattr(self, "active_projects"):
            return
        self.active_projects = {}
        rows = await self.conn.fetch(
            f"""SELECT request->>'project_id' AS pid,status,created_at,
            coalesce(request->>'conversation_id',request->>'origin_conversation_id') AS cid,
            snapshot#>'{{team,definition,agents}}' AS agents FROM agent_runs
            WHERE {SCOPE} AND request->>'project_id' IS NOT NULL
            AND status IN ('needs_you','running','recovering','queued','accepted')
            ORDER BY (status='needs_you') DESC,created_at DESC,id""",
            *self.key,
        )
        for r in rows:
            self.active_projects.setdefault(
                r["pid"],
                {
                    "is": "needs_you" if r["status"] == "needs_you" else "working",
                    "text": None,
                    "since": r["created_at"].isoformat(),
                    "face_id": single_face(decode(r["agents"])),
                    "conversation_id": r["cid"] if r["cid"] in self.chats else None,
                },
            )

    def activity(self, pid):
        active = [c["activity"] for c in self.group[pid] if c["activity"]] if pid else []
        if pid in self.active_projects:
            active.append(self.active_projects[pid])
        return next((a for a in active if a["is"] == "needs_you"), next(iter(active), None))

    async def items(self, kind, id=None):
        extra = ",t.used_at,t.picture->>'sha256' AS picture_sha256" if kind == "app" else ""
        order = "t.used_at DESC NULLS LAST," if kind == "app" else "t.position," if kind == "task" else ""
        rows = await self.conn.fetch(
            f"""SELECT t.id,t.revision,t.data,t.created_by,t.created_at,t.updated_at,
                p.id::text AS project_id,p.name AS project_name,t.position{extra}
            FROM {TABLES[kind]} t LEFT JOIN projects p ON p.id::text=t.data->>'project_id'
                AND p.user_id=t.owner AND NOT p.is_archived
            WHERE t.lane=$1 AND t.owner=$2 AND NOT t.deleted AND ($3::text IS NULL OR t.id=$3)
            ORDER BY {order}t.updated_at DESC,t.id""",
            *self.key,
            id,
        )
        results = await pages(self.conn, self.key) if kind == "app" and rows else {}
        if kind == "app" and rows:
            await self.load_project_activity()
        workflows = {}
        if kind == "calendar" and rows:
            for r in await self.conn.fetch(
                """SELECT v.id,v.revision,v.definition->>'name' AS name,v.definition->'agents' AS agents,
                h.revision AS latest FROM workflow_versions v JOIN workflow_heads h USING(lane,owner,id)
                WHERE v.lane=$1 AND v.owner=$2 AND NOT h.deleted""",
                *self.key,
            ):
                workflows[r["id"], str(r["revision"])] = r
                if r["revision"] == r["latest"]:
                    workflows[r["id"], None] = r
        out, faces = [], None
        for record in rows:
            row = plain(record)
            data = decode(row.pop("data"))
            pid = row["project_id"]
            if data.get("project_id") and not pid and kind != "app":
                continue
            author = decode(row["created_by"]) or {}
            face = author.pop("face_id", None)
            row = {**data, **row, "created_by": author}
            if kind != "task":
                row.pop("position")
            if kind == "app":
                row = {**DEFAULTS["app"], **row, "app": results.get(pid)}  # Older apps have no url and page.
                command = row.pop("has_command")
                row["opens"] = "anywhere" if row["url"] or row["page"] or row["app"] else "pc" if command else None
                if not row["opens"] and (found := found_address(row["summary"])):
                    row["found_url"] = found
                row["activity"] = self.activity(pid)
            else:
                row["activity"] = self.chats.get(row["conversation_id"], {}).get("activity")
                if kind == "calendar":
                    row["face_id"] = None
                    agent = row["agent"]
                    if agent is not None:
                        ref = agent.get("workflow") or agent.get("workflow_ref")
                        row["agent"] = {
                            k: agent.get(k, d) if isinstance(agent.get(k), (str, int, type(None))) else d
                            for k, d in AGENT.items()
                        }
                        if isinstance(ref, dict) and isinstance(ref.get("id"), str):
                            wf = workflows.get(
                                (ref["id"], str(ref["revision"]) if ref.get("revision") else None)
                            )
                            row["agent"]["workflow"] = dict(
                                id=ref["id"],
                                name=wf["name"]
                                if wf
                                else ref.get("name")
                                if isinstance(ref.get("name"), str)
                                else "Workflow",
                            )
                            if wf:
                                row["face_id"] = single_face(decode(wf["agents"]))
                        else:
                            row["agent"]["workflow"] = None
                    plan = row["agent"] or {}
                    if row["who"] == author.get("kind") == "agent" and not (plan.get("team") or plan.get("workflow")):
                        # No team does this, so it belongs to the agent that added it.
                        if not face and faces is None:
                            faces = await agent_faces(self.conn, self.key)
                        row["face_id"] = face or faces.get(author.get("name"))
            out.append(row)
        return out

    async def chat_app(self, id):
        """(app, whether the title of the chat names it, as the PC app writes it). Else the only app of its project."""
        rows = await self.conn.fetch(
            """SELECT a.id,rtrim(left('App · '||(a.data->>'name'),120))=rtrim(c.title) AS named,
            a.data->>'project_id'=c.project_id::text AS here FROM work_library a
            JOIN conversations c ON c.id=$3 AND c.user_id=a.owner WHERE a.lane=$1 AND a.owner=$2 AND NOT a.deleted""",
            *self.key,
            uuid(id),
        )
        for rule in ("named", "here"):
            found = [r["id"] for r in rows if r[rule]]
            if len(found) == 1:
                return next(((app, rule == "named") for app in await self.items("app", found[0])), None)

    async def projects(self, *, archived=False):
        await self.load_project_activity()
        tasks = defaultdict(list)
        for t in await self.items("task"):
            tasks[t["project_id"]].append(t)
        rows = await self.conn.fetch(
            """SELECT id::text,name,description,priority,default_face_id,default_backend,updated_at,
            board_column,board_position FROM projects WHERE user_id=$1 AND is_archived=$2
            ORDER BY updated_at DESC,id DESC""",
            self.owner, archived,
        )
        out = []
        for row in rows:
            pid = row["id"]
            chats = self.group[pid]
            todo = [t for t in tasks[pid] if not t["done_at"]]
            due = min(
                (t["due"] for t in todo if t["due"]),
                key=lambda d: (d[:10], len(d) == 10, 0 if len(d) == 10 else rules.at(d).timestamp()),
                default=None,
            )
            out.append(
                dict(
                    plain(row),
                    due=due,
                    conversation_count=len(chats),
                    tasks=dict(open=len(todo), done=len(tasks[pid]) - len(todo)),
                    next_task={k: todo[0][k] for k in ("id", "title")} if todo else None,
                    faces=list(dict.fromkeys(c["face_id"] or "assistant" for c in chats))[:3],
                    activity=self.activity(pid),
                )
            )
        return out

    async def project(self, id):
        project = next((r for r in await self.projects() if r["id"] == id), None)
        if not project:
            missing()
        app = next((a for a in await self.items("app") if a["project_id"] == id), None)
        return project, app

    async def listed(self, kind, q, *, archived=False):
        rows = await self.projects(archived=archived) if kind in ("board", "project") else await self.items(kind)
        if kind == "project":  # The board keeps its own order. Sorting is stable, so the newest stay first.
            rows.sort(key=lambda r: [*PRIORITIES, None].index(r["priority"]))
        if archived:
            for row in rows:
                row["is_archived"] = True
        search = q.get("q", "").casefold()
        if kind == "task":
            if q.get("project_id"):
                target = None if q["project_id"] == "none" else q["project_id"]
                rows = [r for r in rows if r["project_id"] == target]
            if q.get("done") is not None:
                done = str(q["done"]).lower()
                if done not in ("true", "false", "1", "0"):
                    invalid("done")
                rows = [r for r in rows if bool(r["done_at"]) == (done in ("true", "1"))]
        if kind == "app" and q.get("kind"):
            rows = [r for r in rows if r["kind"] == q["kind"]]
        return page([r for r in rows if search in (r.get("title") or r.get("name", "")).casefold()], q)

    async def runs(self, lo, hi):
        rows = await self.conn.fetch(
            f"""SELECT id,status,created_at,updated_at,ended_at,topology,
            left(coalesce(request->>'task',request#>>'{{inputs,task}}',workflow_state#>>'{{run,name}}'),80) AS task,
            coalesce(request->>'conversation_id',request->>'origin_conversation_id') AS cid,
            request->>'project_id' AS pid,snapshot#>'{{team,definition,agents}}' AS agents
            FROM agent_runs WHERE {SCOPE} AND created_at<$4 AND (ended_at>=$3 OR ended_at IS NULL AND
               (updated_at>=$3 OR status NOT IN ('completed','cancelled','failed','stopped','expired','blocked','unknown')))""",
            *self.key,
            lo,
            hi,
        )
        result = []
        labels = {
            "expired": "The run expired.",
            "blocked": "The run was blocked.",
            "unknown": "Bob lost track of this run.",
            "failed": "The run failed.",
            "interrupted": "The reply was interrupted.",
        }
        projects = dict(
            await self.conn.fetch(
                "SELECT id::text,name FROM projects WHERE user_id=$1 AND NOT is_archived", self.owner
            )
        )
        for r in rows:
            state = r["status"]
            ended = r["ended_at"]
            if rules.RUN.get(state) in rules.OVER | rules.RESTING:
                ended = ended or r["updated_at"]
            pid = r["pid"] if r["pid"] in projects else None
            result.append(
                dict(
                    id=r["id"],
                    title=title(r["task"], "Workflow" if r["topology"] == "workflow/v1" else "Team task"),
                    conversation_id=r["cid"] if r["cid"] in self.chats else None,
                    project_id=pid,
                    project_name=projects.get(pid),
                    face_id=single_face(decode(r["agents"])),
                    started_at=r["created_at"].isoformat(),
                    ended_at=ended and ended.isoformat(),
                    status=state,
                    run_kind="workflow" if r["topology"] == "workflow/v1" else "team",
                    text=labels.get(state),
                )
            )
        for r in await self.conn.fetch(
            f"""SELECT request_id::text AS id,conversation_id::text,outcome,started_at,settled_at
            FROM conversation_wake_turns WHERE {SCOPE} AND autonomous AND started_at<$4 AND (settled_at IS NULL OR settled_at>=$3)""",
            *self.key,
            lo,
            hi,
        ):
            chat = self.chats.get(r["conversation_id"], {})
            result.append(
                dict(
                    id=r["id"],
                    title=title(chat.get("title"), "Bob woke up"),
                    conversation_id=r["conversation_id"],
                    project_id=chat.get("project_id"),
                    project_name=chat.get("project_name"),
                    face_id=chat.get("face_id") or "assistant",
                    run_kind="wake",
                    started_at=r["started_at"].isoformat(),
                    ended_at=r["settled_at"] and r["settled_at"].isoformat(),
                    status=r["outcome"],
                    text=labels.get(r["outcome"]),
                )
            )
        return result

    async def calendar(self, q, *, today=False, now=None):
        tz = zone(q.get("zone"))
        now = now or datetime.now(UTC)
        if today:
            first = last = day(q.get("date"))
            week = day(q.get("week_from", str(first)), "week_from")
            low, high = min(first, week), max(first, week + 6 * rules.DAY)
        else:
            first, last = day(q.get("from"), "from"), day(q.get("to"), "to")
            if last < first:
                invalid("to", "Choose the first day or a later date.")
            if (last - first).days >= 62:
                invalid("to", "Ask for 62 days at most.")
            low, high = first, last
        lo, hi = rules.day_start(low, tz), rules.day_start(high + rules.DAY, tz)
        # Allow two days for zone differences and up to seven days of duration.
        entries = []
        for entry in await self.items("calendar"):
            start = rules.begins(entry)[0]
            if start <= high + 2 * rules.DAY and (entry["repeat"] != "none" or start >= low - 9 * rules.DAY):
                entries.append(entry)
        timers = []
        for t in await self.conn.fetch(
            f"""SELECT id::text,conversation_id::text,note,next_due_at,state FROM conversation_wake_timers
                WHERE {SCOPE} AND next_due_at >= $3 AND next_due_at < $4""",
            *self.key,
            lo,
            hi,
        ):
            chat = self.chats.get(t["conversation_id"], {})
            timers.append(
                dict(
                    id=t["id"],
                    conversation_id=t["conversation_id"],
                    title=title(t["note"], "Reminder"),
                    state="paused" if t["state"] == "paused" else "planned",
                    next_due_at=t["next_due_at"].isoformat(),
                    face_id=chat.get("face_id") or "assistant",
                    project_id=chat.get("project_id"),
                    project_name=chat.get("project_name"),
                )
            )
        starts = []
        for r in await self.conn.fetch(
            """SELECT e.entry_id,e.date,e.run_id,e.proposal_id,
            a.workflow_coverage->'proposal' AS proposal FROM work_entry_runs e LEFT JOIN agent_admission_intents a
            ON a.lane=e.lane AND a.owner=e.owner AND a.id=e.proposal_id
            WHERE e.lane=$1 AND e.owner=$2 AND e.date BETWEEN $3 AND $4""",
            *self.key,
            low - 9 * rules.DAY,
            high + 2 * rules.DAY,
        ):
            run, proposal = r["run_id"], r["proposal_id"]
            if proposal:
                p = decode(r["proposal"]) or {}
                if p.get("run_id"):
                    run, proposal = p["run_id"], None
                elif expired(p, now):
                    continue
            starts.append(dict(entry_id=r["entry_id"], date=str(r["date"]), run_id=run, proposal_id=proposal))
        chats = [
            dict(
                c,
                face_id=c["face_id"] or "assistant",
                since=c["activity"]["since"],
                conversation_id=c["id"],
                title=c["title"] or "Chat",
            )
            for c in self.chats.values()
            if c.get("running")
            and c["activity"]
            and c["activity"]["is"] == "working"
            and c["activity"]["since"]
            and c.get("turn_origin") != "wake"
        ]
        data = dict(
            entries=entries,
            tasks=await self.items("task"),
            runs=await self.runs(lo, hi),
            entry_runs=starts,
            timers=timers,
            chats=chats,
        )
        if today:
            result = await asyncio.to_thread(rules.today, data, first, tz, now, week)
            if result["total"] > 200:
                items = result["items"]
                drop = set(
                    sorted(
                        range(len(items)),
                        key=lambda n: not (items[n]["kind"] == "run" and items[n]["state"] in rules.OVER),
                    )[: len(items) - 200]
                )
                result["items"] = [x for n, x in enumerate(items) if n not in drop]
        else:
            items = await asyncio.to_thread(rules.calendar, data, first, last, tz, now)
            if q.get("kind"):
                items = [x for x in items if x["kind"] == q["kind"]]
            result = page(items, q, 200)
            result.update(
                {
                    "from": str(first),
                    "to": str(last),
                    "zone": tz,
                    "days": await asyncio.to_thread(rules.dots, data, first, last, tz, now),
                }
            )
        visible = {i["id"] for i in result["items"] if i["kind"] == "entry"}
        result["entries"] = {
            e["id"]: {k: v for k, v in e.items() if k != "activity"} for e in entries if e["id"] in visible
        }
        return result

    async def reply(self, row, link, *values):
        """The last reply in the decision's own chat that a stored link leads to."""
        return await self.conn.fetchrow(
            f"""SELECT m.id::text,m.metadata FROM messages m
            JOIN conversations c ON c.id=m.conversation_id AND c.user_id=$1
            WHERE m.conversation_id=$2 AND m.role='assistant' AND {link}
            ORDER BY m.created_at DESC,m.id DESC LIMIT 1""",
            self.owner,
            row["conversation_id"],
            *values,
        )

    async def woken(self, kind, row):
        """The reply that began when the answer to a parked item woke its chat."""
        return await self.reply(
            row,
            """m.id=(SELECT t.reply_message_id FROM conversation_wake_events e
            JOIN conversation_wake_turns t ON t.request_id=e.batch_request_id
            WHERE e.owner=$1 AND e.conversation_id=$2 AND e.source_key=$3)""",
            f"parked:{kind}:{row['id']}",
        )

    async def came_of(self, kind, id, denied):
        """One decision's stored row, what the records say came of it, and the reply where it went on."""
        if kind == "job":
            row = await self.conn.fetchrow(
                """SELECT p.job_id,p.payload,p.digest,r.request->>'conversation_id' AS conversation_id,
                extract(epoch FROM j.created_at) AS at,
                CASE WHEN d.payload->>'applied'='true' THEN 'completed'
                    -- These are found after files were written, so some changes may be there.
                    WHEN w.state='conflict' AND w.receipt->>'code' IN ('publication_output_conflict',
                        'edit_reconciliation_conflict','edit_journal_conflict') THEN 'unknown'
                    ELSE w.state END AS published
                FROM job_proposals p JOIN tool_jobs j ON (j.lane,j.owner,j.id)=(p.lane,p.owner,p.job_id)
                JOIN agent_runs r ON (r.lane,r.owner,r.id)=(j.lane,j.owner,j.run_id)
                JOIN job_decisions d ON (d.lane,d.owner,d.job_id)=(p.lane,p.owner,p.job_id)
                LEFT JOIN work_publications w ON (w.lane,w.owner,w.job_id)=(p.lane,p.owner,p.job_id)
                WHERE p.lane=$1 AND p.owner=$2 AND p.job_id=$3""",
                *self.key,
                id,
            )
            if row["published"]:
                return row, PUBLISHED[row["published"]], None
            if denied:
                return row, "You said no, so none of these changes were made.", None
            return row, "You said yes. Bob has not put the changes in the project.", None

        if kind == "pc":
            row = await self.conn.fetchrow(
                """SELECT r.*,t.conversation_id,(SELECT m.native_state#>'{link,guarded}' ? r.id FROM pc_mode_reports m
                    WHERE m.lane=t.lane AND m.owner=t.owner) AS guarded
                FROM pc_requests r JOIN pc_tasks t ON t.id=r.task_id WHERE t.lane=$1 AND t.owner=$2 AND r.id=$3""",
                *self.key,
                id,
            )
            result = SAID_NO if denied else PC_STEP[row["state"]]
            return row, result + (" You undid it afterwards." if row["undone_at"] else ""), None

        table, owner = dict(
            approval=("approvals", "user_id"),
            question=("chat_questions", "user_id"),
            builder=("builder_approvals", "owner"),
        )[kind]
        row = await self.conn.fetchrow(
            f"SELECT *,extract(epoch FROM created_at) AS at FROM {table} WHERE {owner}=$1 AND id::text=$2",
            self.owner,
            id,
        )
        if kind == "builder":
            return row, builder_result(row, denied), await self.woken("approval", row)
        if kind == "question":
            result = "Bob went on with your answer"
            if row["parked_at"]:
                reply = await self.woken(kind, row)
            else:
                # A workflow step saves what it wrote before the question under the same request.
                reply = await self.reply(
                    row,
                    """m.metadata->>'request_id'=$3 AND m.created_at>$4
                    AND m.metadata->>'kind' IS DISTINCT FROM 'pre_question'""",
                    row["request_id"],
                    row["answered_at"],
                )
        else:
            result = "Bob went on with this"
            reply = await self.reply(row, "m.metadata->>'resumed_from_approval'=$3", row["id"].hex)
            if row["action_type"] in ("look_change", "work_change"):
                # The yes and the change are saved together.
                return row, "You said no, so nothing changed." if denied else "The change was made.", reply
            if denied:
                # A scope review asks about work that had already run.
                return row, None if row["action_type"] == "worker_scope_review" else SAID_NO, reply
        if not reply:
            return row, None, None
        saved = decode(reply["metadata"]) or {}
        if saved.get("error") or saved.get("failure"):
            result += ", but the reply failed"
        elif saved.get("partial") or saved.get("stopped_reason"):
            result += ", but that reply stopped early"
        return row, result + ".", reply

    async def decided(self, q, waiting_card):
        if "id" in q:
            kind, _, id = q["id"].partition(":")
            if kind not in ("approval", "question", "builder", "job", "pc"):
                invalid("id", "Choose a valid item.")
            identifier(id)
            if kind == "pc" and not re.fullmatch("[a-f0-9]{32}", id):
                invalid("id", "Choose a valid item.")
            if kind == "approval":
                id = str(uuid(id) or invalid("id", "Choose a valid item."))
            where, args = "d.kind=$3 AND d.id=$4 AND d.at IS NOT NULL", (kind, id)
            steps = "r.id=$4"
        else:
            tz = zone(q.get("zone"))
            d = day(q.get("date"))
            where = "d.at>=$3 AND d.at<$4"
            # A step can be answered long after it was asked, but never before.
            steps = "to_timestamp(r.created_at)<$4"
            args = rules.day_start(d, tz), rules.day_start(d + timedelta(days=1), tz)
        from core.execution.attention import describe

        rows = await self.conn.fetch(
            f"""WITH decisions(kind,id,title,decision,answer,at,cid,card) AS (
          SELECT 'approval',id::text,coalesce(details->>'summary',details->>'title','Request'),
            CASE WHEN status='approved' THEN 'approved' ELSE 'denied' END,NULL::text,decided_at,conversation_id::text,
            jsonb_build_object('action_type',action_type,'details',details)
            FROM approvals WHERE user_id=$2 AND status IN ('approved','rejected','denied')
            AND (approved_by=$2 OR approved_by LIKE 'channel:%')
          UNION ALL SELECT 'question',id,question,'answered',answer,answered_at,conversation_id::text,NULL
            FROM chat_questions WHERE user_id=$2 AND answer IS NOT NULL
          UNION ALL SELECT 'builder',id,coalesce(detail->>'summary',summary),
            CASE WHEN state='allowed' THEN 'approved' ELSE 'denied' END,NULL,decided_at,conversation_id::text,
            jsonb_build_object('payload',payload,'detail',detail)
            FROM builder_approvals WHERE lane=$1 AND owner=$2 AND state IN ('allowed','denied')
          UNION ALL SELECT 'job',j.job_id,coalesce(r.request->>'task','Tool job'),j.payload->>'state',
            NULL,to_timestamp((j.payload->>'at')::float8),r.request->>'conversation_id',NULL
            FROM job_decisions j JOIN tool_jobs t ON (t.lane,t.owner,t.id)=(j.lane,j.owner,j.job_id)
            JOIN agent_runs r ON (r.lane,r.owner,r.id)=(t.lane,t.owner,t.run_id)
            WHERE j.lane=$1 AND j.owner=$2
          UNION ALL SELECT 'pc',s.id,s.operation,CASE WHEN s.said='deny' THEN 'denied' ELSE 'approved' END,NULL,
            to_timestamp(s.at),s.cid,jsonb_build_object('operation',s.operation,'args',s.args)
            FROM (SELECT r.id,r.operation,r.args-ARRAY['content','old','new'] AS args,t.conversation_id::text AS cid,
                -- What ran by itself was not decided by anybody.
                coalesce(CASE WHEN n.said<>'automatic' THEN n.said END,r.phone_decision->>'decision') AS said,
                coalesce(CASE WHEN n.said<>'automatic' THEN n.at/1000 END,(r.phone_decision->>'decided_at')::float8) AS at
              FROM pc_requests r JOIN pc_tasks t ON t.id=r.task_id CROSS JOIN LATERAL (SELECT
                r.receipt#>>'{{payload,authorization,decision}}' AS said,
                (r.receipt#>>'{{payload,authorization,decided_at_ms}}')::float8 AS at) n
              WHERE t.lane=$1 AND t.owner=$2 AND {steps}) s WHERE s.said IS NOT NULL)
          SELECT d.card,d.kind,d.id,d.title,d.decision,d.answer,d.at,c.id::text AS conversation_id,c.title AS chat_title,c.face_id
            FROM decisions d LEFT JOIN conversations c ON c.id::text=d.cid AND c.user_id=$2
            WHERE {where} ORDER BY d.at DESC,d.id""",
            *self.key,
            *args,
        )
        items = []
        for row in rows:
            item = plain(row)
            card = decode(item.pop("card"))
            if item["kind"] == "pc":  # The question on the card is the same for every command.
                item["title"] = pc_step(**card)
            elif card:  # The headline the card had while it was waiting, not what the agent said.
                headline = describe(item["kind"], card)["title"]
                if headline != "Review this request." or item["title"] == "Request":
                    item["title"] = headline
            items.append(item)
        if "id" in q:
            if not items:
                missing()
            item = items[0]
            row, result, reply = await self.came_of(kind, id, item["decision"] == "denied")
            item.update(waiting_card(kind, row), result=result, message_id=reply and reply["id"])
        return page(items, q)


def pc_step(operation, args):
    """A line that tells the PC steps of a day apart."""
    from core.execution.attention import _text
    from core.execution.pc import SUMMARIES

    target = (args.get("argv") or [""])[-1] if operation == "pc.run" else args.get("path") or args.get("action")
    name = SUMMARIES.get(operation, "A step on your PC")
    return f"{name}: {_text(target, 120)}" if target else name


def builder_result(row, denied):
    state, saved = row["execution_state"], decode(row["result"])
    if row["kind"] == "network":
        # Only the permission is recorded, not what it was used for.
        if denied:
            return "You said no, so access was not given."
        return "Bob used this permission." if state == "completed" else None
    if denied:
        return SAID_NO
    if isinstance(saved, dict) and saved.get("status") == "refused":
        return "It could not start, so nothing ran."
    if state == "running" and (row["execution_until"] or 0) <= datetime.now(UTC).timestamp():
        state = "unknown"
    return BUILDER[state]


def expired(proposal, now):
    return proposal.get("state") in ("expired", "denied", "rejected") or (
        proposal.get("expires_at") and rules.at(proposal["expires_at"]) <= now
    )
