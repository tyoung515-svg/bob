"""Opening one decided item, against committed rows in a disposable Postgres schema."""

import json
import time
from dataclasses import replace
from uuid import UUID, uuid4

import auth
import pytest
import pytest_asyncio
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from app_state import CONVERSATION_STATE_KEY, POSTGRES_POOL_KEY
from core.execution import parking
from core.execution.store import Store
from routers import approvals, channels, shared_work
from test_wake_postgres import allow_claim, seed_conversation, seed_run
from tests import test_wake_turns_postgres as turns
from tests.test_approval_resume_delivery import _chunk, _complete, _sse, _StreamingResponse
from tests.test_work_1_postgres import EXAMPLES, headers, phone_token
from tests.test_work_2_postgres import call

db, core = turns.db, turns.core
pytestmark = pytest.mark.asyncio
NOW = "2026-12-27T05:00:00+00:00"
OLD = "2019-03-02T05:00:00+00:00"
LISTED = {"kind", "id", "title", "decision", "answer", "at", "conversation_id", "chat_title", "face_id"}
FILES = [{"operation": "replace", "path": "site.py"}, {"operation": "create", "path": "new.py"}]
LOOK = {
    "patch": {"css": ".private { color: red }", "accent": "#112233"},
    "base_revision": 0,
    "agent": "builder",
    "note": "Improve contrast.",
}


@pytest_asyncio.fixture
async def api(db):
    app = web.Application(middlewares=[auth.auth_middleware])
    app[POSTGRES_POOL_KEY] = db[0]
    app[CONVERSATION_STATE_KEY] = {}
    for mod in (shared_work, channels, approvals):
        app.router.add_routes(mod.router)
    async with TestClient(TestServer(app), headers=headers(auth.create_portal_token("owner", {}))) as client:
        yield client


async def approval(pool, scope, action="task_approval", details=None, *, status="pending", by=None, at=None):
    return str(
        await pool.fetchval(
            """INSERT INTO approvals(user_id,conversation_id,action_type,details,status,approved_by,decided_at)
            VALUES($1,$2,$3,$4,$5,$6,$7::text::timestamptz) RETURNING id""",
            scope.owner,
            scope.conversation_id,
            action,
            json.dumps(details or {"task": "Send the report by email"}),
            status,
            by,
            at,
        )
    )


async def question(pool, scope, *, request_id=None, expires=None):
    id = uuid4().hex
    await pool.execute(
        """INSERT INTO chat_questions(id,conversation_id,user_id,question,choices,expires_at,request_id)
        VALUES($1,$2,$3,'Which day suits everyone?',$4,$5,$6)""",
        id,
        scope.conversation_id,
        scope.owner,
        json.dumps(["Tuesday, 6:00 PM", "Thursday, 7:00 PM"]),
        expires or time.time() + 600,
        request_id,
    )
    return id


async def builder(pool, scope, *, kind="command", lane=None, detail=None, payload=None):
    id = uuid4().hex
    detail = detail or {"command": "pytest -q", "cwd": "app"}
    await pool.execute(
        """INSERT INTO builder_approvals(id,lane,owner,conversation_id,project_id,session_id,turn_id,kind,mode,
        summary,detail,payload,expires_at) VALUES($1,$2,$3,$4,$5,'s','t',$6,'approve','shell_run',$7,$8,$9)""",
        id,
        lane or scope.lane,
        scope.owner,
        scope.conversation_id,
        uuid4(),
        kind,
        json.dumps(detail),
        json.dumps(payload or {"operation": "shell_run", "args": detail}),
        time.time() + 600,
    )
    return id


async def job(pool, scope):
    id = uuid4().hex
    await seed_run(pool, scope, id, status="completed")
    await pool.execute(
        "UPDATE agent_runs SET request=$2 WHERE id=$1",
        id,
        json.dumps(dict(conversation_id=str(scope.conversation_id), task="Tidy the site")),
    )
    await pool.execute(
        """INSERT INTO tool_jobs(lane,owner,id,run_id,actor,boundary,attachment_id,
        project_id,registration,workspace_id,role,request,base_digest,operation_id)
        VALUES($1,$2,$3,$3,$2,'test','a','p','{}','w','proposer','{}','b','op')""",
        scope.lane,
        scope.owner,
        id,
    )
    await pool.execute(
        "INSERT INTO job_proposals(lane,owner,job_id,digest,payload) VALUES($1,$2,$3,'d',$4)",
        scope.lane,
        scope.owner,
        id,
        json.dumps(dict(files=FILES, checks_passed=True)),
    )
    return id


async def decide(pool, scope, kind, id, yes=True, at=NOW):
    """Store the answer as each decision path does."""
    if kind == "approval":
        await pool.execute(
            """UPDATE approvals SET status=$2,approved_by='owner',decided_at=$3::text::timestamptz WHERE id=$1""",
            UUID(id),
            "approved" if yes else "rejected",
            at,
        )
    elif kind == "question":
        await pool.execute(
            "UPDATE chat_questions SET answer='Tuesday, 6:00 PM',answered_at=$2::text::timestamptz WHERE id=$1", id, at
        )
    elif kind == "builder":
        await pool.execute(
            "UPDATE builder_approvals SET state=$2,decided_at=$3::text::timestamptz WHERE id=$1",
            id,
            "allowed" if yes else "denied",
            at,
        )
    else:
        await pool.execute(
            """INSERT INTO job_decisions(lane,owner,job_id,proposal_digest,payload) VALUES($1,$2,$3,'d',
            jsonb_build_object('state',$4::text,'applied',false,'at',extract(epoch FROM $5::text::timestamptz)))""",
            scope.lane,
            scope.owner,
            id,
            "approved" if yes else "denied",
            at,
        )


async def message(pool, conversation, metadata, text="Here it is."):
    return str(
        await pool.fetchval(
            """INSERT INTO messages(conversation_id,role,content,metadata,created_at)
            VALUES($1,'assistant',$2,$3,clock_timestamp()) RETURNING id""",
            conversation,
            text,
            json.dumps(metadata),
        )
    )


async def opened(api, kind, id):
    page = await call(api, "GET", f"/decided?id={kind}:{id}")
    assert page["total"] == len(page["items"]) == 1 and page["items"][0]["id"] == id
    return page["items"][0]


async def outcome(api, kind, id):
    item = await opened(api, kind, id)
    return item["result"], item["message_id"]


async def stored(pool):
    return [
        await pool.fetchval(f"SELECT string_agg(t::text,'|' ORDER BY t::text) FROM {table} t")
        for table in ("approvals", "chat_questions", "builder_approvals", "job_decisions", "messages")
    ]


@pytest.mark.parametrize("yes,at", [(True, OLD), (False, NOW)])
async def test_opens_with_the_waiting_card(db, api, channel_control, yes, at):
    pool, scope = db
    await pool.execute("UPDATE conversations SET title='Site',face_id='builder'")
    phone = await phone_token(pool, scope, channel_control)
    ids = [
        ("approval", await approval(pool, scope)),
        ("approval", await approval(pool, scope, "look_change", LOOK)),
        ("question", await question(pool, scope)),
        ("builder", await builder(pool, scope)),
        ("job", await job(pool, scope)),
    ]
    waiting = await (await api.get("/channel/waiting", headers=headers(phone, 1235))).json()
    waiting = {(i["kind"], i["id"]): i for i in waiting["items"]}
    for kind, id in ids:
        assert (await call(api, "GET", f"/decided?id={kind}:{id}", status=404))["error"]["code"] == "not_found"
    for kind, id in ids:
        await decide(pool, scope, kind, id, yes, at)
    before = await stored(pool)
    for key in ids:
        path = "/decided?id=" + ":".join(key)
        page = await call(api, "GET", path)
        assert {k: page[k] for k in ("limit", "offset", "total")} == dict(limit=50, offset=0, total=1)
        assert await call(api, "GET", path + "&known=" + page["stamp"]) == dict(stamp=page["stamp"], unchanged=True)
        for device in (1234, 1235):
            answer = await api.get(path, headers=headers(phone, device))
            assert answer.status == 200 and await answer.json() == page
        [item] = page["items"]
        example = next(r for r in EXAMPLES["routes"] if r["op"] == "decided.open")["answer"]["items"][0]
        assert item.keys() == example.keys()
        for part in ("about", "data"):
            assert json.dumps(item[part]) == json.dumps(waiting[key][part])
        assert item["at"] == at and item["chat_title"] == "Site" and item["face_id"] == "builder"
        assert item["conversation_id"] == str(scope.conversation_id) and item["message_id"] is None
        if key[0] == "question":
            assert item["decision"] == "answered" and item["answer"] == "Tuesday, 6:00 PM"
            assert len(item["data"]["choices"]) == 2 and item["result"] is None
        else:
            assert item["decision"] == ("approved" if yes else "denied")
            assert yes or item["result"].startswith("You said no")
    look = await opened(api, *ids[1])
    assert look["title"] == look["about"]["title"] == "Change how Bob looks?"
    assert "private" not in json.dumps(dict(look, data=None)) and look["data"]["details"] == {
        "Changes": "colours, custom styles", "Custom styles": LOOK["patch"]["css"], "Accent": LOOK["patch"]["accent"]}
    assert look["result"] == ("The change was made." if yes else "You said no, so nothing changed.")
    assert await outcome(api, *ids[0]) == (None if yes else "You said no, so nothing ran.", None)
    assert await stored(pool) == before
    listed = await call(api, "GET", f"/decided?date={at[:10]}&zone=UTC")
    assert listed["total"] == 5 and all(i.keys() == LISTED for i in listed["items"])


async def test_the_headline_is_the_request_not_what_the_agent_said(db, api):
    pool, scope = db[:2]
    at = NOW
    id = await approval(pool, scope, details={"task": "Send the report by email", "summary": "It is older than the last one."},
                        status="approved", by="owner", at=at)
    item = await opened(api, "approval", id)
    assert item["title"] == item["about"]["title"] != "It is older than the last one."
    assert item["about"]["says"] == "It is older than the last one."


async def test_only_what_this_person_decided(db, api):
    pool, scope = db
    mine = dict(status="approved", by="owner", at=NOW)
    ids = [
        ("approval", await approval(pool, scope, status="expired", at=NOW)),
        ("approval", await approval(pool, scope, **dict(mine, by="gate"))),
        ("question", await question(pool, scope, expires=1)),
        ("builder", await builder(pool, scope)),
        ("builder", await builder(pool, scope, lane="other-lane")),
    ]
    await pool.execute("UPDATE builder_approvals SET state='expired' WHERE id=$1", ids[3][1])
    await decide(pool, scope, *ids[4])
    other, away = replace(scope, owner="other"), replace(scope, lane="other-lane")
    for kind, make in dict(approval=approval, question=question, builder=builder, job=job).items():
        ids.append((kind, await make(pool, other)))
        await decide(pool, other, *ids[-1])
    ids.append(("job", await job(pool, away)))
    await decide(pool, away, *ids[-1])
    ids += [("approval", str(uuid4())), ("question", "nope"), ("builder", "nope"), ("job", "x" * 80)]
    for kind, id in ids:
        answer = await call(api, "GET", f"/decided?id={kind}:{id}", status=404)
        assert answer["error"]["code"] == "not_found", (kind, id)


async def pc_step(pool, scope, decision, state="done", *, lane=None, phone=None, operation="pc.run", args=None, at=NOW, asked=30):
    """A finished step on the PC with the answer its signed result names."""
    id, task = uuid4().hex, uuid4().hex
    seconds = await pool.fetchval("SELECT extract(epoch FROM $1::text::timestamptz)::float8", at)
    await pool.execute("INSERT INTO pc_tasks VALUES($1,$2,$3,$4,$3,$5,1,$6)", task, lane or scope.lane, scope.owner, uuid4().hex,
                       scope.conversation_id, seconds - 60)
    said = decision and {"decision": decision, "mode": "approve", "channel": None, "decided_at_ms": round(seconds * 1000)}
    await pool.execute(
        """INSERT INTO pc_requests(id,task_id,operation,args,args_sha256,request_key,created_at,expires_at,state,receipt,phone_decision)
        VALUES($1,$2,$3,$4,'x',$1,$5,$6,$7,$8,$9)""",
        id, task, operation, json.dumps(args or {"shell": "bash", "argv": ["-lc", "wc -l notes/made.md"], "cwd": ".", "timeout_s": 20}),
        seconds - asked, seconds + 600, state, json.dumps({"payload": {"authorization": said, "result": {}}}) if said else None,
        json.dumps({"decision": phone, "channel": "app", "decided_at": seconds}) if phone else None)
    return id


async def test_answered_pc_steps_are_listed_and_open(db, api):
    pool, scope = db
    allowed = await pc_step(pool, scope, "allow_once")
    denied = await pc_step(pool, scope, "deny", "denied", operation="pc.write", args={"path": "a.txt", "content": "secret text", "preimage_sha256": None})
    phoned = await pc_step(pool, scope, None, "denied", phone="deny")
    for more in (dict(decision="automatic"), dict(decision=None, state="expired"), dict(decision="allow_once", lane="other-lane"),
                 dict(decision="allow_once", at=OLD)):
        await pc_step(pool, scope, more.pop("decision"), **more)
    page = await call(api, "GET", "/decided?date=2026-12-27&zone=UTC")
    rows = {row["id"]: row for row in page["items"]}
    assert rows.keys() == {allowed, denied, phoned} and page["total"] == 3
    assert (rows[allowed]["kind"], rows[allowed]["title"], rows[allowed]["decision"]) == ("pc", "Run a command: wc -l notes/made.md", "approved")
    assert (rows[denied]["title"], rows[denied]["decision"], rows[phoned]["decision"]) == ("Write a file: a.txt", "denied", "denied")
    assert all(row.keys() == LISTED and row["conversation_id"] == str(scope.conversation_id) for row in rows.values())
    item = await opened(api, "pc", allowed)
    assert item["about"]["title"] == "Run a read-only command?" and "wc -l notes/made.md" in item["data"]["details"]
    assert item["result"] == "It finished without an error."
    assert (await outcome(api, "pc", denied))[0] == "You said no, so nothing ran."
    await pool.execute("UPDATE pc_requests SET undone_at=1 WHERE id=$1", allowed)
    assert (await outcome(api, "pc", allowed))[0].endswith("You undid it afterwards.")


async def test_a_step_at_a_protected_place_is_not_low_risk_afterwards(db, api):
    pool, scope = db
    kept, plain = [await pc_step(pool, scope, "allow_once") for _ in range(2)]
    await pool.execute(
        """INSERT INTO pc_mode_reports(lane,owner,credential_epoch,observed_at,native_state) VALUES($1,$2,1,1,$3)""",
        scope.lane, scope.owner, json.dumps({"link": {"guarded": [kept]}}))
    assert (await opened(api, "pc", kept))["about"]["risk"] == "risky"
    assert (await opened(api, "pc", plain))["about"]["risk"] == "low"


async def test_a_pc_step_answered_days_after_it_was_asked_is_listed_on_that_day(db, api):
    pool, scope = db
    late = await pc_step(pool, scope, "allow_once", asked=3 * 86400)
    page = await call(api, "GET", "/decided?date=2026-12-27&zone=UTC")
    assert [row["id"] for row in page["items"]] == [late]
    for day in ("2026-12-24", "2026-12-26", "2026-12-28"):
        assert (await call(api, "GET", f"/decided?date={day}&zone=UTC"))["items"] == []


@pytest.mark.parametrize(
    "id",
    ["", ":", "approval", "approval:", "approval:nope", "pc:a", "run:a", ":a", "Question:a", "question:%00", "job:" + "x" * 81],
)
async def test_bad_ids(api, id):
    error = await call(api, "GET", "/decided?id=" + id, status=422)
    assert error["error"]["code"] == "invalid_args" and error["field"] == "id"


async def test_approval_names_the_reply_that_went_on(db, api, monkeypatch):
    pool, scope = db

    async def quiet(*args):
        pass

    monkeypatch.setattr("routers.chat._publish_approval", quiet)
    id = await approval(pool, scope, status="approved", by="channel:app:owner", at=NOW)

    async def resume(*events):
        return await approvals._persist_resume_output(
            _StreamingResponse([_sse(*events)]),
            pool,
            conversation_id=scope.conversation_id,
            user_id=scope.owner,
            approval_id_hex=UUID(id).hex,
        )

    # The same link in somebody else's chat, and another approval's reply, say nothing about this one.
    await message(pool, await seed_conversation(pool, "other"), dict(resumed_from_approval=UUID(id).hex))
    await message(pool, scope.conversation_id, dict(resumed_from_approval=uuid4().hex))
    assert await outcome(api, "approval", id) == (None, None)
    first = await resume(_chunk("Sent."), _complete())
    assert await outcome(api, "approval", id) == ("Bob went on with this.", first["message_id"])
    second = await resume(_chunk("Sent again."), _complete())
    assert await outcome(api, "approval", id) == ("Bob went on with this.", second["message_id"])
    cut = await resume(_chunk("Next, "), dict(type="approval_request", approval_id=uuid4().hex, details={"task": "x"}))
    assert cut["status"] == "awaiting_approval"
    partial = str(await pool.fetchval("SELECT id FROM messages WHERE metadata->>'partial'='true'"))
    assert await outcome(api, "approval", id) == ("Bob went on with this, but that reply stopped early.", partial)
    failed = await message(pool, scope.conversation_id, dict(resumed_from_approval=UUID(id).hex, error="boom"))
    assert await outcome(api, "approval", id) == ("Bob went on with this, but the reply failed.", failed)
    await decide(pool, scope, "approval", id, False)
    assert await outcome(api, "approval", id) == ("You said no, so nothing ran.", failed)
    review = await approval(pool, scope, "worker_scope_review", {"subtask_idx": 0}, status="rejected", by="owner", at=NOW)
    assert await outcome(api, "approval", review) == (None, None)


async def test_question_answered_during_the_reply(db, api):
    pool, scope = db
    id = await question(pool, scope, request_id="r-1")
    unlinked = await question(pool, scope)
    for item in (id, unlinked):
        await decide(pool, scope, "question", item)
    await message(pool, scope.conversation_id, dict(request_id="r-1", kind="pre_question", question_id=id))
    await message(pool, scope.conversation_id, dict(request_id="r-2"))
    await message(pool, await seed_conversation(pool), dict(request_id="r-1"))
    assert await outcome(api, "question", id) == (None, None)
    reply = await message(pool, scope.conversation_id, dict(request_id="r-1"))
    assert await outcome(api, "question", id) == ("Bob went on with your answer.", reply)
    for extra, end in (
        (dict(stopped_reason="user"), ", but that reply stopped early."),
        (dict(error="boom", error_type="upstream_error", turn_id="t"), ", but the reply failed."),
        (dict(failure={"code": "x", "text": "No answer came.", "partial": False}), ", but the reply failed."),
    ):
        reply = await message(pool, scope.conversation_id, dict(extra, request_id="r-1"))
        assert await outcome(api, "question", id) == ("Bob went on with your answer" + end, reply)
    assert await outcome(api, "question", unlinked) == (None, None)


async def test_question_in_a_workflow_step(db, api):
    pool, scope = db
    store, step = Store(pool, scope.lane), dict(conversation_id=str(scope.conversation_id), key="s", request_id="r-1")

    async def wrote(segment, text):
        async with pool.acquire() as conn:
            assert await store.wf_reply_piece(conn, "run", step, segment, text, True)
        return str(await pool.fetchval("SELECT id FROM messages WHERE content=$1", text))

    id = await question(pool, scope, request_id="r-1")
    await wrote(0, "I looked at the calendar first.")
    await pool.execute("UPDATE chat_questions SET answer='Tuesday, 6:00 PM',answered_at=clock_timestamp()")
    # What the step wrote before the question is not where it went on.
    assert await outcome(api, "question", id) == (None, None)
    reply = await wrote(1, "Tuesday it is.")
    assert await outcome(api, "question", id) == ("Bob went on with your answer.", reply)


@pytest.mark.parametrize("kind", ["question", "builder"])
async def test_parked_item_names_the_reply_it_woke(db, core, api, kind):
    pool, scope = db
    name = "approval" if kind == "builder" else kind
    if kind == "question":
        id = await question(pool, scope, request_id="r-1")
        # The turn that asked ended with this line; the work did not go on there.
        await message(pool, scope.conversation_id, dict(request_id="r-1"), "Waiting for you.")
    else:
        id = await builder(pool, scope)
    context = dict(lane=scope.lane, owner=scope.owner, credential_epoch=scope.credential_epoch)
    assert await parking.park(pool, name, id, context)
    await decide(pool, scope, kind, id)
    if kind == "builder":
        await pool.execute("UPDATE builder_approvals SET execution_state='completed',result='{\"exit_code\":0}'")
    result = "It finished without an error." if kind == "builder" else None
    await pool.execute(
        f"UPDATE {parking.TABLES[name]} SET park_outcome=$2,wake_due_at=1 WHERE id=$1",
        id,
        "allowed" if kind == "builder" else "answered",
    )
    assert await parking.deliver(pool, name, id)
    assert await outcome(api, kind, id) == (result, None)
    async with turns.tx(pool) as conn:
        await allow_claim(conn, scope)
    async with turns.gateway(pool):
        turn = await turns.outcome(pool)
    await message(pool, scope.conversation_id, dict(request_id="later"))
    assert await outcome(api, kind, id) == (
        result or "Bob went on with your answer.",
        str(turn["reply_message_id"]),
    )


@pytest.mark.parametrize(
    "state,result,until,says",
    [
        ("pending", None, None, "You said yes, but it has not run."),
        ("running", None, 9999999999, "It is still running."),
        ("running", None, 1, "Bob lost track of this. It may or may not have finished."),
        ("completed", {"exit_code": 0}, 1, "It finished without an error."),
        ("failed", {"exit_code": 2, "status": "failed"}, 1, "It ended with an error."),
        ("failed", {"status": "refused"}, None, "It could not start, so nothing ran."),
        ("stopped", {"status": "stopped"}, 1, "It was stopped. Some of it may already have been done."),
        ("unknown", {"status": "unknown"}, 1, "Bob lost track of this. It may or may not have finished."),
    ],
)
async def test_builder_results(db, api, state, result, until, says):
    pool, scope = db
    id = await builder(pool, scope)
    await decide(pool, scope, "builder", id)
    await pool.execute(
        "UPDATE builder_approvals SET execution_state=$1,result=$2,execution_until=$3",
        state,
        result and json.dumps(result),
        until,
    )
    assert await outcome(api, "builder", id) == (says, None)


@pytest.mark.parametrize("column,value", [("result", '"text"'), ("result", "[1]"), ("payload", "null"), ("payload", "[]")])
async def test_builder_with_unreadable_details(db, api, column, value):
    pool, scope = db
    id = await builder(pool, scope)
    await pool.execute(f"UPDATE builder_approvals SET execution_state='failed',{column}=$1", value)
    waiting = (await channels.waiting_items(pool, scope.owner, decide=True))[0]
    await decide(pool, scope, "builder", id)
    item = await opened(api, "builder", id)
    assert item["result"] == "It ended with an error."
    assert (item["about"], item["data"]) == (waiting["about"], waiting["data"])


async def test_network_permission(db, api):
    pool, scope = db
    detail = {"domain": "example.com", "method": "GET"}
    id = await builder(pool, scope, kind="network", detail=detail, payload={"operation": "network_request"})
    await decide(pool, scope, "builder", id)
    item = await opened(api, "builder", id)
    assert item["data"]["app_only"] and item["result"] is None
    await pool.execute("UPDATE builder_approvals SET execution_state='completed'")
    assert (await outcome(api, "builder", id))[0] == "Bob used this permission."
    await decide(pool, scope, "builder", id, False)
    assert (await outcome(api, "builder", id))[0] == "You said no, so access was not given."


@pytest.mark.parametrize(
    "yes,published,says,code",
    [
        (True, None, "You said yes. Bob has not put the changes in the project.", None),
        (False, None, "You said no, so none of these changes were made.", None),
        (True, "completed", "The changes were put in the project.", None),
        (True, "conflict", "The changes could not be put in the project.", "proposal_stale"),
        (True, "conflict", "Bob has no confirmation that the changes are in the project.", "publication_output_conflict"),
        (True, "intent", "Bob has no confirmation that the changes are in the project.", None),
        (True, "unknown", "Bob has no confirmation that the changes are in the project.", None),
    ],
)
async def test_job_results(db, api, yes, published, says, code):
    pool, scope = db
    id = await job(pool, scope)
    await decide(pool, scope, "job", id, yes)
    if published:
        await pool.execute(
            """INSERT INTO work_publications(lane,owner,job_id,request_key,proposal_digest,operation_key,state,receipt)
            VALUES($1,$2,$3,'k','d','o',$4,$5)""",
            scope.lane,
            scope.owner,
            id,
            published,
            code and json.dumps({"code": code}),
        )
    assert await outcome(api, "job", id) == (says, None)


async def test_real_look_decision(db, api):
    pool, scope = db
    id = await approval(pool, scope, "look_change", dict(LOOK, patch={"accent": "#112233"}))
    await call(api, "POST", f"/approvals/{id}/decide", dict(decision="approve"))
    assert await outcome(api, "approval", id) == ("The change was made.", None)
    assert await pool.fetchval("SELECT count(*) FROM owner_looks") == 1
