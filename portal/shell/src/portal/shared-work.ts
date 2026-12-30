// One instance per authenticated server/person pair. No subscriptions or
// polling of its own. The shell supplies connection and calendar events.
import type { PortalClient } from './portal-client';
import { isTransportFault, toPortalError, type LiveFrame, type PageQuery, type Priority, type Unchanged } from './portal-protocol';
import type * as W from './work-protocol';
import { atMinute, dayIn, entryState, occurrences, plusDays, remindAt, taskState, todayAtMinute } from './work-time';
import { scopeKey } from './work-import';
export { workFiles } from './work-import';

type Client = Pick<PortalClient, 'projectList' | 'projectFull' | 'projectBoard' | 'projectUpdate' | 'projectMerge' | 'taskList' | 'taskCreate' |
  'taskChange' | 'taskDelete' | 'libraryList' | 'libraryCreate' | 'libraryChange' | 'libraryDelete' |
  'calendarList' | 'calendarCreate' | 'calendarChange' | 'calendarDelete' | 'calendarRun' | 'workUndo' |
  'today' | 'decidedList'>;
type Cache = Pick<Storage, 'getItem' | 'setItem'>;
type Data = {
  projects: W.Card[]; tasks: W.Task[]; library: W.App[]; decisions: W.Decision[];
  calendar?: W.CalendarPage; reminders?: W.CalendarPage; today?: W.Today; project?: W.FullProject;
};
type Projection = (data: Data) => Data;
type View = { calendar?: Pick<W.CalendarQuery, 'from' | 'to' | 'kind'>; project?: string; today?: { date: string; week_from?: string } };
type Columns = Record<W.Column, string[]>;
const columns: W.Column[] = ['backlog', 'planned', 'in_progress', 'review', 'done'];
export function place(current: Columns, card: string, to: W.Column, before: string | null = null, loose: string[] = []) {
  const out = { ...current };
  if (to === 'backlog' && before && loose.includes(before)) {
    out.backlog = [...current.backlog, ...loose.slice(0, loose.indexOf(before) + 1)];
  }
  if (before === card && out[to].includes(card)) return out;
  for (const k of columns) out[k] = out[k].filter(id => id !== card);
  const index = before ? out[to].indexOf(before) : -1;
  out[to].splice(index < 0 ? out[to].length : index, 0, card);
  return out;
}
function moveCard(cards: W.Card[], id: string, { column, before_id }: W.BoardMove) {
  const placed = Object.fromEntries(columns.map(c => [c, cards.filter(x => x.board_column === c)
    .sort((a, b) => a.board_position! - b.board_position!).map(x => x.id)])) as Columns;
  const loose = cards.filter(c => !c.board_column).sort((a, b) => b.updated_at.localeCompare(a.updated_at)).map(c => c.id);
  const next = place(placed, id, column, before_id, loose);
  const positions = new Map<string, Pick<W.Card, 'board_column' | 'board_position'>>();
  for (const c of columns) next[c].forEach((k, i) => positions.set(k, { board_column: c, board_position: i + 1 }));
  return cards.map(row => ({ ...row, ...positions.get(row.id) }));
}

type Extension = { id: string; title?: string; label?: string; icon?: string; by?: string; hidden?: boolean };
type Look = { pages?: Extension[]; actions?: Extension[]; home?: { tiles?: Extension[] } };
export function extensions(look: Look) {
  const row = (kind: string, where: string, x: Extension) => ({
    kind, id: x.id, in: where, title: (kind === 'button' ? x.label : x.title) || x.id,
    icon: x.icon ?? null, on: !x.hidden, by: x.by ?? null,
  });
  const recommended = ['needs', 'running', 'agents', 'threads', 'tasks'];
  return [
    ...(look.pages ?? []).map(x => row('page', 'pages', x)),
    ...(look.home?.tiles ?? []).filter(x => !recommended.includes(x.id)).map(x => row('tile', 'home.tiles', x)),
    ...(look.actions ?? []).map(x => row('button', 'actions', x)),
  ];
}

type Stamped = { stamp: string };
async function stamped<T extends Stamped>(previous: T | undefined, read: (known?: string) => Promise<T | Unchanged>) {
  const answer = await read(previous?.stamp || undefined);
  if (!('unchanged' in answer)) return answer;
  if (!previous || previous.stamp !== answer.stamp) throw new Error('Please read this list again.');
  return previous;
}
// A stamp covers a single finished page. Even if page zero is unchanged,
// another device may have edited an item on a later page.
export async function allPages<P extends W.Page<unknown>>(
  read: (q: PageQuery) => Promise<P | Unchanged>, previous: P[] = [], limit = 100,
) {
  const pages: P[] = [];
  let offset = 0;
  do {
    const old = previous[pages.length];
    const page = await stamped(old?.offset === offset ? old : undefined,
      known => read({ offset, limit, ...(known ? { known } : {}) }));
    if (page.offset !== offset || (!page.items.length && page.total > offset)) throw new Error('Part of the list was missing.');
    pages.push(page);
    offset += page.items.length;
    if (offset >= page.total) return pages;
  } while (true);
}
function calendarPages(pages: W.CalendarPage[]): W.CalendarPage {
  return { ...pages[0], items: pages.flatMap(p => p.items),
    entries: Object.fromEntries(pages.flatMap(p => Object.entries(p.entries))) };
}

const empty = (): Data => ({ projects: [], tasks: [], library: [], decisions: [] });
function replace<T extends { id: string }>(rows: T[], id: string, item: T | null) {
  if (!item) return rows.filter(x => x.id !== id);
  return rows.some(x => x.id === id) ? rows.map(x => x.id === id ? item : x) : [...rows, item];
}
function projectEntry<T extends W.CalendarPage | W.Today>(page: T | undefined, id: string, entry: W.Entry | null, now: number) {
  if (!page) return;
  const entries = { ...page.entries };
  delete entries[id];
  const items = page.items.filter(i => i.kind !== 'entry' || i.id !== id);
  const first = 'date' in page ? page.date : page.from;
  const last = 'date' in page ? page.date : page.to;
  // A draft can contain an invalid time or zone. Keep the last display
  // until the server returns its field error instead of breaking rendering.
  let times: ReturnType<typeof occurrences> = [];
  if (entry) {
    try { times = occurrences(entry, first, last, page.zone); }
    catch (error) { if (error instanceof RangeError) return page; throw error; }
  }
  if (entry) for (const o of times) {
    const old = page.items.find(i => i.kind === 'entry' && i.id === id && i.date === o.date);
    const { title, who, face_id, conversation_id, project_id, project_name } = entry;
    const row = { ...o, id, title, who, face_id, conversation_id, project_id, project_name,
      run_id: old?.run_id ?? null, proposal_id: old?.proposal_id ?? null };
    items.push({ ...row, kind: 'entry', state: entryState(row, page.zone, now),
      text: null, run_kind: null, activity: old?.activity ?? null });
    entries[id] = entry;
  }
  items.sort((a, b) => a.start.localeCompare(b.start));
  return { ...page, entries, items, total: page.total + items.length - page.items.length };
}
function projectTask<T extends W.CalendarPage | W.Today>(page: T | undefined, id: string, task: W.Task | null, now: number) {
  if (!page) return;
  const items = page.items.filter(i => i.kind !== 'task' || i.id !== id);
  if (task?.due) {
    if (!Number.isFinite(Date.parse(task.due))) return page;
    const day = task.due.length === 10 ? task.due : dayIn(Date.parse(task.due), page.zone);
    const state = taskState(task, page.zone, now);
    if ('date' in page ? day === page.date || (state === 'late' && page.date === dayIn(now, page.zone)) :
        day >= page.from && day <= page.to) {
      const { title, conversation_id, project_id, project_name, activity } = task;
      items.push({ id, title, conversation_id, project_id, project_name, activity, state, kind: 'task', who: 'person',
        face_id: null, start: task.due, end: null, date: null, run_id: null, run_kind: null, proposal_id: null, text: null, remind_at: null });
    }
  }
  items.sort((a, b) => a.start.localeCompare(b.start));
  return { ...page, items, total: page.total + items.length - page.items.length };
}

type Rows = { task: W.Task; calendar: W.Entry; app: W.App };
type Fields = { task: W.TaskFields; calendar: W.EntryFields; app: W.AppFields };
type Kind = keyof Rows;
export type EditResult<T> = W.Changed<T> | {
  code: 'changed'; detail: string; fields: string[]; item: T; mine: T;
  'Keep the new one': () => T;
  'Use mine': () => Promise<EditResult<T>>;
};

// A different offset can describe the same instant. All-day alarms instead
// follow the local clock, so travelling does not replay the same occurrence.
function ringKey(item: W.CalendarItem, at: string) {
  return JSON.stringify([item.id, item.date, item.start.length === 10 ? at.slice(0,16) : Date.parse(at)]);
}

export class SharedWork {
  private readonly key: string;
  private data = empty();
  private rang = new Set<string>();
  private missed: W.CalendarItem[] = [];
  private resume = new Set<() => Promise<void>>();
  private client?: Client;
  private offers = new Set<string>();
  private zone = 'UTC';
  private view: View = {};
  private generation = 0;
  private activeReads = 0;
  private waiting: (() => void)[] = [];
  reminderCursor?: number;
  onRead?: (complete: boolean) => void;
  onReminders?: () => void;
  private latest?: Promise<void>;

  // Share the three slots across overlapping changes, navigation and reconnects.
  private async read(generation: number, run: () => Promise<void>) {
    if (this.activeReads === 3) await new Promise<void>(resolve => this.waiting.push(resolve));
    else this.activeReads++;
    try {
      if (generation === this.generation) await run();
    } finally {
      const next = this.waiting.shift();
      if (next) next();
      else this.activeReads--;
    }
  }
  private lastEvent = -Infinity;
  private later?: ReturnType<typeof setTimeout>;
  private pages = new Map<string, W.Page<unknown>[]>();
  private edits = new Set<Projection>();
  private listeners = new Set<() => void>();
  private receipts = new Map<number, { kind: Kind; id: string }>();
  private cache?: Cache;
  savedAt = 0;
  onReadError?: (error: unknown) => void;
  changeId: number | null = null;

  constructor(scope: W.Scope, storage?: Cache) {
    this.key = 'bobportal.work.' + scopeKey(scope);
    try {
      this.cache = storage ?? globalThis.localStorage;
      const saved = JSON.parse(this.cache?.getItem(this.key) ?? 'null');
      if (saved?.key === this.key && ['projects', 'tasks', 'library', 'decisions'].every(k => Array.isArray(saved.data?.[k]))) {
        this.data = saved.data;
        this.savedAt = saved.savedAt ?? 0;
        this.zone = this.data.reminders?.zone ?? this.data.today?.zone ?? this.data.calendar?.zone ?? this.zone;
        this.rang = new Set(saved.rang);
        this.missed = saved.missed ?? [];
      }
    } catch { /* The online read can repair a missing or broken copy. */ }
  }
  get online() { return !!this.client; }
  get snapshot() { return [...this.edits].reduce((data, apply) => apply(data), this.data); }
  subscribe(listener: () => void) {
    this.listeners.add(listener);
    return () => { this.listeners.delete(listener); };
  }
  private notify() { for (const listener of this.listeners) listener(); }
  private save() {
    try {
      this.cache?.setItem(this.key, JSON.stringify({ key: this.key, savedAt: this.savedAt, data: this.data, rang: [...this.rang], missed: this.missed }));
    } catch { /* Session only when local storage is unavailable. */ }
  }
  private forgetLater() {
    clearTimeout(this.later);
    this.later = undefined;
  }
  disconnect() {
    this.generation++;
    this.forgetLater();
    this.client = undefined;
    this.edits.clear();
    this.notify();
  }
  // Call again after reconnect, including when no work_changed events arrived.
  async connect(client: Client, offers: readonly string[], zone: string, now = Date.now(), view = this.view) {
    this.view = view;
    this.edits.clear();
    this.client = client;
    this.offers = new Set(offers);
    this.lastEvent = -Infinity;
    this.forgetLater();
    this.zone = zone;
    this.notify();
    for (const retry of [...this.resume]) {
      this.resume.delete(retry);
      await retry();
      if (this.client !== client) return;
    }
    // A change arriving during startup can supersede the first batch.
    // Do not begin importing files until the replacement read finishes.
    let batch = this.refresh(now);
    while (true) {
      await batch;
      if (this.client !== client || !this.latest || this.latest === batch) return;
      batch = this.latest;
    }
  }
  show(view: View, now = Date.now()) {
    this.view = view;
    return this.refresh(now);
  }
  dayOrZoneChanged(zone: string, now = Date.now(), view = this.view) {
    this.view = view;
    this.zone = zone;
    return this.refresh(now);
  }
  async event(frame: LiveFrame, now = Date.now()) {
    if (!this.client || (frame.type !== 'work_changed' && frame.type !== 'waiting_changed')) return;
    const wait = this.lastEvent + 5000 - now;
    if (now >= this.lastEvent && wait > 0) {
      // One read when the window ends, or the last of several quick changes
      // would stay unseen. A failed read is repeated by the next event.
      this.later ??= setTimeout(() => {
        this.later = undefined;
        this.event(frame, now + wait).catch(error => this.onReadError?.(error));
      }, wait);
      return;
    }
    this.forgetLater();
    this.lastEvent = now;
    await this.refresh(now);
  }
  private refresh(now: number) {
    return this.latest = this.readLists(now);
  }
  private async readLists(now: number) {
    const client = this.client;
    if (!client) return;
    const generation = ++this.generation;
    const { zone, view, offers, data } = this;
    const date = dayIn(now, zone);
    const next: Data = { ...data, project: data.project?.id === view.project ? data.project : undefined };

    const cache = new Map<string, W.Page<unknown>[]>();
    const paged = async <P extends W.Page<unknown>>(key: string, read: (q: PageQuery) => Promise<P | Unchanged>, limit?: number) => {
      const pages = await allPages(read, this.pages.get(key) as P[] | undefined, limit);
      cache.set(key, pages);
      return pages;
    };
    const readCalendar = async (q: W.CalendarQuery) => calendarPages(await paged(JSON.stringify(q),
      p => client.calendarList({ ...q, ...p }), 200));
    const day = view.today ?? { date };
    const sameDay = data.today?.zone === zone && day.date === data.today.date &&
      (day.week_from ?? day.date) === data.today.week[0]?.date;
    const reads: (() => Promise<void>)[] = [];
    if (offers.has('calendar.list')) {
      reads.push(async () => {
        const page = await readCalendar({ from: date, to: plusDays(date, 61), zone, kind: 'entry' });
        // Re-read elapsed days too. A saved occurrence may have been removed
        // on a different device while this PC slept. Each request spans <=62 days.
        const elapsed: W.CalendarItem[] = [];
        let from = this.reminderCursor ? dayIn(this.reminderCursor, zone) : data.reminders?.from;
        while (from && from < date && generation === this.generation) {
          const to = plusDays(from, 61) < date ? plusDays(from, 61) : plusDays(date, -1);
          const past = await readCalendar({ from, to, zone, kind: 'entry' });
          elapsed.push(...past.items.filter(i => i.remind_at));
          from = plusDays(to, 1);
        }
        if (generation !== this.generation) return;
        next.reminders = page;
        this.missed = elapsed;
        // An unrelated slow list must not make the ten-second alarm fallback
        // use an obsolete copy after this calendar read already succeeded.
        this.data = { ...this.data, reminders: page };
        this.onReminders?.();
      });
      const shown = view.calendar;
      if (shown) reads.push(async () => { next.calendar = await readCalendar({ ...shown, zone }); });
    }
    if (offers.has('today')) reads.push(async () => {
      next.today = await stamped(sameDay ? data.today : undefined, known =>
        client.today({ ...day, zone, ...(known ? { known } : {}) }));
    });
    if (offers.has('tasks.list')) reads.push(async () => { next.tasks = (await paged('tasks', client.taskList)).flatMap(x => x.items); });
    if (offers.has('projects.board')) reads.push(async () => { next.projects = (await paged('projects', client.projectList)).flatMap(x => x.items); });
    if (offers.has('library.list')) reads.push(async () => { next.library = (await paged('library', client.libraryList)).flatMap(x => x.items); });
    if (offers.has('decided.list')) reads.push(async () => {
      next.decisions = (await paged(JSON.stringify([zone, date]), p => client.decidedList({ ...p, date, zone }))).flatMap(x => x.items);
    });
    const id = view.project;
    if (id && offers.has('projects.get')) reads.push(async () => {
      try {
        next.project = await stamped(next.project, known => client.projectFull(id, known));
      } catch (error) {
        if (!['not_found', 'gateway_http_404'].includes(toPortalError(error).code)) throw error;
        next.project = undefined;
      }
    });
    const results = await Promise.allSettled(reads.map(run => this.read(generation, run)));
    if (generation !== this.generation || !reads.length) return;
    const failed = results.filter(r => r.status === 'rejected');
    if (failed.length === reads.length) throw failed[0].reason;
    this.pages = cache;
    this.data = next;
    this.savedAt = now;
    this.save();
    this.onRead?.(!failed.length);
    this.notify();
    if (failed.length) throw failed[0].reason;
  }

  // The caller can render fresh states every minute, including offline.
  minute(now: number, zone = this.zone) {
    const d = this.snapshot;
    return { ...d, tasks: d.tasks.map(t => ({ ...t, state: taskState(t, zone, now) })),
      today: d.today && todayAtMinute(d.today, zone, now),
      calendar: d.calendar && { ...d.calendar, items: atMinute(d.calendar.items, zone, now, d.calendar.entries) },
      reminders: d.reminders && { ...d.reminders, items: atMinute(d.reminders.items, zone, now, d.reminders.entries) } };
  }
  // (after, through], also for a single call spanning a sleep. Persist before
  // returning so overlapping checks and a restart cannot ring twice.
  remindersBetween(after: number, through: number, zone = this.zone) {
    const page = this.data.reminders;
    const due: W.CalendarItem[] = [];
    if (!page || through <= after) return due;
    for (const item of [...this.missed, ...page.items]) {
      const entry = page.entries[item.id];
      const at = entry && item.start.length === 10 ? remindAt(item.start, entry.remind, zone) : item.remind_at;
      if (!at) continue;
      const time = Date.parse(at), key = ringKey(item, at);
      if (time > after && time <= through && !this.rang.has(key)) {
        this.rang.add(key);
        due.push({ ...item, remind_at: at });
      }
    }
    if (this.missed.length || due.length) {
      this.missed = this.missed.filter(i => Date.parse(i.remind_at!) > through);
      this.save();
    }
    return due.sort((a, b) => Date.parse(a.remind_at!) - Date.parse(b.remind_at!));
  }

  private put(kind: Kind, id: string, row: Rows[Kind] | null, before?: string | null): Projection {
    const now = Date.now();
    return d => {
      if (kind === 'app') {
        const app = row as W.App | null;
        const project = d.project?.app?.id === id ? { ...d.project, app } : d.project;
        return { ...d, library: replace(d.library, id, app), project };
      }
      if (kind === 'calendar') {
        const entry = row as W.Entry | null;
        return { ...d, reminders: projectEntry(d.reminders, id, entry, now),
          calendar: !this.view.calendar?.kind || this.view.calendar.kind === 'entry' ? projectEntry(d.calendar, id, entry, now) : d.calendar,
          today: projectEntry(d.today, id, entry, now) };
      }
      const task = row as W.Task | null;
      let tasks = replace(d.tasks, id, task);
      if (task && before !== undefined && before !== id) {
        const peers = tasks.filter(x => x.project_id === task.project_id && x.id !== id);
        const index = peers.findIndex(x => x.id === before);
        peers.splice(index < 0 ? peers.length : index, 0, task);
        const positions = new Map(peers.map((x, i) => [x.id, i + 1]));
        tasks = tasks.map(x => ({ ...x, position: positions.get(x.id) ?? x.position })).sort((a, b) => a.position - b.position);
      }
      const project = d.project && { ...d.project, task_items: tasks.filter(x => x.project_id === d.project!.id).slice(0, 50) };
      return { ...d, tasks, project, today: projectTask(d.today, id, task, now),
        calendar: !this.view.calendar?.kind || this.view.calendar.kind === 'task' ? projectTask(d.calendar, id, task, now) : d.calendar };
    };
  }

  private commit(apply: Projection, changeId?: number | null, kind?: Kind, id?: string) {
    this.generation++; // An older read must never overwrite a newer receipt.
    this.pages.clear();
    this.data = apply(this.data);
    this.savedAt = Date.now();
    // A projected answer is no longer the body hashed by a server stamp.
    if (this.data.today) this.data.today = { ...this.data.today, stamp: '' };
    if (this.data.project) this.data.project = { ...this.data.project, stamp: '' };
    if (changeId != null) {
      this.changeId = changeId;
      if (kind && id) this.receipts.set(changeId, { kind, id });
    }
    this.save();
  }

  private async write<T>(op: string, preview: Projection, send: (c: Client) => Promise<T>,
                         accept: (reply: T) => void, refused?: (e: ReturnType<typeof toPortalError>) => T) {
    const client = this.client;
    if (!client) throw new Error('Reconnect before making changes.');
    if (!this.offers.has(op)) throw new Error('This server does not offer that change.');
    let finished: (() => void) | undefined;
    const resume = () => this.afterReconnect(op, preview, send, done => { finished = done; });
    this.edits.add(preview);
    this.notify();
    try {
      const reply = await send(client).catch(error => {
        const e = toPortalError(error);
        if (!isTransportFault(e) && e.code !== 'invalid_json') throw e;
        // Reuse the captured request, including its original id. A dead
        // native link reports not_dispatched until the next explicit connect.
        if (this.client === client && this.edits.has(preview)) {
          return send(client).catch(retry => {
            if (toPortalError(retry).code !== 'not_dispatched') throw retry;
            return resume();
          });
        }
        return resume();
      });
      if (this.edits.has(preview)) accept(reply);
      return reply;
    } catch (error) {
      if (refused && this.edits.has(preview)) return refused(toPortalError(error));
      throw error;
    } finally {
      this.edits.delete(preview);
      finished?.();
      this.notify();
    }
  }

  private afterReconnect<T>(op: string, preview: Projection, send: (c: Client) => Promise<T>,
                            onFinish: (done: () => void) => void) {
    // If the disconnect and connect both beat the rejected IPC promise,
    // use the new connection now instead of waiting for yet another one.
    if (this.client && !this.edits.has(preview) && this.offers.has(op)) {
      this.edits.add(preview);
      return send(this.client);
    }
    return new Promise<T>((resolve, reject) => {
      this.resume.add(async () => {
        if (!this.client || !this.offers.has(op)) {
          reject(new Error('This server does not offer that change.'));
          return;
        }
        this.edits.add(preview);
        this.notify();
        // Finish applying the receipt before the reconnect read starts.
        const applied = new Promise<void>(onFinish);
        try { resolve(await send(this.client)); } catch (error) { reject(error); }
        await applied;
      });
      if (this.client) this.disconnect();
    });
  }

  // Pass the version the editor actually saw, even if a later event has
  // updated the list. The server, which has the history, decides conflicts.
  change<K extends Kind>(kind: K, base: Rows[K], fields: Partial<Fields[K]>): Promise<EditResult<Rows[K]>> {
    const { id, revision } = base;
    const patch = { ...fields, revision };
    const mine = { ...base, ...fields } as Rows[K];
    if ('agent' in fields && fields.agent) (mine as W.Entry).agent = { ...(base as W.Entry).agent, ...fields.agent } as W.Agent;
    if ('done' in fields) (mine as W.Task).done_at = fields.done ? (base as W.Task).done_at ?? new Date().toISOString() : null;
    const before = kind === 'task' ? (fields as Partial<W.TaskFields>).before_id : undefined;
    const op = { task: 'tasks.change', app: 'library.change', calendar: 'calendar.change' }[kind];
    const send = (c: Client) => (kind === 'task' ? c.taskChange(id, patch) :
      kind === 'calendar' ? c.calendarChange(id, patch) : c.libraryChange(id, patch)) as Promise<W.Changed<Rows[K]>>;
    return this.write<EditResult<Rows[K]>>(op, this.put(kind, id, mine, before), send, result => {
      if ('change_id' in result) this.commit(this.put(kind, id, result.item, before), result.change_id, kind, id);
    }, error => {
      if (error.code !== 'changed' || !error.item || !error.fields) throw error;
      const item = error.item as Rows[K];
      this.commit(this.put(kind, id, item));
      return {
        code: 'changed', detail: error.detail, fields: error.fields, item, mine,
        'Keep the new one': () => item,
        'Use mine': () => this.change(kind, item, fields),
      };
    });
  }

  createTask(fields: Omit<W.Create<W.TaskFields, 'title'>, 'id'> & { id?: string }) {
    const args = { ...fields, id: fields.id ?? crypto.randomUUID() };
    const item: W.Task = { ...this.newRow(), conversation_id: null, notes: '', due: null, activity: null,
      done_at: fields.done ? new Date().toISOString() : null, position: this.data.tasks.length + 1, ...args };
    return this.write('tasks.create', this.put('task', args.id, item, args.before_id), c => c.taskCreate(args),
      r => this.commit(this.put('task', args.id, r.item, args.before_id), r.change_id, 'task', args.id));
  }
  createEntry(fields: Omit<W.Create<W.EntryFields, 'title' | 'start' | 'zone'>, 'id'> & { id?: string }) {
    const args = { ...fields, id: fields.id ?? crypto.randomUUID() };
    const item: W.Entry = { ...this.newRow(), conversation_id: null, face_id: null, notes: '', minutes: 0,
      who: 'person', repeat: 'none', every: 1, until: null, remind: null, ...args,
      agent: args.agent ? { team: null, workflow: null, task: '', max_calls: 50, ...args.agent } : null };
    return this.write('calendar.create', this.put('calendar', args.id, item), c => c.calendarCreate(args),
      r => this.commit(this.put('calendar', args.id, r.item), r.change_id, 'calendar', args.id));
  }
  createApp(fields: Omit<W.Create<W.AppFields, 'name'>, 'id'> & { id?: string }) {
    const args = { ...fields, id: fields.id ?? crypto.randomUUID() };
    const item: W.App = { ...this.newRow(), kind: 'app', status: 'ready', icon: null, summary: '', used_at: null,
      activity: null, app: null, picture_sha256: null, opens: args.has_command ? 'pc' : null, ...args };
    return this.write('library.create', this.put('app', args.id, item), c => c.libraryCreate(args),
      r => this.commit(this.put('app', args.id, r.item), r.change_id, 'app', args.id));
  }
  private newRow() {
    const time = new Date().toISOString();
    return { revision: 0, project_id: null, project_name: null, created_by: { kind: 'person', name: 'You' },
      created_at: time, updated_at: time };
  }
  remove(kind: Kind, id: string) {
    const op = { task: 'tasks.delete', app: 'library.delete', calendar: 'calendar.delete' }[kind];
    const apply = this.put(kind, id, null);
    return this.write(op, apply, c => kind === 'task' ? c.taskDelete(id) :
      kind === 'calendar' ? c.calendarDelete(id) : c.libraryDelete(id),
      r => this.commit(apply, r.change_id, kind, id));
  }
  move(id: string, move: W.BoardMove) {
    const apply = (d: Data) => ({ ...d, projects: moveCard(d.projects, id, move) });
    return this.write('projects.board', apply, c => c.projectBoard(id, move), r =>
      this.commit(d => ({ ...d, projects: apply(d).projects.map(p => p.id === id ? { ...p, ...r } : p) }), r.change_id));
  }
  async prioritize(id: string, priority: Priority | null) {
    const apply = (d: Data) => ({ ...d, projects: d.projects.map(p => p.id === id ? { ...p, priority } : p) });
    const send = (c: Client) => c.projectUpdate(id, { priority }) as Promise<{ project: { change_id?: number } }>;
    const { project } = await this.write('projects.update', apply, send, r => this.commit(apply, r.project.change_id));
    return { change_id: project.change_id ?? null };
  }
  merge(id: string, into: string) {
    return this.write('projects.merge', d => d, c => c.projectMerge(id, into), r =>
      this.commit(d => ({ ...d, projects: replace(replace(d.projects, id, null), into, r.item) }), r.change_id));
  }
  run(id: string, date: string, runId?: string) {
    return this.write('calendar.run', d => d, c => c.calendarRun(id, date, runId), r => {
      const mark = <T extends W.CalendarPage | W.Today>(p?: T) => p && ({ ...p,
        items: p.items.map(i => i.kind === 'entry' && i.id === id && i.date === date ? { ...i, ...r } : i) });
      this.commit(d => ({ ...d, today: mark(d.today), calendar: mark(d.calendar), reminders: mark(d.reminders) }));
    });
  }
  undo(changeId = this.changeId) {
    if (changeId == null) throw new Error('Choose a change to undo.');
    return this.write('work.undo', d => d, c => c.workUndo(changeId), r => {
      const id = r.item?.id ?? this.receipts.get(changeId)?.id;
      if (!id) return;
      if (r.kind === 'project') this.commit(d => ({ ...d, projects: replace(d.projects, id, r.item as W.Card) }), r.change_id);
      else this.commit(this.put(r.kind, id, r.item as Rows[Kind] | null), r.change_id, r.kind, id);
    });
  }
}
