import type { NativeInvoke } from '../workbench/workbench-client';

/** Shapes returned by `local_snapshot` (src-tauri/src/local_engines.rs). */
export type EngineKind = 'ollama' | 'lmstudio' | 'llamacpp' | 'llamaswap' | 'openai' | 'linked';
export type LocalEngine = {
  id: string; kind: EngineKind; label: string; path: string | null; version: string | null;
  url: string | null; installed: boolean; running: boolean; served: string[]; loaded: string[];
  detail: string | null;
  managed?: boolean; started_at?: string | null; pid?: number | null; exit?: string | null; model_path?: string | null;
};
export type ModelRole = 'chat' | 'embedding' | 'draft' | 'projector';
export type LocalModel = {
  id: string; name: string; file: string | null; folder: string | null; source: 'gguf' | 'ollama';
  size_bytes: number; parts: number; missing_parts: boolean; quant: string | null;
  architecture: string | null; size_label: string | null; title: string | null;
  context_length: number | null; projector: boolean; role: ModelRole; error: string | null;
  runs_in: { engine: string; served_as: string | null }[]; loaded_in: string[];
};
export type LocalFolder = { path: string; source: 'lmstudio' | 'huggingface' | 'unsloth' | 'bob' | 'owner'; exists: boolean; hidden: boolean };
export type CustomServer = { name: string; url: string };
export type LaunchOptions = {
  flash_attn?: string | null; cache_k?: string | null; cache_v?: string | null; threads?: number | null; batch?: number | null;
  ubatch?: number | null; parallel?: number | null; n_cpu_moe?: number | null; mlock?: boolean; no_mmap?: boolean; jinja?: boolean | null;
  reasoning_budget?: number | null; temp?: number | null; top_p?: number | null; top_k?: number | null; min_p?: number | null;
  repeat_penalty?: number | null; presence_penalty?: number | null;
};
export type LaunchProfile = { model: string; ctx: number; ngl: number; port: number; extra: string; mmproj: string | null; opts?: LaunchOptions };
export type ModelCard = {
  repo: string | null; url: string | null; source: 'snapshot' | 'saved' | 'huggingface' | null; text: string; license: string | null;
  base_model: string | null; suggested: LaunchOptions; suggested_from: string | null; note: string | null;
};
export const CACHE_TYPES = ['f16', 'bf16', 'f32', 'q8_0', 'q5_1', 'q5_0', 'q4_1', 'q4_0', 'iq4_nl'] as const;
/** Sampling fields: key, label, input step. */
export const SAMPLING: [keyof LaunchOptions, string, string][] = [
  ['temp', 'Temperature', '0.05'], ['top_p', 'Top-p', '0.01'], ['top_k', 'Top-k', '1'], ['min_p', 'Min-p', '0.01'],
  ['repeat_penalty', 'Repeat penalty', '0.01'], ['presence_penalty', 'Presence penalty', '0.1'],
];
export const modelCard = (invoke: NativeInvoke, model: string, refresh = false) => invoke<ModelCard>('local_model_card', { model, refresh });
export const openModelPage = (invoke: NativeInvoke, repo: string) => invoke<void>('local_model_page', { repo });
/** "temperature 0.6 · top-p 0.95 · top-k 20", or '' when the card states none. */
export function suggestedLine(s: LaunchOptions): string {
  const names: Record<string, string> = { temp: 'temperature', top_p: 'top-p', top_k: 'top-k', min_p: 'min-p', repeat_penalty: 'repeat penalty', presence_penalty: 'presence penalty' };
  return SAMPLING.map(([k]) => (s[k] != null ? `${names[k]} ${s[k]}` : null)).filter(Boolean).join(' · ');
}
/** The card's sampling settings over the profile's (others kept). */
export function withSuggested(opts: LaunchOptions | undefined, s: LaunchOptions): LaunchOptions {
  const next: LaunchOptions = { ...(opts ?? {}) };
  for (const [k] of SAMPLING) if (s[k] != null) (next as Record<string, unknown>)[k] = s[k];
  return next;
}
/** Sampling belongs to a model; speed and memory settings carry over to the next one. */
export function withoutSampling(opts: LaunchOptions | undefined): LaunchOptions {
  const next: LaunchOptions = { ...(opts ?? {}) };
  for (const [k] of SAMPLING) delete next[k];
  return next;
}
export type LocalSettings = { model_folders: string[]; engine_folders: string[]; custom_servers: CustomServer[]; hidden_folders: string[]; profiles?: Record<string, LaunchProfile>; link_enabled?: boolean; link_model?: string | null; linked_engines?: LinkedEngine[] };
/** LT6-C: an engine set up outside Bob, started by its own command. */
export type LinkedEngine = {
  name: string; exe: string; args: string[]; cwd: string | null; port: number; health: string;
  env: Record<string, string>; env_remove: string[]; stop_args: string[] | null; source: string | null;
};
export type LinkCandidate = { plugin: string; engine: LinkedEngine | null; note: string | null; linked: boolean; exists: boolean };
export const opendeckScan = (invoke: NativeInvoke) => invoke<LinkCandidate[]>('local_opendeck_scan');
/** Arguments typed on one line: spaces split, double quotes group; backslashes stay (Windows paths). */
export function splitArgs(text: string): string[] {
  const out: string[] = [];
  let cur = '', quoted = false, any = false;
  for (const ch of text) {
    if (ch === '"') { quoted = !quoted; any = true; continue; }
    if (!quoted && /\s/.test(ch)) { if (any) out.push(cur); cur = ''; any = false; continue; }
    cur += ch; any = true;
  }
  if (any) out.push(cur);
  return out;
}
export const joinArgs = (args: string[]) => args.map((a) => (a === '' || /\s/.test(a) ? `"${a}"` : a)).join(' ');
export type TestResult = {
  model: string; engine_kind: EngineKind; engine_label: string; served: string; ok: boolean; at: string; seconds: number;
  reply: string | null; tokens_per_s: number | null; prompt_per_s: number | null; approx: boolean; error: string | null;
};
export type Gpu = { name: string; mem_used_mb: number | null; mem_total_mb: number | null; util: number | null; temp_c: number | null; power_w: number | null; power_limit_w: number | null };
export type EngineMetrics = { tokens_per_s?: number; prompt_per_s?: number; busy?: number; waiting?: number; kv_used?: number; tokens_total?: number };
export type Telemetry = { gpus: Gpu[]; ram_used_gb: number | null; ram_total_gb: number | null; cpu: number | null; engines: { id: string; url: string; metrics: EngineMetrics | null }[]; at: string };
export type LocalSnapshot = { engines: LocalEngine[]; models: LocalModel[]; folders: LocalFolder[]; settings: LocalSettings; tests?: TestResult[]; scanned_at: string };

export const loadSnapshot = (invoke: NativeInvoke) => invoke<LocalSnapshot>('local_snapshot');
export const saveSettings = (invoke: NativeInvoke, settings: LocalSettings) => invoke<LocalSnapshot>('local_settings_save', { settings });
export const startEngine = (invoke: NativeInvoke, id: string, profile?: LaunchProfile) => invoke<LocalSnapshot>('local_engine_start', { id, profile: profile ?? null });
export const stopEngine = (invoke: NativeInvoke, id: string) => invoke<LocalSnapshot>('local_engine_stop', { id });
export const engineLogs = (invoke: NativeInvoke, id: string) => invoke<{ managed: boolean; exit: string | null; lines: string[] }>('local_engine_logs', { id });
export const testModel = (invoke: NativeInvoke, engine: string, served: string, model: string) => invoke<TestResult>('local_model_test', { engine, served, model });
export const readTelemetry = (invoke: NativeInvoke) => invoke<Telemetry>('local_telemetry');

/** LT3: the relay that lets Bob's runtime use the engines on this PC. */
export type LinkStatus = {
  enabled: boolean; running: boolean; ready: boolean; url: string; started_at: string | null; requests: number;
  last_error: string | null; models: { id: string; engine: string }[]; default_model: string | null;
};
export const linkStatus = (invoke: NativeInvoke) => invoke<LinkStatus>('local_link_status');
export const setLink = (invoke: NativeInvoke, enabled: boolean, model: string | null) => invoke<LinkStatus>('local_link_set', { enabled, model });

export function linkState(s: LinkStatus): { tone: 'on' | 'off' | 'warn'; text: string } {
  if (!s.enabled) return { tone: 'off', text: 'Off. Bob uses only the providers in Settings.' };
  if (!s.running) return { tone: 'warn', text: s.last_error ? `Not linked: ${s.last_error}` : 'Waiting for Bob’s runtime to start.' };
  if (!s.models.length) return { tone: 'warn', text: 'Linked, but no model is running. Start one above.' };
  const n = s.models.length;
  return { tone: 'on', text: `Linked · ${n} model${n === 1 ? '' : 's'} available to Bob${s.requests ? ` · ${s.requests} request${s.requests === 1 ? '' : 's'} so far` : ''}` };
}

/** The latest test of a model, any engine. */
export function latestTest(tests: TestResult[] | undefined, model: string): TestResult | null {
  return (tests ?? []).filter((t) => t.model === model).sort((a, b) => b.at.localeCompare(a.at))[0] ?? null;
}

/** An engine that is running and can answer for this model right now, and the id to ask for. */
export function testTarget(m: LocalModel, engines: Map<string, LocalEngine>): { engine: LocalEngine; served: string } | null {
  for (const r of m.runs_in) {
    const e = engines.get(r.engine);
    if (e?.running && r.served_as) return { engine: e, served: r.served_as };
  }
  return null;
}

/** Defaults for starting llama-server with a model. */
export function defaultProfile(m: LocalModel, previous?: LaunchProfile): LaunchProfile {
  if (previous && previous.model === m.id) return previous;
  return { model: m.id, ctx: Math.min(m.context_length ?? 8192, 32768), ngl: 999, port: 0, extra: previous?.extra ?? '', mmproj: null, opts: withoutSampling(previous?.opts) };
}

/** Vision projectors in the same folder as a model. */
export function projectorsFor(m: LocalModel, all: LocalModel[]): LocalModel[] {
  return all.filter((x) => x.role === 'projector' && x.folder && x.folder === m.folder);
}

export function speed(t: TestResult): string {
  if (t.tokens_per_s == null) return '';
  return `${t.approx ? '~' : ''}${t.tokens_per_s >= 10 ? Math.round(t.tokens_per_s) : t.tokens_per_s} tok/s`;
}

export const ENGINE_BLURB: Record<EngineKind, string> = {
  ollama: 'Runs models from its own library. Manages loading for you.',
  lmstudio: 'Desktop app with a built-in server. Loads models from its folder on demand.',
  llamacpp: 'llama-server: runs any GGUF file with the settings you choose.',
  llamaswap: 'Puts several llama-server setups behind one address and swaps them as asked.',
  openai: 'A server on this PC that speaks the OpenAI API.',
  linked: 'Set up outside Bob; Bob starts it with its own command.',
};

export const FOLDER_SOURCE: Record<LocalFolder['source'], string> = {
  lmstudio: 'LM Studio models', huggingface: 'Hugging Face cache', unsloth: 'Unsloth models', bob: 'Bob models', owner: 'Added by you',
};

export const ROLE_LABEL: Record<ModelRole, string> = { chat: 'Chat', embedding: 'Embedding', draft: 'Draft / MTP', projector: 'Vision projector' };

export function formatBytes(n: number): string {
  if (n >= 1e9) return `${(n / 1e9).toFixed(n >= 1e11 ? 0 : 1)} GB`;
  if (n >= 1e6) return `${Math.round(n / 1e6)} MB`;
  return `${Math.max(1, Math.round(n / 1e3))} KB`;
}

export function formatContext(n: number | null): string {
  if (!n) return '';
  if (n >= 1024 * 1024 && n % (1024 * 1024) === 0) return `${n / (1024 * 1024)}M`;
  if (n >= 1000) return `${Math.round(n / 1024)}K`;
  return String(n);
}

export function engineState(e: LocalEngine): { tone: 'on' | 'off' | 'missing'; text: string } {
  if (e.running) return { tone: 'on', text: e.loaded.length ? `Running · ${e.loaded.length} loaded` : 'Running' };
  if (!e.installed) return { tone: 'missing', text: 'Not installed' };
  return { tone: 'off', text: 'Stopped' };
}

/** Models matching the role filter and the search words (name, quant, architecture, folder). */
export function filterModels(models: LocalModel[], role: ModelRole | 'all', search: string): LocalModel[] {
  const words = search.toLowerCase().split(/\s+/).filter(Boolean);
  return models.filter((m) => (role === 'all' || m.role === role)
    && words.every((w) => [m.name, m.quant, m.architecture, m.folder, m.title, m.size_label].some((f) => f?.toLowerCase().includes(w))));
}

/** A short "where" for a model folder: the Hugging Face repo, or the last two folder names. */
export function shortFolder(folder: string | null): string {
  if (!folder) return '';
  const parts = folder.split(/[\\/]+/).filter(Boolean);
  const repo = parts.find((p) => p.startsWith('models--'));
  if (repo) return 'HF ' + repo.slice('models--'.length).split('--').join('/');
  return parts.slice(-2).join('\\');
}

export function emptySettings(): LocalSettings {
  return { model_folders: [], engine_folders: [], custom_servers: [], hidden_folders: [], profiles: {} };
}
