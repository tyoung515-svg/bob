import io
import json
import sys
from types import ModuleType
from urllib.error import HTTPError

import pytest

from test_catalog_degrade import broker_module as load_broker, make


GET = 'conversations.preferences.get'
UPDATE = 'conversations.preferences.update'
CID = '11111111-1111-1111-1111-111111111111'
BASE = 'http://127.0.0.1:1'
URL = f'{BASE}/conversations/{CID}/preferences'
PREFERENCES = {
    'face_id': 'assistant',
    'effective': {'backend': 'claude_code', 'model': 'opus', 'source': 'conversation',
                  'label': 'Claude / opus', 'reason': None},
    'choices': [],
    'effort': {'choices': ['low', 'medium', 'high', 'xhigh'], 'value': 'high'},
}


@pytest.fixture
def broker_module(request, monkeypatch):
    # These HTTP operations never use the legacy POSIX ledger. On Windows an
    # import-only stand-in leaves any accidental file-lock call unsupported.
    with monkeypatch.context() as imports:
        if sys.platform == 'win32':
            imports.setitem(sys.modules, 'fcntl', ModuleType('fcntl'))
        return request.getfixturevalue('load_broker')


@pytest.fixture
def bridge(broker_module, monkeypatch):
    broker = make(broker_module, {})
    broker.identity['token_type'] = 'portal'
    broker.transport = broker_module.LiveTransport(BASE, 'fixture-token')
    calls = []

    class Gateway:
        failure = None

        def open(self, request, **kwargs):
            calls.append((request.get_method(), request.full_url,
                          json.loads(request.data) if request.data else None))
            assert request.get_header('Authorization') == 'Bearer fixture-token'
            if self.failure:
                status, code, detail = self.failure
                payload = json.dumps({'error': {'code': code, 'detail': detail}}).encode()
                raise HTTPError(request.full_url, status, 'Refused', {}, io.BytesIO(payload))
            if request.full_url.startswith(BASE + '/capabilities?'):
                return io.BytesIO(b'{"operations": {}}')
            return io.BytesIO(json.dumps(PREFERENCES).encode())

    gateway = Gateway()
    monkeypatch.setattr(broker_module.urllib.request, 'build_opener', lambda *args: gateway)

    def call(op, **args):
        return broker.handle({'id': 1, 'op': op, 'args': args}).value

    return broker, gateway, calls, call


def test_preferences_capabilities_and_read(bridge):
    _, _, calls, call = bridge
    operations = call('hello')['operations']
    for op in (GET, UPDATE):
        assert operations[op] == {'version': 1, 'contract_versions': [1], 'implemented': True, 'available': True}
    assert call(GET, id=CID) == PREFERENCES
    assert call(GET, id=CID, face_id='assistant') == PREFERENCES
    assert calls[1:] == [('GET', URL, None), ('GET', URL + '?face_id=assistant', None)]


@pytest.mark.parametrize('patch', [{'effort': 'high'}, {'effort': None},
                                   {'model': {'backend': 'claude_code', 'model': 'opus'}}, {'model': None}])
def test_preferences_patch_forwards_one_field(bridge, patch):
    _, _, calls, call = bridge
    assert call(UPDATE, id=CID, face_id='assistant', patch=patch) == PREFERENCES
    assert calls == [('PATCH', URL + '?face_id=assistant', patch)]


@pytest.mark.parametrize('status,code', [(409, 'preferences_changed'), (400, 'invalid_effort'),
                                        (400, 'invalid_pin'), (400, 'invalid_preferences')])
def test_preferences_preserves_gateway_error(bridge, broker_module, status, code):
    _, gateway, calls, call = bridge
    gateway.failure = status, code, 'The setting could not be saved.'
    with pytest.raises(broker_module.BrokerError) as caught:
        call(UPDATE, id=CID, patch={'effort': 'high'})
    assert (caught.value.code, caught.value.detail) == (code, 'The setting could not be saved.')
    assert calls == [('PATCH', URL, {'effort': 'high'})]


def test_preferences_rejects_unknown_fields_and_disallowed_face(bridge, broker_module):
    broker, _, calls, call = bridge
    broker.identity['faces'] = ['assistant']
    for args in ({}, {'patch': {}}, {'patch': {'effort': None, 'model': None}}, {'patch': {'extra': True}}):
        with pytest.raises(broker_module.BrokerError, match='invalid_args'):
            call(UPDATE, id=CID, **args)
    with pytest.raises(broker_module.BrokerError, match='invalid_args'):
        call(GET, id=CID, model='opus')
    with pytest.raises(broker_module.BrokerError, match='face_forbidden'):
        call(GET, id=CID, face_id='builder')
    assert calls == []


def test_preferences_error_mapping_does_not_change_other_routes(bridge, broker_module):
    _, gateway, _, call = bridge
    gateway.failure = 409, 'preferences_changed', 'The setting could not be saved.'
    with pytest.raises(broker_module.BrokerError, match='gateway_http_409'):
        call('conversations.rename', id=CID, title='New title')
