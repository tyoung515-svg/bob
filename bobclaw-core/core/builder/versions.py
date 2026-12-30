"""Private per-project, independently collectible Git versions for Builder."""
from contextlib import contextmanager
from contextvars import ContextVar
import hashlib
from itertools import islice
import json
import os
from pathlib import Path
import re
import shutil
import stat
import tempfile
import time
import uuid

from core.execution.child_workspaces import History, serialized
from core.execution.limits import value
from core.execution.models import ExecutionError, canonical, digest
from core.execution.workspaces import DEPENDENCY_DIRS, leave_out_kind
from core.portal_resources import ResourceError, relative_parts, safe_open
from .version_paths import checked_file, mode, parts, staging_name, stamp

MIB = 1024**2
MAX_FILE = 64 * MIB
PORTION = 256 * MIB
MANIFEST = '.builder-manifest'
KIND = 'builder-git/1'
# What Python puts into an environment. Anything else beside it is the person's own.
VENV = {'bin', 'etc', 'include', 'lib', 'lib64', 'pyvenv.cfg', 'scripts', 'share', 'cachedir.tag'}
VENV_EXTRA = {'.gitignore', '.lock'}
NO_BACKUP = 'There is no way back for this one.'
LOW_SPACE = 'There is too little free disk space to save a version.'
DAMAGED = 'This saved version is damaged.'
HIDDEN = 'hidden files and secrets'
# Tools do not bring a project's own history back. The folders below, they do.
HISTORY = {'.git', '.hg', '.svn'}
REBUILT = DEPENDENCY_DIRS - HISTORY | {'venv'}
# Also filled by tools, but still named by a version. Only their changes are not worth a line.
QUIET = {'.kotlin', '.dart_tool', '.svelte-kit', '.angular', '.expo', '.astro', '.output',
         '.ipynb_checkpoints', '.nyc_output', '.hypothesis'}
cancelled = ContextVar('builder_capture_cancel', default=None)


def check_stop():
    event = cancelled.get()
    if event and event.is_set():
        raise ExecutionError('task_stopped', 409)


def label(path):
    return path.encode('utf8','backslashreplace').decode().replace('\n', r'\n').replace('\r', r'\r')[:100]


def size_text(size):
    mb = size / MIB
    if mb >= 1000:
        return f'{int(mb/100)/10:g} GB'
    return f'{mb:.0f} MB' if mb>=1 else 'less than 1 MB'


def listed(names, limit=5, *, total=None):
    """A card names a few files, never thousands."""
    names = list(names)
    count = len(names) if total is None else total
    return ', '.join(names[:limit]) + (f' and {count-limit} more' if count > limit else '')


def gap(name, details, code=None):
    """Why an entry is left out. Empty for links and for folders that tools rebuild."""
    if code == 'invalid_path':
        return 'name cannot be stored'
    kind = leave_out_kind(name, details, details.st_dev)
    if kind == 'link' and stat.S_ISREG(details.st_mode):
        return 'shared with another file'
    return HIDDEN if kind == 'credential' or kind is None and name.startswith('.') else 0


def warning(omitted):
    visible, large, hidden = [], [], set()
    for path, reason in omitted.items():
        if not reason:
            continue
        if isinstance(reason, dict):
            large.append(reason['bytes'])
            continue
        if reason == HIDDEN:
            hidden.add(label(path.rpartition('/')[2]))
            continue
        text = size_text(reason) if isinstance(reason, int) else reason
        visible.append((path.startswith('.'), path, f'{label(path)} ({text})'))
    names = [item[2] for item in sorted(visible)[:4]]
    if len(visible) > len(names):
        names.append(f'and {len(visible)-len(names)} more')
    if large:
        noun = 'file' if len(large) == 1 else 'files'
        names.append(f'{len(large)} large {noun}, {size_text(sum(large))}')
    if hidden:
        names.append(f'{HIDDEN} ({listed(sorted(hidden), 3)})')
    return 'Going back does not cover: ' + ', '.join(names) if names else ''


def marker(fd, name):
    try:
        return stat.S_ISREG(os.stat(name, dir_fd=fd, follow_symlinks=False).st_mode)
    except FileNotFoundError:
        return False


def folder_stamp(parent, name, info, remaining):
    """Summarize metadata only, with one shared allowance across omitted folders."""
    count = newest = size = checksum = 0

    def visit(fd, child, expected, depth):
        nonlocal count, newest, size, checksum
        if not remaining[0] or depth > 32:
            raise OSError
        sub = os.open(child, os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY, dir_fd=fd)
        try:
            if not os.path.samestat(os.fstat(sub), expected):
                raise OSError
            if marker(sub, 'CACHEDIR.TAG') or marker(sub, 'pyvenv.cfg'):
                return
            with os.scandir(sub) as entries:
                for entry in entries:
                    check_stop()
                    if not remaining[0]:
                        raise OSError
                    remaining[0] -= 1
                    item = entry.stat(follow_symlinks=False)
                    if (leave_out_kind(entry.name, item, info.st_dev) == 'dependency'
                            or stat.S_ISDIR(item.st_mode) and entry.name.casefold() == 'venv'):
                        continue
                    if item.st_dev != info.st_dev:
                        raise OSError
                    count += 1
                    newest = max(newest, item.st_mtime_ns)
                    size += item.st_size
                    # Independent of directory enumeration order. Never retain child names.
                    key = (expected.st_ino, entry.name, item.st_size, item.st_mtime_ns)
                    checksum ^= int.from_bytes(hashlib.blake2b(repr(key).encode(),digest_size=16).digest())
                    if stat.S_ISDIR(item.st_mode):
                        visit(sub, entry.name, item, depth+1)
        finally:
            os.close(sub)

    if name.casefold() in QUIET:
        return ['directory', 'rebuilt']
    try:
        visit(parent, name, info, 1)
    except OSError:
        return ['directory', 'incomplete']
    return ['directory', count, newest, size, hex(checksum)]


def scan(root, prior, manifest, *, metadata_only=False, max_entries=None, max_bytes=None):
    """Inventory metadata once, then read only selected files through pinned parents."""
    entries, omitted = manifest['entries'], manifest['omitted']
    previous = prior.get('entries', {})
    cutoff = prior.get('started', 0) - 60_000_000_000
    required = prior.get('required', {})
    candidates = []
    twins, leftovers = {}, set()
    total = 0
    remaining = [10000]

    def omit(path, reason, info=None, *, movable=False, fd=None):
        """Separate coverage evidence from permission to move an obstacle."""
        entries.pop(path, None)
        omitted[path] = reason
        if info is None:
            evidence = ['unknown']
        elif stat.S_ISLNK(info.st_mode):
            try:
                evidence = ['link', os.readlink(path.rpartition('/')[2], dir_fd=fd)]
            except OSError:
                evidence = ['unknown']
        elif not reason and leave_out_kind(path.rpartition('/')[2], info, info.st_dev) == 'dependency':
            return  # What tools and Bob himself keep there. Nobody misses it.
        elif stat.S_ISDIR(info.st_mode):
            name = path.rpartition('/')[2]
            if name.casefold() == 'venv':
                return
            evidence = (folder_stamp(fd, name, info, remaining)
                        if not metadata_only and fd is not None and info.st_dev == device
                        else ['directory', 'incomplete'])
        else:
            evidence = ['file', info.st_size, info.st_mtime_ns]
        manifest['uncovered'][path] = evidence
        if movable:
            manifest.setdefault('movable', {})[path] = stamp(info)

    def error(path, exc, info=None, fd=None):
        gone = isinstance(exc, FileNotFoundError) or getattr(exc, 'code', '') == 'not_found'
        omit(path, 'no longer there' if gone else 'cannot be read', info, fd=fd)

    def walk(prefix, fd, build=False):
        nonlocal total, max_entries
        folder = '/'.join(prefix)
        venv = prefix and marker(fd, 'pyvenv.cfg')
        if venv:  # Made inside a source folder, or a folder of its own?
            with os.scandir(fd) as names:
                generated = all(n.name.casefold() in VENV or n.name.casefold() in VENV_EXTRA for n in names)
        else:
            generated = prefix and (build or marker(fd, 'CACHEDIR.TAG'))
        if generated and folder not in required and folder not in previous:
            entries.pop(folder, None)
            omitted[folder] = 0
            return
        with os.scandir(fd) as children:
            for child in children:
                check_stop()
                if max_entries is not None:
                    if max_entries <= 0:
                        manifest['incomplete'] = True
                        return
                    max_entries -= 1
                name = child.name
                path = '/'.join((*prefix, name))
                details = None
                try:
                    details = child.stat(follow_symlinks=False)
                    if staging_name(name) and stat.S_ISREG(details.st_mode):
                        manifest.setdefault('staging', []).append(path)
                        if details.st_nlink == 2:
                            leftovers.add((folder, details.st_ino))
                        continue
                    try:
                        parts(path)
                    except (ResourceError, ExecutionError) as exc:
                        omit(path, gap(name, details, exc.code), details, fd=fd)
                        continue
                    if ((generated or venv and name.casefold() in VENV)
                            and path not in required and path not in previous):
                        omitted[path] = 0
                        continue
                    if details.st_dev != device:
                        omit(path, 'on another disk', details, fd=fd)
                        continue
                    kind = leave_out_kind(name, details, device)
                    if (stat.S_ISREG(details.st_mode) and (details.st_nlink>1 or details.st_size>MAX_FILE)
                            and not os.access(name,os.R_OK,dir_fd=fd,follow_symlinks=False)):
                        omit(path, 'cannot be read', details)
                        continue
                    if kind:
                        movable = stat.S_ISLNK(details.st_mode) or (
                            stat.S_ISREG(details.st_mode) and details.st_nlink > 1)
                        if stat.S_ISREG(details.st_mode) and details.st_nlink == 2:
                            twins[(folder, details.st_ino)] = (path, details)
                        omit(path, gap(name, details), details, movable=movable, fd=fd)
                        continue
                    if stat.S_ISDIR(details.st_mode):
                        sub = os.open(name, os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY, dir_fd=fd)
                        try:
                            if not os.path.samestat(os.fstat(sub), details):
                                omit(path, 'changed while being read', details)
                                continue
                            entries[path] = dict(kind='directory', identity=[device, details.st_ino])
                            gradle = name == 'build' and (marker(fd,'build.gradle') or marker(fd,'build.gradle.kts'))
                            walk((*prefix, name), sub, gradle)
                        finally:
                            os.close(sub)
                    elif details.st_size > MAX_FILE:
                        omit(path, details.st_size, details, movable=True)
                    else:
                        candidates.append((path, details))
                        total += details.st_size
                        if max_bytes is not None and total > max_bytes:
                            manifest['incomplete'] = True
                            return
                except (ResourceError, OSError) as exc:
                    error(path, exc, details, fd)

    with safe_open(root, (), directory=True) as (fd, _, info):
        device = info.st_dev
        walk((), fd)

    if manifest.get('incomplete') and not metadata_only:
        return
    repair = set()
    for key in leftovers.intersection(twins):
        path, info = twins[key]
        if info.st_size <= MAX_FILE:
            omitted.pop(path)
            manifest['uncovered'].pop(path)
            manifest['movable'].pop(path)
            repair.add(path)
            candidates.append((path, info))
            total += info.st_size
    budget = value('builder.version_bytes')
    if total > budget:
        candidates.sort(key=lambda pair: (pair[1].st_size, pair[0]))
    folders = {}
    for path, info in candidates:
        if info.st_size > budget:
            omit(path, {'bytes':info.st_size}, info, movable=True)
            continue
        budget -= info.st_size
        if metadata_only:
            entries[path] = True
            continue
        parent, _, name = path.rpartition('/')
        folders.setdefault(parent, []).append((path, name, info))
    del candidates

    def check(info, path):
        if path in repair and stat.S_ISREG(info.st_mode) and info.st_nlink == 2 and info.st_dev == device:
            return
        checked_file(info, device)

    def read(fd, name, info, path):
        nonlocal budget
        reserved = info.st_size
        old = previous.get(path, {})
        if old.get('stamp') == stamp(info) and max(info.st_mtime_ns, info.st_ctime_ns) <= cutoff and path not in repair:
            return old, None
        for attempt in range(3):
            check_stop()
            if attempt:
                info = os.stat(name, dir_fd=fd, follow_symlinks=False)
            check(info, path)
            if info.st_size > MAX_FILE or info.st_size > budget + reserved:
                omit(path, info.st_size if info.st_size > MAX_FILE else {'bytes':info.st_size}, info, movable=True)
                return
            flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
            with os.fdopen(os.open(name, flags, dir_fd=fd), 'rb') as stream:
                opened = os.fstat(stream.fileno())
                check(opened, path)
                if stamp(opened) != stamp(info):
                    continue
                raw = stream.read(info.st_size + 1)
                if (len(raw) != info.st_size or stamp(os.fstat(stream.fileno())) != stamp(info)
                        or stamp(os.stat(name, dir_fd=fd, follow_symlinks=False)) != stamp(info)):
                    continue
            budget += reserved - info.st_size
            sha = hashlib.sha256(raw).hexdigest()
            item = dict(path=path, kind='file', mode=mode(info), stamp=stamp(info), sha256=sha)
            if path in repair:
                item['repair'] = True
            if old.get('sha256') == sha and old.get('oid'):
                item['oid'] = old['oid']
                return item, None
            return item, raw
        omit(path, 'still being written', info)

    for parent, files in folders.items():
        try:
            with safe_open(root, parent.split('/') if parent else (), directory=True) as (fd, _, info):
                if info.st_dev != device or (parent and entries.get(parent, {}).get('identity') != [device, info.st_ino]):
                    raise ResourceError('not_found', 404)
                for path, name, details in files:
                    check_stop()
                    try:
                        result = read(fd, name, details, path)
                    except (OSError, ResourceError, ExecutionError) as exc:
                        check_stop()
                        error(path, exc, details, fd)
                        continue
                    if result:
                        entries[path] = result[0]
                        yield result
                        del result
        except (ResourceError, OSError) as exc:
            for path, _, details in files:
                if path not in entries:
                    error(path, exc, details)


def empty():
    return dict(started=time.time_ns(), entries={}, omitted={}, uncovered={})


def reserve(directory, extra=0):
    if shutil.disk_usage(directory).free < value('builder.reserve_bytes') + extra:
        raise ExecutionError('version_disk_space', 503, LOW_SPACE)


class Portions:
    """Finish independent blob packs. Only the final commit publishes the version."""
    def __init__(self, history):
        self.history = history
        self.cancel = cancelled.get()
        self.progress = history.directory/'import.jsonl'
        self.streams = {}
        self.pending = {}
        self.next_check = 0
        self.size = 0

    def resume(self):
        saved = {}
        if self.progress.exists():
            with self.progress.open('rb') as lines:
                for line in lines:
                    try:
                        saved.update(json.loads(line))
                    except ValueError:
                        break
        return saved

    def add(self, item, raw, oid):
        if self.size + len(raw) > PORTION:
            self.finish()
        large = len(raw) > MIB
        if large not in self.streams:
            self.streams[large] = tempfile.TemporaryFile(dir=self.history.directory)
        if self.size >= self.next_check or large:
            reserve(self.history.directory, self.size + 2 * len(raw) + 2 * MIB)
            self.next_check = self.size + MIB
        stream = self.streams[large]
        stream.write(f'blob\ndata {len(raw)}\n'.encode())
        stream.write(raw)
        stream.write(b'\n')
        self.size += len(raw)
        self.pending[item['path']] = item

    def finish(self):
        if not self.streams:
            return
        for large, stream in self.streams.items():
            check_stop()
            stream.write(b'done\n')
            size = stream.tell()
            stream.seek(0)
            reserve(self.history.directory, size + size//100 + MIB)
            options = ('-c','fastimport.unpackLimit=0','-c','core.compression=0','-c','pack.compression=0',
                       '-c','core.bigFileThreshold=1m') if large else ()
            self.history.git(*options, 'fast-import', '--quiet', '--done', stdin=stream,
                             timeout=value('workflow.git_seconds') + size/MIB, cancel=self.cancel)
            stream.close()
        data = canonical(self.pending)
        reserve(self.history.directory, len(data) + MIB)
        with self.progress.open('a') as log:
            log.write(data+'\n')
            log.flush()
            os.fsync(log.fileno())
        self.next_check = 0
        self.pending.clear()
        self.streams.clear()
        self.size = 0

    def close(self):
        for stream in self.streams.values():
            stream.close()


class Versions(History):
    @classmethod
    def project(cls, lane, owner, project):
        return cls.protected('builder-versions', digest([lane, owner, str(project)]))

    @contextmanager
    def exclusive(self, *, timeout=None):
        # Keep acquisition interruptible even while another import is running.
        if timeout is not None:
            with super().exclusive(timeout=timeout):
                yield
            return
        deadline = time.monotonic() + value('workflow.turn_seconds')
        while True:
            check_stop()
            entered = False
            try:
                with super().exclusive(timeout=.25):
                    entered = True
                    yield
                    return
            except ExecutionError as exc:
                if entered or exc.code != 'history_busy' or time.monotonic() >= deadline:
                    raise

    def clean_temporary(self):
        if self.repo.is_dir():
            for base, dirs, files in os.walk(self.repo):
                for name in files:
                    if name.endswith('.lock') or name.startswith(('tmp_pack_', 'tmp_idx_', 'tmp_obj_')):
                        (Path(base)/name).unlink(missing_ok=True)

    def generation(self):
        path = self.directory/'generation'
        return path.read_text() if path.exists() else None

    def load(self, ref):
        if ref.get('kind') != KIND:
            raise ExecutionError('invalid_checkpoint', 409)
        if self.generation() != ref.get('generation'):
            raise ExecutionError('checkpoint_damaged', 409, DAMAGED)
        commit = self.valid_commit(ref['version'])
        raw = self.git('cat-file', 'blob', commit + ':' + MANIFEST).stdout
        if hashlib.sha256(raw).hexdigest() != ref['digest']:
            raise ExecutionError('checkpoint_digest_conflict', 409)
        manifest = json.loads(raw)
        pages = manifest.get('pages', {})
        if pages:
            for page, data in zip(pages.values(),self.blobs(i['oid'] for i in pages.values()),strict=True):
                if hashlib.sha256(data).hexdigest() != page['sha256']:
                    raise ExecutionError('checkpoint_digest_conflict',409)
                manifest['entries'].update(json.loads(data))
        return manifest

    def previous(self, *, strict=False):
        try:
            ref = self.journal()
        except (OSError, ValueError, AttributeError):
            return {}  # The journal alone is a dispensable cache.
        try:
            return self.load(ref)
        except (KeyError, ValueError, ExecutionError) as exc:
            if strict:
                raise ExecutionError('history_git_failed',503) from exc
            return {}

    @serialized
    def capture(self, root, target=None):
        self.clean_temporary()
        reserve(self.directory)
        broken = {'history_git_failed','invalid_history_commit','checkpoint_digest_conflict'}
        try:
            try:
                return self._capture(root, target)
            except ExecutionError as exc:
                if exc.code not in broken:
                    raise
            # A passing fault must not cost the older versions. Only a second one is damage.
            self.clean_temporary()
            return self._capture(root, target)
        except ExecutionError as exc:
            if exc.code not in broken:
                raise
            reserve(self.directory)
            # Never rotate on cancellation, lack of space, or a missing Git binary.
            suffix = uuid.uuid4().hex
            if self.repo.exists():
                moved = self.directory/f'damaged-{suffix}'
                self.repo.rename(moved)
                os.utime(moved)
            (self.directory/'generation').write_text(suffix)
            for name in ('state.json', 'import.jsonl'):
                (self.directory/name).unlink(missing_ok=True)
            return self._capture(root, target)
        finally:
            self.clean_temporary()

    def _capture(self, root, target):
        if not self.repo.exists():
            if (self.directory/'state.json').exists():
                raise ExecutionError('history_git_failed',503)
            self.initialize_repo()
        elif any(not (self.repo/name).is_file() or not (self.repo/name).stat().st_size
                 for name in ('HEAD', 'config', 'info/attributes')):
            raise ExecutionError('history_git_failed',503)
        prior = self.previous(strict=True)
        portions = Portions(self)
        prior.setdefault('entries', {}).update(portions.resume())
        if target:
            target = self.target(target)
            prior['required'] = required_paths(target)
        manifest = empty()
        ref = dict(kind=KIND)
        if generation := self.generation():
            ref['generation'] = generation

        def records():
            yield from scan(Path(root), prior, manifest)
            portions.finish()
            check_stop()
            if target and manifest.get('movable'):
                # Authenticate the exact sibling names in the rollback version
                # before dispatch, without growing the database reference.
                manifest['undo_moves'] = Plan(manifest,target).moves
            header = {k:v for k,v in manifest.items() if k != 'staging'}
            if len(manifest['entries']) > 8192:
                # Stable buckets keep a one-file change from duplicating the
                # entire index, including in a single enormous directory.
                buckets = {}
                for path, entry in manifest['entries'].items():
                    key = hashlib.sha256(path.encode()).hexdigest()[:2]
                    buckets.setdefault(key, {})[path] = entry
                header.update(entries={},pages={})
                for key, entries in buckets.items():
                    check_stop()
                    data = canonical(entries).encode()
                    sha = hashlib.sha256(data).hexdigest()
                    previous = prior.get('pages', {}).get(key)
                    if previous and previous['sha256'] == sha:
                        page = previous
                        data = None
                    else:
                        page = dict(path='.builder-index/'+key, mode=0o644, sha256=sha)
                    yield page, data
                    page['kind'] = 'file'
                    header['pages'][key] = page
            raw = canonical(header).encode()
            reserve(self.directory, 2 * len(raw) + len(manifest['entries'])*256)
            ref['digest'] = hashlib.sha256(raw).hexdigest()
            yield dict(path=MANIFEST, mode=0o644, sha256=ref['digest']), raw

        try:
            version = self.commit_records(records(), [], 'Builder checkpoint', {}, record_ids=True,
                                          portions=portions)
            ref['version'] = self.valid_commit(version)
            self.git('cat-file', '-e', version + '^{commit}')
            self.save(ref)
            portions.progress.unlink(missing_ok=True)
            return ref, manifest
        finally:
            portions.close()

    def difference_count(self, root, ref):
        """Best effort only. Do not hold up Stop for a large or uncertain comparison."""
        if ref.get('entry_count', 1001) > 1000:
            return
        with self.exclusive(timeout=.1):
            before = self.load(ref)
        current = empty()
        for _, raw in scan(Path(root), before, current, max_entries=1000, max_bytes=8*MIB):
            del raw
        if current.get('incomplete') or current['uncovered'] or before['uncovered']:
            return
        old, new = before['entries'], current['entries']
        return sum(image(old.get(p)) != image(new.get(p)) for p in old.keys() | new.keys()
                   if old.get(p, {}).get('kind') == 'file' or new.get(p, {}).get('kind') == 'file')

    def preview(self, root, ref, *, changed_paths=None, plans=None):
        with self.exclusive():
            target = self.target(ref)
            prior = self.previous()
        prior['required'] = required_paths(target)
        current = empty()
        for _, raw in scan(Path(root), prior, current):
            del raw
        plan = Plan(current, target)
        if changed_paths is not None:
            changed_paths.update(plan.changes)
        if plans is not None:
            plans.append(plan)
        return plan.summary()

    def target(self, ref):
        if 'manifest' in ref:
            if digest(ref['manifest']) != ref['digest']:
                raise ExecutionError('checkpoint_digest_conflict', 409)
            legacy = empty()
            legacy['legacy'] = True
            for item in ref['manifest']:
                path = item['path']
                try:
                    parts(path)
                except (ResourceError, ExecutionError):
                    legacy['omitted'][path] = 0
                else:
                    legacy['entries'][path] = item
            return legacy
        try:
            target = self.load(ref)
        except (ExecutionError, KeyError, ValueError):
            raise ExecutionError('checkpoint_damaged', 409, DAMAGED) from None
        return target

    @serialized
    def prepare(self, ref, current, expected, spool):
        """Verify only bytes that will be replaced, removed or written."""
        from .version_paths import legacy_blob
        plan = Plan(current, self.target(ref))
        if expected and plan.summary()['preimage'] != expected:
            raise ExecutionError('builder_preimage_changed', 409)
        files = {}
        for old, new in plan.changes.values():
            if old and old['kind'] == 'file':
                files[old['sha256']] = old
            if new and new['kind'] == 'file':
                sha = new['sha256']
                if 'manifest' in ref:
                    plan.stage(spool, sha, legacy_blob(ref, sha))
                else:
                    files[sha] = new
        # Bound the extra cat-file output even for a many-gigabyte restore.
        batch, total = {}, 0
        def verify():
            check_stop()
            for sha, raw in zip(batch, self.blobs(batch.values()), strict=True):
                plan.stage(spool, sha, raw)
            batch.clear()
        for sha, item in files.items():
            batch[sha] = item['oid']
            total += item['stamp'][2]
            if total >= PORTION:
                verify()
                total = 0
        if batch:
            verify()
        if plan.needed.difference(plan.offsets):
            raise ExecutionError('checkpoint_digest_conflict', 409)
        spool.flush()
        return plan


def required_paths(target):
    # A new cache marker must not hide either end of a saved move on undo.
    moves = target.get('undo_moves')
    if not moves:
        return target['entries']
    return target['entries'].keys() | moves.keys() | {m['to'] for m in moves.values()}


def image(item):
    if not item:
        return None
    return [item['kind'], item.get('sha256'), item.get('mode') if item['kind']=='file' else None]


def beside(path, occupied):
    parent, _, name = path.rpartition('/')
    index = 1
    while True:
        suffix = ' (before going back)' + (f' {index}' if index > 1 else '')
        base = name.encode()[:min(255, 2048-len(parent.encode())-bool(parent))-len(suffix)].decode('utf8','ignore')
        if not base:
            return None
        candidate = (parent+'/' if parent else '') + base + suffix
        if candidate not in occupied:
            return candidate
        index += 1


class Plan:
    def __init__(self, current, target):
        before, after = current['entries'], target['entries']
        self.staging = current.get('staging', [])
        self.moves, self.returns, self.skipped = {}, {}, {}
        self.changes, self.offsets, self.needed = {}, {}, set()
        self.omitted = omitted = {**target['omitted'], **current['omitted']}
        occupied = before.keys() | after.keys() | omitted.keys()
        blocked = set()
        movable = current.get('movable', {})
        # A rollback may need to move an uncovered original back to its old name.
        # The saved identity prevents us picking up somebody else's replacement.
        for path, move in target.get('undo_moves', {}).items():
            source = move['to']
            blocked.add(source)
            info = movable.get(source) or before.get(source, {}).get('stamp')
            if info and info[:2] == move['stamp'][:2] and path not in current['omitted']:
                self.returns[path] = dict(source=source, stamp=info)
                omitted.pop(path, None)
            elif path not in current['omitted']:
                self.skipped[path] = 'the saved original has moved'
        self.missing = {}
        self.unchecked = set()
        for path, saved in sorted(target.get('uncovered', {}).items()):
            if path in self.returns:
                continue
            now = current.get('uncovered', {}).get(path)
            if path in before:
                item = before[path]
                if item['kind'] == 'directory':
                    now = ['directory']
                else:
                    stamp_now = item['stamp']
                    now = ['file', stamp_now[2], stamp_now[4]]
            uncertain = (['directory'] in (saved, now) or ['directory', 'incomplete'] in (saved, now))
            if now == saved and saved != ['unknown'] and not uncertain:
                continue
            if now is None:
                inaccessible = any(str(p) in current['omitted'] for p in Path(path).parents)
                why = 'cannot check, no copy' if inaccessible else 'deleted, no copy'
            elif ['unknown'] in (saved, now) or uncertain:
                why = 'cannot check, no copy'
            elif saved[0] == 'directory':
                why = 'changed since, no copy'
            else:
                why = 'changed since, no copy of the earlier one'
            if saved[0] == 'directory' and now is not None:
                self.unchecked.add(path)
            self.missing[path] = (size_text(saved[1]) + ', ' if saved[0]=='file' else '') + why
        # A new uncovered file stays in place. Never call that an exact match.
        self.kept = []
        if 'uncovered' in target and not target.get('legacy'):
            self.kept = sorted(p for p in current.get('uncovered', {})
                               if p not in target['omitted'] and p not in after and p not in blocked)
        for path in sorted(after.keys() & movable.keys()):
            if path in blocked:
                continue
            dest = beside(path, occupied)
            if dest:
                self.moves[path] = dict(to=dest, stamp=movable[path])
                occupied.add(dest)
                omitted.pop(path, None)
        if target.get('legacy'):
            for path in before.keys() - after.keys():
                try:
                    relative_parts(path)
                except ResourceError:
                    omitted[path] = 'name could not be stored'
        protected = {str(p) for path in omitted for p in Path(path).parents}
        for path in sorted(before.keys() | after.keys() | self.returns.keys()):
            old, new = before.get(path), after.get(path)
            if path in self.returns:
                new = dict(kind='original')
            if image(old) == image(new):
                continue
            parents = Path(path).parents
            if path in blocked or any(str(p) in blocked for p in parents):
                continue
            obstacle = next((p for p in [path, *map(str, parents)] if p in omitted), None)
            if obstacle:
                if new:
                    reason = omitted[obstacle]
                    self.skipped[path] = reason if isinstance(reason, str) else 'cannot safely replace what is there'
                continue
            if path in protected and old and old['kind']=='directory' and (not new or new['kind']!='directory'):
                if new:
                    self.skipped[path] = 'the folder holds files a version does not cover'
                    blocked.add(path)
                continue
            try:
                parts(path)
            except (ResourceError, ExecutionError):
                self.skipped[path] = 'the name cannot be used'
                continue
            self.changes[path] = (old, new)
            if new and new['kind']=='file':
                self.needed.add(new['sha256'])

    def leave(self, paths):
        """Leave these files as they are, with the folders they are in."""
        paths = set(paths)
        around = {str(p) for path in paths for p in Path(path).parents}
        for path, (old, new) in list(self.changes.items()):
            if (path in paths or path in around and old and (not new or new['kind'] != 'directory')
                    or any(str(p) in paths for p in Path(path).parents)):
                del self.changes[path]
                self.moves.pop(path, None)

    def summary(self):
        groups = {'change': [], 'appear': [], 'disappear': []}
        fingerprint = []
        for path, (old, new) in self.changes.items():
            group = 'change' if (old or path in self.moves) and new else 'disappear' if old else 'appear'
            groups[group].append(path)
            fingerprint.append((path, group, image(new), self.moves.get(path, {}).get('to'),
                                self.returns.get(path, {}).get('source')))
        # What is lost for certain comes first, each kind with its own five names and its own count.
        line = lambda path: f'{label(path)} ({self.missing[path]})'
        lost = [p for p in self.missing if p not in self.unchecked]
        unsure = [p for p in self.missing if p in self.unchecked]
        return dict(preimage=digest(fingerprint), counts={k:len(v) for k,v in groups.items()},
                    names={k:[label(p) for p in v[:3]] for k,v in groups.items()},
                    cannot_restore=[line(p) for p in lost[:5] + unsure[:5]],
                    cannot_check=[line(p) for p in unsure[:5]],
                    cannot_restore_count=len(self.missing), cannot_check_count=len(unsure),
                    kept=listed([label(p) for p in self.kept[:5]], total=len(self.kept)),
                    not_restored={label(p):reason for p, reason in islice(self.skipped.items(), 200)},
                    moved={label(p):label(m['to']) for p,m in islice(self.moves.items(), 200)})

    def stage(self, spool, sha, raw):
        if hashlib.sha256(raw).hexdigest() != sha:
            raise ExecutionError('checkpoint_digest_conflict', 409)
        if sha in self.needed:
            self.offsets[sha] = (spool.tell(), len(raw))
            spool.write(raw)

    def operations(self, spool):
        import base64
        for path in self.staging:
            yield dict(action='clean', path=path)
        for path, move in self.moves.items():
            yield dict(action='move', path=path, **move)
        for path, (old, new) in reversed(self.changes.items()):
            if old and (not new or new['kind'] != old['kind']):
                yield dict(action='remove', path=path, before=old)
        for path, (old, new) in self.changes.items():
            if not new:
                continue
            if new['kind']=='original':
                yield dict(action='return', path=path, **self.returns[path])
                continue
            if new['kind']=='directory':
                yield dict(action='mkdir', path=path)
                continue
            sha = new['sha256']
            start, size = self.offsets[sha]
            spool.seek(start)
            for offset in range(0, max(size, 1), 576 * 1024):
                raw = spool.read(min(size-offset, 576 * 1024))
                yield dict(action='write', path=path, before=old if old and old['kind']=='file' else None,
                           sha256=sha, mode=new['mode'], offset=offset, size=size,
                           data=base64.b64encode(raw).decode())

    def batches(self, spool):
        batch, used = [], 0
        for op in self.operations(spool):
            cost = len(canonical(op)) + 1
            if batch and (used + cost > 850000 or len(batch) >= 256):
                yield batch
                batch, used = [], 0
            batch.append(op)
            used += cost
        if batch:
            yield batch


def coverage(root, *, limit=None):
    """Apply the same exclusions and aggregate size budget without opening file data."""
    manifest = empty()
    for _ in scan(Path(root), {}, manifest, metadata_only=True, max_entries=limit):
        pass
    return manifest


def delete_warning(root, path, size):
    if size > MAX_FILE or path not in coverage(root)['entries']:
        return f'No copy of {path.rpartition("/")[2]} is kept. It cannot come back.'


# Words that may stand before the program, and programs that remove or replace what they name.
BEFORE = {'sudo', 'then', 'do', 'else', 'env', 'command', 'exec', 'time', 'nohup', '!', '{'}
REMOVES = {'rm', 'mv', 'unlink', 'shred', 'truncate'}
REMOVAL = re.compile(r'(?<![\w./-])(?:rm|mv|unlink|shred|truncate)(?![\w.-])|-delete\b|git\s+clean\b')


HEREDOC = re.compile(r"""(?<!<)<<(?!<)-?[ \t]*(?:'([^'\n]+)'|"([^"\n]+)"|\\?([A-Za-z_][\w.-]*))""")
SHELL = re.compile(r'(?:^|[\s;&|(/])(?:ba|z|da)?sh(?![\w.-])')


def as_read(command):
    """The text that a shell runs: lines joined, and nothing that is only written into a file."""
    from bisect import bisect_left
    lines, kept, at, places = command.split('\n'), [], 0, {}
    if '<<' in command:
        for number, line in enumerate(lines):
            places.setdefault(line.lstrip('\t'), []).append(number)
    while at < len(lines):
        line, at = lines[at], at + 1
        kept.append(line)
        for found in HEREDOC.finditer(line) if places else ():
            ends = places.get(found[1] or found[2] or found[3], [])
            after = bisect_left(ends, at)
            if after == len(ends):
                break
            if SHELL.search(line):
                kept.extend(lines[at:ends[after]])
            at = ends[after] + 1
    return '\n'.join(kept).replace('\\\n', '')


def destructive_operands(command):
    """Recognize common shell operations for notices only. Never execute or grant scope.

    Yields (folder, name, sources), with sources for a name that something is copied or
    moved onto. A name of None stands for the whole project: what is removed cannot be
    told from the text, as with variables, loops and xargs.
    """
    import shlex
    from itertools import chain
    lexer = shlex.shlex(command, posix=True, punctuation_chars=';&|()<>\n')
    lexer.whitespace, lexer.whitespace_split, lexer.commenters = ' \t', True, ''
    folder, words, redirect, outer = '', [], '', []

    def target(name, sources=()):
        return (folder, None if folder is None or re.search(r'[$`{]', name) else name, sources)

    for token in chain(lexer, (';',)):
        if token and not token.strip(';&|()<>\n') and ('<' in token or '>' in token):
            redirect = token
            continue
        if redirect:
            if redirect in ('>', '>|', '&>') or redirect == '>&' and not token.isdigit():
                yield target(token)
            redirect = ''
            continue
        if token.strip(';&|()\n') or not token:
            words.append(token)
            continue
        while words and (words[0] in BEFORE or re.match(r'\w+=', words[0])):
            words.pop(0)
        if words:
            program, *args = words
            program = os.path.basename(program)
            if program == 'git' and args:
                program, *args = args if args[0] in ('rm', 'mv') else ['git ' + args[0], *args[1:]]
            split = args.index('--') if '--' in args else len(args)
            names = [a for a in args[:split] if not a.startswith('-')] + args[split+1:]
            if program == 'cd':
                known = len(names) == 1 and folder is not None and not re.search(r'[$`{*?]', names[0])
                folder = os.path.join(folder, names[0]) if known else None
            elif program in REMOVES:
                sources = names[:-1] if program == 'mv' else names
                for name in sources:
                    yield target(name)
                if program == 'mv' and names:
                    yield target(names[-1], sources)
            elif program == 'cp' and len(names) > 1:
                yield target(names[-1], names[:-1])
            elif program == 'find' and only_rebuilt(args):
                pass
            elif program == 'find':
                if REMOVAL.search(' '.join(args)):
                    roots = []
                    for arg in args:
                        if arg.startswith('-') or arg == '!':
                            break
                        roots.append(arg)
                    for name in roots or ['.']:
                        yield target(name)
            elif REMOVAL.search(' '.join([program, *args])) and program in (
                    'bash', 'sh', 'zsh', 'dash', 'eval', 'xargs', 'parallel', 'git clean'):
                yield (folder, None, ())
        words = []
        for sign in token:  # A cd inside brackets ends with them.
            if sign == '(':
                outer.append(folder)
            elif sign == ')' and outer:
                folder = outer.pop()


def only_rebuilt(args):
    """True for the usual clean-up, as in  find . -name __pycache__ -exec rm -rf {} +"""
    names = [after.casefold() for word, after in zip(args, args[1:]) if word in ('-name', '-iname')]
    return (bool(names) and not {'!', '-not'} & set(args) and len(names) == sum(a in ('-o', '-or') for a in args) + 1
            and all(name in REBUILT or name in ('*.pyc', '*.pyo', '.ds_store') for name in names))


def not_kept(root, target, uncovered):
    """Whether exactly this name exists: None if not, else True when no version holds it."""
    *folders, name = target
    try:
        with safe_open(root, folders, directory=True) as (fd, parent, info):
            item = os.stat(name, dir_fd=fd, follow_symlinks=False) if fd is not None else (parent/name).lstat()
    except (OSError, ResourceError, ValueError):
        return None
    lower = [n.casefold() for n in target]
    if HISTORY & set(lower):
        return not lower[-1].endswith('.lock')
    kind = leave_out_kind(name, item, info.st_dev)
    if REBUILT & set(lower[:-1]) or kind == 'dependency' or lower[-1] == 'venv' and stat.S_ISDIR(item.st_mode):
        return False
    if kind or stat.S_ISREG(item.st_mode) and item.st_size > MAX_FILE:
        return True
    try:
        parts('/'.join(target))
    except (ResourceError, ExecutionError):
        return True
    return any('/'.join(target[:end]) in uncovered for end in range(1, len(target)+1))


def only_guessed(command):
    """The command removes nothing by its words and writes to a name that only the shell knows ("> $f")."""
    try:
        text = as_read(command)
        return not REMOVAL.search(text) and all(name is None for _, name, _ in destructive_operands(text))
    except ValueError:
        return False


def command_warning(root, command, cwd, *, private=None):
    """What the command may remove for good. `private`: the place of the protected copies, which hold what a version leaves out."""
    import fnmatch
    try:
        found = []
        command = as_read(command)
        try:
            found.extend(islice(destructive_operands(command), 256))
        except ValueError:  # Quotes that do not close. The words still tell what it is about.
            if REMOVAL.search(command):
                found.append(('', None, ()))
        targets = []
        for folder, name, sources in found:
            if name is None:
                targets.append([])
                continue
            place = os.path.normpath(os.path.join(cwd, folder, name))
            full = os.path.join(root, place)
            if sources and os.path.isdir(full) and not os.path.islink(full):
                paths = [os.path.join(place, os.path.basename(source.rstrip('/'))) for source in sources]
            else:
                paths = [place]
            for path in paths:
                if os.path.isabs(path):
                    path = os.path.relpath(path, root)
                if path != '..' and not path.startswith('../'):
                    targets.append([] if path == '.' else path.split('/'))
        if not targets:
            return
        inventory = coverage(root, limit=50000)
        names = {}
        remaining = 1000
        for target in targets:
            # A name that exists as written is that one file, also with [ ] in it.
            exact = not_kept(root, target, inventory['uncovered']) if target else None
            if exact:
                names['/'.join(target)] = label('/'.join(target))
                continue
            for end, part in enumerate(target if exact is None else (), 1):
                if part.casefold() in HISTORY and end < len(target) and os.path.lexists(
                        os.path.join(root, *target[:end])) and re.search(r'[*?[]', target[-1]):
                    names['/'.join(target[:end])] = label('/'.join(target[:end]))
            if exact is False:
                for part in HISTORY:
                    if os.path.lexists(os.path.join(root, *target, part)):
                        names['/'.join([*target, part])] = label('/'.join([*target, part]))
            # A hidden folder is represented by a single entry in a version.
            # When the command names files in it, look into the named parent itself.
            hidden = any(inventory['uncovered'].get('/'.join(target[:end]), [None])[0] == 'directory'
                         for end in range(1, len(target)))
            if (exact is None and target and remaining and (hidden or inventory.get('incomplete'))
                    and len(target) <= 32):
                try:
                    with safe_open(root, target[:-1], directory=True) as (fd, _, info), os.scandir(fd) as children:
                        for child in islice(children, remaining):
                            remaining -= 1
                            if not fnmatch.fnmatchcase(child.name, target[-1]):
                                continue
                            path = '/'.join([*target[:-1], child.name])
                            item = child.stat(follow_symlinks=False)
                            kind = leave_out_kind(child.name, item, info.st_dev)
                            if kind != 'dependency' and (hidden or kind or child.name.startswith('.') or
                                                        stat.S_ISREG(item.st_mode) and item.st_size > MAX_FILE):
                                inventory['uncovered'][path] = ['unknown']
                except (ResourceError, OSError):
                    pass
            for path in inventory['uncovered']:
                components = path.split('/')
                if len(components) < len(target):
                    continue
                if all(name == pattern if exact is not None else
                       (not name.startswith('.') or pattern.startswith('.')) and fnmatch.fnmatchcase(name, pattern)
                       for name, pattern in zip(components, target)):
                    names[path] = label(path)
        if private and names:
            kept = private.expected(root, private.units(inventory))
            names = {path:name for path, name in names.items() if not any(
                '/'.join(path.split('/')[:end]) in kept for end in range(1, path.count('/') + 2))}
        if names:
            end = 'If this deletes it, it is gone.' if len(names)==1 else 'If this deletes them, they are gone.'
            return 'No copy of ' + listed(list(names.values())[:5], total=len(names)) + ' is kept. ' + end
    except (ValueError, OSError, TypeError, ResourceError, ExecutionError, OverflowError):
        return None
