"""Process-local progress of chat turns, read by handoff_status.

The tool-loop trail (``tool_activity`` frames) is streamed to the client and
never stored, so the server only knows step counts for turns this core process
ran since it started. Nothing here is durable or authoritative: callers must
check conversation ownership before reading a snapshot, and must say that the
counts are process-local.
"""
from __future__ import annotations

import time
from collections import OrderedDict

LIMIT = 256
_TURNS: "OrderedDict[str, dict]" = OrderedDict()


def _key(conversation_id) -> str:
    return str(conversation_id or '').split(':', 1)[0]


def begin(conversation_id, owner, face_id, request_id=None) -> None:
    key = _key(conversation_id)
    if not key or not owner:
        return
    now = time.time()
    _TURNS[key] = {'owner': str(owner), 'face_id': face_id, 'request_id': request_id,
                   'started_at': now, 'last_activity_at': now, 'ended_at': None,
                   'steps': 0, 'failed': 0, 'current_tool': None, 'ended': None}
    _TURNS.move_to_end(key)
    while len(_TURNS) > LIMIT:
        _TURNS.popitem(last=False)


def observe(conversation_id, frame) -> None:
    row = _TURNS.get(_key(conversation_id))
    if row is None or not isinstance(frame, dict):
        return
    row['last_activity_at'] = time.time()
    if frame.get('type') != 'tool_activity' or frame.get('tool') == 'model_wait':
        return
    if frame.get('phase') == 'start':
        row['steps'] += 1
        row['current_tool'] = str(frame.get('tool') or '')[:80] or None
    elif frame.get('phase') == 'result':
        if frame.get('ok') is False:
            row['failed'] += 1
        row['current_tool'] = None


def end(conversation_id, outcome) -> None:
    row = _TURNS.get(_key(conversation_id))
    if row is None or row['ended_at'] is not None:
        return
    row.update(ended_at=time.time(), ended=str(outcome), current_tool=None)


def snapshot(conversation_id, owner) -> dict | None:
    """The last turn this process saw for an owned conversation, or None."""
    row = _TURNS.get(_key(conversation_id))
    if row is None or row['owner'] != str(owner):
        return None
    return dict(row)


def reset() -> None:
    _TURNS.clear()
