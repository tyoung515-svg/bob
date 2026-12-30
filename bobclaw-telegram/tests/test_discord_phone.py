"""The shared phone surface through a fake discord.py client, without network."""
import asyncio
import logging
import re
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock

import discord
import pytest

from bobclaw_telegram.channel_state import ChannelState, FOLLOW_SECONDS, UNPAIRED_REPLY
from bobclaw_telegram.discord_transport import Transport, intents
from bobclaw_telegram.gateway_client import GatewayError
from bobclaw_telegram.phone_surface import SafeLog
from bobclaw_telegram.phone_cards import describe
from bobclaw_telegram.session_map import SessionMap
from test_phone_fixes import cards


@pytest.fixture
def phone(tmp_path):
    now = [1000.0]
    state = ChannelState(tmp_path/'state', clock=lambda:now[0])
    sessions = SessionMap(tmp_path/'sessions.db')
    room = Mock(spec_set=discord.DMChannel)
    room.typing = AsyncMock()
    messages = []
    async def send(text, **kwargs):
        message = NS(id=len(messages)+1, text=text, kwargs=kwargs)
        async def edit(*, content, **options):
            message.text, message.kwargs = content, options
            return message
        message.edit = AsyncMock(side_effect=edit)
        messages.append(message)
        return message
    room.send = AsyncMock(side_effect=send)
    room.get_partial_message = lambda identifier: messages[identifier-1]
    client = NS(get_user=lambda _:NS(dm_channel=room), fetch_user=AsyncMock())
    gateway = NS(create_conversation=AsyncMock(return_value='conversation'),
        stop_turn=AsyncMock(return_value=True),
        faces=AsyncMock(return_value=[{'id':'assistant'},{'id':'researcher'}]),
        waiting=AsyncMock(return_value={'items':[]}), request=AsyncMock(return_value={}),
        decide=AsyncMock(return_value={'state':'approved'}),
        events=AsyncMock(return_value={'head':0,'events':[]}))
    gateway.for_chat = lambda _:gateway
    async def stream(*args, **kwargs):
        yield 'Hello from Bob.'
    gateway.stream_turn = Mock(side_effect=stream)
    transport = Transport(client, NS(approvals='decide'), state, sessions, gateway, batch_delay=.001)
    async def receive(text, user=1, *, guild=None, bot=False, channel=None):
        await value.transport.on_message(NS(content=text, author=NS(id=user,bot=bot),
            guild=guild, channel=room if channel is None else channel))
    def pair(user=1):
        code,_ = state.pair()
        assert state.redeem(user,code), 'test account failed to pair'
    value=NS(state=state,sessions=sessions,room=room,client=client,gateway=gateway,
             transport=transport,receive=receive,messages=messages,pair=pair,now=now)
    yield value
    sessions.close(); state.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('prefix',['!','/',''])
async def test_pairing_dm_code_single_use_and_help_prefix(phone,prefix):
    code,_=phone.state.pair()
    await phone.receive((prefix+'start ' if prefix else '')+code)
    assert phone.state.accounts()==[1], 'DM code failed to pair the sender'
    assert '!new' in phone.messages[0].text and '/new' not in phone.messages[0].text, 'Discord pairing help used slash commands'
    await phone.receive(code,user=2)
    assert phone.state.accounts()==[1], 'one-time code paired a second account'
    assert not phone.gateway.create_conversation.called, 'pairing sent a Bob turn'


@pytest.mark.asyncio
async def test_server_other_bot_and_group_dm_are_silent(phone):
    code,_=phone.state.pair()
    await phone.receive('!start '+code,guild=NS(id=1))
    await phone.receive('!start '+code,bot=True)
    await phone.receive('!start '+code,channel=NS())
    assert not phone.messages and not phone.state.accounts(), 'non-DM or bot message produced a reply or pairing'
    assert not phone.gateway.waiting.called, 'ignored message reached the gateway'


@pytest.mark.asyncio
async def test_unpaired_throttle_wrong_code_and_other_account(phone):
    phone.pair()
    for body in ('wrong','!start ABCD2345','/status','hello'):
        await phone.receive(body,user=2)
    assert [m.text for m in phone.messages]==[UNPAIRED_REPLY], 'unpaired account got more than one fixed refusal'
    assert not phone.gateway.waiting.called and not phone.gateway.create_conversation.called, 'unpaired message reached Bob'
    phone.now[0]+=3600
    await phone.receive('again',user=2)
    assert len(phone.messages)==2, 'hourly unpaired refusal did not renew'


@pytest.mark.asyncio
async def test_plain_turn_joins_rapid_text_and_shows_typing(phone):
    phone.pair()
    await phone.receive('first /literal')
    await phone.receive('second')
    await asyncio.sleep(.03)
    assert phone.gateway.stream_turn.call_count==1, 'rapid Discord messages became separate turns'
    assert phone.gateway.stream_turn.call_args.args[1]=='first /literal\nsecond', 'Discord changed plain text'
    assert phone.room.typing.await_count>=1, 'Discord did not type during the turn'
    assert phone.messages[-1].text=='Hello from Bob.', 'Bob reply was not delivered'


@pytest.mark.asyncio
async def test_discord_bang_command_hands_off_and_renders_numbered_choices(phone):
    phone.pair()
    phone.gateway.request.return_value = {
        'handled': True, 'reply': 'Choose with /sessions.', 'action': None,
        'choices': [{'label': 'Kitchen', 'command': '/sessions 2'}],
    }
    await phone.receive('!usage')
    phone.gateway.request.assert_awaited_once_with('POST', '/commands/run', {
        'text': '/usage', 'conversation_id': None, 'surface': 'phone',
    })
    assert [message.text for message in phone.messages] == ['Choose with !sessions.', '1. !sessions 2']
    assert not phone.gateway.stream_turn.called


@pytest.mark.asyncio
@pytest.mark.parametrize('prefix',['!','/'])
@pytest.mark.parametrize('command',['new','stop','agent','agent researcher','model','effort','help','status','runs',
    'pause','resume','message','stop missing','answer','resolve','approve','reject','start'])
async def test_every_command_dispatch_and_fixed_help(phone,prefix,command):
    phone.pair()
    await phone.receive(prefix+command)
    assert phone.messages, 'command produced no receipt or usage sentence: '+command
    text=phone.messages[-1].text
    assert 'unreachable' not in text, 'command raised an unexpected error: '+command
    assert not re.search(r'/(?:new|stop|agent|model|effort|help|approve|reject|answer|start|resolve|status|runs|pause|resume|message)\b',text), 'Discord command response printed slash help'
    assert not phone.gateway.stream_turn.called, 'command was treated as plain chat'


@pytest.mark.asyncio
async def test_dm_model_and_effort_commands_set_and_clear_conversation_preferences(phone):
    phone.pair()
    phone.sessions.new_conversation(1, 'conversation')
    choice = {'backend': 'claude_code', 'model': 'sonnet', 'label': 'Claude / Sonnet',
              'available': True, 'reason': None}
    current = {'choices': [choice], 'effective': {**choice, 'source': 'agent'},
               'effort': {'choices': ['low', 'medium', 'high', 'xhigh'], 'value': None}}
    async def preferences(conversation, change=None):
        assert conversation == 'conversation'
        if change:
            if 'model' in change:
                current['effective']['source'] = 'conversation' if change['model'] else 'agent'
            else:
                current['effort']['value'] = change['effort']
        return current
    phone.gateway.preferences = AsyncMock(side_effect=preferences)
    await phone.receive('!model')
    assert '1. Claude / Sonnet' in phone.messages[-1].text
    await phone.receive('!model sonnet')
    assert 'pinned here' in phone.messages[-1].text
    await phone.receive('!effort 3')
    assert 'high (pinned here)' in phone.messages[-1].text
    await phone.receive('!effort default')
    assert 'default reasoning effort' in phone.messages[-1].text
    await phone.receive('!model default')
    assert 'set for this agent' in phone.messages[-1].text


@pytest.mark.asyncio
@pytest.mark.parametrize('item',cards(),ids=lambda c:c['kind']+'-'+c['id'])
async def test_every_card_same_sentences_and_no_buttons(phone,item,monkeypatch):
    from bobclaw_telegram import phone_cards
    monkeypatch.setattr(phone_cards.time,'time',lambda:1000)
    phone.pair()
    phone.transport.announcer.recovering=False
    if item['kind']=='builder' and item['data'].get('status'):  # Only a card that was asked here is told of later.
        await phone.transport.announcer.deliver(1,{**item,'data':{'summary':item['data']['summary'],'status':'pending'}})
    await phone.transport.announcer.deliver(1,item)
    assert phone.messages[-1].text==describe(item,prefix='!'), 'Discord card changed shared sentences'
    assert phone.transport.announcer.buttons is False, 'Discord registered buttons'
    assert not re.search(r'/(?:approve|reject|answer|start|resolve)\b',phone.messages[-1].text), 'Discord card showed a slash command'


@pytest.mark.asyncio
@pytest.mark.parametrize('prefix',['!','/'])
@pytest.mark.parametrize('kind,command,fragment',[
    ('approval','approve','Approved.'),('approval','reject','Rejected.'),
    ('builder','approve','Approved.'),('job','approve','Approved.'),
    ('gate','approve','Approved.'),('question','answer','Answered.'),
    ('flag','resolve','The decision was recorded.'),('proposal','start','Started.')])
async def test_decisions_use_same_app_operations(phone,prefix,kind,command,fragment):
    phone.pair()
    identifier='a1b2c3d4-0000-4000-8000-000000000000'
    data={'run_id':'run','revision':2,'digest':'digest','state':'proposed','runnable':True}
    item={'kind':kind,'id':identifier,'conversation_id':'origin','data':data}
    phone.state.card(1,item)
    phone.gateway.request.return_value={'revision':2,'digest':'digest','proposal':data,
                                        'run':{'id':'run','status':'running'}}
    if kind=='flag': phone.gateway.request.return_value={'resolved':True}
    suffix=' Keep going' if command=='answer' else ' inspected checked' if command=='resolve' else ''
    await phone.receive(prefix+command+' a1b2c3d4'+suffix)
    assert fragment in phone.messages[-1].text, 'decision receipt was wrong: '+kind+' '+phone.messages[-1].text
    assert not phone.state.cards(1), 'successful decision left the waiting card'
    if kind!='flag':
        assert phone.state.subscriptions()[0][1]=='origin', 'decision failed to follow the origin conversation'
        assert phone.gateway.events.called, 'decision did not register the journal follow before work'


@pytest.mark.asyncio
@pytest.mark.parametrize('code,sentence',[('expired','This expired.'),('already_decided','This was already decided.'),
    ('channel_not_allowed','Decide this in the app.'),('stale','This changed. Read its current card in the app.'),
    ('failed','Bob could not do that: the action could not be confirmed. Check its current state in the app.')])
async def test_decision_refusals_do_not_leak(phone,code,sentence):
    phone.pair(); phone.state.card(1,{'kind':'approval','id':'a1b2c3d4','data':{}})
    phone.gateway.decide.side_effect=GatewayError('PRIVATE SDK EXCEPTION',code)
    await phone.receive('!approve a1b2')
    assert phone.messages[-1].text==sentence, 'decision refusal changed or leaked an exception'


@pytest.mark.asyncio
async def test_notify_refuses_all_decisions_and_controls(phone):
    phone.pair()
    phone.transport=Transport(phone.client,NS(approvals='notify'),phone.state,phone.sessions,phone.gateway)
    for command in ('approve','reject','answer','start','resolve','pause','stop','resume','message'):
        await phone.receive('!'+command+' a1b2 guidance')
        assert phone.messages[-1].text=='Decide this in the app.', 'notify mode admitted '+command
    assert not phone.gateway.request.called and not phone.gateway.decide.called, 'notify mode sent a decision'


@pytest.mark.asyncio
async def test_long_fenced_reply_no_pings_and_complete_order(phone):
    phone.pair()
    payload=''.join(str(i%10) for i in range(5000))
    async def stream(*a,**kw):
        yield '```python\n'+payload[:1960]
        await asyncio.sleep(.001)
        yield payload[1960:]+'\n```\n@everyone @here <@123> <@&456>'
    phone.gateway.stream_turn.side_effect=stream
    await phone.receive('long reply')
    async with asyncio.timeout(1):
        while not phone.messages or '@everyone' not in phone.messages[-1].text:
            await asyncio.sleep(.001)
    assert len(phone.messages)==3, 'long Discord reply created missing or duplicate parts'
    content=''
    for message in phone.messages:
        assert len(message.text)<=2000, 'Discord message exceeded 2000 characters'
        assert message.text.count('```')%2==0, 'a Discord part broke a code fence'
        content+=''.join(c for c in re.sub(r'^\(\d+/\d+\)\n','',message.text).splitlines() if c.isdecimal())
        assert message.kwargs['allowed_mentions'].to_dict()=={'parse':[]}, 'Discord send/edit permitted a ping'
    assert content==payload, 'long reply lost, duplicated or reordered content'


@pytest.mark.asyncio
async def test_journal_waiting_dedup_restart_builder_edit_and_14_days(phone):
    phone.pair(); phone.state.subscribe(1,'conversation')
    item={'kind':'builder','id':'build','seq':'1','at':1001,'data':{'summary':'Run checks.'}}
    phone.gateway.events.return_value={'head':1,'events':[item]}
    phone.gateway.waiting.return_value={'items':[item]}
    phone.transport.announcer.recovering=False
    await phone.transport.announcer.poll_once()
    assert len(phone.messages)==1, 'journal and waiting feed announced the same card twice'
    await phone.transport.announcer.poll_once()
    assert len(phone.messages)==1, 'durable announcement receipt was ignored'
    finished={**item,'data':{**item['data'],'status':'allowed','execution_state':'completed'}}
    phone.gateway.events.return_value={'head':2,'events':[{**finished,'seq':'2'}]}
    phone.gateway.waiting.return_value={'items':[finished]}
    await phone.transport.announcer.poll_once()
    assert len(phone.messages)==1 and 'finished' in phone.messages[0].text, 'Builder result did not edit its original Discord card'
    reopened=ChannelState(phone.state.directory,clock=lambda:phone.now[0])
    other=Transport(phone.client,NS(approvals='decide'),reopened,phone.sessions,phone.gateway)
    await other.announcer.poll_once(); reopened.close()
    assert len(phone.messages)==1, 'restart lost Discord delivery receipts'
    phone.now[0]+=FOLLOW_SECONDS+1
    phone.gateway.events.reset_mock()
    await phone.transport.announcer.poll_once()
    assert not phone.gateway.events.called, 'inactive conversation was polled after fourteen days'


def test_no_privileged_intents_and_log_redaction():
    flags=intents()
    assert flags.dm_messages and not flags.guild_messages, 'Discord intents are wider than DMs'
    assert not flags.message_content and not flags.members and not flags.presences, 'Discord requested privileged intents'
    token='A'*24+'.'+'B'*6+'.'+'C'*38
    record=logging.LogRecord('discord.http',logging.WARNING,'',1,'token=%s Bot %s',(token,token),None)
    SafeLog('different-configured-token').filter(record)
    assert token not in record.getMessage() and 'C'*38 not in record.getMessage(), 'token-shaped Discord credential reached a log'


@pytest.mark.asyncio
@pytest.mark.parametrize('prefix',['!','/'])
@pytest.mark.parametrize('command',['pause','stop','resume','message'])
async def test_run_controls_success_with_both_prefixes(phone,prefix,command):
    phone.pair()
    phone.state.card(1,{'kind':'run','id':'a1b2c3d4','conversation_id':'origin','data':{}})
    phone.gateway.request.return_value={'run':{'id':'a1b2c3d4','status':'running','revision':2,
        'stages':[{'key':'work','kind':'agent','state':'running'}]}}
    await phone.receive(prefix+command+' a1b2 guidance')
    call=phone.gateway.request.call_args
    assert call.args[0]=='POST', 'run control never sent its existing write operation'
    assert call.args[1]=='/workflow-runs/a1b2c3d4/'+('messages' if command=='message' else command), 'Discord selected the wrong run operation'
    assert 'unreachable' not in phone.messages[-1].text, 'Discord run control failed'


@pytest.mark.asyncio
async def test_unpair_while_debouncing_never_reaches_bob(phone):
    phone.pair()
    await phone.receive('queued')
    phone.state.unpair(1)
    await asyncio.sleep(.03)
    assert not phone.gateway.create_conversation.called and not phone.gateway.stream_turn.called, 'queued Discord message bypassed unpair'


@pytest.mark.asyncio
async def test_packaged_discord_client_configuration_no_network(tmp_path,monkeypatch):
    from bobclaw_telegram.config import Config,load_config
    from bobclaw_telegram.discord_transport import build_client
    from pathlib import Path
    import json
    token='A'*24+'.'+'B'*6+'.'+'C'*38
    with monkeypatch.context() as patch:
        def read(path,*a,**kw):
            return token if path.name=='bot-token' else json.dumps({'enrolled':True,'gateway_port':7836,'approvals':'notify'})
        patch.setattr(Path,'read_text',read)
        patch.setattr(Path,'is_file',lambda p:True)
        loaded=load_config({'BOB_CHANNEL_LANE':'owner','BOB_CHANNEL_KIND':'discord'})
        assert loaded.kind=='discord' and loaded.channel_directory.name=='discord', 'Discord configuration selected Telegram files'
        assert token not in repr(loaded), 'Discord configuration repr leaked token'
    config=Config(token,frozenset(),channel_directory=tmp_path,approvals='notify',kind='discord')
    monkeypatch.setenv('BOB_CHANNEL_BEARER_FILE','test-reset-by-monkeypatch')
    client=build_client(config)
    assert client.intents.value==intents().value, 'actual Discord client widened intents'
    assert client.allowed_mentions.to_dict()=={'parse':[]}, 'actual Discord client enabled mentions'
    await client.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('words',['!!! it works','!important: read the plan first','/usr/lib is full, why?','/newer than this','!'])
async def test_text_that_only_looks_like_a_command_reaches_bob(phone,words):
    phone.pair()
    await phone.receive(words)
    await asyncio.sleep(.05)
    assert phone.gateway.stream_turn.called, 'ordinary words starting with ! or / were answered with the command list: '+words
    assert phone.gateway.stream_turn.call_args.args[1]==words, 'the owner\'s words were changed on the way to Bob'


@pytest.mark.asyncio
@pytest.mark.parametrize('typed',['!Help','!HELP','/Help'])
async def test_a_capitalised_command_is_still_a_command(phone,typed):
    phone.pair()
    await phone.receive(typed)
    assert '!new' in phone.messages[-1].text, 'a capitalised command did not print the command list'
    assert not phone.gateway.stream_turn.called, 'a capitalised command was sent to Bob as words'


@pytest.mark.asyncio
async def test_a_capitalised_start_still_pairs(phone):
    code,_=phone.state.pair()
    await phone.receive('!Start '+code)
    assert phone.state.accounts()==[1], 'a phone keyboard capital stopped the pairing code from working'


@pytest.mark.asyncio
async def test_a_failure_card_is_answered_by_command_not_by_a_button(phone):
    phone.pair()
    phone.state.card(1,{'kind':'flag','id':'abcd1234','data':{}})
    await phone.receive('!approve abcd')
    text=phone.messages[-1].text
    assert 'button' not in text.lower(), 'Discord has no buttons, but the reply pointed at one: '+text
    assert '!resolve' in text, 'the reply did not give the command to type: '+text


def test_the_waiting_note_and_the_per_account_client_are_discord_ones():
    from bobclaw_telegram.discord_transport import DiscordGateway
    state=NS(active_conversations=set())
    client=DiscordGateway(NS(), state).for_chat(7)
    assert type(client) is DiscordGateway and client.chat==7, 'the per-account client lost its Discord wording'
    assert 'button' not in client.approval_note.lower(), 'the approval note points at buttons Discord does not have'


@pytest.mark.asyncio
async def test_one_account_lookup_serves_many_announcements(phone):
    phone.pair()
    lookups=[]
    phone.client.get_user=lambda identifier:(lookups.append(identifier),NS(dm_channel=phone.room))[1]
    for words in ('one','two','three'):
        await phone.transport.send(1,words,{})
    assert lookups==[1], 'each announcement asked Discord for the account again'
    assert [m.text for m in phone.messages]==['one','two','three'], 'announcements were lost or reordered'


@pytest.mark.parametrize('failure,code,sentence',[
    (discord.LoginFailure('Improper token has been passed.'),78,'Discord rejected the bot token'),
    (OSError('Temporary failure in name resolution'),1,'Discord could not be reached'),
])
def test_a_service_that_cannot_start_says_so_in_one_line(monkeypatch,capsys,failure,code,sentence):
    from bobclaw_telegram import __main__ as entry, discord_transport
    secret='made-up-bot-token-used-only-in-this-test'
    def run(token, **kwargs):
        raise failure
    monkeypatch.setattr(entry,'load_config',lambda:NS(kind='discord',bot_token=secret))
    monkeypatch.setattr(discord_transport,'build_client',lambda config:NS(run=run))
    with pytest.raises(SystemExit) as stopped:
        entry.main()
    printed=capsys.readouterr().err
    assert stopped.value.code==code, 'the exit code decides whether the unit tries again: '+repr(stopped.value.code)
    assert sentence in printed and printed.count('\n')==1, 'a failed start must be one plain line: '+printed
    assert secret not in printed and 'Traceback' not in printed, 'a failed start printed the token or a traceback'


def test_the_unit_does_not_retry_a_rejected_token():
    from pathlib import Path
    from bobclaw_telegram.__main__ import REJECTED_TOKEN_EXIT
    unit=(Path(__file__).resolve().parents[2]/'deploy/runtime/systemd/bob-discord@.service').read_text()
    assert 'RestartPreventExitStatus='+str(REJECTED_TOKEN_EXIT)+'\n' in unit, 'a rejected token would be retried every ten seconds for ever'
