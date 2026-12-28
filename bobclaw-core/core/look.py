"""The owner's shared look. Only this module writes look revisions."""

import json
from contextlib import asynccontextmanager
from copy import deepcopy
from pathlib import Path

from core.execution.store import decoded

# ref.py is the app repository's portal/look-shared/ref.py, byte for byte. Nothing of it is written twice.
from core.look_shared.ref import (  # noqa: F401
    CATALOG,
    GROUPS,
    RECOMMENDED,
    RULES,
    changed,
    clean,
    get,
    hard_to_read,
    leaves,
    merge,
    overview,
    resolve,
    rule_for,
    save,
    section,
    tidy,
    undo,
    unknown,
)

SHARED = Path(__file__).with_name("look_shared")


def problems(patch, device=None):
    bad = clean(patch)[1]
    devices = patch.get("devices")
    if isinstance(devices, dict):
        for key, settings in devices.items():
            if isinstance(settings, dict) and (device is None or key == device):
                bad.extend(f"devices.{key}.look.{p}" for p in clean(settings.get("look"))[1])
    return sorted(bad)


def _changed_items(old, new):
    def indexed(items):
        if not isinstance(items, list):
            return {}
        return {
            item["id"]: (i, item)
            for i, item in enumerate(items)
            if isinstance(item, dict) and isinstance(item.get("id"), str)
        }

    left, right = indexed(old), indexed(new)
    return sum(left.get(k) != right.get(k) for k in left.keys() | right.keys())


def _credit_additions(before, patch, agent):
    """Match replaced entries by id, including tiles moved within a device."""
    patch = deepcopy(patch)
    author = None

    def credit(items, previous, pages=False, tiles=None):
        nonlocal author
        if not isinstance(items, list):
            return
        old = {item["id"]: item for item in previous if isinstance(item, dict)
               and isinstance(item.get("id"), str)} if isinstance(previous, list) else {}
        for item in items:
            if not isinstance(item, dict) or not isinstance(item.get("id"), str):
                continue
            prior = old.get(item["id"])
            if prior is None and not pages and tiles and isinstance(item.get("kind"), str):
                prior = tiles.get((item["id"], item["kind"]))
            if prior is not None and "by" in prior:
                item["by"] = prior["by"]
            elif prior is None and agent:
                if author is None:
                    from core.faces.registry import get_registry

                    try:
                        face = get_registry().get_face(agent)
                        author = face.display_name or face.name
                    except KeyError:
                        # A pending approval can outlive the original face.
                        author = agent[:1].upper() + agent[1:]
                item["by"] = author
            else:
                item.pop("by", None)
            if pages:
                credit(item.get("tiles"), get(prior, ("tiles",)), tiles=tiles)

    def layer(change, device=None):
        if not isinstance(change, dict) or not change.keys() & {"home", "actions", "pages"}:
            return
        # Resolution discards a whole invalid list. Retain its identifiable
        # entries when an agent repairs a sibling without an id.
        layers = [get(before, ("devices", device, "look")), before, RECOMMENDED]

        def stored(*path):
            return next((items for doc in layers if isinstance(items := get(doc, path), list)), [])

        pages, home = stored("pages"), stored("home", "tiles")
        tiles = {}
        for group in [home, *(get(page, ("tiles",)) for page in pages)]:
            if isinstance(group, list):
                for tile in group:
                    if isinstance(get(tile, ("id",)), str) and isinstance(tile.get("kind"), str):
                        tiles[tile["id"], tile["kind"]] = tile
        credit(change.get("actions"), stored("actions"))
        credit(change.get("pages"), pages, pages=True, tiles=tiles)
        credit(get(change, ("home", "tiles")), home, tiles=tiles)

    layer(patch)
    if isinstance(patch.get("devices"), dict):
        for device, entry in patch["devices"].items():
            layer(get(entry, ("look",)), device)
    return patch


def summary(before, after):
    def page_tiles(doc):
        pages = doc.get("pages")
        if not isinstance(pages, list):
            return {}
        return {
            page["id"]: page.get("tiles")
            for page in pages
            if isinstance(page, dict) and isinstance(page.get("id"), str)
        }

    tiles = _changed_items(get(before, ("home", "tiles")), get(after, ("home", "tiles")))
    old, new = page_tiles(before), page_tiles(after)
    tiles += sum(_changed_items(old.get(k), new.get(k)) for k in old.keys() | new.keys())
    buttons = _changed_items(before.get("actions"), after.get("actions"))
    pages = _changed_items(before.get("pages"), after.get("pages"))
    counts = [f"{n} {noun}" + ("s" if n > 1 else "") for n, noun in ((pages, "page"), (tiles, "tile"), (buttons, "button")) if n]
    names = [label for label in changed(before, after) if not counts or label != GROUPS["pages"]]
    return ", ".join(names + counts) or ("no changes" if before == after else "appearance")


class LookError(ValueError):
    pass


class Conflict(LookError):
    def __init__(self, revision):
        self.revision = revision
        super().__init__("The look has changed since this was proposed.")


def _validate(value, depth=0):
    if depth > 32:
        raise LookError("The settings are nested too deeply.")
    if isinstance(value, str) and "\0" in value:
        raise LookError("Remove the null character from the settings.")
    if isinstance(value, dict):
        for k, v in value.items():
            _validate(k, depth)
            _validate(v, depth + 1)
    if isinstance(value, list):
        for v in value:
            _validate(v, depth + 1)


def _encode(doc):
    _validate(doc)
    encoded = json.dumps(doc, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    if len(encoded.encode()) > 65536:
        raise LookError("The saved look must fit in 64 KB.")
    return encoded


def _difference(before, after):
    """Turn a restore or selective undo into a reviewable merge patch."""
    if not isinstance(before, dict) or not isinstance(after, dict):
        return after
    return {
        k: _difference(before.get(k), after.get(k))
        for k in before.keys() | after.keys()
        if before.get(k) != after.get(k)
    }


def _view(row):
    item = dict(row)
    item["created_at"] = item["created_at"].isoformat()
    if "patch" in item:
        item["patch"] = decoded(item["patch"])
        item["problems"] = problems(item["patch"])
    return item


@asynccontextmanager
async def transaction(pool, lane, owner):
    async with pool.acquire() as conn, conn.transaction():
        # Also serializes the very first write, when there is no row to lock.
        await conn.execute(
            "SELECT pg_advisory_xact_lock(hashtextextended($1, 0))", json.dumps(["owner_looks", lane, owner])
        )
        yield Looks(conn, lane, owner)


class Looks:
    """Operations within a single locked owner transaction."""

    def __init__(self, conn, lane, owner):
        self.conn = conn
        self.key = lane, owner

    async def read(self):
        row = await self.conn.fetchrow(
            """SELECT revision,patch,author,author_kind,note,created_at FROM owner_looks
               WHERE lane=$1 AND owner=$2 ORDER BY revision DESC LIMIT 1""",
            *self.key,
        )
        return (
            _view(row)
            if row
            else {
                "revision": 0,
                "patch": {},
                "author": self.key[1],
                "author_kind": "human",
                "note": "",
                "created_at": None,
                "problems": [],
            }
        )

    async def history(self, limit=None):
        rows = await self.conn.fetch(
            """SELECT revision,author,author_kind,note,created_at,summary,undoes,saved_name
               FROM owner_looks WHERE lane=$1 AND owner=$2 ORDER BY revision DESC LIMIT $3""",
            *self.key,
            limit,
        )
        return {"items": [_view(r) for r in rows]}

    async def _revision(self, revision):
        if type(revision) is not int or not 0 < revision < 2**63:
            return None
        return await self.conn.fetchrow(
            """SELECT revision,patch,before_patch FROM owner_looks
               WHERE lane=$1 AND owner=$2 AND revision=$3""",
            *self.key,
            revision,
        )

    async def _target(self, operation, revision, name):
        if operation == "undo" and revision is None:
            revision = await self.conn.fetchval(
                """SELECT max(r.revision) FROM owner_looks r
                   WHERE lane=$1 AND owner=$2 AND author_kind='agent' AND undoes IS NULL AND saved_name IS NULL
                   AND NOT EXISTS (SELECT 1 FROM owner_looks u WHERE u.lane=$1 AND u.owner=$2
                                   AND u.undoes=r.revision)""",
                *self.key,
            )
        if operation == "restore" and name is not None:
            saved = await self.conn.fetch(
                """SELECT revision,saved_name FROM owner_looks
                   WHERE lane=$1 AND owner=$2 AND saved_name IS NOT NULL ORDER BY revision DESC""",
                *self.key,
            )
            for item in saved:
                if item["saved_name"].casefold() == name.casefold():
                    revision = item["revision"]
                    break
            else:
                choices = ", ".join(dict.fromkeys(item["saved_name"] for item in saved))
                raise LookError(f"Choose a saved look from {choices}." if choices else "No looks have been named yet.")
        if revision is None and operation == "undo":
            raise LookError("There are no more agent changes to undo.")
        row = await self._revision(revision)
        if not row:
            recent = (await self.history(limit=30))["items"]
            choices = ", ".join(str(item["revision"]) for item in recent)
            raise LookError(f"Choose a recent version from {choices}." if choices else "There are no saved versions yet.")
        return row

    async def _propose(self, conversation, details):
        expired = await self.conn.fetchval(
            """UPDATE approvals SET status='expired', decided_at=now()
               WHERE user_id=$1 AND conversation_id=$2 AND action_type='look_change'
               AND status='pending' RETURNING id""",
            self.key[1],
            conversation,
        )
        approval = await self.conn.fetchval(
            """INSERT INTO approvals(user_id,conversation_id,action_type,details)
               VALUES ($1,$2,'look_change',$3) RETURNING id""",
            self.key[1],
            conversation,
            json.dumps(details),
        )
        return {"status": "pending", "approval_id": str(approval), "replaced": expired is not None}

    async def write(
        self,
        operation,
        *,
        agent=None,
        conversation=None,
        patch=None,
        base_revision=None,
        note="",
        revision=None,
        name=None,
        undoes=None,
        saved_name=None,
        restoring=False,
    ):
        current = await self.read()
        head, before = current["revision"], current["patch"]
        if not isinstance(note, str) or name is not None and not isinstance(name, str):
            raise LookError("Use text for the note and name.")
        _validate(note)
        _validate(name)
        note = " ".join(note.splitlines())
        if operation == "update":
            if not isinstance(patch, dict) or type(base_revision) is not int or base_revision < 0:
                raise LookError("Send the settings and the version you started from.")
            _validate(patch)
            base = before
            if base_revision != head:
                if base_revision == 0:
                    base = {}
                else:
                    row = await self._revision(base_revision)
                    if not row:
                        raise Conflict(head)
                    base = decoded(row["patch"])
            if not restoring and undoes is None:
                patch = _credit_additions(before, patch, agent)
            result = save(before, base, patch)
            if "conflict" in result:
                raise Conflict(head)
            after = result["patch"]
        else:
            if operation in ("undo", "restore"):
                row = await self._target(operation, revision, name)
                after = decoded(row["patch"])
                if operation == "undo":
                    undoes = row["revision"]
                    after = undo(before, decoded(row["before_patch"]), after)
                    note = "Undid a change"
                else:
                    note = "Restored a saved look"
            elif operation == "reset":
                after, note = {}, "Back to recommended"
            elif operation == "save" and name and name.strip():
                after, saved_name, note = before, name, "Saved this look"
            else:
                raise LookError("Choose a name for this look.")
            patch, base_revision = _difference(before, after), head

        document = _encode(after)
        if conversation is not None:
            details = {"patch": patch, "base_revision": base_revision, "note": note, "agent": agent}
            if operation == "restore":
                details["restoring"] = True
            if saved_name is not None:
                details["saved_name"] = saved_name
            if undoes is not None:
                details["undoes"] = undoes
            proposal = await self._propose(conversation, details)
            return {**proposal, "summary": summary(before, after)}

        kind = "agent" if agent is not None else "human"
        row = await self.conn.fetchrow(
            """INSERT INTO owner_looks(lane,owner,revision,patch,before_patch,author,author_kind,
                                        note,summary,undoes,saved_name)
               VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11)
               RETURNING revision,patch,author,author_kind,note,created_at,summary""",
            *self.key,
            head + 1,
            document,
            json.dumps(before),
            agent or self.key[1],
            kind,
            note,
            summary(before, after),
            undoes,
            saved_name,
        )
        await self.conn.execute(
            """DELETE FROM owner_looks WHERE lane=$1 AND owner=$2 AND revision IN (
                   SELECT revision FROM owner_looks WHERE lane=$1 AND owner=$2
                   AND author_kind=$3 AND saved_name IS NULL ORDER BY revision DESC OFFSET 200
               )""",
            *self.key,
            kind,
        )
        return _view(row)
