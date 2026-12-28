"""Local regressions for the family project round trip."""
import json
import os
import tempfile

import pytest

from core.builder import files, versions
from core.execution import workspaces
from core.execution.models import ExecutionError
from core.portal_resources import ResourceError, relative_parts
from test_builder_versions import project, apply


def test_w1_01_compare_omissions_without_reading_links(project):
    root, history = project
    (root/'.folder').mkdir()
    (root/'.hidden').write_text('was')
    (root/'link').symlink_to('nowhere')
    (root/'shared').touch()
    os.link(root/'shared',root/'other')
    (root/'node_modules').mkdir()
    ref, _ = history.capture(root)
    (root/'node_modules').rmdir()
    (root/'.folder').rmdir()
    (root/'.hidden').write_text('now changed')
    (root/'link').unlink()
    (root/'link').symlink_to('another')
    (root/'shared').unlink()
    problems = history.preview(root,ref)['cannot_restore']
    assert len(problems) == 4
    assert any('link (changed' in p for p in problems)
    assert any('.folder (deleted' in p for p in problems)
    assert any('.hidden' in p and 'changed since' in p for p in problems)
    assert any('shared' in p and 'deleted' in p for p in problems)


def test_w1_03_literal_names_and_controls(project):
    root, history = project
    names = ['Budget 50%.xlsx', 'photo:2026', r'one\two']
    for name in names:
        with pytest.raises(ResourceError):
            relative_parts(name)
        (root/name).write_bytes(b'old')
    ref, saved = history.capture(root)
    assert set(saved['entries']) == set(names)
    for name in names:
        (root/name).unlink()
    _, current = history.capture(root)
    with tempfile.TemporaryFile() as spool:
        for batch in history.prepare(ref,current,None,spool).batches(spool):
            assert not apply(root,batch)['skipped']
    assert all((root/name).read_bytes()==b'old' for name in names)
    for bad in ('/file','a//b','../file','a/./b','tab\t','a\nb','hidden/.env','secrets/key'):
        with pytest.raises((ResourceError,ExecutionError)):
            versions.parts(bad)


def test_w1_07_search_keeps_matches(tmp_path):
    for i in range(2050):
        (tmp_path/str(i)).touch()
    (tmp_path/'bad.py').symlink_to('ok.py')
    (tmp_path/'shared.py').touch()
    os.link(tmp_path/'shared.py',tmp_path/'other')
    with (tmp_path/'large.py').open('wb') as f:
        f.truncate(70*1024**2)
    (tmp_path/'node_modules').mkdir()
    (tmp_path/'node_modules/x.py').write_text('hello')
    (tmp_path/'ok.py').write_text('hello')
    result = files.search(tmp_path,'hello','*.py')
    assert [x['path'] for x in result['matches']] == ['ok.py']
    assert not result['truncated'] and 'Skipped' in result['note']
    (tmp_path/'ok.py').write_text('hello\n'*111)
    limited = files.search(tmp_path,'hello','*.py')
    assert len(limited['matches']) == 100 and limited['truncated'] and 'limit' in limited['note']


def test_w1_08_workflow_omits_only_when_checks_do_not_need_bytes(tmp_path):
    (tmp_path/'photo.jpg').write_bytes(b'x' * (8*1024**2))
    with (tmp_path/'Birthday.mp4').open('wb') as f:
        f.truncate(70*1024**2)
    frozen = workspaces.workflow_snapshot(tmp_path,None,[])
    assert frozen['left_out']['too_large']['paths']==['Birthday.mp4']
    assert frozen['manifest'][0]['path']=='photo.jpg'
    with pytest.raises(ExecutionError) as exc:
        workspaces.workflow_snapshot(tmp_path,None,['check'])
    assert 'Birthday.mp4 (70 MB)' in exc.value.detail
    with pytest.raises(ExecutionError):
        workspaces.snapshot(tmp_path)


def test_w1_09_gate_title_and_names():
    from core.execution import attention
    files = [{'operation':op,'path':op+'.txt'} for op in ('replace','create','delete')]
    facts = attention.gate_facts([{'changed_files':files}])
    card = attention.describe('gate',{'prompt':'Is it tidy?', 'file_changes':facts})
    assert card['title']=='Is it tidy?'
    assert {f['label']:f['value'] for f in card['facts']} == {
        'Changed':'replace.txt','Added':'create.txt','Deleted':'delete.txt'}


def test_w1_10_clean_index_snippets(tmp_path,monkeypatch):
    from core.context import store
    monkeypatch.setattr(store, 'db_path', lambda:str(tmp_path/'index.db'))
    block = '```bob-builder-approval\n{"display":{"title":"Edit Trip.md"}}\n```'
    store.record_history('a','me',[dict(id='one',content=block)])
    assert store.search('a','me','Trip')[0]['snippet']=='Waiting for you: Edit Trip.md'
    assert store.find_conversations('me','b','Trip')[0]['snippet']=='Waiting for you: Edit Trip.md'
    assert store.list_messages('a','me')[0]['content']==block


def test_w1_13_read_handles_survive_edits(tmp_path,monkeypatch):
    from core.tools import results
    monkeypatch.setenv('BOB_LANE_ROOT',str(tmp_path))
    ledger = results.Ledger()
    for i in range(60):
        path = {'path':f'note {i:02}.md'}
        data = json.dumps({'content':f'old {i}'})
        ledger.add('fs_read',path,True,data,data)
        ledger.add('fs_edit' if i else 'fs_delete',path,True,'ok','ok')
    ledger.add('fs_read',{'path':'note 00.md'},True,'new','new')
    text = ledger.render(can_page=True)
    assert 'read note 00.md to note 59.md' in text and len(text)<=2000
    assert [json.loads(results.load(h))['content'] for h in results.HANDLE.findall(text)] == [
        f'old {i}' for i in range(60)]
    assert not results.HANDLE.search(ledger.render(can_page=False))


def test_w1_01_what_tools_keep_is_never_missed(project):
    root, history = project
    for name in ('.bob-checked-edit.json','.DS_Store'):
        (root/name).write_text('1')
    (root/'a').write_text('one')
    ref, _ = history.capture(root)
    for name in ('.bob-checked-edit.json','.DS_Store'):
        (root/name).write_text('something longer')
    assert history.preview(root, ref)['cannot_restore'] == []
