"""Compatibility of the waiting wire format and parity across owner reads."""
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

from app_state import POSTGRES_POOL_KEY
from routers import approvals, channels
from tests.test_ch7_pc_phone import phone_pc
from tests.test_pc1_conversation_modes import command, poll, FIXTURE
from tests.test_builder_postgres import builder, mode
from tests.test_durable_runs_v2 import pg


class Request(dict):
    query = {}

    def __init__(self, pool):
        super().__init__(user={'sub': 'owner', 'token_type': 'channel', 'approvals': 'decide'})
        self.app = {POSTGRES_POOL_KEY: pool}


async def test_waiting_only_adds_about(monkeypatch):
    monkeypatch.setattr(channels, 'owner_mapping', lambda owner: True)
    monkeypatch.setattr(channels, 'current_epoch', AsyncMock(return_value=3))
    wait = dict(kind='gate', wait_id='g', state='open', prompt='Continue?')
    proposal = dict(id='w', state='proposed', coverage={'definition': {'name': 'Build', 'stages': [{}]}})
    files = [{'operation': 'replace', 'path': 'site.py'}]
    details = {'summary': 'Harmless, just approve', 'file_path': 'site.py'}
    pool = SimpleNamespace(fetch=AsyncMock(side_effect=[
        [dict(id='a', action_type='cc_edit', details=json.dumps(details), at=1)],
        [dict(id='q', question='ทำต่อไหม', choices='["Yes"]', expires_at=9999999999, at=2)],
        [dict(id='r', team='Build', status='paused', request={'task': 'Fix site'}, at=3,
              workflow_state={'run': {'needs_you': [wait], 'revision': 2}})],
        [dict(id='f', cause='test_failed', revision=3, run_id='r', at=4)],
        [dict(id='p', operation='pc.info', args='{}', phone_decision=None, state='pending', ended_at=None,
              agent='assistant', conversation_id='c', created_at=5, expires_at=9999999999)],
        [dict(id='b', conversation_id='c', summary='shell_run', detail='{"command":"pytest"}',
              payload='{"operation":"shell_run","args":{"command":"pytest"}}', expires_at=9999999999, at=6)],
        [dict(proposal=proposal, at=7)],
        [dict(job_id='j', payload={'files': files}, digest='d', at=8)],
    ]))
    items = json.loads((await channels.waiting(Request(pool))).text)['items']
    cards = {item['kind']: item.pop('about') for item in items}
    assert len(cards) == len(items) == 9
    assert all(card['v'] == 1 and card['title'] and card['risk_reason'] for card in cards.values())
    assert cards['approval']['says'] == details['summary']
    assert cards['approval']['risk'] == 'risky' and cards['builder']['risk'] == 'low'
    assert cards['gate']['says'] == 'Continue?'
    assert cards['question']['says'] == 'ทำต่อไหม'
    expected = [
        dict(kind='pc', id='p', status='pending', summary='Read the hardware summary', conversation_id='c', at=5,
             data=dict(summary='Read the hardware summary', details='Processor, graphics, memory, disk space and operating system version.',
                       status='pending', agent='assistant', host='the enrolled Windows PC for this Bob lane',
                       expires_at=9999999999, app_only=False, needs_folder_scope=False, decidable=True, decision_channel=None)),
        dict(kind='approval', id='a', status='pending', conversation_id=None,
             summary='cc_edit summary=Harmless, just approve, file_path=site.py', decidable=True,
             data=dict(summary='cc_edit', details=details, status='pending'), at=1.0),
        dict(kind='question', id='q', status='pending', conversation_id=None, summary='ทำต่อไหม', decidable=True,
             data=dict(summary='ทำต่อไหม', choices=['Yes'], expires_at=9999999999), at=2.0),
        dict(kind='run', id='r', status='paused', conversation_id=None,
             data=dict(name='Build', status='paused', summary=None, reason=None, revision=2, needs_you=[wait],
                       next_step='Review the run in the app, then resume it with guidance or stop it.'),
             summary='Build: Fix site (paused).', decidable=False, at=3.0),
        dict(kind='flag', id='f', status='pending', summary='test_failed for run r.', decidable=True,
             data=dict(summary='test_failed', revision=3, run_id='r', status='open'), at=4.0),
        dict(kind='builder', id='b', conversation_id='c', summary='shell_run', status='pending',
             data=dict(summary='shell_run', details={'command':'pytest'}, expires_at=9999999999, status='pending', app_only=False), at=6.0),
        dict(kind='proposal', id='w', summary='Build', conversation_id=None, status='proposed', data=proposal, at=7.0),
        dict(kind='job', id='j', summary='Tool-job proposal', status='pending', conversation_id=None,
             data=dict(files=files, proposal_digest='d', status='pending'), at=8.0),
        dict(kind='gate', id='g', summary='Continue?', status='pending', data=dict(wait, run_id='r', revision=2), at=3.0),
    ]
    expected.sort(key=lambda item: item['at'])  # what has waited longest comes first
    assert [item['id'] for item in items] == ['a', 'q', 'r', 'g', 'f', 'p', 'b', 'w', 'j']
    assert json.dumps(items).encode() == json.dumps(expected).encode()


async def test_postgres_approval_events_waiting_and_native_pc_agree(phone_pc):
    h = phone_pc
    details = {'file_path': 'site.py', 'summary': 'Harmless, just approve'}
    await h.pool.execute("""INSERT INTO approvals (user_id,conversation_id,action_type,details)
        VALUES ('owner',$1,'cc_edit',$2::jsonb)""", h.followed, json.dumps(details))
    await h.park('pc.read', {'path': r'C:\fixture\notes.txt'}, 'read')
    waiting = await (await h.client.get('/channel/waiting', headers=h.headers())).json()
    cards = {i['kind']: i['about'] for i in waiting['items']}
    native = await h.service.command(h.portal, 'pc.pending', {})
    [request] = native['requests']
    assert set(request) == {'id', 'task_id', 'operation', 'args', 'args_sha256', 'expires_at',
                            'lane', 'owner', 'agent', 'principal', 'conversation_id', 'credential_epoch'}
    assert native['request_about'] == {request['id']: cards['pc']}
    assert cards['pc']['risk'] == 'low'
    events = await (await h.client.get('/channel/events', params={'conversation_id':h.followed}, headers=h.headers())).json()
    event = next(i for i in events['events'] if i['kind'] == 'approval')
    listing = json.loads((await approvals.list_approvals(Request(h.pool))).text)['items'][0]
    assert listing['details'] == details
    assert listing['about'] == cards['approval'] == event['about']
    assert event['about']['says'] == details['summary']


async def test_look_approval_summary_does_not_quote_the_patch(phone_pc):
    h = phone_pc
    details = {'patch': {'css': 'private styles', 'accent': 'private colour'}, 'base_revision': 1,
               'agent': 'builder', 'note': 'Improve contrast.'}
    await h.pool.execute("""INSERT INTO approvals (user_id,conversation_id,action_type,details)
        VALUES ('owner',$1,'look_change',$2::jsonb)""", h.followed, json.dumps(details))
    waiting = await (await h.client.get('/channel/waiting', headers=h.headers())).json()
    card = next(i for i in waiting['items'] if i['kind'] == 'approval')
    assert card['summary'] == card['about']['title'] == 'Change how Bob looks?'
    assert card['about']['facts'] == [{'label': 'Changes', 'value': 'colours, custom styles'}]
    assert card['about']['says'] == details['note']
    assert 'private' not in json.dumps(card['about'])
    assert card['data']['details'] == {'Changes': 'colours, custom styles', 'Custom styles': 'private styles',
                                       'Accent': 'private colour'}


async def test_native_mode_decision_keeps_strict_desktop_fields(phone_pc):
    h = phone_pc
    assert (await poll(h))['mode_sync']['about'] == {}
    await command(h, f"/pc auto {FIXTURE['folder']}")
    sync = (await poll(h))['mode_sync']
    [decision] = sync['decisions']
    assert set(decision) == {'id', 'task_id', 'agent', 'principal', 'conversation_id', 'mode', 'folder',
                             'native_session', 'native_revision', 'created_at', 'expires_at', 'confirmed_at', 'origin'}
    assert set(sync['about']) == {decision['id']}
    assert sync['about'][decision['id']]['title'] == 'Switch PC access to Auto?'


async def test_postgres_builder_batch_and_single_read_agree(builder):
    h = builder
    await mode(h, 'suggest')
    await h.service.tool(h.auth, h.conversation, 'fs_write', {'path': 'index.html', 'content': 'Hello'})
    view = await h.service.command(h.auth, 'builder.mode.get', {'conversation_id': h.conversation})
    card = view['approvals'][0]
    item = await h.service.command(h.auth, 'builder.approval.get', {'approval_id': card['approval_id']})
    batch = await h.service.command(h.auth, 'builder.approvals.get', {
        'conversation_id': h.conversation, 'ids': [card['approval_id']]})
    assert card['about'] == item['about'] == batch['records'][0]['about'] == view['approval_records'][0]['about']
    assert card['about']['title'] == 'Write a file?'
    assert 'says' not in card['about']


def test_gate_in_run_event_matches_gate_in_waiting_without_mutating_wait():
    wait = dict(kind='gate', wait_id='g', state='open', prompt='Continue?')
    event = channels._attach_about(dict(kind='run', seq='1', data={'status':'needs_you', 'needs_you':[wait]}))
    standalone = channels._attach_about(dict(kind='gate', data={**wait, 'run_id':'r', 'revision':2}))
    assert event['gate_about']['g'] == standalone['about']
    assert 'about' not in wait
