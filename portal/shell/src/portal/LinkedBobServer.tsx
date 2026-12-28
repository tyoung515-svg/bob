import { Protected } from './look/Protected';
import { useEffect, useRef, useState } from 'react';
import type { NativeInvoke } from '../workbench/workbench-client';
import { portalMessage, toPortalError } from './portal-protocol';
import { beginModelRestart, notifyModelChanged, retryModelRead } from './model-reload';

type LinkError = { code: string; detail: string };
type Tool = { name: string; description: string; state?: 'unchanged' | 'changed' | 'missing' | 'unknown' };
type Probe = { ok: true; url: string; encrypted: boolean; server: { name: string; version: string }; tools: Tool[] };
type Status = { ok: true; enrolled: boolean; label: string | null; url: string | null; encrypted: boolean | null;
  server: Probe['server'] | null; tools: Tool[]; reachable: boolean | null; check_error: LinkError | null };
type Refusal = { ok: false; error: LinkError };
const blocked = (error: LinkError | null) => error && ['link_not_supported', 'link_this_pc_only'].includes(error.code);
export const LINK_HTTP_WARNING = 'This link is not encrypted. Use it only over a private network such as a VPN.';

export function LinkedBobServer({ invoke }: { invoke: NativeInvoke }) {
  const [status, setStatus] = useState<Status | null>(null);
  const [url, setUrl] = useState(''), [label, setLabel] = useState('');
  const [probe, setProbe] = useState<Probe | null>(null);
  const [selected, setSelected] = useState<string[]>([]);
  const [editing, setEditing] = useState(false);
  const [confirm, setConfirm] = useState<'set' | 'clear' | null>(null);
  const [waiting, setWaiting] = useState('');
  const [error, setError] = useState<LinkError | null>(null);
  const active = useRef(false), running = useRef(false);

  async function command<T>(name: string, args?: Record<string, unknown>): Promise<T> {
    const result = await invoke<T | Refusal>(name, args);
    if ((result as Refusal).ok === false) throw (result as Refusal).error;
    return result as T;
  }
  async function load() {
    const next = await retryModelRead(invoke, () => command<Status>('runtime_link_status'));
    if (active.current) setStatus(next);
  }
  async function run(message: string, work: () => Promise<void>) {
    if (running.current || !active.current) return;
    running.current = true; setWaiting(message); setError(null);
    try { await work(); }
    catch (reason) { if (active.current) setError(toPortalError(reason)); }
    finally { running.current = false; if (active.current) setWaiting(''); }
  }
  useEffect(() => {
    active.current = true;
    void run('Reading the link…', load);
    return () => { active.current = false; };
  }, [invoke]);

  async function check(address = url, grant?: string[]) {
    await run('Asking the server…', async () => {
      const next = await command<Probe>('runtime_link_probe', { url: address });
      if (!active.current) return;
      setUrl(address); setProbe(next); setSelected(grant ? next.tools.filter(tool => grant.includes(tool.name)).map(tool => tool.name) : next.tools.map(tool => tool.name));
      setEditing(true); setConfirm(null);
    });
  }
  async function save(remove: boolean) {
    await run(remove ? 'Removing the link and restarting…' : 'Saving the link and restarting…', async () => {
      // A remote probe can precede the restart by two minutes.
      beginModelRestart(invoke, 180000 + 65000);
      let refusal: unknown;
      try {
        if (remove) {
          await command('runtime_link_clear');
          if (active.current) setStatus({ ok: true, enrolled: false, label: null, url: null, encrypted: null, server: null, tools: [], reachable: null, check_error: null });
        } else {
          const saved = await command<Status>('runtime_link_set', { url: probe!.url, label, tools: selected.length === probe!.tools.length ? null : selected, allTools: selected.length === probe!.tools.length });
          if (active.current) setStatus(saved);
        }
      } catch (reason) {
        if (toPortalError(reason).code !== 'core_restart_failed') throw reason;
        refusal = reason;
      }
      if (active.current) { setConfirm(null); setEditing(false); setProbe(null); }
      // Share AU9's restart generation with all portal reads. Writes are never replayed.
      try { await notifyModelChanged(invoke); await load(); }
      catch (reason) { if (!refusal) throw reason; }
      if (refusal) throw refusal;
    });
  }
  const busy = !!waiting, unavailable = blocked(error);
  const edit = editing || status?.enrolled === false;
  return <section className="set-card linked-bob-server" aria-label="Linked Bob server">
    <h3>Linked Bob server</h3>
    <p>A link gives this Bob’s agents the tools of another Bob server you run, for example its memory.</p>
    <p>The other server stays in charge of what those tools may do.</p>
    {waiting && <p role="status">{waiting}</p>}
    {error && <p role="alert">{portalMessage(error)}</p>}
    {!unavailable && <>
      {status?.enrolled && !editing && <>
        <p>{status.label}. The server is {status.reachable ? 'reachable' : 'not reachable'}.</p>
        <p>{status.url}</p>
        <p>{status.encrypted ? 'This link is encrypted.' : LINK_HTTP_WARNING}</p>
        {!status.reachable && status.check_error && <p>{portalMessage(status.check_error)}</p>}
        <ul>{status.tools.map(tool => <li key={tool.name}>
          <strong>{tool.name}</strong>: {tool.description}
          {tool.state === 'changed' && <p>The server now describes this tool differently. Bob still uses the description saved when you linked. Link again to accept the new one.</p>}
          {tool.state === 'missing' && <p>The server no longer offers this tool.</p>}
        </li>)}</ul>
        <button type="button" disabled={busy} onClick={() => void run('Asking the server…', load)}>Check again</button>
        <button type="button" disabled={busy || confirm !== null} onClick={() => { setLabel(status.label ?? ''); void check(status.url!, status.tools.map(tool => tool.name)); }}>Change</button>
        <button type="button" disabled={busy || confirm !== null} onClick={() => setConfirm('clear')}>Remove link</button>
      </>}
      {edit && <fieldset disabled={busy || confirm !== null}>
        <label htmlFor="linked-bob-url">URL</label>
        <input id="linked-bob-url" value={url} placeholder="http://bob-server.example:8443/mcp" onChange={event => { setUrl(event.target.value); setProbe(null); setSelected([]); }} />
        <label htmlFor="linked-bob-name">Name</label>
        <input id="linked-bob-name" value={label} onChange={event => setLabel(event.target.value)} />
        {/^http:/i.test(url) && <p>{LINK_HTTP_WARNING}</p>}
        <button type="button" disabled={!url} onClick={() => void check()}>Check server</button>
        {probe && <>
          <p>The server is {probe.server.name}, version {probe.server.version}.</p>
          <button type="button" onClick={() => setSelected([])}>Select none</button>
          <button type="button" onClick={() => setSelected(probe.tools.map(tool => tool.name))}>Select all</button>
          <ul>{probe.tools.map(tool => <li key={tool.name}><label>
            <input type="checkbox" checked={selected.includes(tool.name)} onChange={event => setSelected(event.target.checked ? [...selected, tool.name] : selected.filter(name => name !== tool.name))} />
            {tool.name}: {tool.description.replace(/\s+/g, ' ')}
          </label></li>)}</ul>
          {probe.tools.length > 32 && <p>Choose up to 32 tools.</p>}
          <button type="button" disabled={!label || selected.length < 1 || selected.length > 32} onClick={() => setConfirm('set')}>Link</button>
        </>}
        {status?.enrolled && <button type="button" onClick={() => { setEditing(false); setProbe(null); }}>Cancel change</button>}
      </fieldset>}
      {confirm && <Protected label="Review server link"><div role="group" aria-label={confirm === 'set' ? 'Confirm link' : 'Confirm removal'}>
        <p>{confirm === 'set' ? `Link ${label} at ${probe?.url}.` : `Remove the link to ${status?.label} at ${status?.url}.`}</p>
        {confirm === 'set' && <><p>Bob will grant these tools.</p><ul>{selected.map(name => <li key={name}>{name}</li>)}</ul></>}
        <p>Bob restarts its core for this lane, which stops any reply in progress.</p>
        <button type="button" disabled={busy} onClick={() => void save(confirm === 'clear')}>{confirm === 'set' ? 'Confirm link' : 'Confirm removal'}</button>
        <button type="button" disabled={busy} onClick={() => setConfirm(null)}>Cancel</button>
      </div></Protected>}
      {!status && !busy && !unavailable && <button type="button" onClick={() => void run('Reading the link…', load)}>Check again</button>}
    </>}
  </section>;
}
