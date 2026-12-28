import { portalMessage } from './portal-protocol';
import { Protected } from './look/Protected';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import type { NativeInvoke } from '../workbench/workbench-client';
import {
  ENGINE_BLURB, FOLDER_SOURCE, ROLE_LABEL, defaultProfile, engineLogs, engineState, filterModels, formatBytes, formatContext,
  latestTest, linkState, linkStatus, loadSnapshot, withSuggested, withoutSampling, projectorsFor, readTelemetry, saveSettings, setLink, shortFolder, speed, startEngine, stopEngine, testModel, testTarget,
  type LaunchProfile, type LinkStatus, type LocalEngine, type LocalModel, type LocalSettings, type LocalSnapshot, type ModelRole, type Telemetry, type TestResult,
} from './local';
import { BenchPanel } from './BenchPanel';
import { EngineSetup } from './EngineSetup';
import { CardPanel, LaunchMore } from './ModelCard';
import { LinkedEngines } from './LinkedEngines';
import './local.css';

type Sort = 'name' | 'size';
const ROLES: (ModelRole | 'all')[] = ['chat', 'embedding', 'draft', 'projector', 'all'];
const TELEMETRY_MS = 2000;

/**
 * The Local tab: model engines on this PC, the models on disk they can run, and live numbers.
 * Everything here runs on this PC through the app; nothing is sent to the runtime.
 */
export function LocalView({ invoke }: { invoke: NativeInvoke }) {
  const [snap, setSnap] = useState<LocalSnapshot | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [role, setRole] = useState<ModelRole | 'all'>('chat');
  const [search, setSearch] = useState('');
  const [sort, setSort] = useState<Sort>('name');
  const [engineFilter, setEngineFilter] = useState<string | null>(null);
  const [launch, setLaunch] = useState<{ engine: string; profile: LaunchProfile } | null>(null);
  const [cardFor, setCardFor] = useState<LocalModel | null>(null);
  const [logsFor, setLogsFor] = useState<string | null>(null);
  const [testing, setTesting] = useState<Record<string, boolean>>({});

  const act = useCallback(async (label: string, fn: () => Promise<LocalSnapshot | void>) => {
    setBusy(label); setError(null);
    try { const next = await fn(); if (next) setSnap(next); } catch (e) { setError(portalMessage(e)); } finally { setBusy(null); }
  }, []);
  const scan = useCallback(() => act('scan', () => loadSnapshot(invoke)), [act, invoke]);
  useEffect(() => { void scan(); }, [scan]);

  const engines = snap?.engines ?? [];
  const byId = useMemo(() => new Map(engines.map((e) => [e.id, e])), [engines]);
  const counts = useMemo(() => {
    const c: Record<string, number> = { all: snap?.models.length ?? 0 };
    for (const m of snap?.models ?? []) c[m.role] = (c[m.role] ?? 0) + 1;
    return c;
  }, [snap]);
  const models = useMemo(() => {
    const list = filterModels(snap?.models ?? [], role, search).filter((m) => !engineFilter || m.runs_in.some((r) => r.engine === engineFilter));
    return sort === 'size' ? [...list].sort((a, b) => b.size_bytes - a.size_bytes) : list;
  }, [snap, role, search, sort, engineFilter]);
  const diskTotal = useMemo(() => (snap?.models ?? []).reduce((n, m) => n + m.size_bytes, 0), [snap]);
  const anyRunning = engines.some((e) => e.running);

  const openLaunch = (engine: LocalEngine, model?: LocalModel) => {
    const chat = (snap?.models ?? []).filter((m) => m.role === 'chat' && m.runs_in.some((r) => r.engine === engine.id));
    const previous = snap?.settings.profiles?.[engine.id];
    const pick = model ?? chat.find((m) => m.id === previous?.model) ?? chat[0];
    if (!pick) { setError(`No chat model on disk that ${engine.label} can run.`); return; }
    setLaunch({ engine: engine.id, profile: defaultProfile(pick, previous) });
  };
  const runTest = async (m: LocalModel) => {
    const target = testTarget(m, byId);
    if (!target) return;
    setTesting((t) => ({ ...t, [m.id]: true })); setError(null);
    try {
      const result = await testModel(invoke, target.engine.id, target.served, m.id);
      setSnap((s) => s && { ...s, tests: [...(s.tests ?? []).filter((t) => !(t.model === result.model && t.engine_kind === result.engine_kind)), result] });
    } catch (e) { setError(portalMessage(e)); } finally { setTesting((t) => ({ ...t, [m.id]: false })); }
  };

  return (
    <section className="local-page" aria-label="Local models">
      <header className="local-head">
        <div>
          <h2>Local</h2>
          <p className="muted">Model engines on this PC, the models on its disks, and how they run.</p>
        </div>
        <div className="local-head-actions">
          {snap && <small className="muted" title={snap.scanned_at}>Scanned {new Date(snap.scanned_at).toLocaleTimeString()}</small>}
          <button type="button" onClick={() => void scan()} disabled={!!busy}>{busy === 'scan' ? 'Scanning…' : 'Rescan'}</button>
        </div>
      </header>
      <details><summary>Details</summary><TelemetryStrip invoke={invoke} engines={byId} fast={anyRunning} /></details>
      {error && <p className="local-error" role="alert">{error}</p>}
      {!snap && !error && <p className="muted">Looking for engines and models…</p>}
      {snap && <>
        <section aria-label="Engines" className="local-section">
          <h3>Engines</h3>
          <div className="engine-grid">
            {engines.map((e) => (
              <EngineCard key={e.id} engine={e} models={snap.models} busy={busy}
                selected={engineFilter === e.id} logsOpen={logsFor === e.id}
                onShowModels={() => { setEngineFilter(engineFilter === e.id ? null : e.id); setRole('all'); }}
                onStart={() => e.kind === 'llamacpp' ? openLaunch(e) : void act(`start:${e.id}`, () => startEngine(invoke, e.id))}
                onStop={() => void act(`stop:${e.id}`, () => stopEngine(invoke, e.id))}
                onLogs={() => setLogsFor(logsFor === e.id ? null : e.id)} />
            ))}
          </div>
          {!engines.some((e) => e.installed) && <p className="muted">No engine found. Bob can install llama.cpp below, or add the folder of a llama.cpp build under “Folders and servers”.</p>}
          <EngineSetup invoke={invoke} engines={engines} onInstalled={() => void scan()} />
          {launch && byId.get(launch.engine) && (
            <LaunchPanel invoke={invoke} engine={byId.get(launch.engine)!} profile={launch.profile} models={snap.models} busy={busy === `start:${launch.engine}`}
              onChange={(profile) => setLaunch({ ...launch, profile })}
              onCancel={() => setLaunch(null)}
              onStart={() => void act(`start:${launch.engine}`, async () => { const next = await startEngine(invoke, launch.engine, launch.profile); setLaunch(null); setLogsFor(launch.engine); return next; })} />
          )}
          {logsFor && <LogsPanel invoke={invoke} engine={byId.get(logsFor)} id={logsFor} onClose={() => setLogsFor(null)} />}
        </section>

        <LinkedEngines settings={snap.settings} busy={!!busy} invoke={invoke} onSave={(s) => void act('save', () => saveSettings(invoke, s))} />

        <LinkPanel invoke={invoke} />

        <section aria-label="Models" className="local-section">
          <div className="models-head">
            <h3>Models <small className="muted">{snap.models.length} on disk · {formatBytes(diskTotal)}</small></h3>
            <div className="models-tools">
              <div className="role-chips" role="group" aria-label="Show">
                {ROLES.map((r) => (
                  <button key={r} type="button" aria-pressed={role === r} onClick={() => setRole(r)}>
                    {r === 'all' ? 'All' : r==='draft'?'Draft':ROLE_LABEL[r]} <span className="count">{counts[r] ?? 0}</span>
                  </button>
                ))}
              </div>
              <input type="search" placeholder="Search models or folders" aria-label="Search models" value={search} onChange={(e) => setSearch(e.target.value)} />
              <select aria-label="Sort" value={sort} onChange={(e) => setSort(e.target.value as Sort)}>
                <option value="name">Name</option>
                <option value="size">Size</option>
              </select>
            </div>
          </div>
          {engineFilter && <p className="engine-filter">Showing models {byId.get(engineFilter)?.label} can run. <button type="button" className="link" onClick={() => setEngineFilter(null)}>Show all</button></p>}
          {cardFor && <CardPanel invoke={invoke} model={cardFor.id} name={cardFor.name} onClose={() => setCardFor(null)} />}
          <ModelTable models={models} engines={byId} tests={snap.tests} testing={testing}
            onCard={(m) => setCardFor(m)}
            onTest={(m) => void runTest(m)}
            onRun={(m, e) => openLaunch(e, m)} onStop={e=>void act('stop:'+e.id,()=>stopEngine(invoke,e.id))} busy={!!busy} />
        </section>

        <BenchPanel invoke={invoke} engines={engines} models={snap.models} />

        <FoldersPanel snap={snap} busy={!!busy} invoke={invoke} onSave={(s) => void act('save', () => saveSettings(invoke, s))} />
      </>}
    </section>
  );
}

function TelemetryStrip({ invoke, engines, fast }: { invoke: NativeInvoke; engines: Map<string, LocalEngine>; fast: boolean }) {
  const [t, setT] = useState<Telemetry | null>(null);
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    let alive = true;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const tick = async () => {
      if (typeof document === 'undefined' || document.visibilityState !== 'hidden') {
        try { const next = await readTelemetry(invoke); if (alive) { setT(next); setFailed(false); } } catch { if (alive) setFailed(true); }
      }
      if (alive) timer = setTimeout(tick, fast ? TELEMETRY_MS : TELEMETRY_MS * 2);
    };
    void tick();
    return () => { alive = false; if (timer) clearTimeout(timer); };
  }, [invoke, fast]);
  if (!t) return failed ? <p className="muted telemetry-strip">Live numbers are not available.</p> : null;
  return (
    <section className="telemetry-strip" aria-label="Live numbers">
      {t.gpus.map((g, i) => (
        <div className="tele-card" key={i}>
          <small className="muted">{g.name.replace(/^NVIDIA GeForce /, '')}</small>
          <Meter label="VRAM" used={g.mem_used_mb} total={g.mem_total_mb} text={g.mem_used_mb != null && g.mem_total_mb != null ? `${(g.mem_used_mb / 1024).toFixed(1)} / ${(g.mem_total_mb / 1024).toFixed(0)} GB` : 'unknown'} />
          <div className="tele-row">
            <span>Load <b>{g.util ?? '—'}%</b></span>
            <span><b>{g.temp_c != null ? Math.round(g.temp_c) : '—'}</b> °C</span>
            <span><b>{g.power_w != null ? Math.round(g.power_w) : '—'}</b>{g.power_limit_w ? ` / ${Math.round(g.power_limit_w)}` : ''} W</span>
          </div>
        </div>
      ))}
      {!t.gpus.length && <div className="tele-card"><small className="muted">GPU</small><span className="muted">No NVIDIA GPU found (nvidia-smi). Other GPUs come later.</span></div>}
      <div className="tele-card">
        <small className="muted">This PC</small>
        <Meter label="RAM" used={t.ram_used_gb} total={t.ram_total_gb} text={t.ram_used_gb != null && t.ram_total_gb != null ? `${t.ram_used_gb} / ${Math.round(t.ram_total_gb)} GB` : 'unknown'} />
        <div className="tele-row"><span>CPU <b>{t.cpu ?? '—'}%</b></span></div>
      </div>
      {t.engines.map((e) => (
        <div className="tele-card" key={e.id}>
          <small className="muted">{engines.get(e.id)?.label ?? e.id} · {e.url.replace('http://127.0.0.1', '')}</small>
          {e.metrics ? <>
            <div className="tele-big"><b>{e.metrics.tokens_per_s != null ? Math.round(e.metrics.tokens_per_s) : '—'}</b> tok/s</div>
            <div className="tele-row">
              <span>Prompt <b>{e.metrics.prompt_per_s != null ? Math.round(e.metrics.prompt_per_s) : '—'}</b>/s</span>
              <span>{e.metrics.busy ? <b className="busy">working</b> : 'idle'}{e.metrics.waiting ? ` · ${e.metrics.waiting} waiting` : ''}</span>
            </div>
          </> : <span className="muted">Loading…</span>}
        </div>
      ))}
    </section>
  );
}

function Meter({ label, used, total, text }: { label: string; used: number | null; total: number | null; text: string }) {
  const pct = used != null && total ? Math.min(100, Math.round((used / total) * 100)) : 0;
  return (
    <div className="meter" role="meter" aria-label={label} aria-valuenow={pct} aria-valuemin={0} aria-valuemax={100}>
      <div className="meter-head"><span>{label}</span><span>{text}</span></div>
      <div className="meter-bar"><div className={pct > 90 ? 'hot' : undefined} style={{ width: `${pct}%` }} /></div>
    </div>
  );
}

function EngineCard({ engine: e, models, busy, selected, logsOpen, onShowModels, onStart, onStop, onLogs }: {
  engine: LocalEngine; models: LocalModel[]; busy: string | null; selected: boolean; logsOpen: boolean;
  onShowModels: () => void; onStart: () => void; onStop: () => void; onLogs: () => void;
}) {
  const state = engineState(e);
  const runnable = models.filter((m) => m.runs_in.some((r) => r.engine === e.id)).length;
  const starting = busy === `start:${e.id}`, stopping = busy === `stop:${e.id}`;
  const outside = e.running && !e.managed && e.kind !== 'lmstudio' && e.kind !== 'openai';
  const canStart = e.installed && !e.running && e.kind !== 'openai';
  const canStop = e.running && (e.managed || e.kind === 'lmstudio' || e.kind === 'linked');
  const runningModel = e.kind === 'llamacpp' && e.model_path ? models.find((m) => m.id === e.model_path)?.name : null;
  return (
    <Protected label={'Manage '+e.label} when={e.kind === 'linked'}><article className={`engine-card ${state.tone}`} aria-label={e.label}>
      <div className="engine-top">
        <span className="engine-dot" aria-hidden="true" />
        <strong>{e.label}</strong>
        {e.version && e.kind !== 'llamacpp' && <small className="muted">{e.version}</small>}
      </div>
      <p className="engine-state">{state.text}{e.running && e.url ? <> · <code>{e.url.replace('http://', '')}</code></> : null}</p>
      {runningModel && <p className="engine-loaded">Running {runningModel}</p>}
      {e.managed && <p className="muted engine-note">Started by Bob · stops when Bob closes</p>}
      {outside && <p className="muted engine-note">{e.kind === 'linked' ? 'Started outside Bob · Bob uses it and can stop it' : 'Running outside Bob · Bob uses it but does not stop it'}</p>}
      {e.kind === 'linked' && !e.installed && <p className="engine-exit">Its program is not on this PC any more.</p>}
      {e.exit && <p className="engine-exit">Stopped: {e.exit}</p>}
      {!e.running && !e.exit && <p className="muted engine-blurb">{ENGINE_BLURB[e.kind]}</p>}
      {e.path && <p className="engine-path" title={e.path}>{e.path}</p>}
      {e.running && e.loaded.length > 0 && e.kind !== 'llamacpp' && <p className="engine-loaded">Loaded: {e.loaded.join(', ')}</p>}
      <div className="engine-actions">
        {canStart && <button type="button" className="primary" disabled={!!busy} onClick={onStart}>{starting ? 'Starting…' : e.kind === 'llamacpp' ? 'Run a model…' : 'Start'}</button>}
        {canStop && <button type="button" disabled={!!busy} onClick={onStop}>{stopping ? 'Stopping…' : 'Stop'}</button>}
        {(e.managed || e.exit) && <button type="button" aria-pressed={logsOpen} onClick={onLogs}>Logs</button>}
        {runnable > 0 && <button type="button" aria-pressed={selected} onClick={onShowModels}>{runnable} model{runnable === 1 ? '' : 's'}</button>}
      </div>
    </article></Protected>
  );
}

function LaunchPanel({ invoke, engine, profile, models, busy, onChange, onCancel, onStart }: {
  invoke: NativeInvoke; engine: LocalEngine; profile: LaunchProfile; models: LocalModel[]; busy: boolean;
  onChange: (p: LaunchProfile) => void; onCancel: () => void; onStart: () => void;
}) {
  const chat = models.filter((m) => m.role === 'chat' && m.runs_in.some((r) => r.engine === engine.id));
  const model = models.find((m) => m.id === profile.model);
  const projectors = model ? projectorsFor(model, models) : [];
  const set = (patch: Partial<LaunchProfile>) => onChange({ ...profile, ...patch });
  const [card, setCard] = useState(false);
  return (
    <form className="launch-panel set-card" aria-label={`Run a model in ${engine.label}`} onSubmit={(ev) => { ev.preventDefault(); onStart(); }}>
      <h3>Run a model in {engine.label}</h3>
      <label>Model
        <select value={profile.model} onChange={(ev) => { const m = models.find((x) => x.id === ev.target.value); if (m) onChange({ ...profile, model: m.id, ctx: Math.min(m.context_length ?? 8192, 32768), mmproj: null, opts: withoutSampling(profile.opts) }); setCard(false); }}>
          {chat.map((m) => <option key={m.id} value={m.id}>{m.name} · {formatBytes(m.size_bytes)}</option>)}
        </select>
      </label>
      <div className="launch-grid">
        <label>Context
          <input type="number" min={512} value={profile.ctx} onChange={(ev) => set({ ctx: Number(ev.target.value) || 0 })} />
          {model?.context_length && <small className="muted">model max {formatContext(model.context_length)}</small>}
        </label>
        <label>GPU layers
          <input type="number" min={0} value={profile.ngl} onChange={(ev) => set({ ngl: Number(ev.target.value) })} />
          <small className="muted">999 = all on the GPU</small>
        </label>
        <label>Port
          <input type="number" min={0} max={65535} value={profile.port} onChange={(ev) => set({ port: Number(ev.target.value) || 0 })} />
          <small className="muted">0 = first free from 8100</small>
        </label>
        {projectors.length > 0 && <label>Vision projector
          <select value={profile.mmproj ?? ''} onChange={(ev) => set({ mmproj: ev.target.value || null })}>
            <option value="">None</option>
            {projectors.map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}
          </select>
        </label>}
      </div>
      <LaunchMore profile={profile} onChange={onChange} />
      {model && model.source === 'gguf' && (card
        ? <CardPanel invoke={invoke} model={model.id} name={model.name} onClose={() => setCard(false)}
            onUse={(s) => onChange({ ...profile, opts: withSuggested(profile.opts, s) })} />
        : <button type="button" className="linkish" onClick={() => setCard(true)}>Model card and suggested settings</button>)}
      <label>Extra llama-server arguments
        <input value={profile.extra} placeholder="anything else, e.g. --override-tensor exps=CPU --draft-max 16" onChange={(ev) => set({ extra: ev.target.value })} />
        <small className="muted">Added last, so they win over the fields above.</small>
      </label>
      <p className="muted">It listens on 127.0.0.1 only and stops when Bob closes. Large models take a while to load; watch the logs.</p>
      <div className="set-row">
        <button type="submit" className="primary" disabled={busy || !profile.model}>{busy ? 'Starting…' : 'Start'}</button>
        <button type="button" onClick={onCancel} disabled={busy}>Cancel</button>
      </div>
    </form>
  );
}

function LogsPanel({ invoke, engine, id, onClose }: { invoke: NativeInvoke; engine?: LocalEngine; id: string; onClose: () => void }) {
  const [lines, setLines] = useState<string[]>([]);
  const pre = useRef<HTMLPreElement>(null);
  useEffect(() => {
    let alive = true;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const tick = async () => {
      try { const r = await engineLogs(invoke, id); if (alive) setLines(r.lines); } catch { /* the engine may be gone */ }
      if (alive) timer = setTimeout(tick, 1000);
    };
    void tick();
    return () => { alive = false; if (timer) clearTimeout(timer); };
  }, [invoke, id]);
  useEffect(() => { const el = pre.current; if (el && el.scrollHeight - el.scrollTop - el.clientHeight < 80) el.scrollTop = el.scrollHeight; }, [lines]);
  return (
    <section className="logs-panel set-card" aria-label={`Logs of ${engine?.label ?? id}`}>
      <div className="set-row"><h3>Logs · {engine?.label ?? id}</h3><button type="button" onClick={onClose}>Close</button></div>
      <pre ref={pre}>{lines.length ? lines.join('\n') : 'No output yet.'}</pre>
    </section>
  );
}

function WorksCell({ t }: { t: TestResult | null }) {
  if (!t) return <span className="muted">—</span>;
  const when = new Date(t.at).toLocaleString();
  if (!t.ok) return <span className="works bad" title={`${portalMessage(t.error, 'Test failed.')} · ${t.engine_label} · ${when}`}>✗ failed</span>;
  return <span className="works good" title={`${t.reply ?? ''}\n${t.engine_label} · ${t.seconds}s · ${when}${t.approx ? ' · speed includes loading' : ''}`}>✓ {speed(t) || 'works'}</span>;
}

function ModelTable({ models, engines, tests, testing, onCard, onTest, onRun, onStop, busy }: {
  onStop:(e:LocalEngine)=>void; busy:boolean;
  models: LocalModel[]; engines: Map<string, LocalEngine>; tests: TestResult[] | undefined; testing: Record<string, boolean>;
  onCard: (m: LocalModel) => void; onTest: (m: LocalModel) => void; onRun: (m: LocalModel, e: LocalEngine) => void;
}) {
  if (!models.length) return <p className="muted">No models match.</p>;
  return (
    <div className="model-table-wrap">
      <table className="model-table">
        <thead>
          <tr><th scope="col">Model</th><th scope="col">Works</th><th scope="col"><span className="sr-only">Actions</span></th></tr>
        </thead>
        <tbody>
          {models.map((m) => {
            const target = testTarget(m, engines);
            const running=m.loaded_in.map(id=>engines.get(id)).find(e=>e?.running && (e.managed || e.kind==='lmstudio'||e.kind==='linked'));
            const llama = m.role === 'chat' ? m.runs_in.map((r) => engines.get(r.engine)).find((e) => e?.kind === 'llamacpp' && !e.running && e.installed) : undefined;
            return (
              <tr key={m.id} className={m.loaded_in.length ? 'loaded' : undefined}>
                <td>
                  <div className="model-name" title={m.file ?? m.name}>{m.name}{m.loaded_in.length > 0 && <span className="chip ok">loaded</span>}</div>
                  <details><summary>Details</summary><div className="model-sub muted">
                    {[m.architecture, m.size_label, m.parts > 1 ? `${m.parts} parts` : null, m.source === 'ollama' ? 'Ollama library' : null].filter(Boolean).join(' · ')}
                    {m.folder && m.source === 'gguf' && <span className="model-folder" title={m.folder}> · {shortFolder(m.folder)}</span>}
                  </div>
                  {m.error && <div className="model-error">Cannot read this file: {m.error}</div>}
                  {m.missing_parts && <div className="model-error">Some parts of this split model are missing.</div>}
                  <p>{m.quant} · {formatBytes(m.size_bytes)} · {formatContext(m.context_length)} {ROLE_LABEL[m.role]}</p>
                  <div className="runs-in">
                    {m.runs_in.map((r) => {
                      const e = engines.get(r.engine);
                      return <span key={r.engine} className={`chip${m.loaded_in.includes(r.engine) ? ' ok' : ''}`} title={r.served_as ? `Served as ${r.served_as}` : undefined}>{e?.kind === 'llamacpp' ? 'llama.cpp' : e?.label ?? r.engine}</span>;
                    })}
                    {!m.runs_in.length && <span className="muted">{m.role === 'projector' ? 'used with its model' : '—'}</span>}
                  </div>
                  </details>
                </td>
                <td><WorksCell t={latestTest(tests, m.id)} /></td>
                <td className="row-actions">
                  {running ? <Protected label={'Stop '+running.label} when={running.kind==='linked'} context={<p>{running.label}</p>}><button type="button" disabled={busy} title={'Stop '+running.label} onClick={()=>onStop(running)}>Stop</button></Protected> :
                    !target && llama && <button type="button" disabled={busy} title={`Start ${llama.label} with this model`} onClick={()=>onRun(m,llama)}>Start</button>}
                  <details><summary>More</summary>
                  {target && <button type="button" disabled={testing[m.id]} title={`Send one short message through ${target.engine.label}`} onClick={() => onTest(m)}>{testing[m.id] ? 'Testing…' : 'Test'}</button>}
                  {m.source === 'gguf' && !m.error && <button type="button" title="The model's card from Hugging Face" onClick={() => onCard(m)}>Card</button>}
                  </details>
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

function FoldersPanel({ snap, busy, invoke, onSave }: { snap: LocalSnapshot; busy: boolean; invoke: NativeInvoke; onSave: (s: LocalSettings) => void }) {
  const s = snap.settings;
  const [name, setName] = useState('');
  const [url, setUrl] = useState('http://127.0.0.1:');
  const pick = async (key: 'model_folders' | 'engine_folders') => {
    const path = await invoke<string | null>('ide_pick_folder');
    if (path) onSave({ ...s, [key]: [...s[key], path] });
  };
  const toggleHidden = (path: string, hide: boolean) => onSave({ ...s, hidden_folders: hide ? [...s.hidden_folders, path] : s.hidden_folders.filter((p) => p.toLowerCase() !== path.toLowerCase()) });
  return (
    <details className="local-section folders-panel">
      <summary><h3>Folders and servers</h3></summary>
      <div className="folders-body">
        <div>
          <h4>Model folders</h4>
          <ul className="folder-list">
            {snap.folders.map((f) => (
              <li key={f.path} className={f.hidden ? 'hidden-folder' : undefined}>
                <span className="folder-path" title={f.path}>{f.path}</span>
                <small className="muted">{FOLDER_SOURCE[f.source]}{!f.exists ? ' · not found' : ''}{f.hidden ? ' · not scanned' : ''}</small>
                {f.source === 'owner'
                  ? <button type="button" disabled={busy} onClick={() => onSave({ ...s, model_folders: s.model_folders.filter((p) => p !== f.path) })}>Remove</button>
                  : f.exists && <button type="button" disabled={busy} onClick={() => toggleHidden(f.path, !f.hidden)}>{f.hidden ? 'Scan' : 'Don’t scan'}</button>}
              </li>
            ))}
          </ul>
          <button type="button" disabled={busy} onClick={() => void pick('model_folders')}>Add model folder…</button>
        </div>
        <div>
          <h4>Engine folders</h4>
          <p className="muted">Folders with a llama.cpp build (llama-server) or llama-swap. Bob also looks on PATH, in Unsloth’s folder and in llama-swap’s config.</p>
          <ul className="folder-list">
            {s.engine_folders.map((p) => (
              <li key={p}><span className="folder-path" title={p}>{p}</span>
                <button type="button" disabled={busy} onClick={() => onSave({ ...s, engine_folders: s.engine_folders.filter((x) => x !== p) })}>Remove</button></li>
            ))}
          </ul>
          <button type="button" disabled={busy} onClick={() => void pick('engine_folders')}>Add engine folder…</button>
        </div>
        <div>
          <h4>Other servers</h4>
          <p className="muted">Any server on this PC that speaks the OpenAI API (for example vLLM, KoboldCpp, text-generation-webui).</p>
          <ul className="folder-list">
            {s.custom_servers.map((c) => (
              <li key={c.url}><span className="folder-path">{c.name}</span><code>{c.url}</code>
                <button type="button" disabled={busy} onClick={() => onSave({ ...s, custom_servers: s.custom_servers.filter((x) => x.url !== c.url) })}>Remove</button></li>
            ))}
          </ul>
          <form className="server-form" onSubmit={(e) => { e.preventDefault(); onSave({ ...s, custom_servers: [...s.custom_servers, { name, url }] }); setName(''); setUrl('http://127.0.0.1:'); }}>
            <input aria-label="Server name" placeholder="Name" value={name} onChange={(e) => setName(e.target.value)} />
            <input aria-label="Server address" placeholder="http://127.0.0.1:8000" value={url} onChange={(e) => setUrl(e.target.value)} />
            <button type="submit" disabled={busy || !/^http:\/\/(127\.0\.0\.1|localhost):\d+/.test(url)}>Add server</button>
          </form>
        </div>
      </div>
    </details>
  );
}

const LINK_MS = 5000;

/** LT3: "Use with Bob". The relay runs inside Bob's runtime and reaches the engines through the app. */
function LinkPanel({ invoke }: { invoke: NativeInvoke }) {
  const [status, setStatus] = useState<LinkStatus | null>(null);
  const [model, setModel] = useState<string>('');
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const touched = useRef(false);
  const read = useCallback(async () => {
    if (document.hidden) return;
    try {
      const s = await linkStatus(invoke);
      setStatus(s);
      if (!touched.current) setModel(s.default_model ?? '');
    } catch (e) { setError(portalMessage(e)); }
  }, [invoke]);
  useEffect(() => { void read(); const t = window.setInterval(() => void read(), LINK_MS); return () => window.clearInterval(t); }, [read]);
  const save = async (enabled: boolean, chosen: string) => {
    setSaving(true); setError(null);
    try { const s = await setLink(invoke, enabled, chosen || null); setStatus(s); touched.current = false; setModel(s.default_model ?? ''); }
    catch (e) { setError(portalMessage(e)); } finally { setSaving(false); }
  };
  if (!status) return null;
  const state = linkState(status);
  const choices = [...new Set([...status.models.map((m) => m.id), ...(status.default_model ? [status.default_model] : [])])];
  const running = new Set(status.models.map((m) => m.id));
  return (
    <Protected label="Use local models with Bob"><section aria-label="Use with Bob" className="local-section link-panel">
      <div className="link-head">
        <h3>Use with Bob</h3>
        <label className="link-switch">
          <input type="checkbox" checked={status.enabled} disabled={saving}
            onChange={(e) => void save(e.target.checked, model)} />
          <span>Let Bob use the models running on this PC</span>
        </label>
      </div>
      <p className={`link-state ${state.tone}`} role="status"><span className={`dot ${state.tone}`} aria-hidden="true" />{state.text}</p>
      {status.enabled && (
        <div className="link-model">
          <label>
            Bob’s default local model
            <select value={model} disabled={saving} onChange={(e) => { touched.current = true; setModel(e.target.value); }}>
              <option value="">First running model</option>
              {choices.map((id) => <option key={id} value={id}>{id}{running.has(id) ? '' : ' (not running)'}</option>)}
            </select>
          </label>
          <button type="button" disabled={saving || model === (status.default_model ?? '')} onClick={() => void save(true, model)}>
            {saving ? 'Saving…' : 'Save'}
          </button>
        </div>
      )}
      <p className="muted small">
        Pick “Local” in a chat’s model menu, or make it the default in Settings. Bob reaches these engines through the app only;
        nothing is opened to your network. Changing this restarts Bob for a moment.
      </p>
      {error && <p className="local-error" role="alert">{error}</p>}
    </section></Protected>
  );
}
