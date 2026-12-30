import { portalMessage } from './portal-protocol';
import type { NativeInvoke } from '../workbench/workbench-client';
import type { ServerRoot, ServerEntry, ServerFileChunk } from './portal-protocol';

// PC commands stay local; owner server reads use only opaque registered roots.

export type IdeEntry = { name: string; path: string; dir: boolean; size: number };
/** `stamp` tells one text from another, `seen` is size and time of the file. */
export type IdeFile = { path: string; content: string; binary: boolean; too_large: boolean; stamp: string; seen: string };
/** `disk` null: the file is no longer there. */
export type IdeDisk = { path: string; disk: IdeFile | null };
export type IdeSaved = { saved: boolean; disk: IdeFile | null };
export type IdeGit = { repo: boolean; branch: string; changes: Record<string, string>; top: string; root: string; prefix: string };
export type TermFrame = { id: string; data: string | null; exit: boolean };

export const TERM_EVENT = 'ide://term';

export function createIdeClient(invoke: NativeInvoke) {
  return {
    serverRoots: () => invoke<{ items: ServerRoot[] }>('portal_files_roots'),
    serverList: (attachment_id: string, path = '', cursor?: string) =>
      invoke<{ items: ServerEntry[]; next_cursor: string | null }>('portal_files_list', { attachment_id, path, ...(cursor ? { cursor } : {}) }),
    serverRead: (attachment_id: string, path: string, offset = 0, max_bytes = 65536) =>
      invoke<ServerFileChunk>('portal_files_read', { attachment_id, path, offset, max_bytes }),
    pickFolder: () => invoke<string | null>('ide_pick_folder'),
    listDir: (path: string) => invoke<IdeEntry[]>('ide_list_dir', { path }),
    readFile: (path: string) => invoke<IdeFile>('ide_read_file', { path }),
    /** Writes only over the text with this stamp (null: over no file), else answers what is there. */
    writeFile: (path: string, content: string, known: string | null) => invoke<IdeSaved>('ide_write_file', { path, content, known }),
    filesChanged: (files: { path: string; stamp: string; seen: string }[]) => invoke<IdeDisk[]>('ide_files_changed', { files }),
    gitStatus: (root: string) => invoke<IdeGit>('ide_git_status', { root }),
    gitHead: (path: string) => invoke<string | null>('ide_git_head', { path }),
    termOpen: (cwd: string, cols: number, rows: number) => invoke<string>('ide_term_open', { cwd, cols, rows }),
    termWrite: (id: string, data: string) => invoke<null>('ide_term_write', { id, data }),
    termResize: (id: string, cols: number, rows: number) => invoke<null>('ide_term_resize', { id, cols, rows }),
    termClose: (id: string) => invoke<null>('ide_term_close', { id }),
  };
}

export type IdeClient = ReturnType<typeof createIdeClient>;

/** Join bytes before decoding: UTF-8 codepoints may straddle base64 chunks. */
export async function readServerText(client: IdeClient, attachment: string, path: string, isCurrent = () => true) {
  const chunks: Uint8Array[] = [];
  let offset = 0;
  let revision: string | undefined;
  const cap = 4 * 1024 * 1024;
  for (;;) {
    if (!isCurrent()) throw new Error('Connection changed');
    const page = await client.serverRead(attachment, path, offset, 65536);
    if (!isCurrent()) throw new Error('Connection changed');
    if (revision !== undefined && revision !== page.revision) throw new Error('Server file changed during reading. Reopen it to retry.');
    revision = page.revision;
    const bytes = page.encoding === 'base64'
      ? Uint8Array.from(atob(page.content), (char) => char.charCodeAt(0))
      : new TextEncoder().encode(page.content);
    if (offset + bytes.length > cap) throw new Error('Server file is larger than the 4 MB editor limit.');
    chunks.push(bytes);
    const next = offset + bytes.length;
    if (!page.truncated) {
      const joined = new Uint8Array(next);
      let at = 0;
      for (const chunk of chunks) { joined.set(chunk, at); at += chunk.length; }
      if (joined.includes(0)) throw new Error('Binary server file — not opened in the editor.');
      try { return { content: new TextDecoder('utf-8', { fatal: true }).decode(joined), revision }; }
      catch { throw new Error('Binary server file — not opened in the editor.'); }
    }
    if (next <= offset || page.next_offset !== next) throw new Error('Invalid server file offset.');
    offset = next;
  }
}

export function errorText(error: unknown): string {
  return portalMessage(error);
}

/** Windows writes paths with "\\", and so do the names from there. On Linux "\\" is a letter like any other. */
const windowsPath = (path: string) => /^[A-Za-z]:([\\/]|$)|^\\\\/.test(path);
export function slashes(path: string): string {
  return windowsPath(path) ? path.replace(/\\/g, '/') : path;
}
export function baseName(path: string): string {
  return slashes(path).replace(/\/+$/, '').split('/').pop() || path;
}
/** A typed folder without the last slash; the top of a drive keeps it. */
export function folderPath(typed: string): string {
  const path = typed.trim(), cut = path.replace(windowsPath(path) ? /[\\/]+$/ : /\/+$/, '');
  return /^[A-Za-z]:$/.test(cut) ? cut + '\\' : cut || '/';
}
/** The letter beside a changed file. Git names it from the top of the project, with "/" on every system. */
export function gitMark(git: IdeGit | null, path: string): string | null {
  if (!git?.repo) return null;
  const top = slashes(git.root).replace(/\/+$/, '') + '/', file = slashes(path);
  if (!file.startsWith(top)) return null;
  const code = git.changes[git.prefix + file.slice(top.length)];
  if (!code) return null;
  return code.includes('?') ? 'U' : code.trim().slice(0, 1) || 'M';
}
