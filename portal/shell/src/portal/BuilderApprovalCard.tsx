import { Protected } from './look/Protected';
import { CHANGED, UNCERTAIN, Decisions, DecisionRow, ApprovalCard, description, usePressGuard } from './ApprovalCard';
import { DiffBlock, isDiff, visible } from './DiffBlock';
import { useContext, useEffect, useRef, useState, type ReactNode } from 'react';
import type { PortalClient } from './portal-client';
import type { BuilderApproval, BuilderDecision, Catalog } from './portal-protocol';
import { builderTime, isRateLimited, toPortalError } from './portal-protocol';
import { DENY, useOwnerAction } from './OwnerControls';
import { canonical, mutationDone, mutationKey } from './durable-runs';
import { PermissionSummary, permissionDisplay } from './PermissionSummary';
import { validBuilderApproval } from './builder-read-validation';
import { APPROVAL_GONE, useBuilderRead } from './builder-read-store';
import { ReadFaultText } from './provider-restart';
import type { LibraryStore } from './library';
import { useExperience } from './experience';

const id = (value: unknown): value is string => typeof value === 'string' && /^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$/.test(value);

// Model text supplies lookup identifiers only. Never use its summary/detail/mode.
export function builderApprovalIds(content: string, conversationId: string): string[] {
  const ids = new Set<string>();
  for (const match of content.matchAll(/```bob-builder-approval[^\S\n]*\n([\s\S]*?)```/g)) {
    if (match[1].length > 512 * 1024) continue;
    try {
      const value = JSON.parse(match[1]);
      if (value?.schema_version === 1 && value.conversation_id === conversationId && id(value.approval_id)) ids.add(value.approval_id);
    } catch { /* incomplete or malformed blocks are inert */ }
  }
  return [...ids];
}

export { validBuilderApproval } from './builder-read-validation';

// A hand-off Start click covers the Builder creating its own workspace for that task.
// The caller passes this only for the hand-off it started; the card then takes the
// same "Allow for task" decision the owner would click, once, through the owner check.
export type AutoAllow = { claimed: (approvalId: string) => boolean; claim: (approvalId: string) => void };

export function autoAllowable(record: BuilderApproval | null): boolean {
  return !!record && record.state === 'pending' && record.kind === 'workspace' && record.detail.action === 'create' && builderTime(record.expires_at) > Date.now();
}

function nothingDone(record: BuilderApproval) {
  if (record.summary === 'checkpoint_restore') return 'Nothing was brought back.';
  return record.kind === 'command' ? 'Nothing was run.' : 'Nothing was changed.';
}

const NOT_BEGUN = 'Stopped before changing the files.';

// "Nothing was run" must be proved: nobody allowed it, or the server says that it had not begun.
export function stoppedBeforeStart(record: BuilderApproval) {
  return (record.state === 'stopped' || record.execution_state === 'stopped') && (record.state !== 'allowed' ||
    !stopDetail(record) && (record.result?.started === false || record.result?.detail === NOT_BEGUN));
}

function stopDetail(record: BuilderApproval) {
  const detail = record.result?.detail;
  return typeof detail === 'string' && detail.trim() !== NOT_BEGUN ? detail.trim() : '';
}

function stopLine(record: BuilderApproval) {
  if (stoppedBeforeStart(record)) return 'You stopped this. ' + nothingDone(record);
  return stopDetail(record) || (record.kind === 'command' ?
    'The command had already started. It may have changed files. Say "go back" to undo.' :
    'You stopped this. Some files may have changed.');
}

// Only replace the server's entire parking line. The summary is its display
// title, stripped and limited to 300 characters by execution/parking.py.
export function settledAnswer(text:string, records:BuilderApproval[]) {
  if (!text.includes('Waiting for you: ')) return text;
  return text.replace(/^Waiting for you: (.{1,300})\. It is in Needs you; I will continue when you answer\.$/gmu,
    (line,summary) => {
      const record = records.find(row => typeof row.display?.title === 'string' &&
        [...row.display.title.trim().slice(0,600)].slice(0,300).join('') === summary) ??
        (records.length === 1 && !records[0].display?.title ? records[0] : undefined);
      if (!record) return line;
      if (record.state === 'denied') return 'You said no. ' + nothingDone(record);
      if (record.state === 'expired') return 'Nobody answered in time. ' + nothingDone(record);
      if (record.state === 'stopped' || record.execution_state === 'stopped')
        return stoppedBeforeStart(record) ? stopLine(record) : 'Stopped';
      if (record.execution_state === 'running') return 'Running';
      return record.state === 'allowed' ? 'Approved.' : line;
    });
}

export function BuilderApprovalCards(props: { content: string; client: PortalClient; catalog: Catalog | null; conversationId: string; scope: string; refreshKey?: string; libraryStore?: LibraryStore; includePending?: boolean; exclude?: string[]; stopped?: boolean; autoAllow?: AutoAllow }) {
  const contentIds = builderApprovalIds(props.content, props.conversationId);
  const store = useBuilderRead(props.client, props.conversationId, props.scope, props.refreshKey, undefined, props.includePending || contentIds.length > 0);
  const ids = [...new Set([...contentIds, ...(props.includePending ? (store.mode?.approvals ?? []).filter(a => a.conversation_id === props.conversationId && id(a.approval_id)).map(a => a.approval_id) : [])])].filter(id => !props.exclude?.includes(id));
  const decided = ids.filter(id => { const row = store.records.get(id); return row && row.state !== 'pending'; });
  const pending = ids.filter(id => !decided.includes(id));
  const records = decided.map(id=>store.records.get(id)!);
  const warning = records.map(receiptWarning).find(Boolean);
  const stops = records.filter(row=>
    row.state==='stopped' || row.execution_state==='stopped' ||
    props.stopped && row.execution_state==='unknown' && row.state==='allowed' && (row.result?.started || stopDetail(row)));
  const card = (approvalId: string) => <BuilderApprovalCard key={`${props.conversationId}:${approvalId}`} {...props} hideWarning={decided.length > 1} approvalId={approvalId} autoAllow={props.autoAllow} />;
  return <>{pending.map(card)}{decided.length > 1 ? <> <details className="builder-steps"><summary>{builderStepsSummary(records)}</summary>{decided.map(card)}</details>{warning && <p className="receipt-warning">{warning}</p>}</> : decided.map(card)}
    {records.length > 1 && records.filter(row=>row.summary==='checkpoint_restore' && builderOutcome(row)==='Done').map(row=>
      <p key={row.approval_id}>{builderActionLine(row)}</p>)}
    {stops.map(row => stoppedBeforeStart(row) && settledAnswer(props.content,[row]) !== props.content ? null :
      <p key={row.approval_id} role="status">{stopLine(row)}</p>)}
  </>;
}

export function waitingUntil(at:number, now = Date.now()) {
  const day = new Date(at), today = new Date(now);
  if (day.toDateString() === today.toDateString()) return 'Expires at '+day.toLocaleTimeString();
  const date = day.toLocaleDateString(undefined,{month:'long',day:'numeric'});
  return 'Waiting until '+date+(at-now>2*86400000 ? '' : ' at '+day.toLocaleTimeString());
}

export function receiptWarning(record:BuilderApproval) {
  const warning = record.result?.receipt?.warning ?? record.result?.warning ?? record.warning;
  return typeof warning === 'string' ? warning.trim() : '';
}

/** What the person says yes or no to. Not how long it waits: a card gets more time when the reply ends while it waits. */
const asked = ({ expires_at: _, parked_at: __, ...request }: BuilderApproval) => canonical(request);

export function BuilderApprovalCard({ stopped, hideWarning, inbox, client, catalog, conversationId, approvalId, scope, refreshKey, workflow, onDecision, deadline = Infinity, autoAllow }: {
  client: PortalClient; catalog: Catalog | null; conversationId: string; approvalId: string; scope: string; refreshKey?: string; libraryStore?: LibraryStore; autoAllow?: AutoAllow;
  stopped?:boolean; hideWarning?:boolean; inbox?:boolean; workflow?: { context: ReactNode; summaryShown?: boolean; expired: boolean; expiry: (expiresAt: number) => ReactNode; inbox: boolean; projectName?: string; workspaceName?: string };
  onDecision?: (record: BuilderApproval) => void;
  deadline?: number;
}) {
  const context=useContext(Decisions);
  const simple = useExperience() === 'simple';
  const owner = useOwnerAction(client, catalog, false, JSON.stringify([scope, conversationId, approvalId, refreshKey]));
  const store = useBuilderRead(client, conversationId, scope, refreshKey, approvalId);
  const record = store.records.get(approvalId) ?? null;
  const setRecord = (value: BuilderApproval | null) => store.setRecord(approvalId, value);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [now, setNow] = useState(Date.now());
  const epoch = useRef(0);
  const mutating = useRef(false);
  const wait = usePressGuard();
  const readSequence = useRef(0);
  const read = async (_generation: number) => { if (!mutating.current) await store.refresh(); };
  useEffect(() => {
    epoch.current++; mutating.current = false; setError(''); setBusy(false);
    return () => { epoch.current++; };
  }, [client, conversationId, approvalId, refreshKey, scope]);
  const expiry = record && Math.min(deadline,builderTime(record.expires_at));
  useEffect(() => {
    if (!expiry || record?.state !== 'pending' || expiry <= now) return;
    const tick = setTimeout(()=>setNow(Date.now()), Math.min(2147483647,Math.max(0,expiry-Date.now())));
    return ()=>clearTimeout(tick);
  }, [expiry,record?.state,now]);
  useEffect(() => { if (record && record.state !== 'pending') mutationDone(scope, `builder-approval:${approvalId}`); }, [record, scope, approvalId]);
  useEffect(() => {
    // Claimed before deciding: one attempt per approval, even across reloads. If it
    // fails, the card stays as it is and the owner decides by hand.
    if (stopped || !autoAllow || busy || !autoAllowable(record) || autoAllow.claimed(approvalId)) return;
    autoAllow.claim(approvalId);
    void decide('allow_session');
  }, [autoAllow, record, busy, approvalId, stopped]);
  /** `keep`: another yes to the same card, which leaves alone what Bob did not surely make. */
  async function decide(decision: BuilderDecision, keep?: string) {
    if (stopped || !record || busy || mutating.current || record.state !== 'pending' || Math.min(deadline,builderTime(record.expires_at)) <= Date.now()) return;
    const generation = epoch.current;
    const stopCount = store.stopCount;
    let sent = false;
    mutating.current = true; readSequence.current++; setBusy(true); setError('');
    try {
      await owner.run('builder.approve', { approval_id: approvalId }, async () => {
        const current = await client.builderApprovalGet(approvalId);
        if (generation !== epoch.current) throw new Error('Conversation changed.');
        if (!validBuilderApproval(current, conversationId, approvalId) || asked(current) !== asked(record) || Math.min(deadline,builderTime(current.expires_at)) <= Date.now()) {
          setRecord(validBuilderApproval(current,conversationId,approvalId)?current:null);
          setError(CHANGED); context.report(CHANGED,conversationId); return;
        }
        const payload = { approval_id: keep ?? approvalId, decision };
        const operation = `builder-approval:${approvalId}`;
        sent = true;
        const unwatch = decision === 'deny' ? undefined : store.watchDecision();
        const result = await client.builderApprove(payload.approval_id, decision, mutationKey(scope, operation, payload)).finally(unwatch);
        if (![approvalId, keep].includes(result.approval_id) || !['allowed', 'denied', 'expired', 'stopped'].includes(result.state)) throw new Error('Invalid decision receipt. Refresh server state.');
        mutationDone(scope, operation);
        const receipt = { ...current, state: result.state, execution_state: result.execution_state, result: result.result };
        const latest = store.records.get(approvalId);
        if (latest?.state === 'stopped' || latest?.execution_state === 'stopped') return;
        if (generation === epoch.current || onDecision) setRecord(receipt);
        onDecision?.(receipt);
        const stoppedMeanwhile = stopCount !== store.stopCount || result.execution_state === 'stopped' || result.result?.status === 'stopped';
        if (result.state !== 'allowed' || !stoppedMeanwhile)
          context.report(result.state==='allowed'?'Approved.':result.state==='denied'?'Denied.':'This request has closed.',conversationId,description(record.about)?.title ?? builderActionLabel(record,false));
        if (generation === epoch.current) {
          window.dispatchEvent(new CustomEvent('bob-builder-changed', { detail: { conversation_id: conversationId } }));
        }
      }, undefined, decision === 'deny' ? DENY : undefined);
    } catch (e) {
      if (generation !== epoch.current) context.report(sent ? UNCERTAIN : 'Your answer was not sent. Please answer again.',conversationId);
      else if (toPortalError(e).code !== 'owner_cancelled') {
        const typed = toPortalError(e);
        if (isRateLimited(typed)) {
          mutationDone(scope, `builder-approval:${approvalId}`);
          setError(typed.detail);
        } else {
          setError(UNCERTAIN); context.report(UNCERTAIN,conversationId);
        }
      }
    } finally { if (generation === epoch.current) { mutating.current = false; setBusy(false); } }
  }
  const expired = record && (record.state === 'expired' || Math.min(deadline,builderTime(record.expires_at)) <= Math.max(now,Date.now()) && record.state === 'pending');
  const disabled = busy || !record || record.state !== 'pending' || !!expired || workflow?.expired;
  const readButton = <button type="button" disabled={busy} onClick={() => void read(epoch.current)}>Refresh</button>;
  const detail = record && <>
      <PermissionSummary value={record} fallback={record.summary} fullRecord={record.state !== 'pending'} /><p>Authorization: {expired ? 'expired' : record.state} · Mode: {record.mode}</p>
      <p role="status">{builderOutcome(record, !!expired)}</p>
      {record.session_until && <p>Task scope ends two hours after the last step, or when this task ends, you stop, change workspace or mode, or log out.</p>}
      {record.state === 'pending' && !expired && <p>{waitingUntil(builderTime(record.expires_at))}</p>}
      {record.kind === 'network' && <><p>Domain: {record.detail.domain}</p><p>Method: {record.detail.method ?? 'not visible (HTTPS CONNECT)'}</p></>}
      {record.kind === 'workspace' && <><p>{record.detail.action === 'create' ? 'Create and mount' : 'Mount'}: {record.detail.root_label}</p>
        {record.result?.receipt?.kind === 'workspace' && record.result.status === 'completed' && <p role="status">{record.result.receipt.text}</p>}
      </>}
      {record.detail.path && <p>Path: {record.detail.path}</p>}
      {record.detail.cwd && <p>Working directory: {record.detail.cwd}</p>}
      {record.kind === 'command' && <p>Network: bounded by the project allowlist; new domains need approval.</p>}
  </>;
  if (!record && store.archived && !store.error) return null;
  if (!record && store.recordErrors.get(approvalId)===APPROVAL_GONE)
    return <p>{APPROVAL_GONE}</p>;
  if (stopped && record?.state === 'pending' && record.execution_state!=='running') return null;
  const decided = record && (record.state !== 'pending' || record.execution_state==='running');
  const actions=record && !expired && <DecisionRow about={record.about} title={builderActionLabel(record,false)} conversationId={conversationId} disabled={disabled} decide={yes=>decide(yes?'allow_once':'deny')}/>;
  const keep = record?.detail.restore?.keep, kept = keep?.names ?? [], keeps = Math.max(keep?.count ?? 0, kept.length);
  const keepRow = record && !expired && keep?.id === 'keep-' + approvalId && <div className="decision-row keep-row">
    <span>{keeps ? `${keeps === 1 ? 'This stays as it is' : 'These stay as they are'}: ${kept.map(visible).join(', ')}${keeps > kept.length ? ` and ${keeps - kept.length} more` : ''}.` : 'What Bob did not make stays as it is.'}</span>
    <button type="button" disabled={disabled || wait} onClick={() => void decide('allow_once', keep.id)}>{keep.label || 'Go back, keep my files'}</button></div>;
  const name = context.agentName?.('builder');
  const author = !decided && name && name !== 'Builder' && <strong>{name}</strong>;
  const Heading = workflow?.inbox ? 'h2' : 'h3';
  if (workflow) return <Protected key={approvalId} label="Review Builder request" anchor={'approval-'+approvalId} when={!decided}><section className="workflow-builder-approval" aria-label="Builder approval" id={'approval-'+approvalId} tabIndex={-1}>
    {author}
    {!description(record?.about) && !workflow.summaryShown && <Heading>{record ? workflowBuilderHeadline(record) : 'The Builder needs your approval'}</Heading>}
    {workflow.context}
    {record ? <>
      <ApprovalCard about={record.about} raw={record.detail} /><WorkflowBuilderDetails record={record} projectName={workflow.projectName} workspaceName={workflow.workspaceName} />
      {decided && !expired && <p role="status">{workflowBuilderOutcome(record)} {receiptWarning(record)}</p>}
      {(!decided || record.state === 'expired') && workflow.expiry(builderTime(record.expires_at))}
      {!decided && !expired && !workflow.expired && <div className="workflow-wait-actions">{actions}{keepRow}</div>}
    </> : <><p>Reading the Builder’s request.</p>{workflow.expiry(Infinity)}{(store.error || store.recordErrors.get(approvalId)) && readButton}</>}
    {(store.error || store.recordErrors.get(approvalId)) && <small role="status"><ReadFaultText client={client} error={store.fault} fallback={store.error || store.recordErrors.get(approvalId)} /></small>}
    {error && <p role="alert">{error}</p>}{owner.dialog}
  </section></Protected>;
  return <Protected key={approvalId} label="Review Builder request" anchor={'approval-'+approvalId} when={!decided} context={inbox && author}><section className={decided ? 'builder-step' : 'set-card builder-pending'} aria-label="Builder approval" id={'approval-'+approvalId} tabIndex={-1} style={{ minWidth: 0 }}>
    {!inbox && author}
    {record ? decided ? <><div className="builder-step-line"><span>{builderActionLine(record)}</span><details><summary>Details</summary>{detail}{readButton}</details></div>{!hideWarning && receiptWarning(record) && <p className="receipt-warning">{receiptWarning(record)}</p>}</> : <>
      <ApprovalCard about={{ ...record.about as object, raw: false }} raw={record.detail}>{/* "Details" below holds the full record. */}
      <h3>Builder {record.kind === 'workspace' ? 'workspace approval' : record.kind === 'network' ? 'network approval' : record.mode === 'suggest' ? 'proposal' : 'approval'}</h3>
      {simple ? <>
        <p>{builderActionLabel(record, false)}</p>
        <PermissionSummary value={record} fallback={record.summary} collapseAction={record.kind === 'write' || record.kind === 'edit' ? 'Show change' : 'Show command'} />
        <p>Authorization: {expired ? 'expired' : record.state} · Mode: {record.mode}</p>
        <p role="status">{builderOutcome(record, !!expired)}</p>
        {record.session_until && <p>Task scope ends two hours after the last step, or when this task ends, you stop, change workspace or mode, or log out.</p>}
        {!expired && <p>{waitingUntil(builderTime(record.expires_at))}</p>}
        {record.kind === 'command' && <p>Network: bounded by the project allowlist; new domains need approval.</p>}
        {record.kind === 'workspace' && permissionDisplay(record)?.lines.map((line, i) => <p key={i}>{line}</p>)}
      </> : detail}
      </ApprovalCard>
      {description(record.about) && <PermissionSummary hideScope value={record} fallback={record.summary} collapseAction={record.kind==='write'||record.kind==='edit'?'Show change':'Show command'}/>}
      {description(record.about) && <p>{expired ? 'Expired' : waitingUntil(builderTime(record.expires_at))}</p>}
      {actions}{keepRow}
      {!inbox && !expired && <details className="more-decisions"><summary>More choices</summary>
      {record.summary !== 'fs_delete' && record.summary !== 'checkpoint_restore' && <button type="button" disabled={disabled || wait} onClick={() => void decide('allow_session')}>{record.kind === 'workspace' ? 'Allow for task' : 'Allow for session'}</button>}
      {description(record.about) && record.summary !== 'fs_delete' && record.summary !== 'checkpoint_restore' && permissionDisplay(record) && <p>{permissionDisplay(record)?.scope}</p>}
      {record.kind === 'network' ? <><button type="button" disabled={disabled || wait} onClick={() => void decide('allow_project')}>Always for this project</button><p>This allows the whole site, for every task in this project.</p></> : record.kind !== 'workspace' && !permissionDisplay(record) && <p>Session scope is unavailable from this server. Review Details before allowing.</p>}
      </details>}
      {readButton}
    </> : <><p>Waiting for a verified server approval record.</p>{readButton}</>}
    {(store.error || store.recordErrors.get(approvalId)) && <small role="status"><ReadFaultText client={client} error={store.fault} fallback={store.error || store.recordErrors.get(approvalId)} /></small>}
    {error && <p role="alert">{error}</p>}{owner.dialog}
  </section></Protected>;
}

export function workflowBuilderHeadline(record: BuilderApproval) {
  if (record.kind === 'command') return 'The Builder wants to run a command';
  if (record.summary === 'fs_move') return `The Builder wants to move ${record.detail.path || 'a file'}`;
  if (record.kind === 'write' || record.kind === 'edit') return `The Builder wants to change ${record.detail.path || 'a file'}`;
  if (record.kind === 'network') return `The Builder wants to connect to ${record.detail.domain || 'a network service'}`;
  return `The Builder wants to ${record.detail.action === 'create' ? 'create' : 'open'} a workspace`;
}

function WorkflowBuilderDetails({ record, projectName, workspaceName }: { record: BuilderApproval; projectName?: string; workspaceName?: string }) {
  const detail = record.detail;
  const command = detail.command ?? '';
  const preview = command.split('\n', 5).slice(0, 4).join('\n').slice(0, 600);
  const diff = detail.diff ?? '';
  const lines = diff.split('\n').filter(line => !line.startsWith('+++ ') && !line.startsWith('--- '));
  const added = lines.filter(line => line.startsWith('+')).length, removed = lines.filter(line => line.startsWith('-')).length;
  const scope = permissionDisplay(record)?.scope;
  const paths = [...new Set([detail.workspace, detail.cwd].filter(Boolean))];
  const runCopy = paths.some(path => /(?:^|[\\/])run-workspaces[\\/]/.test(path!));
  const label = workspaceName && !/[\\/]/.test(workspaceName) ? workspaceName : projectName;
  const folder = runCopy ? (label ? `the run’s own copy of ${label}` : 'the run’s own workspace') : label || 'Workspace root';
  const longCommand = command.length > preview.length;
  return <div className="workflow-builder-details">
    {record.kind === 'command' && <>
      {command ? <pre className={longCommand ? 'workflow-command-preview' : undefined}>{longCommand ? preview : command}</pre> : <p>The command was not reported.</p>}
      {(longCommand || paths.length > 0) && <details className="workflow-command"><summary>Show all</summary>
        {longCommand && <pre>{command}</pre>}
        {paths.map(path => <p key={path}>Working path · <code>{path}</code></p>)}
      </details>}
      <p>Working folder · {folder}</p>
      <p>Network · {detail.network === true ? 'Uses the project allowlist' : detail.network === false ? 'No network access' : 'Uses the workspace network policy'}</p>
    </>}
    {(record.kind === 'write' || record.kind === 'edit') && (diff ? <>
      <p>{added} {added === 1 ? 'line' : 'lines'} added · {removed} {removed === 1 ? 'line' : 'lines'} removed</p>
      <details><summary>Show the change</summary>{isDiff(diff) ? <DiffBlock diff={visible(diff).replace(/^--- .*\n\+\+\+ .*\n/, '')} /> : <pre>{diff}</pre>}</details>
    </> : <p>The server did not supply a diff.</p>)}
    {record.kind === 'network' && <p>{detail.method || 'HTTPS CONNECT'} · {detail.domain}</p>}
    {record.kind === 'workspace' && <p>{detail.root_label || detail.name}</p>}
    {scope && <p className="subtle">{scope}</p>}
  </div>;
}

export function workflowBuilderOutcome(record: BuilderApproval) {
  const outcome = builderOutcome(record);
  if (outcome === 'Done') return 'Done.';
  if (outcome.startsWith('Running')) {
    if (record.execution_state !== 'running' && record.kind !== 'network') {
      return record.kind === 'command' ? 'Approved. Waiting for the command to start.' : 'Approved. Waiting for the Builder to start.';
    }
    return record.kind === 'command' ? 'Approved. The command is running.' : 'Approved. The Builder is working.';
  }
  if (record.state === 'denied') return 'Rejected.';
  return outcome;
}

export function builderOutcome(record: BuilderApproval, expired = false): string {
  if (record.state === 'stopped' || record.execution_state === 'stopped') return 'Stopped · nothing will be replayed.';
  if (record.state === 'denied') return 'Denied · this action was not run.';
  if (expired || record.state === 'expired') return 'Expired · request a fresh proposal; this action will not run.';
  if (record.execution_state === 'unknown' || record.result?.status === 'unknown') return 'Outcome unknown · inspect the receipt before requesting any new action. Nothing is replayed.';
  if (record.state === 'pending' && record.execution_state!=='running') return 'Waiting for you';
  if (record.execution_state === 'failed' || record.result?.error || (record.result?.exit_code !== undefined && record.result.exit_code !== 0)) {
    return `${record.kind === 'write' || record.kind === 'edit' ? 'Write failed' : record.kind === 'command' ? 'The command ended with an error' : 'This step did not work'}${record.detail.path ? ': ' + record.detail.path : ''}${record.result?.exit_code ? ` (exit code ${record.result.exit_code})` : ''}. The Builder can look at why — ask it to continue.`;
  }
  if (record.execution_state === 'completed' || record.result?.status === 'completed' || record.result?.exit_code === 0) return 'Done';
  return 'Running · waiting for the execution receipt.';
}

export function builderActionLabel(record: BuilderApproval, past = true): string {
  // The server says restored = false as soon as one file is missing. "Nothing" needs its count of zero.
  if (record.summary === 'checkpoint_restore' && past && record.result?.restored === false)
    return record.result.applied === 0 ? 'Nothing could be brought back.' : 'Went back, but not everything could be brought back.';
  if (record.summary === 'checkpoint_restore') return past ? 'Went back to an earlier version' : 'Go back to an earlier version';
  const path = record.detail.path || 'project files';
  if (record.summary === 'fs_delete') return `${past ? 'Deleted' : 'Delete'} ${path}`;
  if (record.summary === 'fs_move') return `${past ? 'Moved' : 'Move'} ${path}${record.detail.to ? ' to ' + record.detail.to : ''}`;
  if (record.kind === 'write') return `${past ? 'Wrote' : 'Write'} ${path}`;
  if (record.kind === 'edit') return `${past ? 'Updated' : 'Change'} ${path}`;
  if (record.kind === 'network') return `${past ? 'Connected' : 'Connect'} to ${record.detail.domain || 'a network domain'}`;
  if (record.kind === 'workspace') return `${past ? 'Opened' : 'Open'} workspace ${record.detail.root_label || record.detail.name || ''}`.trim();
  return past ? 'Ran a command' : 'Run a command';
}

export function builderActionLine(record: BuilderApproval): string {
  const outcome = builderOutcome(record);
  if (outcome.startsWith('Stopped')) return 'Stopped';
  if (['denied', 'expired'].includes(record.state)) return outcome.split(' · ')[0];
  const label = builderActionLabel(record);
  if (record.summary === 'checkpoint_restore') {
    if (outcome === 'Done') {
      const notes: string[] = [];
      for (const text of [record.result?.detail,record.result?.receipt?.text]) {
        if (typeof text !== 'string') continue;
        const start = text.search(/cannot (?:come back|check)|not brought back/i);
        if (start >= 0 && !notes.includes(text.slice(start))) notes.push(text.slice(start));
      }
      for (const fact of description(record.about)?.facts ?? []) {
        const text = fact.label === 'Files' ? fact.value : fact.label+': '+fact.value;
        const prefix = text.match(/^(?:cannot (?:come back|check)|not brought back):/i)?.[0];
        if (prefix && !notes.some(note=>note.toLowerCase().includes(prefix.toLowerCase()))) notes.push(text);
      }
      return notes.length ? label.replace(/\.$/,'')+'. '+notes.join(' ') : label;
    }
    if (!outcome.startsWith('Running')) return 'Could not go back';
  }
  // Bob knows how a command ended, not what it was for: "passed" would speak of tests that may never have run.
  if (outcome === 'Done') return label;
  if (outcome.startsWith('Outcome unknown')) return label + ' · outcome unknown — nothing will be replayed';

  if (record.execution_state === 'failed' || record.result?.error || record.result?.exit_code !== undefined && record.result.exit_code !== 0) return label + (record.kind === 'command' ? ' · ended with an error' : ' · did not work');
  return builderActionLabel(record, false) + ' · running';
}

export function builderStepsSummary(records: BuilderApproval[]): string {
  const wrong = (row: BuilderApproval) => builderOutcome(row).includes('ask it to continue');
  const failed = records.filter(wrong), last = records[records.length - 1];
  if (failed.length) return `${records.length} steps · ${failed.length} ${failed.every(row => row.kind === 'command') ? 'ended with an error' : 'did not work'}${builderOutcome(last) === 'Done' ? ', the last one went through' : ''}`;
  return `${records.length} steps · ${records.every(row => builderOutcome(row) === 'Done') ? 'all done' : 'review outcomes'}`;
}
