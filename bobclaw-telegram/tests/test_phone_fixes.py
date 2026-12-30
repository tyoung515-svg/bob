"""CH2B regressions: fake transports and a fixed clock, never Telegram."""
import asyncio
import re
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

import pytest
from bobclaw_telegram import phone_cards
from bobclaw_telegram.bot import build_handlers
from bobclaw_telegram.channel_state import ChannelState
from bobclaw_telegram.packaged import Announcer, Gateway, Unlimited, build_phone_handlers, choose, CardChoice, result_text
from bobclaw_telegram.session_map import SessionMap


@pytest.fixture
def state(tmp_path):
    state=ChannelState(tmp_path/'state',clock=lambda:1000)
    code,_=state.pair(); assert state.redeem(1,code)
    yield state
    state.close()


def update(text):
    room=NS(id=1,type='private',send_action=AsyncMock())
    message=NS(text=text,chat=room,reply_text=AsyncMock())
    return NS(effective_user=NS(id=1),effective_chat=room,message=message,effective_message=message,update_id=None)


def cards():
    """These exact projections are copied to the delivery report."""
    return [
        {'kind':'proposal','id':'3f2a91c4abcd','data':{'state':'proposed','runnable':True,'expires_at':1840,
            'coverage':{'definition':{'name':'Fix the phone','agents':{'builder':{'face_id':'builder'},'reviewer':{'face_id':'reviewer'}},
                'stages':[{'id':'build','kind':'agent','agent':'builder','depends_on':[]},
                          {'id':'review','kind':'agent','agent':'reviewer','depends_on':['build']}]},
                'bindings':{'builder':{'model':'GLM 5.3'},'reviewer':{'model':'Kimi K3'}},
                'review':{'policy':'different_model','policy_met':True},'budget':{'calls':10,'active_seconds':600,'job_seconds':120},
                'workspace':{'path_label':'phone workspace'},'checks_notice':'No deterministic checks will run.'}}},
        {'kind':'approval','id':'a1b2c3d4abcd','data':{'summary':'Send the drafted email.','details':{'reason':'Sending a message needs your approval.'}}},
        {'kind':'builder','id':'b1b2c3d4abcd','data':{'summary':'Run the project checks.','details':{'command':'python -m pytest tests -q'},'expires_at':1840}},
        {'kind':'builder','id':'b2b3c4d5abcd','data':{'summary':'Run the project checks.','status':'allowed','execution_state':'completed',
            'result':{'summary':'All project checks passed.'}}},
        {'kind':'job','id':'c1b2c3d4abcd','data':{'summary':'Apply the proposed file changes.','changes':{'path':'phone.txt','diff':'- Old wording\n+ Clear wording'}}},
        {'kind':'gate','id':'d1b2c3d4abcd','data':{'prompt':'Review the draft before publishing.'}},
        {'kind':'question','id':'e1b2c3d4abcd','data':{'summary':'Keep working?','choices':['Keep going','Stop'],'expires_at':1840}},
        {'kind':'flag','id':'f1b2c3d4abcd','data':{'summary':'worker_outcome_unknown','status':'open'}},
        {'kind':'run','id':'3f2a91c4abcd','data':{'name':'Fix the phone','status':'completed','summary':'The phone fixes passed their checks.'}},
        {'kind':'run','id':'4f2a91c4abcd','data':{'name':'Fix the phone','status':'blocked','reason':'unit_blocked','next_step':'Review the failed check in the app, then resume with guidance.'}},
        {'kind':'receipt','id':'12345678abcd','data':{'result':{'summary':'The file was updated.'}}},
        {'kind':'reply','id':'23456789abcd','data':{'content':'The work is ready for your review.'}},
    ]


@pytest.mark.parametrize('item',cards(),ids=lambda i:i['kind']+'-'+i['id'][:8])
def test_every_card_is_sentences_without_wire_data(monkeypatch,item):
    monkeypatch.setattr(phone_cards.time,'time',lambda:1000)
    item['data']['internal_field']={'raw_exception':'RuntimeError: private','expires_at':1795129999}
    text=phone_cards.describe(item)
    assert '{' not in text and '}' not in text and not re.search(r'".*"',text)
    assert not re.search(r'\b\d{10}\b',text)
    for forbidden in ('internal_field','raw_exception','expires_at','workflow_state','needs_you','RuntimeError','abcd'):
        assert forbidden not in text
    if item['kind']=='proposal':
        assert '1. Agent work: Builder using GLM 5.3.' in text
        assert '2. Agent work: Reviewer using Kimi K3.' in text
        assert 'Expires in 14 minutes.' in text
        assert len(text)<3650


def test_builder_change_shortened_and_missing_budget(monkeypatch):
    monkeypatch.setattr(phone_cards.time,'time',lambda:1000)
    item={'kind':'builder','id':'abcdef012345','data':{'details':{'diff':'- Old line\n+ New line\n'*400}}}
    text=phone_cards.describe(item)
    assert len(text)<2200 and 'more in the app' in text
    item=cards()[0]; item['data']['coverage']['budget']={}
    assert 'Budget: no limit set' in phone_cards.describe(item)
    assert phone_cards.expiry('1970-01-01T01:30:40+01:00',now=1000)=='Expires in 14 minutes.'


def test_exact_phone_card_examples(monkeypatch):
    monkeypatch.setattr(phone_cards.time,'time',lambda:1000)
    expected=Path(__file__).with_name('phone-card-examples.txt').read_text(encoding='utf-8')
    assert '\n\n---\n\n'.join(phone_cards.describe(item) for item in cards())+'\n'==expected


@pytest.mark.asyncio
async def test_builder_result_updates_original_card_without_second_announcement(state):
    pending={'kind':'builder','id':'builder','data':{'summary':'Run the checks.','status':'pending'}}
    send=AsyncMock(return_value=NS(message_id=42))
    announcer=Announcer(state,NS(),send,'decide')
    await announcer.deliver(1,pending)
    # The journal's explicit pending/null values and the waiting feed's
    # omitted defaults describe the same card and must keep its buttons.
    await announcer.deliver(1,{**pending,'data':{**pending['data'],'execution_state':'pending',
        'result':{'status':None,'summary':None}}})
    assert send.await_count==1
    finished={**pending,'data':{**pending['data'],'status':'allowed','execution_state':'completed',
        'result':{'summary':'All checks passed.'}}}
    await announcer.deliver(1,finished); await announcer.deliver(1,finished)
    assert send.await_count==2
    assert send.call_args.args[2]=={'buttons':[],'silent':True,'edit_message_id':42}
    assert 'All checks passed.' in send.call_args.args[1] and '/approve' not in send.call_args.args[1]


@pytest.mark.asyncio
async def test_a_step_that_nobody_was_asked_about_sends_nothing(state):
    send=AsyncMock(return_value=NS(message_id=42))
    announcer=Announcer(state,NS(),send,'decide')
    for name,execution in (('shell_run','running'),('shell_run','completed'),('changes_undo','running'),('changes_undo','completed')):
        await announcer.deliver(1,{'kind':'builder','id':name,'data':{'summary':name,'status':'allowed','execution_state':execution}})
    assert send.await_count==0
    await announcer.deliver(1,{'kind':'builder','id':'asks','data':{'summary':'Run the checks.','status':'pending'}})
    assert send.await_count==1


@pytest.mark.asyncio
async def test_workflow_reply_preview_edits_silently_and_announces_completion_once(state):
    send=AsyncMock(return_value=NS(message_id=42))
    announcer=Announcer(state,NS(),send,'decide')
    def reply(content,streaming):
        return {'kind':'reply','id':'workflow-piece','data':{
            'content':content,'workflow_streaming':streaming}}
    await announcer.deliver(1,reply('First',True))
    await announcer.deliver(1,reply('First and second',True))
    await announcer.deliver(1,reply('First and second',True))
    await announcer.deliver(1,reply('First and second, done.',False))
    await announcer.deliver(1,reply('First and second, done.',False))
    calls=[c.args for c in send.await_args_list]
    assert [c[1] for c in calls]==['First','First and second','First and second, done.','Reply complete ↑']
    assert [c[2].get('edit_message_id') for c in calls]==[None,42,42,None]
    assert [c[2]['silent'] for c in calls]==[True,True,True,False]


@pytest.mark.asyncio
async def test_conversation_is_followed_before_turn_writes(state,monkeypatch):
    gateway=Gateway(NS(gateway='unused'),state,1)
    gateway.events=AsyncMock(return_value={'events':[]})
    async def stream(*args,**kwargs):
        gateway.events.assert_awaited_once_with('conversation',0,1000)
        yield 'Reply'
    monkeypatch.setattr('bobclaw_telegram.gateway_client.stream_turn',stream)
    assert [chunk async for chunk in gateway.stream_turn('conversation','original words')]==['Reply']
    gateway.ended('conversation')


def test_real_wire_actions_are_described_as_work_not_fields():
    approval=phone_cards.describe({'kind':'approval','id':'12345678abc','data':{'summary':'email_send',
        'details':{'to':'reader@example.test','subject':'The project update'}}})
    assert 'Send the drafted email.' in approval and 'Send to: reader@example.test' in approval
    job=phone_cards.describe({'kind':'job','id':'12345678abc','data':{'files':[{'operation':'replace','path':'phone.py'}]}})
    assert 'Review the proposed workspace changes.' in job and 'Replace phone.py.' in job
    assert 'operation' not in job and 'email_send' not in approval


def test_commands_and_paths_are_faithful_excerpts():
    item={'kind':'builder','id':'12345678abcd','data':{'details':{
        'command':'python check_phone.py --quiet','path':'src/phone_cards.py','diff':'- old_name\n+ new_name'}}}
    text=phone_cards.describe(item)
    assert 'python check_phone.py --quiet' in text and 'src/phone_cards.py' in text and '+ new_name' in text
    item['data']['details']['command']='echo '+('x'*2000)
    assert phone_cards.literal_excerpt(item['data']['details']['command']).endswith('… more in the app.')


@pytest.mark.parametrize('journal_first',[True,False])
@pytest.mark.asyncio
async def test_two_paths_share_receipts_for_cards_runs_and_gates(state,journal_first):
    state.subscribe(1,'conversation')
    approval={'kind':'approval','id':'approval','at':1001,'data':{'summary':'Send the email.','status':'pending'}}
    run={'kind':'run','id':'run','at':1001,'data':{'status':'needs_you','revision':2,
        'needs_you':[{'wait_id':'gate','kind':'gate','state':'open','prompt':'Review this draft.'}]}}
    gate={'kind':'gate','id':'gate','at':1001,'data':{'run_id':'run','revision':2,'prompt':'Review this draft.'}}
    waiting=AsyncMock(return_value={'items':[approval,run,gate]})
    events=AsyncMock(return_value={'events':[{**approval,'seq':'1'},{**run,'seq':'2'}]})
    gateway=NS(waiting=waiting,events=events); gateway.for_chat=lambda _:gateway
    send=AsyncMock(); announcer=Announcer(state,gateway,send,'decide')
    if not journal_first:
        events.return_value={'events':[]}; await announcer.poll_once()
        events.return_value={'events':[{**approval,'seq':'1'},{**run,'seq':'2'}]}
    await announcer.poll_once(); await announcer.poll_once()
    assert send.await_count==3
    assert all(c.args[2]['buttons'] for c in send.call_args_list if not c.args[1].startswith('Link restored; this may be a repeat.\nRun run'))
    # A new run status is a new announcement; the same status is never repeated.
    run['data']={'status':'completed','summary':'Finished.'}
    events.return_value={'events':[{**run,'seq':'3'}]}
    await announcer.poll_once(); await announcer.poll_once()
    assert send.await_count==4


@pytest.mark.asyncio
async def test_tell_me_only_without_chat_gets_app_approval_and_finished_run(state):
    assert state.subscriptions()==[]
    items=[{'kind':'approval','id':'approval','status':'pending','at':1001,'data':{'summary':'Send the email.'}},
           {'kind':'run','id':'run','status':'completed','at':1001,'data':{'status':'completed','summary':'Finished.'}},
           {'kind':'approval','id':'old','status':'pending','at':999},
           {'kind':'run','id':'oldrun','status':'completed','at':999}]
    gateway=NS(events=AsyncMock(),waiting=AsyncMock(return_value={'items':items})); gateway.for_chat=lambda _:gateway
    send=AsyncMock(); await Announcer(state,gateway,send,'notify').poll_once()
    assert send.await_count==2 and not gateway.events.called
    assert all(c.args[2]['buttons']==[] for c in send.call_args_list)
    assert all('old' not in c.args[1] for c in send.call_args_list)
    other=ChannelState(state.directory)
    try: await Announcer(other,gateway,send,'notify').poll_once()
    finally: other.close()
    assert send.await_count==2


@pytest.mark.asyncio
async def test_journal_excludes_pre_pairing_events(state):
    state.subscribe(1,'conversation')
    gateway=NS(events=AsyncMock(return_value={'events':[{'kind':'question','id':'old','seq':'1','at':999,'data':{'summary':'Old question'}}]}))
    gateway.for_chat=lambda _:gateway
    send=AsyncMock(); await Announcer(state,gateway,send,'decide').poll_once()
    assert not send.called and state.subscriptions()[0][-1]==1


@pytest.mark.asyncio
async def test_unique_prefixes_decisions_questions_runs_and_resolve(state,tmp_path):
    session=SessionMap(tmp_path/'sessions.db')
    gateway=NS(decide=AsyncMock(return_value={'status':'approved'}),request=AsyncMock(return_value={'resolved':True}),
        waiting=AsyncMock(return_value={'items':[]})); gateway.for_chat=lambda _:gateway
    phone=build_phone_handlers(NS(approvals='decide'),state,session,gateway)
    try:
        for kind,identifier,command in [('approval','aabbccdd11','/approve aabb'),('question','bbccddee11','/answer bbcc Keep going'),
                ('flag','ccddee0011','/resolve ccdd inspected Checked the work')]:
            state.card(1,{'kind':kind,'id':identifier,'data':{'revision':1}})
            await phone.command(update(command),None)
        gateway.decide.assert_awaited_once_with('aabbccdd11','approve')
        answer=gateway.request.call_args_list[0].args
        assert answer[2]['answer']=='Keep going'
        assert gateway.request.call_args_list[-1].args[1].endswith('/ccddee0011/resolve')
        state.card(1,{'kind':'run','id':'ddeeff0011','data':{}})
        gateway.request.side_effect=[{'run':{'revision':2}}, {'run':{'id':'ddeeff0011','status':'paused'}}]
        await phone.command(update('/pause ddee'),None)
        assert gateway.request.call_args.args[1].endswith('/ddeeff0011/pause')
    finally: session.close()


def test_ambiguous_prefix_lists_candidates_and_rejects_short_prefix():
    items=[{'kind':'approval','id':i} for i in ('abcd1111ef','abcd2222ef')]
    with pytest.raises(CardChoice,match='not unique.*abcd1111, abcd2222'): choose(items,'abcd')
    with pytest.raises(CardChoice,match='at least four'): choose(items,'abc')


@pytest.mark.parametrize('elapsed,notify',[(0,False),(19.9,False),(20,False),(20.1,True)])
@pytest.mark.asyncio
async def test_reply_complete_only_after_twenty_seconds(state,tmp_path,elapsed,notify):
    now=[0.0]; done=asyncio.Event()
    async def stream(*args,**kwargs):
        yield 'Read this as it arrives.'
        now[0]=elapsed; done.set()
    gateway=NS(stream_turn=stream,create_conversation=AsyncMock(return_value='conversation'),notify_final=True)
    sessions=SessionMap(tmp_path/'sessions.db')
    try:
        handlers=build_handlers(config=NS(is_allowed=state.is_allowed),sessions=sessions,gateway=gateway,
            limiter=Unlimited(),batch_delay=.001,clock=lambda:now[0])
        u=update('hello'); await handlers.text(u,None)
        await asyncio.wait_for(done.wait(),1)
        await asyncio.sleep(.02)
        replies=[c.args[0] for c in u.message.reply_text.call_args_list]
        assert ('Reply complete ↑' in replies) is notify
    finally: sessions.close()


@pytest.mark.parametrize('result,expected',[
    ({'status':'approved'},'Approved.'),({'state':'denied'},'Rejected.'),({'state':'expired'},'This expired.'),
    ({'status':'already_decided'},'This was already decided.'),
    ({'run':{'id':'3f2a91c4abcd','status':'running'}},'Started. Run 3f2a91c4 is running; I will tell you here when it finishes or needs you.'),
    ({'error':{'code':'already_decided','detail':'RuntimeError: private'}},'This was already decided.'),
    ({'state':'failed','reason':{'exception':'private'}},'Bob could not do that: review the current state in the app.'),
])
def test_results_are_sentences(result,expected):
    assert result_text(result)==expected


@pytest.mark.parametrize('result,action,expected',[
    ({'decision':{'state':'approved','decision':'approve','applied':False}},'approve','Approved.'),
    ({'flag_id':'flag','run_id':'3f2a91c4abcd','resolved':True,'run_resumed':False},'resume_with_guidance','The decision was recorded.'),
    ({'message_id':'message','run_id':'3f2a91c4abcd','state':'queued'},'message','Your message was queued for the run.'),
    ({'run':{'id':'3f2a91c4abcd','status':'queued'}},'approve','Approved.'),
    ({'run':{'id':'3f2a91c4abcd','status':'blocked'}},'reject','Rejected.'),
    ({'run':{'id':'3f2a91c4abcd','status':'running'}},'resume','Run 3f2a91c4 is running.'),
    ({'run_id':'3f2a91c4abcd'},'stop','Stopping was requested; I will tell you here when the run ends.'),
])
def test_real_operation_receipts_do_not_claim_a_different_action(result,action,expected):
    assert result_text(result,action)==expected


def test_a_conversation_with_nothing_new_for_14_days_is_no_longer_followed(tmp_path):
    from bobclaw_telegram.channel_state import ChannelState, FOLLOW_SECONDS
    now = [1_800_000_000.0]
    state = ChannelState(tmp_path, clock=lambda: now[0])
    state.db.execute('INSERT INTO paired(id,since) VALUES (1,?)', (now[0],))
    state.subscribe(1, 'old'); state.subscribe(1, 'busy'); state.subscribe(1, 'current')
    now[0] += FOLLOW_SECONDS - 60
    state.advance(1, 'busy', 5)        # something new arrived
    state.advance(1, 'old', 0)         # a poll with nothing new does not count as use
    state.subscribe(1, 'current')      # the owner used it again
    now[0] += 120
    rows = {row[1]: row for row in state.subscriptions()}
    assert set(rows) == {'busy', 'current'}
    assert rows['busy'][-1] == 5 and rows['current'][-1] == 0
    # Using the old conversation again follows it again, from now.
    state.subscribe(1, 'old')
    assert {row[1] for row in state.subscriptions()} == {'busy', 'current', 'old'}


@pytest.mark.asyncio
async def test_failed_reply_is_delivered_once_without_completion_notice(state, tmp_path, monkeypatch):
    from bobclaw_telegram.gateway_client import GatewayError
    now = [0.]
    gateway = Gateway(NS(gateway='unused'), state, 1)
    gateway.for_chat = lambda chat: gateway
    gateway.events = AsyncMock(return_value={'events': []})
    gateway.create_conversation = AsyncMock(return_value='conversation')
    done = asyncio.Event()
    async def stream(*args, on_event, **kwargs):
        yield 'First words'
        now[0] = 25.
        problem = {'text': 'Bob lost contact.', 'partial': True}
        await on_event({'type': 'message_complete', 'message_id': 'reply1', 'failure': problem})
        yield '\n\n' + problem['text']
        done.set()
        raise GatewayError(problem['text'], 'model_unreachable')
    monkeypatch.setattr('bobclaw_telegram.gateway_client.stream_turn', stream)
    sessions = SessionMap(tmp_path/'sessions.db')
    try:
        handlers = build_handlers(config=NS(is_allowed=state.is_allowed), sessions=sessions, gateway=gateway,
                                  limiter=Unlimited(), batch_delay=.001, clock=lambda:now[0])
        u = update('hello')
        await handlers.text(u, None)
        await asyncio.wait_for(done.wait(), 1)
        await asyncio.sleep(.02)
        assert state.delivery(1, 'source:reply:reply1')[0]
        assert 'Reply complete ↑' not in [c.args[0] for c in u.message.reply_text.call_args_list]
    finally:
        sessions.close()


def test_failed_reply_card():
    for partial in (True, False):
        problem = {'text': 'Bob lost contact.', 'partial': partial}
        text = 'First words' if partial else problem['text']
        card = phone_cards.describe({'kind': 'reply', 'id': 'a', 'data': {'content': text, 'failure': problem}})
        assert card == ('First words\n\n' if partial else '') + problem['text']
