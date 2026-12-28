import type { NativeInvoke } from '../workbench/workbench-client';
import type { LibraryApp } from './library';
import type { PortalClient } from './portal-client';
import type { Scope, ImportPart, ImportResult } from './work-protocol';

type Local = Pick<LibraryApp, 'folder' | 'command' | 'sketch_id' | 'launches'>;
type Locals = Record<string, Record<string, Local>>;
type Destination = Scope & { complete: boolean; shortIds?: boolean };
const object = (x: unknown): x is Record<string, unknown> => !!x && typeof x === 'object' && !Array.isArray(x);

export function scopeKey({ server, person }: Scope) {
  if (!server?.trim() || !person?.trim()) throw new Error('Choose a server and sign in first.');
  return JSON.stringify([server, person]);
}
export async function shortId(text: string) {
  // Chat action identifiers can exceed the import limit. Derive a stable
  // UUID for retries of this exact saved message and action.
  const bytes = new Uint8Array(await crypto.subtle.digest('SHA-256', new TextEncoder().encode(text)));
  bytes[6] = (bytes[6] & 15) | 0x80;
  bytes[8] = (bytes[8] & 63) | 128;
  const hex = Array.from(bytes.slice(0, 16), (x) => x.toString(16).padStart(2, '0')).join('');
  return [hex.slice(0, 8), hex.slice(8, 12), hex.slice(12, 16), hex.slice(16, 20), hex.slice(20)].join('-');
}
function localFields(row: Record<string, unknown>): Local {
  return {
    command: typeof row.command === 'string' ? row.command : '',
    folder: typeof row.folder === 'string' ? row.folder : '',
    sketch_id: typeof row.sketch_id === 'string' ? row.sketch_id : null,
    launches: typeof row.launches === 'number' ? row.launches : 0,
  };
}
function forServer(row: unknown) {
  if (!object(row)) return null;
  const { id, name, kind, status, summary, project_id, launch, last_launched, created_at } = row;
  // move_in reads bool(command). The executable text never leaves this PC.
  return { id, name, kind, status, summary, project_id, launch, last_launched, created_at, command: !!localFields(row).command };
}
const size = (v: unknown) => new TextEncoder().encode(JSON.stringify(v)).length;
const limit = 200 * 1024;

export function importParts(device: string, zone: string, calendar: unknown[], board: object | null, library: unknown[]) {
  const parts: ImportPart[] = [];
  for (const key of ['calendar', 'library'] as const) {
    let rows: unknown[] = [];
    const overhead = size({ device, zone, [key]: [] });
    let used = overhead;
    for (const original of key === 'library' ? library : calendar) {
      const row = key === 'library' ? forServer(original) : original;
      const bytes = size(row);
      if (overhead + bytes > limit) throw new Error('One entry is too large to move. Your files are still here.');
      if (used + bytes + 1 > limit && rows.length) {
        parts.push({ device, zone, [key]: rows });
        rows = [];
        used = overhead;
      }
      used += bytes + (rows.length ? 1 : 0);
      rows.push(row);
    }
    if (rows.length) parts.push({ device, zone, [key]: rows });
  }
  if (board) {
    const part = { device, zone, board };
    if (size(part) > limit) throw new Error('The board is too large to move. Your files are still here.');
    parts.push(part);
  }
  return parts;
}

// Serialize first-use claims and updates to the two shared local files, even
// when the view changes accounts while a move is in progress.
let pending = Promise.resolve();
function exclusive<T>(operation: () => Promise<T>) {
  const next = pending.then(operation);
  pending = next.then(() => {}, () => {});
  return next;
}

export function workFiles(invoke: NativeInvoke, scope: Scope) {
  const key = scopeKey(scope);
  const { server, person } = scope;
  async function load(name: string): Promise<unknown> {
    try { return JSON.parse(await invoke<string>('store_load', { name })); }
    catch { throw new Error('A saved file could not be read. Your files are still here.'); }
  }
  const save = (name: string, value: unknown) => invoke<string>('store_save', { name, data: JSON.stringify(value) });
  async function locals() {
    const all = await load('library-local') ?? {};
    if (!object(all) || Object.values(all).some(rows => !object(rows))) throw new Error('The saved launch details could not be read.');
    return all as Locals;
  }
  async function move(client: Pick<PortalClient, 'workImport'>, offers: readonly string[], device: string, zone: string, manual: boolean) {
    if (!offers.includes('work.import')) return { state: 'legacy' } as const;
    const destinations = await load('moved') ?? [];
    if (!Array.isArray(destinations) || !destinations.every(d => object(d) && typeof d.server === 'string' &&
        typeof d.person === 'string' && typeof d.complete === 'boolean')) {
      throw new Error('The record of earlier moves could not be read.');
    }
    let target = (destinations as Destination[]).find(d => scopeKey(d) === key);
    const repair = target?.complete;
    if (repair && target?.shortIds) return { state: 'already' } as const;
    if (!target && destinations.length && !manual) return { state: 'offer', label: 'Move my calendar here' } as const;
    const calendar = await load('calendar') ?? [], library = repair ? [] : await load('library') ?? [], board = repair ? null : await load('board');
    if (!Array.isArray(calendar) || !Array.isArray(library) || (board !== null && (!object(board) ||
        ('columns' in board && !object(board.columns)) || (board.order != null && !Array.isArray(board.order))))) {
      throw new Error('A saved calendar, board or library could not be read. Your files are still here.');
    }
    // Older completed moves skipped long action IDs. Replay just these rows,
    // leaving the backup and every other sign-in's claim alone.
    const rows: unknown[] = [];
    for (const row of calendar) {
      if (object(row) && typeof row.id === 'string' && Array.from(row.id).length > 80)
        rows.push({ ...row, id: await shortId(row.id) });
      else if (!repair) rows.push(row);
    }
    const parts = importParts(device, zone, rows, board && { ...board, order: board.order ?? [] }, library);
    const all: Locals = repair ? {} : await locals();
    if (!target) {
      target = { server, person, complete: false };
      destinations.push(target);
      // Claim before the first send. A crash cannot turn a different sign-in
      // into the automatic destination. Replaying whole parts is idempotent.
      await save('moved', destinations);
    }
    const result: ImportResult = { moved: { calendar: 0, board: 0, library: 0 }, kept: [], skipped: [] };
    for (const part of parts) {
      const reply = await client.workImport(part);
      for (const k of ['calendar', 'library', 'board'] as const) result.moved[k] += reply.moved[k];
      result.kept.push(...reply.kept);
      result.skipped.push(...reply.skipped);
    }
    const aliases = new Map(result.kept.filter(x => x.kind === 'app' && x.same_as).map(x => [x.id, x.same_as!]));
    const local = new Map<string, Local>();
    for (const row of library) {
      if (!object(row) || typeof row.id !== 'string' || !row.id || Array.from(row.id).length > 80) continue;
      const id = aliases.get(row.id) ?? row.id;
      if (!local.has(id)) local.set(id, localFields(row));
    }
    if (local.size) {
      all[key] = { ...Object.fromEntries(local), ...all[key] };
      await save('library-local', all);
    }
    target.complete = target.shortIds = true;
    await save('moved', destinations);
    if (repair && !parts.length) return { state: 'already' } as const;
    return { state: 'moved', result } as const;
  }
  type MoveArgs = [client: Pick<PortalClient, 'workImport'>, offers: readonly string[], device: string, zone: string];
  return {
    firstUse: (...args: MoveArgs) => exclusive(() => move(...args, false)),
    moveHere: (...args: MoveArgs) => exclusive(() => move(...args, true)),
    library: async () => (await locals())[key] ?? {},
    saveLaunch: (id: string, fields: Local) => exclusive(async () => {
      const all = await locals();
      all[key] = { ...all[key], [id]: localFields(fields) };
      await save('library-local', all);
    }),
  };
}
