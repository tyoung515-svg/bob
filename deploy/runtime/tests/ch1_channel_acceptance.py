"""Installed-runtime owner acceptance: status, then one real Telegram message.

No enrolment, pairing or gateway chat is performed. The bot must already be
enrolled and the owner must already have paired a phone. Never use this in pytest.
"""
import asyncio
import json
import os
from pathlib import Path
import sys

sys.path[:0] = ['/usr/local/lib/bob_runtime', '/opt/bob/bobclaw-core']


def main(argv=None):
    from channel import require_root, parse, execute, location
    require_root()
    args = parse(['status', *(argv if argv is not None else sys.argv[1:])])
    value = execute(args)
    print(json.dumps(value), flush=True)
    if not value['enrolled'] or not value['paired_accounts']:
        print('FAIL: enrol Telegram and pair an account first.', file=sys.stderr)
        return 1
    # Drop permanently to the service account BEFORE opening its token file or
    # invoking Telegram; no token appears in argv, environment, output or logs.
    import pwd
    from worker import load_identity
    account = pwd.getpwnam('bob-t-' + load_identity(args.lane)['lane_id'])
    os.setgroups([])
    os.setgid(account.pw_gid)
    os.setuid(account.pw_uid)
    async def send():
        from telegram import Bot
        async with Bot((location(args.lane) / 'bot-token').read_text().strip()) as bot:
            await bot.send_message(chat_id=value['paired_accounts'][0],
                text='Bob phone acceptance: the runtime can reach this paired account.')
    try:
        asyncio.run(send())
    except Exception:
        print('FAIL: Telegram delivery failed; private transport details withheld.', file=sys.stderr)
        return 1
    print('PASS: Telegram accepted one message to the first paired account.', flush=True)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
