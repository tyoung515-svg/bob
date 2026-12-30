"""Public runtime facts and the in-process native portal heartbeat."""

import json
import os
import socket
import time
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path


PC_POLL_WINDOW_SECONDS = 45
_last_poll = {}


def _proc_version():
    try:
        return Path('/proc/version').read_text(encoding='utf-8')
    except OSError:
        return ''


def detect_kind(environ, read_version, has_interop):
    override = environ.get('BOB_INSTALL_KIND')
    if override in {'pc', 'server'}:
        return override, 'deployment'
    version = read_version().casefold()
    wsl = environ.get('WSL_DISTRO_NAME') or 'microsoft' in version or 'wsl' in version or has_interop()
    return ('pc' if wsl else 'server'), 'detection'


@lru_cache(maxsize=1)
def _host_profile():
    from core.guide import public_id

    kind, source = detect_kind(os.environ, _proc_version,
                               Path('/proc/sys/fs/binfmt_misc/WSLInterop').exists)
    return kind, source, public_id(socket.gethostname())


def build_version():
    from core.guide import public_id

    try:
        data = json.loads(Path('/etc/bob/runtime-version').read_text(encoding='utf-8'))
        return {key: public_id(data.get(key)) for key in ('build_id', 'git_rev')}
    except (OSError, ValueError, AttributeError):
        return {'build_id': 'unknown', 'git_rev': 'unknown'}


def profile(version=None):
    from core.execution.api import lane_id
    from core.linked_server import current_snapshot

    kind, source, host = _host_profile()
    return {'kind': kind, 'kind_source': source, 'host': host, 'lane': lane_id(),
            'build_id': (version if version is not None else build_version())['build_id'],
            'linked_server_enrolled': current_snapshot() is not None}


def record_pc_poll(lane, owner):
    _last_poll[lane, owner] = time.monotonic(), time.time()


def pc_connection(lane, owner):
    if not owner:
        return {'connected': None, 'last_seen': None,
                'connection_evidence': 'This turn has no owner identity for a broker poll lookup.'}
    from core.execution.pc_link import LIVE, reachable, refusal
    entry = LIVE.get((lane, owner))
    if entry:
        problem = refusal(entry)
        return {'connected': reachable(entry), 'last_seen': datetime.fromtimestamp(entry['at'], timezone.utc).isoformat(),
                'connection_evidence': problem[1] if problem else 'The PC app is connected and agents may work on the PC.'}
    seen = _last_poll.get((lane, owner))
    if seen is None:
        return {'connected': False, 'last_seen': None,
                'connection_evidence': 'Core has seen no authenticated poll from the PC app of this owner since it started.'}
    observed, timestamp = seen
    connected = time.monotonic() - observed <= PC_POLL_WINDOW_SECONDS
    return {'connected': connected, 'last_seen': datetime.fromtimestamp(timestamp, timezone.utc).isoformat(),
            'connection_evidence': (f'Core received an authenticated poll from the PC app within {PC_POLL_WINDOW_SECONDS} seconds.'
                                    if connected else f'The last authenticated poll from the PC app is over {PC_POLL_WINDOW_SECONDS} seconds old.')}
