"""Nonsecret contact evidence; no messenger calls and no credential inputs."""
import asyncio
import json
import logging
import os
from pathlib import Path
import time

STATES = {'online', 'connecting', 'token_rejected', 'stopped'}
FRESH_SECONDS = 90
HEARTBEAT_SECONDS = 30


def read_contact(directory):
    try:
        with (Path(directory) / 'contact.json').open() as stream:
            value = json.loads(stream.read(1025))
        if (set(value) != {'state', 'since', 'updated', 'monotonic'}
                or value['state'] not in STATES
                or any(type(value[k]) is not int or value[k] < 0 for k in ('since', 'updated', 'monotonic'))):
            return None
        return value
    except (OSError, ValueError, TypeError):
        return None


class Contact:
    def __init__(self, directory, *, clock=time.time, monotonic=time.monotonic):
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True)
        self.clock, self.monotonic = clock, monotonic
        self.state = None
        self.ever_online = False
        self.startup_failed = False
        self.since = 0
        self.last_write = None  # None: nothing written yet, or the last write failed
        self.set('connecting')  # Never inherit another process's online claim.

    def set(self, state):
        if state not in STATES:
            raise ValueError('invalid contact state')
        # A rejected credential cannot be revived by a late READY/poll response.
        if self.state == 'token_rejected':
            return
        if state == 'online':
            self.ever_online = True
        changed = self.state != state
        now, monotonic = int(self.clock()), self.monotonic()
        if changed:
            self.state, self.since = state, now
        if changed or self.last_write is None or monotonic - self.last_write >= HEARTBEAT_SECONDS:
            value = dict(state=state, since=self.since, updated=now, monotonic=int(monotonic * 1000000))
            temporary = self.directory / 'contact.tmp'
            try:
                temporary.write_text(json.dumps(value) + '\n')
                os.replace(temporary, self.directory / 'contact.json')
            except OSError:
                # This record only reports on the link. A full disk must not take
                # the link down from inside a poll or a gateway event; the record
                # goes stale, the helper says connecting, and the next call retries.
                self.last_write = None
                return
            self.last_write = monotonic

    @property
    def rejected(self):
        return self.state == 'token_rejected'


async def maintenance(state, contact=None):
    """At start and daily, yield between bounded pruning transactions."""
    while True:
        try:
            while state.prune_batch():
                await asyncio.sleep(0)
        except Exception:
            # Housekeeping. The heartbeat below must outlive its failure, or a
            # working Discord link would be reported as connecting from then on.
            logging.getLogger(__name__).warning('Old phone link rows could not be pruned; trying again in a day.')
        for _ in range(86400 // HEARTBEAT_SECONDS):
            await asyncio.sleep(HEARTBEAT_SECONDS)
            if contact is not None:
                contact.set(contact.state)


def resolve_link(contact, unit, previous=None, *, now=None, monotonic=None):
    now = int(time.time() if now is None else now)
    monotonic = int((time.monotonic() if monotonic is None else monotonic) * 1000000)
    active, sub = unit.get('ActiveState'), unit.get('SubState')
    live = active in {'active', 'reloading'} and sub in {'running', 'reload'}
    restarting = active == 'activating' or sub in {'auto-restart', 'auto-restart-queued'}
    try:
        started = int(unit.get('ExecMainStartTimestampMonotonic', '0'))
    except (ValueError, TypeError):
        started = 0
    fresh = bool(contact and started > 0 and started <= contact['monotonic'] <= monotonic
        and 0 <= monotonic - contact['monotonic'] <= FRESH_SECONDS * 1000000
        and 0 <= now - contact['updated'] <= FRESH_SECONDS)
    if live or restarting:
        state = 'online' if live and fresh and contact['state'] == 'online' else 'connecting'
    elif unit.get('ExecMainStatus') == '78' and unit.get('ExecMainCode') == '1':
        state = 'token_rejected'
    else:
        state = 'stopped'
    # The combined state is observed here. Preserve its first observation until
    # it changes, even if the service's contact heartbeat advances.
    if previous and previous.get('state') == state and type(previous.get('since')) is int:
        # A loss and recovery may both happen between helper reads. The
        # service's new online transition is still real evidence of that gap.
        since = max(previous['since'], min(now, contact['since'])) if state == 'online' else previous['since']
        return {'state': state, 'since': since}
    since = now
    if state == 'online' or (state == 'connecting' and fresh and contact['state'] == 'connecting'):
        since = min(now, contact['since'])
        if state == 'online' and previous and contact['since'] <= previous.get('since', 0):
            # A stale poll can recover without a service-side state change.
            since = min(now, contact['updated'])
    elif state == 'connecting' and live and contact and contact['state'] == 'online' and started <= contact['monotonic'] <= monotonic:
        since = min(now, contact['updated'] + FRESH_SECONDS)
    elif state in {'stopped', 'token_rejected'}:
        if state == 'token_rejected' and contact and contact['state'] == 'token_rejected':
            since = min(now, contact['since'])
        else:
            try:
                inactive = int(unit.get('InactiveEnterTimestampMonotonic', '0'))
                if 0 < inactive <= monotonic:
                    since = max(0, now - (monotonic-inactive)//1000000)
            except (ValueError, TypeError):
                pass
    return {'state': state, 'since': since}
