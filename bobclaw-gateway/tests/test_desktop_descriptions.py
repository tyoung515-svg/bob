"""Read-only tests of the broker's desktop response projection."""
from pathlib import Path
import runpy
from types import SimpleNamespace
from unittest.mock import AsyncMock
import json

import pytest
from app_state import POSTGRES_POOL_KEY
from routers import approvals


@pytest.mark.parametrize('op,route', [
    ('workflows.run', ('run', 'needs_you', 0)),
    ('workflows.proposal', ('proposal',)),
    ('workflows.proposals', ('items', 0)),
    ('jobs.proposal', ()),
    ('jobs.audit', ('proposal',)),
    ('grants.prepare', ()),
    ('grants.list', ('items', 0)),
    ('grants.get', ('grant',)),
    ('work.preparation', ('proposal',)),
])
def test_desktop_projection(op, route):
    broker = runpy.run_path(str(Path(__file__).resolve().parents[2] / 'portal-broker/portal-broker.py'))
    row = {'kind': 'gate', 'prompt': 'Continue?', 'files': [{'operation': 'create', 'path': 'shop.py'}],
           'coverage': {'definition': {'name': 'Market', 'stages': []}}}
    result = row
    for key in reversed(route):
        result = [result] if key == 0 else {key: result}
    broker['_desktop_descriptions'](op, result)
    assert {'title','risk','risk_reason','facts','v','raw'} <= row['about'].keys()
    assert row['about']['title'] != 'Review this request.'
    row['about']['title'] = 'Server supplied'
    broker['_desktop_descriptions'](op, result)
    assert row['about']['title'] == 'Server supplied'


async def test_owner_list_includes_unbound_request():
    pool = SimpleNamespace(fetch=AsyncMock(return_value=[dict(id='one', user_id='owner',
        conversation_id=None, action_type='worker_scope_review', details={}, status='pending')]))
    class Request(dict):
        query = {}
        app = {POSTGRES_POOL_KEY: pool}
    reply = await approvals.list_approvals(Request(user={'sub':'owner'}))
    item, = json.loads(reply.body)['items']
    assert item['conversation_id'] is None and item['about']['title']
    assert 'conversation_id is not null' not in pool.fetch.call_args.args[0].lower()
