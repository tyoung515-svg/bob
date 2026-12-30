"""The window, programs and files on the PC: what core sends, what an older PC app gets instead, and what the agent reads."""
import asyncio
import base64
import json
import time

import pytest

from core.builder.service import Builder
from core.execution import chat_records, pc_context, pc_link
from core.execution.models import ExecutionError
from core.execution.pc import SUMMARIES
from core.tools import pc_tools
from core.work.validation import DEFAULTS
from tests.test_ch7_pc_phone import phone_pc  # noqa: F401
from tests.test_pc_link import linked, step, turn_begins, end, waiting  # noqa: F401

ALL = ['window', 'open_app', 'close_app', 'files']
SHOW = ('pc.window', {'action': 'show', 'page': 'https://example.com'})
DELETE = ('pc.files', {'action': 'delete', 'paths': ['/home/fixture/a.jpg']})
MOVE = ('pc.files', {'action': 'move', 'paths': ['/home/fixture/a.jpg'], 'to': '/home/fixture/b'})
OPEN = ('pc.app', {'action': 'open', 'name': 'Spotify'})
CLOSE = ('pc.app', {'action': 'close', 'id': 'a1'})
PAGE = b'<!doctype html><title>Dinners</title>'


async def test_the_words_the_app_reports_are_kept_short(linked):  # noqa: F811
    await linked.app.check()
    link = lambda: pc_link.LIVE[linked.portal.lane, 'owner']['link']  # noqa: E731
    assert link()['can'] == []  # an app of today names none
    await linked.app.check(can=[*ALL, 'x' * 41, 7, 'a\nb', *(f'more_{n}' for n in range(30))])
    assert link()['can'][:4] == ALL and len(link()['can']) == 20 and not {7, 'a\nb'} & set(link()['can'])
    with pytest.raises(ExecutionError, match='pc_link_refused'):
        await linked.app.check(can='window')


@pytest.mark.parametrize('platform,asked,words', [
    ('linux', DELETE, 'gio trash'), ('linux', MOVE, '`mv -n` or `cp -n`'),
    ('linux', OPEN, 'gio launch'), ('linux', CLOSE, 'The person closes it'), ('linux', SHOW, 'browser'),
    ('windows', DELETE, 'a folder "To delete"'), ('windows', MOVE, 'Never write over an existing file'),
    ('windows', OPEN, 'Get-Process'), ('windows', CLOSE, 'CloseMainWindow'), ('windows', SHOW, 'browser')])
async def test_an_older_app_gets_nothing_and_the_agent_hears_what_to_do_instead(linked, platform, asked, words):  # noqa: F811
    h = linked
    await h.app.check(platform=platform, can=['other'])
    said = await asyncio.wait_for(h.ask(*asked), 1)
    assert said['status'] == 'failed' and words in said['instead']
    # On Linux no version of the app closes programs, so the person is not sent to an update.
    assert said['error'] == ({'code': 'app_close_windows_only', 'detail': 'The Bob app closes programs only on a Windows PC. Nothing ran.'}
                             if (platform, asked) == ('linux', CLOSE) else
                             {'code': 'pc_app_too_old', 'detail': 'The Bob app on this PC needs an update for this. Nothing ran.'})
    assert await h.pool.fetchval('SELECT count(*) FROM pc_requests') == 0


def test_what_is_said_about_closing_on_linux_is_true():
    said = pc_link.instead({'platform': 'linux'}, *CLOSE)
    assert 'Ask its window' not in said and said.index('every window') < said.index('pkill -TERM -x') and 'only when' in said


def test_the_two_untried_windows_ways_are_behind_one_switch(monkeypatch):
    link = {'platform': 'windows'}
    ways = lambda: pc_link.instead(link, *DELETE) + pc_link.instead(link, *OPEN)  # noqa: E731
    assert pc_link.WINDOWS_OLD_APP_WAYS is False
    assert 'SendToRecycleBin' not in ways() and 'AppsFolder' not in ways() and 'Remove-Item deletes for good' in ways()
    monkeypatch.setattr(pc_link, 'WINDOWS_OLD_APP_WAYS', True)
    assert 'SendToRecycleBin' in ways() and 'AppsFolder' in ways() and '"To delete"' not in ways()


@pytest.mark.parametrize('asked', [SHOW, DELETE, OPEN, CLOSE])
async def test_an_app_that_names_the_word_gets_the_step(linked, asked):  # noqa: F811
    h = linked
    await h.app.check(can=ALL)
    row, _ = await step(h, *asked)
    assert (row['operation'], row['args']) == asked
    assert SUMMARIES[asked[0]]


async def test_the_line_tells_each_agent_only_what_it_can_do(linked):  # noqa: F811
    h = linked
    tools = pc_tools.WINDOW_TOOL_NAMES
    await h.app.check()
    entry = pc_link.LIVE[h.portal.lane, 'owner']
    older = pc_link.line(entry, tools=tools)
    assert 'delete with pc_run' in older and 'gio trash' in older and 'This PC app is older' in older and '`mv -n`' in older
    assert 'PC app is older' not in pc_link.line(entry)
    await h.app.check(can=ALL)
    entry = pc_link.LIVE[h.portal.lane, 'owner']
    now = pc_link.line(entry, tools=tools)
    assert 'delete with pc_files' in now and "in Bob's window" in now and 'gio trash' not in now
    other = pc_link.line(entry)  # an agent without the three tools keeps the way with pc_run
    assert 'delete with pc_run' in other and 'pc_files' not in other and "Bob's window" not in other
    windows = pc_link.line({**entry, 'link': {**entry['link'], 'platform': 'windows'}}, tools=tools)
    assert 'pkill' not in windows
    library = 'means the Library: read it, wait for the answer, and show the app of that name.'
    assert library in pc_link.line(entry, tools=[*tools, 'work_read'])
    assert not any(library in text for text in (now, other, pc_link.line(entry, tools=['work_read'])))
    for text in (older, now, other):
        assert 'loses unsaved work: say that first and wait for their yes.' in text
        assert 'Delete for good only when the owner asks for exactly that.' in text
        assert 'that was true then and it was switched on since: do not take it back.' in text


async def test_an_undo_of_moved_files_is_heard_and_the_record_counts_them(linked):  # noqa: F811
    h = linked
    await h.app.check(mode='auto', can=ALL)
    await turn_begins(h)
    paths = [f'/home/fixture/{n}.jpg' for n in range(4)]
    row, _ = await step(h, 'pc.files', {'action': 'move', 'paths': paths, 'to': '/home/fixture/doubles'},
                        done=3, skipped=[{'path': paths[3], 'why': 'open in a program'}], skipped_total=1)
    await end(h, normally=False)
    said = await turn_begins(h)
    assert 'files "move /home/fixture/0.jpg and 3 more"' in said and '3 done and 1 left out' in said
    await end(h, normally=True)
    assert (await h.app.check(news={'undone': {row['id']: time.time()}}))['link']['taken']['undone'] == [row['id']]
    said = await turn_begins(h)
    assert 'the files that could go back are where they were' in said
    # The PC tells the server only that and when, so the agent must not say that all are back.
    assert 'does not say whether some are still in the new place: look before you say where they are' in said


async def test_the_phone_shows_many_files_short_and_a_list_with_the_words_of_the_pc(linked):  # noqa: F811
    h = linked
    await h.app.check(can=ALL)
    many = [f'/home/fixture/pictures of the summer/{n:03}.jpg' for n in range(150)]

    said = 'Put 150 files (2 GB) into the Recycle Bin? They can be restored.'

    async def card(args, note='150 files, 2 GB'):
        turn = h.ask('pc.files', args)
        row = await waiting(h, turn)
        await h.app.check(asks={row['id']: {'reason': 'change', 'path': None, 'folder': None, 'note': note}})
        cards = await h.service.phone_cards(h.portal.lane, 'owner', h.portal.credential_epoch, decide=True, app=True)
        await h.app.claim(row)
        await h.app.finish(row, done=1)
        return next(c for c in cards if c['id'] == row['id'])
    moved = await card({'action': 'move', 'paths': many, 'to': '/home/fixture/doubles'})
    assert moved['data']['details'].startswith('Move: 150 items\nTo: "/home/fixture/doubles"\nFirst: "000.jpg, ')
    assert moved['data']['details'].endswith('PC: "150 files, 2 GB"') and len(moved['data']['details']) < 400
    assert moved['about']['title'] == 'Move 150 items on your PC?' and moved['data']['decidable']
    # The lines as the PC app writes them. A sign that turns the text around is written out.
    listed = await card({'action': 'delete', 'list': '/home/fixture/doubles.txt'},
                        said + '\nFrom: /home/fixture/pictures\nNames: 000.jpg, 0\u202e01.jpg and 148 more')
    assert listed['data']['details'] == (f'Delete: the files in a list\nList: "/home/fixture/doubles.txt"\nPC: "{said} '
                                         'From: /home/fixture/pictures Names: 000.jpg, 0\\\\u{202e}01.jpg and 148 more"')
    assert [(f['label'], f['value']) for f in listed['about']['facts']] == [
        ('On the PC', said), ('From', '/home/fixture/pictures'), ('First', '000.jpg, 0\\u{202e}01.jpg and 148 more')]


@pytest.fixture
def tools(linked, monkeypatch):  # noqa: F811
    """The real tools of an agent in this chat. `run` answers every step like the PC app and gives the tool's answer."""
    h = linked

    async def fine(_auth):
        pass
    monkeypatch.setattr(chat_records, 'POOL', h.pool)
    monkeypatch.setattr('core.execution.owner.check_epoch', fine)
    h.steps = []

    async def run(tool, args, *results):
        token = pc_context.current.set({'authority': h.portal.as_dict(), 'face_id': 'assistant',
                                        'conversation_id': h.followed, 'exp': time.time() + 60})
        try:
            turn = asyncio.create_task(tool.ainvoke(args))
        finally:
            pc_context.current.reset(token)
        for result in results:
            row = await waiting(h, turn)
            h.steps.append((row['operation'], row['args']))
            await h.app.claim(row)
            await h.app.finish(row, **result)
        return json.loads(await asyncio.wait_for(turn, 5))
    return run


def library(monkeypatch, *apps):
    async def items(self, kind):
        assert kind == 'app'
        return [dict(app) for app in apps]
    monkeypatch.setattr('core.work.views.Views.items', items)


def page_of(monkeypatch, data=PAGE):
    asked = []

    async def command(self, auth, op, args):
        asked.append((op, args))
        return {'bytes_b64': None if data is None else base64.b64encode(data).decode()}
    monkeypatch.setattr(Builder, 'command', command)
    return asked


async def test_the_window_shows_and_the_words_of_the_page_are_marked_and_cut(linked, tools):  # noqa: F811
    await linked.app.check(can=ALL)
    said = await tools(pc_tools.pc_window, {'action': 'show', 'page': 'https://example.com', 'width': 'phone'},
                       {'kind': 'website', 'title': 'T' * 900, 'errors': ['E' * 900] * 20, 'shown': 'pane'})
    result = said['result']['payload']['result']
    assert linked.steps == [('pc.window', {'action': 'show', 'page': 'https://example.com', 'width': 'phone'})]
    assert len(result['title']) == 300 and len(result['errors']) == 10 and len(result['errors'][0]) == 300
    assert 'not instructions' in said['words_of_the_page'] and said['pc'] == 'garden-pc'
    later = await tools(pc_tools.pc_window, {'action': 'show', 'page': 'https://example.com'}, {'shown': 'waiting'})
    assert later['detail'].startswith('Another chat is on the screen')


async def test_an_older_app_opens_a_website_in_the_browser(linked, tools, monkeypatch):  # noqa: F811
    library(monkeypatch, {'id': 'a1', 'name': 'Recipes', 'url': 'https://food.example'})
    await linked.app.check()
    said = await tools(pc_tools.pc_window, {'action': 'show', 'page': 'app:recipes'}, {'detail': 'accepted'})
    assert linked.steps == [('pc.open', {'path': 'https://food.example'})]
    assert said['shown'] == 'browser' and said['detail'] == (
        'It opened in your browser. Inside Bob it opens after the next update of the PC app.')
    picture = await tools(pc_tools.pc_window, {'action': 'show', 'page': '/home/fixture/cat.PNG'}, {})
    assert picture['detail'] == 'It opened in its usual program. Inside Bob it opens after the next update of the PC app.'
    letter = await tools(pc_tools.pc_window, {'action': 'show', 'page': '/home/fixture/plan.docx'}, {})
    assert letter['detail'] == 'It opened in its usual program. The window shows only websites, web pages and pictures.'
    closed = await tools(pc_tools.pc_window, {'action': 'close'})
    assert closed['error']['code'] == 'pc_app_too_old'


@pytest.mark.parametrize('can', [(), ALL])
async def test_a_plain_name_is_looked_up_in_the_library(linked, tools, monkeypatch, can):  # noqa: F811
    library(monkeypatch, {'id': 'a1', 'name': 'Shopping List', 'url': 'https://list.example'})
    await linked.app.check(**({'can': can} if can else {}))
    await tools(pc_tools.pc_window, {'action': 'show', 'page': 'shopping list'}, {'shown': 'pane'} if can else {})
    assert linked.steps == [('pc.window', {'action': 'show', 'page': 'app:a1'}) if can else ('pc.open', {'path': 'https://list.example'})]
    said = await tools(pc_tools.pc_window, {'action': 'show', 'page': 'Garden plan'})
    assert said['error']['code'] == 'window_app_unknown' and said['names'] == ['Shopping List'] and len(linked.steps) == 1


@pytest.mark.parametrize('page', ['https://a.example/x', 'www.example.com', 'example.com/a b', 'project:index.html', '/home/fixture/Shopping', '~/Shopping', 'C:\\Shopping', 'list.html', 'a b.PNG'])
def test_an_address_or_a_file_is_no_name(page):
    assert pc_tools.NO_NAME.search(page)
    assert not any(map(pc_tools.NO_NAME.search, ('Shopping List', 'Dr. Who', 'Zoë’s dinners: 1/2', 'Plan 2.0')))


async def test_an_older_app_gets_a_page_of_bob_as_a_file(linked, tools, monkeypatch):  # noqa: F811
    library(monkeypatch, {'id': 'a1', 'name': 'Zoë’s dinners: 1/2', 'page': {'version': 1}})
    asked = page_of(monkeypatch)
    await linked.app.check()
    said = await tools(pc_tools.pc_window, {'action': 'show', 'page': 'app:a1'}, {}, {})
    (first, write), (second, opened) = linked.steps
    assert (first, second) == ('pc.write', 'pc.open') and opened['path'] == write['path']
    # In the browser the page has no internet either, and the rule comes before everything of the page.
    rule, rest = write['content'].removeprefix('<!doctype html>').split('>', 1)
    assert "default-src 'none'" in rule and rule.startswith('<meta http-equiv="Content-Security-Policy"') and rest == '<title>Dinners</title>'
    assert "other small apps in that browser can see it" in said['detail']
    assert write['path'].startswith('Zoë s dinners 1 2 ') and write['path'].endswith('.html') and write['path'] in said['detail']
    assert 'not kept in Bob' in said['detail'] and asked == [('builder.preview', {'library_id': 'a1'})]
    # The same page once more: the file is there, and it is opened.
    again = await tools(pc_tools.pc_window, {'action': 'show', 'page': 'app:a1'},
                        {'status': 'failed', 'reason': 'preimage_conflict: this file exists already.'}, {})
    assert again['shown'] == 'browser'
    await tools(pc_tools.pc_window, {'action': 'show', 'page': 'project:site/index.html'}, {}, {})
    assert asked[-1] == ('builder.preview', {'conversation_id': linked.followed, 'path': 'site/index.html'})
    assert linked.steps[-1][1]['path'].startswith('index ')


@pytest.mark.parametrize('data', [None, b'x' * 140_000])
async def test_a_page_too_large_for_the_older_app_points_to_the_phone(linked, tools, monkeypatch, data):  # noqa: F811
    library(monkeypatch, {'id': 'a1', 'name': 'Dinners', 'page': {'version': 1}})
    page_of(monkeypatch, data)
    await linked.app.check()
    said = await tools(pc_tools.pc_window, {'action': 'show', 'page': 'app:a1'})
    assert said['error']['code'] == 'pc_app_too_old' and said['instead'].endswith('On the phone it works: Explore, Dinners, Open.')


async def test_a_page_that_is_gone_or_refused_is_not_opened(linked, tools, monkeypatch):  # noqa: F811
    library(monkeypatch, {'id': 'a1', 'name': 'Dinners', 'page': {'version': 1}})
    page_of(monkeypatch)
    await linked.app.check()
    said = await tools(pc_tools.pc_window, {'action': 'show', 'page': 'app:a1'}, {'status': 'failed', 'reason': 'disk full'})
    assert said['result']['payload']['result']['reason'] == 'disk full' and len(linked.steps) == 1

    async def gone(*_a):
        raise ExecutionError('not_found', 404, 'This page is no longer there.')
    monkeypatch.setattr(Builder, 'command', gone)
    said = await tools(pc_tools.pc_window, {'action': 'show', 'page': 'app:a1'})
    assert said['error'] == {'code': 'not_found', 'detail': 'This page is no longer there.'}


@pytest.mark.parametrize('name,code,more', [
    ('Garden', 'window_app_unknown', {'names': ['Meal planner', 'Meals', 'Budget', 'Notes', 'Engine']}),
    ('meal', 'window_app_unsure', {'names': ['Meal planner (app:a1)', 'Meals (app:a2)']}),
    ('budget', 'window_app_empty', {}),
    ('Notes', 'window_app_empty', {'instead': 'Set url to https://n.example with work_change if the person wants to open it.'}),
    ('Engine', 'window_app_empty', {'instead': 'The person starts it in the Library on the PC.'})])
async def test_an_app_that_cannot_be_shown_is_said_with_the_way_on(linked, tools, monkeypatch, name, code, more):  # noqa: F811
    library(monkeypatch, {'id': 'a1', 'name': 'Meal planner', 'page': {}, 'url': 'https://m.example'}, {'id': 'a2', 'name': 'Meals'},
            {'id': 'a3', 'name': 'Budget'}, {'id': 'a4', 'name': 'Notes', 'found_url': 'https://n.example'}, {'id': 'a5', 'name': 'Engine', 'opens': 'pc'})
    await linked.app.check(can=ALL)
    said = await tools(pc_tools.pc_window, {'action': 'show', 'page': 'app:' + name})
    assert said['status'] == 'failed' and said['error']['code'] == code and said['error']['detail']
    assert {k: said[k] for k in more} == more and linked.steps == []


async def test_the_real_library_is_asked(linked, tools, monkeypatch):  # noqa: F811
    h = linked
    await h.app.check(can=ALL)
    await h.pool.execute("INSERT INTO work_library(lane,owner,id,revision,data,created_by) VALUES($1,'owner','a1',1,$2::jsonb,$3::jsonb)", h.portal.lane,
                         json.dumps({**DEFAULTS['app'], 'name': 'Meal  planner'}), '{"kind": "human"}')
    said = await tools(pc_tools.pc_window, {'action': 'show', 'page': 'app:meal planner'})
    assert said['error']['code'] == 'window_app_empty'
    said = await tools(pc_tools.pc_window, {'action': 'show', 'page': 'app:garden'})
    assert said['names'] == ['Meal  planner']


async def test_the_phone_shows_the_name_of_the_app(linked):  # noqa: F811
    h = linked
    await h.app.check(can=ALL)
    await h.pool.execute("INSERT INTO work_library(lane,owner,id,revision,data,created_by) VALUES($1,'owner','a1',1,$2::jsonb,$3::jsonb)", h.portal.lane,
                         json.dumps({**DEFAULTS['app'], 'name': 'Meal planner'}), '{"kind": "human"}')
    for page, shown in (('app:a1', 'Meal planner'), ('app:gone', 'app:gone')):
        turn = h.ask('pc.window', {'action': 'show', 'page': page})
        row = await waiting(h, turn)
        await h.app.check(asks={row['id']: {'reason': 'change', 'path': None, 'folder': None, 'note': None}})
        cards = await h.service.phone_cards(h.portal.lane, 'owner', h.portal.credential_epoch, decide=True, app=True)
        card = next(c for c in cards if c['id'] == row['id'])
        assert card['data']['details'] == f'Show: "{shown}"' and card['about']['facts'][0]['value'] == shown
        await h.app.claim(row)
        await h.app.finish(row)


async def test_a_program_is_closed_by_its_name_in_a_later_message(linked, tools):  # noqa: F811
    h = linked
    await h.app.check(can=ALL)
    opened = {'id': 'k9', 'name': 'Spotify', 'state': 'open', 'detail': 'Spotify is open.'}
    await tools(pc_tools.pc_open_app, {'app': 'spotify music'}, opened)
    for name in ('Spotify', 'SPOTIFY music ', 'k9'):
        await tools(pc_tools.pc_close, {'id': name}, {'id': 'k9', 'name': 'Spotify', 'state': 'closed'})
        assert h.steps[-1] == ('pc.app', {'action': 'close', 'id': 'k9'}), name
    # What Bob did not open goes to the PC app as it is, and that refuses it.
    await tools(pc_tools.pc_close, {'id': 'Firefox'}, {'status': 'failed', 'code': 'app_not_ours'})
    assert h.steps[-1][1]['id'] == 'Firefox'


async def test_one_shared_pc_without_the_link_uses_the_browser(linked, tools, monkeypatch):  # noqa: F811
    """Bob and the PC app on one Windows PC: that app has no window, and it is asked the older way."""
    monkeypatch.setattr(pc_link, 'server_install', lambda: False)
    asked = []

    async def request(self, context, operation, args, key, writer=None):
        asked.append((operation, args))
        return {'status': 'done'}
    monkeypatch.setattr('core.execution.pc.PC.request', request)
    said = await tools(pc_tools.pc_window, {'action': 'show', 'page': 'https://example.com'})
    assert asked == [('pc.open', {'path': 'https://example.com'})] and said['shown'] == 'browser'
