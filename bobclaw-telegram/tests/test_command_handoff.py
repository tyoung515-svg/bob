import ast
import inspect
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock
from uuid import uuid4

from aiohttp import web
from aiohttp.test_utils import TestServer
import pytest

from bobclaw_telegram import gateway_client
from bobclaw_telegram.command_catalog import BY_NAME, CATALOG
from bobclaw_telegram.packaged import build_phone_handlers as telegram_handlers
from bobclaw_telegram.phone_surface import Gateway, HELP, build_phone_handlers
from bobclaw_telegram.session_map import SessionMap
from test_phone_surface import state, update


OLD_HELP = """Chatting
/new — start a conversation
/stop — stop the current reply
/agent — choose an agent
/model — show or choose the model for this conversation
/effort — show or choose reasoning effort for this conversation
/wake — show waking and its timers
/wake stop — pause automatic turns here
/wake resume — resume automatic turns here
/wake cancel <n> — cancel the timer numbered n in the last list
/help — show these commands
Deciding
/approve [id] — approve a card
/reject [id] — reject a card
/answer [id] words — answer a question
/start [id] — start a shown workflow
/resolve id choice guidance — record a failure decision
Runs
/status — show running and waiting work
/runs — show running and waiting work
/pause id — pause a run
/stop id — stop a run
/resume id — resume a run
/message id words — guide a run
For a team run, put team before its id."""


def test_catalog_matches_phone_dispatch_and_legacy_help():
    # Inspect the actual local dispatch branches rather than maintain a second
    # list of their names. Bare help is available locally on old gateways.
    tree = ast.parse(inspect.getsource(build_phone_handlers))
    handler = next(node for node in ast.walk(tree) if isinstance(node, ast.AsyncFunctionDef)
                   and node.name == 'command')
    local = set()
    for node in ast.walk(handler):
        if not (isinstance(node, ast.Compare) and isinstance(node.left, ast.Name)
                and node.left.id == 'name'):
            continue
        for child in ast.walk(node.comparators[0]):
            if isinstance(child, ast.Constant) and isinstance(child.value, str) and child.value.startswith('/'):
                local.add(child.value[1:])
    entries = {command.name for command in CATALOG if command.phone and command.phone != 'service'}
    assert local == entries | {'help'}
    assert set(OLD_HELP.splitlines()) <= set(HELP.splitlines())
    assert len(BY_NAME) == sum(1 + len(command.aliases) for command in CATALOG)
    assert BY_NAME['deny'] is BY_NAME['reject']


@pytest.fixture
def link(state, tmp_path):
    sessions = SessionMap(tmp_path / 'sessions.db')
    identifier = str(uuid4())
    sessions.new_conversation(1, identifier)
    client = NS(request=AsyncMock())
    gateway = NS(for_chat=lambda _: client, stop_turn=AsyncMock())
    yield NS(sessions=sessions, client=client, gateway=gateway, identifier=identifier, state=state)
    sessions.close()


def result(reply='Service reply.', *, choices=(), action=None, handled=True):
    return dict(reply=reply, choices=list(choices), action=action, handled=handled)


@pytest.mark.asyncio
async def test_unknown_command_reaches_runner_and_shows_its_reply(link):
    link.client.request.return_value = result('Unknown command. /help lists them.', handled=False)
    handlers = build_phone_handlers(NS(approvals='notify'), link.state, link.sessions, link.gateway)
    event = update('/unknown@my_bot  preserve   words')
    await handlers.command(event, None)
    link.client.request.assert_awaited_once_with('POST', '/commands/run', {
        'text': '/unknown preserve   words', 'conversation_id': link.identifier, 'surface': 'phone',
    })
    event.message.reply_text.assert_awaited_once_with('Unknown command. /help lists them.')


@pytest.mark.asyncio
async def test_telegram_runner_choice_button_executes_command(link):
    link.client.request.side_effect = [
        result(choices=[{'label': 'Open session menu', 'command': '/sessions'}]),
        result('1. Kitchen plan — just now.'),
    ]
    handlers = telegram_handlers(NS(approvals='notify'), link.state, link.sessions, link.gateway)
    event = update('/title')
    await handlers.command(event, None)
    markup = event.message.reply_text.await_args.kwargs['reply_markup']
    button = markup.inline_keyboard[0][0]
    assert button.text == 'Open session menu' and button.callback_data.startswith('cmd:')
    event.callback_query = NS(data=button.callback_data, answer=AsyncMock())
    event.message = None
    await handlers.callback(event, None)
    assert link.client.request.await_args.args[-1]['text'] == '/sessions'
    assert event.effective_message.reply_text.await_args.args == ('1. Kitchen plan — just now.',)


@pytest.mark.asyncio
async def test_runner_choices_without_buttons_list_commands(link):
    link.client.request.return_value = result(choices=[
        {'label': 'List', 'command': '/sessions'}, {'label': 'Build', 'command': '/version'},
    ])
    handlers = build_phone_handlers(NS(approvals='notify'), link.state, link.sessions, link.gateway,
                                    buttons=False)
    event = update('/title')
    await handlers.command(event, None)
    assert event.message.reply_text.await_args.args == ('1. /sessions\n2. /version',)


@pytest.mark.asyncio
async def test_runner_open_switches_session_and_follows_conversation(link):
    target = str(uuid4())
    link.client.request.side_effect = [
        result('Opening Kitchen.', action={'type': 'open_conversation', 'conversation_id': target}),
        {'face_id': 'planner'},
    ]
    handlers = build_phone_handlers(NS(approvals='notify'), link.state, link.sessions, link.gateway)
    event = update('/sessions 2')
    await handlers.command(event, None)
    assert link.client.request.await_args.args == ('GET', f'/conversations/{target}')
    assert link.sessions.conversation_for(1) == target and link.state.face(1) == 'planner'
    assert any(row[:2] == (1, target) for row in link.state.subscriptions())
    event.message.reply_text.assert_awaited_once_with('Opening Kitchen.')


@pytest.mark.asyncio
async def test_runner_retry_sends_exact_text_through_normal_turn(link):
    content = 'Make dinner.\nKeep  spacing.'
    link.client.request.return_value = result('Sending your last message again.',
                                              action={'type': 'send', 'content': content})
    sent = []

    async def stream(conversation_id, text, **kwargs):
        sent.append((conversation_id, text))
        yield 'Here is the plan.'

    link.client.stream_turn = stream
    handlers = build_phone_handlers(NS(approvals='notify'), link.state, link.sessions, link.gateway)
    event = update('/retry')
    await handlers.command(event, None)
    assert sent == [(link.identifier, content)]
    assert 'Sending your last message again.' == event.message.reply_text.await_args_list[0].args[0]


@pytest.mark.asyncio
async def test_runner_new_conversation_sets_agent_then_uses_phone_new(link):
    target = str(uuid4())
    link.client.request.return_value = result('A new conversation will start with planner.',
                                              action={'type': 'new_conversation', 'agent': 'planner'})

    async def create(title):
        assert title == 'Telegram conversation' and link.state.face(1) == 'planner'
        return target

    link.client.create_conversation = AsyncMock(side_effect=create)
    link.client.preferences = AsyncMock(return_value={'effective': {'backend': None}})
    handlers = build_phone_handlers(NS(approvals='notify'), link.state, link.sessions, link.gateway)
    event = update('/future_agent')
    await handlers.command(event, None)
    assert link.sessions.conversation_for(1) == target
    link.gateway.stop_turn.assert_awaited_once_with(link.identifier)
    link.client.create_conversation.assert_awaited_once()
    assert event.message.reply_text.await_args.args[0].startswith('New conversation started with planner.')


@pytest.mark.asyncio
@pytest.mark.parametrize('status', [404, 403], ids=['missing-route', 'closed-channel-allowlist'])
async def test_older_gateway_falls_back_to_generated_phone_help(link, monkeypatch, status):
    old = web.Application()
    if status == 403:
        @web.middleware
        async def channel_allowlist(request, handler):
            return web.json_response({'error': {'code': 'channel_not_allowed'}}, status=403)

        old.middlewares.append(channel_allowlist)
    monkeypatch.setattr(gateway_client, 'get_access_token', AsyncMock(return_value='old-token'))
    async with TestServer(old) as server:
        gateway = Gateway(NS(gateway=str(server.make_url('/')).rstrip('/')), link.state)
        handlers = build_phone_handlers(NS(approvals='notify'), link.state, link.sessions, gateway)
        event = update('/usage')
        await handlers.command(event, None)
        event.message.reply_text.assert_awaited_once_with(HELP)


@pytest.mark.asyncio
@pytest.mark.parametrize('buttons', [True, False], ids=['telegram','discord'])
async def test_pc1_yolo_card_has_confirmation_and_typed_fallback(link, buttons):
    identifier = 'e' * 32
    reply = f'PC Yolo lasts 30 minutes. Type /pc confirm {identifier} or /pc cancel {identifier}.'
    link.client.request.side_effect = [result(reply, choices=[
        {'label':'Confirm','command':f'/pc confirm {identifier}'},
        {'label':'Cancel','command':f'/pc cancel {identifier}'},
    ]), result('PC Yolo recorded.')]
    prefix = '/' if buttons else '!'
    handlers = (telegram_handlers(NS(approvals='decide'), link.state, link.sessions, link.gateway) if buttons
        else build_phone_handlers(NS(approvals='decide'), link.state, link.sessions, link.gateway,
                                  prefix=prefix, kind='discord', buttons=False))
    event = update(prefix + 'pc yolo')
    await handlers.command(event, None)
    shown = event.message.reply_text.await_args
    assert '30 minutes.' in shown.args[0]
    assert f'{prefix}pc confirm {identifier}' in shown.args[0]
    assert f'{prefix}pc cancel {identifier}' in shown.args[0]
    if buttons:
        keys = [key for row in shown.kwargs['reply_markup'].inline_keyboard for key in row]
        assert [key.text for key in keys] == ['Confirm','Cancel']
        event.callback_query = NS(data=keys[0].callback_data, answer=AsyncMock())
        event.message = None
        await handlers.callback(event, None)
    else:
        await handlers.command(update(f'!pc confirm {identifier}'), None)
    assert link.client.request.await_args.args[-1]['text'] == f'/pc confirm {identifier}'
