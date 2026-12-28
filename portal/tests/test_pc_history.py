"""Standalone portal broker with only local, in-memory gateway responses."""
from types import SimpleNamespace

import pytest

from test_conversation_preferences_broker import broker_module, load_broker  # noqa: F401
from test_conversation_wakes_broker import call


def test_pages_are_contiguous_and_make_progress(broker_module):
    lengths = [5, 850000, 5, 850000, 5, 850000, 5, 850000,
               broker_module.MAX_PAGE_TEXT_BYTES + 1, 1]
    rows = [dict(id=str(i), role='user', content='x' * length)
            for i, length in enumerate(lengths)]

    def rest(method, path, params=None, **kwargs):
        if path == '/conversations/c':
            return dict(user_id='sam')
        assert method == 'GET' and path == '/conversations/c/messages'
        start = int(params['before']) + 1 if params['before'] else 0
        return dict(items=rows[start:], has_more=False)

    broker = broker_module.Broker(SimpleNamespace(rest=rest), {'sub': 'sam'}, None)
    seen = []
    while True:
        page = call(broker, 'messages.page', id='c', **({'before': seen[-1]} if seen else {}))
        assert page['items']
        for item in page['items']:
            assert item['id'] == str(len(seen))
            assert item['content'] == rows[len(seen)]['content']
            if len(item['content']) > broker_module.MAX_PAGE_TEXT_BYTES:
                assert len(page['items']) == 1
            seen.append(item['id'])
        if not page['has_more']:
            break
    assert len(seen) == len(rows)


def test_gate_without_core(broker_module):
    files = ['one', 'two', 'three', 'four', 'five', 'six']
    gate = dict(kind='gate', prompt='Is the folder tidy?',
                file_changes={k: files for k in ('added', 'deleted', 'changed')})
    broker_module._desktop_descriptions('workflows.run', {'run': {'needs_you': [gate]}})
    assert gate['about']['title'] == gate['prompt']
    assert gate['about']['facts'] == [
        {'label': label, 'value': ', '.join(files[:5]) + ' and 1 more'}
        for label in ('Changed', 'Added', 'Deleted')]


def test_gate_server_text_and_mixed_case_without_core(broker_module):
    assert broker_module._describe_request.__module__ == broker_module.__name__
    gate = dict(kind='gate', prompt='Keep these?', file_changes={
        'Changed': 'one, two, three, four, five and 3 more',
        'ADDED': ['a', 'b', 'c', 'd', 'e', 'f', 'g'],
        'dElEtEd': 'old.txt, other.txt, a, b, c, d',
    })
    broker_module._desktop_descriptions('workflows.run', {'run': {'needs_you': [gate]}})
    assert gate['about']['facts'] == [
        {'label': 'Changed', 'value': 'one, two, three, four, five and 3 more'},
        {'label': 'Added', 'value': 'a, b, c, d, e and 2 more'},
        {'label': 'Deleted', 'value': 'old.txt, other.txt, a, b, c and 1 more'}]


def test_restore_project(broker_module):
    calls = []

    def rest(method, path, body=None, **kwargs):
        calls.append((method, path))
        return {'id': 'garden', 'user_id': 'sam', 'is_archived': False}

    for token in ('agent', 'portal'):
        broker = broker_module.Broker(SimpleNamespace(rest=rest), {'sub': 'sam', 'token_type': token}, None)
        if token == 'agent':
            with pytest.raises(broker_module.BrokerError, match='owner_required'):
                call(broker, 'projects.restore', id='garden')
        else:
            assert call(broker, 'projects.restore', id='garden')['project']['id'] == 'garden'
    assert calls == [('POST', '/projects/garden/restore')]


def test_history_decisions_survive_metadata_trim(broker_module):
    import json
    tags = dict(request_id='r', kind='pre_question', stopped_reason='user',
                failure={'code': 'failed'}, not_answered=True, turn_origin='owner')
    large = dict(tags, steps=['ก' * 3100])
    marker, size = broker_module.metadata_within(large)
    assert marker['truncated'] and all(marker[k] == v for k, v in tags.items())
    assert size == len(json.dumps(marker, ensure_ascii=False, separators=(',', ':')).encode())
    for field in tags:
        marker, size = broker_module.metadata_within({**large, field: 'ก' * 3100})
        assert field not in marker and 'steps' not in marker
        assert size <= broker_module.MAX_MESSAGE_METADATA_BYTES


@pytest.mark.parametrize('offers', [[], ['projects.board']])
def test_archived_list(broker_module, offers):
    def rest(method, path, params=None, **kwargs):
        assert (method, path) == ('GET', '/projects')
        assert params == dict(archived='true', limit=50, offset=1)
        return dict(items=[dict(id='garden', user_id='sam', is_archived=True),
                           dict(id='other', user_id='someone', is_archived=True)])
    broker = broker_module.Broker(SimpleNamespace(rest=rest), {'sub': 'sam'}, None)
    broker.offers = offers
    rows = call(broker, 'projects.list', archived=True, limit=50, offset=1)['items']
    assert len(rows) == 1 and rows[0]['is_archived'] and rows[0]['id'] == 'garden'
