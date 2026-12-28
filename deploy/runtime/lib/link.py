"""Root-only enrollment for one linked Bob server per isolated lane."""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

# The caller puts core on the import path: the installed command and the
# core-account child name the installed copy, tests name their checkout. This
# module must not reorder it, or an installed copy could shadow code under test.
from core.linked_server import (CALL_SECONDS, ERRORS, LinkError, canonical, compare_tools,
                                encrypted, enroll, link_path, read_snapshot, validate_label,
                                validate_names, validate_url)

COMMAND_ERRORS = {
    'root_required': 'Run bob-link as root inside the runtime.',
    'invalid_command': 'Use bob-link probe, set, status or clear with a lane and the required options.',
    'invalid_lane': 'Choose an existing, enabled worker lane.',
    'worker_mode_required': 'Linked servers require an isolated worker runtime.',
    'link_storage_failed': 'The link could not be read or saved; check the runtime file permissions.',
    'core_restart_failed': 'The link was saved or cleared, but core could not restart; restart that lane before using it.',
    'link_already_enrolled': 'The lane already has a link; clear it before running the acceptance check.',
}
PYTHON = '/opt/bob/.venv/bin/python'


def emit(value):
    print(json.dumps(value, ensure_ascii=False), flush=True)


def command_failure(code):
    return {'ok': False, 'error': {'code': code, 'detail': {**ERRORS, **COMMAND_ERRORS}[code]}}


class CommandError(ValueError):
    def __init__(self, code):
        self.code = code
        super().__init__(COMMAND_ERRORS[code])


def require_root():
    if not hasattr(os, 'geteuid') or os.geteuid() != 0:
        raise CommandError('root_required')


def lane_info(name):
    from core.worker import mode
    if mode() != 'worker':
        raise CommandError('worker_mode_required')
    from lane import FAMILY, validate_name
    from worker import load_identity
    try:
        validate_name(name)
        root = FAMILY / name / 'bob-memory'
        if not (root / 'lane.env').is_file() or (root / '.disabled').exists():
            raise ValueError()
        return root, load_identity(name)
    except (OSError, ValueError, KeyError):
        raise CommandError('invalid_lane') from None


@contextmanager
def locked(name):
    import fcntl
    from lane import LOCK_PATH
    from common import writer_guard
    # Allocation -> lane command, the same ordering as bob-model and upgrades.
    with open(LOCK_PATH, 'a') as allocation, open('/run/bob-link-' + name + '.lock', 'a') as lock:
        fcntl.flock(allocation, fcntl.LOCK_EX)
        fcntl.flock(lock, fcntl.LOCK_EX)
        writer_guard(name)
        yield


async def service_operation(payload):
    """Runs only in a child that has already dropped to the lane core identity."""
    from core.linked_server import discover, call_tool, current_snapshot
    if payload['op'] == 'discover':
        return await discover(payload['url'])
    if payload['op'] == 'call':
        return json.loads(await call_tool(current_snapshot(), payload['tool'], payload['arguments'],
                                          conversation='linked-server-acceptance', face='assistant'))
    raise CommandError('invalid_command')


def child_main():
    import asyncio
    import logging
    logging.basicConfig(level=logging.INFO, stream=sys.stderr)
    try:
        emit({'ok': True, 'value': asyncio.run(service_operation(json.load(sys.stdin)))})
        return 0
    except LinkError as exc:
        emit(command_failure(exc.code))
        return 1
    except Exception:
        emit(command_failure('linked_result_invalid'))
        return 1


def as_core(root, ids, payload):
    # No shell, inherited proxies, provider credentials or supplementary groups.
    code = "import sys; sys.path[:0]=['/usr/local/lib/bob_runtime','/opt/bob/bobclaw-core']; from link import child_main; raise SystemExit(child_main())"
    try:
        result = subprocess.run([PYTHON, '-I', '-B', '-c', code], input=canonical(payload),
                                text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                timeout=CALL_SECONDS + 10, cwd=root,
                                env={'PATH': '/usr/local/bin:/usr/bin:/bin', 'BOB_LANE_ROOT': str(root),
                                     'BOB_EXECUTION_BOUNDARY': 'worker'},
                                user=ids['service_uid'], group=ids['service_gid'], extra_groups=[], umask=0o077)
        # Forward only our content-free audit records, never SDK transport logs.
        for line in result.stderr.splitlines():
            marker = 'INFO:bob.linked_server.audit:'
            if line.startswith(marker):
                receipt = json.loads(line[len(marker):])
                if receipt.get('event') == 'linked_tool_call':
                    print(canonical(receipt), file=sys.stderr, flush=True)
        value = json.loads(result.stdout)
        if not value['ok']:
            raise LinkError(value['error']['code'])
        return value['value']
    except subprocess.TimeoutExpired:
        raise LinkError('linked_server_timeout') from None
    except (OSError, KeyError, ValueError) as exc:
        if isinstance(exc, LinkError):
            raise
        raise LinkError('linked_server_unreachable') from None


def save(path, snapshot, gid):
    from common import root_directory
    root_directory(path.parent, mode=0o711)
    fd, temporary = tempfile.mkstemp(prefix='.link-', dir=path.parent)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as stream:
            os.fchown(stream.fileno(), 0, gid)
            os.fchmod(stream.fileno(), 0o640)
            stream.write(canonical(snapshot) + '\n')
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        sync_parent(path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def sync_parent(path):
    fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def load(path):
    return read_snapshot(path) if path.parent.exists() else None


def status_value(name, snapshot, live=None, error=None):
    if snapshot is None:
        return dict(ok=True, lane=name, enrolled=False, label=None, url=None, encrypted=None,
                    server=None, tools=[], reachable=None, check_error=None)
    states = {t['name']: t['state'] for t in compare_tools(snapshot, live)} if live is not None else {}
    return dict(ok=True, lane=name, enrolled=True, label=snapshot['label'], url=snapshot['url'],
                encrypted=encrypted(snapshot['url']), server=snapshot['server'],
                tools=[{**t, 'state': states.get(t['name'], 'unknown')} for t in snapshot['tools']],
                reachable=live is not None, check_error=command_failure(error)['error'] if error else None)


def check(name, root, ids, snapshot):
    if snapshot is None:
        return status_value(name, None)
    try:
        return status_value(name, snapshot, live=as_core(root, ids, {'op': 'discover', 'url': snapshot['url']}))
    except LinkError as exc:
        return status_value(name, snapshot, error=exc.code)


def restart(name):
    from common import systemctl
    try:
        systemctl('restart', 'bob-core@' + name + '.service')
    except (OSError, subprocess.CalledProcessError):
        raise CommandError('core_restart_failed') from None


def execute(args, *, guard=locked):
    require_root()
    # Validate before constructing lock names or touching any destination.
    root, ids = lane_info(args.lane)
    path = link_path(args.lane)
    # Every network check runs outside the allocation lock. A server that accepts
    # a connection and never answers must not make bob-model, bob-lane or an
    # update wait for two minutes. Reads need no lock: the file is replaced whole.
    if args.command == 'probe':
        validate_url(args.url)
        live = as_core(root, ids, {'op': 'discover', 'url': args.url})
        return dict(ok=True, lane=args.lane, url=args.url, encrypted=encrypted(args.url),
                    server=live['server'], tools=[{'name': t['name'], 'description':
                    t['description'].splitlines()[0] if t['description'].splitlines() else ''} for t in live['tools']])
    if args.command == 'status':
        return check(args.lane, root, ids, load(path))
    if args.command == 'set':
        validate_url(args.url)
        validate_label(args.label)
        names = validate_names(args.tools.split(',')) if args.tools is not None else None
        live = as_core(root, ids, {'op': 'discover', 'url': args.url})
        snapshot = enroll(args.url, args.label, live, names)
        with guard(args.lane):
            # The lane may have been disabled or removed while the server was asked.
            root, ids = lane_info(args.lane)
            save(path, snapshot, ids['service_gid'])
            restart(args.lane)
        # A fresh status check can report network drift after successful storage.
        return check(args.lane, root, ids, snapshot)
    if args.command == 'clear':
        with guard(args.lane):
            lane_info(args.lane)
            snapshot = load(path)
            if snapshot is not None:
                path.unlink()
                sync_parent(path)
            restart(args.lane)
        return dict(ok=True, lane=args.lane, enrolled=False, cleared=snapshot is not None)
    raise CommandError('invalid_command')


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise CommandError('invalid_command')


def main(argv=None):
    try:
        require_root()
        parser = Parser(description='Enroll one linked Bob server for a lane.')
        commands = parser.add_subparsers(dest='command', required=True, parser_class=Parser)
        for command in ('probe', 'set', 'status', 'clear'):
            sub = commands.add_parser(command)
            sub.add_argument('lane')
            if command in {'probe', 'set'}:
                sub.add_argument('--url', required=True)
            if command == 'set':
                sub.add_argument('--label', required=True)
                group = sub.add_mutually_exclusive_group(required=True)
                group.add_argument('--tools')
                group.add_argument('--all-tools', action='store_true')
        emit(execute(parser.parse_args(argv)))
        return 0
    except (CommandError, LinkError) as exc:
        emit(command_failure(exc.code))
        return 1
    except (OSError, ValueError, KeyError, subprocess.CalledProcessError):
        emit(command_failure('link_storage_failed'))
        return 1
