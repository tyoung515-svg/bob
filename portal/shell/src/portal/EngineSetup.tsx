import { portalMessage } from './portal-protocol';
import { useCallback, useEffect, useRef, useState } from 'react';
import type { NativeInvoke } from '../workbench/workbench-client';
import type { LocalEngine } from './local';
import { formatBytes } from './local';
import {
  busy, cancelInstall, engineOffer, installEngine, installStatus, openDownloadPage, percent, progressText,
  type EngineOffer, type InstallProgress,
} from './install';

const POLL_MS = 700;

/**
 * LT5: "Add an engine". Bob installs llama.cpp itself (official release, checked against the
 * digest GitHub publishes); Ollama and LM Studio open their own download pages.
 */
export function EngineSetup({ invoke, engines, onInstalled }: { invoke: NativeInvoke; engines: LocalEngine[]; onInstalled: () => void }) {
  const [open, setOpen] = useState(false);
  const [offer, setOffer] = useState<EngineOffer | null>(null);
  const [flavour, setFlavour] = useState('');
  const [progress, setProgress] = useState<InstallProgress | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [looking, setLooking] = useState(false);
  const reported = useRef<string | null>(null);

  const look = useCallback(async () => {
    setLooking(true); setError(null);
    try { const o = await engineOffer(invoke); setOffer(o); setFlavour(o.recommended ?? o.flavours[0]?.id ?? ''); }
    catch (e) { setError(portalMessage(e)); } finally { setLooking(false); }
  }, [invoke]);
  useEffect(() => { if (open && !offer && !looking) void look(); }, [open, offer, looking, look]);
  useEffect(() => { void installStatus(invoke).then((p) => { if (p) { setProgress(p); if (busy(p)) setOpen(true); } }).catch(() => {}); }, [invoke]);
  useEffect(() => {
    if (!busy(progress)) return;
    const t = window.setInterval(() => void installStatus(invoke).then(setProgress).catch((e) => setError(portalMessage(e))), POLL_MS);
    return () => window.clearInterval(t);
  }, [progress, invoke]);
  useEffect(() => {
    if (progress?.stage === 'done' && reported.current !== progress.path) { reported.current = progress.path; onInstalled(); }
  }, [progress, onInstalled]);

  const has = (kind: string) => engines.some((e) => e.kind === kind && e.installed);
  const chosen = offer?.flavours.find((f) => f.id === flavour);
  const already = offer && chosen ? offer.installed.includes(`llama.cpp-${offer.tag}-${chosen.id}`) : false;

  return (
    <details className="engine-setup" open={open} onToggle={(e) => setOpen((e.target as HTMLDetailsElement).open)}>
      <summary><h3>Add an engine</h3></summary>
      <div className="setup-grid">
        <div className="setup-card">
          <h4>llama.cpp</h4>
          <p className="muted">Bob downloads the official build from GitHub, checks it against the digest GitHub publishes, and puts it in Bob’s engines folder.</p>
          {looking && <p className="muted">Looking for the newest build…</p>}
          {offer && (
            <>
              <p>Newest build <strong>{offer.tag}</strong> <small className="muted">{new Date(offer.published_at).toLocaleDateString()}</small></p>
              <label>
                Build for
                <select aria-label="llama.cpp build" value={flavour} disabled={busy(progress)} onChange={(e) => setFlavour(e.target.value)}>
                  {offer.flavours.map((f) => (
                    <option key={f.id} value={f.id}>{f.label} · {formatBytes(f.size)}{f.id === offer.recommended ? ' (recommended for this PC)' : ''}</option>
                  ))}
                </select>
              </label>
              <div className="setup-actions">
                {busy(progress)
                  ? <button type="button" onClick={() => void cancelInstall(invoke).then(setProgress)}>Cancel</button>
                  : <button type="button" className="primary" disabled={!chosen || already}
                      onClick={() => void installEngine(invoke, offer.tag, flavour).then(setProgress).catch((e) => setError(portalMessage(e)))}>
                      {already ? 'Installed' : `Install ${chosen ? formatBytes(chosen.size) : ''}`}
                    </button>}
                <button type="button" className="link" disabled={looking || busy(progress)} onClick={() => void look()}>Look again</button>
              </div>
              {offer.installed.length > 0 && <p className="muted small">Installed by Bob: {offer.installed.join(', ')}</p>}
            </>
          )}
          {progress && (
            <div className={`install-progress ${progress.stage}`} role="status">
              {busy(progress) && <div className="meter-bar" aria-hidden="true"><div style={{ width: `${percent(progress)}%` }} /></div>}
              <p>{progressText(progress)}</p>
            </div>
          )}
        </div>
        {(['ollama', 'lmstudio'] as const).map((kind) => (
          <div className="setup-card" key={kind}>
            <h4>{kind === 'ollama' ? 'Ollama' : 'LM Studio'}</h4>
            <p className="muted">{kind === 'ollama' ? 'Runs models by name and manages downloads itself.' : 'A desktop app with its own model browser; Bob starts and uses its server.'}</p>
            {has(kind)
              ? <p className="setup-installed">Installed</p>
              : <button type="button" onClick={() => void openDownloadPage(invoke, kind).catch((e) => setError(portalMessage(e)))}>Open the download page</button>}
          </div>
        ))}
      </div>
      {error && <p className="local-error" role="alert">{error}</p>}
    </details>
  );
}
