"""builder-command/1. Launched ONLY by the proxy-bound Landlocked profile."""
import json
import os
from pathlib import Path
import sys

from core.portal_resources import ResourceError, relative_parts, safe_open, filesystem_stage
from core.execution.models import ExecutionError
from core.builder.files import EDIT_CAP, read, search, file_parts
from core.builder.textedit import apply_edit

ADAPTER = 'builder-command/1'


def folders(root, parts):
    # Create ancestors through checked dirfds, never recursive path-following.
    for n in range(1, len(parts)):
        with safe_open(root, parts[:n-1], directory=True) as (fd, parent, _):
            with filesystem_stage('mkdir'):
                try:
                    if fd is None:
                        (parent / parts[n-1]).mkdir()
                    else:
                        # RestrictSUIDSGID rejects mkdir's explicit S_ISGID bit
                        # before even reporting EEXIST. The kernel inherits
                        # setgid/default ACLs from the managed parent instead.
                        os.mkdir(parts[n-1], mode=0o770, dir_fd=fd)
                except FileExistsError:
                    pass
        with safe_open(root, parts[:n], directory=True):
            pass


def put(root, path, data, check=None):
    parts = file_parts(path)
    folders(root, parts)
    from core.worker.workspace import write
    # workspace.write checks the parent with no-follow traversal, and replaces
    # the final directory entry atomically rather than following a final link.
    target = root.joinpath(*parts)
    if target.exists() or target.is_symlink():
        with safe_open(root, parts) as (_, _, info):
            if info.st_nlink != 1:
                exc = ExecutionError('shared_file_refused', 403)
                exc.diagnostics = {'stage':'nlink-check','errno':None}
                raise exc
    if os.name == 'nt':
        target.write_bytes(data)  # test host only; never executes commands here
    else:
        import secrets
        with safe_open(root, parts[:-1], directory=True) as (fd, _, _):
            name = 'builder-' + secrets.token_hex(16)
            with filesystem_stage('temp-open'):
                tmp = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o660, dir_fd=fd)
            try:
                with filesystem_stage('temp-write-fsync'):
                    with os.fdopen(tmp, 'wb') as stream:
                        stream.write(data)
                        stream.flush()
                        os.fsync(stream.fileno())
                if check:
                    check()  # Once more: writing the new text took a moment, and somebody may have used it.
                with filesystem_stage('replace'):
                    os.replace(name, parts[-1], src_dir_fd=fd, dst_dir_fd=fd)
            finally:
                try:
                    os.unlink(name, dir_fd=fd)
                except FileNotFoundError:
                    pass


def remove(root, path, *, directory=False):
    parts = file_parts(path)
    with safe_open(root, parts, directory=directory):
        pass
    with safe_open(root, parts[:-1], directory=True) as (fd, parent, _):
        if fd is None:
            (parent / parts[-1]).rmdir() if directory else (parent / parts[-1]).unlink()
        elif directory:
            os.rmdir(parts[-1], dir_fd=fd)
        else:
            os.unlink(parts[-1], dir_fd=fd)


def move(root, path, to, check):
    """Give a file or folder its new name. Never over something that is there."""
    source, target = file_parts(path), file_parts(to)
    folders(root, target)
    if check:
        check()  # Once more, after the folders are there.
    if os.name == 'nt':  # test host only
        root.joinpath(*source).rename(root.joinpath(*target))
        return
    from .builder_restore import move_new
    with safe_open(root, source[:-1], directory=True) as (old, _, _), safe_open(root, target[:-1], directory=True) as (new, _, _):
        with filesystem_stage('move'):
            move_new(old, source[-1], target[-1], to=new)


def told(root, path, before, after):
    """What the answer says about the new text. The file is written; nothing here may turn that into a failure."""
    from core.builder.syntax import facts, look
    return look(lambda: facts(root, path, before, after))


def execute(payload, root):
    root = Path(root).absolute()
    operation, args = payload['operation'], payload['args']
    check = None
    if operation in {'fs_write','fs_edit','fs_delete','fs_move'} and '_preimage' in args:
        from core.builder.files import check_preimage
        check = lambda: check_preimage(root, operation, args['path'], args['_preimage'], args.get('to'))
        check()
    if operation == 'shell_run':
        if os.name != 'posix':
            raise ExecutionError('isolated_linux_worker_required', 503)
        proxy = None
        if payload.get('network'):
            from urllib.parse import urlsplit
            proxy = payload.get('proxy_url','')
            url = urlsplit(proxy)
            if (url.scheme != 'http' or url.hostname != '127.0.0.1' or url.username != 'bob'
                    or not url.password or len(url.password)!=64 or not url.port or url.path):
                raise ExecutionError('invalid_builder_proxy',503)
        from .builder_env import environment
        env, note = environment(dict(os.environ), root, args['command'], proxy)
        parts = relative_parts(args.get('cwd', ''), empty=True)
        with safe_open(root, parts, directory=True) as (fd, path, _):
            os.fchdir(fd) if fd is not None else os.chdir(path)
        if note:
            print(note, end='', file=sys.stderr, flush=True)
        os.execve('/bin/sh', ['/bin/sh', '-c', args['command']], env)
    if operation == 'fs_search':
        return search(root, args['pattern'], args.get('glob', '*'),
            read_scope=args.get('_read_scope'), inspection=bool(args.get('_inspection')))
    if operation in {'fs_write', 'fs_edit'}:
        try:
            data, size = read(root, args['path'], 0, EDIT_CAP)
        except ResourceError as exc:
            if exc.status != 404 or operation == 'fs_edit':
                raise
            data, size = None, 0
        if operation == 'fs_edit':
            if size > len(data):
                raise ExecutionError('edit_too_large', 413)
            before = text = data.decode('utf-8')
            for edit in args.get('edits') or [args]:
                text = apply_edit(text, edit)
        else:
            text = args['content']
            before = data.decode('utf-8', 'replace') if data is not None and size == len(data) else None
        data = text.encode('utf-8')
        if len(data) > (EDIT_CAP if operation == 'fs_edit' else 256 * 1024):
            raise ExecutionError('write_too_large', 413)
        put(root, args['path'], data, check)
        return {'path': args['path'], 'bytes': len(data), **told(root, args['path'], before, text)}
    if operation == 'fs_move':
        move(root, args['path'], args['to'], check)
        return {'path': args['path'], 'to': args['to'], 'moved': True}
    if operation == 'fs_delete':
        remove(root, args['path'])
        return {'path': args['path'], 'deleted': True}
    if operation == 'checkpoint_restore':
        if 'operations' in args:
            from .builder_restore import apply
            progress = {'applied':0}
            try:
                return apply(root, args['operations'], progress)
            except Exception as exc:
                exc.progress = progress
                raise
        from core.builder.files import checkpoint_snapshot
        frozen = args['snapshot']
        # Validate the entire immutable payload before removing anything.
        verified = {}
        for item in frozen['manifest']:
            relative_parts(item['path'])
            if item['kind'] != 'file':
                continue
            from core.builder.version_paths import legacy_blob
            verified[item['sha256']] = legacy_blob(frozen, item['sha256'])
        current = checkpoint_snapshot(root)
        keep = {r['path']: r for r in frozen['manifest']}
        for item in reversed(current['manifest']):
            target = keep.get(item['path'])
            if not target or target['kind'] != item['kind']:
                remove(root, item['path'], directory=item['kind'] == 'directory')
        for item in frozen['manifest']:
            if item['kind'] == 'file':
                put(root, item['path'], verified[item['sha256']])
                if os.name == 'posix':
                    with safe_open(root, relative_parts(item['path'])) as (fd, _, _):
                        os.fchmod(fd, 0o770 if item['mode'] & 0o111 else 0o660)
            else:
                # put creates parents; preserve empty directories as well.
                parts = relative_parts(item['path'])
                with safe_open(root, parts[:-1], directory=True) as (fd, parent, _):
                    try:
                        os.mkdir(parts[-1], mode=0o770, dir_fd=fd) if fd is not None else (parent / parts[-1]).mkdir()
                    except FileExistsError:
                        pass
        return {'restored': True, 'digest': frozen['digest']}
    raise ExecutionError('unsupported_builder_operation')


def main():
    payload = json.load(sys.stdin)
    if os.name == 'posix':
        # The order is read. A command that finds a file as its input searches that and not the project (rg).
        os.dup2(os.open('/dev/null', os.O_RDONLY), 0)
    try:
        result = execute(payload, Path.cwd())
        identity = {'stage':'finished','errno':None}
        if hasattr(os,'getuid'):
            identity.update(uid=os.getuid(),gid=os.getgid(),groups=os.getgroups())
        print(json.dumps({'adapter': ADAPTER, 'result': result,'diagnostics':identity}))
    except Exception as exc:
        diagnostic = dict(getattr(exc, 'diagnostics', None) or {'stage': 'execute', 'errno': None})
        if hasattr(os, 'getuid'):
            diagnostic.update(uid=os.getuid(), gid=os.getgid(), groups=os.getgroups())
        print(json.dumps({'adapter': ADAPTER, 'error': getattr(exc, 'code', 'io_error'),
                          'result': getattr(exc, 'progress', {}),
                          'diagnostics': diagnostic}))
        raise SystemExit(1)


if __name__ == '__main__':
    main()
