// The working window: a website or a page beside its chat, or over the Library.
// Bob asks for it with a step on this PC, a person with Open. The websites themselves and the
// addresses of pages come from the native side; nothing here gives a page any of Bob's commands.
import { createContext, useContext, useSyncExternalStore } from 'react';
import type { NativeInvoke } from '../workbench/workbench-client';
import type { PortalClient } from './portal-client';
import type { BuilderPreviewData } from './portal-protocol';
import { isTransportFault, toPortalError } from './portal-protocol';
import type { WorkDesk } from './work-desk';
import type { App, SavedChange } from './work-protocol';
import { decodePreview } from './BuilderPreview';
import { keepCover } from './LibraryPage';

/** The place over the Library. Every other spot is the id of a chat. */
export const LIBRARY = 'library';
export type Place = { x: number; y: number; width: number; height: number };
export type Width = 'phone' | 'tablet' | 'pc';
export const WIDTHS: Record<Width, number> = { phone: 390, tablet: 768, pc: 1280 };
export type Target =
  | { kind: 'app'; id: string }
  | { kind: 'site'; url: string }
  | { kind: 'project'; conversation: string; path: string }
  | { kind: 'file'; path: string; token: string; url: string }
  /** What a reply changed: the id of its record, or its steps on this PC. Neither: all versions. */
  | { kind: 'changes'; conversation: string; reply?: string; steps?: string[] };
/** `link`, `forget` and `more` are questions; the others only tell. `count`: files saved since the person closed that line,
    or with `again` the files that were not saved while Bob asked. */
export type Ask = { n: number; kind: 'link' | 'forget' | 'more' | 'again' | 'saved' | 'refused' | 'large' | 'print' | 'near' | 'unreached' | 'unsafe'; url: string; name: string; count?: number };
export const isQuestion = (ask: Pick<Line, 'kind'>) => ['link', 'forget', 'more'].includes(ask.kind);
/** One line at a time: a question first, then files that are missing, else the newest. */
export const firstOf = (asks: Ask[]) => asks.find(isQuestion) ?? asks.find(a => a.kind === 'again') ?? asks[asks.length - 1];
type SiteState = { url: string; title: string; loading: boolean };
type Page = { token: string; url: string; app?: string; sha?: string | null };
export type Pane = {
  n: number;
  spot: string;
  key: string;
  target: Target;
  name: string;
  what: 'website' | 'page' | 'picture' | 'changes';
  /** `waiting`: Bob has it ready and nobody sees it yet. */
  state: 'waiting' | 'opening' | 'ready' | 'failed';
  begun: boolean;
  /** Closed, and only here until the page has handed over what was typed last. */
  leaving?: boolean;
  problem: string;
  /** The server's or the window's own word for it, for Bob. */
  code: string;
  /** Behind the chat in a small window, still running. */
  tucked: boolean;
  /** Bob opened it: the keyboard stays where the person is typing. */
  byBob: boolean;
  site?: { id: string; home: string };
  page?: Page;
  /** Counts up when the frame has to start again at the same address. */
  turn: number;
  loaded: boolean;
  width?: Width;
  errors: string[];
  broken: boolean;
  newer: boolean;
  mark: unknown;
  asks: Ask[];
  /** What was typed in a page that is not in the Library, for as long as it is open. */
  typed: Record<string, string>;
  saveNote: string;
  hint: string;
};
export type Line = { n: number; kind: 'browser' | 'stopped' | 'signin' | Ask['kind']; name: string; url?: string; key?: string; target?: Target; spot: string; at?: Seen; site?: string; count?: number };
/** What the person looks at: a chat, or another part of Bob. */
export type Seen = { view: string; chat?: string };
/** Shown outside this window: a website in a window of its own, or a page. */
type Outside = { name: string; key: string; spot: string; target: Target; app?: string; what: Pane['what'] };
export type PageAsk = {
  id: string; conversation_id: string; action: string; page?: string | null; width?: string | null; token?: string | null; url?: string | null;
};
export type Host = {
  invoke: NativeInvoke;
  client: PortalClient;
  desk: () => WorkDesk | null;
  /** Brings this chat's pane into view if the chat is in front of the person. */
  sees: (spot: string) => boolean;
  opens: () => 'auto' | 'open' | 'closed';
};

const SAY: Record<string, string> = {
  window_not_ready: "Bob's window did not answer. Try again in a moment.",
  window_other_kind: 'The window shows websites, web pages and pictures. Use pc_open for this file.',
  window_app_unknown: 'No app with this name is in the Library.',
  window_app_empty: 'This app has no page and no web address yet.',
};
class WindowFault extends Error {
  constructor(readonly code: string) { super(SAY[code]); }
}
const failed = (code: string, reason = SAY[code]) => ({ status: 'failed', code, reason });
/** Codes of the window and of the Library's pages go to Bob as they are. */
const codeOf = (e: unknown) => {
  const code = e instanceof WindowFault ? e.code : toPortalError(e).code;
  return /^(window|page)_\w+$/.test(code) ? code : 'window_not_ready';
};
function problem(e: unknown) {
  if (e instanceof WindowFault) return e.message;
  const fault = toPortalError(e);
  if (isTransportFault(fault)) return 'Could not reach Bob. Try again in a moment.';
  return fault.detail && !/[{}]|\w_\w/.test(fault.detail) ? fault.detail : 'This could not be opened. Please try again.';
}

/** A web address as a person types it, complete, or null. The server has the same rule. */
export function webAddress(text: string) {
  const typed = text.trim(), web = /^https?:\/\//i.test(typed);
  if (!typed || typed.length > 2000 || /\s/.test(typed) || !web && /^[^/?#]*(:\/\/|:(?!\d))/.test(typed)) return null;
  try {
    const url = new URL(web ? typed : 'https://' + typed);
    if (url.username || url.password || !web && !/[.:]/.test(url.host) && url.hostname !== 'localhost') return null;
    return url.href;
  } catch { return null; }
}
export function siteName(url: string) {
  try { return new URL(url).host.replace(/^www\./, ''); } catch { return url; }
}
/** docs.example.com and www.example.com are one website. example.co.uk needs three parts, example.com two. */
export function sameSite(a: string, b: string) {
  const base = (url: string) => {
    const host = siteName(url).replace(/:\d+$/, ''), parts = host.split('.');
    if (/^[\d.]+$|^\[/.test(host)) return host;
    const [second = '', last] = parts.slice(-2);
    return parts.slice(last?.length === 2 && second.length <= 3 ? -3 : -2).join('.');
  };
  return base(a) === base(b);
}
/** Google and OpenAI often refuse their sign-in inside another program. */
export const refusesSignIn = (url: string) => /^(accounts\.google\.(com?\.)?[a-z]{2,3}|auth0?\.openai\.com|login\.openai\.com)$/.test(siteName(url));

export function targetKey(target: Target) {
  switch (target.kind) {
    case 'app': return 'app:' + target.id;
    case 'site': return 'host:' + siteName(target.url).replace(/:\d+$/, '');
    case 'project': return 'project:' + target.conversation + ':' + target.path;
    case 'file': return 'file:' + target.path;
    case 'changes': return 'changes:' + target.conversation;
  }
}
const lastPart = (path: string) => path.split(/[\\/]/).filter(Boolean).pop() ?? path;
const isPicture = (path: string) => /\.(png|jpe?g|gif|webp|svg)$/i.test(path);
const isPage = (path: string) => /\.html?$/i.test(path);

/** The app a chat is about: the title the Library gave it, else the only app of its project. The server decides the same way. */
export function chatApp(apps: App[], chat?: { title?: string | null; project_id?: string | null } | null) {
  if (!chat) return;
  const named = apps.filter(a => ('App · ' + a.name).slice(0, 120) === chat.title);
  const own = named.length === 1 ? named : apps.filter(a => chat.project_id && a.project_id === chat.project_id);
  const app = own.length === 1 ? own[0] : undefined;
  return app && opensHere(app) ? app : undefined;
}
export const opensHere = (app: App) => !!app.url || !!app.page || app.opens === 'anywhere';
const appMark = (app: App) => app.url || (app.page?.sha256 ?? app.app?.updated_at ?? '');

const BROWSER = 'bobportal.window.browser';
function browserKeys(): string[] {
  try {
    const rows = JSON.parse(localStorage.getItem(BROWSER) ?? '[]');
    return Array.isArray(rows) ? rows.filter(row => typeof row === 'string') : [];
  } catch { return []; }
}
// Lives as long as this window of Bob. When a page kept Bob from answering, the native side
// starts this window again, and this record is still there; closing or reloading clears it.
const RUNNING = 'bob.page.running';
const session = (change?: string | null) => {
  try {
    if (change === undefined) return sessionStorage.getItem(RUNNING);
    if (change === null) sessionStorage.removeItem(RUNNING);
    else sessionStorage.setItem(RUNNING, change);
  } catch { /* Then a page that hung is only gone. */ }
  return null;
};
/** What did not open, in plain words. */
export const unreached = (kind: string, url: string) => kind === 'near' ? `This leads to ${siteName(url)}, on this PC or in the home network. Bob does not let websites go there.`
  : kind === 'unsafe' ? `${siteName(url)} could not prove that it is the real one: its certificate is not valid. So Bob did not open it.`
  : `${siteName(url)} could not be reached. Check the address and the internet connection, or try again in a moment.`;
/** What Bob's part of a page sends stays far below this. A page that sends more would fill the memory of the PC. */
export function meter() {
  let since = 0, count = 0, size = 0;
  const weigh = (value: unknown): number => typeof value === 'string' ? value.length : Array.isArray(value) ? value.length : 0;
  return (data: unknown) => {
    const now = Date.now(), row = data && typeof data === 'object' ? data as Record<string, unknown> : {};
    if (now - since > 1000) { since = now; count = size = 0; }
    count++;
    for (const key of ['text', 'href', 'remove']) size += weigh(row[key]);
    if (row.set && typeof row.set === 'object') for (const [key, value] of Object.entries(row.set)) size += key.length + weigh(value);
    return count > 100 || size > 4_000_000;
  };
}
export const FLOOD = 'This page sent more than Bob can take, so he closed it.';
/** A page tells what was typed 300 ms after the last change. */
const HANDOVER = 400;
const sleep = (ms: number) => new Promise<void>(done => setTimeout(done, ms));
const within = <T,>(work: Promise<T>, ms: number) => Promise.race([work, sleep(ms).then(() => undefined)]);
const cut = (text: unknown) => String(text ?? '').slice(0, 300);
/** The name without the number a second file of that name gets in the Downloads folder. */
const plain = (name: string) => name.replace(/ \(\d+\)(?=(\.[^.]*)?$)/, '');
let count = 0;

export class PageWindows {
  panes: Pane[] = [];
  lines: Line[] = [];
  full = false;
  /** The one on the screen. */
  active?: Pane;
  /** Bob is not reachable now. */
  away = false;
  private seen?: Seen;
  version = 0;
  private listeners = new Set<() => void>();
  private states = new Map<string, SiteState>();
  private outside = new Map<string, Outside>();
  private told = new Set<string>();
  /** Failed before `site_open` had answered. */
  /** Names of the files a website could not save, because Bob had not been allowed yet. */
  private missed = new Map<string, string[]>();
  private failures = new Map<string, { url: string; failed: string }>();
  private meters = new WeakMap<Pane, ReturnType<typeof meter>>();
  private unsaved = new Map<string, { set: Record<string, string>; remove: Set<string> }>();
  private saving = new Map<string, Promise<void>>();
  private moves = new Map<string, { last: string; next?: { place: Place; visible: boolean }; busy: boolean }>();
  constructor(readonly host: Host) {
    const row = session();
    session(null);
    try {
      const { name, spot, target, at } = JSON.parse(row ?? 'null') ?? {};
      if (typeof name === 'string' && typeof spot === 'string') this.lines = [{ n: ++count, kind: 'stopped', name, spot, target, at }];
    } catch { /* No page was open. */ }
  }
  quiet = () => { session(null); };
  subscribe = (listener: () => void) => { this.listeners.add(listener); return () => { this.listeners.delete(listener); }; };
  private changed() {
    this.version++;
    const running = [this.active, ...this.panes].find(p => p?.page) ?? [...this.outside.values()].find(o => o.what !== 'website');
    session(running ? JSON.stringify({ name: running.name, spot: running.spot, target: running.target, at: this.seen }) : null);
    for (const listener of this.listeners) listener();
  }
  looksAt(view: string, chat?: string) { this.seen = { view, chat }; this.changed(); }
  setAway(away: boolean) { if (this.away !== away) { this.away = away; this.changed(); } }
  private call<T>(command: string, args: Record<string, unknown>) { return this.host.invoke<T>(command, args); }
  private quietly(command: string, args: Record<string, unknown>) { void this.call(command, args).catch(() => undefined); }

  pane = (spot?: string | null) => this.changesIn(spot) ?? this.pageIn(spot);
  /** The changes lie over the page of their chat. It is still there when they close. */
  private changesIn = (spot?: string | null) => this.panes.find(p => p.spot === spot && p.what === 'changes');
  private pageIn = (spot?: string | null) => this.panes.find(p => p.spot === spot && p.what !== 'changes' && !p.leaving);
  state = (pane: Pane): SiteState => (pane.site && this.states.get(pane.site.id)) || { url: pane.site?.home ?? '', title: '', loading: !pane.loaded };
  inBrowser = (key: string) => browserKeys().includes(key);
  setBrowser(key: string, on: boolean) {
    const rows = browserKeys().filter(row => row !== key);
    try { localStorage.setItem(BROWSER, JSON.stringify(on ? [...rows, key] : rows)); } catch { /* For this time only. */ }
    this.changed();
  }

  private address(target: Target) {
    if (target.kind === 'site') return target.url;
    return target.kind === 'app' ? this.host.desk()?.store.snapshot.library.find(a => a.id === target.id)?.url ?? undefined : undefined;
  }
  /** A person pressed Open. */
  open(target: Target, spot: string, name = ''): Pane | undefined {
    if (target.kind === 'changes') return this.showChanges(target, spot);
    const url = this.address(target), key = targetKey(target), here = this.pageIn(spot), over = this.changesIn(spot);
    if (over) this.close(over);
    if (url && this.inBrowser(key)) { void this.browse(url, { name: name || siteName(url), key, target, spot }); return; }
    if (here?.key === key && ['ready', 'opening'].includes(here.state)) { here.tucked = false; this.changed(); return here; }
    return this.put(target, spot, name);
  }
  private showChanges(target: Target, spot: string) {
    const here = this.changesIn(spot);
    if (here) { this.update(here, { target, tucked: false, turn: here.turn + 1 }); return here; }
    return this.add({ target, spot, key: targetKey(target), name: 'Changes', what: 'changes', state: 'ready', byBob: false });
  }
  private put(target: Exclude<Target, { kind: 'changes' }>, spot: string, name: string, state: Pane['state'] = 'opening', byBob = false) {
    const key = targetKey(target);
    // One copy of an app at a time: two would keep over each other what is typed.
    // A website stays as it is, unless nobody looks yet: the native side only gives it another place.
    for (const old of this.panes.filter(p => p.spot === spot || p.key === key)) this.drop(old, !!old.site && old.key === key && state !== 'waiting');
    for (const [id, old] of this.outside) if (old.key === key) { if (old.what === 'website') this.outside.delete(id); else this.leave(id, old); }
    return this.add({ spot, key, target, state, byBob,
      name: name || (target.kind === 'site' ? siteName(target.url) : target.kind === 'app' ? '' : lastPart(target.path)),
      what: target.kind === 'site' || this.address(target) ? 'website' : 'path' in target && isPicture(target.path) ? 'picture' : 'page' });
  }
  private add(row: Pick<Pane, 'spot' | 'key' | 'target' | 'state' | 'byBob' | 'name' | 'what'>): Pane {
    const pane: Pane = { n: ++count, begun: false, problem: '', code: '', tucked: false, turn: 0, loaded: false,
      errors: [], broken: false, newer: false, mark: undefined, asks: [], typed: {}, saveNote: '', hint: '', ...row };
    this.panes = [...this.panes, pane];
    this.changed();
    return pane;
  }
  private leave(id: string, old: Outside) {
    this.outside.delete(id);
    if (old.what === 'website') this.quietly('site_close', { id });
    else this.quietly('page_close', { token: id });
  }
  private release(pane: Pane) {
    if (pane.site) { this.quietly('site_close', { id: pane.site.id }); this.states.delete(pane.site.id); this.moves.delete(pane.site.id); }
    // A page on this PC is already open while it waits for the person.
    const token = pane.page?.token ?? (pane.target.kind === 'file' ? pane.target.token : undefined);
    if (token) this.quietly('page_close', { token });
    pane.site = pane.page = undefined;
  }
  private drop(pane: Pane, keep = false) {
    if (this.active === pane) this.full = false;
    if (pane.leaving) return;
    if (!keep && pane.page?.app) {
      pane.leaving = true;
      setTimeout(() => { this.panes = this.panes.filter(p => p !== pane); this.release(pane); this.changed(); }, HANDOVER);
      return;
    }
    this.panes = this.panes.filter(p => p !== pane);
    if (!keep) this.release(pane);
    else if (pane.site) this.moves.delete(pane.site.id);
  }
  close(pane: Pane) { this.drop(pane); this.changed(); }
  reset() {
    for (const pane of this.panes) this.release(pane);
    for (const [id, old] of this.outside) this.leave(id, old);
    this.panes = []; this.lines = []; this.full = false;
    this.changed();
  }
  update(pane: Pane, change: Partial<Pane>) {
    Object.assign(pane, change);
    this.changed();
  }
  setFull(full: boolean) { this.full = full; this.changed(); }
  /** Bob had it ready; now somebody looks. */
  reveal(pane: Pane) { if (pane.state === 'waiting') this.update(pane, { state: 'opening' }); }
  retry(pane: Pane) { this.release(pane); this.update(pane, { state: 'opening', begun: false, problem: '', loaded: false, broken: false, errors: [] }); }
  say(line: Omit<Line, 'n'>) {
    this.lines = [...this.lines.filter(l => l.kind !== line.kind || l.key !== line.key), { ...line, n: ++count }].slice(-3);
    this.changed();
  }
  done(line: Line) { this.lines = this.lines.filter(l => l !== line); this.changed(); }

  private async browse(url: string, line?: Omit<Line, 'n' | 'kind'>) {
    await this.call('page_link', { url });
    if (line) this.say({ ...line, kind: 'browser', url });
  }
  link(url: string) { return this.browse(url).catch(() => undefined); }

  private async app(id: string, fresh = false) {
    const desk = this.host.desk();
    if (!desk) throw new WindowFault('window_not_ready');
    const find = () => desk.store.snapshot.library.find(a => a.id === id);
    // Bob often shows an app right after he made or changed it.
    if (fresh) await within(desk.refresh(), 3000);
    for (let n = 0; fresh && !find() && n < 8; n++) { await sleep(500); await within(desk.refresh(), 2000); }
    const app = find();
    if (!app) throw new WindowFault('window_app_unknown');
    if (!opensHere(app)) throw new WindowFault('window_app_empty');
    return app;
  }
  private async read(pane: Pane): Promise<Page> {
    const { target } = pane, { client } = this.host;
    if (target.kind === 'site' || target.kind === 'changes') throw new WindowFault('window_not_ready');
    if (target.kind === 'file') return { token: target.token, url: target.url };
    // What was typed just before, in the copy that is closing now.
    if (target.kind === 'app') {
      if (pane.page || this.panes.some(p => p.leaving && p.key === pane.key)) await sleep(HANDOVER);
      await within(this.saving.get(target.id) ?? Promise.resolve(), 3000);
    }
    const data: BuilderPreviewData = target.kind === 'app' ? await client.libraryPreview(target.id) : await client.builderPreview(target.conversation, target.path);
    if (data.truncated || !data.bytes_b64) throw new Error('This page is too large to open here.');
    let html: string, files = {};
    if (data.mime.startsWith('image/')) {
      html = '<!doctype html><meta charset="utf-8"><style>html,body{height:100%;margin:0}body{display:grid;place-items:center}img{max-width:100%;max-height:100%}</style><img alt="" src="picture">';
      files = { picture: { mime: data.mime, b64: data.bytes_b64 } };
    } else if (data.mime === 'text/html') html = decodePreview(data).text;
    else throw new WindowFault('window_other_kind');
    const app = target.kind === 'app' && data.saved ? target.id : undefined;
    const opened = await this.call<{ token: string; url: string }>('page_open', { name: pane.name, html, files, store: app ? data.saved!.store : pane.typed });
    const sha = data.provenance?.sha256;
    if (target.kind === 'app') {
      const desk = this.host.desk(), row = desk?.store.snapshot.library.find(a => a.id === target.id);
      if (desk && row && sha) void keepCover(desk, row, html, sha).catch(() => undefined);
    }
    return { ...opened, app, sha };
  }
  private has(pane: Pane) { return !pane.leaving && this.panes.includes(pane); }
  /** The pane is on the screen and has its place: open what belongs into it. */
  async begin(pane: Pane, place: Place) {
    if (pane.state !== 'opening' || pane.begun) return;
    pane.begun = true;
    try {
      const { target } = pane;
      let url = target.kind === 'site' ? target.url : undefined;
      if (target.kind === 'app') {
        const app = await this.app(target.id);
        pane.name = app.name; pane.mark = appMark(app); url = app.url ?? undefined;
        void this.host.desk()?.opened(app.id);
      }
      pane.what = url ? 'website' : pane.what === 'website' ? 'page' : pane.what;
      this.changed();
      if (url) {
        const site = await this.call<{ id: string; host: string }>('site_open', { key: pane.key, url, name: pane.name, place, host: 'pane' });
        if (site.host === 'window') {
          this.outside.set(site.id, { ...pane, app: undefined });
          if (this.has(pane)) this.close(pane);
          return;
        }
        pane.site = { id: site.id, home: url };
        const early = this.failures.get(site.id);
        if (early) { this.siteFailed(site.id, early); return; }
      } else pane.page = await this.read(pane);
      if (!this.has(pane)) { this.release(pane); return; }
      if (target.kind === 'file') pane.mark = await this.call<unknown>('page_stamp', { token: target.token }).catch(() => undefined);
      if (this.has(pane)) this.update(pane, { state: 'ready' });
      this.trim();
    } catch (e) { this.fail(pane, e); }
  }
  private fail(pane: Pane, e: unknown) { if (this.has(pane)) this.update(pane, { state: 'failed', problem: problem(e), code: codeOf(e) }); }
  /** A few hidden ones stay alive. The oldest open again when somebody returns to them. */
  private trim() {
    const live = this.panes.filter(p => p.state === 'ready' && p !== this.active && !['file', 'changes'].includes(p.target.kind));
    for (const pane of live.slice(0, Math.max(0, live.length - 2))) this.again(pane);
  }
  private again(pane: Pane) { this.release(pane); this.update(pane, { state: 'opening', begun: false, loaded: false }); }
  /** Only the newest place counts; an older one must not arrive after it. */
  place(pane: Pane, place: Place, visible: boolean) {
    const id = pane.site?.id;
    if (!id) return;
    const move = this.moves.get(id) ?? { last: '', busy: false };
    this.moves.set(id, move);
    const key = visible ? JSON.stringify(place) : 'hidden';
    if (move.last === key) return;
    move.last = key; move.next = { place, visible };
    if (move.busy) return;
    move.busy = true;
    void (async () => {
      try { while (move.next) { const next = move.next; move.next = undefined; await this.call('site_place', { id, ...next }); } }
      catch {
        // It was closed after a long time out of sight. The sign-in is still there.
        if (this.has(pane) && pane.site?.id === id) this.again(pane);
      } finally { move.busy = false; }
    })();
  }

  go(pane: Pane, action: 'back' | 'forward' | 'reload' | 'home') { if (pane.site) this.quietly('site_go', { id: pane.site.id, action }); }
  async reload(pane: Pane) {
    if (pane.site) { this.go(pane, 'reload'); return; }
    if (pane.state !== 'ready') return this.retry(pane);
    try {
      if (pane.target.kind === 'app') pane.mark = appMark(await this.app(pane.target.id));
      const old = pane.page, page = await this.read(pane);
      if (!this.has(pane)) { this.quietly('page_close', { token: page.token }); return; }
      if (old && old.token !== page.token) this.quietly('page_close', { token: old.token });
      if (pane.target.kind === 'file') pane.mark = await this.call<unknown>('page_stamp', { token: page.token }).catch(() => undefined);
      this.update(pane, { page, turn: pane.turn + 1, loaded: false, errors: [], broken: false, newer: false });
    } catch (e) { this.fail(pane, e); }
  }
  async ownWindow(pane: Pane) {
    try {
      if (pane.site) {
        // The first address again: it stays where it is and only moves.
        const site = await this.call<{ id: string }>('site_open', { key: pane.key, url: pane.site.home, name: pane.name, place: { x: 0, y: 0, width: 1000, height: 760 }, host: 'window' });
        this.outside.set(site.id, { ...pane, app: undefined });
      } else if (pane.page) {
        await this.reload(pane);
        if (!pane.page || pane.state !== 'ready') return;
        await this.call('page_window', { token: pane.page.token, name: pane.name });
        this.outside.set(pane.page.token, { ...pane, app: pane.page.app });
      }
      this.drop(pane, true);
      this.changed();
    } catch (e) { this.fail(pane, e); }
  }
  /** What is on the screen now, or the address the app begins with. */
  openInBrowser(pane: Pane) { void this.link(this.state(pane).url || pane.site?.home || ''); }
  alwaysInBrowser(row: Pane | Line) {
    const url = 'state' in row ? row.site?.home : row.url;
    if (!url || !row.key) return;
    this.setBrowser(row.key, true);
    if ('state' in row) this.close(row);
    else {
      for (const [id, old] of this.outside) if (old.key === row.key) this.leave(id, old);
      this.done(row);
    }
    void this.browse(url, { name: row.name, key: row.key, target: row.target, spot: row.spot }).catch(() => undefined);
  }
  openHereAgain(line: Line) {
    if (line.key) this.setBrowser(line.key, false);
    this.done(line);
    if (line.target) this.open(line.target, line.spot, line.name);
  }
  async forget(pane: Pane) {
    this.release(pane);
    try {
      await this.call('site_forget', { key: pane.key });
      this.update(pane, { state: 'opening', begun: false, loaded: false, asks: [], hint: 'The sign-ins of ' + pane.name + ' are gone from this PC.' });
    } catch (e) { this.fail(pane, e); }
  }
  answer(pane: Pane, ask: Ask, yes: boolean) {
    this.update(pane, { asks: pane.asks.filter(a => a !== ask) });
    if (yes && (ask.kind === 'link' || ask.kind === 'print')) void this.link(ask.url);
    if (yes && ask.kind === 'forget') void this.forget(pane);
    if (pane.site) this.files(pane.site.id, ask.kind, yes);
  }
  answerLine(line: Line, yes: boolean) {
    this.done(line);
    if (yes && line.url && (line.kind === 'link' || line.kind === 'print')) void this.link(line.url);
    if (line.site) this.files(line.site, line.kind, yes);
  }
  /** The answer about more files. What was missed does not come by itself: a file of the page or of a form cannot be asked for again. */
  private files(id: string, kind: Line['kind'], yes: boolean) {
    if (kind === 'more') this.quietly('site_go', { id, action: yes ? 'save' : 'no' });
    if (kind === 'more' && yes) this.tellMissed(id);
    else if (kind === 'more' || kind === 'again') this.missed.delete(id);
  }
  private tellMissed(id: string) {
    const [name, ...more] = this.missed.get(id) ?? [], pane = this.panes.find(p => p.site?.id === id), out = this.outside.get(id);
    if (pane) this.update(pane, { asks: [...pane.asks.filter(a => a.kind !== 'again'), ...(name === undefined ? [] : [{ n: ++count, kind: 'again' as const, url: '', name, count: more.length + 1 }])] });
    else if (out) {
      this.lines = this.lines.filter(l => l.kind !== 'again' || l.site !== id);
      if (name === undefined) this.changed(); else this.say({ kind: 'again', name, spot: out.spot, site: id, count: more.length + 1 });
    }
  }
  ask(pane: Pane, kind: Ask['kind'], url = '', name = '') {
    const same = pane.asks.find(a => a.kind === kind);
    // A question stays as it is until it is answered. Of the lines that only tell, the newest counts.
    if (same && isQuestion(same)) return;
    const row: Ask = { n: ++count, kind, url: url.slice(0, 2000), name: cut(name), ...(kind === 'saved' ? { count: (same?.count ?? 0) + 1 } : {}) };
    this.update(pane, { asks: [...pane.asks.filter(a => a !== same), row] });
  }

  // What the native side tells.
  siteState = (row: SiteState & { id: string; closed?: boolean; failed?: string }) => {
    const { id, url, title, loading } = row;
    if (typeof id !== 'string' || typeof url !== 'string') return;
    if (row.closed) return this.siteClosed(id);
    if (row.failed) return this.siteFailed(id, { url, failed: row.failed });
    this.states.set(id, { url, title: cut(title), loading: !!loading });
    const pane = this.panes.find(p => p.site?.id === id), out = this.outside.get(id);
    if (pane && !loading) pane.loaded = true;
    if (out && refusesSignIn(url) && !this.told.has(id)) {
      this.told.add(id);
      this.say({ kind: 'signin', name: out.name, url: this.address(out.target) ?? url, key: out.key, spot: out.spot, target: out.target });
    }
    this.changed();
  };
  private siteFailed(id: string, row: { url: string; failed: string }) {
    const pane = this.panes.find(p => p.site?.id === id), out = this.outside.get(id), kind = row.failed === 'near' || row.failed === 'unsafe' ? row.failed : 'unreached';
    this.failures.delete(id);
    if (out) this.say({ kind, name: out.name, url: row.url, spot: out.spot });
    else if (!pane) this.failures.set(id, row);
    // Something of it is on the screen already, and stays there.
    else if (this.states.has(id)) this.ask(pane, kind, row.url);
    else {
      this.release(pane);
      this.update(pane, { state: 'failed', problem: unreached(kind, row.url), code: 'window_site_unreached' });
    }
  }
  private siteClosed(id: string) {
    this.states.delete(id); this.moves.delete(id); this.outside.delete(id); this.told.delete(id); this.failures.delete(id); this.missed.delete(id);
    const pane = this.panes.find(p => p.site?.id === id);
    if (!pane) return;
    // Out of sight it was closed to save memory, and opens again on return. In sight the website closed itself.
    if (pane === this.active) this.close(pane); else this.again(pane);
  }
  siteAsk = (row: { id: string; kind: Ask['kind']; url: string; name: string }) => {
    if (!['link', 'more', 'saved', 'refused', 'large', 'print'].includes(row.kind)) return;
    const missed = this.missed.get(row.id) ?? [], file = plain(cut(row.name));
    if (row.kind === 'more' && missed.length < 1000) this.missed.set(row.id, [...missed, file]);
    if (row.kind === 'saved' && missed.includes(file)) {
      missed.splice(missed.indexOf(file), 1);
      if ([...this.lines, ...this.panes.find(p => p.site?.id === row.id)?.asks ?? []].some(a => a.kind === 'again')) this.tellMissed(row.id);
    }
    const pane = this.panes.find(p => p.site?.id === row.id), out = this.outside.get(row.id);
    if (pane) this.ask(pane, row.kind, String(row.url ?? ''), row.name);
    else if (out && !(isQuestion(row) && this.lines.some(l => l.kind === row.kind && l.site === row.id)))
      this.say({ kind: row.kind, name: row.kind === 'link' || row.kind === 'print' ? out.name : cut(row.name), url: String(row.url ?? '').slice(0, 2000), spot: out.spot, site: row.id,
        ...(row.kind === 'saved' ? { count: (this.lines.find(l => l.kind === 'saved')?.count ?? 0) + 1 } : {}) });
  };
  pageClosed = ({ token }: { token: string }) => {
    if (!this.outside.delete(token)) for (const pane of this.panes.filter(p => p.page?.token === token)) this.drop(pane);
    this.changed();
  };
  pageSaved = ({ token, set, remove }: { token: string; set?: unknown; remove?: unknown }) => {
    const pane = this.panes.find(p => p.page?.token === token);
    this.typed({ set, remove }, pane?.page?.app ?? this.outside.get(token)?.app, pane);
  };
  /** Words of the page in this frame. It can send all of these without a click, so nothing here acts by itself. */
  frame(pane: Pane, data: unknown) {
    if (!this.panes.includes(pane) || !pane.page) return;
    const over = this.meters.get(pane) ?? meter();
    this.meters.set(pane, over);
    if (over(data)) { this.release(pane); this.update(pane, { state: 'failed', problem: FLOOD, code: 'window_page_flood' }); return; }
    const row = data as Record<string, unknown> | null;
    if (!row || row.bob !== 1) return;
    if (row.op === 'ready' && !pane.loaded) this.update(pane, { loaded: true });
    if (row.op === 'save') this.typed(row, pane.page?.app, pane);
    if (row.op === 'link' && typeof row.href === 'string') {
      const url = webAddress(row.href);
      if (url && !pane.asks.some(a => a.kind === 'link')) this.ask(pane, 'link', url);
    }
    if (row.op === 'console' && ['error', 'blocked'].includes(String(row.level)) && pane.errors.length < 10)
      this.update(pane, { errors: [...pane.errors, cut(row.level === 'blocked' ? 'Blocked: ' + row.text : row.text)], broken: pane.broken || row.level === 'error' });
  }

  private typed(row: { set?: unknown; remove?: unknown }, app: string | undefined, pane?: Pane) {
    const set = Object.fromEntries(Object.entries(row.set && typeof row.set === 'object' ? row.set : {}).filter(([, v]) => typeof v === 'string')) as Record<string, string>;
    const remove = Array.isArray(row.remove) ? row.remove.filter((k): k is string => typeof k === 'string') : [];
    if (!app) {
      if (pane && JSON.stringify([pane.typed, set]).length < 1_100_000) {
        Object.assign(pane.typed, set);
        for (const key of remove) delete pane.typed[key];
      }
      return;
    }
    this.keep(app, { set, remove });
  }
  private keep(app: string, { set, remove }: SavedChange, older = false) {
    const now = this.unsaved.get(app) ?? { set: {}, remove: new Set<string>() };
    for (const [key, value] of Object.entries(set)) if (!older || !(key in now.set) && !now.remove.has(key)) { now.set[key] = value; now.remove.delete(key); }
    for (const key of remove) if (!older || !(key in now.set)) { delete now.set[key]; now.remove.add(key); }
    this.unsaved.set(app, now);
    if (!this.saving.has(app)) this.saving.set(app, this.send(app).finally(() => this.saving.delete(app)));
  }
  private async send(app: string) {
    const note = (saveNote: string) => { const pane = this.panes.find(p => p.page?.app === app); if (pane && pane.saveNote !== saveNote) this.update(pane, { saveNote }); };
    for (let row; (row = this.unsaved.get(app));) {
      this.unsaved.delete(app);
      const change = { set: row.set, remove: [...row.remove] };
      if (!Object.keys(change.set).length && !change.remove.length) continue;
      try { await this.host.client.librarySave(app, change); note(''); }
      catch (e) {
        const fault = toPortalError(e);
        if (!isTransportFault(fault) && !['not_dispatched', 'unavailable', 'rate_limited'].includes(fault.code)) { note(problem(e)); return; }
        note('Not kept yet. Bob is not reachable; it is tried again.');
        const newer = this.unsaved.get(app);
        this.unsaved.set(app, { set: { ...change.set, ...newer?.set }, remove: new Set([...change.remove.filter(k => !newer || !(k in newer.set)), ...newer?.remove ?? []]) });
        for (const key of newer?.remove ?? []) delete this.unsaved.get(app)!.set[key];
        await sleep(Math.max(3, fault.retry_after_seconds ?? 0) * 1000);
      }
    }
  }
  /** It is in the Library now: go on there, with what was typed so far. */
  moveToLibrary(pane: Pane, id: string) {
    const typed = pane.typed;
    if (Object.keys(typed).length && 'url' in (this.host.desk()?.store.snapshot.library.find(a => a.id === id) ?? {})) this.keep(id, { set: typed, remove: [] });
    void within(this.saving.get(id) ?? Promise.resolve(), 3000).then(() => { if (this.has(pane)) this.put({ kind: 'app', id }, pane.spot, pane.name); });
  }

  /** The app was changed while it is open. Nothing reloads by itself. */
  libraryChanged() {
    for (const pane of this.panes) {
      if (pane.target.kind !== 'app' || pane.state !== 'ready' || pane.newer) continue;
      const { id } = pane.target, app = this.host.desk()?.store.snapshot.library.find(a => a.id === id);
      if (app && pane.mark !== undefined && appMark(app) !== pane.mark) this.update(pane, { newer: true });
    }
  }
  async look(pane: Pane) {
    const { target, page } = pane;
    if (pane.state !== 'ready' || pane.newer || !page) return;
    let changed = false;
    try {
      if (target.kind === 'file') changed = pane.mark !== undefined && JSON.stringify(await this.call('page_stamp', { token: page.token })) !== JSON.stringify(pane.mark);
      if (target.kind === 'project') changed = (await this.host.client.builderPreview(target.conversation, target.path)).provenance?.sha256 !== page.sha;
    } catch { return; }
    if (changed && this.has(pane) && pane.page === page) this.update(pane, { newer: true });
  }
  showNewer(pane: Pane) {
    // A website app whose address changed opens at the new one.
    if (pane.site && pane.target.kind !== 'changes') this.put(pane.target, pane.spot, pane.name); else void this.reload(pane);
  }

  /** Bob's step `pc.window`. Every request gets its answer, within 20 seconds. */
  asked = async (row: PageAsk) => {
    let result: unknown;
    try { result = await within(this.show(row), 18000) ?? failed('window_not_ready'); }
    catch (e) { result = failed(codeOf(e), problem(e)); }
    this.quietly('page_answer', { id: row.id, result });
  };
  private target({ page, token, url, conversation_id }: PageAsk): Exclude<Target, { kind: 'changes' }> {
    const wanted = String(page ?? '');
    if (token && url) return { kind: 'file', path: wanted, token, url };
    if (wanted.startsWith('app:')) return { kind: 'app', id: wanted.slice(4) };
    if (wanted.startsWith('project:')) {
      const path = wanted.slice(8);
      if (!isPage(path) && !isPicture(path)) throw new WindowFault('window_other_kind');
      return { kind: 'project', conversation: conversation_id, path };
    }
    const address = /^https?:/i.test(wanted) ? webAddress(wanted) : null;
    if (!address) throw new WindowFault('window_other_kind');
    return { kind: 'site', url: address };
  }
  private async show(row: PageAsk): Promise<unknown> {
    const spot = row.conversation_id, before = this.pageIn(spot);
    if (row.action === 'close') {
      if (before) this.close(before);
      for (const [id, old] of this.outside) if (old.spot === spot) this.leave(id, old);
      return { status: 'done', ...(before ? { kind: before.what, title: before.name } : {}), errors: [] };
    }
    const target = this.target(row), key = targetKey(target);
    const app = target.kind === 'app' ? await this.app(target.id, true) : undefined;
    const name = app?.name ?? '', url = app ? app.url : target.kind === 'site' ? target.url : undefined;
    const width = row.width && row.width in WIDTHS && !url ? row.width as Width : undefined;
    const say = (pane: Pane, shown: string) => {
      const { title, url: at } = this.state(pane), site = pane.what === 'website';
      return { status: 'done', kind: pane.what, title: cut(site && title || pane.name), ...(site ? { url: at || url } : {}), errors: pane.errors.slice(0, 10), shown };
    };
    if (url && this.inBrowser(key)) {
      await this.browse(url, { name: name || siteName(url), key, target, spot });
      return { status: 'done', kind: 'website', title: name || siteName(url), url, errors: [], shown: 'browser' };
    }
    if (url && [...this.outside.values()].some(o => o.key === key)) {
      const { id } = await this.call<{ id: string }>('site_open', { key, url, name: name || siteName(url), place: { x: 0, y: 0, width: 1000, height: 760 }, host: 'window' });
      const now = this.states.get(id);
      return { status: 'done', kind: 'website', title: cut(now?.title || name || siteName(url)), url: now?.url || url, errors: [], shown: 'window' };
    }
    const seen = this.host.opens() !== 'closed' && this.host.sees(spot);
    let pane = this.pageIn(spot);
    const over = this.changesIn(spot);
    if (over && seen) this.close(over);
    if (seen && pane?.key === key && pane.state === 'ready' && !(app && url && pane.site?.home !== url)) {
      pane.tucked = false;
      if (target.kind === 'file') {
        if (pane.page && pane.page.token !== target.token) this.quietly('page_close', { token: pane.page.token });
        pane.target = target; pane.page = { token: target.token, url: target.url };
      }
      pane.loaded = false;
      await this.reload(pane);
      this.changed();
    } else pane = this.put(target, spot, name, seen ? 'opening' : 'waiting', true);
    if (width) this.update(pane, { width });
    if (!seen) return say(pane, 'waiting');
    const until = Date.now() + 12000, waits = () => pane!.state === 'opening' || pane!.state === 'ready' && !pane!.loaded;
    while (this.has(pane) && waits() && Date.now() < until) await sleep(50);
    if (pane.state === 'failed') return failed(pane.code, pane.problem);
    if (!this.has(pane)) return [...this.outside.values()].some(o => o.key === key) ? say(pane, 'window') : failed('window_not_ready');
    // Errors at the start are the ones Bob can still put right in this reply.
    if (pane.page) await sleep(1500);
    return say(pane, 'pane');
  }
}

export const PageWindowContext = createContext<{ windows: PageWindows; open: (target: Target, name?: string) => void } | null>(null);
/** Opens something where the person is: over the Library, else beside the chat. */
export const useOpenPage = () => useContext(PageWindowContext);
const none = () => () => undefined;
export function useWindows(windows?: PageWindows) {
  useSyncExternalStore(windows?.subscribe ?? none, () => windows?.version ?? 0);
}
