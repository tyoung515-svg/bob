import { useEffect, useRef, useState } from 'react';
import type { WorkflowChild, WorkflowChildren, WorkflowHistory, WorkflowLeftOut, WorkflowProgress, WorkflowRun, WorkflowSpend, WorkflowStageView } from './workflow-types';
import { workflowInteger } from './workflow-types';
import type { WorkflowStore } from './workflow-store';

const object = (v: unknown): v is Record<string, unknown> => !!v && typeof v === 'object' && !Array.isArray(v);
const strings = (v: unknown): v is string[] => Array.isArray(v) && v.every(x => typeof x === 'string');
const nullableString = (v: unknown) => v === null || typeof v === 'string';
export const progressSteps = ['built', 'reviewed', 'checks_passed', 'joined', 'applied'] as const;
export const leftOutKinds = ['dependency', 'credential', 'link', 'not_permitted', 'too_large'] as const;
const progress = (v: unknown): v is WorkflowProgress => object(v) && progressSteps.every(k => typeof v[k] === 'boolean');
const leftOut = (v: unknown): v is WorkflowLeftOut => object(v) && leftOutKinds.every(k => v[k] === undefined ||
  object(v[k]) && workflowInteger(v[k].count) && strings(v[k].paths) && BigInt(v[k].count) >= BigInt(v[k].paths.length));
// Validate the displayed projection, not unrelated service bookkeeping.
const spend = (v: unknown): v is WorkflowSpend => {
  if (!object(v) || !object(v.calls)) return false;
  const calls = v.calls;
  return ['allocated', 'spent', 'returned'].every(k => workflowInteger(calls[k]));
};
const child = (v: unknown): v is WorkflowChild => object(v) &&
  ['id', 'stage_key', 'agent'].every(k => typeof v[k] === 'string') &&
  workflowInteger(v.attempt) && BigInt(v.attempt) >= 1n && nullableString(v.reason) &&
  object(v.model) && typeof v.model.model === 'string' &&
  object(v.spend) && object(v.spend.calls) && workflowInteger(v.spend.calls.consumed) && workflowInteger(v.spend.calls.allocated) &&
  (v.progress === undefined || progress(v.progress)) && (v.left_out === undefined || leftOut(v.left_out));
export const workflowChildren = (v: unknown): v is WorkflowChildren => object(v) && Array.isArray(v.items) && v.items.every(child) &&
  nullableString(v.next_cursor) && v.next_cursor !== '' && workflowInteger(v.total);
const paths = (v: unknown, count: string) => object(v) && strings(v.paths) && workflowInteger(v[count]) && BigInt(v[count]) >= BigInt(v.paths.length);
const history = (v: unknown): v is WorkflowHistory => object(v) && nullableString(v.applied_commit) &&
  object(v.units) && Object.values(v.units).every(u => object(u) && progress(u.progress)) &&
  Array.isArray(v.joins) && v.joins.every(j => object(j) && typeof j.unit === 'string' && typeof j.state === 'string' && strings(j.paths) && (j.paths_total === undefined || paths(j, 'paths_total'))) &&
  (v.workspace_changed === undefined || paths(v.workspace_changed, 'total'));

export type WorkflowItem = { id: string; state?: string; reason?: string | null; stages: WorkflowStageView[] };
export function workflowPlan(stages: WorkflowStageView[], unitIds: Iterable<string>) {
  const known = [...unitIds];
  let plan = new Map<string, string>(), matches = 0;
  for (const stage of stages) {
    const output = stage.output;
    if (!object(output)) continue;
    const typed = output.units;
    const units = object(typed) ? typed.units : typed;
    if (!Array.isArray(units)) continue;
    const candidate = new Map<string, string>();
    for (const unit of units) if (object(unit) && typeof unit.id === 'string' && typeof unit.title === 'string') candidate.set(unit.id, unit.title);
    const score = known.filter(id => candidate.has(id)).length;
    if (score > matches) { plan = candidate; matches = score; }
  }
  return plan;
}
// Placement uses every stage, including stages whose child page is not loaded.
// Unknown/unplaceable stages remain in the numbered list.
export function workflowItemLayout(stages: WorkflowStageView[], readable: boolean) {
  const ordered = [...stages].sort((a,b) => a.ordinal - b.ordinal);
  const numbered: WorkflowStageView[] = [];
  const items = new Map<string, Map<string, WorkflowItem>>();
  const placement = new Map<string, { parent: string; unit: string }>();
  if (readable) for (const stage of ordered.filter(s => s.kind === 'foreach')) {
    const units = new Map<string, WorkflowItem>();
    const output = stage.output;
    if (object(output) && Array.isArray(output.items)) for (const item of output.items) {
      if (object(item) && typeof item.id === 'string') units.set(item.id, { id: item.id,
        state: typeof item.state === 'string' ? item.state : undefined,
        reason: typeof item.reason === 'string' ? item.reason : null, stages: [] });
    }
    items.set(stage.key, units);
  }
  const parents = [...items.keys()].sort((a,b) => b.length - a.length);
  for (const stage of ordered) {
    let parent = typeof stage.foreach_parent === 'string' ? stage.foreach_parent : undefined;
    parent ??= parents.find(key => stage.key.startsWith(key + '/'));
    const suffix = parent && stage.key.startsWith(parent + '/') ? stage.key.slice(parent.length + 1).split('/') : [];
    const unit = typeof stage.unit_id === 'string' && stage.unit_id ? stage.unit_id : suffix.length > 1 ? suffix[0] : undefined;
    const units = parent ? items.get(parent) : undefined;
    if (!units || !unit || stage.key === parent) { numbered.push(stage); continue; }
    const item = units.get(unit) ?? { id: unit, stages: [] };
    item.stages.push(stage); units.set(unit, item); placement.set(stage.key, { parent: parent!, unit });
  }
  return { numbered, items, placement };
}

export function agentData(run?: WorkflowRun) {
  return {
    children: workflowChildren(run?.children) ? run.children : undefined,
    spend: spend(run?.spend) ? run.spend : undefined,
    history: history(run?.history) ? run.history : undefined,
    unreadable: !!run && (run.children !== undefined && !workflowChildren(run.children) || run.spend !== undefined && !spend(run.spend) || run.history != null && !history(run.history)),
  };
}

// First-page readbacks belong to the store; explicitly requested extra pages
// belong to this mounted view. No background reads, timers or durable cache.
export function useWorkflowAgents(store: WorkflowStore, id: string, run?: WorkflowRun) {
  const data = agentData(run);
  const session = useRef({ store, id, active: true });
  if (session.current.store !== store || session.current.id !== id) {
    session.current.active = false; session.current = { store, id, active: true };
  }
  const current = session.current;
  const [extra, setExtra] = useState<{ session: typeof current; pages: WorkflowChildren[]; busy: boolean; error: boolean }>({ session: current, pages: [], busy: false, error: false });
  const lock = useRef(false);
  useEffect(() => { current.active = true; lock.current = false; return () => { current.active = false; }; }, [current]);
  const state = extra.session === current ? extra : { session: current, pages: [], busy: false, error: false };
  const items = [...new Map([...state.pages.flatMap(p => p.items), ...(data.children?.items ?? [])].map(c => [c.id, c])).values()];
  // Map's replacement keeps its old position: order the refreshed first page
  // first, and let its newer records take precedence over cached duplicates.
  const byId = new Map(items.map(c => [c.id, c]));
  const ordered = [...new Set([...(data.children?.items ?? []).map(c => c.id), ...state.pages.flatMap(p => p.items.map(c => c.id))])].map(key => byId.get(key)!);
  const total = [data.children, ...state.pages].reduce((largest, p) => p && BigInt(p.total) > largest ? BigInt(p.total) : largest, 0n);
  let cursor = data.children?.next_cursor ?? null;
  if (cursor && state.pages.length) {
    cursor = state.pages[state.pages.length - 1].next_cursor;
    // A formerly final page can gain new children on a later first-page refresh.
    if (cursor === null && total > BigInt(ordered.length)) cursor = ordered[ordered.length - 1]?.id ?? null;
  }
  async function more() {
    if (!cursor || lock.current || !current.active) return;
    lock.current = true; setExtra({ ...state, busy: true, error: false });
    try {
      const page = await store.readRun(id, false, cursor, 50);
      if (!page || page.id !== id || !workflowChildren(page.children)) throw new Error('Unreadable agent page');
      if (page.children.next_cursor === cursor || page.children.next_cursor && ordered.some(c => c.id === page.children!.next_cursor)) throw new Error('Repeated agent page');
      if (current.active) setExtra({ session: current, pages: [...state.pages, page.children], busy: false, error: false });
    } catch { if (current.active) setExtra({ ...state, busy: false, error: true }); }
    finally { if (current.active) lock.current = false; }
  }
  return { ...data, items: data.children ? ordered : [], total: total.toString(), cursor, more, busy: state.busy, unreadable: data.unreadable || state.error };
}
