"""Apply one bounded version delta under the worker's workspace grant."""
import base64
import hashlib
import os
import stat
from contextlib import suppress

from core.builder.version_paths import checked_file, parts, private_parts, staging_name, stamp
from core.execution.models import ExecutionError, digest
from core.portal_resources import ResourceError, safe_open


def conflict():
    raise ExecutionError('builder_preimage_changed', 409)


def verify(parent, name, before, device):
    try:
        info = os.stat(name, dir_fd=parent, follow_symlinks=False)
    except FileNotFoundError:
        if before:
            conflict()
        return
    if not before or info.st_dev != device:
        conflict()
    if before['kind'] == 'directory':
        if not stat.S_ISDIR(info.st_mode) or before['identity'] != [info.st_dev, info.st_ino]:
            conflict()
    else:
        checked_file(info, device)
        if before.get('repair'):
            # Unlinking our fallback staging name changes only the ctime.
            before['stamp'][3] = info.st_ctime_ns
        if stamp(info) != before['stamp']:
            conflict()
        flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
        with os.fdopen(os.open(name, flags, dir_fd=parent), 'rb') as stream:
            if (stamp(os.fstat(stream.fileno())) != before['stamp'] or
                    hashlib.file_digest(stream, 'sha256').hexdigest() != before['sha256'] or
                    stamp(os.stat(name, dir_fd=parent, follow_symlinks=False)) != before['stamp']):
                conflict()


def write(parent, name, op, device):
    data = base64.b64decode(op['data'], validate=True)
    offset, size = op['offset'], op['size']
    if not 0 <= offset <= offset + len(data) <= size <= (500 if op.get('private') else 64) * 1024 * 1024:
        conflict()
    # Repeat after interruption by matching the staged prefix chunk by chunk.
    # Never follow a substituted link, truncate an unrelated file, or publish
    # intermediate bytes under the real name.
    staging = '.bob-restore-' + digest([op['path'], op['sha256']])
    flags = os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK
    if not offset:
        flags |= os.O_CREAT
    with os.fdopen(os.open(staging, flags, 0o660, dir_fd=parent), 'r+b') as stream:
        fd = stream.fileno()
        info = os.fstat(fd)
        checked_file(info, device)
        if info.st_uid != os.geteuid() or not offset <= info.st_size <= size:
            conflict()
        stream.seek(offset)
        prefix = stream.read(len(data))
        if not data.startswith(prefix):
            conflict()
        if len(prefix) < len(data):
            stream.write(data[len(prefix):])
        if offset + len(data) < size:
            return False
        stream.flush()
        stream.seek(0)
        if hashlib.file_digest(stream, 'sha256').hexdigest() != op['sha256']:
            raise ExecutionError('checkpoint_digest_conflict', 409)
        os.fchmod(fd, 0o770 if op['mode'] & 0o111 else 0o660)
        os.fsync(fd)
        if not os.path.samestat(os.fstat(fd), os.stat(staging, dir_fd=parent, follow_symlinks=False)):
            conflict()
        try:
            verify(parent, name, op['before'], device)
            if op['before']:
                os.replace(staging, name, src_dir_fd=parent, dst_dir_fd=parent)
            else:
                move_new(parent, staging, name)
        except (ExecutionError, OSError):
            # Somebody else's file stays, and ours is of no more use.
            with suppress(OSError):
                os.unlink(staging, dir_fd=parent)
            raise
        return True


def move_new(parent, source, name, *, to=None):
    # renameat2 publishes a complete file without overwriting a concurrent save.
    dest = parent if to is None else to
    import ctypes
    import errno
    rename = getattr(ctypes.CDLL(None, use_errno=True), 'renameat2', None)
    if rename:
        if rename(parent, os.fsencode(source), dest, os.fsencode(name), 1) == 0:
            return
        code = ctypes.get_errno()
        if code not in (errno.ENOSYS, errno.EINVAL, errno.EOPNOTSUPP):
            raise OSError(code, os.strerror(code))
    os.link(source, name, src_dir_fd=parent, dst_dir_fd=dest, follow_symlinks=False)
    os.unlink(source, dir_fd=parent)


def perform(root, op, device):
    action = op['action']
    if action == 'clean':
        folder, _, name = op['path'].rpartition('/')
        if not staging_name(name):
            conflict()
        parents = parts(folder) if folder else ()
    else:
        *parents, name = (private_parts if op.get('private') else parts)(op['path'])
    with safe_open(root, parents, directory=True) as (fd, _, info):
        if info.st_dev != device:
            conflict()
        if action == 'clean':
            try:
                st = os.stat(name, dir_fd=fd, follow_symlinks=False)
                if stat.S_ISREG(st.st_mode) and st.st_dev == device:
                    os.unlink(name, dir_fd=fd)
                    os.fsync(fd)
            except FileNotFoundError:
                pass
            return False
        if action in ('move', 'return'):
            *other, sibling = parts(op['to'] if action == 'move' else op['source'])
            if other != parents:
                conflict()
            source, dest = (name, sibling) if action == 'move' else (sibling, name)
            st = os.stat(source, dir_fd=fd, follow_symlinks=False)
            if (st.st_dev != device or not (stat.S_ISLNK(st.st_mode) or stat.S_ISREG(st.st_mode))
                    or stamp(st) != op['stamp']):
                conflict()
            move_new(fd, source, dest)
        elif action == 'remove':
            verify(fd, name, op['before'], device)
            if op['before']['kind'] == 'directory':
                os.rmdir(name, dir_fd=fd)
            else:
                os.unlink(name, dir_fd=fd)
        elif action == 'mkdir':
            os.mkdir(name, 0o770, dir_fd=fd)
        elif action == 'write':
            if not write(fd, name, op, device):
                return False
        else:
            raise ExecutionError('unsupported_builder_operation')
        os.fsync(fd)
        return True


def apply(root, operations, progress=None):
    done = 0
    skipped, moved = {}, []
    device = root.stat().st_dev
    blocked = set()
    for index, op in enumerate(operations):
        path = op['path']
        if path in blocked or any(path.startswith(p+'/') for p in blocked):
            skipped[index] = 'changed while going back'
            continue
        try:
            if not perform(root, op, device):
                continue
        except ExecutionError as exc:
            if exc.code != 'builder_preimage_changed':
                raise
            blocked.add(path)
            skipped[index] = 'changed while going back'
            continue
        except (ResourceError, OSError):
            blocked.add(path)
            skipped[index] = 'could not be changed safely'
            continue
        if op['action'] == 'move':
            moved.append(index)
        done += 1
        if progress is not None:
            progress['applied'] = done
    return {'applied': done, 'skipped': skipped, 'moved': moved}
