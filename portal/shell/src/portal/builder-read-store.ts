import { useEffect, useState } from 'react';
import type { PortalClient } from './portal-client';
import type { BuilderApproval, BuilderModeState, PortalError } from './portal-protocol';
import { builderTime, isRateLimited, portalMessage, toPortalError } from './portal-protocol';
import { builderTerminal, validBuilderApproval, validBuilderMode } from './builder-read-validation';

// Stores are scoped to a native connection, owner scope and conversation. No
// timer survives the last subscriber; cached terminal records survive navigation.
export const APPROVAL_GONE = 'This request is no longer available.';
const stores = new WeakMap<PortalClient, Map<string, BuilderReadStore>>();
const retryDeadlines = new WeakMap<PortalClient, number>();
export class BuilderReadStore {
  mode: BuilderModeState | null = null;
  records = new Map<string, BuilderApproval>();
  stopCount = 0;
  archived = false;
  absent = false; // this Bob has no Builder
  private put(id:string, record:BuilderApproval) {
    this.recordErrors.delete(id);
    this.records.set(id,record);
  }
  recordErrors = new Map<string, string>();
  error = '';
  fault: PortalError | null = null;
  private listeners = new Set<() => void>();
  private ids = new Map<string, number>();
  private timer: ReturnType<typeof setTimeout> | undefined;
  private flight: Promise<void> | null = null;
  private next = 0;
  private scheduledAt = Infinity;
  private lastRead = 0;
  private failures = 0;
  private versions = new Map<string, number>();
  private live = false;
  constructor(private client: PortalClient, private conversation: string) {}
  private emit = () => this.listeners.forEach(f => f());
  private wake = () => {
    if (!this.error && this.mode?.mode === 'yolo' && builderTime(this.mode.expires_at) <= Date.now()) this.next = 0;
    if (document.visibilityState !== 'hidden') this.schedule(0);
  };
  private changed = (event: Event) => {
    const id = (event as CustomEvent<{ conversation_id?: string }>).detail?.conversation_id;
    if (id && id !== this.conversation) return;
    this.next = 0; this.wake();
  };
  setLive = (live: boolean) => {
    if (this.live === live) return;
    this.live = live;
    if (live) this.schedule(30000);
    else if (!this.waiting()) this.unschedule();
  };
  // A decision can block on a command. Read its state while the decision
  // request is still outstanding, including when no reply is streaming.
  watchDecision() {
    let active = true;
    let timer: ReturnType<typeof setTimeout>;
    const poll = async () => {
      if (this.running) return;
      await this.refresh();
      if (active && !this.error && !this.running) timer = setTimeout(poll, 1000);
    };
    timer = setTimeout(poll, 250);
    return () => { active = false; clearTimeout(timer); };
  }
  async afterStop() {
    // A read sent before the Stop acknowledgement can still say running.
    await this.flight;
    // Stop needs an immediate read even within a polling interval.
    this.lastRead = 0;
    await this.refresh(true);
  }
  get running() {
    return [...this.records.values()].some(r=>r.execution_state==='running' && !builderTerminal(r));
  }
  private waiting = () => this.running || [...this.ids.keys()].some(id => !this.recordErrors.has(id) &&
    (!this.records.has(id) || !builderTerminal(this.records.get(id)!))) ||
    [...this.records.values()].some(r => r.state === 'pending' && builderTime(r.expires_at) > Date.now());
  subscribe(listener: () => void, id?: string) {
    this.listeners.add(listener);
    if (id) this.ids.set(id, (this.ids.get(id) ?? 0) + 1);
    if (this.listeners.size === 1) {
      document.addEventListener('visibilitychange', this.wake);
      window.addEventListener('online', this.wake);
      window.addEventListener('focus', this.wake);
      window.addEventListener('bob-builder-changed', this.changed);
    }
    if (!this.error && (this.listeners.size === 1 || !this.mode || id && !this.records.has(id))) this.next = 0;
    // Effects register all cards before this microtask starts the shared read.
    queueMicrotask(() => { if (this.listeners.size) void this.read(); });
    return () => {
      this.listeners.delete(listener);
      if (id) { const n = this.ids.get(id)! - 1; if (n) this.ids.set(id, n); else this.ids.delete(id); }
      if (!this.listeners.size) {
        this.unschedule();
        document.removeEventListener('visibilitychange', this.wake);
        window.removeEventListener('online', this.wake);
        window.removeEventListener('focus', this.wake);
        window.removeEventListener('bob-builder-changed', this.changed);
      }
    };
  }
  private unschedule() {
    clearTimeout(this.timer);
    this.scheduledAt = Infinity;
  }
  private schedule(delay: number) {
    const now = Date.now(), due = Math.max(now + delay, this.next);
    if (!this.listeners.size || (due > now && due >= this.scheduledAt)) return;
    this.unschedule();
    this.scheduledAt = due;
    this.timer = setTimeout(() => { this.scheduledAt = Infinity; void this.read(); }, due - now);
  }
  setRecord = (id: string, record: BuilderApproval | null) => {
    this.versions.set(id, (this.versions.get(id) ?? 0) + 1);
    if (record) this.put(id, record); else this.records.delete(id);
    if (record?.execution_state==='running') {
      this.next = Math.min(this.next || Infinity, Date.now()+1000);
      this.schedule(0);
    }
    this.emit();
  };
  setMode = (mode: BuilderModeState | null) => { this.mode = mode; this.emit(); };
  refresh = async (explicit = false) => {
    if (explicit || !this.error) { this.next = 0; this.recordErrors.clear(); }
    const delay = this.lastRead + 1000 - Date.now();
    if (!this.flight && this.running && delay > 0) {
      // Share the scheduled poll with callers awaiting a fresh record.
      await new Promise(resolve=>setTimeout(resolve,delay));
      if (!this.listeners.size || !this.running) return;
    }
    return this.read();
  };
  async read(): Promise<void> {
    if (this.flight) return this.flight;
    this.next = Math.max(this.next, retryDeadlines.get(this.client) ?? 0);
    if (document.visibilityState === 'hidden') { this.schedule(30000); return; }
    if (this.running) this.next = Math.max(this.next,this.lastRead+1000);
    if (Date.now() < this.next) { this.schedule(0); return; }
    this.unschedule();
    this.lastRead = Date.now();
    const versions = new Map(this.versions);
    this.flight = (async () => {
      try {
        const mode = await this.client.builderModeGet(this.conversation);
        if (!validBuilderMode(mode, this.conversation)) throw new Error('Invalid server mode record.');
        if (!this.mode || BigInt(mode.revision) >= BigInt(this.mode.revision)) this.mode = mode;
        for (const record of mode.approval_records ?? []) {
          if (!validBuilderApproval(record, this.conversation, record.approval_id)) throw new Error('Invalid server approval record.');
          if (versions.get(record.approval_id) === this.versions.get(record.approval_id)) this.put(record.approval_id, record);
        }
        // The unchanged shipping broker supports mode.get, not a new opcode.
        // Pending records ride that batched response. Historical IDs are read
        // once, at most two per tick, and shared by every duplicate card.
        const returned = new Set((mode.approval_records ?? []).map(r => r.approval_id));
        // Running commands can leave the pending batch before their card mounts.
        const running = [...this.records.values()].filter(r=>r.execution_state==='running').map(r=>r.approval_id);
        const unknown = [...new Set([...running, ...this.ids.keys()])].filter(id => !this.recordErrors.has(id) &&
          (!this.records.has(id) || !builderTerminal(this.records.get(id)!) && !returned.has(id))).slice(0, 2);
        for (const id of unknown) {
          try {
            const record = await this.client.builderApprovalGet(id);
            if (!validBuilderApproval(record, this.conversation, id)) { this.recordErrors.set(id, 'Invalid server approval record.'); continue; }
            if (versions.get(id) === this.versions.get(id)) this.put(id, record);
          } catch (e) {
            const code = toPortalError(e).code;
            if (versions.get(id) !== this.versions.get(id)) continue;
            if (['approval_not_found', 'not_found', 'gateway_http_404'].includes(code)) {
              this.records.delete(id);
              this.recordErrors.set(id, APPROVAL_GONE);
            } else if (['forbidden', 'gateway_http_403'].includes(code)) this.recordErrors.set(id, code);
            else throw e;
          }
        }
        this.error = ''; this.fault = null; this.failures = 0; this.absent = false;
        this.next = this.running ? this.lastRead + 1000 : Date.now() + (this.waiting() ? 15000 : 30000);
      } catch (e) {
        const error = toPortalError(e);
        // Both mode and historical approval reads check the project binding.
        // The broker passes through the 409 with the server code as its detail.
        if (this.archived && error.code === 'gateway_http_409' && error.detail === 'builder_project_binding_changed') {
          this.mode = null;
          this.error = ''; this.fault = null; this.failures = 0;
          this.next = 0;
          for (const [id,row] of this.records) if (!builderTerminal(row)) this.records.delete(id);
          return;
        }
        // A Bob without the Builder has no such requests, so nothing went unread.
        if (error.code === 'operation_unavailable' && error.detail === 'installed_builder_profile_required' && !this.records.size && !this.ids.size) {
          this.absent = true;
          this.error = ''; this.fault = null; this.failures = 0;
          this.next = Date.now() + 30000;
          return;
        }
        this.fault = error;
        this.error = `Reconnecting · ${portalMessage(error)}`;
        // Native transports that cannot carry Retry-After still get a bounded
        // conservative delay. Focus/online events cannot bypass this deadline.
        const delay = Math.max((error.retry_after ?? (isRateLimited(error) ? 30 : 0)) * 1000, Math.min(120000, 5000 * 2 ** this.failures++));
        this.next = Date.now() + delay + Math.random() * 1000;
        if (isRateLimited(error) || error.retry_after) retryDeadlines.set(this.client, this.next);
      } finally {
        this.flight = null; this.emit();
        // Completed/idle conversations wake on tagged server changes, focus,
        // navigation or an explicit refresh; only live/pending work is polled.
        if (this.error || (!this.archived || this.mode) && (this.live || this.waiting())) this.schedule(0);
        else if (!this.error && this.mode?.mode === 'yolo' && builderTime(this.mode.expires_at) > Date.now()) {
          this.next = builderTime(this.mode.expires_at); this.schedule(0);
        }
      }
    })();
    return this.flight;
  }
}

export function builderReadStore(client: PortalClient, conversation: string, scope: string, connection = '') {
  let entries = stores.get(client);
  if (!entries) { entries = new Map(); stores.set(client, entries); }
  const key = JSON.stringify([scope, conversation, connection]);
  let store = entries.get(key);
  if (!store) { store = new BuilderReadStore(client, conversation); entries.set(key, store); }
  return store;
}
export function useBuilderRead(client: PortalClient, conversation: string, scope: string, connection?: string, id?: string, enabled = true) {
  const store = builderReadStore(client, conversation, scope, connection);
  const [, render] = useState(0);
  useEffect(() => enabled ? store.subscribe(() => render(n => n + 1), id) : undefined, [store, id, enabled]);
  return store;
}
