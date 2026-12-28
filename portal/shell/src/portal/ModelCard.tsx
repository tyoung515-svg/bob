import { portalMessage } from './portal-protocol';
import { useEffect, useState } from 'react';
import type { NativeInvoke } from '../workbench/workbench-client';
import { Markdown } from '../workbench/Markdown';
import {
  CACHE_TYPES, SAMPLING, modelCard, openModelPage, suggestedLine,
  type LaunchOptions, type LaunchProfile, type ModelCard,
} from './local';

/** LT6-B: a model's card from Hugging Face, with the sampling settings it states. */
export function CardPanel({ invoke, model, name, onUse, onClose }: {
  invoke: NativeInvoke; model: string; name: string;
  onUse?: (s: LaunchOptions) => void; onClose: () => void;
}) {
  const [card, setCard] = useState<ModelCard | null>(null);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const load = async (refresh: boolean) => {
    setBusy(true); setError('');
    try { setCard(await modelCard(invoke, model, refresh)); } catch (e) { setError(portalMessage(e)); } finally { setBusy(false); }
  };
  useEffect(() => { setCard(null); void load(false); }, [model]);
  const line = card ? suggestedLine(card.suggested) : '';
  return (
    <section className="model-card set-card" aria-label={`Model card for ${name}`}>
      <div className="card-head">
        <h3>{name}</h3>
        <div className="set-row">
          {card?.repo && <button type="button" onClick={() => void openModelPage(invoke, card.repo!)}>Open on Hugging Face</button>}
          <button type="button" disabled={busy} onClick={() => void load(true)}>{busy ? 'Reading…' : 'Fetch again'}</button>
          <button type="button" onClick={onClose}>Close</button>
        </div>
      </div>
      {error && <p role="alert">{error}</p>}
      {card && <>
        <p className="muted card-meta">
          {[card.repo, card.license && `licence ${card.license}`, card.base_model && `base ${card.base_model}`,
            card.source === 'snapshot' ? 'from the downloaded files' : card.source === 'saved' ? 'saved copy' : card.source === 'huggingface' ? 'from huggingface.co' : null]
            .filter(Boolean).join(' · ')}
        </p>
        {card.note && <p className="muted">{card.note}</p>}
        {line && <div className="card-suggested">
          <span>The {card.suggested_from ? `${card.suggested_from} card` : 'card'} suggests: <strong>{line}</strong></span>
          {onUse && <button type="button" className="primary" onClick={() => onUse(card.suggested)}>Use these settings</button>}
        </div>}
        {card.text ? <div className="card-text"><Markdown text={card.text} /></div> : !card.note && <p className="muted">This repository has no card.</p>}
      </>}
    </section>
  );
}

const num = (v: string): number | null => (v.trim() === '' || Number.isNaN(Number(v)) ? null : Number(v));

/** LT6-B: the llama-server settings with fields of their own. Empty = llama-server's default. */
export function LaunchMore({ profile, onChange }: { profile: LaunchProfile; onChange: (p: LaunchProfile) => void }) {
  const o = profile.opts ?? {};
  const set = (patch: Partial<LaunchOptions>) => onChange({ ...profile, opts: { ...o, ...patch } });
  const field = (key: keyof LaunchOptions, label: string, hint?: string, step = '1') => (
    <label key={key}>{label}
      <input type="number" step={step} value={(o[key] as number | null | undefined) ?? ''} placeholder="default"
        onChange={(ev) => set({ [key]: num(ev.target.value) } as Partial<LaunchOptions>)} />
      {hint && <small className="muted">{hint}</small>}
    </label>
  );
  const choose = (key: 'flash_attn' | 'cache_k' | 'cache_v', label: string, values: readonly string[]) => (
    <label key={key}>{label}
      <select value={o[key] ?? ''} onChange={(ev) => set({ [key]: ev.target.value || null })}>
        <option value="">default</option>
        {values.map((v) => <option key={v} value={v}>{v}</option>)}
      </select>
    </label>
  );
  return (
    <details className="launch-more">
      <summary>More settings</summary>
      <h4>Speed and memory</h4>
      <div className="launch-grid">
        {choose('flash_attn', 'Flash attention', ['on', 'off', 'auto'])}
        {choose('cache_k', 'KV cache (K)', CACHE_TYPES)}
        {choose('cache_v', 'KV cache (V)', CACHE_TYPES)}
        {field('threads', 'CPU threads')}
        {field('batch', 'Batch size')}
        {field('ubatch', 'Micro-batch')}
        {field('parallel', 'Requests at once', 'each gets context ÷ this')}
        {field('n_cpu_moe', 'MoE layers on CPU', 'experts of the first N layers')}
      </div>
      <div className="launch-checks">
        <label className="check"><input type="checkbox" checked={o.jinja !== false} onChange={(ev) => set({ jinja: ev.target.checked ? null : false })} />The model's chat template (needed for tool calls)</label>
        <label className="check"><input type="checkbox" checked={!!o.mlock} onChange={(ev) => set({ mlock: ev.target.checked })} />Lock in memory (mlock)</label>
        <label className="check"><input type="checkbox" checked={!!o.no_mmap} onChange={(ev) => set({ no_mmap: ev.target.checked })} />Load fully, no memory map</label>
      </div>
      <h4>Thinking and sampling</h4>
      <div className="launch-grid">
        {field('reasoning_budget', 'Thinking budget', '-1 unlimited, 0 off')}
        {SAMPLING.map(([key, label, step]) => field(key, label, undefined, step))}
      </div>
      <p className="muted">Sampling here is the default for requests that do not set their own.</p>
    </details>
  );
}


