import { portalMessage } from './portal-protocol';
import { Protected } from './look/Protected';
import { useState } from 'react';
import type { NativeInvoke } from '../workbench/workbench-client';
import { joinArgs, opendeckScan, splitArgs, type LinkCandidate, type LinkedEngine, type LocalSettings } from './local';

const blank = { name: '', exe: '', args: '', cwd: '', port: '', health: '/health' };

/** LT6-C: engines set up outside Bob (your own server program, a script): Bob starts, watches and stops them. */
export function LinkedEngines({ settings, busy, invoke, onSave }: {
  settings: LocalSettings; busy: boolean; invoke: NativeInvoke; onSave: (s: LocalSettings) => void;
}) {
  const linked = settings.linked_engines ?? [];
  const [form, setForm] = useState<typeof blank | null>(null);
  const [editing, setEditing] = useState<string | null>(null);
  const [found, setFound] = useState<LinkCandidate[] | null>(null);
  const [error, setError] = useState('');
  const save = (list: LinkedEngine[]) => onSave({ ...settings, linked_engines: list });
  const scan = async () => {
    setError('');
    try { setFound(await opendeckScan(invoke)); } catch (e) { setError(portalMessage(e)); }
  };
  const submit = () => {
    if (!form) return;
    const prev = linked.find((l) => l.name === editing);
    const next: LinkedEngine = {
      ...(prev ?? { env: {}, env_remove: [], stop_args: null, source: null }),
      name: form.name.trim(), exe: form.exe.trim(), args: splitArgs(form.args), cwd: form.cwd.trim() || null,
      port: Number(form.port), health: form.health.trim() || '/health',
    };
    save([...linked.filter((l) => l.name !== editing), next]);
    setForm(null); setEditing(null);
  };
  const portOk = form && /^\d+$/.test(form.port) && Number(form.port) > 0 && Number(form.port) < 65536;
  return (
    <Protected label="Manage linked engines"><section className="local-section linked-engines" aria-label="Linked engines">
      <h3>Linked engines <small className="muted">set up outside Bob</small></h3>
      {linked.length > 0 && <ul className="folder-list">
        {linked.map((l) => (
          <li key={l.name}>
            <span className="folder-path" title={[l.exe, ...l.args].join(' ')}><strong>{l.name}</strong> · 127.0.0.1:{l.port}{l.source ? ` · ${l.source}` : ''}</span>
            <button type="button" disabled={busy} onClick={() => { setEditing(l.name); setForm({ name: l.name, exe: l.exe, args: joinArgs(l.args), cwd: l.cwd ?? '', port: String(l.port), health: l.health }); }}>Edit</button>
            <button type="button" disabled={busy} onClick={() => save(linked.filter((x) => x.name !== l.name))}>Remove</button>
          </li>
        ))}
      </ul>}
      {!linked.length && <p className="muted">A server you start with your own command (a Stream Deck or OpenDeck button, a script) can be linked: Bob starts it, shows it with the engines, lets Bob use its models, and stops it.</p>}
      <div className="set-row">
        <button type="button" disabled={busy} onClick={() => void scan()}>Import from OpenDeck…</button>
        {!form && <button type="button" disabled={busy} onClick={() => { setEditing(null); setForm({ ...blank }); }}>Link an engine…</button>}
      </div>
      {error && <p role="alert">{error}</p>}
      {found && (
        <div className="set-card import-list" aria-label="OpenDeck engines">
          <h4>On your OpenDeck</h4>
          {!found.length && <p className="muted">No OpenDeck or Stream Deck toggle here starts a model server.</p>}
          <ul className="folder-list">
            {found.map((c) => ({ ...c, linked: c.linked || linked.some((l) => !!c.engine && (l.source === c.engine.source || l.name === c.engine.name)) })).map((c) => (
              <li key={c.plugin}>
                <span className="folder-path" title={c.engine ? [c.engine.exe, ...c.engine.args].join(' ') : c.plugin}>
                  <strong>{c.engine?.name ?? c.plugin}</strong>{c.engine && <> · 127.0.0.1:{c.engine.port}{c.engine.stop_args ? ' · has its own stop command' : ''}</>}
                </span>
                <small className="muted">{c.linked ? 'linked' : c.note ?? (!c.exists ? 'its program is not on this PC' : c.plugin)}</small>
                {c.engine && !c.linked && !c.note && c.exists && (
                  <button type="button" className="primary" disabled={busy}
                    onClick={() => save([...linked, c.engine!])}>Link</button>
                )}
              </li>
            ))}
          </ul>
          <button type="button" onClick={() => setFound(null)}>Done</button>
        </div>
      )}
      {form && (
        <form className="set-card linked-form" aria-label={editing ? `Edit ${editing}` : 'Link an engine'} onSubmit={(e) => { e.preventDefault(); submit(); }}>
          <label>Name<input value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value })} placeholder="My engine" /></label>
          <label>Program<input value={form.exe} onChange={(e) => setForm({ ...form, exe: e.target.value })} placeholder="C:\path\to\server.exe or python.exe" /></label>
          <label>Arguments<input value={form.args} onChange={(e) => setForm({ ...form, args: e.target.value })} placeholder={'serve.py --port 8096 --config "C:\\my config.json"'} /></label>
          <div className="launch-grid">
            <label>Runs in folder<input value={form.cwd} onChange={(e) => setForm({ ...form, cwd: e.target.value })} placeholder="the program's folder" /></label>
            <label>Port<input value={form.port} inputMode="numeric" onChange={(e) => setForm({ ...form, port: e.target.value })} placeholder="8096" /></label>
            <label>Ready check<input value={form.health} onChange={(e) => setForm({ ...form, health: e.target.value })} /></label>
          </div>
          <p className="muted">It must listen on 127.0.0.1 at that port. Bob stops what it started; one started elsewhere is stopped only when the program on its port lives in its folder.</p>
          <div className="set-row">
            <button type="submit" className="primary" disabled={busy || !form.name.trim() || !/^[A-Za-z]:[\\/]/.test(form.exe.trim()) || !portOk}>{editing ? 'Save' : 'Link'}</button>
            <button type="button" onClick={() => { setForm(null); setEditing(null); }}>Cancel</button>
          </div>
        </form>
      )}
    </section></Protected>
  );
}
