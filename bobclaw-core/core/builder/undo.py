"""The record of a chat's changes for the apps, and what their buttons do.

The clients ask through two operations that exist: approval.get and approve. The ids say what
is meant: changes-<chat>, change-<reply>, lines-<reply>-<file>, undo-, back-, before- and keep-.
"""
import asyncio
from contextlib import AsyncExitStack
import base64
import logging
import os
import re
import time
import uuid

from core.execution.models import ExecutionError, canonical, digest, request_key
from core.execution.store import decoded
from core.portal_resources import ResourceError
from . import changes, seen
from .policy import KEY_FILES
from .changes import CUT_OFF, IN_REPLY, KEPT_DAYS, PATIENCE, PICTURE, PICTURES, REPLIES, SHOWN, SHOWN_LINES, STEPS, UNDO, WHY, Reply, Way
from .private_copies import TOO_LARGE, Private, is_history, is_secret
from .versions import LOW_SPACE, Versions, label, listed

log = logging.getLogger(__name__)
IDS = re.compile(r'(?:(changes)-([0-9a-f-]{36})|(change|lines|undo|back|before)-([0-9a-f]{32})(?:-(\d{1,9}))?|(keep)-([0-9a-f]{32}))')
ANSWERS = {}  # (lane, owner, chat): (revision, list), so that nobody pays twice for the same list
WAITED = 31 * 86400  # A card may wait that long, so a step can be much younger than its row.
NO_SPACE = LOW_SPACE + ' Nothing was changed.'
FAILED = 'Something went wrong inside Bob. Nothing was changed.'
SEVERAL = {'it was':'they were', 'it holds':'they hold', 'changed it':'changed them', 'its place':'their places', 'its old name':'their old names'}
GONE = {WHY['gone'], WHY['away']}
BUSY = 'Bob is changing files in this project right now. Try again in a moment.'


def plural(reason):
    for one, more in SEVERAL.items():
        reason = reason.replace(one, more)
    return reason


def meant(identifier):
    """(what, id, number of the file) of one of these ids, or None for an ordinary card."""
    found = IDS.fullmatch(identifier) if isinstance(identifier, str) else None
    if not found:
        return None
    kind, key, n = (found[1], found[2], None) if found[1] else (found[6], found[7], None) if found[6] else found.group(3, 4, 5)
    if kind in ('change', 'before') and n is not None or kind == 'lines' and n is None:
        return None
    return kind, key, None if n is None else int(n)


def missing():
    raise ExecutionError('approval_not_found', 404)


# ---------------------------------------------------------------- what a step did

async def note(pool, approval, change):
    await pool.execute("UPDATE builder_approvals SET payload=payload||jsonb_build_object('change',$2::jsonb) WHERE id=$1",
                       approval['id'], canonical(change))


class Step:
    """Keeps the change of one step of a reply: begun under the project lock before anything is written, ended after it."""
    def __init__(self, builder, auth, row, approval, payload, root):
        self.pool, self.approval, self.payload, self.root = builder.pool, approval, payload, root
        self.scope = auth.lane, auth.owner, row['project_id']
        self.operation, self.before = payload['operation'], None
        from .policy import read_only_command
        self.wanted = payload.get('reply') is not None and self.operation in STEPS and not (
            self.operation == 'shell_run' and read_only_command(payload['args']['command']))
        self.change = {'at':round(time.time(), 3)}
        self.open = ''  # What this command could delete for good: no copy of it could be made.

    def capture(self):
        store = Versions.project(*self.scope)
        _, manifest = store.capture(self.root)
        return store, manifest

    def private(self, manifest):
        private = Private.project(*self.scope)
        return private, private.take(self.root, private.units(manifest))

    async def begin(self, *, failed=False):
        """False when a command has no version to go back to. `failed`: this reply has none, and one attempt a reply is enough."""
        if not self.wanted:
            return True
        try:
            if failed and self.operation == 'shell_run':
                raise ExecutionError('no_version')
            self.change = await asyncio.to_thread(self._begin)
            kept = True
        except Exception as exc:
            if getattr(exc, 'code', '') in ('task_stopped', 'builder_preimage_changed'):
                raise
            log.warning('No copy could be kept for a step (%s)', getattr(exc, 'code', type(exc).__name__))
            kept, self.before = False, None
            files = changes.not_kept(self.files) if getattr(self, 'files', None) else {'unseen':True}
            self.change = {**self.change, **files}
        await note(self.pool, self.approval, self.change)
        return kept

    def _begin(self):
        args = self.payload['args']
        if self.operation in ('fs_write', 'fs_edit', 'fs_delete'):
            self.files, raws, folders = changes.of_edit(self.root, self.operation, args, self.payload.get('preimage'), self.payload.get('after'))
            return {**self.change, **changes.write_down(Versions.project(*self.scope), self.approval['id'], self.files, raws,
                                                        {'new':folders, 'gone':[]})}
        store, manifest = self.capture()
        if self.operation == 'fs_move':
            self.files, folders = changes.of_move(manifest, self.root, args)
            return {**self.change, **changes.write_down(store, self.approval['id'], self.files, {}, folders)}
        try:
            copies = self.private(manifest)[1]
        except (OSError, ExecutionError):
            copies = {}
        self.before = manifest, copies
        too_large = any(copies[unit] is None for unit in copies if is_history(unit))
        if self.operation == 'shell_run':
            from .policy import task_check
            if too_large:
                self.open = TOO_LARGE  # What a script inside the command does, nobody can read here.
            elif not task_check(args['command']) and (bare := Private.without(manifest, {u for u, copy in copies.items() if copy})):
                names = ['a secret file' if is_secret(name) else label(name) for name in bare]
                self.open = f'No copy of {listed(names, 5)} is kept. ' + (
                    'If this deletes it, it is gone.' if len(names) == 1 else 'If this deletes them, they are gone.')
        # Until the end of the command is on record, nobody can say what it changed.
        return {**self.change, 'unseen':True, **({'git_too_large':True} if too_large else {})}

    async def end(self):
        """After a command or a going back, however it ended."""
        if not self.wanted or self.before is None:
            return
        try:
            change = await asyncio.to_thread(self._end)
        except Exception as exc:
            log.warning('What a command changed could not be kept (%s)', getattr(exc, 'code', type(exc).__name__))
            return
        await note(self.pool, self.approval, {k:v for k, v in {**self.change, **change}.items() if k != 'unseen' or v})

    def _end(self):
        manifest, copies = self.before
        store, now = self.capture()
        git, copied = {}, set()
        try:
            private = Private.project(*self.scope)
            after, absent = private.take(self.root, [*private.units(now), *(unit for unit in copies if unit not in now['omitted'])]), digest('absent')
            for unit in copies.keys() | after.keys():
                if (manifest['entries'].get(unit) or {}).get('kind') == 'file':
                    continue  # The version before holds it. A copy that says "nothing was there" would only remove what is there now.
                pair = [copies.get(unit, absent), after.get(unit, absent)]
                if None not in pair:
                    copied.add(unit)
                    if private.differs(*pair):
                        git[unit] = [*pair, True]
        except (OSError, ExecutionError):
            pass
        files, folders = changes.between(store, manifest, now, 'command' if self.operation == 'shell_run' else 'bob', copied)
        if not files and not git and not folders['new'] and not folders['gone']:
            return {'unseen':False}
        return {'unseen':False, **changes.write_down(store, self.approval['id'], files, {}, folders, git)}


# ---------------------------------------------------------------- reading the record

ROW = """a.id,a.conversation_id,a.project_id,a.turn_id,a.summary,a.execution_state,a.payload->>'reply' AS reply,a.payload->'change' AS change,
    a.payload->'undo' AS undo,CASE WHEN a.summary='changes_undo' THEN a.result->'files' END AS told,extract(epoch FROM a.created_at)::float8 AS at"""


def plain(row):
    row = dict(row)
    for key in ('change', 'undo'):
        row[key] = decoded(row[key])
    return row


async def rows(pool, auth, where, *values):
    found = await pool.fetch(f"""SELECT * FROM (SELECT {ROW} FROM builder_approvals a WHERE a.lane=$1 AND a.owner=$2 AND {where}
        AND a.summary=ANY($3::text[]) AND a.execution_state IN ('running','completed','failed','stopped','unknown')
        ORDER BY a.created_at DESC LIMIT 2000) r WHERE r.change IS NOT NULL""", auth.lane, auth.owner, [*STEPS, UNDO], *values)
    done = [plain(row) for row in found]
    # A write that was refused or stopped before it began changed nothing. Its text was only kept ahead.
    done = [r for r in done if r['summary'] == UNDO and r['execution_state'] in ('running', 'completed', 'unknown') or r['summary'] != UNDO and (
        r['execution_state'] in ('running', 'completed', 'unknown') or r['summary'] in ('shell_run', 'checkpoint_restore'))]
    return sorted(done, key=lambda r: (r['change'].get('at') or r['at'], r['id']))


def group(steps):
    replies = {}
    for step in steps:
        replies.setdefault((step['reply'] or step['turn_id'], step['project_id']), []).append(step)
    done = [Reply(steps) for steps in replies.values() if steps[0]['summary'] != UNDO]
    # Going back changes the files of other replies too, and so does taking that back.
    back = {s['id'] for s in steps if s['summary'] == 'checkpoint_restore'}
    flips = [s for s in steps if s['execution_state'] == 'completed' and (s['id'] in back or (s['undo'] or {}).get('of') in back)]
    for reply in done:
        mine = {s['id'] for s in reply.steps}
        reply.flips = [s for s in flips if s['id'] not in mine and str(s['project_id']) == reply.project and (s['change'].get('at') or s['at']) >= reply.at]
    return done


async def active(pool, auth, conversation):
    """The ids of the reply that Bob is writing in this chat now."""
    row = await pool.fetchrow("""SELECT active_request_id::text AS own,to_jsonb(s)->>'wire_request_id' AS wire FROM conversation_wake_state s
        WHERE lane=$1 AND owner=$2 AND conversation_id=$3 AND active_request_id IS NOT NULL""", auth.lane, auth.owner, uuid.UUID(str(conversation)))
    return {row['own'], row['wire']} - {None} if row else set()


async def chat(pool, auth, conversation):
    """The chat with its project, also an archived one: its record can still be read."""
    try:
        key = uuid.UUID(str(conversation))
    except ValueError:
        missing()
    row = await pool.fetchrow("""SELECT c.id,c.project_id,p.name,p.is_archived FROM conversations c LEFT JOIN projects p
        ON p.id=c.project_id AND p.user_id=$2 WHERE c.id=$1 AND c.user_id=$2""", key, auth.owner)
    if not row or auth.token_type == 'agent':
        missing()
    return row


async def revision(pool, auth, conversation):
    """One short value that is another one whenever anything of the record can be."""
    mark = await pool.fetchval("""SELECT md5(coalesce(string_agg(xmin::text,',' ORDER BY id),'')) FROM builder_approvals
        WHERE lane=$1 AND owner=$2 AND conversation_id=$3""", auth.lane, auth.owner, uuid.UUID(str(conversation)))
    from core.builder.pc_changes import mark as pc_mark
    return digest([mark, sorted(await active(pool, auth, conversation)), await pc_mark(pool, auth, conversation)])[:16]


async def folded(replies, scope):
    """These replies with their files, read from the stores of their projects."""
    def read():
        for project in {r.project for r in replies}:
            mine = [r for r in replies if r.project == project]
            try:
                store = Versions.project(*scope, project)
                found = changes.indexes(store, [s['change'] for r in mine for s in (*r.steps, *r.flips)])
            except (OSError, ExecutionError):
                store, found = None, {}
            for r in mine:
                r.store = store
                r.fold(found)
        return replies
    return await asyncio.to_thread(read)


def told(reply, running, **more):
    if not reply.tracks and not reply.git and not reply.git_dead and not reply.cut and not reply.unseen and not reply.gone:
        return None
    if reply.tracks and not reply.seen and not reply.git and not reply.git_dead and not reply.cut:
        return None  # What it made, it also took away again.
    return reply.wire(running, reply.store, **more)


async def listing(builder, auth, conversation):
    pool, here = builder.pool, await chat(builder.pool, auth, conversation)
    now = await revision(pool, auth, conversation)
    key = auth.lane, auth.owner, str(here['id'])
    if ANSWERS.get(key, (None,))[0] == now and ANSWERS[key][2] > time.time() - 60:
        return ANSWERS[key][1]
    from .pc_changes import replies as pc_replies
    replies = group(await rows(pool, auth, 'a.conversation_id=$4', here['id']))
    replies.sort(key=lambda r: r.at)
    part = await folded(replies[-2 * REPLIES:], (auth.lane, auth.owner))
    working = await active(pool, auth, conversation)
    points = await before_points(pool, auth, part)
    def words():
        done = []
        for reply in part:
            running = reply.reply in working or any(s['execution_state'] == 'running' and s['summary'] != UNDO for s in reply.steps)
            one = told(reply, running)
            if one:
                done.append({**one, 'before':'before-' + reply.id if (reply.project, reply.turn) in points and not running
                             and reply.project == str(here['project_id']) and not here['is_archived'] else None})
        return done
    done = [*await asyncio.to_thread(words), *await pc_replies(pool, auth, here['id'], working)]
    done.sort(key=lambda r: r['at'], reverse=True)
    answer = {'schema_version':1, 'kind':'changes', 'conversation_id':str(here['id']),
              'project':{'id':str(here['project_id']), 'name':here['name']} if here['project_id'] else None,
              'revision':now, 'replies':done[:REPLIES], 'more':max(0, len(done) - REPLIES) + max(0, len(replies) - len(part))}
    ANSWERS[key] = now, answer, time.time()
    while len(ANSWERS) > 100:
        del ANSWERS[next(iter(ANSWERS))]
    return answer


async def for_bob(builder, auth, conversation):
    """What the last replies changed, for Bob himself: this one first, when it changed something."""
    from core.execution.chat_records import request_id
    from .service import turn_id
    told, this = [], request_id.get() or turn_id.get()
    for reply in (await listing(builder, auth, conversation))['replies'][:3]:
        files = []
        for file in reply['files']:
            size = '' if file['added'] is None else f" (+{file['added']} -{file['removed']})"
            files.append(' '.join(filter(None, (file['what'], file['path'] + size, f"from {file['from']}" if file['from'] else '',
                                                'by a command' if file['by'] == 'command' else ''))) + (': ' + file['text'] if file['state'] != 'changed' else ''))
        told.append({'reply':'this reply' if reply['reply'] == this else 'an earlier reply', 'line':reply['line'], 'files':files,
                     **({'more':reply['more']} if reply['more'] else {}), **({'notes':reply['notes']} if reply['notes'] else {})})
    return told


async def before_points(pool, auth, replies):
    found = await pool.fetch("""SELECT project_id::text,turn_id FROM builder_checkpoints WHERE lane=$1 AND owner=$2
        AND turn_id=ANY($3::text[])""", auth.lane, auth.owner, [r.turn for r in replies])
    return {(r['project_id'], r['turn_id']) for r in found}


async def one(builder, auth, identifier):
    """The reply with this id, folded. The id is that of its first step."""
    pool = builder.pool
    first = await pool.fetchrow(f"SELECT {ROW} FROM builder_approvals a WHERE a.id=$3 AND a.lane=$1 AND a.owner=$2",
                                auth.lane, auth.owner, identifier)
    if not first or first['change'] is None or auth.token_type == 'agent':
        missing()
    await chat(pool, auth, first['conversation_id'])
    steps = await rows(pool, auth, 'a.conversation_id=$4 AND a.project_id=$5', first['conversation_id'], first['project_id'])
    found = next((r for r in group(steps) if r.id == identifier), None)
    if not found:
        missing()
    return (await folded([found], (auth.lane, auth.owner)))[0]


async def running(pool, auth, reply):
    return reply.reply in await active(pool, auth, reply.conversation) or any(
        s['execution_state'] == 'running' and s['summary'] != UNDO for s in reply.steps)


async def after_it(pool, auth, reply):
    """{path: the texts that later replies left there}, and under '' the names from which they moved a file away."""
    steps = [s for s in await rows(pool, auth, 'a.project_id=$4 AND a.created_at>to_timestamp($5)', uuid.UUID(reply.project), reply.at - WAITED)
             if s['summary'] != UNDO and (s['change'].get('at') or s['at']) > reply.at and (s['reply'] or s['turn_id'], str(s['conversation_id'])) != (reply.reply, reply.conversation)]
    def read():
        found = changes.indexes(reply.store, [s['change'] for s in steps]) if reply.store else {}
        later = {}
        for step in steps:
            for file in (found.get(step['change'].get('index')) or {}).get('files', ()):
                if file.get('from'):
                    later.setdefault('', set()).add(file['from'])
                if file['after'] and file['after'].get('sha'):
                    later.setdefault(file['path'], set()).add(file['after']['sha'])
        return later
    return await asyncio.to_thread(read)


async def not_bobs(store, auth, row, point, plan, foreign, during):
    """Of the files that going back would touch, those that Bob did not surely make: (somebody else's, changed while a command ran),
    and those that he made in another chat, with that chat's id.

    A file is Bob's when his recorded steps lead without a gap from that version to what it holds now."""
    since = await store.pool.fetchval('SELECT extract(epoch FROM created_at)::float8 FROM builder_checkpoints WHERE id=$1', point)
    steps = await rows(store.pool, auth, 'a.project_id=$4 AND a.created_at>to_timestamp($5)', row['project_id'], since - WAITED)
    def follow():
        found = changes.indexes(Versions.project(auth.lane, auth.owner, row['project_id']), [s['change'] for s in steps])
        sha = lambda item: (item or {}).get('sha256' if 'kind' in (item or {}) else 'sha')
        holds, by, chats = {path:sha(new) for path, (_, new) in plan.items()}, {}, {}
        for step in steps:
            if (step['change'].get('at') or step['at']) < since - 5 or step['execution_state'] == 'running':
                continue
            for e in (found.get(step['change'].get('index')) or {}).get('files', ()):
                old = e.get('from', e['path'])
                if e.get('lost') or old in plan and sha(e['before']) != holds.get(old):
                    by[e['path']] = by[old] = 'somebody'
                    continue
                if old != e['path']:
                    holds[old] = None
                holds[e['path']] = sha(e['after'])
                if step['conversation_id'] != row['conversation_id'] and step['summary'] != UNDO:
                    chats[old] = chats[e['path']] = step['conversation_id']
                if by.get(old) != 'somebody':
                    by[e['path']] = 'command' if 'command' in (e['by'], by.get(old)) else 'bob'
        return {path:by.get(path) if holds.get(path) == sha(plan[path][0]) else 'somebody' for path in foreign}, chats
    verdict, chats = await asyncio.to_thread(follow)
    somebody = [p for p in foreign if verdict[p] not in ('bob', 'command')]
    return (somebody, sorted({*during, *(p for p in foreign if verdict[p] == 'command')}),
            {p:chat for p, chat in chats.items() if p in plan and p not in somebody and 'file' in ((i or {}).get('kind') for i in plan[p])})


async def checked(builder, auth, identifier):
    """One reply with what Undo would find on the disk now."""
    from .pc_changes import one as pc_one
    if (pc := await pc_one(builder.pool, auth, identifier)):
        return pc
    reply = await one(builder, auth, identifier)
    here = await chat(builder.pool, auth, reply.conversation)
    busy, now = await running(builder.pool, auth, reply), {}
    if not busy and str(here['project_id']) == reply.project and not here['is_archived'] and any(t.live for t in reply.seen):
        root = builder.registered_workspace(auth, {'project_id':reply.project})
        later = await after_it(builder.pool, auth, reply)
        def look():
            way = Way(reply.store, root, reply, later=later)
            return {**{n:'other_lines' if how == 'other_lines' else 'same' for n, (_, how) in way.done.items()}, **way.stays}
        try:
            now = await asyncio.to_thread(look) if root else {}
        except Exception:  # The list is there all the same. It only says less.
            log.warning('What Undo would find could not be read', exc_info=True)
            now = {}
    points = await before_points(builder.pool, auth, [reply])
    answer = await asyncio.to_thread(lambda: told(reply, busy, limit=IN_REPLY, now=now))
    if answer is None:
        missing()
    answer['before'] = 'before-' + reply.id if points and not busy and str(here['project_id']) == reply.project and not here['is_archived'] else None
    return {'schema_version':1, 'kind':'change', 'conversation_id':reply.conversation,
            'project':{'id':reply.project, 'name':await builder.pool.fetchval('SELECT name FROM projects WHERE id=$1 AND user_id=$2',
                                                                             uuid.UUID(reply.project), auth.owner)},
            'revision':await revision(builder.pool, auth, reply.conversation), 'replies':[answer], 'more':0}


PRIVATE_KEY = re.compile(rb'-----BEGIN [A-Z ]*PRIVATE KEY')


async def lines(builder, auth, identifier, n):
    from .textedit import diff
    reply = await one(builder, auth, identifier)
    track = next((t for t in reply.seen if t.n == n), None)
    if track is None:
        missing()
    file = reply.file(track, reply.store)
    answer = {'schema_version':1, 'kind':'change_lines', 'id':reply.id, 'n':n, **{k:file[k] for k in ('path', 'from', 'what', 'type')},
              'diff':'', 'cut':False, 'text':file['text'] if track.lost else ''}
    if track.lost:
        return answer
    if track.own[-1].get('replaced'):
        return {**answer, 'text':'A link or something very large has this name now. There are no lines to show.'}
    runs = changes.joined(track.own)
    sides = [s for r in runs for s in (r[1], r[3]) if s]
    if sum(s['size'] for s in sides) > 4 * changes.MERGE:
        return {**answer, 'text':'This file is too large to show its lines.'}
    def read():
        raws = changes.texts(reply.store, sides)
        get = lambda s: raws[s['sha']] if s else b''
        mime = PICTURES.get('.' + file['path'].rpartition('.')[2].lower())
        if mime:
            for name, s in (('before', runs[0][1]), ('after', runs[-1][3])):
                if s and s['size'] <= PICTURE:
                    answer[name] = {'mime':mime, 'size':s['size'], 'data':base64.b64encode(get(s)).decode()}
            return {**answer, 'text':'' if 'before' in answer or 'after' in answer else 'This picture is too large to show it here.'}
        if not changes.is_text(*(get(s) for s in sides)):
            return {**answer, 'text':'This file is not text. There are no lines to show.'}
        if file['path'].rpartition('/')[2].casefold() in KEY_FILES or any(PRIVATE_KEY.search(get(s)) for s in sides):
            return {**answer, 'text':'This file holds a key. Its lines are not shown.'}
        parts = []
        for r in runs:
            text = diff(get(r[1]).decode('utf-8', 'replace'), get(r[3]).decode('utf-8', 'replace'), file['path'])
            parts.append(''.join(text.splitlines(True)[2:]))
        kept, room = [], SHOWN
        whole = ''.join(parts).splitlines(True)
        if not whole and file['what'] == 'moved':
            return {**answer, 'text':'This file was only moved.'}
        for line in whole[:SHOWN_LINES]:
            room -= len(line.encode())
            if room < 0:
                break
            kept.append(line)
        return {**answer, 'diff':''.join(kept), 'cut':len(kept) < len(whole)}
    return await asyncio.to_thread(read)


async def get(builder, auth, identifier):
    """What approval.get answers for these ids, or None for an ordinary card."""
    what = meant(identifier)
    if what is None:
        return None
    kind, key, n = what
    if kind == 'changes':
        return await listing(builder, auth, key)
    if kind == 'change':
        return await checked(builder, auth, key)
    if kind == 'lines':
        return await lines(builder, auth, key, n)
    if kind == 'keep':
        row = await builder.store.approval(auth, key)
        kept = (decoded(row['detail']).get('restore') or {}).get('keep')
        if not kept:
            missing()
        return {'schema_version':1, 'kind':'keep', 'approval_id':identifier, 'conversation_id':str(row['conversation_id']),
                'display':{'title':'Go back, keep my files?', 'lines':['These stay as they are: ' + listed(kept['names'], 8, total=kept['count']) + '.'],
                           'scope':'This project only.'}}
    reply = await one(builder, auth, key)
    if kind == 'before':
        return await before(builder, auth, reply, identifier)
    answer = await asyncio.to_thread(lambda: told(reply, False, limit=IN_REPLY))
    if answer is None:
        missing()
    names = [label(f['path']) for f in answer['files'] if n is None or f['n'] == n]
    title = 'Take back what this reply changed?' if kind == 'undo' else 'Bring back what this reply changed?'
    return {'schema_version':1, 'kind':kind, 'approval_id':identifier, 'conversation_id':reply.conversation,
            'display':{'title':title, 'lines':[listed(names, 8)] if names else [], 'scope':'This project only.'}}


# ---------------------------------------------------------------- pressing

def answered(row):
    result = decoded(row['result']) or {}
    state = row['execution_state']
    return {'approval_id':decoded(row['payload'])['undo']['pressed'], 'state':'allowed', 'result_ref':row['id'], 'execution_state':state, 'result':result}


def refused(identifier, code, detail):
    return {'approval_id':identifier, 'state':'allowed', 'result_ref':uuid.uuid4().hex, 'execution_state':'failed',
            'result':{'status':'refused', 'detail':detail, 'files':[], 'error':{'code':code}}}


async def approve(builder, auth, args):
    """A press of one of these buttons, or None for an ordinary card. The owner's right is checked by the caller."""
    identifier = args.get('approval_id')
    what = meant(identifier)
    if what is None:
        return None
    kind, key, n = what
    press = request_key(args.get('request_key'))
    if args.get('decision') != 'allow_once' or kind not in ('undo', 'back', 'before', 'keep'):
        raise ExecutionError('invalid_args', 422)
    try:
        if kind == 'keep':
            return await keep_answer(builder, auth, identifier, key, args)
        reply = await one(builder, auth, key)
        again = await builder.pool.fetchrow("""SELECT * FROM builder_approvals WHERE lane=$1 AND owner=$2 AND conversation_id=$3
            AND decision_key=$4 AND payload ? 'undo'""", auth.lane, auth.owner, uuid.UUID(reply.conversation), press)
        if again:
            if again['decision_hash'] != digest(args):
                raise ExecutionError('idempotency_conflict', 409)
            if again['execution_state'] != 'running':
                return answered(again)
        if kind == 'before':
            return await go_before(builder, auth, reply, identifier, args)
        press = Press(builder, auth, args, key, n, kind == 'back')
        try:
            return await press.run()
        except (ExecutionError, Refused):
            raise
        except Exception:
            if press.began:
                raise
            log.exception('A press of Undo failed before anything was changed')
            raise Refused('undo_failed', FAILED) from None
    except Refused as exc:
        return refused(identifier, exc.code, exc.detail)


class Refused(Exception):
    def __init__(self, code, detail):
        self.code, self.detail = code, detail


async def ready(builder, auth, reply):
    """The chat's session and folder, or the reason why nothing can be taken back in it now."""
    here = await chat(builder.pool, auth, reply.conversation)
    if str(here['project_id']) != reply.project:
        name = await builder.pool.fetchval('SELECT name FROM projects WHERE id=$1 AND user_id=$2', uuid.UUID(reply.project), auth.owner)
        raise Refused('other_project', f'This chat works in another project now. Open "{name or "the other project"}" here, then press again.')
    if here['is_archived']:
        from .store import ARCHIVED
        raise Refused('project_archived', ARCHIVED)
    if await running(builder.pool, auth, reply):
        raise Refused('reply_running', changes.RUNNING)
    row = await builder.store.mode(auth, reply.conversation)
    root = builder.registered_workspace(auth, row)
    if root is None:
        raise Refused('other_project', 'The folder of this project is not there.')
    return row, root


def out_of_space(exc):
    return getattr(exc, 'code', '') == 'version_disk_space' or getattr(exc, 'errno', None) == 28


def shaped(identifier, approval, result):
    """The receipt of a going back in the form of these buttons."""
    status = result.get('status')
    state = 'completed' if status == 'completed' else 'unknown' if status not in ('refused', 'failed', 'stopped') else 'failed'
    return {'approval_id':identifier, 'state':'allowed', 'result_ref':approval, 'execution_state':state,
            'result':{'status':status, 'detail':result.get('detail') or '', 'files':[], **({'error':result['error']} if result.get('error') else {})}}


async def before(builder, auth, reply, identifier):
    """Everything as it was before this reply. Names what others changed since, which would go too."""
    pool = builder.pool
    try:
        row, root = await ready(builder, auth, reply)
    except Refused as exc:
        raise ExecutionError(exc.code, 409, exc.detail) from None
    point = await pool.fetchval("""SELECT id FROM builder_checkpoints WHERE lane=$1 AND owner=$2 AND project_id=$3 AND turn_id=$4""",
                                auth.lane, auth.owner, uuid.UUID(reply.project), reply.turn)
    if not point:
        missing()
    from .display import restore_lines
    from .restore import left, preview
    summary = await preview(builder.store, auth, row, root, point, named=True)
    somebody, command, chats = summary.pop('not_bobs', ([], [], {}))
    lines = []
    if somebody:
        lines.append(f'Somebody else changed these since, and that goes too: {listed(map(label, somebody), 8)}.')
    if chats:
        titles = {r['id']:r['title'] for r in await pool.fetch('SELECT id,title FROM conversations WHERE id=ANY($1::uuid[])', list(set(chats.values())))}
        for chat in dict.fromkeys(chats.values()):
            lines.append(f'Changed in the chat "{titles.get(chat) or "without a name"}", and that goes too: '
                         f'{listed([label(p) for p in sorted(chats) if chats[p] == chat], 8)}.')
    if command:
        lines.append(f'Changed while a command of Bob ran: {listed(map(label, command), 8)}. If you wrote in one at that moment, that goes too.')
    # Said above in other words, and more exactly.
    summary = {k:v for k, v in summary.items() if k not in ('foreign_count', 'other_changes')}
    # `names` is what others made. What only a command of this chat touched is Bob's work as far as anybody knows.
    return {'schema_version':1, 'kind':'before', 'approval_id':identifier, 'conversation_id':reply.conversation, 'id':identifier,
            **left(somebody, chats), 'command':left(command, []),
            'display':{'title':'Go back to before this reply?', 'lines':[*lines, *restore_lines(summary)], 'scope':'This project only.'}}


async def go_before(builder, auth, reply, identifier, args):
    """The person's own way back: the same step as Bob's checkpoint_restore, decided by this press."""
    from .restore import preview
    row, root = await ready(builder, auth, reply)
    point = await builder.pool.fetchval("""SELECT id FROM builder_checkpoints WHERE lane=$1 AND owner=$2 AND project_id=$3 AND turn_id=$4""",
                                        auth.lane, auth.owner, uuid.UUID(reply.project), reply.turn)
    if not point:
        missing()
    detail = {'operation':'checkpoint_restore', 'path':'this project', 'restore':await preview(builder.store, auth, row, root, point),
              'workspace':str(root)}
    name, now = uuid.uuid4().hex, time.time()
    await builder.pool.execute("""INSERT INTO builder_approvals(id,lane,owner,conversation_id,project_id,session_id,turn_id,kind,mode,summary,
            detail,payload,expires_at,state,session_until,decision_key,decision_hash)
        VALUES($1,$2,$3,$4,$5,$6,$7,'edit',$8,'checkpoint_restore',$9::jsonb,$10::jsonb,$11,'allowed',$12,$13,$14)""",
        name, auth.lane, auth.owner, row['conversation_id'], row['project_id'], row['session_id'], 'back-' + name, row['mode'], canonical(detail),
        canonical({'operation':'checkpoint_restore', 'args':{'checkpoint_id':point}, 'reply':'back-' + name, 'undo':{'of':reply.id, 'pressed':identifier}}),
        min(now + 600, row['session_until']), row['session_until'], args['request_key'], digest(args))
    result = await builder.execute(auth, await builder.store.approval(auth, name))
    return shaped(identifier, name, result)


async def keep_answer(builder, auth, identifier, key, args):
    """The third answer of a card: go back, but leave alone what Bob did not surely make."""
    row = await builder.store.approval(auth, key)
    kept = (decoded(row['detail']).get('restore') or {}).get('keep')
    if not kept:
        missing()
    if row['state'] == 'pending' and not row['decision_key']:
        await builder.pool.execute("""UPDATE builder_approvals SET payload=jsonb_set(payload,'{args,keep}','true') WHERE id=$1
            AND state='pending' AND decision_key IS NULL""", key)
    elif not decoded(row['payload'])['args'].get('keep'):
        raise ExecutionError('idempotency_conflict', 409)
    answer = await builder.approve(auth, {**args, 'approval_id':key})
    result = answer.get('result') or {}
    return {**answer, 'approval_id':identifier, 'result':{**result, 'files':[]}}


class Press:
    def __init__(self, builder, auth, args, key, n, back):
        self.builder, self.auth, self.args, self.key, self.n, self.back = builder, auth, args, key, n, back
        self.pool, self.id, self.began = builder.pool, uuid.uuid4().hex, False

    async def run(self):
        from .version_lock import project_lock
        reply = await one(self.builder, self.auth, self.key)
        await ready(self.builder, self.auth, reply)
        async with AsyncExitStack() as stack:
            try:
                async with asyncio.timeout(PATIENCE):
                    await stack.enter_async_context(project_lock(self.auth.lane, self.auth.owner, uuid.UUID(reply.project)))
            except TimeoutError:
                raise Refused('project_busy', BUSY) from None
            return await self.under_lock()

    async def under_lock(self):
        auth = self.auth
        # Nobody else writes in this project now: a press that still says "running" was cut off by a restart.
        reply = await one(self.builder, auth, self.key)
        await self.pool.execute("""UPDATE builder_approvals SET execution_state='unknown' WHERE lane=$1 AND owner=$2 AND conversation_id=$3
            AND summary=$4 AND execution_state='running'""", auth.lane, auth.owner, uuid.UUID(reply.conversation), UNDO)
        reply = await one(self.builder, auth, self.key)
        row, root = await ready(self.builder, auth, reply)
        # The same press twice: the second one waited for the lock and finds the answer of the first.
        again = await self.pool.fetchrow("""SELECT * FROM builder_approvals WHERE lane=$1 AND owner=$2 AND conversation_id=$3
            AND decision_key=$4 AND summary=$5""", auth.lane, auth.owner, row['conversation_id'], self.args['request_key'], UNDO)
        if again and again['execution_state'] != 'unknown':
            return answered(again)
        tracks = [t for t in reply.seen if self.n is None or t.n == self.n]
        if self.n is not None and not tracks:
            missing()
        if reply.gone or reply.store is None:
            old = time.time() - reply.last > KEPT_DAYS * 86400
            raise Refused('too_old', 'The copies are no longer kept (30 days).') if old else Refused('damaged', 'The saved copies are damaged.')
        if tracks and all(t.lost for t in tracks):
            raise Refused('nothing_kept', 'No copy was kept.')
        git = {} if self.n is not None else reply.git_dead if self.back else reply.git
        if not git and not any(t.dead if self.back else t.live for t in tracks):
            raise Refused('nothing_to_undo', 'This is already there again.' if self.back else 'This is already taken back.')
        later = {} if self.back else await after_it(self.pool, auth, reply)
        try:
            way, make, drop, change = await asyncio.to_thread(self.plan, reply, root, later, git)
        except Exception as exc:
            if out_of_space(exc):
                raise Refused('no_space', NO_SPACE) from None
            if getattr(exc, 'code', '') in ('checkpoint_damaged', 'history_git_failed', 'history_special_file', 'invalid_history_commit'):
                raise Refused('damaged', 'The saved copies are damaged.') from None
            if getattr(exc, 'code', '') == 'builder_preimage_changed':
                raise Refused('project_busy', 'A file was being written in this moment. Try again.') from None
            raise
        return await self.write(reply, row, root, way, make, drop, change)

    def plan(self, reply, root, later, git):
        way = Way(reply.store, root, reply, back=self.back, n=self.n, later=later)
        self.git, self.git_stays = {}, []
        if git:
            private = Private.project(self.auth.lane, self.auth.owner, reply.project)
            here = private.take(root, list(git))
            for unit, pairs in git.items():
                if here[unit] is None or any(private.differs(a[1], b[0]) for a, b in zip(pairs, pairs[1:])) or private.differs(here[unit], pairs[-1][1]):
                    if here[unit] is None or private.differs(here[unit], pairs[0][0]):
                        self.git_stays.append(unit)
                        continue
                self.git[unit] = [here[unit], pairs[0][0], private.differs(here[unit], pairs[0][0])]
            self.private = private
        while self.keep_last_copies(way, git):
            pass
        raws = way.keep_ready()
        make, drop = way.folder_plan(reply.dead_folders if self.back else reply.folders, self.n is not None)
        # Kept before the first file is touched, so that a press which is cut off can be finished or brought back.
        change = changes.write_down(reply.store, self.id, [event for event, _ in way.done.values()], raws,
                                    {'new':make, 'gone':drop}, self.git)
        return way, make, drop, {'at':round(time.time(), 3), **change}

    def keep_last_copies(self, way, git):
        """What was moved and cannot go back to its old place stays in the new one."""
        texts = lambda copy: {item[0] for item in (self.private.content(copy) or {'files':{}})['files'].values() if item[2]}
        if away := {sha for unit in self.git_stays for sha in texts(git[unit][0][0])}:
            way.settle(away)
        homeless = away | way.missing().keys()
        found = [unit for unit, (here, target, _) in self.git.items() if homeless and not is_history(unit) and (texts(here) - texts(target)) & homeless]
        for unit in found:
            del self.git[unit]
            self.git_stays.append(unit)
        return bool(found)

    async def write(self, reply, row, root, way, make, drop, change):
        auth, builder = self.auth, self.builder
        payload = {'operation':UNDO, 'args':{}, 'reply':reply.reply, 'change':change,
                   'undo':{'of':reply.id, 'back':self.back, 'pressed':self.args['approval_id'], **({'n':self.n} if self.n is not None else {})}}
        now = time.time()
        await self.pool.execute("""INSERT INTO builder_approvals(id,lane,owner,conversation_id,project_id,session_id,turn_id,kind,mode,summary,
                detail,payload,expires_at,state,session_until,execution_state,execution_until,decision_key,decision_hash)
            VALUES($1,$2,$3,$4,$5,$6,$7,'edit',$8,$9,'{}',$10::jsonb,$11,'allowed',$12,'running',$11,$13,$14)""",
            self.id, auth.lane, auth.owner, row['conversation_id'], row['project_id'], row['session_id'], 'undo-' + self.id, row['mode'], UNDO,
            canonical(payload), now + 120, row['session_until'], self.args['request_key'], digest(self.args))
        self.began = False
        failed = {}
        try:
            async with builder.dispatch_scope(auth, {'conversation_id':row['conversation_id'], 'project_id':row['project_id']}, row, root):
                await self.send(root, row, way.operations(make, failed), failed)
                await self.send(root, row, way.put_back(failed), {})
                private = [n for n in self.git]
                for unit in private:
                    await self.history(root, row, unit, failed)
                await self.send(root, row, ((None, op) for op in self.removals(root, drop)), {})
        except BaseException as exc:
            if not self.began:
                await self.pool.execute('DELETE FROM builder_approvals WHERE id=$1', self.id)
                code = getattr(exc, 'code', '')
                if code == 'builder_session_expired' or code.startswith('workflow') or code in ('project_busy', 'writer_busy'):
                    raise Refused('project_busy', BUSY) from None
                raise
            result = {'status':'unknown', 'detail':CUT_OFF[self.back], 'files':[], 'error':{'code':'builder_outcome_unknown'}}
            await self.pool.execute("UPDATE builder_approvals SET execution_state='unknown',result=$2::jsonb WHERE id=$1", self.id, canonical(result))
            if not isinstance(exc, Exception):
                raise
            log.warning('Undo was cut off (%s)', getattr(exc, 'code', type(exc).__name__))
            return {'approval_id':self.args['approval_id'], 'state':'allowed', 'result_ref':self.id, 'execution_state':'unknown', 'result':result}
        for n in failed:
            if n in way.done:
                del way.done[n]
                way.stays[n] = 'moment'
            elif n in self.git:
                self.git_stays.append(n)
        result = self.words(reply, way)
        for event, _ in way.done.values():
            for path in {event['path'], event.get('from', event['path'])}:
                seen.forget(seen.key(auth, row, path))
        skip, git_skip = sorted(n for n in failed if isinstance(n, int)), sorted(n for n in failed if isinstance(n, str))
        done = await self.pool.fetchrow("""UPDATE builder_approvals SET execution_state='completed',result=$2::jsonb,
            payload=jsonb_set(payload,'{undo}',payload->'undo'||$3::jsonb) WHERE id=$1 RETURNING *""", self.id, canonical(result),
            canonical({**({'skip':skip} if skip else {}), **({'git_skip':git_skip} if git_skip else {})}))
        return answered(done)

    async def history(self, root, row, unit, failed):
        """A Git history or a secret file goes back whole or not at all."""
        def parts(target, **more):
            return self.private.writes(root, unit, target, **more)
        here, target, _ = self.git[unit]
        for part in await asyncio.to_thread(parts, target):
            await self.send(root, row, ((unit, {**op, 'private':True}) for op in part), failed)
        if unit in failed:
            now = (await asyncio.to_thread(self.private.take, root, [unit]))[unit]
            if now is not None and not self.private.differs(now, target):
                del failed[unit]
                return
            # Somebody wrote in it in this moment. Our part goes, theirs stays.
            for part in await asyncio.to_thread(parts, here, only=target):
                await self.send(root, row, ((unit, {**op, 'private':True}) for op in part), {})

    @staticmethod
    def removals(root, drop):
        """The folders that the reply made, from the inside out. One in which something else lies stays."""
        going = set()
        for folder in drop:
            try:
                inside = {folder + '/' + name for name in os.listdir(os.path.join(root, folder))}
                info = os.lstat(os.path.join(root, folder))
            except OSError:
                continue
            if inside <= going:
                going.add(folder)
                yield dict(action='remove', path=folder, before={'kind':'directory', 'identity':[info.st_dev, info.st_ino]})

    async def send(self, root, row, operations, failed):
        groups = changes.batches(operations)
        while (batch := await asyncio.to_thread(next, groups, None)):
            batch = [(n, op) for n, op in batch if n is None or n not in failed]
            if not batch:
                continue
            self.began = True
            result = await self.builder.worker_for_task(self.auth, root, 'checkpoint_restore', {'operations':[op for _, op in batch]}, row)
            for index in result.get('skipped', {}):
                failed[batch[int(index)][0]] = True
            if result.get('error') or result.get('exit_code') or result.get('status') == 'stopped' or 'applied' not in result:
                raise ExecutionError((result.get('error') or {}).get('code') or 'invalid_builder_receipt', 503)
            await self.pool.execute("UPDATE builder_approvals SET execution_until=$2 WHERE id=$1", self.id, time.time() + 120)
        failed.pop(None, None)

    def words(self, reply, way):
        """The sentence for the person, and one for each file."""
        # A file is called by the name under which the person finds it now.
        path_of = {t.n:label(t.name) for t in reply.tracks} | {n:label(event['path']) for n, (event, _) in way.done.items()}
        path_of |= {t.n:label(changes.joined(t.dead if self.back else t.live)[-1][2]) for t in way.tracks if t.n in way.stays and (self.back or WHY[way.stays[t.n]] in GONE)}
        done = [(n, how) for n, (_, how) in sorted(way.done.items())]
        merged = [path_of[n] for n, how in done if how == 'other_lines']
        stays = [(path_of[n], WHY[reason]) for n, reason in sorted(way.stays.items())]
        by_command = [path_of[t.n] for t in sorted(way.tracks, key=lambda t: t.n) if t.n in way.done and way.done[t.n][1] != 'already' and any(e['by'] == 'command' for e in t.own)]
        text, count = [], len(done)
        went = [u for u, pair in self.git.items() if u not in self.git_stays and pair[2]]
        files = 'file is' if count == 1 else 'files are'
        if count and not self.back:
            text.append(f'{path_of[done[0][0]]} is gone again, as it was before this reply.' if count == 1 and not stays and not way.done[done[0][0]][0]['after'] else
                        f'{path_of[done[0][0]]} is back as it was.' if count == 1 and not merged and not stays else
                        f'{count} {files} back as they were.' if count > 1 and not merged and not stays else f'{count} {files} back.')
        elif count:
            text.append(f'{count} {files} changed again.')
        elif stays and not went:
            text.append('Nothing was brought back.' if self.back else 'Nothing was taken back.')
        if merged:
            text.append(f"In {listed(merged, 8)} Bob's lines are there again beside the newer ones." if self.back else
                        f"In {listed(merged, 8)} only Bob's lines went back, the newer lines stay.")
        by_reason = {}
        for name, reason in stays:
            by_reason.setdefault(reason, []).append(name)
        for reason, names in by_reason.items():
            one = len(names) == 1
            if self.back and reason == WHY['old_name']:
                reason = 'something else has the name now that it had after this reply'
            text.append(f'{listed(names, 8)} {"is" if one else "are"} gone already.' if reason in GONE else
                        f'{listed(names, 8)} {"stays" if one else "stay"}: {reason if one else plural(reason)}.')
        if by_command and not self.back:
            text.append(f'A command changed {listed(by_command, 8)}. If you wrote in {"it" if len(by_command) == 1 else "them"} at that moment, Bring it back returns it.')
        for units, say, stay in ((went, 'again as {} after this reply' if self.back else 'back as {}', False), (self.git_stays, 'not touched: {} changed since', True)):
            was = 'it' if stay else 'it was'
            if any(map(is_history, units)):
                text.append(f'The Git history is {say.format(was)}.')
            if any(map(is_secret, units)):
                text.append(f'A secret file is {say.format(was)}.')
            if names := reply.named(units):
                text.append(f'{names[0]} is {say.format(was)}.' if len(names) == 1 else f'{listed(names, 20)} are {say.format("they" if stay else "they were")}.')
        if not self.back and self.n is None and (bare := [label(t.name) for t in reply.seen if t.lost]):
            text.append(f'{listed(bare, 8)} cannot come back: no copy was kept.')
        if reply.git_note and not self.back:
            text.append(TOO_LARGE)
        each = {'undo':{'back':'Taken back.', 'already':'Taken back.', 'other_lines':"Only Bob's lines went back."},
                'back':{'back':'', 'already':'', 'other_lines':"Bob's lines are there again beside the newer ones."}}['back' if self.back else 'undo']
        files = [{'n':n, 'state':'changed' if self.back else 'undone', 'text':each[how]} for n, how in done]
        files += [{'n':n, 'state':'undone' if self.back else 'stays', 'text':'Stays deleted.' if WHY[reason] in GONE else f'Stays: {WHY[reason]}.'}
                  for n, reason in way.stays.items()]
        return {'status':'completed', 'detail':' '.join(text) or ('This is already there again.' if self.back else 'This is already taken back.'),
                'files':sorted(files, key=lambda f: f['n'])[:IN_REPLY]}
