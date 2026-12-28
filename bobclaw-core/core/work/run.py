"""Durable calendar admission. The external start is always outside the transaction."""

import json
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from core.execution.models import LOOP_TOPOLOGY

from .rules import occurs
from .store import SCOPE, decode, transaction
from .validation import Problem, day, identifier, invalid, missing
from .views import expired


def needs_pc():
    raise Problem(409, "needs_pc", "Open this on your PC once to choose what it may use.")


def refused():
    raise Problem(409, "cannot_run", "That team is not available right now.")


def receipt(d, run=None, proposal=None):
    return dict(date=str(d), state="ran" if run else "waiting", run_id=run, proposal_id=proposal)


def operation(request):
    return "workflows.propose" if request["contract_version"] == 1 else "runs.start"


async def mutation(store, op, key):
    return decode(
        await store.conn.fetchval(
            f"SELECT result FROM agent_mutations WHERE {SCOPE} AND operation=$3 AND request_key=$4",
            *store.key,
            op,
            key,
        )
    )


async def prepare(store, entry, d, retry):
    agent = entry["agent"]
    key = f"calendar:{entry['id']}:{d}"
    ref = agent.get("workflow") or agent.get("workflow_ref")
    if ref:
        if not isinstance(ref, dict) or not isinstance(ref.get("id"), str):
            needs_pc()
        wf = await store.conn.fetchrow(
            """SELECT v.revision,v.digest,v.definition->'agents' AS agents
            FROM workflow_heads h JOIN workflow_versions v USING(lane,owner,id)
            WHERE h.lane=$1 AND h.owner=$2 AND h.id=$3 AND NOT h.deleted AND v.revision=coalesce($4,h.revision)""",
            *store.key,
            ref["id"],
            int(ref["revision"]) if ref.get("revision") else None,
        )
        if not wf or (ref.get("digest") and wf["digest"] != ref["digest"]):
            needs_pc()
        choices = agent.get("workflow_choices") or {}
        if not isinstance(choices, dict) or not isinstance(agent.get("workflow_inputs") or {}, dict):
            needs_pc()
        bindings = choices.get("bindings", {})
        if not isinstance(bindings, dict):
            needs_pc()
        # Empty bindings allow the workflow resolver to supply enrolled defaults.
        if retry or await mutation(store, "workflows.propose", key):
            # A terminal proposal has a permanent mutations receipt. A replacement
            # needs its own key, even though it belongs to the same occurrence.
            key += ":" + (retry or uuid4().hex)[:20]
        return dict(
            contract_version=1,
            request_key=key,
            definition_ref=dict(id=ref["id"], revision=wf["revision"]),
            inputs={**(agent.get("workflow_inputs") or {}), "task": agent["task"]},
            bindings=bindings,
            origin_conversation_id=entry["conversation_id"],
            project_id=choices.get("project_id", entry["project_id"]),
            **{k: choices[k] for k in ("workspace", "run_mode", "notification_mode") if k in choices},
            expires_at=(datetime.now(UTC) + timedelta(hours=1)).isoformat(),
        )
    team = agent.get("team")
    if not isinstance(team, str) or not team:
        refused()
    row = await store.conn.fetchrow(
        """SELECT revision,definition->>'topology' AS topology FROM agent_team_heads
        JOIN agent_team_versions USING(lane,owner,id,revision) WHERE lane=$1 AND owner=$2 AND id=$3""",
        *store.key,
        team,
    )
    if not row:
        refused()
    # calendar.ts initializes 9,000 seconds. RunBudgetPicker changes only
    # start_calls when choosing another preset on a new calendar entry.
    budget = agent.get("budget") or dict(
        start_calls=agent.get("max_calls", 50), wall_mode="follow_budget", wall_seconds=9000
    )
    if not isinstance(budget, dict) or row["topology"] == LOOP_TOPOLOGY:
        needs_pc()
    try:
        if int(budget["start_calls"]) > 200:
            needs_pc()
    except (TypeError, ValueError, KeyError):
        needs_pc()
    chat = entry["conversation_id"]
    if (
        chat
        and entry["project_id"]
        and not await store.conn.fetchval(
            "SELECT 1 FROM conversations WHERE id::text=$1 AND user_id=$2 AND project_id::text=$3",
            chat,
            store.owner,
            entry["project_id"],
        )
    ):
        chat = None
    return dict(
        contract_version=2,
        team=team,
        team_revision=row["revision"],
        task=agent["task"],
        budget=budget,
        project_id=entry["project_id"],
        conversation_id=chat,
        request_key=key,
    )


OCCURRENCE = SCOPE + " AND entry_id=$3 AND date=$4"


async def run_now(pool, key, id, body, start):
    d = day(body.get("date"))
    args = (*key, id, d)
    async with transaction(pool, *key) as store:
        conn = store.conn
        entry = decode(
            await conn.fetchval(
                """SELECT data FROM work_entries e WHERE lane=$1 AND owner=$2 AND id=$3
            AND NOT deleted AND (data->>'project_id' IS NULL OR EXISTS(SELECT FROM projects p WHERE p.id::text=e.data->>'project_id'
            AND p.user_id=e.owner AND NOT p.is_archived))""",
                *key,
                id,
            )
        )
        if not entry:
            missing()
        saved = await conn.fetchrow(
            "SELECT * FROM work_entry_runs WHERE " + OCCURRENCE + " FOR UPDATE", *args
        )
        retry = None
        if saved and saved["run_id"]:
            return receipt(d, saved["run_id"])
        if saved and saved["proposal_id"]:
            p = (
                decode(
                    await conn.fetchval(
                        f"SELECT workflow_coverage->'proposal' FROM agent_admission_intents WHERE {SCOPE} AND id=$3",
                        *key,
                        saved["proposal_id"],
                    )
                )
                or {}
            )
            if p.get("run_id"):
                return receipt(d, p["run_id"])
            if not expired(p, datetime.now(UTC)):
                return receipt(d, proposal=saved["proposal_id"])
            retry = saved["proposal_id"]
            saved = None
        previous = decode(saved["request"]) if saved else None
        manual = body.get("run_id")
        if previous and await mutation(store, operation(previous), previous["request_key"]):
            # A committed start survives a lost response, even after an edit.
            request = previous
        else:
            if entry["who"] != "agent" or not (entry.get("agent") or {}).get("task"):
                raise Problem(422, "invalid_args", "Nothing to run: this entry has no agent task.")
            if not occurs(entry, d):
                invalid("date", "This entry does not come on that day.")
            if manual is not None:
                identifier(manual, "run_id")
                if not await conn.fetchval(f"SELECT 1 FROM agent_runs WHERE {SCOPE} AND id=$3", *key, manual):
                    missing()
                request = None
            else:
                request = await prepare(store, dict(entry, id=id), d, retry)
                if previous and operation(previous) == operation(request):
                    request["request_key"] = previous["request_key"]
                    # Keep concurrent identical proposals byte-for-byte replayable.
                    expiry = previous.get("expires_at")
                    if (
                        expiry
                        and datetime.fromisoformat(expiry) > datetime.now(UTC)
                        and dict(request, expires_at=expiry) == previous
                    ):
                        request = previous
            await conn.execute(
                """INSERT INTO work_entry_runs(lane,owner,entry_id,date,request,run_id) VALUES($1,$2,$3,$4,$5,$6)
                ON CONFLICT(lane,owner,entry_id,date) DO UPDATE
                SET request=coalesce(excluded.request,work_entry_runs.request),run_id=excluded.run_id,proposal_id=NULL""",
                *args,
                json.dumps(request) if request else None,
                manual,
            )
            if manual:
                return receipt(d, manual)
    workflow = request["contract_version"] == 1
    status, result = await start(operation(request), request)
    if status >= 500:
        raise Problem(503, "unavailable", "Bob cannot start this right now. Try again in a moment.")
    run = (result.get("run") or {}).get("id")
    proposal = (result.get("proposal") or {}).get("id")
    async with transaction(pool, *key) as store:
        conn = store.conn
        current = await conn.fetchrow(
            "SELECT * FROM work_entry_runs WHERE " + OCCURRENCE + " FOR UPDATE", *args
        )
        if current and (current["run_id"] or current["proposal_id"]):
            return receipt(d, current["run_id"], current["proposal_id"])
        if not current or decode(current["request"])["request_key"] != request["request_key"]:
            refused()
        if status >= 400:
            # Another tap can commit under the same key with a newer payload
            # or a different device boundary before this response arrives.
            pending = decode(current["request"])
            accepted = await mutation(store, operation(pending), pending["request_key"])
            if accepted:
                run, proposal = accepted.get("run_id"), (accepted.get("proposal") or {}).get("id")
            elif pending == request:
                await conn.execute("DELETE FROM work_entry_runs WHERE " + OCCURRENCE, *args)
        if run or proposal:
            await conn.execute(
                "UPDATE work_entry_runs SET run_id=$5,proposal_id=$6 WHERE " + OCCURRENCE,
                *args,
                run,
                proposal,
            )
            return receipt(d, run, proposal)
    if workflow or (result.get("error") or {}).get("code") in (
        "confirmation_required",
        "grant_required",
        "owner_grant_required",
    ):
        needs_pc()
    if (result.get("error") or {}).get("code") in ("insufficient_call_allowance", "invalid_integer") and int(
        request["budget"]["start_calls"]
    ) < 4:
        raise Problem(
            409, "cannot_run", "A team needs at least 4 calls. Raise the number of calls and try again."
        )
    refused()
