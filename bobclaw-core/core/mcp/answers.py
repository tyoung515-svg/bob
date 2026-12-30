"""What an outside agent gets back: one shape, never too long, and errors that name the next step.

Every answer is one JSON object. `items` or `text` holds the content, `more` is the cursor of the
next page or null when this was everything, `next` is the call that makes sense now.
"""
import json
import re

MAX_CHARS = 24_000
ROOM = 700  # for `more`, `next` and the brackets
AGAIN = 'Repeat: yes, the same call.'
NEVER = 'Repeat: no, the same call fails again.'


class Refused(Exception):
    """Told to the agent as an error of the tool: what is wrong, what to do now, whether to repeat."""
    def __init__(self, what, next, repeat=NEVER, *, code='', status=0):
        super().__init__(f'{what} Next: {next} {repeat}')
        self.code, self.status = code, status


def dump(value):
    return json.dumps(value, ensure_ascii=False, separators=(',', ':'))


def drop_empty(row):
    return {k: v for k, v in row.items() if v not in (None, '', [], {})}


def fit(value, size):
    """The value, with its texts and at last its lists cut until it takes no more than `size` characters."""
    for limit in (4000, 1000, 200, 40):
        if len(dump(value)) <= size:
            return value
        value = clip(value, limit)
    return value if len(dump(value)) <= size else {'cut': dump(value)[:size // 3]}


def answer(body, *, more=None, next=None):
    return dump({**fit(body, MAX_CHARS - 300 - len(next or '')), 'more': more, **({'next': next} if next else {})})


def clip(value, limit):
    """The same value with long texts cut, and the cut said."""
    if isinstance(value, str):
        return value if len(value) <= limit else value[:limit] + f' [cut, {len(value) - limit} more characters]'
    if isinstance(value, dict):
        return {k: clip(v, limit) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [clip(v, limit) for v in value]
    return value


def items(rows, *, cursor, after=None, head=None, next=None):
    """As many whole rows as fit. `cursor(n)` is the place after the first n rows, `after` the source's own next page."""
    head = fit(head or {}, MAX_CHARS // 3)
    room, kept = MAX_CHARS - ROOM - len(dump(head)) - len(next or ''), []
    for row in rows:
        row = fit(row, MAX_CHARS // 2)
        room -= len(dump(row)) + 1
        if room < 0 and kept:
            break  # it opens the next page
        kept.append(row)
    cut = len(kept) < len(rows)
    return answer({**head, 'items': kept}, more=cursor(len(kept)) if cut else after, next=next)


def place(cursor, name='cursor'):
    """A cursor of ours is a number written as text."""
    if cursor in ('', None):
        return 0
    if not re.fullmatch(r'\d{1,9}', str(cursor)):
        raise Refused(f'{name} {str(cursor)[:40]!r} is not from this tool.', 'use the value of `more` as it was, or leave it out to begin again.')
    return int(cursor)


def listed(rows, cursor='', **more):
    """A list that is here as a whole, page by page."""
    start = place(cursor)
    return items(rows[start:], cursor=lambda n: str(start + n), **more)


def piece(content, start=0, *, after=None, head=None, next=None):
    """A part of a text that begins at character `start`; `after` is where the source itself goes on."""
    head = fit(head or {}, MAX_CHARS // 3)
    size = MAX_CHARS - ROOM - len(dump(head)) - len(next or '')
    kept = content[:size]
    while len(dump(kept)) > size:
        kept = kept[:max(1, int(len(kept) * size / len(dump(kept))) - 1)]
    cut = len(kept) < len(content)
    return answer({**head, 'text': kept}, more=str(start + len(kept)) if cut else str(after) if after is not None else None, next=next)


def text(value, cursor='', **more):
    """A long text page by page; the cursor counts characters."""
    start = place(cursor)
    if start and start >= len(value):
        raise Refused('There is no page after the end of this text.', 'leave the cursor out to begin again.')
    return piece(value[start:], start, **more)


# ---- errors of the gateway

CODES = {
    'agent_services_catalog_unavailable': ('Bob is starting or restarting.', 'wait 15 seconds.', AGAIN),
    'budget_limit': ('That is more than the owner allows.', 'use a smaller budget, or ask the owner.'),
    'conversation_not_found': ('There is no such conversation for you.', 'leave conversation_id out to begin a new one.'),
    'definition_choice_required': ('Give either definition_ref or definition, not both.', "bob_map(area='workflows') lists them."),
    'execution_core_unavailable': ('Bob is starting or restarting.', 'wait 15 seconds.', AGAIN),
    'execution_storage_unavailable': ('Bob is starting or restarting.', 'wait 15 seconds.', AGAIN),
    'git_observation_incomplete': ('git did not finish in time.', 'try once more.', AGAIN),
    'idempotency_conflict': ('This request_key was already used for something else.', 'use a new request_key.'),
    'inspection_unavailable': ('Bob is busy or restarting.', 'wait 15 seconds.', AGAIN),
    'invalid_cursor': ('This cursor does not fit any more.', 'leave the cursor out to begin again.'),
    'local_backend_unavailable': ('The local model is not running.', 'leave worker out. The owner starts the local model by hand.'),
    'project_not_found': ('There is no such project for you.', 'projects_list() shows yours.'),
    'rate_limited': ('Too many calls at once.', 'wait a moment.', AGAIN),
    'researcher_face_not_authorized': ('Your access does not cover runs and teams.', 'ask the owner for it, or use chat_with_face.'),
    'revision_conflict': ('It was changed in the meantime.', 'read it again and use the newest revision.'),
    'run_busy': ('This run still works and takes no message now.', 'run_read(id=..., wait=45), then send it.', 'Repeat: yes, after it ended.'),
    'service_busy': ('Two of these team runs are already under way.', "run_list(state='running') shows them.", 'Repeat: yes, when one has ended.'),
    'source_not_found': ('There is no such note for you.', 'search again and use the id exactly as it came.'),
    'team_blocked': ('This team cannot run now.', "bob_map(area='teams') says why; another team may work."),
    'workspace_unavailable': ('This project has no files on the server.', 'project_read(project_id=...) shows its text.'),
}
STATUS = {
    400: ('Bob refused the arguments.', 'check them against the description of the tool.'),
    401: ('Bob does not accept this sign-in any more.', 'the owner has to renew the access on the server.'),
    403: ('Your access does not allow this.', 'bob_map() shows what you may do; only the owner can change it.'),
    404: ('There is no such thing for you: the id is wrong, or it is not yours.', 'list it first and use the id exactly as it came.'),
    409: ('That is not possible in the present state.', 'look at the state first.'),
    413: ('That is too long.', 'send less at once.'),
    422: ('Bob refused the arguments.', 'check them against the description of the tool.'),
    429: ('Too many calls at once.', 'wait a moment.', AGAIN),
    503: ('Bob is starting, busy or partly off.', 'wait 15 seconds. If it stays so, tell the owner.', AGAIN),
}


def refusal(status, body, *, next=None):
    """A gateway's no in plain words. Its own code stays in brackets, for the owner's records."""
    code, detail = '', None
    try:
        value = json.loads(body)
        problem = value.get('error', value) if isinstance(value, dict) else value
        if isinstance(problem, dict):
            code, detail = str(problem.get('code') or ''), problem.get('detail')
        else:
            code, detail = str(value.get('code') or ''), None if value.get('code') else problem
        if value.get('retry_after_seconds'):
            detail = f'Wait {value["retry_after_seconds"]} seconds.'
    except (ValueError, AttributeError):
        code = body.strip() if re.fullmatch(r'[a-z_]{3,60}', body.strip()) else ''
        detail = None if code else body.strip()
    row = CODES.get(code) or STATUS.get(status) or ('Bob had a fault of its own.', 'try once more, then tell the owner.', AGAIN)
    what, then, repeat = (*row, NEVER)[:3]
    if detail and detail != code:
        what += ' ' + (detail if isinstance(detail, str) else dump(detail))[:600]
    return Refused(f'{what} [{code or status}]', next if next and repeat == NEVER else then, repeat, code=code, status=status)


def offline(exc):
    return Refused('Bob did not answer in time.' if isinstance(exc, TimeoutError) else 'Bob cannot be reached.',
                   'wait 15 seconds. If it stays so, tell the owner.', 'Repeat: yes, the same call with the same request_key.')
