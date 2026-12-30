"""What each reply of a chat did to the files of its project, and the way back.

Every step that changes files keeps the old and the new text of each file in the project's
version store (refs/changes/<step id>). A reply is taken back by merging: only its own lines
go, what somebody else wrote since stays. Taking back is a step of its own, so it can be
taken back too ("Bring it back").

The form of the answers is CHANGES-FORM.md. No model is asked anywhere in here.
"""
import base64
from collections import Counter, OrderedDict
import hashlib
import json
import logging
import os
from pathlib import Path
import tempfile
import time

from core.execution.models import ExecutionError, canonical
from core.execution.store import decoded
from core.portal_resources import ResourceError, safe_open
from .private_copies import NOTES, Private, TOO_LARGE, is_history, is_secret
from .version_paths import checked_file, mode, parts, stamp
from .versions import MAX_FILE, Versions, image, label, listed, reserve

log = logging.getLogger(__name__)
UNDO = 'changes_undo'
FILE_STEPS = ('fs_write', 'fs_edit', 'fs_delete', 'fs_move')
STEPS = (*FILE_STEPS, 'shell_run', 'checkpoint_restore')
MERGE = 2 * 1024 * 1024  # above this a file goes back whole or not at all
COUNTED = 8 * 1024 * 1024  # of one step: the text in which lines are counted
SHOWN, SHOWN_LINES, PICTURE = 200 * 1024, 4000, 1024 * 1024
REPLIES, IN_LIST, IN_REPLY = 50, 20, 500
KEPT_DAYS, KEPT_REPLIES = 30, 20
PATIENCE = 10  # seconds that a press waits for another step in the project
PICTURES = {'.png':'image/png', '.jpg':'image/jpeg', '.jpeg':'image/jpeg', '.gif':'image/gif', '.webp':'image/webp'}
INDEXES, TEXTS, COUNTS = OrderedDict(), OrderedDict(), OrderedDict()  # Content never changes under its name.

RUNNING = 'Bob is still working on this reply. Wait until he is done, or press Stop.'
CUT = 'A step was cut off. Bob cannot say what it changed.'
NOT_SEEN = 'A command ran without a saved version. Bob cannot say what it changed.'
CUT_OFF = {False:'Undo was cut off. Some files may be back already. Press Undo again to finish.',
           True:'This was cut off. Some files may be there again already. Press Bring it back again to finish.'}
WHY = {'same_lines':'somebody changed the same lines since', 'changed':'somebody changed it since',
       'later_reply':'a later reply changed the same lines', 'gone':'it was deleted since',
       'moved':'it was moved since', 'away':'it was gone already', 'old_name':'something else has its old name now',
       'only':'it holds the only copy of text that is not back in its place',
       'taken':'something else has this name now', 'moment':'somebody changed it in this moment', 'lost':'no copy was kept'}
NOW = {'other_lines':"Changed since in other places. Undo takes back only Bob's lines.",
       'same_lines':'Somebody changed the same lines since. Undo leaves this file as it is.',
       'changed':'Somebody changed this file since. Undo leaves it as it is.',
       'later_reply':'A later reply changed the same lines. Undo that reply first.',
       'gone':'This file was deleted since. Undo leaves it deleted.',
       'moved':'This file was moved since. Undo leaves it there.',
       'away':'This file is gone already.',
       'old_name':'Something else has its old name now. Undo leaves it here.',
       'only':'This file holds the only copy of text that cannot go back to its place. Undo leaves it.',
       'taken':'Something else has this name now. Undo leaves it as it is.'}


def keep(cache, key, value, size):
    cache.pop(key, None)
    cache[key] = value
    while len(cache) > size:
        cache.popitem(last=False)
    return value


# ---------------------------------------------------------------- what a step did

def side(raw, run, raws):
    sha = hashlib.sha256(raw).hexdigest()
    raws[sha] = raw
    return {'sha':sha, 'oid':Versions.blob_id(raw), 'size':len(raw), 'mode':0o755 if run & 0o111 else 0o644}


def is_text(*raws):
    return not any(raw and b'\0' in raw[:8192] for raw in raws)


def counted(old, new):
    """How many lines came and went, or nothing for what is not text."""
    from .textedit import _changes
    if not is_text(old, new):
        return None, None
    old, new = ((raw or b'').decode('utf-8', 'replace').splitlines(True) for raw in (old, new))
    changes = [c for c in _changes(old, new) if c[0] != 'equal']
    return sum(d - c for _, _, _, c, d in changes), sum(b - a for _, a, b, _, _ in changes)


def entry(path, before, after, raws, *, source=None, by='bob'):
    item = {'path':path, 'before':before, 'after':after, 'by':by, 'added':None, 'removed':None, 'type':'other'}
    if source and source != path:
        item['from'] = source
    if Path(path).suffix.lower() in PICTURES:
        item['type'] = 'picture'
        return item
    texts = [raws.get(s['sha']) if s else b'' for s in (before, after)]
    if None not in texts:
        item['added'], item['removed'] = counted(*texts)
        if item['added'] is not None:
            item['type'] = 'text'
    elif before and after and before['sha'] == after['sha']:
        item.update(added=0, removed=0, type='text')
    return item


def look(root, path):
    """The file as it is now with its bytes, None when nothing has this name, or 'other' for anything but a plain file."""
    *folder, name = parts(path)
    try:
        with safe_open(root, folder, directory=True) as (fd, _, info):
            found = os.stat(name, dir_fd=fd, follow_symlinks=False)
            if found.st_size > MAX_FILE:
                return 'other', None
            checked_file(found, info.st_dev)
            with os.fdopen(os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd), 'rb') as stream:
                opened = os.fstat(stream.fileno())
                raw = stream.read(MAX_FILE + 1)
                if stamp(os.fstat(stream.fileno())) != stamp(opened):
                    return 'other', None
    except (FileNotFoundError, NotADirectoryError):
        return None, None
    except ResourceError as exc:
        return (None if exc.status == 404 else 'other'), None
    except (OSError, ExecutionError):
        return 'other', None
    return {'kind':'file', 'stamp':stamp(opened), 'sha256':hashlib.sha256(raw).hexdigest(), 'mode':mode(opened)}, raw


def missing_folders(root, path):
    folders = ['/'.join(path.split('/')[:n]) for n in range(1, path.count('/') + 1)]
    return [folder for folder in folders if not os.path.isdir(os.path.join(root, folder))]


def of_edit(root, operation, args, preimage, after):
    """The change that one write, edit or delete is about to make. Called under the project lock, before anything is written."""
    from .textedit import apply_edit
    raws, path = {}, args['path']
    now, raw = look(root, path)
    if now == 'other':
        info = os.lstat(os.path.join(root, path))
        return [{'path':path, 'before':{'size':info.st_size}, 'after':None, 'by':'bob', 'added':None, 'removed':None,
                 'type':'other', 'lost':True}], raws, []
    expected = preimage['sha256'] if isinstance(preimage, dict) else preimage
    if (now and now['sha256']) != expected:
        raise ExecutionError('builder_preimage_changed', 409)
    before = side(raw, now['mode'], raws) if now else None
    if operation == 'fs_delete':
        return [entry(path, before, None, raws)], raws, []
    if operation == 'fs_write':
        text = args['content']
    else:
        text = raw.decode('utf-8')
        for edit in args.get('edits') or [args]:
            text = apply_edit(text, edit)
    new = side(text.encode('utf-8', 'replace'), 0o644, raws)
    if after and new['sha'] != after:
        raise ExecutionError('builder_preimage_changed', 409)
    return [entry(path, before, new, raws)], raws, missing_folders(root, path)


def saved_side(item):
    return {'sha':item['sha256'], 'oid':item['oid'], 'size':item['stamp'][2], 'mode':item['mode']}


def of_move(manifest, root, args):
    """Every file of a move, out of the version that was made just before it."""
    path, to = args['path'], args['to']
    files = []
    for name, item in manifest['entries'].items():
        if item['kind'] == 'file' and (name == path or name.startswith(path + '/')):
            same = saved_side(item)
            files.append({'path':to + name[len(path):], 'from':name, 'before':same, 'after':same, 'by':'bob', 'added':0, 'removed':0,
                          'type':'picture' if Path(name).suffix.lower() in PICTURES else 'text'})
    folders = [name for name, item in manifest['entries'].items()
               if item['kind'] == 'directory' and (name == path or name.startswith(path + '/'))]
    return files, {'new':[*missing_folders(root, to), *(to + name[len(path):] for name in folders)], 'gone':folders}


def moves(rows, raws):
    """{new name: old name} of the files that a command only moved, also when it changed some of their lines.

    Told apart, a deleted and a new file could go back one without the other, and the text would be nowhere."""
    gone = {path:a for path, a, b, lost in rows if a and not b and not lost}
    new = {path:b for path, a, b, lost in rows if b and not a and not lost}
    name, found, places = lambda path: path.rpartition('/')[2], {}, {}
    for path, b in new.items():
        places.setdefault(b['sha'], []).append(path)
    for old, a in list(gone.items()):
        free = places.get(a['sha'], [])
        path = next((p for p in free if name(p) == name(old)), free[0] if free and a['size'] else None)
        if path:
            free.remove(path)
            del gone[old], new[path]
            found[path] = old
    if 0 < len(gone) * len(new) <= 10000:
        def rows_of(s):
            raw = raws.get(s['sha'])
            return Counter(raw.splitlines()) if raw and is_text(raw) else None
        before, after = {p:rows_of(s) for p, s in gone.items()}, {p:rows_of(s) for p, s in new.items()}
        alike = [((x & y).total() / max(x.total(), y.total()), name(old) == name(path), old, path)
                 for old, x in before.items() for path, y in after.items() if x and y]
        for much, _, old, path in sorted(alike, key=lambda p: (-p[0], -p[1], p[2], p[3])):
            if much >= .5 and path not in found and old in gone:
                del gone[old]
                found[path] = old
    return found


def between(store, old, new, by, copied=()):
    """What differs between the versions before and after a command. `copied`: what has a protected copy of its own."""
    files, wanted, room, replaced = [], [], COUNTED, set()
    before, after = old['entries'], new['entries']
    for path in sorted(before.keys() | after.keys()):
        a, b = before.get(path), after.get(path)
        if image(a) == image(b) or 'file' not in ((a or {}).get('kind'), (b or {}).get('kind')):
            continue
        a, b = (saved_side(i) if i and i['kind'] == 'file' else None for i in (a, b))
        lost = path in old['omitted'] and not a
        if lost and path in copied:
            continue  # Its copy lies beside the versions and is named there.
        if a and path in new['omitted']:
            replaced.add(path)  # A link or something very large has the name now. The version before still holds the file.
        files.append((path, a, b, lost))
        for s in (a, b):
            if s and not lost and s['size'] <= room and len(wanted) < 1000 and Path(path).suffix.lower() not in PICTURES:
                room -= s['size']
                wanted.append(s)
    raws = texts(store, wanted)
    moved, before_of = moves(files, raws), {path:a for path, a, *_ in files}
    away = set(moved.values())
    done = [{**entry(path, before_of[moved[path]] if path in moved else a, b, raws, source=moved.get(path), by=by), **({'lost':True} if lost else {}),
             **({'replaced':True, 'added':None, 'removed':None} if path in replaced else {})}
            for path, a, b, lost in files if path not in away]
    # Too large for a version: named, but there is no copy.
    known = {path for path, *_ in files}
    for path in sorted(old.get('uncovered', {}).keys() | new.get('uncovered', {}).keys()):
        a, b = old.get('uncovered', {}).get(path), new.get('uncovered', {}).get(path)
        reason = new['omitted'].get(path, old['omitted'].get(path))
        if a != b and path not in known and path not in copied and reason and path.rpartition('/')[2].casefold() not in NOTES and (
                ['directory', 'incomplete'] not in (a, b) or None in (a, b)):
            size = lambda evidence: evidence and {'size':evidence[1] if evidence[0] == 'file' else 0}
            done.append({'path':'a secret file' if is_secret(path) else path, 'before':size(a), 'after':size(b), 'by':by, 'added':None, 'removed':None, 'type':'other', 'lost':True})
    folders = lambda x, y: [p for p, i in x.items() if i['kind'] == 'directory' and y.get(p, {}).get('kind') != 'directory']
    return done, {'new':folders(after, before), 'gone':folders(before, after)}


# ---------------------------------------------------------------- the store

def write_down(store, step, files, raws, folders, git=None, **more):
    """Keep the change of one step. Returns the few facts that go into the database."""
    index = {'v':1, 'files':files, 'folders':folders, **({'git':git} if git else {}), **more}
    wanted, items = OrderedDict(), []
    for file in files:
        for s in (file['before'], file['after']):
            if s and s.get('oid'):
                wanted[s['sha']] = s
    for sha, s in wanted.items():
        items.append((dict(path='files/' + sha, kind='file', mode=0o644, sha256=sha, oid=s['oid']), raws.get(sha)))
    raw = canonical(index).encode()
    items.append((dict(path='index', kind='file', mode=0o644, sha256=hashlib.sha256(raw).hexdigest()), raw))
    with store.exclusive():
        reserve(store.directory, 2 * sum(len(r) for r in raws.values()) + 2 * len(raw))
        if not store.repo.exists():
            store.initialize_repo()
        commit = store.commit_records(iter(items), [], 'Builder change', {}, record_ids=True)
        store.git('update-ref', 'refs/changes/' + step, commit)
        generation = store.generation()
    oid = Versions.blob_id(raw)
    keep(INDEXES, oid, index, 400)
    total = lambda key: sum(f[key] or 0 for f in files)
    return {'index':oid, 'count':len(files), 'added':total('added'), 'removed':total('removed'),
            **({'generation':generation} if generation else {}), **({'git':True} if git else {})}


def not_kept(files):
    """When the store could not take the texts: at least the names."""
    return {'lost':[{'path':label(f['path']), 'what':what_of(f['before'], f['after'], f.get('from')), 'by':f['by']} for f in files[:IN_LIST]],
            'count':len(files)}


def indexes(store, changes):
    """The file lists of these steps, those that still exist, by their id in the store."""
    asked = {c['index']:c for c in changes if c.get('index')}
    found = {oid:kept for oid in asked if (kept := INDEXES.get(oid)) is not None}  # The memory holds 400 steps, one chat can have more.
    wanted = [oid for oid, c in asked.items() if oid not in found and c.get('generation') == store.generation()]
    if wanted and store.repo.exists():
        def read(ids):
            for oid, raw in zip(ids, store.blobs(ids), strict=True):
                if Versions.blob_id(raw) == oid:
                    found[oid] = keep(INDEXES, oid, json.loads(raw), 400)
        with store.exclusive():
            try:
                read(wanted)
            except (ExecutionError, ValueError):
                for oid in wanted:
                    try:
                        read([oid])
                    except (ExecutionError, ValueError):
                        pass
    return found


def texts(store, sides):
    """The bytes of these files, by their sha256."""
    wanted = {s['sha']:s for s in sides if s and s.get('oid')}
    found = {sha:TEXTS[sha] for sha in wanted if sha in TEXTS}
    missing = [s for sha, s in wanted.items() if sha not in found]
    if missing:
        try:
            with store.exclusive():
                for s, raw in zip(missing, store.blobs(s['oid'] for s in missing), strict=True):
                    if hashlib.sha256(raw).hexdigest() != s['sha']:
                        raise ExecutionError('checkpoint_digest_conflict', 409)
                    found[s['sha']] = raw
                    if len(raw) <= 256 * 1024:
                        keep(TEXTS, s['sha'], raw, 200)
        except (ExecutionError, ValueError) as exc:
            log.warning('Kept texts could not be read (%s)', getattr(exc, 'code', type(exc).__name__))
            raise ExecutionError('checkpoint_damaged', 409, 'The saved copies are damaged.') from None
    return found


# ---------------------------------------------------------------- one reply

def what_of(before, after, source=None):
    return 'new' if not before else 'deleted' if not after else 'moved' if source else 'changed'


def same(a, b):
    if 'other' in (a, b):
        return False  # A folder, a link or a very large file is never the text of a step.
    return (a and (a.get('sha'), a.get('mode'))) == (b and (b.get('sha'), b.get('mode')))


def joined(events):
    """Changes that follow each other directly count as one: [from path, before, path, after]."""
    runs = []
    for e in events:
        if runs and same(runs[-1][3], e['before']) and runs[-1][2] == e.get('from', e['path']):
            runs[-1][2:] = e['path'], e['after']
        else:
            runs.append([e.get('from', e['path']), e['before'], e['path'], e['after']])
    return [run for run in runs if not (run[0] == run[2] and same(run[1], run[3]))]


class Track:
    """One file through all steps of a reply. `live` is what Undo takes back, `dead` what "Bring it back" does again."""
    def __init__(self, n):
        self.n, self.own, self.live, self.dead, self.maybe, self.said = n, [], [], [], [], ''

    @property
    def lost(self):
        return any(e.get('lost') for e in self.own)

    @property
    def name(self):
        """Its name after the reply. A file that is gone keeps the name under which the person knew it."""
        first, last = self.own[0], self.own[-1]
        return first.get('from', first['path']) if first['before'] and not last['after'] else last['path']

    @property
    def shown(self):
        first, last = self.own[0], self.own[-1]
        return self.lost or bool(joined(self.own)) and (bool(first['before']) or bool(last['after']))


class Reply:
    def __init__(self, steps):
        first = steps[0]
        self.id, self.reply, self.turn = first['id'], first['reply'] or first['turn_id'], first['turn_id']
        self.project, self.conversation = str(first['project_id']), str(first['conversation_id'])
        self.steps, self.at = steps, first['change'].get('at') or first['at']
        self.last = max(s['change'].get('at') or s['at'] for s in steps)
        self.tracks, self.folders, self.git, self.git_dead = [], [], {}, {}
        self.dead_folders, self.cut, self.unseen, self.gone, self.names, self.git_note = [], False, False, 0, [], ''
        self.count_gone = [0, 0, 0]
        self.flips, self.cut_folders = [], []

    def fold(self, found):
        here, own = {}, {s['id'] for s in self.steps}
        for step in sorted([*self.steps, *self.flips], key=lambda s: s['change'].get('at') or s['at']):
            change = step['change']
            if step['id'] not in own:
                self.fold_flip(found.get(change.get('index')) or {})
                continue
            if change.get('git_too_large'):
                self.git_note = TOO_LARGE
            if step['execution_state'] == 'running':
                continue
            index = found.get(change.get('index'))
            if step['summary'] == UNDO:
                if index:
                    self.fold_undo(step, index)
                continue
            if step['execution_state'] == 'unknown':
                self.cut = True
            if index is None:
                if change.get('unseen'):
                    self.unseen = True
                elif 'lost' in change:
                    for item in change['lost']:
                        track = Track(len(self.tracks))
                        track.own = [{'path':item['path'], 'before':None if item['what'] == 'new' else {}, 'after':None if item['what'] == 'deleted' else {},
                                      'by':item['by'], 'added':None, 'removed':None, 'type':'other', 'lost':True}]
                        self.tracks.append(track)
                elif change.get('index'):
                    self.gone += 1
                    for place, key in enumerate(('count', 'added', 'removed')):
                        self.count_gone[place] += change.get(key) or 0
                continue
            for e in index['files']:
                old = e.get('from', e['path'])
                track = here.pop(old, None)
                if track is None:
                    track = Track(len(self.tracks))
                    self.tracks.append(track)
                track.own.append(e)
                if not e.get('lost'):
                    track.live.append(e)
                here[e['path']] = track
            self.folders.append(index['folders'])
            for unit, pair in (index.get('git') or {}).items():
                self.git.setdefault(unit, []).append(pair)
        return self

    def fold_flip(self, index):
        """Going back over several replies, or taking that back: a file of this reply is again exactly as before it, or as after it."""
        found = {e['path']:e for e in index.get('files', ()) if not e.get('lost') and 'from' not in e}
        for track in self.tracks:
            e = found.get(track.own[-1]['path'])
            runs = joined(track.live or track.dead) if e else ()
            if len(runs) == 1 and runs[0][0] == runs[0][2] and same(runs[0][3], e['before']) and same(runs[0][1], e['after']):
                track.live, track.dead, track.said = ([], [e], '') if track.live else ([e], [], '')

    def fold_undo(self, step, index):
        undo, told = step['undo'] or {}, {f['n']:f for f in decoded(step['told']) or []}
        by_n = {t.n:t for t in self.tracks}
        whole = undo.get('n') is None
        for e in index['files']:
            track = by_n.get(e['n'])
            if track is None:
                continue
            if step['execution_state'] == 'unknown':
                track.maybe.append(e)
                continue
            if e['n'] in (undo.get('skip') or ()):
                continue
            track.maybe, track.said = [], (told.get(e['n']) or {}).get('text', '')
            if undo.get('back'):
                track.live, track.dead = [*track.live, e], []
            else:
                track.live, track.dead = [], [*track.dead, e]
        self.cut_folders = [*self.cut_folders, index['folders']]
        if step['execution_state'] == 'unknown':
            return  # The press that finishes it finds these folders made or gone already.
        folders, self.cut_folders = self.cut_folders, []
        if whole and undo.get('back'):
            for track in self.tracks:
                track.said = '' if track.live else track.said  # What stayed at the Undo is as it was, or changed by somebody since.
        for n, item in told.items():
            if n in by_n and item.get('text', '').startswith('Stays'):
                by_n[n].said = item['text']
        if undo.get('back'):
            self.folders, self.dead_folders = [*self.folders, *folders], []
        else:
            self.dead_folders = [*self.dead_folders, *folders]
        for unit, pair in (index.get('git') or {}).items():
            if unit in (undo.get('git_skip') or ()):
                continue
            if undo.get('back'):
                self.git[unit], self.git_dead = [*self.git.get(unit, []), pair], {k:v for k, v in self.git_dead.items() if k != unit}
            else:
                self.git_dead.setdefault(unit, []).append(pair)
                self.git.pop(unit, None)
        if whole and not undo.get('back') and not self.git and not any(t.live for t in self.tracks):
            self.folders = []  # Where a file stayed, its folder stayed too, and a later Undo takes it back.

    @property
    def seen(self):
        return [t for t in self.tracks if t.shown]

    @staticmethod
    def named(units):
        """Hidden, secret and very large files that changed, by name. A history and a file called .env have words of their own."""
        return sorted(label(u) for u in units if not is_history(u) and not is_secret(u))

    def wire(self, running, store, *, limit=IN_LIST, now=None):
        """As the apps show it. `now` holds what Undo would find on the disk."""
        tracks = self.seen
        live = [t for t in tracks if t.live]
        undone = [t for t in tracks if not t.live and t.dead]
        kept = [t for t in tracks if not t.lost]
        old = time.time() - self.last > KEPT_DAYS * 86400
        apart = self.named({**self.git_dead, **self.git})
        count = len(tracks) + len(apart) + (self.count_gone[0] if self.gone else 0)
        files = f'{count} file{"" if count == 1 else "s"}'
        why = ''
        if self.gone:
            state = 'too_old' if old else 'nothing_kept'
            line = f'{files} changed. ' + ('The details are no longer kept (30 days).' if old else 'The saved copies are damaged.')
            why = 'The copies are no longer kept (30 days).' if old else 'The saved copies are damaged.'
        elif not tracks and self.cut:
            state, line, why = 'unknown', CUT, CUT
        elif not tracks and self.unseen:
            state, line, why = 'nothing_kept', NOT_SEEN, NOT_SEEN
        elif not tracks and apart:
            state, line = ('changed', f'{files} changed') if self.git else ('undone', f'{files} changed, taken back')
        elif not tracks:
            state, line = ('changed' if self.git else 'undone'), 'The Git history or a secret file changed' + ('' if self.git else ', taken back')
        elif not kept and not apart:
            state, line, why = 'nothing_kept', f'{files} changed. No way back for this one.', 'No copy was kept.'
        elif not live and undone and not self.named(self.git):
            state, line = 'undone', f'{files} changed, taken back'
        elif undone:
            state, line = 'partly_undone', f'{files} changed, {len(undone)} taken back'
        else:
            state, line = 'changed', f'{files} changed'
        pressing = next((s for s in self.steps if s['summary'] == UNDO and s['execution_state'] == 'running'), None)
        if running:
            why = 'Bob is still working on this reply.'
            line += ' so far' if state == 'changed' and tracks else ''
        elif pressing:  # With thousands of files this takes minutes.
            line = f'{files} changed, being ' + ('brought back now' if (pressing['undo'] or {}).get('back') else 'taken back now')
            why, running = 'Bob is changing the files right now. This can take some minutes when there are many.', True
        shown = [self.file(t, store, (now or {}).get(t.n)) for t in tracks[:limit]]
        total = lambda key: sum(self.lines(t, store)[key] or 0 for t in tracks) + self.count_gone[1 + key]
        may = not running and state not in ('too_old', 'unknown') and not self.gone
        notes = [f'{label(t.name)} was also written by somebody else in between.' for t in tracks
                 if not t.lost and len(joined(t.own)) > 1][:8]
        stays = [label(t.name) for t in tracks if t.live and (now or {}).get(t.n) in {'same_lines', 'changed', 'later_reply', 'moved', 'old_name', 'taken', 'only'}]
        if stays and may and count > 1:
            notes.append(f'Undo leaves these as they are, because they changed since: {listed(stays, 8)}.')
        if self.cut and state != 'unknown':
            notes.append(CUT)
        if self.unseen and state != 'nothing_kept':
            notes.append(NOT_SEEN)
        if self.git_note:
            notes.append(self.git_note)
        elif may and any(is_history(u) or is_secret(u) for u in self.git):
            notes.append('Git history and secret files go back too, if nobody changed them since.')
        if apart:
            notes.append(f'Without their lines: {listed(apart, 20)}.' + (' Undo takes them back too, if nobody changed them since.' if self.git and may else ''))
        return {'id':self.id, 'reply':self.reply, 'at':self.at, 'where':'server', 'running':running, 'state':state, 'line':line,
                'count':count, 'added':total(0), 'removed':total(1),
                'undo':'undo-' + self.id if may and (live or self.git) else None,
                'back':'back-' + self.id if may and (undone or self.git_dead) else None,
                'why_not':why, 'notes':notes, 'files':shown, 'more':max(0, count - len(shown)), **({'pressing':True} if pressing else {})}

    @staticmethod
    def lines(track, store):
        """(added, removed) of the reply's own changes, each stretch counted by itself."""
        own = track.own
        if track.lost:
            return None, None
        if len(own) == 1:
            return own[0]['added'], own[0]['removed']
        key = tuple((r[1] and r[1]['sha'], r[3] and r[3]['sha']) for r in joined(own))
        if key not in COUNTS:
            sides = [s for r in joined(own) for s in (r[1], r[3]) if s]
            if sum(s['size'] for s in sides) > COUNTED or own[-1]['type'] != 'text':
                return own[-1]['added'], own[-1]['removed']
            raws = texts(store, sides)
            pairs = [counted(*(raws[s['sha']] if s else b'' for s in (r[1], r[3]))) for r in joined(own)]
            keep(COUNTS, key, tuple(None if None in column else sum(column) for column in zip(*pairs)), 2000)
        return COUNTS[key]

    def file(self, track, store, now=None):
        first, last = track.own[0], track.own[-1]
        source = first.get('from', first['path'])
        moved = source != last['path'] and first['before'] and last['after']
        added, removed = self.lines(track, store)
        by = 'command' if any(e['by'] == 'command' for e in track.own) else 'bob'
        state = 'not_kept' if track.lost else 'undone' if not track.live and track.dead else 'stays' if track.said.startswith('Stays') else 'changed'
        text = ('No copy was kept.' if state == 'not_kept' else track.said or 'Taken back.' if state == 'undone' else
                NOW.get(now, '') or (track.said if state == 'stays' else '') or ('Changed by a command.' if by == 'command' else ''))
        return {'n':track.n, 'path':track.name, 'from':source if moved else None,
                'what':'changed' if last.get('replaced') else what_of(first['before'] is not None, last['after'] is not None, moved),
                'type':last['type'], 'added':added, 'removed':removed, 'by':by, 'state':state,
                **({'now':now} if now else {}), 'text':text}


# ---------------------------------------------------------------- taking back

class Way:
    """What Undo (or "Bring it back") would do with each file, worked out on the disk as it is now.

    First where each text goes, then whether its name is free once everything else has gone its way."""
    def __init__(self, store, root, reply, *, back=False, n=None, later=()):
        self.store, self.root, self.later, self.back = store, root, later, back
        self.disk, self.raws, self.held = {}, {}, {}
        self.all = [t for t in reply.seen if not t.lost]
        self.tracks = [t for t in reply.seen if (t.dead if back else t.live) and (n is None or t.n == n)]
        # The last file touched goes back first.
        order = {id(e):i for i, e in enumerate(e for t in reply.tracks for e in t.own)}
        self.tracks.sort(key=lambda t: -max(order.get(id(e), 0) for e in t.own))
        self.made = {p for f in (reply.dead_folders if back else reply.folders) for p in f['new']}
        # What a press that was cut off has put into place already.
        self.planned = {t.maybe[-1]['path']:t.maybe[-1]['after']['sha'] for t in self.tracks if t.maybe and t.maybe[-1]['after']}
        self.plans = {t.n:self.walk(t) for t in self.tracks}
        self.settle()

    def now(self, path):
        if path not in self.disk:
            found, raw = look(self.root, path)
            if found == 'other' and any(os.path.isfile(there) and not os.path.islink(there) for there in (os.path.join(self.root, p) for p in Path(path).parents)):
                found = None  # A file stands where its folder was.
            self.disk[path] = found
            if raw is not None and len(raw) <= MERGE:
                self.raws[found['sha256']] = raw
        found = self.disk[path]
        return found if found in (None, 'other') else {'sha':found['sha256'], 'mode':found['mode'], 'size':found['stamp'][2]}

    def raw(self, s, path=None):
        if s['sha'] in self.raws:
            return self.raws[s['sha']]
        if s.get('oid'):
            return texts(self.store, [s])[s['sha']]
        return look(self.root, path)[1]

    def walk(self, track):
        """(name now, what is there now, name afterwards, text afterwards, how), or the reason why this file stays, or None."""
        runs = joined(track.dead if self.back else track.live)
        if not runs:
            return None
        end, last = runs[-1][2:]
        text, how, place, cut = self.now(end) if last else None, 'back', end, track.maybe[-1] if track.maybe else None
        if cut and (isinstance(text, dict) and text['sha'] not in (last['sha'], (runs[-1][1] or {}).get('sha')) and text['sha'] == self.planned.get(end)
                    or text == 'other' and any(path.startswith(end + '/') for path in self.planned)):
            text = None  # Another file went to this name before the press was cut off.
        start = text
        for i, (source, before, _, after) in enumerate(reversed(runs)):
            if text == 'other':
                return 'taken'
            if after is None:  # It was deleted.
                if i and text is not None and not same(text, before):
                    return 'taken'
                text = before
            elif text is None:
                moved = self.later and end in self.later.get('', ())
                if before is None and start is None and not cut and not self.back:
                    return 'moved' if moved else 'away'  # The new file is gone already. Nothing to take back.
                if before is None or source != place and (same(self.now(source), before) or cut and (cut.get('from'), cut['path']) == (end, source)):
                    text = before
                else:
                    return 'moved' if moved else 'gone'
            elif text['sha'] == after['sha']:
                run = before and (before['mode'] if text['mode'] == after['mode'] else text['mode'])
                text = before and {**before, 'mode':run}
            elif before and text['sha'] == before['sha']:
                pass  # An earlier press that was cut off has done this one.
            else:
                merged = before and self.merge(text, after, before, place)
                if merged is None or merged is False:
                    later = text['sha'] in self.later.get(end, ()) if self.later else False
                    return 'later_reply' if later else 'same_lines' if merged is False else 'changed'
                text, how = {**side(merged, text['mode'], self.raws), 'size':len(merged)}, 'other_lines'
            if before is not None:
                place = source
        return end, start, place, text, how

    def settle(self, away=()):
        """Decide which files go. `away`: texts that belong to hidden files which stay as they are."""
        while True:
            self.done, self.stays, self.going = {}, {}, {}
            for track in self.tracks:
                plan = self.held.get(track.n) or self.plans[track.n]
                if isinstance(plan, str):
                    self.stays[track.n] = plan
                elif plan:
                    self.going[track.n] = plan
            self.names()
            if not (last := self.last_copies(away)):
                break
            self.held.update(dict.fromkeys(last, 'only'))
        for track in self.tracks:
            if track.n in self.going:
                self.done[track.n] = self.event(track, *self.going[track.n])

    def names(self):
        """Leave every file whose name would not be free, also after all others have gone their way."""
        while True:
            self.emptied = {}  # {name that becomes free: the folders there, from the inside out}
            self.leaves = {end:n for n, (end, start, place, text, _) in self.going.items() if start is not None and (place != end or text is None)}
            there, taken = {}, {}
            for n, (end, start, place, text, _) in sorted(self.going.items(), key=lambda p: p[1][0] != p[1][2] or p[1][1] is None):
                if text is not None and there.setdefault(place, n) != n:
                    taken[n] = place == end
            self.final = {place:self.going[n][3] for place, n in there.items()}
            for n, (end, start, place, text, _) in self.going.items():
                if text is not None and not (place == end and start is not None) and n not in taken and not self.free(place, text):
                    taken[n] = place == end
            if not taken:
                return
            for n, own in taken.items():
                del self.going[n]
                self.stays[n] = 'taken' if own else 'old_name'

    def free(self, place, text):
        for parent in list(map(str, Path(place).parents))[:-1]:
            if parent in self.final:
                return False
            if parent in self.leaves:
                return True  # A file stands there now and makes room for the folder.
            there = os.path.join(self.root, parent)
            if os.path.lexists(there) and (os.path.islink(there) or not os.path.isdir(there)):
                return False
        there = self.now(place)
        return there is None or place in self.leaves or same(there, text) or there == 'other' and self.empty(place)

    def empty(self, folder):
        """Whether this is a folder that the reply made and nothing will be left in it."""
        top, folders = os.path.join(self.root, folder), []
        if folder not in self.made or os.path.islink(top) or any(p.startswith(folder + '/') for p in self.final):
            return False
        for here, inside, names in os.walk(top, topdown=False):
            path = os.path.relpath(here, self.root)
            if path not in self.made or any(f'{path}/{name}' not in self.leaves for name in names) or any(
                    os.path.islink(os.path.join(here, name)) for name in inside):
                return False
            folders.append(path)
        self.emptied[folder] = folders
        return bool(folders)

    def after(self, path):
        """What will be at this name when the press has ended."""
        return self.final.get(path) or (None if path in self.leaves else self.now(path))

    def missing(self):
        """{sha: text} of what would be in the folder if the whole reply went this way, and will not be in its place."""
        found = {}
        for track in self.all:
            goal = track.own[-1]['after'] if self.back else track.own[0]['before']
            if goal and goal.get('sha') and goal.get('size') and self.going.get(track.n, ' ')[-1] != 'other_lines':
                there = self.after(track.own[-1]['path'] if self.back else track.own[0].get('from', track.own[0]['path']))
                if not isinstance(there, dict) or there['sha'] != goal['sha']:
                    found[goal['sha']] = goal
        return found

    def last_copies(self, away):
        """The files that would lose a text for which there is no other place in the folder.

        A person's text can be in a new file, because Bob moved or copied it there, also with other lines beside it.
        While it is not back in its old place, that file is the only one that has it."""
        drops = {n:start for n, (_, start, _, text, _) in self.going.items() if start and start['size'] and start['sha'] != (text or {}).get('sha')}
        missing = self.missing() if drops else {}
        if not missing and not (drops and away):
            return []
        sides = {}
        for track in self.all:
            for e in track.own:
                for path in {e['path'], e.get('from', e['path'])}:
                    sides.setdefault(path, set()).update(s['sha'] for s in (e['before'], e['after']) if s and s.get('sha'))
        def held(sha):
            return any(sha in shas and isinstance(there := self.after(path), dict) and there['sha'] == sha for path, shas in sides.items())
        same_text = [n for n, start in drops.items() if (start['sha'] in missing or start['sha'] in away) and not held(start['sha'])]
        if len(sides) > 2000 or len(drops) * len(missing) > 10000 or sum(s['size'] for s in (*drops.values(), *missing.values())) > COUNTED:
            return same_text  # Too much to compare line by line.
        def lines(raw):
            return Counter(line for line in raw.splitlines() if line.strip()) if raw and is_text(raw) else None
        goals, rest, found = [g for g in map(lines, texts(self.store, missing.values()).values()) if g], None, []
        for n, start in drops.items():
            mine = lines(self.raws.get(start['sha']))
            alike = [goal & mine for goal in goals if 2 * (goal & mine).total() >= goal.total()] if mine else []
            if n not in same_text and not alike:
                continue
            if rest is None:  # Every line that will still be somewhere.
                rest, room = set(), COUNTED
                for path in sides:
                    there = self.after(path)
                    if isinstance(there, dict) and there['size'] <= room:
                        room -= there['size']
                        rest.update(lines(self.raw(there, path)) or ())
            if (any(line not in rest for line in mine) if mine else True) if n in same_text else any(
                    2 * sum(count for line, count in part.items() if line not in rest) >= part.total() for part in alike):
                found.append(n)
        return found

    def event(self, track, end, start, place, text, how):
        cut = track.maybe[-1] if track.maybe else None
        event = {'n':track.n, 'path':place, 'before':start, 'after':text, 'by':'bob', 'type':track.own[-1]['type'], 'added':None, 'removed':None}
        if place != end:
            event['from'] = end
        if (text is None if start is None else place == end and same(start, text)) or (
                start is None and place not in self.leaves and same(self.now(place), text)):
            # Nothing to write. What brings it back is what the cut off press had planned, or the change itself.
            runs = joined(track.dead if self.back else track.live)
            return {**(cut or {**event, 'before':runs[-1][3], 'after':runs[0][1]}), 'n':track.n}, 'already'
        if cut and start is None and cut['path'] == place and same(cut['after'], text):
            event = {**cut, 'n':track.n}
        return event, how

    def merge(self, now, base, other, path):
        """now without the change base -> other put in. False when the same lines changed, None when it cannot be told."""
        if max(now['size'], base['size'], other['size']) > MERGE:
            return None
        three = [self.raw(now, path), self.raw(base), self.raw(other)]
        if None in three or not is_text(*three):
            return None
        with tempfile.TemporaryDirectory(dir=self.store.directory) as folder:
            names = []
            for name, raw in zip(('now', 'base', 'other'), three):
                names.append(os.path.join(folder, name))
                Path(names[-1]).write_bytes(raw)
            result = self.store.git('merge-file', '-p', '-q', *names, accept=range(128))
        return result.stdout if result.returncode == 0 else False

    # ---- to the disk

    def written(self):
        return {n:event for n, (event, how) in self.done.items() if how != 'already'}

    def keep_ready(self):
        """Give every side of the plan its id in the store, with the bytes of those that are not in it yet."""
        raws = {}
        known = {s['sha']:s['oid'] for t in self.tracks for e in (*t.own, *t.live, *t.dead, *t.maybe)
                 for s in (e['before'], e['after']) if s and s.get('oid')}
        for event in self.written().values():
            for name in ('before', 'after'):
                s = event[name]
                if s and s['sha'] in known:
                    event[name] = {**s, 'oid':known[s['sha']]}
                elif s:
                    raw = self.raw({'sha':s['sha']}, event.get('from', event['path']) if name == 'before' else event['path'])
                    if raw is None or hashlib.sha256(raw).hexdigest() != s['sha']:
                        raise ExecutionError('builder_preimage_changed', 409)
                    event[name] = side(raw, s['mode'], raws)
        return raws

    def folder_plan(self, folders, only):
        """Folders to make first, and those to remove at the end if nothing is in them."""
        events = self.written().values()
        needed, wanted = set(), {e['path'] for e in events if e['after']}
        for path in wanted:
            needed.update(missing_folders(self.root, path))
        near = {str(p) for e in events for path in (e['path'], e.get('from', e['path'])) for p in Path(path).parents}
        new = {p for f in folders for p in f['new']}
        gone = {p for f in folders for p in f['gone']} - new
        if only:
            new, gone = new & near, set()
        needed |= {p for p in gone if not os.path.isdir(os.path.join(self.root, p))}
        drop = [p for p in new - needed if not any(w.startswith(p + '/') for w in wanted) and os.path.isdir(os.path.join(self.root, p))]
        return sorted(needed), sorted(drop, key=lambda p: -p.count('/'))

    def operations(self, make, failed):
        """(number of the file, operation) in the order in which nothing is lost when it is cut off: write first, remove last.
        `failed` grows while the operations are sent: what somebody changed in this moment."""
        identity = lambda path: (lambda info: {'kind':'directory', 'identity':[info.st_dev, info.st_ino]})(os.lstat(os.path.join(self.root, path)))
        removals = {path:n for path, n in self.leaves.items() if path not in self.final}
        first = {path for path in removals if path in make or any(path.startswith(f + '/') for f in self.emptied)}
        self.early = {removals[path] for path in first if self.going[removals[path]][3] is not None}
        for path in first:  # A file stands where a folder is needed again, or in a folder where a file is.
            yield removals[path], dict(action='remove', path=path, before=self.disk[path])
        for place, folders in self.emptied.items():
            for folder in folders:
                yield next(n for n, plan in self.going.items() if plan[2] == place), dict(action='remove', path=folder, before=identity(folder))
        for path in make:
            yield None, dict(action='mkdir', path=path)
        waiting = {n:event for n, (event, how) in self.done.items() if how != 'already' and event['after']}
        while waiting:
            # A name that another file leaves is written when that file has arrived. In a ring all go at once.
            ready = [n for n, event in waiting.items() if self.leaves.get(event['path'], n) == n or self.leaves[event['path']] not in waiting] or list(waiting)
            for n in ready:
                event = waiting.pop(n)
                if self.leaves.get(event['path'], n) != n and self.leaves[event['path']] in failed:
                    failed[n] = True
                else:
                    yield from ((n, op) for op in self.written_at(event['path'], event['after'], self.disk.get(event['path'])))
            yield None, None  # Everything above must be on the disk before anything goes away.
        for path, n in removals.items():
            if path not in first:
                yield n, dict(action='remove', path=path, before=self.disk[path])

    def written_at(self, path, after, here):
        here = here if isinstance(here, dict) else None
        if here and here['sha256'] == after['sha'] and here['mode'] == after['mode']:
            return
        raw = self.raw(after, path)
        for offset in range(0, max(len(raw), 1), 576 * 1024):
            yield dict(action='write', path=path, before=here, sha256=after['sha'], mode=after['mode'], offset=offset,
                       size=len(raw), data=base64.b64encode(raw[offset:offset + 576 * 1024]).decode())

    def put_back(self, failed):
        """What had to leave its place before its old one was free, and then could not go there."""
        for n in self.early & failed.keys():
            event = self.done[n][0]
            for op in self.written_at(event['from'], event['before'], None):
                yield n, op


def batches(operations):
    """Lists of operations, each small enough for one call of the isolated writer. An empty place starts a new list."""
    batch, used = [], 0
    for n, op in operations:
        cost = len(canonical(op)) + 1 if op else 0
        if batch and (op is None or used + cost > 850000 or len(batch) >= 256):
            yield batch
            batch, used = [], 0
        if op:
            batch.append((n, op))
            used += cost
    if batch:
        yield batch
