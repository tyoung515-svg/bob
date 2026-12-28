"""Portable root-command contracts; installed Linux owns the UID/mode checks."""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace as NS
from unittest.mock import Mock
import urllib.error

import pytest

ROOT = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(ROOT/'deploy/runtime/lib'), str(ROOT/'bobclaw-core'), str(ROOT/'bobclaw-telegram')]
import channel
from bobclaw_telegram.channel_state import ChannelState, state_command
from core import channel_state


@pytest.fixture
def runtime(tmp_path, monkeypatch):
    root = tmp_path/'owner/bob-memory'
    root.mkdir(parents=True)
    directory = tmp_path/'channels/owner/telegram'
    directory.mkdir(parents=True)
    control = tmp_path/'controls/owner/telegram.json'
    control.parent.mkdir(parents=True)
    ids = {'lane_id':'123456789abc', 'service_gid':64001, 'gateway_uid':64002}
    def write(path, value, uid, gid):
        path.write_text(value)
    monkeypatch.setitem(sys.modules, 'common', NS(private_replace=write,
        read_env=lambda p, **kw: {'BOBCLAW_GATEWAY_PORT':'7836'}))
    monkeypatch.setattr(channel, 'require_root', lambda: None)
    monkeypatch.setattr(channel, 'lane_info', lambda n: (root, ids))
    monkeypatch.setattr(channel, 'location', lambda n: directory)
    monkeypatch.setattr(channel, 'control_path', lambda n: control)
    monkeypatch.setattr(channel, 'read_control', lambda n,kind='telegram': json.loads(control.read_text()) if kind=='telegram' and control.exists() else None)
    monkeypatch.setattr(channel, 'provision', lambda *a: NS(pw_uid=64003,pw_gid=64003))
    monkeypatch.setattr(channel, 'state_call', lambda n,r: state_command(directory/'state', r))
    monkeypatch.setattr(channel, 'unit_status', lambda n,kind='telegram': {'ActiveState':'activating','SubState':'auto-restart'})
    mint = Mock()
    service = Mock()
    monkeypatch.setattr(channel, 'mint', mint)
    monkeypatch.setattr(channel, 'service', service)
    return NS(root=root, directory=directory, control=control, ids=ids, mint=mint, service=service)


def arguments(command, *extra):
    return channel.parse([command, 'owner', 'telegram', *extra])


def test_full_contract_no_lock_during_telegram_and_no_credential_results(runtime):
    locked = [False]
    @contextmanager
    def guard(name):
        assert not locked[0]
        locked[0] = True
        try:
            yield
        finally:
            locked[0] = False
    token = '123456:' + 'x'*30
    def probe(value):
        assert value == token and not locked[0]
        return {'id':123,'username':'reported_bot'}
    value = channel.execute(arguments('status'), guard=guard)
    assert not value['enrolled'] and value['paired_count'] == 0 and value['bot'] is None
    value = channel.execute(arguments('set-token','--approvals=notify'), guard=guard, probe=probe, token_input=token)
    assert value['enrolled'] and value['token_set'] and value['approvals'] == 'notify'
    assert token not in json.dumps(value)
    runtime.service.assert_called_once_with('owner','start')
    before = json.loads(runtime.control.read_text())['generation']
    code = channel.execute(arguments('pair'), guard=guard)
    assert len(code['pair_code']) == 8 and code['max_attempts'] == 5
    state = ChannelState(runtime.directory/'state')
    assert state.redeem(112233, code['pair_code'])
    state.close()
    assert channel.execute(arguments('status'), guard=guard)['paired_accounts'] == [112233]
    value = channel.execute(arguments('options','--approvals=decide'), guard=guard)
    assert value['approvals'] == 'decide' and runtime.mint.call_count == 2
    assert json.loads(runtime.control.read_text())['generation'] != before
    assert channel.execute(arguments('unpair','--account-id=112233'), guard=guard)['removed']
    value = channel.execute(arguments('clear'), guard=guard)
    assert value == {'ok':True,'lane':'owner','kind':'telegram','enrolled':False,'cleared':True}
    assert not json.loads(runtime.control.read_text())['enrolled']
    assert not (runtime.directory/'bot-token').exists()
    assert channel.execute(arguments('clear'), guard=guard)['cleared'] is False


@pytest.mark.parametrize('argv', [[],['set-token','owner','telegram'],['options','owner','telegram'],
    ['set-token','owner','telegram','--approvals=notify','--token=secret'],
    ['pair','owner','telegram','--id=123'],['status','owner','telegram','unexpected'],
    ['unpair','owner','telegram'],['options','owner','telegram','--approvals=unknown']])
def test_closed_arguments(argv):
    with pytest.raises(channel.ChannelError, match='Use bob-channel'):
        channel.parse(argv)


def test_json_refusal_redacts_unknown_arguments(monkeypatch, capsys):
    monkeypatch.setattr(channel, 'require_root', lambda: None)
    assert channel.main(['set-token','owner','telegram','--approvals=notify','--token=DO-NOT-PRINT']) == 1
    output = capsys.readouterr()
    assert output.err == '' and 'DO-NOT-PRINT' not in output.out
    assert json.loads(output.out) == channel.failure('invalid_command')


def test_missing_token_discord_and_no_enrolment(runtime):
    @contextmanager
    def guard(_):
        yield
    for action in ['pair','options','unpair']:
        extra = ['--approvals=notify'] if action == 'options' else ['--account-id=1'] if action == 'unpair' else []
        with pytest.raises(channel.ChannelError) as e:
            channel.execute(arguments(action, *extra), guard=guard)
        assert e.value.code == 'channel_not_enrolled'
    assert channel.execute(channel.parse(['status','owner','discord']))['enrolled'] is False, 'Discord status must support an empty link'
    probe = Mock()
    with pytest.raises(channel.ChannelError) as e:
        channel.execute(arguments('set-token','--approvals=notify'), probe=probe, token_input='bad')
    assert e.value.code == 'invalid_token' and not probe.called


@pytest.mark.parametrize('status,expected', [(401,'telegram_token_rejected'),(404,'telegram_token_rejected'),(503,'telegram_unreachable')])
def test_token_validation_separates_rejected_unreachable(monkeypatch, status, expected):
    opener = NS(open=Mock(side_effect=urllib.error.HTTPError('token-url',status,'secret',{},None)))
    monkeypatch.setattr(channel.urllib.request, 'build_opener', lambda *a: opener)
    with pytest.raises(channel.ChannelError) as e:
        channel.telegram_identity('123456:'+'x'*30)
    assert e.value.code == expected and 'secret' not in str(e.value)


def test_clear_commits_revocation_before_stopping_even_on_failure(runtime, monkeypatch):
    channel.save_control('owner', {'enrolled':True,'generation':'old','approvals':'decide'})
    def fail(name, action):
        assert not channel.read_control(name)['enrolled']
        raise channel.ChannelError('channel_service_failed')
    monkeypatch.setattr(channel, 'service', fail)
    with pytest.raises(channel.ChannelError):
        channel.clear('owner', runtime.ids)
    assert not channel.read_control('owner')['enrolled']


def test_mint_does_not_pass_bot_token_to_a_process_or_result(runtime, monkeypatch):
    # Exercise the actual root mint invocation using only fake test factors.
    token = '123456:' + 'private-token'*3
    (runtime.directory/'bot-token').write_text(token)
    common = sys.modules['common']
    common.DATA = runtime.root
    common.SOURCE = runtime.root
    common.read_env = lambda p, **kw: {'JWT_SECRET':'test-signing','BOBCLAW_GATEWAY_PORT':'7836','TELEGRAM_BOT_TOKEN':token}
    monkeypatch.setitem(sys.modules, 'lane', NS(broker_scope=lambda n: {'may_touch':[],'may_not_touch':[]}))
    monkeypatch.setitem(sys.modules, 'settings', NS(STATE=runtime.root))
    run = Mock(return_value=NS(returncode=0, stdout='channel-bearer\n', stderr=''))
    monkeypatch.setattr(channel.subprocess, 'run', run)
    # The runtime fixture replaces mint; call the original source-loaded function.
    namespace = {}
    source = (ROOT/'deploy/runtime/lib/channel.py').read_text()
    exec(compile(source, str(ROOT/'deploy/runtime/lib/channel.py'), 'exec'), namespace)
    namespace['location'] = lambda n: runtime.directory
    namespace['mint']('owner',runtime.root,runtime.ids,{'approvals':'notify','generation':'g'},NS(pw_uid=64003,pw_gid=64003))
    assert token not in repr(run.call_args)
    assert 'channel-bearer' not in repr(run.call_args)
    assert (runtime.directory/'bearer').read_text() == 'channel-bearer\n'


def test_lane_removal_revokes_channel_and_retains_data(runtime, monkeypatch, tmp_path):
    # Execute the actual lane remove command with fake OS accounts/systemd.
    # The installed Linux check still owns kernel/service activation evidence.
    common = sys.modules['common']
    common.DATA, common.SOURCE = tmp_path, tmp_path
    common.ensure_codex_home = lambda *a: None
    common.private_write = common.private_replace
    common.render_env = lambda values: ''
    common.require_root = lambda: None
    common.systemctl = Mock()
    common.writer_guard = lambda n: None
    common.execution_mode = lambda: 'legacy'
    monkeypatch.setitem(sys.modules, 'fcntl', NS(LOCK_EX=1,flock=Mock()))
    monkeypatch.setitem(sys.modules, 'pwd', NS())
    monkeypatch.setitem(sys.modules, 'worker', NS(load_identity=lambda n:runtime.ids))
    namespace = {}
    path = ROOT/'deploy/runtime/lib/lane.py'
    exec(compile(path.read_text(),str(path),'exec'), namespace)
    namespace['LOCK_PATH'] = str(tmp_path/'lane.lock')
    namespace['FAMILY'] = runtime.root.parent.parent
    namespace['PORTAL'] = tmp_path/'portal'
    namespace['PORTAL'].mkdir()
    (runtime.root/'lane.env').write_text('test')
    channel.save_control('owner', {'enrolled':True,'generation':'g','approvals':'notify'})
    monkeypatch.setattr(sys,'argv',['bob-lane','remove','owner','--keep-data'])
    assert namespace['main']() == 0
    assert not channel.read_control('owner')['enrolled']
    assert (runtime.root/'.disabled').exists()
    assert (runtime.root/'lane.env').exists()
    runtime.service.assert_called_once_with('owner','stop')
    assert common.systemctl.call_args.args == ('disable','--now','bob-bridge@owner.service','bob-gateway@owner.service','bob-core@owner.service')


def test_renewal_keeps_generation_and_never_regrants_recovery_revocation(runtime, monkeypatch):
    import jwt
    import time
    secret = 'test-signing-secret-with-32-characters'
    sys.modules['common'].read_env = lambda p, **kw: {'JWT_SECRET':secret}
    monkeypatch.setitem(sys.modules, 'settings', NS(STATE=runtime.root))
    monkeypatch.setitem(sys.modules, 'pwd', NS(getpwnam=lambda n:NS(pw_uid=64003,pw_gid=64003)))
    path = runtime.root/runtime.ids['lane_id']/'credentials/active.json'
    path.parent.mkdir(parents=True)
    path.write_text('{"revocation_epoch":0}')
    control = {'enrolled':True,'generation':'g','approvals':'notify'}
    channel.save_control('owner', control)
    claims = {'sub':'owner','token_type':'channel','channel_kind':'telegram','approvals':'notify',
        'channel_generation':'g','service_epoch':0,'exp':time.time()+1}
    (runtime.directory/'bearer').write_text(jwt.encode(claims,secret,algorithm='HS256'))
    assert channel.renew('owner')
    assert runtime.mint.call_args.args[3]['generation'] == 'g'
    path.write_text('{"revocation_epoch":1}')
    assert not channel.renew('owner')
    assert runtime.mint.call_count == 1


def test_opaque_update_backup_and_payload_exclusion(tmp_path):
    from runtime_upgrade import backup_channels
    from upgrade_payload import owned
    controls, state, backup = (tmp_path/p for p in ['controls','state','backup'])
    controls.mkdir(); state.mkdir(); backup.mkdir()
    settings = b'not even valid JSON: preserve exactly\r\n'
    (controls/'telegram.json').write_bytes(settings)
    (state/'bot-token').write_bytes(b'credential-not-for-output')
    backup_channels(backup, controls, state)
    assert (backup/'channel-controls/telegram.json').read_bytes() == settings
    assert (backup/'channel-state/bot-token').read_bytes() == b'credential-not-for-output'
    assert not owned('/etc/bob/channels/owner/telegram.json')
    assert not owned('/var/lib/bob-channels/owner/telegram/bot-token')
    assert json.loads((backup/'channel-backup.json').read_text()) == {'channel-controls':'copied','channel-state':'copied'}


def test_update_backup_of_channels_never_stops_an_update(tmp_path, monkeypatch):
    import runtime_upgrade
    controls, state, backup = (tmp_path/p for p in ['controls','state','backup'])
    controls.mkdir(); state.mkdir(); backup.mkdir()
    (controls/'telegram.json').write_text('{}')
    (state/'channel.sqlite3-journal').write_text('in flight')
    real = runtime_upgrade.copy
    def copy(source, target):
        if source == state:
            raise FileNotFoundError('a journal went away during the copy')
        return real(source, target)
    monkeypatch.setattr(runtime_upgrade, 'copy', copy)
    record = runtime_upgrade.backup_channels(backup, controls, state)
    assert record == {'channel-controls':'copied','channel-state':'skipped: FileNotFoundError'}
    assert not (backup/'channel-state').exists()
    assert runtime_upgrade.backup_channels(backup, tmp_path/'none', tmp_path/'none2') == {'channel-controls':'absent','channel-state':'absent'}


@pytest.mark.skipif(os.name != 'posix' or not hasattr(os,'geteuid') or os.geteuid()!=0, reason='Linux root UID/mode enforcement')
def test_linux_kernel_credential_ownership_and_other_lane_denied(tmp_path):
    import pwd
    from common import private_replace
    account = pwd.getpwnam('nobody')
    # Traverse only this test root, never broaden an existing ancestor.
    folder = Path('/tmp') / ('bob-channel-permissions-' + __import__('uuid').uuid4().hex)
    folder.mkdir(mode=0o711)
    try:
        token = folder/'bot-token'
        private_replace(token,'private',account.pw_uid,account.pw_gid)
        info = token.stat()
        assert (info.st_uid,info.st_gid,info.st_mode & 0o777) == (account.pw_uid,account.pw_gid,0o600)
        code = 'from pathlib import Path; import sys; Path(sys.argv[1]).read_bytes()'
        good = subprocess.run([sys.executable,'-c',code,str(token)],user=account.pw_uid,group=account.pw_gid,extra_groups=[],capture_output=True)
        bad = subprocess.run([sys.executable,'-c',code,str(token)],user=account.pw_uid+1,group=account.pw_gid+1,extra_groups=[],capture_output=True)
        assert good.returncode == 0 and bad.returncode != 0
    finally:
        token.unlink(missing_ok=True)
        folder.rmdir()


def test_phone_provision_keeps_existing_grant_and_publishes_only_public_settings(runtime, monkeypatch):
    controls = {}
    def save(name, control, kind):
        controls[kind] = control
    monkeypatch.setattr(channel, 'save_control', save)
    monkeypatch.setattr(channel, 'read_control', lambda name, kind: controls.get(kind))
    monkeypatch.setattr(channel, 'provision', Mock(return_value=NS(pw_uid=64003, pw_gid=64003)))
    env = {'BOBCLAW_GATEWAY_PORT': '7836', 'BOB_PHONE_RELAYS': 'https://relay.example/', 'JWT_SECRET': 'fixture'}
    sys.modules['common'].read_env = lambda _: env
    assert channel.provision_phone('owner', runtime.root, runtime.ids) == 'bob-phone@owner.service'
    assert channel.account_name(runtime.ids, 'app') == 'bob-p-' + runtime.ids['lane_id']
    assert controls['app']['approvals'] == 'decide'
    assert controls['app']['gateway_port'] == 7836
    assert controls['app']['relays'] == env['BOB_PHONE_RELAYS']
    assert 'JWT_SECRET' not in controls['app']
    generation = controls['app']['generation']
    env['BOB_PHONE_RELAYS'] = ''
    monkeypatch.setattr(channel, 'renewal_due', lambda *_: False)
    channel.provision_phone('owner', runtime.root, runtime.ids)
    runtime.mint.assert_called_once()
    assert runtime.mint.call_args.kwargs['kind'] == 'app'
    assert controls['app']['generation'] == generation and controls['app']['relays'] == ''


@pytest.mark.parametrize('damage', ['revoked', 'missing', 'unreadable', 'invalid', 'expiring', 'healthy'])
@pytest.mark.parametrize('via_upgrade', [True, False])
def test_builtin_phone_repairs_bearer_preserving_generation(runtime, monkeypatch, damage, via_upgrade):
    import jwt
    import time
    directory = runtime.directory.parent / 'app'
    directory.mkdir()
    account = NS(pw_uid=directory.stat().st_uid, pw_gid=directory.stat().st_gid)
    monkeypatch.setitem(sys.modules, 'pwd', NS(getpwnam=lambda name: account))
    monkeypatch.setitem(sys.modules, 'settings', NS(STATE=runtime.root))
    monkeypatch.setattr(channel, 'provision', lambda *a, **kw: account)
    monkeypatch.setattr(channel, 'location', lambda name, kind: directory)
    control = dict(enrolled=True, generation='g', approvals='decide', gateway_port=7836, relays='')
    monkeypatch.setattr(channel, 'read_control', lambda name, kind: control)
    secret = 'phone-renewal-test-fixture-signing-key'
    sys.modules['common'].read_env = lambda _: dict(JWT_SECRET=secret, BOBCLAW_GATEWAY_PORT='7836')
    active = runtime.root / runtime.ids['lane_id'] / 'credentials/active.json'
    active.parent.mkdir(parents=True)
    active.write_text('{"revocation_epoch":2}')
    claims = dict(sub='owner', token_type='channel', channel_kind='app', approvals='decide',
                  channel_generation='g', service_epoch=0 if damage == 'revoked' else 2,
                  exp=time.time() + (1 if damage == 'expiring' else 30 * 86400))
    bearer = directory / 'bearer'
    if damage != 'missing':
        bearer.write_text('invalid' if damage == 'invalid' else jwt.encode(claims, secret, algorithm='HS256'))
        bearer.chmod(0 if damage == 'unreadable' else 0o600)
    if via_upgrade:
        channel.provision_phone('owner', runtime.root, runtime.ids)
    else:
        assert channel.renew('owner', 'app') == (damage != 'healthy')
    if damage == 'healthy':
        runtime.mint.assert_not_called()
    else:
        runtime.mint.assert_called_once_with('owner', runtime.root, runtime.ids, control, account, kind='app')
        assert control['generation'] == 'g'


def test_phone_outage_is_reported_but_does_not_gate_runtime(tmp_path, monkeypatch, capsys):
    import health
    (tmp_path / '.firstboot-complete').touch()
    monkeypatch.setattr(health, 'DATA', tmp_path)
    monkeypatch.setattr(health, 'require_root', lambda: None)
    monkeypatch.setattr(health, 'lanes', lambda: [('owner', tmp_path / 'lane.env')])
    monkeypatch.setattr(health, 'read_env', lambda _: dict(BOBCLAW_GATEWAY_PORT=2, BOBCLAW_CORE_PORT=1))
    monkeypatch.setattr(health, 'endpoint', lambda _: {'healthy': True})
    monkeypatch.setattr(health, 'embedder_status', lambda _: {'status': 'ready'})
    monkeypatch.setattr(health, 'subprocess', NS(run=lambda *a, **kw: NS(returncode=0, stdout='[]')))
    down = {'bob-phone@owner.service'}
    monkeypatch.setattr(health, 'unit_status', lambda name: dict(
        name=name, query_ok=name not in down, ActiveState='failed' if name in down else 'active'))
    assert health.main() == 0
    report = json.loads(capsys.readouterr().out)
    assert {row['name'] for row in report['units'] if row['ActiveState'] == 'failed'} == down
    down.add('bob-gateway@owner.service')
    assert health.main() == 1
