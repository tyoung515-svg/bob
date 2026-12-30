"""Local Git and isolated writer acceptance. No service or model required."""
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile

import pytest

from core.builder.versions import Versions, warning
from core.execution.models import ExecutionError, canonical
from core.worker.builder_runner import execute


@pytest.fixture
def project(tmp_path, monkeypatch):
    root = tmp_path/'projects'/'project'
    root.mkdir(parents=True)
    config = {'run_workspace_root': str(tmp_path/'run-workspaces'),
              'workspaces': {'projects': str(root.parent)}}
    monkeypatch.setattr('core.worker.client.configuration', lambda: config)
    return root, Versions.project('lane', 'owner', 'project')


def apply(root, ops):
    payload = canonical(dict(operation='checkpoint_restore', args={'operations':ops}))
    assert len(payload) < 900000 and len(json.dumps(payload)) < 1000000
    return execute(json.loads(payload), root)


def test_restore_delta_and_undo_restore(project):
    root, history = project
    odd = root/'space ไทย\\-file'
    odd.write_bytes(b'one\r\ntwo\r\n')
    odd.chmod(0o755)
    (root/'same').write_bytes(b'unchanged')
    (root/'empty').mkdir()
    for name in ['.git', 'venv', 'node_modules', 'secrets']:
        (root/name).mkdir()
        (root/name/'ignored').touch()
    (root/'custom-env').mkdir()
    (root/'custom-env/pyvenv.cfg').touch()
    (root/'link').symlink_to(odd)
    (root/'shared').touch()
    os.link(root/'shared', root/'other')
    with (root/'large').open('wb') as stream:
        stream.truncate(200 * 1024 * 1024)
    ref, first = history.capture(root)
    assert 'large (200 MB)' in warning(first['omitted'])
    assert set(first['entries']) == {odd.name, 'same', 'empty'}
    assert set(ref) == {'version','kind','digest'}
    odd.unlink()
    odd.mkdir()
    (odd/'new').touch()
    (root/'empty').rmdir()
    (root/'empty').touch()
    (root/'.git/ignored').write_text('mine')
    (root/'large').write_bytes(b'now small')
    undo, current = history.capture(root)
    for target in [ref, undo]:
        with tempfile.TemporaryFile() as spool:
            plan = history.prepare(target, current, history.preview(root,target)['preimage'], spool)
            for batch in plan.batches(spool):
                assert all(op['path'] != 'same' for op in batch)
                apply(root, batch)
        assert (root/'.git/ignored').read_text() == 'mine'
        assert (root/'large').read_bytes() == b'now small'
        if target == ref:
            assert odd.read_bytes() == b'one\r\ntwo\r\n' and odd.stat().st_mode & 0o111
            assert (root/'empty').is_dir()
        else:
            assert (odd/'new').is_file() and (root/'empty').is_file()
        _, current = history.capture(root)


def test_inode_and_racy_time_cache(project, monkeypatch):
    root, history = project
    path = root/'file'
    path.write_text('abc')
    _, before = history.capture(root)
    original = os.open
    opens = []
    def spy(name, *a, **kw):
        if name == 'file':
            opens.append(name)
        return original(name, *a, **kw)
    monkeypatch.setattr(os, 'supports_dir_fd', os.supports_dir_fd | {spy})
    monkeypatch.setattr(os, 'open', spy)
    history.capture(root)
    assert opens  # A recent mmap write may leave both times unchanged.
    opens.clear()
    import time
    with monkeypatch.context() as clock:
        clock.setattr(time, 'time_ns', lambda: before['started'] + 61_000_000_000)
        history.capture(root)
        opens.clear()
        history.capture(root)
        assert not opens
    timestamp = path.stat().st_mtime_ns
    (root/'replacement').write_text('xyz')
    (root/'replacement').replace(path)
    os.utime(path, ns=(timestamp,timestamp))
    _, after = history.capture(root)
    assert opens and before['entries']['file']['sha256'] != after['entries']['file']['sha256']
    os.utime(path, ns=(timestamp, timestamp+10**11))
    history.capture(root)
    opens.clear()
    history.capture(root)
    assert opens


def test_all_digests_checked_and_edits_detected(project, monkeypatch):
    root, history = project
    f = root/'changed'
    f.write_bytes(b'before')
    (root/'intact').touch()
    ref, _ = history.capture(root)
    f.write_bytes(b'after')
    (root/'new').touch()
    _, current = history.capture(root)
    with tempfile.TemporaryFile() as spool:
        with monkeypatch.context() as patch:
            original = history.blobs
            patch.setattr(history, 'blobs', lambda ids: (b'bad' if not raw else raw for raw in original(ids)))
            with pytest.raises(ExecutionError, match='checkpoint_digest_conflict'):
                history.prepare(ref, current, None, spool)
        assert (root/'new').exists()
        plan = history.prepare(ref, current, None, spool)
        f.write_bytes(b'my edits')
        result = apply(root, next(plan.batches(spool)))
        assert result['skipped'] and not (root/'new').exists()
        assert f.read_bytes() == b'my edits'


@pytest.mark.skipif(sys.platform != 'linux', reason='Requires Linux Landlock')
def test_landlock_denies_store_read_write(project, tmp_path):
    root, history = project
    (root/'file').touch()
    history.capture(root)
    temporary = tmp_path/'tmp'
    temporary.mkdir()
    script = """
import sys
from pathlib import Path
from core.worker.landlock import install
root, tmp, store = map(Path, sys.argv[1:])
install(root, tmp, readonly=(sys.prefix, sys.base_prefix))
(root/'allowed').write_text('ok')
for op in [lambda: (store/'state.json').read_bytes(),
           lambda: (store/'state.json').write_bytes(b'changed'),
           lambda: (store/'new').touch(), lambda: list(store.iterdir())]:
    try: op()
    except PermissionError: continue
    raise AssertionError('history accessible to worker')
"""
    subprocess.run([sys.executable, '-B', '-c', script, root, temporary, history.directory],
                   check=True, timeout=10)
    assert (root/'allowed').read_text() == 'ok'


def test_protected_location(project, monkeypatch):
    root, _ = project
    monkeypatch.setattr('core.worker.client.configuration', lambda: {
        'run_workspace_root': str(root/'runs'), 'workspaces':{'projects':str(root.parent)}})
    with pytest.raises(ExecutionError, match='history_location_unprotected'):
        Versions.project('lane','owner','project')


@pytest.mark.skipif(sys.platform != 'linux', reason='SIGKILL interruption')
def test_kill_in_middle_then_replan(project):
    root, history = project
    actual = os.urandom(1500000)
    f = root/'data'
    f.write_bytes(actual)
    ref, _ = history.capture(root)
    f.write_bytes(b'changed')
    (root/'extra').touch()
    _, current = history.capture(root)
    with tempfile.TemporaryFile() as spool:
        plan = history.prepare(ref, current, None, spool)
        batch = next(plan.batches(spool))
        script = """
import sys, json, signal, os
from pathlib import Path
from core.worker.builder_restore import apply
apply(Path(sys.argv[1]),json.load(sys.stdin))
os.kill(os.getpid(),signal.SIGKILL)
"""
        result = subprocess.run([sys.executable, '-B', '-c', script, root],
                                input=canonical(batch), text=True, timeout=10)
        assert result.returncode == -signal.SIGKILL
    assert f.read_bytes() == b'changed' and not (root/'extra').exists()
    _, current = history.capture(root)
    with tempfile.TemporaryFile() as spool:
        plan = history.prepare(ref, current, None, spool)
        for batch in plan.batches(spool):
            apply(root, batch)
    assert f.read_bytes() == actual and list(root.iterdir()) == [f]


def test_budget_order_markers_and_warnings(project, monkeypatch):
    root, history = project
    monkeypatch.setenv('BOB_BUILDER_VERSION_BYTES', '5')
    for name in ['z','c','b','a']:
        (root/name).write_bytes(b'xx')
    for name in ['build', 'target', 'custom', 'node_modules', '.git']:
        (root/name).mkdir()
        (root/name/'lib').touch()
    (root/'custom/pyvenv.cfg').touch()
    (root/'target/CACHEDIR.TAG').touch()
    (root/'build.gradle.kts').touch()
    (root/'Budget 50%.xlsx').touch()
    (root/'x:y').touch()
    for _ in range(2):
        _, state = history.capture(root)
        assert set(state['entries']) == {'a','b','build.gradle.kts','Budget 50%.xlsx','x:y'}
        assert {'z','c','target','custom','build','node_modules','.git'} <= state['omitted'].keys()
        message = warning(state['omitted'])
        assert '2 large files' in message and 'Budget 50%.xlsx' not in message and 'x:y' not in message
        assert 'node_modules' not in message and 'target' not in message
    monkeypatch.setenv('BOB_BUILDER_RESERVE_BYTES',str(1<<62))
    with pytest.raises(ExecutionError,match='version_disk_space'):
        history.capture(root)


def test_retries_one_file_only_and_ignores_folder_times(project, monkeypatch):
    root, history = project
    for name in ['busy', 'settles', 'stable']:
        (root/name).write_text('first')
    original = os.fdopen
    attempts = {}
    def change(fd, *args, **kw):
        stream = original(fd, *args, **kw)
        link = Path(os.readlink(f'/proc/self/fd/{fd}'))
        if link.parent == root:
            name = link.name
            attempts[name] = attempts.get(name, 0)+1
            if name=='busy' or name=='settles' and attempts[name]<3:
                with link.open('a') as out:
                    out.write('!')
                os.utime(root)
        return stream
    monkeypatch.setattr(os,'fdopen',change)
    ref, current = history.capture(root)
    assert attempts == {'busy':3,'settles':3,'stable':1}
    assert current['omitted'] == {'busy':'still being written'}
    assert history.load(ref)['entries']['settles']['stamp'][2] == 7


def test_finished_portion_survives_interruption(project,monkeypatch):
    from core.builder import versions
    root, history = project
    monkeypatch.setattr(versions,'PORTION',16)
    for i in range(4):
        (root/str(i)).write_bytes(bytes([i])*12)
    git = history.git
    calls = []
    def stop(*args, **kwargs):
        if 'fast-import' in args and 'timeout' in kwargs:
            calls.append(args)
            if len(calls)==2:
                for name in ['tmp_obj_x','tmp_idx_x','tmp_pack_x','HEAD.lock']:
                    (history.repo/name).touch()
                raise ExecutionError('task_stopped',409)
        return git(*args,**kwargs)
    monkeypatch.setattr(history,'git',stop)
    with pytest.raises(ExecutionError,match='task_stopped'):
        history.capture(root)
    assert not list(history.repo.glob('tmp_*')) and not (history.repo/'HEAD.lock').exists()
    ref, _ = history.capture(root)
    assert len(calls)==5 and len(history.load(ref)['entries'])==4
    assert not (history.directory/'import.jsonl').exists()


@pytest.mark.parametrize('name', ['HEAD','config','info/attributes'])
def test_recreate_damaged_repository_and_expire_quarantine(project,name):
    from core.builder.retention import collect
    root, history = project
    (root/'a').write_text('ok')
    first, _ = history.capture(root)
    (history.repo/name).write_bytes(b'')
    ref, state = history.capture(root)
    assert list(history.blobs([state['entries']['a']['oid']])) == [b'ok']
    with pytest.raises(ExecutionError,match='checkpoint_damaged'):
        history.load(first)
    moved, = history.directory.glob('damaged-*')
    collect(history,{ref['version']},False)
    assert moved.is_dir()
    os.utime(moved,(1,1))
    collect(history,{ref['version']},False)
    assert not moved.exists() and history.load(ref)==state


def test_prepare_reads_only_changed_images(project,monkeypatch):
    root, history = project
    (root/'fixed').write_text('same')
    (root/'file').write_text('before')
    ref, old = history.capture(root)
    (root/'file').write_text('after')
    _, current = history.capture(root)
    blobs = history.blobs
    def selected(ids):
        assert set(ids) == {state['entries']['file']['oid'] for state in (old,current)}
        return blobs(ids)
    monkeypatch.setattr(history,'blobs',selected)
    with tempfile.TemporaryFile() as spool:
        history.prepare(ref,current,None,spool)


def test_old_writer_two_names_and_partial_staging(project):
    root, history = project
    path = root/'real'
    path.write_text('good')
    ref, _ = history.capture(root)
    os.link(path, root/('.bob-restore-'+'a'*64))
    (root/('.bob-restore-'+'b'*64)).write_bytes(b'partial')
    saved, state = history.capture(root)
    assert not state['omitted'] and '.bob-restore-' not in canonical(history.load(saved))
    with tempfile.TemporaryFile() as spool:
        plan = history.prepare(ref,state,None,spool)
        for batch in plan.batches(spool):
            apply(root,batch)
    assert list(root.iterdir())==[path] and path.stat().st_nlink==1
    assert path.read_text()=='good'


def test_environment_made_inside_a_source_folder_does_not_hide_the_sources(project):
    root, history = project
    (root/'api/lib').mkdir(parents=True)
    (root/'api/main.py').write_text('mine')
    for name in ['pyvenv.cfg','.gitignore','lib/big.py']:
        (root/'api'/name).touch()
    _, state = history.capture(root)
    assert set(state['entries']) == {'api','api/.gitignore','api/main.py'}
    (root/'api/new.py').write_text('also mine')
    _, state = history.capture(root)
    assert 'api/new.py' in state['entries']


def test_gaps_a_person_would_miss_are_named(project):
    root, history = project
    for name in ['.env','.editorconfig','.gitignore','site.key','.github','.husky','.venv','node_modules']:
        (root/name).mkdir() if name[-1] in 'bvs' and name != '.env' else (root/name).touch()
    (root/'one').write_text('x')
    os.link(root/'one',root/'two')
    message = warning(history.capture(root)[1]['omitted'])
    assert 'hidden files and secrets (.editorconfig, .env, .husky and 1 more)' in message
    assert 'one (shared with another file)' in message
    assert 'venv' not in message and 'node_modules' not in message


def test_one_passing_fault_keeps_older_versions(project, monkeypatch):
    root, history = project
    (root/'a').write_text('first')
    ref, _ = history.capture(root)
    (root/'a').write_text('second')
    original, faults = history.commit_records, [1]
    def flaky(*args, **kwargs):
        if faults and faults.pop():
            raise ExecutionError('history_git_failed',503)
        return original(*args, **kwargs)
    monkeypatch.setattr(history,'commit_records',flaky)
    newer, _ = history.capture(root)
    assert history.load(ref)['entries']['a'] and history.load(newer)['entries']['a']
    assert not list(history.directory.glob('damaged-*'))


def test_card_names_a_few_files_only():
    from core.builder.display import restore_lines
    many = {f'file{i}':'cannot be read' for i in range(200)}
    line, = restore_lines({'not_restored':many})
    assert line.endswith('and 195 more') and len(line) < 200
