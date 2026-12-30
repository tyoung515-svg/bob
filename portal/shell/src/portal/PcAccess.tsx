import { portalMessage } from './portal-protocol';
import { Protected } from './look/Protected';
import { canonical } from './durable-runs';
import { useContext } from 'react';
import { ApprovalCard, CHANGED, UNCERTAIN, Decisions, DecisionRow, description } from './ApprovalCard';
import { RequestDetails } from './RequestDetails';
import { retryModelRead } from './model-reload';
import { setYoloSkipped, yoloSkipped } from './yolo-skip';
import { ActivityTrail, PcPhoneOutcome, localAsk, pcRequestLabel, phoneChannelName } from './ActivityTrail';
import { useEffect, useRef, useState } from 'react';
import { DiffBlock } from './DiffBlock';
import { bobNow, MODES, PcLinkCard, type LinkMode, type PcAsk, type PcLinkState } from './PcLink';
import { listen } from '@tauri-apps/api/event';
import type { NativeInvoke } from '../workbench/workbench-client';
export type Mode = 'suggest' | 'approve' | 'auto' | 'yolo';
type Request = { id: string; task_id: string; agent: string; conversation_id: string; operation: string; args: Record<string, unknown>; created_at?: number; expires_at: number };
export type PhoneOrigin = { channel: 'telegram' | 'discord' | 'app'; decided_at: number; answer?: string };
export type Card = { about?: unknown; request: Request; mode: Mode; root: string | null; until: number | null; protected_reason: string | null; running: boolean; ask?: PcAsk; preview?: string | null; /** Work over a server connection: the folder where paths begin, and the mode of all chats. */ start?: string | null; link_mode?: LinkMode; /** A write over a server connection, as the PC found its place on the disk. `cut`: only the beginning of the text. */ file?: { kind: 'new' | 'replaces'; bytes: number; text: string; cut: boolean } | null; phone_approval?: PhoneOrigin & { review_reason: string | null } };
export type Receipt = { status: string; agent?: string; conversation_id?: string; task_id?: string; time?: number; time_ms?: number; operation?: string; reason?: string; exit_code?: number; stdout?: string; stderr?: string; receipt_path?: string; path?: string; diff?: string; undo?: 'possible' | 'done'; still_running?: string; request_args?: Record<string, unknown>; elapsed_ms?: number; phone_approval?: PhoneOrigin; phone_rejection?: PhoneOrigin;
  /** What the window showed, which program it was, and how many files were moved, copied or deleted. */
  title?: string; name?: string; done?: number; skipped?: { path: string; why: string }[]; skipped_total?: number;
  /** The files this step changed or moved, or that were different after a command. At most 50, the whole number beside them. */
  changed?: { path: string; from?: string; what?: string; folder?: boolean; added?: number; removed?: number }[]; changed_total?: number };
type ModeGrant = { conversation_id: string; mode: Mode; folder: string; until: number; phone_origin?: PhoneOrigin | null };
export type PcQueue = { request_about?: Record<string,unknown>; mode_sync?: {about?:Record<string,unknown>}; requests: Card[]; outcomes: Record<string, Receipt>; tasks?: Card[]; mode_grants?: ModeGrant[];
  /** Work over a server connection: its state, and what runs now. */
  link?: PcLinkState | null; running?: { id: string; conversation_id: string; operation: string; args: Record<string, unknown>; /** When it began, in seconds. */ started?: number }[] };
export const EMPTY_PC_QUEUE: PcQueue = { requests: [], outcomes: {}, tasks: [] };

/** Wake only at a displayed minute boundary or expiry; native polling stays unchanged. */
export function usePcApprovalClock(queue: PcQueue) {
  const [now, setNow] = useState(Date.now);
  useEffect(() => {
    const current = bobNow(queue.link);
    const waits = queue.requests.filter(c => !c.running && c.request.expires_at * 1000 > current)
      .map(c => (c.request.expires_at * 1000 - current) % 60000 || 60000);
    if (!waits.length) return;
    const timer = setTimeout(() => setNow(Date.now()), Math.max(1, Math.ceil(Math.min(...waits))));
    return () => clearTimeout(timer);
  }, [queue, now]);
  return bobNow(queue.link);
}

/** The only source of PC cards/modes/receipts is native IPC, never chat content. */
export function usePcQueue(invoke: NativeInvoke, scope: string, enabled = true) {
  const [queue, setQueue] = useState<PcQueue>(EMPTY_PC_QUEUE);
  const [error, setError] = useState('');
  const [checkedAt, setCheckedAt] = useState<number | null>(null);
  const refresh = useRef<() => Promise<void>>(async () => {});
  useEffect(() => {
    let active = true, timer: ReturnType<typeof setTimeout>, reading: Promise<void> | null = null, waiting = false;
    let begun = new Map<string, number>();
    setQueue(EMPTY_PC_QUEUE);
    const read = (): Promise<void> => {
      if (reading) return reading;
      reading = (async () => {
        try { const next = await retryModelRead(invoke, () => invoke<PcQueue>('pc_poll')); if (active && next.requests && next.outcomes) {
          waiting = next.requests.some(c => c.running || c.request.expires_at * 1000 > bobNow(next.link) && !next.outcomes[c.request.id]);
          const attach = (card:Card) => ({...card,about:next.request_about?.[card.request.id] ?? next.mode_sync?.about?.[card.request.id] ?? card.about});
          begun = new Map(next.running?.map(r => [r.id, r.started ?? begun.get(r.id) ?? bobNow(next.link) / 1000]));
          const placed = (card: Card) => ({ ...attach(card), ...(next.link ? { start: next.link.start_folder, link_mode: next.link.mode } : {}) });
          setQueue({...next,requests:next.requests.map(placed),tasks:next.tasks?.map(attach),
            ...(next.running ? { running: next.running.map(r => ({ ...r, started: begun.get(r.id) })) } : {})}); setError(''); setCheckedAt(Date.now());
        } else if (active) { setError('Actions on this PC could not be checked.'); } }
        catch { if (active) setError('Actions on this PC could not be checked.'); }
        finally { reading = null; }
      })();
      return reading;
    };
    refresh.current = enabled ? read : async () => {};
    const tick = async () => { clearTimeout(timer); await read(); if (active) timer = setTimeout(() => void tick(), waiting ? 5000 : 15000); };
    const wake = () => { if (enabled) void tick(); };
    window.addEventListener('bob-pc-changed', wake);
    window.addEventListener('focus', wake);
    if (enabled) void tick();
    return () => { active = false; clearTimeout(timer); window.removeEventListener('bob-pc-changed', wake); window.removeEventListener('focus', wake); };
  }, [invoke, scope, enabled]);
  // Over a server connection the PC side says when a step came, started or ended.
  const linked = enabled && !!queue.link;
  useEffect(() => {
    if (!linked) return;
    let active = true, stop: (() => void) | undefined;
    void listen('pc://changed', () => void refresh.current()).then(end => { if (active) stop = end; else end(); }, () => {});
    return () => { active = false; stop?.(); };
  }, [linked]);
  return { queue, error, checkedAt, refresh: () => refresh.current() };
}
export function PcAccess({ invoke, scope, conversationId, queue: supplied, refresh: suppliedRefresh }: {
  invoke: NativeInvoke; scope: string; conversationId?: string | null; queue?: PcQueue; refresh?: () => Promise<void>;
}) {
  const local = usePcQueue(invoke, scope, !supplied);
  const queue = supplied ?? local.queue, refresh = suppliedRefresh ?? local.refresh;
  return <div aria-label="Native PC access" className="pc-approvals">
    {queue.requests.filter(c => c.request.conversation_id === conversationId && !queue.outcomes[c.request.id]).map(card =>
      <PcCard key={card.request.id} card={card} invoke={invoke} refresh={refresh} />)}
  </div>;
}
export function PcPhoneApprovals({ invoke, link = false }: { invoke: NativeInvoke; link?: boolean }) {
  const [enabled, setEnabled] = useState<boolean | null>(null);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState('');
  useEffect(() => {
    let active = true;
    void invoke<boolean>('pc_phone_approvals').then(value => {
      if (active && typeof value === 'boolean') setEnabled(value);
    }, () => {
      if (active) setError('Could not read phone approvals on this PC.');
    });
    return () => { active = false; };
  }, [invoke]);
  async function change(next: boolean) {
    setSaving(true);
    setError('');
    try {
      setEnabled(await invoke<boolean>('pc_phone_approvals', { enabled: next }));
      window.dispatchEvent(new Event('bob-pc-changed'));
    } catch {
      setError('Could not save phone approvals on this PC.');
    } finally {
      setSaving(false);
    }
  }
  return <Protected label="Phone approvals for this PC"><section className="set-card" aria-label="PC access">
    <h3>{link ? 'From your phone' : 'PC access'}</h3>
    <label><input type="checkbox" role="switch" checked={enabled ?? false} disabled={saving || enabled === null}
      onChange={event => void change(event.currentTarget.checked)} /> Let my phone approve and set PC access</label>
    <p className="subtle">{link ? 'A phone you paired with the right to decide can then answer what is asked here and switch the mode or pause. This PC checks each answer. What is always asked is decided here only.' : <>Paired decide links can approve individual requests and set Assistant PC access for a conversation. This PC checks each decision and still asks here for protected actions.</>}</p>
    {error && <p role="alert">{error}</p>}
  </section></Protected>;
}

export function PcPhoneActivity({ queue, invoke, refresh, onOpen }: {
  queue: PcQueue; invoke: NativeInvoke; refresh: () => Promise<void>; onOpen: (id: string) => void;
}) {
  const running = queue.requests.filter(card => card.running && card.phone_approval && !queue.outcomes[card.request.id]);
  const finished = Object.entries(queue.outcomes).filter(([, receipt]) => receipt.phone_approval || receipt.phone_rejection)
    .sort(([, a], [, b]) => (b.time ?? 0) - (a.time ?? 0));
  return <>
    {!!running.length && <section aria-label="Running on this PC"><h2>Running on this PC</h2>
      {running.map(card => <PcCard key={card.request.id} card={card} invoke={invoke} refresh={refresh} />)}
    </section>}
    {!!finished.length && <section aria-label="Finished PC requests"><h2>Finished PC requests</h2>
      <ul>{finished.map(([id, receipt]) => <li key={id}>
        <p>{pcRequestLabel(receipt.operation)} · {receipt.status} · <PcPhoneOutcome receipt={receipt} /></p>
        {receipt.conversation_id && <button type="button" onClick={() => onOpen(receipt.conversation_id!)}>Open conversation</button>}
      </li>)}</ul>
    </section>}
  </>;
}
export function PcModeRow({ queue, conversationId, invoke, refresh, server, onSettings }: { queue: PcQueue; conversationId?: string | null; invoke: NativeInvoke; refresh: () => Promise<void>;
  /** Bob is on a server. The controls for one task belong to a Bob that lives on this PC. */
  server?: boolean; onSettings?: () => void }) {
  const tasks = queue.tasks ?? queue.requests;
  const grant = queue.mode_grants?.find(row => row.conversation_id === conversationId && row.until * 1000 > Date.now());
  const phone = grant?.phone_origin;
  if (queue.link) return <div id="pc-access-control" tabIndex={-1} className="pc-mode-row" aria-label="PC access">
    <p>{queue.link.paused ? 'Work on this PC is paused.' : <>Agents may work on this PC. Mode for all chats: <strong>{MODES.find(m => m.id === queue.link!.mode)?.name}</strong>.</>} Change it beside the message box or in Settings, This PC.</p>
    {conversationId && <button className="link" onClick={() => void invoke('pc_revoke', { conversationId }).then(refresh)}>Stop the work on this PC in this chat</button>}
  </div>;
  if (server && !tasks.length && !grant) return <div id="pc-access-control" tabIndex={-1} className="pc-mode-row" aria-label="PC access">
    <p>Your agents cannot work on this PC. You can switch it on in Settings, This PC.</p>
    {onSettings && <button className="link" onClick={onSettings}>Open Settings, This PC</button>}
  </div>;
  return <div id="pc-access-control" tabIndex={-1} className="pc-mode-row" aria-label="PC task modes">
    {phone && grant && <p>PC {grant.mode} · {grant.folder} · Set from {phoneChannelName(phone)} at {new Date(phone.decided_at * 1000).toLocaleTimeString()} · Ends at {new Date(grant.until * 1000).toLocaleTimeString()}</p>}
    {tasks.filter(c => c.request.conversation_id === conversationId).map(card =>
      <details key={card.request.task_id}><summary>PC · {card.request.agent} · {card.mode}{card.until ? ` · Ends at ${new Date(card.until * 1000).toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' })}` : ''}</summary>
        <PcCard key={`${card.mode}-${card.until}`} card={card} invoke={invoke} refresh={refresh} modeOnly />
      </details>)}
    {conversationId && <button className="link" onClick={() => void invoke('pc_revoke', { conversationId }).then(refresh)}>Revoke PC access in this conversation</button>}
  </div>;
}
/** List items join the existing Activity tool trail, with full receipts on demand. */
export function PcReceipts({ queue, conversationId }: { queue: PcQueue; conversationId?: string | null }) {
  return <ActivityTrail activity={[]} queue={queue} conversationId={conversationId} />;
}
export function PcNeeds({ queue, onOpen }: { queue: PcQueue; onOpen: (id: string) => void }) {
  return <section aria-label="PC actions needing you"><h2>PC actions needing you</h2>
    {queue.requests.filter(c => !c.running).map(c => <button key={c.request.id} onClick={() => onOpen(c.request.conversation_id)}>
      {c.request.agent} · {c.request.operation} · open conversation
    </button>)}
  </section>;
}
const backslash = String.fromCharCode(92);
function localDrive(path: string): boolean {
  return /^[A-Za-z]$/.test(path[0] ?? '') && path[1] === ':' && (path[2] === backslash || path[2] === '/');
}
function suggestedRoot(request: Request): string {
  const path = String(request.args.cwd ?? request.args.path ?? '');
  if (request.operation === 'pc.list' || request.operation === 'pc.run' || request.operation === 'pc.search' && !/\.[A-Za-z0-9]{1,8}$/.test(path)) return path;
  if (!localDrive(path)) return 'C:' + backslash;
  const end = Math.max(path.lastIndexOf(backslash), path.lastIndexOf('/'));
  return path.slice(0, end === 2 ? 3 : end);
}
function editableFolder(root: string): string {
  // Native canonicalization returns the Win32 verbatim prefix. The executor
  // deliberately rejects device aliases from UI/model input, so display its
  // already-validated local drive scope in ordinary editable Windows syntax.
  const plain = root.startsWith(backslash + backslash + '?' + backslash) ? root.slice(4) : root;
  return localDrive(plain) ? plain : root;
}
export function PcCard(props: { card: Card; invoke: NativeInvoke; refresh: () => Promise<void>; modeOnly?: boolean; approvalMinutes?: number }) {
  const { ask } = props.card;
  return ask ? <PcLinkCard {...props} card={{ ...props.card, ask }} /> : <PcTaskCard {...props} />;
}
function PcTaskCard({ card, invoke, refresh, modeOnly = false, approvalMinutes }: { card: Card; invoke: NativeInvoke; refresh: () => Promise<void>; modeOnly?: boolean; approvalMinutes?: number }) {
  const context=useContext(Decisions);
  const { request } = card;
  const agentName = context.agentName?.(request.agent) ?? request.agent;
  const info = request.operation === 'pc.info' || request.operation === 'pc.local';
  const local = request.operation === 'pc.local';
  const [root, setRoot] = useState(card.root ? editableFolder(card.root) : suggestedRoot(request)), [mode, setMode] = useState<Mode>(card.mode);
  const [busy, setBusy] = useState(false), [error, setError] = useState('');
  const [risk, setRisk] = useState(false), [yolo, setYolo] = useState(false), [dontShow, setDontShow] = useState(false);
  // A hardware or Local request has no folder of its own; Auto or Yolo set on it can still take one,
  // so the commands and listings that usually follow do not ask again.
  const modeFolder = !info || mode === 'auto' || mode === 'yolo';
  async function act(decision: 'allow_once' | 'allow_task' | 'deny') {
    if (busy) return; setBusy(true); setError('');
    try {
      const queue=await invoke<PcQueue>('pc_poll');
      const row=queue.requests.find(c=>c.request.id===request.id);
      const fresh=row && {...row,about:queue.request_about?.[request.id] ?? queue.mode_sync?.about?.[request.id] ?? row.about};
      if (!fresh || queue.outcomes[request.id] || fresh.running || fresh.request.expires_at*1000<=Date.now() || canonical(fresh)!==canonical(card)) {
        setError(CHANGED); context.report(CHANGED,request.conversation_id); await refresh(); return;
      }
      await invoke('pc_decide', { requestId: request.id, decision, taskFolder: info ? '' : root });
      context.report(decision==='deny'?'Denied.':'Approved.',request.conversation_id,description(card.about)?.title ?? 'An action on this PC');
      await refresh();
    } catch { setError(UNCERTAIN); context.report(UNCERTAIN,request.conversation_id); }
    finally { setBusy(false); }
  }
  async function setNativeMode(ack = false) {
    // "Don't show this again" skips only this warning; the native side still gets the
    // acknowledgement, the 30-minute limit holds and protected actions still ask.
    if (mode === 'yolo' && !ack) { if (yoloSkipped('pc')) ack = true; else { setYolo(true); return; } }
    if (mode === 'yolo' && dontShow) setYoloSkipped('pc', true);
    setBusy(true); setError('');
    try { await invoke('pc_set_mode', { requestId: request.id, mode, taskFolder: modeFolder ? root : '', yoloAcknowledged: ack }); setYolo(false); setRisk(false); await refresh(); }
    catch (e) { setError(portalMessage(e)); }
    finally { setBusy(false); }
  }
  return <Protected key={request.id} label={modeOnly ? "Review PC access" : "Review PC request"} when={!card.running}><section className="set-card" aria-label={modeOnly ? "Native PC mode" : "Native PC approval"}>
    {modeOnly && <ApprovalCard about={card.about} raw={request.args} />}
    {!modeOnly && <>
    {description(card.about) && <strong>{agentName}</strong>}
    <ApprovalCard about={card.about} raw={request.args}><h3>{local ? `${agentName} asks to use the local model engines: ${localAsk(request.args)}` : info ? `Share this PC's hardware summary (processor, graphics, memory, disk space, operating system version) with ${agentName}?` : `${agentName} asks to use this PC · ${pcRequestLabel(request.operation)}`}</h3>

    <p>Task: Work on this PC in this conversation. Current PC mode: {card.mode}.</p>
    <details><summary>Agent and task identity</summary><p>Agent: {request.agent}. Task: {request.task_id}. Conversation: {request.conversation_id}.</p></details>
    </ApprovalCard>
    <p>{local ? (request.args?.action === 'status' ? 'Effect: share what the Local tab shows. Nothing is started or changed.' : request.args?.action === 'install' ? 'Effect: download the build from GitHub, check its digest and add it to this PC. It always asks here.' : 'Effect: the Local tab does this for you. Engines can be stopped from the Local tab at any time.') : info ? 'Effect: share only processor, graphics, memory, fixed disk space and operating system version.' : request.operation === 'pc.write' ? 'Effect: create or replace this file after checking that it has not changed.' : request.operation === 'pc.edit' ? 'Effect: change only the text shown below in this file, keeping its line endings.' : request.operation === 'pc.search' ? 'Effect: search the files in this folder for the text shown. Nothing is changed.' : request.operation === 'pc.read' && (request.args?.offset != null || request.args?.limit != null) ? `Effect: read lines ${Number(request.args?.offset ?? 1)}–${Number(request.args?.offset ?? 1) + Number(request.args?.limit ?? 2000) - 1} of this file.` : request.operation === 'pc.run' ? 'Effect: run this command as your account on this PC, with its stated timeout.' : request.operation === 'pc.open' ? 'Effect: ask this PC to open this file or URL in its default app.' : 'Effect: read this file or directory.'}</p>
    {request.operation === 'pc.edit' && card.preview ? <><DiffBlock diff={card.preview} /><details><summary>Request details</summary><RequestDetails value={request.args} /></details></>
      : !description(card.about) && <RequestDetails value={request.args} />}
    {approvalMinutes !== undefined && <p className="approval-countdown" aria-live="off">{approvalMinutes} minute{approvalMinutes === 1 ? '' : 's'} left to decide</p>}
    {card.phone_approval?.review_reason && !card.running && <p>Approved once from {phoneChannelName(card.phone_approval)}, but this request needs a decision on this PC: {card.phone_approval.review_reason}</p>}
    </>}
    {modeFolder && <label>{info ? `Folder for ${mode} (commands, listings and files in it)` : 'Task folder on this PC'}<input aria-label="PC task folder" value={root} onChange={e => setRoot(e.target.value)} disabled={busy || card.running} /></label>}
    {!modeOnly && <>{card.protected_reason && <p role="alert">Always ask: {card.protected_reason}</p>}
    <DecisionRow about={card.about} title={'An action on this PC for '+agentName} conversationId={request.conversation_id}
      disabled={busy || card.running} decide={yes=>act(yes?'allow_once':'deny')} />
    </>}
    <details className="more-decisions" open={modeOnly || undefined}><summary>More choices</summary>
    {!modeOnly && !card.protected_reason && card.mode !== 'suggest' && (info || card.mode === 'auto') && <button type="button" disabled={busy || card.running} onClick={()=>void act('allow_task')}>{local ? `Allow ${String(request.args?.action ?? '')} for this task` : 'Allow for this task'}</button>}
    <label>How much may {agentName} do on this PC?<select value={mode} onChange={e => setMode(e.target.value as Mode)}>{(['suggest', 'approve', 'auto', 'yolo'] as Mode[]).map(m => <option key={m} value={m}>{m}</option>)}</select></label>
    <button disabled={busy || card.running} onClick={() => void setNativeMode()}>Save PC access</button>
    {card.until && <p>Native grant ends by {new Date(card.until * 1000).toLocaleTimeString()}, or on Stop, task end, mode change, logout or revoke. Reconnecting does not renew it.</p>}
    <button onClick={() => void invoke('pc_revoke', { conversationId: request.conversation_id }).then(refresh)}>Stop access to this PC</button></details>
    {yolo && <Protected label="Confirm PC yolo" cancel={()=>setYolo(false)}><div className="owner-modal-backdrop"><div className="set-card owner-modal" role="dialog" aria-modal="true" aria-label="Confirm PC yolo">
      <p>PC yolo can do anything your account on this PC can. It applies only to {agentName} and this task, for at most 30 minutes. Protected actions still ask. Command screening is best-effort static inspection, not a guarantee. {modeFolder ? `Task folder: ${root}.` : local ? 'Local model engines only; no task folder is granted.' : 'Hardware summary only; no task folder is granted.'}</p>
      <label><input type="checkbox" checked={risk} onChange={e => setRisk(e.target.checked)} />I understand this account risk.</label>
      <label><input type="checkbox" checked={dontShow} onChange={e => setDontShow(e.target.checked)} />Don't show this again (turn it back on in Settings)</label>
      <button onClick={() => setYolo(false)}>Cancel</button><button disabled={!risk || busy} onClick={() => void setNativeMode(true)}>Enable PC yolo for this agent and task</button>
    </div></div></Protected>}
    {card.running && <p role="status">{card.phone_approval
      ? `Approved once from ${phoneChannelName(card.phone_approval)}. Running on this PC.`
      : 'Running on this PC; waiting for the native execution receipt.'}</p>}
    {error && <p role="alert">{error}</p>}
  </section></Protected>;
}
