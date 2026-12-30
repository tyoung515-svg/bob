"""Bounded no-follow reads shared by tools and the preview route."""
import base64
import fnmatch
import mimetypes
import os
import re
import stat
import heapq
import hashlib
import json
import time
from itertools import islice
from pathlib import Path

from core.portal_resources import ResourceError, relative_parts, safe_open
from core.execution.models import ExecutionError, integer
from .version_paths import parts as literal_parts

PREVIEW_CAP = 5 * 1024 * 1024
READ_CAP = 256 * 1024
EDIT_CAP = 2 * 1024 * 1024  # a file that an edit may change, and that a search looks into
SEARCH_SECONDS = 15  # The worker has 30.
SEARCH_LINES = 100
SEARCH_BYTES = 60_000


def file_parts(path):
    # Drive letters and backslashes are literal only on the POSIX worker.
    return literal_parts(path) if os.name == 'posix' else relative_parts(path)


def browse(root, path=''):
    """Metadata only; share Builder's no-follow traversal, including dot entries.

    Symlinks/reparse points are visible but cannot be traversed. Reserved file
    contents retain their existing read/preview policy.
    """
    parts = relative_parts(path, empty=True, include_reserved=True)
    with safe_open(Path(root), parts, directory=True) as (fd, target, _):
        # Retain only the first 1001 names, rather than an unbounded directory.
        with os.scandir(fd if fd is not None and os.scandir in os.supports_fd else target) as scan:
            names = heapq.nsmallest(1001, (entry.name for entry in islice(scan, 10001)))
        entries = []
        for name in names[:1000]:
            try:
                info = os.stat(name, dir_fd=fd, follow_symlinks=False) if fd is not None else (target/name).lstat()
            except FileNotFoundError:
                continue  # Concurrent removal, never follow the replacement.
            link = stat.S_ISLNK(info.st_mode) or getattr(info, 'st_file_attributes', 0) & 0x400
            entries.append(dict(name=name, kind='symlink' if link else 'dir' if stat.S_ISDIR(info.st_mode) else 'file',
                                size=info.st_size, mtime=info.st_mtime))
        return dict(path=path, entries=entries, truncated=len(names)>1000)


def checkpoint_snapshot(root):
    from core.execution.workspaces import snapshot
    def allowed(parts):
        try:
            relative_parts('/'.join(parts))
            return True
        except ResourceError:
            return False
    # Builder commands may create .pytest_cache and other reserved dot paths.
    # Keep these outside undo, just like existing .git/node_modules exclusions.
    return snapshot(root,path_filter=allowed)


def read(root, path, offset=0, limit=READ_CAP):
    integer(offset, 0, 2**40)
    integer(limit, 1, PREVIEW_CAP)
    with safe_open(Path(root), file_parts(path)) as (fd, _, info):
        if info.st_nlink != 1:
            raise ExecutionError('shared_file_refused', 403)
        with os.fdopen(os.dup(fd), 'rb') as stream:
            stream.seek(offset)
            data = stream.read(limit)
        return data, info.st_size


def preview(root, path):
    # Bytes and provenance come from the same no-follow descriptor, rather than
    # a second path lookup that could describe a replacement file.
    with safe_open(Path(root), file_parts(path)) as (fd, _, info):
        if info.st_nlink != 1:
            raise ExecutionError('shared_file_refused', 403)
        with os.fdopen(os.dup(fd), 'rb') as stream:
            data = stream.read(PREVIEW_CAP)
        after = os.fstat(fd)
        if (info.st_size, info.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
            raise ExecutionError('preview_changed', 409)
        size = info.st_size
    # OS MIME databases commonly label .ts as MPEG transport streams; source
    # previews must stay readable code and use the existing Monaco renderer.
    source = Path(path).suffix.lower() in {'.ts','.tsx','.jsx','.rs','.toml','.yaml','.yml','.sh','.ps1','.go','.kt','.c','.h','.cpp'}
    return dict(path=path, mime='text/plain' if source else mimetypes.guess_type(path)[0] or 'application/octet-stream',
                bytes_b64=base64.b64encode(data).decode() if size <= PREVIEW_CAP else None,
                size=size, truncated=size > PREVIEW_CAP,
                provenance={'source':'workspace', 'modified_at':info.st_mtime,
                            'sha256':hashlib.sha256(data).hexdigest() if size <= PREVIEW_CAP else None})


def listing(root, path=''):
    parts = () if path == '' else file_parts(path)
    with safe_open(Path(root), parts, directory=True) as (fd, target, _):
        names = sorted(os.listdir(fd if fd is not None else target))
        if len(names) > 2048:
            raise ExecutionError('listing_too_large', 413)
        items = []
        special = 0
        for name in names:
            try:
                file_parts('/'.join((*parts, name)))
            except (ResourceError, ExecutionError) as exc:
                if exc.code == 'invalid_path':
                    special += 1
                continue
            items.append(name)
        result = {'path': path, 'items': items}
        if special:
            result['note'] = ('1 file with a special name is not shown.' if special == 1 else
                              f'{special} files with special names are not shown.')
        return result


def deletion(root, path):
    """Keep a small text preview only. Hash the complete file on both sides of approval."""
    from .version_paths import stamp
    place = Path(root).joinpath(*file_parts(path))
    if place.is_dir() and not place.is_symlink():
        raise ExecutionError('is_a_folder', 409, f'{path} is a folder, and this deletes one file. Delete the folder with shell_run and rm -r. Nothing was deleted.')
    with safe_open(Path(root), file_parts(path)) as (fd, _, info):
        if info.st_nlink != 1:
            raise ExecutionError('shared_file_refused', 403, f'{path} is shared with another name. I cannot delete it here.')
        with os.fdopen(os.dup(fd), 'rb') as stream:
            if info.st_size <= READ_CAP:
                data = stream.read(info.st_size + 1)
                checksum = hashlib.sha256(data)
            else:
                data = b''
                checksum = hashlib.file_digest(stream, 'sha256')
        if stamp(info) != stamp(os.fstat(fd)):
            raise ExecutionError('builder_preimage_changed', 409)
    try:
        text = data.decode()
    except UnicodeDecodeError:
        text = ''
    if any(not c.isprintable() and c not in '\n\r\t' for c in text):
        text = ''
    return {'size':info.st_size, 'sha256':checksum.hexdigest()}, text


def moving(root, path, to):
    """What is moved, as it is now. Only what a saved version holds may move, so that Undo can take it back."""
    from .versions import MAX_FILE, coverage
    parts, target = file_parts(path), file_parts(to)
    here = Path(root).joinpath(*parts)
    if target[:len(parts)] == parts:
        raise ExecutionError('invalid_tool_arguments', 422, 'The new place is the old one, or inside it. Nothing was moved.')
    place = Path(root).joinpath(*target)
    if os.path.lexists(place):
        raise ExecutionError('move_target_exists', 409, f'{to} is there already. Nothing was moved. ' + (
            f'To move into this folder give the full new name, such as {to}/{parts[-1]}.' if place.is_dir() else 'Choose another name.'))
    if here.is_dir() and not here.is_symlink():
        with safe_open(Path(root), parts, directory=True):
            pass
        kept = coverage(root)
        inside = path + '/'
        if any(name == path or name.startswith(inside) for name in (*kept['omitted'], *kept['uncovered'])):
            raise ExecutionError('move_not_kept', 409, f'{path} holds files of which no copy is kept, such as installed packages or private files. '
                                 'Undo could not bring them back. Nothing was moved. Move the single files, or use a command.')
        names = sorted(name for name in kept['entries'] if name.startswith(inside))
        marks = [[name, os.lstat(Path(root, name)).st_mtime_ns, os.lstat(Path(root, name)).st_size] for name in names]
        return {'folder':True, 'items':len(names), 'sha256':hashlib.sha256(json.dumps(marks).encode()).hexdigest()}
    with safe_open(Path(root), parts) as (fd, _, info):
        if info.st_nlink != 1:
            raise ExecutionError('shared_file_refused', 403, f'{path} is shared with another name. I cannot move it here.')
        if info.st_size > MAX_FILE:
            raise ExecutionError('move_not_kept', 409, f'{path} is too large, no copy of it is kept. Undo could not take this back. Nothing was moved. Use a command.')
        with os.fdopen(os.dup(fd), 'rb') as stream:
            return {'size':info.st_size, 'sha256':hashlib.file_digest(stream, 'sha256').hexdigest()}


def check_preimage(root, operation, path, expected, to=None):
    try:
        if operation == 'fs_move':
            if moving(root, path, to) != expected:
                raise ExecutionError('builder_preimage_changed', 409)
            return
        if operation == 'fs_delete' and isinstance(expected, dict):
            actual, _ = deletion(root, path)
        else:  # Including older pending deletes.
            data, size = read(root, path, 0, EDIT_CAP)
            if size > len(data):
                raise ExecutionError('builder_preimage_changed', 409)
            actual = hashlib.sha256(data).hexdigest()
    except ResourceError as exc:
        if exc.status != 404:
            raise
        actual = None
    if actual != expected:
        raise ExecutionError('builder_preimage_changed', 409)


def glob_pattern(glob):
    """fnmatch over the whole path, and **/ also means the top folder."""
    choices = [glob]
    while '**/' in choices[-1] and len(choices) < 8:
        choices.append(choices[-1].replace('**/', '', 1))
    return re.compile('|'.join(fnmatch.translate(choice) for choice in choices))


def spread(found, room):
    """How many lines each file may show: every file its first lines before one file shows them all."""
    given = [0] * len(found)
    while room > 0:
        open_ = [n for n, rows in enumerate(found) if given[n] < len(rows)]
        if not open_:
            break
        for n in open_[:room]:
            given[n] += 1
        room -= min(room, len(open_))
    return given


def search(root, pattern, glob='*', *, read_scope=None, inspection=False):
    from collections import Counter
    from core.execution.workspaces import leave_out_kind
    from core.portal_resources import scope_allows
    if len(pattern) > 512 or len(glob) > 512:
        raise ExecutionError('search_too_large', 413)
    notes = []
    try:
        regex = re.compile(pattern)
    except re.error as exc:
        regex = re.compile(re.escape(pattern))
        notes.append(f'This is not a valid regular expression ({exc}), so I searched for exactly these characters.')
    wanted = glob_pattern(glob)
    found, end = [], time.monotonic() + SEARCH_SECONDS  # found: (path, count, first lines)
    skipped = Counter()
    root = Path(root)
    device = root.stat().st_dev

    def visit(parts):
        with safe_open(root, parts, directory=True) as (fd, target, _):
            names = sorted(os.listdir(fd if fd is not None else target))
            if parts and ('CACHEDIR.TAG' in names or 'pyvenv.cfg' in names):
                skipped['tool folders'] += 1
                return True
            for name in names:
                if time.monotonic() > end:
                    return False
                child = '/'.join((*parts, name))
                try:
                    info = os.stat(name, dir_fd=fd, follow_symlinks=False) if fd is not None else (target/name).lstat()
                    folder = stat.S_ISDIR(info.st_mode)
                    if not folder and not wanted.match(child):
                        continue
                    kind = leave_out_kind(name, info, device)
                    if kind or (folder and (name == 'venv' or name == 'build' and
                                             ('build.gradle' in names or 'build.gradle.kts' in names))):
                        skipped[{'credential':'private entries','link':'links or shared files'}.get(kind,'tool folders')] += 1
                        continue
                    path = relative_parts(child) if inspection else file_parts(child)
                    if inspection:
                        from core.inspection import read_parts
                        read_parts(child)
                        if read_scope is not None and not scope_allows(read_scope, root/child):
                            continue
                    if folder:
                        if not visit(path):
                            return False
                        continue
                    if info.st_size > EDIT_CAP:
                        skipped['large files'] += 1
                        continue
                    data, size = read(root, child, 0, EDIT_CAP)
                    if size > len(data):
                        skipped['large files'] += 1
                        continue
                except (ResourceError, ExecutionError, OSError, UnicodeError):
                    skipped['unreadable or private entries'] += 1
                    continue
                if b'\0' in data[:8192]:  # As git and grep tell. Older encodings and coloured logs stay readable.
                    skipped['files that are not text'] += 1
                    continue
                count, rows = 0, []
                for number, line in enumerate(data.decode('utf-8', 'replace').splitlines(), 1):
                    if regex.search(line):
                        count += 1
                        if len(rows) < SEARCH_LINES:
                            rows.append({'line': number, 'text': line[:500]})
                    if not number % 1000 and time.monotonic() > end:
                        if count:
                            found.append((child, count, rows))
                        return False
                if count:
                    found.append((child, count, rows))
        return True

    complete = visit(())
    total = sum(count for _, count, _ in found)
    # Which files, before the lines: the first page tells where to look.
    named = sorted(found, key=lambda row: -row[1])[:SEARCH_LINES]
    matches, used = [], len(json.dumps([[path, count] for path, count, _ in named]))
    for (path, _, rows), given in zip(found, spread([rows for _, _, rows in found], SEARCH_LINES)):
        for row in rows[:given]:
            match = {'path': path, **row}
            used += len(json.dumps(match)) + 2
            if used > SEARCH_BYTES:
                break
            matches.append(match)
    result = {'total': total, 'files': [{'path': path, 'count': count} for path, count, _ in named],
              'matches': matches, 'truncated': not complete or len(matches) < total}
    if skipped:
        notes.append('Skipped ' + ', '.join(f'{n} {kind}' for kind,n in skipped.items()) + '.')
    if len(found) > len(named):
        notes.append(f'{len(found)} files have matches; "files" names the {len(named)} with the most.')
    if len(matches) < total:
        notes.append(f'Showing {len(matches)} of {total} matching lines, the limit. To see more, search one file or folder with glob.')
    if not complete:
        notes.append('The search reached its time limit. These are the matches so far; a narrower glob is faster.')
    if notes:
        result['note'] = ' '.join(notes)
    return result
