import { useEffect, useLayoutEffect, useRef, useState, type KeyboardEvent, type ReactNode } from 'react';
import { listen } from '@tauri-apps/api/event';
import type { NativeInvoke } from '../workbench/workbench-client';
import { FLOOD, LIBRARY, WIDTHS, firstOf, meter, refusesSignIn, sameSite, siteName, unreached, useWindows, webAddress, type Ask, type Line, type Pane, type PageWindows, type Place, type Width } from './page-window';
import './page-window.css';

const icons = {
  back: 'M15 5l-7 7 7 7', reload: 'M19 12a7 7 0 1 1-2-5l2 2M19 4v5h-5', lock: 'M6 11h12v9H6zM8 11V8a4 4 0 0 1 8 0v3',
  open: 'M10 5H5v14h14v-5M14 4h6v6M20 4l-9 9', full: 'M4 9V4h5M15 4h5v5M20 15v5h-5M9 20H4v-5', small: 'M9 4v5H4M20 9h-5V4M15 20v-5h5M4 15h5v5',
  more: 'M5 12h.01M12 12h.01M19 12h.01', close: 'M6 6l12 12M18 6L6 18',
  phone: 'M8 3h8v18H8zM11 18h2', tablet: 'M5 3h14v18H5zM11 18h2', pc: 'M3 5h18v11H3zM8 20h8M12 16v4',
};
const Icon = ({ name }: { name: keyof typeof icons }) => <svg viewBox="0 0 24 24" width="16" height="16" aria-hidden="true" fill="none"
  stroke="currentColor" strokeWidth={name === 'more' ? 2.6 : 1.7} strokeLinecap="round" strokeLinejoin="round"><path d={icons[name]} /></svg>;
function Tool({ icon, label, onClick, ...rest }: { icon: keyof typeof icons; label: string; onClick: () => void; [more: string]: unknown }) {
  return <button type="button" className="page-tool" aria-label={label} title={label} onClick={onClick} {...rest}><Icon name={icon} /></button>;
}

/** Where the pane is, in CSS pixels of this window, and whether anything of Bob lies over it.
    A website lies above all that Bob draws, so it must leave for a menu, a question or an approval. */
export function lookAt(slot: HTMLElement): { place: Place; clear: boolean } | null {
  // The size of everything is a setting of the look. Some web views leave it out of their measures.
  const whole = slot.closest('.portal')?.getBoundingClientRect().width ?? 0;
  const k = whole && Math.abs(window.innerWidth / whole - 1) > .02 ? window.innerWidth / whole : 1;
  const box = slot.getBoundingClientRect();
  const left = Math.max(0, box.left * k), top = Math.max(0, box.top * k);
  const width = Math.min(window.innerWidth, box.right * k) - left, height = Math.min(window.innerHeight, box.bottom * k) - top;
  if (width < 40 || height < 40) return null;
  const steps = (size: number, most: number) => { const n = Math.max(2, Math.ceil(size / most)); return Array.from({ length: n + 1 }, (_, i) => 2 + (size - 4) * i / n); };
  // Close enough together that not even one line of a menu fits between two points.
  const clear = steps(height, 28).every(y => steps(width, 120).every(x => slot.contains(document.elementFromPoint(left + x, top + y))));
  return { place: { x: Math.round(left), y: Math.round(top), width: Math.round(width), height: Math.round(height) }, clear };
}

function Menu({ children }: { children: ReactNode }) {
  const [open, show] = useState(false), box = useRef<HTMLDivElement>(null), trigger = useRef<HTMLButtonElement>(null);
  const items = () => [...box.current?.querySelectorAll<HTMLButtonElement>('[role^=menuitem]:not(:disabled)') ?? []];
  useEffect(() => {
    if (!open) return;
    items()[0]?.focus();
    const away = (e: PointerEvent) => { if (!box.current?.contains(e.target as Node)) show(false); };
    // A press inside the page itself never reaches this window.
    const left = () => { if (document.activeElement?.tagName === 'IFRAME') show(false); };
    document.addEventListener('pointerdown', away);
    window.addEventListener('blur', left);
    return () => { document.removeEventListener('pointerdown', away); window.removeEventListener('blur', left); };
  }, [open]);
  function key(e: KeyboardEvent) {
    if (!open) return;
    if (e.key === 'Escape') { e.stopPropagation(); e.preventDefault(); show(false); trigger.current?.focus(); }
    if (e.key === 'Tab') show(false);
    const step = { ArrowDown: 1, ArrowUp: -1 }[e.key], all = items();
    if (step) { e.preventDefault(); all[(all.indexOf(document.activeElement as HTMLButtonElement) + step + all.length) % all.length]?.focus(); }
  }
  return <div className="page-menu" ref={box} onKeyDown={key}>
    <button type="button" className="page-tool" ref={trigger} aria-label="More for this page" title="More" aria-haspopup="menu" aria-expanded={open} onClick={() => show(!open)}><Icon name="more" /></button>
    {open && <div role="menu" aria-label="More for this page" onClick={() => { show(false); trigger.current?.focus(); }}>{children}</div>}
  </div>;
}

function Note({ children, alert, close }: { children: ReactNode; alert?: boolean; close?: () => void }) {
  return <div className={'page-note' + (alert ? ' warn' : '')} role={alert ? 'alert' : 'status'}>{children}
    {close && <button type="button" className="page-tool" aria-label="Close this line" title="Close" onClick={close}><Icon name="close" /></button>}</div>;
}
/** A yes. The question comes up where the page was a moment ago, so the second half of a double-click could land here.
    It counts only after the button was on the screen for a second without a move or a press. */
function Yes({ className, onClick, children }: { className: string; onClick: () => void; children: ReactNode }) {
  const button = useRef<HTMLButtonElement>(null), wait = useRef(0), pressed = useRef(false), [ready, setReady] = useState(false);
  const again = () => { wait.current = 1000; setReady(false); };
  useEffect(() => {
    let frame = 0, before = performance.now(), last = '';
    const look = () => {
      const now = performance.now(), { left, top, width, height } = button.current!.getBoundingClientRect(), at = [left, top, width, height].map(Math.round).join();
      if (at !== last || pressed.current) { last = at; again(); }
      // A page can hold this window for a while. Time in which nothing was drawn does not count.
      else if (wait.current > 0 && (wait.current -= Math.min(now - before, 100)) <= 0) setReady(true);
      before = now; frame = window.requestAnimationFrame(look);
    };
    const up = () => { pressed.current = false; };
    look();
    window.addEventListener('pointerup', up, true); window.addEventListener('pointercancel', up, true);
    return () => { window.cancelAnimationFrame(frame); window.removeEventListener('pointerup', up, true); window.removeEventListener('pointercancel', up, true); };
  }, []);
  return <button type="button" ref={button} className={className} aria-disabled={!ready} onPointerDown={() => { if (!ready) { pressed.current = true; again(); } }}
    onClick={() => { if (ready) onClick(); else again(); }}>{children}</button>;
}
/** The question names the site; the whole address stands below it, because a page can send one without a click. */
function Question({ ask, name, answer }: { ask: Ask | Line; name: string; answer: (yes: boolean) => void }) {
  const no = () => answer(false), yes = () => answer(true), more = (ask.count ?? 1) - 1;
  if (ask.kind === 'link') return <Note alert><span>Open <strong>{siteName(ask.url ?? '')}</strong> in your browser?<code>{ask.url}</code></span>
    <button type="button" onClick={no}>No</button><Yes className="primary" onClick={yes}>Open in browser</Yes></Note>;
  if (ask.kind === 'forget') return <Note alert><span>Forget the sign-ins of <strong>{name}</strong> on this PC? You then sign in again.</span>
    <button type="button" onClick={no}>Keep them</button><Yes className="danger" onClick={yes}>Forget</Yes></Note>;
  if (ask.kind === 'more') return <Note alert><span>This website wants to save more files in your Downloads folder. The next one is <strong>{ask.name}</strong>.</span>
    <button type="button" onClick={no}>No</button><Yes className="primary" onClick={yes}>Allow more files</Yes></Note>;
  if (ask.kind === 'again') return <Note alert close={no}><span>While Bob asked, <strong>{ask.name}</strong>{more > 0 ? ` and ${more} more ${more === 1 ? 'file' : 'files'} were` : ' was'} not saved. Now press the download on the website again.</span></Note>;
  if (ask.kind === 'print') return <Note close={no}><span>Bob cannot print. Open this page in your browser and print it there.</span>
    {ask.url && <Yes className="" onClick={yes}>Open in browser</Yes>}</Note>;
  return <Note close={no}><span>{ask.kind === 'near' || ask.kind === 'unreached' || ask.kind === 'unsafe' ? unreached(ask.kind, ask.url ?? '')
    : ask.kind === 'saved' ? <><strong>{ask.name}</strong>{more > 0 ? ` and ${more} more ${more === 1 ? 'file' : 'files'} are` : ' is'} in your Downloads folder.</>
    : <><strong>{ask.name || 'This file'}</strong> was not saved. {ask.kind === 'large' ? 'It is larger than 2 GB.' : 'Bob does not download programs from a website.'} Use your browser for it.</>}</span></Note>;
}

const AWAY = 'Bob is not reachable. What you type now is kept when he is back, so leave this window of Bob open until then.';
export type PageWindowProps = {
  windows: PageWindows;
  active?: Pane;
  /** The pane lies over the chat, which has no room beside it. */
  covers: boolean;
  /** Something in this chat or anywhere in Bob waits for an answer that this pane hides. */
  needs: string;
  onNeeds: () => void;
  /** Changes when a reply has ended, so that a new version is noticed. */
  replies: unknown;
  toLibrary: (pane: Pane) => void;
  inLibrary: (pane: Pane) => 'yes' | 'can' | 'no';
  fix: (row: { name: string; spot: string; errors: string[]; target?: Pane['target'] }) => void;
  /** What Bob draws there himself: the changes of a chat. */
  changes?: (target: Extract<Pane['target'], { kind: 'changes' }>, turn: number) => ReactNode;
};

function PaneView({ pane, windows, covers, needs, onNeeds, active, replies, toLibrary, inLibrary, fix, changes }: Omit<PageWindowProps, 'active'> & { pane: Pane; active: boolean }) {
  const section = useRef<HTMLElement>(null), slot = useRef<HTMLDivElement>(null), frame = useRef<HTMLIFrameElement>(null);
  const [room, setRoom] = useState({ width: 0, height: 0 }), [clear, setClear] = useState(true), [quiet, silence] = useState('');
  const site = pane.what === 'website', state = windows.state(pane), full = windows.full && active;
  const shown = active && pane.state !== 'waiting';

  useLayoutEffect(() => {
    if (!shown || !slot.current || typeof ResizeObserver === 'undefined') return;
    const measure = () => { if (slot.current) setRoom({ width: slot.current.clientWidth, height: slot.current.clientHeight }); };
    const observer = new ResizeObserver(measure);
    observer.observe(slot.current); measure();
    return () => observer.disconnect();
  }, [shown]);
  useEffect(() => {
    if (!shown || pane.state !== 'opening' || !slot.current) return;
    const { place } = lookAt(slot.current) ?? { place: { x: 0, y: 0, width: 800, height: 600 } };
    void windows.begin(pane, place);
  });
  // The site is a view of its own. It follows this place, and leaves as soon as something of Bob lies over it.
  const placed = pane.site?.id;
  useEffect(() => {
    if (!placed) return;
    const follow = () => {
      const seen = shown && slot.current ? lookAt(slot.current) : null, free = !!seen?.clear;
      windows.place(pane, seen?.place ?? { x: 0, y: 0, width: 0, height: 0 }, free);
      setClear(free || !shown);
    };
    follow();
    if (!shown) return;
    const soon = () => { requestAnimationFrame(follow); };
    const timer = window.setInterval(follow, 200), observer = typeof ResizeObserver === 'undefined' ? null : new ResizeObserver(soon);
    if (slot.current) observer?.observe(slot.current);
    for (const event of ['click', 'keyup', 'resize']) window.addEventListener(event, soon, true);
    return () => { window.clearInterval(timer); observer?.disconnect(); for (const event of ['click', 'keyup', 'resize']) window.removeEventListener(event, soon, true); };
  }, [placed, shown, pane, windows]);
  useEffect(() => {
    if (!shown || pane.byBob) return;
    const opener = document.activeElement as HTMLElement | null, here = section.current;
    here?.focus({ preventScroll: true });
    return () => { const at = document.activeElement; if (opener?.isConnected && (!at || at === document.body || here?.contains(at))) opener.focus(); };
  }, [shown]);
  useEffect(() => {
    const hear = (e: MessageEvent) => { if (frame.current && e.source === frame.current.contentWindow) windows.frame(pane, e.data); };
    window.addEventListener('message', hear);
    return () => window.removeEventListener('message', hear);
  }, [pane, windows]);
  const file = pane.target.kind === 'file' && pane.state === 'ready';
  useEffect(() => {
    if (!shown || !file) return;
    const timer = window.setInterval(() => { if (!document.hidden) void windows.look(pane); }, 3000);
    return () => window.clearInterval(timer);
  }, [shown, file, pane, windows]);
  useEffect(() => { if (shown && pane.target.kind === 'project') void windows.look(pane); }, [replies]);
  useEffect(() => {
    if (pane.target.kind !== 'project') return;
    const back = () => void windows.look(pane);
    window.addEventListener('bob-files-back', back);
    return () => window.removeEventListener('bob-files-back', back);
  }, [pane, pane.target, windows]);
  useEffect(() => {
    if (!full) return;
    const leave = (e: globalThis.KeyboardEvent) => { if (e.key === 'Escape' && !e.defaultPrevented && !document.querySelector('dialog[open]')) windows.setFull(false); };
    document.addEventListener('keydown', leave);
    return () => document.removeEventListener('keydown', leave);
  }, [full, windows]);

  const wide = pane.width ? WIDTHS[pane.width] : 0, fit = wide && room.width ? Math.min(1, room.width / wide) : 1;
  const sized = wide ? { width: wide, height: room.height / fit, transform: `scale(${fit})`, marginLeft: Math.max(0, (room.width - wide * fit) / 2) } : undefined;
  const elsewhere = site && pane.site && pane.state === 'ready' && !!state.url && !sameSite(state.url, pane.site.home), signIn = site && refusesSignIn(state.url);
  const name = pane.name || 'App', ask = firstOf(pane.asks), drawn = pane.target.kind === 'changes', library = drawn ? 'no' : inLibrary(pane);
  const own = pane.target.kind === 'app';
  // One line at a time; a question comes first.
  const note = ask ? <Question key={ask.n} ask={ask} name={name} answer={yes => windows.answer(pane, ask, yes)} />
    : pane.newer ? <Note><span>A new version is ready.</span><button type="button" className="primary" onClick={() => windows.showNewer(pane)}>Show</button></Note>
    : pane.broken ? <Note close={() => windows.update(pane, { broken: false })}><span>Something on this page did not work.</span>
      <button type="button" onClick={() => { windows.update(pane, { broken: false }); fix(pane); }}>Ask Bob to fix it</button></Note>
    : signIn && quiet !== 'signin' ? <Note close={() => silence('signin')}><span>This sign-in is often refused inside other programs. If it does not work, open {name} in your browser.</span>
      <Yes className="" onClick={() => void windows.link(pane.site!.home)}>Open in browser</Yes><Yes className="" onClick={() => windows.alwaysInBrowser(pane)}>Always for this app</Yes></Note>
    : elsewhere && quiet !== siteName(state.url) ? <Note close={() => silence(siteName(state.url))}><span>You are on <strong>{siteName(state.url)}</strong>.</span>
      <button type="button" onClick={() => windows.go(pane, 'home')}>Back to {name}</button></Note>
    : pane.hint ? <Note close={() => windows.update(pane, { hint: '' })}><span>{pane.hint}</span></Note> : null;
  const at = siteName(state.url || pane.site?.home || '');
  return <section ref={section} className={'page-window' + (full ? ' full' : '')} data-look="window" data-id="page" hidden={!shown} aria-label={name} tabIndex={-1}>
    <header>
      {covers && !full && pane.spot !== LIBRARY && <button type="button" onClick={() => windows.update(pane, { tucked: true })}>Back to chat</button>}
      <div className="page-name">
        <strong title={name}>{name}</strong>
        {site && at && <span className={/^https:/.test(state.url || pane.site?.home || '') ? undefined : 'open-site'} title={state.url || pane.site?.home}>
          {/^https:/.test(state.url || pane.site?.home || '') ? <><Icon name="lock" /><span className="sr-only">Secure connection to </span></> : <em>not secure</em>} {at}</span>}
      </div>
      <div className="page-tools">
        {site && <Tool icon="back" label="Back" disabled={!pane.site} onClick={() => windows.go(pane, 'back')} />}
        {pane.what === 'page' && <div className="seg" role="group" aria-label="Width of the page">
          {(['phone', 'tablet', 'pc'] as Width[]).map(width => { const word = { phone: 'Phone', tablet: 'Tablet', pc: 'PC' }[width], on = pane.width === width;
            return <button key={width} type="button" aria-label={word} aria-pressed={on} title={on ? 'Use the whole width again' : `Show it as wide as a ${word === 'PC' ? word : word.toLowerCase()}`}
              onClick={() => windows.update(pane, { width: on ? undefined : width })}><Icon name={width} /><span>{word}</span></button>; })}
        </div>}
        {!drawn && <><Tool icon="reload" label="Reload" disabled={pane.state === 'opening'} onClick={() => void windows.reload(pane)} />
        <Tool icon="open" label="Own window" disabled={pane.state !== 'ready'} onClick={() => void windows.ownWindow(pane)} /></>}
        <Tool icon={full ? 'small' : 'full'} label={full ? 'Leave full window' : 'Full window'} aria-pressed={full} onClick={() => windows.setFull(!full)} />
        {(site || library !== 'no') && <Menu>
          {site ? <>
            <button type="button" role="menuitem" onClick={() => windows.openInBrowser(pane)}>Open in browser</button>
            <button type="button" role="menuitem" onClick={() => windows.alwaysInBrowser(pane)}>Always open in my browser</button>
            <button type="button" role="menuitem" onClick={() => windows.ask(pane, 'forget')}>Forget sign-ins</button>
            {!own && library !== 'no' && <button type="button" role="menuitem" disabled={library === 'yes'} onClick={() => toLibrary(pane)}>{library === 'yes' ? 'In your Library' : 'Add to Library'}</button>}
          </> : <button type="button" role="menuitem" disabled={library === 'yes'} onClick={() => toLibrary(pane)}>{library === 'yes' ? 'In your Library' : 'Put in my Library'}</button>}
        </Menu>}
        <Tool icon="close" label={'Close ' + name} onClick={() => windows.close(pane)} />
      </div>
      {site && shown && pane.state !== 'failed' && (pane.state === 'opening' || state.loading) && <span className="page-loading" />}
    </header>
    {(full || covers) && needs && <Note alert><span>{needs}</span><button type="button" className="primary" onClick={onNeeds}>Show</button></Note>}
    {note}
    <div className={'page-slot' + (wide ? ' sized' : '') + (drawn ? ' drawn' : '')} ref={slot} aria-label={site ? 'Website ' + at : undefined} role={site ? 'group' : undefined}>
      {pane.target.kind === 'changes' ? shown && changes?.(pane.target, pane.turn) : pane.state === 'failed' ? <div className="page-empty"><p role="alert">{pane.problem}</p><div>
        <button type="button" onClick={() => windows.retry(pane)}>Try again</button>
        <button type="button" onClick={() => fix({ ...pane, errors: [pane.problem] })}>Ask Bob to fix it</button></div></div>
        : pane.page ? <iframe key={pane.page.token + pane.turn} ref={frame} title={name} src={pane.page.url} sandbox="allow-scripts allow-forms" referrerPolicy="no-referrer"
          style={sized} onLoad={() => { if (!pane.loaded) windows.update(pane, { loaded: true }); }} />
        : <div className="page-empty"><p role="status">{pane.state === 'opening' || clear ? `Opening ${name === 'App' ? 'the app' : name}…` : `${name} is still open. It comes back when nothing lies over it.`}</p></div>}
    </div>
    {pane.page && pane.what === 'page' && <footer>{pane.saveNote || pane.page.app && windows.away ? <span role="alert">{pane.saveNote || AWAY}</span> : pane.page.app ? 'What you type is kept' : 'What you type is not kept yet'}</footer>}
  </section>;
}

/** Every open one stays in the page, hidden, so that a website or a half-filled form is still there on return. */
export function PageWindow(props: PageWindowProps) {
  const { windows, active } = props;
  useWindows(windows);
  windows.active = active;
  return <>{windows.panes.map(pane => <PaneView key={pane.n} {...props} pane={pane} active={pane === active} />)}</>;
}

/** What Bob has to say about a page that is not on the screen. */
export function PageLines({ windows, active, show, fix }: { windows: PageWindows; active?: Pane; show: (pane: Pane) => void; fix: PageWindowProps['fix'] }) {
  useWindows(windows);
  const waiting = windows.panes.filter(pane => pane.state === 'waiting' && pane !== active);
  return <>
    {waiting.map(pane => <div className="page-line" key={pane.n}><Note close={() => windows.close(pane)}>
      <span>Bob has a page for you{pane.name && <>: <strong>{pane.name}</strong></>}</span><button type="button" className="primary" onClick={() => show(pane)}>Show</button></Note></div>)}
    {windows.lines.map(line => <div className="page-line" key={line.n}>{line.kind === 'browser' ? <Note close={() => windows.done(line)}>
        <span><strong>{line.name}</strong> opened in your browser, as you chose.</span><button type="button" onClick={() => windows.openHereAgain(line)}>Open in Bob instead</button></Note>
      : line.kind === 'stopped' ? <Note alert close={() => windows.done(line)}><span><strong>{line.name}</strong> · This page stopped answering, so Bob closed it.</span>
        <button type="button" onClick={() => { windows.done(line); fix({ ...line, errors: ['The page stopped answering, and Bob had to close it. Look for a loop that never ends.'] }); }}>Ask Bob to fix it</button></Note>
      : line.kind === 'signin' ? <Note close={() => windows.done(line)}><span>The sign-in of <strong>{line.name}</strong> is often refused inside other programs. If it does not work, open it in your browser.</span>
        <Yes className="" onClick={() => { windows.done(line); void windows.link(line.url!); }}>Open in browser</Yes><Yes className="" onClick={() => windows.alwaysInBrowser(line)}>Always for this app</Yes></Note>
      : <Question ask={line} name={line.name} answer={yes => windows.answerLine(line, yes)} />}</div>)}
  </>;
}

/** The native side speaks to this window only. */
export function usePageEvents(windows: PageWindows) {
  useEffect(() => {
    let active = true; const stops: (() => void)[] = [];
    const hear = <T,>(event: string, tell: (row: T) => unknown) => void listen<T>(event, ({ payload }) => { if (active && payload) void tell(payload); })
      .then(stop => { if (active) stops.push(stop); else stop(); }, () => undefined);
    hear('page://ask', windows.asked);
    hear('site://state', windows.siteState);
    hear('site://ask', windows.siteAsk);
    hear('page://saved', windows.pageSaved);
    hear('page://closed', windows.pageClosed);
    // Bob goes or starts over in good order, so no page stopped him.
    window.addEventListener('pagehide', windows.quiet);
    return () => { active = false; for (const stop of stops) stop(); window.removeEventListener('pagehide', windows.quiet); };
  }, [windows]);
}

/** The whole of a window that one page has for itself: the same frame, and nothing of Bob around it. */
export function PageAlone({ invoke }: { invoke: NativeInvoke }) {
  const [page, setPage] = useState<{ name: string; url: string }>(), [problem, setProblem] = useState(''), [link, ask] = useState(''), frame = useRef<HTMLIFrameElement>(null);
  const say = (e: unknown) => setProblem(typeof e === 'string' ? e : 'This page could not be opened.');
  useEffect(() => { invoke<{ name: string; url: string }>('page_info').then(setPage, say); }, [invoke]);
  useEffect(() => {
    const over = meter();
    let closed = false;
    // An answer that was still on its way does not wipe the reason away.
    const tell = (then: () => void) => { if (!closed) then(); };
    const hear = (e: MessageEvent) => {
      if (!frame.current || e.source !== frame.current.contentWindow) return;
      if (over(e.data)) { closed = true; setPage(undefined); setProblem(FLOOD); return; }
      if (e.data?.bob !== 1) return;
      const { op, set, remove, href } = e.data;
      // Bob's own window keeps it.
      if (op === 'save') invoke('page_save', { set, remove }).then(() => tell(() => setProblem('')), e => tell(() => say(e)));
      if (op === 'link') ask(open => open || webAddress(String(href)) || '');
    };
    window.addEventListener('message', hear);
    return () => window.removeEventListener('message', hear);
  }, [invoke]);
  return <main className="portal page-window page-alone" data-look="window" data-id="page" aria-label={page?.name}>
    {link && <Question ask={{ n: 0, kind: 'link', url: link, name: '' }} name="" answer={yes => { ask(''); if (yes) invoke('page_link', { url: link }).catch(say); }} />}
    {problem && <Note alert close={page && (() => setProblem(''))}><span>{problem}</span></Note>}
    <div className="page-slot">{page && <iframe ref={frame} title={page.name} src={page.url} sandbox="allow-scripts allow-forms" referrerPolicy="no-referrer" />}</div>
  </main>;
}
