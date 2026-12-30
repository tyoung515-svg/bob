// What each reply of a chat did to the files, and the way back. The server keeps this record and words it.
// For folders on this PC the lines and the way back lie in this PC's own receipts.
import { createContext, useContext, useEffect, useMemo, useSyncExternalStore } from 'react';
import type { PortalClient } from './portal-client';
import type { PcQueue, Receipt } from './PcAccess';
import type { BuilderApprovalResult } from './portal-protocol';
import { isTransportFault, portalMessage, toPortalError } from './portal-protocol';

export type ChangedFile = {
  n: number; path: string; from: string | null; what: 'changed' | 'new' | 'deleted' | 'moved'; type: 'text' | 'picture' | 'other';
  added: number | null; removed: number | null; by: 'bob' | 'command'; state: 'changed' | 'undone' | 'stays' | 'not_kept'; text: string;
  /** A folder on a PC: the step there. */
  step?: string;
  /** Known on this PC: every step that wrote the file, oldest first, and its lines. */
  steps?: string[]; diff?: string; /** A command of the same reply changed it too. */ mixed?: boolean; /** The lines are only the beginning. */ cut?: boolean;
};
export type ReplyRecord = {
  id: string; reply: string; at: number; where: 'server' | 'pc'; running: boolean;
  state: 'changed' | 'partly_undone' | 'undone' | 'nothing_kept' | 'too_old' | 'unknown';
  line: string; count: number; added: number | null; removed: number | null; undo: string | null; back: string | null;
  /** Everything as it was before this reply, also what others changed since. */
  before: string | null;
  why_not: string; notes: string[]; files: ChangedFile[]; more: number;
  /** Made from the receipts of this PC. */
  here?: boolean;
  /** An Undo or "Bring it back" is under way. */
  pressing?: boolean;
};
type ChangesList = { conversation_id: string; revision: string; replies: ReplyRecord[]; more: number };
type Side = { mime: string; size: number; data: string };
export type FileLines = { diff: string; cut: boolean; text: string; before?: Side; after?: Side };
/** What going back would take besides Bob's own work: the server's words, and whether there is anything. */
export type Before = { lines: string[]; others: boolean };
export type Said = { text: string; bad: boolean };

const text = (value: unknown) => typeof value === 'string' ? value : '';
const count = (value: unknown) => typeof value === 'number' && Number.isSafeInteger(value) && value >= 0 ? value : null;
const id = (value: unknown, start = '') => typeof value === 'string' && value.startsWith(start) && /^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$/.test(value) ? value : null;
const one = <T extends string>(value: unknown, known: readonly T[], other: T) => known.includes(value as T) ? value as T : other;
const rows = (value: unknown) => (Array.isArray(value) ? value : []).filter((row): row is Record<string, unknown> => !!row && typeof row === 'object');

function readFile(row: Record<string, unknown>): ChangedFile[] {
  const n = count(row.n), path = text(row.path);
  if (n === null || !path) return [];
  return [{ n, path, from: text(row.from) || null, what: one(row.what, ['changed', 'new', 'deleted', 'moved'], 'changed'), type: one(row.type, ['text', 'picture', 'other'], 'other'),
    added: count(row.added), removed: count(row.removed), by: one(row.by, ['bob', 'command'], 'bob'), state: one(row.state, ['changed', 'undone', 'stays', 'not_kept'], 'changed'),
    text: text(row.text), ...(id(row.step) ? { step: text(row.step) } : {}) }];
}
function readReply(row: Record<string, unknown>): ReplyRecord[] {
  const key = id(row.id), line = text(row.line);
  if (!key || !line) return [];
  return [{ id: key, reply: text(row.reply), at: typeof row.at === 'number' ? row.at : 0, where: one(row.where, ['server', 'pc'], 'server'), running: row.running === true,
    state: one(row.state, ['changed', 'partly_undone', 'undone', 'nothing_kept', 'too_old', 'unknown'], 'unknown'), line, count: count(row.count) ?? 0,
    added: count(row.added), removed: count(row.removed), undo: id(row.undo, 'undo-'), back: id(row.back, 'back-'), before: id(row.before, 'before-'),
    why_not: text(row.why_not), notes: Array.isArray(row.notes) ? row.notes.filter((note): note is string => typeof note === 'string') : [],
    files: rows(row.files).flatMap(readFile), more: count(row.more) ?? 0, ...(row.pressing === true ? { pressing: true } : {}) }];
}
export function readChanges(value: unknown, conversation: string): ChangesList {
  const row = value as Record<string, unknown> | null;
  if (!row || row.schema_version !== 1 || row.conversation_id !== conversation || !['changes', 'change'].includes(text(row.kind)) || !Array.isArray(row.replies))
    throw new Error('Bob sent a list of changes that this app cannot read.');
  return { conversation_id: conversation, revision: String(row.revision ?? ''), replies: rows(row.replies).flatMap(readReply), more: count(row.more) ?? 0 };
}
const picture = (value: unknown): Side | undefined => {
  const row = value as Record<string, unknown> | null;
  return row && /^image\/(png|jpeg|gif|webp|svg\+xml)$/.test(text(row.mime)) && /^[A-Za-z0-9+/=]+$/.test(text(row.data)) ? { mime: text(row.mime), size: count(row.size) ?? 0, data: text(row.data) } : undefined;
};

/** The steps after which files can be different. */
export const changesFiles = (tool: string) => /^(fs_(write|edit|delete|move)|shell_run|checkpoint_restore)$/.test(tool);
export const lookAgain = (conversation: string, end = false) => window.dispatchEvent(new CustomEvent('bob-changes', { detail: { conversation_id: conversation, end } }));
const GAP = 2000;
const NO_ANSWER = 'Bob did not answer, so it is not known whether this was done. Look at the files, or press again.';
/** The person's own yes, asked for once after signing in. */
export type OwnerRun = <T>(operation: string, resource: Record<string, string>, action: () => Promise<T>) => Promise<T>;

export class ChangesStore {
  list: ChangesList | null = null;
  /** Not yet known, or whether this Bob keeps such a record of this chat. Without one the app looks as before. */
  offered?: boolean;
  error = '';
  /** The id that was pressed and has no answer yet. */
  busy = '';
  said = new Map<string, Said>();
  version = 0;
  /** Another number: what was looked up can be out of date. The old words stay until the new ones are here. */
  fresh = 0;
  private asked = new Set<string>();
  private checked = new Map<string, ReplyRecord>();
  private texts = new Map<string, FileLines | string>();
  private keys = new Map<string, string>();
  private listeners = new Set<() => void>();
  private timer?: ReturnType<typeof setTimeout>;
  private flight?: Promise<void>;
  private last = -GAP;
  private stale = false;
  constructor(private client: PortalClient, readonly conversation: string) {}
  private forget() { this.fresh++; this.asked.clear(); }
  private emit() { this.version++; for (const listener of this.listeners) listener(); }
  subscribe = (listener: () => void) => {
    this.listeners.add(listener);
    if (this.listeners.size === 1) {
      window.addEventListener('bob-changes', this.heard);
      window.addEventListener('bob-builder-changed', this.heard);
      window.addEventListener('focus', this.back);
      document.addEventListener('visibilitychange', this.back);
    }
    return () => {
      this.listeners.delete(listener);
      if (this.listeners.size) return;
      clearTimeout(this.timer); this.timer = undefined;
      window.removeEventListener('bob-changes', this.heard);
      window.removeEventListener('bob-builder-changed', this.heard);
      window.removeEventListener('focus', this.back);
      document.removeEventListener('visibilitychange', this.back);
    };
  };
  private heard = (event: Event) => {
    const about = (event as CustomEvent<{ conversation_id?: string; end?: boolean }>).detail;
    if (!about?.conversation_id || about.conversation_id === this.conversation) this.look(about?.end);
  };
  private back = () => { if (document.visibilityState !== 'hidden' && (this.stale || this.error || this.list)) { this.forget(); this.emit(); this.look(); } };
  /** Read the list again, at most every two seconds. A Bob without a record is asked again only when a reply has ended. */
  look = (end = false) => {
    if (this.offered === false && !end) return;
    if (document.visibilityState === 'hidden' && !end) { this.stale = true; return; }
    if (this.timer || !this.listeners.size) return;
    this.timer = setTimeout(() => { this.timer = undefined; void this.read(); }, Math.max(0, this.last + GAP - Date.now()));
  };
  async read(): Promise<void> {
    // An answer that is on its way can be older than what made us ask.
    while (this.flight) await this.flight;
    this.last = Date.now(); this.stale = false;
    this.flight = (async () => {
      try {
        const next = readChanges(await this.client.builderApprovalGet('changes-' + this.conversation), this.conversation);
        if (!next.revision || next.revision !== this.list?.revision) this.forget();
        this.list = next; this.offered = true; this.error = '';
      } catch (e) {
        const fault = toPortalError(e);
        if (['approval_not_found', 'not_found', 'gateway_http_404', 'forbidden', 'gateway_http_403', 'operation_unavailable', 'client_upgrade_required'].includes(fault.code)) {
          this.offered = false; this.list = null; this.error = '';
        } else this.error = portalMessage(e);
      } finally { this.flight = undefined; this.emit(); }
    })();
    return this.flight;
  }
  replies = (reply: string) => reply ? this.list?.replies.filter(row => row.reply === reply) ?? [] : [];
  reply = (key?: string) => {
    const row = this.list?.replies.find(row => row.id === key), more = this.checked.get(key ?? '');
    // The list is newer. Of the look at the disk it needs the words about each file, and the files it left out.
    return row && more ? { ...row, notes: more.running === row.running ? more.notes : row.notes, more: more.more, files: more.files.map(file => { const now = row.files.find(f => f.n === file.n); return now ? { ...file, state: now.state, text: now.state === file.state ? file.text : now.text } : file; }) } : more ?? row;
  };
  /** All files of one reply, looked up on the disk: what changed there since. */
  async check(key: string) {
    const asked = 'change-' + key;
    if (this.asked.has(asked)) return;
    this.asked.add(asked);
    try {
      const { replies: [row] } = readChanges(await this.client.builderApprovalGet(asked), this.conversation);
      if (row?.id === key) { this.checked.set(key, row); this.emit(); }
    } catch { /* The list has the same files, without what happened since. */ }
  }
  lines = (key: string, n: number) => this.texts.get(key + '-' + n);
  async readLines(key: string, n: number) {
    const slot = key + '-' + n;
    if (this.asked.has(slot)) return;
    this.asked.add(slot);
    try {
      const row = await this.client.builderApprovalGet('lines-' + slot) as unknown as Record<string, unknown>;
      if (row?.kind !== 'change_lines') throw new Error('Bob sent lines that this app cannot read.');
      this.texts.set(slot, { diff: text(row.diff), cut: row.cut === true, text: text(row.text), before: picture(row.before), after: picture(row.after) });
    } catch (e) {
      const { code } = toPortalError(e);
      this.texts.set(slot, /404|not_found/.test(code) ? 'These lines are no longer kept.' : portalMessage(e, 'The lines could not be read.'));
    }
    this.emit();
  }
  /** What "Go back" would take that Bob did not surely make. */
  async before(key: string): Promise<Before> {
    const row = await this.client.builderApprovalGet(key) as unknown as Record<string, unknown>;
    if (row?.kind !== 'before') throw new Error('Bob did not say what this would change.');
    const named = (value: unknown) => Array.isArray(value) ? value.filter((name): name is string => typeof name === 'string') : [];
    const names = named(row.names), all = Math.max(count(row.count) ?? 0, names.length), command = row.command as Record<string, unknown> | undefined;
    const lines = named((row.display as Record<string, unknown> | undefined)?.lines);
    if (all && !lines.length) lines.push(`These changed since, and that goes too: ${names.join(', ')}${all > names.length ? ` and ${all - names.length} more` : ''}.`);
    return { lines, others: all > 0 || !!count(command?.count) };
  }
  private async send(key: string, run: OwnerRun): Promise<Said & { done: boolean; stays?: boolean }> {
    // A new press has a new key. Only a press without an answer is sent once more as it was.
    const request = this.keys.get(key) ?? crypto.randomUUID();
    this.keys.set(key, request);
    try {
      const { result, execution_state } = await run<BuilderApprovalResult>('builder.approve', { approval_id: key }, () => this.client.builderApprove(key, 'allow_once', request));
      this.keys.delete(key);
      const done = execution_state === 'completed';
      return { done, bad: !done, text: text(result?.detail) || (done ? 'Done.' : 'This could not be done.'), stays: rows((result as { files?: unknown } | undefined)?.files).some(file => file.state === 'stays') };
    } catch (e) {
      const fault = toPortalError(e);
      // Thousands of files take longer than one question to Bob. As long as he says that he is at it, wait; then ask for the answer.
      if (isTransportFault(fault)) return await this.waited(key) ? this.send(key, run) : { done: false, bad: true, text: NO_ANSWER };
      this.keys.delete(key);
      if (fault.code === 'owner_cancelled') return { done: false, bad: false, text: '' };
      return { done: false, bad: true, text: /404|not_found/.test(fault.code) ? 'This is no longer kept. Nothing was changed.' : portalMessage(e) };
    }
  }
  /** Whether Bob was at this press and is done now. */
  private async waited(key: string) {
    const about = key.replace(/^(undo|back|before)-/, ''), end = Date.now() + 30 * 60_000;
    for (let seen = false; Date.now() < end; await new Promise(done => setTimeout(done, GAP))) {
      await this.read();
      const row = this.list?.replies.find(row => about.startsWith(row.id));
      if (this.error || !row?.pressing) return seen && !this.error;
      seen = true;
    }
    return false;
  }
  private async work(key: string, about: string, act: () => Promise<Said>) {
    if (this.busy) return;
    this.busy = key; this.said.delete(about); this.emit();
    const said = await act();
    if (said.text) this.said.set(about, said);
    this.forget();
    this.busy = ''; this.emit();
    window.dispatchEvent(new CustomEvent('bob-files-back'));  // An open page of this project can be older now.
    await this.read();
  }
  /** Undo and "Bring it back", of a reply or of one file. Bob's own words say what became of it. */
  press = (key: string, about: string, run: OwnerRun) => this.work(key, about, () => this.send(key, run));
  /** The replies that "Go back" to the time before this one takes back, the newest first. */
  since(target: ReplyRecord) {
    const all = this.list?.replies.filter(row => row.where === 'server') ?? [];
    return all.slice(0, all.findIndex(row => row.id === target.id) + 1);
  }
  /** One after the other, so that no later reply is in the way. Files that others changed stay. */
  takeBack = (target: ReplyRecord, run: OwnerRun) => this.work('keep ' + target.id, 'versions', async () => {
    let done = 0, without = 0;
    const stay: string[] = [], replies = () => `${done} ${done === 1 ? 'reply is' : 'replies are'} taken back.`;
    for (const row of this.since(target).filter(row => row.state !== 'undone')) {
      if (!row.undo && !row.running && row.state !== 'unknown') { without++; continue; }
      const said = row.undo ? await this.send(row.undo, run) : { done: false, bad: true, text: row.why_not || row.line };
      if (!said.done) return { bad: true, text: done ? `${replies()} Then it stopped: ${said.text || 'you did not confirm.'}` : said.text };
      done++;
      if ('stays' in said && said.stays) stay.push(said.text);
    }
    return { bad: false, text: [replies(), without && `${without} ${without === 1 ? 'has' : 'have'} no way back.`, ...stay.slice(0, 3)].filter(Boolean).join(' ') };
  });
}

// ---- folders on this PC -------------------------------------------------------------------

const SLASH = /[\\/]/;
/** The lines of one step without the names above them. The window gets only the beginning of a long one. */
const CUT = /\n\[(?:\.\.\.|diff truncated)\]\n?$/, linesOf = (diff?: string) => (diff ?? '').replace(/^--- .*\n\+\+\+ .*\n/, '').replace(CUT, '').replace(/\n$/, '');
const isPicture = (path: string) => /\.(png|jpe?g|gif|webp|svg|bmp|ico)$/i.test(path);
/** Bob deletes on a PC only into the Recycle Bin. */
const inBin = (file: ChangedFile) => file.what === 'deleted' && file.by === 'bob' && !file.mixed, IN_BIN = 'It is in the Recycle Bin. You can put it back from there.';
/** The changes of one reply on this PC, in the form of the server's record. Oldest step first. */
export function pcRecord(steps: [string, Receipt][], base?: ReplyRecord): ReplyRecord | null {
  const files: ChangedFile[] = [], at = new Map<string, ChangedFile>();
  let more = 0;
  const add = (row: Omit<ChangedFile, 'n' | 'type' | 'added' | 'removed'>) => { const file: ChangedFile = { ...row, n: files.length, type: isPicture(row.path) ? 'picture' : row.diff ? 'text' : 'other', added: null, removed: null }; files.push(file); return file; };
  const count = (file: ChangedFile, row?: { added?: number; removed?: number }, diff = '') => {
    if (typeof row?.added !== 'number' && !diff) return;
    const lines = diff.split('\n'), tally = (sign: string) => lines.filter(line => line.startsWith(sign) && !line.startsWith(sign.repeat(3))).length;
    file.added = (file.added ?? 0) + (row?.added ?? tally('+')); file.removed = (file.removed ?? 0) + (row?.removed ?? tally('-'));
  };
  // The same file by Bob's own step and by a command is one file. What the command did to it stays.
  const mix = (file: ChangedFile) => { file.mixed = true; file.text = 'A command changed this file too, and Bob cannot undo that part on a PC.'; };
  for (const [step, r] of steps) {
    const changed = (r.changed ?? []).filter(row => typeof row?.path === 'string');
    const state = r.undo === 'done' ? 'undone' : r.undo === 'possible' ? 'changed' : 'not_kept';
    if (r.operation === 'pc.run') {
      for (const row of changed) {
        const old = at.get(row.path);
        if (old?.by === 'bob') { mix(old); if (row.what === 'deleted') old.what = 'deleted'; }
        else if (!old) at.set(row.path, add({ path: row.path, from: null, what: one(row.what, ['changed', 'new', 'deleted'], 'changed'), by: 'command', state: 'changed', text: 'Changed by a command on the PC. Bob cannot undo this.' }));
      }
      more += Math.max(0, (r.changed_total ?? 0) - changed.length);
    } else if (r.status === 'done' && ['pc.write', 'pc.edit'].includes(r.operation ?? '') && r.path) {
      const old = at.get(r.path) ?? at.get(changed[0]?.path ?? '');
      if (old?.by === 'command') {
        Object.assign(old, { by: 'bob', state, step, steps: [step], diff: linesOf(r.diff), cut: CUT.test(r.diff ?? ''), type: isPicture(r.path) ? 'picture' : r.diff ? 'text' : 'other' });
        mix(old); at.set(r.path, old); count(old, changed[0], r.diff);
      } else if (old) {
        old.steps!.push(step);
        old.diff = [old.diff, linesOf(r.diff)].filter(Boolean).join('\n'); old.cut ||= CUT.test(r.diff ?? '');
        count(old, changed[0], r.diff);
        if (old.state !== state) old.state = old.state === 'changed' || state === 'changed' ? 'changed' : state;
      } else {
        const file = add({ path: r.path, from: null, what: one(changed[0]?.what, ['new'], 'changed'), by: 'bob', state, text: '', step, steps: [step], diff: linesOf(r.diff), cut: CUT.test(r.diff ?? '') });
        at.set(r.path, file); if (changed[0]) at.set(changed[0].path, file); count(file, changed[0], r.diff);
      }
    } else if (r.operation === 'pc.files' && (r.done ?? 1) > 0 && ['done', 'stopped', 'failed'].includes(r.status)) {
      const action = String(r.request_args?.action), what = action === 'delete' ? 'deleted' : action === 'copy' ? 'new' : 'moved';
      const named: { path: string; from?: string; folder?: boolean }[] = changed.length ? changed : ((r.request_args?.paths ?? [r.request_args?.list]) as unknown[]).filter((path): path is string => typeof path === 'string').map(path => ({ path }));
      for (const row of named) add({ path: row.path, from: row.from ?? null, what, by: 'bob', state, text: row.folder ? 'A folder, with all that is in it.' : '', step, steps: [step] });
      more += Math.max(0, (r.changed_total ?? 0) - named.length);
    }
  }
  if (!files.length) return null;
  for (const file of files) {
    const more = file.state === 'undone' ? file.mixed ? "Bob's own part is taken back." : 'Taken back.' : file.state !== 'not_kept' ? ''
      : inBin(file) ? IN_BIN : 'No copy of the old file was kept, so Bob cannot undo this.';
    file.text = [file.text, more].filter(Boolean).join(' ');
  }
  const bobs = files.filter(file => file.by === 'bob'), binned = files.some(inBin), whole = files.every(file => file.state === 'undone' && !file.mixed), undone = bobs.filter(file => file.state === 'undone').length, open = bobs.filter(file => file.state === 'changed').length;
  const total = files.length + more, sum = (key: 'added' | 'removed') => files.some(file => file[key] !== null) ? files.reduce((n, file) => n + (file[key] ?? 0), 0) : null;
  const state = undone && open ? 'partly_undone' : undone ? 'undone' : open ? 'changed' : 'nothing_kept', times = steps.map(([, r]) => r.time_ms ?? (r.time ?? 0) * 1000);
  return { id: base?.id ?? 'here-' + steps[0][0], reply: base?.reply ?? '', at: base?.at ?? Math.max(...times) / 1000, where: 'pc', here: true, running: false, state, count: total,
    line: `${total} ${total === 1 ? 'file' : 'files'} changed on this PC${undone ? whole ? ', taken back' : `, ${undone} taken back${files.some(file => file.mixed && file.state === 'undone') ? ' in part' : ''}` : ''}`,
    added: sum('added'), removed: sum('removed'), undo: null, back: null, before: null, why_not: open || undone ? '' : binned ? '' : 'Bob cannot undo this on this PC.',
    notes: [bobs.length && files.some(file => file.by === 'command' || file.mixed) && 'What a command changed stays: Bob cannot undo that on a PC.',
      binned && 'What Bob deleted is in the Recycle Bin. Undo does not bring it back, but you can put it back from there.'].filter((note): note is string => !!note), files, more };
}
/** The steps an Undo has to take back, newest first. */
export const wayBack = (files: ChangedFile[], outcomes: PcQueue['outcomes']) => {
  const all = [...new Set(files.flatMap(file => file.steps ?? []))].filter(step => outcomes[step]?.undo === 'possible');
  const at = (step: string) => outcomes[step].time_ms ?? (outcomes[step].time ?? 0) * 1000;
  return all.sort((a, b) => at(b) - at(a));
};
export const fileName = (path: string) => path.split(SLASH).filter(Boolean).pop() ?? path;
export const folderOf = (path: string) => { const at = path.slice(0, path.length - fileName(path).length); return at.length > 1 ? at.replace(/[\\/]$/, '') : at; };

export async function undoHere(files: ChangedFile[], outcomes: PcQueue['outcomes'], undo: (step: string) => Promise<unknown>): Promise<Said> {
  const stays = new Map<string, string>(), back = new Set<string>();
  for (const step of wayBack(files, outcomes)) {
    const { path = '', operation } = outcomes[step], name = operation === 'pc.files' ? '' : path;
    // The newer step of this file could not go back, so the older one cannot either.
    if (name && stays.has(name)) continue;
    try { await undo(step); if (name) back.add(name); else for (const file of files) if (file.step === step) back.add(file.path); }
    catch (reason) { stays.set(name || step, typeof reason === 'string' ? reason : 'This could not be undone.'); if (name) back.delete(name); }
  }
  // Bob's own lines are gone from these, the lines of the command are not.
  const part = files.filter(file => file.mixed && back.delete(file.path)).map(file => fileName(file.path)), bin = files.filter(inBin).map(file => fileName(file.path));
  const listed = (names: string[]) => names.slice(0, 5).join(', ') + (names.length > 5 ? ` and ${names.length - 5} more` : '');
  const done = back.size === 1 ? `${fileName([...back][0])} is back as it was.` : back.size ? `${back.size} files are back as they were.` : stays.size || part.length ? '' : 'Nothing was left to take back.';
  return { bad: stays.size > 0 || part.length > 0, text: [done, part.length && `${listed(part)} ${part.length === 1 ? 'is' : 'are'} not fully back: a command changed ${part.length === 1 ? 'it' : 'them'} too, and that stays.`,
    ...[...stays].map(([name, why]) => (SLASH.test(name) ? fileName(name) + ' stays: ' : '') + why), bin.length && `Still in the Recycle Bin: ${listed(bin)}.`].filter(Boolean).join(' ') };
}

// ---- in the window ------------------------------------------------------------------------

export type Changes = {
  store: ChangesStore; run: OwnerRun; outcomes: PcQueue['outcomes'];
  /** Takes one step on this PC back. */
  undo: (step: string) => Promise<unknown>;
  /** Shows a reply beside the chat: the id of its record, or the steps on this PC. */
  see: (target: { reply?: string; steps?: string[] }) => void;
  /** What the person had asked for, for the list of versions. */
  asked: (reply: string) => string;
};
export const ChangesContext = createContext<Changes | null>(null);
const none = () => () => undefined;
/** The changes of the chat on the screen, or null where Bob keeps no such record. */
export function useChanges(): Changes | null {
  const changes = useContext(ChangesContext);
  useSyncExternalStore(changes?.store.subscribe ?? none, () => changes?.store.version ?? 0);
  return changes?.store.offered ? changes : null;
}
const stores = new WeakMap<PortalClient, Map<string, ChangesStore>>();
/** Keeps the record of one chat fresh. `revision`: what `mode.get` said last. `ended`: another number when a reply has ended, 0 while one runs. */
export function useChangesStore(client: PortalClient, conversation: string | undefined, scope: string, on: boolean, online: boolean, revision: unknown, ended: unknown) {
  const store = useMemo(() => {
    if (!conversation) return null;
    let all = stores.get(client);
    if (!all) stores.set(client, all = new Map());
    const key = JSON.stringify([scope, conversation]), store = all.get(key) ?? new ChangesStore(client, conversation);
    all.set(key, store);
    return store;
  }, [client, conversation, scope]);
  useEffect(() => on && store ? store.subscribe(() => undefined) : undefined, [store, on]);
  useEffect(() => { if (on && online && ended) store?.look(true); }, [store, on, online, ended]);
  useEffect(() => { if (on && online && store && revision !== undefined && store.list && String(revision) !== store.list.revision) store.look(); }, [store, on, online, revision]);
  return on ? store : null;
}
