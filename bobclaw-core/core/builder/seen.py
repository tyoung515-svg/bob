"""What Bob last saw of each project file, per chat.

Another program or a person may change a file between his reading and his writing. He is told
once, with the changed lines, before anything is written. Kept in memory: after a restart he
reads a file again before he replaces it.
"""
from collections import OrderedDict
import hashlib
import posixpath
import re
import shlex

from .files import EDIT_CAP as TEXT, read
from .textedit import diff

KEPT, SHOWN, PRINTABLE = 64 * 1024 * 1024, 6000, 256 * 1024
SEEN = OrderedDict()  # (lane, owner, chat, project, path): (sha256, content or None when it is too long to keep)
OUTLINED = OrderedDict()  # the same key: sha256 of a long file of which he saw only the outline
MISSES = OrderedDict()  # the same key: how many edits in a row named text that is not there
PRINTED = OrderedDict()  # id of a command that printed whole files: [(key, content)], until the model has it
OFFERED = OrderedDict()  # the same key: sha256 of a new text that was refused once and may come again


def key(auth, row, path):
    return auth.lane, auth.owner, str(row['conversation_id']), str(row['project_id']), path


def keep(table, name, value):
    table.pop(name, None)
    table[name] = value
    if len(table) > 5000:
        table.popitem(last=False)


def note(name, data, *, outline=False):
    SEEN.pop(name, None)
    SEEN[name] = hashlib.sha256(data).hexdigest(), data if len(data) <= TEXT else None
    OUTLINED.pop(name, None)
    if outline:
        keep(OUTLINED, name, SEEN[name][0])
    while len(SEEN) > 5000 or sum(len(d or b'') for _, d in SEEN.values()) > KEPT:
        SEEN.popitem(last=False)


def forget(name):
    for table in (SEEN, OUTLINED, MISSES, OFFERED):
        table.pop(name, None)


def printed(step, name, root, args, result):
    """A plain `cat a b` that printed exactly what the files hold. They count as read when the text reaches the model."""
    try:
        words = shlex.split(args['command'])
    except ValueError:
        return
    if len(words) < 2 or words[0] != 'cat' or re.search(r'[^\w ./"\'@+=,:%-]', args['command']) or any(w.startswith('-') for w in words):
        return
    files = []
    for word in words[1:]:
        path = posixpath.normpath(posixpath.join(args.get('cwd') or '', word))
        files.append((name(path), read(root, path, 0, PRINTABLE + 1)[0]))
    if sum(len(d) for _, d in files) <= PRINTABLE and ''.join(d.decode('utf-8', 'replace') for _, d in files) == result.get('stdout'):
        keep(PRINTED, step, files)
        if len(PRINTED) > 50:
            PRINTED.popitem(last=False)


def reached(content, model_content):
    """The answer of a command as the model got it."""
    if PRINTED and not model_content.startswith('[Shortened') and (found := re.search(r'"approval_id": ?"([0-9a-f]{32})"', content)):
        for name, data in PRINTED.pop(found[1], ()):
            note(name, data)


def moved(name, to):
    """A moved file keeps what he knows of it, under its new name."""
    known = SEEN.pop(name, None)
    outline = OUTLINED.pop(name, None)
    forget(name)
    forget(to)
    if known:
        SEEN[to] = known
    if outline:
        keep(OUTLINED, to, outline)


def missed(name):
    """How many edits of this file in a row have missed now."""
    keep(MISSES, name, MISSES.get(name, 0) + 1)
    return MISSES[name]


def offered(name, text):
    """True when the very same text was refused once already."""
    sha = hashlib.sha256(text.encode('utf-8', 'replace')).hexdigest()
    if OFFERED.get(name) == sha:
        return True
    keep(OFFERED, name, sha)
    return False


def refusal(name, now, new):
    """Why this change must wait, or None. *now* is what the file holds, *new* a full rewrite (None: an edit)."""
    if not now or now == new:
        return None  # Nothing is lost.
    known, path = SEEN.get(name), name[-1]
    if known is None:
        if new is None:
            return None  # It names a piece of the file, so nothing else is lost.
        return {'status':'refused','path':path,'error':{'code':'file_not_read','detail':
                f'{path} exists already and you have not read what it holds now. Nothing was changed. '
                'Read it with fs_read, then write.'}}
    sha, old = known
    if sha == hashlib.sha256(now).hexdigest():
        if new is not None and OUTLINED.get(name) == sha:
            return {'status':'refused','path':path,'error':{'code':'file_not_read','detail':
                    f'You have seen only the outline of {path}. Nothing was changed. Change the lines you mean with fs_edit, '
                    'or read the whole file by line first.'}}
        return None
    told = 'somebody or a command changed it after you last read it. Nothing was written.'
    if old is None or len(now) > TEXT:
        return {'status':'refused','path':path,'error':{'code':'file_changed','detail':
                f'{path}: {told} Read it again, then make your change on top.'}}
    note(name, now)
    lines = ''.join(line if line.endswith('\n') else line + '\n' for line in diff(
        old.decode('utf-8', 'replace'), now.decode('utf-8', 'replace'), path, 'as you read it', 'as it is now').splitlines(True))
    if len(lines) > SHOWN:
        lines = lines[:SHOWN] + '\n[more lines changed; read the file]'
    return {'status':'refused','path':path,'changed':lines,'error':{'code':'file_changed','detail':
            f'{path}: {told} The changed lines are in "changed". Keep them, then make your change on top.'}}
