"""PC Part 1 against the real broker, with local REST and socket doubles."""
import io
import json
from pathlib import Path
from types import SimpleNamespace
from urllib.error import HTTPError
from urllib.parse import parse_qsl, urlsplit

import pytest

from test_catalog_degrade import make
from test_conversation_preferences_broker import broker_module, load_broker  # noqa: F401
from test_conversation_wakes_broker import call

EXAMPLES = json.loads((Path(__file__).resolve().parents[1] / 'work-shared/examples.json').read_text())
FRAMES = [f['frame'] for f in EXAMPLES['frames'] if f['from'] == 'bob']
SNAPSHOT, OTHER = [f for f in FRAMES if f['type'] == 'reply_so_far']
CID, RID = SNAPSHOT['conversation_id'], SNAPSHOT['request_id']
QUEUED = next(f for f in FRAMES if f['type'] == 'queued')
ROUTES = [r for r in EXAMPLES['routes'] if r['op'] in {
    'queue.list', 'queue.change', 'queue.remove', 'conversations.list', 'conversations.get',
    'conversations.seen', 'conversations.create', 'conversations.preferences.get', 'conversations.preferences.update',
}]


@pytest.mark.parametrize('route', ROUTES, ids=lambda r: r['op'])
def test_chat_routes(broker_module, route):
    calls = []

    def rest(method, path, params=None, body=None, **kwargs):
        query = {k: str(v) for k, v in (params or {}).items() if v is not None}
        calls.append((method, path, query, body))
        return route['answer']

    broker = broker_module.Broker(SimpleNamespace(rest=rest), {'sub': 'sam'}, None)
    url = urlsplit(route['path'])
    query = dict(parse_qsl(url.query))
    args = {k: int(v) if k in ('limit', 'offset', 'full', 'unread') else v for k, v in query.items()}
    parts = url.path.split('/')
    if len(parts) > 2:
        args['id'] = parts[2]
    if len(parts) > 4:
        args['request_id'] = parts[4]
    if route['op'] == 'conversations.preferences.update':
        args['patch'] = route['body']
    else:
        args.update(route['body'] or {})
    answer = call(broker, route['op'], **args)
    assert calls == [(route['method'], url.path, query, route['body'])]
    # Plain get and create share the original broker envelope. The full
    # chat operation returns the server's stamped view directly.
    if route['op'] == 'conversations.create' or (route['op'] == 'conversations.get' and not args.get('full')):
        answer = answer['conversation']
    assert {key: answer[key] for key in route['answer']} == route['answer']


@pytest.mark.parametrize('route', [r for r in EXAMPLES['errors'] if r['path'].startswith('/conversations/')])
def test_chat_error_details(broker_module, route):
    error = HTTPError('http://127.0.0.1:1' + route['path'], route['status'], 'Error', {},
                      io.BytesIO(json.dumps(route['answer']).encode()))
    result = broker_module._http_error(error)
    assert result.code == route['answer']['error']['code']
    assert result.detail == route['answer']['error']['detail']


def test_stamps_project_read_and_saved_steps(broker_module):
    history = next(r['answer'] for r in EXAMPLES['routes'] if r['op'] == 'messages.page')
    calls = []
    unchanged = {'stamp': 's', 'unchanged': True}

    def rest(method, path, params=None, **kwargs):
        assert method == 'GET'
        calls.append((path, params))
        if path.endswith('/messages'):
            return history
        if params and params.get('known') == 's':
            return unchanged
        return {'id': path.split('/')[-1], 'user_id': 'sam'}

    broker = broker_module.Broker(SimpleNamespace(rest=rest), {'sub': 'sam'}, None)
    assert call(broker, 'projects.get', id='p') == {'id': 'p', 'user_id': 'sam'}
    assert call(broker, 'conversations.get', id=CID, full=1, known='s') == unchanged
    assert call(broker, 'queue.list', id=CID, limit=20, offset=0, known='s') == unchanged
    messages = call(broker, 'messages.page', id=CID, limit=50)
    assert messages['items'][0]['metadata'] == history['items'][0]['metadata']
    assert calls == [
        ('/projects/p', None), ('/conversations/' + CID, {'full': 1, 'known': 's'}),
        ('/conversations/' + CID + '/queued', {'limit': 20, 'offset': 0, 'known': 's'}),
        ('/conversations/' + CID, None), ('/conversations/' + CID + '/messages', {'limit': 50, 'before': None}),
    ]


class Socket:
    def __init__(self, frames=()):
        self.frames = iter(frames)
        self.sent = []
        self.closed = False

    def send_json(self, frame):
        self.sent.append(frame)

    def recv(self):
        return 'text', json.dumps(next(self.frames)).encode(), None

    def close(self):
        self.closed = True


@pytest.fixture
def live(broker_module, monkeypatch):
    broker = make(broker_module, {
        '/capabilities': {'capabilities': {'offers': ['queue.list'], 'conversation_wakes': True}},
        '/conversations/' + CID: {'user_id': 'dad'},
    })
    events = []
    broker.sink = SimpleNamespace(event=lambda name, frame: events.append((name, frame)))
    broker.identity['token_type'] = 'portal'
    monkeypatch.setattr(broker_module, '_thread_spawn', lambda run: None)
    call(broker, 'hello')
    yield broker, events
    broker.shutdown()


def test_one_listener_multiple_chats_and_all_events(live, broker_module):
    broker, events = live
    listener = broker._wake_listener
    listener.ws = socket = Socket()
    chats = [CID, OTHER['conversation_id']]
    for group in [chats, chats[:1], [], chats]:
        assert call(broker, 'chat.follow', chats=group) == {'chats': group}
        assert socket.sent[-1] == {'type': 'follow', 'chats': group}
    with pytest.raises(broker_module.BrokerError):
        call(broker, 'chat.follow', chats=['c'] * 11)
    for frame in FRAMES:
        if frame['type'] == 'queued':  # only on the send socket
            continue
        listener.receive(json.dumps(frame))
        event = frame['type'] if frame['type'] in {
            'following', 'work_changed', 'waiting_changed', 'reply_suggestion',
        } else 'wake_turn'
        assert events.pop() == (event, frame)
    for bad in [dict(SNAPSHOT, owner='another'), dict(SNAPSHOT, request_id=None)]:
        listener.receive(json.dumps(bad))
    assert not events


def test_follow_is_restored_when_socket_connects(live):
    broker, events = live
    listener = broker._wake_listener
    chats = [CID, OTHER['conversation_id']]
    call(broker, 'chat.follow', chats=chats)
    socket = Socket()
    broker.transport.ws_connect = lambda *a, **kw: socket

    def close():
        listener.closed.set()
        return 'close', b'', 1000

    socket.recv = close
    listener.run()
    assert socket.sent == [{'type': 'follow', 'chats': chats}]
    assert events == [('wake_listener', {'connected': True})]


def test_send_retries_the_same_id_once_then_ignores_other_turns(live, broker_module, monkeypatch):
    broker, events = live
    frames = [OTHER, SNAPSHOT, *[f for f in FRAMES if f.get('request_id') == RID and
                               f['type'] in ('chunk', 'tool_activity', 'error') and f.get('seq') and not f.get('final')],
              next(f for f in FRAMES if f['type'] == 'message_complete')]
    socket = Socket(frames)
    broker.transport.ws_connect = lambda *a, **kw: socket
    timers = []

    class Timer:
        def __init__(self, seconds, retry):
            timers.append(seconds)
            self.retry = retry

        def start(self):
            self.retry()  # no acknowledgement yet

        def cancel(self):
            self.retry()  # taken, must not send again

    monkeypatch.setattr(broker_module.threading, 'Timer', Timer)
    args = dict(conversation_id=CID, request_id=RID, content='Hello', when_busy='replace')
    assert call(broker, 'chat.send', **args) == {'request_id': RID, 'accepted': True}
    assert timers == [10]
    message = dict(type='message', **args)
    assert socket.sent == [{'type': 'follow', 'chats': [CID]}, message, message]
    assert events[1:] == [('wake_turn', frame) for frame in frames[1:]]
    assert socket.closed


def test_queued_acknowledgement_and_targeted_stop(live):
    broker, events = live
    socket = Socket([QUEUED])
    broker.transport.ws_connect = lambda *a, **kw: socket
    call(broker, 'chat.send', conversation_id=CID, request_id=QUEUED['request_id'], content='Hi', when_busy='queue')
    assert events[-1] == ('queued', QUEUED)
    assert socket.sent[-1]['when_busy'] == 'queue'
    assert socket.closed
    # Stop uses a separate non-following socket. Its acknowledgement has no ids.
    socket = Socket([{'type': 'error', 'code': 'no_active_generation'}])
    assert call(broker, 'chat.stop', conversation_id=CID, request_id=RID) == {
        'stopped': False, 'code': 'no_active_generation'}
    assert socket.sent == [{'type': 'stop_generation', 'conversation_id': CID, 'request_id': RID}]


def test_old_gateway_never_receives_follow_or_when_busy(broker_module):
    broker = make(broker_module, {'/capabilities': {}, '/conversations/' + CID: {'user_id': 'dad'}})
    socket = Socket([{'type': 'message_complete', 'message_id': 'm'}])
    broker.transport.ws_connect = lambda *a, **kw: socket
    assert not call(broker, 'hello')['offers']
    call(broker, 'chat.send', conversation_id=CID, request_id=RID, content='Hi', when_busy='queue')
    assert socket.sent == [{'type': 'message', 'conversation_id': CID, 'request_id': RID, 'content': 'Hi'}]


def test_live_deadline_does_not_stop_the_server_reply(live, broker_module):
    broker, events = live
    socket = Socket()
    broker.stream_seconds = -1
    broker.transport.ws_connect = lambda *a, **kw: socket
    call(broker, 'chat.send', conversation_id=CID, request_id=RID, content='Hi', when_busy='queue')
    assert events[-1][0] == 'stopped' and events[-1][1]['code'] == 'stream_deadline'
    assert [frame['type'] for frame in socket.sent] == ['follow', 'message']
