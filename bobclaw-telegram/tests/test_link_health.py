"""Contact, lifecycle and retention checks using the installed SDK loops."""
import asyncio
import json
import logging
import sqlite3
import time
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

import aiohttp
import discord
import pytest
from telegram.error import InvalidToken, NetworkError, TimedOut
from telegram.request import HTTPXRequest
from telegram.ext import Updater

from bobclaw_telegram.channel_state import ChannelState
from bobclaw_telegram.config import Config
from bobclaw_telegram.link_health import Contact, read_contact, resolve_link, maintenance
from bobclaw_telegram.telegram_health import ContactBot
from bobclaw_telegram import __main__ as entry, packaged, discord_transport

TOKEN = '123456:'+'secretTOKEN'*4
DISCORD_TOKEN = 'A'*24+'.'+'B'*6+'.'+'C'*38


def test_contact_only_states_times_throttle_and_rejection_latch(tmp_path):
    now, mono = [1000], [100]
    contact = Contact(tmp_path, clock=lambda:now[0], monotonic=lambda:mono[0])
    first = (tmp_path/'contact.json').read_bytes()
    now[0] += 10; mono[0] += 10
    contact.set('connecting')
    assert (tmp_path/'contact.json').read_bytes() == first
    contact.set('online')
    online = read_contact(tmp_path)
    assert online == dict(state='online', since=1010, updated=1010, monotonic=110000000)
    now[0] += 30; mono[0] += 30
    contact.set('online')
    assert read_contact(tmp_path)['since'] == 1010
    assert read_contact(tmp_path)['updated'] == 1040
    for state in ('connecting','online','token_rejected'):
        now[0] += 1; mono[0] += 1
        contact.set(state)
        assert read_contact(tmp_path)['state'] == state
        assert set(read_contact(tmp_path)) == {'state','since','updated','monotonic'}
    contact.set('online')
    assert read_contact(tmp_path)['state'] == 'token_rejected'
    assert TOKEN not in (tmp_path/'contact.json').read_text()
    restarted = Contact(tmp_path, clock=lambda:now[0], monotonic=lambda:mono[0])
    assert restarted.state == 'connecting'


@pytest.mark.parametrize('body',[{}, [], {'state':'online','since':1,'updated':1,'monotonic':1,'token':TOKEN},
    {'state':'online','since':True,'updated':1,'monotonic':1}, 'x'*2000])
def test_bad_contact_is_not_evidence(tmp_path, body):
    (tmp_path/'contact.json').write_text(json.dumps(body))
    assert read_contact(tmp_path) is None


@pytest.mark.parametrize('kind',['telegram','discord'])
@pytest.mark.parametrize('state',['online','connecting','stopped','token_rejected'])
def test_resolved_state_and_stable_since(kind,state):
    contact = dict(state='online',since=950,updated=990,monotonic=990000000)
    unit = dict(ActiveState='active',SubState='running',ExecMainStatus='0',ExecMainCode='1',
                ExecMainStartTimestampMonotonic='900000000')
    if state == 'connecting': contact['updated'] = 800; contact['monotonic'] = 800000000
    elif state in {'stopped','token_rejected'}:
        unit.update(ActiveState='failed',SubState='failed',ExecMainStatus='78' if state=='token_rejected' else '1')
    first = resolve_link(contact,unit,now=1000,monotonic=1000)
    assert first['state'] == state
    assert type(first['since']) is int and set(first)=={'state','since'}
    assert resolve_link(contact,unit,first,now=1001,monotonic=1001) == first
    unit.update(ActiveState='activating',SubState='auto-restart')
    changed = resolve_link(contact,unit,first,now=1100,monotonic=1100)
    assert changed['state']=='connecting'
    if state != 'connecting': assert changed['since'] != first['since']


def test_dead_unit_and_new_incarnation_cannot_inherit_online():
    contact=dict(state='online',since=950,updated=999,monotonic=999000000)
    dead=dict(ActiveState='inactive',SubState='dead',ExecMainStatus='0',ExecMainCode='1',ExecMainStartTimestampMonotonic='900000000')
    assert resolve_link(contact,dead,now=1000,monotonic=1000)['state']=='stopped'
    live={**dead,'ActiveState':'active','SubState':'running','ExecMainStartTimestampMonotonic':'999500000'}
    assert resolve_link(contact,live,now=1000,monotonic=1000)['state']=='connecting'
    assert resolve_link(contact,{**dead,'ExecMainStatus':'78','ExecMainCode':'2'},now=1000,monotonic=1000)['state']=='stopped'


@pytest.mark.asyncio
async def test_telegram_actual_updater_loop_loss_regain_and_rejection(tmp_path,monkeypatch):
    contact=Contact(tmp_path)
    observed=[]
    calls=[0]
    async def request(self,url,method,**kwargs):
        if url.endswith('/getMe'):
            return 200,json.dumps({'ok':True,'result':{'id':1,'is_bot':True,'first_name':'Test','username':'test_bot'}}).encode()
        if url.endswith('/deleteWebhook'): return 200,b'{"ok":true,"result":true}'
        assert url.endswith('/getUpdates')
        observed.append(read_contact(tmp_path)['state'])
        calls[0]+=1
        if calls[0]==1: return 200,b'{"ok":true,"result":[]}'
        if calls[0]==2: raise TimedOut(TOKEN)
        if calls[0]==3: return 200,b'{"ok":true,"result":[]}'
        return 401,json.dumps({'ok':False,'description':TOKEN}).encode()
    monkeypatch.setattr(HTTPXRequest,'do_request',request)
    bot=ContactBot(TOKEN,contact)
    updater=Updater(bot,asyncio.Queue())
    await updater.initialize()
    await updater.start_polling(bootstrap_retries=0)
    try:
        async def refused():
            while not contact.rejected: await asyncio.sleep(.001)
        await asyncio.wait_for(refused(),3)
        assert observed[:4]==['connecting','online','connecting','online']
        assert read_contact(tmp_path)['state']=='token_rejected'
        assert calls[0]==4, 'a refused token must not cause another long poll'
    finally:
        await updater.stop()
        await updater.shutdown()
    assert set(read_contact(tmp_path))=={'state','since','updated','monotonic'}
    assert TOKEN not in (tmp_path/'contact.json').read_text()


@pytest.mark.parametrize('failure,code,sentence',[
    (InvalidToken(TOKEN),78,'Telegram rejected the bot token'),
    (TimedOut(TOKEN),1,'Telegram could not be reached'),
    (NetworkError(TOKEN),1,'Telegram could not be reached')])
def test_telegram_start_exit_codes_and_safe_line(tmp_path,monkeypatch,capsys,failure,code,sentence):
    contact=Contact(tmp_path)
    def fail(**kwargs): raise failure
    monkeypatch.setattr(entry,'load_config',lambda:NS(kind='telegram',bot_token=TOKEN,channel_directory=tmp_path))
    monkeypatch.setattr(entry,'build_app',lambda _:NS(run_polling=fail,bot_data={'contact':contact}))
    with pytest.raises(SystemExit) as error: entry.main()
    output=capsys.readouterr().err
    assert error.value.code==code
    assert output.count('\n')==1 and sentence in output and TOKEN not in output and 'Traceback' not in output
    assert contact.state==('token_rejected' if code==78 else 'connecting')


def test_telegram_running_refusal_exits_78_through_real_runner(tmp_path,monkeypatch,capsys,caplog):
    calls=[0]
    async def request(self,url,method,**kwargs):
        if url.endswith('/getMe'):
            return 200,b'{"ok":true,"result":{"id":1,"is_bot":true,"first_name":"Test","username":"test_bot"}}'
        if url.endswith('/deleteWebhook'): return 200,b'{"ok":true,"result":true}'
        if url.endswith('/getMyCommands'): return 200,b'{"ok":true,"result":[]}'
        if url.endswith('/setMyCommands'): return 200,b'{"ok":true,"result":true}'
        calls[0]+=1
        if calls[0]==1: return 200,b'{"ok":true,"result":[]}'
        return 401,json.dumps({'ok':False,'description':TOKEN}).encode()
    monkeypatch.setattr(HTTPXRequest,'do_request',request)
    monkeypatch.setattr(packaged.Announcer,'poll_once',AsyncMock())
    config=Config(TOKEN,frozenset(),channel_directory=tmp_path,approvals='notify')
    monkeypatch.setattr(entry,'load_config',lambda:config)
    with pytest.raises(SystemExit) as error: entry.main()
    assert error.value.code==78 and calls[0]==2
    printed=capsys.readouterr().err
    assert printed.count('\n')==1 and TOKEN not in printed+caplog.text
    assert read_contact(tmp_path/'state')['state']=='token_rejected'


@pytest.mark.asyncio
async def test_discord_real_reconnect_loop_ready_loss_resume_and_4004(tmp_path,monkeypatch):
    client=discord_transport.build_client(Config(DISCORD_TOKEN,frozenset(),channel_directory=tmp_path,kind='discord'))
    await client._async_setup_hook()
    observed=[]
    attempts=[0]
    class Socket:
        open=False
        sequence=1;session_id='test';gateway='wss://example.invalid'
        async def poll_event(self):
            observed.append(read_contact(tmp_path/'state')['state'])
            if attempts[0]==1:
                raise discord.gateway.ReconnectWebSocket(None,resume=True)
            raise discord.ConnectionClosed(NS(close_code=4004),shard_id=None)
    async def connect(cls, actual, **kwargs):
        attempts[0]+=1
        actual.dispatch('ready' if attempts[0]==1 else 'resumed')
        return Socket()
    # This drives discord.Client.connect, including its own reconnect branch.
    monkeypatch.setattr(discord.gateway.DiscordWebSocket,'from_client',classmethod(connect))
    original=client.dispatch
    transitions=[]
    def dispatch(event,*args,**kwargs):
        original(event,*args,**kwargs)
        if event in {'ready','disconnect','resumed'}: transitions.append(read_contact(tmp_path/'state')['state'])
    client.dispatch=dispatch
    with pytest.raises(discord.ConnectionClosed) as error: await client.connect()
    assert error.value.code==4004 and attempts[0]==2
    assert transitions==['online','connecting','online','connecting']
    assert observed==['online','online']
    assert read_contact(tmp_path/'state')['state']=='token_rejected'
    assert set(read_contact(tmp_path/'state'))=={'state','since','updated','monotonic'}
    assert DISCORD_TOKEN not in (tmp_path/'state/contact.json').read_text()
    await client.close()


@pytest.mark.asyncio
async def test_discord_gateway_unreachable_start_uses_actual_loop(tmp_path,monkeypatch):
    client=discord_transport.build_client(Config(DISCORD_TOKEN,frozenset(),channel_directory=tmp_path,kind='discord'))
    await client._async_setup_hook()
    attempts=[0]
    elapsed=[0]
    class Socket:
        open=False
        async def poll_event(self):
            await client.close()
            raise aiohttp.ClientConnectionError(DISCORD_TOKEN)
    async def connect(cls, actual, **kwargs):
        assert actual is client and read_contact(tmp_path/'state')['state']=='connecting'
        attempts[0]+=1
        if elapsed[0] < 60:
            raise aiohttp.ClientConnectionError(DISCORD_TOKEN)
        actual.dispatch('ready')
        return Socket()
    async def sleep(seconds):
        elapsed[0] += seconds
    monkeypatch.setattr(discord.client.asyncio,'sleep',sleep)
    monkeypatch.setattr(discord.client.ExponentialBackoff,'delay',lambda self: 30)
    monkeypatch.setattr(discord.gateway.DiscordWebSocket,'from_client',classmethod(connect))
    await client.connect()
    assert attempts[0]==3 and elapsed[0]>=60
    await client.close()


@pytest.mark.parametrize('failure,code',[
    (discord.ConnectionClosed(NS(close_code=4004),shard_id=None),78),
    (discord.HTTPException(NS(status=401,reason='Unauthorized'),{'message':DISCORD_TOKEN,'code':0}),78),
    (aiohttp.ClientConnectionError(DISCORD_TOKEN),1),
    (discord.GatewayNotFound(),1)])
def test_discord_exit_classification(tmp_path,monkeypatch,capsys,failure,code):
    contact=Contact(tmp_path)
    def fail(*args,**kwargs): raise failure
    monkeypatch.setattr(entry,'load_config',lambda:NS(kind='discord',bot_token=DISCORD_TOKEN))
    monkeypatch.setattr(discord_transport,'build_client',lambda _:NS(run=fail,contact=contact))
    with pytest.raises(SystemExit) as error: entry.main()
    output=capsys.readouterr().err
    assert error.value.code==code
    assert output.count('\n')==1 and DISCORD_TOKEN not in output and 'Traceback' not in output
    assert contact.state==('token_rejected' if code==78 else 'connecting')


def test_old_database_opens_and_prunes_only_terminal_delivered_cards(tmp_path):
    now=[1000]
    directory=tmp_path/'state';directory.mkdir()
    db=sqlite3.connect(directory/'channel.sqlite3')
    # Exact pre-CH4 column lists: no stored column or link snapshot.
    db.executescript('''CREATE TABLE cards (recipient INTEGER,id TEXT,payload TEXT NOT NULL,PRIMARY KEY(recipient,id));
        CREATE TABLE callbacks(token TEXT PRIMARY KEY,recipient INTEGER,payload TEXT NOT NULL);
        CREATE TABLE card_messages(recipient INTEGER,id TEXT,message_id INTEGER,PRIMARY KEY(recipient,id));''')
    db.execute('INSERT INTO cards VALUES (1,?,?)',('old',json.dumps({'id':'old','kind':'approval','data':{'status':'approved'}})))
    db.commit();db.close()
    state=ChannelState(directory,clock=lambda:now[0])
    code,_=state.pair();assert state.redeem(1,code)
    items=[{'id':'done','kind':'builder','data':{'status':'allowed','execution_state':'completed'}},
        {'id':'pending','kind':'approval','data':{'status':'pending'}},
        {'id':'expired','kind':'question','data':{'expires_at':1200}},
        {'id':'executing','kind':'builder','data':{'status':'allowed','execution_state':'running','expires_at':1200}},
        {'id':'unsent','kind':'approval','data':{'status':'expired'}},
        {'id':'unknown','kind':'flag','data':{'status':'open'}}]
    for item in items:
        state.card(1,item);state.card_message(1,item['id'],42)
        state.callback(1,{'item':item,'action':'approve'})
        if item['id']!='unsent': state.delivered(1,'source:'+item['kind']+':'+item['id'])
    state.delivered(1,'source:approval:old')
    state.card_message(1,'orphan-after-approval',99)
    state.attempting(1,'unfinished:part:1')
    # Even old sent receipts are required for the indefinitely replayable feed.
    state.delivered(1,'source:receipt:old-receipt')
    assert not state.prune_batch()
    assert len(state.cards(1))==7, 'migration must give old rows a full retention interval'
    now[0]+=31*86400
    count=0
    while state.prune_batch(limit=2):
        count+=1
        assert count<30, 'bounded pruning failed to finish'
    assert {c['id'] for c in state.cards(1)}=={'pending','executing','unsent','unknown'}
    assert state.card_message(1,'done') is None
    assert state.card_message(1,'orphan-after-approval')==99
    assert state.delivery(1,'source:receipt:old-receipt')[0]==1
    assert state.delivery(1,'unfinished:part:1')==(0,1)
    assert state.db.execute('SELECT COUNT(*) FROM callbacks').fetchone()[0]==4
    state.close()
    reopened=ChannelState(directory)
    assert reopened.accounts()==[1] and reopened.card_message(1,'pending')==42
    reopened.close()


@pytest.mark.asyncio
async def test_maintenance_runs_at_start_and_daily_in_batches(monkeypatch):
    calls=[];sleeps=[]
    state=NS(prune_batch=lambda:(calls.append('batch'),len(calls)==1)[1])
    async def sleep(seconds):
        sleeps.append(seconds)
        if sleeps.count(30)>2880: raise asyncio.CancelledError()
    monkeypatch.setattr('bobclaw_telegram.link_health.asyncio.sleep',sleep)
    with pytest.raises(asyncio.CancelledError): await maintenance(state)
    assert sleeps[0]==0 and len(calls)==3


@pytest.mark.asyncio
async def test_a_failed_prune_does_not_stop_the_heartbeat(tmp_path,monkeypatch,caplog):
    now,mono=[1000],[100]
    contact=Contact(tmp_path,clock=lambda:now[0],monotonic=lambda:mono[0])
    contact.set('online')
    def broken(): raise sqlite3.OperationalError('database or disk is full: '+TOKEN)
    beats=[]
    async def sleep(seconds):
        now[0]+=seconds; mono[0]+=seconds; beats.append(seconds)
        if len(beats)>3: raise asyncio.CancelledError()
    monkeypatch.setattr('bobclaw_telegram.link_health.asyncio.sleep',sleep)
    with caplog.at_level(logging.WARNING), pytest.raises(asyncio.CancelledError):
        await maintenance(NS(prune_batch=broken),contact)
    record=read_contact(tmp_path)
    assert record['state']=='online' and record['updated']==1090, 'A failed prune stopped the contact heartbeat'
    assert TOKEN not in caplog.text and 'could not be pruned' in caplog.text


def test_a_record_that_cannot_be_written_never_raises_into_the_link(tmp_path,monkeypatch):
    now,mono=[1000],[100]
    contact=Contact(tmp_path,clock=lambda:now[0],monotonic=lambda:mono[0])
    real=discord_transport.os.replace
    def full(*args): raise OSError(28,'No space left on device')
    monkeypatch.setattr('bobclaw_telegram.link_health.os.replace',full)
    contact.set('online')  # called from inside a poll or a gateway event
    assert contact.state=='online' and read_contact(tmp_path)['state']=='connecting'
    monkeypatch.setattr('bobclaw_telegram.link_health.os.replace',real)
    now[0]+=1; mono[0]+=1
    contact.set('online')  # not throttled: the failed write did not count as written
    assert read_contact(tmp_path)==dict(state='online',since=1000,updated=1001,monotonic=101000000)


@pytest.mark.asyncio
@pytest.mark.parametrize('login',[True,False],ids=['login-401','running-rest-401'])
async def test_discord_actual_http_auth_refusal_is_latched(tmp_path,monkeypatch,login):
    # static_login is the real SDK method; request raises the class that its
    # HTTP stack constructs for a 401. The service observes the same boundary.
    async def refused(self,*args,**kwargs):
        raise discord.HTTPException(NS(status=401,reason='Unauthorized'),{'message':DISCORD_TOKEN,'code':0})
    monkeypatch.setattr(discord.http.HTTPClient,'request',refused)
    client=discord_transport.build_client(Config(DISCORD_TOKEN,frozenset(),channel_directory=tmp_path,kind='discord'))
    await client._async_setup_hook()
    with pytest.raises(discord.LoginFailure):
        if login:
            await client.login(DISCORD_TOKEN)
        else:
            client.dispatch('ready')
            await client.http.request(discord.http.Route('GET','/users/@me'))
    assert read_contact(tmp_path/'state')['state']=='token_rejected'
    assert DISCORD_TOKEN not in (tmp_path/'state/contact.json').read_text()
    await client.close()


def test_discord_real_runner_exit_and_log_secrecy(tmp_path,monkeypatch,capsys,caplog):
    # Preserve Client.run/start/connect and the actual SDK reconnect loop.
    # Login is a local fixture here; actual static_login refusal is tested above.
    async def login(self,token):
        await self._async_setup_hook()
    monkeypatch.setattr(discord.Client,'login',login)
    class Socket:
        open=False
        async def poll_event(self):
            raise discord.ConnectionClosed(NS(close_code=4004),shard_id=None)
    async def connect(cls,client,**kwargs):
        client.dispatch('ready')
        return Socket()
    monkeypatch.setattr(discord.gateway.DiscordWebSocket,'from_client',classmethod(connect))
    config=Config(DISCORD_TOKEN,frozenset(),channel_directory=tmp_path,kind='discord')
    monkeypatch.setattr(entry,'load_config',lambda:config)
    with pytest.raises(SystemExit) as error: entry.main()
    assert error.value.code==78
    output=capsys.readouterr().err
    assert output.count('\n')==1 and DISCORD_TOKEN not in output+caplog.text and 'Traceback' not in output
    assert read_contact(tmp_path/'state')['state']=='token_rejected'


def test_recovered_stale_poll_starts_new_online_since():
    unit=dict(ActiveState='active',SubState='running',ExecMainStartTimestampMonotonic='1')
    contact=dict(state='online',since=800,updated=1000,monotonic=1000000000)
    assert resolve_link(contact,unit,{'state':'connecting','since':950},now=1001,monotonic=1001)=={'state':'online','since':1000}


def test_pruning_scans_live_rows_in_bounded_batches_and_unpaired_receipts_go(tmp_path):
    state=ChannelState(tmp_path,clock=lambda:1000)
    code,_=state.pair();assert state.redeem(1,code)
    for i in range(7):
        state.delivered(1,str(i))
        state.card(1,{'id':str(i),'kind':'approval','data':{}})
    state.delivered(99,'former-owner')
    batches=0
    while state.prune_batch(limit=2):
        batches+=1
        assert batches<20
    assert batches>=3, 'a batch must not scan all live rows just because none are removable'
    assert state.delivery(99,'former-owner')==(0,0)
    assert len(state.cards(1))==7
    assert state.delivery(1,'0')==(1,1)
    state.close()


@pytest.mark.parametrize('kind',['telegram','discord'])
def test_actual_sdk_initialization_has_one_safe_failure_line(tmp_path,monkeypatch,capsys,caplog,kind):
    token=TOKEN if kind=='telegram' else DISCORD_TOKEN
    if kind=='telegram':
        async def request(self,url,method,**kwargs):
            return 401,json.dumps({'ok':False,'description':token}).encode()
        monkeypatch.setattr(HTTPXRequest,'do_request',request)
    else:
        async def request(self,*args,**kwargs):
            raise discord.HTTPException(NS(status=401,reason='Unauthorized'),{'message':token,'code':0})
        monkeypatch.setattr(discord.http.HTTPClient,'request',request)
    config=Config(token,frozenset(),channel_directory=tmp_path,kind=kind)
    monkeypatch.setattr(entry,'load_config',lambda:config)
    with pytest.raises(SystemExit) as error: entry.main()
    assert error.value.code==78
    output=capsys.readouterr().err
    assert output.count('\n')==1 and token not in output+caplog.text and 'Traceback' not in output
    contact=read_contact(tmp_path/'state')
    assert contact['state']=='token_rejected'
    assert set(contact)=={'state','since','updated','monotonic'}


def test_online_since_tracks_recovery_between_helper_reads():
    unit=dict(ActiveState='active',SubState='running',ExecMainStartTimestampMonotonic='1')
    contact=dict(state='online',since=990,updated=1000,monotonic=1000000000)
    assert resolve_link(contact,unit,{'state':'online','since':900},now=1001,monotonic=1001)=={'state':'online','since':990}


@pytest.mark.asyncio
async def test_discord_refused_send_does_not_close_from_its_own_task(tmp_path,monkeypatch):
    async def refused(self,*args,**kwargs):
        raise discord.HTTPException(NS(status=401,reason='Unauthorized'),{'message':DISCORD_TOKEN,'code':0})
    monkeypatch.setattr(discord.http.HTTPClient,'request',refused)
    client=discord_transport.build_client(Config(DISCORD_TOKEN,frozenset(),channel_directory=tmp_path,kind='discord'))
    await client._async_setup_hook()
    client.dispatch('ready')
    client.announcements=asyncio.create_task(client.http.request(discord.http.Route('GET','/users/@me')))
    with pytest.raises(discord.LoginFailure): await client.announcements
    await asyncio.wait_for(client.close(),1)
    assert client.is_closed() and read_contact(tmp_path/'state')['state']=='token_rejected'



def test_subscription_expiry_is_bounded_and_reusing_it_starts_a_new_follow(tmp_path):
    now=[1000]
    state=ChannelState(tmp_path,clock=lambda:now[0])
    code,_=state.pair();assert state.redeem(1,code)
    state.subscribe(1,'old');state.advance(1,'old',12)
    now[0]+=15*86400
    assert state.subscriptions()==[]
    state.subscribe(1,'old')
    assert state.subscriptions()==[(1,'old',now[0],0)]
    state.subscribe(1,'to-prune')
    now[0]+=15*86400
    state.subscribe(1,'live')
    while state.prune_batch(limit=1): pass
    assert state.db.execute('SELECT conversation FROM subscriptions').fetchall()==[('live',)]
    state.close()



@pytest.mark.asyncio
async def test_telegram_shutdown_acknowledgement_refusal_cannot_hang(tmp_path,monkeypatch):
    from datetime import timedelta
    async def request(self,url,method,**kwargs):
        if url.endswith('/getMe'):
            return 200,b'{"ok":true,"result":{"id":1,"is_bot":true,"first_name":"Test"}}'
        return 401,json.dumps({'ok':False,'description':TOKEN}).encode()
    monkeypatch.setattr(HTTPXRequest,'do_request',request)
    contact=Contact(tmp_path)
    bot=ContactBot(TOKEN,contact)
    await bot.initialize()
    try:
        with pytest.raises(InvalidToken):
            await asyncio.wait_for(bot.get_updates(timeout=timedelta(0)),1)
        assert contact.rejected
    finally:
        await bot.shutdown()



def test_telegram_startup_and_first_poll_retry_in_one_runner(tmp_path,monkeypatch,capsys,caplog):
    from bobclaw_telegram import messenger

    calls = []
    waits = []
    async def sleep(delay):
        waits.append(delay)
    monkeypatch.setattr(messenger, 'sleep', sleep)
    async def request(self,url,method,**kwargs):
        endpoint = url.rsplit('/', 1)[-1]
        calls.append(endpoint)
        if url.endswith('/getMe'):
            assert read_contact(tmp_path/'state')['state'] == 'connecting'
            if sum(waits) < 61:
                raise TimedOut(TOKEN)
            return 200,b'{"ok":true,"result":{"id":1,"is_bot":true,"first_name":"Test"}}'
        if url.endswith('/deleteWebhook'): return 200,b'{"ok":true,"result":true}'
        if url.endswith('/getMyCommands'): return 200,b'{"ok":true,"result":[]}'
        if url.endswith('/setMyCommands'): return 200,b'{"ok":true,"result":true}'
        assert endpoint == 'getUpdates'
        if calls.count(endpoint) <= 2:
            assert read_contact(tmp_path/'state')['state'] == 'connecting'
            raise TimedOut(TOKEN)
        if calls.count(endpoint) == 3:
            return 200,b'{"ok":true,"result":[]}'
        return 401,b'{"ok":false,"description":"Unauthorized"}'
    monkeypatch.setattr(HTTPXRequest,'do_request',request)
    monkeypatch.setattr(packaged.Announcer,'poll_once',AsyncMock())
    config=Config(TOKEN,frozenset(),channel_directory=tmp_path)
    monkeypatch.setattr(entry,'load_config',lambda:config)
    with pytest.raises(SystemExit) as error: entry.main()
    assert error.value.code==78
    output=capsys.readouterr().err
    assert output.count('\n')==1 and TOKEN not in output+caplog.text and 'Traceback' not in output
    assert read_contact(tmp_path/'state')['state']=='token_rejected'
    assert calls.count('deleteWebhook') == 1 and calls.count('getUpdates') == 4
    assert waits[:6] == [1, 2, 4, 8, 16, 30]
    assert 'Telegram startup getMe TimedOut' in caplog.text
