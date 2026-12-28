import { useCallback, useEffect, useRef, useState } from 'react';
import { Protected } from './look/Protected';
import type { PhoneDevice, PhoneEntry, PhoneRole, PortalClient } from './portal-client';
import { toPortalError } from './portal-protocol';
import { phoneQr } from './phone-qr';

export const olderBob = 'This Bob is not ready for the phone app yet.';
export const ownerOnly = 'Only the person who is signed in can add phones.';
export const offline = 'Could not reach Bob. Check your connection and try again.';

// Never pass invitation errors through the recent-problems history.
function problem(code: string, invite = false) {
  if (invite && code === 'gateway_http_503')
    return "Bob's phone link is not running. Ask the person who looks after Bob's server.";
  if (['gateway_http_401', 'gateway_http_403', 'owner_required', 'owner_portal_required'].includes(code)) return ownerOnly;
  if (code === 'gateway_http_404' || code === 'unknown_operation') return olderBob;
  if (code === 'gateway_http_400') return 'Check the phone name and try again.';
  return offline;
}

function lastSeen(when: string | null) {
  const seen = new Date(when ?? '');
  if (!Number.isFinite(seen.getTime())) return 'Not seen yet';
  const now = new Date(Date.now());
  // The gateway touches this on authenticated traffic, not on enrollment.
  if (now.getTime() - seen.getTime() < 120000) return 'Connected';
  if (now.toDateString() === seen.toDateString())
    return 'Last seen today ' + seen.toTimeString().slice(0, 5);
  return 'Last seen ' + seen.toLocaleDateString('en-GB', { day: 'numeric', month: 'short' });
}

const permissions = { approve: 'Can chat and approve', chat: 'Can only chat' };

function Invitation({ client, close, onActive }: {
  client: PortalClient; close: () => void; onActive: (active: boolean) => void;
}) {
  const [role, setRole] = useState<PhoneRole>('approve');
  const [pending, setPending] = useState(false);
  const [error, setError] = useState('');
  const [copied, setCopied] = useState(false);
  const [qr, setQr] = useState<ReturnType<typeof phoneQr> | null>(null);
  const [expires, setExpires] = useState(0);
  const [now, setNow] = useState(Date.now);
  const link = useRef('');
  const live = useRef(false);

  useEffect(() => {
    live.current = true;
    return () => { live.current = false; link.current = ''; onActive(false); };
  }, [onActive]);

  useEffect(() => {
    if (!qr) return;
    function tick() {
      setNow(Date.now());
      if (Date.now() >= expires) {
        link.current = '';
        setQr(null);
        setError('');
        onActive(false);
      }
    }
    const timer = window.setInterval(tick, 1000);
    document.addEventListener('visibilitychange', tick);
    return () => {
      window.clearInterval(timer);
      document.removeEventListener('visibilitychange', tick);
    };
  }, [expires, qr, onActive]);

  async function make() {
    setPending(true);
    setError('');
    setCopied(false);
    try {
      const invite = await client.phonesInvite({ role });
      if (!live.current) return;
      const until = Date.parse(invite.expires_at);
      if (!Number.isFinite(until)) { setError(offline); return; }
      setNow(Date.now());
      setExpires(until);
      if (until <= Date.now()) return;
      try { setQr(phoneQr(invite.link)); }
      catch { setError('This link is too long to show as a code.'); return; }
      link.current = invite.link;
      onActive(true);
    } catch (reason) {
      setError(problem(toPortalError(reason).code, true));
    } finally {
      setPending(false);
    }
  }

  async function copy() {
    if (!link.current || Date.now() >= expires) return;
    try {
      await navigator.clipboard.writeText(link.current);
      setCopied(true);
      setError('');
    } catch { setError('Could not copy the link. Scan the code instead.'); }
  }

  const minutes = Math.ceil((expires - now) / 60000);
  const expired = expires > 0 && minutes <= 0;
  return <div className="phone-invite">
    {qr ? <>
      <svg role="img" aria-label="Code to add a phone" width="300" height="300"
        viewBox={`0 0 ${qr.size} ${qr.size}`} shapeRendering="crispEdges"
        style={{ background: 'var(--paper)', fill: 'var(--print)' }}>
        <path d={qr.path} />
      </svg>
      <div>
        <p>Open the Bob app on the phone and scan this code.</p>
        <p className="subtle">Works for {minutes} {minutes === 1 ? 'minute' : 'minutes'}, once. Closing this page does not end it.</p>
        <div className="phone-actions">
          <button onClick={copy}>{copied ? 'Copied' : 'Copy link'}</button>
          <button onClick={close}>Close</button>
        </div>
      </div>
    </> : <div>
      {expired ? <p>This code has expired.</p> :
        <fieldset disabled={pending}>
          <legend>What can this phone do?</legend>
          <label><input type="radio" name="phone-role" checked={role === 'approve'} onChange={() => setRole('approve')} />Chat and approve</label>
          <label><input type="radio" name="phone-role" checked={role === 'chat'} onChange={() => setRole('chat')} />Chat only</label>
        </fieldset>}
      <div className="phone-actions">
        <button className="primary" disabled={pending} onClick={make}>{pending ? 'Making a code…' : expired ? 'Make a new code' : 'Show code'}</button>
        <button onClick={close}>Cancel</button>
      </div>
    </div>}
    {error && <p role="alert" className="caveat">{error}</p>}
  </div>;
}

type Action = 'allow' | 'refuse' | 'remove' | { name: string } | { role: PhoneRole };
type Change = (phone: PhoneEntry, action: Action) => Promise<boolean>;

function Device({ phone, busy, change, justAllowed }: {
  phone: PhoneEntry; busy: boolean; change: Change; justAllowed?: boolean;
}) {
  const [edit, setEdit] = useState<'rename' | 'remove' | null>(null);
  const [name, setName] = useState('');
  // Allow can finish before the phone makes its first authenticated call.
  const seen = justAllowed && !phone.last_seen_at ? 'Connected' : lastSeen(phone.last_seen_at);
  const who = <bdi>{phone.name}</bdi>;
  if (phone.state === 'waiting') return <Protected label={`Review ${phone.name}`}>
    <section className="phone-request" aria-label="Phone waiting">
      <h3>Allow {who}?</h3>
      <p>The phone should show <strong className="phone-digits">{phone.digits}</strong>.</p>
      <p>{permissions[phone.role]}</p>
      <div className="phone-actions">
        <button disabled={busy} className="primary" onClick={() => change(phone, 'allow')}>Allow</button>
        <button disabled={busy} onClick={() => change(phone, 'refuse')}>Refuse</button>
      </div>
    </section>
  </Protected>;

  return <div className="phone-device">
    <div>
      <strong>{who}</strong>
      <p className={seen === 'Connected' ? 'phone-online' : 'subtle'}>{seen}</p>
    </div>
    <Protected label={`Manage ${phone.name}`} context={<h3>{who}</h3>}>
      {edit === 'rename' ? <form className="phone-actions" onSubmit={async event => {
        event.preventDefault();
        if (name.trim() && await change(phone, { name: name.trim() })) setEdit(null);
      }}>
        <input aria-label="Phone name" value={name} onChange={e => setName(e.target.value)} disabled={busy} />
        <button className="primary" disabled={busy || !name.trim()}>Save</button>
        <button type="button" disabled={busy} onClick={() => setEdit(null)}>Cancel</button>
      </form> : edit === 'remove' ? <div>
        <p>Remove {who}? It can no longer reach Bob.</p>
        <div className="phone-actions">
          <button disabled={busy} onClick={() => setEdit(null)}>Cancel</button>
          <button className="danger" disabled={busy} onClick={() => change(phone, 'remove')}>Remove</button>
        </div>
      </div> : <div className="phone-actions">
        <select aria-label={`What ${phone.name} can do`} disabled={busy} value={phone.role}
          onChange={e => change(phone, { role: e.target.value as PhoneRole })}>
          <option value="approve">{permissions.approve}</option>
          <option value="chat">{permissions.chat}</option>
        </select>
        <button disabled={busy} onClick={() => { setName(phone.name); setEdit('rename'); }}>Rename</button>
        <button disabled={busy} onClick={() => setEdit('remove')}>Remove</button>
      </div>}
    </Protected>
  </div>;
}

export function Phones({ client }: { client: PortalClient }) {
  const [items, setItems] = useState<PhoneEntry[] | null>(null);
  const [adding, setAdding] = useState(false);
  const [active, setActive] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [listError, setListError] = useState('');
  const [connected, setConnected] = useState<PhoneDevice | null>(null);
  const mounted = useRef(false);
  const changing = useRef(false);
  const waiting = items?.filter(p => p.state === 'waiting') ?? [];
  const allowed = items?.filter(p => p.state === 'allowed') ?? [];
  const refresh = useCallback(async () => {
    if (!mounted.current || document.hidden || changing.current) return;
    try {
      const { items } = await client.phonesList();
      setListError('');
      setItems(items);
      if (items.some(p => p.state === 'waiting')) setAdding(false);
    } catch (reason) {
      setListError(problem(toPortalError(reason).code));
    }
  }, [client]);

  useEffect(() => {
    mounted.current = true;
    void refresh();
    document.addEventListener('visibilitychange', refresh);
    return () => {
      mounted.current = false;
      document.removeEventListener('visibilitychange', refresh);
    };
  }, [refresh]);
  useEffect(() => {
    if (!connected) return;
    const timer = window.setTimeout(() => setConnected(null), 5000);
    return () => window.clearTimeout(timer);
  }, [connected]);
  useEffect(() => {
    if (busy) return;
    const timer = window.setInterval(refresh, active || connected ? 2000 : 15000);
    return () => window.clearInterval(timer);
  }, [active, busy, connected, refresh]);

  const change: Change = async (phone, action) => {
    if (changing.current || document.hidden) return false;
    changing.current = true;
    setBusy(true);
    setError('');
    setConnected(null);
    const { id } = phone;
    try {
      // DELETE also revokes an allowed phone. Check for decisions on other PCs
      // before refusing, and preserve the other field on full-row updates.
      const current = (await client.phonesList()).items.find(p => p.id === id);
      if (!mounted.current || !current || current.state !== phone.state || document.hidden) return true;
      if (action === 'allow') {
        const device = await client.phonesAllow({ id });
        setConnected(device);
      } else if (action === 'remove' || action === 'refuse') {
        await client.phonesRemove({ id });
      } else {
        await client.phonesUpdate({ id, name: current.name, role: current.role, ...action });
      }
      return true;
    } catch (reason) {
      const { code } = toPortalError(reason);
      if (code === 'gateway_http_404' || code === 'gateway_http_409') return true;
      setError(problem(code));
      return false;
    } finally {
      changing.current = false;
      await refresh(); // also reconcile an answer from another PC
      setBusy(false);
    }
  };

  if (listError === olderBob || listError === ownerOnly) return <p>{listError}</p>;
  return <section className="set-card phone-app" aria-label="Bob app">
    <div className="phone-head">
      <h3>Bob app</h3>
      {items && !adding && !waiting.length && <button className="primary" disabled={busy}
        onClick={() => { setAdding(true); setError(''); setConnected(null); }}>Add a phone</button>}
    </div>
    {(listError || error) && <p className="caveat" role="alert">{listError || error}</p>}
    {connected && <p className="phone-online" role="status"><bdi>{connected.name}</bdi> is connected.</p>}
    {waiting.map(phone => <Device key={phone.id} phone={phone} busy={busy} change={change} />)}
    {adding && <Protected label="Add a phone" cancel={() => setAdding(false)}>
      <Invitation client={client} close={() => setAdding(false)} onActive={setActive} />
    </Protected>}
    {!items && !listError && <p>Checking for phones…</p>}
    {items?.length === 0 && !adding && <p>No phones yet.</p>}
    {allowed.map(phone => <Device key={phone.id} phone={phone} busy={busy} change={change} justAllowed={connected?.id === phone.id} />)}
  </section>;
}
