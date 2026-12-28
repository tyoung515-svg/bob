"""Nonsecret, root-published channel authority and install inspection."""
import json
import os
from pathlib import Path
import re
import stat

CONTROLS = Path('/etc/bob/channels')
STATE = Path('/var/lib/bob-channels')
PRIVACY_NOTICE = "Telegram bot chats are not end-to-end encrypted, and chat text and announcement summaries pass through Telegram's servers."
DISCORD_PRIVACY_NOTICE = "Discord bot chats are not end-to-end encrypted, and chat text and announcement summaries pass through Discord's servers."


def control_path(lane, kind='telegram'):
    if not isinstance(lane, str) or not re.fullmatch('[a-z][a-z0-9-]{0,31}', lane) or kind not in {'telegram', 'discord', 'app'}:
        raise ValueError('invalid channel identity')
    return CONTROLS / lane / (kind + '.json')


def read_control(lane, kind='telegram'):
    path = control_path(lane, kind)
    try:
        if any(p.is_symlink() for p in (path, *path.parents)):
            raise ValueError('unsafe channel control')
        with path.open(encoding='utf-8') as stream:
            info = os.fstat(stream.fileno())
            if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > 8192
                    or (os.name == 'posix' and (info.st_uid != 0 or info.st_mode & 0o022))):
                raise ValueError('unsafe channel control')
            return json.load(stream)
    except FileNotFoundError:
        return None


def channel_current(claims):
    try:
        kind = claims['channel_kind']
        if kind not in {'telegram', 'discord', 'app'} or claims['approvals'] not in {'decide', 'notify'}:
            return False
        lane = claims['sub']
        if lane != os.environ.get('BOB_DEFAULT_OWNER'):
            return False
        control = read_control(lane, kind)
        return bool(control and control['enrolled'] and control['generation'] == claims['channel_generation']
                    and control['approvals'] == claims['approvals'])
    except (OSError, ValueError, KeyError, TypeError):
        return False


def installation_channels(lane=None):
    lane = lane or os.environ.get('BOB_DEFAULT_OWNER', '')
    # Each channel publishes only its count for installation inspection.
    result = {}
    for kind in ('telegram', 'discord', 'app'):
        try:
            control = read_control(lane, kind)
            count = 0
            if control and control.get('enrolled'):
                try:
                    count = json.loads((STATE / lane / kind / 'paired-count.json').read_text())['paired_count']
                    if type(count) is not int or count < 0 or (kind != 'app' and count > 5):
                        count = 0
                except (OSError, ValueError, KeyError, TypeError):
                    pass
            result[kind] = {'enrolled': bool(control and control.get('enrolled')),
                'paired_count': count, 'approvals': control.get('approvals') if control else None}
        except (OSError, ValueError, KeyError, TypeError):
            result[kind] = {'enrolled': False, 'paired_count': 0, 'approvals': None}
    return result


def pc_pairing(claims, account):
    """Current pairing instance for a decide link. The account is stated by the paired service."""
    if (claims.get('approvals') != 'decide' or not isinstance(account, str)
            or not re.fullmatch('[0-9]{1,19}', account) or not channel_current(claims)):
        return None
    import hashlib
    if claims['channel_kind'] == 'app':
        # Device IDs are never reused. The live role is checked again in
        # pc_modes.followed at every grant, poll and claim.
        return hashlib.sha256(('app:' + account).encode()).hexdigest()[:32]
    path = STATE / claims['sub'] / claims['channel_kind'] / 'paired-count.json'
    try:
        with path.open(encoding='utf-8') as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > 8192 or (os.name == 'posix' and info.st_mode & 0o022):
                return None
            generation = json.load(stream)['pc_pairings'][hashlib.sha256(account.encode()).hexdigest()]
        return generation if isinstance(generation, str) and re.fullmatch('[a-f0-9]{32}', generation) else None
    except (OSError, ValueError, KeyError, TypeError):
        return None
