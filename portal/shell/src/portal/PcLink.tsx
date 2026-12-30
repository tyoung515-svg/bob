import { Protected } from './look/Protected';
import { RequestDetails } from './RequestDetails';
import { createContext, Fragment, useContext, useEffect, useState } from 'react';
import { ApprovalCard, notJudged, CHANGED, UNCERTAIN, Decisions, description, guardPresses, pressGuard, usePressGuard } from './ApprovalCard';
import { canonical } from './durable-runs';
import { PcPhoneApprovals, type Card, type PcQueue, type Receipt } from './PcAccess';
import { DiffBlock, isDiff, visible } from './DiffBlock';
import { PcChanges } from './ChangesView';
import { useChanges } from './changes';
import { phoneChannelName, pcRequestLabel, stepTarget } from './ActivityTrail';
import { portalMessage } from './portal-protocol';
import { setYoloSkipped, yoloSkipped } from './yolo-skip';
import type { NativeInvoke } from '../workbench/workbench-client';

/** Bob works on this PC over a server connection. Everything here is decided and kept on this PC. */
export type LinkMode = 'ask' | 'auto' | 'yolo';
export type PcAsk = { reason: 'outside' | 'change' | 'protected' | 'system'; path?: string | null; folder?: string | null; note?: string | null };
export type PcLinkState = { on: boolean; mode: LinkMode; paused: boolean; state: string; from?: string | null;
  /** Stop: by chat ('' is every chat) the moment it was pressed, in seconds. */
  stopped?: Record<string, number>;
  start_folder?: string | null;
  /** How far Bob's clock is ahead of this PC's. The times of steps and messages are in his. */
  clock_ms?: number;
  /** Commands of an earlier start of the app that did not end with it. */
  left_running?: LeftRunning[] };
/** This moment in Bob's clock. A PC that starts with a wrong clock must not hide a card or a step. */
export const bobNow = (link?: PcLinkState | null) => Date.now() + (link?.clock_ms ?? 0);
export type LeftRunning = { id: string; conversation_id: string; what: string };
type LinkView = {
  available: boolean; on: boolean; default_folder: string | null; platform: string; start_folder?: string;
  folders?: { path: string; added_from: string; at: number }[]; mode?: LinkMode; yolo_from?: string | null;
  paused_by?: string | null; state?: string; state_text?: string; running?: number;
  /** "Stop everything" holds until "Go on": when it was pressed, in Bob's clock (seconds). */
  stopped_at?: number | null; notice?: string | null;
  chat_folders?: { path: string; conversation_id: string; added_from: string }[];
  left_running?: LeftRunning[];
};
type Change = { do: string; folder?: string; conversation?: string; mode?: LinkMode; understood?: boolean };

const changed = () => window.dispatchEvent(new Event('bob-pc-changed'));
const TEXT_ONLY = 'Bob reads the command text only. A script can reach everything your account can.';
export const MODES: { id: LinkMode; name: string; text: string }[] = [
  { id: 'ask', name: 'Ask', text: 'Reading in the allowed folders is free. Every change and every command asks you first.' },
  { id: 'auto', name: 'Auto', text: 'Reading, changing files and ordinary commands in the allowed folders run without asking. Anything outside asks. ' + TEXT_ONLY },
  { id: 'yolo', name: 'Yolo', text: 'Nothing is asked, also outside the folders, until you switch it off or close Bob.' },
];
const STILL = 'Four things are always asked, in Yolo too: wiping a disk, deleting backups, changing how the PC starts, and shutting it down. So are the places where keys, passwords and browser profiles are kept, and commands that show them.';

export function YoloQuestion({ busy, onCancel, onYes }: { busy: boolean; onCancel: () => void; onYes: () => void }) {
  const [skip, setSkip] = useState(false);
  return <Protected label="Switch on Yolo" cancel={onCancel}><div className="owner-modal-backdrop"><div className="set-card owner-modal" role="dialog" aria-modal="true" aria-label="Switch on Yolo">
    <h3>Switch on Yolo?</h3>
    <p>Your agents then read, change and delete files and run commands anywhere your account on this PC can, without asking you. It stays on until you switch it off or close Bob.</p>
    <p>{TEXT_ONLY}</p>
    <p className="subtle">{STILL}</p>
    <label><input type="checkbox" checked={skip} onChange={e => setSkip(e.target.checked)} /> Don't show this again (turn it back on in Settings)</label>
    <div className="decision-row"><button type="button" onClick={onCancel}>Cancel</button>
      <button type="button" className="caution" disabled={busy} onClick={() => { if (skip) setYoloSkipped('pc', true); onYes(); }}>Switch on Yolo</button></div>
  </div></div></Protected>;
}

function FolderField({ label, value, busy, action, onPick, invoke }: {
  label: string; value: string; busy: boolean; action: string; onPick: (path: string) => Promise<boolean>; invoke: NativeInvoke;
}) {
  const [path, setPath] = useState(value), [note, setNote] = useState('');
  useEffect(() => setPath(value), [value]);
  const save = async (next: string) => { if (await onPick(next) && !value) setPath(''); };
  async function choose() {
    setNote('');
    try { const picked = await invoke<string | null>('ide_pick_folder'); if (picked) { setPath(picked); await save(picked); } }
    catch { setNote('The folder window could not open. Type the folder instead.'); }
  }
  return <form className="pc-folder" onSubmit={e => { e.preventDefault(); if (path.trim() && path !== value) void save(path.trim()); }}>
    <input aria-label={label} value={path} placeholder="Type a folder or choose one" disabled={busy} onChange={e => setPath(e.target.value)} />
    {!!path.trim() && path !== value && <button type="submit" disabled={busy}>{action}</button>}
    <button type="button" disabled={busy} onClick={() => void choose()}>Choose…</button>
    {note && <p role="alert">{note}</p>}
  </form>;
}

/** " at 10:04", with the day when it was not today. */
function stopTime(seconds: number) {
  const at = new Date(seconds * 1000), today = at.toDateString() === new Date().toDateString();
  return (today ? '' : ' on ' + at.toLocaleDateString([], { month: 'short', day: 'numeric' })) + ' at ' + at.toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' });
}
const ALLOW_AGAIN = 'Let my agents use this PC again';
/** After the app was closed or crashed: what it could not take along. */
export function StillRunning({ rows, busy, onStop }: { rows?: LeftRunning[]; busy?: boolean; onStop?: () => void }) {
  if (!rows?.length) return null;
  return <div className="pc-left" role="status">
    <span>{rows.length === 1 ? 'Bob was closed while a command ran on this PC. It could not be ended and still runs: ' : `Bob was closed while commands ran on this PC. ${rows.length} could not be ended and still run: `}
      {rows.slice(0, 3).map((row, i) => <Fragment key={row.id}>{i > 0 && ', '}<code>{visible(row.what)}</code></Fragment>)}{rows.length > 3 && ` and ${rows.length - 3} more`}. Bob cannot tell how {rows.length === 1 ? 'it ends' : 'they end'}.</span>
    {onStop && <button type="button" className="danger" disabled={busy} onClick={onStop}>Stop</button>}
  </div>;
}

export function PcLinkSettings({ invoke }: { invoke: NativeInvoke }) {
  const [view, setView] = useState<LinkView | null>(null);
  const [busy, setBusy] = useState(false), [error, setError] = useState(''), [yolo, setYolo] = useState(false), [choose, setChoose] = useState(false);
  useEffect(() => {
    let active = true;
    const read = () => void invoke<LinkView>('pc_link_get').then(next => { if (active && next && typeof next.on === 'boolean') setView(next); },
      () => { if (active) setError('The settings for this PC could not be read.'); });
    read();
    // The state line and a change made from the phone.
    const timer = setInterval(read, 3000);
    window.addEventListener('bob-pc-changed', read);
    return () => { active = false; clearInterval(timer); window.removeEventListener('bob-pc-changed', read); };
  }, [invoke]);
  async function set(change: Change): Promise<boolean> {
    setBusy(true); setError('');
    try { setView(await invoke<LinkView>('pc_link_set', { change })); setChoose(false); setYolo(false); changed(); return true; }
    catch (reason) {
      const text = typeof reason === 'string' ? reason : portalMessage(reason);
      if (text === 'choose_folder') setChoose(true); else setError(text);
      setYolo(false);
      return false;
    } finally { setBusy(false); }
  }
  if (!view) return <section className="set-card"><h3>This PC</h3><p className="subtle">{error || 'Checking…'}</p></section>;
  const mode = view.mode ?? 'ask';
  // Used by another Bob or on another PC: here it is off, and the switch takes it back.
  const here = view.on && !['other', 'used'].includes(view.state ?? '');
  return <Protected label="Work on this PC"><div className="pc-link">
    <section className="set-card" aria-label="Work on this PC">
      <h3>Work on this PC</h3>
      <label><input type="checkbox" role="switch" checked={here} disabled={busy || !view.available} onChange={e => void set({ do: e.currentTarget.checked ? 'on' : 'off' })} /> Let my agents work on this PC</label>
      <p className="subtle">Your agents can then read and change files, run commands and open things here, as you allow below. It works while this app is open and ends when you close it.</p>
      {choose && <><p>Which folder should your agents start in?</p>
        <FolderField label="Start folder" value="" busy={busy} action="Use this folder" invoke={invoke} onPick={folder => set({ do: 'on', folder })} /></>}
      {view.on && <p role="status" className={'pc-link-state ' + (view.state ?? '')}>{view.state_text}
        {!view.paused_by && !!view.stopped_at && <> Timers and replies from before your Stop{stopTime(view.stopped_at)} do not use this PC. New messages work.</>}
        {(view.paused_by || !!view.stopped_at) && <> <button type="button" disabled={busy} onClick={() => void set({ do: 'go_on' })}>{view.paused_by ? ALLOW_AGAIN : 'Let them use this PC again'}</button></>}</p>}
      {view.on && <StillRunning rows={view.left_running} />}
      {view.notice && <p role="alert">{view.notice} <button type="button" disabled={busy} onClick={() => void set({ do: 'notice_read' })}>OK</button></p>}
      {view.on && <p><button type="button" disabled={busy} onClick={() => void set({ do: 'stop' })}>Stop everything on this PC</button>
        <small className="subtle"> {view.running ? `${view.running} ${view.running === 1 ? 'step runs' : 'steps run'} now.` : view.left_running?.length ? '' : 'Nothing runs now.'} A program that detaches itself completely can keep running after Stop.</small></p>}
      {error && <p role="alert">{error}</p>}
    </section>
    {view.on && <>
      <section className="set-card" aria-label="How much they ask">
        <h3>How much should they ask?</h3>
        {MODES.map(row => <label key={row.id} className="pc-mode"><input type="radio" name="pc-link-mode" checked={mode === row.id} disabled={busy}
          onChange={() => { if (row.id === 'yolo' && !yoloSkipped('pc')) setYolo(true); else void set({ do: 'mode', mode: row.id, understood: row.id === 'yolo' }); }} />
          <span><strong>{row.name}</strong><small>{row.text}</small></span></label>)}
        {view.yolo_from && <p>Yolo was switched on from your phone.</p>}
        <p className="subtle">{STILL}</p>
        {yolo && <YoloQuestion busy={busy} onCancel={() => setYolo(false)} onYes={() => void set({ do: 'mode', mode: 'yolo', understood: true })} />}
      </section>
      <section className="set-card" aria-label="Folders">
        <h3>Folders</h3>
        <p>Start folder: work begins here, and it is always allowed.</p>
        <FolderField label="Start folder" value={view.start_folder ?? ''} busy={busy} action="Save" invoke={invoke} onPick={folder => set({ do: 'start_folder', folder })} />
        <p>More allowed folders:</p>
        {!view.folders?.length && <p className="subtle">None yet. When an agent needs another folder it asks, and you can allow it from there.</p>}
        <ul className="pc-folders">{view.folders?.map(row => <li key={row.path}><code>{row.path}</code>
          <small>{row.added_from === 'phone' ? 'added from your phone' : 'added here'} on {new Date(row.at * 1000).toLocaleDateString()}</small>
          <button type="button" className="link" disabled={busy} aria-label={'Remove ' + row.path} onClick={() => void set({ do: 'remove_folder', folder: row.path })}>Remove</button></li>)}</ul>
        {!!view.chat_folders?.length && <><p>Allowed for one chat, until you close Bob:</p>
          <ul className="pc-folders">{view.chat_folders.map(row => <li key={row.conversation_id + row.path}><code>{row.path}</code>
            <small>{row.added_from === 'phone' ? 'allowed from your phone' : 'allowed here'}</small>
            <button type="button" className="link" disabled={busy} aria-label={'Remove ' + row.path + ' for one chat'} onClick={() => void set({ do: 'remove_chat_folder', folder: row.path, conversation: row.conversation_id })}>Remove</button></li>)}</ul></>}
        <FolderField label="Add a folder" value="" busy={busy} action="Allow this folder" invoke={invoke} onPick={folder => set({ do: 'add_folder', folder })} />
      </section>
      <PcPhoneApprovals invoke={invoke} link />
    </>}
  </div></Protected>;
}

/** In sight while it is on, until the owner hides it. Settings brings it back. */
export function PcYoloBar({ link, invoke }: { link?: PcLinkState | null; invoke: NativeInvoke }) {
  const [busy, setBusy] = useState(false), [error, setError] = useState(''), [hidden, setHidden] = useState(yoloSkipped('pc-bar'));
  useEffect(() => {
    const look = () => setHidden(yoloSkipped('pc-bar'));
    window.addEventListener('bob-yolo-skip-changed', look);
    return () => window.removeEventListener('bob-yolo-skip-changed', look);
  }, []);
  if (hidden || !link?.on || link.mode !== 'yolo' || link.paused) return null;
  return <div role="status" className="pc-yolo-bar">
    <span><strong>Yolo</strong>: your agents work on this PC without asking{link.from ? ' (switched on from your phone)' : ''}.</span>
    <button type="button" disabled={busy} onClick={() => { setBusy(true); setError('');
      void invoke('pc_link_set', { change: { do: 'yolo_off' } }).catch(() => setError('That did not work. Try again.')).finally(() => { setBusy(false); changed(); }); }}>Switch off</button>
    <button type="button" title="Yolo stays on. Settings, Approvals brings this line back." onClick={() => { setYoloSkipped('pc-bar', true); setHidden(true); }}>Hide this</button>
    {error && <span role="alert">{error}</span>}
  </div>;
}

/** After the app was closed or crashed while commands ran: said once, wherever the owner is, until they ended. */
export function PcLeftBar({ link, invoke }: { link?: PcLinkState | null; invoke: NativeInvoke }) {
  const [busy, setBusy] = useState(false), [error, setError] = useState('');
  const rows = link?.left_running;
  if (!rows?.length) return null;
  async function stop() {
    setBusy(true); setError('');
    try { for (const conversationId of new Set(rows!.map(row => row.conversation_id))) await invoke('pc_revoke', { conversationId }); }
    catch { setError('That did not work. Try again.'); }
    finally { setBusy(false); changed(); }
  }
  return <><StillRunning rows={rows} busy={busy} onStop={() => void stop()} />{error && <p className="pc-left" role="alert">{error}</p>}</>;
}

/** Above the message box: a step that goes on although its reply has ended. */
export function PcStepRuns({ steps, busy, onStop }: { steps: NonNullable<PcQueue['running']>; busy: boolean; onStop: () => void }) {
  const [first] = steps, about = stepTarget(JSON.stringify(first.args));
  return <div className="reply-progress pc-step-runs">
    <span role="status">{steps.length > 1 ? `${steps.length} steps are still running on your PC.` :
      <>{first.operation === 'pc.run' ? 'This command is' : 'A step is'} still running on your PC: <code title={about}>{about.length > 90 ? about.slice(0, 90) + '…' : about || pcRequestLabel(first.operation)}</code></>}</span>
    <button type="button" className="danger" disabled={busy} onClick={onStop}>Stop</button>
  </div>;
}

/** "/pc ask", "/pc auto", "/pc yolo", "/pc off" and "/pc on", typed in this app. */
export type PcWord = LinkMode | 'off' | 'on';
export const pcWord = (text: string) => /^\/\S+\s+(ask|auto|yolo|off|on)\s*$/i.exec(text)?.[1].toLowerCase() as PcWord | undefined;
/** The connection is used by this Bob on this PC; else only "on" can be done here. */
export const pcHere = (link?: PcLinkState | null) => !!link?.on && !['other', 'used'].includes(link.state);
export async function setPcWord(invoke: NativeInvoke, word: PcWord, link?: PcLinkState | null): Promise<string> {
  const name = (mode: LinkMode) => MODES.find(row => row.id === mode)!;
  try {
    if (word === 'on' && !pcHere(link)) {
      const view = await invoke<LinkView>('pc_link_set', { change: { do: 'on' } });
      const mode = name(view?.mode ?? 'ask');
      return `Your agents can work on this PC now, in all chats.${view?.start_folder ? ` They start in ${view.start_folder}.` : ''} The mode is ${mode.name}. ${mode.text}`;
    }
    if (word === 'off') {
      await invoke('pc_link_set', { change: { do: 'off' } });
      return 'Your agents cannot work on this PC any more. You can switch it on again in Settings, This PC.';
    }
    if (word !== 'on') await invoke('pc_link_set', { change: { do: 'mode', mode: word, understood: word === 'yolo' } });
    if (link?.paused) await invoke('pc_link_set', { change: { do: 'go_on' } });
    const mode = name(word === 'on' ? link?.mode ?? 'ask' : word);
    return `${mode.name} is on for this PC, in all chats. ${mode.text}`;
  } catch (reason) {
    return reason === 'choose_folder' ? 'Your agents need a folder to start in. Choose it in Settings, This PC. Nothing changed.'
      : typeof reason === 'string' ? reason : 'That did not work. Nothing changed.';
  } finally { changed(); }
}

/** Beside the message box: the mode on this PC, and the way on after Stop. */
export function PcModePicker({ link, conversationId, lastMessage, invoke, onGoOn, worked = true }: { link?: PcLinkState | null; conversationId?: string | null;
  /** When the owner last wrote in this chat (seconds). What Bob says there does not end a Stop. */
  lastMessage: number; invoke: NativeInvoke;
  /** Sends "Go on" to the agent of this chat. */
  onGoOn?: () => void;
  /** The last reply here used the PC, or a timer waits here: "Stop everything" stopped something in this chat. */
  worked?: boolean }) {
  const [busy, setBusy] = useState(false), [error, setError] = useState(''), [yolo, setYolo] = useState(false);
  if (!link || !pcHere(link)) return null;
  async function set(change: Change) {
    setBusy(true); setError('');
    try { await invoke('pc_link_set', { change }); }
    catch (reason) { setError(typeof reason === 'string' ? reason : 'That did not work. Try again.'); }
    finally { setBusy(false); setYolo(false); changed(); }
  }
  const stopped = (link.stopped?.[conversationId ?? ''] ?? 0) > lastMessage || worked && (link.stopped?.[''] ?? 0) > lastMessage;
  return <Protected label="Mode on this PC"><span className="pc-mode-picker">
    <label title="How much your agents ask before they work on this PC. It is the same in all chats.">On this PC, all chats <select aria-label="Mode on this PC" value={link.paused ? 'paused' : link.mode} disabled={busy} onChange={e => {
      const mode = e.target.value as LinkMode;
      if (mode === 'yolo' && !yoloSkipped('pc')) setYolo(true); else void set({ do: 'mode', mode, understood: mode === 'yolo' }); }}>
      {link.paused && <option value="paused" disabled>Paused</option>}
      {MODES.map(row => <option key={row.id} value={row.id}>{row.name}</option>)}
    </select></label>
    {link.paused ? <button type="button" disabled={busy} onClick={() => void set({ do: 'go_on' })}>{ALLOW_AGAIN}</button>
      : stopped && <><span role="status">You stopped the work here.</span> <button type="button" disabled={busy} title={onGoOn ? 'Sends “Go on” to this chat' : undefined}
        onClick={() => { if (onGoOn) onGoOn(); else void set({ do: 'go_on' }); }}>Go on</button></>}
    {error && <span role="alert">{error}</span>}
    {yolo && <YoloQuestion busy={busy} onCancel={() => setYolo(false)} onYes={() => void set({ do: 'mode', mode: 'yolo', understood: true })} />}
  </span></Protected>;
}

const WHY: Record<PcAsk['reason'], string> = {
  outside: 'This is outside the folders your agents may use.',
  change: 'The mode is Ask, so changes and commands wait for you.',
  protected: 'This is always asked.',
  system: 'This is always asked, in Yolo too.',
};
const GONE = 'This step no longer waits for an answer.';
/** What is approved. The title, the risk and the like are words around it; Bob's server may send them a moment later. */
const approved = ({ request, ask, preview, file }: Card) => canonical({ operation: request.operation, args: request.args, preview: preview ?? null, file: file?.kind ?? null,
  reason: ask?.reason ?? null, path: ask?.path ?? null, folder: ask?.folder ?? null, note: ask?.note ?? null });

/** The card shows only the beginning of a long text or change. The rest is under "Show the details". */
const cutShort = ({ preview, file }: Card) => isDiff(preview) ? preview!.includes('\n[diff truncated]') : !!file?.cut;
/** A write either makes a file or replaces one. What the PC saw on its disk counts, else what the agent said. */
const replacesFile = ({ file, request }: Card) => file ? file.kind === 'replaces' : !!request.args.preimage_sha256;
/** The change itself: a file step is judged by its text, not by its name. */
function PcChange({ card }: { card: Card }) {
  const { request, preview, file } = card, replaces = replacesFile(card);
  const wrote = request.operation === 'pc.write', content = file?.text ?? request.args.content;
  if (!wrote && request.operation !== 'pc.edit') return null;
  const kind = !wrote ? '' : replaces ? 'This replaces the file.' : 'This is a new file.';
  const more = cutShort(card) && <p>This is only the beginning. The whole text is under “Show the details”.</p>;
  if (isDiff(preview)) return <>{kind && <p>{kind} The change:</p>}<DiffBlock diff={visible(preview!).replace(/^--- .*\n\+\+\+ .*\n/, '').replace(/\[diff truncated\]\n?$/, '')} />{more}</>;
  if (!wrote) return preview ? <p>As the file is now, this change does not fit, so it would not work. After “No” the agent can look at the file again.</p> : null;
  if (typeof content !== 'string') return <p>{kind}</p>;
  if (!content) return <p>{kind} It is empty.</p>;
  const lines = content.replace(/\n$/, '').split('\n').length;
  return <><p>{kind} {file?.cut ? `The first ${lines} lines of its ${replaces ? 'new ' : ''}text, which has ${Math.round(file.bytes / 1024)} KB:` : `${replaces ? 'Its whole new text' : 'Its text'}, ${lines} ${lines === 1 ? 'line' : 'lines'}:`}</p>
    <pre className="pc-diff" aria-label="The text of the file">{visible(content)}</pre>{more}</>;
}
/** The server's description, without what the card shows itself, and with the folder's name. */
function aboutHere(card: Card) {
  const about = description(card.about), { operation, args } = card.request;
  if (!about) return;
  const change = isDiff(card.preview) || operation === 'pc.write' && typeof args.content === 'string';
  const start = card.start?.split(/[\\/]/).filter(Boolean).pop();
  const file = operation === 'pc.write' || operation === 'pc.edit';
  // What the PC itself says about many files stands below, and says all of it.
  const said = operation === 'pc.files' ? (card.ask?.note ?? '').replace(/\n/g, ' ') : '';
  // The place outside is named below, with the reason.
  const facts = about.facts.filter(f => f.label !== 'Outside the allowed folders' && !(['Undo', 'What is lost'].includes(f.label) && f.value === card.ask?.note) && !said.includes(f.value) && (!change || !/^(Replace( \d+)?|With|Bytes)$/.test(f.label)));
  return { ...about,
    title: operation === 'pc.write' ? replacesFile(card) ? 'Replace a file on your PC?' : 'Create a file on your PC?' : about.title,
    facts: facts.map(f => f.label === 'Folder' && f.value === '.' ? { ...f, value: start ? `${start} (the start folder)` : 'The start folder' } : f),
    // Over this connection the PC keeps the file as it was. The server says so too, once it has heard why the PC asks.
    ...(file && card.ask?.reason === 'change' && about.risk_reason === 'This can replace existing work.'
      ? { risk: 'low', risk_reason: 'This changes one file. It can be undone on the PC.' } : {}),
    // The server judges the step by its kind; only the PC knows what lies at this place.
    ...(about.risk === 'low' && /keys, passwords/.test(card.ask?.note ?? '') ? { risk: 'risky', risk_reason: 'It reaches a protected place.' } : {}) };
}
/** Bob installs a version of himself, or takes one back. The card says itself what an undo costs. */
const changesBob = (args: Card['request']['args']) => Array.isArray(args.argv) && /^bob-self (install|undo|program) /.test(String(args.argv[args.argv.length - 1]));
export function PcLinkCard({ card, invoke, refresh, approvalMinutes }: { card: Card & { ask: PcAsk }; invoke: NativeInvoke; refresh: () => Promise<void>; approvalMinutes?: number }) {
  const context = useContext(Decisions);
  const { request, ask } = card;
  const agent = context.agentName?.(request.agent) ?? request.agent;
  const [busy, setBusy] = useState(false), [error, setError] = useState('');
  const off = usePressGuard() || busy;
  const about = aboutHere(card);
  const careful = ask.reason === 'system' || ask.reason === 'protected' || about?.risk === 'risky' && !notJudged(about);
  // Only Ask waits for every change. In Auto a step waits for a reason of its own.
  const why = ask.reason !== 'change' ? WHY[ask.reason] : ask.note ? '' : (card.link_mode ?? 'ask') === 'ask' ? WHY.change : 'This waits for your OK.';
  const wide = ask.reason === 'outside' && !!ask.folder;
  const shown = ['pc.write', 'pc.edit'].includes(request.operation) && (isDiff(card.preview) || typeof request.args.content === 'string');
  async function act(decision: 'allow_once' | 'allow_chat' | 'allow_folder' | 'deny') {
    if (busy || performance.now() < pressGuard.until) return;
    setBusy(true); setError('');
    try {
      const queue = await invoke<PcQueue>('pc_poll');
      const fresh = queue.requests.find(c => c.request.id === request.id);
      if (!fresh || queue.outcomes[request.id] || fresh.request.expires_at * 1000 <= bobNow(queue.link)) {
        setError(GONE); context.report(GONE, request.conversation_id, undefined, false); await refresh(); return;
      }
      // "No" is right for whatever it has become. The card itself says that it changed, and shows what is new.
      if (decision !== 'deny' && approved(fresh) !== approved(card)) { setError(CHANGED); await refresh(); return; }
      // The answer comes back when the step is finished; the card leaves as soon as it starts.
      const done = invoke('pc_decide', { requestId: request.id, decision, taskFolder: '' });
      const started = setTimeout(() => void refresh(), 150);
      try { await done; } finally { clearTimeout(started); }
      context.report(decision === 'deny' ? 'Denied.' : 'Approved.', request.conversation_id, about?.title ?? 'A step on this PC');
      await refresh();
    } catch { setError(UNCERTAIN); context.report(UNCERTAIN, request.conversation_id); }
    finally { setBusy(false); guardPresses(); }
  }
  return <Protected label="Review a step on this PC"><section className="set-card pc-link-card" aria-label="A step on this PC needs you">
    {about && <strong>{agent}</strong>}
    <ApprovalCard about={about} raw={shown && !cutShort(card) ? null : request.args}><h3>{agent} · {pcRequestLabel(request.operation)}</h3>
      {!shown && <RequestDetails value={request.args} />}</ApprovalCard>
    {/* The answers stay in sight at the bottom, but never above what they are about. */}
    <div className="pc-card-body">
    <PcChange card={card} />
    <p className="pc-why">{(ask.reason === 'outside' ? [why, ask.note] : [ask.note, why]).filter(Boolean).join(ask.note?.includes('\n') ? '\n' : ' ')}</p>
    {request.operation === 'pc.run' && !changesBob(request.args) && <p className="subtle">What a command changes cannot be undone here.</p>}
    {ask.path && ask.reason === 'outside' && !about?.facts.some(f => f.value === ask.path) && <p>Place: <code>{ask.path}</code></p>}
    {card.phone_approval?.review_reason && <p>You allowed this from {phoneChannelName(card.phone_approval)}, but it has to be decided here: {card.phone_approval.review_reason}</p>}
    <div className="pc-answers">
    <div className="decision-row">
      <button type="button" disabled={off} onClick={() => void act('deny')}>No</button>
      <button type="button" className="link" disabled={busy} onClick={() => context.ask(about?.title ?? pcRequestLabel(request.operation), request.conversation_id,
        about && [...about.facts.map(f => f.label + ': ' + f.value), about.risk_reason, about.says].filter(Boolean).join('\n'))}>Ask why</button>
      {approvalMinutes !== undefined && <span className="approval-countdown" aria-live="off">{approvalMinutes} minute{approvalMinutes === 1 ? '' : 's'} left to decide</span>}
      <button type="button" className={careful ? 'caution' : 'primary'} disabled={off} onClick={() => void act('allow_once')}>Allow once</button>
    </div>
    {wide && <div className="decision-row pc-wide"><span>Or allow the whole folder <code>{ask.folder}</code></span>
      <button type="button" disabled={off} onClick={() => void act('allow_chat')}>For this chat</button>
      <button type="button" disabled={off} onClick={() => void act('allow_folder')}>Always</button></div>}
    {busy && <p role="status">Running on this PC…</p>}
    {error && <p role="alert">{error}</p>}
    </div></div>
  </section></Protected>;
}

const RESULT: Record<string, string> = { done: 'done', failed: 'did not work', denied: 'you said no', stopped: 'stopped', expired: 'no answer in time', unknown: 'result not known' };
const STEP: Record<string, [string, string]> = { 'pc.run': ['Ran', 'Run'], 'pc.read': ['Read', 'Read'], 'pc.search': ['Searched', 'Search'], 'pc.list': ['Listed', 'List'],
  'pc.write': ['Wrote', 'Write'], 'pc.edit': ['Changed', 'Change'], 'pc.open': ['Opened', 'Open'], 'pc.info': ["Checked this PC's hardware", "Check this PC's hardware"], 'pc.local': ['Used the local models', 'Use the local models'],
  'pc.window': ['Showed', 'Show'], 'pc.window close': ['Closed the page', 'Close the page'], 'pc.app open': ['Opened', 'Open'], 'pc.app close': ['Closed', 'Close'],
  'pc.files move': ['Moved', 'Move'], 'pc.files copy': ['Copied', 'Copy'], 'pc.files delete': ['Deleted', 'Delete'] };
const step = (operation: string | undefined, done: boolean, args?: Record<string, unknown>) =>
  (STEP[operation + ' ' + args?.action] ?? STEP[operation ?? ''])?.[done ? 0 : 1] ?? operation;
const at = (r: Receipt) => r.time_ms ?? (r.time ?? 0) * 1000;
/** A long command can end after the next message was sent. It still belongs to the answer that started it. */
const began = (r: Receipt) => at(r) - (r.elapsed_ms ?? 0);
/** In the chat: what was done on this PC, with the result and a way back for files. */
type WorkProps = { queue: PcQueue; conversationId?: string | null; invoke: NativeInvoke; refresh: () => Promise<void>;
  /** Only the steps of one answer: begun after `from`, before `to` (milliseconds). */
  from?: number; to?: number };
export const PcWorkContext = createContext<(WorkProps & { sentAt: number }) | null>(null);
/** The steps under the answer they belong to. The newest answer keeps its steps until something new is sent. */
export function PcWorkHere({ from, to }: { from: number; to?: number }) {
  const work = useContext(PcWorkContext);
  if (!work) return null;
  const { sentAt, ...props } = work;
  return <PcWork {...props} from={from} to={to ?? (sentAt || undefined)} />;
}
export function PcWork({ queue, conversationId, invoke, refresh, from = 0, to = Infinity }: WorkProps) {
  const [note, setNote] = useState<{ id: string; text: string } | null>(null), [busy, setBusy] = useState(''), [open, setOpen] = useState(false), changes = useChanges();
  if (!queue.link || !conversationId) return null;
  const rows = Object.entries(queue.outcomes).filter(([, r]) => r.conversation_id === conversationId && began(r) >= from && began(r) < to).sort(([, a], [, b]) => at(a) - at(b));
  const running = queue.running?.filter(r => r.conversation_id === conversationId && (r.started ? r.started * 1000 >= from && r.started * 1000 < to : to === Infinity)) ?? [];
  if (!rows.length && !running.length) return null;
  const files = rows.reduce((sum, [, r]) => sum + (r.status !== 'done' ? 0 : ['pc.write', 'pc.edit'].includes(r.operation ?? '') ? 1 : r.operation === 'pc.files' ? r.done ?? 1 : 0), 0);
  const commands = rows.filter(([, r]) => r.operation === 'pc.run' && r.status !== 'denied').length;
  const parts = [`${rows.length + running.length} ${rows.length + running.length === 1 ? 'step' : 'steps'}`, files && `${files} ${files === 1 ? 'file change' : 'file changes'}`, commands && `${commands} ${commands === 1 ? 'command' : 'commands'}`];
  async function undo(id: string) {
    setBusy(id); setNote(null);
    try { await invoke('pc_undo', { requestId: id }); setNote({ id, text: 'Put back as it was.' }); }
    catch (reason) { setNote({ id, text: typeof reason === 'string' ? reason : 'This could not be undone.' }); }
    finally { setBusy(''); await refresh(); }
  }
  // With a record of changes the files have one line of their own, as on the server.
  const line = changes && !running.length ? rows.filter(([, r]) => r.operation !== 'pc.run' || r.changed?.length) : [];
  const output = (r: Receipt) => [r.diff ? '' : r.stdout, r.stderr].filter(Boolean).join('\n').trim();
  // The way back for moved files stands in sight, also while the steps are folded.
  const backs = changes ? [] : rows.filter(([id, r]) => r.operation === 'pc.files' && (r.undo === 'possible' || note?.id === id)).slice(-5);
  return <>{changes && line.length > 0 && <PcChanges steps={line} changes={changes} />}<details className="pc-work" onToggle={e => setOpen(e.currentTarget.open)}><summary>On this PC · {parts.filter(Boolean).join(' · ')}{running.length > 0 && ' · working…'}</summary>
    <ol>{rows.slice(-50).map(([id, r]) => { const args = r.request_args ? JSON.stringify(r.request_args) : undefined, text = output(r), about = r.path ?? r.title ?? r.name ?? stepTarget(args); return <li key={id} className={r.status}>
      <div><span>{step(r.operation, r.status === 'done', r.request_args)}</span> <code title={about}>{about}</code> <em>{r.undo === 'done' ? 'undone' : RESULT[r.status] ?? r.status}</em>
        {r.operation === 'pc.run' && ['done', 'failed', 'stopped', 'unknown'].includes(r.status) && <small>cannot be undone here</small>}
        {r.undo === 'possible' && <button type="button" disabled={!!busy} onClick={() => void undo(id)}>{busy === id ? 'Undoing…' : 'Undo'}</button>}</div>
      {note?.id === id && <p role="status">{note.text}</p>}
      {r.diff && <details><summary>The change</summary><DiffBlock diff={r.diff} /></details>}
      {(text || r.status !== 'done' && r.reason) && <details><summary>{text ? 'Output' : 'Why'}</summary><pre>{r.status !== 'done' && r.reason ? r.reason + '\n' : ''}{text}</pre></details>}
      {!!r.skipped?.length && <details><summary>{r.skipped_total ?? r.skipped.length} left out</summary><ul>{r.skipped.map(row => <li key={row.path}><code>{row.path}</code> {row.why}</li>)}</ul></details>}
      {r.still_running && <p className="subtle">{r.still_running}</p>}
    </li>; })}
    {running.map(r => <li key={r.id} className="running"><div><span>{step(r.operation, false, r.args)}</span> <code>{stepTarget(JSON.stringify(r.args))}</code> <em>working…</em></div></li>)}</ol>
  </details>
    {!open && backs.map(([id, moved]) => <p key={id} className="pc-work pc-back"><span>{step(moved.operation, true, moved.request_args)} {moved.done ?? 1} {(moved.done ?? 1) === 1 ? 'item' : 'items'}.</span>
      {moved.undo === 'possible' && <button type="button" disabled={!!busy} onClick={() => void undo(id)}>{busy === id ? 'Undoing…' : 'Undo'}</button>}
      {note?.id === id && <span role="status">{note.text}</span>}</p>)}</>;
}
