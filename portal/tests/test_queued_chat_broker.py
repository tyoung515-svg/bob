import json
from types import SimpleNamespace

import pytest

from test_catalog_degrade import make
from test_conversation_preferences_broker import CID, broker_module, load_broker  # noqa: F401


QUEUE_MESSAGE = 'Bob is working; your message is queued for the next turn.'


def test_chat_queued_capability(broker_module):
    broker = make(broker_module, {'/capabilities': {'operations': {}}})
    operations = broker.handle({'id': 1, 'op': 'hello'}).value['operations']
    assert operations['chat.queued'] == {
        'version': 1, 'contract_versions': [1], 'implemented': True, 'available': True,
    }


@pytest.fixture
def chat(broker_module, monkeypatch):
    broker = make(broker_module, {'/conversations/' + CID: {
        'user_id': 'dad', 'backend_preference': 'claude_code', 'model_preference': 'opus',
    }})
    now = [0.]
    monkeypatch.setattr(broker_module.time, 'monotonic', lambda: now[0])
    sent, events = [], []
    broker.sink = SimpleNamespace(event=lambda event, data: events.append((event, data)))

    def run(frames):
        steps = iter(frames)

        class Socket:
            read_deadline = None
            closed = False

            def send_json(self, frame):
                sent.append(frame)

            def recv(self):
                delay, frame = next(steps)
                now[0] += delay
                if frame['type'] == 'queued':
                    frame = {
                        'code': 'turn_queued', 'message': QUEUE_MESSAGE,
                        'conversation_id': CID, 'request_id': sent[0]['request_id'], **frame,
                    }
                return 'text', json.dumps(frame).encode('utf-8'), None

            def close(self):
                self.closed = True

        socket = Socket()
        monkeypatch.setattr(broker.transport, 'ws_connect', lambda *args, **kwargs: socket, raising=False)
        result = broker.handle({
            'id': 1, 'op': 'chat.send', 'args': {'conversation_id': CID, 'content': 'My message'},
        }).value
        assert result['accepted']
        assert socket.closed
        assert broker._active_job(CID) is None
        return result['request_id'], sent, events

    return run


def test_queued_frame_is_forwarded_and_stream_resumes(chat):
    request, sent, events = chat([
        (1, {'type': 'queued', 'request_id': 'wrong'}),
        (1, {'type': 'queued', 'conversation_id': 'elsewhere'}),
        (1, {'type': 'queued'}),
        (1, {'type': 'queued'}),  # Duplicate acknowledgement.
        (350, {'type': 'chunk', 'content': 'Reply'}),
        (200, {'type': 'message_complete', 'message_id': 'saved'}),
    ])
    assert sent == [{'type': 'message', 'conversation_id': CID, 'content': 'My message', 'request_id': request}]
    assert [name for name, _ in events] == ['pins', 'queued', 'chunk', 'complete']
    assert events[1][1] == {'code': 'turn_queued', 'message': QUEUE_MESSAGE, 'conversation_id': CID, 'request_id': request}
    assert events[2][1]['content'] == 'Reply'
    assert events[3][1]['message_id'] == 'saved'


def test_queued_scope_refusal_without_gateway_request_tag_is_terminal(chat):
    request, sent, events = chat([
        (1, {'type': 'queued'}),
        (10, {'type': 'error', 'code': 'turn_scope_changed', 'message': 'Conversation or sign-in changed.'}),
    ])
    assert len(sent) == 1
    assert [name for name, _ in events] == ['pins', 'queued', 'error', 'stopped']
    assert events[2][1] == {'code': 'turn_scope_changed', 'message': 'Conversation or sign-in changed.',
                            'conversation_id': CID, 'request_id': request}


def test_expiring_queue_observation_does_not_stop_someone_elses_turn(chat):
    _, sent, events = chat([(1, {'type': 'queued'}), (901, {'type': 'chunk', 'content': 'Late'})])
    assert len(sent) == 1
    assert [name for name, _ in events] == ['pins', 'queued', 'stopped']
    assert events[-1][1]['code'] == 'queue_observation_deadline'
