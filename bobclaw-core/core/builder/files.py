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
from itertools import islice
from pathlib import Path

from core.portal_resources import ResourceError, relative_parts, safe_open
from core.execution.models import ExecutionError, integer
from .version_paths import parts as literal_parts

PREVIEW_CAP = 5 * 1024 * 1024
READ_CAP = 256 * 1024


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


def check_preimage(root, operation, path, expected):
    try:
        if operation == 'fs_delete' and isinstance(expected, dict):
            actual, _ = deletion(root, path)
        else:  # Including older pending deletes.
            data, size = read(root, path)
            if size > len(data):
                raise ExecutionError('builder_preimage_changed', 409)
            actual = hashlib.sha256(data).hexdigest()
    except ResourceError as exc:
        if exc.status != 404:
            raise
        actual = None
    if actual != expected:
        raise ExecutionError('builder_preimage_changed', 409)


def search(root, pattern, glob='*', *, read_scope=None, inspection=False):
    from collections import Counter
    from core.execution.workspaces import leave_out_kind
    from core.portal_resources import scope_allows
    if len(pattern) > 512 or len(glob) > 512:
        raise ExecutionError('search_too_large', 413)
    regex = re.compile(pattern)
    matches, visited, used = [], 0, 0
    skipped = Counter()
    root = Path(root)
    device = root.stat().st_dev

    def visit(parts):
        nonlocal visited, used
        with safe_open(root, parts, directory=True) as (fd, target, _):
            names = sorted(os.listdir(fd if fd is not None else target))
            if parts and ('CACHEDIR.TAG' in names or 'pyvenv.cfg' in names):
                skipped['tool folders'] += 1
                return True
            for name in names:
                child = '/'.join((*parts, name))
                try:
                    info = os.stat(name, dir_fd=fd, follow_symlinks=False) if fd is not None else (target/name).lstat()
                    folder = stat.S_ISDIR(info.st_mode)
                    if not folder and not fnmatch.fnmatchcase(child, glob):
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
                    if info.st_size > READ_CAP:
                        skipped['large files'] += 1
                        continue
                    if visited >= 2048:
                        return False
                    visited += 1
                    data, size = read(root, child)
                    if size > len(data):
                        skipped['large files'] += 1
                        continue
                except (ResourceError, ExecutionError, OSError, UnicodeError):
                    skipped['unreadable or private entries'] += 1
                    continue
                if b'\0' in data[:8192]:  # As git and grep tell. Older encodings and coloured logs stay readable.
                    skipped['files that are not text'] += 1
                    continue
                text = data.decode('utf-8', 'replace')
                for number, line in enumerate(text.splitlines(), 1):
                    if regex.search(line):
                        match = {'path': child, 'line': number, 'text': line[:500]}
                        used += len(json.dumps(match))
                        if used > 120000:
                            return False
                        matches.append(match)
                        if len(matches) >= 100:
                            return False
        return True

    complete = visit(())
    result = {'matches': matches, 'truncated': not complete}
    notes = ['Skipped ' + ', '.join(f'{n} {kind}' for kind,n in skipped.items()) + '.'] if skipped else []
    if not complete:
        notes.append('The search reached its limit. These are the matches so far.')
    if notes:
        result['note'] = ' '.join(notes)
    return result
