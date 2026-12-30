"""One transaction and one revision sequence per owner, including imports and agent changes."""

import hashlib
import json
from contextlib import asynccontextmanager
from datetime import UTC, datetime

import asyncpg

from core import owner_clock

from . import rules, words
from .validation import (
    ALLOWED,
    DEFAULTS,
    TABLES,
    Problem,
    canonical,
    column,
    day,
    expand,
    flatten,
    identifier,
    invalid,
    missing,
    moment,
    uuid,
    validate,
    web_address,
    zone,
)

YOU = {"kind": "person", "name": "You"}
SCOPE = "lane=$1 AND owner=$2"


def decode(value):
    return json.loads(value) if isinstance(value, str) else value


@asynccontextmanager
async def transaction(pool, lane, owner, **options):
    async with pool.acquire() as conn, conn.transaction():
        store = Work(conn, lane, owner, **options)
        await store.lock()
        yield store


async def apply_proposal(store, detail):
    check_action(detail["kind"], detail["action"], detail["fields"])
    return await store.write(
        detail["kind"],
        detail["action"],
        detail["id"],
        detail["fields"],
        change_id=detail.get("change_id"),
        strict=True,
        expected=detail["revision"],
    )


def check_action(kind, action, fields):
    if kind not in ALLOWED:
        invalid("kind")
    if action not in ("create", "change", "move", "delete", "undo") and not (
        kind == "project" and action in ("merge", "restore")
    ):
        invalid("action")
    if "has_command" in fields or "used_at" in fields:
        invalid("fields")
    if action == "move" and kind not in ("task", "project"):
        invalid("action")


class Work:
    def __init__(self, conn, lane, owner, *, author=YOU, chat=None, client=None):
        self.conn, self.key, self.owner = conn, (lane, owner), owner
        self.author, self.chat = author, chat
        self.client = client
        self.locked = False

    async def lock(self):
        if not self.locked:
            await self.conn.execute(
                "INSERT INTO work_revisions(lane,owner) VALUES($1,$2) ON CONFLICT DO NOTHING", *self.key
            )
            await self.conn.fetchval(
                "SELECT revision FROM work_revisions WHERE " + SCOPE + " FOR UPDATE", *self.key
            )
            self.locked = True

    async def cards(self):
        rows = await self.conn.fetch(
            """SELECT id::text,name,board_column,board_revision FROM projects
            WHERE user_id=$1 AND NOT is_archived ORDER BY board_position NULLS LAST,updated_at DESC,id DESC FOR UPDATE""",
            self.owner,
        )
        self.projects = {r["id"]: r for r in rows}
        self.columns = {c: [r["id"] for r in rows if r["board_column"] == c] for c in [*rules.COLUMNS, None]}

    async def current(self, kind, id):
        if kind == "project":
            await self.cards()
            row = await self.conn.fetchrow(
                f"""SELECT {",".join(DEFAULTS[kind])},is_archived AS deleted,board_column,board_revision
                FROM projects WHERE user_id=$1 AND id=$2 FOR UPDATE""",
                self.owner,
                uuid(id),
            )
            if not row:
                return None, None
            now = dict(row)
            col, revision = now.pop("board_column"), now.pop("board_revision")
            id = canonical(id)
            ids = self.columns[col] if col and not now["deleted"] else [id]
            now["place"] = dict(column=col, before_id=next(iter(ids[ids.index(id) + 1 :]), None))
            return now, revision
        row = await self.conn.fetchrow(
            f"""SELECT data,deleted,revision,position FROM {TABLES[kind]}
            WHERE {SCOPE} AND id=$3""",
            *self.key,
            id,
        )
        if not row:
            return None, None
        data = decode(row["data"])
        if data.get("project_id") and not await self.conn.fetchval(
            "SELECT id FROM projects WHERE user_id=$1 AND id=$2 AND NOT is_archived",
            self.owner,
            uuid(data["project_id"]),
        ):
            if kind != "app":
                missing()
            data["project_id"] = None
        if kind == "task":
            data["done"] = bool(data.pop("done_at", None))
            data["before_id"] = await self.conn.fetchval(
                f"""SELECT id FROM work_tasks WHERE {SCOPE}
                AND NOT deleted AND data->>'project_id' IS NOT DISTINCT FROM $3 AND position>$4 ORDER BY position LIMIT 1""",
                *self.key,
                data["project_id"],
                row["position"],
            )
        return dict(flatten(data), deleted=row["deleted"]), row["revision"]

    async def repeated(self, receipt):
        # The same desired value alone cannot identify the device or the edit.
        if self.request_hash:
            receipt["change_id"] = await self.conn.fetchval(
                f"""SELECT change_id FROM work_changes WHERE {SCOPE} AND kind=$3 AND id=$4
                    AND request_hash=$5 ORDER BY revision DESC LIMIT 1""",
                *self.key,
                receipt["kind"],
                receipt["id"],
                self.request_hash,
            )
        return receipt

    async def log(self, kind, id, before, after, summary):
        revision = await self.conn.fetchval(
            f"UPDATE work_revisions SET revision=revision+1 WHERE {SCOPE} RETURNING revision", *self.key
        )
        change_id = await self.conn.fetchval(
            """INSERT INTO work_changes
            (lane,owner,revision,kind,id,before_item,after_item,author,author_kind,summary,chat_id,undoes,request_hash)
            VALUES($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13) RETURNING change_id""",
            *self.key,
            revision,
            kind,
            id,
            json.dumps(before),
            json.dumps(after),
            self.author["name"],
            self.author["kind"],
            summary,
            self.chat,
            self.undoes,
            self.request_hash,
        )
        await self.conn.execute(
            f"DELETE FROM work_changes WHERE {SCOPE} AND revision<=$3", *self.key, revision - 200
        )
        return revision, change_id

    async def board(self, id, place):
        to, before = place["column"], place.get("before_id") and canonical(place["before_id"])
        if to is None:
            placed = {c: [x for x in self.columns[c] if x != id] for c in rules.COLUMNS}
        else:
            column(to)
            placed = rules.place(self.columns, id, to, before, self.columns[None])
        for col in rules.COLUMNS:
            if placed[col] != self.columns[col]:
                await self.conn.execute(
                    """UPDATE projects p SET board_column=$1,board_position=s.n
                    FROM unnest($2::uuid[]) WITH ORDINALITY s(id,n) WHERE p.id=s.id AND p.user_id=$3""",
                    col,
                    [uuid(x) for x in placed[col]],
                    self.owner,
                )
        ids = placed.get(to, [])
        pos = ids.index(id) + 1 if id in ids else None
        return dict(column=to, before_id=ids[pos] if pos and pos < len(ids) else None), pos

    async def order(self, id, project, before, deleted):
        ids = [
            r["id"]
            for r in await self.conn.fetch(
                f"""SELECT id FROM work_tasks WHERE {SCOPE}
            AND data->>'project_id' IS NOT DISTINCT FROM $3 AND NOT deleted AND id<>$4 ORDER BY position,id""",
                *self.key,
                project,
                id,
            )
        ]
        pos = ids.index(before) if before in ids else len(ids)
        if not deleted:
            ids.insert(pos, id)
        await self.conn.execute(
            """UPDATE work_tasks t SET position=s.n FROM unnest($3::text[]) WITH ORDINALITY s(id,n)
            WHERE t.lane=$1 AND t.owner=$2 AND t.id=s.id AND t.position IS DISTINCT FROM s.n""",
            *self.key,
            ids,
        )
        return ids[pos + 1] if pos + 1 < len(ids) else None

    def project_fields(self, fields, now):
        """The fields as they are kept: "none" is null, and column and before_id are one place."""
        fields = dict(fields)
        for f in fields:
            if f not in (*DEFAULTS["project"], "column", "before_id", "revision"):
                invalid(f)
        if isinstance(fields.get("name"), str):
            fields["name"] = fields["name"].strip()
        if isinstance(fields.get("priority"), str):
            fields["priority"] = fields["priority"].strip().lower()
            if fields["priority"] in ("none", ""):
                fields["priority"] = None
        col, before = fields.pop("column", None), fields.pop("before_id", None)
        if before is not None:
            identifier(before, "before_id")
            col = col or now["place"]["column"]
        if col is not None:
            column(col)
            if before or col != now["place"]["column"]:
                fields["place"] = dict(column=col, before_id=before)
        return fields

    async def merge(self, folded, id, now, fields):
        """Everything project `folded` has goes to project `id`: its texts below the others unless the caller wrote them
        together, its priority if there was none, and its chats, tasks, calendar entries and apps."""
        from .views import pages

        if await self.conn.fetchval(
            f"""SELECT 1 FROM agent_runs WHERE {SCOPE} AND request->>'project_id'=$3
            AND status NOT IN ('completed','cancelled','stopped','expired','failed','blocked','unknown') LIMIT 1""",
            *self.key,
            folded["id"],
        ):
            raise Problem(
                409, "busy", f"Work in {folded['name']} is not finished. Stop it or let it finish, then try again."
            )
        for key in ("description", "instructions"):
            text, own = (folded[key] or "").strip(), (now[key] or "").rstrip()
            if key not in fields and text and f"\n{text}\n" not in f"\n{own}\n":
                fields[key] = f"{own}\n\nFrom {folded['name']}:\n{text}" if own else text
        if "priority" not in fields and now["priority"] is None:
            fields["priority"] = folded["priority"]
        merged = dict(id=folded["id"], name=folded["name"])
        rows = await self.conn.fetch(
            "SELECT id::text FROM conversations WHERE user_id=$1 AND project_id=$2 ORDER BY id",
            self.owner,
            uuid(folded["id"]),
        )
        merged["chats"] = [r["id"] for r in rows]
        for kind, table in TABLES.items():
            rows = await self.conn.fetch(
                f"SELECT id FROM {table} WHERE {SCOPE} AND data->>'project_id'=$3 ORDER BY id", *self.key, folded["id"]
            )
            merged[kind] = [r["id"] for r in rows]
        if folded["id"] in await pages(self.conn, self.key):
            # They open a page among the files of the merged project, and files stay in its folder.
            merged["stay"], merged["app"] = merged["app"], []
        return dict({k: v for k, v in fields.items() if now[k] != v}, merged=merged)

    async def carry(self, merged, source, to):
        """Move what a merge moved, there or back. What was given another project meanwhile stays where it is."""
        ids, a, b = [uuid(i) for i in merged["chats"]], uuid(source), uuid(to)
        moved = await self.conn.fetch(
            """UPDATE conversations SET project_id=$3,archived_project_id=NULL WHERE user_id=$1 AND id=ANY($4)
            AND (project_id=$2 OR project_id IS NULL AND archived_project_id=$2) RETURNING id""",
            self.owner,
            a,
            b,
            ids,
        )
        ids = [r["id"] for r in moved]
        # Timers and waiting messages belong to the chat, so they go with it.
        for table in ("conversation_wake_state", "conversation_owner_turn_queue"):
            await self.conn.execute(
                f"UPDATE {table} SET project_id=$3 WHERE {SCOPE} AND conversation_id=ANY($4)", *self.key, b, ids
            )
        # The Builder starts again with asking first, as after any other change of project.
        await self.conn.execute(
            f"""UPDATE builder_modes SET project_id=$4,mode='approve',expires_at=NULL,revision=revision+1,
            session_id=replace(gen_random_uuid()::text,'-',''),session_until=extract(epoch FROM now())+7200
            WHERE {SCOPE} AND conversation_id=ANY($5) AND project_id=$3 AND workflow_run_id IS NULL""",
            *self.key,
            a,
            b,
            ids,
        )
        await self.conn.execute(
            f"""UPDATE builder_approvals SET state='expired' WHERE {SCOPE} AND conversation_id=ANY($4)
            AND project_id=$3 AND state='pending'""",
            *self.key,
            a,
            ids,
        )
        last = await self.conn.fetchval(
            f"SELECT coalesce(max(position),0) FROM work_tasks WHERE {SCOPE} AND data->>'project_id'=$3", *self.key, to
        )
        await self.conn.execute(
            f"""UPDATE work_tasks SET position=position+$5 WHERE {SCOPE} AND id=ANY($4) AND data->>'project_id'=$3""",
            *self.key,
            source,
            merged["task"],
            last,
        )
        for kind, table in TABLES.items():
            await self.conn.execute(
                f"""UPDATE {table} SET data=jsonb_set(data,'{{project_id}}',to_jsonb($4::text))
                WHERE {SCOPE} AND id=ANY($5) AND data->>'project_id'=$3""",
                *self.key,
                source,
                to,
                merged[kind],
            )
        await self.conn.execute(
            f"""UPDATE work_tasks t SET position=s.n FROM (SELECT id,row_number() OVER
                (PARTITION BY data->>'project_id' ORDER BY position,id) AS n FROM work_tasks
                WHERE {SCOPE} AND data->>'project_id'=ANY($3) AND NOT deleted) s
            WHERE t.lane=$1 AND t.owner=$2 AND t.id=s.id AND t.position IS DISTINCT FROM s.n""",
            *self.key,
            [source, to],
        )

    def has_folder(self, id):
        from core.portal_resources import ResourceError, load_folders
        from core.tool_jobs.service import lane_root

        try:
            return any(f["owner"] == self.owner and f["project_id"] == id for f in load_folders(lane_root()))
        except (OSError, ResourceError):
            return False

    async def shelve(self, id, archived):
        """The chats of an archived project go on as ordinary chats, remember where they belong and return with it."""
        if archived:
            await self.conn.execute(
                """UPDATE conversations SET project_id=NULL,archived_project_id=$1,updated_at=now()
                WHERE project_id=$1 AND user_id=$2""",
                uuid(id),
                self.owner,
            )
        else:  # A chat that was given another project meanwhile stays there.
            await self.conn.execute(
                """UPDATE conversations SET project_id=coalesce(project_id,$1),archived_project_id=NULL
                WHERE archived_project_id=$1 AND user_id=$2""",
                uuid(id),
                self.owner,
            )
        if self.chat:  # The chat that asked goes on with its reply.
            await self.conn.execute(
                f"""UPDATE conversation_wake_state s SET project_id=c.project_id FROM conversations c
                WHERE {SCOPE} AND s.conversation_id=$3 AND c.id=s.conversation_id""",
                *self.key,
                self.chat,
            )

    async def project(self, action, id, now, updates, receipt):
        after, uid = {**now, **updates}, uuid(id)
        kept = [k for k in DEFAULTS["project"] if k in updates]
        if action == "create" or kept and action != "undo":
            await validate(self, "project", after, kept)
        if action == "create":
            if str(uid) != id:
                invalid("id", "Leave the id out for a new project.")
            if not await self.conn.fetchval(
                "INSERT INTO projects(id,user_id,name) VALUES($1,$2,$3) ON CONFLICT DO NOTHING RETURNING id",
                uid,
                self.owner,
                after["name"],
            ):
                missing()
            await self.cards()
        elif "deleted" in updates:
            await self.shelve(id, after["deleted"])
        if merged := updates.get("merged"):
            await self.carry(merged, merged["id"], id)
        elif "merged" in updates:
            merged = now["merged"]
            await self.carry(merged, id, merged["id"])
        pos = None
        if "place" in updates:
            after["place"], pos = await self.board(id, after["place"])
            if action == "move" and after["place"] == now["place"]:
                return dict(
                    await self.repeated(receipt), board_column=now["place"]["column"], board_position=pos
                )
        name, col = after["name"], after["place"]["column"]
        if merged:
            summary = f"Merged {merged['name']} into {name}."
            if not updates["merged"]:
                summary = f"Undid the merge of {merged['name']} into {name}."
        elif action == "create":
            summary = f"Added {name}."
        elif "deleted" in updates:
            summary = f"{'Archived' if after['deleted'] else 'Restored'} {name}."
        elif set(updates) == {"place"}:
            summary = f"Moved {name} to {(col or 'backlog').replace('_', ' ').capitalize()}."
        elif action == "undo":
            summary = f"Undid the change to {name}."
        elif set(updates) == {"priority"}:
            summary = f"Set {name} to {after['priority'] or 'no'} priority."
        elif set(updates) == {"name"}:
            summary = f"Renamed {now['name']} to {name}."
        else:
            summary = f"Changed {name}."
        before = dict(after, deleted=True) if action == "create" else now
        if merged:
            before = dict(now, merged=None) if updates["merged"] else now
        revision, change_id = await self.log("project", id, before, after, summary)
        await self.conn.execute(
            f"""UPDATE projects SET ({",".join(DEFAULTS["project"])})=($4,$5,$6,$7,$8,$9),is_archived=$10,
            board_revision=$3,updated_at=clock_timestamp() WHERE id=$1 AND user_id=$2""",
            uid,
            self.owner,
            revision,
            *(after[k] for k in DEFAULTS["project"]),
            after["deleted"],
        )
        if "place" in updates:
            await self.conn.execute("UPDATE projects SET board_column=$2,board_position=$3 WHERE id=$1", uid, col, pos)
        if merged:
            await self.conn.execute(
                """UPDATE projects SET is_archived=$3,board_revision=$4,updated_at=clock_timestamp()
                WHERE id=$1 AND user_id=$2""",
                uuid(merged["id"]),
                self.owner,
                bool(updates["merged"]),
                revision,
            )
            note = []
            if updates["merged"] and self.has_folder(merged["id"]):
                note.append(f"The files of {merged['name']} stay in its own folder, with the archived project.")
            if updates["merged"] and merged.get("stay"):
                note.append(f"The Library cards of {merged['name']} open a page there, so they stay too. "
                            "Undo brings them back.")
            if note:
                receipt["note"] = " ".join(note)
        return dict(
            receipt,
            revision=revision,
            change_id=change_id,
            created=action == "create",
            deleted=after["deleted"],
            board_column=col,
            board_position=pos,
            summary=summary,
        )

    async def undo_target(self, change_id):
        if type(change_id) is not int:
            invalid("change_id")
        row = await self.conn.fetchrow(
            f"SELECT * FROM work_changes WHERE {SCOPE} AND change_id=$3", *self.key, change_id
        )
        if not row:
            missing()
        return row

    async def picture(self, id, picture, revision, now):
        # Store only the affected picture versions in this change, never in
        # ordinary library rows in the history or the public work event.
        old = decode(
            await self.conn.fetchval(
                f"SELECT picture FROM work_library WHERE {SCOPE} AND id=$3", *self.key, id
            )
        )
        if old == picture:
            return dict(
                id=id,
                kind="app",
                revision=revision,
                change_id=None,
                deleted=False,
                left=[],
                created=False,
                summary="Already up to date.",
            )
        summary = f"Updated the picture for {now['name']}."
        before = dict(now, picture=old)
        after = dict(now, picture=picture)
        revision, change_id = await self.log("app", id, before, after, summary)
        await self.conn.execute(
            f"""UPDATE work_library SET picture=$4,revision=$5,updated_at=clock_timestamp()
            WHERE {SCOPE} AND id=$3""",
            *self.key,
            id,
            json.dumps(picture) if picture else None,
            revision,
        )
        return dict(
            id=id,
            kind="app",
            revision=revision,
            change_id=change_id,
            deleted=False,
            left=[],
            created=False,
            summary=summary,
        )

    async def write(
        self,
        kind,
        action,
        id=None,
        fields=None,
        *,
        change_id=None,
        imported=False,
        expected=None,
        strict=False,
    ):
        """Return an internal receipt. Public items are projected only after resolving links."""
        await self.lock()
        fields = dict(fields or {})
        self.undoes = change_id if action == "undo" else None
        self.request_hash = None
        if self.client and not imported:
            said = [self.client, action, fields, self.undoes]
            payload = json.dumps(said + [id] if action == "merge" else said, sort_keys=True)
            self.request_hash = hashlib.sha256(payload.encode()).hexdigest()
        left = []
        if action == "undo":
            target = await self.undo_target(change_id)
            kind, id = target["kind"], target["id"]
        identifier(id)
        if kind not in (*TABLES, "project"):
            invalid("kind")
        if kind == "project":
            id = canonical(id)
        now, revision = await self.current(kind, id)
        folded = None
        if kind == "project" and action == "merge":
            folded, id = now and dict(now, id=id), canonical(identifier(fields.pop("into", None), "into"))
            now, other = await self.current(kind, id)
            revision = max(revision or 0, other or 0)
        if strict and revision != expected:
            raise Problem(
                409, "changed", "This was changed on another device. Nothing in this request was saved."
            )
        receipt = dict(
            id=id,
            kind=kind,
            revision=revision,
            change_id=None,
            left=[],
            created=False,
            summary="Already up to date.",
        )
        creating = action == "create"
        if creating and now is not None:
            if now["deleted"]:
                raise Problem(
                    409, "id_taken", "This was added before and then deleted. Add it again as a new one."
                )
            return await self.repeated(receipt)
        if not creating and now is None:
            missing()
        if action == "undo":
            past = decode(target["before_item"])
            changed = decode(target["after_item"])
            if "merged" in changed:
                undone = await self.conn.fetchval(
                    f"SELECT 1 FROM work_changes WHERE {SCOPE} AND undoes=$3 LIMIT 1", *self.key, change_id
                )
                now["merged"] = (past if undone else changed)["merged"]
            if "picture" in changed:
                now["picture"] = decode(
                    await self.conn.fetchval(
                        f"SELECT picture FROM work_library WHERE {SCOPE} AND id=$3", *self.key, id
                    )
                )
            pick = rules.undo(now, past, changed)
            updates, left = pick["set"], pick["left"]
            if kind == "app":  # A website that was changed again since stays, and then the page cannot come back.
                for one, other in (("url", "page"), ("page", "url")):
                    if updates.get(one) and updates.get(other, now.get(other)):
                        left.append(one)
                        del updates[one]
            if not updates and left:
                raise Problem(
                    409, "nothing_to_undo", "Someone changed this again since. Nothing was put back."
                )
            if not updates:
                return dict(await self.repeated(receipt), deleted=now.get("deleted", False))
            if "picture" in updates:
                now.pop("picture")
                return await self.picture(id, updates["picture"], revision, now)
            if kind == "task" and updates.get("deleted") is False:
                updates["before_id"] = past.get("before_id")
        elif kind == "app" and action == "picture":
            if now["deleted"]:
                missing()
            return await self.picture(id, fields, revision, now)
        elif kind == "project" and action == "merge":
            if not folded or folded["deleted"] or now["deleted"]:
                if (await self.repeated(receipt))["change_id"]:
                    return receipt
                missing()
            if folded["id"] == id:
                invalid("into", "Choose another project to put it in.")
            fields.pop("revision", None)
            updates = await self.merge(folded, id, now, self.project_fields(fields, now))
        elif kind == "project" and action == "restore":
            if not now["deleted"]:
                return dict(await self.repeated(receipt), deleted=False)
            updates = {"deleted": False}
        elif kind == "project" and action == "move":
            if now["deleted"]:
                missing()
            if fields.get("before_id") is not None:
                identifier(fields["before_id"], "before_id")
            column(fields.get("column"))
            updates = {"place": dict(column=fields["column"], before_id=fields.get("before_id"))}
        elif action == "delete":
            if now["deleted"]:
                return dict(await self.repeated(receipt), deleted=True)
            updates = {"deleted": True}
        elif action in ("create", "change", "move"):
            if now and now["deleted"]:
                missing()
            if kind == "project":
                now = now or dict(DEFAULTS[kind], place=dict(column=None, before_id=None), deleted=True)
                fields = self.project_fields(fields, now)
            now = now or dict(flatten(DEFAULTS[kind]), deleted=True)
            seen = fields.pop("revision", None)
            if seen is not None and type(seen) is not int:
                invalid("revision")
            created = fields.pop("created_at", None) if imported else None
            if kind == "app" and "used_at" in fields:
                used = fields.pop("used_at")
                if used is not None:
                    used = moment(used, "used_at", False)
                if used and not creating:
                    await self.conn.execute(
                        f"""UPDATE work_library SET used_at=$4 WHERE {SCOPE} AND id=$3
                        AND (used_at IS NULL OR used_at<$4)""",
                        *self.key,
                        id,
                        used,
                    )
            else:
                used = None
            if kind == "task" and "before_id" in fields and fields["before_id"] is not None:
                identifier(fields["before_id"], "before_id")
            if not imported:
                for f in ("done", "has_command"):
                    if f in fields and type(fields[f]) is not bool:
                        invalid(f)
                for f in fields:
                    if f not in DEFAULTS[kind] and (kind, f) not in (("task", "before_id"), ("project", "place")):
                        invalid(f)
            if kind == "app" and "url" in fields:
                fields["url"] = web_address(fields["url"])
            wanted = flatten(fields)
            if kind == "app":  # An app is a website or a page. The one clears the other, and undo brings it back.
                for one, other in (("url", "page"), ("page", "url")):
                    if wanted.get(one) and wanted[one] != now.get(one):
                        wanted.setdefault(other, None)
            private_updates = {}
            if not imported and isinstance(fields.get("agent"), dict):
                agent = fields["agent"]
                if agent.get("workflow") is not None and not isinstance(agent["workflow"], dict):
                    invalid("agent.workflow")
                if "workflow" in agent and isinstance(now.get("agent.workflow_ref"), dict):
                    ref = now["agent.workflow_ref"]
                    if (agent.get("workflow") or {}).get("id") != ref.get("id"):
                        wanted["agent.workflow"] = agent.get("workflow")
                        private_updates.update({k: None for k in now if k.startswith("agent.workflow_")})
                if "max_calls" in agent and isinstance(now.get("agent.budget"), dict):
                    private_updates["agent.budget"] = dict(
                        now["agent.budget"], start_calls=agent["max_calls"]
                    )
            if "agent" in fields and fields["agent"] is None:
                wanted.update({k: None for k in now if k.startswith("agent.")})
            base = None
            if seen not in (None, revision):
                base = decode(
                    await self.conn.fetchval(
                        f"""SELECT after_item FROM work_changes WHERE {SCOPE}
                    AND kind=$3 AND id=$4 AND revision=$5""",
                        *self.key,
                        kind,
                        id,
                        seen,
                    )
                )
            before = wanted.pop("before_id", None)
            choice = rules.change(now, base, wanted, revision, seen)
            if "conflict" in choice:
                raise Problem(
                    409,
                    "changed",
                    "This was changed on another device. Nothing in this request was saved.",
                    fields=choice["conflict"],
                )
            updates = choice["set"]
            if any(k.startswith("agent.") for k in updates) or "agent.workflow_ref" in private_updates:
                updates.update(private_updates)
            if creating:
                updates["deleted"] = False
            if (
                kind == "task"
                and ("before_id" in fields or creating or "project_id" in updates)
                and before != id
            ):
                updates["before_id"] = before
            if not updates:
                return await self.repeated(receipt)
            if updates.get("url") and now.get("page"):
                receipt["note"] = "The website replaces the page. Undo brings the page back."
            elif updates.get("page") and now.get("url"):
                receipt["note"] = "The page replaces the website. Undo brings the website back."
        else:
            invalid("action")
        after = {**now, **updates}
        if kind == "project":
            return await self.project(action, id, now, updates, dict(receipt, left=left))
        data = {**DEFAULTS[kind], **expand(after)}
        if imported and fields.get("agent") is not None:
            # Preserve the original PC plan including unrecognised fields and explicit nulls.
            data["agent"] = fields["agent"]
        deleted = data.pop("deleted")
        data.pop("before_id", None)
        if action == "undo" and kind != "app":
            try:
                await validate(self, kind, data, {"project_id"} & updates.keys(), imported=True)
            except Problem:
                raise Problem(
                    409, "nothing_to_undo", "This no longer fits the current details. Nothing was put back."
                ) from None
        elif action != "undo":
            checked = set(updates) - {"deleted", "before_id"}
            if not imported and kind == "calendar":
                checked = {k for k in checked if not k.startswith("agent.") or k in flatten(fields)}
            await validate(self, kind, data, checked, imported=imported)
            if "project_id" in updates:
                after["project_id"] = data["project_id"]
            if "conversation_id" in updates:
                after["conversation_id"] = data["conversation_id"]
        if kind == "task":
            done = data.pop("done")
            if done and now.get("done"):
                data["done_at"] = await self.conn.fetchval(
                    f"SELECT data->>'done_at' FROM work_tasks WHERE {SCOPE} AND id=$3", *self.key, id
                )
            else:
                data["done_at"] = datetime.now(UTC).isoformat() if done else None
        title = data.get("name") or data.get("title")
        verb = {
            "create": "Added",
            "change": "Changed",
            "delete": "Deleted",
            "move": "Moved",
            "undo": {True: "Removed", False: "Restored"}.get(updates.get("deleted"), "Undid the change to"),
        }[action]
        summary = f"{verb} {title}."
        here = owner_clock.current.get()
        today = datetime.now(owner_clock.tz(here) or UTC).date()
        if kind == "task" and "done" in updates and not creating:
            summary = f"Marked {title} as " + ("done." if done else "open.")
        elif kind == "task" and "due" in updates and data["due"]:
            summary = f"{verb} {title}, due {words.when(data['due'], here, today)}."
        elif kind == "calendar" and "start" in updates:
            when = words.when(data["start"], data["zone"], today)
            if len(data["start"]) > 10 and data["zone"] != (here or data["zone"]):
                place = words.city(data["zone"])
                when += f" ({place})" if place == "UTC" else f" ({place} time)"
            summary = f"{verb} {title} for {when}."
        if creating:
            await self.conn.execute(
                f"""INSERT INTO {TABLES[kind]}(lane,owner,id,revision,data,created_by,created_at)
                VALUES($1,$2,$3,0,$4,$5,coalesce($6,clock_timestamp()))""",
                *self.key,
                id,
                json.dumps(data),
                json.dumps(self.author),
                moment(created, "created_at", False) if created else None,
            )
            if used:
                await self.conn.execute(
                    f"UPDATE work_library SET used_at=$4 WHERE {SCOPE} AND id=$3", *self.key, id, used
                )
        if kind == "task" and {"deleted", "before_id", "project_id"}.intersection(updates):
            if now.get("project_id") != data["project_id"] and not creating:
                await self.order(id, now.get("project_id"), None, True)
            next_id = await self.order(id, data["project_id"], after.get("before_id"), deleted)
            if action != "undo" and set(updates) == {"before_id"} and next_id == now.get("before_id"):
                return await self.repeated(receipt)
            if not deleted:
                after["before_id"] = next_id
        if creating:
            now = dict(after, deleted=True)
        revision, change_id = await self.log(kind, id, now, after, summary)
        await self.conn.execute(
            f"""UPDATE {TABLES[kind]} SET data=$4,revision=$5,deleted=$6,updated_at=clock_timestamp()
            WHERE {SCOPE} AND id=$3""",
            *self.key,
            id,
            json.dumps(data),
            revision,
            deleted,
        )
        return dict(
            receipt,
            revision=revision,
            change_id=change_id,
            left=left,
            created=creating,
            deleted=deleted,
            summary=summary,
        )

    async def move_in(self, files):
        zone(files.get("zone"))
        for group in ("calendar", "library"):
            if files.get(group) and not isinstance(files[group], list):
                invalid(group)
        board = files.get("board") or {}
        if (
            not isinstance(board, dict)
            or (board.get("columns") is not None and not isinstance(board["columns"], dict))
            or (board.get("order") is not None and not isinstance(board["order"], list))
        ):
            invalid("board")
        await self.lock()
        await self.cards()
        ids = await self.conn.fetch(
            " UNION ".join(f"SELECT id FROM {table} WHERE {SCOPE}" for table in TABLES.values()), *self.key
        )
        from .views import Views

        apps = await Views(self).items("app")
        pages = {a["project_id"]: a["id"] for a in reversed(apps) if a["app"]}
        moved = rules.move_in(
            files,
            dict(
                ids={r["id"] for r in ids},
                pages=pages,
                projects={i: r["board_column"] for i, r in self.projects.items()},
            ),
        )
        counts = {}
        for key, kind in (("calendar", "calendar"), ("library", "app"), ("board", "project")):
            counts[key] = 0
            for item in moved[key]:
                id = item.pop("id")
                try:
                    async with self.conn.transaction():
                        await self.write(
                            kind, "move" if key == "board" else "create", id, item, imported=True
                        )
                        if key == "calendar":
                            for run in moved["entry_runs"]:
                                if run["entry_id"] == id:
                                    await self.conn.execute(
                                        """INSERT INTO work_entry_runs(lane,owner,entry_id,date,run_id)
                                        VALUES($1,$2,$3,$4,$5) ON CONFLICT DO NOTHING""",
                                        *self.key,
                                        id,
                                        day(run["date"]),
                                        identifier(run["run_id"]),
                                    )
                except asyncpg.DataError:
                    moved["skipped"].append(dict(kind=kind, id=id, why=rules.BAD_TEXT))
                except (Problem, ValueError, OverflowError):
                    moved["skipped"].append(dict(kind=kind, id=id, why="This entry could not be read."))
                else:
                    counts[key] += 1
        return dict(moved=counts, kept=moved["kept"], skipped=moved["skipped"])
