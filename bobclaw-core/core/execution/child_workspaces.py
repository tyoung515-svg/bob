"""Controller-owned Git history. Workers see working files, never Git metadata.

Only git() starts Git. Import/checkout use plumbing and raw bytes rather than
Git's worktree discovery, add, checkout, filters or content-selected commands.
An OS lock on the history folder serializes mutations, including takeovers;
the database run fence separately rejects stale writes. Disk receipts survive
DB rollback.
"""
import hashlib
from contextlib import closing, contextmanager
import errno
from functools import wraps
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import tempfile
import threading
import time
import uuid
import weakref

from core.portal_resources import safe_open, ResourceError
from .models import ExecutionError, canonical, digest
from .limits import value
from .workspaces import snapshot, ProjectWalk, EXCLUDED, left_out_receipt, leave_out_kind


_history_locks = weakref.WeakValueDictionary()
_history_locks_guard = threading.Lock()
_held_history_locks = threading.local()


def serialized(method):
    @wraps(method)
    def guarded(self, *args, **kwargs):
        with self.exclusive():
            return method(self, *args, **kwargs)
    return guarded


def imported(root, *, scope=None, limits=None, streaming=True, permission_root=None, inherited_omissions=None):
    """Return a single-use walk; explicit collection is a compatibility opt-in."""
    limits = limits or {k:value('workflow.import_'+k) for k in ('files','bytes','file_bytes')}
    return (ProjectWalk if streaming else snapshot)(root, scope=scope, max_files=limits['files'], max_bytes=limits['bytes'],
                    max_file=limits['file_bytes'], max_manifest=None, timeout=None, git_import=True, **({} if streaming else {'leave_out': True}), permission_root=permission_root, inherited_omissions=inherited_omissions)


def atomic_json(path, body):
    temporary = path.with_name(path.name+'.new')
    with temporary.open('w', encoding='utf8', newline='\n') as stream:
        stream.write(canonical(body)); stream.flush(); os.fsync(stream.fileno())
    os.replace(temporary, path)
    if os.name != 'nt':
        fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try: os.fsync(fd)
        finally: os.close(fd)


class History:
    def __init__(self, directory, *, worker_gid=None):
        self.directory = Path(directory).absolute()
        self.repo = self.directory/'repo.git'
        self.worker_gid = worker_gid

    @contextmanager
    def exclusive(self, *, timeout=None):
        """Reentrant within a thread, exclusive across instances and processes.

        Never unlink the lock file: a waiter must always lock the same inode.
        Only idempotent folder/lock-file bootstrap precedes acquisition. OS
        locks are released on descriptor close or process death, with no TTL
        that could expire while an old controller is still writing.
        """
        key = (os.getpid(), os.path.normcase(str(self.directory.resolve())))
        deadline = time.monotonic() + (value('workflow.history_lock_seconds') if timeout is None else timeout)
        with _history_locks_guard:
            local = _history_locks.get(key)
            if local is None:
                local = threading.RLock()
                _history_locks[key] = local
        if not local.acquire(timeout=max(0, deadline - time.monotonic())):
            raise ExecutionError('history_busy', 409)
        try:
            held = getattr(_held_history_locks, 'keys', set())
            if key in held:
                yield
                return
            self.directory.mkdir(mode=0o777 if os.name == 'nt' else 0o700, parents=True, exist_ok=True)
            with (self.directory/'.history.lock').open('a+b') as lock:
                if os.name == 'nt':
                    import msvcrt
                    def acquire():
                        lock.seek(0)
                        msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
                    def release():
                        lock.seek(0)
                        msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl
                    def acquire(): fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    def release(): fcntl.flock(lock.fileno(), fcntl.LOCK_UN)
                while True:
                    try:
                        acquire()
                        break
                    except OSError as exc:
                        if exc.errno not in (errno.EACCES, errno.EAGAIN, errno.EDEADLK): raise
                        remaining = deadline - time.monotonic()
                        if remaining <= 0: raise ExecutionError('history_busy', 409) from None
                        time.sleep(min(0.05, remaining))
                _held_history_locks.keys = held | {key}
                try: yield
                finally:
                    _held_history_locks.keys = held
                    release()
        finally:
            local.release()

    @classmethod
    def configured(cls, record):
        return cls.protected('workflow-history', digest([record['initiator']['lane'],
                                                         record['initiator']['owner'], record['run']['id']]))

    @classmethod
    def protected(cls, folder, key):
        from core.worker.client import configuration
        cfg = configuration()
        # A sibling of run-workspaces, outside projects and every worker grant.
        parent = Path(cfg['run_workspace_root']).parent/folder
        forbidden = [Path(p).resolve() for p in cfg['workspaces'].values()]
        forbidden += [Path(cfg['run_workspace_root']).resolve()]
        forbidden += [Path(cfg[k]).resolve() for k in ('worker_home','codex_home','claude_home') if cfg.get(k)]
        forbidden += [Path(p).resolve() for paths in cfg.get('readonly_inputs',{}).values() for p in paths]
        from core.worker.landlock import RUNTIME_READ
        forbidden += [Path(p).resolve() for p in RUNTIME_READ if Path(p).is_dir()]
        target = parent/key
        if target.is_symlink() or any(target.resolve().is_relative_to(p) for p in forbidden):
            raise ExecutionError('history_location_unprotected',503)
        parent.mkdir(mode=0o777 if os.name=='nt' else 0o700, exist_ok=True)
        with safe_open(parent, (), directory=True) as (_, _, info):
            if os.name != 'nt' and (info.st_uid != os.geteuid() or info.st_mode & 0o077):
                raise ExecutionError('history_location_unprotected',503)
        return cls(target, worker_gid=cfg.get('worker_gid'))

    def git(self, *args, data=None, accept=(0,), stdin=None, stdout=None, timeout=None, cancel=None, process_group=False):
        """One process site; fixed executable, empty inherited configuration.

        No argument originates in model text. Filenames travel only in binary
        stdin records or after --. A bare --git-dir prevents repository discovery.
        """
        env = {'PATH':os.defpath, 'HOME':str(self.directory/'empty'),
               'XDG_CONFIG_HOME':str(self.directory/'empty'), 'LC_ALL':'C',
               'GIT_CONFIG_NOSYSTEM':'1','GIT_CONFIG_SYSTEM':os.devnull,
               'GIT_CONFIG_GLOBAL':os.devnull,'GIT_ATTR_NOSYSTEM':'1',
               'GIT_TERMINAL_PROMPT':'0','GIT_ALLOW_PROTOCOL':'',
               'GIT_AUTHOR_NAME':'Workflow controller','GIT_AUTHOR_EMAIL':'workflow@localhost',
               'GIT_COMMITTER_NAME':'Workflow controller','GIT_COMMITTER_EMAIL':'workflow@localhost'}
        # Windows Git's DLL/runtime loader needs these two OS paths, no user env.
        if os.name == 'nt':
            for key in ('SystemRoot','WINDIR'):
                if key in os.environ: env[key]=os.environ[key]
        command = [('/usr/bin/git' if os.name!='nt' else shutil.which('git') or 'git'),'--no-pager','--no-replace-objects',
                   '--git-dir='+str(self.repo), '--literal-pathspecs',
                   '-c','core.hooksPath='+str(self.directory/'empty'),
                   '-c','core.attributesFile='+os.devnull,'-c','core.autocrlf=false',
                   '-c','core.eol=lf','-c','core.safecrlf=false','-c','core.quotePath=false',
                   '-c','core.fsmonitor=false','-c','core.untrackedCache=false',
                   '-c','core.longpaths=true',
                   '-c','credential.helper=','-c','protocol.allow=never',
                   '-c','merge.renames=false',*args]
        options = dict(stdin=stdin, stdout=stdout if stdout is not None else subprocess.PIPE,
                       stderr=subprocess.PIPE, cwd=self.directory, env=env, shell=False)
        timeout = timeout if timeout is not None else value('workflow.git_seconds')
        if cancel is None and not process_group:
            result = subprocess.run(command, input=data, timeout=timeout, **options)
        else:
            # A cancelled import must be reaped before releasing the store lock.
            deadline = time.monotonic() + timeout
            isolated = os.name == 'posix'
            with subprocess.Popen(command, start_new_session=isolated, **options) as process:
                try:
                    while True:
                        if cancel is not None and cancel.is_set():
                            raise ExecutionError('task_stopped', 409)
                        try:
                            out, err = process.communicate(timeout=.2)
                            break
                        except subprocess.TimeoutExpired:
                            if time.monotonic() >= deadline:
                                raise
                except BaseException:
                    if isolated:
                        import signal
                        try:
                            os.killpg(process.pid,signal.SIGKILL)
                        except ProcessLookupError:
                            pass
                    else:
                        process.kill()
                    process.wait()
                    raise
                result = subprocess.CompletedProcess(command, process.returncode, out, err)
        if result.returncode not in accept:
            if b'No space left on device' in result.stderr:
                raise OSError(errno.ENOSPC, 'No space left on device')
            import logging
            logging.getLogger(__name__).error('Controller Git %s failed (%s)',args[0],result.returncode)
            raise ExecutionError('history_git_failed',503, 'The controller could not record the run history.')
        return result

    def journal(self):
        state = json.loads((self.directory/'state.json').read_text(encoding='utf8'))
        intent = state.get('apply_intent')
        if intent and intent.get('state') == 'intent' and intent.get('progress_file'):
            progress = self.directory/intent['progress_file']
            # A read-only observer may have loaded the old intent just before
            # the locked applier saved its final receipt and removed progress.
            try: body = progress.read_bytes()
            except FileNotFoundError: body = b''
            done = set(intent['done'])
            for line in body.splitlines(keepends=True):
                if not line.endswith(b'\n'): break
                index = int(line)
                done.add(intent['changes'][index]['path'])
            intent['done'] = sorted(done)
        return state

    @serialized
    def save(self, state): atomic_json(self.directory/'state.json', state)

    @serialized
    def create(self, root, *, scope=None):
        if (self.directory/'state.json').exists(): return self.journal()
        frozen = imported(root, scope=scope, streaming=True)
        self.initialize_repo()
        base = self.commit(frozen, [], 'Imported workspace base')
        self.git('update-ref','refs/heads/joined',base)
        self.git('update-ref','refs/heads/base',base)
        state = dict(base_commit=base, joined_commit=base, applied_commit=None,
                     applied_workspace_digest=None, units={}, children={}, joins=[], applies=[],
                     left_out=frozen.left_out, omitted_paths=frozen.omitted)
        self.save(state)
        return state

    def initialize_repo(self):
        self.directory.mkdir(mode=0o777 if os.name=='nt' else 0o700, parents=True, exist_ok=True)
        (self.directory/'empty').mkdir(mode=0o777 if os.name=='nt' else 0o700, exist_ok=True)
        self.git('init','--bare','--object-format=sha256','--template='+str(self.directory/'empty'))
        # Highest-precedence attributes override *all* imported attributes,
        # including merge=union, filters, EOL conversion and keyword expansion.
        (self.repo/'info').mkdir(exist_ok=True)
        (self.repo/'info'/'attributes').write_text('* -text -ident -filter -working-tree-encoding merge\n',encoding='ascii')

    @staticmethod
    def valid_commit(commit):
        if not isinstance(commit, str) or not re.fullmatch('[0-9a-f]{64}', commit):
            raise ExecutionError('invalid_history_commit', 409)
        return commit

    def entries(self, commit, folder=None):
        """Metadata only. A folder request lists that folder, never the tree."""
        self.valid_commit(commit)
        if folder:
            from core.portal_resources import relative_parts
            relative_parts(folder, include_reserved=True)
        args = ('ls-tree', '-rz', '--full-tree', commit) if folder is None else ('ls-tree', '-z', commit + (':' + folder if folder else ''))
        result = self.git(*args, accept=(0, 128))
        if result.returncode:
            # ls-tree uses 128 both for absent/non-tree paths and real faults.
            # Inspect the path from its parent tree, without parsing stderr.
            # cat-file commit:path reports "missing" for dangling tree objects
            # too, which would hide repository corruption behind a 404.
            if folder:
                check = self.git('ls-tree', '-z', '--full-tree', commit, '--', folder)
                objects = [row.split(b'\t', 1)[0].split() for row in check.stdout.split(b'\0') if row]
                if not objects or len(objects) == 1 and len(objects[0]) == 3 and objects[0][1] != b'tree':
                    raise ExecutionError('not_found', 404)
            import logging
            logging.getLogger(__name__).error('Controller Git ls-tree failed (%s)', result.returncode)
            raise ExecutionError('history_git_failed', 503, 'The controller could not record the run history.')
        rows = []
        for row in result.stdout.split(b'\0'):
            if not row: continue
            meta, name = row.split(b'\t', 1)
            mode, kind, oid = meta.split()
            if kind not in (b'blob', b'tree') or mode not in (b'100644', b'100755', b'040000'):
                raise ExecutionError('history_special_file', 409)
            rows.append(dict(path=name.decode('utf8'), oid=oid.decode('ascii'),
                             kind=kind.decode('ascii'), mode=0o755 if mode in (b'100755', b'040000') else 0o644))
        return rows

    def blobs(self, objects):
        """One batch process, disk-backed output, one blob resident at a time.

        Spools are private anonymous temporary files. No pipe deadlock, retained
        project bytes or project-controlled filters/configuration are involved.
        """
        with tempfile.TemporaryFile(dir=self.directory) as requests, tempfile.TemporaryFile(dir=self.directory) as output:
            for oid in objects:
                self.valid_commit(oid)
                requests.write(oid.encode('ascii') + b'\n')
            requests.seek(0)
            self.git('cat-file', '--batch', stdin=requests, stdout=output)
            output.seek(0)
            while True:
                header = output.readline()
                if not header: break
                fields = header.rstrip(b'\n').split()
                if len(fields) != 3 or fields[1] != b'blob':
                    raise ExecutionError('history_special_file', 409)
                size = int(fields[2])
                if size > value('workflow.import_file_bytes'):
                    raise ExecutionError('history_blob_limit', 409)
                yield self.read_blob(output, size)

    @staticmethod
    def read_blob(output, size):
        raw = output.read(size)
        if len(raw) != size or output.read(1) != b'\n':
            raise ExecutionError('history_blob_incomplete', 409)
        return raw

    @staticmethod
    def image(item, raw):
        return dict(path=item['path'], kind='file', sha256=hashlib.sha256(raw).hexdigest(),
                    size=len(raw), mode=item['mode'])

    @serialized
    def commit(self, frozen, parents, message):
        """Raw fast-import; unchanged blobs use their existing object IDs."""
        prior = {i['path']: i for i in self.entries(parents[0])} if parents else {}
        if isinstance(frozen, ProjectWalk):
            records = iter(frozen)
        else:
            records = ((i, frozen['blobs'][i['sha256']] if i['kind'] == 'file' else None) for i in frozen['manifest'])
        return self.commit_records(records, parents, message, prior)

    @staticmethod
    def blob_id(raw):
        blob_hash = hashlib.sha256()
        blob_hash.update(b'blob ' + str(len(raw)).encode() + b'\0')
        blob_hash.update(raw)
        return blob_hash.hexdigest()

    @serialized
    def commit_records(self, records, parents, message, prior, *, record_ids=False, portions=None):
        """An unchanged file can supply its previously recorded object ID."""
        files, mark = [], 0
        ref = 'refs/heads/record-' + uuid.uuid4().hex
        with tempfile.TemporaryFile(dir=self.directory) as stream:
            for item, raw in records:
                if raw is None:
                    if item['kind'] == 'file':
                        files.append((item['path'], item['mode'], self.valid_commit(item['oid'])))
                    continue
                if hashlib.sha256(raw).hexdigest() != item['sha256']:
                    raise ExecutionError('snapshot_digest_conflict', 409)
                oid = self.blob_id(raw)
                if record_ids:
                    item['oid'] = oid
                old = prior.get(item['path'])
                if portions is not None and item.get('kind') == 'file':
                    portions.add(item, raw, oid)
                    reference = oid
                elif old is None or old['oid'] != oid:
                    mark += 1
                    stream.write(f'blob\nmark :{mark}\ndata {len(raw)}\n'.encode())
                    stream.write(raw); stream.write(b'\n')
                    reference = ':' + str(mark)
                else:
                    reference = oid
                files.append((item['path'], item['mode'], reference))
                del raw
            stream.write(('commit ' + ref + '\ncommitter Workflow controller <workflow@localhost> ' + str(int(time.time())) + ' +0000\n').encode())
            body = message.encode('utf8')
            stream.write(f'data {len(body)}\n'.encode()); stream.write(body); stream.write(b'\n')
            for index, parent in enumerate(parents):
                self.valid_commit(parent)
                stream.write((('from ' if index == 0 else 'merge ') + parent + '\n').encode())
            stream.write(b'deleteall\n')
            for name, mode, reference in files:
                # UTF-8 with C-compatible quote/backslash escaping; structural
                # validation already rejected control characters in paths.
                stream.write(('M ' + ('100755' if mode & 0o111 else '100644') + ' ' + reference + ' ' + json.dumps(name, ensure_ascii=False) + '\n').encode('utf8'))
            stream.write(b'\ndone\n'); stream.seek(0)
            self.git('fast-import', '--quiet', '--done', stdin=stream,
                     **({'cancel':portions.cancel} if portions is not None else {}))
        return self.git('rev-parse', ref).stdout.strip().decode('ascii')

    def frozen(self, commit):
        """Compatibility snapshot, for bounded callers/tests only.

        Production checkout/review/apply use entries/blobs directly.
        """
        entries = self.entries(commit)
        manifest, blobs, total = [], {}, 0
        for item, raw in zip(entries, self.blobs(i['oid'] for i in entries)):
            image = self.image(item, raw)
            manifest.append(image); blobs[image['sha256']] = raw; total += len(raw)
        folders = set()
        for item in manifest:
            folders.update(str(p).replace('\\', '/') for p in Path(item['path']).parents if str(p) != '.')
        manifest += [dict(path=p, kind='directory', mode=0o755) for p in folders]
        manifest.sort(key=lambda i:i['path'])
        return dict(digest=commit, manifest=manifest, blobs=blobs, bytes=total,
                    excluded=sorted(EXCLUDED), left_out=self.commit_left_out(commit))

    @staticmethod
    def omissions_for(state, commit):
        """Omissions remain protected along accepted ancestry, even if a later
        child recreates a previously excluded name with a different file type.
        Private complete paths are separate from bounded public receipts.
        """
        parents = {}
        for child in state['children'].values():
            if child.get('result_digest'):
                parents[child['result_digest']] = ([child['base_digest']], child.get('omitted_paths', {}))
        for join in state['joins']:
            if join.get('result_commit'):
                parents[join['result_commit']] = ([join['head'], join['child_commit']], {})
        result, seen, pending = {}, set(), [commit]
        while pending:
            current = pending.pop()
            if current in seen: continue
            seen.add(current)
            if current == state['base_commit']:
                result.update(state.get('omitted_paths', {}))
            elif current in parents:
                ancestors, omitted = parents[current]
                result.update(omitted); pending.extend(ancestors)
        return result

    @staticmethod
    def omitted_path(omissions, path):
        parts = path.split('/')
        for index in range(1, len(parts)+1):
            prefix = '/'.join(parts[:index])
            if prefix in omissions: return omissions[prefix], prefix
        return None

    def commit_left_out(self, commit):
        state = self.journal()
        if commit == state['base_commit']: return state.get('left_out', left_out_receipt())
        return next((e.get('left_out', left_out_receipt()) for e in state['children'].values()
                     if e.get('result_digest') == commit), left_out_receipt())

    @serialized
    def checkout(self, parent, identifier, commit):
        from .workspaces import materialize
        # Use the materializer for root protection/ownership, then write one
        # verified controller blob at a time. Directories carry no content.
        target = materialize(parent, identifier, {'manifest': [], 'blobs': {}}, worker_gid=self.worker_gid)
        entries = self.entries(commit)
        with closing(self.blobs(i['oid'] for i in entries)) as blobs:
            for item in entries:
                raw = next(blobs)
                from core.portal_resources import relative_parts
                parts = relative_parts(item['path'], include_reserved=True)
                destination = target.joinpath(*parts)
                destination.parent.mkdir(parents=True, exist_ok=True)
                destination.write_bytes(raw)
                if os.name != 'nt':
                    os.chmod(destination, 0o770 if item['mode'] & 0o111 else 0o660)
                    if self.worker_gid is not None: os.chown(destination, -1, self.worker_gid)
                del raw
        if os.name != 'nt' and self.worker_gid is not None:
            for folder, _, _ in os.walk(target):
                os.chown(folder, -1, self.worker_gid); os.chmod(folder, 0o2770)
        return target

    def read_file(self, commit, path):
        from core.portal_resources import relative_parts
        relative_parts(path, include_reserved=True)
        self.valid_commit(commit)
        # cat-file resolves this exact immutable path; no ls-tree of siblings.
        with tempfile.TemporaryFile(dir=self.directory) as output:
            self.git('cat-file', '--batch', data=(commit + ':' + path + '\n').encode('utf8'), stdout=output)
            output.seek(0); header = output.readline().rstrip(b'\n').split()
            if len(header) != 3 or header[1] != b'blob': raise ExecutionError('not_found', 404)
            size = int(header[2])
            if size > value('workflow.import_file_bytes'): raise ExecutionError('history_blob_limit', 409)
            raw = output.read(size)
            if len(raw) != size: raise ExecutionError('history_blob_incomplete', 409)
            return raw

    def search(self, commit, pattern, glob='*'):
        import fnmatch
        self.valid_commit(commit)
        if not isinstance(pattern, str) or not isinstance(glob, str): raise ExecutionError('invalid_args', 422)
        if len(pattern) > 512 or len(glob) > 512: raise ExecutionError('search_too_large', 413)
        matches = []
        deadline = time.monotonic() + value('workflow.search_seconds')
        with tempfile.TemporaryFile(dir=self.directory) as output:
            try:
                result = self.git('grep', '-I', '-n', '-z', '-P', '-m', '100', '--no-textconv', '-e', pattern,
                                  commit, '--', stdout=output, accept=(0, 1, 128),
                                  timeout=value('workflow.search_seconds'))
            except subprocess.TimeoutExpired:
                raise ExecutionError('search_timeout', 409) from None
            if result.returncode == 128: raise ExecutionError('invalid_pattern', 422)
            output.seek(0)
            for row in output:
                if time.monotonic() > deadline: raise ExecutionError('search_timeout', 409)
                label, number, text = row.split(b'\0', 2)
                name = label.decode('utf8')[len(commit)+1:]
                if not fnmatch.fnmatchcase(name, glob): continue
                matches.append(dict(path=name, line=int(number), text=text.rstrip(b'\n').decode('utf8', 'replace')[:500]))
                if len(matches) >= 100: return dict(matches=matches, truncated=True)
        return dict(matches=matches, truncated=False)

    def file_diffs(self, before, after, paths):
        """Unified diffs (3 lines of context) for *paths*, keyed by path. Text files only."""
        self.valid_commit(before); self.valid_commit(after)
        if not paths:
            return {}
        out = self.git('diff', '--no-color', '--no-ext-diff', '--no-textconv', '--no-renames', '-U3',
                       before, after, '--', *paths).stdout.decode('utf8', 'replace')
        import re
        diffs = {}
        for chunk in re.split(r'(?m)^(?=diff --git )', out):
            if not chunk.startswith('diff --git '):
                continue
            head = chunk.split('\n@@', 1)[0].split('\n')
            if any(line.startswith('Binary files') for line in head):
                continue
            plus = next((l for l in head if l.startswith('+++ ')), None)
            minus = next((l for l in head if l.startswith('--- ')), None)
            target = plus if plus and plus != '+++ /dev/null' else minus
            if not target:
                continue
            name = target[4:]
            diffs[name[2:] if name[:2] in ('a/', 'b/') else name] = chunk
        return diffs

    def changed_entries(self, before, after):
        self.valid_commit(before); self.valid_commit(after)
        paths = self.git('diff-tree', '--no-commit-id', '--name-only', '--no-renames', '-r', '-z', before, after, '--').stdout
        return [p.decode('utf8') for p in paths.split(b'\0') if p]

    def change_records(self, before, after):
        """Raw diff supplies only changed paths, modes and existing objects."""
        self.valid_commit(before); self.valid_commit(after)
        records = self.git('diff-tree', '--no-commit-id', '--raw', '--no-abbrev', '--no-renames',
                           '-r', '-z', before, after, '--').stdout.split(b'\0')
        requests, changes = [], []
        for index in range(0, len(records)-1, 2):
            meta, path = records[index], records[index+1].decode('utf8')
            old_mode, new_mode, old_oid, new_oid, _ = meta[1:].split()
            change = dict(path=path, before=None, after=None, after_oid=new_oid.decode('ascii') if new_mode != b'000000' else None)
            changes.append(change)
            for side, mode, oid in (('before', old_mode, old_oid), ('after', new_mode, new_oid)):
                if mode == b'000000': continue
                if mode not in (b'100644', b'100755'): raise ExecutionError('history_special_file', 409)
                requests.append((change, side, dict(path=path, oid=oid.decode('ascii'), mode=0o755 if mode == b'100755' else 0o644)))
        with closing(self.blobs(i['oid'] for _, _, i in requests)) as blobs:
            for change, side, item in requests:
                raw = next(blobs)
                change[side] = self.image(item, raw)
                del raw
        return changes

    def tree_digest(self,commit):
        if not re.fullmatch('[0-9a-f]{64}',commit): raise ExecutionError('invalid_history_commit',409)
        return self.git('rev-parse',commit+'^{tree}').stdout.strip().decode('ascii')

    @serialized
    def tree(self, parent, child_id, unit):
        state=self.journal()
        if child_id in state['children']: return state['children'][child_id]
        line=state['units'].setdefault(unit,dict(start=state['joined_commit'],head=state['joined_commit']))
        identifier=uuid.uuid4().hex
        entry=dict(workspace_handle='run_'+identifier,base_digest=line['head'],result_digest=None,unit=unit,state='intent')
        state['children'][child_id]=entry; self.save(state)  # allocation before checkout
        return self.prepare_tree(parent,child_id)

    @serialized
    def prepare_tree(self, parent, child_id):
        state=self.journal(); entry=state['children'][child_id]
        with safe_open(Path(parent),(),directory=True) as (_,_,info):
            if os.name!='nt' and (info.st_uid!=os.geteuid() or info.st_mode & 0o022):
                raise ExecutionError('workspace_parent_unprotected',503)
        path=Path(parent).absolute()/entry['workspace_handle'][4:]
        if entry['state']=='intent':
            # Only an unexposed intent may be rebuilt. No child dispatched yet.
            if path.exists(): shutil.rmtree(path)
            # A real linked worktree, but its administrative file is removed
            # before exposure. All subsequent Git calls use the private repo.
            self.git('worktree','prune','--expire=now')
            self.git('worktree','add','--detach','--no-checkout','--',str(path),entry['base_digest'])
            (path/'.git').unlink()
            path.rmdir()
            self.checkout(path.parent, path.name, entry['base_digest'])
            entry['state']='ready'; self.save(state)
        return entry

    @serialized
    def finish(self, parent, child_id, *, idle, interrupted=False, scope=None, permission_root=None):
        state=self.journal(); entry=state['children'][child_id]
        if not idle:
            entry['cleanup']='unknown'; self.save(state)
            raise ExecutionError('worker_outcome_unknown',409)
        path=Path(parent)/entry['workspace_handle'][4:] if entry['workspace_handle'] else None
        if not entry['result_digest']:
            frozen=imported(path, streaming=True, scope=scope, permission_root=permission_root,
                            inherited_omissions=self.omissions_for(state, entry['base_digest']))
            result=self.commit(frozen,[entry['base_digest']], ('Interrupted child version ' if interrupted else 'Child result ') + child_id)
            self.git('update-ref','refs/heads/child-'+child_id,result)
            entry.update(left_out=frozen.left_out,omitted_paths=frozen.omitted,result_digest=result,state='interrupted' if interrupted else 'committed',cleanup='idle_proved')
            state['units'][entry['unit']]['head']=result
            self.save(state)  # commit/ref receipt before removal; replay resumes here
        if path and path.exists(): shutil.rmtree(path)
        entry['workspace_handle']=None; self.save(state)
        return entry

    @serialized
    def join(self, unit, expected_head):
        state=self.journal(); line=state['units'][unit]
        prior=next((x for x in state['joins'] if x['unit']==unit),None)
        if prior: return prior
        head=self.git('rev-parse','refs/heads/joined').stdout.strip().decode()
        if head!=expected_head or state['joined_commit']!=expected_head: raise ExecutionError('head_changed',409)
        result=self.git('merge-tree','--write-tree','--messages','-z',head,line['head'],accept=(0,1))
        records=result.stdout.split(b'\0'); tree=records[0].decode('ascii')
        paths=[]
        if result.returncode:
            for row in records[1:]:
                if not row: break
                if b'\t' in row: paths.append(row.split(b'\t',1)[1].decode('utf8'))
            paths=sorted(set(paths))
            receipt=dict(unit=unit,head=head,child_commit=line['head'],result_commit=None,state='conflict',
                         paths=paths[:value('workflow.changed_paths')],paths_total=len(paths))
        else:
            joined=self.git('commit-tree',tree,'-p',head,'-p',line['head'],data=b'Controller join').stdout.strip().decode('ascii')
            receipt=dict(unit=unit,head=head,child_commit=line['head'],result_commit=joined,state='joined',paths=[])
            # Persist intent before moving the ref; recover an intent by CAS.
            state['pending_join']=receipt; self.save(state)
            self.git('update-ref','refs/heads/joined',joined,head)
            state['joined_commit']=joined; state.pop('pending_join',None)
        state['joins'].append(receipt); self.save(state)
        return receipt

    def recover_join(self):
        """Finish a join that stopped between its receipt and the branch move.

        The controller calls this on its event loop each time it builds the
        run view, also while a file operation of the same run still holds the
        lock in a worker thread (a stop or a time limit ends the wait for that
        thread, not the thread). With nothing to recover it must not wait:
        that would stop the whole service for the length of the lock wait and
        then refuse to record the run's end.
        """
        state = self.journal()
        return self.finish_join() if state.get('pending_join') else state

    @serialized
    def finish_join(self):
        state=self.journal(); receipt=state.get('pending_join')
        if receipt:
            head=self.git('rev-parse','refs/heads/joined').stdout.strip().decode()
            if head==receipt['head']: self.git('update-ref','refs/heads/joined',receipt['result_commit'],head)
            elif head!=receipt['result_commit']: raise ExecutionError('head_changed',409)
            state['joined_commit']=receipt['result_commit']; state['joins'].append(receipt)
            state.pop('pending_join'); self.save(state)
        return state

    def changes(self, before, after):
        old={i['path']:i for i in before['manifest'] if i['kind']=='file'}; new={i['path']:i for i in after['manifest'] if i['kind']=='file'}
        return [dict(path=p,before=old.get(p),after=new.get(p)) for p in sorted(old.keys()|new.keys()) if old.get(p)!=new.get(p)]

    def live_leave_out(self, root, path, scope=None):
        """Inspect only this path and its ancestors, using the shared policy."""
        from core.portal_resources import relative_parts, scope_allows
        try: parts = relative_parts(path, include_reserved=True)
        except ResourceError: return 'not_permitted', path
        with safe_open(root, (), directory=True) as (_, _, root_info):
            device = root_info.st_dev
        for index, name in enumerate(parts):
            prefix = parts[:index]
            target = Path(root).joinpath(*parts[:index+1])
            if scope is not None and not scope_allows(scope, target): return 'not_permitted', '/'.join(parts[:index+1])
            try:
                with safe_open(root, prefix, directory=True) as (fd, parent, _):
                    info = os.stat(name, dir_fd=fd, follow_symlinks=False) if fd is not None else (parent/name).lstat()
            except FileNotFoundError: return None
            except ResourceError as exc:
                return ('not_permitted', '/'.join(parts[:index+1])) if exc.code == 'permission_denied' else None
            kind = leave_out_kind(name, info, device)
            if kind: return kind, '/'.join(parts[:index+1])
            if stat.S_ISDIR(info.st_mode):
                with safe_open(root, parts[:index+1], directory=True) as (fd, folder, _):
                    try:
                        marker = os.stat('pyvenv.cfg', dir_fd=fd, follow_symlinks=False) if fd is not None else (folder/'pyvenv.cfg').lstat()
                    except FileNotFoundError: marker = None
                    if marker is not None and stat.S_ISREG(marker.st_mode): return 'dependency', '/'.join(parts[:index+1])
            elif info.st_size > value('workflow.import_file_bytes'): return 'too_large', '/'.join(parts[:index+1])
        return None

    def observe(self, root, path):
        try:
            with safe_open(root, tuple(path.split('/'))) as (fd,_,info):
                if not stat.S_ISREG(info.st_mode) or info.st_nlink!=1: return {'unsafe':True}
                with os.fdopen(os.dup(fd),'rb') as stream: raw=stream.read(min(info.st_size, value('workflow.import_file_bytes'))+1)
                after = os.fstat(fd)
                fields = ('st_ino','st_dev','st_size','st_mtime_ns','st_nlink') + (() if os.name=='nt' else ('st_ctime_ns',))
                if len(raw) != info.st_size or len(raw) > value('workflow.import_file_bytes') or any(getattr(info,k) != getattr(after,k) for k in fields): return {'unsafe':True}
                return dict(path=path,kind='file',sha256=hashlib.sha256(raw).hexdigest(),size=len(raw),mode=0o755 if info.st_mode & 0o111 else 0o644)
        except ResourceError as exc:
            if exc.code=='not_found':
                # Missing parents are absent; links/special parents are unsafe.
                current=Path(root)
                for part in path.split('/'):
                    current=current/part
                    try: info=current.lstat()
                    except FileNotFoundError: return None
                    except OSError: return {'unsafe':True}
                    if stat.S_ISLNK(info.st_mode) or getattr(info,'st_file_attributes',0)&0x400: return {'unsafe':True}
                return {'unsafe':True}
            return {'unsafe':True}

    @serialized
    def write_path(self, root, change, frozen, *, fault=None):
        parts=tuple(change['path'].split('/'))
        # All parent traversals and mutations are no-follow on Linux. The
        # service holds the workspace lease/mutation lock throughout apply.
        for index in range(1,len(parts)):
            with safe_open(root,parts[:index-1],directory=True) as (fd,path,_):
                try: os.mkdir(parts[index-1],dir_fd=fd) if fd is not None else (path/parts[index-1]).mkdir()
                except FileExistsError: pass
        with safe_open(root,parts[:-1],directory=True) as (fd,path,_):
            if change['after'] is None:
                try: os.unlink(parts[-1],dir_fd=fd) if fd is not None else (path/parts[-1]).unlink()
                except FileNotFoundError: pass
            else:
                temporary=change['temporary']
                # The name was allocated in the intent before creation. A
                # crashed write may leave this one service-owned temporary.
                try:
                    info=os.stat(temporary,dir_fd=fd,follow_symlinks=False) if fd is not None else (path/temporary).lstat()
                except FileNotFoundError: pass
                else:
                    if not stat.S_ISREG(info.st_mode) or info.st_nlink!=1: raise ExecutionError('apply_recovery_required',409)
                    os.unlink(temporary,dir_fd=fd) if fd is not None else (path/temporary).unlink()
                flags=os.O_WRONLY|os.O_CREAT|os.O_EXCL
                out=os.open(temporary,flags,0o600,dir_fd=fd) if fd is not None else os.open(path/temporary,flags,0o600)
                try:
                    raw=frozen['blobs'][change['after']['sha256']]
                    with os.fdopen(out,'wb',closefd=False) as stream: stream.write(raw); stream.flush(); os.fsync(out)
                    if os.name!='nt': os.fchmod(out,change['after']['mode'])
                finally: os.close(out)
                if fault: fault('temporary-'+change['path'])
                if fd is not None:
                    os.replace(temporary,parts[-1],src_dir_fd=fd,dst_dir_fd=fd); os.fsync(fd)
                else: os.replace(path/temporary,path/parts[-1])
            if fd is not None: os.fsync(fd)

    @serialized
    def apply(self, root, *, fault=None, scope=None):
        state = self.recover_join()
        self.remove_progress(state.get('apply_intent'))
        if state['applied_commit'] == state['joined_commit']:
            return state['applies'][-1]
        preimage = state['applied_commit'] or state['base_commit']
        intent = state.get('apply_intent')
        recovering = bool(intent and intent['state'] == 'intent')
        observations = {}
        if intent is None or intent['state'] == 'applied':
            changes = self.change_records(preimage, state['joined_commit'])
            included, left_out = [], left_out_receipt()
            omissions = self.omissions_for(state, state['joined_commit'])
            listed = set()
            for change in changes:
                omission = self.omitted_path(omissions, change['path']) or self.live_leave_out(root, change['path'], scope)
                if omission:
                    kind, omitted_path = omission
                    if omitted_path not in listed:
                        listed.add(omitted_path)
                        receipt = left_out[kind]; receipt['count'] += 1
                        if len(receipt['paths']) < value('workflow.changed_paths'): receipt['paths'].append(omitted_path)
                    continue
                included.append(change)
                observations[change['path']] = self.observe(root, change['path'])
            changes = included
            changed = [x['path'] for x in changes if observations[x['path']] != x['before']]
            if changed:
                state['workspace_changed'] = dict(paths=changed[:value('workflow.changed_paths')], total=len(changed))
                self.save(state)
                raise ExecutionError('workspace_changed', 409, "The workspace changed outside this run. Nothing was applied; the run's result is kept.")
            for change in changes: change['temporary'] = '.bob-workflow-apply-' + uuid.uuid4().hex
            intent = dict(base=state['base_commit'], preimage_commit=preimage, joined=state['joined_commit'],
                          changes=changes, done=[], state='intent', left_out=left_out,
                          progress_file='apply-' + uuid.uuid4().hex + '.progress')
            state['apply_intent'] = intent; self.save(state)
            if fault: fault('intent')
        # Read changed postimages with one batch command. No project scan, no
        # full commits in memory, no per-file Git processes or state rewrites.
        # Older in-flight SW4 intents did not record object IDs. Resolve that
        # legacy metadata once; new applies do not enumerate either tree.
        entries = {i['path']: i for i in self.entries(intent['joined'])} if any(
            x['after'] is not None and not x.get('after_oid') for x in intent['changes']) else {}
        postimages = self.blobs(x.get('after_oid') or entries[x['path']]['oid'] for x in intent['changes'] if x['after'] is not None)
        progress_path = self.directory/intent.get('progress_file', 'apply-legacy.progress')
        # A torn final append is not a receipt. Recheck its path on replay.
        if progress_path.exists():
            with progress_path.open('r+b') as progress:
                body = progress.read(); end = body.rfind(b'\n') + 1
                progress.truncate(end)
        done = set(intent['done'])
        try:
            with progress_path.open('ab') as progress:
                for index, change in enumerate(intent['changes']):
                    if self.live_leave_out(root, change['path'], scope):
                        raise ExecutionError('apply_recovery_required', 409)
                    current = self.observe(root, change['path'])
                    if current != change['before'] and current != change['after']:
                        raise ExecutionError('apply_recovery_required', 409)
                    raw = next(postimages) if change['after'] is not None else None
                    if current != change['after']:
                        frozen = {'blobs': {change['after']['sha256']: raw}} if change['after'] is not None else {'blobs': {}}
                        self.write_path(root, change, frozen, fault=fault)
                        del frozen
                    del raw
                    if fault: fault('file-' + str(index))
                    if change['path'] not in done:
                        progress.write(str(index).encode('ascii') + b'\n'); progress.flush(); os.fsync(progress.fileno())
                        intent['done'].append(change['path']); done.add(change['path'])
                    if fault: fault('record-' + str(index))
        finally:
            postimages.close()
        images = [dict(path=x['path'], image=x['after']) for x in intent['changes']]
        receipt = dict(base_commit=state['base_commit'], joined_commit=intent['joined'], applied_commit=intent['joined'],
                       workspace_digest=digest(images), digest_kind='applied_paths/1',
                       paths=[x['path'] for x in intent['changes'][:value('workflow.changed_paths')]],
                       paths_total=len(intent['changes']), left_out=intent.get('left_out', left_out_receipt()),
                       state='applied', recovery='finished' if recovering else None)
        state.update(applied_commit=intent['joined'], applied_workspace_digest=receipt['workspace_digest'])
        intent['state'] = 'applied'; state['applies'].append(receipt); self.save(state)
        if fault: fault('receipt')
        self.remove_progress(intent)
        return receipt

    @serialized
    def remove_progress(self, intent):
        if intent and intent.get('state') == 'applied':
            (self.directory/intent.get('progress_file', 'apply-legacy.progress')).unlink(missing_ok=True)
