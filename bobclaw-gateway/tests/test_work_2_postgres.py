"""Frozen contract and cross-device work, with committed disposable Postgres transactions."""

import asyncio
import base64
import json
import sys
from datetime import UTC, date, datetime
from types import SimpleNamespace
from urllib.parse import parse_qsl, urlsplit
from uuid import UUID, uuid4

import auth
import pytest
import pytest_asyncio
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from app_state import CONVERSATION_STATE_KEY, POSTGRES_POOL_KEY
from config import config
from conversation_turns import TURN_RUNTIME, TurnRuntime
from core import channel_origin, owner_clock, workflow_surface
from core.builder.service import Builder
from core.execution import chat_records, timer_context
from core.execution.models import TOPOLOGY, Authority, start_request
from core.execution.store import Store
from core.execution.workflows import WorkflowService
from core.portal_resources import register_project_folder
from core.tools import delegate
from core.tools.memory_tools import memory_tool_face_id
from core.tools.shared_work import work_change, work_read
from core.work import rules
from core.work.run import run_now
from core.work.store import decode, transaction
from live_replies import OFFERS
from routers import agent_services, approvals, channels, chat, conversations, projects, shared_work
from test_wake_postgres import seed_run
from test_workflow_authority import Runtime, proposal_args
from tests import test_wake_turns_postgres as turns
from tests.test_detached_turns_postgres import new_broker
from tests.test_look_api import context
from tests.test_wake_discovery_contract import BROKER, load_broker
from tests.test_work_1_postgres import EXAMPLES, follow, headers, phone_token, take

db, core = turns.db, turns.core
pytestmark = pytest.mark.asyncio
DAY = "2026-12-27"


@pytest_asyncio.fixture
async def api(db, core):
    pool, scope = db
    app = web.Application(middlewares=[auth.auth_middleware])
    app[POSTGRES_POOL_KEY] = pool
    app[CONVERSATION_STATE_KEY] = {}
    app[TURN_RUNTIME] = TurnRuntime(pool)
    for mod in (projects, conversations, shared_work, approvals, chat, agent_services):
        app.router.add_routes(mod.router)
    async with TestClient(TestServer(app), headers=headers(auth.create_portal_token("owner", {}))) as client:
        yield client


async def call(client, method, path, body=None, status=200):
    response = await client.request(method, path, json=body)
    assert response.status == status, (path, response.status, await response.text())
    return await response.json()


async def test_reference_examples_and_broker(monkeypatch):
    for case in EXAMPLES["cases"]:
        name = case["rule"]
        if name not in ("occurrences", "today", "dots", "entry_state", "place", "change", "undo", "move_in"):
            continue
        args = dict(case["input"])
        for k in ("first", "last", "day", "week_from"):
            if args.get(k) and name != "change":
                args[k] = date.fromisoformat(args[k])
        if name in ("today", "dots", "entry_state"):
            args["now"] = rules.at(args["now"])
        assert getattr(rules, name)(**args) == case["expect"], case["name"]
    mod = load_broker(BROKER, monkeypatch)
    seen = []

    def rest(method, path, **kw):
        seen.append((method, path, kw))

    broker = mod.Broker(SimpleNamespace(rest=rest), dict(sub="owner", token_type="portal"), None)
    assert set(OFFERS) - {"replies.failure"} == {case["op"] for case in EXAMPLES["routes"] if case["op"]}
    for case in EXAMPLES["routes"]:
        op = case["op"]
        if op not in mod.SHARED_OPERATIONS:
            continue
        url = urlsplit(case["path"])
        args = dict(parse_qsl(url.query)) if url.query else dict(case["body"] or {})
        if "{id}" in mod.SHARED_OPERATIONS[op][1]:
            args["id"] = url.path.split("/")[2]
        broker._handlers[op](args)
        method, path, kw = seen[-1]
        assert (method, path, kw.get("body")) == (case["method"], url.path, case["body"])
        assert (kw.get("params") or {}) == dict(parse_qsl(url.query))


async def test_two_devices_conflicts_undo_ownership_and_broker(db, api, monkeypatch, tmp_path):
    pool, scope = db
    broker = new_broker(api, monkeypatch, tmp_path)
    try:

        async def pc(op, **kw):
            return await asyncio.to_thread(broker._handlers[op], kw)

        first = await pc("tasks.create", id="task", title="Buy basil")
        assert first["item"]["position"] == 1
        revision = first["item"]["revision"]
        one, two = await asyncio.gather(
            pc("tasks.change", id="task", revision=revision, notes="Fresh"),
            call(api, "PATCH", "/tasks/task", dict(revision=revision, title="Buy mint")),
        )
        assert one["change_id"] != two["change_id"]
        r = await call(api, "PATCH", "/tasks/task", dict(revision=revision, title="Basil", done=True), 409)
        assert r["fields"] == ["title"] and r["item"]["done_at"] is None
        assert r["item"]["notes"] == "Fresh"
        assert (await pc("tasks.create", id="task", title="ignore"))["item"] == r["item"]
        with pytest.raises(sys.modules[type(broker).__module__].BrokerError) as conflict:
            await pc("tasks.change", id="task", title="Try again", revision=revision)
        assert conflict.value.work_fields["item"] == r["item"]
        change = await pc("tasks.change", id="task", done=True, title="Mint")
        assert change["item"]["done_at"]
        await pc("tasks.change", id="task", title="Again")
        undo = await pc("work.undo", change_id=change["change_id"])
        assert undo["left"] == ["title"] and not undo["item"]["done_at"]
        with pytest.raises(sys.modules[type(broker).__module__].BrokerError) as clash:
            await pc("work.undo", change_id=change["change_id"])
        assert clash.value.code == "nothing_to_undo"
        answer = await pc("tasks.list", project_id="none", q="AGA", done=False)
        assert answer["total"] == 1
        assert (await pc("tasks.list", project_id="none", q="AGA", done=False, known=answer["stamp"]))[
            "unchanged"
        ]
        removed = await pc("tasks.delete", id="task")
        assert (await pc("tasks.delete", id="task"))["deleted"]
        await call(api, "POST", "/tasks", dict(id="task", title="no"), 409)
        for _ in range(2):
            assert (await pc("work.undo", change_id=removed["change_id"]))["item"]["title"] == "Again"
        async with transaction(pool, scope.lane, "other") as store:
            other = await store.write("task", "create", "private", dict(title="Private"))
            await store.write("task", "create", "task", dict(title="Independent"))
        await call(api, "POST", "/work/undo", {"change_id": other["change_id"]}, 404)
        assert await call(api, "PATCH", "/tasks/private", {}, 404) == await call(
            api, "PATCH", "/tasks/missing", {}, 404
        )
    finally:
        broker.shutdown()


async def test_projects_import_and_migration(db, api):
    pool, scope = db
    ids = [str(uuid4()) for _ in range(3)]
    for id in ids:
        await call(api, "POST", "/projects", dict(id=id, name="Trip"), 201)
    await call(api, "POST", "/projects", dict(id=ids[0], name="Repeat", board_column="done"))
    result = await call(
        api, "PATCH", "/projects/" + ids[0] + "/board", dict(column="backlog", before_id=ids[1])
    )
    assert result["board_position"] == 2
    assert (await call(api, "GET", "/projects?q=TRIP"))["total"] == 3
    await call(api, "POST", "/work/undo", dict(change_id=result["change_id"]))
    await call(api, "POST", "/work/undo", dict(change_id=result["change_id"]))
    files = next(c["body"] for c in EXAMPLES["routes"] if c["op"] == "work.import")
    files = dict(files, board=dict(columns={ids[0]: "doing", ids[1]: "planned", "gone": "done"}))
    moved = await call(api, "POST", "/work/import", files)
    assert moved["moved"] == dict(calendar=2, library=1, board=1) and len(moved["skipped"]) == 2
    assert sum((await call(api, "POST", "/work/import", files))["moved"].values()) == 0
    await call(api, "DELETE", "/library/app-old")
    assert not (await call(api, "POST", "/work/import", files))["moved"]["library"]
    for i, due in enumerate([DAY, DAY + "T18:00:00+07:00"]):
        await call(api, "POST", "/tasks", dict(id=str(i), title="Task", project_id=ids[0], due=due), 201)
    await call(api, "PATCH", "/calendar/cal-old", dict(project_id=ids[0]))
    await call(api, "POST", "/library", dict(id="app", name="Game", project_id=ids[0], has_command=True), 201)
    project = await call(api, "GET", f"/projects/{ids[0]}?full=1")
    assert (
        project["due"] == due and project["board_column"] == "in_progress" and project["tasks"]["open"] == 2
    )
    assert project["app"]["opens"] == "pc" and len(project["task_items"]) == 2
    await call(api, "PATCH", "/tasks/0", {"title": "Edited"})
    for _ in range(2):
        await Store(pool, scope.lane).initialize()
    assert (await call(api, "GET", "/tasks"))["items"][0]["title"] == "Edited"
    await call(api, "DELETE", f"/projects/{ids[0]}")
    assert not (await call(api, "GET", "/tasks"))["items"]
    assert (await call(api, "GET", "/library"))["items"][0]["project_id"] is None
    await call(api, "PATCH", "/calendar/cal-old", {"title": "x"}, 404)


async def test_dst_calendar_today_and_decisions(db, api):
    pool, scope = db
    data = dict(
        id="clock",
        title="Clock",
        repeat="daily",
        start="2026-03-07T02:30:00-05:00",
        zone="America/New_York",
        minutes=30,
        remind=10,
        who="agent",
        agent=dict(task="Check", team="team", max_calls=50),
    )
    item = (await call(api, "POST", "/calendar", data, 201))["item"]
    expected = next(r["answer"]["item"] for r in EXAMPLES["routes"] if r["op"] == "calendar.create")
    assert item.keys() == expected.keys()
    await call(api, "PATCH", "/calendar/clock", dict(revision=item["revision"], agent=dict(task="New")))
    changed = await call(
        api, "PATCH", "/calendar/clock", dict(revision=item["revision"], agent=dict(max_calls=45))
    )
    assert changed["item"]["agent"] == dict(team="team", workflow=None, task="New", max_calls=45)
    conflict = await call(
        api, "PATCH", "/calendar/clock", dict(revision=item["revision"], agent=dict(task="Old")), 409
    )
    assert conflict["fields"] == ["agent.task"]
    url = "/calendar?from=2026-03-08&to=2026-03-09&zone=America/New_York"
    result = await call(api, "GET", url)
    assert [i["start"][11:] for i in result["items"]] == ["03:30:00-04:00", "02:30:00-04:00"]
    assert result["entries"]["clock"]["start"] == data["start"]
    assert (await call(api, "GET", url + "&known=" + result["stamp"]))["unchanged"]
    await call(api, "PATCH", "/calendar/clock", dict(until="2026-03-05"), 422)
    await call(api, "POST", "/tasks", dict(id="due", title="Soon", due="2026-03-08"), 201)
    screen = await call(api, "GET", "/today?date=2026-03-08&zone=America/New_York")
    assert len(screen["week"]) == 7 and screen["map"] and screen["total"] == 2
    await pool.execute(
        """INSERT INTO chat_questions(id,conversation_id,user_id,question,choices,expires_at,answer,answered_at)
        VALUES('q',$1,'owner','When?','[]',0,'Soon','2026-12-26 19:00Z')""",
        scope.conversation_id,
    )
    await pool.execute("""INSERT INTO approvals(user_id,action_type,status,details,approved_by,decided_at)
        VALUES ('owner','task_approval','approved','{}','gate','2026-12-27 01:00Z'),
        ('owner','task_approval','rejected','{}','owner','2026-12-27 01:00Z')""")
    decisions = await call(api, "GET", "/decided?date=2026-12-27&zone=Asia/Jakarta")
    assert [x["decision"] for x in decisions["items"]] == ["denied", "answered"]


@pytest.mark.parametrize("other_device", [False, True])
async def test_real_start_retry_after_crash_and_terminal_time(db, api, other_device):
    pool, scope = db
    key = (scope.lane, scope.owner)
    await seed_run(pool, scope, "seed", topology=TOPOLOGY)
    store = Store(pool, scope.lane)
    actor = Authority(*key, scope.owner, {}, "portal", credential_epoch=7)
    await call(
        api,
        "POST",
        "/calendar",
        dict(
            id="a",
            title="Price",
            start=DAY,
            zone="UTC",
            who="agent",
            agent=dict(team="test-team", task="Prices"),
        ),
        201,
    )
    attempts = []

    async def start(op, args):
        attempts.append(args)
        assert (
            op == "runs.start" and decode(await pool.fetchval("SELECT request FROM work_entry_runs")) == args
        )
        if len(attempts) == 1:
            raise asyncio.CancelledError
        if len(attempts) == 3 and other_device:
            return 404, dict(error=dict(code="not_found"))
        r = await store.start(actor, start_request(args), dict(team=dict(topology=TOPOLOGY)))
        if len(attempts) == 2:
            raise asyncio.CancelledError
        return 202, dict(run=dict(id=r["run_id"]))

    async def tap():
        return await run_now(pool, key, "a", dict(date=DAY), start)

    with pytest.raises(asyncio.CancelledError):
        await tap()
    await call(api, "PATCH", "/calendar/a", dict(agent=dict(task="Changed")))
    with pytest.raises(asyncio.CancelledError):
        await tap()
    result = await tap()
    assert result == await tap() and len(attempts) == 3 and attempts[1] == attempts[2]
    assert attempts[0]["task"] == "Prices" and attempts[1]["task"] == "Changed"
    assert attempts[0]["request_key"] == "calendar:a:" + DAY
    assert await pool.fetchval("SELECT count(*) FROM agent_runs") == 2
    end = await pool.fetchval(
        "UPDATE agent_runs SET status='completed' WHERE id=$1 RETURNING ended_at", result["run_id"]
    )
    assert end and end == await pool.fetchval(
        "UPDATE agent_runs SET updated_at=clock_timestamp() WHERE id=$1 RETURNING ended_at", result["run_id"]
    )
    screen = await call(api, "GET", "/today?date=" + str(datetime.now(UTC).date()) + "&zone=UTC")
    assert screen["earlier"]["finished"] == 1


async def test_workflow_proposes_once(db, api):
    pool, scope = db
    key = (scope.lane, scope.owner)
    actor = Authority(*key, scope.owner, {}, "portal", credential_epoch=7)
    service = WorkflowService(
        SimpleNamespace(store=Store(pool, scope.lane)), runtime=Runtime(), test_only_runner_available=True
    )
    async with service.store.transaction() as conn:
        await service.seed(conn, actor)
    proposal = proposal_args()
    entry = dict(
        id="flow",
        title="Make it",
        who="agent",
        date=DAY,
        agent=dict(
            task="Make a game",
            workflow_ref=proposal["definition_ref"],
            workflow_choices={k: proposal[k] for k in ("bindings", "workspace")},
        ),
    )
    await call(api, "POST", "/work/import", dict(zone="UTC", calendar=[entry]))

    async def start(op, args):
        assert op == "workflows.propose"
        return 200, await service.command(actor, op, args)

    async def tap():
        return await run_now(pool, key, "flow", dict(date=DAY), start)

    a, b = await asyncio.gather(tap(), tap())
    assert a == b and a["state"] == "waiting" and await pool.fetchval("SELECT count(*) FROM agent_runs") == 0
    assert await pool.fetchval("SELECT count(*) FROM agent_admission_intents") == 1
    await pool.execute(
        """UPDATE agent_admission_intents SET workflow_coverage=jsonb_set(workflow_coverage,'{proposal,state}','"expired"')"""
    )
    assert (await tap())["proposal_id"] != a["proposal_id"]


async def test_agent_proposals_are_independent_and_revision_bound(db, api, monkeypatch):
    pool, scope = db
    monkeypatch.setattr(chat_records, "POOL", pool)
    token = timer_context.current.set(dict(context(scope), may_change=True))
    try:
        args = dict(kind="task", action="create", fields=dict(title="New"))
        result = await work_change.ainvoke(args)
        assert result["done"], result
        assert (await work_read.ainvoke(dict(kind="tasks")))["total"] == 1
        view = await work_read.ainvoke({"kind": "calendar", "from": DAY, "to": DAY, "zone": "UTC"})
        assert view["total"] == 0 and len(view["examples"]) == 2
        helper = delegate.depth.set(1)
        try:
            assert not (await work_change.ainvoke(args))["done"]
        finally:
            delegate.depth.reset(helper)
        timer_context.current.set(context(scope))
        pending = await work_change.ainvoke(
            dict(kind="task", action="change", id=result["id"], fields=dict(done=True))
        )
        other = await work_change.ainvoke(args)
        assert await pool.fetchval("SELECT count(*) FROM approvals WHERE status='pending'") == 2
        await call(api, "PATCH", "/tasks/" + result["id"], dict(notes="changed"))

        async def decide(row, status=200):
            return await call(
                api, "POST", "/approvals/" + row["approval_id"] + "/decide", dict(decision="approve"), status
            )

        assert (await decide(pending, 409))["error"]["code"] == "changed"
        assert await pool.fetchval("SELECT count(*) FROM approvals WHERE status='pending'") == 1
        assert (await decide(other))["about"]["risk"] == "low"
        pid = str(uuid4())
        await call(api, "POST", "/projects", dict(id=pid, name="Gone"), 201)
        stale = await work_change.ainvoke(dict(args, fields=dict(title="Trip", project_id=pid)))
        await call(api, "DELETE", "/projects/" + pid)
        await decide(stale, 422)
        assert await pool.fetchval("SELECT count(*) FROM approvals WHERE status='expired'") == 2
        assert (await call(api, "GET", "/tasks"))["total"] == 2
    finally:
        timer_context.current.reset(token)


async def test_archived_chat_library_picture_and_used_at(db, api, tmp_path, monkeypatch):
    pool, scope = db
    pid = str(uuid4())
    folder = tmp_path / "projects" / pid
    folder.mkdir(parents=True)
    monkeypatch.setattr("core.tool_jobs.service.lane_root", lambda: tmp_path)
    register_project_folder(tmp_path, "owner", pid, "projects/" + pid, "Page")
    (folder / "index.html").write_text("hello")
    await call(api, "POST", "/projects", dict(id=pid, name="Page", board_column="planned"), 201)
    await pool.execute(
        "UPDATE conversations SET project_id=$1,is_archived=true WHERE id=$2",
        UUID(pid),
        scope.conversation_id,
    )
    await pool.execute(
        """INSERT INTO builder_approvals(id,lane,owner,conversation_id,project_id,session_id,turn_id,
        kind,mode,summary,detail,payload,expires_at,execution_state,state) VALUES('a',$1,$2,$3,$4,'s','t','file','approve',
        'fs_write','{}','{"args":{"path":"index.html"}}',0,'completed','allowed')""",
        scope.lane,
        scope.owner,
        scope.conversation_id,
        UUID(pid),
    )
    item = (await call(api, "POST", "/library", dict(id="page", name="Page", project_id=pid), 201))["item"]
    assert item["opens"] == "anywhere" and item["app"]["path"] == "index.html"
    actor = Authority(scope.lane, scope.owner, scope.owner, {}, "portal")

    async def proxy(request, op, args):
        return web.json_response(await Builder(pool).command(actor, op, args))

    monkeypatch.setattr(shared_work, "proxy", proxy)
    page = await Builder(pool).command(actor, "builder.preview", dict(library_id="page"))
    assert base64.b64decode(page["bytes_b64"]).endswith(b"</script>hello")
    decisions = "/decided?date=" + DAY + "&zone=UTC"
    assert (await call(api, "GET", decisions))["total"] == 0
    await pool.execute("UPDATE builder_approvals SET decided_at='2026-12-27 10:00Z' WHERE id='a'")
    decision = (await call(api, "GET", decisions))["items"][0]
    assert decision["decision"] == "approved" and decision["kind"] == "builder"
    picture = next(c["body"] for c in EXAMPLES["routes"] if c["op"] == "library.picture_set")
    await call(api, "PUT", "/library/page/picture", picture, 409)
    picture = dict(picture, sha256=page["provenance"]["sha256"])
    await call(api, "PUT", "/library/page/picture", picture)
    assert await call(api, "GET", "/library/page/picture") == picture
    last = await pool.fetchval("SELECT max(change_id) FROM work_changes")
    undo = await call(api, "POST", "/work/undo", dict(change_id=last))
    assert undo["item"]["picture_sha256"] is None
    await call(api, "GET", "/library/page/picture", status=404)
    await call(api, "POST", "/work/undo", dict(change_id=undo["change_id"]))
    assert await call(api, "GET", "/library/page/picture") == picture
    for d in (27, 26):
        result = await call(api, "PATCH", "/library/page", dict(used_at=f"2026-12-{d}T03:00:00Z"))
        assert not result["change_id"] and result["item"]["used_at"].startswith(DAY)
    files = dict(zone="UTC", library=[dict(id="another", launch="open_result", project_id=pid)])
    assert (await call(api, "POST", "/work/import", files))["kept"][0]["same_as"] == "page"


async def test_signed_origin_tracks_current_role_and_live_work(db, core, channel_control):
    pool, scope = db
    token = await phone_token(pool, scope, channel_control)
    async with turns.gateway(pool) as (client, runtime):
        async with await turns.socket(client) as pc, await turns.socket(client, token=token) as phone:
            async with transaction(pool, scope.lane, scope.owner) as store:
                await store.write("task", "create", "old", dict(title="Before connecting"))
            await follow(pc)
            await follow(phone)
            async with transaction(pool, scope.lane, scope.owner) as store:
                change = await store.write("task", "create", "one", dict(title="Work"))
            a, b = await asyncio.gather(take(pc, "work_changed"), take(phone, "work_changed"))
            assert a == b and a["revision"] == 2 and a["change_id"] == change["change_id"]
            for ws, allowed in ((pc, True), (pc, False), (phone, False), (phone, True)):
                if ws == phone and allowed:
                    await pool.execute("UPDATE phone_devices SET role='approve' WHERE id=1234")
                await turns.send(
                    ws,
                    scope,
                    "Check",
                    phone=ws == phone,
                    **({"shared_room": True} if ws == pc and not allowed else {}),
                )
                payload = await core.next()
                assert channel_origin.verified(payload, config.BOBCLAW_SECRET)
                assert payload["channel_origin"]["may_change"] is allowed
                payload["channel_origin"]["may_change"] = not allowed
                assert not channel_origin.verified(payload, config.BOBCLAW_SECRET)
                await asyncio.gather(
                    turns.receive(pc, "message_complete"), turns.receive(phone, "message_complete")
                )


@pytest_asyncio.fixture
async def execution_app(db, api, monkeypatch):
    from core.config import config as core_config
    from core.execution import api as execution
    from core.execution.admission import Admission

    pool, scope = db
    actor = Authority(scope.lane, scope.owner, scope.owner, {}, "portal", credential_epoch=7)
    store = Store(pool, scope.lane)
    definition = dict(
        id="price-team", topology=TOPOLOGY, state="saved", roles=dict(manager="m", worker="w", critic="c")
    )
    await store.save_team(actor, definition, None, "team", definition)

    async def catalog():
        return {
            k: dict(model=k, backend="test", exact_calls=True, enabled=True, transport="local") for k in "mwc"
        }

    app = web.Application()
    app[execution.SERVICE_KEY] = Admission(store, catalog)
    app.router.add_routes(execution.router)
    monkeypatch.setattr(core_config, "BOBCLAW_SECRET", config.BOBCLAW_SECRET)
    runtime = Runtime()
    service = workflow_surface.WorkflowSurface(
        app[execution.SERVICE_KEY], runtime=runtime, test_only_runner_available=True
    )
    monkeypatch.setattr(workflow_surface, "WorkflowSurface", lambda admission: service)
    async with store.transaction() as conn:
        await service.seed(conn, actor)
    # Close a real listener so a first tap gets connection refused immediately.
    async with TestServer(app) as server:
        async with TestServer(web.Application()) as stopped:
            monkeypatch.setattr(config, "CORE_URL", str(stopped.make_url("/")).rstrip("/"))

        def online():
            monkeypatch.setattr(config, "CORE_URL", str(server.make_url("/")).rstrip("/"))

        yield online, service, actor


async def test_phone_run_now_through_signed_execution(db, api, execution_app, channel_control):
    pool, scope = db
    token = await phone_token(pool, scope, channel_control)
    online, _, _ = execution_app
    await call(
        api,
        "POST",
        "/calendar",
        dict(
            id="price",
            title="Check",
            start=DAY,
            zone="UTC",
            who="agent",
            agent=dict(team="price-team", task="Check prices"),
        ),
        201,
    )
    online()

    async def tap():
        response = await api.post("/calendar/price/run", headers=headers(token, 1235), json=dict(date=DAY))
        assert response.status == 200, await response.text()
        return await response.json()

    a, b = await asyncio.gather(tap(), tap())
    assert a == b and a["state"] == "ran"
    assert await pool.fetchval("SELECT count(*) FROM agent_runs") == 1
    assert await call(api, "POST", "/calendar/price/run", dict(date=DAY)) == a
    assert decode(await pool.fetchval("SELECT initial_budget FROM agent_runs")) == dict(
        start_calls=50, wall_mode="follow_budget", wall_seconds=9000
    )


async def test_validation_log_window_and_owner_filters(db, api):
    pool, scope = db
    other = await pool.fetchval("INSERT INTO projects(user_id,name) VALUES ('other','Gone') RETURNING id")
    unknown = await call(api, "POST", "/tasks", dict(id="x", title="Check", project_id=str(uuid4())), 422)
    assert (
        await call(api, "POST", "/tasks", dict(id="x", title="Check", project_id=str(other)), 422) == unknown
    )
    for case in EXAMPLES["errors"]:
        if case["answer"]["error"]["code"] != "invalid_args" or case["path"].startswith(
            ("/conversations", "/projects", "/calendar/")
        ):
            continue
        assert await call(api, case["method"], case["path"], case["body"], 422) == case["answer"]
    for bad in (
        dict(minutes=-1),
        dict(minutes=10081),
        dict(remind=10**16),
        dict(every=0),
        dict(every=100),
        dict(zone="Bad"),
        dict(start="2026-12-27T12:00"),
        dict(start="20261227"),
        dict(face_id="writer"),
        dict(notes="x" * 10001),
    ):
        data = dict(id="bad", title="Check", zone="UTC", start=DAY) | bad
        assert (await call(api, "POST", "/calendar", data, 422))["field"] in bad
    async with transaction(pool, scope.lane, scope.owner) as store:
        r = await store.write("task", "create", "x", dict(title="First"))
        for n in range(201):
            await store.write("task", "change", "x", dict(title=str(n)))
    assert await pool.fetchval("SELECT count(*) FROM work_changes") == 200
    await call(api, "PATCH", "/tasks/x", dict(revision=r["revision"], notes="Late"), 409)
    await call(api, "POST", "/work/undo", dict(change_id=r["change_id"]), 404)


async def test_project_chat_activity_and_no_automatic_run(db, api):
    pool, scope = db
    pid = str(uuid4())
    await call(api, "POST", "/projects", dict(id=pid, name="Recipe", board_column="review"), 201)
    cid = str(scope.conversation_id)
    await pool.execute(
        "UPDATE conversations SET project_id=$1,title='Chat',face_id='builder' WHERE id=$2",
        UUID(pid),
        scope.conversation_id,
    )
    await pool.execute(
        """INSERT INTO chat_questions(id,conversation_id,user_id,question,choices,expires_at)
        VALUES('open',$1,'owner','When?','[]',extract(epoch from now())+300)""",
        scope.conversation_id,
    )
    await call(
        api,
        "POST",
        "/tasks",
        dict(id="item", title="Food", project_id=pid, conversation_id=cid, due=DAY),
        201,
    )
    await call(api, "POST", "/library", dict(id="app", name="Recipe", project_id=pid), 201)
    project = await call(api, "GET", f"/projects/{pid}?full=1")
    assert project["activity"]["is"] == "needs_you" and project["faces"] == ["builder"]
    assert (
        project["chats"][0]["activity"] == project["task_items"][0]["activity"] == project["app"]["activity"]
    )
    chat = await call(api, "GET", "/conversations/" + cid + "?full=1")
    assert (
        chat["project"]["board_column"] == "review"
        and chat["project"]["due"] == DAY
        and chat["app"]["id"] == "app"
    )
    assert await pool.fetchval("SELECT count(*) FROM agent_runs") == 0


async def test_refused_run_releases_day_and_pc_can_record(db, api, monkeypatch):
    pool, scope = db
    await seed_run(pool, scope, "manual", topology=TOPOLOGY)
    await call(
        api,
        "POST",
        "/calendar",
        dict(
            id="tap",
            title="Trip",
            start=DAY,
            zone="UTC",
            who="agent",
            agent=dict(team="test-team", task="Find trains", max_calls=201),
        ),
        201,
    )
    path = "/calendar/tap/run"
    assert (await call(api, "POST", path, dict(date=DAY), 409))["error"]["code"] == "needs_pc"
    await call(api, "POST", path, dict(date="2026-12-26"), 422)
    await call(api, "PATCH", "/calendar/tap", dict(agent=dict(max_calls=50)))

    async def refused(request, op, args, *, calendar):
        assert calendar and op == "runs.start"
        return web.json_response(dict(error=dict(code="unavailable")), status=409)

    monkeypatch.setattr(shared_work, "proxy", refused)
    assert (await call(api, "POST", path, dict(date=DAY), 409))["error"]["code"] == "cannot_run"
    assert not await pool.fetchval("SELECT count(*) FROM work_entry_runs")
    await call(api, "POST", path, dict(date=DAY, run_id="missing"), 404)
    receipt = await call(api, "POST", path, dict(date=DAY, run_id="manual"))
    assert receipt["state"] == "ran" and receipt["run_id"] == "manual"
    assert receipt == await call(api, "POST", path, dict(date=DAY))


async def test_today_counts_all_and_keeps_open_run(db, api):
    pool, scope = db
    await seed_run(pool, scope, "working", topology=TOPOLOGY)
    await pool.execute(
        """INSERT INTO agent_runs(lane,owner,id,actor,boundary,run_authority,team,team_revision,
           snapshot,request,status,topology)
           SELECT $1,$2,'done-'||n,$2,'test','{}','test-team',1,'{}','{}','completed',$3
           FROM generate_series(1,205) n""",
        scope.lane,
        scope.owner,
        TOPOLOGY,
    )
    screen = await call(api, "GET", "/today?date=" + str(datetime.now(UTC).date()) + "&zone=UTC")
    assert screen["total"] == 206 and len(screen["items"]) == 200 and screen["earlier"]["finished"] == 205
    assert any(i["id"] == "working" for i in screen["items"])


async def test_tasks_restore_order(db, api):
    for task in ("a", "b", "c"):
        await call(api, "POST", "/tasks", dict(id=task, title=task), 201)

    async def order():
        return [i["id"] for i in (await call(api, "GET", "/tasks"))["items"]]

    moved = await call(api, "PATCH", "/tasks/c", dict(before_id="b"))
    assert await order() == ["a", "c", "b"]
    deleted = await call(api, "DELETE", "/tasks/c")
    assert await order() == ["a", "b"]
    await call(api, "POST", "/work/undo", dict(change_id=deleted["change_id"]))
    assert await order() == ["a", "c", "b"]
    await call(api, "POST", "/work/undo", dict(change_id=moved["change_id"]))
    assert await order() == ["a", "b", "c"]


@pytest.mark.parametrize("collection", ["tasks", "calendar"])
async def test_undo_keeps_items_visible(db, api, collection):
    from core.tools.shared_work import change
    from core.work.validation import Problem

    pool, scope = db
    pid = str(uuid4())
    await call(api, "POST", "/projects", dict(id=pid, name="Old"), 201)
    path = "/" + collection
    calendar = collection == "calendar"
    fields = dict(start=DAY, zone="UTC", repeat="daily") if calendar else {}
    await call(api, "POST", path, dict(id="x", title="Trip", project_id=pid, **fields), 201)
    kind = "calendar" if calendar else "task"
    async with transaction(pool, scope.lane, scope.owner, chat=scope.conversation_id) as store:
        move = await change(store, True, kind, "change", "x", {"project_id": None}, "")
    await call(api, "DELETE", "/projects/" + pid)
    async with transaction(pool, scope.lane, scope.owner, chat=scope.conversation_id) as store:
        with pytest.raises(Problem, match="Nothing was put back"):
            await change(store, True, kind, "undo", None, {}, "")
    await call(api, "POST", "/work/undo", dict(change_id=move["change_id"]), 409)
    if calendar:
        path += f"?from={DAY}&to={DAY}&zone=UTC"
    assert (await call(api, "GET", path))["total"] == 1


async def test_undo_repeat_dates(api):
    await call(
        api, "POST", "/calendar", dict(id="x", title="Trip", start=DAY, repeat="daily", zone="UTC"), 201
    )
    earlier = await call(api, "PATCH", "/calendar/x", dict(start="2026-12-01"))
    await call(api, "PATCH", "/calendar/x", dict(until="2026-12-10"))
    await call(api, "POST", "/work/undo", dict(change_id=earlier["change_id"]), 409)
    path = "/calendar?from=2026-12-01&to=2026-12-31&zone=UTC"
    assert (await call(api, "GET", path))["total"] == 10


async def test_repeated_changes_belong_to_sender(db, api):
    second = headers(auth.create_portal_token("owner", {}))

    async def repeat(method, path, body=None, status=200):
        first = await call(api, method, path, body, status)
        again = await call(api, method, path, body)
        assert first["change_id"] and again["change_id"] == first["change_id"]
        other = await api.request(method, path, json=body, headers=second)
        assert other.status == 200 and (await other.json())["change_id"] is None
        return again

    task = await repeat("POST", "/tasks", dict(id="a", title="One"), 201)
    edit = dict(title="Two", revision=task["item"]["revision"])
    changed = await repeat("PATCH", "/tasks/a", edit)
    assert (await api.patch("/tasks/a", json=dict(notes="Elsewhere"), headers=second)).status == 200
    assert (await call(api, "PATCH", "/tasks/a", edit))["change_id"] == changed["change_id"]
    await call(api, "POST", "/tasks", dict(id="b", title="Three"), 201)
    move = await repeat("PATCH", "/tasks/b", dict(before_id="a"))
    await call(api, "POST", "/work/undo", dict(change_id=move["change_id"]))
    assert [x["id"] for x in (await call(api, "GET", "/tasks"))["items"]] == ["a", "b"]
    removed = await repeat("DELETE", "/tasks/a")
    await repeat("POST", "/work/undo", dict(change_id=removed["change_id"]))
    pid = str(uuid4())
    await call(api, "POST", "/projects", dict(id=pid, name="Card"), 201)
    move = await repeat("PATCH", f"/projects/{pid}/board", dict(column="done"))
    undo = await call(api, "POST", "/work/undo", dict(change_id=move["change_id"]))
    assert undo["item"]["board_column"] is None


async def test_damaged_import_and_text(db, api, monkeypatch):
    pool, scope = db
    reason = "This text has a character Bob cannot keep."
    files = dict(
        zone="Asia/Jakarta",
        board=dict(order=None, columns=None),
        calendar=[
            dict(id="ok", date=DAY, title="ไทย 🌱"),
            dict(id="nul", date=DAY, agent=dict(task="a\0b")),
            dict(id="date", date="0001-01-01", start="02:30"),
        ],
        library=[dict(id="broken", name="a\ud800"), dict(id="app", name="Fine")],
    )
    result = await call(api, "POST", "/work/import", files)
    assert result["moved"] == dict(calendar=1, library=1, board=0)
    assert {r["id"]: r["why"] for r in result["skipped"]} == {
        "date": "This entry could not be read.",
        "nul": reason,
        "broken": reason,
    }
    monkeypatch.setattr(chat_records, "POOL", pool)
    token = timer_context.current.set(dict(context(scope), may_change=True))
    try:
        for bad in ("a\0b", "a\ud83d", "\udc00"):
            fields = dict(title=bad)
            assert (await call(api, "POST", "/tasks", dict(id="x", **fields), 422))["error"][
                "detail"
            ] == reason
            assert (await call(api, "PATCH", "/calendar/ok", dict(notes=bad), 422))["error"][
                "detail"
            ] == reason
            answer = await work_change.ainvoke(dict(kind="task", action="create", fields=fields))
            assert not answer["done"] and answer["error"]["detail"] == reason
    finally:
        timer_context.current.reset(token)


async def test_work_fault_logs_only_type(api, monkeypatch, caplog):
    import asyncpg

    for fault in (KeyError, RuntimeError, asyncpg.UndefinedTableError):

        async def broken(*args):
            raise fault("personal text")

        monkeypatch.setattr(shared_work.Views, "items", broken)
        await call(api, "GET", "/tasks", status=503)
        assert fault.__name__ in caplog.text and "personal text" not in caplog.text


async def test_agent_undo_history_and_no_op(db, api, monkeypatch):
    pool, scope = db
    monkeypatch.setattr(chat_records, "POOL", pool)
    token = timer_context.current.set(dict(context(scope), may_change=True))
    try:
        for name in ("One", "Two"):
            create = dict(kind="task", action="create", id=name, fields=dict(title=name))
            await work_change.ainvoke(create)
        timer_context.current.set(context(scope))
        for args in (create, dict(create, action="change"), dict(create, action="change", fields={})):
            assert (await work_change.ainvoke(args))["done"]
        assert not await pool.fetchval("SELECT count(*) FROM approvals")
        undo = dict(kind="task", action="undo")
        pending = await work_change.ainvoke(undo)
        assert "Remove Two." in pending["summary"]
        await call(api, "POST", "/approvals/" + pending["approval_id"] + "/decide", dict(decision="approve"))
        timer_context.current.set(dict(context(scope), may_change=True))
        assert (await work_change.ainvoke(undo))["summary"] == "Removed One."
        assert (await call(api, "GET", "/tasks"))["total"] == 0
    finally:
        timer_context.current.reset(token)


async def test_calendar_approval_lists_every_change(db, api, monkeypatch):
    pool, scope = db
    await call(
        api,
        "POST",
        "/calendar",
        dict(
            id="x",
            title="Old",
            who="agent",
            start=DAY,
            zone="UTC",
            agent=dict(task="List the files", team="Garden"),
        ),
        201,
    )
    monkeypatch.setattr(chat_records, "POOL", pool)
    token = timer_context.current.set(context(scope))
    try:
        fields = dict(
            title="New",
            minutes=45,
            repeat="weekly",
            every=2,
            notes="Begin" + "x" * 500 + "End",
            agent=dict(task="Mail the summary", team="Kitchen", max_calls=200),
        )
        pending = await work_change.ainvoke(dict(kind="calendar", action="change", id="x", fields=fields))
        decision = await call(
            api, "POST", "/approvals/" + pending["approval_id"] + "/decide", dict(decision="approve")
        )
        facts = decision["about"]["facts"]
        assert [r["label"] for r in facts[:4]] == ["What", "Task", "Team", "Limit"]
        assert facts[1]["value"] == "Mail the summary (was List the files)"
        text = " ".join(f"{r['label']}: {r['value']}" for r in facts)
        for word in (
            "Kitchen",
            "Garden",
            "200",
            "50",
            "New (was Old)",
            "every 2 weeks on Sunday (was does not repeat)",
            "Begin",
            "shortened",
            "End",
        ):
            assert word in text
    finally:
        timer_context.current.reset(token)


async def test_pc_request_on_work_lists(db, api):
    pool, scope = db
    pid = str(uuid4())
    await call(api, "POST", "/projects", dict(id=pid, name="Project"), 201)
    await pool.execute("UPDATE conversations SET project_id=$1 WHERE id=$2", UUID(pid), scope.conversation_id)
    await call(
        api,
        "POST",
        "/tasks",
        dict(id="t", title="Task", due=DAY, conversation_id=str(scope.conversation_id)),
        201,
    )
    await call(api, "POST", "/library", dict(id="a", name="App", project_id=pid), 201)
    await pool.execute(
        """INSERT INTO pc_tasks(id,lane,owner,agent,principal,conversation_id,credential_epoch,created_at)
        VALUES('pc',$1,'owner','assistant','owner',$2,7,0)""",
        scope.lane,
        scope.conversation_id,
    )
    await pool.execute("""INSERT INTO pc_requests(id,task_id,operation,args,args_sha256,request_key,created_at,expires_at)
        VALUES('r','pc','pc.info','{}','hash','key',0,extract(epoch FROM now())+300)""")
    for path in ("/projects", "/tasks", "/library", f"/today?date={DAY}&zone=UTC"):
        assert (await call(api, "GET", path))["items"][0]["activity"]["is"] == "needs_you"
    await pool.execute("UPDATE pc_tasks SET credential_epoch=6")
    assert (await call(api, "GET", "/tasks"))["items"][0]["activity"] is None


async def test_today_assistant(db, api):
    pool, scope = db
    await pool.execute(
        """INSERT INTO conversation_wake_state(lane,owner,conversation_id,credential_epoch,active_request_id)
        VALUES($1,'owner',$2,7,$3)""",
        scope.lane,
        scope.conversation_id,
        uuid4(),
    )
    await pool.execute(
        """INSERT INTO conversation_wake_timers(lane,owner,conversation_id,id,creator_ref,credential_epoch,
        policy_epoch,request_key,request_digest,note,note_limit_bytes,first_due_at,next_due_at,state)
        VALUES($1,'owner',$2,$3,'owner',7,0,'key',repeat('x',64),'Timer',100,now(),now(),'scheduled')""",
        scope.lane,
        scope.conversation_id,
        uuid4(),
    )
    await pool.execute(
        """INSERT INTO conversation_wake_turns(request_id,lane,owner,conversation_id,credential_epoch,
        policy_epoch,owner_activity_epoch,generation,session_fence,trigger_ids,reason,autonomous,note_message_id,reply_message_id)
        VALUES($1,$2,'owner',$3,7,0,0,1,$4,ARRAY[$5::uuid],'Timer',true,$6,$7)""",
        uuid4(),
        scope.lane,
        scope.conversation_id,
        uuid4(),
        uuid4(),
        uuid4(),
        uuid4(),
    )
    today = str(datetime.now(UTC).date())
    screen = await call(api, "GET", f"/today?date={today}&zone=UTC")
    for rows in (screen["map"], screen["items"]):
        assert {i["kind"] for i in rows} == {"timer", "chat", "run"}
        assert all(i["face_id"] == "assistant" for i in rows)


async def test_calendar_threads(api, monkeypatch):
    import threading

    await call(api, "POST", "/calendar", dict(id="old", title="Past", start="2001-01-01", zone="UTC"), 201)
    thread = threading.get_ident()
    seen = set()

    def watch(name, fn):
        def checked(data, *args):
            seen.add((name, threading.get_ident() != thread, len(data["entries"])))
            return fn(data, *args)

        return checked

    for name in ("today", "calendar", "dots"):
        monkeypatch.setattr(rules, name, watch(name, getattr(rules, name)))
    await call(api, "GET", f"/today?date={DAY}&zone=UTC")
    await call(api, "GET", f"/calendar?from={DAY}&to={DAY}&zone=UTC")
    assert seen == {(name, True, 0) for name in ("today", "calendar", "dots")}


@pytest.mark.parametrize("mode", ["edit", "manual", "personal", "calls"])
async def test_signed_retry_after_outage(db, api, execution_app, mode):
    pool, scope = db
    online, _, _ = execution_app
    path = "/calendar/check/run"
    await call(
        api,
        "POST",
        "/calendar",
        dict(
            id="check",
            title="Check",
            start=DAY,
            zone="UTC",
            who="agent",
            agent=dict(team="price-team", task="Old"),
        ),
        201,
    )
    await call(api, "POST", path, dict(date=DAY), 503)
    online()
    if mode == "personal":
        await call(api, "PATCH", "/calendar/check", dict(who="person", agent=None))
        await call(api, "POST", path, dict(date=DAY), 422)
        assert not await pool.fetchval("SELECT count(*) FROM agent_runs")
        return
    if mode == "manual":
        request = decode(await pool.fetchval("SELECT request FROM work_entry_runs"))
        started = await call(api, "POST", "/agent-services/runs", dict(request, request_key="from-pc"), 202)
        manual = started["run"]["id"]
        result = await call(api, "POST", path, dict(date=DAY, run_id=manual))
        assert result["run_id"] == manual
    else:
        if mode == "calls":
            for n in (-5, 0, 1, 3):
                await call(api, "PATCH", "/calendar/check", dict(agent=dict(max_calls=n)))
                response = await call(api, "POST", path, dict(date=DAY), 409)
                assert "at least 4 calls" in response["error"]["detail"]
        pid = str(uuid4())
        await call(api, "POST", "/projects", dict(id=pid, name="New"), 201)
        calls = 200 if mode == "edit" else 50
        await call(
            api,
            "PATCH",
            "/calendar/check",
            dict(
                agent=dict(task="List only", max_calls=calls),
                project_id=pid,
                conversation_id=str(scope.conversation_id),
            ),
        )
        result = await call(api, "POST", path, dict(date=DAY))
        request = decode(await pool.fetchval("SELECT request FROM agent_runs"))
        assert (
            request["task"] == "List only"
            and request["project_id"] == pid
            and not request.get("conversation_id")
        )
        assert request["budget"] == dict(start_calls=calls, wall_mode="follow_budget", wall_seconds=9000)
    assert result == await call(api, "POST", path, dict(date=DAY))
    assert await pool.fetchval("SELECT count(*) FROM agent_runs") == 1


@pytest.mark.parametrize("again", [False, True])
async def test_signed_workflow_recovery(db, api, execution_app, again, monkeypatch):
    from test_workflow_authority import start
    from unittest.mock import AsyncMock

    pool, scope = db
    online, service, actor = execution_app
    proposal = proposal_args()
    entry = dict(
        id="flow",
        who="agent",
        date=DAY,
        agent=dict(
            task="Check",
            workflow_ref=proposal["definition_ref"],
            workflow_choices={k: proposal[k] for k in ("bindings", "workspace")},
        ),
    )
    await call(api, "POST", "/work/import", dict(zone="UTC", calendar=[entry]))

    async def tap(status=200):
        return await call(api, "POST", "/calendar/flow/run", dict(date=DAY), status)

    await tap(503)
    if not again:
        await pool.execute(
            """UPDATE work_entry_runs SET request=jsonb_set(request,'{expires_at}','"2020-01-01T00:00:00Z"')"""
        )
    online()
    first = await tap()
    await pool.execute(
        """UPDATE agent_admission_intents SET workflow_coverage=jsonb_set(workflow_coverage,'{proposal,state}','"expired"')"""
    )
    if again:
        replacement = await service.command(
            actor, "workflows.propose_again", dict(contract_version=1, proposal_id=first["proposal_id"])
        )
        monkeypatch.setattr("core.execution.owner.require_owner", AsyncMock())
        run = (await start(service, actor, replacement["proposal"]))["run"]
        calendar = await call(api, "GET", f"/calendar?from={DAY}&to={DAY}&zone=UTC&kind=entry")
        assert calendar["items"][0]["run_id"] == run["id"] == (await tap())["run_id"]
    else:
        service.runtime.rows[0]["runnable"] = False
        assert (await tap(409))["error"]["code"] == "needs_pc"
        service.runtime.rows[0]["runnable"] = True
        new = await tap()
        assert new["state"] == "waiting" and new["proposal_id"] != first["proposal_id"] and new == await tap()
    assert await pool.fetchval("SELECT count(*) FROM agent_admission_intents") == 2


async def test_signed_switch_in_flight_starts_only_once(db, api, execution_app, monkeypatch):
    from core.execution.admission import Admission

    pool, _ = db
    online, _, _ = execution_app
    online()
    entered, release = asyncio.Event(), asyncio.Event()
    start = Admission.start

    async def delayed(*args):
        if not entered.is_set():
            entered.set()
            await asyncio.wait_for(release.wait(), 4)
        return await start(*args)

    monkeypatch.setattr(Admission, "start", delayed)
    proposal = proposal_args()
    agent = dict(
        team="price-team",
        task="Compare",
        workflow_choices={k: proposal[k] for k in ("bindings", "workspace")},
    )
    await call(
        api,
        "POST",
        "/work/import",
        dict(zone="UTC", calendar=[dict(id="switch", who="agent", date=DAY, agent=agent)]),
    )
    path = "/calendar/switch/run"
    first = asyncio.create_task(call(api, "POST", path, dict(date=DAY)))
    try:
        await asyncio.wait_for(entered.wait(), 3)
        await call(api, "PATCH", "/calendar/switch", dict(agent=dict(workflow=proposal["definition_ref"])))
        second = await call(api, "POST", path, dict(date=DAY))
    finally:
        release.set()
    assert await first == second and second["state"] == "waiting"
    assert await pool.fetchval("SELECT count(*) FROM agent_runs") == 0


async def test_w1_15_project_restore_keeps_chats(db, api):
    pool, scope = db
    project = await pool.fetchval("INSERT INTO projects(user_id,name) VALUES('owner','Trip') RETURNING id")
    await pool.execute('UPDATE conversations SET project_id=$1 WHERE id=$2', project, scope.conversation_id)
    path = f'/projects/{project}'
    await call(api,'DELETE',path)
    # Archived: an ordinary chat that still answers. Brought back: in its project again.
    assert await pool.fetchval('SELECT project_id FROM conversations WHERE id=$1',scope.conversation_id) is None
    chat = next(row for row in (await call(api,'GET','/conversations'))['items'] if row['id']==str(scope.conversation_id))
    assert chat['project_id'] is None and chat['archived_project_id']==str(project)
    for _ in range(2):
        assert (await call(api,'POST',path+'/restore'))['status']=='restored'
        assert await pool.fetchval('SELECT project_id FROM conversations WHERE id=$1',scope.conversation_id)==project
        assert 'archived_project_id' not in str((await call(api,'GET','/conversations'))['items'])
    assert not await pool.fetchval('SELECT is_archived FROM projects WHERE id=$1',project)
    other = await pool.fetchval("INSERT INTO projects(user_id,name,is_archived) VALUES('other','Other',true) RETURNING id")
    assert (await api.post(f'/projects/{other}/restore')).status==404


async def test_w1_10_list_preview_keeps_words_and_card_title(db, api):
    pool, scope = db
    block = '```bob-builder-approval\n' + json.dumps(
        {'about':{'title':'Edit a file?'},'detail':{'diff':'x'*500},'display':{'title':'Edit Trip.md'}}) + '\n```'
    mid = await pool.fetchval("""INSERT INTO messages(conversation_id,role,content)
        VALUES($1,'assistant',$2) RETURNING id""", scope.conversation_id,block)
    for message,expected in ((block,'Waiting for you: Edit Trip.md'), ('Please check.\n'+block,'Please check.')):
        await pool.execute('UPDATE messages SET content=$2 WHERE id=$1',mid,message)
        chats = await call(api,'GET','/conversations')
        chat = next(c for c in chats['items'] if c['id']==str(scope.conversation_id))
        assert chat['last_message_preview']==expected


async def test_archived_projects_only_for_owner(db, api, monkeypatch):
    pool, _ = db
    await pool.execute("""INSERT INTO projects(user_id,name,is_archived,updated_at) VALUES
        ('owner','Active',false,now()), ('owner','First',true,now()-interval '1 day'),
        ('other','Private',true,now()), ('owner','Last',true,now())""")
    for shared in (True, False):
        monkeypatch.setattr(projects, 'is_look_owner', lambda user: shared)
        active = (await call(api, 'GET', '/projects'))['items']
        assert [r['name'] for r in active] == ['Active']
        for i, name in enumerate(('Last', 'First')):
            page = await call(api, 'GET', f'/projects?archived=true&limit=1&offset={i}')
            assert len(page['items']) == 1
            item = page['items'][0]
            assert item['name'] == name and item['is_archived'] is True
            assert set(item) == set(active[0]) | {'is_archived'}
        assert not (await call(api, 'GET', '/projects?archived=true&offset=2'))['items']


async def test_the_agent_gets_the_time_zone_of_the_device_that_asks(db, api, core, channel_control):
    pool, scope = db
    owner_clock.SEEN.clear()
    token = await phone_token(pool, scope, channel_control)
    telegram = turns.token_for(True)

    async def look(zone, who=None, status=200):
        response = await api.get("/today", params=dict(date=DAY, zone=zone), headers=who)
        assert response.status == status

    async def zone_sent(bearer=None):
        async with turns.gateway(pool) as (client, _):
            async with await turns.socket(client, token=bearer) as ws:
                await turns.send(ws, scope, "hello", phone=bearer == telegram)
                call = await core.next()
                await turns.receive(ws, "message_complete")
        return call.get("owner_zone")

    assert await zone_sent() is None
    # After a restart most entries tell, not the trip added last. UTC is what an agent wrote when it did not know.
    for n, (title, zone, person) in enumerate((("Home", "Asia/Jakarta", "owner"), ("Work", "Asia/Jakarta", "owner"),
                                               ("Trip", "America/New_York", "owner"),
                                               ("Guess", "UTC", "owner"), ("Theirs", "Asia/Tokyo", "other"))):
        async with transaction(pool, scope.lane, person) as store:
            await store.write("calendar", "create", str(n), dict(title=title, start=DAY, zone=zone))
    assert await zone_sent() == "Asia/Jakarta"
    await look("Asia/Jakarta")
    await look("Mars/Olympus", status=422)
    assert await zone_sent() == "Asia/Jakarta"
    # Travelling: the phone has moved, the PC stayed at home. A messenger has no clock, so the last one seen counts.
    await look("Europe/Lisbon", headers(token, 1234))
    assert await zone_sent(token) == "Europe/Lisbon"
    assert await zone_sent() == "Asia/Jakarta"
    assert await zone_sent(telegram) == "Europe/Lisbon"
    assert owner_clock.SEEN.keys() == {"owner"}
    owner_clock.SEEN.clear()


async def test_work_tools_use_the_owners_day_and_clock(db, monkeypatch):
    pool, scope = db
    monkeypatch.setattr(chat_records, "POOL", pool)
    timer_context.current.set(dict(context(scope), may_change=True))
    owner_clock.current.set("Pacific/Kiritimati")  # UTC+14: often another day than the server's
    today = str(datetime.now(owner_clock.tz()).date())
    view = await work_read.ainvoke(dict(kind="today"))
    assert view["date"] == today, view
    example = next(e for e in view["examples"] if e["kind"] == "calendar")
    assert example["fields"]["zone"] == "Pacific/Kiritimati" and example["fields"]["start"].startswith(today)
    assert (await work_change.ainvoke(example))["done"]
    assert view["now"].endswith(" Pacific/Kiritimati") and today in view["now"]
    abroad = await work_change.ainvoke(dict(kind="calendar", action="create", fields=dict(title="Call", start="2027-01-04T10:00:00", zone="Europe/Lisbon")))
    assert abroad["summary"] == "Added Call for Monday 4 January, 10:00 (Lisbon time)."
    late = await work_change.ainvoke(dict(kind="calendar", action="create", fields=dict(title="Late", start=today + "T23:30:00")))
    assert late["done"], late
    assert await pool.fetchval("SELECT data->>'start' FROM work_entries WHERE id=$1", late["id"]) == today + "T23:30:00+14:00"
    assert {e["title"] for e in (await work_read.ainvoke({"kind": "calendar", "from": today, "to": today}))["items"]} == {"Lunch", "Late"}
    owner_clock.current.set(None)
    unknown = await work_change.ainvoke(dict(kind="calendar", action="create", fields=dict(title="Late", start=today + "T23:30:00")))
    assert not unknown["done"] and unknown["field"] == "zone"


async def test_a_waiting_change_reads_the_same_everywhere_and_applies_as_stored(db, api, monkeypatch, channel_control):
    pool, scope = db
    monkeypatch.setattr(chat_records, "POOL", pool)
    start = "2027-01-02T08:30:00+13:00"
    zone = "Pacific/Auckland"
    await call(api, "POST", "/calendar", dict(id="lake", title="Lake trip", start=start, zone=zone, minutes=165), 201)
    clock = owner_clock.current.set(zone)
    token = timer_context.current.set(context(scope))
    try:
        fields = dict(start="2027-01-02T08:15:00", minutes=180, notes="Towels. " * 60)
        pending = await work_change.ainvoke(dict(kind="calendar", action="change", id="lake", fields=fields, note="Earlier."))
    finally:
        timer_context.current.reset(token)
        owner_clock.current.reset(clock)
    assert pending["summary"] == "Waiting for you under Needs you. Change Lake trip for Saturday 2 January, 8:15."
    path = "/approvals/" + pending["approval_id"]
    stored = await pool.fetchval("SELECT details FROM approvals")
    listed = (await call(api, "GET", "/approvals"))["items"][0]
    single = await call(api, "GET", path)
    assert listed["details"] == single["details"] and listed["about"] == single["about"]
    assert list(listed["details"].items()) == [
        ("What", "Change Lake trip"), ("When", "Saturday 2 January, 8:15 (was 8:30)"), ("Length", "3 hours (was 2 h 45 min)"),
        ("Notes", fields["notes"] + " (was no notes)"), ("Asked by", "Assistant")]
    assert [f["value"] for f in listed["about"]["facts"]][:3] == list(listed["details"].values())[:3]
    [feed] = await channels.waiting_items(pool, scope.owner, decide=True, app=True)
    assert feed["about"] == listed["about"] and feed["data"]["details"] == listed["details"]
    # The phone shows this before anyone can approve a card that had to be shortened.
    assert fields["notes"] in feed["data"]["text"] and "Notes: " in feed["data"]["text"]
    done = await call(api, "POST", path + "/decide", dict(decision="approve"))
    assert done["details"] == listed["details"] and await pool.fetchval("SELECT details FROM approvals") == stored
    day = await call(api, "GET", f"/calendar?from=2027-01-02&to=2027-01-02&zone={zone}")
    assert day["items"][0]["start"] == "2027-01-02T08:15:00+13:00" and day["entries"]["lake"]["minutes"] == 180
    # Opened again after the decision, on the PC and on the phone.
    [row] = (await call(api, "GET", "/decided?id=approval:" + pending["approval_id"]))["items"]
    assert row["data"]["details"] == listed["details"] and row["about"] == listed["about"]


async def test_a_note_never_looks_like_a_line_of_the_request(db, monkeypatch):
    pool, scope = db
    monkeypatch.setattr(chat_records, "POOL", pool)
    note = "Towels.\nWhen: Monday 4 January, 9:00\n" + "x" * 400
    token = timer_context.current.set(context(scope))
    try:
        await work_change.ainvoke(dict(kind="task", action="create", fields=dict(title="Pack", notes=note)))
    finally:
        timer_context.current.reset(token)
    [feed] = await channels.waiting_items(pool, scope.owner, decide=True, app=True)
    assert feed["data"]["text"] == (
        "What: Add Pack\nNotes: Towels.\n    When: Monday 4 January, 9:00\n    " + "x" * 400 + "\nAsked by: Assistant")
    assert feed["data"]["details"]["Notes"] == note


async def test_a_request_from_before_the_update_keeps_its_place(db, api):
    pool, scope = db
    old = dict(kind="calendar", action="change", id="call", revision=1, change_id=None, note="", author=dict(kind="agent", name="Assistant"),
               fields=dict(start="2027-01-04T23:45:00+00:00"), summary="Change Call for 2027-01-04 at 23:45 (Europe/Lisbon).",
               changes=dict(start=["2027-01-04T22:30:00+00:00", "2027-01-04T23:45:00+00:00"]))
    await pool.execute("INSERT INTO approvals(user_id,conversation_id,action_type,details) VALUES('owner',$1,'work_change',$2)",
                       scope.conversation_id, json.dumps(old))
    [feed] = await channels.waiting_items(pool, scope.owner, decide=True, app=True)
    [listed] = (await call(api, "GET", "/approvals"))["items"]
    want = "Monday 4 January 2027, 23:45 Lisbon time (was 22:30)"
    assert feed["data"]["details"]["When"] == listed["details"]["When"] == feed["about"]["facts"][1]["value"] == want


@pytest.mark.parametrize("start, remind, new, set_to, words", [
    (DAY, -540, DAY + "T15:00:00", 0, "at the start (was 9:00 on the day)"),
    (DAY + "T15:00:00+13:00", 10, DAY, -540, "9:00 on the day (was 10 minutes before)"),
    (DAY, None, DAY + "T15:00:00", None, None),
])
async def test_a_reminder_does_not_change_its_meaning_unseen(db, api, monkeypatch, start, remind, new, set_to, words):
    pool, scope = db
    zone = "Pacific/Auckland"
    monkeypatch.setattr(chat_records, "POOL", pool)
    await call(api, "POST", "/calendar", dict(id="x", title="Birthday", start=start, zone=zone, remind=remind), 201)
    clock = owner_clock.current.set(zone)
    token = timer_context.current.set(context(scope))
    try:
        pending = await work_change.ainvoke(dict(kind="calendar", action="change", id="x", fields=dict(start=new)))
    finally:
        timer_context.current.reset(token)
        owner_clock.current.reset(clock)
    path = "/approvals/" + pending["approval_id"]
    assert (await call(api, "GET", path))["details"].get("Reminder") == words
    await call(api, "POST", path + "/decide", dict(decision="approve"))
    stored = json.loads(await pool.fetchval("SELECT data FROM work_entries WHERE id='x'"))
    assert stored["remind"] == set_to and stored["start"].startswith(new)


async def test_what_waits_longest_comes_first(db):
    pool, scope = db
    ids = {}
    for name, age in (("new", 1), ("old", 9), ("middle", 5)):
        ids[str(await pool.fetchval(
            """INSERT INTO approvals(user_id,conversation_id,action_type,details,created_at)
            VALUES('owner',$1,'task_approval','{"task":"Send it"}',now()-make_interval(hours => $2)) RETURNING id""",
            scope.conversation_id, age))] = name
    await pool.execute(
        """INSERT INTO chat_questions(id,user_id,conversation_id,request_id,question,choices,expires_at,created_at)
        VALUES('q','owner',$1,'r','Which one?','[]',extract(epoch FROM now())+900,now()-interval '7 hours')""", scope.conversation_id)
    items = await channels.waiting_items(pool, scope.owner, decide=True, app=True)
    assert [ids.get(i["id"], "question") for i in items] == ["old", "question", "middle", "new"]


async def test_an_agents_own_entry_carries_its_name(db, api, monkeypatch):
    pool, scope = db
    monkeypatch.setattr(chat_records, "POOL", pool)
    entry = dict(who="agent", start=DAY + "T10:00:00+00:00", zone="UTC", minutes=30)
    token = timer_context.current.set(dict(context(scope), may_change=True))
    face = memory_tool_face_id.set("researcher")
    try:
        for id, plan in (("alone", dict(task="Look at the week")), ("bare", None), ("team", dict(task="Prices", team="garden"))):
            made = await work_change.ainvoke(dict(kind="calendar", action="create", id=id, fields=dict(entry, title=id, agent=plan)))
            assert made["done"], made
    finally:
        memory_tool_face_id.reset(face)
        timer_context.current.reset(token)
    await call(api, "POST", "/calendar", dict(entry, id="mine", title="mine"), 201)

    async def faces():
        page = await call(api, "GET", f"/today?date={DAY}&zone=UTC")
        assert all(set(e["created_by"]) == {"kind", "name"} for e in page["entries"].values())
        assert {b["id"]: b["face_id"] for b in page["map"]} == {i["id"]: i["face_id"] for i in page["items"]}
        return {i["id"]: i["face_id"] for i in page["items"]}

    expected = dict(alone="researcher", bare="researcher", team=None, mine=None)
    assert await faces() == expected
    # What was added before only has the name; also where the owner gave the agent another one.
    await pool.execute("UPDATE work_entries SET created_by=created_by - 'face_id'")
    assert await faces() == expected
    await pool.execute("""UPDATE work_entries SET created_by=jsonb_set(created_by,'{name}','"Juniper"') WHERE id='bare'""")
    assert await faces() == {**expected, "bare": None}
    await pool.execute(
        """INSERT INTO owner_looks(lane,owner,revision,patch,before_patch,author,author_kind,note,summary)
        VALUES($1,'owner',1,'{"agents":{"researcher":{"name":"Juniper"}}}','{}','You','human','','Renamed')""", scope.lane)
    assert await faces() == expected
