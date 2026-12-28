import { recordText } from './portal-protocol';
import { Protected } from './look/Protected';
import { canonical } from './durable-runs';
import { CHANGED, Decisions, DecisionRow, ApprovalCard } from './ApprovalCard';
import { createContext, useContext, useEffect, useRef, useState, useSyncExternalStore, type ReactNode } from 'react';
import type { BuilderApproval, Catalog } from './portal-protocol';
import { isDefiniteRefusal, isRateLimited, RATE_LIMIT_WRITE_LINE, toPortalError } from './portal-protocol';
import { executionRefused, mutationDone, mutationKey, pendingMutation } from './durable-runs';
import { BuilderApprovalCard, workflowBuilderOutcome } from './BuilderApprovalCard';
import { useBuilderRead } from './builder-read-store';
import { useOwnerAction } from './OwnerControls';
import { useExperience } from './experience';
import type { WorkStatusItem } from './WorkStatus';
import type { WorkflowChild, WorkflowHistory, WorkflowLeftOut, WorkflowProgress, WorkflowProposal, WorkflowRun, WorkflowStage, WorkflowStageView, WorkflowStart, WorkflowWait, WInt } from './workflow-types';
import { isBuilderWait, workflowEnded, workflowInteger, workflowTerminal } from './workflow-types';
import { WorkflowStore, type ProposalSource } from './workflow-store';
import { leftOutKinds, progressSteps, useWorkflowAgents, workflowItemLayout, workflowPlan, type WorkflowItem } from './workflow-agents';

type WorkflowContextValue = {
  store: WorkflowStore; catalog: Catalog | null; connection?: string;
  onOpen: (id: string, card?: string) => void; conversationTitle?: (id: string) => string;
  onFresh: (id: string | null, text: string) => void;
  pc: (id: string | null, recordId: string) => ReactNode;
  onAnswered?: (conversationId: string | null, questionId: string) => void;
  projectName?: (id: string) => string | undefined;
  onViewResult?: (id: string) => void;
  chatRunStatus?: (id: string) => { item: WorkStatusItem; link: ReactNode } | undefined;
};
export const WorkflowContext = createContext<WorkflowContextValue | null>(null);
export const useWorkflows = (store: WorkflowStore) => useSyncExternalStore(store.subscribe, store.snapshot, store.snapshot);
const REASONS: Record<string, string> = {
  review_policy_requires_explicit_same_model_choice: 'Only one model is set up, so the review would be done by the same model that did the work',
  canonical_model_identity_unavailable: 'Bob cannot confirm that these are different models',
  workflow_turn_adapter_unavailable: 'This model cannot run workflow stages in this build',
  execution_storage_unavailable: "Bob's run storage is not available right now",
  'workflow runner not installed in this build': 'This build cannot run workflows yet',
  owner_stopped: 'You stopped the run', owner_rejected: 'You did not approve it', unit_blocked: 'A planned item could not be finished',
};
const plain = (s: string) => REASONS[s] ?? s.replaceAll('_', ' ').replace(/\.$/, '');
export function duration(seconds: number | string, short = false) {
  const n = Number(seconds);
  if (!Number.isFinite(n)) return 'time not reported';
  const label = (value: number, unit: string, abbr: string) => `${value} ${short ? abbr : unit + (value === 1 ? '' : 's')}`;
  if (n < 60) return label(Math.round(Math.max(n, 0) * 10) / 10, 'second', 's');
  const minutes = Math.round(n / 60), hours = Math.floor(minutes / 60), m = minutes % 60;
  const d = Math.floor(hours / 24), h = hours % 24;
  return [d && label(d, 'day', 'd'), h && label(h, 'hour', 'h'), m && label(m, 'minute', 'min')].filter(Boolean).join(' ');
}
const agentName = (s: string) => ({ assistant: 'Assistant', planner: 'Planner', orchestrator: 'Orchestrator', builder: 'Builder', reviewer: 'Reviewer', fixer: 'Fixer', researcher: 'Researcher' }[s] ?? plain(s));
const problem = (e: unknown) => { const t = toPortalError(e); return isRateLimited(t) ? RATE_LIMIT_WRITE_LINE : t.code === 'proposal_stale' ? 'This proposal is out of date. Ask the agent for a fresh one.' : executionRefused(t.code) || isDefiniteRefusal(t) ? 'This action was not applied. Review the current details and try again.' : 'The reply was lost, so the outcome is unknown. Reconnect to inspect it, or retry the same saved request.'; };
const kindName = (kind: string) => ({agent: 'Agent work', repair: 'Build, review and fix', foreach: 'Work on each planned item', check: 'Run checks', gate: 'Your review', report: 'Report'}[kind] ?? plain(kind));
export function orderedStages(stages: WorkflowStage[]): WorkflowStage[] {
  const result: WorkflowStage[] = [], done = new Set<string>();
  while (result.length < stages.length) { const next = stages.filter(s => !done.has(s.id) && s.depends_on.every(id => done.has(id))).sort((a,b) => a.id.localeCompare(b.id))[0]; if (!next) break; result.push(next); done.add(next.id); }
  return result;
}
function ProposalStages({ stages, proposal }: { stages: WorkflowStage[]; proposal: WorkflowProposal }) {
  const c = proposal.coverage;
  const binding = (alias: string) => { const b = c.bindings[alias]; return `${agentName(c.definition.agents[alias]?.face_id ?? alias)} using ${b?.model ?? 'a model that has not been reported'}`; };
  return <ol>{orderedStages(stages).map((s, i) => <li key={s.id}>
    <strong>{i + 1}. {kindName(s.kind)}.</strong>{s.agent && <span> {binding(s.agent)}.</span>}
    {s.kind === 'repair' && <p>Build: {s.build ? binding(s.build.agent) : 'Not reported'}. Review: {s.review ? binding(s.review.agent) : 'Not reported'}. Fix: {s.fix ? binding(s.fix.agent) : 'Not reported'}.</p>}
    {s.kind === 'gate' && <p>{s.prompt}</p>}{s.body && <ProposalStages stages={s.body} proposal={proposal} />}
  </li>)}</ol>;
}

type ProposalCardProps = { id: string; source: ProposalSource; taskShown?: boolean; inChat?: boolean };
export function WorkflowProposalCard(props: ProposalCardProps) {
  const context = useContext(WorkflowContext);
  if (!context) return <p>Open this proposal in a connected conversation to review it.</p>;
  return <ProposalCard {...context} {...props} />;
}
function ProposalCard({ store, catalog, onFresh, id, source, taskShown, inChat }: WorkflowContextValue & ProposalCardProps) {
  useWorkflows(store);
  const owner = useOwnerAction(store.client, catalog, false, `${store.scope}:${id}`);
  const [error, setError] = useState(''), [busy, setBusy] = useState(false), [stale, setStale] = useState(false);
  const lock = useRef(false), live = useRef(true);
  const decisions=useContext(Decisions);
  const replacement = store.proposalReplacements.get(id);
  const entry = store.proposals.get(replacement?.id ?? id), p = entry?.proposal;
  const actualSource = entry?.source ?? source;
  const simple = useExperience() === 'simple';
  useEffect(() => {
    live.current = true;
    const receipt = store.proposalReplacements.get(id);
    void Promise.all([store.loadCatalog(), store.proposal(receipt?.id ?? id,
      receipt ? { ...source, revision: receipt.revision, digest: receipt.digest } : source)])
      .catch(e => { if (live.current) setError(problem(e)); });
    return () => { live.current = false; };
  }, [store, id]);
  useEffect(() => { if (!p || p.state !== 'proposed') return; const timer = setTimeout(() => setStale(true), Math.max(0,Math.min(2147483647,Date.parse(p.expires_at)-Date.now()))); return () => clearTimeout(timer); },[p?.id,p?.expires_at,p?.state]);
  const outdated = stale || !!p && (p.state === 'expired' || Date.parse(p.expires_at) <= Date.now() || BigInt(p.revision) !== BigInt(actualSource.revision) || p.digest !== actualSource.digest);
  const operation = `workflow-start:${p?.id ?? id}`;
  const saved = pendingMutation<Omit<WorkflowStart, 'request_key'>>(store.scope, operation);
  async function changeMode(mode: 'auto' | 'approve') {
    if (!p || lock.current || saved) return; lock.current = true; setBusy(true); setError('');
    const op = `workflow-mode:${p.id}`;
    try {
      const c = p.coverage;
      const payload = { ...(p.definition_ref ? {definition_ref: p.definition_ref} : {definition: c.definition}), inputs: c.inputs,
        bindings: Object.fromEntries(Object.entries(c.bindings).filter(([alias]) => !c.definition.agents[alias]?.binding_id).map(([alias,b]) => [alias,b.binding_id])),
        project_id: c.project_id, origin_conversation_id: actualSource.conversationId, expires_at: p.expires_at, run_mode: mode,
        ...(c.workspace?.create ? {workspace: {create: c.workspace.create}} : {}) };
      const {proposal} = await store.client.workflowPropose({...payload, request_key: mutationKey(store.scope,op,payload)});
      mutationDone(store.scope,op);
      store.replaceProposal(id, p.id, proposal, actualSource);
    } catch (e) { if (executionRefused(toPortalError(e).code)) mutationDone(store.scope,op); if (live.current) setError(problem(e)); }
    finally { lock.current = false; if (live.current) setBusy(false); }
  }
  async function start(allow: boolean,yes:boolean) {
    if (!p || lock.current || outdated || !store.catalog?.available) return;
    lock.current = true; setBusy(true); setError('');
    try {
      const current = (await store.client.workflowProposal(p.id)).proposal;
      if (current.id!==p.id || canonical(current.about)!==canonical(p.about) || BigInt(current.revision)!==BigInt(p.revision) || current.digest!==p.digest || current.state!=='proposed' || Date.parse(current.expires_at)<=Date.now()) {
        store.proposals.set(p.id,{proposal:current,source:{...actualSource,revision:current.revision,digest:current.digest}});
        store.changed();setError(CHANGED);decisions.report(CHANGED,actualSource.conversationId ?? undefined);return;
      }
      if(!yes) {
        store.dismissed.add(p.id+':'+p.digest);
        store.changed(); decisions.report('Declined on this device. No workflow was started.',actualSource.conversationId ?? undefined,p.coverage.definition.name);return;
      }
      if (current.run_id) { await store.readRun(current.run_id); store.proposals.set(p.id,{proposal: current,source:actualSource}); store.changed(); mutationDone(store.scope,operation); return; }
      if (BigInt(current.revision) !== BigInt(p.revision) || current.digest !== p.digest || current.state !== 'proposed' || Date.parse(current.expires_at) <= Date.now()) { setStale(true); return; }
      const payload = saved ?? {proposal_id: p.id, proposal_revision: p.revision, proposal_digest: p.digest, allow_same_model_review: allow};
      const request_key = mutationKey(store.scope, operation, payload);
      const result = await owner.run('workflows.grant_start', {proposal_id: p.id}, () => store.client.workflowStart({...payload, request_key}), undefined, 'Confirm Start');
      decisions.report('Approved. The workflow is starting.',actualSource.conversationId ?? undefined,p.coverage.definition.name);
      store.putRun(result.run); store.proposals.set(p.id,{proposal:{...p,state:'granted',run_id:result.run.id},source:actualSource}); store.changed(); mutationDone(store.scope,operation);
    } catch (e) {
      const t = toPortalError(e); if (t.code === 'proposal_stale') setStale(true);
      if (executionRefused(t.code) || isDefiniteRefusal(t) || t.code === 'owner_cancelled') mutationDone(store.scope,operation);
      if (live.current) setError(problem(e));
    } finally { lock.current = false; if (live.current) setBusy(false); }
  }
  if (p && store.dismissed.has(p.id+':'+p.digest)) return <p>Declined on this device.</p>;
  if (p?.run_id) return <WorkflowRunView key={p.run_id} id={p.run_id} embedded inChat={inChat} />;
  const c = p?.coverage, choice = c?.review.same_model_choice_required;
  const blocked = !p || !store.catalog || !store.catalog.available || (!p.runnable && (!choice || p.reasons.some(r => r !== 'review_policy_requires_explicit_same_model_choice' && r !== 'Files from the earlier run are still in this workspace'))) || outdated || busy;
  return <Protected key={p?.id} label="Review workflow"><section className="bob-action-card workflow-proposal" aria-label="Workflow proposal">
    {owner.dialog}<h3>{c?.definition.name ?? 'Workflow proposal'}</h3><span className="preview-tag" title="Workflows are a preview in 0.99. A run may stop before it finishes. Chat, agents and Builder are not affected.">Preview</span><p>Proposed by {actualSource.name}.</p>
    {!p && !error && <p>Reading the proposal for review.</p>}
    {p && c && <>
      <ApprovalCard about={p.about} raw={c.inputs.task} />
      {!taskShown && <p className="action-text">{String(c.inputs.task ?? '')}</p>}<p>{c.definition.summary}</p>
      <p>{c.workspace?.create ? `A new workspace named ${c.workspace.create} will be created when you start.` : c.workspace?.path_label ? `Work will take place in the existing workspace: ${c.workspace.path_label}.` : 'The workspace has not been reported.'}</p>
      <ProposalStages stages={c.definition.stages} proposal={p} />
      <p>Review policy: {({any:'Any model may review the work',different_model:'A different model must review the work',different_family:'A different model family must review the work'}[c.review.policy] ?? plain(c.review.policy))}. {c.review.policy_met ? 'This policy can be met.' : 'This policy cannot be met. Review would use the same model.'}</p>
      {c.checks.length ? <><p>The following checks will run.</p><ul>{c.checks.map(check => <li key={check.id}>{check.command} (in {check.cwd || 'the workspace root'}, up to {duration(check.timeout_seconds)}).</li>)}</ul></> : <p>No deterministic checks will run.</p>}
      <p>The budget is {c.budget.calls} model calls, up to {duration(c.budget.active_seconds)} of active work, up to {duration(c.budget.job_seconds)} of check time and {c.budget.max_job_attempts} check attempts.</p>
      <p>{agentName((c.assistant_binding as {face_id?: string} | undefined)?.face_id ?? 'assistant')}&apos;s summary: {c.assistant_summary_calls} {c.assistant_summary_calls === 1 ? 'call' : 'calls'}. {c.assistant_summary_calls ? 'This is included in the budget and will be skipped if the budget is spent.' : 'This run does not include a summary call.'}</p>
      <p>You will still be asked about questions, approvals required by this mode, owner review gates and recovery after an interruption.</p>
      <label>Run mode <select aria-label="Workflow run mode" disabled={busy || !!saved || outdated} value={c.run_mode} onChange={e => void changeMode(e.target.value as 'auto'|'approve')}>
        {c.run_modes.map(mode => <option key={mode.id} value={mode.id}>{mode.label}</option>)}
      </select></label>
      <p>{c.run_mode === 'auto' ? 'Work can proceed without asking inside this workspace. Actions that still require approval will ask.' : 'Each change will ask for your approval.'}</p>
      {!store.catalog?.available && <p role="status">Workflows are unavailable. {store.catalog?.reasons.map(plain).join('. ') || 'Availability has not been confirmed.'}</p>}
      {p.reasons.length > 0 && <p>{p.reasons.map(plain).join('. ')}.</p>}
      {outdated ? <><p>This proposal is out of date. Nothing has started.</p><button onClick={() => onFresh(actualSource.conversationId, 'Please make a fresh workflow proposal for this task: ' + String(c.inputs.task ?? ''))}>Ask the agent for a fresh proposal</button></> :
        <>{saved && <p>Approving retries the saved start request.</p>}{choice && <p>Approving means the same model can review its own work.</p>}
        <DecisionRow about={p.about} title={c.definition.name} conversationId={actualSource.conversationId ?? undefined}
          disabled={busy} blocked={blocked} decide={yes=>start(!!choice,yes)}/></>}
      {!simple && <details><summary>Details</summary><pre>{recordText(p)}</pre></details>}
    </>}{error && <p role="alert">{error}</p>}
  </section></Protected>;
}

const runState = (s: string) => ({accepted:'Accepted. No work has been reported yet.', queued:'Waiting to begin.', running:'Work is in progress.', paused:'Paused.', pausing:'Pausing at a safe boundary.', stopping:'Stopping. Cleanup has not yet been confirmed.', completed:'Completed.', stopped:'Stopped.', failed:'Failed.', over_budget:'The budget was exceeded.', interrupted:'Interrupted. The unfinished stage needs your decision.', expired:'The permission or budget has expired.', pending:'Waiting to begin.', ready:'Ready to begin.', succeeded:'Finished successfully.', recovering:'Recovering the unfinished stage.', blocked:'Blocked.', unknown:'The outcome is unknown.', skipped:'This stage was skipped.', waiting:'Waiting for your response.', needs_you:'Waiting for your response.'}[s] ?? `${plain(s)}.`);
const stageNotStarted = (state: string) => ['pending','ready','queued','accepted','skipped'].includes(state);
const stageWithoutModel = (stage: WorkflowStageView) => stage.kind === 'agent' && !stageNotStarted(stage.state) &&
  (stage.state !== 'waiting' || !!stage.request_id);
function WorkflowUsage({ run: { budget } }: { run: WorkflowRun }) {
  const accounting = [budget.estimated && 'estimated', Number(budget.reserved_calls) > 0 && `${budget.reserved_calls} reserved`,
    Number(budget.unknown_calls) > 0 && `${budget.unknown_calls} with unknown usage`].filter(Boolean).join(', ');
  return <p className="subtle workflow-usage">{budget.consumed_calls} of {budget.limit.calls} model calls{accounting && ` (${accounting})`}
    {' · '}{duration(budget.active_seconds, true)} of {duration(budget.limit.active_seconds, true)} of work time
    {' · '}{duration(budget.job_seconds, true)} of {duration(budget.limit.job_seconds, true)} of check time</p>;
}

function stageAgent(stage: WorkflowStageView | undefined, proposal: WorkflowProposal | undefined) {
  const alias = stage?.agent_alias;
  const face = alias ? proposal?.coverage.definition.agents[alias]?.face_id ?? alias : stage?.actual_models[0]?.face_ids[0];
  return face ? agentName(face) : '';
}

function waitUnit(run: WorkflowRun, wait: WorkflowWait) {
  const layout = workflowItemLayout(run.stages, true);
  const placement = layout.placement.get(wait.stage_key);
  const units = placement && layout.items.get(placement.parent);
  const id = placement?.unit;
  if (!placement || !id || !units) return { title: '' };
  const plan = workflowPlan(run.stages, units.keys());
  const ids = [...new Set([...plan.keys(), ...units.keys()])];
  const finished = [...units.values()].filter(unit => unit.state === 'accepted' || run.history?.units[`${placement.parent}/${unit.id}`]?.progress.joined ||
    unit.stages.some(stage => stage.kind === 'repair' && stage.state === 'succeeded')).length;
  const number = ids.indexOf(id) + 1;
  const work = /\/(?:build|fix-\d+)$/.test(wait.stage_key) ? 'is being built' :
    /\/review-\d+$/.test(wait.stage_key) ? 'is being reviewed' : 'needs your decision';
  return { title: plan.get(id) ?? `Unit ${number} · ${plain(id).replaceAll('-', ' ')}`,
    progress: `${finished} of ${ids.length} units finished · unit ${number} ${work}` };
}

export function workflowWaitAnchor(wait: WorkflowWait) {
  return isBuilderWait(wait) ? 'approval-' + wait.record_id : wait.kind === 'question' ? 'question-' + wait.record_id :
    wait.kind === 'pc' ? 'pc-' + wait.record_id : 'workflow-wait-' + wait.wait_id;
}

function expiredWaitText(at: number) {
  return `This ran out at ${new Date(at).toLocaleTimeString([], {hour:'numeric',minute:'2-digit'})}. The run stopped waiting. Open the run to review what happened or start again.`;
}

function WorkflowBuilderNotice({ receipt, context }: { receipt: BuilderApproval; context: WorkflowContextValue }) {
  const { store, connection } = context;
  const read = useBuilderRead(store.client, receipt.conversation_id, store.scope, connection, receipt.approval_id);
  const record = read.records.get(receipt.approval_id);
  return <>{workflowBuilderOutcome(record && record.state !== 'pending' ? record : receipt)}</>;
}

export function WorkflowDecisionNotice({ conversationId }: { conversationId?: string }) {
  const context = useContext(WorkflowContext)!;
  const { store: { notice, announce } } = context;
  if (!notice || conversationId && notice.conversationId !== conversationId) return null;
  const message = notice.message;
  return <p role="status">{typeof message === 'string' ? message : 'expiredAt' in message ? expiredWaitText(message.expiredAt) :
    <WorkflowBuilderNotice key={message.approval_id} context={context} receipt={message} />}{' '}
    <button type="button" className="link" onClick={() => announce('')}>Dismiss</button></p>;
}

export function WorkflowWaitCard({ wait, run, inbox = false, transcript = false, chat }: {
  wait: WorkflowWait; run: WorkflowRun; inbox?: boolean; transcript?: boolean; chat?: 'primary' | 'additional';
}) {
  const context = useContext(WorkflowContext)!; const {store, catalog, onOpen, pc} = context;
  const owner = useOwnerAction(store.client,catalog,false,`${store.scope}:${run.id}:${wait.wait_id}`);
  const [answer,setAnswer] = useState(''), [busy,setBusy] = useState(false), [error,setError] = useState('');
  const [showRun,setShowRun] = useState(false), [now,setNow] = useState(Date.now);
  const lock = useRef(false);
  const decisions=useContext(Decisions);
  const deadline = store.waitDeadline(wait);
  const expired = wait.state === 'expired' || deadline <= now;
  useEffect(() => {
    if (!Number.isFinite(deadline) || expired) return;
    const timer = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(timer);
  }, [deadline,expired]);
  async function decide(decision?: 'approve'|'reject', text = answer) {
    if (lock.current || wait.state !== 'open' || deadline <= Date.now()) return;
    lock.current = true; setBusy(true); setError(''); const op = `workflow-wait:${wait.wait_id}`;
    try {
      if (wait.kind === 'question') {
        const result = await store.client.answerQuestion(wait.record_id,text);
        if (!result.resolved) { setError('Bob was no longer waiting for this answer, so it was not used.'); return; }
        store.settleRecord('question',wait.record_id,'answered'); context.onAnswered?.(wait.conversation_id,wait.record_id);
        store.announce('Your answer was sent.', wait.conversation_id);
      }
      else if (wait.kind === 'gate') {
        const {run:fresh}=await store.client.workflowRun(run.id,undefined,undefined,undefined,true);
        const next=fresh.needs_you.find(w=>w.wait_id===wait.wait_id);
        if(fresh.id!==run.id || fresh.revision!==run.revision || canonical(next)!==canonical(wait) ||
           canonical(fresh.gate_about?.[wait.wait_id])!==canonical(run.gate_about?.[wait.wait_id])) {
          if(fresh.id===run.id) store.putRun(fresh);
          setError(CHANGED);decisions.report(CHANGED,wait.conversation_id ?? undefined);return;
        }
        const saved = pendingMutation<{run_id:string;wait_id:string;expected_revision:WorkflowRun['revision'];decision:'approve'|'reject'}>(store.scope,op);
        if (saved && saved.decision !== decision) { setError('The earlier decision has an unknown outcome. Retry that same decision or reconnect before changing it.'); return; }
        const payload = saved ?? {run_id:run.id,wait_id:wait.wait_id,expected_revision:run.revision,decision:decision!};
        const result = await owner.run('workflows.gate',{run_id:run.id,wait_id:wait.wait_id},() => store.client.workflowGate({...payload,request_key:mutationKey(store.scope,op,payload)})); store.putRun(result.run);
        decisions.report(decision==='approve'?'Approved.':'Denied.',wait.conversation_id ?? undefined,wait.prompt);
        store.announce(decision === 'approve' ? 'Stage approved.' : 'Stage rejected.', wait.conversation_id);
      } else if (wait.kind === 'recovery') {
        const payload = pendingMutation<{run_id:string;wait_id:string;expected_revision:WorkflowRun['revision']}>(store.scope,op) ?? {run_id:run.id,wait_id:wait.wait_id,expected_revision:run.revision};
        const result = await owner.run('workflows.resume',{run_id:run.id},() => store.client.workflowResume({...payload,request_key:mutationKey(store.scope,op,payload)})); store.putRun(result.run);
        store.announce('Stage resumed.', wait.conversation_id);
      }
      mutationDone(store.scope,op);
    } catch (e) { if (executionRefused(toPortalError(e).code)) mutationDone(store.scope,op); setError(problem(e)); }
    finally { lock.current = false; setBusy(false); }
  }
  if (wait.state !== 'open' && wait.state !== 'expired') return null;
  const proposal = store.proposals.get(run.proposal_id ?? '')?.proposal;
  const projectName = run.project_id ? context.projectName?.(run.project_id) : undefined;
  const workspace = proposal?.coverage.workspace;
  const workspaceName = workspace?.create || workspace?.path_label;
  const stage = run.stages.find(s => s.key === wait.stage_key);
  const unit = waitUnit(run, wait);
  const agent = stageAgent(stage, proposal) || (isBuilderWait(wait) ? 'Builder' : '');
  const model = stage?.actual_models[0]?.model;
  const heading: Record<string,string> = { question: 'Bob has a question', gate: 'A stage is waiting for your review',
    recovery: 'A stage stopped and can be resumed', pc: 'An agent wants to use this PC' };
  const link = (id: string, text: string, card?: string) => <a href={card ? '#' + encodeURIComponent(card) : '#conversation'}
    onClick={event => { event.preventDefault(); onOpen(id,card); }}>{text}</a>;
  const where = <div className="workflow-wait-context">
    <p>{[run.name, unit.title, agent && (model ? `${agent} using ${model}` : agent)].filter(Boolean).join(' · ')}</p>
    {run.origin_conversation_id && <p>From {link(run.origin_conversation_id, context.conversationTitle?.(run.origin_conversation_id) ?? 'the conversation that started this run')}</p>}
  </div>;
  const expiry = (recordDeadline = Infinity) => {
    const at = Math.min(deadline, recordDeadline);
    if (!Number.isFinite(at)) return null;
    if (at <= now) return <p role="status">{expiredWaitText(at)}</p>;
    if (expired) return <p role="status">This request closed. Open the run to review what happened.</p>;
    const seconds = Math.ceil((at - now) / 1000);
    return <p className="subtle">Runs out in {duration(seconds >= 60 ? Math.ceil(seconds / 60) * 60 : seconds)}.</p>;
  };
  const conversation = wait.conversation_id ?? run.origin_conversation_id;
  const builder = isBuilderWait(wait) && wait.conversation_id;
  const Heading = inbox ? 'h2' : 'h3';
  const reviewStage = wait.kind === 'gate' && !wait.conversation_id ?
    [...run.stages].reverse().find(s => s.conversation_id && s.state === 'succeeded' && (s.agent_alias === 'reviewer' || /\/review-\d+$/.test(s.key))) : undefined;
  return <Protected key={wait.wait_id} label="Review workflow stage" anchor={builder ? undefined : workflowWaitAnchor(wait)} when={wait.kind === 'gate' || wait.kind === 'recovery'}><section className="workflow-wait" aria-label="Workflow needs you" id={builder ? undefined : workflowWaitAnchor(wait)} tabIndex={-1}>
    {builder ? <BuilderApprovalCard client={store.client} catalog={catalog} conversationId={builder} approvalId={wait.record_id}
      scope={store.scope} refreshKey={context.connection} onDecision={record => store.recordBuilderDecision(record)}
      deadline={deadline} workflow={transcript ? undefined : { context: chat ? null : where, summaryShown: chat === 'primary', expired, expiry, inbox, projectName, workspaceName }} /> : <>
      <ApprovalCard about={wait.kind === 'gate' ? wait.about ?? run.gate_about?.[wait.wait_id] : undefined} raw={wait.prompt}>
      {chat !== 'primary' && <Heading>{heading[wait.kind] ?? 'A stage needs your decision'}</Heading>}
      <p className="action-text">{wait.prompt}</p>
      </ApprovalCard>{!chat && where}
      {reviewStage?.conversation_id && <p className="workflow-wait-link">{link(reviewStage.conversation_id, 'Read the latest stage review')}</p>}
      {owner.dialog}{expiry()}
      {!expired && <div className="workflow-wait-actions">
        {wait.kind === 'question' && <form onSubmit={event => { event.preventDefault(); if (answer.trim()) void decide(); }}>
          {!!wait.choices?.length && <div>{wait.choices.map(choice => <button type="button" key={choice} disabled={busy} onClick={() => void decide(undefined,choice)}>{choice}</button>)}</div>}
          <label>Your answer <input aria-label="Workflow answer" value={answer} onChange={e => setAnswer(e.target.value)} /></label><button disabled={busy || !answer.trim()}>Send answer</button>
        </form>}
        {wait.kind === 'gate' && <DecisionRow about={wait.about ?? run.gate_about?.[wait.wait_id]} title={wait.prompt}
          conversationId={conversation ?? undefined} disabled={busy} decide={yes=>decide(yes?'approve':'reject')} />}
        {wait.kind === 'recovery' && <button disabled={busy} onClick={() => void decide()}>Resume this stage</button>}
        {wait.kind === 'pc' && (pc(wait.conversation_id, wait.record_id) ?? <p>Open the conversation to check this PC request.</p>)}
      </div>}
    </>}
    {!transcript && !chat && conversation && <p className="workflow-wait-link">{link(conversation,'Open the conversation',workflowWaitAnchor(wait))}</p>}
    {!transcript && !chat && <div className="workflow-wait-run">
      <p>{unit.progress ?? runState(run.status)}{' '}{inbox && <button type="button" className="link" aria-expanded={showRun} onClick={() => setShowRun(value => !value)}>{showRun ? 'Hide the run' : 'Show the run'}</button>}</p>
      <WorkflowUsage run={run} />
    </div>}
    {inbox && showRun && <WorkflowRunView id={run.id} hideWaits />}
    {error && <p role="alert">{error}</p>}
  </section></Protected>;
}

export function RunAgainControl({store, runId}: {store: WorkflowStore; runId: string}) {
  useWorkflows(store);
  const lock = useRef(false), live = useRef(true);
  const [busy, setBusy] = useState(false), [error, setError] = useState(''), [fresh, setFresh] = useState<string | null>(null);
  useEffect(() => { live.current = true; return () => { live.current = false; }; }, [store, runId]);
  async function again() {
    if (lock.current || !store.proposeAgainAdvertised) return;
    lock.current = true; setBusy(true); setError('');
    try { const id = await store.proposeEndedRun(runId); if (live.current) setFresh(id); }
    catch (e) {
      const t = toPortalError(e), reason = t.detail;
      const sentences: Record<string, string> = {
        proposal_not_expired: 'The server only allows expired proposals to be asked for again. This run has already used its proposal.',
        proposal_not_found: 'The original proposal is no longer on record.',
        workflow_deleted: 'This workflow has been deleted.',
        proposal_again_not_permitted: 'Only the signed-in owner can ask for this proposal again.',
        proposal_recheck_failed: 'The fresh check did not pass, so no new proposal was made.',
        workspace_exists: 'A workspace with that name already exists. The server must reuse the workspace from the first run.',
      };
      if (live.current) setError(sentences[reason] ?? sentences[t.code] ?? reason.replaceAll('_', ' '));
    } finally { lock.current = false; if (live.current) setBusy(false); }
  }
  const entry = fresh ? store.proposals.get(fresh) : null;
  return <div className="workflow-run-again">
    {!entry && <button type="button" disabled={busy || !store.proposeAgainAdvertised} onClick={() => void again()}>Run it again</button>}
    {!store.proposeAgainAdvertised && <p>This server does not offer workflow re-proposal.</p>}
    {error && <p role="status">{error}</p>}
    {entry && <><p>Review this fresh proposal, then press Start when you are ready.</p><WorkflowProposalCard id={entry.proposal.id} source={entry.source} /></>}
  </div>;
}

function AgentPaths({paths, total, label}: {paths: string[]; total: WInt; label: string}) {
  const remaining = BigInt(total) - BigInt(paths.length);
  return <details><summary>{label}</summary><ul>{paths.map((path,i) => <li key={i}>{path}</li>)}</ul>{remaining > 0n && <p>and {remaining.toString()} more</p>}</details>;
}
function AgentLeftOut({value}: {value?: WorkflowLeftOut}) {
  const words = {
    dependency: ['dependency or cache folder', 'dependency or cache folders'],
    credential: ['file that looks like a credential', 'files that look like credentials'],
    link: ['link', 'links'], not_permitted: ['file Bob may not read here', 'files Bob may not read here'],
    too_large: ['file over the size limit', 'files over the size limit'],
  };
  const kinds = leftOutKinds.filter(k => value?.[k] && BigInt(value[k]!.count) > 0n);
  if (!kinds.length) return null;
  return <><p>Not in this agent&apos;s copy of the project: {kinds.map(k => `${value![k]!.count} ${words[k][BigInt(value![k]!.count) === 1n ? 0 : 1]}`).join(', ')}.</p>
    <details><summary>Paths not in this agent&apos;s copy</summary>{kinds.map(k => <div key={k}><p>{words[k][1]}:</p><ul>{value![k]!.paths.map((path,i) => <li key={i}>{path}</li>)}</ul>{BigInt(value![k]!.count) > BigInt(value![k]!.paths.length) && <p>and {(BigInt(value![k]!.count) - BigInt(value![k]!.paths.length)).toString()} more</p>}</div>)}</details></>;
}
function StageAgents({children, stage, units, history, proposal, simple, onOpen}: {children: WorkflowChild[]; stage: WorkflowStageView; units?: Map<string, WorkflowItem>; history?: WorkflowHistory; proposal?: WorkflowProposal; simple: boolean; onOpen: (id: string) => void}) {
  if (!units) return null;
  if (!units.size) return null;
  const words = { built: 'built', reviewed: 'reviewed', checks_passed: 'checks passed', joined: 'joined', applied: 'applied' };
  const byId = new Map(children.map(c => [c.id, c]));
  const byStage = new Map(children.map(c => [c.stage_key, c]));
  return <ul className="workflow-agent-items">{[...units].map(([unit, item]) => {
    const agents = children.filter(c => item.stages.some(s => s.key === c.stage_key));
    const recorded = history?.units[`${stage.key}/${unit}`]?.progress;
    const hasProgress = !!recorded || agents.some(c => c.progress !== undefined);
    const reached = (key: keyof WorkflowProgress) => recorded ? recorded[key] : agents.some(c => c.progress?.[key]);
    const rows = <ul className="workflow-child-agents">{item.stages.map(s => {
      const c = typeof s.child_id === 'string' ? byId.get(s.child_id) : byStage.get(s.key);
      const alias = s.agent_alias ?? c?.agent ?? 'Agent';
      const name = agentName(proposal?.coverage.definition.agents[alias]?.face_id ?? alias);
      const models = s.actual_models.length ? s.actual_models.map(b => b.model) : c ? [c.model.model] : [];
      const attempt = workflowInteger(s.child_attempt) ? s.child_attempt : c?.attempt;
      const reason = s.reason ?? c?.reason;
      return <li key={s.key} data-stage-key={s.key} data-kind={s.kind}>
         <p>{s.kind === 'agent' && !stageNotStarted(s.state) ? <>{name}{models.length > 0 && <> using {models.join(', ')}</>}. </> : s.kind !== 'agent' ? <>{kindName(s.kind)}. </> : null}{runState(s.state)}{attempt !== undefined && BigInt(attempt) > 1n && <> Attempt {attempt}.</>}</p>
         {!models.length && stageWithoutModel(s) && <p>The executing agent and model have not been reported yet.</p>}
        {reason && <p>{plain(reason)}.</p>}{s.conversation_id && <button onClick={() => onOpen(s.conversation_id!)}>Open in Agents</button>}
        {c && <><p>Model calls: {c.spend.calls.consumed} used of {c.spend.calls.allocated} given.</p><AgentLeftOut value={c.left_out} /></>}
      </li>;
    })}</ul>;
    return <li key={unit}><p className={hasProgress ? 'workflow-item-progress' : 'workflow-item-state'}>Item {unit}:{hasProgress ? <> {progressSteps.map(key => `${words[key]}${reached(key) ? '' : ': not yet'}`).join('; ')}.</> : item.state ? <> {item.state === 'accepted' ? 'Accepted.' : runState(item.state)}</> : null}</p>
      {!hasProgress && item.reason && <p>{plain(item.reason)}.</p>}
      {simple ? <details><summary>Agents for item {unit}</summary>{rows}</details> : rows}</li>;
  })}</ul>;
}
function RunHistory({history}: {history: WorkflowHistory}) {
  return <div className="workflow-run-history">
    <p>{history.workspace_changed ? "The project changed outside this run. Nothing was applied; the run's result is kept." : history.applied_commit ? 'The run’s result was applied to the project folder.' : 'The run’s result has not been applied to the project folder.'}</p>
    {history.workspace_changed && <AgentPaths {...history.workspace_changed} label="Paths changed outside this run" />}
    {history.joins.filter(j => j.state === 'conflict').map((j,i) => <div key={i}><p>Two agents changed the same files. Neither change was applied to the project.</p><p>Item {j.unit}.</p><AgentPaths paths={j.paths} total={j.paths_total ?? j.paths.length} label="Conflicting paths" /></div>)}
  </div>;
}

export function WorkflowRunView({id, hideWaits, embedded, inChat}: {id: string; hideWaits?: boolean; embedded?: boolean; inChat?: boolean}) {
  const context = useContext(WorkflowContext)!; const {store,catalog,onOpen} = context;
  useWorkflows(store); const r = store.runs.get(id);
  const agents = useWorkflowAgents(store,id,r);
  const owner = useOwnerAction(store.client,catalog,false,`${store.scope}:${id}`);
  const simple = useExperience() === 'simple';
  const [error,setError] = useState(''), [busy,setBusy] = useState(false), [text,setText] = useState(''), [stage,setStage] = useState(''), [artifact,setArtifact] = useState('');
  const lock = useRef(false);
  useEffect(() => {
    const release = store.view(id, embedded), cached = store.runs.get(id);
    if (!cached || !embedded && workflowEnded(cached, cached) && !cached.report) {
      void store.readRun(id).catch(e => setError(problem(e)));
    }
    return release;
  }, [store, id, embedded]);
  const viewResult = useRef(context.onViewResult);
  viewResult.current = context.onViewResult;
  useEffect(() => { if (r && !embedded && workflowEnded(r, r)) viewResult.current?.(id); }, [id, embedded, r?.status, r?.report?.digest]);
  async function action(kind: 'pause'|'resume'|'stop'|'message') {
    if (!r || lock.current) return; lock.current = true; setBusy(true); setError(''); const op = `workflow-${kind}:${id}`;
    try {
      const payload = kind === 'stop' ? {run_id:id} : kind === 'message' ? {run_id:id,stage_key:stage || r.stages[0]?.key,text} : {run_id:id,expected_revision:r.revision};
      const saved = pendingMutation<typeof payload>(store.scope,op) ?? payload;
      const request_key = mutationKey(store.scope,op,saved);
      if (kind === 'message') { await store.client.workflowMessage({...saved,request_key} as Parameters<typeof store.client.workflowMessage>[0]); setText(''); }
      else {
        const result = kind === 'stop' ? await store.client.workflowStop(id,request_key) : kind === 'pause' ? await store.client.workflowPause({...saved,request_key} as Parameters<typeof store.client.workflowPause>[0]) : await owner.run('workflows.resume',{run_id:id},() => store.client.workflowResume({...saved,request_key} as Parameters<typeof store.client.workflowResume>[0]));
        store.putRun(result.run);
      } mutationDone(store.scope,op);
    } catch (e) { if (executionRefused(toPortalError(e).code) || isDefiniteRefusal(toPortalError(e))) mutationDone(store.scope,op); setError(problem(e)); }
    finally {lock.current = false;setBusy(false);}
  }
  async function fullReport() {
    if (!r?.report || lock.current) return; lock.current = true; setBusy(true);
    try { let offset: number | null = 0, content = ''; const seen = new Set<number>();
      while (offset !== null) { if (seen.has(offset)) throw new Error('Repeated artifact page.'); seen.add(offset); const a = await store.client.workflowArtifact(id,r.report.artifact_id,offset); if (a.encoding !== 'utf8' || a.digest !== r.report.digest) throw new Error('The report could not be verified.'); content += a.content; offset = a.next_offset; } setArtifact(content);
    } catch (e) {setError(problem(e));} finally {lock.current = false;setBusy(false);}
  }
  if (!r) return <section className="workflow-run"><p>Reading the workflow run.</p>{error && <p role="alert">{error}</p>}</section>;
  const stale = store.stale.has(id), terminal = workflowTerminal(r.status) && r.status !== 'interrupted';
  const proposal = [...store.proposals.values()].find(p => p.proposal.run_id === id)?.proposal;
  const layout = workflowItemLayout(r.stages, !!agents.children);
  const chatStatus = inChat ? context.chatRunStatus?.(id) : undefined;
  const waits = hideWaits || terminal ? [] : r.needs_you.filter(w => w.state === 'open');
  const content = <>{!chatStatus && <span className="preview-tag" title="Workflows are a preview in 0.99. A run may stop before it finishes. Chat, agents and Builder are not affected.">Preview</span>}{owner.dialog}
    {stale && <p role="alert">This view is out of date. Observation ended; this does not mean the run stopped. <button disabled={busy} onClick={() => void store.readRun(id,true).catch(e => setError(problem(e)))}>Reconnect to this run</button></p>}
    {!chatStatus && <p role="status">{runState(r.status)}</p>}{r.status === 'accepted' && r.reason === 'workflow runner not installed in this build' && <p>This run was accepted, but no work was executed.</p>}{!chatStatus && r.reason && <p>{plain(r.reason)}.</p>}
    <WorkflowUsage run={r} />
    {agents.spend && agents.children && <p>{agents.total} {agents.total === '1' ? 'agent started' : 'agents started'} · {agents.spend.calls.spent} model calls used.</p>}
    {r.review?.downgraded && <p>You chose review by the same model.</p>}
    <ol>{layout.numbered.map((s,i) => <li key={s.key} data-stage-key={s.key}>
      <strong>Stage {i+1}: {kindName(s.kind)}.</strong> {runState(s.state)}
      {s.kind === 'agent' && !stageNotStarted(s.state) && (s.actual_models.length ?
        <p>{stageAgent(s, proposal) || 'Agent'} using {s.actual_models.map(b => b.model).join(', ')}.</p> : stageWithoutModel(s) &&
        <p>The executing agent and model have not been reported yet.</p>)}
      {s.reason && <p>{plain(s.reason)}</p>}{s.conversation_id && <button onClick={() => onOpen(s.conversation_id!)}>Open in Agents</button>}
      <StageAgents children={agents.items} stage={s} units={layout.items.get(s.key)} history={agents.history} proposal={proposal} simple={simple} onOpen={onOpen} />
    </li>)}</ol>
    {agents.unreadable && <p role="status">The agent details could not be read.</p>}
    {agents.cursor && <button disabled={agents.busy} onClick={() => void agents.more()}>Show more agents ({agents.items.length} of {agents.total} shown)</button>}
    {!chatStatus && waits.map(w => <WorkflowWaitCard key={w.wait_id} wait={w} run={r} />)}
    {!terminal && <div className="workflow-controls"><button disabled={busy} onClick={() => void action('stop')}>Stop run</button><button disabled={busy || r.status === 'stopping'} onClick={() => void action(r.status === 'paused' || r.status === 'interrupted' ? 'resume' : 'pause')}>{r.status === 'paused' || r.status === 'interrupted' ? 'Resume run' : 'Pause run'}</button>
      <label>Message for a stage <select aria-label="Workflow message stage" value={stage || r.stages[0]?.key || ''} onChange={e => setStage(e.target.value)}>{r.stages.map(s => {
        const item = layout.placement.get(s.key);
        const alias = s.agent_alias;
        const suffix = s.key.slice(s.key.lastIndexOf('/') + 1);
        const phase = suffix === 'build' ? 'first build' : /^(?:fix|review|checks)-\d+$/.test(suffix) ? suffix.replace('-', ' ') : '';
        const label = item ? `Item ${item.unit}: ${alias ? stageAgent(s, proposal) : kindName(s.kind)}${phase ? ', ' + phase : ''}` : `Stage ${layout.numbered.findIndex(n => n.key === s.key) + 1}: ${kindName(s.kind)}`;
        return <option key={s.key} value={s.key}>{label}</option>;
      })}</select><textarea aria-label="Workflow message" maxLength={12000} value={text} onChange={e => setText(e.target.value)} /></label><button disabled={busy || !text.trim()} onClick={() => void action('message')}>Send message to stage</button></div>}
    {workflowEnded(r, r) && <RunAgainControl store={store} runId={id} />}
    {error && <p role="alert">{error}</p>}
    {!simple && <details><summary>Details</summary><pre>{recordText(r)}</pre></details>}
    {agents.history && <RunHistory history={agents.history} />}
    {r.report && <article className="workflow-report" aria-label="Workflow report"><h4>Workflow report</h4><p>This report was recorded by the workflow service.</p><p className="action-text">{r.report.summary}</p>
      {r.report.units.flat().map((u,i) => <p key={`${i}:${u.id}`}>Item {i+1}: {plain(u.verdict ?? u.state ?? 'unknown')}. {u.reason}</p>)}
      <p>{r.report.checks.length ? `Checks recorded: ${r.report.checks.length}.` : 'No deterministic checks ran.'}</p>{r.report.caveats.map((c,i) => <p key={i}>{c}</p>)}
      <details><summary>Details</summary><button disabled={busy} onClick={() => void fullReport()}>Read the full report</button>{artifact && <pre>{artifact}</pre>}{!simple && <pre>{recordText(r.report)}</pre>}</details>
    </article>}
  </>;
  return <section className="workflow-run bob-action-card" aria-label="Workflow run" data-state={chatStatus?.item.status}>
    <h3>{r.name}</h3>
    {chatStatus ? <>
      <p className="workflow-chat-state" role="status">{chatStatus.item.text}</p>
      {chatStatus.item.status === 'needs' && waits.filter(w => store.waitDeadline(w) > Date.now())
        .map(w => <WorkflowWaitCard key={w.wait_id} wait={w} run={r} chat={'workflow-wait:' + w.wait_id === chatStatus.item.needId ? 'primary' : 'additional'} />)}
      <details className="workflow-chat-details"><summary>Show the run</summary>{content}</details>
      {chatStatus.link}
    </> : content}
  </section>;
}

export function WorkflowConversation({conversationId}: {conversationId: string}) {
  const c = useContext(WorkflowContext)!; useWorkflows(c.store);
  const cardRunIds = new Set([...c.store.proposals.values()].filter(p => p.source.conversationId === conversationId).map(p => p.proposal.run_id));
  return <>{[...c.store.summaries.values()].filter(r => r.origin_conversation_id === conversationId && !cardRunIds.has(r.id)).map(r => <WorkflowRunView key={r.id} id={r.id} embedded />)}</>;
}
export function WorkflowNeeds() {
  const c = useContext(WorkflowContext)!; useWorkflows(c.store);
  return <section aria-label="Workflows needing you"><h2>Workflows needing you</h2>
    {c.store.proposalsAdvertised && <button onClick={() => void c.store.refreshProposals()}>Refresh workflow proposals</button>}
    {c.store.error && <p role="alert">Pending proposals could not be refreshed. Try refreshing again.</p>}
    {[...c.store.proposals].filter(([,p]) => p.proposal.state === 'proposed').map(([id,p]) => <WorkflowProposalCard key={id} id={id} source={p.source} />)}
    {[...c.store.runs.values()].filter(r => r.needs_you.some(w => w.state === 'open')).map(r => <section key={r.id}><h3>{r.name}</h3><button onClick={() => c.onOpen(r.origin_conversation_id ?? '')}>Open the run conversation</button><WorkflowRunView id={r.id} /></section>)}
  </section>;
}
export function WorkflowRuns() {
  const c = useContext(WorkflowContext)!; useWorkflows(c.store); const [selected,setSelected] = useState<string | null>(null), [error,setError] = useState('');
  useEffect(() => { void c.store.discover().catch(e => setError(problem(e))); },[c.store]);
  return <section aria-label="Workflow runs"><h2>Workflow runs</h2><button onClick={() => void c.store.discover().catch(e => setError(problem(e)))}>Refresh workflow runs</button>
    {[...c.store.summaries.values()].map(r => <button className="workflow-run-row" key={r.id} onClick={() => setSelected(r.id)}>{r.name}: {runState(r.status)}</button>)}
    {selected && <WorkflowRunView key={selected} id={selected} />}{error && <p role="alert">{error}</p>}
  </section>;
}
