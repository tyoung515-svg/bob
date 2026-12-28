import { portalMessage } from './portal-protocol';
import { useCallback, useEffect, useMemo, useState } from 'react';
import type { NativeInvoke } from '../workbench/workbench-client';
import type { LocalEngine, LocalModel } from './local';
import {
  KIND_LABEL, benchTargets, latestResults, loadBenches, openBenchFolder, restoreBenches, runBench, settingsLine, summary, tone,
  type BenchResult, type BenchView,
} from './benches';

/**
 * LT4: benches. Each bench is a JSON file in the benches folder; pick a running model and the
 * benches to run. Results stay with the engine build and launch settings they ran with.
 */
export function BenchPanel({ invoke, engines, models }: { invoke: NativeInvoke; engines: LocalEngine[]; models: LocalModel[] }) {
  const [view, setView] = useState<BenchView | null>(null);
  const [target, setTarget] = useState('');
  const [picked, setPicked] = useState<Record<string, boolean>>({});
  const [progress, setProgress] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [showAll, setShowAll] = useState(false);

  const load = useCallback(async () => {
    try { setView(await loadBenches(invoke)); } catch (e) { setError(portalMessage(e)); }
  }, [invoke]);
  useEffect(() => { void load(); }, [load]);

  const targets = useMemo(() => benchTargets(engines, models), [engines, models]);
  useEffect(() => {
    if (!targets.some((t) => t.key === target)) setTarget(targets[0]?.key ?? '');
  }, [targets, target]);
  const benches = (view?.files ?? []).flatMap((f) => (f.bench ? [f.bench] : []));
  const broken = (view?.files ?? []).filter((f) => f.error);
  const chosen = benches.filter((b) => picked[b.id]);
  const results = useMemo(() => latestResults(view?.results ?? [], showAll), [view, showAll]);

  const run = async () => {
    const t = targets.find((x) => x.key === target);
    if (!t || !chosen.length) return;
    setError(null);
    try {
      for (const [i, b] of chosen.entries()) {
        setProgress(`Running ${i + 1} of ${chosen.length}: ${b.title}…`);
        const result: BenchResult = await runBench(invoke, t.engine, t.served, t.model, b.id);
        setView((v) => v && { ...v, results: [...v.results, result] });
      }
    } catch (e) { setError(portalMessage(e)); } finally { setProgress(null); }
  };

  return (
    <section aria-label="Benches" className="local-section bench-panel">
      <div className="models-head">
        <h3>Benches <small className="muted">{benches.length} in the folder</small></h3>
        <div className="models-tools">
          <button type="button" onClick={() => void openBenchFolder(invoke).catch((e) => setError(portalMessage(e)))}>Open folder</button>
          <button type="button" onClick={() => void load()}>Reload</button>
        </div>
      </div>
      <p className="muted small">
        A bench is one <code>.json</code> file in <code>{view?.folder ?? 'the benches folder'}</code>. Copy a file, change the prompts, Reload.
        Kinds: speed, exact answers, JSON output, tool calls.
        {' '}<button type="button" className="link" onClick={() => void restoreBenches(invoke).then(setView).catch((e) => setError(portalMessage(e)))}>Put back the built-ins</button>
      </p>
      {broken.map((f) => <p key={f.file} className="bench-broken">⚠ {f.file}: {portalMessage(f.error)}</p>)}
      <div className="bench-run">
        <label>
          Model
          <select aria-label="Bench model" value={target} disabled={!!progress || !targets.length} onChange={(e) => setTarget(e.target.value)}>
            {!targets.length && <option value="">Start a model above first</option>}
            {targets.map((t) => <option key={t.key} value={t.key}>{t.label}</option>)}
          </select>
        </label>
        <fieldset className="bench-list" disabled={!!progress}>
          <legend className="sr-only">Benches to run</legend>
          {benches.map((b) => (
            <label key={b.id} className="bench-pick" title={b.description}>
              <input type="checkbox" checked={!!picked[b.id]} onChange={(e) => setPicked((p) => ({ ...p, [b.id]: e.target.checked }))} />
              <span>{b.title}</span> <span className={`kind kind-${b.kind}`}>{KIND_LABEL[b.kind]}</span>
            </label>
          ))}
        </fieldset>
        <button type="button" className="primary" disabled={!!progress || !target || !chosen.length} onClick={() => void run()}>
          {progress ? 'Running…' : chosen.length > 1 ? `Run ${chosen.length} benches` : 'Run bench'}
        </button>
      </div>
      {progress && <p className="muted" role="status">{progress}</p>}
      {error && <p className="local-error" role="alert">{error}</p>}
      {results.length > 0 && (
        <>
          <table className="model-table bench-results">
            <thead><tr><th>Bench</th><th>Model</th><th>Result</th><th>Ran with</th><th>When</th></tr></thead>
            <tbody>
              {results.map((r) => (
                <tr key={`${r.at}|${r.bench}|${r.model}|${r.engine_kind}`}>
                  <td>{r.bench_title} <span className={`kind kind-${r.kind}`}>{KIND_LABEL[r.kind] ?? r.kind}</span></td>
                  <td className="model-name">{r.served}</td>
                  <td className={`bench-score ${tone(r)}`} title={r.failures.join('\n') || undefined}>
                    {summary(r)}{r.failures.length > 0 && r.kind !== 'speed' && <small className="muted"> · {r.failures[0]}</small>}
                  </td>
                  <td className="muted">{settingsLine(r)}</td>
                  <td className="muted" title={r.at}>{new Date(r.at).toLocaleString()}</td>
                </tr>
              ))}
            </tbody>
          </table>
          <label className="bench-all"><input type="checkbox" checked={showAll} onChange={(e) => setShowAll(e.target.checked)} /> Every run (not only the latest)</label>
        </>
      )}
    </section>
  );
}
