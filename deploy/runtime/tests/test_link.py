"""Portable enrollment contracts; POSIX identity checks run as root in the runtime."""
import asyncio
from contextlib import nullcontext
import copy
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

ROOT = Path(__file__).resolve().parents[3]
LIB = ROOT / 'deploy/runtime/lib'
sys.path[:0] = [str(LIB), str(ROOT / 'bobclaw-core'), str(ROOT / 'bobclaw-core/tests')]
import link as command
from core import linked_server as linked
from test_linked_server import fake, allow_loopback, live, snapshot


@pytest.fixture
def operator(tmp_path, monkeypatch):
    root = tmp_path / 'owner' / 'bob-memory'
    root.mkdir(parents=True)
    linkfile = tmp_path / 'linked-servers' / 'owner.json'
    ids = {'service_uid': 64001, 'service_gid': 64001}
    monkeypatch.setattr(command, 'require_root', lambda: None)
    monkeypatch.setattr(command, 'lane_info', lambda name: (root, ids))
    monkeypatch.setattr(command, 'locked', lambda name: nullcontext())
    monkeypatch.setattr(command, 'link_path', lambda name: linkfile)
    monkeypatch.setattr(command, 'load', lambda p: json.loads(p.read_text()) if p.exists() else None)
    def save(path, value, gid):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(linked.canonical(value), encoding='utf-8')
    monkeypatch.setattr(command, 'save', save)
    monkeypatch.setattr(command, 'sync_parent', lambda path: None)
    restart = Mock()
    monkeypatch.setattr(command, 'restart', restart)
    return root, ids, linkfile, restart


def args(action, url='http://bob-server.example/mcp', tools='read', all_tools=False):
    return SimpleNamespace(command=action, lane='owner', url=url, label='Home server',
                           tools=None if all_tools else tools, all_tools=all_tools)


async def test_command_protocol_roundtrip_and_drift(fake, operator, monkeypatch):
    root, ids, path, restart = operator
    def as_core(root, ids, payload):
        return asyncio.run(linked.discover(payload['url'], validator=allow_loopback))
    monkeypatch.setattr(command, 'as_core', as_core)
    # The test uses a thread so the synchronous root command can talk to the
    # real protocol fixture while its server continues on the pytest event loop.
    async def execute(value):
        return await asyncio.to_thread(command.execute, value, guard=lambda _: nullcontext())
    probe = await execute(args('probe', fake.url))
    assert probe['server']['name'] == 'test-bob' and not path.exists()
    assert probe['tools'][0]['description'] == 'Read a source.'
    selected = await execute(args('set', fake.url))
    assert selected['enrolled'] and selected['reachable'] and selected['tools'][0]['state'] == 'unchanged'
    assert not selected['encrypted'] and len(selected['tools']) == 1
    fixed = json.loads(path.read_text())
    fake.listing['tools'][0]['description'] = 'Changed.'
    status = await execute(args('status'))
    assert status['tools'][0]['state'] == 'changed'
    assert json.loads(path.read_text()) == fixed
    fake.listing['tools'] = []
    assert (await execute(args('status')))['tools'][0]['state'] == 'missing'
    clear = await execute(args('clear'))
    assert clear == {'ok': True, 'lane': 'owner', 'enrolled': False, 'cleared': True}
    assert not path.exists() and restart.call_count == 2
    assert (await execute(args('status'))) == command.status_value('owner', None)


@pytest.mark.parametrize('all_tools,count', [(False, 1), (True, 2)])
def test_named_and_all_contract(operator, monkeypatch, all_tools, count):
    monkeypatch.setattr(command, 'as_core', lambda *a: live())
    result = command.execute(args('set', all_tools=all_tools), guard=lambda _: nullcontext())
    assert result['ok'] and len(result['tools']) == count
    value = json.loads(operator[2].read_text())
    assert value['auth'] == {'kind': 'none'} and value['version'] == 1


def test_unknown_named_tool_no_change(operator, monkeypatch):
    monkeypatch.setattr(command, 'as_core', lambda *a: live())
    with pytest.raises(linked.LinkError) as exc:
        command.execute(args('set', tools='unknown'), guard=lambda _: nullcontext())
    assert exc.value.code == 'linked_tool_missing'
    assert not operator[2].exists() and not operator[3].called


def test_status_unreachable_is_read_only(operator, monkeypatch):
    monkeypatch.setattr(command, 'as_core', lambda *a: live())
    command.execute(args('set'), guard=lambda _: nullcontext())
    before = operator[2].read_bytes()
    def unavailable(*a):
        raise linked.LinkError('linked_server_unreachable')
    monkeypatch.setattr(command, 'as_core', unavailable)
    result = command.execute(args('status'), guard=lambda _: nullcontext())
    assert result['ok'] and result['reachable'] is False
    assert result['tools'][0]['state'] == 'unknown'
    assert result['check_error']['code'] == 'linked_server_unreachable'
    assert operator[2].read_bytes() == before


def test_subprocess_uses_only_core_identity(monkeypatch, tmp_path):
    run = Mock(return_value=SimpleNamespace(stdout=json.dumps({'ok': True, 'value': live()}), stderr='', returncode=0))
    monkeypatch.setattr(command.subprocess, 'run', run)
    ids = {'service_uid': 64001, 'service_gid': 64002}
    assert command.as_core(tmp_path, ids, {'op': 'discover', 'url': 'http://bob-server.example/mcp'}) == live()
    kwargs = run.call_args.kwargs
    assert kwargs['user'] == 64001 and kwargs['group'] == 64002 and kwargs['extra_groups'] == []
    assert kwargs['cwd'] == tmp_path and kwargs['env']['BOB_LANE_ROOT'] == str(tmp_path)
    assert not any('PROXY' in key for key in kwargs['env'])
    assert '-I' in run.call_args.args[0]


def test_json_errors_and_root_gate(monkeypatch, capsys):
    def require():
        raise command.CommandError('root_required')
    monkeypatch.setattr(command, 'require_root', require)
    assert command.main(['status', 'owner']) == 1
    assert json.loads(capsys.readouterr().out) == command.command_failure('root_required')
    monkeypatch.setattr(command, 'require_root', lambda: None)
    assert command.main(['set', 'owner']) == 1
    assert json.loads(capsys.readouterr().out)['error']['code'] == 'invalid_command'


def test_acceptance_refuses_existing_and_clears_on_failure(operator, monkeypatch, capsys):
    spec = importlib.util.spec_from_file_location('ls1_acceptance', Path(__file__).with_name('ls1_link_acceptance.py'))
    acceptance = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(acceptance)
    monkeypatch.setattr(acceptance, 'locked', lambda _: nullcontext())
    monkeypatch.setattr(acceptance, 'load', lambda _: snapshot())
    invoke = ['--lane', 'owner', '--url', 'http://bob-server.example/mcp', '--tool', 'read']
    assert acceptance.main(invoke) == 1
    assert 'link_already_enrolled' in capsys.readouterr().out
    monkeypatch.setattr(acceptance, 'load', lambda _: None)
    steps = []
    def execute(arg, **kw):
        steps.append(arg.command)
        return {'ok': True, 'reachable': True}
    monkeypatch.setattr(acceptance, 'execute', execute)
    def fail(*a):
        raise linked.LinkError('linked_tool_error')
    monkeypatch.setattr(acceptance, 'as_core', fail)
    assert acceptance.main(invoke) == 1
    assert steps == ['probe', 'set', 'status', 'clear']
    output = capsys.readouterr().out
    assert 'FAIL' in output and 'linked_tool_error' in output


def test_link_survives_actual_upgrade_and_rollback(tmp_path, monkeypatch):
    # Reuse the actual offline upgrade harness, rather than merely asserting
    # that the path is absent from an inventory constant.
    sys.path.insert(0, str(Path(__file__).parent))
    import test_runtime_upgrade as harness
    import upgrade_payload as payload
    import runtime_upgrade as upgrade
    root = tmp_path / 'installed'
    harness.file(root, 'opt/bob/code.py', 'old-code')
    harness.file(root, 'etc/bob/runtime-version', json.dumps(dict(build_id='c4', build_epoch=4,
                 git_rev='b'*40, payload_sha256='d'*64)))
    control = harness.file(root, 'etc/bob/linked-servers/owner.json', linked.canonical(snapshot()))
    before = control.read_bytes()
    archive, digest, manifest = harness.package(tmp_path, (payload, upgrade))
    assert not payload.owned('/etc/bob/linked-servers/owner.json')
    ops = harness.FakeOperations(root)
    engine = upgrade.Upgrade(root, ops)
    result = engine.run(archive, digest)
    assert result['upgrade']['phase'] == 'done'
    assert control.read_bytes() == before
    folder = engine.journal(result['upgrade']['id'])
    engine.rollback(folder, json.loads((folder / 'state.json').read_text()))
    assert control.read_bytes() == before


@pytest.mark.skipif(os.name != 'posix' or not hasattr(os, 'geteuid') or os.geteuid() != 0,
                    reason='Requires Linux root and real kernel UID/GID enforcement.')
def test_actual_lane_file_isolation_and_modes():
    # /run is root-controlled, unlike world-writable pytest temporary parents.
    with tempfile.TemporaryDirectory(prefix='bob-link-test-', dir='/run') as directory:
        base = Path(directory)
        os.chmod(base, 0o755)
        dest = base / 'linked-servers' / 'owner.json'
        command.save(dest, snapshot(), 64001)
        assert dest.stat().st_uid == 0 and dest.stat().st_gid == 64001
        assert dest.stat().st_mode & 0o777 == 0o640
        assert dest.parent.stat().st_mode & 0o777 == 0o711
        assert linked.read_snapshot(dest) == snapshot()
        def attempt(uid, gid, mode):
            result = subprocess.run([sys.executable, '-I', '-c',
                                    'import sys; open(sys.argv[1],sys.argv[2]).close()', str(dest), mode],
                                    user=uid, group=gid, extra_groups=[], capture_output=True)
            return result.returncode
        assert attempt(64001, 64001, 'r') == 0
        assert attempt(64001, 64001, 'w') != 0
        assert attempt(64002, 64002, 'r') != 0
        assert attempt(64003, 64003, 'r') != 0


def test_status_reports_encryption_case_insensitively():
    value = snapshot('HTTPS://bob-server.example/mcp')
    result = command.status_value('owner', value, live=live())
    assert result['encrypted'] is True


def test_update_backup_copies_links_as_stored(tmp_path):
    import runtime_upgrade as upgrade
    folder = tmp_path / 'linked-servers'
    folder.mkdir()
    (folder / 'owner.json').write_text(linked.canonical(snapshot()) + '\n', encoding='utf-8')
    # A damaged link is still copied and never stops the update's backup phase.
    (folder / 'damaged.json').write_text('not a snapshot', encoding='utf-8')
    (folder / 'notes.txt').write_text('ignored', encoding='utf-8')
    value = upgrade.linked_server_controls(folder)
    assert set(value) == {'owner.json', 'damaged.json'}
    assert json.loads(value['owner.json']['text']) == snapshot()
    assert value['damaged.json']['text'] == 'not a snapshot'
    assert all(isinstance(item['gid'], int) for item in value.values())
    assert upgrade.linked_server_controls(tmp_path / 'absent') == {}


def test_network_checks_run_outside_the_lane_lock(operator, monkeypatch):
    # A server that never answers must not hold the lock other commands need.
    held = []
    class Guard:
        def __init__(self, name): pass
        def __enter__(self): held.append(True)
        def __exit__(self, *exc): held.pop()
    seen = []
    def as_core(root, ids, payload):
        seen.append(bool(held))
        return live()
    monkeypatch.setattr(command, 'as_core', as_core)
    for action in ('probe', 'set', 'status', 'clear'):
        assert command.execute(args(action), guard=Guard)['ok'] is True
    assert seen and not any(seen)
    root, ids, linkfile, restart = operator
    assert restart.call_count == 2 and not linkfile.exists()
