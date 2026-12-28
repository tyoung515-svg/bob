"""Root-only channel enrolment. Network probes never hold a lane lock."""
from contextlib import contextmanager
import argparse
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys
import time
import urllib.error
import urllib.request

from core.channel_state import CONTROLS, STATE, PRIVACY_NOTICE, DISCORD_PRIVACY_NOTICE, control_path, read_control

ERRORS = {
    'root_required': 'Run bob-channel as root inside the runtime.',
    'invalid_command': 'Use bob-channel status, set-token, pair, unpair, options or clear with a lane, kind and the required options.',
    'invalid_lane': 'Choose an existing, enabled worker lane.',
    'worker_mode_required': 'Channels require an isolated worker runtime.',
    'channel_not_enrolled': 'Set a bot token before pairing accounts or changing channel options.',
    'invalid_token': 'Supply one Telegram bot token on standard input.',
    'discord_token_rejected': 'Discord rejected the bot token; copy the current token from the Developer Portal.',
    'discord_unreachable': 'Discord could not be reached; check the network and try again.',
    'telegram_unreachable': 'Telegram could not be reached; check the runtime network and try again.',
    'telegram_token_rejected': 'Telegram rejected the bot token; supply a current token from BotFather.',
    'pair_limit': 'Unpair an account before pairing another; a channel supports five accounts.',
    'invalid_account': 'Choose a positive numeric paired account id.',
    'channel_storage_failed': 'The channel could not be read or saved; check the runtime file permissions.',
    'channel_mint_failed': 'The channel bearer could not be minted; check the runtime credential state.',
    'channel_service_failed': 'The channel change was saved, but its service operation failed; retry the command.',
}
PYTHON = '/opt/bob/.venv/bin/python'


class ChannelError(ValueError):
    def __init__(self, code, detail=None):
        self.code = code
        super().__init__(detail or ERRORS[code])


def failure(code, detail=None):
    return {'ok': False, 'error': {'code': code, 'detail': detail or ERRORS[code]}}


def require_root():
    if not hasattr(os, 'geteuid') or os.geteuid() != 0:
        raise ChannelError('root_required')


def lane_info(name):
    from core.worker import mode
    if mode() != 'worker':
        raise ChannelError('worker_mode_required')
    from lane import FAMILY, validate_name
    from worker import load_identity
    try:
        validate_name(name)
        root = FAMILY / name / 'bob-memory'
        ids = load_identity(name)
        if not (root / 'lane.env').is_file() or (root / '.disabled').exists() or 'gateway_uid' not in ids:
            raise ValueError()
        return root, ids
    except (OSError, ValueError, KeyError):
        raise ChannelError('invalid_lane') from None


@contextmanager
def locked(name):
    import fcntl
    from lane import LOCK_PATH
    from common import writer_guard
    with open(LOCK_PATH, 'a') as stream:
        fcntl.flock(stream, fcntl.LOCK_EX)
        writer_guard(name)
        yield


def telegram_identity(token):
    # The URL necessarily carries Telegram's token, but never leaves this
    # process except as TLS traffic. Never propagate HTTP exceptions or bodies.
    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *args, **kwargs):
            return None
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
    try:
        with opener.open('https://api.telegram.org/bot' + token + '/getMe', timeout=15) as response:
            value = json.loads(response.read(65537))
        if not value.get('ok'):
            raise ChannelError('telegram_token_rejected')
        result = value['result']
        if (type(result.get('id')) is not int or result['id'] <= 0
                or not isinstance(result.get('username'), str)
                or not re.fullmatch('[A-Za-z][A-Za-z0-9_]{0,63}', result['username'])):
            raise ChannelError('telegram_token_rejected')
        return {'id': result['id'], 'username': result['username']}
    except ChannelError:
        raise
    except urllib.error.HTTPError as exc:
        raise ChannelError('telegram_token_rejected' if exc.code in {400, 401, 404} else 'telegram_unreachable') from None
    except (OSError, ValueError, KeyError, TypeError):
        raise ChannelError('telegram_unreachable') from None


def channel_call(function, *args, kind='telegram'):
    return function(*args) if kind=='telegram' else function(*args, kind=kind)


def account_name(ids, kind='telegram'):
    return {'app': 'bob-p-', 'discord': 'bob-d-', 'telegram': 'bob-t-'}[kind] + ids['lane_id']


def unit(name, kind):
    service = 'phone' if kind == 'app' else kind
    return f'bob-{service}@{name}.service'


def provision_phone(name, root, ids):
    # Install once. Upgrades preserve the key, token generation and revocations.
    from common import read_env
    env = read_env(root / 'lane.env')
    account = provision(name, ids, kind='app')
    previous = read_control(name, 'app')
    control = dict(previous or {}, gateway_port=int(env['BOBCLAW_GATEWAY_PORT']),
                   relays=env.get('BOB_PHONE_RELAYS', ''))
    if previous is None:
        control.update(version=1, enrolled=True, approvals='decide', generation=secrets.token_hex(24))
        mint(name, root, ids, control, account, kind='app')
    elif control.get('enrolled') and renewal_due(name, root, ids, control, 'app', account):
        mint(name, root, ids, control, account, kind='app')
    if previous != control:
        save_control(name, control, kind='app')
    return unit(name, 'app')


def discord_identity(token):
    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *args, **kwargs):
            return None
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
    request = urllib.request.Request('https://discord.com/api/v10/users/@me',
        headers={'Authorization':'Bot '+token, 'User-Agent':'Bob phone link'})
    try:
        with opener.open(request, timeout=15) as response:
            value = json.loads(response.read(65537))
        identifier = value.get('id')
        if (not isinstance(identifier,str) or not identifier.isascii() or not identifier.isdecimal()
                or not 0<int(identifier)<2**63 or value.get('bot') is not True
                or not isinstance(value.get('username'),str) or not 1<=len(value['username'])<=80
                or any(ord(c)<32 or 127<=ord(c)<160 for c in value['username'])):  # every control character
            raise ChannelError('discord_token_rejected')
        return {'id':int(identifier),'username':value['username']}
    except ChannelError:
        raise
    except urllib.error.HTTPError as exc:
        raise ChannelError('discord_token_rejected' if exc.code in {400,401,403,404} else 'discord_unreachable') from None
    except (OSError,ValueError,KeyError,TypeError):
        raise ChannelError('discord_unreachable') from None


def location(name, kind='telegram'):
    return STATE / name / kind


def provision(name, ids, kind='telegram'):
    """Own account, no core/worker supplementary groups, no credential env."""
    import pwd
    from common import root_directory, private_replace, SYSTEMD
    username = account_name(ids, kind)
    comment = 'Bob isolated ' + ids['lane_id'] + ' ' + kind
    try:
        account = pwd.getpwnam(username)
        if account.pw_gecos != comment:
            raise ChannelError('channel_storage_failed')
    except KeyError:
        subprocess.run(['useradd', '--system', '--user-group', '--no-create-home', '--comment', comment,
                        '--home-dir', '/nonexistent', '--shell', '/usr/sbin/nologin', username],
                       check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        account = pwd.getpwnam(username)
    for path in (CONTROLS, CONTROLS / name, STATE, STATE / name, channel_call(location, name, kind=kind)):
        root_directory(path, mode=0o755 if CONTROLS == path or CONTROLS in path.parents else 0o711)
    from core.worker.auth_file import directory
    with directory(channel_call(location, name, kind=kind) / 'state', create=True) as fd:
        os.fchown(fd, account.pw_uid, account.pw_gid)
        os.fchmod(fd, 0o700)
    summary = channel_call(location, name, kind=kind) / 'paired-count.json'
    if not summary.exists():
        private_replace(summary, '{"paired_count":0}\n', account.pw_uid, account.pw_gid)
        os.chmod(summary, 0o644)
    folder = SYSTEMD / (unit(name, kind) + '.d')
    writable = str(channel_call(location, name, kind=kind) / 'state')
    writable += ' ' + str(summary)
    root_directory(folder)
    private_replace(folder / 'identity.conf', '[Service]\nUser=' + username + '\nGroup=' + username + '\n'
        'SupplementaryGroups=\nReadWritePaths=' + writable + '\n', 0, 0)
    return account


def save_control(name, value, kind='telegram'):
    from common import private_replace
    path = channel_call(control_path, name, kind=kind)
    private_replace(path, json.dumps(value) + '\n', 0, 0)
    os.chmod(path, 0o644)


def service(name, action, kind='telegram'):
    from common import systemctl
    try:
        systemctl('daemon-reload')
        if action == 'start':
            systemctl('enable', unit(name, kind))
            systemctl('restart', unit(name, kind))
        else:
            systemctl('disable', '--now', unit(name, kind))
    except (OSError, subprocess.CalledProcessError):
        raise ChannelError('channel_service_failed') from None


def state_call(name, request, kind='telegram'):
    import pwd
    from worker import load_identity
    account = pwd.getpwnam(account_name(load_identity(name), kind))
    script = "import sys,json; sys.path.insert(0,'/opt/bob/bobclaw-telegram'); from bobclaw_telegram.channel_state import state_command; print(json.dumps(state_command(sys.argv[1],json.load(sys.stdin))))"
    result = subprocess.run([PYTHON, '-I', '-B', '-c', script, str(channel_call(location, name, kind=kind) / 'state')],
        input=json.dumps(request), text=True, capture_output=True, timeout=12 if request['op']=='status' else 15,
        user=account.pw_uid, group=account.pw_gid, extra_groups=[], umask=0o077,
        cwd=channel_call(location, name, kind=kind), env={'PATH': '/usr/bin:/bin'})
    if result.returncode:
        if request['op'] == 'pair' and 'pair_limit' in result.stderr:
            raise ChannelError('pair_limit')
        raise ChannelError('channel_storage_failed')
    return json.loads(result.stdout)


def mint(name, root, ids, control, account, kind='telegram'):
    from common import DATA, SOURCE, read_env, private_replace
    from lane import broker_scope
    from settings import STATE as SETTINGS
    env = {'PATH': '/usr/local/bin:/usr/bin:/bin', 'HOME': '/nonexistent',
           'PYTHONPATH': str(SOURCE / 'bobclaw-core'), 'BOB_SERVICE_ROLE': 'gateway'}
    env.update(read_env(DATA / 'secrets' / 'bobclaw.env'))
    env.update(read_env(root / 'lane.env'))
    env.update(read_env(SETTINGS / ids['lane_id'] / 'credentials/current.env', safe=True))
    env['BOB_SETTINGS_ID'] = ids['lane_id']
    # Legacy operator envs may still contain pilot credentials. They are not
    # gateway mint inputs and must never enter the mint process environment.
    env = {k: v for k, v in env.items() if not k.startswith(('TELEGRAM_', 'DISCORD_', 'BOB_CHANNEL_'))}
    # The only child env with gateway factors is the existing trusted root mint
    # pattern. Neither Telegram token nor channel bearer is in any child env.
    script = "import sys,json; sys.path.insert(0,sys.argv[1]); from channel_auth import create_channel_token; r=json.load(sys.stdin); print(create_channel_token(**r))"
    result = subprocess.run([str(SOURCE / '.venv/bin/python'), '-I', '-B', '-c', script, str(SOURCE / 'bobclaw-gateway')],
        input=json.dumps(dict(user_id=name, scope=broker_scope(name), kind=kind,
            approvals=control['approvals'], generation=control['generation'])),
        text=True, capture_output=True, timeout=20, cwd=root, env=env)
    if result.returncode or not result.stdout.strip():
        raise ChannelError('channel_mint_failed')
    private_replace(channel_call(location, name, kind=kind) / 'bearer', result.stdout.strip() + '\n', account.pw_uid, account.pw_gid)


UNIT_PROPERTIES = ('ActiveState', 'SubState', 'ExecMainStatus', 'ExecMainCode',
                   'ExecMainStartTimestampMonotonic', 'InactiveEnterTimestampMonotonic')


def unit_status(name, kind='telegram'):
    # Closed output projection, no token reads or messenger request. Combined
    # systemd + state_call timeouts stay within the old 15-second state limit.
    try:
        result = subprocess.run(['systemctl', 'show', unit(name, kind),
            '--no-pager', '--property='+','.join(UNIT_PROPERTIES)],
            text=True, capture_output=True, timeout=3, check=True,
            env={'PATH':'/usr/bin:/bin', 'LC_ALL':'C'})
        values = {key:value for line in result.stdout.splitlines()
                for key, separator, value in [line.partition('=')]
                if separator and key in UNIT_PROPERTIES}
        if not values.get('ActiveState') or not values.get('SubState'):
            raise ChannelError('channel_service_failed')
        return values
    except (OSError, subprocess.SubprocessError):
        raise ChannelError('channel_service_failed') from None


def status(name, control=None, kind='telegram'):
    control = channel_call(read_control, name, kind=kind) if control is None else control
    enrolled = bool(control and control.get('enrolled'))
    state = channel_call(state_call, name, {'op': 'status', 'unit': channel_call(unit_status, name, kind=kind)}, kind=kind) if enrolled else {}
    accounts = state.get('paired_accounts', [])
    return dict(ok=True, lane=name, kind=kind, enrolled=enrolled, token_set=enrolled, link=state.get('link') if enrolled else None,
        bot=control.get('bot') if enrolled else None, paired_accounts=accounts, paired_count=len(accounts),
        approvals=control.get('approvals') if enrolled else None, privacy_notice=DISCORD_PRIVACY_NOTICE if kind=='discord' else PRIVACY_NOTICE)


def execute(args, *, guard=locked, probe=None, token_input=None):
    require_root()
    root, ids = lane_info(args.lane)
    kind = args.kind
    if kind not in {'telegram','discord'}:
        raise ChannelError('invalid_command')
    if args.command == 'status':
        return channel_call(status, args.lane, kind=kind)
    token = None
    if args.command == 'set-token':
        token = sys.stdin.read(4097) if token_input is None else token_input
        token = token.strip()
        pattern = r'[A-Za-z0-9_-]{16,}\.[A-Za-z0-9_-]{4,12}\.[A-Za-z0-9_-]{16,}' if kind=='discord' else r'[0-9]{5,20}:[A-Za-z0-9_-]{20,200}'
        if not re.fullmatch(pattern, token) or len(token)>4096:
            raise ChannelError('invalid_token', 'Supply one Discord bot token using the token field in Bob Settings.' if kind=='discord' else None)
        bot = (probe or (discord_identity if kind=='discord' else telegram_identity))(token)  # Network I/O stays outside the lock.
    with guard(args.lane):
        root, ids = lane_info(args.lane)  # It could be removed during the probe.
        control = channel_call(read_control, args.lane, kind=kind)
        enrolled = bool(control and control.get('enrolled'))
        if args.command == 'clear':
            channel_call(clear, args.lane, ids, kind=kind)
            return dict(ok=True, lane=args.lane, kind=kind, enrolled=False, cleared=enrolled)
        if args.command in {'pair', 'unpair', 'options'} and not enrolled:
            raise ChannelError('channel_not_enrolled')
        if args.command == 'pair':
            return dict(ok=True, lane=args.lane, kind=kind, **channel_call(state_call, args.lane, {'op': 'pair'}, kind=kind),
                        expires_in_seconds=600, max_attempts=5)
        if args.command == 'unpair':
            if not 0 < args.account_id <= 9223372036854775807:
                raise ChannelError('invalid_account')
            result = channel_call(state_call, args.lane, {'op': 'unpair', 'account_id': args.account_id}, kind=kind)
            # Cancel pending/active turns from the removed account immediately.
            channel_call(service, args.lane, 'start', kind=kind)
            return dict(ok=True, lane=args.lane, kind=kind, account_id=args.account_id, **result)
        account = channel_call(provision, args.lane, ids, kind=kind)
        generation = secrets.token_hex(24)
        updated = dict(version=1, enrolled=True, approvals=args.approvals, generation=generation,
            bot=bot if token is not None else control['bot'],
            gateway_port=int(__import__('common').read_env(root / 'lane.env')['BOBCLAW_GATEWAY_PORT']))
        if token is not None:
            from common import private_replace
            # Token goes directly from stdin to the owner-only file, never argv/env.
            private_replace(channel_call(location, args.lane, kind=kind) / 'bot-token', token + '\n', account.pw_uid, account.pw_gid)
        # Mint first, then commit generation. A failure leaves the old authority
        # live; retry set-token/options repairs the private bearer publication.
        channel_call(mint, args.lane, root, ids, updated, account, kind=kind)
        channel_call(save_control, args.lane, updated, kind=kind)
        channel_call(service, args.lane, 'start', kind=kind)
        return channel_call(status, args.lane, updated, kind=kind)


def clear(name, ids, kind='telegram'):
    control = channel_call(read_control, name, kind=kind)
    if control is None:
        return
    # Commit revocation BEFORE stopping. The gateway reads it on every decode
    # and watches open channel sockets. No other bearer is rotated or revoked.
    channel_call(save_control, name, {**control, 'enrolled': False, 'generation': secrets.token_hex(24), 'bot': None}, kind=kind)
    channel_call(service, name, 'stop', kind=kind)
    for leaf in ('bot-token', 'bearer'):
        (channel_call(location, name, kind=kind) / leaf).unlink(missing_ok=True)
    if kind != 'app':
        channel_call(state_call, name, {'op': 'reset'}, kind=kind)


def renew(name, kind='telegram'):
    control = channel_call(read_control, name, kind=kind)
    if not control or not control.get('enrolled'):
        return False
    import pwd
    root, ids = lane_info(name)
    account = pwd.getpwnam(account_name(ids, kind))
    if not renewal_due(name, root, ids, control, kind, account):
        return False
    channel_call(mint, name, root, ids, control, account, kind=kind)
    return True


def renewal_due(name, root, ids, control, kind, account):
    import jwt
    from common import read_env
    from settings import STATE as SETTINGS
    env = read_env(root / 'lane.env')
    path = channel_call(location, name, kind=kind) / 'bearer'
    try:
        if kind == 'app':
            info = path.stat()
            if info.st_uid != account.pw_uid or not info.st_mode & 0o400:
                return True
        claims = jwt.decode(path.read_text().strip(), env['JWT_SECRET'],
                            algorithms=['HS256'], options={'verify_exp': False})
    except (OSError, ValueError, jwt.InvalidTokenError):
        return kind == 'app'
    try:
        active = json.loads((SETTINGS / ids['lane_id'] / 'credentials/active.json').read_text())
        # The built-in door has no user-entered credential. Messenger links
        # still require the owner to re-enroll after service revocation.
        if claims.get('service_epoch', 0) != active.get('revocation_epoch', 0):
            return kind == 'app'
        matches = (claims.get('sub') == name and claims.get('token_type') == 'channel'
            and claims.get('channel_kind') == kind and claims.get('approvals') == control['approvals']
            and claims.get('channel_generation') == control['generation'])
        if not matches or not isinstance(claims.get('exp'), (float, int)):
            return kind == 'app'
        return claims['exp'] - time.time() < 7 * 86400
    except (OSError, ValueError, KeyError):
        return False


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise ChannelError('invalid_command')


def parse(argv=None):
    parser = Parser(add_help=False)
    commands = parser.add_subparsers(dest='command', required=True, parser_class=Parser)
    for name in ('status', 'set-token', 'pair', 'unpair', 'options', 'clear'):
        sub = commands.add_parser(name, add_help=False)
        sub.add_argument('lane')
        sub.add_argument('kind', choices=('telegram', 'discord'))
        if name in {'set-token', 'options'}:
            sub.add_argument('--approvals', required=True, choices=('notify', 'decide'))
        if name == 'unpair':
            sub.add_argument('--account-id', type=int, required=True)
    return parser.parse_args(argv)


def main(argv=None):
    try:
        require_root()
        result = execute(parse(argv))
    except ChannelError as exc:
        result = failure(exc.code, str(exc))
    except (OSError, ValueError, KeyError, subprocess.SubprocessError):
        result = failure('channel_storage_failed')
    print(json.dumps(result, ensure_ascii=False), flush=True)
    return 0 if result['ok'] else 1
