import { useEffect, useMemo, useReducer } from 'react';
import type { NativeInvoke } from '../workbench/workbench-client';
import type { PortalClient } from './portal-client';
import { isTransportFault, toPortalError, type Hello, type LiveFrame } from './portal-protocol';
import { SharedWork, workFiles, type EditResult } from './shared-work';
import { scopeKey, shortId } from './work-import';
import { dayIn, fromWall, plusDays } from './work-time';
import { monthGrid, parseYmd, type CalEntry } from './calendar';
import { newApp, type LibraryApp, type LibraryStore } from './library';
import type * as W from './work-protocol';
import { chatTime } from './local-time';
import { looks } from './look/store';

export const zoneHere = () => Intl.DateTimeFormat().resolvedOptions().timeZone;
const alertsKey = 'bobportal.calendar.alerts';
type Receipt = { change_id: number | null };
type Conflict = Exclude<EditResult<unknown>, W.Changed<unknown>>;
type Finish = (undo?: Undo) => Promise<void>;
type Undo = { label: string; id?: number; local?: () => Promise<void> };
type Local = Awaited<ReturnType<ReturnType<typeof workFiles>['library']>>[string];
const blank: Local = { folder: '', command: '', launches: 0, sketch_id: null };
export function changed<T extends object>(base: T, values: Partial<T>) {
  const patch = { ...values };
  for (const k of Object.keys(patch) as (keyof T)[]) {
    if (JSON.stringify(base[k]) === JSON.stringify(patch[k])) delete patch[k];
  }
  return patch;
}
function stored(key: string) {
  try {
    return localStorage.getItem(key);
  } catch {
    return null;
  }
}
function remember(key: string, value: string) {
  try {
    localStorage.setItem(key, value);
  } catch {
    /* Session only. */
  }
}
function weekStart(day: string) {
  return plusDays(day, -((parseYmd(day).getDay() + 6) % 7));
}
export function workError(error: unknown) {
  const fault = toPortalError(error),
    { detail } = fault;
  if (
    isTransportFault(fault) ||
    ['invalid_json', 'not_dispatched'].includes(fault.code) ||
    /RemoteDisconnected|broker closed|already in flight/i.test(detail)
  )
    return 'Could not reach Bob. Check whether it was saved, then try again.';
  return detail && !/[{}]|\w_\w/.test(detail) ? detail : 'Could not save this change. Please try again.';
}

// One owner-bound lifetime across navigation, transport interruptions and sleep.
export class WorkDesk {
  readonly store: SharedWork;
  readonly files: ReturnType<typeof workFiles>;
  readonly key: string;
  private listeners = new Set<() => void>();
  private changed = () => {
    for (const fn of this.listeners) fn();
  };
  subscribe(fn: () => void) {
    this.listeners.add(fn);
    return () => {
      this.listeners.delete(fn);
    };
  }
  private epoch = 0;
  private cursor: number;
  private retry?: ReturnType<typeof setTimeout>;
  private retryMove?: ReturnType<typeof setTimeout>;
  private alarmWait?: ReturnType<typeof setTimeout>;
  private proposals = new Map<string, { entry: string; date: string }>();
  private recording = new Set<string>();
  reverting = false;
  missed = 0;
  todayVisit = 0;
  private local: Record<string, Local> = {};
  private localReady = false;
  private undo: Undo[] = [];
  private project?: string;
  private resultIds = new Map<string, string>();
  private day?: string;
  private month?: string;
  private zone = zoneHere();
  now = Date.now();
  today = dayIn(this.now, this.zone);
  get date() {
    return this.day ?? this.today;
  }
  get grid() {
    const d = parseYmd(this.month ?? this.date);
    return monthGrid(d.getFullYear(), d.getMonth());
  }
  get data() {
    return this.store.minute(this.now, this.zone);
  }
  get online() {
    return this.store.online;
  }
  get last() {
    return this.undo[this.undo.length - 1];
  }
  has = (op: string) => this.offers.includes(op);
  can = (op: string) => this.online && this.has(op);
  alerts = stored(alertsKey) !== 'off';
  loading = false;
  failed = false;
  offerMove = false;
  moving = false;
  moveError = '';
  moved = '';
  note = '';
  error = '';
  conflict?: { result: Conflict; label: string; finish?: Finish };
  constructor(
    readonly client: PortalClient,
    private invoke: NativeInvoke,
    scope: W.Scope,
    readonly offers: string[],
  ) {
    this.key = scopeKey(scope);
    this.store = new SharedWork(scope);
    this.files = workFiles(invoke, scope);
    this.cursor = Number(stored('bobportal.alarm.' + this.key)) || this.store.savedAt || this.now;
    this.store.reminderCursor = this.cursor;
    this.store.onReminders = () => {
      if (this.alarmWait) this.ring();
    };
    this.store.onRead = (complete) => {
      if (complete) {
        this.failed = false;
        clearTimeout(this.retry);
        this.retry = undefined;
      }
    };
    try {
      const rows = JSON.parse(stored('bobportal.proposals.' + this.key) ?? '[]');
      for (const [id, row] of rows)
        if (typeof id === 'string' && typeof row?.entry === 'string' && typeof row.date === 'string')
          this.proposals.set(id, row);
    } catch {
      /* Ignore a broken local record. */
    }
    let library = this.store.snapshot.library;
    this.store.subscribe(() => {
      if (library !== this.store.snapshot.library) {
        library = this.store.snapshot.library;
        window.dispatchEvent(new Event('bob-library-changed'));
      }
      this.changed();
    });
    this.store.onReadError = this.readError;
  }
  private view() {
    const days = this.grid;
    return {
      today: { date: this.date, week_from: weekStart(this.date) },
      calendar: { from: days[0], to: days[41] },
      project: this.project,
    };
  }
  private readError = (_err: unknown) => {
    if (!this.online) return;
    this.failed = true;
    this.retry ??= setTimeout(() => {
      this.retry = undefined;
      void this.refresh();
    }, 5000);
    this.changed();
  };
  async connect() {
    const token = ++this.epoch;
    this.loading = true;
    this.failed = false;
    this.waitForCalendar();
    this.updateClock();
    await this.store.connect(this.client, this.offers, this.zone, this.now, this.view()).catch(this.readError);
    if (token !== this.epoch) return;
    this.loading = false;
    await this.moveIn(false, token);
  }
  disconnect() {
    this.epoch++;
    clearTimeout(this.retry);
    clearTimeout(this.retryMove);
    this.retry = this.retryMove = undefined;
    this.store.disconnect();
    this.moving = false;
    this.loading = this.failed = false;
  }
  dispose() {
    clearTimeout(this.alarmWait);
    this.alarmWait = undefined;
  }
  private waitForCalendar() {
    if (this.has('calendar.list')) this.alarmWait ??= setTimeout(this.ring, 10000);
  }
  offlineStart() {
    this.waitForCalendar();
    this.tick();
  }
  async moveIn(manual: boolean, token = this.epoch) {
    if (this.moving || !this.online) return;
    clearTimeout(this.retryMove);
    this.moveError = '';
    this.moving = true;
    this.changed();
    try {
      const move = manual ? this.files.moveHere : this.files.firstUse;
      // Never send a remaining part over a connection that changed owners.
      const result = await move(
        {
          workImport: (part) => {
            if (token !== this.epoch || !this.online) throw Error('Reconnect to finish moving your calendar.');
            return this.client.workImport(part);
          },
        },
        this.offers,
        looks.device,
        this.zone,
      );
      if (token !== this.epoch) return;
      this.offerMove = result.state === 'offer';
      if (result.state === 'moved') {
        const { moved, kept, skipped } = result.result;
        this.moved =
          !moved.calendar && !moved.board && !moved.library && !kept.length && !skipped.length
            ? ''
            : 'Moved ' +
              moved.calendar +
              ' calendar items, ' +
              moved.board +
              ' board positions and ' +
              moved.library +
              ' Library items. Kept ' +
              kept.length +
              ' already there' +
              (skipped.length ? ' and ' + skipped.length + ' on this PC. ' + skipped[0].why : '.');
        if (this.moved) await this.refresh();
      }
    } catch (e) {
      if (token === this.epoch) {
        this.moveError = workError(e);
        const fault = toPortalError(e);
        if (
          isTransportFault(fault) ||
          ['not_dispatched', 'unavailable', 'rate_limited'].includes(fault.code) ||
          /^gateway_http_5/.test(fault.code)
        ) {
          const delay = Math.max(5, fault.retry_after_seconds ?? 0) * 1000;
          this.retryMove = setTimeout(() => void this.moveIn(manual, token), delay);
        }
      }
    } finally {
      if (token === this.epoch) {
        if (this.has('library.list'))
          try {
            this.local = await this.files.library();
            this.localReady = true;
          } catch {
            this.moveError = 'The launch details on this PC could not be read.';
          }
        this.moving = false;
        this.changed();
      }
    }
  }
  select(date?: string, month?: string) {
    this.day = date === this.today ? undefined : date;
    this.month = month;
    void this.refresh();
  }
  selectProject(project?: string) {
    if (this.project === project) return;
    this.project = project;
    void this.refresh();
  }
  async refresh() {
    this.changed();
    if (!this.online) return;
    try {
      await this.store.show(this.view());
    } catch (e) {
      this.readError(e);
    }
    this.changed();
  }
  event(frame: LiveFrame) {
    void this.store.event(frame).catch(this.readError);
  }
  storageChanged = (e: StorageEvent) => {
    if (e.key === alertsKey) {
      this.alerts = e.newValue !== 'off';
      this.changed();
    }
  };
  toggleAlerts() {
    this.tick();
    this.alerts = !this.alerts;
    remember(alertsKey, this.alerts ? 'on' : 'off');
    this.changed();
  }
  private updateClock() {
    const now = Date.now(),
      zone = zoneHere(),
      today = dayIn(now, zone);
    const wake = now - this.now > 60000 || now < this.now || today !== this.today || zone !== this.zone;
    this.now = now;
    this.today = today;
    this.zone = zone;
    return wake;
  }
  tick = () => {
    if (this.updateClock()) {
      this.waitForCalendar();
      if (this.online) void this.store.dayOrZoneChanged(this.zone, this.now, this.view()).catch(this.readError);
    }
    if (!this.alarmWait) this.ring();
    this.changed();
  };
  private ring = () => {
    clearTimeout(this.alarmWait);
    this.alarmWait = undefined;
    if (!this.store.snapshot.reminders || !this.has('calendar.list')) return;
    const now = Date.now(),
      key = 'bobportal.alarm.' + this.key;
    const due = this.store.remindersBetween(Math.max(this.cursor, Number(stored(key)) || 0), now, this.zone);
    this.store.reminderCursor = this.cursor = now;
    remember(key, String(now));
    if (!this.alerts || !due.length) return;
    const recent: string[] = [];
    for (const item of due) {
      if (now - Date.parse(item.remind_at!) >= 12 * 3600000) {
        this.missed++;
        continue;
      }
      const at = item.start.length === 10 ? item.remind_at! : item.start;
      const day = new Date(at).toLocaleDateString(undefined, { month: 'short', day: 'numeric' });
      recent.push(item.title + ' · ' + day + ' · ' + chatTime(at, looks.get().look.thread.clock));
    }
    this.changed();
    void (async () => {
      for (const title of recent) {
        try {
          await this.invoke('calendar_notify', { title });
        } catch {
          this.warn('This PC could not show a calendar notification.');
        }
      }
    })();
  };
  openToday() {
    this.missed = 0;
    this.todayVisit++;
    this.select(this.today);
  }
  warn(message: string) {
    this.error = message;
    this.changed();
  }
  say(message: string) {
    this.error = '';
    this.note = message;
    this.changed();
  }
  clear() {
    this.note = this.error = this.moved = '';
    this.changed();
  }
  forget() {
    this.undo = [];
    this.changed();
  }
  async revert() {
    const undo = this.last;
    if (!undo || !this.online || this.reverting) return;
    this.reverting = true;
    this.changed();
    try {
      const receipt = undo.id != null ? await this.store.undo(undo.id) : null;
      await undo.local?.();
      this.undo = this.undo.filter((step) => step !== undo);
      this.say(receipt?.left.length ? 'Some changes were kept because they changed again.' : 'Undone.');
      await this.refresh();
    } catch (e) {
      this.warn(workError(e));
    } finally {
      this.reverting = false;
      this.changed();
    }
  }
  async resolve(mine: boolean) {
    const c = this.conflict;
    if (!c) return;
    this.conflict = undefined;
    this.changed();
    if (mine) await this.apply(c.label, c.result['Use mine'], c.finish);
    else {
      c.result['Keep the new one']();
      await this.refresh();
    }
  }
  async apply(label: string, send: () => Promise<Receipt | Conflict>, finish?: Finish) {
    this.clear();
    try {
      const result = await send();
      if ('code' in result) {
        this.conflict = { result, label, finish };
        this.changed();
        return true;
      }
      const undo = result.change_id != null && this.has('work.undo') ? { id: result.change_id, label } : undefined;
      if (undo) {
        this.undo.push(undo);
        this.undo = this.undo.slice(-200);
      } else if (label) this.note = label;
      await finish?.(undo);
      await this.refresh();
      return true;
    } catch (e) {
      this.warn(workError(e));
      return false;
    }
  }

  private saveProposals() {
    remember('bobportal.proposals.' + this.key, JSON.stringify([...this.proposals]));
    this.changed();
  }
  pending(entry: string, date: string | null) {
    return [...this.proposals.values()].some((row) => row.entry === entry && row.date === date);
  }
  trackProposal(workflows: import('./workflow-store').WorkflowStore, id: string, entry: string, date: string) {
    this.proposals.set(id, { entry, date });
    this.saveProposals();
    workflows.changed();
  }
  followProposals(workflows: import('./workflow-store').WorkflowStore) {
    const token = this.epoch;
    const check = (id: string, proposal: import('./workflow-types').WorkflowProposal) => {
      const row = this.proposals.get(id);
      if (token !== this.epoch || !row || this.recording.has(id) || proposal.id !== id) return;
      const done = () => {
        this.proposals.delete(id);
        this.saveProposals();
      };
      if (proposal.run_id) {
        this.recording.add(id);
        void this.recordRun(row.entry, row.date, proposal.run_id).then((ok) => {
          this.recording.delete(id);
          if (ok) done();
        });
      } else if (proposal.state !== 'proposed' || Date.parse(proposal.expires_at) <= Date.now()) done();
    };
    const reading = new Set<string>();
    const sync = () => {
      for (const id of this.proposals.keys()) {
        const known = workflows.proposals.get(id)?.proposal;
        if (known && workflows.dismissed.has(known.id + ':' + known.digest)) {
          this.proposals.delete(id);
          this.saveProposals();
        } else if (known) check(id, known);
        // The inbox omits proposals already granted on a different device.
        else if (!reading.has(id)) {
          reading.add(id);
          void this.client
            .workflowProposal(id)
            .then(({ proposal }) => check(id, proposal), this.readError)
            .finally(() => reading.delete(id));
        }
      }
    };
    sync();
    return workflows.subscribe(sync);
  }
  async recordRun(entry: string, date: string, id: string) {
    try {
      await this.store.run(entry, date, id);
      await this.refresh();
      return true;
    } catch {
      this.warn('The run started, but it could not be marked on the calendar.');
      return false;
    }
  }
  async addOnce(entry: CalEntry) {
    const id = await shortId(entry.id);
    const { title, notes, minutes, repeat } = entry;
    if (
      !(await this.apply(title + ' added.', () =>
        this.store.createEntry({
          id,
          title,
          notes,
          minutes,
          repeat,
          zone: this.zone,
          start: fromWall(entry.date, entry.start ?? '', this.zone),
        }),
      ))
    )
      throw Error('Could not add to calendar.');
  }

  get apps(): LibraryApp[] {
    return this.store.snapshot.library.map((a) => ({
      id: a.id,
      name: a.name,
      kind: a.kind,
      status: a.status,
      summary: a.summary,
      created_at: a.created_at,
      project_id: a.project_id,
      ...('url' in a ? { url: a.url } : {}),
      last_launched: a.used_at,
      launch: a.opens === 'anywhere' ? 'open_result' : undefined,
      ...blank,
      ...(Object.hasOwnProperty.call(this.local, a.id) ? this.local[a.id] : {}),
    }));
  }
  private async launchDetails(id: string, value: Local) {
    const { folder, command, launches, sketch_id } = value;
    const local = { folder, command, launches, sketch_id };
    await this.files.saveLaunch(id, local);
    this.local = { ...this.local, [id]: local };
    this.changed();
  }
  async saveApp(app: LibraryApp, base?: W.App, prior?: LibraryApp) {
    if (!this.online || !this.localReady) {
      this.warn('Reconnect to save your launch details.');
      return false;
    }
    const { id, name, kind, status, summary, project_id, url } = app;
    const fields = { name, kind, status, summary, project_id, ...(url || base && 'url' in base ? { url: url || null } : {}) };
    const patch: Partial<W.AppFields> = base ? changed(base, fields) : fields;
    if (!base || app.command !== prior?.command) patch.has_command = !!app.command;
    if (base && app.last_launched !== prior?.last_launched) patch.used_at = app.last_launched;
    const before = prior ?? blank;
    const localChange =
      app.command !== before.command || app.folder !== before.folder || app.sketch_id !== before.sketch_id;
    const finish: Finish = async (receipt) => {
      if (!localChange && app.launches === before.launches) return;
      await this.launchDetails(id, app);
      if (localChange && base) {
        const undo = () => this.launchDetails(id, before);
        if (receipt) receipt.local = undo;
        else this.undo.push({ label: 'Saved on this PC.', local: undo });
        this.changed();
      }
    };
    if (!Object.keys(patch).length) {
      try {
        this.clear();
        await finish();
        return true;
      } catch {
        this.warn('Could not save the launch details on this PC.');
        return false;
      }
    }
    return this.apply(
      patch.used_at ? '' : name + (base ? ' updated in Library.' : ' added to Library.'),
      () =>
        base
          ? this.store.change('app', base, patch)
          : this.store.createApp({ id, ...fields, has_command: !!app.command }),
      finish,
    );
  }
  /** The server keeps web addresses. An older one does not know the field and would refuse it. */
  get keepsAddresses() {
    return this.store.snapshot.library.some((a) => 'url' in a);
  }
  /** For "Jump back in". */
  async opened(id: string) {
    const base = this.store.snapshot.library.find((a) => a.id === id),
      prior = this.apps.find((a) => a.id === id);
    if (base && prior && this.localReady && this.can('library.change'))
      await this.saveApp({ ...prior, last_launched: new Date().toISOString(), launches: prior.launches + 1 }, base, prior);
  }
  libraryAdapter(store: LibraryStore): LibraryStore {
    return {
      ...store,
      apps: async () => this.apps,
      saveApps: async () => {
        throw Error('Save one Library item at a time.');
      },
      saveResult: async (project) => {
        const prior = this.apps.find((a) => a.project_id === project);
        const base = this.store.snapshot.library.find((a) => a.id === prior?.id);
        if (base) {
          if (!(await this.apply('Saved to Library.', () => this.store.change('app', base, { status: 'ready' }))))
            throw Error('Could not save this page.');
        } else {
          const name = this.store.snapshot.projects.find((p) => p.id === project)?.name ?? 'Builder result';
          const app = newApp(name);
          const id = this.resultIds.get(project) ?? app.id;
          this.resultIds.set(project, id);
          if (!(await this.saveApp({ ...app, id, status: 'ready', project_id: project })))
            throw Error('Could not save this page.');
        }
        this.resultIds.delete(project);
      },
      canSaveResult: () =>
        !this.loading &&
        this.can('builder.project.result') &&
        (this.can('library.change') || this.can('library.create')),
    };
  }
}

// Cold offline starts use only the last successful owner for this exact
// connection and profile. A refusal or older hello retires that association.
function cachedScope(connection: string): { server: string; person: string; ops: string } | undefined {
  try {
    const row = JSON.parse(stored('bobportal.work.last') ?? 'null');
    if (connection && row?.connection === connection && row.key === looks.get().owner) {
      const [server, person] = JSON.parse(row.key);
      if (typeof server === 'string' && typeof person === 'string' && typeof row.ops === 'string')
        return { server, person, ops: row.ops };
    }
  } catch {
    /* No usable connection record. */
  }
}
export function useWorkDesk(
  hello: Hello | null,
  ready: boolean,
  client: PortalClient,
  invoke: NativeInvoke,
  connection: string,
  offline: boolean,
) {
  const cached = useMemo(() => (!hello && offline ? cachedScope(connection) : undefined), [hello, connection, offline]);
  const server = hello?.identity.gateway ?? cached?.server,
    person = hello?.identity.sub ?? cached?.person,
    ops = hello?.offers?.join(' ') ?? cached?.ops;
  const desk = useMemo(
    () =>
      server &&
      person &&
      ops &&
      ops
        .split(' ')
        .some((op) =>
          ['calendar.list', 'today', 'projects.board', 'tasks.list', 'library.list', 'decided.list'].includes(op),
        )
        ? new WorkDesk(client, invoke, { server, person }, ops.split(' '))
        : null,
    [client, invoke, server, person, ops],
  );
  const [, render] = useReducer((n) => n + 1, 0);
  useEffect(() => {
    if (!desk) return;
    const unsubscribe = desk.subscribe(render);
    const timer = setInterval(desk.tick, 30000);
    window.addEventListener('storage', desk.storageChanged);
    window.addEventListener('focus', desk.tick);
    document.addEventListener('visibilitychange', desk.tick);
    return () => {
      unsubscribe();
      desk.dispose();
      clearInterval(timer);
      window.removeEventListener('storage', desk.storageChanged);
      window.removeEventListener('focus', desk.tick);
      document.removeEventListener('visibilitychange', desk.tick);
    };
  }, [desk]);
  useEffect(() => {
    if (!hello || !ready) {
      if (offline) desk?.offlineStart();
      return;
    }
    if (connection) remember('bobportal.work.last', desk ? JSON.stringify({ connection, key: desk.key, ops }) : '');
    if (!desk) return;
    void desk.connect();
    return () => desk.disconnect();
  }, [desk, ready, hello, connection, ops, offline]);
  // A lost write followed by a native refusal can park the request before
  // the listener reports an outage. Resume if the shell still has a link.
  useEffect(() => {
    if (!desk || !ready || !hello || desk.online || desk.loading) return;
    const retry = setTimeout(() => {
      if (!desk.online) void desk.connect();
    }, 5000);
    return () => clearTimeout(retry);
  }, [desk, ready, hello, desk?.online, desk?.loading]);
  return desk;
}
