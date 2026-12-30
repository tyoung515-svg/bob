"""Bring in a newer Claude Code or Codex without a whole Bob update. Root only.

Knows the two publishers' own addresses and nothing else. A new program is checked
against the publisher's checksum and against the turn contract before the switch.
The program it replaces stays, so `undo` can go back.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import pwd
import re
import shutil
import subprocess
import tarfile
import tempfile
import time

import httpx

from common import CODEX_CONFIG, require_root
from core.model_lists import NEWEST, version_key
from core.worker import claude_turn_contract, codex_turn_contract, programs

CLAUDE = 'https://downloads.claude.ai/claude-code-releases/'
CODEX = 'https://github.com/openai/codex/releases/download/'
PLATFORM = '-x86_64-unknown-linux-musl'
CODEX_FILES = ('codex', 'codex-code-mode-host')
LOCK = '/run/bob-cli.lock'
MAX_FILE = 1024 ** 3
SPACE = 2 * 1024 ** 3
IDLE_SECONDS = 60
PROC = Path('/proc')
TRANSPORT = None

ERRORS = {
    'publisher_unreachable': 'The publisher could not be reached, or its answer was not understood. Nothing was changed.',
    'checksum_mismatch': "The download does not match the publisher's checksum. Nothing was changed.",
    'contract_changed': 'The new version does not accept the way Bob starts it. The old one stays.',
    'program_busy': 'An answer is being written with this program right now. Try again in a moment.',
    'no_space': 'There is not enough free disk space. Nothing was changed.',
    'nothing_to_undo': 'There is no earlier version to go back to.',
    'in_progress': 'Another update of these programs is running.',
}


class Refused(ValueError):
    def __init__(self, code):
        super().__init__(ERRORS[code])
        self.code = code


def publisher(url):
    try:
        with httpx.Client(transport=TRANSPORT, timeout=20, trust_env=False) as client:
            response = client.get(url, headers={'User-Agent': 'Bob/1.0'})
            response.raise_for_status()
            return response.text
    except httpx.HTTPError:
        raise Refused('publisher_unreachable') from None


def newest(name):
    """The publisher's newest release: version, and each file's address and checksum."""
    try:
        if name == 'claude':
            version = publisher(NEWEST['claude']).strip()
            if not re.fullmatch(r'\d+\.\d+\.\d+', version):
                raise ValueError
            manifest = json.loads(publisher(CLAUDE + version + '/manifest.json'))
            files = {'claude': (CLAUDE + version + '/linux-x64/claude',
                                manifest['platforms']['linux-x64']['checksum'])}
            if manifest['version'] != version:
                raise ValueError
        else:
            release = json.loads(publisher(NEWEST['codex']))
            version = release['tag_name'].removeprefix('rust-v')
            if not re.fullmatch(r'\d+\.\d+\.\d+', version) or release['prerelease'] or release['draft']:
                raise ValueError
            digests = {asset['name']: asset['digest'] for asset in release['assets']}
            files = {file: (f'{CODEX}rust-v{version}/{file}{PLATFORM}.tar.gz',
                            digests[file + PLATFORM + '.tar.gz'].removeprefix('sha256:')) for file in CODEX_FILES}
        if not all(re.fullmatch('[0-9a-f]{64}', digest) for _, digest in files.values()):
            raise ValueError
        return {'version': version, 'files': files}
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        if isinstance(exc, Refused):
            raise
        raise Refused('publisher_unreachable') from None


def download(url, digest, target):
    seen, size = hashlib.sha256(), 0
    try:
        with httpx.Client(transport=TRANSPORT, timeout=60, trust_env=False, follow_redirects=True) as client:
            with client.stream('GET', url, headers={'User-Agent': 'Bob/1.0'}) as response, target.open('xb') as out:
                response.raise_for_status()
                if response.url.scheme != 'https':
                    raise Refused('publisher_unreachable')
                for block in response.iter_bytes(1024 * 1024):
                    size += len(block)
                    if size > MAX_FILE:
                        raise Refused('checksum_mismatch')
                    seen.update(block)
                    out.write(block)
    except httpx.HTTPError:
        raise Refused('publisher_unreachable') from None
    if seen.hexdigest() != digest:
        raise Refused('checksum_mismatch')


def fetch(name, release, folder):
    for file, (url, digest) in release['files'].items():
        target = folder / file
        if not url.endswith('.tar.gz'):
            download(url, digest, target)
        else:
            packed = folder / (file + '.tar.gz')
            download(url, digest, packed)
            with tarfile.open(packed) as archive:
                members = [m for m in archive if m.isfile() and Path(m.name).name in (file, file + PLATFORM)]
                if len(members) != 1 or members[0].size > MAX_FILE:
                    raise Refused('contract_changed')
                with archive.extractfile(members[0]) as source, target.open('xb') as out:
                    shutil.copyfileobj(source, out, 1024 * 1024)
            packed.unlink()
        target.chmod(0o755)


def sha(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def sample(name):
    """The words Bob really starts a turn with; the check can never drift from them."""
    turn = dict(version=1, model='opus', system='', history=[{'role': 'user', 'content': ''}], effort='low',
                tools=[{'name': 'check', 'description': '', 'inputSchema': {}}], timeout=60, network_proxy={})
    if name == 'claude':
        return claude_turn_contract.invocation(turn, '/nonexistent/a', '/nonexistent/b')[1:]
    return codex_turn_contract.invocation(dict(turn, cli='codex', profile='gpt', model='gpt'),
                                          '/nonexistent/a', '/nonexistent/b', '/nonexistent')[1:]


def as_nobody():
    account = pwd.getpwnam('nobody')
    return dict(user=account.pw_uid, group=account.pw_gid, extra_groups=[])


@contextmanager
def trial(program):
    """Run the new program as nobody, in an empty home, without any sign-in."""
    identity = as_nobody()
    with tempfile.TemporaryDirectory(prefix='bob-cli-check-') as name:
        home = Path(name)
        (home / 'config.toml').write_text(CODEX_CONFIG)
        if identity:
            for path in (home, home / 'config.toml'):
                os.chown(path, identity['user'], identity['group'])

        def run(*words, stdin=''):
            try:
                result = subprocess.run([str(program), *words], input=stdin, text=True, capture_output=True,
                    timeout=60, cwd=home, **identity, env={'PATH': '/usr/local/bin:/usr/bin:/bin', 'HOME': name,
                        'CLAUDE_CONFIG_DIR': name, 'CODEX_HOME': name, 'DISABLE_AUTOUPDATER': '1',
                        'CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC': '1'})
            except (OSError, subprocess.SubprocessError):
                raise Refused('contract_changed') from None
            if result.returncode:
                raise Refused('contract_changed')
            return result.stdout
        try:
            yield run
        except Refused:
            raise
        except (ValueError, KeyError, TypeError, AttributeError):  # An answer Bob cannot read.
            raise Refused('contract_changed') from None


def require_flags(words, text):
    for flag in {w for w in words if re.fullmatch(r'--?[A-Za-z][A-Za-z-]*', w)}:
        if not re.search(r'(?<![\w-])' + re.escape(flag) + r'(?![\w-])', text):
            raise Refused('contract_changed')


def check(name, folder, version, old):
    """The turn contract, checked on the new program itself. Returns its card."""
    words = sample(name)
    with trial(folder / name) as run:
        if version not in run('--version').split():
            raise Refused('contract_changed')
        card = {'version': version, 'files': {f.name: sha(f) for f in folder.iterdir()}}
        if name == 'claude':
            require_flags(words, run('--help'))
            require_flags(['--claudeai'], run('auth', 'login', '--help'))
            # Claude Code answers this without a sign-in and without a model call.
            ask = {'type': 'control_request', 'request_id': 'names', 'request': {'subtype': 'initialize'}}
            answer = next((event['response']['response'] for event in map(json.loads, run(
                *words, stdin=json.dumps(ask) + '\n').splitlines()) if event.get('type') == 'control_response'), {})
            offered = {m['value']: m.get('resolvedModel') for m in answer.get('models', [])
                       if re.fullmatch(r'[a-z]{1,32}', m['value'])}
            if not {'default', 'opus', 'sonnet'} <= offered.keys():
                raise Refused('contract_changed')
            exact = [m for m in offered.values() if m and re.fullmatch(r'claude-[a-z0-9-]{1,64}', m)]
            card.update(names={**{m: (x if x in exact else None) for m, x in offered.items()}, 'default': None},
                        exact=list(dict.fromkeys([*exact, *old['exact']])))
        else:
            require_flags(words, run('exec', '--help'))
            require_flags(['--device-auth', '--with-api-key'], run('login', '--help'))
            settings = [w for i, w in enumerate(words) if w == '-c' or words[i - 1] == '-c']
            if not any(server['name'] == 'bob' for server in json.loads(run('mcp', 'list', '--json', *settings))):
                raise Refused('contract_changed')
        return card


def write_card(folder, card):
    path = folder / 'program.json'
    path.write_text(json.dumps(card, indent=2) + '\n')
    path.chmod(0o644)


def link(target, path):
    """Atomic: a starting turn finds either the old or the new program, never none."""
    fresh = path.with_name('.' + path.name + '.new')
    fresh.unlink(missing_ok=True)
    fresh.symlink_to(target)
    os.replace(fresh, path)


def program_path(name):
    return Path(programs.pinned(name)['path'])


def running(name):
    path = str(program_path(name).resolve())
    for entry in PROC.glob('[0-9]*/exe'):
        try:
            if os.readlink(entry).removesuffix(' (deleted)') == path:
                return True
        except OSError:
            pass
    return False


def wait_idle(name):
    deadline = time.monotonic() + IDLE_SECONDS
    while running(name):
        if time.monotonic() >= deadline:
            raise Refused('program_busy')
        time.sleep(1)


def version_of(name):
    """The installed version; a program without a card is asked itself."""
    version = programs.installed(name)['version']
    if version or not program_path(name).exists():
        return version
    with trial(program_path(name)) as run:
        return next((w for w in run('--version').split() if re.fullmatch(r'\d+\.\d+\.\d+', w)), None)


def keep_current(name):
    """The image's own program gets a folder too, before its place becomes a link."""
    path, store = program_path(name), programs.STORE / name
    if path.resolve().is_relative_to(store):
        return path.resolve().parent
    card, version = programs.installed(name), version_of(name)
    if not version:
        raise Refused('contract_changed')
    folder = store / version
    if not (folder / 'program.json').exists():
        shutil.rmtree(folder, ignore_errors=True)
        folder.mkdir(mode=0o755, parents=True)
        for file in ((name,) if name == 'claude' else CODEX_FILES):
            if (path.parent / file).exists():
                shutil.copy2(path.parent / file, folder / file)
        kept = {'version': version, 'files': {f.name: sha(f) for f in folder.iterdir()}}
        if name == 'claude':
            kept.update(names=card['names'] if card['version'] else dict.fromkeys(card['names']), exact=card['exact'])
        write_card(folder, kept)
    return folder


def switch(name, folder):
    store = programs.STORE / name
    old = keep_current(name)
    wait_idle(name)
    link(old.name, store / 'previous')
    link(folder.name, store / 'current')  # A Bob update replaces the program's own place.
    link(folder / name, program_path(name))
    for path in store.iterdir():
        if path.name not in {'previous', 'current', old.name, folder.name}:
            shutil.rmtree(path, ignore_errors=True)
    return old


def update(name):
    release = newest(name)
    before = version_of(name)
    if before and version_key(release['version']) <= version_key(before):
        return {'ok': True, 'program': name, 'changed': False, 'from': before, 'to': before}
    store = programs.STORE / name
    store.mkdir(mode=0o755, parents=True, exist_ok=True)
    if shutil.disk_usage(store).free < SPACE:
        raise Refused('no_space')
    fresh = Path(tempfile.mkdtemp(prefix='.new-', dir=store))
    try:
        fresh.chmod(0o755)
        fetch(name, release, fresh)
        write_card(fresh, check(name, fresh, release['version'], programs.pinned('claude')))
        folder = store / release['version']
        shutil.rmtree(folder, ignore_errors=True)
        fresh.rename(folder)
    finally:
        shutil.rmtree(fresh, ignore_errors=True)
    switch(name, folder)
    return {'ok': True, 'program': name, 'changed': True, 'from': before, 'to': release['version']}


def undo(name):
    store = programs.STORE / name
    before, folder = version_of(name), (store / 'previous').resolve()
    if not (store / 'previous').is_symlink() or not (folder / 'program.json').is_file() or folder.name == before:
        raise Refused('nothing_to_undo')
    card = json.loads((folder / 'program.json').read_text())
    if any(sha(folder / file) != digest for file, digest in card['files'].items()):
        raise Refused('nothing_to_undo')
    switch(name, folder)
    return {'ok': True, 'program': name, 'changed': True, 'from': before, 'to': folder.name}


def status():
    result = {}
    for name in programs.LABELS:
        previous = programs.STORE / name / 'previous'
        try:
            latest = newest(name)['version']
        except Refused:
            latest = None
        result[name] = {'installed': version_of(name), 'newest': latest,
                        'previous': os.readlink(previous) if previous.is_symlink() else None}
    return {'ok': True, 'programs': result}


def keep_newer():
    """After a Bob update: the Claude Code that was in use stays when it is newer.

    One that was taken back with `undo` was not in use, so it stays away."""
    for name in programs.LABELS:
        path, store = program_path(name), programs.STORE / name
        used = (store / 'current').resolve()
        if path.resolve().is_relative_to(store) or not (used / 'program.json').is_file():
            continue
        if version_key(used.name) > version_key(programs.pinned(name)['version']):
            link(used / name, path)


@contextmanager
def locked():
    with open(LOCK, 'a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Refused('in_progress') from None
        yield


def main():
    parser = argparse.ArgumentParser(prog='bob-runtime cli', description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    commands.add_parser('status')
    for command in ('update', 'undo'):
        commands.add_parser(command).add_argument('program', choices=programs.LABELS)
    args = parser.parse_args()
    require_root()
    os.umask(0o022)  # The lanes read these programs.
    try:
        if args.command == 'status':
            result = status()
        else:
            with locked():
                result = (update if args.command == 'update' else undo)(args.program)
    except Refused as exc:
        result = {'ok': False, 'error': {'code': exc.code, 'detail': ERRORS[exc.code]}}
    print(json.dumps(result), flush=True)
    return 0 if result['ok'] else 1
