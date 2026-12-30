"""Copies of what a version of the project leaves out: its Git history, hidden files, files with
secrets and very large files. Taken before and after each command.

They exist only so that Undo can put them back. They lie in a folder of their own beside the
version store. No content ever leaves this module: not in a record, not on a card, not in a
log. A file named .env is not even named there.
"""
import contextlib
import hashlib
import json
import os
import re
import stat
import struct
import time

from core.execution.child_workspaces import atomic_json, serialized
from core.execution.models import ExecutionError, digest
from core.portal_resources import ResourceError, safe_open
from .version_paths import private_parts, stamp
from .versions import HIDDEN, HISTORY, MIB, QUIET, Versions, check_stop, reserve

LIMIT = 500 * MIB  # of one history
REST = 500 * MIB  # of everything else together
REST_FILES = 20000  # of one hidden folder
TOO_LARGE = 'No way back for git here.'
# What says where the history stands, and what is prepared for the next commit. The rest are objects, which only
# grow, and notes that a look at the state renews.
MEANING = re.compile(r"""(?:HEAD|packed-refs|config|shallow|refs/.*|hooks/.*|info/exclude|worktrees/.*/HEAD|modules/.*/(?:HEAD|refs/.*|packed-refs)
    |index|MERGE_HEAD|CHERRY_PICK_HEAD|REVERT_HEAD|rebase-(?:merge|apply)/.*)$""", re.X)
# Hidden notes that tests and systems write by themselves. Nobody misses them.
NOTES = QUIET | {'.coverage', '.eslintcache', '.stylelintcache', '.tsbuildinfo', '.directory', '.localized'}


def is_history(unit):
    return unit.rpartition('/')[2] in HISTORY


def is_secret(unit):
    return unit.rpartition('/')[2].startswith('.env')


def staged(raw):
    """What an index holds for the next commit, without the times that every "git status" renews. None: another form."""
    if raw[:4] != b'DIRC' or len(raw) < 32:
        return None
    version, count = struct.unpack('>II', raw[4:12])
    if version not in (2, 3):
        return None
    seen, at = hashlib.sha256(), 12
    for _ in range(count):
        flags = struct.unpack('>H', raw[at + 60:at + 62])[0]
        start = at + 62 + (2 if flags & 0x4000 else 0)
        end = raw.index(b'\0', start)
        seen.update(raw[at + 24:at + 28] + raw[at + 40:end + 1])
        at += (end - at + 8) // 8 * 8
    return seen.hexdigest()


class Private(Versions):
    @classmethod
    def project(cls, lane, owner, project):
        return cls.protected('builder-private', digest([lane, owner, str(project)]))

    @staticmethod
    def units(manifest):
        """What a version of the project left out and no tool brings back. Small things first, the largest files last."""
        def size(reason):
            return reason['bytes'] if isinstance(reason, dict) else reason if isinstance(reason, int) else 0
        found = [(size(reason), path) for path, reason in manifest['omitted'].items()
                 if is_history(path) or is_secret(path) or (reason == HIDDEN or size(reason)) and path.rpartition('/')[2].casefold() not in NOTES]
        return [path for _, path in sorted(found)]

    @staticmethod
    def without(manifest, copied):
        """What is there now and has no copy anywhere: a command that deletes it deletes it for good."""
        return sorted(path for path, reason in manifest['omitted'].items()
                      if reason and path not in copied and path.rpartition('/')[2].casefold() not in NOTES)

    def expected(self, root, units):
        """Which of these units the next copy will hold. Only sizes are read."""
        found, room = set(), [REST]
        for unit in units:
            try:
                if self.sized(root, unit, room)[0] is not None:
                    found.add(unit)
            except (OSError, ResourceError, ExecutionError):
                check_stop()
        return found

    @classmethod
    def sized(cls, root, unit, room):
        """The files and folders of this unit, or (None, None) when they are too many or too much. `room` is what the rest may still take."""
        files, folders = cls.walk(root, unit)
        total = sum(info.st_size for info in (files or {}).values())
        if is_history(unit):
            return (files, folders) if total <= LIMIT else (None, None)
        if total > room[0]:
            return None, None
        room[0] -= total
        return files or {}, folders

    @staticmethod
    def walk(root, unit, locks=None):
        """Every file of this unit with its facts, and its folders. Links and special files are passed over.
        `locks` gets the marks of a git at work, which are never copied."""
        files, folders = {}, []

        def visit(parents, prefix):
            with safe_open(root, parents, directory=True) as (fd, _, _):
                with os.scandir(fd) as entries:
                    for entry in sorted(entries, key=lambda e: e.name):
                        check_stop()
                        if len(files) + len(folders) >= REST_FILES and not is_history(unit):
                            raise ExecutionError('too_many_files')
                        info = entry.stat(follow_symlinks=False)
                        name = prefix + entry.name
                        if stat.S_ISDIR(info.st_mode):
                            folders.append(name)
                            visit((*parents, entry.name), name + '/')
                        elif stat.S_ISREG(info.st_mode) and not entry.name.endswith('.lock') and not entry.name.startswith('.bob-restore-'):
                            files[name] = info
                        elif stat.S_ISREG(info.st_mode) and locks is not None:
                            locks[name] = info
        parts = private_parts(unit)
        try:
            info = os.lstat(os.path.join(root, *parts))
        except FileNotFoundError:
            return None, None
        if stat.S_ISDIR(info.st_mode):
            if is_secret(unit) and os.path.lexists(os.path.join(root, unit, 'pyvenv.cfg')):
                return {}, None  # An installed environment that somebody called .env.
            visit(parts, '')
            return files, folders
        return ({'': info} if stat.S_ISREG(info.st_mode) else {}), None

    @classmethod
    def too_large(cls, root):
        """Whether the history at the top of this project is over the limit. Only the sizes are read."""
        try:
            files, _ = cls.walk(root, '.git')
            return bool(files) and sum(info.st_size for info in files.values()) > LIMIT
        except (OSError, ResourceError, ExecutionError):
            return False

    def file(self, sha):
        return self.directory/'files'/sha

    @serialized
    def take(self, root, units):
        """{unit: the id of its copy, or None when none could be made}. An unchanged unit keeps its id."""
        try:
            known = json.loads((self.directory/'known.json').read_text())
        except (OSError, ValueError):
            known = {}
        for name in ('files', 'copies'):
            (self.directory/name).mkdir(mode=0o700, exist_ok=True)
        fresh, taken, room = {}, {}, [REST]
        for unit in units:
            taken[unit] = None
            for attempt in range(3):
                left = list(room)
                try:
                    taken[unit] = self.copy(root, unit, known.get(unit, {}), fresh.setdefault(unit, {}), room)
                    break
                except (OSError, ResourceError, ExecutionError) as exc:
                    fresh.pop(unit, None)
                    room = left
                    if getattr(exc, 'code', '') == 'task_stopped':
                        raise
                    if getattr(exc, 'code', '') in ('version_disk_space', 'invalid_path', 'scope_denied', 'too_many_files') or getattr(
                            exc, 'errno', None) in (13, 28):
                        break
                    time.sleep(.3)  # Git tidied up in this moment. Look again.
        if fresh != {unit: known.get(unit) for unit in fresh}:
            atomic_json(self.directory/'known.json', {**known, **fresh})
        return taken

    def copy(self, root, unit, known, fresh, room):
        if not os.path.lexists(os.path.join(root, unit)):
            return digest('absent')
        files, folders = self.sized(root, unit, room)
        if files is None:
            return None
        items, base = {}, private_parts(unit)
        reserve(self.directory, sum(info.st_size for name, info in files.items() if known.get(name, [None])[0] != stamp(info)))
        for name, info in files.items():
            check_stop()
            old = known.get(name)
            # A file changed in the last moment may change again within the same tick of the clock.
            if old and old[0] == stamp(info) and old[2] - max(info.st_mtime_ns, info.st_ctime_ns) > 2_000_000_000 and self.file(old[1]).exists():
                sha = old[1]
                fresh[name] = old
            else:
                started = time.time_ns()
                sha, seen = self.read(root, (*base, *name.split('/')) if name else base)
                fresh[name] = [stamp(seen), sha, started]
            items[name] = [sha, 1 if info.st_mode & 0o111 else 0, info.st_size]
        hidden = folders is not None and unit.rpartition('/')[2] != '.git'
        identifier = digest([items, folders, *(['hidden'] if hidden else [])])
        target = self.directory/'copies'/identifier
        if not target.exists():
            atomic_json(target, {'files':items, 'folders':folders, **({'hidden':True} if hidden else {})})
        os.utime(target)
        return identifier

    def read(self, root, parts):
        """One file into the store, under the name of its content."""
        spare = self.directory/'files'/('new-' + os.urandom(8).hex())
        try:
            with safe_open(root, parts) as (fd, _, info), open(os.open(spare, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), 'wb') as out:
                checksum = hashlib.sha256()
                with os.fdopen(os.dup(fd), 'rb') as stream:
                    while part := stream.read(MIB):
                        checksum.update(part)
                        out.write(part)
                out.flush()
                if stamp(os.fstat(fd)) != stamp(info):
                    raise ExecutionError('history_changed', 409)
            os.replace(spare, self.file(checksum.hexdigest()))
            return checksum.hexdigest(), info
        finally:
            spare.unlink(missing_ok=True)

    def content(self, identifier):
        if identifier == digest('absent'):
            return None
        return json.loads((self.directory/'copies'/identifier).read_text())

    def meaning(self, content):
        """Two states with the same meaning differ only in what a look at the state renews."""
        if content is None:
            return None
        if content['folders'] is None or content.get('hidden'):
            return content['files']
        if 'HEAD' not in content['files']:
            return None  # What is left of a history that was removed. Git sees none there either.
        found = {name: item[:2] for name, item in content['files'].items() if MEANING.match(name)}
        if 'index' in found:
            with contextlib.suppress(OSError, ValueError, struct.error):
                if state := staged(self.file(found['index'][0]).read_bytes()):
                    found['index'] = state
        return found

    def differs(self, before, after):
        """Whether the history or the secret file itself changed between two copies."""
        if before == after:
            return False
        if before is None or after is None:
            return True
        return self.meaning(self.content(before)) != self.meaning(self.content(after))

    def writes(self, root, unit, identifier, *, only=None):
        """What the isolated writer must do so that this unit is again as in that copy: (folders and files, removals).
        `only`: the id of a copy; what is not as in there was changed by somebody else and stays."""
        import base64
        target = self.content(identifier) or {'files':{}, 'folders':[]}
        ours = (self.content(only) or {'files':{}})['files'] if only else None
        locks = {}
        files, folders = self.walk(root, unit, locks)
        gone = files is None
        files, folders = files or {}, folders or []
        name_of = lambda name: unit + '/' + name if name else unit
        first = []
        if target['folders'] is not None and target['files']:
            first += [dict(action='mkdir', path=name_of(name)) for name in [*([''] if gone else []), *target['folders']]
                      if name not in folders or gone]
        now = {}
        for name, info in files.items():
            now[name] = dict(kind='file', stamp=stamp(info), mode=0o755 if info.st_mode & 0o111 else 0o644)

        def ops():
            yield from first
            # The position of the history comes last: until then the old one is whole.
            for name in sorted(target['files'], key=lambda n: (bool(MEANING.match(n)), n == 'HEAD', n)):
                sha, run, size = target['files'][name]
                here = now.get(name)
                if here:
                    here['sha256'] = self.sum(root, (*private_parts(unit), *name.split('/')) if name else private_parts(unit))
                    if here['sha256'] == sha and here['mode'] == (0o755 if run else 0o644):
                        continue
                if ours is not None and (here or {}).get('sha256') != ours.get(name, [None])[0]:
                    continue
                with self.file(sha).open('rb') as stream:
                    for offset in range(0, max(size, 1), 576 * 1024):
                        yield dict(action='write', path=name_of(name), before=here, sha256=sha, mode=0o755 if run else 0o644,
                                   offset=offset, size=size, data=base64.b64encode(stream.read(576 * 1024)).decode())

        def removals():
            for name in now.keys() - target['files'].keys():
                here = now[name]
                here['sha256'] = self.sum(root, (*private_parts(unit), *name.split('/')) if name else private_parts(unit))
                if ours is None or here['sha256'] == ours.get(name, [None])[0]:
                    yield dict(action='remove', path=name_of(name), before=here)
            if target['folders'] is None:
                return
            if not target['files']:
                for name, info in locks.items():  # Left by a git that was cut off; the history they belong to is gone.
                    with contextlib.suppress(OSError, ResourceError):
                        yield dict(action='remove', path=name_of(name), before=dict(
                            kind='file', stamp=stamp(info), sha256=self.sum(root, (*private_parts(unit), *name.split('/')))))
            # The folders that are not in the copy, from the inside out; the whole one when there was none.
            for name in [*sorted(set(folders) - set(target['folders']), key=lambda n: (-n.count('/'), n)), *([] if target['files'] else [''])]:
                try:
                    info = os.lstat(os.path.join(root, name_of(name)))
                except FileNotFoundError:
                    continue
                if stat.S_ISDIR(info.st_mode):
                    yield dict(action='remove', path=name_of(name), before={'kind':'directory', 'identity':[info.st_dev, info.st_ino]})
        return ops(), removals()

    @staticmethod
    def sum(root, parts):
        with safe_open(root, parts) as (fd, _, _), os.fdopen(os.dup(fd), 'rb') as stream:
            return hashlib.file_digest(stream, 'sha256').hexdigest()

    @serialized
    def tidy(self, wanted):
        """Drop the copies that no reply needs any more, and the files that only they had."""
        copies = self.directory/'copies'
        if not copies.is_dir():
            return
        used, recent = set(), time.time() - 86400
        for path in copies.iterdir():
            if path.name not in wanted and path.stat().st_mtime < recent:
                path.unlink()
            else:
                used.update(item[0] for item in json.loads(path.read_text())['files'].values())
        for path in (self.directory/'files').iterdir():
            if path.name not in used and path.stat().st_mtime < recent:
                path.unlink()
        (self.directory/'known.json').unlink(missing_ok=True)

