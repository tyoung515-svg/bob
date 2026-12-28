"""Real Git, raw files and crash injection. No model receipt substitutes for Git."""
import os
from pathlib import Path
import sys
import subprocess

import pytest

from core.execution.child_workspaces import History, imported
from core.execution.models import ExecutionError


@pytest.fixture
def history(tmp_path):
    workspace=tmp_path/'project'; workspace.mkdir()
    trees=tmp_path/'trees'; trees.mkdir()
    (workspace/'a').write_bytes(b'base\r\n')
    h=History(tmp_path/'history')
    return h,workspace,trees


def child(h,trees,unit,text,path='a',identifier=None):
    import uuid
    identifier=identifier or uuid.uuid4().hex
    e=h.tree(trees,identifier,unit)
    target=trees/e['workspace_handle'][4:]/path
    target.parent.mkdir(exist_ok=True,parents=True); target.write_bytes(text)
    return h.finish(trees,identifier,idle=True)


def test_raw_import_and_checkout_ignore_hostile_content_and_environment(history,monkeypatch,tmp_path):
    h,w,trees=history
    content={'.gitattributes':b'* text=auto eol=crlf ident filter=hostile merge=union\n',
             '.gitignore':b'needed\n', 'needed':b'keep\x00\xff\r\n', '-option':b'LF\n',
             'expand':b'$Id$\n', 'convert':b'LF\n', 'hooks/post-checkout':b'#!/bin/sh\ntouch PWNED\n'}
    for name,raw in content.items():
        p=w/name;p.parent.mkdir(parents=True,exist_ok=True);p.write_bytes(raw)
    (w/'.git').mkdir();(w/'.git'/'config').write_text('[core]\n hooksPath=hooks\n')
    (w/'nested').mkdir();(w/'nested'/'.git').mkdir();(w/'nested'/'.git'/'config').write_text('hostile metadata')
    (w/'node_modules').mkdir();(w/'node_modules'/'installed').write_text('never imported')
    config=tmp_path/'hostile-config'
    config.write_text('[core]\n autocrlf=true\n hooksPath=hooks\n[filter "hostile"]\n required=true\n clean=touch PWNED\n[merge "union"]\n driver=touch PWNED\n')
    monkeypatch.setenv('GIT_CONFIG_GLOBAL',str(config));monkeypatch.setenv('GIT_CONFIG_COUNT','1')
    monkeypatch.setenv('GIT_CONFIG_KEY_0','core.hooksPath');monkeypatch.setenv('GIT_CONFIG_VALUE_0','hooks')
    monkeypatch.setenv('GIT_EXTERNAL_DIFF','touch PWNED');monkeypatch.setenv('GIT_DIR',str(w/'.git'))
    initial=h.create(w);frozen=h.frozen(initial['base_commit'])
    rows={i['path']:i for i in frozen['manifest'] if i['kind']=='file'}
    for name,raw in {'a':b'base\r\n',**content}.items():
        assert frozen['blobs'][rows[name]['sha256']]==raw, 'Raw import changed bytes for '+name
    e=h.tree(trees,'a'*32,'one'); tree=trees/e['workspace_handle'][4:]
    for name,raw in content.items(): assert (tree/name).read_bytes()==raw, 'Checkout converted '+name
    assert not (tree/'.git').exists(), 'Worker can reach Git administration through .git'
    assert not (tree/'node_modules').exists(), 'Excluded dependencies were copied silently'
    assert not (tree/'nested'/'.git').exists(), 'Nested repository discovery imported owner Git metadata'
    assert not list(tmp_path.rglob('PWNED')), 'Hostile configuration, filter or hook executed'
    assert (w/'.git'/'config').read_text()=='[core]\n hooksPath=hooks\n', 'Owner repository was modified'


@pytest.mark.parametrize('limits,code,sentence',[
    ({'files':1,'bytes':100,'file_bytes':100},'import_files_limit','file-count limit of 1 files'),
    ({'files':10,'bytes':5,'file_bytes':100},'import_bytes_limit','total-byte limit of 5 bytes'),
])
def test_each_import_limit_refuses_with_named_limit(history,limits,code,sentence):
    h,w,_=history;(w/'b').write_bytes(b'long')
    with pytest.raises(ExecutionError) as error: imported(w, streaming=False,limits=limits)
    assert error.value.code==code, 'Import refused with wrong limit code'
    assert sentence in error.value.detail, 'Import refusal failed to name the breached limit'
    assert not h.directory.exists(), 'Refused import created a history or child'


def test_import_is_independent_of_snapshot_manifest_and_file_limits(history):
    h,w,_=history
    (w/'large').write_bytes(b'x'*(4*1024*1024+1))
    frozen=imported(w, streaming=False)
    assert frozen['bytes']>4*1024*1024, 'Git import retained the old 4 MiB single-file snapshot bound'


def test_clean_three_way_join_and_expected_head(history):
    h,w,t=history;base=h.create(w)['base_commit']
    a=child(h,t,'one',b'one\n',path='one')
    b=child(h,t,'two',b'two\n',path='two')
    first=h.join('one',base)
    with pytest.raises(ExecutionError,match='head_changed'): h.join('two',base)
    joined=h.join('two',first['result_commit'])
    rows={i['path'] for i in h.frozen(joined['result_commit'])['manifest']}
    assert {'one','two','a'}<=rows, 'Three-way join lost one independent child result'
    assert a['result_digest']!=b['result_digest'], 'Children did not retain separate commits'
    assert (w/'a').read_bytes()==b'base\r\n' and not (w/'one').exists(), 'Join wrote the registered workspace before apply'


def test_union_attribute_cannot_resolve_conflict_and_commits_survive(history):
    h,w,t=history;(w/'.gitattributes').write_text('* merge=union\n')
    base=h.create(w)['base_commit']
    a=child(h,t,'one',b'one\n');b=child(h,t,'two',b'two\n')
    first=h.join('one',base);second=h.join('two',first['result_commit'])
    assert second['state']=='conflict', 'Content-selected union driver silently resolved a conflict'
    assert second['paths']==['a'], 'Conflict receipt failed to name the conflicted path'
    assert h.journal()['joined_commit']==first['result_commit'], 'Conflict moved the joined line'
    for e in (a,b): assert h.frozen(e['result_digest'])['manifest'], 'Conflict discarded a child commit'


def test_three_way_join_combines_independent_hunks_of_one_file(history):
    h,w,t=history
    original=b'first\nsecond\nthird\nfourth\nfifth\nsixth\nseventh\n'
    (w/'a').write_bytes(original);base=h.create(w)['base_commit']
    child(h,t,'one',original.replace(b'first',b'changed first'))
    child(h,t,'two',original.replace(b'seventh',b'changed seventh'))
    a=h.join('one',base);b=h.join('two',a['result_commit'])
    assert b['state']=='joined', 'Real three-way text join rejected independent hunks'
    frozen=h.frozen(b['result_commit']);item=next(i for i in frozen['manifest'] if i['path']=='a')
    assert frozen['blobs'][item['sha256']]==original.replace(b'first',b'changed first').replace(b'seventh',b'changed seventh'), 'Three-way join silently chose one child line'


def prepare_apply(h,w,t):
    (w/'unchanged').write_bytes(b'untouched')
    (w/'delete').write_bytes(b'delete')
    (w/'node_modules').mkdir();(w/'node_modules'/'keep').write_bytes(b'installed')
    (w/'.git').mkdir();(w/'.git'/'keep').write_bytes(b'owner')
    base=h.create(w)['base_commit'];e=h.tree(t,'a'*32,'one');tree=t/e['workspace_handle'][4:]
    (tree/'a').write_bytes(b'new\n');(tree/'delete').unlink();(tree/'created').write_bytes(b'created')
    h.finish(t,'a'*32,idle=True);h.join('one',base)


def test_apply_changes_only_diff_and_preserves_unimported_files(history):
    h,w,t=history;prepare_apply(h,w,t)
    old=(w/'unchanged').stat().st_mtime_ns
    receipt=h.apply(w)
    assert receipt['paths']==['a','created','delete'], 'Apply changed a path outside the commit difference'
    assert (w/'a').read_bytes()==b'new\n' and (w/'created').read_bytes()==b'created', 'Apply lost exact postimage bytes'
    assert not (w/'delete').exists(), 'Tracked deletion was not applied'
    assert (w/'unchanged').stat().st_mtime_ns==old, 'Apply rewrote an unchanged file'
    assert (w/'node_modules'/'keep').read_bytes()==b'installed', 'Apply deleted an unimported dependency'
    assert (w/'.git'/'keep').read_bytes()==b'owner', 'Apply changed the owner repository'
    assert h.journal()['applied_commit']==h.journal()['joined_commit'], 'Applied history pointer was not recorded'


@pytest.mark.parametrize('changed',['a','created','delete'])
def test_external_change_refuses_before_touching_any_file(history,changed):
    h,w,t=history;prepare_apply(h,w,t);(w/changed).write_bytes(b'outside')
    before={str(p.relative_to(w)):p.read_bytes() for p in w.rglob('*') if p.is_file()}
    with pytest.raises(ExecutionError,match='workspace_changed'): h.apply(w)
    after={str(p.relative_to(w)):p.read_bytes() for p in w.rglob('*') if p.is_file()}
    assert after==before, 'Drift refusal applied some files before completing its preimage checks'
    assert changed in h.journal()['workspace_changed']['paths'], 'Drift receipt omitted the changed path'
    assert h.journal()['applied_commit'] is None, 'Drift refusal falsely recorded an apply'


@pytest.mark.parametrize('step',['intent','temporary-a','temporary-created','file-0','record-0','file-1','record-1','file-2','record-2','receipt'])
def test_apply_recovers_after_every_step_and_is_not_repeated(history,step):
    h,w,t=history;prepare_apply(h,w,t)
    def crash(point):
        if point==step: raise RuntimeError('crash')
    with pytest.raises(RuntimeError,match='crash'): h.apply(w,fault=crash)
    restarted=History(h.directory);receipt=restarted.apply(w)
    mtimes={p:p.stat().st_mtime_ns for p in w.rglob('*') if p.is_file()}
    assert restarted.apply(w)==receipt, 'Apply replay changed its durable receipt'
    assert all(p.stat().st_mtime_ns==mtime for p,mtime in mtimes.items()), 'Apply replay blindly wrote a file twice'
    assert (w/'a').read_bytes()==b'new\n' and not (w/'delete').exists(), 'Restart did not finish the recorded apply'
    assert len(restarted.journal()['applies'])==1, 'Apply restart duplicated the receipt'


def test_interrupted_child_keeps_version_and_resumes_on_unit_line(history):
    h,w,t=history;h.create(w);e=h.tree(t,'a'*32,'one');tree=t/e['workspace_handle'][4:]
    (tree/'a').write_bytes(b'partial')
    with pytest.raises(ExecutionError,match='worker_outcome_unknown'): h.finish(t,'a'*32,idle=False,interrupted=True)
    assert tree.exists(), 'Unknown job cleanup deleted a live child tree'
    prior=h.finish(t,'a'*32,idle=True,interrupted=True)
    resumed=h.tree(t,'b'*32,'one')
    assert prior['state']=='interrupted', 'Interrupted work was recorded as accepted work'
    assert resumed['base_digest']==prior['result_digest'], 'Resume discarded the interrupted commit'
    assert (t/resumed['workspace_handle'][4:]/'a').read_bytes()==b'partial', 'Resume did not check out interrupted bytes'
    assert not tree.exists(), 'Idle committed child tree was not removed'


async def test_worker_admission_rejects_another_child_tree_and_live_project():
    from core.execution.job_store import JobStore
    from core.worker.contract import WorkerUnavailable
    ledger=JobStore(None,'lane')
    stage=dict(child_id='child',workspace_handle='run_'+'a'*32,tree_bound=True,state='running')
    run=dict(topology='workflow/v1',workflow_state=dict(child_trees_version=1,run=dict(stages=[stage])),request=dict(project_id='project'))
    request=dict(workspace='run_'+'b'*32,cwd='',profile='builder',args=[])
    with pytest.raises(WorkerUnavailable,match='child job workspace mismatch'):
        await ledger.workflow_child(None,run,'child',request)
    with pytest.raises(WorkerUnavailable,match='child identity required'):
        await ledger.workflow_child(None,run,None,{**request,'workspace':stage['workspace_handle']})
    with pytest.raises(WorkerUnavailable,match='outside the workflow workspace'):
        await ledger.coverage_request(None,run,{**request,'workspace':'projects','cwd':'project'})
    assert await ledger.coverage_request(None,run,{**request,'workspace':stage['workspace_handle']})=={**request,'workspace':stage['workspace_handle']}, 'Exact child tree was not admitted'


@pytest.mark.skipif(sys.platform!='linux',reason='Linux no-follow links and special files')
@pytest.mark.parametrize('kind',['symlink','hardlink','fifo','excluded-link'])
def test_import_leaves_out_links_special_files_even_at_exclusions(history,tmp_path,kind):
    _,w,_=history
    if kind=='symlink': (w/'link').symlink_to(w/'a')
    if kind=='excluded-link': (w/'.git').symlink_to(tmp_path,target_is_directory=True)
    if kind=='hardlink': os.link(w/'a',w/'link')
    if kind=='fifo': os.mkfifo(w/'pipe')
    result=imported(w, streaming=False)
    assert result['left_out']['link']['count'] >= 1, 'Unsafe entries were not listed as left out'
    assert not any(i['path'] in {'link','pipe','.git'} for i in result['manifest']), 'An unsafe entry entered the import'


@pytest.mark.skipif(sys.platform!='linux',reason='real Linux Landlock and POSIX modes required')
def test_two_children_are_per_job_confined_and_modes_survive(history,tmp_path):
    from core.worker.landlock import abi
    assert abi()>=3, 'Linux runtime lacks the mandatory Landlock ABI 3'
    h,w,t=history;(w/'script').write_bytes(b'#!/bin/sh\necho ok\n');os.chmod(w/'script',0o755)
    os.chmod(w/'a',0o644);base=h.create(w)['base_commit']
    a=h.tree(t,'a'*32,'one');b=h.tree(t,'b'*32,'two')
    first=t/a['workspace_handle'][4:];second=t/b['workspace_handle'][4:]
    scratch=tmp_path/'scratch';scratch.mkdir()
    script='''import sys,os
from pathlib import Path
from core.worker.builder_profile import project_root
from core.worker.landlock import install
root,handle,other,repo,tmp=sys.argv[1:]
selected=project_root({'run_workspace_root':root},{'workspace':handle,'cwd':''})
install(selected,tmp)
Path(selected,'allowed').write_text('own')
Path(selected,'link').symlink_to(other,target_is_directory=True)
Path(selected,'repo-link').symlink_to(repo,target_is_directory=True)
for p in [Path(other,'a'),Path(repo,'config'),Path(selected,'link/a'),Path(selected,'repo-link/config')]:
 for mode in ['rb','wb']:
  try:
   with open(p,mode) as f: f.read() if mode=='rb' else f.write(b'bad')
  except PermissionError: pass
  else: raise AssertionError('Per-job boundary allowed '+mode+' '+str(p))
assert Path(selected,'script').stat().st_mode&0o111,'Checkout lost executable bit'
Path(selected,'script').write_bytes(b'#!/bin/sh\\necho changed\\n')
os.chmod(Path(selected,'script'),0o755)
'''
    result=subprocess.run([sys.executable,'-c',script,str(t),a['workspace_handle'],str(second),str(h.repo),str(scratch)],
        capture_output=True,text=True,env={**os.environ,'PYTHONPATH':str(Path(__file__).resolve().parents[1])})
    assert result.returncode==0, 'Real per-job Landlock subprocess failed: '+result.stderr
    (first/'link').unlink();(first/'repo-link').unlink()
    done=h.finish(t,'a'*32,idle=True);h.join('one',base);h.apply(w)
    assert (w/'script').stat().st_mode&0o777==0o755, 'Executable mode did not survive import, checkout, commit and apply'
    assert (w/'a').stat().st_mode&0o777==0o644, 'Ordinary file mode changed during apply'
    assert any(i['mode']==0o755 for i in h.frozen(done['result_digest'])['manifest'] if i['path']=='script'), 'Controller commit lost executable mode'


@pytest.mark.parametrize('name,kind', [
    ('src/app.py', None), ('.gitignore', None), ('.github/workflows/ci.yml', None),
    ('.eslintrc.json', None), ('.env.example', None), ('.env.sample', None), ('.env.template', None),
    ('.pytest_cache/cache', 'dependency'), ('certs/server.key', 'credential'), ('secrets/value', 'credential'),
    ('.gitlab-ci.yml', None), ('.vscode/settings.json', None), ('.husky/pre-commit', None),
    ('.netrc', 'credential'), ('.npmrc', 'credential'), ('.pypirc', 'credential'),
    ('.env', 'credential'), ('.env.production', 'credential'), ('cert.p12', 'credential'),
    ('cert.pfx', 'credential'), ('.aws/config', 'credential'), ('unusual-env/pyvenv.cfg', 'dependency'),
    ('.DS_Store', 'dependency'), ('Thumbs.db', 'dependency'),
])
def test_real_project_import_table(history, name, kind):
    h, w, trees = history
    target = w/name; target.parent.mkdir(parents=True, exist_ok=True); target.write_bytes(b'project data')
    state = h.create(w)
    entries = {i['path'] for i in h.entries(state['base_commit'])}
    if kind is None:
        assert name in entries, 'Ordinary project file was refused or omitted: ' + name
    else:
        receipt = state['left_out'][kind]
        expected = name.split('/')[0] if name.startswith(('secrets/', '.pytest_cache/', '.aws/', 'unusual-env/')) else name
        assert expected in receipt['paths'], 'Left-out receipt lost its path/kind: ' + name
        assert name not in entries, 'Excluded content entered retained history: ' + name
    assert 'a' in entries, 'One left-out path refused the rest of the project'


def test_large_and_not_permitted_paths_are_listed(history, monkeypatch):
    import core.execution.workspaces as walks
    _, w, _ = history
    (w/'too-big').write_bytes(b'12345'); (w/'denied').write_bytes(b'no'); (w/'keep').write_bytes(b'ok')
    monkeypatch.setattr(walks, 'scope_allows', lambda scope, p: p.name != 'denied')
    frozen = imported(w, streaming=False, scope={}, limits={'files': 10, 'bytes': 100, 'file_bytes': 4})
    assert frozen['left_out']['too_large']['paths'] == ['a', 'too-big'], 'Single-file bound did not leave out and list large files'
    assert frozen['left_out']['not_permitted']['paths'] == ['denied'], 'Lane denial refused the run or was silent'
    assert [i['path'] for i in frozen['manifest']] == ['keep'], 'Excluded data entered the manifest or the rest of the project was refused'


def test_child_generated_exclusions_and_deleted_parent_preserve_owner_data(history):
    h, w, trees = history
    (w/'folder').mkdir(); (w/'folder'/'tracked').write_bytes(b'old')
    (w/'folder'/'secrets').mkdir(); (w/'folder'/'secrets'/'keep').write_bytes(b'owner secret')
    base = h.create(w)['base_commit']; entry = h.tree(trees, 'a'*32, 'unit')
    tree = trees/entry['workspace_handle'][4:]
    (tree/'folder'/'tracked').unlink(); (tree/'folder').rmdir()
    (tree/'a').write_bytes(b'changed')
    (tree/'.pytest_cache').mkdir(); (tree/'.pytest_cache'/'data').write_bytes(b'cache')
    (tree/'.env').write_bytes(b'private'); (tree/'server.key').write_bytes(b'key')
    linked = False
    try:
        (tree/'link').symlink_to(tree/'a'); linked = True
    except OSError:
        if sys.platform == 'linux': raise
    result = h.finish(trees, 'a'*32, idle=True)
    assert result['left_out']['dependency']['paths'] == ['.pytest_cache'], 'Child cache was not listed in its result'
    assert result['left_out']['credential']['paths'] == ['.env', 'server.key'], 'Child credentials were not excluded and listed'
    if linked: assert result['left_out']['link']['paths'] == ['link'], 'Child link was followed or not listed'
    h.join('unit', base); h.apply(w)
    assert (w/'folder'/'secrets'/'keep').read_bytes() == b'owner secret', 'Deleting an imported parent deleted left-out owner content'
    assert not (w/'folder'/'tracked').exists(), 'Tracked deletion failed beside left-out content'
    assert all(not (w/p).exists() for p in ['.pytest_cache', '.env', 'server.key', 'link']), 'Apply created excluded child output'


def test_hidden_change_review_check_copy_and_apply(history):
    from core.execution.workflow_controller import WorkflowController
    from types import SimpleNamespace
    h, w, trees = history
    target = w/'.github/workflows/ci.yml'; target.parent.mkdir(parents=True); target.write_bytes(b'old')
    base = h.create(w)['base_commit']
    result = child(h, trees, 'unit', b'name: changed-ci\n', path='.github/workflows/ci.yml')
    commit = result['result_digest']
    controller = WorkflowController.__new__(WorkflowController); controller.history = lambda r: h
    ref = dict(kind='commit', digest=commit)
    evidence = controller.commit_review_input({}, ref, dict(kind='commit', digest=base), 10000)
    assert [i['path'] for i in evidence['files']] == ['.github/workflows/ci.yml'], 'Hidden change missing from reviewer evidence'
    assert evidence['files'][0]['content'] == 'name: changed-ci\n', 'Reviewer evidence changed hidden file bytes'
    assert h.read_file(commit, '.github/workflows/ci.yml') == b'name: changed-ci\n', 'Frozen hidden read was refused'
    assert h.search(commit, 'changed-ci')['matches'][0]['path'] == '.github/workflows/ci.yml', 'Frozen hidden search lost the change'
    copy = h.checkout(trees, 'b'*32, commit)
    assert (copy/'.github/workflows/ci.yml').read_bytes() == b'name: changed-ci\n', 'Check copy refused an admitted hidden path'
    frozen = h.frozen(commit)
    from core.execution.workspaces import materialize
    legacy_copy = materialize(trees, 'c'*32, frozen)
    assert (legacy_copy/'.github/workflows/ci.yml').exists(), 'Bounded snapshot materializer still refuses hidden project data'
    h.join('unit', base); h.apply(w)
    assert target.read_bytes() == b'name: changed-ci\n', 'Apply omitted hidden ordinary project output'


def test_git_process_count_does_not_grow_with_project(tmp_path, monkeypatch):
    counts = []
    for size in [50, 500]:
        workspace = tmp_path/str(size); workspace.mkdir()
        for index in range(size): (workspace/str(index)).write_bytes(b'old')
        trees = tmp_path/('trees'+str(size)); trees.mkdir()
        h = History(tmp_path/('history'+str(size)))
        calls = []; original = h.git
        def counted(*args, **kwargs):
            calls.append(args[0]); return original(*args, **kwargs)
        monkeypatch.setattr(h, 'git', counted)
        state = h.create(workspace); import_count = len(calls); calls.clear()
        entry = h.tree(trees, 'a'*32, 'unit'); checkout_count = len(calls); calls.clear()
        (trees/entry['workspace_handle'][4:]/'0').write_bytes(b'new')
        result = h.finish(trees, 'a'*32, idle=True); result_count = len(calls); calls.clear()
        assert h.read_file(result['result_digest'], '0') == b'new', 'Single-file read returned the wrong blob'
        read_count = len(calls); calls.clear()
        h.join('unit', state['base_commit']); calls.clear()
        h.apply(workspace); apply_count = len(calls)
        counts.append((import_count, checkout_count, result_count, read_count, apply_count))
        print('MEASURED_GIT_PROCESSES', size, counts[-1])
    assert counts[0] == counts[1], 'Git process count grows with project files: ' + repr(counts)
    assert counts[0] == (5, 4, 4, 1, 3), 'Unexpected fixed Git process budget: ' + repr(counts)


def test_import_never_retains_two_file_buffers(history, monkeypatch):
    import weakref
    import core.execution.workspaces as walks
    h, w, _ = history
    for index in range(3): (w/str(index)).write_bytes(b'x'*1024)
    original = walks.os.fdopen; previous = []
    class Stream:
        def __init__(self, stream): self.stream = stream
        def __enter__(self): self.stream.__enter__(); return self
        def __exit__(self, *args): return self.stream.__exit__(*args)
        def read(self, *args):
            assert not previous or previous[-1]() is None, 'Import retained the previous file while reading the next file'
            raw = memoryview(self.stream.read(*args)); previous.append(weakref.ref(raw)); return raw
    def instrumented(fd, mode, *args, **kwargs):
        stream = original(fd, mode, *args, **kwargs)
        return Stream(stream) if mode == 'rb' else stream
    monkeypatch.setattr(walks.os, 'fdopen', instrumented)
    h.create(w)
    assert len(previous) == 4, 'Memory probe did not observe every imported file'
    assert all(ref() is None for ref in previous), 'Import retained file content after commit'


@pytest.mark.parametrize('kind', ['symlink', 'hardlink', 'fifo'])
def test_snapshot_strict_and_leave_out_are_explicit(history, tmp_path, kind):
    from core.execution.workspaces import snapshot
    _, w, _ = history
    (w/'.hidden').write_bytes(b'ordinary')
    (w/'.env').write_bytes(b'credential')
    outside = tmp_path/'outside'; outside.write_bytes(b'private')
    if kind == 'symlink':
        try: (w/'z-link').symlink_to(outside)
        except OSError: pytest.skip('symlink creation unavailable on this host')
        code = 'snapshot_link_or_mount'
    elif kind == 'hardlink':
        os.link(outside, w/'z-link'); code = 'snapshot_special_or_shared_file'
    else:
        if not hasattr(os, 'mkfifo'): pytest.skip('POSIX special files required')
        os.mkfifo(w/'z-link'); code = 'snapshot_special_or_shared_file'
    for name in ['.hidden', '.env', 'z-link']:
        with pytest.raises(ExecutionError) as error:
            snapshot(w, path_filter=lambda parts: parts == (name,))
        assert (error.value.code, error.value.status) == ((code, 409) if name == 'z-link' else ('scope_denied', 403))
    omitted = snapshot(w, leave_out=True)
    assert omitted['left_out']['link']['paths'] == ['z-link']
    assert omitted['left_out']['credential']['paths'] == ['.env']
    assert '.hidden' in {item['path'] for item in omitted['manifest']}


def test_strict_snapshot_preserves_exclusions_filter_order_and_digest(history):
    from core.execution.workspaces import snapshot
    from core.execution.models import digest
    _, w, _ = history
    for name in ['.git', 'node_modules', '__pycache__', '.bob-checked-edit.json', '.env']:
        (w/name).write_bytes(b'ignored')
    seen = []
    def select(parts):
        seen.append(parts)
        return parts != ('.env',)
    result = snapshot(w, path_filter=select)
    assert result['excluded'] == sorted(['.git', 'node_modules', '__pycache__', '.bob-checked-edit.json'])
    assert seen == [('.env',), ('a',)], 'Exclusions must precede the caller filter and the filter must precede name denial'
    assert result['digest'] == digest(result['manifest'])
    for name in result['excluded'] + ['.env']: (w/name).unlink()
    assert snapshot(w) == result, 'Strict snapshot shape/digest changed with excluded or filtered files'
    (w/'.venv').mkdir()
    with pytest.raises(ExecutionError, match='scope_denied'): snapshot(w)


def test_small_file_reads_allocate_by_size_not_import_limit(history):
    import tracemalloc
    from core.execution.workspaces import ProjectWalk
    h, w, _ = history
    for index in range(300): (w/str(index)).write_bytes(b'x'*4096)
    tracemalloc.start()
    try:
        for item, raw in ProjectWalk(w, max_file=64*1024*1024):
            del raw
        walk_peak = tracemalloc.get_traced_memory()[1]
        tracemalloc.reset_peak()
        for index in range(300):
            assert h.observe(w, str(index))['size'] == 4096
        observe_peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert max(walk_peak, observe_peak) < 2*1024*1024, (walk_peak, observe_peak)


@pytest.mark.parametrize('path', ['missing', 'missing/nested', 'a', 'folder/file'])
def test_list_missing_folder_or_file_is_not_found_without_error_log(history, caplog, path):
    h, w, _ = history
    (w/'folder').mkdir(); (w/'folder/file').write_bytes(b'file')
    commit = h.create(w)['base_commit']
    with pytest.raises(ExecutionError) as error: h.entries(commit, path)
    assert (error.value.code, error.value.status) == ('not_found', 404)
    assert not [r for r in caplog.records if r.levelname == 'ERROR']
    assert h.entries(commit, 'folder')[0]['path'] == 'file'


def test_folder_list_keeps_real_git_failure(history, caplog):
    h, w, _ = history
    h.create(w)
    with pytest.raises(ExecutionError) as error: h.entries('f'*64, 'missing')
    assert (error.value.code, error.value.status) == ('history_git_failed', 503)
    assert [r for r in caplog.records if r.levelname == 'ERROR']


def test_folder_list_keeps_dangling_tree_git_failure(history, caplog):
    h, w, _ = history
    h.create(w)
    tree = h.git('mktree', '--missing', data=b'040000 tree ' + b'f'*64 + b'\tfolder\n').stdout.strip().decode('ascii')
    commit = h.git('commit-tree', tree, data=b'Dangling subtree').stdout.strip().decode('ascii')
    with pytest.raises(ExecutionError) as error: h.entries(commit, 'folder')
    assert (error.value.code, error.value.status) == ('history_git_failed', 503)
    assert [r for r in caplog.records if r.levelname == 'ERROR']


async def test_frozen_search_without_pattern_is_invalid_args(history):
    from core.execution.workflow_controller import WorkflowController
    from types import SimpleNamespace
    h, w, _ = history
    commit = h.create(w)['base_commit']
    controller = WorkflowController.__new__(WorkflowController); controller.history = lambda r: h
    ctx = SimpleNamespace(record={}, stage={'base_snapshot': {'digest': commit}})
    with pytest.raises(ExecutionError) as error: await controller.frozen_read(ctx, 'fs_search', {})
    assert (error.value.code, error.value.status) == ('invalid_args', 422)


@pytest.mark.parametrize('replay', [True, False])
def test_apply_removes_progress_after_saved_receipt_and_on_next_apply(history, replay):
    h, w, trees = history
    prepare_apply(h, w, trees)
    def crash(point):
        if point == 'receipt': raise RuntimeError('after durable receipt')
    with pytest.raises(RuntimeError): h.apply(w, fault=crash)
    progress = h.directory/h.journal()['apply_intent']['progress_file']
    assert progress.exists()
    restarted = History(h.directory)
    if not replay:
        head = restarted.journal()['joined_commit']
        child(restarted, trees, 'next', b'next')
        restarted.join('next', head)
    receipt = restarted.apply(w)
    assert not progress.exists()
    assert not list(h.directory.glob('apply-*.progress'))
    assert restarted.apply(w) == receipt
    assert len(restarted.journal()['applies']) == (1 if replay else 2)


@pytest.mark.parametrize('operation', ['create', 'tree', 'finish', 'join', 'apply'])
def test_history_mutations_wait_and_refuse_while_other_process_holds_lock(history, monkeypatch, operation):
    import time
    from core.execution import limits
    h, w, trees = history
    # The holder is a separate interpreter, so a Python-only mutex cannot pass.
    holder = subprocess.Popen([sys.executable, '-B', '-u', '-c', '''
import sys
from core.execution.child_workspaces import History
with History(sys.argv[1]).exclusive():
    print('locked', flush=True)
    sys.stdin.read()
''', str(h.directory)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        # Peek with a bounded helper thread; never hang the entire test runner.
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(1) as pool:
            ready = pool.submit(holder.stdout.readline)
            try: assert ready.result(timeout=20).strip() == b'locked'
            except BaseException:
                holder.kill(); holder.communicate(timeout=10)
                raise
        monkeypatch.setitem(limits.SPECS['workflow.history_lock_seconds'], 'default', 0.15)
        started = time.monotonic()
        with pytest.raises(ExecutionError) as error:
            if operation == 'create': h.create(w)
            elif operation == 'tree': h.tree(trees, 'a'*32, 'unit')
            elif operation == 'finish': h.finish(trees, 'a'*32, idle=True)
            elif operation == 'join': h.join('unit', 'f'*64)
            else: h.apply(w)
        elapsed = time.monotonic() - started
        assert (error.value.code, error.value.status) == ('history_busy', 409)
        assert 0.1 <= elapsed < 3, elapsed
        assert not (h.directory/'state.json').exists(), 'Contender mutated history without its lock'
        holder.kill(); holder.communicate(timeout=10)
        # A killed holder releases the OS lock; the same inode remains usable.
        assert h.create(w)['base_commit']
    finally:
        if holder.poll() is None:
            holder.kill(); holder.communicate(timeout=10)


def test_journal_tolerates_progress_removed_after_reading_old_intent(history, monkeypatch):
    h, w, trees = history
    prepare_apply(h, w, trees)
    def crash(point):
        if point == 'intent': raise RuntimeError('intent saved')
    with pytest.raises(RuntimeError): h.apply(w, fault=crash)
    progress = h.directory/h.journal()['apply_intent']['progress_file']
    progress.write_bytes(b'')
    original = Path.read_bytes
    def removed(path):
        if path == progress: path.unlink(missing_ok=True)
        return original(path)
    monkeypatch.setattr(Path, 'read_bytes', removed)
    assert h.journal()['apply_intent']['state'] == 'intent'
    assert h.apply(w)['state'] == 'applied'


def test_history_lock_serializes_threads_and_instances(history, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from core.execution import limits
    h, w, _ = history
    monkeypatch.setitem(limits.SPECS['workflow.history_lock_seconds'], 'default', 0.1)
    def contender():
        with pytest.raises(ExecutionError, match='history_busy'): History(h.directory).create(w)
    with h.exclusive():
        with ThreadPoolExecutor(1) as pool: pool.submit(contender).result(timeout=5)
        assert History(h.directory).create(w)['base_commit'], 'Same-thread nesting must be reentrant across instances'
    assert h.create(w)['base_commit']


def test_run_view_does_not_wait_for_the_lock_unless_a_join_needs_finishing(history, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from core.execution import limits
    h, w, _ = history
    base = h.create(w)['base_commit']
    monkeypatch.setitem(limits.SPECS['workflow.history_lock_seconds'], 'default', 0.1)
    def view(): return History(h.directory).recover_join()
    with h.exclusive(), ThreadPoolExecutor(1) as pool:
        # A long import, checkout or apply holds the lock in another thread.
        assert pool.submit(view).result(timeout=5)['base_commit'] == base
        state = h.journal(); state['pending_join'] = dict(head='0'*40, result_commit='1'*40); h.save(state)
        with pytest.raises(ExecutionError, match='history_busy'): pool.submit(view).result(timeout=5)
        state.pop('pending_join'); h.save(state)
    assert h.recover_join()['base_commit'] == base


@pytest.mark.parametrize('phase', ['create', 'finish'])
def test_takeover_waits_for_inflight_import_or_completion_and_reuses_receipt(history, phase, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor, TimeoutError
    from core.execution import limits
    h, w, trees = history
    if phase == 'finish':
        h.create(w)
        entry = h.tree(trees, 'a'*32, 'unit')
        (trees/entry['workspace_handle'][4:]/'a').write_bytes(b'finished')
    # Freeze the first controller *inside* the actual streaming import, after
    # its outer operation acquired the OS lock. The second has a fresh History.
    holder = subprocess.Popen([sys.executable, '-B', '-u', '-c', '''
import sys
from core.execution.child_workspaces import History
from core.execution.workspaces import ProjectWalk
original = ProjectWalk.__iter__
def held(self):
    print('inflight', flush=True)
    sys.stdin.buffer.read(1)
    yield from original(self)
ProjectWalk.__iter__ = held
h = History(sys.argv[1])
if sys.argv[2] == 'create': result = h.create(sys.argv[3])
else: result = h.finish(sys.argv[4], 'a'*32, idle=True)
print(result.get('base_commit') or result['result_digest'], flush=True)
''', str(h.directory), phase, str(w), str(trees)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        with ThreadPoolExecutor(1) as pool:
            ready = pool.submit(holder.stdout.readline)
            try: assert ready.result(timeout=20).strip() == b'inflight'
            except BaseException:
                holder.kill(); holder.communicate(timeout=10)
                raise
            monkeypatch.setitem(limits.SPECS['workflow.history_lock_seconds'], 'default', 10)
            second = History(h.directory)
            calls = []
            original_git = second.git
            def git(*args, **kwargs):
                calls.append(args[0]); return original_git(*args, **kwargs)
            monkeypatch.setattr(second, 'git', git)
            waiting = pool.submit(second.create, w) if phase == 'create' else pool.submit(second.finish, trees, 'a'*32, idle=True)
            with pytest.raises(TimeoutError): waiting.result(timeout=0.2)
            output, error = holder.communicate(input=b'go', timeout=20)
            assert holder.returncode == 0, error.decode('utf8', 'replace')
            result = waiting.result(timeout=15)
        assert (result.get('base_commit') or result['result_digest']) == output.strip().decode('ascii')
        assert calls == [], 'Takeover repeated the completed Git operation instead of reusing its durable receipt'
    finally:
        if holder.poll() is None:
            holder.kill(); holder.communicate(timeout=10)


def test_one_changed_file_writes_one_blob(history, monkeypatch):
    h, w, trees = history
    for index in range(300): (w/str(index)).write_bytes(b'unchanged')
    h.create(w); entry = h.tree(trees, 'a'*32, 'unit')
    (trees/entry['workspace_handle'][4:]/'10').write_bytes(b'new object')
    written = []; original = h.git
    def inspect(*args, **kwargs):
        if args[0] == 'fast-import':
            stream = kwargs['stdin']; offset = stream.tell(); body = stream.read(); stream.seek(offset)
            written.append(sum(line == b'blob' for line in body.splitlines()))
        return original(*args, **kwargs)
    monkeypatch.setattr(h, 'git', inspect)
    h.finish(trees, 'a'*32, idle=True)
    assert written == [1], 'Child result rewrote unchanged objects: ' + repr(written)


def test_apply_observes_only_changed_paths_and_journals_small_records(history, monkeypatch):
    h, w, trees = history
    for index in range(300): (w/str(index)).write_bytes(b'unchanged')
    base = h.create(w)['base_commit']; entry = h.tree(trees, 'a'*32, 'unit')
    tree = trees/entry['workspace_handle'][4:]
    for name in ['1', '2', '3']: (tree/name).write_bytes(b'new')
    h.finish(trees, 'a'*32, idle=True); h.join('unit', base)
    observed, saves = [], []; original_observe, original_save = h.observe, h.save
    def observe(root, name): observed.append(name); return original_observe(root, name)
    def save(state): saves.append(len(state.get('apply_intent', {}).get('done', []))); return original_save(state)
    monkeypatch.setattr(h, 'observe', observe); monkeypatch.setattr(h, 'save', save)
    receipt = h.apply(w)
    assert set(observed) == {'1', '2', '3'}, 'Apply walked or observed unchanged project paths: ' + repr(observed)
    assert saves == [0, 3], 'Apply rewrote its complete state after each file: ' + repr(saves)
    assert receipt['digest_kind'] == 'applied_paths/1', 'Apply receipt does not identify its path/image digest'


@pytest.mark.parametrize('replacement', ['link', 'credential-folder', 'environment'])
def test_apply_never_touches_newly_excluded_live_paths(history, replacement, tmp_path):
    h, w, trees = history
    (w/'folder').mkdir(); (w/'folder'/'file').write_bytes(b'base')
    base = h.create(w)['base_commit']; child(h, trees, 'unit', b'changed', path='folder/file'); h.join('unit', base)
    if replacement == 'link':
        target = tmp_path/'outside'; target.write_bytes(b'outside')
        (w/'folder'/'file').unlink()
        try: (w/'folder'/'file').symlink_to(target)
        except OSError:
            if sys.platform == 'linux': raise
            pytest.skip('Windows link privilege unavailable')
        expected = 'link'
    elif replacement == 'environment':
        (w/'folder'/'pyvenv.cfg').write_bytes(b'home = owner'); expected = 'dependency'
    else:
        # The same policy is applied to changed paths, not a recursive delete:
        # an owner credential beside a changed file must survive.
        (w/'folder'/'server.key').write_bytes(b'owner key'); expected = None
    receipt = h.apply(w)
    if expected:
        assert receipt['left_out'][expected]['paths'] == (['folder/file'] if replacement == 'link' else ['folder']), 'Apply did not list the live exclusion'
        assert (w/'folder'/'file').read_bytes() == (b'outside' if replacement == 'link' else b'base'), 'Apply changed an excluded live path'
    else:
        assert (w/'folder'/'server.key').read_bytes() == b'owner key', 'Apply overwrote an excluded owner credential'


def test_commit_search_is_bounded_inert_and_binary_aware(history, monkeypatch):
    h, w, _ = history
    (w/'-dash').write_bytes(b'needle\n'); (w/'binary').write_bytes(b'needle\0binary')
    commit = h.create(w)['base_commit']
    found = h.search(commit, 'needle')
    assert found == {'matches': [{'path': '-dash', 'line': 1, 'text': 'needle'}], 'truncated': False}, 'Search mishandled binary content or leading-dash paths'
    assert h.search(commit, 'absent')['matches'] == [], 'Search invented a match'
    assert h.search(commit, 'needle', 'a*')['matches'] == [], 'Search ignored its filename glob'
    assert h.search(commit, '; touch PWNED ;')['matches'] == [], 'Shell-like pattern was not passed literally as an argument'
    assert not (h.directory/'PWNED').exists(), 'Reviewer search executed pattern text'
    original = h.git
    def timeout(*args, **kwargs):
        if args[0] == 'grep':
            assert kwargs['timeout'] == 30, 'Reviewer search has no registered timeout'
            raise subprocess.TimeoutExpired('git', kwargs['timeout'])
        return original(*args, **kwargs)
    monkeypatch.setattr(h, 'git', timeout)
    with pytest.raises(ExecutionError) as error: h.search(commit, 'needle')
    assert error.value.code == 'search_timeout', 'Search timeout was not a bounded domain error'


def test_freeze_hidden_files_caches_and_own_bounds(history):
    from core.execution.workspaces import snapshot
    _, w, _ = history
    target = w/'.github/workflows/ci.yml'; target.parent.mkdir(parents=True); target.write_bytes(b'ci')
    (w/'.pytest_cache').mkdir(); (w/'.pytest_cache'/'data').write_bytes(b'cache')
    frozen = snapshot(w, leave_out=True)
    assert '.github/workflows/ci.yml' in {i['path'] for i in frozen['manifest']}, 'Freeze still refuses ordinary hidden project files'
    assert frozen['left_out']['dependency']['paths'] == ['.pytest_cache'], 'Freeze silently omitted its cache'
    with pytest.raises(ExecutionError) as error: snapshot(w, leave_out=True, max_bytes=1)
    assert error.value.code == 'snapshot_too_large', 'Freeze lost its independent byte bound'
    with pytest.raises(ExecutionError) as error: snapshot(w, leave_out=True, max_file=1)
    assert error.value.code == 'snapshot_too_large', 'Freeze lost its independent one-file bound'


def test_review_evidence_reads_only_changed_file_and_counts_unchanged(history, monkeypatch):
    from core.execution.workflow_controller import WorkflowController
    h, w, trees = history
    for index in range(299): (w/str(index)).write_bytes(b'unchanged')
    base = h.create(w)['base_commit']; result = child(h, trees, 'unit', b'changed')
    read = []; original = h.blobs
    def inspected(objects):
        objects = list(objects); read.extend(objects); return original(objects)
    monkeypatch.setattr(h, 'blobs', inspected)
    controller = WorkflowController.__new__(WorkflowController); controller.history = lambda r: h
    evidence = controller.commit_review_input({}, dict(kind='commit', digest=result['result_digest']), dict(kind='commit', digest=base), 10000)
    assert [i['path'] for i in evidence['files']] == ['a'], 'Review named unchanged project paths'
    assert evidence['unchanged_files'] == 299, 'Review omitted the unchanged-file count'
    assert len(read) == 1, 'Review loaded content beyond its one changed file'


@pytest.mark.parametrize('kind', ['link', 'environment', 'too_large'])
def test_child_exclusion_is_never_interpreted_as_owner_deletion(history, monkeypatch, kind):
    import core.execution.child_workspaces as module
    h, w, trees = history
    target = w/'folder'/'kept'; target.parent.mkdir(); target.write_bytes(b'owner original')
    base = h.create(w)['base_commit']; entry = h.tree(trees, 'a'*32, 'unit')
    tree = trees/entry['workspace_handle'][4:]
    if kind == 'link':
        (tree/'folder'/'kept').unlink()
        try: (tree/'folder'/'kept').symlink_to(tree/'a')
        except OSError:
            if sys.platform == 'linux': raise
            pytest.skip('Windows link privilege unavailable')
    elif kind == 'environment':
        (tree/'folder'/'pyvenv.cfg').write_bytes(b'home = local')
    else:
        original = module.value
        monkeypatch.setattr(module, 'value', lambda key: 16 if key == 'workflow.import_file_bytes' else original(key))
        (tree/'folder'/'kept').write_bytes(b'x'*17)
    result = h.finish(trees, 'a'*32, idle=True)
    assert 'folder/kept' not in {i['path'] for i in h.entries(result['result_digest'])}, 'Excluded child path was committed'
    h.join('unit', base); receipt = h.apply(w)
    assert target.read_bytes() == b'owner original', 'Child exclusion was applied as a deletion in the owner folder'
    assert receipt['paths_total'] == 0, 'Apply counted an excluded deletion as an applied change'
    resumed = h.tree(trees, 'b'*32, 'later')
    later = trees/resumed['workspace_handle'][4:]; recreated = later/'folder'/'kept'
    recreated.parent.mkdir(parents=True, exist_ok=True); recreated.write_bytes(b'recreated')
    next_result = h.finish(trees, 'b'*32, idle=True)
    assert 'folder/kept' not in {i['path'] for i in h.entries(next_result['result_digest'])}, 'Later child reintroduced a path left out on its accepted ancestry'


@pytest.mark.skipif(sys.platform != 'linux', reason='Linux root link and metadata-only special-entry gates')
def test_root_link_refuses_and_device_entries_are_not_opened(history, tmp_path, monkeypatch):
    import core.execution.workspaces as walks
    from types import SimpleNamespace
    _, w, _ = history
    alias = tmp_path/'alias'; alias.symlink_to(w, target_is_directory=True)
    with pytest.raises(ExecutionError) as refusal: imported(alias, streaming=False)
    assert refusal.value.code == 'not_found', 'A linked workspace root was admitted'
    original = walks.leave_out_kind
    def different_device(name, info, device):
        if name == 'a': return original(name, SimpleNamespace(st_mode=info.st_mode, st_dev=device+1, st_nlink=1), device)
        return original(name, info, device)
    monkeypatch.setattr(walks, 'leave_out_kind', different_device)
    frozen = imported(w, streaming=False)
    assert frozen['left_out']['link']['paths'] == ['a'], 'Cross-device entry was followed or not listed'
    assert not frozen['manifest'], 'Cross-device entry entered retained content'


def test_all_left_out_names_are_protected_beyond_display_limit(history, monkeypatch):
    import core.execution.limits as limits
    h, w, trees = history
    original = limits.value
    monkeypatch.setattr(limits, 'value', lambda key: 1 if key == 'workflow.changed_paths' else original(key))
    for name in ['one', 'two']:
        (w/name).mkdir(); (w/name/'kept').write_bytes(b'owner')
    base = h.create(w)['base_commit']; entry = h.tree(trees, 'a'*32, 'unit')
    tree = trees/entry['workspace_handle'][4:]
    for name in ['one', 'two']: (tree/name/'pyvenv.cfg').write_bytes(b'home = child')
    result = h.finish(trees, 'a'*32, idle=True)
    assert result['left_out']['dependency']['count'] == 2, 'Left-out count was capped with the display list'
    assert result['left_out']['dependency']['paths'] == ['one'], 'Left-out display limit was not enforced'
    h.join('unit', base); receipt = h.apply(w)
    assert (w/'two'/'kept').read_bytes() == b'owner', 'A nondisplayed child exclusion deleted owner data'
    assert receipt['left_out']['dependency']['count'] == 2, 'Apply lost nondisplayed protected folders'
    later = h.tree(trees, 'b'*32, 'later'); tree = trees/later['workspace_handle'][4:]
    (tree/'two').mkdir(); (tree/'two'/'kept').write_bytes(b'recreated')
    finished = h.finish(trees, 'b'*32, idle=True)
    assert 'two/kept' not in {i['path'] for i in h.entries(finished['result_digest'])}, 'A nondisplayed omitted path was reintroduced into history'


def test_search_deadline_covers_output_consumption(history, monkeypatch):
    import core.execution.child_workspaces as module
    h, w, _ = history
    commit = h.create(w)['base_commit']
    ticks = iter([0, 31])
    monkeypatch.setattr(module.time, 'monotonic', lambda: next(ticks))
    with pytest.raises(ExecutionError) as error: h.search(commit, 'base')
    assert error.value.code == 'search_timeout', 'Search deadline did not cover consuming/filtering Git output'


def test_review_evidence_is_diff_first(history):
    """FB F3: a modified file arrives as a unified diff; only small files also carry full content."""
    from core.execution.workflow_controller import WorkflowController
    h, w, trees = history
    lines = [f'line {n}' for n in range(1, 1001)]
    (w/'big.txt').write_bytes(('\n'.join(lines) + '\n').encode())
    base = h.create(w)['base_commit']
    lines[499] = 'line 500 changed'
    result = child(h, trees, 'unit', ('\n'.join(lines) + '\n').encode(), path='big.txt')
    controller = WorkflowController.__new__(WorkflowController); controller.history = lambda r: h
    evidence = controller.commit_review_input({}, dict(kind='commit', digest=result['result_digest']),
                                              dict(kind='commit', digest=base), 100000)
    entry = evidence['files'][0]
    assert entry['path'] == 'big.txt' and 'content' not in entry, 'Large modified file was sent whole'
    assert '-line 500\n+line 500 changed' in entry['diff'] and (entry['added'], entry['removed']) == (1, 1)
    assert len(entry['diff']) < 1000 and 'unified diff' in evidence['instruction']
