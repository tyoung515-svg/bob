"""Service-owned durable pairing, preferences and announcement receipts.

Root executes administrative state operations under this service's UID. It never
opens service-writable SQLite files as root. No username is accepted or stored.
"""
import hashlib
import hmac
import json
import os
from pathlib import Path
import secrets
import sqlite3
import time

PAIR_CODE_LENGTH = 8
FOLLOW_SECONDS = 14 * 86400
PAIR_ALPHABET = 'ABCDEFGHJKLMNPQRSTUVWXYZ23456789'
PAIR_SECONDS = 600
PAIR_ATTEMPTS = 5
MAX_ACCOUNTS = 5
UNPAIRED_REPLY_SECONDS = 3600
OWNER_TURNS_PER_MINUTE = None
OWNER_TURNS_PER_DAY = None
UNPAIRED_REPLY = 'This account is not paired; ask the owner to create a pairing code in Bob Settings.'
TEXT_ONLY_REPLY = 'I can read plain text only for now.'


class ChannelState:
    def __init__(self, directory, *, clock=time.time):
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True)
        self.clock = clock
        self.db = sqlite3.connect(self.directory / 'channel.sqlite3', timeout=10, isolation_level=None)
        self.db.executescript('''
            CREATE TABLE IF NOT EXISTS paired (id INTEGER PRIMARY KEY, face TEXT NOT NULL DEFAULT 'assistant', since REAL NOT NULL DEFAULT 0);
            CREATE TABLE IF NOT EXISTS pairing (singleton INTEGER PRIMARY KEY CHECK(singleton=1), digest TEXT, expires REAL, attempts INTEGER);
            CREATE TABLE IF NOT EXISTS refused (id INTEGER PRIMARY KEY, sent REAL);
            CREATE TABLE IF NOT EXISTS announced (recipient INTEGER, item TEXT, PRIMARY KEY(recipient,item));
            CREATE TABLE IF NOT EXISTS subscriptions (recipient INTEGER, conversation TEXT, since REAL,
                cursor INTEGER NOT NULL DEFAULT 0, seen REAL NOT NULL DEFAULT 0, PRIMARY KEY(recipient,conversation));
            CREATE TABLE IF NOT EXISTS deliveries (recipient INTEGER, item TEXT, sent INTEGER NOT NULL DEFAULT 0,
                attempts INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(recipient,item));
            CREATE TABLE IF NOT EXISTS cards (recipient INTEGER, id TEXT, payload TEXT NOT NULL,
                PRIMARY KEY(recipient,id));
            CREATE TABLE IF NOT EXISTS callbacks (token TEXT PRIMARY KEY, recipient INTEGER, payload TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS card_messages (recipient INTEGER,id TEXT,message_id INTEGER,PRIMARY KEY(recipient,id));

        ''')
        # Add columns in place: an old database remains usable and gets a full
        # retention interval before any age-based pruning.
        for table in ('cards', 'callbacks', 'card_messages'):
            columns = {r[1] for r in self.db.execute('PRAGMA table_info('+table+')')}
            if 'stored' not in columns:
                try:
                    self.db.execute('ALTER TABLE '+table+' ADD COLUMN stored REAL NOT NULL DEFAULT '+str(float(self.clock())))
                except sqlite3.OperationalError:
                    if 'stored' not in {r[1] for r in self.db.execute('PRAGMA table_info('+table+')')}:
                        raise
        self.db.execute('CREATE TABLE IF NOT EXISTS link_snapshot (singleton INTEGER PRIMARY KEY CHECK(singleton=1), state TEXT, since INTEGER)')
        if 'pc_generation' not in {r[1] for r in self.db.execute('PRAGMA table_info(paired)')}:
            try:
                self.db.execute("ALTER TABLE paired ADD COLUMN pc_generation TEXT NOT NULL DEFAULT ''")
            except sqlite3.OperationalError:
                if 'pc_generation' not in {r[1] for r in self.db.execute('PRAGMA table_info(paired)')}:
                    raise
        self.db.execute("UPDATE paired SET pc_generation=lower(hex(randomblob(16))) WHERE pc_generation=''")
        self.publish_count()

    def close(self):
        self.db.close()

    def accounts(self):
        return [r[0] for r in self.db.execute('SELECT id FROM paired ORDER BY id')]

    def publish_count(self):
        # A nonsecret projection for existing installation inspection. Its parent
        # is root-owned; the service owns only this precreated file.
        path = self.directory.parent / 'paired-count.json'
        if path.exists():
            self.db.execute('BEGIN IMMEDIATE')
            try:
                pairs = {hashlib.sha256(str(account).encode()).hexdigest(): generation
                         for account, generation in self.db.execute('SELECT id,pc_generation FROM paired')}
                path.write_text(json.dumps({'paired_count': len(pairs), 'pc_pairings': pairs}) + '\n')
            finally:
                self.db.execute('COMMIT')

    def pair(self):
        self.db.execute('BEGIN IMMEDIATE')
        try:
            if len(self.accounts()) >= MAX_ACCOUNTS:
                raise ValueError('pair_limit')
            code = ''.join(secrets.choice(PAIR_ALPHABET) for _ in range(PAIR_CODE_LENGTH))
            expires = self.clock() + PAIR_SECONDS
            self.db.execute('INSERT OR REPLACE INTO pairing VALUES (1,?,?,0)',
                (hashlib.sha256(code.encode()).hexdigest(), expires))
            self.db.execute('COMMIT')
            return code, expires
        except BaseException:
            self.db.execute('ROLLBACK')
            raise

    def redeem(self, user_id, code):
        if type(user_id) is not int or user_id <= 0 or not isinstance(code, str):
            return False
        code = code.strip().upper()
        # Ordinary text from an unpaired account cannot be the code and does not use up a try.
        if len(code) != PAIR_CODE_LENGTH or any(c not in PAIR_ALPHABET for c in code):
            return False
        self.db.execute('BEGIN IMMEDIATE')
        try:
            row = self.db.execute('SELECT digest,expires,attempts FROM pairing WHERE singleton=1').fetchone()
            if row is None:
                return False
            digest, expires, attempts = row
            if self.clock() >= expires or attempts >= PAIR_ATTEMPTS or len(self.accounts()) >= MAX_ACCOUNTS:
                self.db.execute('DELETE FROM pairing')
                return False
            valid = hmac.compare_digest(digest, hashlib.sha256(code.encode()).hexdigest())
            if not valid:
                self.db.execute('UPDATE pairing SET attempts=attempts+1')
                if attempts + 1 >= PAIR_ATTEMPTS:
                    self.db.execute('DELETE FROM pairing')
                return False
            self.db.execute('INSERT OR IGNORE INTO paired(id,since,pc_generation) VALUES (?,?,?)',
                            (user_id, self.clock(), secrets.token_hex(16)))
            self.db.execute('DELETE FROM pairing')
            return True
        finally:
            self.db.execute('COMMIT')
            self.publish_count()

    def unpair(self, user_id):
        removed = self.db.execute('DELETE FROM paired WHERE id=?', (user_id,)).rowcount > 0
        for table in ('subscriptions','deliveries','cards','callbacks','card_messages'):
            self.db.execute('DELETE FROM '+table+' WHERE recipient=?',(user_id,))
        self.publish_count()
        return removed

    def since(self, user_id):
        """When this account was paired. Announcements cover what changed after that."""
        row = self.db.execute('SELECT since FROM paired WHERE id=?', (user_id,)).fetchone()
        return row[0] if row else float('inf')

    def is_allowed(self, user_id):
        return type(user_id) is int and bool(self.db.execute('SELECT 1 FROM paired WHERE id=?', (user_id,)).fetchone())

    def may_refuse(self, user_id):
        now = self.clock()
        self.db.execute('BEGIN IMMEDIATE')
        try:
            row = self.db.execute('SELECT sent FROM refused WHERE id=?', (user_id,)).fetchone()
            if row and now - row[0] < UNPAIRED_REPLY_SECONDS:
                return False
            self.db.execute('INSERT OR REPLACE INTO refused VALUES (?,?)', (user_id, now))
            return True
        finally:
            self.db.execute('COMMIT')

    def face(self, user_id, value=None):
        if value is not None:
            self.db.execute('UPDATE paired SET face=? WHERE id=?', (value, user_id))
        row = self.db.execute('SELECT face FROM paired WHERE id=?', (user_id,)).fetchone()
        return row[0] if row else 'assistant'

    def subscribe(self, recipient, conversation):
        now = self.clock()
        self.db.execute('INSERT INTO subscriptions(recipient,conversation,since,seen) VALUES (?,?,?,?) '
            'ON CONFLICT(recipient,conversation) DO UPDATE SET '
            'since=CASE WHEN subscriptions.seen<? THEN excluded.since ELSE subscriptions.since END, '
            'cursor=CASE WHEN subscriptions.seen<? THEN 0 ELSE subscriptions.cursor END, seen=excluded.seen',
            (recipient,conversation,now,now,now-FOLLOW_SECONDS,now-FOLLOW_SECONDS))

    def subscriptions(self):
        # A conversation is followed while it is in use. One with nothing new for 14 days is
        # dropped, so the service does not ask about every conversation it ever had, forever.
        # Using it again follows it again; what needs the owner still arrives by the waiting feed.
        return list(self.db.execute('SELECT recipient,conversation,since,cursor FROM subscriptions WHERE recipient IN (SELECT id FROM paired) AND seen>=? ORDER BY recipient,conversation', (self.clock()-FOLLOW_SECONDS,)))

    def advance(self, recipient, conversation, cursor):
        self.db.execute('UPDATE subscriptions SET seen=CASE WHEN ?>cursor THEN ? ELSE seen END,cursor=MAX(cursor,?) '
            'WHERE recipient=? AND conversation=?', (int(cursor),self.clock(),int(cursor),recipient,conversation))

    def delivery(self, recipient, key):
        row = self.db.execute('SELECT sent,attempts FROM deliveries WHERE recipient=? AND item=?',(recipient,key)).fetchone()
        return row or (0,0)

    def attempting(self, recipient, key):
        self.db.execute('INSERT INTO deliveries VALUES (?,?,0,1) ON CONFLICT(recipient,item) DO UPDATE SET attempts=attempts+1', (recipient,key))

    def delivered(self, recipient, key):
        self.db.execute('INSERT INTO deliveries VALUES (?,?,1,1) ON CONFLICT(recipient,item) DO UPDATE SET sent=1', (recipient,key))

    def reply_failed(self, recipient, conversation, identifiers):
        keys = ['source:reply:' + identifier for identifier in identifiers if identifier]
        if keys:
            # Claim the journal replies and queue their notice atomically. A
            # partially delivered answer must never be replayed as a new send.
            self.db.execute('BEGIN IMMEDIATE')
            try:
                for key in keys:
                    self.delivered(recipient, key)
                self.attempting(recipient, 'reply-failed:' + conversation + ':' + keys[0])
                self.db.execute('COMMIT')
            except BaseException:
                self.db.execute('ROLLBACK')
                raise

    def reply_failures(self, account=None):
        return [(recipient, key, key.split(':', 2)[1]) for recipient, key in self.db.execute(
            "SELECT recipient,item FROM deliveries WHERE sent=0 AND item LIKE 'reply-failed:%' "
            "AND recipient IN (SELECT id FROM paired) AND (? IS NULL OR recipient=?) ORDER BY rowid",
            (account, account))]

    def card(self, recipient, item):
        self.db.execute('INSERT OR REPLACE INTO cards(recipient,id,payload,stored) VALUES (?,?,?,?)',(recipient,str(item['id']),json.dumps(item),self.clock()))

    def cards(self, recipient):
        return [json.loads(r[0]) for r in self.db.execute('SELECT payload FROM cards WHERE recipient=? ORDER BY rowid',(recipient,))]

    def forget_card(self, recipient, identifier):
        self.db.execute('DELETE FROM cards WHERE recipient=? AND id=?',(recipient,identifier))

    def card_message(self, recipient, identifier, message_id=None):
        if message_id is not None:
            self.db.execute('INSERT OR REPLACE INTO card_messages(recipient,id,message_id,stored) VALUES (?,?,?,?)',(recipient,identifier,message_id,self.clock()))
        row=self.db.execute('SELECT message_id FROM card_messages WHERE recipient=? AND id=?',(recipient,identifier)).fetchone()
        return row[0] if row else None

    def forget_message(self, recipient, identifier):
        self.db.execute('DELETE FROM card_messages WHERE recipient=? AND id=?', (recipient, identifier))

    def callback(self, recipient, payload):
        token = secrets.token_hex(12)
        self.db.execute('INSERT INTO callbacks(token,recipient,payload,stored) VALUES (?,?,?,?)',(token,recipient,json.dumps(payload),self.clock()))
        return 'act:'+token

    def callback_payload(self, recipient, token):
        row = self.db.execute('SELECT payload FROM callbacks WHERE recipient=? AND token=?',(recipient,token)).fetchone()
        return json.loads(row[0]) if row else None

    def claim_announcement(self, recipient, item):
        # Commit before send: at-most-once across a crash, including the interval
        # between Telegram accepting a message and a local receipt write.
        return self.db.execute('INSERT OR IGNORE INTO announced VALUES (?,?)', (recipient, item)).rowcount > 0


    def prune_batch(self, limit=200):
        """One bounded transaction. Receipts of paired accounts have no safe TTL.

        The waiting feed can return old items indefinitely, so keep their dedup
        keys. Unknown and pending cards also have no safe expiry by age alone.
        """
        from datetime import datetime
        now = self.clock()
        cutoff = now - 30 * 86400
        removed = 0
        more = False
        cursors = getattr(self, '_prune_orphans', {})
        self._prune_orphans = cursors
        self.db.execute('BEGIN IMMEDIATE')
        try:
            accounts = set(self.accounts())
            for table in ('announced', 'deliveries', 'cards', 'callbacks', 'card_messages', 'subscriptions', 'refused'):
                column = 'sent' if table == 'refused' else 'recipient'
                batch = list(self.db.execute('SELECT rowid,'+column+(',seen' if table == 'subscriptions' else '')+' FROM '+table+' WHERE rowid>? ORDER BY rowid LIMIT ?',
                    (cursors.get(table,0),limit)))
                more = more or len(batch) == limit
                for row in batch:
                    rowid, value = row[:2]
                    cursors[table] = rowid
                    inactive = table == 'subscriptions' and row[2] < now-FOLLOW_SECONDS
                    if inactive or (table == 'refused' and value < now-UNPAIRED_REPLY_SECONDS) or (table != 'refused' and value not in accounts):
                        removed += self.db.execute('DELETE FROM '+table+' WHERE rowid=?', (rowid,)).rowcount
            self.db.execute('DELETE FROM pairing WHERE expires<=?', (now,))
            # Keyset progress is kept in memory, never scans an unbounded batch.
            cursor = getattr(self, '_prune_cursor', 0)
            rows = list(self.db.execute('SELECT rowid,recipient,id,payload,stored FROM cards WHERE rowid>? ORDER BY rowid LIMIT ?',
                (cursor, limit)))
            for rowid, recipient, identifier, payload, stored in rows:
                self._prune_cursor = rowid
                if stored >= cutoff:
                    continue
                try:
                    item = json.loads(payload)
                    data = item.get('data', {})
                    expiry = data.get('expires_at')
                    if isinstance(expiry, str):
                        expiry = datetime.fromisoformat(expiry.replace('Z', '+00:00')).timestamp()
                    expired = isinstance(expiry, (int, float)) and expiry <= now
                    status = data.get('status', data.get('state', ''))
                    terminal = status in {'approved','allowed','denied','rejected','answered','resolved',
                        'closed','dismissed','expired','completed','cancelled','canceled','failed','started'}
                    # A Builder decision may still be executing or awaiting its receipt.
                    if item.get('kind') == 'builder' and status in {'allowed','approved'}:
                        terminal = data.get('execution_state') in {'completed','failed','cancelled','canceled'}
                        expired = False
                    # Undelivered multipart announcements may still need this card.
                    key = 'source:'+item['kind']+':'+str(item['id'])
                    if item['kind'] == 'run':
                        key += ':'+str(data.get('status',item.get('status','unknown')))
                    if not (expired or terminal) or not self.delivery(recipient, key)[0]:
                        continue
                except (ValueError, TypeError, KeyError, AttributeError, OverflowError):
                    continue
                removed += self.db.execute('DELETE FROM cards WHERE rowid=?', (rowid,)).rowcount
                # This is the only time a message reference is proven terminal.
                # Orphans left by a phone decision can still need a later Builder
                # execution receipt, so do not remove them by age alone.
                removed += self.db.execute('DELETE FROM card_messages WHERE recipient=? AND id=?', (recipient,identifier)).rowcount
            # Callbacks contain their own item snapshot, but are dispensable only
            # after their corresponding card is gone; never age out a live button.
            rows2 = list(self.db.execute('SELECT rowid,recipient,payload,stored FROM callbacks WHERE rowid>? ORDER BY rowid LIMIT ?',
                (getattr(self, '_callback_cursor', 0),limit)))
            for rowid, recipient, payload, stored in rows2:
                self._callback_cursor = rowid
                if stored >= cutoff:
                    continue
                try:
                    identifier = str(json.loads(payload)['item']['id'])
                except (ValueError, TypeError, KeyError):
                    continue
                if not self.db.execute('SELECT 1 FROM cards WHERE recipient=? AND id=?', (recipient,identifier)).fetchone():
                    removed += self.db.execute('DELETE FROM callbacks WHERE rowid=?', (rowid,)).rowcount
            more = more or len(rows) == limit or len(rows2) == limit
            if not more:
                self._prune_cursor = self._callback_cursor = 0
                self._prune_orphans = {}
            self.db.execute('COMMIT')
            return more
        except BaseException:
            self.db.execute('ROLLBACK')
            raise


def state_command(directory, request):
    state = ChannelState(directory)
    try:
        op = request['op']
        if op == 'status':
            result = {'paired_accounts': state.accounts()}
            if 'unit' in request:
                from .link_health import read_contact, resolve_link
                row = state.db.execute('SELECT state,since FROM link_snapshot WHERE singleton=1').fetchone()
                previous = dict(zip(('state','since'),row)) if row else None
                link = resolve_link(read_contact(directory), request['unit'], previous)
                if link != previous:
                    state.db.execute('INSERT OR REPLACE INTO link_snapshot VALUES (1,?,?)', (link['state'],link['since']))
                result['link'] = link
            return result
        if op == 'pair':
            code, expires = state.pair()
            return {'pair_code': code, 'expires_at': int(expires)}
        if op == 'unpair':
            return {'removed': state.unpair(request['account_id'])}
        if op == 'reset':
            state.db.executescript('DELETE FROM paired; DELETE FROM pairing; DELETE FROM refused; DELETE FROM announced; DELETE FROM subscriptions; DELETE FROM deliveries; DELETE FROM cards; DELETE FROM callbacks; DELETE FROM card_messages; DELETE FROM link_snapshot;')
            state.publish_count()
            return {}
        raise ValueError('invalid_command')
    finally:
        state.close()
