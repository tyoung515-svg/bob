"""PC shared work with the shipping broker and a local REST double."""
import io
import json
from pathlib import Path
from types import SimpleNamespace
from urllib.error import HTTPError
from urllib.parse import parse_qsl, urlsplit

import pytest

from test_conversation_preferences_broker import broker_module, load_broker  # noqa: F401
from test_conversation_wakes_broker import call

EXAMPLES = json.loads((Path(__file__).resolve().parents[1] / 'work-shared/examples.json').read_text())
ROUTES = [r for r in EXAMPLES['routes'] if (r['op'] or '').split('.')[0] in {
    'tasks', 'projects', 'work', 'today', 'decided', 'library', 'calendar', 'files', 'builder',
}]
ERRORS = [r for r in EXAMPLES['errors'] if not r['path'].startswith('/conversations/')]


@pytest.mark.parametrize('route', ROUTES, ids=lambda r: r['op'])
def test_work_routes(broker_module, route):
    calls = []
    op = route['op']

    def rest(method, path, params=None, body=None, **kwargs):
        if path == '/capabilities':
            return {'operations': {op: {'contract_versions': [2]}}}
        calls.append((method, path, {k: str(v) for k, v in (params or {}).items()}, body))
        return route['answer']

    broker = broker_module.Broker(SimpleNamespace(rest=rest), {'sub': 'sam', 'token_type': 'portal'}, None)
    broker.offers = ['projects.board']
    url = urlsplit(route['path'])
    query = dict(parse_qsl(url.query))
    args = {k: int(v) if k in ('limit', 'offset', 'full') else v for k, v in query.items()}
    if url.path.startswith(('/tasks/', '/projects/', '/calendar/', '/library/')):
        args['id'] = url.path.split('/')[2]
    args.update(route['body'] or {})
    answer = call(broker, op, **args)
    assert calls == [(route['method'], url.path, query, {} if op == 'projects.restore' else route['body'])]
    if op in ('projects.create', 'projects.update', 'projects.restore'):
        answer = answer['project']
    if op == 'projects.delete':
        assert answer == {'deleted': True, 'change_id': route['answer']['change_id']}
    else:
        assert {k: answer[k] for k in route['answer']} == route['answer']


@pytest.mark.parametrize('route', ERRORS)
def test_work_errors(broker_module, route):
    body = route['answer']
    expected = {**body['error'], **{k: v for k, v in body.items() if k != 'error'}}
    response = HTTPError('http://127.0.0.1:1' + route['path'], route['status'], 'Error', {},
                         io.BytesIO(json.dumps(body).encode()))
    assert broker_module._error_frame(1, broker_module._http_error(response))['error'] == expected


def test_long_conflict_and_owner_only(broker_module):
    data = {**ERRORS[0]['answer'], 'item': {'id': 'item', 'notes': 'x' * 10000}}
    response = HTTPError('http://127.0.0.1:1/tasks/item', 409, 'Conflict', {}, io.BytesIO(json.dumps(data).encode()))
    assert broker_module._error_frame(1, broker_module._http_error(response))['error']['item'] == data['item']
    broker = broker_module.Broker(None, {'sub': 'sam', 'token_type': 'agent'}, None)
    for op in broker_module.SHARED_OPERATIONS:
        with pytest.raises(broker_module.BrokerError) as exc:
            call(broker, op)
        assert exc.value.code == 'owner_required'


@pytest.mark.parametrize("code", ["gateway_http_500", "gateway_http_502", "gateway_http_503",
                                  "transport_unavailable", "gateway_http_401", "gateway_http_403", "gateway_http_404"])
def test_hello_capabilities_failure(broker_module, code):
    def rest(method, path, **kwargs):
        assert path == "/capabilities"
        raise broker_module.BrokerError(code)

    broker = broker_module.Broker(SimpleNamespace(rest=rest), {"sub": "sam", "token_type": "portal"}, None)
    if code.startswith("gateway_http_4"):
        assert broker.op_hello({}).get("offers", []) == []
    else:
        with pytest.raises(broker_module.BrokerError) as caught:
            broker.op_hello({})
        assert caught.value.code == "transport_unavailable"
