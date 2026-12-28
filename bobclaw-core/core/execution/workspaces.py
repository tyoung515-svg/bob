"""No-follow project traversal shared by snapshots and controller Git imports."""
import hashlib
import os
from pathlib import Path
import stat
import time

from core.portal_resources import safe_open, relative_parts, ResourceError, scope_allows
from .models import ExecutionError, digest, canonical

MAX_FILES = 2048
MAX_BYTES = 32 * 1024 * 1024
MAX_FILE = 4 * 1024 * 1024
MAX_MANIFEST = 256 * 1024

# The single leave-out policy. Folder names are compared without case; never
# consult project-controlled ignore files or open an excluded entry.
DEPENDENCY_DIRS = frozenset({'.git', '.hg', '.svn', 'node_modules', '__pycache__',
    '.venv', '.tox', '.nox', '.mypy_cache', '.pytest_cache', '.ruff_cache', '.cache',
    '.gradle', '.next', '.nuxt', '.turbo', '.parcel-cache', '.terraform', '.idea', '.vs'})
DEPENDENCY_FILES = frozenset({'.ds_store', 'thumbs.db', '.bob-checked-edit.json'})
CREDENTIAL_NAMES = frozenset({'credentials', 'secrets', 'lane.env', 'providers.env',
    'gateway.db', 'project-folders.json', '.env', '.netrc', '.npmrc', '.pypirc'})
CREDENTIAL_DIRS = frozenset({'.ssh', '.aws', '.gnupg', '.docker', '.kube'})
ENV_EXAMPLES = frozenset({'.env.example', '.env.sample', '.env.template'})
STRICT_EXCLUDED = frozenset({'.git', 'node_modules', '__pycache__', '.bob-checked-edit.json'})
EXCLUDED = DEPENDENCY_DIRS | DEPENDENCY_FILES
LEFT_OUT_KINDS = ('dependency', 'credential', 'link', 'not_permitted', 'too_large')


def left_out_receipt():
    return {kind: {'count': 0, 'paths': []} for kind in LEFT_OUT_KINDS}


def leave_out_kind(name, info, device):
    """Classify metadata before opening anything (including excluded links)."""
    if (stat.S_ISLNK(info.st_mode) or getattr(info, 'st_file_attributes', 0) & 0x400
            or info.st_dev != device or not (stat.S_ISREG(info.st_mode) or stat.S_ISDIR(info.st_mode))
            or stat.S_ISREG(info.st_mode) and info.st_nlink != 1):
        return 'link'
    lower = name.casefold()
    if (lower in {'.git', '.hg', '.svn'} or stat.S_ISDIR(info.st_mode) and lower in DEPENDENCY_DIRS
            or lower in DEPENDENCY_FILES or lower.startswith('.bob-workflow-apply-')):
        return 'dependency'
    if (lower in CREDENTIAL_NAMES or stat.S_ISDIR(info.st_mode) and lower in CREDENTIAL_DIRS
            or lower.endswith(('.pem', '.key', '.env', '.p12', '.pfx'))
            or lower.startswith('.env.') and lower not in ENV_EXAMPLES):
        return 'credential'
    return None


class ProjectWalk:
    """Single-use stream: a consumer must release each file before advancing.

    Receipts contain metadata only. Omission snapshots opt in to this walk;
    imports consume it directly, without a project-sized blob map. Default
    snapshots retain the separate strict contract for checked jobs and undo.
    """
    def __init__(self, root, *, scope=None, max_files=MAX_FILES, max_bytes=MAX_BYTES,
                 max_file=MAX_FILE, max_manifest=MAX_MANIFEST, timeout=15,
                 git_import=False, path_filter=None, permission_root=None, inherited_omissions=None,
                 omit_large=False):
        self.root = Path(root).absolute()
        self.scope, self.max_files, self.max_bytes = scope, max_files, max_bytes
        self.permission_root = Path(permission_root) if permission_root is not None else self.root
        self.max_file, self.max_manifest = max_file, max_manifest
        self.deadline = time.monotonic() + timeout if timeout is not None else float('inf')
        self.omit_large = omit_large
        self.git_import, self.path_filter = git_import, path_filter
        self.left_out = left_out_receipt()
        self.omitted = {}
        self.inherited_omissions = inherited_omissions or {}
        self.bytes, self.count, self.manifest_bytes = 0, 0, 2

    def omit(self, kind, parts):
        from .limits import value
        self.omitted['/'.join(parts)] = kind
        receipt = self.left_out[kind]
        receipt['count'] += 1
        if len(receipt['paths']) < value('workflow.changed_paths'):
            receipt['paths'].append('/'.join(parts))

    def account(self, item):
        if not self.git_import or item['kind'] == 'file': self.count += 1
        self.manifest_bytes += len(canonical(item).encode()) + 1
        if self.count > self.max_files:
            raise ExecutionError('import_files_limit' if self.git_import else 'snapshot_too_large', 413,
                f'The workspace import exceeds the file-count limit of {self.max_files} files.')
        if self.max_manifest is not None and self.manifest_bytes > self.max_manifest:
            raise ExecutionError('snapshot_manifest_too_large', 413)

    def __iter__(self):
        try:
            with safe_open(self.root, (), directory=True) as (_, _, info):
                device = info.st_dev
            yield from self.visit((), device)
        except ResourceError as exc:
            raise ExecutionError(exc.code, exc.status) from None

    def visit(self, parts, device):
        with safe_open(self.root, parts, directory=True) as (dfd, path, before):
            if before.st_dev != device:
                raise ExecutionError('snapshot_mount_drift', 409)
            names = sorted(os.listdir(dfd if dfd is not None else path))
            for name in names:
                if time.monotonic() > self.deadline:
                    raise ExecutionError('snapshot_timeout', 409)
                child = (*parts, name)
                try:
                    info = os.stat(name, dir_fd=dfd, follow_symlinks=False) if dfd is not None else (path / name).lstat()
                    kind = self.inherited_omissions.get('/'.join(child)) or leave_out_kind(name, info, device)
                    if kind:
                        self.omit(kind, child); continue
                    try:
                        relative_parts('/'.join(child), include_reserved=True)
                    except ResourceError:
                        self.omit('not_permitted', child); continue
                    if self.path_filter is not None and not self.path_filter(child):
                        self.omit('not_permitted', child); continue
                    if self.scope is not None and not scope_allows(self.scope, self.permission_root.joinpath(*child)):
                        self.omit('not_permitted', child); continue
                    if stat.S_ISDIR(info.st_mode):
                        # Metadata only: an environment marker is never read.
                        with safe_open(self.root, child, directory=True) as (cfd, cpath, _):
                            try:
                                marker = os.stat('pyvenv.cfg', dir_fd=cfd, follow_symlinks=False) if cfd is not None else (cpath/'pyvenv.cfg').lstat()
                            except FileNotFoundError:
                                marker = None
                            if marker is not None and stat.S_ISREG(marker.st_mode):
                                self.omit('dependency', child); continue
                        item = dict(path='/'.join(child), kind='directory', mode=0o755)
                        self.account(item)
                        yield item, None
                        yield from self.visit(child, device)
                        continue
                    if info.st_size > self.max_file:
                        if not (self.git_import or self.omit_large):
                            from core.builder.display import file_size
                            raise ExecutionError('snapshot_too_large', 413,
                                f"{'/'.join(child)} ({file_size(info.st_size)}) is too large for this workflow.")
                        self.omit('too_large', child); continue
                    with safe_open(self.root, child) as (fd, _, opened):
                        if opened.st_nlink != 1 or opened.st_dev != device:
                            raise ExecutionError('snapshot_changed', 409)
                        with os.fdopen(os.dup(fd), 'rb') as stream:
                            data = stream.read(min(opened.st_size, self.max_file) + 1)
                        after = os.fstat(fd)
                        fields = ('st_ino', 'st_dev', 'st_size', 'st_mtime_ns', 'st_nlink') + (() if os.name == 'nt' else ('st_ctime_ns',))
                        if (len(data) != opened.st_size or len(data) > self.max_file
                                or any(getattr(opened, k) != getattr(after, k) or getattr(info, k) != getattr(after, k) for k in fields)):
                            raise ExecutionError('snapshot_changed', 409)
                    self.bytes += len(data)
                    if self.bytes > self.max_bytes:
                        raise ExecutionError('import_bytes_limit' if self.git_import else 'snapshot_too_large', 413,
                            f'The workspace import exceeds the total-byte limit of {self.max_bytes} bytes.')
                    item = dict(path='/'.join(child), kind='file', sha256=hashlib.sha256(data).hexdigest(),
                                size=len(data), mode=0o755 if info.st_mode & 0o111 else 0o644)
                    self.account(item)
                    yield item, data
                    del data
                except PermissionError:
                    self.omit('not_permitted', child)
                except FileNotFoundError:
                    raise ExecutionError('snapshot_changed', 409) from None
                except ResourceError as exc:
                    if exc.code == 'permission_denied':
                        self.omit('not_permitted', child)
                    else:
                        raise ExecutionError('snapshot_changed', 409) from None
            current = os.fstat(dfd) if dfd is not None else path.stat()
            if (before.st_ino, before.st_dev, before.st_mtime_ns, before.st_ctime_ns) != (current.st_ino, current.st_dev, current.st_mtime_ns, current.st_ctime_ns):
                raise ExecutionError('snapshot_changed', 409)


def _strict_snapshot(root, *, scope=None, max_files=MAX_FILES, max_bytes=MAX_BYTES, path_filter=None,
             max_file=MAX_FILE, max_manifest=MAX_MANIFEST, timeout=15, git_import=False):
    root = Path(root).absolute()
    manifest, blobs, total = [], {}, 0
    manifest_bytes = 2
    def add(item):
        nonlocal manifest_bytes
        manifest_bytes += len(canonical(item).encode()) + 1
        if max_manifest is not None and manifest_bytes > max_manifest:
            raise ExecutionError('snapshot_manifest_too_large',413)
        manifest.append(item)
    deadline = time.monotonic() + timeout if timeout is not None else float('inf')
    def visit(parts, device):
        nonlocal total
        with safe_open(root, parts, directory=True) as (dfd, path, before):
            if before.st_dev != device:
                raise ExecutionError('snapshot_mount_drift', 409)
            names = sorted(os.listdir(dfd if dfd is not None else path))
            if not git_import and len(names) + len(manifest) > max_files:
                raise ExecutionError('snapshot_too_large', 413)
            for name in names:
                if time.monotonic() > deadline:
                    raise ExecutionError('snapshot_timeout', 409)
                # Even excluded entries cannot be links or device/mount escapes.
                info = os.stat(name, dir_fd=dfd, follow_symlinks=False) if dfd is not None else (path / name).lstat()
                if (stat.S_ISLNK(info.st_mode) or getattr(info, 'st_file_attributes', 0) & 0x400
                        or info.st_dev != device):
                    raise ExecutionError('snapshot_link_or_mount', 409)
                if name in STRICT_EXCLUDED:
                    continue
                child = (*parts, name)
                if path_filter is not None and not path_filter(child):
                    continue
                # These two inert data files are explicitly required by the Git
                # import contract. All other credential/control checks stand.
                relative_parts('/'.join((*parts, 'git-data')) if git_import and name in {'.gitattributes','.gitignore'} else '/'.join(child))
                if scope is not None and not scope_allows(scope, root.joinpath(*child)):
                    raise ExecutionError('scope_denied', 403)
                if stat.S_ISDIR(info.st_mode):
                    add({'path': '/'.join(child), 'kind': 'directory', 'mode': 0o755})
                    visit(child, device)
                elif stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and (git_import or info.st_size <= max_file):
                    if info.st_size > max_file:
                        raise ExecutionError('import_file_limit',413,f'The workspace import exceeds the one-file limit of {max_file} bytes.')
                    with safe_open(root, child) as (fd, _, opened):
                        if opened.st_nlink != 1 or opened.st_dev != device:
                            raise ExecutionError('snapshot_shared_file', 409)
                        with os.fdopen(os.dup(fd), 'rb') as stream:
                            data = stream.read(min(opened.st_size, max_file) + 1)
                        after = os.fstat(fd)
                        fields = ('st_ino','st_dev','st_size','st_mtime_ns','st_nlink') + (() if os.name == 'nt' else ('st_ctime_ns',))
                        if (len(data) != opened.st_size or len(data) > max_file
                                or any(getattr(opened, k) != getattr(after, k) or getattr(info, k) != getattr(after, k) for k in fields)):
                            raise ExecutionError('snapshot_changed', 409)
                    total += len(data)
                    if total > max_bytes:
                        raise ExecutionError('import_bytes_limit' if git_import else 'snapshot_too_large', 413,
                            f'The workspace import exceeds the total-byte limit of {max_bytes} bytes.' if git_import else None)
                    sha = hashlib.sha256(data).hexdigest()
                    blobs[sha] = data
                    add({'path': '/'.join(child), 'kind': 'file', 'sha256': sha,
                                     'size': len(data), 'mode': 0o755 if info.st_mode & 0o111 else 0o644})
                else:
                    raise ExecutionError('snapshot_special_or_shared_file', 409)
                if len(manifest) > max_files:
                    raise ExecutionError('import_files_limit' if git_import else 'snapshot_too_large', 413,
                        f'The workspace import exceeds the file-count limit of {max_files} files.' if git_import else None)
            current = os.fstat(dfd) if dfd is not None else path.stat()
            if (before.st_ino, before.st_dev, before.st_mtime_ns, before.st_ctime_ns) != (current.st_ino, current.st_dev, current.st_mtime_ns, current.st_ctime_ns):
                raise ExecutionError('snapshot_changed', 409)
    try:
        with safe_open(root, (), directory=True) as (_, _, info):
            device = info.st_dev
        visit((), device)
    except ResourceError as exc:
        raise ExecutionError(exc.code, exc.status) from None
    return {'digest': digest(manifest), 'manifest': manifest, 'blobs': blobs,
            'bytes': total, 'excluded': sorted(STRICT_EXCLUDED)}


def snapshot(root, *, leave_out=False, **options):
    """Strict unless the caller explicitly requests the history omission policy."""
    if not leave_out:
        return _strict_snapshot(root, **options)
    walk = ProjectWalk(root, **options)
    manifest, blobs = [], {}
    for item, data in walk:
        manifest.append(item)
        if data is not None:
            blobs[item['sha256']] = data
    return dict(digest=digest(manifest), manifest=manifest, blobs=blobs,
                bytes=walk.bytes, excluded=sorted(EXCLUDED), left_out=walk.left_out)


def workflow_snapshot(root, scope, checks):
    # Checked runs materialize these exact bytes for the worker. Other stages
    # already use the omission walk and report what the reviewer cannot see.
    return snapshot(root, leave_out=True, scope=scope, max_file=16 * 1024**2, omit_large=not checks)


def materialize(parent, identifier, frozen, *, worker_gid=None):
    """Parent is service-owned, worker searchable but never worker writable.

    A crash can leave an unreferenced copy; IDs are never reused or auto-replayed.
    """
    import re
    if not re.fullmatch('[0-9a-f]{32}', identifier):
        raise ExecutionError('invalid_workspace')
    parent = Path(parent)
    target = parent / identifier
    with safe_open(parent, (), directory=True) as (_, _, info):
        if os.name != 'nt' and (info.st_uid != os.geteuid() or info.st_mode & 0o022):
            raise ExecutionError('workspace_parent_unprotected', 503)
    target.mkdir(mode=0o770)
    if os.name != 'nt' and worker_gid is not None:
        os.chown(target, -1, worker_gid)
        os.chmod(target, 0o2770)
    for item in frozen['manifest']:
        parts = relative_parts(item['path'], include_reserved=True)
        path = target.joinpath(*parts)
        if item['kind'] == 'directory':
            path.mkdir(mode=0o770)
        else:
            data = frozen['blobs'][item['sha256']]
            if hashlib.sha256(data).hexdigest() != item['sha256']:
                raise ExecutionError('snapshot_digest_conflict', 409)
            with path.open('xb') as stream:
                stream.write(data)
            if os.name != 'nt':
                os.chmod(path, 0o770 if item['mode'] & 0o111 else 0o660)
        if os.name != 'nt' and worker_gid is not None:
            os.chown(path, -1, worker_gid)
            if item['kind'] == 'directory':
                os.chmod(path, 0o2770)
    return target


def proposal(base, output, identity):
    """Digest binds the complete payload; display truncation is separate."""
    import difflib
    old = {r['path']: r for r in base['manifest'] if r['kind'] == 'file'}
    new = {r['path']: r for r in output['manifest'] if r['kind'] == 'file'}
    files, diff = [], []
    for path in sorted(old.keys() | new.keys()):
        before, after = old.get(path), new.get(path)
        if before == after:
            continue
        operation = 'create' if before is None else 'delete' if after is None else 'replace'
        files.append({'path': path, 'operation': operation, 'pre_sha256': before['sha256'] if before else None,
                      'post_sha256': after['sha256'] if after else None, 'bytes': after['size'] if after else 0,
                      'created': before is None, 'mode': after['mode'] if after else None})
        a = base['blobs'][before['sha256']] if before else b''
        b = output['blobs'][after['sha256']] if after else b''
        diff.extend(difflib.unified_diff(a.decode('utf-8','replace').splitlines(True),
                                       b.decode('utf-8','replace').splitlines(True),
                                       fromfile='a/' + path, tofile='b/' + path))
    payload = {'schema_version': 2, **identity, 'base_digest': base['digest'],
               'output_digest': output['digest'], 'files': files, 'output_manifest': output['manifest'],
               'required_checks': [], 'checks_revision': 'proposal-only/1'}
    rendered = ''.join(diff).encode('utf-8')
    return {**payload, 'digest': digest(payload), 'diff': rendered[:65536].decode('utf-8','replace'),
            'diff_truncated': len(rendered) > 65536, 'check_runs': [], 'checks_passed': False}
