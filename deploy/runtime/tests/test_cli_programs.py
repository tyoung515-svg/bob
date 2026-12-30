"""`bob-runtime cli` with made-up publishers and programs; nothing is installed."""
import hashlib
import io
import json
import os
from pathlib import Path
import runpy
import sys
import tarfile

import httpx
import pytest

ROOT = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(ROOT / 'deploy/runtime/lib'), str(ROOT / 'bobclaw-core')]
import cli_programs as cli
from core.worker import programs

CLAUDE = '''#!/usr/bin/env python3
import json, sys
words = sys.argv[1:]
if words == ['--version']: print('{version} (Claude Code)')
elif words == ['--help']: print('{flags}')
elif words == ['auth', 'login', '--help']: print('--claudeai')
else:
    sys.stdin.read()
    print(json.dumps({{'type': 'system'}}))
    print(json.dumps({{'type': 'control_response', 'response': {{'response': {{'models': [
        {{'value': 'default', 'resolvedModel': 'claude-opus-9'}}, {{'value': 'opus', 'resolvedModel': 'claude-opus-9'}},
        {{'value': 'sonnet', 'resolvedModel': 'claude-sonnet-9'}}]}}}}}}))
'''
CODEX = '''#!/usr/bin/env python3
import json, sys
words = sys.argv[1:]
if words == ['--version']: print('codex-cli {version}')
elif words == ['exec', '--help']: print('{flags}')
elif words == ['login', '--help']: print('--device-auth --with-api-key')
elif words[:3] == ['mcp', 'list', '--json']: print(json.dumps([{{'name': 'bob'}}]))
else: sys.exit(2)
'''


def program(name, version, flags=None):
    flags = ' '.join(w for w in cli.sample(name) if w.startswith('-')) if flags is None else flags
    return (CLAUDE if name == 'claude' else CODEX).format(version=version, flags=flags).encode()


def packed(name, data):
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode='w:gz') as archive:
        info = tarfile.TarInfo(name)
        info.size, info.mode = len(data), 0o755
        archive.addfile(info, io.BytesIO(data))
    return out.getvalue()


@pytest.fixture
def box(tmp_path, monkeypatch):
    """A machine with an image's own programs, and a publisher this test controls."""
    bin = tmp_path / 'bin'
    bin.mkdir()
    old = {'claude': '2.0.0', 'codex': '0.1.0'}
    pins = {}
    for name, version in old.items():
        path = bin / name
        path.write_bytes(program(name, version))
        path.chmod(0o755)
        pins[name] = {**programs.pinned(name), 'version': version, 'path': str(path), 'bytes': path.stat().st_size}
    monkeypatch.setattr(programs, 'pinned', pins.__getitem__)
    monkeypatch.setattr(programs, 'STORE', tmp_path / 'store')
    monkeypatch.setattr(programs, 'root_json', lambda path: json.loads(path.read_text()))
    monkeypatch.setattr(cli, 'as_nobody', dict)
    monkeypatch.setattr(cli, 'PROC', tmp_path / 'proc')
    monkeypatch.setattr(cli, 'IDLE_SECONDS', 0)
    served = {}
    asked = []

    def publish(name, version, data=None, checksum=None):
        data = program(name, version) if data is None else data
        if name == 'claude':
            digest = checksum or hashlib.sha256(data).hexdigest()
            served[cli.NEWEST['claude']] = version.encode()
            served[f'{cli.CLAUDE}{version}/manifest.json'] = json.dumps(
                {'version': version, 'platforms': {'linux-x64': {'checksum': digest}}}).encode()
            served[f'{cli.CLAUDE}{version}/linux-x64/claude'] = data
            return
        assets = []
        for file, content in (('codex', data), ('codex-code-mode-host', b'host')):
            archive = packed(file + cli.PLATFORM, content)
            served[f'{cli.CODEX}rust-v{version}/{file}{cli.PLATFORM}.tar.gz'] = archive
            assets.append({'name': f'{file}{cli.PLATFORM}.tar.gz',
                           'digest': 'sha256:' + (checksum or hashlib.sha256(archive).hexdigest())})
        served[cli.NEWEST['codex']] = json.dumps({'tag_name': 'rust-v' + version, 'prerelease': False,
                                                  'draft': False, 'assets': assets}).encode()

    def answer(request):
        asked.append(str(request.url))
        return httpx.Response(200, content=served[str(request.url)]) if str(request.url) in served else httpx.Response(404)
    monkeypatch.setattr(cli, 'TRANSPORT', httpx.MockTransport(answer))
    return bin, publish, tmp_path, asked


@pytest.mark.parametrize('name,old,new', [('claude', '2.0.0', '2.1.0'), ('codex', '0.1.0', '0.2.0')])
def test_update_switches_and_undo_goes_back(box, name, old, new):
    bin, publish, _, asked = box
    before = (bin / name).read_bytes()
    publish(name, new)
    assert cli.update(name) == {'ok': True, 'program': name, 'changed': True, 'from': old, 'to': new}
    assert all(url.startswith((cli.CLAUDE, cli.CODEX, cli.NEWEST['codex'])) for url in asked)
    assert (bin / name).is_symlink() and programs.installed(name)['version'] == new
    if name == 'claude':
        assert programs.claude_choices()[1]['exact'] == 'claude-opus-9' and 'claude-sonnet-9' in programs.claude_names()
    else:
        assert (bin / name).resolve().with_name('codex-code-mode-host').read_bytes() == b'host'
    assert cli.update(name)['changed'] is False
    assert cli.status()['programs'][name] == {'installed': new, 'newest': new, 'previous': old}
    assert cli.undo(name) == {'ok': True, 'program': name, 'changed': True, 'from': new, 'to': old}
    assert (bin / name).read_bytes() == before and programs.installed(name)['version'] == old
    # Undo of the undo is the newer one again.
    assert cli.undo(name)['to'] == new


def test_only_the_current_and_the_previous_program_are_kept(box):
    _, publish, tmp_path, _ = box
    for version in ('2.1.0', '2.2.0', '2.3.0'):
        publish('claude', version)
        cli.update('claude')
    assert sorted(p.name for p in (tmp_path / 'store/claude').iterdir()) == ['2.2.0', '2.3.0', 'current', 'previous']


@pytest.mark.parametrize('name', ['claude', 'codex'])
@pytest.mark.parametrize('code', ['checksum_mismatch', 'contract_changed', 'publisher_unreachable', 'program_busy'])
def test_a_refused_program_leaves_the_old_one(box, name, code):
    bin, publish, tmp_path, _ = box
    before = (bin / name).read_bytes()
    new = '9.0.0'
    if code == 'checksum_mismatch':
        publish(name, new, checksum='0' * 64)
    elif code == 'contract_changed':
        publish(name, new, program(name, new, flags='--other'))
    elif code == 'program_busy':
        publish(name, new)
        (tmp_path / 'proc/12').mkdir(parents=True)
        (tmp_path / 'proc/12/exe').symlink_to(bin / name)
    with pytest.raises(cli.Refused) as refused:
        cli.update(name)
    assert refused.value.code == code
    assert not (bin / name).is_symlink() and (bin / name).read_bytes() == before
    assert not list((tmp_path / 'store').glob(f'{name}/.new-*'))


def test_a_program_that_lies_about_its_version_or_names_is_refused(box):
    _, publish, _, _ = box
    publish('claude', '9.0.0', program('claude', '8.0.0'))
    with pytest.raises(cli.Refused, match='does not accept'):
        cli.update('claude')
    for old, new in ((b"'value': 'sonnet'", b"'value': 'other'"), (b"{'type': 'system'}", b"7"),
                     (b"    print(json.dumps({'type': 'system'}))", b"    print('Welcome!')"), (b"'models'", b"'names'")):
        changed = program('claude', '9.0.0').replace(old, new)
        assert changed != program('claude', '9.0.0')
        publish('claude', '9.0.0', changed)
        with pytest.raises(cli.Refused, match='does not accept'):
            cli.update('claude')


def test_undo_needs_an_untouched_earlier_program(box):
    _, publish, tmp_path, _ = box
    with pytest.raises(cli.Refused, match='no earlier version'):
        cli.undo('claude')
    publish('claude', '2.1.0')
    cli.update('claude')
    (tmp_path / 'store/claude/2.0.0/claude').write_text('changed')
    with pytest.raises(cli.Refused, match='no earlier version'):
        cli.undo('claude')


def bob_update(box, monkeypatch, version):
    """What a Bob update does: its own program takes the place of whatever was there."""
    path = box[0] / 'claude'
    path.unlink()
    path.write_bytes(program('claude', version))
    path.chmod(0o755)
    pin = {**programs.pinned('claude'), 'version': version, 'bytes': path.stat().st_size}
    monkeypatch.setattr(programs, 'pinned', lambda name: pin)
    monkeypatch.setattr(programs, 'LABELS', {'claude': 'Claude Code'})
    cli.keep_newer()
    return programs.installed('claude')['version']


def test_a_bob_update_keeps_a_newer_program_and_drops_an_older_one(box, monkeypatch):
    _, publish, tmp_path, _ = box
    publish('claude', '2.1.0')
    cli.update('claude')
    # A power cut can leave an unfinished folder behind.
    (tmp_path / 'store/claude/.new-left').mkdir()
    (tmp_path / 'store/claude/.new-left/program.json').write_text('{}')
    assert bob_update(box, monkeypatch, '2.0.5') == '2.1.0'
    assert bob_update(box, monkeypatch, '2.5.0') == '2.5.0'
    assert not (box[0] / 'claude').is_symlink()


def test_a_bob_update_does_not_bring_back_a_version_that_was_undone(box, monkeypatch):
    _, publish, _, _ = box
    publish('claude', '2.1.0')
    cli.update('claude')
    cli.undo('claude')
    for version in ('2.0.0', '2.0.0', '2.0.5'):
        assert bob_update(box, monkeypatch, version) == version
    # Brought in again by hand, it counts as the one in use again.
    cli.update('claude')
    assert bob_update(box, monkeypatch, '2.0.5') == '2.1.0'


def test_the_store_never_stops_a_bob_update(monkeypatch, capsys):
    import upgrade_hooks

    def broken():
        raise ValueError('left over')
    monkeypatch.setattr(cli, 'keep_newer', broken)
    assert upgrade_hooks.cli_programs() is None
    assert 'left as installed' in capsys.readouterr().err


def test_the_command_takes_only_the_two_programs(monkeypatch, capsys, tmp_path):
    monkeypatch.setattr(cli, 'require_root', lambda: None)
    monkeypatch.setattr(cli, 'LOCK', str(tmp_path / 'lock'))
    for words in (['update', 'node'], ['update'], ['install', 'claude'], ['update', 'claude', 'https://x.example']):
        monkeypatch.setattr(sys, 'argv', ['bob-runtime cli', *words])
        with pytest.raises(SystemExit):
            cli.main()
    monkeypatch.setattr(sys, 'argv', ['bob-runtime cli', 'update', 'claude'])
    with cli.locked():
        assert cli.main() == 1
    assert json.loads(capsys.readouterr().out)['error']['code'] == 'in_progress'


def test_an_unexpected_error_does_not_speak_of_a_migration(monkeypatch, tmp_path):
    def broken():
        raise OSError(28, 'No space left on device')
    monkeypatch.setattr(cli, 'main', broken)
    monkeypatch.setattr(sys, 'argv', ['bob-runtime', 'cli', 'update', 'claude'])
    with pytest.raises(SystemExit) as stopped:
        runpy.run_path(str(ROOT / 'deploy/runtime/bin/bob-runtime'))
    assert 'OSError' in stopped.value.code and 'bob-runtime cli status' in stopped.value.code
    assert 'migration' not in stopped.value.code and 'No space' not in stopped.value.code
