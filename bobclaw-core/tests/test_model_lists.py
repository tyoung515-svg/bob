"""Model lists that stay current. Made-up accounts and programs; no provider I/O."""
import asyncio
from dataclasses import replace
import json
import os

import httpx
import pytest

from core import lane_config as lc, model_lists as ml
from core.backends import openai_codex_auth
from core.backends.openai_codex_auth import LaneCodexAuth, TOKEN_URL
from core.worker import programs
from test_openai_codex_auth import auth_lane, jwt, set_tokens

OLD = ['gpt-old', 'gpt-both']


def enroll(root, *models, chosen='gpt-old', read_at='2026-12-01T00:00:00Z'):
    (root / 'lane.env').write_text('BOB_LANE_DEFAULT_BACKEND="openai_codex"\n'
        f"OPENAI_CODEX_MODEL=\"{chosen}\"\nOPENAI_CODEX_MODELS='{json.dumps(list(models))}'\n"
        f'OPENAI_CODEX_MODELS_READ_AT="{read_at}"\n')
    lc._cached_lane.cache_clear()
    return lc.get_lane()


def provider(models=('gpt-new', 'gpt-both'), *, renewal=200, listing=200, calls=None):
    calls = calls if calls is not None else []

    async def answer(request):
        url = str(request.url)
        if url == TOKEN_URL:
            calls.append('renew')
            await asyncio.sleep(0.02)
            if renewal != 200:
                return httpx.Response(renewal, json={'error': 'invalid_grant' if renewal == 400 else 'busy'})
            return httpx.Response(200, json={'access_token': jwt(4000000000), 'refresh_token': 'fake-rotated'})
        if '/models?' in url:
            calls.append('list')
            return httpx.Response(listing, json={'models': [
                {'slug': m, 'supported_reasoning_levels': [{'effort': 'low'}]} for m in models]})
        if url == ml.NEWEST['claude']:
            return httpx.Response(200, text='9.9.9\n')
        if url == ml.NEWEST['codex']:
            return httpx.Response(200, json={'tag_name': 'rust-v0.1.0'})
        raise AssertionError(url)
    return httpx.MockTransport(answer)


@pytest.mark.asyncio
async def test_new_and_gone_models_apply_without_a_restart_and_the_choice_stays(auth_lane):
    lane, path = auth_lane
    set_tokens(path, access_token=jwt(4000000000))
    lane = enroll(lane.root, *OLD)
    before = (lane.root / 'lane.env').read_bytes()
    result = await ml.refresh(transport=provider())
    chat = result['chatgpt']
    assert chat['change']['new'] == ['gpt-new'] and chat['change']['gone'] == ['gpt-old']
    assert chat['read_at'] == chat['checked_at'] and chat['problem'] is None
    assert chat['chosen_model_offered'] is False
    row = lc.get_lane().backends['openai_codex']
    assert row.model == 'gpt-old' and set(row.models) == {'gpt-new', 'gpt-both', 'gpt-old'}
    assert lc.get_lane().require('openai_codex', 'gpt-new').model == 'gpt-old'
    assert (lane.root / 'lane.env').read_bytes() == before
    assert (lane.root / ml.NAME).stat().st_mode & 0o777 == 0o600
    # A fresh reader sees the same list; reading it again reports no second change.
    assert lc.read_lane(lane.root).backends['openai_codex'].models == row.models
    again = await ml.refresh(transport=provider())
    assert again['chatgpt']['change'] == chat['change']


@pytest.mark.asyncio
async def test_a_later_sign_in_list_wins_over_an_older_reading(auth_lane):
    lane, path = auth_lane
    set_tokens(path, access_token=jwt(4000000000))
    lane = enroll(lane.root, *OLD)
    await ml.refresh(transport=provider(), programs=False)
    lane = enroll(lane.root, 'gpt-other-account', chosen='gpt-other-account', read_at='2999-01-01T00:00:00Z')
    assert lane.backends['openai_codex'].models == ('gpt-other-account',)


@pytest.mark.asyncio
async def test_expired_session_is_renewed_once_while_a_chat_turn_runs(auth_lane):
    lane, path = auth_lane
    set_tokens(path, access_token=jwt(1))
    lane = enroll(lane.root, *OLD)
    calls = []
    transport = provider(calls=calls)

    async def chat_turn():
        async with httpx.AsyncClient(transport=transport) as client:
            return await LaneCodexAuth(lane).credentials(client)
    result, credentials = await asyncio.gather(ml.refresh(transport=transport, programs=False), chat_turn())
    assert calls.count('renew') == 1 and result['chatgpt']['problem'] is None
    assert credentials.refresh == json.loads(path.read_text())['tokens']['refresh_token'] == 'fake-rotated'


@pytest.mark.asyncio
async def test_no_renewal_starts_while_the_new_tokens_could_not_be_saved(auth_lane, monkeypatch):
    lane, path = auth_lane
    set_tokens(path, access_token=jwt(1))
    lane = enroll(lane.root, *OLD)
    lane = replace(lane, values={**lane.values, 'BOB_WORKER_ID': 'fixture', 'BOB_WORKER_UID': str(os.getuid())})
    path.chmod(0o640)
    worker = openai_codex_auth.worker_client
    monkeypatch.setattr(openai_codex_auth, 'execution_mode', lambda: 'worker')
    monkeypatch.setattr(worker, 'configuration', lambda: {'lane_id': 'fixture',
        'auth_socket': str(lane.root / 'auth.sock'), 'workspaces': {'scratch': str(lane.root)}})
    before, calls = path.read_bytes(), []
    for _ in range(2):  # The worker side is down, and an hour later it still is.
        chat = (await ml.refresh(lane, transport=provider(calls=calls), programs=False))['chatgpt']
        assert chat['problem'] == 'ChatGPT could not be reached.'
    assert calls == [] and path.read_bytes() == before
    # It is back: the untouched token still renews.
    monkeypatch.setattr(worker, 'unavailable_reason', lambda profile: None)
    monkeypatch.setattr(worker, 'request', lambda profile, **kwargs: kwargs['input'])
    monkeypatch.setattr(worker, 'exchange', lambda text: path.write_text(json.dumps(json.loads(text)['auth'])))
    chat = (await ml.refresh(lane, transport=provider(calls=calls), programs=False))['chatgpt']
    assert chat['problem'] is None and calls == ['renew', 'list']
    assert json.loads(path.read_text())['tokens']['refresh_token'] == 'fake-rotated'


@pytest.mark.asyncio
async def test_core_stopping_lets_a_renewal_in_flight_reach_the_file(auth_lane, monkeypatch):
    import start
    from core.execution import api
    lane, path = auth_lane
    set_tokens(path, access_token=jwt(1))
    enroll(lane.root, *OLD)
    calls = []

    async def nothing(*args):
        pass
    monkeypatch.setattr(api, 'cleanup', nothing)
    monkeypatch.setattr(start, 'close_sqlite', nothing)
    task = asyncio.create_task(ml.refresh(transport=provider(calls=calls), programs=False))
    while not calls:
        await asyncio.sleep(0)
    await start._on_cleanup({start.MODEL_LISTS_KEY: task})
    assert task.cancelled() and calls == ['renew']
    assert json.loads(path.read_text())['tokens']['refresh_token'] == 'fake-rotated'


@pytest.mark.asyncio
@pytest.mark.parametrize('kind,reason', [
    (dict(renewal=400), 'ChatGPT asks you to sign in again.'),
    (dict(renewal=503), 'ChatGPT could not be reached.'),
    (dict(listing=401), 'ChatGPT asks you to sign in again.'),
    (dict(listing=503), 'ChatGPT could not be reached.')])
async def test_failed_reading_keeps_the_old_list_its_date_and_a_reason(auth_lane, kind, reason):
    lane, path = auth_lane
    set_tokens(path, access_token=jwt(1))
    lane = enroll(lane.root, *OLD)
    chat = (await ml.refresh(transport=provider(**kind), programs=False))['chatgpt']
    assert chat['problem'] == reason and chat['read_at'] == '2026-12-01T00:00:00Z' < chat['checked_at']
    assert chat['change'] is None
    assert lc.get_lane().backends['openai_codex'].models == tuple(OLD)


@pytest.mark.asyncio
async def test_daily_reading_and_an_hour_after_a_failed_connection(monkeypatch):
    answers = [{'chatgpt': {'problem': None}}, {'chatgpt': {'problem': ml.PROBLEMS['unreachable']}},
               {'chatgpt': {'problem': ml.PROBLEMS['signin_expired']}}, RuntimeError('broken')]
    pauses = []

    async def refresh():
        answer = answers[len(pauses)]
        if isinstance(answer, Exception):
            raise answer
        return answer

    async def sleep(seconds):
        pauses.append(seconds)
        if len(pauses) == len(answers):
            raise asyncio.CancelledError
    monkeypatch.setattr(ml, 'refresh', refresh)
    with pytest.raises(asyncio.CancelledError):
        await ml.keep_current(sleep)
    assert pauses == [ml.DAY, 3600, ml.DAY, 3600]


@pytest.mark.asyncio
async def test_programs_say_which_version_and_whether_a_newer_one_exists(auth_lane, monkeypatch):
    lane, path = auth_lane
    set_tokens(path, access_token=jwt(4000000000))
    lane = enroll(lane.root, *OLD)
    result = await ml.refresh(transport=provider())
    assert result['claude']['installed'] == programs.pinned('claude')['version']
    assert result['claude']['newest'] == '9.9.9' and result['claude']['newer_available']
    assert result['codex']['newest'] == '0.1.0' and not result['codex']['newer_available']
    # The next Claude Code brings its own names.
    assert result['claude']['read_at'] and result['claude']['change'] is None
    monkeypatch.setattr(programs, 'installed', lambda name: {**programs.pinned(name), 'version': '9.9.9',
        'names': {'default': None, 'opus': 'claude-opus-9'}, 'exact': ['claude-opus-9', 'claude-opus-5-6']})
    result = (await ml.refresh(transport=provider()))['claude']
    assert result['change']['new'] == ['claude-opus-9'] and 'sonnet' in result['change']['gone']
    assert not result['newer_available']
    # A publisher that cannot be read leaves what was known.
    assert (await ml.newest_programs(httpx.MockTransport(lambda r: httpx.Response(500)))) == {
        'claude': None, 'codex': None}


def test_claude_names_labels_and_observed_answers(monkeypatch):
    rows = {r['model']: r for r in programs.claude_choices(observed={'opus': 'claude-opus-5-5'})}
    assert rows['opus'] == {'model': 'opus', 'label': 'Opus (now Opus 5.5)', 'exact': 'claude-opus-5-5'}
    assert rows['sonnet']['exact'] == 'claude-sonnet-5-6' and rows['claude-sonnet-5-6']['label'] == 'Sonnet 5.6'
    assert rows['default'] == {'model': 'default', 'label': 'Account default'}
    assert programs.readable('claude-haiku-5-5-20261001') == 'Haiku 5.5' and programs.readable('odd') == 'odd'
    # A program this file does not know gives no exact name for a short one.
    monkeypatch.setattr(programs, 'installed', lambda name: {**programs.pinned(name), 'version': None})
    unknown = {r['model']: r for r in programs.claude_choices()}
    assert 'exact' not in unknown['opus'] and unknown['opus']['label'] == 'Opus'
