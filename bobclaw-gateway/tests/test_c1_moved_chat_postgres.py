"""A chat that moves to another project goes on with its job: the real gateway takes the wake the real Builder owes."""
import asyncio
from dataclasses import replace
import json
from uuid import uuid4

import pytest

from core.builder.service import Builder
from core.execution import owner, parking, workbench
from core.execution.api import lane_id
from core.execution.models import Authority
from core.tools.look import turn_origin
from tests.test_wake_turns_postgres import allow_claim, core, db, gateway, outcome, seed_event  # noqa: F401

pytestmark = pytest.mark.asyncio


@pytest.fixture
def lane(tmp_path, monkeypatch):
    monkeypatch.setenv('BOB_LANE_ROOT', str(tmp_path))  # Before "db": the lane is named after its folder.


@pytest.fixture
async def moving(lane, db, tmp_path, monkeypatch):
    pool, scope = db
    monkeypatch.setattr(parking, 'live_wait', lambda: .2)
    (tmp_path / 'projects').mkdir()
    (tmp_path / 'project-folders.json').write_text('[]')

    async def signed_in(auth, operation):
        assert auth.session_kind == 'owner_stepup'
    monkeypatch.setattr(owner, 'require_owner', signed_in)
    auth = Authority(lane_id(), 'owner', 'owner', {}, 'portal', credential_epoch=7)
    person = replace(auth, token_type='human', session_kind='owner_stepup', audience='bob-owner-controls',
                     allowed_operations=('builder.approve',))
    projects = []
    for name in ('Old', 'New'):
        projects.append(await pool.fetchval("INSERT INTO projects(user_id,name) VALUES('owner',$1) RETURNING id", name))
        async with pool.acquire() as conn, conn.transaction():
            await workbench.ensure_workspace(conn, auth, str(projects[-1]))
    await pool.execute('UPDATE conversations SET project_id=$2 WHERE id=$1', scope.conversation_id, projects[0])
    return pool, scope, Builder(pool), auth, person, projects


async def move(service, auth, scope, project, *, woke=False):
    token = turn_origin.set('wake' if woke else None)
    try:
        return await asyncio.wait_for(service.tool(auth, str(scope.conversation_id), 'workspace_mount',
                                                   {'project_id': str(project)}), 5)
    finally:
        turn_origin.reset(token)


async def allow(pool, scope, service, person, card):
    await service.command(person, 'builder.approve', {'approval_id': card['approval_id'], 'decision': 'allow_once',
                                                      'request_key': uuid4().hex})
    async with pool.acquire() as conn, conn.transaction():
        await allow_claim(conn, scope)  # Do not wait for the pause that collects several wakes.


async def test_a_late_yes_starts_the_next_reply_in_the_new_project(moving, core):
    pool, scope, service, auth, person, (_, new) = moving
    await seed_event(pool, scope)
    async with gateway(pool):
        await core.next()
        await outcome(pool)
        card = await move(service, auth, scope, new)
        assert card['status'] == 'parked'
        await allow(pool, scope, service, person, card)
        await core.next()
        await asyncio.wait_for(settled(pool, 2), 6)
    assert await pool.fetchval("SELECT count(*) FROM conversation_wake_turns WHERE outcome='replied'") == 2
    assert await pool.fetchval('SELECT project_id FROM conversation_wake_state') == new


async def settled(pool, replies):
    while await pool.fetchval("SELECT count(*) FROM conversation_wake_turns WHERE outcome='replied'") < replies:
        await asyncio.sleep(.02)


@pytest.mark.parametrize('name', ['approve', 'yolo'])
async def test_a_reply_that_woke_by_itself_moves_the_chat_and_the_next_one_goes_on(moving, core, name):
    pool, scope, service, auth, person, (_, new) = moving
    await service.store.mode(auth, str(scope.conversation_id))
    await pool.execute("UPDATE builder_modes SET mode=$1,expires_at=session_until", name)
    core.holds[''] = asyncio.Event()  # The first reply is still at work while the chat moves.
    await seed_event(pool, scope)
    async with gateway(pool):
        await core.next()
        card = await move(service, auth, scope, new, woke=True)
        assert card['end_turn'] and card['status'] == ('parked' if name == 'approve' else 'completed')
        if name == 'approve':
            await allow(pool, scope, service, person, card)
        core.holds.pop('').set()
        async with pool.acquire() as conn, conn.transaction():
            await allow_claim(conn, scope)
        await asyncio.wait_for(settled(pool, 2), 10)
    [event] = await pool.fetch("SELECT * FROM conversation_wake_events WHERE source_kind='approval'")
    assert event['state'] == 'consumed' and json.loads(event['summary'])['result']['project_id'] == str(new)
    # The reply that moved the chat is kept, and there is one more, not two.
    assert [r['outcome'] for r in await pool.fetch('SELECT outcome FROM conversation_wake_turns')] == ['replied'] * 2
