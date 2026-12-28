import type { PortalClient } from './portal-client';
import type { BuilderApproval } from './portal-protocol';
import { builderTime } from './portal-protocol';
import type { WorkflowCatalog, WorkflowEvent, WorkflowProposal, WorkflowRun, WorkflowStageView, WorkflowSummary, WorkflowWait } from './workflow-types';
import { isBuilderWait, workflowEnded, workflowInteger, workflowTerminal } from './workflow-types';

export type ProposalSource = { conversationId: string | null; name: string; revision: number | string; digest: string };
type ProposalReplacement = Pick<WorkflowProposal, 'id' | 'revision' | 'digest'>;
export class WorkflowStore {
  readonly dismissed=new Set<string>();
  proposals = new Map<string, { proposal: WorkflowProposal; source: ProposalSource }>();
  runs = new Map<string, WorkflowRun>();
  summaries = new Map<string, WorkflowSummary>();
  outcomes = new Map<string, { status: string; at: number; revision: WorkflowSummary['revision'] }>();
  proposalReplacements = new Map<string, ProposalReplacement>();
  stale = new Set<string>();
  catalog: WorkflowCatalog | null = null;
  error = '';
  runsError = '';
  checkedAt: number | null = null;
  discoveredAt: number | null = null;
  includeExpired = false;
  proposeAgainAdvertised = false;
  proposalsAdvertised = false;
  seenWaits = new Map<string, WorkflowWait>();
  private recordDeadlines = new Map<string, number>();
  notice: { message: string | BuilderApproval | { expiredAt: number }; conversationId: string | null } | null = null;
  private settled = new Map<string, string>();
  private inboxIds = new Set<string>();
  refreshHistory?: (run: WorkflowRun) => Promise<void>;
  private listeners = new Set<() => void>();
  private version = 0;
  private watching = new Set<string>();
  private awaitingReports = new Set<string>();
  private views = new Map<string, number>();
  private foregroundViews = new Map<string, number>();
  private reads = new Map<string, Promise<unknown>>();
  private eventReads = new Map<string, { last: number; timer?: ReturnType<typeof setTimeout>; dirty: boolean; waiting: boolean }>();
  private alive = true;
  private chatSeq = new Map<string, bigint>();
  constructor(readonly client: PortalClient, readonly scope: string) {
    try {
      const rows = JSON.parse(localStorage.getItem(this.replacementsKey()) ?? '{}');
      this.proposalReplacements = new Map(Object.entries<ProposalReplacement>(rows).filter(([, value]) =>
        typeof value?.id === 'string' && workflowInteger(value.revision) && /^[a-f0-9]{64}$/.test(value.digest)));
    } catch { /* In-memory links are still available. */ }
  }
  private replacementsKey() { return 'bob:workflow-proposal-replacements:v1:' + this.scope; }
  replaceProposal(original: string, previous: string, proposal: WorkflowProposal, source: ProposalSource) {
    const { id, revision, digest } = proposal;
    this.proposals.delete(previous);
    this.proposals.set(id, { proposal, source: { ...source, revision, digest } });
    this.proposalReplacements.set(original, { id, revision, digest });
    try { localStorage.setItem(this.replacementsKey(), JSON.stringify(Object.fromEntries(this.proposalReplacements))); }
    catch { /* Keep the accepted link in this session. */ }
    this.changed();
  }
  subscribe = (fn: () => void) => { this.listeners.add(fn); return () => { this.listeners.delete(fn); }; };
  snapshot = () => this.version;
  changed = () => { this.version++; this.listeners.forEach(fn => fn()); };
  activate() { this.alive = true; for (const r of this.runs.values()) this.syncWatch(r); }
  announce = (message: NonNullable<WorkflowStore['notice']>['message'], conversationId: string | null = null) => {
    if (this.alive) { this.notice = message ? { message, conversationId } : null; this.changed(); }
  };
  recordBuilderDecision(record: BuilderApproval) {
    this.announce(record, record.conversation_id);
    if (record.state !== 'pending') this.settleRecord('approval', record.approval_id, record.state === 'expired' ? 'expired' : 'answered', record.conversation_id);
  }
  observeBuilder(wait: WorkflowWait, record: BuilderApproval) {
    this.setWaitDeadline(wait.wait_id, builderTime(record.expires_at));
    if (record.state === 'expired') {
      const expiredAt = this.waitDeadline(wait);
      this.announce(expiredAt <= Date.now() ? { expiredAt } : 'The Builder’s request expired. Open the run to review what happened.', wait.conversation_id);
      this.settleRecord('approval', record.approval_id, 'expired', record.conversation_id);
    } else if (record.state !== 'pending') this.settleRecord('approval', record.approval_id, 'answered', record.conversation_id);
  }
  setWaitDeadline(waitId: string, deadline: number) {
    if (Number.isFinite(deadline) && this.recordDeadlines.get(waitId) !== deadline) {
      this.recordDeadlines.set(waitId, deadline);
      this.changed();
    }
  }
  waitDeadline(wait: WorkflowWait) {
    const deadline = wait.expires_at ? Date.parse(wait.expires_at) : NaN;
    return Math.min(Number.isFinite(deadline) ? deadline : Infinity, this.recordDeadlines.get(wait.wait_id) ?? Infinity);
  }
  settleRecord(kind: string, recordId: string, state: string, conversationId?: string) {
    for (const r of this.runs.values()) {
      const waits = r.needs_you.filter(w => w.state === 'open' && (kind === 'approval' ? isBuilderWait(w) : w.kind === kind) &&
        w.record_id === recordId && (!conversationId || w.conversation_id === conversationId));
      if (!waits.length) continue;
      for (const wait of waits) this.settled.set(wait.wait_id, state);
      this.putRun(r);
    }
  }
  dispose() { this.alive = false; for (const state of this.eventReads.values()) clearTimeout(state.timer); this.eventReads.clear(); for (const id of this.watching) void this.client.workflowWatch(id, this.runs.get(id)?.event_seq ?? 0, false).catch(() => {}); this.watching.clear(); }
  private queueEventRead(id: string) {
    const state = this.eventReads.get(id) ?? { last: -Infinity, dirty: false, waiting: false };
    this.eventReads.set(id, state); state.dirty = true;
    if (state.timer !== undefined || state.waiting || !this.alive) return;
    const read = () => {
      state.timer = undefined;
      if (!this.alive || !state.dirty) return;
      const pending = this.reads.get('run:' + id);
      if (pending) {
        state.waiting = true;
        void pending.finally(() => { state.waiting = false; if (state.dirty && this.alive) this.queueEventRead(id); }).catch(() => {});
        return;
      }
      void this.readRun(id).catch(() => {});
    };
    const delay = Math.max(0, state.last + 5000 - Date.now());
    if (delay === 0) read(); else state.timer = setTimeout(read, delay);
  }
  private once<T>(key: string, fn: () => Promise<T>): Promise<T> {
    const old = this.reads.get(key); if (old) return old as Promise<T>;
    const p = fn().finally(() => { if (this.reads.get(key) === p) this.reads.delete(key); }); this.reads.set(key, p); return p;
  }
  async proposeEndedRun(runId: string) {
    return this.once('run-again:' + runId, async () => {
      let old = [...this.proposals.values()].find(entry => entry.proposal.run_id === runId);
      if (!old) { await this.refreshProposals(); old = [...this.proposals.values()].find(entry => entry.proposal.run_id === runId); }
      const proposalId = old?.proposal.id ?? this.runs.get(runId)?.proposal_id ?? this.summaries.get(runId)?.proposal_id;
      if (!proposalId) throw new Error('The server has not supplied the original proposal for this run. It must supply that proposal before the run can be proposed again.');
      const {proposal} = await this.client.workflowProposeAgain(proposalId);
      if (proposal.id === proposalId || proposal.state !== 'proposed' || proposal.run_id) throw new Error('A fresh proposal was not returned. Nothing has started.');
      if (old) this.proposals.set(proposalId, {...old, proposal: {...old.proposal, proposed_again_ids: [...(old.proposal.proposed_again_ids ?? []), proposal.id]}});
      const source: ProposalSource = {conversationId: proposal.origin_conversation_id ?? old?.source.conversationId ?? null,
        name: old?.source.name ?? 'you', revision: proposal.revision, digest: proposal.digest};
      this.proposals.set(proposal.id, {proposal: {...proposal, previous_proposal_id: proposal.previous_proposal_id ?? proposalId}, source});
      this.changed(); return proposal.id;
    });
  }
  async loadCatalog(refresh = false) {
    if (this.catalog && !refresh) return this.catalog;
    return this.once('catalog', async () => { const c = await this.client.workflowCatalog(); if (this.alive) { this.catalog = c; this.changed(); } return c; });
  }
  async refreshProposals() {
    if (!this.proposalsAdvertised) return;
    return this.once('inbox', async () => {
      const found = new Map<string, {proposal: WorkflowProposal; source: ProposalSource}>();
      let cursor: string | undefined; const seen = new Set<string>();
      do {
        const page = await this.client.workflowProposals(cursor, 20, this.includeExpired);
        for (const proposal of page.items) {
          if (proposal.kind !== 'workflow_proposal' || !workflowInteger(proposal.revision) || !proposal.proposed_by) throw new Error('The pending proposals could not be read.');
          const old = this.proposals.get(proposal.id);
          const who = proposal.proposed_by;
          const binding = proposal.coverage?.assistant_binding as {face_id?: string} | undefined;
          const originFace = binding?.face_id ?? who.face_id;
          const name = who.token_type === 'agent' ? `${who.actor} (outside agent)` : old?.source.conversationId ? old.source.name : originFace === 'planner' || who.actor === 'planner' ? 'the Planner' : originFace === 'assistant' || who.via === 'assistant' || who.actor === 'assistant' ? 'the Assistant' : who.via === 'owner' ? 'you' : who.actor;
          // A successful Ask again is durable lineage. Keep that receipt when
          // an older listing omits the optional linkage fields.
          const linked = {...proposal, previous_proposal_id: proposal.previous_proposal_id ?? old?.proposal.previous_proposal_id,
            proposed_again_ids: [...new Set([...(old?.proposal.proposed_again_ids ?? []), ...(proposal.proposed_again_ids ?? [])])]};
          found.set(proposal.id, {proposal:linked, source: {conversationId: proposal.origin_conversation_id ?? old?.source.conversationId ?? null, name, revision: proposal.revision, digest: proposal.digest}});
        }
        cursor = page.next_cursor ?? undefined;
        if (cursor && seen.has(cursor)) throw new Error('The server repeated a proposal page.');
        if (cursor) seen.add(cursor);
      } while (cursor);
      if (!this.alive) return;
      for (const id of this.inboxIds) if (!found.has(id)) this.proposals.delete(id);
      for (const [id, entry] of found) this.proposals.set(id, entry);
      this.inboxIds = new Set(found.keys()); this.error = ''; this.checkedAt = Date.now(); this.changed();
    }).catch(e => { if (this.alive) { this.error = String(e); this.changed(); } });
  }
  async proposal(id: string, source: ProposalSource, refresh = false) {
    void this.refreshProposals();
    const existing = this.proposals.get(id);
    if (existing && !refresh) {
      if (source.conversationId && !existing.source.conversationId) {
        const name = existing.proposal.proposed_by?.token_type === 'agent' ? existing.source.name : source.name;
        this.proposals.set(id, {...existing,source:{...existing.source,conversationId:source.conversationId,name}}); this.changed();
      }
      return;
    }
    await this.once('proposal:' + id, async () => {
      const { proposal } = await this.client.workflowProposal(id);
      if (proposal.id !== id || !workflowInteger(proposal.revision) || typeof proposal.digest !== 'string' || !proposal.coverage?.definition?.stages || !proposal.coverage.review) throw new Error('The proposal could not be verified. Ask the agent for a fresh one.');
      if (!this.alive) return;
      this.proposals.set(id, { proposal, source }); this.changed();
      if (proposal.run_id) await this.readRun(proposal.run_id);
    });
  }
  private putSummary(run: WorkflowSummary, detail?: WorkflowRun) {
    if (workflowEnded(run, detail)) {
      if (this.outcomes.get(run.id)?.status !== run.status) {
        this.outcomes.set(run.id, { status: run.status, at: Date.parse(run.updated_at), revision: run.revision });
      }
    } else this.outcomes.delete(run.id);
    this.summaries.set(run.id, run);
  }
  putRun(run: WorkflowRun, replaceStages = true) {
    if (!this.alive || !run || !workflowInteger(run.revision) || !workflowInteger(run.event_seq)) return;
    const old = this.runs.get(run.id);
    if (old && (BigInt(old.revision) > BigInt(run.revision) || BigInt(old.event_seq) > BigInt(run.event_seq))) return;
    if (!workflowEnded(run, run)) this.awaitingReports.delete(run.id);
    else if (old && !workflowEnded(old, old)) this.awaitingReports.add(run.id);
    if (run.report?.outcome === run.status && run.report.assistant_summary !== 'pending') this.awaitingReports.delete(run.id);
    const needs_you = run.needs_you.map(wait => {
      const state = wait.state === 'open' ? this.settled.get(wait.wait_id) : undefined;
      const current = state ? {...wait,state} : wait;
      this.seenWaits.set(wait.wait_id, current);
      return current;
    });
    run = { ...run, needs_you };
    this.runs.set(run.id, replaceStages ? run : { ...run, stages: [...new Map([...(old?.stages ?? []), ...run.stages].map(s => [s.key, s])).values()] });
    this.putSummary(run, run); this.changed(); this.syncWatch(run);
  }
  async readRun(id: string, reconnect = false, child_cursor?: string, child_limit?: number, fresh = false) {
    // A requested child page must not replace the run's stages or first page.
    if (child_cursor !== undefined) return this.once(`run-children:${id}:${child_cursor}:${child_limit ?? ''}`, async () => {
      const { run } = await this.client.workflowRun(id, undefined, child_cursor, child_limit); return run;
    });
    if (reconnect || fresh) this.reads.delete('run:' + id);
    return this.once('run:' + id, async () => {
      const state = this.eventReads.get(id) ?? { last: -Infinity, dirty: false, waiting: false };
      clearTimeout(state.timer); state.timer = undefined; state.last = Date.now(); state.dirty = false; this.eventReads.set(id, state);
      let cursor: string | undefined; const seen = new Set<string>(); let first = true;
      do { const { run } = reconnect || fresh ? await this.client.workflowRun(id, cursor, undefined, child_limit, true) : await this.client.workflowRun(id, cursor, undefined, child_limit); this.putRun(run, first); first = false; cursor = run.next_stage_cursor ?? undefined;
        if (cursor && seen.has(cursor)) throw new Error('The server repeated a stage page.'); if (cursor) seen.add(cursor);
      } while (cursor);
      if (reconnect) { this.stale.delete(id); this.watching.delete(id); const r = this.runs.get(id); if (r) { this.syncWatch(r); await this.refreshHistory?.(r); } this.changed(); }
    });
  }
  private readImmediately(id: string) {
    // A final receipt must not merely join a read started before that event.
    // Revision checks keep the older response from replacing newer evidence.
    return this.readRun(id, false, undefined, undefined, true);
  }
  async discover(refreshCatalog = false) {
    return this.once('runs', async () => {
      await this.refreshProposals();
      await this.loadCatalog(refreshCatalog); let cursor: string | undefined; const seen = new Set<string>();
      do { const page = await this.client.workflowRuns(cursor); for (const r of page.items) {
        const cached = this.runs.get(r.id);
        if (!refreshCatalog && cached && !this.stale.has(r.id) && cached.status === r.status &&
            BigInt(cached.revision) === BigInt(r.revision) && workflowEnded(r,cached)) continue;
        if (!cached || BigInt(cached.revision) <= BigInt(r.revision)) this.putSummary(r, cached);
        if (!workflowTerminal(r.status)) {
          await this.readRun(r.id, this.stale.has(r.id));
        } else if (cached && BigInt(cached.revision) <= BigInt(r.revision)) {
          this.putRun({ ...cached, ...r, needs_you: [] });
        }
      }
        cursor = page.next_cursor ?? undefined; if (cursor && seen.has(cursor)) throw new Error('The server repeated a run page.'); if (cursor) seen.add(cursor);
      } while (cursor); this.runsError = ''; this.discoveredAt = Date.now(); this.changed();
    }).catch(e => { if (this.alive) { this.runsError = 'Workflow runs could not be checked.'; this.changed(); } throw e; });
  }
  view(id: string, embedded = false) {
    this.views.set(id, (this.views.get(id) ?? 0) + 1);
    if (!embedded) this.foregroundViews.set(id, (this.foregroundViews.get(id) ?? 0) + 1);
    const run = this.runs.get(id);
    if (run) this.syncWatch(run);
    return () => {
      for (const views of embedded ? [this.views] : [this.views, this.foregroundViews]) {
        const remaining = (views.get(id) ?? 1) - 1;
        if (remaining) views.set(id, remaining);
        else views.delete(id);
      }
      const current = this.runs.get(id);
      if (current) this.syncWatch(current);
    };
  }
  private syncWatch(run: WorkflowRun) {
    const wanted = this.alive && (!workflowTerminal(run.status) || this.awaitingReports.has(run.id) ||
      run.needs_you.some(w => w.state === 'open') || !!this.views.get(run.id));
    if (wanted && !this.watching.has(run.id) && !this.stale.has(run.id)) {
      this.watching.add(run.id); void this.client.workflowWatch(run.id, run.event_seq, true).catch(() => { if (this.alive) { this.stale.add(run.id); this.watching.delete(run.id); this.changed(); } });
    } else if (!wanted && this.watching.delete(run.id)) void this.client.workflowWatch(run.id, run.event_seq, false).catch(() => {});
  }
  compatibility(data: Record<string, unknown>) {
    if (data.source !== 'workflow' || typeof data.run_id !== 'string' || typeof data.conversation_id !== 'string' || typeof data.request_id !== 'string' || !workflowInteger(data.event_seq)) return false;
    const r = this.runs.get(data.run_id);
    if (!r || !r.stages.some(s => s.key === data.stage_key && s.conversation_id === data.conversation_id && s.request_id === data.request_id)) return false;
    const seq = BigInt(data.event_seq), last = this.chatSeq.get(data.run_id) ?? 0n;
    if (seq <= last) return false; this.chatSeq.set(data.run_id,seq); return true;
  }
  observe(name: string, data: Record<string, unknown>) {
    if (name === 'workflow_connection' && data.state === 'stale' && typeof data.run_id === 'string') { this.stale.add(data.run_id); this.watching.delete(data.run_id); this.changed(); return true; }
    if (name === 'transport_fault') { for (const id of this.watching) this.stale.add(id); this.watching.clear(); this.changed(); return false; }
    if (name !== 'workflow_event') return false;
    void this.refreshProposals();
    const e = data as unknown as WorkflowEvent, old = this.runs.get(e.run_id);
    if (!old || !workflowInteger(e.seq) || !workflowInteger(e.revision) || BigInt(e.seq) <= BigInt(old.event_seq)) return true;
    // A gap means lost observation, not a stopped executor. The owner can reconnect.
    if (BigInt(e.seq) !== BigInt(old.event_seq) + 1n) {
      this.stale.add(e.run_id); this.changed();
      void this.once('events:' + e.run_id, async () => {
        let current = this.runs.get(e.run_id)?.event_seq ?? old.event_seq;
        let more = true;
        while (this.alive && more) {
          const page = await this.client.workflowEvents(e.run_id, current);
          for (const event of page.events) {
            const after = this.runs.get(e.run_id)?.event_seq ?? current;
            if (BigInt(event.seq) > BigInt(after) + 1n) return;
            this.observe('workflow_event', event as unknown as Record<string, unknown>);
          }
          const next = this.runs.get(e.run_id)?.event_seq ?? current;
          if (BigInt(next) <= BigInt(current)) break;
          current = next;
          more = page.has_more;
        }
        if (this.alive && BigInt(current) >= BigInt(e.seq)) { this.stale.delete(e.run_id); this.changed(); }
      }).catch(() => {});
      return true;
    }
    if (BigInt(e.revision) < BigInt(old.revision)) return true;
    const r = { ...old, revision: e.revision, event_seq: e.seq, updated_at: e.at };
    if (e.kind === 'run_state' && typeof e.payload.status === 'string') { r.status = e.payload.status; r.reason = typeof e.payload.reason === 'string' ? e.payload.reason : null; }
    if (e.kind === 'stage_state' && e.payload.stage) { const stage = e.payload.stage as WorkflowStageView; r.stages = [...new Map([...old.stages, stage].map(s => [s.key, s])).values()]; }
    if (e.kind === 'wait' && e.payload.wait) {
      const wait = e.payload.wait as WorkflowWait;
      if (wait.state !== 'open') this.settled.delete(wait.wait_id);
      r.needs_you = [...new Map([...old.needs_you, wait].map(w => [w.wait_id, w])).values()];
      const expiredAt = this.waitDeadline(wait);
      if (wait.state === 'expired' && expiredAt <= Date.now()) this.notice = { message: { expiredAt }, conversationId: wait.conversation_id };
      if (isBuilderWait(wait) && wait.state !== 'open' && wait.conversation_id && typeof window !== 'undefined') {
        window.dispatchEvent(new CustomEvent('bob-builder-changed', { detail: { conversation_id: wait.conversation_id } }));
      }
    }
    if (e.kind === 'report' && e.payload.report) r.report = e.payload.report as WorkflowRun['report'];
    // Controller additions may attach a budget snapshot; do not estimate spend from prose.
    if (e.payload.budget && typeof e.payload.budget === 'object') r.budget = e.payload.budget as WorkflowRun['budget'];
    this.putRun(r);
    // The status event is enough for the lights. Read final accounting for an
    // open run or when the controller publishes its report.
    if (e.kind === 'report' || e.kind === 'run_state' &&
      (r.status === 'interrupted' || workflowTerminal(r.status) && this.foregroundViews.has(r.id))) {
      void this.readImmediately(r.id).then(() => { const current = this.runs.get(r.id); if (current) return this.refreshHistory?.(current); }).catch(() => {});
    }
    // Event-driven leading/trailing readback, at most once per five seconds.
    // The trailing read also covers changes arriving during an in-flight read.
    else if (e.kind === 'child_spawn' || e.kind === 'stage_state' && !this.waitResuming(old, e)) this.queueEventRead(r.id);
    return true;
  }
  private waitResuming(old: WorkflowRun, event: WorkflowEvent) {
    const stage = event.payload.stage as WorkflowStageView | undefined;
    // close_wait first marks the stage running, then sends the wait receipt.
    // That transition itself does not require an agent or accounting readback.
    return stage?.state === 'running' && old.stages.some(prior => prior.key === stage.key && prior.state === 'waiting') &&
      old.needs_you.some(wait => wait.stage_key === stage.key && wait.state === 'open');
  }
}
