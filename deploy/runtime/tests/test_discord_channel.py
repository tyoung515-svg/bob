"""Discord root-command contract and dual-link isolation; no network or downloads."""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import sys
from types import SimpleNamespace as NS
from unittest.mock import Mock
import urllib.error

import pytest

ROOT=Path(__file__).resolve().parents[3]
sys.path[:0]=[str(ROOT/'deploy/runtime/lib'),str(ROOT/'bobclaw-core'),str(ROOT/'bobclaw-telegram')]
import channel
from bobclaw_telegram.channel_state import ChannelState, state_command

TOKEN='A'*24+'.'+'B'*6+'.'+'C'*38


@contextmanager
def guard(_):
    yield


@pytest.fixture
def runtime(tmp_path,monkeypatch):
    root=tmp_path/'owner'; root.mkdir()
    ids={'lane_id':'123456789abc','gateway_uid':64001}
    monkeypatch.setattr(channel,'require_root',lambda:None)
    monkeypatch.setattr(channel,'lane_info',lambda n:(root,ids))
    monkeypatch.setattr(channel,'CONTROLS',tmp_path/'controls')
    monkeypatch.setattr(channel,'STATE',tmp_path/'state')
    from core import channel_state
    monkeypatch.setattr(channel_state,'CONTROLS',tmp_path/'controls')
    def write(path,value,*args):
        path.parent.mkdir(parents=True,exist_ok=True); path.write_text(value)
    monkeypatch.setitem(sys.modules,'common',NS(private_replace=write,
        read_env=lambda *a,**kw:{'BOBCLAW_GATEWAY_PORT':'7836'},DATA=root,SOURCE=root))
    def provision(name,ids,kind='telegram'):
        channel.location(name,kind).mkdir(parents=True,exist_ok=True)
        return NS(pw_uid=64001 if kind=='telegram' else 64002,pw_gid=64001 if kind=='telegram' else 64002)
    monkeypatch.setattr(channel,'provision',provision)
    monkeypatch.setattr(channel,'state_call',lambda n,r,kind='telegram':state_command(channel.location(n,kind)/'state',r))
    monkeypatch.setattr(channel, 'unit_status', lambda n,kind='telegram': {'ActiveState':'activating','SubState':'auto-restart'})
    mint,service=Mock(),Mock()
    monkeypatch.setattr(channel,'mint',mint);monkeypatch.setattr(channel,'service',service)
    def execute(verb,*extra,kind='discord',probe=None,token=TOKEN):
        return channel.execute(channel.parse([verb,'owner',kind,*extra]),guard=guard,
            probe=probe or (lambda token:{'id':123,'username':'reported_bot'}),token_input=token)
    return NS(root=root,ids=ids,execute=execute,mint=mint,service=service)


def test_every_discord_verb_and_both_links_are_independent(runtime):
    run=runtime.execute
    empty=run('status')
    assert empty=={'ok':True,'lane':'owner','kind':'discord','enrolled':False,'token_set':False,
        'bot':None,'paired_accounts':[],'paired_count':0,'approvals':None,'link':None,
        'privacy_notice':channel.DISCORD_PRIVACY_NOTICE}, 'empty Discord status contract changed'
    assert run('clear')['cleared'] is False, 'empty clear claimed an enrolled link'
    telegram=run('set-token','--approvals=decide',kind='telegram',token='123456:'+'x'*30)
    telegram_control=channel.read_control('owner')
    tg_token=(channel.location('owner')/'bot-token').read_bytes()
    result=run('set-token','--approvals=notify')
    assert set(result)==set(empty), 'Discord enrollment changed Phone card keys'
    assert result['enrolled'] and result['token_set'] and result['kind']=='discord', 'Discord token was not enrolled'
    assert TOKEN not in json.dumps(result), 'Discord token escaped in an enrollment receipt'
    runtime.service.assert_called_with('owner','start',kind='discord')
    assert runtime.mint.call_args.kwargs=={'kind':'discord'}, 'Discord minted a Telegram bearer'
    pair=run('pair')
    assert set(pair)=={'ok','lane','kind','pair_code','expires_at','expires_in_seconds','max_attempts'}, 'Discord pair contract changed'
    assert pair['expires_in_seconds']==600 and pair['max_attempts']==5, 'Discord pairing lifetime/attempts differ from Telegram'
    state=ChannelState(channel.location('owner','discord')/'state')
    assert state.redeem(111,pair['pair_code']), 'Discord pairing code was not redeemable'
    state.close()
    assert run('status')['paired_accounts']==[111], 'Discord paired account missing from status'
    assert run('status',kind='telegram')['paired_accounts']==[], 'Discord account appeared on Telegram'
    old=channel.read_control('owner','discord')['generation']
    changed=run('options','--approvals=decide')
    assert changed['approvals']=='decide' and changed['paired_accounts']==[111], 'Discord mode change discarded accounts'
    assert channel.read_control('owner','discord')['generation']!=old, 'Discord mode change did not rotate generation'
    assert run('unpair','--account-id=111')=={'ok':True,'lane':'owner','kind':'discord','account_id':111,'removed':True}, 'Discord unpair receipt changed'
    assert run('unpair','--account-id=111')['removed'] is False, 'absent Discord account reported removed'
    assert run('clear')=={'ok':True,'lane':'owner','kind':'discord','enrolled':False,'cleared':True}, 'Discord clear receipt changed'
    assert not (channel.location('owner','discord')/'bot-token').exists(), 'Discord clear retained the bot token'
    assert channel.read_control('owner')==telegram_control, 'Discord changed Telegram control/generation'
    assert (channel.location('owner')/'bot-token').read_bytes()==tg_token, 'Discord changed Telegram token'
    assert run('status',kind='telegram')==telegram, 'Discord changed Telegram status'
    run('set-token','--approvals=notify'); before=channel.read_control('owner','discord')
    run('clear',kind='telegram')
    assert channel.read_control('owner','discord')==before, 'Telegram clear changed Discord control'
    assert run('status')['enrolled'], 'Telegram clear disabled Discord'


def test_discord_probe_outside_lock_and_no_token_on_argv_or_env(runtime,monkeypatch):
    locked=[False]
    @contextmanager
    def lock(_):
        locked[0]=True
        try: yield
        finally: locked[0]=False
    def probe(token):
        assert not locked[0], 'Discord network probe ran under the allocation lock'
        assert token==TOKEN, 'stdin token was altered before Discord validation'
        return {'id':123,'username':'reported_bot'}
    value=channel.execute(channel.parse(['set-token','owner','discord','--approvals=notify']),
                          guard=lock,probe=probe,token_input=TOKEN+'\n')
    assert TOKEN not in json.dumps(value), 'token escaped in status'
    # Run the real mint with only fake credential state and a fake subprocess.
    namespace={};exec(compile((ROOT/'deploy/runtime/lib/channel.py').read_text(),'channel.py','exec'),namespace)
    namespace['location']=lambda n,kind='telegram':channel.location(n,kind)
    common=sys.modules['common'];common.read_env=lambda *a,**kw:{'DISCORD_BOT_TOKEN':TOKEN,'JWT_SECRET':'test-secret'}
    monkeypatch.setitem(sys.modules,'lane',NS(broker_scope=lambda n:{'may_touch':[],'may_not_touch':[]}))
    monkeypatch.setitem(sys.modules,'settings',NS(STATE=runtime.root))
    process=Mock(return_value=NS(returncode=0,stdout='fake-bearer\n',stderr=''))
    monkeypatch.setattr(channel.subprocess,'run',process)
    namespace['mint']('owner',runtime.root,runtime.ids,channel.read_control('owner','discord'),NS(pw_uid=1,pw_gid=1),kind='discord')
    assert TOKEN not in repr(process.call_args), 'Discord token entered mint arguments/environment'
    assert json.loads(process.call_args.kwargs['input'])['kind']=='discord', 'mint subprocess received wrong kind'


@pytest.mark.parametrize('status,code',[(400,'discord_token_rejected'),(401,'discord_token_rejected'),
    (403,'discord_token_rejected'),(404,'discord_token_rejected'),(429,'discord_unreachable'),(500,'discord_unreachable')])
def test_discord_probe_refusals_never_echo_secret(monkeypatch,status,code):
    opener=NS(open=Mock(side_effect=urllib.error.HTTPError('secret',status,TOKEN,{},None)))
    monkeypatch.setattr(channel.urllib.request,'build_opener',lambda *a:opener)
    with pytest.raises(channel.ChannelError) as error: channel.discord_identity(TOKEN)
    assert error.value.code==code, 'Discord HTTP status mapped to the wrong refusal'
    assert TOKEN not in str(error.value), 'Discord HTTP exception leaked a token'


def test_discord_probe_exact_url_bot_header_no_proxy_or_redirect(monkeypatch):
    response=Mock();response.read.return_value=b'{"id":"123","username":"reported_bot","bot":true}'
    response.__enter__=Mock(return_value=response);response.__exit__=Mock(return_value=False)
    opener=NS(open=Mock(return_value=response));handlers=[]
    def build(*args):handlers.extend(args);return opener
    monkeypatch.setattr(channel.urllib.request,'build_opener',build)
    assert channel.discord_identity(TOKEN)=={'id':123,'username':'reported_bot'}, 'Discord bot identity projection changed'
    request=opener.open.call_args.args[0]
    assert request.full_url=='https://discord.com/api/v10/users/@me', 'Discord token check used wrong endpoint'
    assert request.get_header('Authorization')=='Bot '+TOKEN, 'Discord token check used wrong authentication header'
    assert handlers[0].proxies=={}, 'Discord token check trusted environment proxies'
    assert handlers[1].redirect_request(None,None,None,None,None,None) is None, 'Discord token check forwarded credentials through redirects'
    opener.open.side_effect=OSError(TOKEN)
    with pytest.raises(channel.ChannelError) as error:channel.discord_identity(TOKEN)
    assert error.value.code=='discord_unreachable' and TOKEN not in str(error.value), 'Discord network failure leaked a token or wrong code'


@pytest.mark.parametrize('body',[b'{}',b'{"id":"123","username":"person","bot":false}',b'not json',
    # The app refuses a status whose bot name holds any control character, so none may be saved.
    b'{"id":"123","username":"a\\u0007b","bot":true}',b'{"id":"123","username":"a\\u007fb","bot":true}',
    b'{"id":"123","username":"a\\u0085b","bot":true}',b'{"id":"123","username":"","bot":true}'])
def test_invalid_discord_identity_is_refused(monkeypatch,body):
    response=Mock();response.read.return_value=body
    response.__enter__=Mock(return_value=response);response.__exit__=Mock(return_value=False)
    monkeypatch.setattr(channel.urllib.request,'build_opener',lambda *a:NS(open=lambda *a,**kw:response))
    with pytest.raises(channel.ChannelError) as error:channel.discord_identity(TOKEN)
    assert error.value.code in {'discord_token_rejected','discord_unreachable'}, 'bad Discord identity was admitted'


@pytest.mark.parametrize('name',['Bob Phone','b','été ☃','x'*80])
def test_an_ordinary_discord_bot_name_is_kept_as_given(monkeypatch,name):
    response=Mock();response.read.return_value=json.dumps({'id':'1234567890123456789','username':name,'bot':True}).encode()
    response.__enter__=Mock(return_value=response);response.__exit__=Mock(return_value=False)
    monkeypatch.setattr(channel.urllib.request,'build_opener',lambda *a:NS(open=lambda *a,**kw:response))
    assert channel.discord_identity(TOKEN)=={'id':1234567890123456789,'username':name}


def test_discord_invalid_commands_state_and_token_are_safe(runtime,capsys):
    for verb in ('pair','unpair','options'):
        extra=['--approvals=notify'] if verb=='options' else ['--account-id=1'] if verb=='unpair' else []
        with pytest.raises(channel.ChannelError) as error:runtime.execute(verb,*extra)
        assert error.value.code=='channel_not_enrolled', 'unenrolled Discord '+verb+' was admitted'
    with pytest.raises(channel.ChannelError) as error:runtime.execute('set-token','--approvals=notify',token=TOKEN+' extra')
    assert error.value.code=='invalid_token' and TOKEN not in str(error.value), 'invalid Discord credential was echoed or admitted'
    assert channel.main(['set-token','owner','discord','--approvals=notify','--token='+TOKEN])==1, 'token argument was admitted'
    captured=capsys.readouterr()
    assert TOKEN not in captured.out+captured.err, 'parser echoed a Discord token'
    assert json.loads(captured.out)==channel.failure('invalid_command'), 'Discord parser refusal changed'


def test_discord_unit_hardening_install_and_separate_identity():
    telegram=(ROOT/'deploy/runtime/systemd/bob-telegram@.service').read_text()
    discord=(ROOT/'deploy/runtime/systemd/bob-discord@.service').read_text()
    assert discord.replace('Discord','Telegram').replace('bob-discord@','bob-telegram@').replace('Environment=BOB_CHANNEL_KIND=discord\n','')==telegram, 'Discord unit lost Telegram hardening'
    assert channel.account_name({'lane_id':'123'},'discord')=='bob-d-123', 'Discord service identity is not separate'
    assert channel.account_name({'lane_id':'123'})=='bob-t-123', 'Telegram service identity changed'
    assert 'systemd/*.service' in (ROOT/'deploy/runtime/Containerfile').read_text(), 'runtime no longer installs the Discord unit'


def test_discord_clear_revokes_before_stop_failure(runtime,monkeypatch):
    runtime.execute('set-token','--approvals=decide')
    def stop(name,action,kind='telegram'):
        assert kind=='discord' and not channel.read_control(name,kind)['enrolled'], 'Discord stop preceded durable revocation'
        raise channel.ChannelError('channel_service_failed')
    monkeypatch.setattr(channel,'service',stop)
    with pytest.raises(channel.ChannelError) as error:runtime.execute('clear')
    assert error.value.code=='channel_service_failed', 'Discord stop failure was not reported'
    assert channel.read_control('owner','discord')['enrolled'] is False, 'failed stop restored Discord authority'


def test_renew_discord_preserves_generation_and_recovery_epoch(runtime,monkeypatch):
    import jwt,time
    runtime.execute('set-token','--approvals=notify')
    secret='test-key-with-at-least-32-characters'
    sys.modules['common'].read_env=lambda *a,**kw:{'JWT_SECRET':secret}
    monkeypatch.setitem(sys.modules,'settings',NS(STATE=runtime.root))
    monkeypatch.setitem(sys.modules,'pwd',NS(getpwnam=lambda n:NS(pw_uid=64002,pw_gid=64002)))
    path=runtime.root/runtime.ids['lane_id']/'credentials/active.json';path.parent.mkdir(parents=True)
    path.write_text('{"revocation_epoch":0}')
    generation=channel.read_control('owner','discord')['generation']
    claims={'sub':'owner','token_type':'channel','channel_kind':'discord','approvals':'notify',
        'channel_generation':generation,'service_epoch':0,'exp':time.time()+1}
    (channel.location('owner','discord')/'bearer').write_text(jwt.encode(claims,secret,algorithm='HS256'))
    runtime.mint.reset_mock()
    assert channel.renew('owner',kind='discord'), 'due Discord bearer was not renewed'
    assert runtime.mint.call_args.args[3]['generation']==generation, 'renewal rotated Discord control generation'
    assert runtime.mint.call_args.kwargs=={'kind':'discord'}, 'renewal minted the wrong kind'
    path.write_text('{"revocation_epoch":1}')
    assert not channel.renew('owner',kind='discord'), 'Discord renewal regranted revoked service authority'
    assert runtime.mint.call_count==1, 'recovery epoch mismatch reached mint'


def test_real_provision_selects_discord_identity_and_writable_paths(runtime,monkeypatch):
    # Exercise production provisioning with fake OS account/directory syscalls.
    namespace={};exec(compile((ROOT/'deploy/runtime/lib/channel.py').read_text(),'channel.py','exec'),namespace)
    namespace['location']=lambda n,kind='telegram':channel.location(n,kind)
    namespace['CONTROLS']=channel.CONTROLS;namespace['STATE']=channel.STATE
    common=sys.modules['common'];common.SYSTEMD=runtime.root/'systemd'
    common.root_directory=lambda p,**kw:p.mkdir(parents=True,exist_ok=True)
    writes=[]
    original=common.private_replace
    def write(p,v,uid,gid):
        writes.append((p,v,uid,gid));original(p,v,uid,gid)
    common.private_replace=write
    account=NS(pw_uid=64002,pw_gid=64002,pw_gecos='Bob isolated '+runtime.ids['lane_id']+' discord')
    lookup=Mock(side_effect=[KeyError(),account])
    monkeypatch.setitem(sys.modules,'pwd',NS(getpwnam=lookup))
    process=Mock();monkeypatch.setattr(channel.subprocess,'run',process)
    from core.worker import auth_file
    @contextmanager
    def directory(path,**kw):
        path.mkdir(parents=True,exist_ok=True);yield 123
    monkeypatch.setattr(auth_file,'directory',directory)
    chown,chmod=Mock(),Mock()
    monkeypatch.setattr(os,'fchown',chown,raising=False);monkeypatch.setattr(os,'fchmod',chmod,raising=False)
    assert namespace['provision']('owner',runtime.ids,kind='discord') is account, 'Discord provision returned wrong account'
    argv=process.call_args.args[0]
    assert argv[0]=='useradd' and argv[-1]=='bob-d-'+runtime.ids['lane_id'], 'Discord provision created a Telegram identity'
    assert '--no-create-home' in argv and '/usr/sbin/nologin' in argv, 'Discord service account gained an interactive home/shell'
    assert chown.call_args.args==(123,64002,64002) and chmod.call_args.args==(123,0o700), 'Discord private state ownership/mode changed'
    path,value,uid,gid=writes[-1]
    assert path==common.SYSTEMD/'bob-discord@owner.service.d/identity.conf', 'Discord wrote a Telegram unit drop-in'
    assert 'User=bob-d-' in value and 'SupplementaryGroups=\n' in value, 'Discord provision widened groups or selected wrong UID'
    assert str(channel.location('owner','discord')/'state') in value and '/telegram' not in value, 'Discord writable paths included Telegram state'


def test_lane_removal_clears_both_and_renewal_failure_does_not_skip_discord(runtime,monkeypatch):
    runtime.execute('set-token','--approvals=notify')
    runtime.execute('set-token','--approvals=notify',kind='telegram',token='123456:'+'x'*30)
    common=sys.modules['common']
    common.ensure_codex_home=lambda *a:None;common.private_write=common.private_replace
    common.render_env=lambda v:'';common.require_root=lambda:None;common.systemctl=Mock()
    common.writer_guard=lambda n:None;common.execution_mode=lambda:'legacy'
    monkeypatch.setitem(sys.modules,'fcntl',NS(LOCK_EX=1,flock=Mock()))
    monkeypatch.setitem(sys.modules,'pwd',NS())
    monkeypatch.setitem(sys.modules,'worker',NS(load_identity=lambda n:runtime.ids))
    namespace={};exec(compile((ROOT/'deploy/runtime/lib/lane.py').read_text(),'lane.py','exec'),namespace)
    namespace['LOCK_PATH']=str(runtime.root/'lane.lock')
    namespace['FAMILY']=runtime.root/'family'
    namespace['PORTAL']=runtime.root/'portal';namespace['PORTAL'].mkdir()
    root=namespace['FAMILY']/'owner/bob-memory';root.mkdir(parents=True);(root/'lane.env').write_text('test')
    namespace['renew_if_due']=lambda n:False
    renew=Mock(side_effect=[OSError('test'),False,False]);monkeypatch.setattr(channel,'renew',renew)
    monkeypatch.setattr(sys,'argv',['bob-lane','renew-if-due','owner'])
    assert namespace['main']()==0, 'one phone renewal failure blocked lane renewal'
    assert renew.call_count==3 and [c.kwargs['kind'] for c in renew.call_args_list[1:]]==['discord','app'], 'Telegram renewal failure skipped Discord renewal'
    monkeypatch.setattr(sys,'argv',['bob-lane','remove','owner','--keep-data'])
    assert namespace['main']()==0, 'lane removal failed with both phone links'
    assert all(not channel.read_control('owner',kind)['enrolled'] for kind in ('telegram','discord')), 'lane removal retained channel authority'
    assert (root/'.disabled').exists() and (root/'lane.env').exists(), 'lane removal lost retained data or disabled marker'


@pytest.mark.skipif(os.name!='posix' or not hasattr(os,'geteuid') or os.geteuid()!=0,reason='Linux root checks real per-UID credential isolation')
def test_linux_both_phone_uids_cannot_read_each_others_tokens():
    import pwd,subprocess,uuid
    from common import private_replace
    # No account is created or removed. Use two existing unprivileged UIDs.
    accounts={a.pw_uid:a for a in pwd.getpwall() if a.pw_uid>0}
    assert len(accounts)>=2, 'runtime lacks two unprivileged accounts for credential isolation test'
    a,b=list(accounts.values())[:2]
    folder=Path('/tmp')/('bob-discord-isolation-'+uuid.uuid4().hex);folder.mkdir(mode=0o711)
    try:
        for name,owner,other in [('telegram',a,b),('discord',b,a)]:
            path=folder/name;private_replace(path,'fake-private-token',owner.pw_uid,owner.pw_gid)
            info=path.stat()
            assert (info.st_uid,info.st_gid,info.st_mode & 0o777)==(owner.pw_uid,owner.pw_gid,0o600), 'phone token ownership/mode changed: '+name
            code='from pathlib import Path; import sys; Path(sys.argv[1]).read_bytes()'
            good=subprocess.run([sys.executable,'-c',code,str(path)],user=owner.pw_uid,group=owner.pw_gid,extra_groups=[],capture_output=True)
            bad=subprocess.run([sys.executable,'-c',code,str(path)],user=other.pw_uid,group=other.pw_gid,extra_groups=[],capture_output=True)
            assert good.returncode==0 and bad.returncode!=0, 'another phone UID could read private token: '+name
    finally:
        for path in folder.iterdir():path.unlink()
        folder.rmdir()


@pytest.mark.parametrize('kind',['telegram','discord'])
@pytest.mark.parametrize('active,sub,status,contact_state,age,expected',[
    ('active','running','0','online',0,'online'),
    ('inactive','dead','0','online',0,'stopped'),
    ('failed','failed','1','online',0,'stopped'),
    ('active','running','0','online',100,'connecting'),
    ('active','running','0','connecting',0,'connecting'),
    ('failed','failed','78','token_rejected',0,'token_rejected'),
    ('activating','auto-restart','1','online',0,'connecting'),
    ('activating','auto-restart','78','token_rejected',0,'connecting'),
])
def test_helper_link_combines_systemd_with_service_evidence(runtime,monkeypatch,kind,active,sub,status,contact_state,age,expected):
    import time
    from bobclaw_telegram.link_health import Contact
    token=TOKEN if kind=='discord' else '123456:'+'x'*30
    runtime.execute('set-token','--approvals=notify',kind=kind,token=token)
    directory=channel.location('owner',kind)/'state'
    contact=Contact(directory,clock=lambda:time.time()-age,monotonic=lambda:time.monotonic()-age)
    contact.set(contact_state)
    unit={'ActiveState':active,'SubState':sub,'ExecMainStatus':status,'ExecMainCode':'1',
          'ExecMainStartTimestampMonotonic':'1'}
    monkeypatch.setattr(channel,'unit_status',lambda n,kind='telegram':unit)
    result=runtime.execute('status',kind=kind)
    assert result['link']['state']==expected
    assert set(result['link'])=={'state','since'} and type(result['link']['since']) is int
    assert runtime.execute('status',kind=kind)['link']==result['link']
    assert token not in json.dumps(result)


@pytest.mark.parametrize('kind',['telegram','discord'])
def test_helper_since_persists_and_changes_only_with_state(runtime,monkeypatch,kind):
    from bobclaw_telegram import link_health
    from bobclaw_telegram.link_health import Contact
    now=[2000000000]
    mono=[1000]
    token=TOKEN if kind=='discord' else '123456:'+'x'*30
    runtime.execute('set-token','--approvals=notify',kind=kind,token=token)
    contact=Contact(channel.location('owner',kind)/'state',clock=lambda:now[0],monotonic=lambda:mono[0])
    contact.set('online')
    unit={'ActiveState':'active','SubState':'running','ExecMainStatus':'0','ExecMainCode':'1',
          'ExecMainStartTimestampMonotonic':'1'}
    monkeypatch.setattr(channel,'unit_status',lambda n,kind='telegram':unit)
    monkeypatch.setattr(link_health.time,'time',lambda:now[0])
    monkeypatch.setattr(link_health.time,'monotonic',lambda:mono[0])
    first=runtime.execute('status',kind=kind)['link']
    assert first=={'state':'online','since':now[0]}
    now[0]+=30;mono[0]+=30;contact.set('online')
    assert runtime.execute('status',kind=kind)['link']==first
    now[0]+=1;mono[0]+=1;contact.set('connecting')
    changed=runtime.execute('status',kind=kind)['link']
    assert changed=={'state':'connecting','since':now[0]}
    now[0]+=1;mono[0]+=1
    assert runtime.execute('status',kind=kind)['link']==changed
    # Inactive units override even very fresh online evidence.
    contact.set('online');unit.update(ActiveState='inactive',SubState='dead')
    assert runtime.execute('status',kind=kind)['link']['state']=='stopped'


def test_unit_show_closed_properties_timeout_and_no_secret_or_network(monkeypatch):
    run=Mock(return_value=NS(stdout='ActiveState=active\nSubState=running\nExecMainStatus=0\nUnwanted=private\n'))
    monkeypatch.setattr(channel.subprocess,'run',run)
    result=channel.unit_status('owner','discord')
    assert result=={'ActiveState':'active','SubState':'running','ExecMainStatus':'0'}
    args=run.call_args.args[0]
    assert args[:3]==['systemctl','show','bob-discord@owner.service']
    assert args[-1]=='--property='+','.join(channel.UNIT_PROPERTIES)
    assert run.call_args.kwargs['timeout']==3
    assert TOKEN not in repr(run.call_args)
    run.side_effect=OSError(TOKEN)
    with pytest.raises(channel.ChannelError) as error: channel.unit_status('owner')
    assert error.value.code=='channel_service_failed' and TOKEN not in str(error.value)
