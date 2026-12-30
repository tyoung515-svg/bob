"""The ChatGPT model list this lane last read, how old it is, and what changed.

Core reads the account at start, once a day and when the owner asks. The result lies
in a private lane file: core never writes the root-owned lane.env. The sign-in's own
list in lane.env counts only until core has read a newer one.
"""
import asyncio
from datetime import datetime, timezone
import json
import logging
import re

import httpx

from core.backends import claude_state
from core.backends.openai_codex_models import effort_levels, enrolled_models, model_slug

NAME = 'model-lists.json'
DAY = 24 * 60 * 60
PROBLEMS = {
    'signin_expired': 'ChatGPT asks you to sign in again.',
    'unreachable': 'ChatGPT could not be reached.',
}
NEWEST = {'claude': 'https://downloads.claude.ai/claude-code-releases/latest',
          'codex': 'https://api.github.com/repos/openai/codex/releases/latest'}
logger = logging.getLogger(__name__)


def now():
    return datetime.now(timezone.utc).isoformat(timespec='seconds').replace('+00:00', 'Z')


def load(root):
    try:
        value = claude_state.load(root, '', name=NAME)
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def stamp(root):
    try:
        info = (root / NAME).stat()
        return info.st_ino, info.st_mtime_ns
    except OSError:
        return None


def parsed(value, kind):
    try:
        value = json.loads(value or '')
    except ValueError:
        value = None
    return value if isinstance(value, kind) else kind()


def openai(root, values):
    """The newest list known here: {read_at, models: [{slug, reasoning_efforts?}]}."""
    efforts = parsed(values.get('OPENAI_CODEX_REASONING_EFFORTS'), dict)
    signin = {'read_at': values.get('OPENAI_CODEX_MODELS_READ_AT') or None, 'models': [
        {'slug': slug, **({'reasoning_efforts': efforts[slug]} if slug in efforts else {})}
        for slug in parsed(values.get('OPENAI_CODEX_MODELS'), list) if model_slug(slug)]}
    own = load(root).get('openai')
    if not isinstance(own, dict) or not own.get('models') or (own.get('read_at') or '') < (signin['read_at'] or ''):
        return signin
    return {'read_at': own['read_at'], 'models': [m for m in own['models']
            if isinstance(m, dict) and model_slug(m.get('slug'))]}


def openai_binding(root, values, selected):
    """(models, efforts) for the lane's catalog. The chosen model always stays in it."""
    rows = openai(root, values)['models']
    models = enrolled_models([row['slug'] for row in rows], selected)
    return models, {row['slug']: effort_levels(row['reasoning_efforts']) for row in rows
                    if row['slug'] in models and isinstance(row.get('reasoning_efforts'), list)}


async def newest_programs(transport=None):
    """The newest published Claude Code and Codex versions; None when not readable."""
    result = {}
    async with httpx.AsyncClient(transport=transport, timeout=10, trust_env=False) as client:
        for name, url in NEWEST.items():
            try:
                response = await client.get(url, headers={'User-Agent': 'Bob/1.0'})
                response.raise_for_status()
                text = response.text if name == 'claude' else response.json()['tag_name'].removeprefix('rust-v')
                result[name] = text.strip() if re.fullmatch(r'\d+(?:\.\d+){1,3}', text.strip()) else None
            except (httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError):
                result[name] = None
    return result


async def refresh(lane=None, *, transport=None, programs=True):
    """Read the account's list now. A failed reading keeps the old list and says why."""
    from core.backends.openai_codex import OpenAICodexClient
    from core.backends.openai_codex_auth import CodexProviderError
    from core.lane_config import get_lane
    from core.worker.programs import claude_names
    lane = lane or get_lane()
    models = problem = None
    row = lane.backends.get('openai_codex')
    signed_in = row is not None and row.available
    if signed_in:
        try:
            models = await OpenAICodexClient(lane=lane, transport=transport).model_catalog(renew=True)
        except (CodexProviderError, OSError, ValueError) as exc:
            expired = getattr(exc, 'status', None) == 401 or 'sign in again' in str(exc)
            problem = 'signin_expired' if expired else 'unreachable'
    newest = await newest_programs(transport) if programs else {}
    before = openai(lane.root, lane.values)

    def compare(row, old, new):
        row['read_at'] = now()
        if old and set(old) != set(new):
            row['change'] = {'at': row['read_at'], 'new': [m for m in new if m not in old],
                             'gone': [m for m in old if m not in new]}

    def change(state):
        row = kept(state, 'claude')
        names = list(claude_names())
        compare(row, row.get('models'), names)
        state['claude'] = {**row, 'models': names}
        if signed_in:
            row = kept(state, 'openai')
            if models:
                compare(row, [m['slug'] for m in before['models']], [m['slug'] for m in models])
                row['models'] = models
            state['openai'] = {**row, 'checked_at': now(), 'problem': problem}
        for name, version in newest.items():
            if version:
                state.setdefault('newest', {})[name] = {'version': version, 'checked_at': now()}
    claude_state.update(lane.root, '', change, name=NAME)
    return summary(lane)


def kept(state, name):
    return state[name] if isinstance(state.get(name), dict) else {}


def summary(lane):
    """How old each list is, what changed, and which program is behind it."""
    from core.worker.programs import LABELS, installed
    state = load(lane.root)
    row, newest = kept(state, 'openai'), kept(state, 'newest')
    programs = {}
    for name in LABELS:
        have, latest = installed(name)['version'], newest.get(name) or {}
        programs[name] = {'program': LABELS[name], 'installed': have, 'newest': latest.get('version'),
                          'checked_at': latest.get('checked_at'),
                          'newer_available': bool(latest.get('version')) and
                          (have is None or version_key(latest['version']) > version_key(have))}
    result = {'claude': {'source': 'the installed Claude Code', 'read_at': kept(state, 'claude').get('read_at'),
                         'change': kept(state, 'claude').get('change'), **programs['claude']}}
    if 'openai_codex' in lane.backends and lane.backends['openai_codex'].available:
        listing = openai(lane.root, lane.values)
        slugs = [m['slug'] for m in listing['models']]
        selected = lane.backends['openai_codex'].model
        problem = row.get('problem')
        result['chatgpt'] = {'source': 'the ChatGPT account', 'read_at': listing['read_at'],
            'checked_at': row.get('checked_at'), 'problem': PROBLEMS.get(problem),
            'change': row.get('change'), 'chosen_model_offered': not selected or selected in slugs}
    result['codex'] = programs['codex']
    return result


def version_key(version):
    return tuple(int(part) for part in version.split('.'))


async def keep_current(sleep=asyncio.sleep):
    """At start and once a day. After a failed connection it tries again in an hour."""
    while True:
        pause = DAY
        try:
            result = await refresh()
            if (result.get('chatgpt') or {}).get('problem') == PROBLEMS['unreachable']:
                pause = 60 * 60
        except Exception as exc:
            logger.warning('model lists not refreshed (%s)', type(exc).__name__)
            pause = 60 * 60
        await sleep(pause)
