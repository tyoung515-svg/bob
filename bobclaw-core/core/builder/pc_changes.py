"""What Bob changed in folders on the owner's PC, reply by reply, out of the steps the PC reported.

Names and numbers only. The texts and the way back lie in the PC app's own notes.
"""
import uuid

from core.execution.store import decoded
from .changes import IN_LIST, IN_REPLY, KEPT_DAYS

OPERATIONS = ['pc.write', 'pc.edit', 'pc.files', 'pc.run']
BY_COMMAND = 'Changed by a command on the PC. Bob cannot undo this.'
MARK = 'r'  # A request key that Bob made for a step of a reply: r-<reply>-<random>


def step_key(reply):
    """The key of a PC step that says which reply it belongs to."""
    if not reply:
        return uuid.uuid4().hex
    return f'{MARK}-{reply[:80]}-{uuid.uuid4().hex}'


def reply_of(key):
    parts = str(key).split('-')
    return '-'.join(parts[1:-1]) if parts[0] == MARK and len(parts) > 2 and len(parts[-1]) == 32 else None


async def mark(pool, auth, conversation):
    return await pool.fetchval("""SELECT md5(coalesce(string_agg(r.id||r.state,',' ORDER BY r.id),'')) FROM pc_requests r
        JOIN pc_tasks t ON t.id=r.task_id WHERE t.lane=$1 AND t.owner=$2 AND t.conversation_id=$3::uuid AND r.operation=ANY($4::text[])""",
        auth.lane, auth.owner, str(conversation), OPERATIONS)


def lines(text):
    return len((text or '').splitlines())


def joined(folder, name):
    sep = '\\' if '\\' in folder else '/'
    return folder.rstrip('/\\') + sep + name


def files_of(row):
    """[(path, from, what, added, removed, by)] of one step."""
    args, result = decoded(row['args']) or {}, decoded(row['result']) or {}
    result = result if isinstance(result, dict) else {}
    if row['operation'] == 'pc.run':
        listed = result.get('changed') if isinstance(result.get('changed'), list) else []
        known = {'new', 'changed', 'deleted'}
        return [(str(f['path'])[:1000], None, f['what'] if f.get('what') in known else 'changed', None, None, 'command')
                for f in listed[:20] if isinstance(f, dict) and f.get('path')]
    if row['state'] != 'done':
        return []
    if row['operation'] == 'pc.files':
        paths = args.get('paths') if isinstance(args.get('paths'), list) else []
        done = []
        for path in map(str, paths):
            name = args.get('name') or path.replace('\\', '/').rstrip('/').rpartition('/')[2]
            folder = args.get('to') or path[:len(path.rstrip('/\\')) - len(path.replace('\\', '/').rstrip('/').rpartition('/')[2])]
            if args.get('action') == 'delete':
                done.append((path, None, 'deleted', None, None, 'bob'))
            else:
                done.append((joined(folder, name), path, 'moved' if args.get('action') == 'move' else 'new', None, None, 'bob'))
        return done
    path = str(result.get('path') or args.get('path') or '')
    if row['operation'] == 'pc.write':
        new = not args.get('preimage_sha256')
        return [(path, None, 'new' if new else 'changed', lines(args.get('content')) if 'content' in args and new else None, 0 if new else None, 'bob')]
    edits = args.get('edits') or ([args] if 'new' in args else [])
    return [(path, None, 'changed', *([sum(lines(edit.get(k)) for edit in edits) if edits else None for k in ('new', 'old')]), 'bob')]


async def replies(pool, auth, conversation, working, *, limit=IN_LIST):
    rows = await pool.fetch("""SELECT r.id,r.operation,r.args,r.request_key,r.state,r.created_at,r.receipt#>'{payload,result}' AS result
        FROM pc_requests r JOIN pc_tasks t ON t.id=r.task_id WHERE t.lane=$1 AND t.owner=$2 AND t.conversation_id=$3::uuid
        AND r.operation=ANY($4::text[]) AND r.request_key LIKE 'r-%' AND r.state NOT IN ('pending','denied','expired')
        AND (r.operation<>'pc.run' OR r.receipt#>'{payload,result,changed}' IS NOT NULL) AND r.created_at>extract(epoch FROM now())-$5
        ORDER BY r.created_at DESC LIMIT 1000""", auth.lane, auth.owner, str(conversation), OPERATIONS, KEPT_DAYS * 86400)
    found = {}
    for row in reversed(rows):
        reply = reply_of(row['request_key'])
        if reply:
            found.setdefault(reply, []).append(row)
    done = []
    for reply, steps in found.items():
        files, more = {}, 0
        for row in steps:
            result = decoded(row['result'])
            for path, source, what, added, removed, by in files_of(row):
                old = files.pop(path, None)
                if old:
                    what = 'new' if old['what'] == 'new' and what == 'changed' else what
                    added, removed = (None if a is None or b is None else a + b for a, b in ((old['added'], added), (old['removed'], removed)))
                    by = 'command' if 'command' in (by, old['by']) else 'bob'
                files[path] = {'path':path, 'from':source, 'what':what, 'type':'text', 'added':added, 'removed':removed, 'by':by,
                               'state':'changed', 'text':BY_COMMAND if by == 'command' else '', 'step':row['id']}
            if row['operation'] == 'pc.run' and isinstance(result, dict) and type(result.get('changed_total')) is int:
                more += max(0, result['changed_total'] - len(result['changed']))
        if not files:
            continue
        count, running = len(files) + more, reply in working
        total = lambda key: sum(f[key] or 0 for f in files.values())
        shown = [{'n':n, **file} for n, file in enumerate(files.values())][:limit]
        done.append({'id':steps[0]['id'], 'reply':reply, 'at':steps[0]['created_at'], 'where':'pc', 'running':running, 'state':'changed',
                     'line':f'{count} file{"" if count == 1 else "s"} changed on the PC' + (' so far' if running else ''), 'count':count,
                     'added':total('added'), 'removed':total('removed'), 'undo':None, 'back':None, 'before':None,
                     'why_not':'Undo this on the PC.', 'notes':[], 'files':shown, 'more':max(0, count - len(shown))})
    return done


async def one(pool, auth, identifier):
    conversation = await pool.fetchval("""SELECT t.conversation_id FROM pc_requests r JOIN pc_tasks t ON t.id=r.task_id
        WHERE r.id=$3 AND t.lane=$1 AND t.owner=$2""", auth.lane, auth.owner, identifier)
    if conversation is None or auth.token_type == 'agent':
        return None
    from .undo import active, revision
    for reply in await replies(pool, auth, conversation, await active(pool, auth, conversation), limit=IN_REPLY):
        if reply['id'] == identifier:
            return {'schema_version':1, 'kind':'change', 'conversation_id':str(conversation), 'project':None,
                    'revision':await revision(pool, auth, conversation), 'replies':[reply], 'more':0}
    return None
