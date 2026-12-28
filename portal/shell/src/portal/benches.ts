import type { NativeInvoke } from '../workbench/workbench-client';
import type { LaunchProfile, LocalEngine, LocalModel } from './local';

/** LT4: benches are JSON files in a folder; results are kept per run. */
export type BenchKind = 'speed' | 'exact' | 'json' | 'tool_call';
export type Bench = { id: string; title: string; kind: BenchKind; description?: string; repeat: number; prompts: unknown[] };
export type BenchFile = { file: string; bench?: Bench; error?: string };
export type BenchResult = {
  bench: string; bench_title: string; kind: BenchKind; model: string; served: string; engine_kind: string; engine_label: string;
  engine_version: string | null; profile: LaunchProfile | null; at: string; seconds: number; passed: number | null; total: number;
  ttft_s: number | null; tokens_per_s: number | null; prompt_per_s: number | null; prompt_tokens: number | null; approx: boolean;
  failures: string[]; error: string | null;
};
export type BenchView = { folder: string; files: BenchFile[]; results: BenchResult[] };

export const loadBenches = (invoke: NativeInvoke) => invoke<BenchView>('local_benches');
export const runBench = (invoke: NativeInvoke, engine: string, served: string, model: string, bench: string) =>
  invoke<BenchResult>('local_bench_run', { engine, served, model, bench });
export const openBenchFolder = (invoke: NativeInvoke) => invoke<void>('local_benches_open');
export const restoreBenches = (invoke: NativeInvoke) => invoke<BenchView>('local_benches_restore');

export const KIND_LABEL: Record<BenchKind, string> = { speed: 'Speed', exact: 'Answers', json: 'JSON', tool_call: 'Tool calls' };

/** A model a running engine serves, as a bench target. */
export type BenchTarget = { key: string; engine: string; engineLabel: string; served: string; model: string; label: string };

export function benchTargets(engines: LocalEngine[], models: LocalModel[]): BenchTarget[] {
  const out: BenchTarget[] = [];
  for (const e of engines.filter((x) => x.running)) {
    for (const served of e.served) {
      const row = models.find((m) => m.runs_in.some((r) => r.engine === e.id && r.served_as === served));
      if (row && row.role !== 'chat') continue;
      out.push({ key: `${e.id}\u0000${served}`, engine: e.id, engineLabel: e.label, served, model: row?.id ?? served, label: `${served} · ${e.label}` });
    }
  }
  return out;
}

/** One line a person reads: the score, or the speeds. */
export function summary(r: BenchResult): string {
  if (r.error && r.tokens_per_s == null && r.passed == null) return r.error;
  if (r.kind === 'speed') {
    const parts = [] as string[];
    if (r.tokens_per_s != null) parts.push(`${r.approx ? '~' : ''}${r.tokens_per_s >= 100 ? Math.round(r.tokens_per_s) : r.tokens_per_s} tok/s`);
    if (r.ttft_s != null) parts.push(`first token ${r.ttft_s} s`);
    if (r.prompt_per_s != null) parts.push(`prompt ${Math.round(r.prompt_per_s)} tok/s`);
    return parts.join(' · ') || 'no numbers';
  }
  return `${r.passed ?? 0} / ${r.total} passed`;
}

export function tone(r: BenchResult): 'good' | 'bad' | 'mixed' {
  if (r.kind === 'speed') return r.tokens_per_s != null ? 'good' : 'bad';
  if (r.passed === r.total) return 'good';
  return r.passed ? 'mixed' : 'bad';
}

/** Newest first; one row per bench × model × engine unless `all`. */
export function latestResults(results: BenchResult[], all = false): BenchResult[] {
  const sorted = [...results].sort((a, b) => b.at.localeCompare(a.at));
  if (all) return sorted;
  const seen = new Set<string>();
  return sorted.filter((r) => { const k = `${r.bench}|${r.model}|${r.engine_kind}`; if (seen.has(k)) return false; seen.add(k); return true; });
}

export function settingsLine(r: BenchResult): string {
  const bits = [r.engine_label];
  if (r.engine_version && !r.engine_label.includes(r.engine_version)) bits.push(r.engine_version);
  if (r.profile) bits.push(`ctx ${r.profile.ctx}`, `ngl ${r.profile.ngl}`, ...(r.profile.extra ? [r.profile.extra] : []));
  return bits.join(' · ');
}
