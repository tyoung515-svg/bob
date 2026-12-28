"""CH2 phone work surface; all transports are fake, no Telegram API."""
import asyncio
import json
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock,Mock
import pytest
from bobclaw_telegram.channel_state import ChannelState
from bobclaw_telegram.session_map import SessionMap
from bobclaw_telegram.packaged import Announcer,Gateway,build_phone_handlers,reply_parts
from bobclaw_telegram.phone_surface import build_phone_handlers as shared_handlers, command_text, HELP
from bobclaw_telegram.phone_cards import describe,actions,act,control


@pytest.fixture
def state(tmp_path):
    s=ChannelState(tmp_path/'state',clock=lambda:1000)
    code,_=s.pair();assert s.redeem(1,code)
    s.subscribe(1,'conversation')
    yield s
    s.close()


def update(body='text'):
    msg=NS(text=body,reply_text=AsyncMock())
    chat=NS(id=1,type='private',send_action=AsyncMock())
    msg.chat=chat
    return NS(effective_user=NS(id=1),effective_chat=chat,effective_message=msg,message=msg,update_id=None)


@pytest.mark.asyncio
@pytest.mark.parametrize('prefix', ['/', '!'], ids=['telegram', 'discord'])
async def test_wake_commands_use_the_current_conversation_and_shown_timer(state, tmp_path, prefix):
    from uuid import uuid4

    conversation, timer = str(uuid4()), str(uuid4())
    sessions = SessionMap(tmp_path / 'waking-sessions.db')
    sessions.new_conversation(1, conversation)
    client = Gateway(NS(), state)
    client.request = AsyncMock(side_effect=[
        {'waking': 'on', 'pause_reason': None, 'pending_count': 0, 'timers': [
            {'timer_id': timer, 'note': 'Check the build.', 'next_due_at': '2090-01-01T11:00:00Z',
             'state': 'scheduled'},
        ]},
        {'waking': 'off', 'pause_reason': 'manual_stop', 'pending_count': 0, 'timers': [
            {'timer_id': timer, 'note': 'Check the build.', 'next_due_at': '2090-01-01T11:00:00Z',
             'state': 'paused'},
        ]},
        {'waking': 'on', 'pause_reason': None, 'pending_count': 1, 'timers': [
            {'timer_id': timer, 'note': 'Check the build.', 'next_due_at': None, 'state': 'staged'},
        ]},
        {'state': 'cancelled'},
    ])
    gateway = NS(for_chat=lambda _: client)
    try:
        phone = shared_handlers(NS(approvals='notify'), state, sessions, gateway,
                                prefix=prefix, kind='discord' if prefix == '!' else 'telegram')
        for subcommand, expected in (
            ('', 'Waking is on.\n1. 2090-01-01 11:00 UTC — Check the build.'),
            (' stop', 'Waking is off (stopped here).\n1. 2090-01-01 11:00 UTC (paused) — Check the build.'),
            (' resume', 'Waking is on.\n1. queued — Check the build.\n1 wake queued.'),
            (' cancel 1', 'Timer 1 cancelled.'),
            (' cancel 1', f'Use {prefix}wake and choose a timer number from that list.'),
        ):
            event = update(prefix + 'wake' + subcommand)
            await phone.command(event, None)
            assert event.message.reply_text.await_args.args[0] == expected
        assert all(prefix + 'wake' + form in command_text(HELP, prefix)
                   for form in (' ', ' stop', ' resume', ' cancel <n>'))
        path = f'/conversations/{conversation}/waking'
        assert [call.args for call in client.request.await_args_list] == [
            ('GET', path), ('POST', path, {'waking': 'off'}), ('POST', path, {'waking': 'on'}),
            ('DELETE', path + '/timers/' + timer),
        ]
    finally:
        sessions.close()


@pytest.mark.parametrize('kind,labels',[
 ('approval',['Approve','Reject']),('builder',['Approve once','Reject']),('job',['Approve','Reject']),
 ('question',['Keep going','Stop']),('proposal',['Start','Not now']),('gate',['Approve','Reject']),
 ('flag',['Mark inspected'])])
def test_every_card_has_plain_text_and_buttons(kind,labels):
    d={'summary':'What will happen and why','state':'proposed','status':'pending','runnable':True,
       'choices':['Keep going','Stop'],'expires_at':2000}
    if kind=='flag':d['status']='open'
    item={'kind':kind,'id':'id','data':d}
    text=describe(item)
    assert 'id' in text
    assert [x[0] for x in actions(item)]==labels
    if kind in {'approval','builder','job','gate'}:assert '/approve id' in text
    if kind=='question':assert '/answer id' in text


def proposal():
    return {'kind':'proposal','id':'proposal','data':{'id':'proposal','revision':1,'digest':'digest','state':'proposed',
      'runnable':True,'expires_at':'2099-01-01T00:00:00Z','reasons':['workspace reuse warning'],
      'coverage':{'definition':{'name':'Test workflow','agents':{'builder':{'face_id':'builder'},'reviewer':{'face_id':'reviewer'}},'stages':[{'id':'build','kind':'agent','agent':'builder','depends_on':[]},{'id':'review','kind':'agent','agent':'reviewer','depends_on':['build']}]},'bindings':{'builder':{'model':'exact-model'},'reviewer':{'model':'review-model'}},
        'budget':{'calls':10},'workspace':{'path':'workspace'},'grant_expires_at':'2099-01-01T00:00:00Z',
        'review':{'policy_met':True},'checks_notice':'No checks will run.','additional_warning':'extra warning'}}}


def test_start_card_preserves_full_card_and_warnings():
    text=describe(proposal())
    for value in ('Test workflow','Builder using exact-model','Reviewer using review-model','10','workspace','Expires in',
                  'Work permission','No checks will run.','workspace reuse warning','The full card is in the app.','/start proposal'):
        assert value in text
    assert actions({'kind':'builder','id':'network','data':{'app_only':True,'status':'pending'}})==[]


@pytest.mark.asyncio
async def test_start_only_on_press_bound_to_shown_digest():
    item=proposal();gateway=NS(request=AsyncMock(return_value={'proposal':item['data']}))
    assert not gateway.request.called
    await act(gateway,item,'dismiss')
    assert not gateway.request.called
    await act(gateway,item,'start')
    call=gateway.request.call_args_list[-1]
    assert call.args[:2]==('POST','/workflow-proposals/proposal/start')
    assert call.args[2]['proposal_digest']=='digest'
    assert call.args[2]['allow_same_model_review'] is False
    gateway.request.reset_mock();gateway.request.return_value={'proposal':{**item['data'],'digest':'changed'}}
    with pytest.raises(ValueError,match='changed'):await act(gateway,item,'start')
    assert gateway.request.await_count==1


@pytest.mark.asyncio
@pytest.mark.parametrize('kind,route,decision',[
 ('approval','approval','approve'),('builder','/api/builder/approve','allow_once'),
 ('job','/api/tool-jobs/id/proposal/decision','approve'),('gate','/workflow-runs/run/gates/id','approve'),
 ('question','/chat/questions/id/answer',None),('flag','/agent-services/flags/id/resolve','inspected')])
async def test_card_calls_existing_app_operation(kind,route,decision):
    gateway=NS(request=AsyncMock(return_value={'revision':2,'digest':'digest'}),decide=AsyncMock())
    action='answer:Keep going' if kind=='question' else 'inspected' if kind=='flag' else 'approve'
    await act(gateway,{'kind':kind,'id':'id','data':{'run_id':'run','revision':2}},action)
    if kind=='approval':gateway.decide.assert_awaited_once_with('id','approve')
    else:
        call=gateway.request.call_args_list[-1]
        assert call.args[:2]==('POST',route)
        if decision:assert call.args[2]['decision']==decision
        if kind=='question':assert call.args[2]['answer']=='Keep going'


@pytest.mark.asyncio
async def test_durable_events_once_in_order_after_reopen_and_same_chat(state):
    page={'events':[{'seq':str(i),'id':'r'+str(i),'kind':'reply','data':{'content':str(i)}} for i in range(1,4)]}
    gateway=NS(events=AsyncMock(return_value=page));gateway.for_chat=lambda _:gateway
    send=AsyncMock();a=Announcer(state,gateway,send,'decide')
    await a.poll_once()
    assert [c.args[1].splitlines()[-1] for c in send.call_args_list]==['1','2','3']
    assert all(c.args[0]==1 for c in send.call_args_list)
    other=ChannelState(state.directory,clock=lambda:1001)
    try:await Announcer(other,gateway,send,'decide').poll_once()
    finally:other.close()
    assert send.await_count==3
    assert state.subscriptions()[0][-1]==3


@pytest.mark.asyncio
async def test_exhausted_journal_reply_sends_notice_when_link_returns(state):
    page={'events':[{'seq':'1','id':'r','kind':'reply','data':{'content':'result'}}]}
    gateway=NS(events=AsyncMock(return_value=page));gateway.for_chat=lambda _:gateway
    send=AsyncMock(side_effect=RuntimeError('link down'))
    await Announcer(state,gateway,send,'decide').poll_once()
    assert state.subscriptions()[0][-1]==1
    send.side_effect=None
    await Announcer(state,gateway,send,'decide').poll_once()
    assert 'I could not deliver a reply here' in send.call_args.args[1]
    assert state.subscriptions()[0][-1]==1


@pytest.mark.asyncio
async def test_partial_long_delivery_does_not_resend_acknowledged_parts(state):
    page={'events':[{'seq':'1','id':'long','kind':'reply','data':{'content':'word '*1800}}]}
    gateway=NS(events=AsyncMock(return_value=page));gateway.for_chat=lambda _:gateway
    send=AsyncMock(side_effect=[None,RuntimeError('uncertain')])
    await Announcer(state,gateway,send,'decide').poll_once()
    first=send.call_args_list[0].args[1]
    send.reset_mock();send.side_effect=None
    await Announcer(state,gateway,send,'decide').poll_once()
    assert first not in [c.args[1] for c in send.call_args_list]
    send.assert_awaited_once()
    assert 'The answer is in the app' in send.call_args.args[1]


@pytest.mark.asyncio
async def test_notify_has_no_choice_buttons(state):
    gateway=NS(events=AsyncMock(return_value={'events':[{'seq':'1','id':'q','kind':'question',
      'data':{'summary':'Continue?','choices':['Yes','No']}}]}));gateway.for_chat=lambda _:gateway
    send=AsyncMock();await Announcer(state,gateway,send,'notify').poll_once()
    assert send.call_args.args[2]['buttons']==[]


@pytest.mark.asyncio
async def test_callback_persists_and_late_press_never_claims_success(state,tmp_path):
    item={'kind':'approval','id':'id','data':{'summary':'run'}}
    token=state.callback(1,{'item':item,'action':'approve'})
    other=ChannelState(state.directory)
    assert other.callback_payload(1,token[4:])['item']==item
    assert other.callback_payload(2,token[4:]) is None
    other.close()
    gateway=NS(decide=AsyncMock(side_effect=RuntimeError('already decided')));gateway.for_chat=lambda _:gateway
    sessions=SessionMap(tmp_path/'session.db')
    try:
        phone=build_phone_handlers(NS(approvals='decide'),state,sessions,gateway)
        u=update();u.callback_query=NS(data=token,answer=AsyncMock(),edit_message_text=AsyncMock())
        await phone.callback(u,None)
        assert 'expired' in u.callback_query.answer.call_args.args[0]
        assert not u.callback_query.edit_message_text.called
    finally:sessions.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('command,kind,expected',[
 ('/approve id','approval','approve'),('/reject id','approval','reject'),('/answer id words','question','answer')])
async def test_typed_fallbacks(state,tmp_path,command,kind,expected):
    state.card(1,{'kind':kind,'id':'id','data':{}})
    gateway=NS(decide=AsyncMock(return_value={'status':'approved'}),request=AsyncMock(return_value={'resolved':True}))
    gateway.for_chat=lambda _:gateway
    sessions=SessionMap(tmp_path/'sessions.db')
    try:
        phone=build_phone_handlers(NS(approvals='decide'),state,sessions,gateway)
        await phone.command(update(command),None)
        if kind=='approval':gateway.decide.assert_awaited_once_with('id',expected)
        else:assert gateway.request.call_args.args[2]=={'answer':'words'}
    finally:sessions.close()


@pytest.mark.asyncio
async def test_queued_message_and_original_text(state,tmp_path):
    started=asyncio.Event();release=asyncio.Event();seen=[]
    async def stream(conv,text,**kwargs):
        seen.append(text);started.set();await release.wait();yield 'done'
    gateway=NS(create_conversation=AsyncMock(return_value='conversation'),stream_turn=stream)
    gateway.for_chat=lambda _:gateway
    sessions=SessionMap(tmp_path/'sessions.db')
    try:
        phone=build_phone_handlers(NS(approvals='decide'),state,sessions,gateway,batch_delay=.001)
        first=update('  words as typed  ');second=update('second')
        await phone.text(first,None);await asyncio.wait_for(started.wait(),1)
        await phone.text(second,None)
        assert 'queued for the next turn' in second.message.reply_text.call_args.args[0]
        release.set();await asyncio.sleep(.05)
        assert seen==['  words as typed  ','second']
    finally:sessions.close()


@pytest.mark.asyncio
async def test_gateway_unavailable_has_next_step_and_no_exception_dump(state,tmp_path):
    gateway=NS(create_conversation=AsyncMock(side_effect=ConnectionRefusedError('sensitive transport detail')))
    gateway.for_chat=lambda _:gateway
    sessions=SessionMap(tmp_path/'sessions.db')
    try:
        phone=build_phone_handlers(NS(approvals='decide'),state,sessions,gateway,batch_delay=.001)
        u=update();await phone.text(u,None);await asyncio.sleep(.03)
        assert 'check the app and runtime' in u.message.reply_text.call_args.args[0]
        assert 'sensitive' not in u.message.reply_text.call_args.args[0]
    finally:sessions.close()


@pytest.mark.asyncio
async def test_live_reply_receipt_prevents_journal_duplicate(state):
    state.delivered(1,'source:reply:r')
    gateway=NS(events=AsyncMock(return_value={'events':[{'seq':'1','id':'r','kind':'reply','data':{'content':'done'}}]}))
    gateway.for_chat=lambda _:gateway
    send=AsyncMock();await Announcer(state,gateway,send,'decide').poll_once()
    assert not send.called and state.subscriptions()[0][-1]==1


@pytest.mark.asyncio
async def test_reports_across_conversations_use_global_order_and_page_boundary(state):
    state.subscribe(1,'another')
    pages={'another':{'head':'200','events':[{'seq':str(i),'id':str(i),'kind':'reply','data':{'content':str(i)}} for i in range(1,101)]},
      'conversation':{'head':'200','events':[{'seq':'150','id':'later','kind':'reply','data':{'content':'later'}}]}}
    async def events(conversation,*args,**kwargs):return pages[conversation]
    gateway=NS(events=events);gateway.for_chat=lambda _:gateway
    send=AsyncMock();await Announcer(state,gateway,send,'decide').poll_once()
    assert send.await_count==100
    assert not any('later' in c.args[1] for c in send.call_args_list)
    assert next(r for r in state.subscriptions() if r[1]=='conversation')[-1]==0
    pages['another']['events']=[{'seq':'101','id':'101','kind':'reply','data':{'content':'101'}}]
    await Announcer(state,gateway,send,'decide').poll_once()
    assert send.call_args_list[-2].args[1].endswith('101')
    assert send.call_args_list[-1].args[1].endswith('later')


@pytest.mark.asyncio
async def test_typed_decision_edits_stored_card_message(state,tmp_path):
    item={'kind':'approval','id':'id','data':{'summary':'work'}}
    state.card(1,item);state.card_message(1,'id',42)
    gateway=NS(decide=AsyncMock(return_value={'status':'approved'}));gateway.for_chat=lambda _:gateway
    sessions=SessionMap(tmp_path/'sessions.db')
    try:
        phone=build_phone_handlers(NS(approvals='decide'),state,sessions,gateway)
        context=NS(bot=NS(edit_message_text=AsyncMock()))
        await phone.command(update('/approve id'),context)
        call=context.bot.edit_message_text.call_args.kwargs
        assert call['message_id']==42 and call['chat_id']==1
        assert 'Approved.' in call['text'] and call['reply_markup'] is None
    finally:sessions.close()


@pytest.mark.asyncio
async def test_workflow_message_uses_existing_stage_key():
    gateway=NS(request=AsyncMock(side_effect=[{'run':{'id':'run','stages':[{'key':'build','kind':'agent','state':'running'}]}},{'state':'queued'}]))
    await control(gateway,'run','message','owner guidance')
    call=gateway.request.call_args.args
    assert call[1]=='/workflow-runs/run/messages'
    assert call[2]['stage_key']=='build' and call[2]['text']=='owner guidance'


@pytest.mark.asyncio
async def test_workflow_recovery_resume_uses_existing_wait_id():
    gateway=NS(request=AsyncMock(side_effect=[{'run':{'revision':2,'status':'needs_you','needs_you':[{'kind':'recovery','state':'open','wait_id':'wait'}]}},{'run':{'id':'run'}}]))
    await control(gateway,'run','resume')
    assert gateway.request.call_args.args[2]['wait_id']=='wait'
