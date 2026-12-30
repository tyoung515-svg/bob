"""The owner's PC over a server connection: is it there, what does it ask, wake it fast.

The PC app decides and executes everything. What is kept here is the PC's own last
report (in pc_mode_reports.native_state) and a copy in this process, so that a
request can be answered at once when the PC app is closed or access is switched off.
Nothing here grants anything.
"""
import asyncio
import hashlib
import json
import logging
import re
import time
import uuid
from collections import defaultdict
from contextvars import ContextVar
from datetime import datetime, timezone

from .models import ExecutionError
from .store import decoded

log = logging.getLogger(__name__)
VERSION = 1
FRESH_SECONDS = 20        # the PC app is gone when its last check is older than this
MAX_WAIT = 10             # one long check; fits every timeout on the way
REASONS = frozenset({'outside', 'change', 'protected', 'system'})
MODES = {'ask': 'Ask', 'auto': 'Auto', 'yolo': 'Yolo'}
PHONE_REASONS = frozenset({'outside', 'change'})

LIVE = {}                          # (lane, owner) -> {'link', 'at', 'epoch'}
WAITING = {}                       # request -> when the owner wrote the message it belongs to
_met = set()                       # (lane, owner) that reported since this process started
_versions = defaultdict(int)
_waiters = defaultdict(set)


# ---- waking -----------------------------------------------------------------

def version(lane, owner):
    return _versions[lane, owner]


def changed(lane, owner):
    """Something the PC app or a waiting request must see at once."""
    _versions[lane, owner] += 1
    for waiter in _waiters.pop((lane, owner), ()):
        if not waiter.done():
            waiter.set_result(None)


async def pause(lane, owner, seen, seconds):
    """Sleep, but not past the next change. A change since `seen` returns at once."""
    if _versions[lane, owner] != seen:
        return
    waiter = asyncio.get_running_loop().create_future()
    _waiters[lane, owner].add(waiter)
    try:
        await asyncio.wait({waiter}, timeout=max(0, seconds))
    finally:
        _waiters[lane, owner].discard(waiter)


# ---- the PC's report ----------------------------------------------------------

def _text(value, limit):
    return isinstance(value, str) and 0 < len(value) <= limit and not any(ord(c) < 32 for c in value)


# Marks that turn text around or are not seen at all; a file name may hold them.
_HIDDEN = re.compile('[\x00-\x1f\x7f-\x9f\u200b-\u200f\u202a-\u202e\u2060-\u2069\ufeff]')


def _shown(value, limit):
    """A path or note of the PC for the eye. One odd name must not spoil the whole report."""
    if not isinstance(value, str) or not value:
        return None
    return _HIDDEN.sub(lambda c: '\\u{%x}' % ord(c.group()), value)[:limit]


def _note(value):
    """What the PC asks: one line, and for files also the lines "From: ..." and "Names: ..."."""
    lines = value.splitlines()[:10] if isinstance(value, str) else ()
    return '\n'.join(filter(None, (_shown(line, 1000) for line in lines))) or None


def _hex(value, size):
    return isinstance(value, str) and re.fullmatch('[0-9a-f]{%d}' % size, value) is not None


def clean(value):
    """The PC's report with only known, bounded fields, or a refusal of its own."""
    try:
        blob = value['public_blob']
        folders, asks = value.get('folders', []), value.get('asks', {})
        ok = (value.get('v') == VERSION and type(value['on']) is bool
              and _hex(value['pc'], 32) and _hex(value['host_id'], 64)
              and isinstance(blob, str) and len(blob) <= 1200
              and hashlib.sha256(bytes.fromhex(blob)).hexdigest() == value['host_id']
              and _text(value['name'], 80) and value['platform'] in ('linux', 'windows')
              and _text(value['start_folder'], 4096)
              and isinstance(folders, list) and len(folders) <= 50
              and value['mode'] in MODES and value.get('paused_by') in (None, 'phone', 'pc')
              and (value.get('mode_origin') is None or _hex(value['mode_origin'], 32))
              and isinstance(asks, dict) and len(asks) <= 50)
        shown = {key: {'reason': ask['reason'], **{k: _shown(ask.get(k), 4096) for k in ('path', 'folder')}, 'note': _note(ask.get('note'))}
                 for key, ask in (asks.items() if ok else ())
                 if _hex(key, 32) and isinstance(ask, dict) and ask.get('reason') in REASONS}
        holds, phone_folders, can = value.get('holds') or {}, value.get('phone_folders') or [], value.get('can') or []
        ok = ok and isinstance(holds, dict) and isinstance(phone_folders, list) and isinstance(can, list)
    except (KeyError, TypeError, ValueError, AttributeError):
        ok = False
    if not ok:
        raise ExecutionError('pc_link_refused', 422)
    return {k: value.get(k) for k in ('v', 'on', 'pc', 'host_id', 'public_blob', 'name', 'platform',
                                      'start_folder', 'mode', 'paused_by', 'mode_origin')} | {
        'closed': value.get('closed') is True, 'folders': [f for f in folders if _text(f, 4096)], 'asks': shown,
        # Steps this app knows beyond the first ones. An older app names none.
        'can': [word for word in can if _text(word, 40)][:20],
        # Stop: chat ('' is every chat) -> when. Replies that began before it do not go on here.
        'holds': {k: v for k, v in list(holds.items())[:500] if isinstance(k, str) and len(k) <= 64 and type(v) in (int, float)},
        # "Go on": a Stop up to this moment is over. None: an app that keeps no Stop over a restart.
        'released': value['released'] if type(value.get('released')) in (int, float) else None,
        'phone_folders': [i for i in phone_folders[:100] if _hex(i, 32)]}


def stops(link, prior):
    """Stop is kept by both sides: the newer time wins, until "Go on". A restarted app cannot forget it.

    No time is later than now: a PC whose clock was wrong could set a Stop that no message ends."""
    now = time.time()
    holds = {chat: min(at, now) for chat, at in link['holds'].items()}
    if link['released'] is None:
        return holds, None
    old = prior['link'] if prior else {}
    before, released = min(old.get('released') or 0, now), min(link['released'], now)
    # A new "Go on" ends every Stop from before it, whatever its time.
    kept = {} if released > before else {chat: min(at, now) for chat, at in old.get('holds', {}).items()}
    both = {chat: max(holds.get(chat, 0), kept.get(chat, 0)) for chat in {*holds, *kept}}
    everywhere = both.get('', 0)
    return {chat: at for chat, at in both.items() if at > before and (not chat or at > everywhere)}, max(released, before)


# ---- what the PC app repeats until it is confirmed ------------------------------

def news(value):
    """Tasks the PC ended, steps the owner undid, steps the PC could not take. Bounded; the rest comes again."""
    value = value if isinstance(value, dict) else {}
    ends, undone, refused = value.get('ends'), value.get('undone'), value.get('refused')
    return ([i for i in (ends if isinstance(ends, list) else [])[:500] if _hex(i, 32)],
            {k: float(v) for k, v in list((undone if isinstance(undone, dict) else {}).items())[:200]
             if _hex(k, 32) and type(v) in (int, float)},
            {k: _shown(v, 300) for k, v in list((refused if isinstance(refused, dict) else {}).items())[:50]
             if _hex(k, 32) and isinstance(v, str) and v})


REFUSED = {}                       # request -> why the PC app could not take it


async def take(pool, lane, owner, value):
    """Take over what the PC says about work it knows. Every part may come twice."""
    ends, undone, refused = news(value)
    if ends:
        await pool.execute('UPDATE pc_tasks SET ended_at=$4 WHERE lane=$1 AND owner=$2 AND id=ANY($3::text[]) AND ended_at IS NULL',
                           lane, owner, ends, time.time())
        await finish(pool, lane, owner, tasks=ends)
    if undone:
        await pool.execute("""UPDATE pc_requests r SET undone_at=u.at FROM pc_tasks t,
                unnest($3::text[],$4::float8[]) AS u(id,at)
            WHERE r.id=u.id AND r.task_id=t.id AND t.lane=$1 AND t.owner=$2 AND r.undone_at IS NULL
              AND r.operation IN ('pc.write','pc.edit','pc.files') AND r.host_id IS NOT NULL""",
            lane, owner, list(undone), list(undone.values()))
    if refused:
        if len(REFUSED) > 200:
            REFUSED.clear()
        REFUSED.update(refused)
        if await pool.fetch("""UPDATE pc_requests r SET state='failed' FROM pc_tasks t WHERE r.task_id=t.id
                AND t.lane=$1 AND t.owner=$2 AND r.id=ANY($3::text[]) AND r.state='pending' RETURNING r.id""",
                lane, owner, list(refused)):
            changed(lane, owner)
    return {'ends': ends, 'undone': list(undone), 'refused': list(refused)}


def began(context):
    """When the owner wrote what this turn answers."""
    return context.get('began', context.get('iat', time.time()))


def held(link, context):
    return any(began(context) <= link.get('holds', {}).get(chat, -1) for chat in ('', str(context['conversation_id'])))


def _current(entry, epoch=None):
    if entry and time.time() - entry['at'] <= FRESH_SECONDS and (epoch is None or entry['epoch'] == epoch):
        return entry['link']
    return None


async def stored(pool, lane, owner):
    """The last report in the database: the gateway's view, and core's after a restart."""
    row = await pool.fetchrow('''SELECT credential_epoch,observed_at,native_state FROM pc_mode_reports
        WHERE lane=$1 AND owner=$2''', lane, owner)
    link = (decoded(row['native_state']) or {}).get('link') if row else None
    return {'link': link, 'at': row['observed_at'], 'epoch': row['credential_epoch']} if link else None


def reachable(entry, epoch=None):
    link = _current(entry, epoch)
    return bool(link and link['on'] and not link['closed'] and not link['paused_by'])


async def accept(pool, auth, value):
    """Take one report. Returns (link or None when another PC is in use, reply)."""
    link = clean(value)
    key = auth.lane, auth.owner
    prior = LIVE.get(key) or await stored(pool, *key)
    if (link['on'] and value.get('take') is not True and prior and prior['link']['pc'] != link['pc']
            and prior['link']['on'] and not prior['link']['closed'] and _current(prior)):
        return None, {'v': VERSION, 'active': False, 'used_by': prior['link']['name']}
    if (not link['on'] or link['closed']) and prior and prior['link']['pc'] != link['pc']:
        # A PC that is not the one in use says goodbye; the other one keeps working.
        return None, {'v': VERSION, 'active': False, 'used_by': prior['link']['name']}
    reported = link['holds']
    link['holds'], link['released'] = stops(link, prior)
    old = prior['link'] if prior else {}
    # The key of this PC is new at every start of the app; a result may still belong to an earlier one.
    link['hosts'] = ([h for h in [old.get('host_id'), *old.get('hosts', [])] if h and h != link['host_id']][:20]
                     if old.get('pc') == link['pc'] else [])
    # The PC names only what still waits. The label of a step at a protected place stays when it is over.
    link['guarded'] = list(dict.fromkeys([*(i for i, a in link['asks'].items() if a['reason'] not in PHONE_REASONS),
                                          *old.get('guarded', [])]))[:200]
    LIVE[key] = {'link': link, 'at': time.time(), 'epoch': auth.credential_epoch}
    reply = {'v': VERSION, 'active': True, 'used_by': None}
    taken = await take(pool, *key, value.get('news'))
    if any(taken.values()):
        reply['taken'] = taken
    if link['released'] is not None and link['holds'] != reported:
        reply['holds'] = link['holds']
    if not link['on']:
        # Switched off: the work of every chat ends, so that the next message there starts anew.
        await pool.execute('UPDATE pc_tasks SET ended_at=$3 WHERE lane=$1 AND owner=$2 AND ended_at IS NULL', *key, time.time())
    if key not in _met:
        # Bob started again: a step whose reply is gone must not run hours later.
        _met.add(key)
        await pool.execute('''UPDATE pc_requests r SET state='stopped' FROM pc_tasks t WHERE r.task_id=t.id
            AND t.lane=$1 AND t.owner=$2 AND r.state='pending' AND r.parked_at IS NULL AND NOT r.id=ANY($3::text[])''',
            *key, list(WAITING))
    if not link['on'] or link['closed'] or link['paused_by']:
        await finish(pool, *key)
    elif prior and prior['link']['host_id'] != link['host_id']:
        # The app started again or another PC took over: nobody can finish the old work.
        await finish(pool, *key, running_only=True)
    if not prior or any(prior['link'].get(k) != link[k] for k in ('on', 'closed', 'paused_by', 'mode', 'asks')):
        changed(*key)
    if link['mode_origin'] and not await origin_live(pool, *key, link['mode_origin']):
        reply['mode_revoked'] = link['mode_origin']
    if link['phone_folders']:
        # Folders a phone allowed for one chat end with that phone.
        gone = await pool.fetch('''SELECT r.id FROM pc_requests r JOIN pc_tasks t ON t.id=r.task_id
            WHERE t.lane=$1 AND t.owner=$2 AND r.id=ANY($3::text[]) AND r.phone_decision->>'channel'='app'
              AND NOT EXISTS(SELECT 1 FROM phone_devices d WHERE d.lane=t.lane AND d.owner=t.owner
                AND d.id::text=r.phone_decision->>'account_id_stated' AND d.allowed_at IS NOT NULL
                AND d.removed_at IS NULL AND d.role='approve')''', *key, link['phone_folders'])
        if gone:
            reply['phone_folders_gone'] = [row['id'] for row in gone]
    return link, reply


# ---- what really ran ------------------------------------------------------------
#
# One mechanism for every reply that did not end as it should, and for what happened after a reply:
# each stored step carries what the agent was last told about it (`told`, written only when a reply
# ends normally). Before a reply, and with each step inside one, whatever differs now is named.

class Turn:
    """One reply that may use the PC: the steps it knows, each with the state it was told."""
    def __init__(self):
        self.known, self.text, self.projects = {}, '', []
        self.mode = self.said = None  # The mode of the PC that the words before this reply named, and the last one told since.


TURN = ContextVar('pc_turn', default=None)
TURNS = set()                      # replies under way in this process
RECORD_STEPS = 30
_MARK = """r.state||CASE WHEN r.state='unknown' AND r.receipt IS NOT NULL THEN '/result' ELSE '' END
    ||CASE WHEN r.undone_at IS NULL THEN '' ELSE '/undone' END"""


def mark(row):
    return (row['state'] + ('/result' if row['state'] == 'unknown' and row['receipt'] else '')
            + ('/undone' if row['undone_at'] else ''))


def _clock(at):
    from core import owner_clock
    zone = owner_clock.tz()
    return datetime.fromtimestamp(at, zone or timezone.utc).strftime('%H:%M') + ('' if zone else ' UTC')


def _name(row):
    args, operation = decoded(row['args']) or {}, row['operation']
    what = ((args.get('argv') or [''])[-1] if operation == 'pc.run' else
            args.get('path') or args.get('page') or args.get('name') or args.get('action') or '')
    if operation == 'pc.files':
        items = args.get('paths') or [args.get('list')]
        what = f"{args.get('action')} {items[0]}" + (f' and {len(items) - 1} more' if len(items) > 1 else '')
    name = {'pc.run': 'command'}.get(operation, operation.removeprefix('pc.'))
    return name + (' ' + json.dumps(_shown(' '.join(str(what).split()), 160), ensure_ascii=False) if what else '')


def _undone(row):
    # The PC app reports only the time of an undo, also when some files could not go back.
    now = ('the files that could go back are where they were. The PC does not say whether some are still in the new place: '
           'look before you say where they are' if row['operation'] == 'pc.files' else 'the file is again as it was before')
    return (f"The owner undid it at {_clock(row['undone_at'])}, so {now}. "
            'Do not make this change again unless the owner asks for it')


def outcome(row):
    """What became of one stored step, from the PC's own signed result."""
    from .pc import claim_timeout
    result = ((decoded(row['receipt']) or {}).get('payload') or {}).get('result') or {}
    state, code, took = row['state'], result.get('exit_code'), result.get('elapsed_ms')
    ran = row['host_id'] is not None
    since = _clock(row['expires_at'] - 60 - claim_timeout(row['operation'], decoded(row['args']) or {})) if ran else ''
    end = str(result.get('stdout') or result.get('stderr') or '').strip()
    end = f', its output ends {json.dumps(_shown(end[-300:], 400), ensure_ascii=False)}' if end and row['operation'] == 'pc.run' else ''
    if state == 'done':
        left = result.get('skipped_total')
        said = f'ran at {since} and finished' + (
            f' with exit code {code}{end}' if row['operation'] == 'pc.run' else
            f", {result.get('done')} done" + (f' and {left} left out' if left else '') if row['operation'] == 'pc.files' else '')
    elif state == 'failed' and code is not None:
        said = f'ran at {since} and ended with error code {code}{end}'
    elif state == 'failed':
        said = 'failed: ' + str(result.get('reason') or REFUSED.get(row['id']) or 'the PC app could not take it')[:200].rstrip('.')
    elif state == 'running':
        said = f'is still running since {since}. Its result comes by itself: do not start it a second time'
    elif state == 'stopped' and ran and took is not None:
        why = str(result.get('reason') or '')[:200].rstrip('.')
        said = (f'was started at {since} and the owner stopped it after {round(took / 1000)} s' if why == 'Stopped by the owner' else
                f'was started at {since} and stopped after {round(took / 1000)} s' + (f' ({why})' if why else '')) + ', so its result is not complete'
    elif state == 'unknown':
        said = (f'was started at {since}. ' + (str(result['reason'])[:200].rstrip('.') if result.get('reason') else
                'Whether it finished is not known (yet)') + '. Look before doing it again')
    elif state == 'denied':
        said = 'did not run, the owner said no'
    elif state == 'pending':
        said = "still waits for the owner's answer"
    else:
        said = 'did not run'
    return _name(row) + ' ' + said + ('. ' + _undone(row) if row['undone_at'] else '')


async def begin(pool, context):
    """Before a reply: name the steps whose real state its agent was not told."""
    turn = Turn()
    TURN.set(turn)
    TURNS.add(turn)
    authority = context['authority']
    lane, owner, conversation = authority['lane'], authority['owner'], uuid.UUID(str(context['conversation_id']))
    busy = [i for other in TURNS if other is not turn for i in other.known]
    rows = [dict(r) for r in await pool.fetch(f"""SELECT r.*,t.agent FROM pc_requests r JOIN pc_tasks t ON t.id=r.task_id
        WHERE t.lane=$1 AND t.owner=$2 AND t.conversation_id=$3 AND r.created_at>$4 AND NOT r.id=ANY($5::text[])
          AND r.told IS DISTINCT FROM {_MARK} ORDER BY r.created_at DESC LIMIT $6""",
        lane, owner, conversation, time.time() - KEEP_SECONDS, busy, 200)][::-1]
    if not rows:
        return
    turn.known = {row['id']: mark(row) for row in rows}
    cut, later = [r for r in rows if r['told'] is None], [r for r in rows if r['told'] is not None]
    said = []
    if cut:
        why = await pool.fetchval("""SELECT metadata->>'stopped_reason' FROM messages WHERE conversation_id=$1
            AND role='assistant' AND created_at>=to_timestamp($2) ORDER BY created_at,id LIMIT 1""",
            conversation, cut[-1]['created_at'])
        entry = LIVE.get((lane, owner))
        holds = entry['link'].get('holds', {}) if entry else {}
        stopped = why == 'user' or any(holds.get(chat, 0) >= cut[-1]['created_at'] for chat in ('', str(conversation)))
        said.append("The owner stopped your reply before this one. If he now says to go on, that is his answer: do what is left, "
                    'a stopped step too, without asking whether to go on.' if stopped else
                    'The owner wrote again before your last reply had ended.' if why == 'superseded' else
                    'Your reply before this one did not reach its end (a restart, a lost connection or a limit); the owner did not stop it.')
        more = len(cut) - RECORD_STEPS
        said.append("The PC's own record of its steps, in order: " + (f'{more} earlier ones, then ' if more > 0 else '')
                    + '; '.join(f'({n}) {outcome(r)}' for n, r in enumerate(cut[-RECORD_STEPS:], 1)) + '.')
        said.append('This record is exact and counts more than what was said before. A step that ran has run: do not say that it '
                    'did not. If the owner sends the same request again, first say what already ran, and ask before you '
                    'repeat a step that changes something.')
    for row in later[-RECORD_STEPS:]:
        said.append(_later(row))
    turn.text = ' ' + ' '.join(said)


def _later(row):
    if row['undone_at']:
        return f"About your earlier step {_name(row)}: {_undone(row)}."
    return f'The result of an earlier step is known now: {outcome(row)}.'


async def told_since(pool, step):
    """Inside a reply: earlier steps that changed since this reply heard of them (an undo, a late result)."""
    turn = TURN.get()
    if turn is None:
        return None
    earlier = {i: m for i, m in turn.known.items() if i != step}
    if not earlier:
        return None
    rows = await pool.fetch(f"""SELECT r.* FROM pc_requests r JOIN unnest($1::text[],$2::text[]) AS k(id,mark) ON k.id=r.id
        WHERE k.mark<>{_MARK} ORDER BY r.created_at""", list(earlier), list(earlier.values()))
    turn.known.update({row['id']: mark(row) for row in rows})
    return ' '.join(_later(row) for row in rows) or None


async def reply_ended(*, normally):
    """Only a reply that reached its end counts as told."""
    turn = TURN.get()
    if turn is None:
        return
    TURNS.discard(turn)
    TURN.set(None)
    if normally and turn.known:
        from .chat_records import POOL
        try:
            await _remember_told(POOL, turn)
        except Exception:
            log.warning('What a reply was told about its PC steps was not kept', exc_info=True)


async def _remember_told(pool, turn):
    if pool is not None:
        await pool.execute('UPDATE pc_requests r SET told=k.mark FROM unnest($1::text[],$2::text[]) AS k(id,mark) WHERE r.id=k.id',
                           list(turn.known), list(turn.known.values()))


async def finish(pool, lane, owner, *, running_only=False, request=None, tasks=None):
    """End work nobody will finish: what waited never ran, what ran has an unknown result."""
    rows = await pool.fetch('''UPDATE pc_requests r SET
            state=CASE WHEN r.state='running' THEN 'unknown' ELSE 'stopped' END,
            park_outcome=CASE WHEN r.parked_at IS NOT NULL THEN COALESCE(r.park_outcome,
                CASE WHEN r.state='running' THEN 'unknown' ELSE 'stopped' END) ELSE r.park_outcome END,
            wake_due_at=CASE WHEN r.parked_at IS NOT NULL AND r.park_outcome IS NULL THEN $3 ELSE r.wake_due_at END
        FROM pc_tasks t WHERE r.task_id=t.id AND t.lane=$1 AND t.owner=$2
          AND (r.state='running' OR (r.state='pending' AND NOT $4::boolean))
          AND ($5::text IS NULL OR r.id=$5) AND ($6::text[] IS NULL OR t.id=ANY($6)) RETURNING r.id''',
        lane, owner, time.time(), running_only, request, tasks)
    if rows:
        changed(lane, owner)


KEEP_SECONDS = 7 * 86400
# What stays of a result: that it ran, how it ended and which file it was.
KEPT = ['status', 'exit_code', 'reason', 'path', 'sha256', 'bytes', 'done', 'skipped_total', 'elapsed_ms', 'undo', 'time', 'agent', 'operation',
        'request_id', 'task_id', 'conversation_id', 'phone_approval']
_tidied = {}


async def tidy(pool, lane):
    """Texts of files, commands and their output are kept for a week, whether the PC reports or not. Hourly."""
    if time.time() - _tidied.get(lane, 0) < 3600:
        return
    _tidied[lane] = time.time()
    await pool.execute("""UPDATE pc_requests r SET
            args=(r.args-ARRAY['content','old','new','edits'])||CASE WHEN jsonb_typeof(r.args->'argv')='array' THEN
                jsonb_build_object('argv',(SELECT coalesce(jsonb_agg(CASE WHEN length(a.x)>200 THEN left(a.x,200)||' [...]' ELSE a.x END
                    ORDER BY a.n),'[]'::jsonb) FROM jsonb_array_elements_text(r.args->'argv') WITH ORDINALITY AS a(x,n))) ELSE '{}'::jsonb END,
            receipt=CASE WHEN jsonb_typeof(r.receipt#>'{payload,result}')='object' THEN jsonb_set(r.receipt,'{payload,result}',
                (SELECT coalesce(jsonb_object_agg(e.key,e.value),'{}'::jsonb) FROM jsonb_each(r.receipt#>'{payload,result}') e
                 WHERE e.key=ANY($3::text[]))) ELSE r.receipt END
        FROM pc_tasks t WHERE r.task_id=t.id AND t.lane=$1 AND r.created_at<$2 AND r.state NOT IN ('pending','running')
          AND (r.args ?| ARRAY['content','old','new','edits']
            OR jsonb_typeof(r.args->'argv')='array' AND EXISTS(SELECT 1 FROM jsonb_array_elements_text(r.args->'argv') x WHERE length(x)>206)
            OR jsonb_typeof(r.receipt#>'{payload,result}')='object' AND (r.receipt#>'{payload,result}')-$3::text[]<>'{}'::jsonb)""",
        lane, time.time() - KEEP_SECONDS, KEPT)


async def origin_live(pool, lane, owner, decision):
    """A phone that switched Yolo on must still be paired and still have the right to decide."""
    from .pc_modes import device_may_decide, live_origin
    row = await pool.fetchrow('''SELECT d.origin FROM pc_mode_decisions d JOIN pc_tasks t ON t.id=d.task_id
        WHERE d.id=$1 AND t.lane=$2 AND t.owner=$3''', decision, lane, owner)
    origin = decoded(row['origin']) if row else None
    return bool(row and live_origin(owner, origin) and await device_may_decide(pool, owner, origin))


async def cursor(pool, auth, link):
    """One cheap value that changes when the PC app has something to do."""
    mark = await pool.fetchval('''SELECT md5(coalesce(string_agg(q.x,',' ORDER BY q.x),'')) FROM (
          SELECT r.id||r.state||coalesce(r.phone_decision->>'decision','') AS x
            FROM pc_requests r JOIN pc_tasks t ON t.id=r.task_id
            WHERE t.lane=$1 AND t.owner=$2 AND t.credential_epoch=$3
              AND ((r.state='pending' AND t.ended_at IS NULL) OR (r.phone_decision IS NOT NULL AND r.created_at>$4-3600))
          UNION ALL SELECT 'mode'||d.id FROM pc_mode_decisions d JOIN pc_tasks t ON t.id=d.task_id
            WHERE t.lane=$1 AND t.owner=$2 AND d.status='pending' AND d.expires_at>$4
          UNION ALL SELECT 'end'||t.id FROM pc_tasks t
            WHERE t.lane=$1 AND t.owner=$2 AND t.ended_at>$4-600) q''',
        auth.lane, auth.owner, auth.credential_epoch, time.time())
    live = not link['mode_origin'] or await origin_live(pool, auth.lane, auth.owner, link['mode_origin'])
    # The label of a card follows from what the PC says about it, a moment after the step arrived.
    asks = ','.join(sorted(i + a['reason'] for i, a in link['asks'].items() if a['reason'] != 'outside'))
    return f'{mark}{int(live)}{hashlib.md5(asks.encode()).hexdigest()[:8] if asks else ""}'


async def wait(pool, auth, link, seen_cursor, seconds):
    """Hold the PC's check until there is work, at most `seconds`."""
    key = auth.lane, auth.owner
    until = time.monotonic() + min(MAX_WAIT, max(0, seconds))
    while True:
        seen = version(*key)
        now = await cursor(pool, auth, link)
        if now != seen_cursor or time.monotonic() >= until:
            break
        # Decisions made on a phone arrive through another process: look once a second as well.
        await pause(*key, seen, min(1, until - time.monotonic()))
    entry = LIVE.get(key)
    if entry and entry['link'] is link:
        entry['at'] = time.time()
    return now


# ---- what an agent is told ----------------------------------------------------

def server_install():
    from core.install_profile import profile
    try:
        return profile()['kind'] == 'server'
    except Exception:
        return False


CLOSED = 'Your PC app is closed. Open Bob on the PC, then ask again. Nothing ran.'
OFF = ('Working on the PC is switched off. The owner can switch it on in the PC app: Settings, This PC, '
       '"Let my agents work on this PC". Nothing ran.')
PAUSED = ('Working on the PC is paused. The owner can resume it in the PC app (Settings, This PC) or with '
          '/pc ask on the phone. Nothing ran.')
NEVER = ('No PC is set up for this. The owner opens Bob on the PC and switches on '
         '"Let my agents work on this PC" in Settings, This PC. Nothing ran.')


# The same for the owner himself, who typed /pc.
OWNER_HEARS = {
    CLOSED: 'Your PC app is closed. Open Bob on the PC.',
    OFF: 'Working on the PC is switched off. You can switch it on in the PC app: Settings, This PC, "Let my agents work on this PC".',
    PAUSED: 'Working on the PC is paused. Resume it in the PC app (Settings, This PC) or with /pc ask on the phone.',
    NEVER: 'No PC is set up for this. Open Bob on the PC and switch on "Let my agents work on this PC" in Settings, This PC.',
}


def refusal(entry, epoch=None):
    """(code, plain sentence) when the PC cannot be used now, else None."""
    if not entry:
        return 'pc_never_connected', NEVER
    link = entry['link']
    if not link['on']:
        return 'pc_access_off', OFF
    if link['closed'] or not _current(entry, epoch):
        return 'pc_app_closed', CLOSED
    if link['paused_by']:
        return 'pc_access_off', PAUSED
    return None


async def find(pool, lane, owner):
    """The PC of this lane and owner, or None when this Bob does not use one over a connection."""
    entry = LIVE.get((lane, owner))
    if entry is None and server_install():
        entry = await stored(pool, lane, owner)
        if entry:
            LIVE.setdefault((lane, owner), entry)
    return entry


async def warm(owner, context=None):
    """Before a reply: is the PC there (also after a restart), and what is new about the steps of this chat."""
    from .api import lane_id
    from .chat_records import POOL
    if owner and POOL is not None:
        entry = None
        try:
            entry = await find(POOL, lane_id(), owner)
            if entry and context:
                await begin(POOL, context)
                TURN.get().projects = await named_projects(POOL, owner, context['conversation_id'])
        except Exception:
            log.warning('The PC report could not be read', exc_info=True)
        from core.builder.rules import before_reply
        await before_reply(POOL, lane_id(), owner, context if entry and not refusal(entry) else None)


async def named_projects(pool, owner, conversation):
    """A project on the server that the owner names now. Without this a model takes the folder of that name on the PC."""
    asked = await pool.fetchval("""SELECT content FROM messages WHERE conversation_id=$1 AND role='user'
        ORDER BY created_at DESC,id LIMIT 1""", uuid.UUID(str(conversation)))
    rows = await pool.fetch("""SELECT id,name FROM projects WHERE user_id=$1 AND NOT coalesce(is_archived,FALSE)
        AND length(name)>=3 AND position(lower(name) IN lower($2))>0 ORDER BY updated_at DESC LIMIT 5""", owner, (asked or '')[:20000])
    return [(r['name'], str(r['id'])) for r in rows if re.search(r'(?<!\w)' + re.escape(r['name']) + r'(?!\w)', asked, re.I)]


def meant(projects, link, tools):
    """Where the work belongs when the owner says a name that a project on the server has."""
    if not projects:
        return ''
    here = re.split(r'[\\/]', link['start_folder'].rstrip('\\/'))[-1].casefold()
    said = ' and '.join(f'{json.dumps(name, ensure_ascii=False)} (project_id {number})' for name, number in projects)
    opened = 'Open it with workspace_mount if this chat is not in it, and look before you say what is in it. ' if 'workspace_mount' in tools else ''
    return (f' His message has a name that a project on the server has: {said}. If he means the project: {opened}'
            + ("The PC's start folder has that name too, and they are two different places. If his words in this chat do not say which one, "
               'your whole reply is one question: the project in Bob, or the folder on the PC? Change nothing before his answer.'
               if here in {name.casefold() for name, _ in projects} else
               'Work there. A folder of that name on the PC is another place: use it only when he says the PC.'))


MEANING = {
    'ask': 'Ask: reading inside the allowed folders is free; every change and command asks the owner first',
    'auto': 'Auto: reading, changing files and ordinary commands inside the allowed folders run without asking; '
            'anything outside asks',
    'yolo': 'Yolo: everything runs without asking, also outside the folders, except a short list (wiping disks, '
            'deleting backups, boot settings, shutting down) and stores of keys, passwords and browser profiles',
}


def mode_now(entry):
    """The owner can switch while a reply runs. The words before the reply cannot change any more, so the step says it."""
    turn = TURN.get()
    if turn is None or turn.mode is None or not reachable(entry) or entry['link']['mode'] == turn.said == turn.mode:
        return {}
    mode, told = entry['link']['mode'], turn.said
    turn.said = mode
    return {'mode_now': mode if mode == told else 'The owner switched while you work. Now ' + MEANING[mode] + '.'}


# ---- steps an older PC app does not know ------------------------------------------

# Starting a program through shell:AppsFolder and the Recycle Bin by PowerShell: on only after both were tried on a real Windows PC.
WINDOWS_OLD_APP_WAYS = False


def linux(link):
    return bool(link) and link['platform'] == 'linux'


def word(operation, args):
    """What the PC app must name in `can` before this step is sent to it; None for the first steps."""
    return {'pc.window': 'window', 'pc.files': 'files', 'pc.app': f"{args.get('action')}_app",
            'pc.edit': 'edits' if 'edits' in args else None}.get(operation)


def too_old(link, word):
    """Why the PC app does not get this step: its code and sentence."""
    if word == 'close_app' and linux(link):
        return 'app_close_windows_only', 'The Bob app closes programs only on a Windows PC. Nothing ran.'
    return 'pc_app_too_old', 'The Bob app on this PC needs an update for this. Nothing ran.'


def never_over(link):
    if linux(link):
        return ('Use `mv -n` or `cp -n`, never without -n: that would write over a file with the same name. Then look what '
                'stayed behind and give that another name.')
    return 'Never write over an existing file: look first, and give the new one another name.'


def bin_command(link):
    if linux(link):
        return 'Delete with `gio trash`: that is the Recycle Bin. Then check that they are gone.'
    if WINDOWS_OLD_APP_WAYS:
        return ("Delete with `Add-Type -AssemblyName Microsoft.VisualBasic`, then for each path "
                "`[Microsoft.VisualBasic.FileIO.FileSystem]::DeleteFile($p,'OnlyErrorDialogs','SendToRecycleBin')` "
                '(`DeleteDirectory` for a folder): that is the Recycle Bin. Then check that they are gone.')
    return ('Remove-Item deletes for good, and this PC app has no step for the Recycle Bin. So to delete means here: move them '
            'into a folder "To delete" beside them, stop there and say that the person can empty it.')


def instead(link, operation, args):
    """What an agent does now, when this PC app has no step for it."""
    if operation == 'pc.files':
        return 'Do it with pc_run. ' + (bin_command(link) if args['action'] == 'delete' else never_over(link))
    if operation == 'pc.edit':
        return 'Send the edits one by one, each with old and new.'
    if operation == 'pc.window':
        return 'What was opened in the browser stays there. The person closes it.'
    if args['action'] == 'close':
        return ('The person closes it in its own window: say that. A command would end every window of that program and lose what '
                'is not saved. So use `pkill -TERM -x <program>` only when the person knows this and still wants it.' if linux(link) else
                'Ask its window to close with pc_run: `Get-Process <program> | ForEach-Object { $_.CloseMainWindow() }`. It can '
                'still ask about unsaved work, so look whether it is gone. Do not end the process.')
    return ('Find its .desktop file in /usr/share/applications, ~/.local/share/applications or '
            '/var/lib/flatpak/exports/share/applications and start it with pc_run: `gio launch <file>`. Then say that it was '
            'started, not that it is open.' if linux(link) else
            'Find it with pc_run and `Get-StartApps`, then start `explorer.exe shell:AppsFolder\\<AppID>`. Then say that it was '
            'started, not that it is open.' if WINDOWS_OLD_APP_WAYS else
            'Start it with pc_run. In the next step look with Get-Process whether it runs, and say only what you saw. If it does '
            'not stay open, tell the person that Bob can open programs after the next update of the PC app.')


def line(entry, epoch=None, tools=()):
    """The live fact for the prompt. Kept last there, so that a change costs no cached prompt."""
    problem = refusal(entry, epoch)
    turn = TURN.get()
    record = turn.text if turn else ''
    if problem:
        where = f" Files under {entry['link']['start_folder']} are on that PC, not here." if entry else ''
        return ("The owner's PC, now: not reachable. " + problem[1].removesuffix(' Nothing ran.') + where
                + ' If the owner asks for work on the PC, say exactly that. Do not promise that it reconnects by itself.'
                + record)
    link = entry['link']
    if turn and turn.mode is None:
        turn.mode = turn.said = link['mode']
    system = {'linux': 'Linux, shell bash', 'windows': 'Windows, shell powershell'}[link['platform']]
    more = [f for f in link['folders'] if f != link['start_folder']]
    can = link.get('can') or []
    files = ('Move, copy, rename and delete with pc_files; deleted files go to the Recycle Bin.'
             if 'files' in can and 'pc_files' in tools else
             f'Move, copy, rename and delete with pc_run. {never_over(link)} {bin_command(link)}')
    window = ('' if 'pc_window' not in tools else
              " It can show websites and pages in Bob's window and open programs by name." if 'window' in can else
              ' This PC app is older; the tools say what to do instead.')
    if 'pc_window' in tools and 'work_read' in tools:
        window += (' "Open my shopping list" means the Library: read it, wait for the answer, and show the app of that name. '
                   'Search the PC only if there is none.')
    if linux(link):  # Here no version of the app asks a program to close, and a model reaches for pkill at once.
        window += (' The person closes programs themselves. Ending one with a command (kill, pkill) loses unsaved work: '
                   'say that first and wait for their yes.')
    return (f"The owner's PC, now: reachable ({link['name']}, {system}). Start folder {link['start_folder']}; relative paths "
            'and commands start there.' + (f" Also allowed: {', '.join(more[:10])}." if more else '')
            + f" {MEANING[link['mode']]}. For anything on the PC use the pc_ tools directly, several steps in a row, and "
            'keep going until the work is done. A step that needs the owner asks by itself: do not ask for permission in words. '
            'If you said earlier in this chat that it was off, that was true then and it was switched on since: do not take it back. '
            'Change text in files only with pc_edit or pc_write, also many files and single lines, never with sed, python or > in pc_run: '
            f'only then can the owner see the changed lines and undo them. {files} Delete for good only when the owner asks for exactly that.{window} '
            'When the owner names a file or folder outside, open it directly instead of listing the folder above it. Say what you '
            'did and where (on the PC, or in a project on the server) in plain words, without tool names.'
            + meant(turn.projects if turn else [], link, tools) + record)


def fill(link, operation, args):
    """Defaults that depend on the PC, set before the request is stored and hashed."""
    args = dict(args)
    linux = bool(link) and link['platform'] == 'linux'
    if operation == 'pc.run':
        if args.get('shell') is None:
            args['shell'] = 'bash' if linux else 'powershell'
        if link and (args['shell'] == 'bash') != linux:
            raise ExecutionError('pc_wrong_shell')
        command = args.pop('command', None)
        if command is not None:
            args['argv'] = [{'bash': '-lc', 'powershell': '-Command', 'cmd': '/C'}[args['shell']], command]
        elif args['shell'] == 'bash' and args.get('argv') and not args['argv'][0].startswith('-'):
            # A list of words is one command, a single text is a script.
            import shlex
            words = args['argv']
            args['argv'] = ['-lc', words[0] if len(words) == 1 else shlex.join(words)]
    return args
