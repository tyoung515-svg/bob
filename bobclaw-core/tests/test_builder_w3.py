"""Local Builder regressions for the third server pass."""
import json

import pytest

from core.builder import files, versions
from core.builder.display import restore_lines
from core.builder.summary import summary
from core.portal_resources import ResourceError, relative_parts
from core.worker.builder_runner import execute
from test_builder_versions import project


def test_b5_only_destructive_operands(tmp_path, monkeypatch):
    monkeypatch.setattr(versions, 'MAX_FILE', 10)
    folder = tmp_path/'Videos'
    folder.mkdir()
    (folder/'Party.mp4').write_bytes(b'x'*15)
    (folder/'small.mp4').touch()
    (tmp_path/'alias').symlink_to(folder)
    for command in ('rm -r Videos', 'mv Videos Archive', 'rm Videos/*.mp4',
                    'find Videos -size +10c -delete', r'find Videos -exec rm {} \;',
                    'echo x >Videos/Party.mp4', 'cat note && rm Videos/Party.mp4'):
        warning = versions.command_warning(tmp_path, command, '')
        assert warning and 'Videos/Party.mp4' in warning and 'small' not in warning
    for command in ('cat Videos/Party.mp4', 'cp Videos/Party.mp4 saved', 'find Videos -print',
                    'cat Videos/Party.mp4 > copy', 'rm alias/*.mp4', 'cd Videos && ls', 'mv note Videos/',
                    'echo rm Videos/Party.mp4', 'make 2>&1', 'cd .. && rm Party.mp4'):
        assert not versions.command_warning(tmp_path, command, '')
    hidden = tmp_path/'.hidden'
    hidden.mkdir()
    (hidden/'note.txt').touch()
    assert '.hidden/note.txt' in versions.command_warning(tmp_path, 'rm .hidden/*.txt', '')
    for i in range(10):
        (folder/f'{i}.mp4').write_bytes(b'x'*15)
    warning = versions.command_warning(tmp_path, 'rm *.mp4', 'Videos')
    assert warning.count('.mp4') == 5 and 'and 6 more' in warning


def test_b5_commands_as_models_write_them(tmp_path, monkeypatch):
    monkeypatch.setattr(versions, 'MAX_FILE', 10)
    (tmp_path/'งาน').mkdir()
    for name in ('วันเกิด.mp4', 'a#b.mp4', 'งาน/Trip.mp4'):
        (tmp_path/name).write_bytes(b'x'*15)
    (tmp_path/'new.mp4').touch()
    warned = lambda command: versions.command_warning(tmp_path, command, '') or ''
    for command, name in {
            'rm วันเกิด.mp4':'วันเกิด.mp4', 'rm -- a#b.mp4':'a#b.mp4', 'cd งาน && rm Trip.mp4':'งาน/Trip.mp4',
            '(cd งาน; ls); rm a#b.mp4':'a#b.mp4', 'sudo rm วันเกิด.mp4':'วันเกิด.mp4', 'cp new.mp4 วันเกิด.mp4':'วันเกิด.mp4',
            'cp x/Trip.mp4 งาน/':'งาน/Trip.mp4', 'git rm -f a#b.mp4':'a#b.mp4', 'if true; then unlink a#b.mp4; fi':'a#b.mp4',
            'ls\nrm a#b.mp4 2>/dev/null':'a#b.mp4', 'make &> a#b.mp4':'a#b.mp4'}.items():
        assert warned(command) == f'No copy of {name} is kept. If this deletes it, it is gone.', command
    # What is removed cannot be told from the text: everything without a copy is named.
    for command in ('rm "$PWD/x"', "bash -c 'rm x'", 'for f in *.mp4; do rm "$f"; done', 'cd "$DIR" && rm x',
                    "find . -name '*.mp4' | xargs rm", 'rm {a,b}.mp4', "rm x # don't", 'git clean -fd'):
        assert all(name in warned(command) for name in ('วันเกิด.mp4', 'a#b.mp4', 'งาน/Trip.mp4')), command


def test_b6_hidden_folder_fingerprint(project):
    root, history = project
    hidden = root/'.hiddenfolder'
    hidden.mkdir()
    note = hidden/'note'
    note.write_text('x')
    (root/'visible').touch()
    (hidden/'alias').symlink_to(root/'visible')
    (root/'.venv').mkdir()
    ref, _ = history.capture(root)
    (root/'.venv/cache').touch()
    assert history.preview(root, ref)['cannot_restore'] == []
    note.write_text('changed')
    for _ in range(2):
        result = history.preview(root, ref)
        assert 'Cannot check: .hiddenfolder (changed since, no copy)' in restore_lines(result)
        assert 'Nothing to change' not in str(restore_lines(result))
        note.unlink(missing_ok=True)


@pytest.mark.parametrize('name', ['50%.txt', 'Bills: March.txt', r'Rent\2026.txt'])
def test_b7_literal_builder_names(tmp_path, name):
    path = 'Money:/'+name
    with pytest.raises(ResourceError):
        relative_parts(path)
    def run(operation, **args):
        return execute(dict(operation=operation, args=dict(path=path, **args)), tmp_path)
    run('fs_write', content='one')
    assert files.listing(tmp_path,'Money:')['items'] == [name]
    assert files.read(tmp_path,path)[0] == b'one'
    run('fs_edit',old='one',new='two')
    assert files.search(tmp_path,'two')['matches'][0]['path'] == path
    assert files.preview(tmp_path,path)['size'] == 3
    preimage, _ = files.deletion(tmp_path,path)
    assert run('fs_delete',_preimage=preimage)['deleted']


def test_b17d_binary_search(tmp_path):
    (tmp_path/'photo').write_bytes(b'\xff\x00x1')
    (tmp_path/'doc').write_bytes(b'x1\x00')
    (tmp_path/'text').write_text('ไทย x1')
    result = files.search(tmp_path,'x1')
    assert [m['path'] for m in result['matches']] == ['text']
    assert '2' in result['note'] and 'text' in result['note']


@pytest.mark.parametrize('status,line', [
    ('denied','You said no, so nothing was changed.'),
    ('expired','The card expired, so nothing was changed.')])
def test_b13_whole_reply(status, line):
    last = ('fs_delete', json.dumps(dict(status=status,path='folder/Trip.jpg',end_turn=True)))
    assert summary([last]) == line
    earlier = [('fs_write','{"path":"a/hello.txt","status":"completed"}')]
    earlier += [('fs_read','{"path":"notes.md"}')]*10
    result = summary(earlier + [last])
    assert 'Changed hello.txt' in result and 'Trip.jpg' in result
    assert 'nothing was changed' not in result and 'fs_' not in result


def test_b7_list_reports_unusable_names(tmp_path):
    (tmp_path/'.private').touch()
    for i in range(3):
        (tmp_path/f'control\t{i}').touch()
    result = files.listing(tmp_path)
    assert not result['items']
    assert result['note']=='3 files with special names are not shown.'


def test_b17_search_reads_older_encodings_and_skips_binary(tmp_path):
    (tmp_path/'old.txt').write_bytes('café total'.encode('latin-1'))
    (tmp_path/'log.txt').write_text('\x1b[32mtotal\x1b[0m')
    (tmp_path/'photo.jpg').write_bytes(b'\xff\xd8\x00\x00total')
    result = files.search(tmp_path, 'total')
    assert sorted(m['path'] for m in result['matches']) == ['log.txt', 'old.txt']
    assert result['note'] == 'Skipped 1 files that are not text.'


def test_b5_exact_names_and_history(tmp_path, monkeypatch):
    monkeypatch.setattr(versions, 'MAX_FILE', 8)
    for name in ('Videos/Holiday [1080p].mp4', 'Videos/Party.mp4', '.github/workflows/deploy.yml',
                 '.claude/skills/letters/a.md', 'credentials/bank/login.txt', '.git/config', 'sub/.git/config',
                 '.venv/lib/x.py', 'node_modules/a.js'):
        path = tmp_path/name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('0123456789')
    warned = lambda command: versions.command_warning(tmp_path, command, '') or ''
    for command, name in (
            ('rm "Videos/Holiday [1080p].mp4"', 'Holiday [1080p].mp4'),
            (r'rm Videos/Holiday\ \[1080p\].mp4', 'Holiday [1080p].mp4'),
            ('rm .github/workflows/deploy.yml', 'deploy.yml'),
            ('rm -r .claude/skills/letters', '.claude/skills/letters'),
            ('rm .claude/skills/letters/*.md', 'a.md'),
            ('rm credentials/bank/login.txt', 'login.txt'),
            ('rm -rf .git && git init', '.git'), ('rm -rf .git/*', '.git'), ('rm -rf sub', 'sub/.git'),
            ('rm -f \\\n  Videos/Party.mp4', 'Party.mp4'), ('rm \\\n  Videos/P*.mp4', 'Party.mp4'),
            ('cd Videos && echo $(date) && rm Party.mp4', 'Party.mp4'),
            ("bash <<'EOF'\nrm Videos/Party.mp4\nEOF", 'Party.mp4'),
            ("cat > a.txt <<'EOF'\ntext\nEOF\nrm Videos/Party.mp4", 'Party.mp4'),
            ('echo $((1<<3))\nrm Videos/Party.mp4', 'Party.mp4')):
        assert name in warned(command), command
    for command in ('rm -rf .venv node_modules', 'rm -f .git/index.lock', 'rm .venv/lib/x.py',
                    'find . -name __pycache__ -exec rm -rf {} +',
                    'find . -name "*.pyc" -o -name .pytest_cache -delete',
                    "cat > app.js <<'EOF'\nconst add = (a, b) => {\n  return a + b;\n};\nEOF",
                    "cat > App.jsx <<'EOF'\nexport default ({t}) => <h1>{t}</h1>;\nEOF",
                    "cat > notes.txt <<'EOF'\nDon't forget: rm old photos\nEOF",
                    'cat > README.md <<EOF\nrm -rf Videos\nEOF',
                    "cat > run.sh <<-'EOF'\n\trm -f \"$OUT\"\n\tEOF"):
        assert not warned(command), command


def test_b5_exact_name_in_a_very_large_folder(tmp_path, monkeypatch):
    monkeypatch.setattr(versions, 'MAX_FILE', 8)
    whole = versions.coverage
    monkeypatch.setattr(versions, 'coverage', lambda root, limit=None: whole(root, limit=5))
    for number in range(1100):
        (tmp_path/f'{number}.txt').touch()
    (tmp_path/'Birthday.mp4').write_text('0123456789')
    assert 'Birthday.mp4' in versions.command_warning(tmp_path, 'rm Birthday.mp4', '')


def test_b6_a_lost_file_is_never_hidden_by_folders(project):
    from core.builder.display import missing_lines
    root, history = project
    for name in ('.a', '.b', '.c', '.d', '.e', '.f', '.kotlin'):
        (root/name).mkdir()
    big = root/'Birthday.mp4'
    with big.open('wb') as stream:
        stream.truncate(versions.MAX_FILE + 1)
    saved, _ = history.capture(root)
    big.unlink()
    for name in ('.a', '.b', '.c', '.d', '.e', '.f', '.kotlin'):
        (root/name/'new').touch()
    lines = missing_lines(history.preview(root, saved))
    assert lines[0].startswith('Cannot come back: Birthday.mp4 (') and 'more' not in lines[0]
    assert lines[1].startswith('Cannot check: .a (') and lines[1].endswith(' and 1 more')
    assert '.kotlin' not in ' '.join(lines)


@pytest.mark.parametrize('name', ['skill_view', 'bob_guide', 'get_server_time', 'web_search'])
def test_b13_steps_that_only_look(name):
    from core.builder.summary import summary
    denied = json.dumps({'status':'denied', 'path':'Trip.jpg'})
    assert summary([(name, '{"ok":true}'), ('fs_delete', denied)]) == 'You said no, so nothing was changed.'
    assert summary([('unknown_tool', '{"ok":true}'), ('fs_delete', denied)]).startswith('An earlier step may')
    assert summary([('fs_delete', denied)], waiting=True) == 'You said no, so I did not delete Trip.jpg.'


def test_b17g_order_of_copies_around_a_broken_going_back():
    from core.builder.store import first_change, interrupted_last
    row = lambda name: dict(id=name, summary='fs_write', path=name, turn_id=name)
    broken = {'execution_state':'unknown', 'requests':0}
    done = {'execution_state':'completed', 'requests':1}
    order = lambda names, undone: [r['id'] for r in interrupted_last([row(n) for n in names], undone)]
    # Newest first: "own" was made before the going back that broke off, "mix" after it.
    assert order(['own', 'old'], {'own':broken}) == ['old', 'own']
    assert order(['mix', 'own', 'old'], {'own':broken}) == ['old', 'own', 'mix']
    assert order(['mix', 'own', 'old'], {'own':broken, 'mix':done}) == ['own', 'old', 'mix']
    assert order(['new', 'mix', 'own', 'old'], {'own':broken}) == ['new', 'old', 'own', 'mix']
    assert order(['own', 'old'], {'own':{'execution_state':'failed', 'requests':0}}) == ['own', 'old']
    labels = {r['id']:first_change(r) for r in interrupted_last([row(n) for n in ('mix', 'own', 'old')], {'own':broken})}
    assert labels == {'mix':'Half-way state, made while going back was interrupted',
                      'own':'Everything as it was before going back', 'old':'Write old'}


def test_w6_only_reads_and_one_uncertain_step():
    denied = ('shell_run', '{"status":"denied"}')
    reads = 'ask_operator get_server_time memory_recall web_fetch web_search fs_read fs_list fs_search checkpoint_list projects_list project_read project_files_search work_read work_catalog look_read wake_timer_list calc result_read'
    earlier = [(name, 'result') for name in reads.split()]
    assert summary(earlier + [denied]) == 'You said no, so nothing was changed.'
    uncertain = [('unknown_tool', '{}')] * 22
    assert summary(uncertain + [denied]).count('An earlier step may have made changes.') == 1


def test_w6_changes_outside_the_project():
    earlier = [('memory_save', 'Saved to long-term memory. event_id=example fact=stored'),
               ('work_change', json.dumps(dict(done=True, kind='task', summary='Added Buy basil.'))),
               ('work_change', json.dumps(dict(done=True, kind='calendar', summary='Changed Lunch.')))]
    for tail in ([], [('shell_run', '{"status":"expired"}')]):
        text = summary(earlier + tail)
        assert 'Saved a memory.' in text and 'In your tasks, I added Buy basil.' in text
        assert 'On your calendar, I changed Lunch.' in text and 'may have made changes' not in text
        assert 'event_id' not in text and 'work_change' not in text


@pytest.mark.parametrize('applied', [0, 1])
def test_w6_incomplete_restore_in_summary_and_note(applied):
    from core.execution.parking import _approval_note
    detail = 'Cannot check: .hidden (changed since, no copy).'
    result = dict(status='completed', restored=False, applied=applied, detail=detail)
    receipts = [('checkpoint_restore', json.dumps(result))]
    note, _ = _approval_note(dict(summary='checkpoint_restore', detail={}, state='allowed',
                                  execution_state='completed', result=result), 'allowed')
    for text in (summary(receipts), summary(receipts + [('fs_delete', '{"status":"denied"}')]), note):
        assert detail in text and 'Went back' not in text
        assert ('Nothing could be brought back' if not applied else 'Only some') in text
