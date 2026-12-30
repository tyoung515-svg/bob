"""Projects can be changed in full: priority, texts, place, merge, archive and undo, by the owner and by Bob."""

import asyncio
import json
import sys
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from core.execution import chat_records, timer_context
from core.execution.models import Authority
from core.execution.store import EXECUTION_MIGRATIONS, Store
from core.inspection import Inspection
from core.portal_resources import register_project_folder
from core.tools.results import Ledger
from core.tools.shared_work import work_change, work_read
from core.work.store import decode, transaction
from test_wake_postgres import seed_run
from tests.test_detached_turns_postgres import new_broker
from tests.test_look_api import context
from tests.test_work_2_postgres import DAY, api, call, core, db  # noqa: F401

pytestmark = pytest.mark.asyncio
MIGRATION = Path(__file__).parents[2] / "migrations/2026-12-29_project_priority.sql"


@pytest.fixture
def turn(db, monkeypatch):  # noqa: F811
    """The tools of one turn of the owner. ``may`` false: a change waits for them."""
    pool, scope = db
    monkeypatch.setattr(chat_records, "POOL", pool)

    def begin(may=True):
        return timer_context.current.set(dict(context(scope), may_change=may))

    token = begin()
    yield begin
    timer_context.current.reset(token)


async def change(action, id=None, **fields):
    return await work_change.ainvoke(dict(kind="project", action=action, id=id, fields=fields))


async def seed(pool, *names, **fields):
    ids = {}
    for n, name in enumerate(names):
        ids[name] = await pool.fetchval(
            """INSERT INTO projects(user_id,name,description,instructions,priority,updated_at)
            VALUES('owner',$1,$2,$3,$4,now()-$5*interval '1 hour') RETURNING id::text""",
            name, fields.get("description", f"About {name}."), fields.get("instructions"), fields.get("priority"), n)
    return ids


async def test_the_refused_changes_of_29_december(db, api, turn):  # noqa: F811
    pool, scope = db
    ids = await seed(pool, "Nightlight", "Marble Run", "Yard fence", "E-Bike", "Camper van", "Map wall", priority="low")
    listed = await work_read.ainvoke(dict(kind="project", limit=100))
    assert listed["total"] == 6 and {r["priority"] for r in listed["items"]} == {"low"}
    assert "About Marble Run." in [r["description"] for r in listed["items"]] and "more" not in listed
    ledger = Ledger()
    for action, fields in (("update", {"priority": "medium"}), ("edit", {}), ("change", {"title": "x"}),
                           ("change", {"priority": "urgent"}), ("move", {"column": "doing"})):
        refused = await change(action, ids["Nightlight"], **fields)
        assert not refused["done"] and refused["error"]["code"] == "invalid_args"
        assert "priority (high, medium, low or none)" in refused["allowed"] and "change" in refused["allowed"]
        ledger.add("work_change", dict(action=action, fields=fields), True, str(refused), str(refused))
    assert ledger.render(can_page=False).count("| failed |") == 5
    odd = await work_change.ainvoke(dict(kind="projects", action="change", id="x", fields={}))
    assert odd["allowed"] == "Use kind project, task, calendar or app."
    names = ("Nightlight", "Marble Run", "Yard fence", "E-Bike", "Camper van")
    for name in names:
        done = await change("change", ids[name], priority="medium")
        assert done["done"] and done["summary"] == f"Set {name} to medium priority."
    merged = await change("merge", ids["Map wall"], into=ids["Nightlight"], name="Nightlight and Map wall")
    assert merged["done"] and merged["id"] == ids["Nightlight"]
    assert merged["summary"] == "Merged Map wall into Nightlight and Map wall."
    now = {r["name"]: r for r in (await call(api, "GET", "/projects"))["items"]}
    assert set(now) == {"Nightlight and Map wall", *names[1:]} and {r["priority"] for r in now.values()} == {"medium"}
    assert now["Nightlight and Map wall"]["description"] == "About Nightlight.\n\nFrom Map wall:\nAbout Map wall."
    assert (await change("undo"))["summary"] == "Undid the merge of Map wall into Nightlight."
    now = {r["name"]: r for r in (await call(api, "GET", "/projects"))["items"]}
    assert set(now) == set(ids) and now["Map wall"]["priority"] == "low"
    assert now["Nightlight"]["description"] == "About Nightlight." and now["Nightlight"]["priority"] == "medium"
    assert (await change("undo"))["summary"] == "Undid the change to Camper van."


async def test_merge_takes_everything_along_and_undo_brings_it_back(db, api, turn, tmp_path, monkeypatch):  # noqa: F811
    pool, scope = db
    ids = await seed(pool, "Kite", "Glue")
    a, b, chat = ids["Glue"], ids["Kite"], scope.conversation_id
    monkeypatch.setattr("core.tool_jobs.service.lane_root", lambda: tmp_path)
    (tmp_path / "projects" / a).mkdir(parents=True)
    register_project_folder(tmp_path, "owner", a, "projects/" + a, "Glue")
    await pool.execute("UPDATE conversations SET project_id=$1 WHERE id=$2", UUID(a), chat)
    await pool.execute(
        """INSERT INTO builder_modes(lane,owner,conversation_id,project_id,mode,session_id,session_until)
        VALUES($1,$2,$3,$4,'yolo','old',0)""", *scope.key, UUID(a))
    for id, project in (("b1", b), ("a1", a), ("b2", b), ("a2", a), ("gone", a)):
        await call(api, "POST", "/tasks", dict(id=id, title=id, project_id=project), 201)
    gone = await call(api, "DELETE", "/tasks/gone")
    await call(api, "POST", "/calendar", dict(id="day", title="Day", start=DAY, zone="UTC", project_id=a), 201)
    await call(api, "POST", "/library", dict(id="app", name="App", project_id=a), 201)
    await call(api, "PATCH", f"/projects/{a}/board", dict(column="review"))

    async def places():
        tasks = (await call(api, "GET", "/tasks"))["items"]
        return ({t["id"]: (t["project_id"], t["position"]) for t in tasks},
                (await call(api, "GET", "/library"))["items"][0]["project_id"],
                decode(await pool.fetchval("SELECT data FROM work_entries"))["project_id"],
                str(await pool.fetchval("SELECT project_id FROM conversations WHERE id=$1", chat)))

    before = await places()
    done = await change("merge", a, into=b, description="Kites and glue.")
    assert done["done"] and done["note"] == "The files of Glue stay in its own folder, with the archived project."
    assert await places() == ({"b1": (b, 1), "b2": (b, 2), "a1": (b, 3), "a2": (b, 4)}, b, b, b)
    mode = await pool.fetchrow("SELECT * FROM builder_modes")
    assert str(mode["project_id"]) == b and mode["mode"] == "approve" and mode["session_id"] != "old"
    # The chat that asked was in the merged project. It can still use its tools, also to undo.
    assert (await work_read.ainvoke(dict(kind="tasks", project_id=b)))["total"] == 4
    assert (await call(api, "POST", "/work/undo", dict(change_id=gone["change_id"])))["item"]["project_id"] == b
    await call(api, "DELETE", "/tasks/gone")
    await call(api, "PATCH", "/tasks/a2", dict(project_id=None))
    await call(api, "POST", f"/projects/{b}", dict(instructions="Later."))
    undone = await call(api, "POST", "/work/undo", dict(change_id=done["change_id"]))
    assert undone["left"] == [] and undone["item"]["name"] == "Kite"
    after = await places()
    assert after[0] == {**before[0], "a1": (a, 1), "a2": (None, 1)} and after[1:] == before[1:]
    kite = await call(api, "GET", f"/projects/{b}")
    assert kite["description"] == "About Kite." and kite["instructions"] == "Later."
    assert (await call(api, "GET", f"/projects/{a}?full=1"))["board_column"] == "review"
    again = await call(api, "POST", "/work/undo", dict(change_id=done["change_id"]))
    assert again["change_id"] == undone["change_id"] and await places() == after
    assert (await work_read.ainvoke(dict(kind="tasks", project_id=a)))["total"] == 1


async def test_merge_refusals(db, api, turn):  # noqa: F811
    pool, scope = db
    ids = await seed(pool, "One", "Two")
    a, b = ids["One"], ids["Two"]
    other = await pool.fetchval("INSERT INTO projects(user_id,name) VALUES('other','Private') RETURNING id::text")
    for into, code in ((a, "invalid_args"), (None, "invalid_args"), (other, "not_found"), (str(uuid4()), "not_found")):
        refused = await change("merge", a, into=into)
        assert refused["error"]["code"] == code
        assert ("into" in refused.get("allowed", "")) is (code == "invalid_args")
    assert (await change("merge", other, into=a))["error"]["code"] == "not_found"
    # The same id in capitals.
    assert (await change("merge", a, into=a.upper()))["error"]["detail"] == "Choose another project to put it in."
    await call(api, "POST", f"/projects/{a}/merge", dict(into=a.upper()), 422)
    async with pool.acquire() as conn:
        await seed_run(conn, scope, "busy")
        await conn.execute("UPDATE agent_runs SET request=jsonb_build_object('project_id',$1::text)", a)
    # A paused run can go on later, but not in an archived project.
    for status in ("running", "paused", "cancelling"):
        await pool.execute("UPDATE agent_runs SET status=$1", status)
        assert (await change("merge", a, into=b))["error"] == dict(
            code="busy", detail="Work in One is not finished. Stop it or let it finish, then try again.")
    assert await pool.fetchval("SELECT count(*) FROM work_changes") == 0
    await pool.execute("UPDATE agent_runs SET status='completed'")
    assert (await change("merge", a, into=b))["done"]


async def test_a_change_that_waits_names_every_part(db, api, turn):  # noqa: F811
    pool, scope = db
    ids = await seed(pool, "One", "Two")
    a, b = ids["One"], ids["Two"]
    turn(False)

    async def decide(row, status=200):
        return await call(api, "POST", f"/approvals/{row['approval_id']}/decide", dict(decision="approve"), status)

    first = await change("change", a, priority="high", instructions="Be brief.")
    assert first["waiting"] and first["summary"] == "Waiting for you under Needs you. Change One."
    card = await call(api, "GET", "/approvals/" + first["approval_id"])
    assert card["about"]["title"] == "Change your projects?"
    assert card["details"] == {"What": "Change One", "Priority": "high (was none)",
                               "Instructions": "Be brief. (was no instructions)", "Asked by": "Assistant"}
    merge = await change("merge", a, into=b)
    assert merge["summary"].endswith("Merge One into Two.")
    card = await call(api, "GET", "/approvals/" + merge["approval_id"])
    then = "One is archived. Its chats, tasks, calendar entries and apps move to Two."
    assert card["about"]["facts"][:2] == [dict(label="What", value="Merge One into Two"), dict(label="Then", value=then)]
    assert card["details"]["Then"] == then and "From One: / About One." in str(card["about"])
    stale = await change("merge", a, into=b)
    new = await change("create", name="Three", column="planned", priority="Low")
    card = await call(api, "GET", "/approvals/" + new["approval_id"])
    assert card["details"]["Place"] == "Planned, at the end" and card["details"]["Priority"] == "low"
    assert (await call(api, "GET", "/projects"))["total"] == 2 and not await pool.fetchval("SELECT count(*) FROM work_changes")
    # While work runs the card stays, and can be approved afterwards.
    async with pool.acquire() as conn:
        await seed_run(conn, scope, "busy")
        await conn.execute("UPDATE agent_runs SET request=jsonb_build_object('project_id',$1::text)", a)
    assert (await decide(merge, 409))["error"]["code"] == "busy"
    row = await pool.fetchrow("SELECT status,decided_at,approved_by FROM approvals WHERE id=$1", UUID(merge["approval_id"]))
    assert tuple(row) == ("pending", None, None) and (await call(api, "GET", "/projects"))["total"] == 2
    await pool.execute("UPDATE agent_runs SET status='completed'")
    await decide(merge)
    await decide(new)
    assert [r["name"] for r in (await call(api, "GET", "/projects"))["items"]] == ["Three", "Two"]
    assert (await decide(first, 409))["error"]["code"] == "changed"
    assert (await decide(stale, 409))["error"]["code"] == "changed"
    undo = await change("undo", a)
    assert undo["summary"].endswith("Undo the merge of One into Two.")
    card = await call(api, "GET", "/approvals/" + undo["approval_id"])
    assert card["details"]["Then"] == "One comes back with its chats, tasks, calendar entries and apps."
    await decide(undo)
    assert {r["name"] for r in (await call(api, "GET", "/projects"))["items"]} == {"One", "Two", "Three"}


async def test_bob_undoes_a_merge_made_elsewhere(db, api, turn):  # noqa: F811
    pool, scope = db
    ids = await seed(pool, "Kite", "Glue", "Yarn")
    a, b, chat = ids["Glue"], ids["Kite"], scope.conversation_id
    await pool.execute("UPDATE conversations SET project_id=$1 WHERE id=$2", UUID(a), chat)
    await call(api, "POST", "/tasks", dict(id="t", title="t", project_id=a), 201)
    await call(api, "POST", f"/projects/{a}/merge", dict(into=b))
    await call(api, "POST", f"/projects/{b}", dict(priority="high"))
    refused = await change("undo")
    assert refused["error"]["code"] == "not_found" and "undo with an id" in refused["allowed"]
    gone = await work_read.ainvoke(dict(kind="project", archived=True))
    assert [(r["id"], r["name"]) for r in gone["items"]] == [(a, "Glue")]
    assert [e["action"] for e in gone["examples"]] == ["restore", "undo"]
    # The id of the archived project finds the merge, also below a later change.
    assert (await change("undo", a.upper()))["summary"] == "Undid the merge of Glue into Kite."
    assert (await call(api, "GET", "/tasks"))["items"][0]["project_id"] == a
    assert str(await pool.fetchval("SELECT project_id FROM conversations WHERE id=$1", chat)) == a
    kite = await call(api, "GET", "/projects/" + b)
    assert (kite["description"], kite["priority"]) == ("About Kite.", "high")
    # The id of the project it went into finds the last change to that one.
    assert (await change("undo", b))["summary"] == "Undid the change to Kite."
    assert (await call(api, "GET", "/projects/" + b))["priority"] is None
    for id in (b, ids["Yarn"], str(uuid4())):
        assert (await change("undo", id))["error"]["code"] == "not_found"
    # The other person's changes stay out of reach.
    other = await pool.fetchval("INSERT INTO projects(user_id,name) VALUES('other','Private') RETURNING id::text")
    async with transaction(pool, scope.lane, "other") as store:
        await store.write("project", "change", other, dict(name="Mine"))
    assert (await change("undo", other))["error"]["code"] == "not_found"
    assert await pool.fetchval("SELECT name FROM projects WHERE id=$1", UUID(other)) == "Mine"


async def test_cards_of_a_page_stay_with_it(db, api, turn):  # noqa: F811
    pool, scope = db
    ids = await seed(pool, "Kite", "Glue")
    a, b = ids["Glue"], ids["Kite"]
    for id in ("one", "two"):
        await call(api, "POST", "/library", dict(id=id, name=id, project_id=a), 201)
    await pool.execute(
        """INSERT INTO builder_approvals(id,lane,owner,conversation_id,project_id,session_id,turn_id,mode,detail,kind,
        summary,payload,state,execution_state,expires_at) VALUES('x',$1,$2,$3,$4,'s','t','approve','{}','edit','fs_write',
        '{"args":{"path":"index.html"}}','allowed','completed',0)""", *scope.key[:2], scope.conversation_id, UUID(a))

    async def cards():
        return {(r["project_id"], r["opens"]) for r in (await call(api, "GET", "/library"))["items"]}

    assert await cards() == {(a, "anywhere")}
    note = "The Library cards of Glue open a page there, so they stay too. Undo brings them back."
    turn(False)
    waits = await change("merge", a, into=b)
    card = await call(api, "GET", "/approvals/" + waits["approval_id"])
    assert card["details"]["Then"] == (
        "Glue is archived. Its chats, tasks and calendar entries move to Kite. " + note)
    turn()
    assert (await change("merge", a, into=b))["note"] == note
    assert await cards() == {(None, None)}
    assert (await change("undo"))["done"] and await cards() == {(a, "anywhere")}


async def test_a_merge_keeps_every_text(db, api, turn):  # noqa: F811
    pool, scope = db
    ids = await seed(pool, "One", "Two", description="Same\n\nlines")
    a, b = ids["One"], ids["Two"]
    await call(api, "POST", "/projects/" + a, dict(instructions="Be brief"))
    await call(api, "POST", "/projects/" + b, dict(instructions="Always Be briefly polite"))
    assert (await change("merge", a, into=b))["done"]
    row = await call(api, "GET", "/projects/" + b)
    assert row["instructions"] == "Always Be briefly polite\n\nFrom One:\nBe brief" and row["description"] == "Same\n\nlines"


async def test_an_id_in_capitals_is_the_same_project(db, api, turn):  # noqa: F811
    pool, scope = db
    ids = await seed(pool, "One", "Two")
    a, b = ids["One"], ids["Two"]
    for id in (a, b):
        assert (await change("move", id.upper(), column="review"))["done"]
    assert (await change("change", a.upper(), priority="high"))["id"] == a
    await change("move", b.upper(), column="review", before_id=a.upper())
    rows = (await call(api, "GET", "/projects"))["items"]
    assert {r["name"]: r["board_position"] for r in rows} == {"One": 2, "Two": 1}


async def test_archive_restore_and_undo_keep_the_chat_that_asked(db, api, turn):  # noqa: F811
    pool, scope = db
    a = (await seed(pool, "Trip"))["Trip"]
    await pool.execute("UPDATE conversations SET project_id=$1 WHERE id=$2", UUID(a), scope.conversation_id)
    for back in (lambda: change("restore", a), lambda: change("undo")):
        assert (await change("delete", a))["summary"] == "Archived Trip."
        assert (await change("delete", a))["summary"] == "Already up to date."
        assert (await change("change", a, priority="low"))["error"]["code"] == "not_found"
        assert await pool.fetchval("SELECT is_archived FROM projects") is True
        assert (await back())["summary"] == "Restored Trip."
        assert str(await pool.fetchval("SELECT project_id FROM conversations WHERE id=$1", scope.conversation_id)) == a
    made = await change("create", name=" Garden ", priority="High", description="Seeds")
    assert made["summary"] == "Added Garden."
    row = await call(api, "GET", "/projects/" + made["id"])
    assert (row["name"], row["priority"], row["description"]) == ("Garden", "high", "Seeds")
    assert (await change("change", made["id"], priority="none"))["summary"] == "Set Garden to no priority."
    assert (await change("change", made["id"], priority=None))["change_id"] is None
    assert (await change("change", made["id"], name="Yard"))["summary"] == "Renamed Garden to Yard."
    moved = await change("change", made["id"], column="review", priority="low")
    assert moved["summary"] == "Changed Yard."
    row = await call(api, "GET", f"/projects/{made['id']}?full=1")
    assert row["board_column"] == "review" and row["priority"] == "low"
    for _ in range(3):
        assert (await change("undo"))["done"]
    row = await call(api, "GET", f"/projects/{made['id']}?full=1")
    assert (row["name"], row["priority"], row["board_column"]) == ("Garden", "high", None)
    assert (await change("undo"))["summary"] == "Archived Garden."
    assert (await call(api, "GET", "/projects"))["total"] == 1
    assert (await change("create", name=" "))["error"]["detail"] == "Give it a name."
    assert (await change("create", "garden", name="x"))["field"] == "id"


async def test_the_apps_change_priority_and_merge(db, api, monkeypatch, tmp_path):  # noqa: F811
    broker = new_broker(api, monkeypatch, tmp_path)
    error = sys.modules[type(broker).__module__].BrokerError

    async def pc(op, **kw):
        return await asyncio.to_thread(broker._handlers[op], kw)

    try:
        one, two = str(uuid4()), str(uuid4())
        made = (await pc("projects.create", id=one, name="One", priority="high", board_column="planned"))["project"]
        assert made["priority"] == "high" and made["change_id"]
        assert (await pc("projects.create", id=one, name="Again"))["project"]["name"] == "One"
        # What an app from before priority sends, and what it gets.
        made = await call(api, "POST", "/projects", dict(id=two, name="Two", description="Old"), 201)
        assert made["priority"] is None and made["name"] == "Two"
        row = (await pc("projects.update", id=two, name="Two!"))["project"]
        assert row["name"] == "Two!" and row["description"] == "Old" and row["priority"] is None
        row = (await pc("projects.update", id=two, priority="medium"))["project"]
        assert row["priority"] == "medium" and row["description"] == "Old"
        assert (await pc("work.undo", change_id=row["change_id"]))["item"]["priority"] is None
        for value in ("urgent", 5):
            with pytest.raises(error) as bad:
                await pc("projects.update", id=two, priority=value)
            assert bad.value.code == "invalid_args"
        assert (await call(api, "POST", "/projects/" + two, dict(name=" "), 400))["error"] == "name cannot be blank"
        assert {r["id"]: r["priority"] for r in (await pc("projects.list", known="x"))["items"]} == {one: "high", two: None}
        merged = await pc("projects.merge", id=two, into=one)
        assert merged["item"]["id"] == one and merged["item"]["description"] == "Old"
        # The same tap sent again, after its answer was lost.
        assert (await pc("projects.merge", id=two, into=one))["change_id"] == merged["change_id"]
        undone = await pc("work.undo", change_id=merged["change_id"])
        assert undone["kind"] == "project" and undone["item"]["description"] is None
        gone = await pc("projects.delete", id=two)
        assert gone["deleted"] and (await pc("work.undo", change_id=gone["change_id"]))["item"]["id"] == two
        with pytest.raises(error) as missing:
            await pc("projects.delete", id=str(uuid4()))
        assert missing.value.code == "project_not_found"
        with pytest.raises(error) as same:
            await pc("projects.merge", id=two, into=two)
        assert same.value.code == "invalid_args" and same.value.detail == "Choose another project to put it in."
        created = await call(api, "POST", "/projects", dict(name="Three", priority="low"), 201)
        assert (await call(api, "POST", "/work/undo", dict(change_id=created["change_id"])))["item"] is None
    finally:
        broker.shutdown()


async def test_projects_list_is_whole_and_says_when_it_is_not(db, monkeypatch):  # noqa: F811
    pool, scope = db
    await pool.execute(
        """INSERT INTO projects(user_id,name,priority,description,updated_at)
        SELECT 'owner','P'||n,(ARRAY[NULL,'low','high','medium'])[n%4+1],repeat('x',900),now()-n*interval '1 minute'
        FROM generate_series(1,25) n""")
    from core.execution.api import policy_epoch
    from core.config import config
    monkeypatch.setattr(config, "BOBCLAW_SECRET", "projects-list-test")
    monkeypatch.setattr("core.execution.owner.check_epoch", lambda auth: asyncio.sleep(0))
    auth = Authority(scope.lane, "owner", "owner", {}, "portal", policy_epoch=policy_epoch(config.BOBCLAW_SECRET))
    reads = Inspection(type("A", (), {"store": Store(pool, scope.lane)})())

    async def listed(**args):
        return await reads.command(auth, "projects_list", args, visible_faces=[])

    whole = await listed()
    assert len(whole["items"]) == whole["total"] == 25 and whole["next_offset"] is None and "more" not in whole
    order = [r["priority"] for r in whole["items"]]
    assert order == ["high"] * 6 + ["medium"] * 6 + ["low"] * 7 + [None] * 6
    assert [r["name"] for r in whole["items"][:3]] == ["P2", "P6", "P10"]
    assert all(len(r["description"]) == 401 and "column" in r for r in whole["items"])
    assert len(json.dumps(whole)) < 50000
    for _ in range(4):
        await pool.execute("INSERT INTO conversations(user_id,project_id) VALUES('owner',$1)", UUID(whole["items"][0]["id"]))
    first, second = (await listed())["items"][:2]
    assert (len(first["conversations"]), first["conversation_count"], first["conversations_truncated"]) == (3, 4, True)
    assert second["conversations_truncated"] is False
    await pool.execute("INSERT INTO projects(user_id,name) SELECT 'owner','Q'||n FROM generate_series(1,110) n")
    names, offset = [], 0
    while offset is not None:
        part = await listed(offset=offset, limit=500)
        names += [r["name"] for r in part["items"]]
        assert part["total"] == 135
        assert ("This is not the whole list" in part.get("more", "")) is (part["next_offset"] is not None)
        offset = part["next_offset"]
    assert len(names) == len(set(names)) == 135


async def test_the_priority_line_becomes_the_field_once(db):  # noqa: F811
    pool, scope = db
    assert MIGRATION.name in EXECUTION_MIGRATIONS
    line = "Priority: low (as of 29 December 2026)."
    texts = {
        f"Boxes.\n\nNext: test.\n\n{line}\nFiles: ~/x": ("low", "Boxes.\n\nNext: test.\n\nFiles: ~/x"),
        line.replace("low", "high"): ("high", ""),
        "Text\n" + line.replace("low", "medium"): ("medium", "Text\n"),
        "Priority: low": (None, "Priority: low"),
        "Say " + line: (None, "Say " + line),
        "Nothing": (None, "Nothing"),
        None: (None, None),
    }
    async with pool.acquire() as conn:
        await conn.execute("ALTER TABLE projects DROP COLUMN priority")
        ids = {await conn.fetchval("INSERT INTO projects(name,description) VALUES('x',$1) RETURNING id", t): t for t in texts}
        for _ in range(2):
            await conn.execute(MIGRATION.read_text())
            for id, text in ids.items():
                row = await conn.fetchrow("SELECT priority,description FROM projects WHERE id=$1", id)
                assert tuple(row) == texts[text]
        # Written by hand later, it stays text.
        await conn.execute("UPDATE projects SET description=$1,priority=NULL", line)
        await conn.execute(MIGRATION.read_text())
        assert await conn.fetchval("SELECT count(*) FROM projects WHERE description=$1 AND priority IS NULL", line) == 7


async def test_an_older_change_can_still_be_undone(db, api):  # noqa: F811
    """A board move from before this version is stored with its place alone."""
    pool, scope = db
    a = (await seed(pool, "Trip"))["Trip"]
    async with transaction(pool, *scope.key[:2]) as store:
        r = await store.write("project", "move", a, dict(column="planned"))
        place = {"place": {"column": "planned", "before_id": None}}
        await store.conn.execute(
            "UPDATE work_changes SET before_item=$1,after_item=$2", json.dumps({"place": {"column": None, "before_id": None}}),
            json.dumps(place))
    undone = await call(api, "POST", "/work/undo", dict(change_id=r["change_id"]))
    assert undone["item"]["board_column"] is None and undone["item"]["name"] == "Trip"
