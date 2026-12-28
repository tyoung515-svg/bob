import io
import json
from urllib.error import HTTPError

import pytest

from test_catalog_degrade import make
from test_conversation_preferences_broker import broker_module, load_broker


BASE = 'http://127.0.0.1:1'
CID = '11111111-1111-1111-1111-111111111111'
LIST = 'commands.list'
RUN = 'commands.run'
CATALOG = [{
    'name': 'effort', 'aliases': ['reasoning'], 'usage': '/effort [level]',
    'description': 'choose effort', 'group': 'Chatting', 'takes_argument': 'optional', 'runs_on': 'service',
}]
ANSWER = {'handled': True, 'reply': 'Effort is high.', 'choices': [], 'action': None}


@pytest.fixture
def bridge(broker_module, monkeypatch):
    broker = make(broker_module, {})
    broker.identity.update(token_type='portal', faces=['assistant'])
    broker.transport = broker_module.LiveTransport(BASE, 'scoped-fixture-token')
    calls = []

    class Gateway:
        failure = None

        def open(self, request, **kwargs):
            assert request.get_header('Authorization') == 'Bearer scoped-fixture-token'
            calls.append((request.get_method(), request.full_url, json.loads(request.data) if request.data else None))
            if request.full_url.startswith(BASE + '/capabilities?'):
                return io.BytesIO(b'{"operations": {}}')
            if self.failure is not None:
                status, body = self.failure
                raise HTTPError(request.full_url, status, 'Refused', {}, io.BytesIO(body))
            return io.BytesIO(json.dumps(CATALOG if request.get_method() == 'GET' else ANSWER).encode())

    gateway = Gateway()
    monkeypatch.setattr(broker_module.urllib.request, 'build_opener', lambda *args: gateway)

    def call(op, **args):
        return broker.handle({'id': 1, 'op': op, 'args': args}).value

    return broker, gateway, calls, call


def test_commands_discovery_and_exact_list_request(bridge):
    _, _, calls, call = bridge
    hello = call('hello')
    assert hello['identity']['faces'] == ['assistant']
    for operation in (LIST, RUN):
        assert hello['operations'][operation] == {
            'version': 1, 'contract_versions': [1], 'implemented': True, 'available': True,
        }
    assert call(LIST) == CATALOG
    assert call(LIST, surface='phone') == CATALOG
    assert calls[1:] == [('GET', BASE + '/commands?surface=app', None)] * 2


def test_commands_run_request_preserves_text_and_fixes_surface(bridge):
    _, _, calls, call = bridge
    text = '/title ' + '\u00e9' * 3993
    assert len(text) == 4000
    assert call(RUN, text=text, conversation_id=CID, surface='phone') == ANSWER
    assert call(RUN, text='/help') == ANSWER
    assert call(RUN, text='/help', conversation_id=None, surface={'anything': True}) == ANSWER
    assert calls == [
        ('POST', BASE + '/commands/run', {'text': text, 'conversation_id': CID, 'surface': 'app'}),
        ('POST', BASE + '/commands/run', {'text': '/help', 'conversation_id': None, 'surface': 'app'}),
        ('POST', BASE + '/commands/run', {'text': '/help', 'conversation_id': None, 'surface': 'app'}),
    ]


def test_commands_reject_invalid_arguments_without_dispatch(bridge, broker_module):
    _, _, calls, call = bridge
    invalid = [
        {}, {'text': None}, {'text': 10}, {'text': ''}, {'text': ' /help'}, {'text': '/'+ 'x' * 4000},
        {'text': '/bad\ud800'}, {'text': '/help', 'conversation_id': 1},
        {'text': '/help', 'conversation_id': '../other'}, {'text': '/help', 'face_id': 'builder'},
    ]
    for args in invalid:
        with pytest.raises(broker_module.BrokerError, match='invalid_args'):
            call(RUN, **args)
    with pytest.raises(broker_module.BrokerError, match='invalid_args'):
        call(LIST, limit=1)
    assert not calls


@pytest.mark.parametrize('operation,body,code', [
    (RUN, b'{"error":{"code":"conversation_not_found"}}', 'conversation_not_found'),
    (RUN, b'404: Not Found', 'operation_unavailable'),
    (LIST, b'{}', 'operation_unavailable'),
])
def test_commands_404_mapping_does_not_retry(bridge, broker_module, operation, body, code):
    _, gateway, calls, call = bridge
    gateway.failure = (404, body)
    with pytest.raises(broker_module.BrokerError, match=code):
        call(operation, **({'text': '/effort', 'conversation_id': CID} if operation == RUN else {}))
    assert len(calls) == 1


def test_agent_credential_cannot_use_portal_command_routes(bridge, broker_module):
    broker, _, calls, call = bridge
    broker.identity['token_type'] = 'agent'
    operations = call('hello')['operations']
    assert not operations[LIST]['available']
    assert not operations[RUN]['available']
    with pytest.raises(broker_module.BrokerError, match='operation_unavailable'):
        call(LIST)
    with pytest.raises(broker_module.BrokerError, match='operation_unavailable'):
        call(RUN, text='/title Other title', conversation_id=CID)
    assert len(calls) == 1
