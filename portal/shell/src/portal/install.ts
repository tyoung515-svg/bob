import type { NativeInvoke } from '../workbench/workbench-client';

/** LT5: BoB installs llama.cpp from its official releases; Ollama and LM Studio get their download pages. */
export type InstallAsset = { name: string; url: string; size: number; sha256: string };
export type Flavour = { id: string; label: string; assets: InstallAsset[]; size: number };
export type EngineOffer = { tag: string; published_at: string; flavours: Flavour[]; recommended: string | null; installed: string[] };
export type InstallStage = 'downloading' | 'checking' | 'unpacking' | 'done' | 'failed' | 'cancelled';
export type InstallProgress = {
  tag: string; flavour: string; stage: InstallStage; file: string | null; done_bytes: number; total_bytes: number; path: string | null; error: string | null;
};

export const engineOffer = (invoke: NativeInvoke) => invoke<EngineOffer>('local_engine_offer');
export const installEngine = (invoke: NativeInvoke, tag: string, flavour: string) => invoke<InstallProgress>('local_engine_install', { tag, flavour });
export const installStatus = (invoke: NativeInvoke) => invoke<InstallProgress | null>('local_engine_install_status');
export const cancelInstall = (invoke: NativeInvoke) => invoke<InstallProgress | null>('local_engine_install_cancel');
export const openDownloadPage = (invoke: NativeInvoke, kind: 'ollama' | 'lmstudio') => invoke<void>('local_engine_download_page', { kind });

export const busy = (p: InstallProgress | null) => !!p && ['downloading', 'checking', 'unpacking'].includes(p.stage);

export function progressText(p: InstallProgress): string {
  const mb = (n: number) => `${Math.round(n / 1e6)} MB`;
  switch (p.stage) {
    case 'downloading': return `Downloading ${p.file ?? ''} · ${mb(p.done_bytes)} of ${mb(p.total_bytes)}`;
    case 'checking': return `Checking ${p.file ?? 'the download'} against GitHub's published digest…`;
    case 'unpacking': return 'Unpacking…';
    case 'done': return `Installed llama.cpp ${p.tag} (${p.flavour}). It shows in Engines after a rescan.`;
    case 'cancelled': return 'Cancelled. Nothing was installed.';
    default: return `Not installed: ${p.error ?? 'unknown error'}`;
  }
}

export function percent(p: InstallProgress): number {
  return p.total_bytes ? Math.min(100, Math.round((p.done_bytes / p.total_bytes) * 100)) : 0;
}
