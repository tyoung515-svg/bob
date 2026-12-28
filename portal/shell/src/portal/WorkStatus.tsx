import { useEffect, useId, useRef, useState, type ReactNode } from 'react';
import { localMessageTime } from './local-time';
import type { ManagedRun } from './managed-handoff';
import { needTime, type NeedItem } from './NeedsYouPage';
import { workflowItemLayout, workflowPlan } from './workflow-agents';
import type { WorkflowStore } from './workflow-store';
import { workflowEnded, type WorkflowRun, type WorkflowSummary } from './workflow-types';

type Light = 'working' | 'needs' | 'finished' | 'failed';
type Result = { key: string; transition: string; revision?: string };
export type WorkStatusItem = {
  id: string; name: string; status: Light | 'other'; text: string; at: number;
  needId?: string; result?: Result; workingText?: string;
};

export const workflowWorkId = (id: string) => 'workflow:' + id;
export const managedWorkId = (id: string) => 'managed:' + id;

function unitsFinished(run?: WorkflowRun) {
  if (!run) return '';
  const { items } = workflowItemLayout(run.stages, true);
  let total = 0, complete = 0;
  for (const [parent, units] of items) {
    total += new Set([...workflowPlan(run.stages, units.keys()).keys(), ...units.keys()]).size;
    complete += [...units.values()].filter(unit => unit.state === 'accepted' ||
      run.history?.units[parent + '/' + unit.id]?.progress.joined ||
      unit.stages.some(stage => stage.kind === 'repair' && stage.state === 'succeeded')).length;
  }
  return total ? `${complete} of ${total} units finished` : '';
}

function shortReason(reason: string) {
  const plain = reason.replaceAll('_', ' ').trim().replace(/[.!]$/, '');
  return plain.length > 160 ? plain.slice(0, 159) + '…' : plain;
}

export function workflowWork(store: WorkflowStore, run: WorkflowSummary, need?: WorkStatusItem): WorkStatusItem {
  const detail = store.runs.get(run.id);
  const end = store.outcomes.get(run.id);
  const updated = Date.parse(run.updated_at);
  const item: WorkStatusItem = { id: workflowWorkId(run.id), name: run.name, status: 'other', text: '', at: updated };
  if (workflowEnded(run, detail)) {
    item.at = end?.at ?? updated;
    if (run.status === 'stopped' || run.status === 'cancelled') return { ...item, text: 'Stopped' };
    item.status = run.status === 'completed' ? 'finished' : 'failed';
    const transition = `${run.status}:${end?.revision ?? run.revision}`;
    const digest = detail?.report?.outcome === run.status ? detail.report.digest : undefined;
    item.result = { key: digest ? 'report:' + digest : transition, transition, revision: String(run.revision) };
    const reason = run.reason || detail?.stages.find(stage => stage.state === 'failed' && stage.reason)?.reason;
    item.text = item.status === 'finished' ? 'Finished' + (Number.isFinite(item.at) ? ' ' + localMessageTime(new Date(item.at).toISOString(), new Date(Date.now())) : '') :
      'Failed · ' + (reason ? shortReason(reason) : ({ expired: 'the run ran out of time', blocked: 'the run was blocked',
        unknown: 'the outcome could not be confirmed', interrupted: 'the run was interrupted',
        over_budget: 'the run exceeded its budget' }[run.status] ?? 'the run could not finish'));
    return item;
  }
  if (run.status === 'running' || run.status === 'recovering') {
    const progress = unitsFinished(detail);
    item.workingText = progress ? 'Working · ' + progress : 'Working';
  }
  if (need) return { ...item, status: 'needs', needId: need.id, text: 'Needs you · ' + need.text };
  if (item.workingText) return { ...item, status: 'working', text: item.workingText };
  item.text = ({ accepted: 'Waiting to begin', queued: 'Waiting to begin', pending: 'Waiting to begin',
    pausing: 'Pausing', paused: 'Paused', stopping: 'Stopping', interrupted: 'Interrupted',
    needs_you: 'Waiting for a decision' })[run.status] ?? shortReason(run.status);
  return item;
}

export function managedWork(run: ManagedRun, need?: WorkStatusItem): WorkStatusItem {
  const item: WorkStatusItem = { id: managedWorkId(run.id), name: run.title, status: 'other', text: '', at: run.stateAt ?? NaN };
  if (need && (run.state === 'working' || run.state === 'needs you')) {
    return { ...item, status: 'needs', needId: need.id, text: 'Needs you · ' + need.text };
  }
  if (run.state === 'working') return { ...item, status: 'working', text: 'Working' };
  if (run.state === 'needs you') return { ...item, status: 'needs', text: 'Needs you' };
  if (run.state === 'interrupted') return { ...item, text: 'Interrupted' };
  if (run.state === 'stopped' && !run.stoppedByFault) return { ...item, text: 'Stopped' };
  const key = `${run.request}:${run.state}:${run.stateAt ?? ''}`;
  item.result = { key, transition: key };
  item.status = run.state === 'finished' ? 'finished' : 'failed';
  item.text = ({
    finished: 'Finished' + (Number.isFinite(item.at) ? ' ' + localMessageTime(new Date(item.at).toISOString(), new Date(Date.now())) : ''),
    ran_out_of_time: 'Failed · the task ran out of time', approval_expired: 'Failed · the approval expired',
    question_unanswered: 'Failed · the question went unanswered', error: 'Failed · the agent reported an error',
    stopped: 'Failed · the agent stopped before returning a result',
  })[run.state];
  return item;
}

export function needWork(item: NeedItem): WorkStatusItem {
  return { id: item.id, status: 'needs', at: needTime(item.since), name: item.standalone ? item.name : item.name ?? item.conversation,
    text: item.ask };
}

type Seen = { installedAt: number; results: Record<string, Result> };
function readSeen(key: string, startedAt: number): Seen {
  try {
    const saved = JSON.parse(localStorage.getItem(key) ?? 'null');
    if (Number.isFinite(saved?.installedAt) && saved.results && typeof saved.results === 'object') return saved;
  } catch { /* Storage may be unavailable. */ }
  return { installedAt: startedAt, results: {} };
}

export function useSeenWork(scope: string | null, items: WorkStatusItem[]) {
  const [startedAt] = useState(Date.now);
  const key = scope ? 'bob:work-seen:v1:' + scope : null;
  const [stored, setStored] = useState<{ key: string; seen: Seen } | null>(null);
  useEffect(() => {
    if (key) setStored(prior => prior?.key === key ? prior : { key, seen: readSeen(key, startedAt) });
    else setStored(null);
  }, [key, startedAt]);
  useEffect(() => {
    if (!stored || stored.key !== key) return;
    try { localStorage.setItem(stored.key, JSON.stringify(stored.seen)); } catch { /* Keep this session usable. */ }
  }, [key, stored]);
  const seen = stored?.key === key ? stored?.seen : undefined;
  function lookedAt(item: WorkStatusItem) {
    if (!item.result || !seen || !Number.isFinite(item.at) || item.at < seen.installedAt) return true;
    const current = item.result, previous = seen.results[item.id];
    if (!previous) return false;
    return previous.key === current.key ||
      // An event can show the end before the first report or terminal readback arrives.
      previous.key === current.transition ||
      (current.key === current.transition && previous.revision !== undefined && current.revision !== undefined &&
        /^\d+$/.test(previous.revision) && BigInt(current.revision) <= BigInt(previous.revision));
  }
  function mark(rows: WorkStatusItem[]) {
    if (!key || !rows.some(item => item.result)) return;
    setStored(prior => {
      const value = prior?.key === key ? prior.seen : readSeen(key, startedAt);
      const results = { ...value.results };
      let changed = false;
      for (const item of rows) if (item.result && (results[item.id]?.key !== item.result.key ||
        results[item.id]?.revision !== item.result.revision)) {
        results[item.id] = item.result;
        changed = true;
      }
      return changed ? { key, seen: { ...value, results } } : prior;
    });
  }
  // Bind a seen terminal event to its first report, so later report digests count separately.
  useEffect(() => {
    if (!seen) return;
    mark(items.filter(item => item.result && lookedAt(item) && seen.results[item.id]?.key === item.result.transition &&
      item.result.key !== item.result.transition));
  });
  return { lookedAt, mark };
}

const lights: { id: Light; label: string; empty: string; count: (n: number) => string }[] = [
  { id: 'working', label: 'Working', empty: 'Nothing is working', count: n => n === 1 ? '1 run working' : `${n} runs working` },
  { id: 'needs', label: 'Needs you', empty: 'Nothing needs you', count: n => n === 1 ? '1 thing needs you' : `${n} things need you` },
  { id: 'finished', label: 'Finished', empty: 'Nothing finished', count: n => n === 1 ? '1 run finished' : `${n} runs finished` },
  { id: 'failed', label: 'Failed', empty: 'Nothing failed', count: n => n === 1 ? '1 run failed' : `${n} runs failed` },
];
const relative = new Intl.RelativeTimeFormat(undefined, { numeric: 'always' });
function relativeTime(at: number, now: number) {
  if (!Number.isFinite(at)) return 'Time unavailable';
  const minutes = Math.floor(Math.max(0, now - at) / 60000);
  if (!minutes) return 'Just now';
  if (minutes < 60) return relative.format(-minutes, 'minute');
  if (minutes < 1440) return relative.format(-Math.floor(minutes / 60), 'hour');
  return relative.format(-Math.floor(minutes / 1440), 'day');
}

export function WorkLights({ groups, onOpen, onSeen, owner }: {
  groups: Record<Light, WorkStatusItem[]>; onOpen: (item: WorkStatusItem) => void; onSeen: (items: WorkStatusItem[]) => void; owner: ReactNode;
}) {
  const [open, setOpen] = useState<Light | null>(null);
  const [now, setNow] = useState(Date.now);
  const group = useRef<HTMLElement>(null);
  const id = useId();
  useEffect(() => {
    if (!open) return;
    const close = (event: PointerEvent) => {
      if (!group.current?.contains(event.target as Node)) setOpen(null);
    };
    window.addEventListener('pointerdown', close);
    const tick = setInterval(() => setNow(Date.now()), 60000);
    return () => { window.removeEventListener('pointerdown', close); clearInterval(tick); };
  }, [open]);
  return <aside className="work-lights" aria-label="Work status" ref={group}
    onClickCapture={event => { if ((event.target as Element).closest('.owner-control')) setOpen(null); }}
    onKeyDown={event => {
    if (event.key === 'Escape' && open) {
      event.stopPropagation();
      group.current?.querySelector<HTMLButtonElement>('[aria-expanded="true"][data-light]')?.focus();
      setOpen(null);
    }
  }}>
    {lights.filter(light=>light.id!=='needs').map(light => {
      const rows = groups[light.id], count = rows.length;
      const title = count ? light.count(count) : light.empty;
      return <button key={light.id} type="button" className="work-light" hidden={!count && open !== light.id} data-light={light.id} data-count={count}
        aria-label={`${light.label} · ${title}`} title={title}
        aria-expanded={open === light.id} aria-controls={open === light.id ? id : undefined}
        onClick={() => { setNow(Date.now()); setOpen(open === light.id ? null : light.id); }}>
        {count > 0 && <span aria-hidden="true">{count} {light.label.toLowerCase()}</span>}
      </button>;
    })}
    {owner}
    {open && <section id={id} className="work-light-list" aria-label={lights.find(light => light.id === open)?.label}>
      {groups[open].length ? <>
        <ul>{[...groups[open]].sort((a, b) => (b.at || 0) - (a.at || 0)).map(item => <li key={item.id}>
          <button type="button" title={`${item.name} · ${item.text}`} onClick={() => { setOpen(null); onOpen(item); }}>
            <strong>{item.name}</strong><span>{item.text}</span><small>{relativeTime(item.at, now)}</small>
          </button>
        </li>)}</ul>
        {(open === 'finished' || open === 'failed') && <button type="button" className="link" onClick={() => {
          onSeen(groups[open]);
          group.current?.querySelector<HTMLButtonElement>('[aria-expanded="true"][data-light]')?.focus();
        }}>Mark all as seen</button>}
      </> : <p>{lights.find(light => light.id === open)?.empty}</p>}
    </section>}
  </aside>;
}

export function WorkStatusStrip({ item, onOpen }: { item: WorkStatusItem; onOpen: () => void }) {
  return <div className="work-status-strip" data-state={item.status}>
    <span title={`${item.name} · ${item.text}`}><strong>{item.name}</strong> · {item.text}</span>
    <WorkStatusLink item={item} onOpen={onOpen} />
  </div>;
}

export function WorkStatusLink({ item, onOpen }: { item: WorkStatusItem; onOpen: () => void }) {
  const needs = item.status === 'needs';
  return <a href={needs ? '#needs-you' : '#work-run'} onClick={event => { event.preventDefault(); onOpen(); }}>
    {needs ? 'Open Needs you' : 'Open the run'}
  </a>;
}
