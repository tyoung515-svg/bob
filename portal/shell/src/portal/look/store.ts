import { applyStyles } from './styles';
import { useSyncExternalStore } from 'react';
import { equal, merge, object, recommended, tidy, undo, type Patch } from './resolve';
import { applyTokens, drawing, queries } from './apply';
import { isTransportFault, toPortalError } from '../portal-protocol';
import { oldDefaults } from './tokens';

export type Revision = {
  revision: number; patch: Patch; author?: string; author_kind?: string; note?: string;
  created_at?: string | null; saved_name?: string | null; undoes?: number | null; summary?: string; problems?: string[];
};
export type HistoryRow = Omit<Revision,'patch'>;
type History = HistoryRow[] | { items: HistoryRow[] };
export const labelNote = 'Named this computer';
const migrationNote = 'Moved appearance settings';
export const computerName = () => /Windows/i.test(window.navigator.userAgent) ? 'This computer (Windows)' : 'This computer (Linux)';
export interface LookClient {
  lookGet(): Promise<Revision>;
  lookUpdate(input: {base_revision:number; patch:Patch; note:string}): Promise<Revision>;
  lookUndo(input: {revision:number}): Promise<Revision>;
  lookHistory(): Promise<History>;
  lookRestore(input: {revision:number}): Promise<Revision>;
  lookReset(): Promise<Revision>;
  lookSave(input: {name:string}): Promise<Revision>;
  lookCatalog(): Promise<unknown>;
}

const prefix = 'bobportal.look.';
const legacy = 'bobportal.appearance';
function read(key: string) {
  try { return JSON.parse(window.localStorage.getItem(key) ?? 'null'); } catch { return null; }
}
function write(key: string, value: unknown) {
  try { window.localStorage.setItem(key,JSON.stringify(value)); } catch { /* Session only. */ }
}
export function migration(old: Patch | null, existing: boolean, device: string): Patch {
  const person: Patch = {}, local: Patch = {};
  const target = existing ? local : person;
  if (old?.experience === 'pro') target.detail = 'pro';
  if (typeof old?.accent === 'string' && /^#[a-f0-9]{6}$/i.test(old.accent) && old.accent.toLowerCase() !== oldDefaults.accent) target.accent = old.accent;
  if (old?.density === 'compact') target.shape = {density:'compact'};
  if (Number.isInteger(old?.scale) && old?.scale !== 100) local.wide = {scale:old?.scale};
  if (Object.keys(local).length) person.devices = {[device]:{look:local}};
  return person;
}

// Diff stored documents, never resolved defaults. Null is significant on the wire.
export function difference(before: Patch, after: Patch): Patch {
  const out: Patch = {};
  for (const key of new Set([...Object.keys(before),...Object.keys(after)])) {
    const a = before[key], b = after[key];
    if (!equal(a,b)) Object.defineProperty(out,key,{enumerable:true,value:object(a) && object(b) ? difference(a,b) : b ?? null});
  }
  return out;
}
// The server checks a whole array as one leaf. Replay only our edits to its
// entries, including nested tile lists. Never union ordinary arrays (e.g. text).
function listed(value: unknown): value is Patch[] {
  return Array.isArray(value) && value.every(row => object(row) && typeof row.id === 'string');
}
function combine(old: unknown, mine: unknown, remote: unknown): unknown {
  if (equal(old,mine)) return remote;
  if (equal(old,remote) || equal(mine,remote)) return mine;
  if (listed(mine) && listed(remote)) return joinEntries(listed(old) ? old : [],mine,remote);
  if (object(mine) && object(remote)) {
    const before = object(old) ? old : {};
    return Object.fromEntries([...new Set([...Object.keys(remote),...Object.keys(mine)])]
      .map(key => [key,combine(before[key],mine[key],remote[key])]).filter(([,v]) => v !== undefined));
  }
  return mine;
}
export function joinEntries(before: Patch[], mine: Patch[], remote: Patch[]): Patch[] {
  const index = (rows:Patch[]) => new Map(rows.map(row => [row.id,row]));
  const base = index(before), local = index(mine), current = index(remote);
  // Deleting or adding a different entry must not cancel a reorder.
  const shared = (rows:Map<string,Patch>) => [...rows.keys()].filter(id => base.has(id) && local.has(id) && current.has(id));
  const theirOrder = equal(shared(base),shared(local)) && !equal(shared(base),shared(current));
  const first = theirOrder || equal([...base.keys()],[...local.keys()]) ? current : local;
  const result: Patch[] = [];
  for (const id of new Set([...first.keys(),...local.keys(),...current.keys()])) {
    const row = combine(base.get(id),local.get(id),current.get(id));
    if (object(row)) result.push(row);
  }
  return result;
}

// Offline scalar conflicts keep the server value. An explicit online edit
// keeps the chosen value. Lists use the same three-way merge in both cases.
function reconcile(base: Patch, local: Patch, remote: Patch, offline = true, defaults: Patch = recommended): Patch {
  const entries = [];
  const keys = offline ? new Set([...Object.keys(base),...Object.keys(local)]) : Object.keys(local);
  for (const key of keys) {
    const old = base[key], wanted = local[key], now = remote[key];
    if (offline && (equal(old,wanted) || equal(now,wanted))) continue;
    // A new device override starts from the shared look. A Home reset starts
    // from the inherited tiles, so a concurrent addition can still survive.
    const fallback = key === 'devices' && object(wanted)
      ? Object.fromEntries(Object.keys(wanted).map(id=>[id,{look:merge(recommended,base)}]))
      : defaults[key];
    const reset = wanted == null && listed(old) && listed(fallback);
    if ((listed(wanted) || reset) && !equal(old,now) && listed(now ?? fallback)) {
      const result = combine(old ?? fallback,wanted ?? fallback,now ?? fallback);
      entries.push([key,reset && equal(result,fallback) ? null : result]);
    } else if (offline && equal(old,now)) {
      entries.push([key,object(old) && object(wanted) ? difference(old,wanted) : wanted ?? null]);
    } else if (object(wanted) || (offline && wanted === undefined && object(now))) {
      const child = reconcile(old ?? {},wanted ?? {},now ?? {},offline,fallback ?? {});
      if (Object.keys(child).length) entries.push([key,child]);
    } else if (!offline) entries.push([key,wanted]);
  }
  return Object.fromEntries(entries);
}
function conflicting(error: unknown) {
  return (object(error) && (error.code === 'look_conflict' || error.status === 409)) || String(error).includes('look_conflict');
}
const empty = (): Revision => ({revision:0,patch:{}});
const valid = (value: any): value is Revision => Number.isInteger(value?.revision) && object(value.patch);
type Hint = {id:string; revision:number; author:string; summary:string; note?:string};
type Edit = {patch:Patch; note:string; initialLabel?:boolean; base?:Patch};
function edited(doc:Patch, edit:Edit) {
  const patch = edit.base ? reconcile(edit.base,edit.patch,doc,false) : edit.patch;
  return tidy(merge(doc,patch));
}

export class LookStore {
  private listeners = new Set<() => void>();
  private current = empty();
  private owner = '';
  private client: Partial<LookClient> = {};
  private epoch = 0;
  private online = false;
  private safe = false;
  private hint?: Hint;
  private local: Revision[] = [];
  private pending?: {base:Patch; patch:Patch; migrated:boolean};
  private archived: Revision[] = [];
  private preview?: Patch;
  private draft?: string;
  private draftListeners = new Set<() => void>();
  getDraft = () => this.draft;
  subscribeDraft = (listener: () => void) => {
    this.draftListeners.add(listener);
    return () => { this.draftListeners.delete(listener); };
  };
  setDraft = (value?:string) => {
    const key = prefix+'draft.'+this.owner;
    this.draft = value;
    if (value !== undefined) write(key,value);
    else try { window.localStorage.removeItem(key); } catch { /* Session only. */ }
    this.draftListeners.forEach(listener=>listener());
  };
  reviews = 0;
  private trial?: {css:string; patch:Patch; timer:number};
  private edits: Edit[] = [];
  private queue = Promise.resolve();
  private message = '';
  readonly device: string;
  private snapshot: ReturnType<LookStore['state']>;

  constructor() {
    this.device = read(prefix+'device') || globalThis.crypto?.randomUUID?.() || 'desktop';
    this.load(read(prefix+'last') || '');
    this.snapshot = this.draw();
  }
  private load(owner: string) {
    this.stopTrial();
    this.owner = owner;
    const draft = read(prefix+'draft.'+owner);
    this.draft = typeof draft === 'string' ? draft : undefined;
    const cached = read(prefix+'cache.'+owner);
    this.current = valid(cached) ? cached : empty();
    const rows = read(prefix+'local.'+owner);
    this.local = Array.isArray(rows) ? rows.filter(valid) : [];
    this.preview = undefined;
    this.pending = object(cached?.pending?.base) && object(cached?.pending?.patch) ? cached.pending : undefined;
    // Older clients kept the original server row at the end of local history.
    if (!this.pending && this.local.length > 1 && equal(this.local[0],cached)) {
      this.pending = {base:this.local[this.local.length-1].patch,patch:this.current.patch,migrated:false};
    }
    const archived = read(prefix+'archive.'+owner);
    this.archived = Array.isArray(archived) ? archived.filter(valid) : [];
    this.online = false;
    this.hint = undefined;
    this.message = '';
  }
  private draw() {
    try {
      const saved = this.edits.reduce(edited,this.current.patch);
      return this.state(this.preview ? tidy(merge(saved,this.preview)) : saved);
    } catch {
      this.safe = true;
      return this.state(this.current.patch);
    }
  }
  private state(patch: Patch) {
    const view = drawing(this.safe ? {} : patch,this.device);
    const css = this.safe ? '' : this.trial?.css ?? view.look.css;
    return { ...view, css, trying:!!this.trial, cssError:undefined as string|undefined, patch, owner:this.owner, revision:this.current.revision,
      safe:this.safe, hint:this.hint, online:this.online, message:this.message, future:typeof patch.v === 'number' && patch.v > 1 };
  }
  get = () => this.snapshot;
  subscribe = (listener: () => void) => {
    this.listeners.add(listener);
    return () => { this.listeners.delete(listener); };
  };
  refresh = () => {
    this.snapshot = this.draw();
    try {
      this.snapshot.cssError = applyStyles(this.snapshot.css);
      applyTokens(this.snapshot,!!this.preview && !this.safe);
    }
    catch {
      this.safe = true;
      this.snapshot = this.state(this.current.patch);
      applyStyles('');
      applyTokens(this.snapshot);
    }
    this.listeners.forEach(listener => listener());
  };
  previewChange(patch: Patch) {
    if (this.snapshot.future) return;
    this.preview = patch;
    this.refresh();
  }
  private stopTrial() {
    if (this.trial) window.clearTimeout(this.trial.timer);
    this.trial = undefined;
  }
  tryStyles(css:string, patch:Patch) {
    if (this.safe || this.snapshot.future) return;
    this.stopTrial();
    this.trial = {css, patch, timer:window.setTimeout(this.undoStyles,15000)};
    this.refresh();
  }
  undoStyles = () => {
    if (this.reviews && this.trial) {
      this.trial.timer = window.setTimeout(this.undoStyles,1000);
      return;
    }
    this.stopTrial();
    this.refresh();
  };
  keepStyles = () => {
    if (!this.trial) return;
    const {patch,css} = this.trial;
    this.stopTrial();
    void this.change(patch,'Changed styles',()=>{
      if (this.draft === css && drawing(this.current.patch,this.device).look.css === css) this.setDraft(undefined);
    });
  };
  recover = () => { this.safe = true; this.stopTrial(); this.preview = undefined; this.refresh(); };
  resume = () => { this.safe = false; this.refresh(); };
  keep = () => { this.hint = undefined; this.refresh(); };

  private accept(row: Revision) {
    if (!valid(row)) throw new Error('Invalid look');
    // Persist only the look receipt, never credentials or other transport fields.
    this.current = {revision:row.revision, patch:row.patch, note:row.note, created_at:row.created_at};
    write(prefix+'cache.'+this.owner,{...this.current,pending:this.pending});
  }
  // Serialize reads, hints and edits. Late replies from a previous person are discarded.
  private run(job: (epoch:number) => Promise<void>) {
    const epoch = this.epoch;
    const next = this.queue.then(async () => {
      if (epoch !== this.epoch) return;
      try { await job(epoch); }
      catch { if (epoch === this.epoch) this.message = 'The change could not be saved. Please try again.'; }
      if (epoch === this.epoch) this.refresh();
    });
    this.queue = next;
    return next;
  }
  private async pull(epoch: number) {
    if (!this.client.lookGet) return;
    let row = await this.client.lookGet();
    if (epoch !== this.epoch || !valid(row)) return;
    const pending = this.pending;
    if (pending && !(row.patch.v > 1)) {
      if (!this.client.lookUpdate) return;
      for (let attempt=0; attempt<2; attempt++) {
        const patch = reconcile(pending.base,pending.patch,row.patch);
        if (!Object.keys(patch).length) break;
        try {
          const label = patch.devices?.[this.device]?.label;
          const onlyLabel = label && equal(patch,{devices:{[this.device]:{label}}});
          row = await this.client.lookUpdate({base_revision:row.revision,patch,note:onlyLabel ? labelNote : 'Changes from this computer'});
          if (epoch !== this.epoch) return;
          if (!valid(row)) throw new Error('Invalid look');
          break;
        } catch (error) {
          if (epoch !== this.epoch) return;
          if (attempt || !conflicting(error)) throw error;
          row = await this.client.lookGet();
          if (epoch !== this.epoch || !valid(row)) return;
          if (row.patch.v > 1) { this.accept(row); return; }
        }
      }
      // Local numbers overlap server revisions. Negative ids stay on this PC.
      const localRows = this.local.slice(0,-1).filter(item => item.note !== labelNote);
      this.archived = [...localRows.map(item => ({
        created_at:item.created_at, patch:difference(pending.base,item.patch), note:'From this computer',
      })),...this.archived].slice(0,200).map((item,i) => ({...item,revision:-i-1}));
      write(prefix+'archive.'+this.owner,this.archived);
      this.local = [];
      write(prefix+'local.'+this.owner,[]);
      if (pending.migrated) write(prefix+'moved.'+this.owner,true);
      this.pending = undefined;
    }
    if (row.author_kind === 'agent' && !this.hint && this.current.revision && row.revision > this.current.revision) {
      this.hint = {id:String(row.author),revision:row.revision,author:row.author || 'Bob',
        summary:'while Bob was closed',note:row.note || undefined};
    }
    if (this.trial && drawing(row.patch,this.device).look.css !== drawing(this.current.patch,this.device).look.css)
      this.stopTrial();
    this.accept(row);
    this.online = !!this.client.lookUpdate;
  }
  connect(owner: string, client: Partial<LookClient>) {
    if (owner !== this.owner) {
      this.epoch++;
      this.edits = [];
      this.queue = Promise.resolve();
      this.load(owner);
    }
    this.client = client;
    if (!client.lookGet || !client.lookUpdate) this.online = false;
    write(prefix+'device',this.device);
    write(prefix+'last',owner);
    this.refresh();
    return this.run(async epoch => {
      try { await this.pull(epoch); } catch { if (epoch === this.epoch) this.online = false; }
      if (epoch !== this.epoch || this.current.patch.v > 1) return;
      const key = prefix+'moved.'+owner;
      const old = read(legacy);
      if (old && !read(key) && !this.pending?.migrated) {
        const patch = migration(old,!!Object.keys(this.current.patch).length,this.device);
        if (Object.keys(patch).length) await this.persist(epoch,{patch,note:migrationNote});
        if (epoch !== this.epoch) return;
        if (this.online) write(key,true);
      }
      if (this.online && !this.current.patch.devices?.[this.device]?.label) {
        await this.persist(epoch,{patch:{devices:{[this.device]:{label:computerName()}}},note:labelNote,initialLabel:true});
      }
    });
  }
  changed(data: Patch, name?: string) {
    if (data.author_kind === 'agent' && typeof data.summary === 'string') {
      this.hint = {id:String(data.author),revision:data.revision,author:name || 'Bob',summary:data.summary,note:typeof data.note === 'string' ? data.note : undefined};
      this.refresh();
    }
    return this.run(epoch => this.pull(epoch));
  }
  private remember(patch: Patch, note: string, meta: Partial<Pick<Revision,'undoes'|'saved_name'>> = {}) {
    this.pending = {base:this.pending?.base ?? this.current.patch,patch,migrated:this.pending?.migrated || note === migrationNote};
    const row = {...meta,revision:this.current.revision+1, patch, note, created_at:new Date().toISOString(),
      summary:equal(this.current.patch,patch) ? 'no changes' : undefined};
    this.local = [row,...(this.local.length ? this.local : [this.current])].slice(0,201);
    write(prefix+'local.'+this.owner,this.local);
    this.accept(row);
  }
  private async persist(epoch: number, edit: Edit) {
    for (let attempt=0; attempt<2; attempt++) {
      if (this.current.patch.v > 1 || epoch !== this.epoch) return;
      if (edit.initialLabel && attempt && this.current.patch.devices?.[this.device]?.label) return;
      const next = edited(this.current.patch,edit);
      const patch = difference(this.current.patch,next);
      if (!Object.keys(patch).length) return;
      if (!this.online || !this.client.lookUpdate) return this.remember(next,edit.note);
      try {
        const row = await this.client.lookUpdate({base_revision:this.current.revision,patch,note:edit.note});
        if (epoch === this.epoch) this.accept(row);
        return;
      } catch (error) {
        if (epoch !== this.epoch) return;
        if (isTransportFault(toPortalError(error))) {
          this.online=false;
          return this.remember(next,edit.note);
        }
        if (attempt || !conflicting(error)) throw error;
        await this.pull(epoch);
      }
    }
  }
  change(patch: Patch, note = 'Changed appearance', saved?:()=>void) {
    if (this.snapshot.future) return Promise.resolve();
    this.preview = undefined;
    this.message = '';
    const edit = {patch,note,base:this.edits.reduce(edited,this.current.patch)};
    this.edits.push(edit);
    this.refresh();
    return this.run(async epoch => {
      try {
        await this.persist(epoch,edit);
        if (epoch === this.epoch && !(this.current.patch.v > 1)) saved?.();
      }
      finally { if (epoch === this.epoch) this.edits.shift(); }
    });
  }
  // A closing webview can disappear before an in-flight update is acknowledged.
  checkpoint() {
    if (!this.edits.length || !this.owner) return;
    const patch = this.edits.reduce(edited,this.current.patch);
    const pending = {base:this.pending?.base ?? this.current.patch,patch,migrated:!!this.pending?.migrated};
    write(prefix+'cache.'+this.owner,{...this.current,patch,pending});
  }
  async history(): Promise<HistoryRow[]> {
    let rows: HistoryRow[] = this.local;
    if (this.online && this.client.lookHistory) {
      const result = await this.client.lookHistory();
      rows = Array.isArray(result) ? result : result.items;
    }
    return [...rows.filter(item => item.note !== labelNote && item.revision > 0),...this.archived];
  }
  action(kind:'undo'|'restore'|'reset'|'save', revision?:number, name = '') {
    return this.run(async epoch => {
      if (this.current.patch.v > 1) return;
      let id = revision ?? this.current.revision;
      if (kind === 'undo' && revision == null) {
        const rows = await this.history();
        if (epoch !== this.epoch) return;
        const undone = new Set(rows.map(item => item.undoes));
        const target = rows.find(item => item.revision > 0 && !item.undoes && !item.saved_name &&
          !undone.has(item.revision) && item.summary !== 'no changes');
        if (!target) { this.message = 'There is no earlier change.'; return; }
        id = target.revision;
      }
      const archived = kind === 'restore' && this.archived.find(item => item.revision === id);
      if (archived) {
        await this.persist(epoch,{patch:archived.patch,note:'Restored changes from this computer'});
        if (epoch !== this.epoch) return;
      } else if (this.online) {
        const row = await (kind === 'undo' ? this.client.lookUndo?.({revision:id})
          : kind === 'restore' ? this.client.lookRestore?.({revision:id})
          : kind === 'save' ? this.client.lookSave?.({name}) : this.client.lookReset?.());
        if (epoch !== this.epoch) return;
        if (!row) throw new Error('Unavailable');
        this.accept(row);
      } else {
        const index = this.local.findIndex(row => row.revision === id);
        if (kind === 'undo' && index >= 0 && this.local[index+1]) {
          this.remember(undo(this.current.patch,this.local[index+1].patch,this.local[index].patch),'Undid a change',{undoes:id});
        } else if (kind === 'restore' && index >= 0) this.remember(this.local[index].patch,'Restored an earlier look');
        else if (kind === 'save') this.remember(this.current.patch,name,{saved_name:name});
        else if (kind === 'reset') this.remember({},'Back to recommended');
        else { this.message = 'There is no earlier change on this device.'; return; }
      }
      this.hint = undefined;
      this.message = '';
      this.stopTrial();
      this.safe = false;
    });
  }
}

export const looks = new LookStore();
export function useLook() { return useSyncExternalStore(looks.subscribe,looks.get); }

export function startLook(store = looks) {
  window.addEventListener('keydown', event => {
    if (event.ctrlKey && event.altKey && (event.key === '0' || event.code === 'Digit0')) {
      event.preventDefault();
      event.stopImmediatePropagation();
      store.recover();
      // A customized palette or expanded tile can itself be modal and hidden.
      document.querySelectorAll<HTMLDialogElement>('.portal dialog[open]').forEach(dialog=>dialog.close());
    }
  },true);
  // A clean navigation or ten seconds of uptime clears the startup marker.
  const key = prefix+'starting';
  const crashes = Number(read(key)) || 0;
  if (crashes >= 2) store.recover();
  write(key,crashes+1);
  const clear = () => write(key,0);
  window.addEventListener('pagehide',clear,{once:true});
  window.addEventListener('pagehide',()=>store.checkpoint());
  window.setTimeout(clear,10000);
  window.addEventListener('resize',store.refresh);
  for (const q of queries) window.matchMedia?.(q)?.addEventListener?.('change',store.refresh);
  store.refresh();
}
