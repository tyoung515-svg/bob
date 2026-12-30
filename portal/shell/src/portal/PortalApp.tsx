import { messageProblem, pruneDrafts } from './chat-text';
import { useCustomStyles } from './look/Protected';
import { WaitingNotice } from './look/WaitingNotice';
import { ApprovalCard, CHANGED, description, Decisions } from './ApprovalCard';
import { ConnectionDown, ListState } from './ListState';
import { useDesktop } from './look/desktop';
import { LIBRARY, PageWindowContext, PageWindows, chatApp, useWindows, type Target } from './page-window';
import { PageLines, PageWindow, usePageEvents, type PageWindowProps } from './PageWindow';
import type { Panel, View } from './desktop-props';
import { ReplyFailure, readFailure, type Failure } from './ReplyFailure';
import { Commands } from './look/Shortcuts';
import { entries, familiar, line, Navigation, rememberPair } from './look/entries';
import { TilePage } from './look/TilePage';
import { Rail } from './Rail';
import { ConnectionBanner } from './ConnectionBanner';
import { AgentList, Avatar } from './AgentList';
import { Composer, PENDING_READBACK_NOTICE, MISSING_READBACK_NOTICE } from './Composer';
import { ActivityPanel } from './ActivityPanel';
import { Layout, usePageRoom } from './Layout';
import { ConversationModelPicker, ModelPicker, modelName, choiceName } from './ModelPicker';
import { readableModel } from './model-names';
import { EffortPicker } from './EffortPicker';
import { supportsConversationPreferences, useConversationPreferences } from './conversation-preferences';
import { commandAnswer, commandCatalog, commandGroups, findCommand, SlashCommandNotice, type CommandNotice } from './slash-commands';
import { conversationTime, isWakeNote, messagePreview, useSeenConversations, WakeReplyReason, wakeReasons } from './conversation-wakes';
import { useConversationWaking } from './WakingTimers';
import { CatalogReload, retryModelRead, modelRestarting, type ModelChangedEvent } from './model-reload';
import type { ModelStatus } from './ModelSetup';
import { WorkflowContext, WorkflowConversation, WorkflowDecisionNotice, WorkflowProposalCard, WorkflowRunView, WorkflowWaitCard, useWorkflows } from './WorkflowViews';
import { WorkflowStageAnswer, WorkflowStageInput, workflowStageRows } from './WorkflowStageTranscript';
import { WorkflowStore } from './workflow-store';
import { DecidedToday, QuestionCard } from './DecidedToday';
import { actionableNeed, NeedsYouPage, type NeedItem } from './NeedsYouPage';
import { isBuilderWait, workflowEnded } from './workflow-types';
import { WorkLights, WorkStatusLink, WorkStatusStrip, managedWork, managedWorkId, needWork, useSeenWork, workflowWork, workflowWorkId, type WorkStatusItem } from './WorkStatus';
import { builderReadStore, useBuilderRead } from './builder-read-store';
import { WorkflowDraftReview } from './WorkflowLibrary';
import { Component, Fragment, Suspense, lazy, useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import type { ReactNode } from 'react';
import { listen } from '@tauri-apps/api/event';
import type { NativeInvoke } from '../workbench/workbench-client';
import { LiveChat, returnDrafts, takeDraft, type Outgoing } from './live-chat';
import { WaitingMessage, WorkingStrip, useVisibleReply, newestSuggestion } from './LiveChatControls';
import { createPortalClient, liveFrame } from './portal-client';
import type { PortalClient, SendArgs } from './portal-client';
import { mergeQuestions, parkedApprovalConversations, parkedQuestions } from './parked-waits';
import { PORTAL_EVENT, isRateLimited, RATE_LIMIT_SEND_LINE, isTransportFault, messageProvenance, supportsOperation, portalMessage, recordText, toPortalError, txt } from './portal-protocol';
import type { Approval, Catalog, Conversation, ConversationPage, Hello, LedgerRun, Message, PortalError, ProfilesPayload, Project, Run } from './portal-protocol';
import {
  COMPLETE_UNREAD_LINE,
  composerLocked,
  inFlight,
  inspectUnknownSend,
  liveStream,
  pickFromServer,
  sendPinArgs,
  terminalProvenance,
  turnReducer,
} from './portal-state';
import type { SendMark, TurnEvent } from './portal-state';
import type { ApprovalSessionStore, WorkItem, WorkMode } from './PortalPanels';
import { ApprovalsPanel, GapsPanel } from './PortalPanels';
import { FlagBadge } from './RunFlags';
import type { RunSeed } from './DurableRunsPanel';
import { TeamProposalCard } from './TeamProposalCard';
import { JobDecision } from './JobDecision';
import type { Proposal as JobProposal } from './workspace-v2-protocol';
import { jobsReason } from './workspace-v2-client';
import { WorkActionCard, parseWorkAction } from './WorkActionCard';
import { useAgentConversations, usePanelCollapse } from './panel-collapse';
import { ChangesContext, changesFiles, lookAgain, useChangesStore, type Changes } from './changes';
import { ChangesPane, ReplyChanges } from './ChangesView';
import { ReplySteps, WorkingSteps, liveSteps, rememberSteps, prepareStepCache, savedSteps } from './ReplySteps';
import { chatTime, localSessionTime } from './local-time';
import { useActivityScroll } from './activity-scroll';
import type { WorkspaceReceipt } from './portal-protocol';
import { settledAnswer, stoppedBeforeStart, builderApprovalIds, BuilderApprovalCard, BuilderApprovalCards, builderActionLabel, workflowBuilderHeadline, type AutoAllow } from './BuilderApprovalCard';
import { ConversationApprovals, WorkflowApprovalObservation } from './ConversationApprovals';
import { BuilderFinishStrip } from './SaveToLibrary';
import { ExperienceContext } from './experience';
import { WorkspaceFileProvider, WorkspaceFilePreview } from './WorkspaceFileLinks';
import { hasTurnRow, turnRowId, messageMetadata, singleRenderRows } from './transcript-copies';
import { allTeams, checkedBudget, executionReason, executionRefused, LOOP, mutationDone, mutationKey, pendingMutation, supportsV2 } from './durable-runs';
import type { RunDraft } from './durable-runs';
import { PortalMarkdown, plainPreview } from './PortalMarkdown';
import { ActionCardsContext, actionCardId, type ActionContext, type BobAction } from './ActionCard';
import { localAsk, stepTarget } from './ActivityTrail';
import { managedOrigin, originName, managedKey, readManaged, managedOutcome, managedReport, managedStats, managedFinal, reportAgent, type ManagedRun } from './managed-handoff';
import { displaySessionTitle, firstMessageTitle, rememberDefaultTitle } from './session-names';
import { WorkspacePanel } from './WorkspacePanel';
import { createIdeClient } from './ide-client';
import { createCalendarStore } from './calendar';
import type { CalEntry } from './calendar';
import { useWorkDesk } from './work-desk';
import { WorkNotice } from './WorkControls';
import { SharedCalendar } from './SharedCalendar';
import { TasksCalendar } from './TasksCalendar';
import { createBoardStore } from './board';
import { ProjectsBoard } from './ProjectsBoard';
import { MemoryExplorer } from './MemoryExplorer';
import type { MemoryAsk, MemoryCache } from './MemoryExplorer';
import type { MemItem } from './memory';
import { LibraryView } from './LibraryView';
import type { AppAsk } from './LibraryView';
import { createLibraryStore, newApp, sketchText } from './library';
import type { LibraryApp, Sketch } from './library';
import { RecoveryActions } from './RecoveryActions';
import { FirstRun } from './FirstRun';
import { RuntimeUpgrade } from './RuntimeUpgrade';
import { useRepairStatus, isStuck, isWedged } from './SelfRepair';
import { PcLeftBar, PcModePicker, PcStepRuns, PcWork, PcWorkContext, PcWorkHere, PcYoloBar, YoloQuestion, pcHere as linkHere, pcWord, setPcWord } from './PcLink';
import { PC_RUNS_ON } from './turn-presentation';
import { yoloSkipped } from './yolo-skip';
import { PcCard, PcPhoneActivity, usePcApprovalClock, usePcQueue } from './PcAccess';
import { plainTurnEnd, ReplyStatus, UserAnswer } from './turn-presentation';
import { EmbedderWarning } from './EmbedderWarning';
import { approvalDone, OwnerSessionIndicator, useOwnerAction } from './OwnerControls';
import { SecurityNotice } from './SecurityNotice';
import { ownerEligible, greater, budgetWallSeconds } from './durable-runs';
import { SettingsView, connectionMode } from './SettingsView';
import type { ConnectionPayload } from './SettingsView';
import { useProviderRestartMessage, ReadFaultText, observeRestartLink, ProviderRestartClient } from './provider-restart';

import { looks, useLook } from './look/store';
import { tabs, word, type Patch } from './look/resolve';
import { faceLabel } from './workflow-library';
import { agentOf } from './work-time';
import type { CalendarItem } from './work-protocol';
import { offers } from './look/apply';
import type { IdeContext, IdeHandle } from './IdeEditor';
import { extractOptions, stripOptionBlock } from './quick-replies';
import { agentKey, ago, buildAgents } from './agents';
import type { AgentThread } from './agents';
import { useConversationStates, frameConversation, conversationLimit, CONVERSATION_LIMIT_LINE } from './conversation-state';
import type { ToolActivity } from './conversation-state';
import './look/tokens.css';
import './portal.css';
import { LocalView } from './LocalView';

// Monaco and xterm load only when the Workspace is first opened.
const IdeEditor = lazy(() => import('./IdeEditor'));

/** The editor failing to load must not take the agents column down with it. */
class IdeBoundary extends Component<{ children: ReactNode; fallback?: ReactNode }, { error: string | null }> {
  state = { error: null as string | null };
  static getDerivedStateFromError(error: unknown) {
    return { error: portalMessage(error, 'The editor could not load.') };
  }
  render() {
    if (this.state.error)
      return (
        <div role="alert" className="portal-fault banner">
          <p>The editor and terminal could not load. Chat with the agent still works.</p>
          <p className="hint">{this.state.error}</p>
          {this.props.fallback}
        </div>
      );
    return this.props.children;
  }
}

const CONTEXT_LIMIT = 16000;

/** The message plus the open file (or selection), fenced so the agent can tell them apart. */
function withContext(message: string, context: IdeContext): string {
  const body = context.selection || context.content;
  const label = context.selection ? 'Selected text from' : 'Open file';
  const clipped = body.length > CONTEXT_LIMIT ? `${body.slice(0, CONTEXT_LIMIT)}\n… [clipped at ${CONTEXT_LIMIT} characters]` : body;
  return `${message}\n\n---\n${label}: ${context.path}\n\`\`\`\n${clipped}\n\`\`\``;
}

/** One agent turn as a mini terminal in the Workspace: what it called, what it said. */
type AgentRun = {
  id: string;
  agent: string;
  faceId: string;
  session: string;
  started: number;
  ended: number | null;
  state: 'working' | 'needs_you' | 'done' | 'stopped' | 'error';
  rows: ToolActivity[];
  tail: string;
};

const RUN_LABEL: Record<AgentRun['state'], string> = {
  working: 'working',
  needs_you: 'needs you',
  done: 'done',
  stopped: 'stopped',
  error: 'error',
};

function tileLines(run: AgentRun, liveText: string | null): string[] {
  const lines: string[] = [];
  for (const row of run.rows) {
    if (row.phase === 'start') lines.push(`$ ${row.tool}${row.args ? ` ${row.args}` : ''}`);
    else {
      lines.push(`  ${row.ok === false ? '✗' : '✓'} ${row.tool}${typeof row.elapsed_ms === 'number' ? ` · ${row.elapsed_ms} ms` : ''}`);
      if (row.preview) for (const line of row.preview.split('\n').slice(0, 3)) lines.push(`    ${line}`);
    }
  }
  const text = (liveText ?? run.tail).trim();
  if (text) for (const line of text.split('\n').slice(-8)) lines.push(`› ${line}`);
  if (!lines.length) lines.push(run.state === 'working' ? '… waiting for the first output' : '(no output recorded)');
  return lines;
}

function AgentTiles({ runs, live }: { runs: AgentRun[]; live: Map<string, string> }) {
  if (!runs.length)
    return <p className="subtle ide-pad">When an agent works, a live mini terminal for it appears here: each tool call, its result, and the reply as it streams.</p>;
  return (
    <div className="agent-tiles">
      {runs.map((run) => {
        const seconds = Math.max(0, Math.round(((run.ended ?? Date.now()) - run.started) / 1000));
        return (
          <article key={run.id} className={`agent-tile ${run.state}`}>
            <header>
              <Avatar size={26} agent={{key:run.faceId,name:run.agent}} status={run.state==='working'||run.state==='needs_you'?run.state:'idle'}/>
              <strong>{run.agent}</strong>
              <small>{run.session}</small>
              <em>
                {RUN_LABEL[run.state]} · {seconds}s
              </em>
            </header>
            <div className="tile-log">
              <pre>{tileLines(run, live.get(run.id) ?? null).join('\n')}</pre>
            </div>
          </article>
        );
      })}
    </div>
  );
}


function asStr(value: unknown): string | null {
  return typeof value === 'string' && value.length > 0 ? value : null;
}

function AssistantBody({
  content,
  onChoose,
  actions,
  work,
}: {
  content: string;
  onChoose: (choice: string) => void;
  actions?: ActionContext;
  work?: (action: BobAction, index: number) => ReactNode;
}) {
  const choices = extractOptions(content);
  return <ActionCardsContext.Provider value={actions ?? null}>
    <PortalMarkdown text={stripOptionBlock(content)} role="assistant" footer={parsed => <>
      {!!choices.length && (
        <div className="quick-replies" role="group" aria-label="Choices Bob offered">
          {choices.map((choice) => (
            <button
              key={choice}
              type="button"
              className="quick-reply"
              title={choice}
              onClick={() => onChoose(choice)}
            >
              {choice.length > 96 ? `${choice.slice(0, 93)}…` : choice}
            </button>
          ))}
        </div>
      )}
      {work && parsed.map(({ action, index }) => <Fragment key={index}>{work(action, index)}</Fragment>)}
    </>} />
  </ActionCardsContext.Provider>;
}

function MessageActions({ onTask, provenance }: { onTask: () => void; provenance: string }) {
  const [open, setOpen] = useState(false);
  const menu = useRef<HTMLDivElement>(null);
  const trigger = useRef<HTMLButtonElement>(null);
  const focusAction = useRef(false);
  useEffect(() => {
    if (!open) return;
    if (focusAction.current) {
      menu.current?.querySelector<HTMLButtonElement>('.msg-menu button')?.focus();
      focusAction.current = false;
    }
    const close = (event: PointerEvent) => { if (!menu.current?.contains(event.target as Node)) setOpen(false); };
    window.addEventListener('pointerdown', close);
    return () => window.removeEventListener('pointerdown', close);
  }, [open]);
  return <div className="msg-actions" ref={menu} onKeyDown={event => {
    if (event.key === 'Escape' && open) { event.stopPropagation(); setOpen(false); trigger.current?.focus(); }
  }}>
    <button type="button" aria-label="More message actions" aria-expanded={open} ref={trigger}
      onKeyDown={event => {
        if (event.key !== 'ArrowDown') return;
        event.preventDefault();
        if (open) menu.current?.querySelector<HTMLButtonElement>('.msg-menu button')?.focus();
        else { focusAction.current = true; setOpen(true); }
      }}
      onClick={() => setOpen(!open)}>⋯</button>
    <div className="msg-menu" hidden={!open}>
      {open && <button type="button" className="link" onClick={() => { setOpen(false); onTask(); }}>Make this a task</button>}
      <details className="prov"><summary>source</summary><small className="provenance">{provenance}</small></details>
    </div>
  </div>;
}

function sortAsc(items: Message[]): Message[] {
  return singleRenderRows([...items].sort((a, b) => {
    const byTime = String(a.created_at ?? '').localeCompare(String(b.created_at ?? ''));
    return byTime !== 0 ? byTime : String(a.id).localeCompare(String(b.id));
  }));
}

function mergeMessages(prior: Message[], incoming: Message[]): Message[] {
  const seen = new Set<string>();
  const merged: Message[] = [];
  for (const message of [...incoming, ...prior]) {
    if (seen.has(message.id)) continue;
    seen.add(message.id);
    merged.push(message);
  }
  return sortAsc(merged);
}

const READBACK_RETRY_MS = 1500;
const QUEUED_LINE = 'Queued. Bob is finishing something; this runs next.';
const QUEUE_SCOPE_LINE = 'This message was not sent: the conversation or sign-in changed while it waited.';

const IN_NEEDS_YOU = ' It is in Needs you.';
const WAITING_CARDS = '.builder-pending, .workflow-wait, .ask-card, .inline-pc-approval';
const ANSWER_TOO_LATE = 'Bob was no longer waiting for this answer, so it was not used. You can send it as a message.';

function ConnectedPortalApp({
  invoke,
  profiles,
  onProfiles,
  mode = null,
  connectionKey,
  onConnection,
}: {
  invoke: NativeInvoke;
  profiles: ProfilesPayload | null;
  onProfiles: (payload: ProfilesPayload) => void;
  /** The effective connection mode, when the native connection payload reported one. */
  mode?: 'server' | 'this_pc' | null;
  connectionKey?:string;
  onConnection?: (payload: ConnectionPayload) => void;
}) {
  // Wording must stay true for This PC mode: there is no "server Bob" on a local runtime.
  const bobName = mode === 'this_pc' ? 'Bob on this PC' : 'the server Bob';
  const bobNameRef = useRef(bobName);
  bobNameRef.current = bobName;
  const chatLink = useRef<LiveChat | null>(null);
  const [away, setAway] = useState(false);
  const client = useMemo<PortalClient>(() => createPortalClient(invoke, () => chatLink.current?.unavailable()), [invoke]);
  const workflowRef = useRef<WorkflowStore | null>(null);
  const workspaceClient = client.jobs;
  const ideClient = useMemo(() => createIdeClient(invoke), [invoke]);

  const boardStore = useMemo(() => createBoardStore(invoke), [invoke]);
  const memoryCache = useRef<MemoryCache>({ items: null, status: null, calls: 0, at: 0 });

  // A folder the Library asked the Workspace to open; the counter makes a repeat request count.
  const [folderRequest, setFolderRequest] = useState<{ path: string; n: number } | null>(null);
  const { look, narrow, narrowTabs, patch, safe, overlay, owner } = useLook();
  const customStyles = useCustomStyles();
  const label = (key:string) => word(safe ? {} : patch,narrowTabs?'narrow':'wide',key,looks.device);
  const nickname = (id:string) => (look.agents as Patch)[id || 'assistant']?.name?.trim() as string|undefined;
  const desktop = useDesktop();
  const enter = look.composer.enter[narrow ? 'narrow' : 'wide'];
  const firstOwner = useRef('');
  // Team runs the portal has recorded, shown on the calendar on the days they ran.
  const [ledger, setLedger] = useState<LedgerRun[]>([]);
  const [calendarError, setCalendarError] = useState<PortalError | null>(null);
  const ide = useRef<IdeHandle>(null);
  // Workspace: the open file the agent can see, and whether to send it along.
  const [idePath, setIdePath] = useState<string | null>(null);
  const [attachFile, setAttachFile] = useState(true);
  // Mini terminals: the latest agent turns, newest first; bumping the ping brings them into view.
  const [agentRuns, setAgentRuns] = useState<AgentRun[]>([]);
  const [agentsPing, setAgentsPing] = useState(0);
  const updateRun = useCallback((id: string, change: (run: AgentRun) => AgentRun) => {
    setAgentRuns((runs) => runs.map((run) => (run.id === id ? change(run) : run)));
  }, []);
  // Bumped whenever the link is replaced, so Workspace revalidates its open job
  // instead of keeping a schedule that died with the old link.
  const [linkGeneration, setLinkGeneration] = useState(0);
  // Chat stays mounted (hidden) while the Workspace is shown, so a live turn,
  // draft or pending approval is never dropped by switching tabs.
  function startView() {
    const current = looks.get();
    const wanted=current.mine[current.narrowTabs?'narrow':'wide']?.tabs?.start ?? current.mine.tabs?.start;
    if (typeof wanted==='string' && wanted.startsWith('page:') && entries(current.look).has(wanted)) return wanted as View;
    const id = tabs(current.look, current.mine, current.narrowTabs ? 'narrow' : 'wide', offers).start;
    return ['home','running','tasks','projects','workspace','needs','memory','library','local','settings'].includes(id) ? id as View : 'chat';
  }
  const [view, showView] = useState<View>(startView);
  useEffect(()=>{
    if (view.startsWith('page:') && !entries(look).has(view)) showView('home');
  },[view,look]);
  const navigated = useRef(false);
  function setView(next: View) {
    navigated.current = true;
    showView(next);
  }
  const [workRun, setWorkRun] = useState<{ id: string; from: View; scope: string } | null>(null);
  const [needsCardTarget, setNeedsCardTarget] = useState<string | null>(null);
  const [conversationVisit, setConversationVisit] = useState(0);
  const [workspaceOpened, setWorkspaceOpened] = useState(view === 'workspace');
  const [hello, setHello] = useState<Hello | null>(null);
  const ownerIdentity = useRef('');
  const [commands, setCommands] = useState<ReturnType<typeof commandCatalog>>(null);
  const commandCatalogRead = useRef({ requested: false });
  const commandConnectSequence = useRef(0);
  const [commandNotices, setCommandNotices] = useState(() => new Map<string, CommandNotice[]>());
  /** "/pc yolo" was typed: what happens after the question is answered with yes. */
  const [pcYolo, setPcYolo] = useState<(() => Promise<void>) | null>(null);
  const [pcYoloBusy, setPcYoloBusy] = useState(false);
  const commandNoticeSequence = useRef(0);
  const commandRequest = useRef<symbol | null>(null);
  const [commandPending, setCommandPending] = useState(false);
  const [commandMenu, setCommandMenu] = useState<{ visit: number; text: string; selected: string | null } | null>(null);
  const clearCommands = useCallback(() => {
    commandCatalogRead.current = { requested: false };
    setCommands(null);
  }, []);
  const loadCommands = useCallback(async (next: Hello) => {
    const read = commandCatalogRead.current;
    if (read.requested) return;
    try {
      if (!supportsOperation(next, 'commands.list', 1) || !supportsOperation(next, 'commands.run', 1)) return;
      read.requested = true;
      const rows = commandCatalog(await client.commandsList());
      if (read === commandCatalogRead.current) setCommands(rows);
    } catch {
      // A missing or broken catalog leaves the composer on its ordinary send path.
    }
  }, [client]);
  const canWake = supportsOperation(hello, 'conversations.waking.get', 1);
  const [refusedFollow, setRefusedFollow] = useState<Hello | null>(null);
  const shared = !!hello?.offers?.length && refusedFollow !== hello;
  const sharedSeen = shared && hello?.offers?.includes('conversations.seen');
  const seenConversations = useSeenConversations(canWake && !sharedSeen && hello ? ownerIdentity.current : null);
  const seenRef = useRef(seenConversations);
  seenRef.current = seenConversations;
  const wakePoll = useRef(() => {});
  const viewRef = useRef(view);
  viewRef.current = view;
  const chatPages = useRef<ConversationPage[]>([]);
  const sharedList = useRef(false);
  const listSequence = useRef({ sent: 0, applied: 0 });
  const [managedRuns, setManagedRuns] = useState<ManagedRun[]>([]);
  const managedRef = useRef<ManagedRun[]>([]);
  // Mount-local eligibility: reopening the app never sends a report by itself.
  const autoReports = useRef(new Set<string>());
  const managedDispatchBusy = useRef(false);
  const alive = useRef(true);
  useEffect(() => { alive.current = true; return () => { alive.current = false; }; }, []);
  const saveManaged = useCallback((change: (rows: ManagedRun[]) => ManagedRun[]) => {
    const before = new Map(managedRef.current.map(run => [run.id, run.state]));
    const rows = change(managedRef.current).map(run => before.get(run.id) === run.state ? run : { ...run, stateAt: Date.now() });
    managedRef.current = rows; setManagedRuns(rows);
    try { localStorage.setItem(managedKey(ownerIdentity.current), JSON.stringify(rows)); } catch { /* Session state still works. */ }
  }, []);
  const resetCatalog = useRef(() => {});
  const resetOwnerReads = useCallback(() => {
    resetCatalog.current();
    clearCommands();
    memoryCache.current = { items: null, status: null, calls: 0, at: 0 };
    setLedger([]);
    setCalendarError(null);
    setRunsSeed(seed => seed?.calendar ? null : seed);
    targetLibrary(undefined);
    setRuns([]);
    setLinkGeneration((n) => n + 1);
  }, [clearCommands]);
  const acceptHello = useCallback((next: Hello) => {
    const identity = JSON.stringify([next.identity.sub, next.identity.gateway, next.identity.may_touch, next.identity.may_not_touch]);
    if (ownerIdentity.current && ownerIdentity.current !== identity) resetOwnerReads();
    if (ownerIdentity.current !== identity) {
      if (!next.offers?.length) prepareStepCache(identity);
      if (ownerIdentity.current) {
        chatLink.current?.connect(false);
        state.reset();
        setBuilderReadErrors({});
        setAgentRuns([]);
        conversationRef.current = null;
        setConversation(null);
        setConversations([]);
        ++openSequence.current;
      }
      localSessions.current.clear();
      manualSends.current.clear();
      autoReports.current.clear();
      commandRequest.current = null;
      setCommandPending(false);
      setCommandNotices(new Map());
      managedRef.current = readManaged(identity); setManagedRuns(managedRef.current);
    }
    chatPages.current = [];
    sharedList.current = !!next.offers?.includes('conversations.list');
    ownerIdentity.current = identity;
    setAway(false);
    setHello(next);
    const owner = JSON.stringify([next.identity.gateway,next.identity.sub]);
    const api = supportsOperation(next, 'look.get', 1) && supportsOperation(next, 'look.update', 1)
      ? client : {};
    void looks.connect(owner,api).then(() => {
      if (ownerIdentity.current !== identity || firstOwner.current === owner) return;
      firstOwner.current = owner;
      if (navigated.current) return;
      const initial = startView();
      if (initial === 'workspace') setWorkspaceOpened(true);
      showView(initial);
    });
  }, [resetOwnerReads,client]);
  const [rawCatalog, setCatalog] = useState<Catalog | null>(null);
  const catalog = useMemo(() => rawCatalog ? { ...rawCatalog, capabilities: { ...rawCatalog.capabilities, operations: hello?.operations } } : null, [rawCatalog, hello]);
  const ownerAction = useOwnerAction(client, catalog);
  const [modelSetupRequest, setModelSetupRequest] = useState(0);
  const [embedderRequest,setEmbedderRequest] = useState(0);
  /** Settings opens on This PC. Zero again as soon as the owner leaves it, so that Settings opens as before. */
  const [pcRequest,setPcRequest] = useState(0);
  const openPcSettings = () => { setPcRequest(n=>n+1); setView('settings'); };
  useEffect(() => { if (view !== 'settings') setPcRequest(0); }, [view]);
  function connectModel() { setEmbedderRequest(0); setModelSetupRequest((n) => n + 1); setView('settings'); }
  const [catalogError, setCatalogError] = useState<PortalError | null>(null);
  const catalogLoader = useMemo(() => new CatalogReload(async () => {
    const next = await client.catalog();
    // hello carries the operation capabilities; its broker suppresses a failed
    // capabilities read, so read it again once the model service is responding.
    return { catalog: next, hello: modelRestarting(invoke) ? await client.hello() : null };
  }, next => {
    if (next.hello) {
      acceptHello(next.hello);
      if (previousLink.current === 'dead') {
        clearCommands();
        void loadCommands(next.hello);
      }
      setLink('ready');
    }
    setCatalog(next.catalog);
  }, reason => setCatalogError(reason === null ? null : toPortalError(reason))), [client, invoke, acceptHello, clearCommands, loadCommands]);
  const reloadCatalog = catalogLoader.reload;
  resetCatalog.current = () => { catalogLoader.invalidate(); setCatalog(null); setCatalogError(null); };
  useEffect(() => {
    const changed = (event: ModelChangedEvent) => {
      if (event.catalogRefreshed) return;
      const read = reloadCatalog(); event.waitUntil?.(read); void read.catch(() => {});
    };
    window.addEventListener('bob-model-changed', changed);
    return () => { catalogLoader.invalidate(); window.removeEventListener('bob-model-changed', changed); };
  }, [catalogLoader, reloadCatalog]);
  const [link, setLink] = useState<'connecting' | 'ready' | 'dead'>('connecting');
  const previousLink = useRef(link);
  useEffect(() => {
    if (link === 'ready' && previousLink.current === 'dead') void reloadCatalog().catch(() => {});
    if (link !== 'connecting') previousLink.current = link;
  }, [link, reloadCatalog]);
  // Successful (re)connects in this window: the update card retires its finished note on the next one.
  const [connectedCount, setConnectedCount] = useState(0);
  const [conversations, setConversations] = useState<Conversation[]>([]);
  const conversationRows = useRef(conversations);
  conversationRows.current = conversations;
  const localSessions = useRef(new Set<string>());
  const [conversation, setConversation] = useState<Conversation | null>(null);
  const state = useConversationStates(ownerIdentity);
  function bind(id: string) {
    const scoped = state.scope(id);
    return { ...scoped, setQuestion: (next: typeof scoped.question) => {
      scoped.setQuestion(next);
      if (next) scoped.setQuestions(prior => prior.some(q => q.question_id === next.question_id) ? prior.map(q => q.question_id === next.question_id ? next : q) : [...prior, next]);
      else { scoped.setQuestions([]); scoped.setQuestionDrafts({}); }
    }, apply: (event: TurnEvent) => applyTo(id, event) };
  }
  const {
    messages, hasMore, pins, face, pin, sentPin, research,
    input, sending, stopping, stopCleared, approvalBusy, fault, error,
    confirmation, setConfirmation, answerWarning, setAnswerWarning, endedRequests, notice, workspaceReceipt, activity, restartRequests, stoppedQuestion, stoppedQuestions, checkedPrompt, setFace, setPin,
    setResearch, setInput, setFault, setError, setNotice, setWorkspaceReceipt,
    turn, question, sendMark, queuedTurns, wakeTurn, wakingVersion, reply, waiting, outgoing, suggested
  } = bind(conversation?.id ?? '');
  useEffect(()=>{
    if (!confirmation) return;
    const timer = window.setTimeout(()=>setConfirmation(prior=>prior===confirmation?'':prior),8000);
    return ()=>window.clearTimeout(timer);
  },[confirmation,conversation?.id]);
  const linkDown = link === 'dead' || (shared ? away : !!error && isTransportFault(error));
  const desk = useWorkDesk(hello,link==='ready' && !linkDown,client,invoke,connectionKey??'',link==='dead' && !!fault && isTransportFault(fault));
  const [libraryTarget,targetLibrary]=useState<string>();
  const libraryStore=useMemo(()=>{
    const local=createLibraryStore(invoke);
    return desk?.has('library.list')?desk.libraryAdapter(local):local;
  },[desk,invoke]);
  const calendarStore=useMemo(()=>{
    const local=createCalendarStore(invoke);
    return desk?.has('calendar.list')?{...local,scope:desk.key,load:async()=>[],addOnce:(entry:CalEntry)=>desk.addOnce(entry)}:local;
  },[desk,invoke]);
  const [windowNotices, setWindowNotices] = useState<string[]>([]);
  const [windowError, setWindowError] = useState<PortalError | null>(null);
  const windowNotice = (text: string) => setWindowNotices(rows => rows.includes(text) ? rows : [...rows, text]);
  const openSequence = useRef(0);
  const earlyFrames = useRef(new Map<string, string[]>());
  // A model pin is only valid with its backend (the broker refuses
  // model-without-backend with `invalid_pin`), so the picker holds the pair.
  const [routingOpen, setRoutingOpen] = useState(false);
  const [modelStatus, setModelStatus] = useState<ModelStatus | null>(null);
  const [projects, setProjects] = useState<{ scope: string; rows: Project[] } | null>(null);
  const projectRows = projects?.scope === ownerIdentity.current ? projects.rows : [];
  const [restoring,setRestoring] = useState(false);
  const [archivedProject,setArchivedProject] = useState('');
  const projectDefault = projectRows.find(project => project.id === conversation?.project_id);
  useEffect(() => {
    let active = true;
    let statusSequence = 0;
    const read = () => {
      if (mode !== 'this_pc') { setModelStatus(null); return; }
      const sequence = ++statusSequence;
      void retryModelRead(invoke, () => invoke<ModelStatus>('runtime_model_status')).then(value => { if (active && sequence === statusSequence) setModelStatus(value); }, () => { /* Keep the last good status; Settings offers a refresh. */ });
    };
    read(); window.addEventListener('bob-model-changed', read);
    return () => { active = false; window.removeEventListener('bob-model-changed', read); };
  }, [invoke, mode]);
  /** Request id the server reported as not generating; Stop stops claiming it (R7-3). */
  const restarting = useProviderRestartMessage(client, error ?? fault);
  const [busyLabel, setBusyLabel] = useState('');
  const [panel, setPanel] = useState<Panel>(null);
  // R12: "Make this a task" hands the text to the Runs panel instead of trying
  // to dispatch from the transcript (nothing is spent until Start is pressed).
  const [runsSeed, setRunsSeed] = useState<RunSeed | null>(null);
  // S1 (2026-10-27): what the turn is doing while it does it — the tool trail the
  // core now publishes. Kept per conversation until its next send.
  // S2 (2026-10-27): a question the running turn is parked on. The turn cannot
  // continue until this is answered, so it is rendered above the composer.
  const [runs, setRuns] = useState<Run[]>([]);
  const [search, setSearch] = useState('');
  // The agent whose thread is open; '' is the server's default face.
  const [agentSel, setAgentSel] = useState<string | null>(null);
  // Pending approvals by conversation id, so a thread that needs the owner can rise.
  const [approvalCounts, setApprovalCounts] = useState<Record<string, number>>({});
  const [approvalItems, setApprovalItems] = useState<Approval[]>([]);
  const [approvalReadError, setApprovalReadError] = useState('');
  const [approvalCheckedAt, setApprovalCheckedAt] = useState<number | null>(null);
  const [needsCheckedAt, setNeedsCheckedAt] = useState<number | null>(null);
  const [needsChecking, setNeedsChecking] = useState(false);
  const [needsReadError, setNeedsReadError] = useState('');
  const [questionsReadError, setQuestionsReadError] = useState('');
  const [builderReadErrors,setBuilderReadErrors] = useState<Record<string,string>>({});
  const needsCheckLock = useRef(false);
  const [needTarget,setNeedTarget] = useState<{id:string;card?:string;message?:string} | null>(null);
  const [needsNow, setNeedsNow] = useState(Date.now);
  const firstSeen = useRef(new Map<string,number>());
  const observedAt = (key: string) => { if (!firstSeen.current.has(key)) firstSeen.current.set(key,Date.now()); return firstSeen.current.get(key)!; };
  const [titleDraft, setTitleDraft] = useState('');
  const [renaming, setRenaming] = useState(false);

  const scroller = useRef<HTMLDivElement>(null);
  const following = useRef(true);
  const [showNewest,setShowNewest] = useState(false);
  const loadingOlder = useRef(false);
  const readingPlace = useRef<{chat:string; distance:number} | null>(null);
  const pinned = useRef<{element:HTMLDivElement; top:number} | null>(null);
  // Lines that come and go make the browser move the position as well. Only a
  // hand on the scroll bar, a finger, a key or a dragged selection is the owner.
  const hand = useRef({held:false, at:-1e9});
  useEffect(() => {
    const now = () => { hand.current.at = performance.now(); };
    const inside = (event:Event) => !!scroller.current?.contains(event.target as Node);
    const listeners:[string,(event:never)=>void][] = [
      ['pointerdown',(event:PointerEvent) => { hand.current.held = event.target === scroller.current; }],
      ['pointermove',(event:PointerEvent) => { if (event.buttons && inside(event) && !window.getSelection()?.isCollapsed) now(); }],
      ['pointerup',() => { if (hand.current.held) now(); hand.current.held = false; }],
      ['pointercancel',() => { if (hand.current.held) now(); hand.current.held = false; }],
      ['touchmove',(event:TouchEvent) => { if (inside(event)) now(); }],
      ['keydown',(event:KeyboardEvent) => {
        if (['PageUp','Home','ArrowUp',' ','Tab'].includes(event.key) && !(event.target as Element).closest?.('input,textarea,select,[contenteditable]')) now();
      }],
    ];
    for (const [name,fn] of listeners) window.addEventListener(name,fn as EventListener,{capture:true,passive:true});
    return () => { for (const [name,fn] of listeners) window.removeEventListener(name,fn as EventListener,true); };
  }, []);
  // A card that waits shows its own buttons at the end of what is in view. A row below it would only push it up.
  const awayFromEnd = (element:HTMLDivElement) => {
    const view = element.getBoundingClientRect();
    return !following.current && ![...element.querySelectorAll(WAITING_CARDS)].some(card => {
      const box = card.getBoundingClientRect();
      return box.height > 0 && box.bottom > view.top + 8 && box.top < view.bottom - 8;
    });
  };
  function followEnd(element:HTMLDivElement, forceEnd = false) {
    if (!following.current || !element.scrollHeight) return;
    const bottom = element.scrollHeight - element.clientHeight;
    const previous = pinned.current;
    // Layout can grow before the scroll event for the previous paint arrives.
    // Check the actual position before writing too: input can beat that event.
    // If the old position is now beyond the end, the browser had to
    // clamp it (sometimes before the composer finished resizing).
    if ((hand.current.held || performance.now() - hand.current.at < 500) && previous?.element===element && previous.top<=bottom &&
        element.scrollTop < bottom && element.scrollTop!==previous.top) {
      following.current = false;
      pinned.current = null;
      setShowNewest(awayFromEnd(element));
      return;
    }
    // A tall request opens at its title. Scrolling toward its buttons must
    // release the pin just like scrolling up to read an earlier message.
    const last = element.firstElementChild?.lastElementChild;
    const card = last?.matches(WAITING_CARDS) ? last : last?.querySelector(WAITING_CARDS);
    const bounds = card?.getBoundingClientRect();
    const title = bounds?.height && element.clientHeight ? element.scrollTop + bounds.top - element.getBoundingClientRect().top : bottom;
    // One that only just does not fit shows its buttons instead of its first line.
    if (!forceEnd && previous?.top !== bottom && title < bottom - 40) {
      element.scrollTop = title;
      following.current = false;
      setShowNewest(awayFromEnd(element));
    } else if (!previous || element.scrollTop!==bottom) element.scrollTop = element.scrollHeight;
    pinned.current = {element,top:element.scrollTop};
  }
  function newest() {
    following.current = true;
    pinned.current = null;
    readingPlace.current = null;
    setShowNewest(false);
    if (scroller.current) followEnd(scroller.current, true);
  }
  useLayoutEffect(()=>{
    if (renaming) {
      const title = document.getElementById('rename-title') as HTMLInputElement | null;
      title?.focus();
      title?.select();
    }
  },[renaming]);
  const sentAt = useRef({chat:'',at:0});
  const composing = useRef(false);
  const conversationRef = useRef<Conversation | null>(null);
  // Each turn's own mark, keyed by request id (R3-1): a reconcile that lands
  // after a newer send must still anchor on the turn it belongs to, not on the
  // newer send's prompt.
  const marksByRequest = useRef<Map<string, SendMark>>(new Map());
  // R9-3: approval verdicts belong to this window's run, not to the panel mount.
  const approvalSession = useRef<ApprovalSessionStore>({ decided: {}, refusals: {} });
  // Request ids whose answer was staged from the completion frame's chunks and
  // has not been confirmed by a history row yet (R4-1).
  const stagedReadback = useRef<Set<string>>(new Set());
  const reconcileRef = useRef<
    | ((
        conversationId: string,
        requestId: string,
        messageId: string | null,
        content: string,
        mark: SendMark | null,
        allowRetry?: boolean,
      ) => Promise<void>)
    | null
  >(null);

  function registerRequest(id: string, requestId: string) {
    state.requests.set(requestId, id);
    const frames = earlyFrames.current.get(requestId) ?? [];
    earlyFrames.current.delete(requestId);
    queueMicrotask(() => frames.forEach(line => handlerRef.current(line)));
  }

  function replayQueuedFrames(id: string) {
    queueMicrotask(() => {
      const scoped = state.scope(id);
    const next = scoped.queuedTurns.find(row => row.phase !== 'complete');
      if (scoped.turn.stream || scoped.turn.pending || !next?.frames.length) return;
      scoped.setQueuedTurns(rows => rows.map(row => row === next ? { ...row, frames: [] } : row));
      next.frames.forEach(line => handlerRef.current(line));
    });
  }

  // The reducer is the only writer of the turn slice. Keeping a mirror ref lets
  // the Tauri event callback read the same state synchronously, so a chunk can
  // never be matched against a render that has not committed yet.
  // Set once refreshParked exists below; a turn's end re-reads parked waits through it.
  const refreshParkedRef = useRef<() => Promise<void>>(async () => {});
  const applyTo = useCallback((id: string, event: TurnEvent) => {
    if (event.type === 'accepted' && (!state.scope(id).turn.pending || state.scope(id).turn.stream)) return;
    const { turnRef, questionRef, setQuestion } = bind(id);
    const stream = turnRef.current.stream;
    const managed = stream && managedRef.current.find(r => r.request === stream.request_id && r.session.id === stream.conversation_id);
    if (managed && (event.type === 'chunk' && event.request_id === stream.request_id || event.type === 'terminal' && event.request_id === stream.request_id || event.type === 'transport_fault')) {
      if (event.type === 'chunk') {
        const content = event.content;
        saveManaged(rows => rows.map(r => r.id === managed.id ? { ...r, content: r.content + content } : r));
      }
      else {
        if (event.type !== 'transport_fault' && event.type !== 'terminal') return;
        const ownerStopped = event.type === 'terminal' && event.kind === 'stopped' &&
          (event.by_user || ['stop_requested', 'user_stopped', 'owner_stopped', 'run_stopped'].includes(event.code ?? ''));
        const state = event.type === 'transport_fault' ? 'interrupted' :
          ownerStopped ? 'stopped' : managedOutcome(event.kind, event.code, !!questionRef.current);
        const interrupted = event.type === 'transport_fault';
        if (!interrupted) autoReports.current.add(managed.id);
        const stoppedByFault = state === 'stopped' && !ownerStopped;
        saveManaged(rows => rows.map(r => r.id === managed.id ? { ...r, content: stream.content, state, stoppedByFault } : r));
      }
    }
    if (event.type === 'terminal' || event.type === 'transport_fault') {
      if (event.type === 'terminal' && questionRef.current && turnRef.current.stream && event.kind !== 'complete') {
        if (event.kind === 'stopped') {
          const asked = questionRef.current.question, rid = event.request_id;
          state.scope(id).setStoppedQuestion(asked);
          state.scope(id).setStoppedQuestions(old=>({...old,[rid]:asked}));
        }
        event = { ...event, unanswered_question: true };
      }
      setQuestion(null);
    }
    state.scope(id).setTurn(turnReducer(turnRef.current, event));
    if (event.type === 'accepted') registerRequest(id, event.request_id);
    if (event.type === 'terminal' || event.type === 'transport_fault') {
      state.scope(id).setBuilderWaiting(false);
      if (event.type==='terminal' && event.kind==='stopped') {
        state.scope(id).setNotice('');
        window.dispatchEvent(new window.CustomEvent('bob-builder-changed',{detail:{conversation_id:id}}));
      }
      void refreshParkedRef.current().catch(() => {});
      state.scope(id).setFinishedUnseen(conversationRef.current?.id !== id);
      if (event.type === 'terminal') state.scope(id).setWakingVersion(prior => prior + 1);
    }
  }, []);
  const endLiveTurns = useCallback((code: string, detail: string) => {
    autoReports.current.clear();
    for (const [id, record] of state.records) {
      if (record.reply) continue; // Following resumes this turn on reconnect.
      if (record.wakeTurn) state.scope(id).setWakeTurn(null);
      if (record.queuedTurns.length) {
        for (const row of record.queuedTurns) marksByRequest.current.delete(row.requestId);
        state.scope(id).setQueuedTurns([]);
      }
      if (!record.turn.stream && !record.turn.pending) continue;
      if ([...(workflowRef.current?.runs.values() ?? [])].some(r => r.stages.some(s => s.conversation_id === id && !!s.request_id && s.request_id === record.turn.stream?.request_id))) continue;
      const scoped = bind(id), request = record.turn.stream?.request_id;
      scoped.setError(null);
      if (record.turn.pending && !record.turn.stream) scoped.setFault({ code, detail, hint: 'Inspect history before sending again.', sent: true, text: record.turn.pending.text, conversation_id: id });
      scoped.apply({ type: 'transport_fault', code, detail, conversation_id: id });
      saveManaged(rows => rows.map(r => r.session.id === id && ['working', 'needs you'].includes(r.state) ? { ...r, state: 'interrupted' } : r));
      if (request) updateRun(request, run => ({ ...run, state: 'error', ended: Date.now(), tail: record.turn.terminal?.partial ?? run.tail }));
    }
  }, []);
  useEffect(() => {
    conversationRef.current = conversation;
  }, [conversation]);

  const refreshList = useCallback(async (quiet = false) => {
    // `page.excluded` is not rendered: the broker's rows carry no owner field, so
    // a count of rows "excluded by ownership" cannot be substantiated here.
    const identity = ownerIdentity.current;
    const sequence = ++listSequence.current.sent;
    try {
      const pages: ConversationPage[] = [];
      let offset = 0;
      do {
        const prior = chatPages.current[pages.length];
        const known = prior?.offset === offset && prior.stamp;
        const response = sharedList.current && known ?
          await client.conversationList({offset,limit:50,known}) : await client.conversations(50,offset);
        const next = 'unchanged' in response ? prior : response;
        if (!next || identity !== ownerIdentity.current) return [];
        pages.push(next);
        offset += next.items.length;
        if (!sharedList.current || !next.items.length || !next.total || offset >= next.total) break;
      } while (true);
      const items = [...new Map(pages.flatMap(page => page.items.map(row => [row.id,row] as const))).values()];
      if (identity !== ownerIdentity.current) return [];
      if (sequence >= listSequence.current.applied) {
        listSequence.current.applied = sequence;
        chatPages.current = pages;
        for (const item of items) localSessions.current.delete(item.id);
        if (pages[0]?.total === items.length)
          pruneDrafts(identity,new Set([...localSessions.current,...items.map(row=>row.id)]));
        for (const row of items) {
          const scoped = state.records.get(row.id);
          const request = scoped?.turn.stream?.request_id;
          const prompt = scoped?.turn.pending?.text ?? (request ? marksByRequest.current.get(request)?.text : undefined);
          if (prompt && !scoped?.wakeTurn && messagePreview(row.last_message_preview) === [...prompt].slice(0, 120).join('').trim()) {
            seenRef.current.mark(row.id, row.updated_at);
          }
        }
        // Keep just-created sessions while the list projection catches up.
        setConversations(prior => [...items, ...prior.filter(row => !items.some(c => c.id === row.id) && localSessions.current.has(row.id))]);
        if (!quiet) setNeedsReadError('');
      }
      return items;
    } catch (e) {
      if (!quiet && identity === ownerIdentity.current) setNeedsReadError('Conversation titles could not be checked.');
      throw e;
    }
  }, [client]);

  const rememberHistory = useCallback((id: string, updatedAt?: string) => {
    const scoped = state.scope(id);
    scoped.setHistoryUpdatedAt(time => Math.max(time, conversationTime(updatedAt)));
    if (conversationRef.current?.id === id && viewRef.current === 'chat' && !document.hidden) {
      seenRef.current.mark(id, updatedAt);
    }
  }, []);

  const settleWakeFromHistory = useCallback((id: string, items: Message[]) => {
    const scoped = state.scope(id);
    const current = scoped.wakeTurn;
    if (current && items.some(row => row.role === 'assistant' &&
      (row.id === current.messageId || messageMetadata(row).request_id === current.requestId))) {
      scoped.setEndedWake(current.requestId);
      scoped.setWakeTurn(null);
    }
  }, []);

  const hasServerWork = conversations.some(row => row.running) || !!conversation?.running;
  function clearTransportNote(id:string) {
    const scoped = state.scope(id);
    if (scoped.turn.terminal?.kind === 'transport') scoped.setTurn(turn => ({...turn,terminal:null}));
  }
  const readWakeHistory = useCallback(async (id: string, version?: string) => {
    const identity = ownerIdentity.current;
    try {
      const opened = await client.conversationOpen(id, 100);
      if (!alive.current || identity !== ownerIdentity.current) return;
      if (typeof opened.conversation.running === 'boolean') {
        setConversation(prior => prior?.id === id ? {...prior,running:opened.conversation.running} : prior);
        setConversations(rows => rows.map(row => row.id === id ? {...row,running:opened.conversation.running} : row));
      }
      const scoped = state.scope(id);
      const current = scoped.wakeTurn;
      if (scoped.fault?.sent && inspectUnknownSend(sortAsc(opened.messages),scoped.sendMark.current,scoped.fault.text ?? '',id).state === 'answered') {
        scoped.setFault(null);
        clearTransportNote(id);
        scoped.setConfirmation('Your message arrived and Bob replied.');
      }
      const priorIds = new Set(scoped.messages.map(row => row.id));
      scoped.setMessages(prior => mergeMessages(prior, opened.messages));
      if (opened.messages.some(row => row.role === 'assistant' && messageMetadata(row).turn_origin === 'wake' &&
        row.id !== current?.messageId && !priorIds.has(row.id))) scoped.setWakingVersion(prior => prior + 1);
      settleWakeFromHistory(id, opened.messages);
      const updatedAt = opened.conversation.updated_at ?? version;
      // Keep retrying a completion if its saved row was absent from this read.
      if (!scoped.wakeTurn?.messageId) rememberHistory(id, updatedAt);
    } catch (error) {
      // Gone on the server (for example replaced by a migration): let the open conversation go
      // instead of asking for it every five seconds. Anything else: the poll tries again.
      if (toPortalError(error).code === 'conversation_not_found' && conversationRef.current?.id === id) {
        conversationRef.current = null;
        setConversation(null);
        setNotice('This conversation is no longer on the server. Pick another one or start a new chat.');
      }
    }
  }, [client, rememberHistory, settleWakeFromHistory]);

  useEffect(() => {
    if (shared || (!canWake && !hasServerWork && !fault?.sent) || link !== 'ready') return;
    let reading = false;
    let active = true;
    const poll = async () => {
      if (!active || reading || document.hidden) return;
      reading = true;
      try {
        const rows = await refreshList(true);
        if (!active || document.hidden) return;
        const id = conversationRef.current?.id;
        if (!id || (viewRef.current !== 'chat' && !hasServerWork)) return;
        const row = rows.find(item => item.id === id);
        const scoped = state.scope(id);
        if (scoped.fault?.sent || scoped.wakeTurn?.messageId || !row || (conversationRef.current?.running && !row.running) || conversationTime(row.updated_at) > scoped.historyUpdatedAt) {
          await readWakeHistory(id, row?.updated_at);
        } else if (row && conversationTime(row.updated_at) === scoped.historyUpdatedAt) {
          seenRef.current.mark(id, row.updated_at);
        }
      } catch { /* A failed background read leaves the conversation usable. */ }
      finally { reading = false; }
    };
    wakePoll.current = () => { void poll(); };
    const onVisible = wakePoll.current;
    const timer = window.setInterval(onVisible, 5000);
    document.addEventListener('visibilitychange', onVisible);
    window.addEventListener('focus', onVisible);
    return () => {
      active = false;
      wakePoll.current = () => {};
      window.clearInterval(timer);
      document.removeEventListener('visibilitychange', onVisible);
      window.removeEventListener('focus', onVisible);
    };
  }, [shared, canWake, hasServerWork, fault?.sent, link, linkGeneration, refreshList, readWakeHistory]);

  // A read only: the badge is a pointer to the Needs-you inbox, never a decision.
  const refreshApprovals = useCallback(async () => {
    const known = [...state.records].map(([id, r]) => [id, Object.keys(r.approvalFrames)] as const);
    try {
      const page = await client.approvals('pending', 50);
      const counts: Record<string, number> = {};
      for (const row of page.items) counts[row.conversation_id ?? ''] = (counts[row.conversation_id ?? ''] ?? 0) + 1;
      setApprovalCounts(counts); setApprovalItems(page.items); setApprovalReadError(''); setApprovalCheckedAt(Date.now());
      // A request answered on another device is no longer in this list, so its live copy goes too.
      if (page.items.length < 50) for (const [id, keys] of known) {
        const record = state.scope(id);
        const gone = record.builderWaiting ? [] : keys.filter(key => !record.builderApprovals.includes(key) && !page.items.some(row => row.id === key));
        if (gone.length) record.setApprovalFrames(prior => Object.fromEntries(Object.entries(prior).filter(([key]) => !gone.includes(key))));
      }
    } catch {
      setApprovalReadError('Approvals could not be checked.');
    }
  }, [client]);

  // O1: questions and Builder approvals that outlived the live wait are parked on the
  // server. Fold them into the same per-conversation state the live frames use, so the
  // existing answer and approval cards (and Needs you) show them after the turn ended.
  const parkedQuestionIds = useRef(new Set<string>());
  const refreshParked = useCallback(async () => {
    if (!supportsOperation(hello, 'parked.list', 1)) return;
    const list = await client.parkedList();
    const byConversation = parkedQuestions(list);
    const previous = parkedQuestionIds.current;
    const touched = new Set([...byConversation.keys(),
      ...[...state.records].filter(([, r]) => r.questions.some(q => previous.has(q.question_id))).map(([id]) => id)]);
    for (const id of touched) {
      const scoped = state.scope(id);
      const next = mergeQuestions(scoped.questions, byConversation.get(id) ?? [], previous);
      if (JSON.stringify(next) === JSON.stringify(scoped.questions)) continue;
      scoped.setQuestions(next);
      if (!scoped.question || !next.some(q => q.question_id === scoped.question?.question_id)) scoped.setQuestion(next[0] ?? null);
    }
    parkedQuestionIds.current = new Set([...byConversation.values()].flat().map(q => q.question_id));
    for (const id of parkedApprovalConversations(list)) {
      if (!state.scope(id).builderWaiting) state.scope(id).setBuilderWaiting(true);
    }
  }, [client, hello]);
  refreshParkedRef.current = refreshParked;
  useEffect(() => {
    if (link !== 'ready' || !supportsOperation(hello, 'parked.list', 1)) return;
    // Read on connect, at each turn's end and on Check again; no extra polling.
    void refreshParked().catch(() => {});
  }, [link, hello, refreshParked]);

  const openConversation = useCallback(
    async (id: string) => {
      const { setError, setPins, setMessages, setHasMore, setNotice, setFace, setPin, setSentPin, setFault } = bind(id);
      const sequence = ++openSequence.current;
      const target = conversationRows.current.find(row => row.id === id);
      const switching = target && conversationRef.current?.id !== id;
      if (switching) {
        setConversationVisit(prior => prior + 1);
        newest();
        conversationRef.current = target;
        setConversation(target);
        setAgentSel(agentKey(target.face_id));
        setRenaming(false);
      }
      const historyVersion = state.scope(id).historyVersion;
      try {
        const opened = await client.conversationOpen(id, 50);
        if (sequence !== openSequence.current) return;
        if (!switching) newest();
        conversationRef.current = opened.conversation;
        setConversation(opened.conversation);
        if (typeof opened.conversation.running === 'boolean') {
          setConversations(rows => rows.map(row => row.id === id ? {...row,running:opened.conversation.running} : row));
        }
        setAgentSel(agentKey(opened.conversation.face_id));
        state.scope(id).setFinishedUnseen(false);
        setMessages(prior => state.scope(id).historyVersion === historyVersion ? sortAsc(opened.messages) : mergeMessages(prior, opened.messages));
        settleWakeFromHistory(id, opened.messages);
        rememberHistory(id, opened.conversation.updated_at);
        seenRef.current.mark(id, opened.conversation.updated_at);
        if (!switching) setConversationVisit(prior => prior + 1);
        setHasMore(!!opened.has_more);
        setTitleDraft(opened.conversation.title);
        setRenaming(false);
        try {
          const serverPins = await client.pins(id);
          const hadPins = !!state.scope(id).pins;
          setPins(serverPins);
          setNotice(previous => previous.startsWith('Pins could not be read:') ? '' : previous);
          if (!hadPins) { setFace(serverPins.face_id ?? ''); setPin(pickFromServer(serverPins.model, serverPins.backend)); setSentPin(null); }
        } catch (pinError) {
          setNotice(`Pins could not be read: ${portalMessage(pinError)}. The server pin still applies to the next turn.`);
        }
      } catch (e) {
        if (sequence !== openSequence.current) return;
        const typed = toPortalError(e);
        setError(typed);
        if (isTransportFault(typed)) {
          setLink('dead'); endLiveTurns(typed.code, typed.detail);
          setFault({ ...typed, sent: false });
        }
      }
    },
    [client, rememberHistory, settleWakeFromHistory],
  );

  const connect = useCallback(async () => {
    const attempt = ++commandConnectSequence.current;
    setWindowError(null);
    setLink('connecting');
    if (previousLink.current === 'dead') clearCommands();
    setBusyLabel('Connecting…');
    try {
      // Establish the owner before publishing a catalog for this connection.
      const next = await client.hello();
      acceptHello(next);
      let catalogueNote = '';
      try { await reloadCatalog(); }
      catch (reason) {
        if (isTransportFault(toPortalError(reason))) throw reason;
        catalogueNote = 'Bob answered, but the model catalogue could not be refreshed. Open the model menu to try again.';
        windowNotice(catalogueNote);
      }
      setLink('ready');
      setConnectedCount((n) => n + 1);
      if (attempt === commandConnectSequence.current) void loadCommands(next);
      // Refresh must never clear an unknown send outcome: only a successful
      // history re-read may (CONTRACT §5.5, no duplicate send).
      setFault((prior) => (prior && prior.sent ? prior : null));
      await refreshList();
      void refreshApprovals();
    } catch (e) {
      const typed = toPortalError(e);
      setWindowError(typed);
      setLink(isTransportFault(typed) ? 'dead' : 'ready');
      if (isTransportFault(typed)) endLiveTurns(typed.code, typed.detail);
      if (isTransportFault(typed)) setFault((prior) => (prior && prior.sent ? prior : { ...typed, sent: false }));
    } finally {
      setBusyLabel('');
    }
  }, [client, refreshList, refreshApprovals, acceptHello, reloadCatalog, clearCommands, loadCommands]);

  useEffect(() => {
    void connect();
  }, [connect]);

  const reconcile = useCallback(
    async (
      conversationId: string,
      requestId: string,
      messageId: string | null,
      content: string,
      mark: SendMark | null,
      allowRetry = true,
      queued = false,
    ) => {
      const identity = ownerIdentity.current;
      const { setNotice, setMessages, setHasMore, setError, setFault, apply, turnRef, readbackRetry } = bind(conversationId);
      try {
        const opened = await client.conversationOpen(conversationId, 100);
        if (!alive.current || identity !== ownerIdentity.current) return;
        const items = sortAsc(opened.messages);
        const latest = items.filter(row => !isWakeNote(row)).slice(-1)[0];
        const storedRowId = turnRowId(items, conversationId, requestId, messageId, content, mark);
        if (canWake && mark && latest && messageMetadata(latest).turn_origin !== 'wake' &&
            (latest.id === storedRowId || messageMetadata(latest).request_id === requestId)) {
          seenRef.current.mark(conversationId, opened.conversation.updated_at);
        }
        settleWakeFromHistory(conversationId, items);
        if (queued && items.some(message => message.role === 'user' && messageMetadata(message).request_id === requestId)) {
          state.scope(conversationId).setQueuedTurns(rows => rows.filter(row => row.requestId !== requestId));
        }
        const managed = managedRef.current.find(r => r.request === requestId && r.session.id === conversationId);
        if (managed) saveManaged(rows => rows.map(r => r.id === managed.id ? { ...r, rows: items } : r));
        if (turnRef.current.stream && turnRef.current.stream.request_id !== requestId || turnRef.current.terminal?.request_id !== requestId) {
          if (queued) setMessages(prior => mergeMessages(prior, items));
          return;
        }
        // R4-1/R3-1: match this turn's answer by the turn itself — the mark this
        // send took and its own prompt row — never by the completion id the frame
        // named (an identifier for the same answer) and never by where the
        // transcript happened to end when the answer is read.
        // Did this turn ever stage a copy from the completion frame's chunks?
        // Only then can the pending notice be this window's to retire.
        const hadPendingCopy = stagedReadback.current.has(requestId);
        let inTranscript = storedRowId !== null;
        if (messageId && !inTranscript) {
          items.push({
            id: messageId,
            role: 'assistant',
            content,
            created_at: new Date().toISOString(),
            metadata: { request_id: requestId, history_readback: 'pending' },
          });
          // Shown under the server's own message id, so still exactly one copy.
          inTranscript = true;
          stagedReadback.current.add(requestId);
          setNotice(allowRetry ? PENDING_READBACK_NOTICE : MISSING_READBACK_NOTICE);
          // The server stores the row after it reports completion, so one more
          // read is what resolves this: without it the honest article — and the
          // copy under the completion id — stayed on screen for good.
          if (allowRetry) {
            if (readbackRetry.current !== null) window.clearTimeout(readbackRetry.current);
            readbackRetry.current = window.setTimeout(() => {
              readbackRetry.current = null;
              void reconcileRef.current?.(conversationId, requestId, messageId, content, mark, false);
            }, READBACK_RETRY_MS);
          }
        } else if (hadPendingCopy) {
          // The row is readable now, so the copy staged from this turn's chunks
          // is dropped (this readback is what the transcript is built from) and
          // the "not yet readable" notice is no longer true of it.
          stagedReadback.current.delete(requestId);
          setNotice('');
        }
        if (canWake) {
          setMessages(prior => mergeMessages(prior, items));
          rememberHistory(conversationId, opened.conversation.updated_at);
        } else setMessages(items);
        setHasMore(!!opened.has_more);
        // R2-1: the reconcile is what makes the streamed copy redundant. Drop
        // it before the note so the answer is never rendered twice under a
        // provenance line that would then be false.
        if (inTranscript) {
          const rowId = storedRowId ?? messageId;
          const terminal = turnRef.current.terminal;
          if (rowId && terminal && (terminal.stopped_reason || terminal.step_extensions !== undefined)) {
            state.scope(conversationId).setReplyOutcomes(prior => ({ ...prior, [rowId]: { stopped_reason: terminal.stopped_reason, step_extensions: terminal.step_extensions } }));
          }
          apply({ type: 'turn_in_transcript', message_id: rowId });
        }
        // R3-4: nothing is re-noted here. The reducer already set the honest
        // `complete` line, and it is only rendered when the streamed copy is kept
        // (the readback did not confirm it). A confirmed turn shows the answer
        // and no extra status article.
        void refreshList().catch(() => undefined);
      } catch (e) {
        const typed = toPortalError(e);
        setError(typed);
        // The server said `complete`, so the send's outcome is known — this must
        // not become an unknown-send lock. The streamed text stays on screen as a
        // local note because history could not confirm it.
        apply({ type: 'note', line: `${COMPLETE_UNREAD_LINE}.` });
        if (isTransportFault(typed)) {
          setLink('dead'); endLiveTurns(typed.code, typed.detail);
          setFault({ ...typed, sent: false });
        }
      }
    },
    [canWake, client, refreshList, rememberHistory, settleWakeFromHistory],
  );

  const manualSends = useRef(new Map<string,{owner:string;agent:string;text:string}>());
  const readChatModel = useRef<(id:string) => void>(() => {});
  const [listening, setListening] = useState(false);
  const chats = useMemo(() => !shared || !hello ? null : new LiveChat(client, state, {
    reachable: online => setAway(!online),
    refresh: () => refreshList(true),
    decisions: () => {
      void refreshApprovals();
      void refreshParkedRef.current().catch(() => {});
      window.dispatchEvent(new Event('bob-pc-changed'));
    },
    fallback: () => setRefusedFollow(hello),
    model: id => readChatModel.current(id),
    accepted: args => {
      const sent = args.request_id && manualSends.current.get(args.request_id);
      if (sent && args.request_id && sent.text === args.content) {
        manualSends.current.delete(args.request_id);
        void rememberPair(sent.owner,sent.agent,sent.text);
      }
    },
    failed: (id,rid) => {
      manualSends.current.delete(rid);
      updateRun(rid, run => ({...run,state:'error',ended:Date.now()}));
      if (managedRef.current.some(run => run.request === rid && run.session.id === id))
        saveManaged(rows => rows.map(run => run.request === rid && run.session.id === id ? {...run,state:'error'} : run));
    },
    history: (id, items, more) => {
      const scoped = state.scope(id);
      if (!scoped.messages.length) scoped.setHasMore(more);
      scoped.setMessages(prior => mergeMessages(prior, items));
      const terminal = scoped.turn.terminal;
      if (terminal && !terminal.in_transcript) {
        const final = items.find(message => message.role === 'assistant' &&
          (message.id === terminal.message_id || (messageMetadata(message).request_id === terminal.request_id &&
            messageMetadata(message).kind !== 'pre_question')));
        if (final) scoped.setTurn(turn => turnReducer(turn,{type:'turn_in_transcript', message_id:final.id}));
      }
      if (managedRef.current.some(run => run.session.id === id)) {
        saveManaged(rows => rows.map(run => run.session.id === id ?
          {...run, rows:scoped.messages} : run));
      }
    },
    project: (next, frame) => {
      const {conversation_id:id, request_id:rid} = next;
      const scoped = state.scope(id);
      const failure=frame.type==='message_complete'||frame.type==='error' ?
        readFailure((frame as Patch).failure) : undefined;
      const prior = scoped.reply;
      if (prior && prior.request_id !== rid && (next.ended || next.seq < prior.seq)) {
        if (!failure && frame.type === 'error') scoped.setNotice(portalMessage(frame.message, 'Bob could not answer this message.'));
        return;
      }
      if (!failure && next.ended && frame.type === 'error' && !prior) {
        scoped.setNotice(portalMessage(frame.message, 'Bob could not answer this message.'));
        return;
      }
      if (!prior || prior.request_id !== rid) {
        scoped.setActivity([]);
        scoped.setTurn(turn => turnReducer({...turn,terminal:null}, {type:'observe', conversation_id:id, request_id:rid}));
      }
      scoped.setReply(next.ended ? null : next);
      if (frame.type === 'reply_so_far') {
        scoped.setActivity(next.steps.map(step => ({request_id:rid, tool:step.tool, n:step.n, step:step.text, warning:step.warning,
          phase:step.ms === null ? 'start' : 'result', elapsed_ms:step.ms ?? undefined, ok:step.ok ?? undefined,
          observed_ms:Date.parse(step.since)})));
      }
      scoped.setTurn(turn => !turn.stream || turn.stream.content === next.text ? turn :
        {...turn, pending:null, stream:{...turn.stream,content:next.text}});
      if (scoped.turn.pending?.request_id === rid) scoped.setTurn(turn => ({...turn,pending:null}));
      if (frame.type === 'reply_so_far' && frame.question) {
        handlerRef.current(JSON.stringify({event:'question', data:{conversation_id:id,request_id:rid,...frame.question}}));
      }
      if ((frame.type === 'reply_so_far' && frame.question === null) ||
          (frame.type === 'tool_activity' && frame.tool === 'ask_operator' && frame.phase === 'result')) {
        const asking = scoped.question?.question_id;
        if (asking && !parkedQuestionIds.current.has(asking)) {
          const left = scoped.questions.filter(q => q.question_id !== asking);
          scoped.setQuestions(left);
          scoped.setQuestion(left[0] ?? null);
        }
      }
      if (['question','builder_wait','approval_request','tool_activity'].includes(frame.type))
        handlerRef.current(JSON.stringify({event:frame.type, data:frame}));
      if (!next.ended) {
        if (frame.type === 'error' && frame.message) scoped.setNotice(portalMessage(frame.message));
        if (managedRef.current.some(run => run.request === rid && run.session.id === id))
          saveManaged(rows => rows.map(run => run.request === rid && run.session.id === id ?
            {...run,content:next.text,activity:scoped.activity} : run));
        return;
      }
      const kind = failure || frame.type === 'error' ? 'error' : frame.type === 'generation_stopped' ? 'stopped' : 'complete';
      const code = frame.type === 'error' || frame.type === 'generation_stopped' ? frame.code : null;
      const complete = frame.type === 'message_complete' ? frame : null;
      const detail = frame.type === 'error' ? frame.message ?? 'Bob could not finish this reply.' : null;
      applyTo(id, {type:'terminal', request_id:rid, kind, code, detail, failure, message_id:complete?.message_id,
        step_extensions:complete?.step_extensions, stopped_reason:complete?.stopped_reason,
        by_user:scoped.stopRequested.current === id});
      scoped.stopRequested.current = null;
      if (failure) {
        scoped.setFinishedUnseen(false);
        scoped.setSuggested(null);
      }
      if (!failure && detail) scoped.setNotice(detail);
      setConversation(row => row?.id === id ? {...row,running:false} : row);
      setConversations(rows => rows.map(row => row.id === id ? {...row,running:false} : row));
      updateRun(rid, run => ({...run, state:kind === 'complete' ? 'done' : kind, ended:Date.now(), tail:next.text}));
    }
  }, hello.offers!, 'bob-outbox:'+ownerIdentity.current+':'), [client, shared, hello, state, refreshList, refreshApprovals, applyTo, saveManaged, updateRun]);
  const activeChat = view === 'chat' || view === 'workspace' ? conversation?.id : undefined;
  useEffect(() => {
    chatLink.current = chats;
    chats?.connect(link === 'ready' && listening);
    return () => { chatLink.current = null; chats?.connect(false); };
  }, [chats, link, listening]);
  const wasLive = useRef<LiveChat | null>(null);
  useEffect(() => {
    const previous = wasLive.current;
    wasLive.current = chats;
    if (chats || !hello) return;
    returnDrafts(state, 'bob-outbox:'+ownerIdentity.current+':');
    if (!previous) return;
    for (const id of state.records.keys()) {
      const scoped = state.scope(id);
      scoped.setReply(null);
      scoped.setWaiting([]);
    }
    endLiveTurns('transport_replaced', 'The connection was replaced.');
  }, [chats, hello, state, endLiveTurns]);
  useEffect(() => {
    if (link === 'ready' && listening) chats?.follow(activeChat ?? '');
  }, [chats, activeChat, conversationVisit, link, listening]);

  const handleEvent = useCallback(
    (line: string) => {
      let frame: { type?: unknown; event?: unknown; data?: Record<string, unknown> };
      try {
        frame = JSON.parse(line) as { event?: unknown; data?: Record<string, unknown> };
      } catch {
        return;
      }
      if (frame.type === 'look_changed' || frame.event === 'look_changed' || frame.data?.type === 'look_changed') {
        const event = frame.data ?? frame;
        const author = asStr('author' in event ? event.author : '');
        const name = hello?.identity.faces?.find(face => face.id === author)?.name;
        void looks.changed(event,name);
        return;
      }
      const name = asStr(frame.event);
      const data = frame.data ?? {};
      if (!name) return;
      if (!chats && name==='waiting_changed' && data.type==='waiting_changed' && looks.get().css.trim() && !looks.get().cssError) {
        void refreshApprovals();
        void refreshParkedRef.current().catch(()=>{});
        window.dispatchEvent(new Event('bob-pc-changed'));
      }
      if (desk) {
        if(name==='wake_listener' && data.connected===true) void desk.refresh();
        const event=liveFrame(line);
        if(event?.type==='work_changed'||event?.type==='waiting_changed') desk.event(event);
      }
      if (chats) {
        if (name === 'wake_listener') {
          if (data.connected === true) chats.follow();
          else chats.unavailable();
          return;
        }
        const incoming = liveFrame(line);
        if (incoming) { chats.receive(incoming); return; }
        if (name === 'wake_turn') return;
        // A sending socket can close independently of the surviving server turn.
        if ((name === 'stopped' || name === 'error') && data.source !== 'workflow' &&
            typeof data.conversation_id === 'string' && typeof data.request_id === 'string') {
          chats.interrupted(data.conversation_id, data.request_id, asStr(data.message) ?? undefined, asStr(data.code) ?? undefined);
          return;
        }
      }
      if (name === 'wake_listener') {
        if (!canWake) return;
        if (data.connected === false) {
          for (const [id, record] of state.records) {
            if (record.wakeTurn && !record.wakeTurn.messageId) state.scope(id).setWakeTurn(null);
          }
        } else wakePoll.current();
        return;
      }
      if (name === 'wake_turn') {
        const id = asStr(data.conversation_id), requestId = asStr(data.request_id);
        if (!canWake || !id || !requestId || data.turn_origin !== 'wake') return;
        const scoped = state.scope(id);
        const messageId = asStr(data.message_id);
        if (scoped.endedWake === requestId || scoped.messages.some(row => row.role === 'assistant' &&
          (row.id === messageId || messageMetadata(row).request_id === requestId))) return;
        const current = scoped.wakeTurn;
        const wake = current?.requestId === requestId ? current : { requestId, content: '', activity: [] };
        if (data.type === 'chunk' && typeof data.content === 'string') {
          scoped.setWakeTurn({ ...wake, content: wake.content + data.content });
        } else if (data.type === 'tool_activity' && typeof data.phase === 'string' && typeof data.tool === 'string') {
          scoped.setWakeTurn({ ...wake, activity: [...wake.activity, { ...data, request_id: requestId, phase: data.phase, tool: data.tool }] });
        } else if (data.type === 'message_complete' && messageId) {
          rememberSteps(ownerIdentity.current,id,messageId,liveSteps(wake.activity,requestId),data.elapsed_ms);
          scoped.setWakeTurn({ ...wake, messageId });
          scoped.setWakingVersion(prior => prior + 1);
          if (!document.hidden && viewRef.current === 'chat' && conversationRef.current?.id === id) {
            void readWakeHistory(id).then(() => wakePoll.current());
          } else wakePoll.current();
        } else if (data.type === 'error' || data.type === 'stopped') {
          if (current?.requestId !== requestId) return;
          scoped.setEndedWake(requestId);
          scoped.setWakeTurn(null);
          scoped.setWakingVersion(prior => prior + 1);
          if (data.type === 'stopped') scoped.setConfirmation('Wake reply stopped.');
          else if (data.code !== 'no_active_generation') scoped.setNotice('Bob’s wake reply ended before it was saved.');
          wakePoll.current();
        }
        return;
      }
      if (workflowRef.current?.observe(name,data)) return;
      if (name === 'transport_fault') {
        const code = asStr(data.code) ?? 'transport_unavailable', detail = asStr(data.detail) ?? 'the portal link closed';
        chats?.connect(false);
        observeRestartLink(client, false, { code, detail }); setLink('dead');
        if (modelRestarting(invoke)) void reloadCatalog().catch(() => {});
        endLiveTurns(code, detail);
        if (!modelRestarting(invoke)) setWindowError({ code, detail: `The link to ${bobNameRef.current} is down. ${detail}`,
          hint: 'Inspect history before sending again.' });
        return;
      }
      if (data.source === 'workflow') {
        if (!workflowRef.current?.compatibility(data)) return;
        const workflowId = asStr(data.conversation_id)!, request = asStr(data.request_id)!;
        const scoped = bind(workflowId);
        if (!['complete','stopped','error'].includes(name) && !scoped.turnRef.current.stream && !scoped.turnRef.current.pending) {
          state.requests.set(request,workflowId);
          scoped.apply({type:'observe',conversation_id:workflowId,request_id:request});
        }
      }
      const requestTag = asStr(data.request_id);
      const taggedConversation = asStr(data.conversation_id);
      const queueCapable = supportsOperation(hello, 'chat.queued', 1);
      const awaitingAck = taggedConversation && queueCapable && state.records.get(taggedConversation)?.sending;
      if (requestTag && !state.requests.has(requestTag) && (awaitingAck || [...state.records.values()].some(s => s.sending && s.turn.pending && !s.turn.stream))) {
        earlyFrames.current.set(requestTag, [...(earlyFrames.current.get(requestTag) ?? []), line]);
        return;
      }
      const id = frameConversation(state.records, state.requests, data);
      if (!id) {
        if (name === 'approval_request' || name === 'error') {
          windowNotice(name === 'approval_request'
            ? (description(data.about)?.title ?? (typeof data.action === 'string' ? 'Bob asks to '+data.action.replaceAll('_',' ')+'.' : 'Bob needs your approval.')) + ' Open Needs you. Its conversation is unknown.'
            : `The server reported an error. ${portalMessage(data.message ?? data.detail, '')} Its conversation is unknown.`);
          if (name === 'approval_request') void refreshApprovals();
        }
        return;
      }
      const { setPins, setQuestion, turnRef, setActivity, setNotice, setError, apply, stopRequested } = bind(id);
      const scoped = state.scope(id);
      const queuedTurn = scoped.queuedTurns.find(row => row.requestId === requestTag);
      if (name === 'queued') {
        if (!queueCapable || !requestTag || data.code !== 'turn_queued' || taggedConversation !== id) return;
        if (queuedTurn && queuedTurn.phase !== 'admitting') return;
        const mark = marksByRequest.current.get(requestTag);
        if (!mark || mark.conversation_id !== id) return;
        scoped.setQueuedTurns(rows => queuedTurn
          ? rows.map(row => row === queuedTurn ? { ...row, phase: 'waiting' } : row)
          : [...rows, { requestId: requestTag, mark, phase: 'waiting', frames: [] }]);
        if (turnRef.current.stream?.request_id === requestTag) apply({ type: 'refused' });
        replayQueuedFrames(id);
        return;
      }
      if (queuedTurn && name === 'error' && data.code === 'turn_scope_changed') {
        const draft = queuedTurn.mark.draft ?? queuedTurn.mark.text;
        scoped.setInput(prior => prior ? `${prior}\n\n${draft}` : draft);
        setError({ code: 'turn_scope_changed', detail: QUEUE_SCOPE_LINE, hint: '' });
        scoped.setQueuedTurns(rows => rows.filter(row => row !== queuedTurn));
        marksByRequest.current.delete(queuedTurn.requestId);
        if (turnRef.current.stream?.request_id === requestTag) apply({ type: 'refused' });
        updateRun(queuedTurn.requestId, run => ({ ...run, state: 'error', ended: Date.now(), tail: QUEUE_SCOPE_LINE }));
        replayQueuedFrames(id);
        return;
      }
      if (queuedTurn && queuedTurn.phase !== 'complete' && ['builder_wait', 'chunk', 'question', 'tool_activity', 'approval_request', 'error', 'complete', 'stopped'].includes(name)) {
        const requestId = queuedTurn.requestId;
        if (turnRef.current.stream?.request_id !== requestId) {
          // The gateway admits in order, but each reply travels on its own socket.
          if (turnRef.current.stream || turnRef.current.pending || scoped.queuedTurns.find(row => row.phase !== 'complete') !== queuedTurn || queuedTurn.frames.length) {
            scoped.setQueuedTurns(rows => rows.map(row => row === queuedTurn ? { ...row, frames: [...row.frames, line] } : row));
            replayQueuedFrames(id);
            return;
          }
          apply({ type: 'observe', conversation_id: id, request_id: requestId });
        }
        if (name === 'chunk' && queuedTurn.phase !== 'replying') {
          scoped.setQueuedTurns(rows => rows.map(row => row === queuedTurn ? { ...row, phase: 'replying' } : row));
        }
        if (name === 'complete') {
          scoped.setQueuedTurns(rows => rows.map(row => row === queuedTurn ? { ...row, phase: 'complete' } : row));
        } else if (name === 'error' || name === 'stopped') {
          scoped.setQueuedTurns(rows => rows.filter(row => row !== queuedTurn));
        }
        if (name === 'error' || name === 'complete' || name === 'stopped') replayQueuedFrames(id);
      }
      if (name === 'pins') {
        setPins({
          face_id: asStr(data.face_id),
          backend: asStr(data.backend),
          model: asStr(data.model),
          profile: asStr(data.profile),
          locale: asStr(data.locale),
        });
        return;
      }
      if (name === 'question') {
        const questionId = asStr(data.question_id);
        if (!questionId) return;
        if (asStr(data.request_id) && asStr(data.request_id) !== turnRef.current.stream?.request_id) return;
        saveManaged(rows => rows.map(r => r.request === turnRef.current.stream?.request_id ? { ...r, state: 'needs you' } : r));
        setQuestion({
          question_id: questionId,
          question: asStr(data.question) ?? 'Bob is asking you something.',
          choices: Array.isArray(data.choices) ? data.choices.filter((c): c is string => typeof c === 'string') : [],
          origin: asStr(data.origin) ?? undefined,
          created_at: asStr(data.created_at) ?? new Date().toISOString(),
        });
        const asking = turnRef.current.stream?.request_id;
        if (asking) updateRun(asking, (run) => ({ ...run, state: 'needs_you' }));
        return;
      }
      if (name === 'builder_wait') {
        state.scope(id).setBuilderWaiting(data.waiting === true);
        window.dispatchEvent(new CustomEvent('bob-builder-changed', { detail: { conversation_id: id } }));
        // PC requests announce themselves with the same wait frame: read the native queue now
        // instead of waiting for the next quiet poll, so the approval card appears at once.
        window.dispatchEvent(new Event('bob-pc-changed'));
        const requestId = asStr(data.request_id);
        if (requestId && requestId === turnRef.current.stream?.request_id) {
          saveManaged(rows => rows.map(r => r.request === requestId ? { ...r, state: data.waiting === true ? 'needs you' : 'working' } : r));
          updateRun(requestId, run => ({ ...run, state: data.waiting === true ? 'needs_you' : 'working' }));
        }
        return;
      }
      if (name === 'tool_activity') {
        if ((asStr(data.tool) ?? '').startsWith('pc_')) window.dispatchEvent(new Event('bob-pc-changed'));
        if (data.phase === 'result' && changesFiles(asStr(data.tool) ?? '')) lookAgain(id);
        const requestId = asStr(data.request_id) ?? '';
        const current = turnRef.current.stream;
        const expected = current?.request_id ?? turnRef.current.pending?.request_id ?? '';
        if (requestId && expected && requestId !== expected) return; // another turn's trail
        const frame: ToolActivity = {
          observed_ms: Date.now(),
          n: typeof data.n==='number' && Number.isSafeInteger(data.n) && data.n>0 ? data.n : undefined,
          step: asStr(data.step) ?? undefined,
          warning: asStr(data.warning) ?? undefined,
          request_id: requestId || expected,
          phase: asStr(data.phase) ?? 'result',
          tool: asStr(data.tool) ?? 'tool',
          args: asStr(data.args) ?? undefined,
          preview: asStr(data.preview) ?? undefined,
          ok: typeof data.ok === 'boolean' ? data.ok : undefined,
          elapsed_ms: typeof data.elapsed_ms === 'number' ? data.elapsed_ms : undefined,
        };
        const numbered = state.scope(id).numberStep(frame);
        setActivity((rows) => [...rows.slice(-49), numbered]);
        saveManaged(rows => rows.map(r => r.request === requestId ? { ...r, activity: [...r.activity, frame] } : r));
        if (['workspace_create', 'workspace_mount'].includes(frame.tool) && frame.phase !== 'start') {
          // Activity supplies only an invalidation hint; re-read the server's
          // canonical binding and receipt before changing the header/browser.
          window.dispatchEvent(new CustomEvent('bob-builder-changed', { detail: { conversation_id: id } }));
        }
        if (requestId) updateRun(requestId, (run) => ({ ...run, state: run.state === 'needs_you' ? run.state : 'working', rows: [...run.rows.slice(-39), frame] }));
        return;
      }
      if (name === 'chunk') {
        const requestId = asStr(data.request_id) ?? '';
        const content = typeof data.content === 'string' ? data.content : '';
        const current = turnRef.current.stream;
        if (!current || current.done || current.request_id !== requestId) {
          setNotice(`Ignored a chunk for request ${requestId || '(none)'} that this window did not start.`);
          return;
        }
        apply({
          type: 'chunk',
          request_id: requestId,
          content,
          model: asStr(data.model),
          backend: asStr(data.backend),
        });
        return;
      }
      function finishedHere() {
        setConversation(row => row?.id === id ? {...row,running:false} : row);
        setConversations(rows => rows.map(row => row.id === id ? {...row,running:false} : row));
        // The final event can beat the running flag on the list by a few hundred ms.
        window.setTimeout(() => { if (alive.current) wakePoll.current(); }, 500);
      }
      if (name === 'approval_request') {
        setNotice(
          (description(data.about)?.title ?? (typeof data.action === 'string' ? 'Bob asks to '+data.action.replaceAll('_',' ')+'.' : 'Bob needs your approval.')) + IN_NEEDS_YOU,
        );
        state.scope(id).setApprovalFrames(prior => ({ ...prior, [String(data.approval_id ?? data.request_id ?? 'approval').replace(/^([a-f0-9]{8})([a-f0-9]{4})([a-f0-9]{4})([a-f0-9]{4})([a-f0-9]{12})$/i,'$1-$2-$3-$4-$5').toLowerCase()]: {action:String(data.action ?? 'Approval'),about:data.about,details:data.details} }));
        void refreshApprovals();
        return;
      }
      if (name === 'error') {
        if (asStr(data.request_id) && asStr(data.request_id) !== turnRef.current.stream?.request_id) return;
        finishedHere();
        const code = asStr(data.code);
        const typed: PortalError = toPortalError({
          ...data, code: code ?? 'gateway_error',
          detail: asStr(data.message) ?? asStr(data.detail) ?? 'the server reported an error for this turn',
          hint: 'The server ended this turn. Nothing is retried automatically.',
        });
        const requestId = asStr(data.request_id) ?? turnRef.current.stream?.request_id ?? '';
        if (isRateLimited(typed) || conversationLimit(typed)) {
          const mark = marksByRequest.current.get(requestId) ?? state.scope(id).sendMark.current;
          const draft = mark?.draft ?? mark?.text ?? turnRef.current.pending?.text ?? '';
          state.scope(id).setInput(prior => prior || draft);
          setError(isRateLimited(typed) ? null : { ...typed, detail: CONVERSATION_LIMIT_LINE });
          if (isRateLimited(typed)) { state.scope(id).setFault(null); setNotice(RATE_LIMIT_SEND_LINE); }
          apply({ type: 'refused' });
          updateRun(requestId, run => ({ ...run, state: 'error', ended: Date.now(), tail: isRateLimited(typed) ? RATE_LIMIT_SEND_LINE : CONVERSATION_LIMIT_LINE }));
          return;
        }
        // A model refusal may arrive after the send acknowledgement. Keep the
        // submitted draft here too, without overwriting anything typed since.
        if (code === 'invalid_pin' || /\bnot offered\b/i.test(typed.detail)) {
          const draft = (marksByRequest.current.get(requestId) ?? state.scope(id).sendMark.current)?.draft ?? turnRef.current.pending?.text ?? '';
          state.scope(id).setInput(prior => prior || draft);
        }
        marksByRequest.current.delete(requestId);
        setError(typed);
        apply({ type: 'terminal', request_id: requestId, kind: 'error', code: typed.code, detail: typed.detail });
        updateRun(requestId, (run) => ({ ...run, state: 'error', ended: Date.now(), tail: `${turnRef.current.stream?.content ?? run.tail}\n${portalMessage(typed)}` }));
        return;
      }
      if (name === 'complete') {
        const requestId = asStr(data.request_id) ?? '';
        const current = turnRef.current.stream;
        if (!current || current.request_id !== requestId) return;
        finishedHere();
        const messageId = asStr(data.message_id);
        const content = current.content;
        if (messageId) rememberSteps(ownerIdentity.current,current.conversation_id,messageId,
          liveSteps(state.scope(current.conversation_id).activity,requestId),data.elapsed_ms);
        // The mark this turn took at send time, not whatever the last send left
        // behind: two sends can overlap while the first reconcile is in flight.
        const mark = marksByRequest.current.get(requestId) ?? null;
        marksByRequest.current.delete(requestId);
        apply({ type: 'terminal', request_id: requestId, message_id: messageId, kind: 'complete', code: null, detail: null,
          stopped_reason: asStr(data.stopped_reason), step_extensions: typeof data.step_extensions === 'number' ? data.step_extensions : undefined });
        updateRun(requestId, (run) => ({ ...run, state: 'done', ended: Date.now(), tail: content }));
        void reconcile(current.conversation_id, requestId, messageId, content, mark, true, !!queuedTurn);
        return;
      }
      if (name === 'stopped') {
        if (asStr(data.request_id) && asStr(data.request_id) !== turnRef.current.stream?.request_id) return;
        finishedHere();
        // Every non-complete turn ends here (broker `_terminal`), including a
        // broker-side close. The lock must be released either way.
        const requestId = asStr(data.request_id) ?? turnRef.current.stream?.request_id ?? '';
        const code = asStr(data.code) ?? 'stopped';
        marksByRequest.current.delete(requestId);
        const byUser = stopRequested.current !== null && stopRequested.current === turnRef.current.stream?.conversation_id;
        stopRequested.current = null;
        const partial = turnRef.current.stream?.content ?? '';
        apply({ type: 'terminal', request_id: requestId, kind: 'stopped', code, detail: null, by_user: byUser });
        updateRun(requestId, (run) => ({ ...run, state: 'stopped', ended: Date.now(), tail: `${partial}\n[stopped: ${code}]` }));
        // The outcome is explained once, after the answer in the transcript.
        setNotice('');
      }
    },
    [desk, chats, applyTo, reconcile, refreshApprovals, updateRun, client, invoke, reloadCatalog, hello, canWake, readWakeHistory],
  );

  const handlerRef = useRef<(line: string) => void>(() => undefined);
  useEffect(() => {
    handlerRef.current = handleEvent;
  }, [handleEvent]);
  useEffect(() => {
    reconcileRef.current = reconcile;
  }, [reconcile]);
  useEffect(
    () => () => {
      // A retry outliving the mount would set state on a dead tree.
      for (const record of state.records.values()) if (record.readbackRetry !== null) window.clearTimeout(record.readbackRetry);
    },
    [],
  );
  useEffect(() => {
    let unlisten: (() => void) | undefined;
    let cancelled = false;
    void listen<string>(PORTAL_EVENT, (event) => handlerRef.current(event.payload))
      .then((fn) => {
        if (cancelled) fn();
        else { unlisten = fn; setListening(true); }
      })
      .catch((e) => setWindowError(toPortalError(e)));
    return () => {
      cancelled = true;
      unlisten?.();
    };
  }, []);

  // A hidden transcript can lose its old scroll position on return.
  useLayoutEffect(() => {
    pinned.current = null;
    if (scroller.current) followEnd(scroller.current);
  }, [view,conversation?.id]);

  // Pin before the browser dispatches scroll events for the previous
  // layout. A question can add text and shrink the viewport in one paint.
  useLayoutEffect(() => {
    const element = scroller.current;
    if (!element) return;
    const place = readingPlace.current;
    readingPlace.current = null;
    if (place && place.chat === conversation?.id && !following.current) {
      element.scrollTop = element.scrollHeight - place.distance;
    } else followEnd(element);
  }, [conversation?.id, waiting, outgoing, messages.length, turn.stream?.content, turn.pending, turn.terminal, queuedTurns, wakeTurn?.content, wakeTurn?.activity, activity, question, commandNotices]);

  useEffect(() => {
    const element = scroller.current;
    if (!element || typeof ResizeObserver === 'undefined') return;
    const observer = new ResizeObserver(() => {
      if (following.current) followEnd(element);
      else if (element.clientHeight) setShowNewest(awayFromEnd(element) && element.scrollHeight - element.scrollTop - element.clientHeight > 4);
    });
    observer.observe(element);
    if (element.firstElementChild) observer.observe(element.firstElementChild);
    return () => observer.disconnect();
  }, [view, conversation?.id]);

  const live = liveStream(turn, conversation?.id);
  const wakeLive = !!wakeTurn && !wakeTurn.messageId;
  const pendingHere = turn.pending && turn.pending.conversation_id === conversation?.id ? turn.pending : null;
  const terminalHere = turn.terminal && turn.terminal.conversation_id === conversation?.id ? turn.terminal : null;
  const liveHasRow = live && hasTurnRow(messages, live.conversation_id, live.request_id, null, live.content, marksByRequest.current.get(live.request_id) ?? sendMark.current);
  const recovered = terminalHere?.kind === 'transport' && !!terminalHere.request_id && messages.some(row =>
    row.role === 'assistant' && messageMetadata(row).kind !== 'pre_question' && messageMetadata(row).request_id === terminalHere.request_id);
  const terminalHasRow = recovered || (chats && terminalHere?.in_transcript) || terminalHere && hasTurnRow(messages, terminalHere.conversation_id, terminalHere.request_id, terminalHere.message_id, terminalHere.partial, sendMark.current);
  // R7-3: a turn this window dispatched whose stream died (a transport fault)
  // may still be generating on the server. Stop must stay reachable for it, and
  // stop claiming to be available once the server says nothing is running.
  const orphanedHere =
    terminalHere &&
    !terminalHasRow && terminalHere.kind === 'transport' &&
    terminalHere.request_id !== '' &&
    stopCleared !== terminalHere.request_id
      ? terminalHere
      : null;
  const serverRunning = !!conversation && !live && !pendingHere && !wakeLive &&
    (conversations.find(row => row.id === conversation.id)?.running ?? conversation.running) === true;
  const carrierInFlight = inFlight(turn);
  const unknownOutcome = !!fault?.sent;
  const admittingQueuedTurn = queuedTurns.some(row => row.phase === 'admitting');
  const locked = !chats && composerLocked({ sending, stopping, approvalBusy, inFlight: carrierInFlight || admittingQueuedTurn, unknownOutcome });
  const navLocked = !!busyLabel;

  // A choice loads the composer and focuses it; the operator still presses Send,
  // so a suggested option can never spend a model call on its own.
  function chooseOption(choice: string) {
    setInput(prior=>prior ? prior+'\n'+choice : choice);
    requestAnimationFrame(() => {
      (document.getElementById('composer') as HTMLTextAreaElement | null)?.focus();
    });
  }

  async function answerQuestion(text: string, sessionId: string, questionId?: string) {
    const { question, answering, setAnswering, setError, setNotice, turnRef, setMessages } = bind(sessionId);
    const pending = state.scope(sessionId).questions.find(q => q.question_id === questionId) ?? question;
    if (!pending || !text.trim() || answering) return;
    state.scope(sessionId).setAnswerWarning('');
    state.scope(sessionId).setConfirmation('');
    setAnswering(true);
    setError(null);
    try {
      const result = await client.answerQuestion(pending.question_id, text.trim());
      if (result.resolved) {
        workflowRef.current?.settleRecord('question',pending.question_id,'answered');
        const remaining = state.scope(sessionId).questions.filter(q => q.question_id !== pending.question_id);
        state.scope(sessionId).setQuestions(remaining);
        state.scope(sessionId).setQuestion(remaining[0] ?? null);
        if (parkedQuestionIds.current.has(pending.question_id)) state.scope(sessionId).setConfirmation('Answer saved. Bob picks this up in the conversation where it was asked.');
        else if (result.delivered_to_turn===false) setNotice('Answer saved to history. The running turn had already moved on.');
        const session = sessionId;
        saveManaged(rows => rows.map(r => r.request === turnRef.current.stream?.request_id ? { ...r, state: 'working' } : r));
        if (session) {
          try {
            const page=await client.messagesMore(session,null);
            saveManaged(rows => rows.map(r => r.session.id === session ? { ...r, rows: mergeMessages(r.rows, page.items) } : r));
            setMessages(prior=>mergeMessages(prior,page.items));
          } catch { setNotice('Answer saved. Reopen the conversation to refresh its history.'); }
        }
      } else {
        state.scope(sessionId).setAnswerWarning(ANSWER_TOO_LATE);
      }
    } catch (e) {
      const failure = toPortalError(e);
      // The question ended first, by Stop, by time or by an answer from another device.
      if (['gateway_http_404','gateway_http_409'].includes(failure.code)) state.scope(sessionId).setAnswerWarning(ANSWER_TOO_LATE);
      else setError(failure);
    } finally {
      setAnswering(false);
    }
  }

  // "Make this a task" seeds the Runs panel with the request that produced this
  // answer (falling back to the answer itself). Nothing is dispatched here.
  function makeTask(message: Message) {
    const index = messages.findIndex((row) => row.id === message.id);
    const before = index > 0 ? messages.slice(0, index) : [];
    const prompt = [...before].reverse().find((row) => row.role === 'user');
    const task = (prompt?.content ?? message.content ?? '').trim();
    if (!task) return;
    setRunsSeed({ task, at: Date.now() });
    setView('tasks');
    setPanel('runs');
  }

  async function submit(draftOverride?: string, preserveDraft = false) {
    const { messages, hasMore, face, pin, research, input, sending, stopping, approvalBusy, setSentPin, setInput, setSending, setStopCleared, setFault, setError, setNotice, setActivity, turnRef, setQuestion, sendMark, apply } = bind(conversationRef.current?.id ?? '');
    const current = conversationRef.current;
    const draft = draftOverride ?? input;
    if (!current || !draft.trim()) return;
    const scoped = state.scope(current.id);
    // In the Workspace the agent sees the open file (or just the selection) with the message.
    const context = draftOverride === undefined && view === 'workspace' && attachFile ? ide.current?.context() ?? null : null;
    const text = context ? withContext(draft, context) : draft;
    const problem = messageProblem(text, {conversation_id:current.id, request_id:'x'.repeat(36), when_busy:'queue',
      ...(face ? {face_id:face} : {}), ...(research ? {research:true} : {}), ...sendPinArgs(storedRouting ? null : pin)});
    if (problem) { setNotice(problem); return; }
    newest();
    sentAt.current = {chat:current.id,at:Date.now()};
    scoped.setStoppedQuestion(null);
    const recipient=face || current.face_id;
    const manual = draftOverride===undefined && recipient ? {owner:looks.get().owner,agent:recipient,text} : null;
    if (preferences.isSaving(current.id)) return;
    if (chats) {
      const rid = crypto.randomUUID();
      const turnPin = storedRouting ? null : pin;
      setError(null);
      setNotice('');
      if (!preserveDraft) setInput('');
      const pins = sendPinArgs(turnPin);
      setSentPin(turnPin);
      if (manual) manualSends.current.set(rid,manual);
      chats.send({conversation_id:current.id, request_id:rid, content:text, ...(face ? {face_id:face} : {}),
        ...(research ? {research:true} : {}), ...(pins.backend && pins.model ? {backend:pins.backend,model:pins.model} : {})});
      setAgentRuns(rows => [{id:rid,agent:agentName,faceId:current.face_id ?? '',session:txt(current.title,'Untitled session'),
        started:Date.now(),ended:null,state:'working' as const,rows:[],tail:''}, ...rows].slice(0,6));
      if (view === 'workspace') setAgentsPing(n => n+1);
      if (link === 'ready' && !reply && !outgoing.length && !waiting.length && !hasMore && !messages.some(m => m.role === 'user')) {
        const created = current.created_at && new Date(current.created_at);
        const title = firstMessageTitle(current.id,current.title,draft,created && Number.isFinite(created.getTime()) ?
          agentName+' · '+localSessionTime(created) : undefined);
        if (title) void client.conversationRename(current.id,title).then(result => {
          rememberDefaultTitle(current.id,null);
          setConversation(row => row?.id === current.id ? {...row,title:result.conversation.title} : row);
          void refreshList(true).catch(() => {});
        }).catch(() => {});
      }
      return;
    }
    if (composerLocked({ sending, stopping, approvalBusy,
      inFlight: inFlight(turnRef.current) || scoped.queuedTurns.some(row => row.phase === 'admitting'), unknownOutcome: !!scoped.fault?.sent })) return;
    const followsQueued = !!scoped.wakeTurn && !scoped.wakeTurn.messageId || scoped.queuedTurns.some(row => row.phase === 'waiting');
    setSending(true);
    setError(null);
    setFault(null);
    setStopCleared(null);
    scoped.setAnswerWarning('');
    scoped.setConfirmation('');
    setNotice('');
    // R2-7: remember where the transcript ended, so a later inspection reads
    // only rows this send could have produced — an older identical message can
    // never be mistaken for it. R3-1: the prompt travels with the mark, because
    // the answer is matched to this turn's own prompt row.
    const mark: SendMark = {
      conversation_id: current.id,
      count: messages.length,
      last_id: messages.length ? messages[messages.length - 1].id : null,
      text, draft,
    };
    sendMark.current = mark;
    setActivity([]);
    setQuestion(null);
    const turnPin = storedRouting ? null : pin;
    if (!followsQueued) apply({ type: 'send', conversation_id: current.id, text, pin: turnPin });
    if (!preserveDraft) { takeDraft(scoped); setInput(''); }
    const args: SendArgs = { conversation_id: current.id, content: text };
    if (face) args.face_id = face;
    const pinArgs = sendPinArgs(turnPin);
    if (pinArgs.backend) args.backend = pinArgs.backend;
    if (pinArgs.model) args.model = pinArgs.model;
    if (research) args.research = true;
    setSentPin(pinArgs.backend && pinArgs.model ? { backend: pinArgs.backend, model: pinArgs.model } : null);
    try {
      const accepted = await client.send(args);
      if (manual && accepted.accepted) void rememberPair(manual.owner,manual.agent,manual.text);
      const creationTime = current.created_at ? new Date(current.created_at) : null;
      const creationDefault = creationTime && Number.isFinite(creationTime.getTime()) ? `${agentName} · ${localSessionTime(creationTime)}` : undefined;
      const autoTitle = !followsQueued && !messages.some(m => m.role === 'user') && !hasMore ? firstMessageTitle(current.id, current.title, draft, creationDefault) : null;
      if (autoTitle) void client.conversationRename(current.id, autoTitle).then(result => {
        rememberDefaultTitle(current.id, null);
        setConversation(prior => prior?.id === current.id ? result.conversation : prior);
        setConversations(prior => prior.map(row => row.id === current.id ? result.conversation : row));
      }).catch(() => {});
      marksByRequest.current.set(accepted.request_id, mark);
      if (followsQueued) {
        scoped.setQueuedTurns(rows => [...rows, { requestId: accepted.request_id, mark, phase: 'admitting', frames: [] }]);
        registerRequest(current.id, accepted.request_id);
      } else if (turnRef.current.pending) apply({ type: 'accepted', request_id: accepted.request_id });
      const running = followsQueued || turnRef.current.stream?.request_id === accepted.request_id;
      setAgentRuns((runs) => [
        {
          id: accepted.request_id,
          agent: agentName, faceId:current.face_id ?? '',
          session: txt(current.title, 'Untitled session'),
          started: Date.now(),
          ended: running ? null : Date.now(),
          state: running ? 'working' as const : 'error' as const,
          rows: [],
          tail: '',
        },
        ...runs.filter((run) => run.id !== accepted.request_id),
      ].slice(0, 6));
      if (view === 'workspace') setAgentsPing((n) => n + 1);
    } catch (e) {
      const typed = toPortalError(e);
      setError(conversationLimit(typed) ? { ...typed, detail: CONVERSATION_LIMIT_LINE } : typed);
      // Restore only for the submitted text, and only if nothing newer is typed.
      setInput((prior) => (prior.trim().length > 0 ? prior : draft));
      if (isRateLimited(typed)) {
        if (!followsQueued) apply({ type: 'refused' });
        setFault(null); setError(null); setNotice(RATE_LIMIT_SEND_LINE);
      } else if (typed.code === 'not_dispatched') {
        // Nothing reached the link, so this is a clean refusal: the draft comes
        // back and no unknown-outcome lock is raised (R7-4).
        if (!followsQueued) apply({ type: 'refused' });
        setNotice(`The send was refused before dispatch (${portalMessage(typed)}). Nothing was sent; the draft is back in the box.`);
      } else if (isTransportFault(typed)) {
        setLink('dead'); endLiveTurns(typed.code, typed.detail);
        // Unknown outcome: the only escape is reading the server history.
        setFault({ ...typed, sent: true, text, conversation_id: current.id });
      } else {
        if (!followsQueued) apply({ type: 'refused' });
      }
    } finally {
      setSending(false);
    }
  }

  async function stop(sessionId?: string): Promise<boolean> {
    const { stopping, setStopping, setStopCleared, setFault, setError, setNotice, setConfirmation, turnRef, stopRequested, apply } = bind(sessionId ?? conversationRef.current?.id ?? '');
    const streamSession = sessionId ?? turnRef.current.stream?.conversation_id;
    const current = streamSession ? { id: streamSession } : conversationRef.current;
    if (!current || stopping || (chats && linkDown)) return false;
    const scoped = state.scope(current.id);
    if (current.id === conversationRef.current?.id) focusMessage();
    const read = builderReadStore(client,current.id,runScope,link);
    const actionOnly = read.running && !scoped.reply && !turnRef.current.stream;
    if (chats && !actionOnly && !scoped.reply && !turnRef.current.stream) {
      chats.follow();
      return false;
    }
    read.stopCount++;
    if (actionOnly || (chats && scoped.reply)) {
      const rid = scoped.reply?.request_id;
      const asked = scoped.question?.question;
      setStopping(true);
      stopRequested.current = current.id;
      try {
        const result = await client.stop(current.id, rid);
        if (result.stopped && asked && rid) {
          scoped.setStoppedQuestions(old=>({...old,[rid]:asked}));
          scoped.setStoppedQuestion(asked);
        }
        if (actionOnly || !result.stopped) stopRequested.current = null;
        if (!result.stopped) chats?.follow();
        if (read.mode || read.records.size) void read.afterStop();
        return result.stopped;
      } catch {
        if (scoped.reply?.request_id === rid) setNotice('Checking whether Bob stopped…');
        chats?.follow();
        return false;
      } finally { setStopping(false); }
    }
    const waking = scoped.wakeTurn;
    if (waking && !waking.messageId) {
      setStopping(true);
      try {
        const result = await client.stop(current.id);
        if (!result.stopped && scoped.wakeTurn?.requestId === waking.requestId) {
          scoped.setWakeTurn(null);
          setConfirmation('The server reported no active generation for this conversation.');
          wakePoll.current();
        }
      } catch (error) {
        setError(toPortalError(error));
        return false;
      } finally {
        setStopping(false);
      }
      return true;
    }
    // R7-3: the turn may belong to a stream this window already lost. The stop
    // still goes to the OPEN conversation, and a `stopped:false` reply is
    // reported as such — never dressed up as a success.
    const orphan = !turnRef.current.stream && turnRef.current.terminal?.kind === 'transport' ? turnRef.current.terminal : null;
    const dispatchedId = turnRef.current.stream?.request_id ?? orphan?.request_id ?? '';
    setStopping(true);
    setError(null);
    setNotice('');
    stopRequested.current = current.id;
    try {
      const result = await client.stop(current.id);
      if (read.mode || read.records.size) void read.afterStop();
      if (!dispatchedId && !sessionId && serverRunning) {
        setConfirmation(result.stopped ? 'Bob received your request to stop.' : 'Bob has already stopped.');
        await readWakeHistory(current.id);
        return true;
      }
      if (sessionId && !result.stopped && !turnRef.current.stream) {
        saveManaged(rows => rows.map(r => r.session.id === sessionId && r.state === 'interrupted' ? { ...r, state: 'stopped' } : r));
      }
      if (result.stopped) {
        (orphan ? setNotice : setConfirmation)(
          orphan
            ? `Bob confirmed the stop request. Check the conversation history to see where the reply ended.`
            : `Bob confirmed the stop request. You can type again when the reply ends.`,
        );
      } else {
        setConfirmation(
          orphan
            ? `The server reported no active generation for ${current.id}: there was nothing to stop server-side. No turn was ended by this window.`
            : 'The server reported no active generation for this conversation.',
        );
      }
      if (orphan) {
        // No `stopped` frame can arrive for a dead link, so nothing local will
        // confirm this stop: drop the pending marker and, when the server said
        // nothing was generating, retire the stop offer.
        stopRequested.current = null;
        if (!result.stopped) setStopCleared(dispatchedId);
      } else if (!result.stopped) {
        // Nothing is generating server-side, so no `stopped` frame is coming:
        // release the local turn instead of leaving the composer locked.
        stopRequested.current = null;
        if (inFlight(turnRef.current)) {
          apply({ type: 'terminal', request_id: turnRef.current.stream?.request_id ?? '', kind: 'stopped', code: null, detail: 'no active generation server-side', by_user: true });
        }
      }
    } catch (e) {
      const typed = toPortalError(e);
      setError(typed);
      if (isRateLimited(typed)) stopRequested.current = null;
      if (isTransportFault(typed)) {
        // The link died, so no terminal frame can arrive for this turn.
        stopRequested.current = null;
        setLink('dead'); endLiveTurns(typed.code, typed.detail);
        // endLiveTurns preserved the ids and partial text of every affected turn.
        setFault({ ...typed, sent: false });
      }
      return false;
    } finally {
      setStopping(false);
    }
    return true;
  }

  async function reconnectAndInspect() {
    const attempt = ++commandConnectSequence.current;
    endLiveTurns('transport_replaced', 'The portal link was replaced. Nothing was replayed; inspect history before sending again.');
    clearCommands();
    const inspectId = conversationRef.current?.id ?? '';
    const { fault, setError, setFault, setNotice, setMessages, setHasMore, setSentPin, setInput, sendMark } = bind(inspectId);
    setBusyLabel(`Reconnecting to ${bobName}…`);
    setError(null);
    const unknown = fault && fault.sent ? fault : null;
    try {
      const opened = await client.reconnect();
      setWindowError(null);
      setLink('ready');
      setConnectedCount((n) => n + 1);
      acceptHello(opened.hello);
      if (attempt === commandConnectSequence.current) void loadCommands(opened.hello);
      void refreshApprovals();
      if (!unknown) {
        // Nothing is in doubt: an ordinary reconnect may clear the banner.
        setFault((prior) => (prior && prior.sent ? prior : null));
      }
      if (chats && opened.hello.offers?.length && !unknown) {
        await refreshList();
        return;
      }
      const targetId = unknown?.conversation_id ?? (inspectId || null);
      if (!targetId) {
        await refreshList();

        return;
      }
      // The escape from an unknown send outcome: re-read conversations.get +
      // messages.page and decide from the server's own rows.
      const result = await client.conversationOpen(targetId, 100);
      const items = sortAsc(result.messages);
      setMessages(items);
      settleWakeFromHistory(targetId, items);
      rememberHistory(targetId, result.conversation.updated_at);
      setHasMore(!!result.has_more);
      void refreshList().catch(() => undefined);
      if (!unknown) {

        return;
      }
      const text = unknown.text ?? '';
      // Only rows after the pre-send mark count (R2-7). If the mark cannot be
      // anchored in this readback the gate stays: a wrong release would invite
      // a second send of the same text.
      const outcome = inspectUnknownSend(items, sendMark.current, text, targetId);
      setSentPin(null);
      if (outcome.state === 'answered') {
        clearTransportNote(targetId);
        setFault(null);
        setNotice(
          `Reconnected to ${opened.target}. History re-read: the unconfirmed message is stored at message ${outcome.message_id} and has a reply after it, so the outcome is known. Nothing was replayed.`,
        );
      } else if (outcome.state === 'not_stored') {
        clearTransportNote(targetId);
        setFault(null);
        setInput((prior) => (prior.trim().length > 0 ? prior : text));
        setNotice(
          `Reconnected to ${opened.target}. History re-read: the unconfirmed text is not stored on the server after the pre-send transcript, so the send was not accepted. It is back in the composer; nothing was replayed.`,
        );
      } else {
        // Stored but unanswered, or the readback cannot be tied to this send:
        // outcome still unknown. Keep the gate and offer inspection only —
        // never a resend.
        const reason =
          outcome.state === 'stored_unanswered'
            ? `the unconfirmed text is stored at message ${outcome.message_id} with no assistant reply after it`
            : `this readback cannot be tied to the send in doubt (${outcome.reason})`;
        setFault({
          ...unknown,
          detail: `${unknown.detail} History re-read: ${reason}.`,
          hint: 'The outcome is still unknown. Read the conversation on the server (Refresh reloads the list; it does not unlock Send) or start a new conversation — this window will not send the same text again.',
        });
        setNotice(
          `Reconnected to ${opened.target}. History re-read: ${reason}. Send stays locked (outcome unknown) and nothing is replayed.`,
        );
      }
    } catch (e) {
      const typed = toPortalError(e);
      setWindowError(typed);
      setLink('dead');
      // Keep an unknown-send lock across a failed inspection: only a successful
      // history read may release it.
      if (unknown) setFault({ ...unknown, ...typed, sent: true });
      else setFault({ ...typed, sent: false });
    } finally {
      setBusyLabel('');
    }
  }

  // Websocket reconnects are handled by the broker. If the broker link
  // itself goes away, re-establish it while preserving the current transcript.
  const reconnectChat = useRef(reconnectAndInspect);
  reconnectChat.current = reconnectAndInspect;
  const retryDelay = useRef(1000);
  useEffect(() => {
    if (link === 'ready') retryDelay.current = 1000;
    if ((!chats && !desk) || link !== 'dead' || busyLabel) return;
    const timer = window.setTimeout(() => {
      retryDelay.current = Math.min(30000,retryDelay.current*2);
      void reconnectChat.current();
    },retryDelay.current);
    return () => window.clearTimeout(timer);
  },[chats,desk,link,busyLabel]);

  // A new session lives inside the agent's thread: it is a server conversation
  // pinned to that agent's face, so it never appears as a separate contact.
  async function newSession(agent: AgentThread, named?: string, projectId?: string): Promise<boolean> {
    const title = named ?? `${agent.name} · ${localSessionTime()}`;
    setBusyLabel(`Starting a new session with ${agent.name}…`);
    setWindowError(null);
    try {
      const created = await client.conversationNew({
        title,
        ...(agent.face_id ? { face_id: agent.face_id } : {}),
        ...(projectId ? { project_id: projectId } : {}),
      });
      rememberDefaultTitle(created.conversation.id, named === undefined ? title : null);
      const session = created.conversation;
      localSessions.current.add(session.id);
      state.scope(session.id);
      setConversations(rows => [session, ...rows.filter(c => c.id !== session.id)]);
      conversationRef.current = session; setConversation(session); setAgentSel(agentKey(session.face_id));
      focusMessage();
      await openConversation(session.id);
      if (conversationRef.current?.id === session.id) focusMessage();
      state.scope(created.conversation.id).setConfirmation(`New session started with ${agent.name}.`);
      return true;
    } catch (e) {
      const typed = toPortalError(e);
      setWindowError(typed);
      if (isTransportFault(typed)) { setLink('dead'); endLiveTurns(typed.code, typed.detail); }
      return false;
    } finally {
      setBusyLabel('');
    }
  }

  const refreshLedger = useCallback(async () => {
    const readIdentity = ownerIdentity.current;
    setCalendarError(null);
    try {
      if (supportsV2(catalog)) {
        const rows: Run[] = [], seen = new Set<string>(); let cursor: string | undefined;
        do {
          const page = await client.runsListV2(cursor);
          if (page.source !== 'server') throw new Error('Expected authorized server run summaries.');
          rows.push(...page.items); cursor = page.next_cursor || undefined;
          if (cursor && seen.has(cursor)) throw new Error('The server repeated a runs cursor.');
          if (cursor) seen.add(cursor);
        } while (cursor);
        if (readIdentity !== ownerIdentity.current) return;
        setRuns(prior => [...new Map([...prior, ...rows].map(row => [row.id, row])).values()]);
        setLedger(rows.map(row => ({ run_id: row.id, team: row.team, task_excerpt: row.task_excerpt,
          started_at: row.created_at ?? '', last_status: row.status, last_checked_at: '', receipts: [], source: 'server' as const })));
      } else setLedger((await client.runsList(50, 0)).items);
    } catch (e) {
      if (readIdentity === ownerIdentity.current) setCalendarError(toPortalError(e));
    }
  }, [client, catalog]);

  useEffect(() => { if (view === 'tasks' && catalog && !desk?.has('today')) void refreshLedger(); }, [view,catalog,refreshLedger,desk]);
  useEffect(() => { if (conversation?.id && supportsV2(catalog)) void refreshLedger(); }, [conversation?.id, catalog, refreshLedger]);

  const runScope = JSON.stringify([hello?.identity.gateway, hello?.identity.sub, hello?.identity.may_touch, hello?.identity.may_not_touch]);
  const workflows = useMemo(() => new WorkflowStore(client,runScope),[client,runScope]);
  workflowRef.current = workflows;
  const workflowOperations = hello?.operations ?? catalog?.capabilities.operations ?? {};
  const canReadEarlier = workflowOperations['workflows.proposals']?.include_expired === true;
  const againCapability = workflowOperations['workflows.propose_again'];
  workflows.proposeAgainAdvertised = !!againCapability && againCapability.available !== false && againCapability.implemented !== false;
  workflows.includeExpired = canReadEarlier || workflows.proposeAgainAdvertised;
  workflows.proposalsAdvertised = !!workflowOperations['workflows.proposals'];
  workflows.refreshHistory = async run => {
    const ids = new Set([...(run.origin_conversation_id ? [run.origin_conversation_id] : []), ...run.stages.flatMap(s => s.conversation_id && state.records.has(s.conversation_id) ? [s.conversation_id] : [])]);
    for (const id of ids) {
      const page = await client.messagesMore(id,null);
      if (workflowRef.current !== workflows) return;
      const scoped = bind(id); scoped.setMessages(prior => mergeMessages(prior,page.items));
      const stage = run.stages.find(s => s.conversation_id === id && s.request_id === scoped.turnRef.current.stream?.request_id);
      if (stage && ['succeeded','failed','blocked','stopped','expired','unknown'].includes(stage.state) && scoped.turnRef.current.stream) {
        scoped.apply({type:'terminal',request_id:stage.request_id!,kind:stage.state === 'succeeded' ? 'complete' : 'error',code:stage.state === 'succeeded' ? null : stage.state,detail:null});
        if (page.items.some(m => m.role === 'assistant' && m.content.trim() === scoped.turnRef.current.terminal?.partial.trim())) scoped.apply({type:'turn_in_transcript'});
      }
    }
  };
  const workflowVersion = useWorkflows(workflows);
  useEffect(() => {
    if (desk?.online) return desk.followProposals(workflows);
  }, [desk, desk?.online, workflows, hello, link, linkDown]);
  const workflowEnabled = Object.keys(hello?.operations ?? catalog?.capabilities.operations ?? {}).some(op => op.startsWith('workflows.')) || workflows.proposals.size > 0 || workflows.summaries.size > 0;
  useEffect(() => { workflows.activate(); return () => workflows.dispose(); },[workflows]);
  useEffect(() => {
    if (!workflowEnabled || link !== 'ready' || linkDown) return;
    const refresh = () => { if (!document.hidden) void workflows.discover().catch(() => {}); };
    refresh();
    const timer = window.setInterval(refresh,10000);
    return ()=>window.clearInterval(timer);
  },[workflows,workflowEnabled,link,linkDown,workflows.proposalsAdvertised,workflows.includeExpired,view==='needs']);
  useEffect(() => { if (link !== 'ready') return; const focus = () => { void workflows.refreshProposals(); }; window.addEventListener('focus',focus); return () => window.removeEventListener('focus',focus); },[workflows,link]);

  const builderPending = useCallback((id: string, ids: string[], error = '') => {
    setBuilderReadErrors(prior => prior[id] === error ? prior : {...prior,[id]:error});
    const scoped = state.scope(id);
    if (!error && JSON.stringify(scoped.builderApprovals) !== JSON.stringify(ids)) scoped.setBuilderApprovals(ids);
    if (!error) scoped.setBuilderWaiting(ids.length > 0);
  }, []);

  const listDrawer=overlay || !!document.documentElement.clientWidth && desktop.available-desktop.size('list')<640;
  // With nothing chosen, a closed drawer would leave an empty window.
  const blank=listDrawer && view==='chat' && agentSel===null && !conversation;
  const listOpen = listDrawer && look.wide.list.open==='auto' ? blank ? 'open' : 'closed' : look.wide.list.open;
  // Only an explicit request for steps in Activity opens it during work.
  const visibleActivity = wakeTurn?.activity ?? activity;
  const showPanelSteps = ['panel','both'].includes(look.thread.activity) &&
    visibleActivity.some(row=>row.tool!=='model_wait');
  const inspectorOpen = showPanelSteps ? 'open' : look.wide.inspector.open;
  const { collapsed: folded, toggle: toggleFolded } = usePanelCollapse(
    JSON.stringify([hello?.identity.gateway, hello?.identity.sub]), overlay,
    listOpen, inspectorOpen, true, blank, showPanelSteps, false);

  // The working window: a page beside its chat, over it in a small window, or over the Library.
  const pageHost = useRef({ client, desk, sees: (_: string): boolean => false });
  const [windows] = useState(() => new PageWindows({ invoke, get client() { return pageHost.current.client; }, desk: () => pageHost.current.desk,
    sees: spot => pageHost.current.sees(spot), opens: () => looks.get().look.window.open as 'auto' | 'open' | 'closed' }));
  useWindows(windows);
  usePageEvents(windows);
  // A page held Bob up and he had to start over: back to where the person was.
  const hung = useRef(windows.lines.find(l => l.kind === 'stopped'));
  useEffect(() => {
    if (!hello || !hung.current) return;
    const { spot, at = spot === LIBRARY ? { view: LIBRARY } : { view: 'chat', chat: spot } } = hung.current;
    hung.current = undefined;
    if (at.view === 'chat') { if (at.chat) void openNeed(at.chat); }
    // These two show a piece of work that is not remembered.
    else if (at.view !== 'work-run' && at.view !== 'workspace') setView(at.view as View);
  }, [hello]);
  useEffect(() => windows.looksAt(view, conversation?.id), [windows, view, conversation?.id]);
  useEffect(() => windows.setAway(linkDown), [windows, linkDown]);
  const pageRoom = usePageRoom();
  const pageSpot = view === 'library' ? LIBRARY : view === 'chat' ? conversation?.id : undefined;
  const pane = pageSpot ? windows.pane(pageSpot) : undefined;
  const pageCovers = view === 'library' || pageRoom.covers;
  const page = pane && pane.state !== 'waiting' && !(pane.tucked && pageCovers) ? pane : undefined;
  const beside = !!page && !pageCovers;
  pageHost.current = { client, desk, sees: spot => {
    if (conversationRef.current?.id !== spot) return false;
    // The chat can also stand small beside another view.
    if (view !== 'chat') {
      if (!document.getElementById('composer')?.getClientRects().length) return false;
      setPanel(null); setView('chat');
    }
    return true;
  } };
  useEffect(() => { if (pane?.state === 'waiting' && look.window.open !== 'closed') windows.reveal(pane); }, [pane?.n, pane?.state, look.window.open]);
  useEffect(() => { windows.libraryChanged(); }, [desk?.store.snapshot.library]);
  // Beside a page the side panels only open over it, and only for this visit.
  const [overPage, showOverPage] = useState<'left' | 'right'>();
  useEffect(() => showOverPage(undefined), [beside, conversation?.id]);
  const collapsed = beside ? { left: pageRoom.keepsList ? folded.left : overPage !== 'left', right: overPage !== 'right' } : folded;
  function togglePanel(side: 'left' | 'right') {
    if (beside && (side === 'right' || !pageRoom.keepsList)) showOverPage(prior => prior === side ? undefined : side);
    else toggleFolded(side);
  }
  const openPage = (target: Target, name?: string) => {
    let spot = view === 'library' ? LIBRARY : conversationRef.current?.id;
    if (!spot) { targetLibrary(target.kind === 'app' ? target.id : undefined); spot = LIBRARY; }
    if (spot === LIBRARY && view !== 'library') setView('library');
    else if (spot !== LIBRARY && view !== 'chat') { setPanel(null); setView('chat'); }
    windows.open(target, spot, name);
  };
  const pageOwner = useRef('');
  useEffect(() => {
    if (!hello) return;
    const owner = JSON.stringify([hello.identity.gateway, hello.identity.sub]);
    if (pageOwner.current && pageOwner.current !== owner) windows.reset();
    pageOwner.current = owner;
  }, [hello, windows]);

  const { opened: openedAgents, toggle: toggleAgent } = useAgentConversations(JSON.stringify([hello?.identity.gateway, hello?.identity.sub]));
  const activityVisible = view !== 'chat' || !collapsed.right || !!panel;
  // An effective server/project pin wins. Runtime status identifies the lane default;
  // the catalog alone does not declare which backend is the default.
  const projectBackend = conversation?.project_id
    ? projectDefault?.id === conversation.project_id ? projectDefault.default_backend ?? modelStatus?.default_backend : null
    : modelStatus?.default_backend;
  const defaultBackend = pins?.backend ?? conversation?.backend ?? projectBackend;
  const defaultModel = pins?.model ?? conversation?.model
    ?? (defaultBackend === 'openai_codex' ? modelStatus?.chatgpt?.selected_model : null)
    ?? catalog?.backends.find(row => row.id === defaultBackend)?.model
    ?? (() => { const rows = catalog?.models.filter(row => row.backend === defaultBackend && row.model) ?? []; return rows.length === 1 ? rows[0].model : null; })();
  const defaultModelName = defaultModel ? (defaultBackend ? modelName({backend: defaultBackend, model: defaultModel}, catalog) : defaultModel) : null;
  const legacyModelLabel = pin ? modelName(pin, catalog) : defaultModelName ? defaultModelName + ' (default)' : catalog && !catalog.models.length && !catalog.backends.length ? 'No model set up' : 'Default model';
  const pcScope = JSON.stringify(hello?.identity);
  const { queue: pcQueue, refresh: refreshPc, error: pcReadError, checkedAt: pcCheckedAt } = usePcQueue(invoke, pcScope);
  const pcNow = usePcApprovalClock(pcQueue);
  const [stoppingPc, setStoppingPc] = useState(false);
  const repair = useRepairStatus(invoke);
  // Attention never changes the owner's panel visibility choice.
  const stuck = isStuck(repair.status);
  const wedged = isWedged(repair.status);
  const pendingPc = pcQueue.requests.filter(c => !c.running && c.request.expires_at * 1000 > pcNow && !pcQueue.outcomes[c.request.id]);
  const runningPhonePc = pcQueue.requests.filter(c => c.running && c.phone_approval && !pcQueue.outcomes[c.request.id]);
  const workflowPcIds = new Set([...workflows.seenWaits.values()].filter(w => w.kind === 'pc').map(w => w.record_id));
  const pcHere = pendingPc.filter(c => c.request.conversation_id === conversation?.id && !workflowPcIds.has(c.request.id));
  // A terminal closes this turn's inline prompts even before the next native poll.
  const inlinePc = [
    // A reply that ended while its question still waits (parked) keeps the card.
    ...(terminalHere && terminalHere.kind !== 'complete' && !live && !pendingHere ? [] : pcHere),
    ...runningPhonePc.filter(c => c.request.conversation_id === conversation?.id),
  ];
  const inlinePcWaiting = inlinePc.some(card => !card.running);
  const inlinePcKey = JSON.stringify(inlinePc.map(c => c.request.id));
  useEffect(() => {
    if (scroller.current) followEnd(scroller.current);
  }, [inlinePcKey]);
  useEffect(() => {
    for (const id of Object.keys(pcQueue.outcomes)) workflows.settleRecord('pc',id,'answered');
    for (const card of pcQueue.requests) {
      if (card.running) workflows.settleRecord('pc',card.request.id,'answered',card.request.conversation_id);
      else for (const wait of workflows.seenWaits.values()) if (wait.kind === 'pc' && wait.state === 'open' &&
        wait.record_id === card.request.id && wait.conversation_id === card.request.conversation_id) {
        workflows.setWaitDeadline(wait.wait_id,card.request.expires_at * 1000);
      }
    }
  }, [pcQueue,workflows,workflows.snapshot()]);
  function approvalCount(id: string) {
    const record = state.records.get(id);
    const builder = record?.builderApprovals ?? [];
    const generic = Object.keys(record?.approvalFrames ?? {}).filter(id => !builder.includes(id));
    return Math.max(approvalCounts[id] ?? 0, generic.length) + (builder.length || (record?.builderWaiting ? 1 : 0));
  }
  const attention = pendingPc.length + [...state.records.values()].reduce((sum, r) => sum + r.questions.length, 0) + [...new Set([...conversations.map(c => c.id), ...state.records.keys(), ...Object.keys(approvalCounts)])].reduce((sum, id) => sum + approvalCount(id), 0) + (stuck ? 1 : 0);
  const pcTrail = JSON.stringify(Object.entries(pcQueue.outcomes).filter(([, r]) => r.conversation_id === conversation?.id));
  const activityScroll = useActivityScroll(activityVisible && !panel, conversation?.id, activity, pcTrail);
  const workspaceBinding = useCallback((projectId: string | null, receipt?: WorkspaceReceipt | null) => {
    const id = conversation?.id;
    if (!id) return;
    setConversation(prior => prior?.id === id && prior.project_id !== projectId ? { ...prior, project_id: projectId } : prior);
    setConversations(prior => prior.some(c => c.id === id && c.project_id !== projectId) ? prior.map(c => c.id === id ? { ...c, project_id: projectId } : c) : prior);
    if (receipt?.conversation_id === id && receipt.project_id === projectId && receipt.status === 'completed' && receipt.receipt?.kind === 'workspace') {
      setWorkspaceReceipt(prior => JSON.stringify(prior) === JSON.stringify(receipt) ? prior : receipt);
    }
  }, [conversation?.id]);

  // A calendar agent task started by the owner pressing Run now: a real team run.
  async function runEntry(entry: CalEntry, date: string): Promise<string | null> {
    if (!entry.agent) return null;
    const operation = `calendar:${entry.id}:${date}`;
    try {
      let result: { run: Run };
      if (supportsV2(catalog)) {
        const reason = executionReason(catalog);
        if (reason) throw new Error(reason);
        let payload = pendingMutation<RunDraft>(runScope, operation);
        if (!payload) {
          const team = (await allTeams(client)).find(t => t.id === entry.agent!.team);
          if (!team) throw new Error('This calendar team is not saved on the server.');
          const proposedBudget = checkedBudget(entry.agent.max_calls, entry.agent.budget?.wall_mode ?? 'follow_budget', entry.agent.budget ? entry.agent.budget.wall_seconds : budgetWallSeconds(entry.agent.max_calls));
          if (team.topology === LOOP) {
            setRunsSeed({ team: team.id, task: entry.agent.task, budget: proposedBudget, at: Date.now() });
            setPanel('runs'); windowNotice('Review what done looks like before starting this loop run.');
            return null;
          }
          payload = { contract_version: 2 as const, team: team.id, team_revision: team.revision, task: entry.agent.task,
            budget: proposedBudget };
        }
        const dispatch = (draft: RunDraft) => client.runsStartV2({ ...draft, request_key: mutationKey(runScope, operation, draft) });
        try {
          if (greater(payload.budget.start_calls, 200) && ownerEligible(hello?.identity, catalog)) result = await ownerAction.approveStart(payload, runScope, operation, dispatch);
          else result = await dispatch(payload);
        } catch (e) {
          if (toPortalError(e).code !== 'confirmation_required' || !ownerEligible(hello?.identity, catalog)) throw e;
          mutationDone(runScope, operation);
          result = await ownerAction.approveStart(payload, runScope, operation, dispatch);
        }
      } else {
        if (greater(entry.agent.max_calls, 4)) throw new Error('Update Bob on the server for this budget. It will not be reduced to four calls.');
        result = await client.runsStart({
        team: entry.agent.team,
        task: entry.agent.task,
        max_model_calls: Number(entry.agent.max_calls),
        max_seconds: 900,
        });
      }
      mutationDone(runScope, operation); approvalDone(runScope, operation);
      setRuns((prior) => [result.run, ...prior.filter((row) => row.id !== result.run.id)]);
      void refreshLedger();
      return result.run.id;
    } catch (e) {
      const typed = toPortalError(e);
      if (executionRefused(typed.code)) mutationDone(runScope, operation);
      setCalendarError(typed);
      return null;
    }
  }

  // Teams are set up by talking to an agent, not by filling a form.
  const [reveal, revealChat] = useState(0);
  async function teamSetup() {
    if (!supportsV2(catalog)) {
      setNotice('Update Bob to save teams. You can still see earlier work in Run history.');
      return;
    }
    if (navLocked) {
      setNotice('A turn is still running; let it finish before starting team setup.');
      return;
    }
    const agent = selectedAgent ?? agents.find((row) => row.key === '') ?? agents[0];
    if (!agent) return;
    setPanel(null);
    if (!(await newSession(agent, 'Team setup'))) return;
    state.scope(conversationRef.current?.id ?? '').setInput(
      [
        'Help me set up a team of agents. Ask only for missing task or evidence details, one question at a time.',
        'Propose the roles, available bindings, acceptance criteria and fitting starting budget yourself; I can tweak them.',
        'Use the server configured palette; never invent providers or team names. Saving never starts a run.',
        'When ready, include a fenced bob-team-proposal JSON block with definition, expected_revision (null for new), task and budget. Preserve original source IDs in optional evidence_ids and output criteria in acceptance.',
        'definition: {schema_version:1,id:<new slug>,state:"saved",topology:<supported topology>,roles:{manager:<configured binding id>,worker:<binding id>,critic:<binding id>},review_independence:"same_model"}. Missing bindings may be null; these save as blocked.',
        `Available topologies: ${catalog?.capabilities.execution_v2?.topologies?.join(', ') || 'four-step-readonly/v1 (loop unavailable; update Bob on the server)'}. Propose agent-loop/v1 for multi-part work when available, four-step-readonly/v1 for a quick reviewed answer. The user can switch.`,
        'For a loop, draft acceptance:{criteria:[{id:"answer",required:true,output_kind:"answer",checks:{min_length:200,max_length:2000,required_sections:["Conclusion"],require_citations:true}}]}. Tailor rows and bounds to the actual task. At least one required row. Kinds: answer, report, proposal, json. Cite only supplied evidence IDs.',
        `Configured execution binding ids: ${(catalog?.capabilities.execution_models ?? []).map(m => `${m.id} (${m.reason ?? 'server checks eligibility on save'})`).join(', ') || 'unavailable; leave unresolved'}.`,
        'budget: {start_calls:<10/50/100/200 or fitting custom integer>,wall_mode:"fixed"|"follow_budget"|"none",wall_seconds:<positive integer or null only for none>}. Propose a fitting starting level and time; I can tweak before Start.',
        'Budget guidance: 10 for small bounded work, 50 for several deliverables, 100 for moderate work, 200 for larger work. Do not always choose 10. Follow-budget timing uses 360 seconds per call.',
        'Summarize the team and propose calendar entries; schedules stay manual.',
        '',
        'Goal: ',
      ].join('\n'),
    );
    state.scope(conversationRef.current?.id ?? '').setNotice(`Team setup with ${agent.name}: finish the goal line and press Send.`);
    revealChat(n => n+1);
    requestAnimationFrame(() => (document.getElementById('composer') as HTMLTextAreaElement | null)?.focus());
  }

  // Projects: the PM is the agent in the right column; agent teams are the workers.
  function pmAgent(): AgentThread | undefined {
    return selectedAgent ?? agents.find((row) => row.key === '') ?? agents[0];
  }

  const PM_ROLE =
    'You are my project manager (PM). Agent teams do the work; you plan it with me, split it into pieces a team can take, and keep the board honest. ' +
    'Use the server teams list and its runnable or blocked reasons. You cannot move cards or start runs yourself: tell me what to move or start.';

  /** The card click is the send; model-supplied actions are otherwise inert. */
  async function startHandoff(action: Extract<BobAction, { type: 'handoff' }>, id: string, managed: boolean) {
    if (managedDispatchBusy.current || busyLabel) throw new Error('A dispatch is already being prepared.');
    const agent = agents.find(row => row.face_id === action.agent && row.allowed);
    const origin = conversationRef.current;
    if (!agent || !origin) throw new Error('Session unavailable.');
    if (!managed) {
      if (!(await newSession(agent, action.title))) throw new Error('Session unavailable.');
      setView('chat'); setPanel(null); state.scope(conversationRef.current?.id ?? '').setInput(action.brief);
      state.scope(conversationRef.current?.id ?? '').setNotice(`Ready for ${agent.name}: check the request and press Send.`);
      return;
    }
    const originFace = managedOrigin(origin.face_id);
    if (managedRef.current.some(r => r.id === id)) return;
    managedDispatchBusy.current = true;
    let targetId: string | null = null;
    let targetReserved = false;
    try {
      const opened = action.session ? await client.conversationOpen(action.session, 100) : null;
      if (opened && opened.conversation.face_id !== action.agent) throw new Error('Session belongs to another agent.');
      const session = opened?.conversation ?? (await client.conversationNew({ title: action.title, face_id: action.agent })).conversation;
      if (!opened) localSessions.current.add(session.id);
      targetId = session.id;
      const { setMessages, setActivity, setQuestion, sendMark, apply } = bind(session.id);
      const target = state.scope(session.id);
      if (target.turn.stream || target.turn.pending || target.sending || target.fault?.sent) throw new Error('This agent session already has a turn or an unknown send outcome.');
      target.setSending(true); targetReserved = true;
      const history = sortAsc(opened?.messages ?? []);
      setMessages(history); target.setFace(action.agent);
      const run: ManagedRun = { id, origin: origin.id, originFace, agent: action.agent, name: agent.name, title: action.title, session,
        request: chats ? crypto.randomUUID() : '', brief: action.brief, before: history.map(m => m.id), state: 'working', content: '', rows: history, activity: [], report: 'pending' };
      saveManaged(rows => [...rows, run]);
      setConversations(rows => [session, ...rows.filter(c => c.id !== session.id)]);
      setView('chat'); setPanel(null); setActivity([]); setQuestion(null);
      const mark: SendMark = { conversation_id: session.id, count: history.length, last_id: history.length ? history[history.length - 1].id : null, text: action.brief };
      sendMark.current = mark;
      if (chats) {
        setAgentRuns(rows => [{id:run.request,agent:agent.name,faceId:agent.key,session:session.title,started:Date.now(),
          ended:null,state:'working' as const,rows:[],tail:''}, ...rows].slice(0,6));
        chats.send({conversation_id:session.id,request_id:run.request,face_id:action.agent,content:action.brief});
        return;
      }
      apply({ type: 'send', conversation_id: session.id, text: action.brief, pin: null });
      const accepted = await client.send({ conversation_id: session.id, face_id: action.agent, content: action.brief });
      if (!alive.current) return;
      marksByRequest.current.set(accepted.request_id, mark);
      saveManaged(rows => rows.map(r => r.id === id ? { ...r, request: accepted.request_id } : r));
      apply({ type: 'accepted', request_id: accepted.request_id });
      const running = target.turnRef.current.stream?.request_id === accepted.request_id;
      setAgentRuns(rows => [{ id: accepted.request_id, agent: agent.name, faceId:agent.key, session: session.title, started: Date.now(), ended: running ? null : Date.now(), state: running ? 'working' as const : 'error' as const, rows: [], tail: '' }, ...rows].slice(0, 6));
    } catch (e) {
      if (targetId && managedRef.current.some(r => r.id === id)) applyTo(targetId, { type: 'refused' });
      saveManaged(rows => rows.map(r => r.id === id ? { ...r, state: 'interrupted' } : r));
      const typed = toPortalError(e);
      const run = managedRef.current.find(r => r.id === id);
      if (run && (isRateLimited(typed) || conversationLimit(typed))) {
        state.scope(run.session.id).setError(isRateLimited(typed) ? null : { ...typed, detail: CONVERSATION_LIMIT_LINE });
        if (isRateLimited(typed)) state.scope(run.session.id).setNotice(RATE_LIMIT_SEND_LINE);
        state.scope(run.session.id).setInput(prior => prior || action.brief);
      }
      if (run && isTransportFault(typed)) {
        setLink('dead'); endLiveTurns(typed.code, typed.detail);
        state.scope(run.session.id).setFault({ ...typed, sent: true, text: action.brief, conversation_id: run.session.id });
      }
      throw e;
    } finally { managedDispatchBusy.current = false; if (alive.current && targetId && targetReserved) state.scope(targetId).setSending(false); }
  }

  async function sendManagedReport(id: string) {
    const run = managedRef.current.find(r => r.id === id);
    if (!run || run.report === 'sent' || run.report === 'sending' || managedDispatchBusy.current) return;
    const { turnRef, sending, fault, setSending, setMessages, sendMark, apply, setFault, setError } = bind(run.origin);
    if (inFlight(turnRef.current) || turnRef.current.pending || sending || fault?.sent) return;
    autoReports.current.delete(id);
    managedDispatchBusy.current = true;
    // Persist the in-progress receipt before any async work or network send.
    saveManaged(rows => rows.map(r => r.id === id ? { ...r, report: 'sending' } : r));
    setSending(true);
    let dispatched = false;
    try {
      const agentHistory = await client.conversationOpen(run.session.id, 100);
      if (!alive.current) return;
      const rows = sortAsc(agentHistory.messages);
      const completed = { ...run, rows };
      const text = run.reportText ?? managedReport({ ...completed, content: managedFinal(rows, run) });
      const assistant = await client.conversationOpen(run.origin, 100);
      if (!alive.current) return;
      const originFace = managedOrigin(assistant.conversation.face_id);
      if (originFace !== (run.originFace ?? 'assistant')) throw new Error('Report destination agent changed.');
      const receipt = run.report === 'uncertain' ? inspectUnknownSend(sortAsc(assistant.messages), run.reportMark, text, run.origin) : null;
      if (receipt?.state === 'stored_unanswered' || receipt?.state === 'answered') {
        saveManaged(all => all.map(r => r.id === id ? { ...completed, report: 'sent', reportText: text } : r));
        return;
      }
      if (run.report === 'uncertain') throw new Error('Report delivery is uncertain. Inspect the originating conversation history before sending another report.');
      saveManaged(all => all.map(r => r.id === id ? { ...completed, report: 'sending', reportText: text } : r));
      // Deliver on the originating conversation's own carrier without moving the open conversation.
      setMessages(prior => mergeMessages(prior, assistant.messages));
      if (!alive.current) return;
      const ordered = sortAsc(assistant.messages);
      const mark: SendMark = { conversation_id: run.origin, count: ordered.length, last_id: ordered.length ? ordered[ordered.length - 1].id : null, text };
      saveManaged(all => all.map(r => r.id === id ? { ...r, reportMark: mark, reportDispatched: true } : r));
      sendMark.current = mark;
      if (chats) {
        const rid = crypto.randomUUID();
        const accepted = await client.send({conversation_id:run.origin,request_id:rid,when_busy:'queue',face_id:originFace,content:text});
        if (accepted.accepted) saveManaged(all => all.map(r => r.id === id ? {...r,report:'sent'} : r));
        return;
      }
      apply({ type: 'send', conversation_id: run.origin, text, pin: null });
      dispatched = true;
      const accepted = await client.send({ conversation_id: run.origin, face_id: originFace, content: text });
      if (!alive.current) return;
      marksByRequest.current.set(accepted.request_id, mark);
      apply({ type: 'accepted', request_id: accepted.request_id });
      saveManaged(all => all.map(r => r.id === id ? { ...r, report: 'sent' } : r));
    } catch (e) {
      if (!alive.current) return;
      apply({ type: 'refused' });
      saveManaged(rows => rows.map(r => r.id === id ? { ...r, report: isRateLimited(toPortalError(e)) ? 'pending' : dispatched || run.report === 'uncertain' ? 'uncertain' : 'pending' } : r));
      const typed = toPortalError(e);
      if (dispatched && isTransportFault(typed)) {
        setLink('dead'); endLiveTurns(typed.code, typed.detail);
        setFault({ ...typed, sent: true, text: managedRef.current.find(r => r.id === id)?.reportText, conversation_id: run.origin });
      }
      setError(isRateLimited(typed) ? null : typed);
      if (isRateLimited(typed)) { state.scope(run.origin).setNotice(RATE_LIMIT_SEND_LINE); state.scope(run.origin).setInput(prior => prior || managedRef.current.find(r => r.id === id)?.reportText || ''); }
    } finally { managedDispatchBusy.current = false; if (alive.current) setSending(false); }
  }
  const sendManagedReportRef = useRef(sendManagedReport);
  sendManagedReportRef.current = sendManagedReport;
  useEffect(() => {
    if (link !== 'ready') return;
    const id = [...autoReports.current].find(id => {
      const run = managedRef.current.find(r => r.id === id);
      if (!run) return false;
      const target = state.scope(run.origin);
      return !target.turn.stream && !target.turn.pending && !target.sending && !target.fault?.sent;
    });
    if (id) void sendManagedReportRef.current(id);
  });

  async function startSession(title: string, text: string, projectId?: string) {
    if (navLocked) {
      setNotice('A turn is still running; let it finish before starting another session.');
      return;
    }
    const agent = pmAgent();
    if (!agent) return;
    if (!(await newSession(agent, title.slice(0, 120), projectId))) return;
    state.scope(conversationRef.current?.id ?? '').setInput(text.slice(0, 60000));
    state.scope(conversationRef.current?.id ?? '').setNotice(`Ready for ${agent.name}: check the request and press Send.`);
    revealChat(n => n+1);
    requestAnimationFrame(() => (document.getElementById('composer') as HTMLTextAreaElement | null)?.focus());
  }

  function startPm(title: string, body: string, projectId?: string) {
    return startSession(title, `${PM_ROLE}\n\n${body}`, projectId);
  }

  // Library: plan a new app with the PM, hand an app to an agent, or send a sketch.
  function planApp(app: LibraryApp, idea: string) {
    void startPm(
      `PM · ${app.name}`,
      [
        `We are planning a new ${app.kind} called “${app.name}”. Ask me questions one at a time to shape it, then propose:`,
        'what it does, its parts, which agent team builds which part, the first milestone, and what you need from me.',
        'If it helps, describe the workflow as numbered steps I can sketch in the Workflow builder.',
        '',
        `Idea: ${idea || '(not written yet — ask me)'}`,
      ].join('\n'),
      app.project_id ?? undefined,
    );
  }

  function askAboutApp(app: LibraryApp, mode: AppAsk) {
    const ask =
      mode === 'drive'
        ? 'Help me use this. Ask what I want to get done with it, then tell me the steps or the team run that would do it.'
        : mode === 'manage'
          ? 'Help me manage this: is it healthy and up to date, what should be documented, improved or retired? Propose concrete next actions.'
          : 'Something is wrong with this. Ask me what I am seeing, then work out the likely cause and a fix or a plan to fix it.';
    const facts = [
      `${app.kind}: ${app.name} (${app.status})`,
      mode === 'fix' && (app.url ? `Opens in Bob's window: ${app.url}` : app.launch === 'open_result' && "Opens as a page in Bob's window, with its buttons and scripts working."),
      app.summary && `Summary: ${app.summary}`,
      !desk?.has('library.list') && app.command && `Launch command: ${app.command}`,
      !desk?.has('library.list') && app.folder && `Folder: ${app.folder}`,
      !desk?.has('library.list') && `Launched ${app.launches} time(s)${app.last_launched ? `, last ${app.last_launched}` : ''}`,
    ]
      .filter(Boolean)
      .join('\n');
    void startSession(`App · ${app.name}`, `${ask}\n\n${facts}`, app.project_id ?? undefined);
  }

  // The text of an error comes from the page. It goes to Bob only when the person sends it.
  const fixPage: PageWindowProps['fix'] = ({ name, spot, errors, target }) => {
    const text = [`Something does not work on “${name}”. Please find out why and fix it.`,
      errors.length && 'This is what the page reported:\n' + errors.slice(0, 5).map(e => '> ' + e.replace(/\s+/g, ' ')).join('\n')].filter(Boolean).join('\n\n');
    windows.setFull(false);
    if (spot === LIBRARY) {
      void startSession('App · ' + name, text, desk?.store.snapshot.library.find(a => target?.kind === 'app' && a.id === target.id)?.project_id ?? undefined);
      return;
    }
    draftInto(spot, text);
  };
  function draftInto(spot: string, text: string) {
    const there = windows.pane(spot);
    if (there && pageRoom.covers) windows.update(there, { tucked: true });
    state.scope(spot).setInput(prior => [prior, text].filter(Boolean).join('\n\n'));
    if (conversationRef.current?.id === spot && view === 'chat') focusMessage();
    else void openNeed(spot).then(focusMessage);
  }
  const pageProject = (target: Target) => target.kind === 'project' ? conversations.find(c => c.id === target.conversation)?.project_id : undefined;
  const inLibrary: PageWindowProps['inLibrary'] = ({ target, site }) => {
    const rows = desk?.has('library.list') ? desk.store.snapshot.library : undefined;
    if (!rows || target.kind === 'app' || site && !desk!.keepsAddresses) return 'no';
    const project = pageProject(target);
    if (site ? rows.some(a => a.url === site.home) : project && rows.some(a => a.project_id === project && a.opens === 'anywhere')) return 'yes';
    return target.kind === 'file' || desk!.can('library.create') && (site || project) ? 'can' : 'no';
  };
  const toLibrary: PageWindowProps['toLibrary'] = async there => {
    const { target, site, name, spot } = there, project = pageProject(target);
    if (target.kind === 'file') { draftInto(spot, `Please put the page ${target.path} from this PC in my Library, so that I can open it anywhere.`); return; }
    try {
      if (site) {
        const title = windows.state(there).title.trim().slice(0, 60) || name;
        if (await desk!.saveApp({ ...newApp(title), status: 'ready', url: site.home })) windows.update(there, { hint: title + ' is in your Library.' });
      } else if (project) {
        await desk!.libraryAdapter(libraryStore).saveResult!(project);
        await desk!.refresh();
        const app = desk!.store.snapshot.library.find(a => a.project_id === project);
        if (app) windows.moveToLibrary(there, app.id);
      }
    } catch (e) { windows.update(there, { hint: portalMessage(e) }); }
  };

  function sendSketch(sketch: Sketch, app: LibraryApp | null) {
    const text=[
      'Please turn this sketch into a complete workflow/v1 definition for me to review. Ask about anything unclear. Include a changes summary and the full definition in a JSON code block.',
      'If it has a saved user definition, return {"definition_ref":{"id":"the saved id","revision":"the saved revision"},"definition":{...}} so I can review and save a new revision. For a premade, propose a new definition without definition_ref. Do not save, propose a run or start work.',
      ...(app ? [`It is for: ${app.name}${app.summary ? ` — ${app.summary}` : ''}`] : []),sketchText(sketch),
    ].join('\n\n');
    void (async()=>{
      const assistant=agents.find(row=>row.face_id==='assistant');
      if(!assistant){setNotice('Connect an Assistant before sending this sketch.');return;}
      if(conversationRef.current?.face_id !== 'assistant' && !(await newSession(assistant,`Sketch · ${sketch.name}`,app?.project_id ?? undefined)))return;
      const target=state.scope(conversationRef.current?.id ?? '');target.setInput([target.input,text].filter(Boolean).join('\n\n'));setView('chat');setNotice('The sketch is ready in the Assistant draft. Review it and press Send.');
    })();
  }

  function pickUpProject(project: Project) {
    void startPm(
      `PM · ${project.name}`,
      [
        `Let's pick up the project “${project.name}”. Summarise where it stands, propose the next step,`,
        'split it into work an agent team can take, say which team and how many model calls it needs, and tell me what you need from me.',
        '',
        `Summary: ${project.description || '(none yet — propose one)'}`,
        `Instructions for the agents: ${project.instructions || '(none)'}`,
        `Sessions so far: ${project.conversation_count}`,
        ...(project.priority ? [`Priority: ${project.priority}`] : []),
      ].join('\n'),
      project.id,
    );
  }

  function askPmAboutBoard(summary: string) {
    void startPm(
      'PM · board review',
      `Here is my project board. What should we focus on next? Suggest card moves and which team should take what. Keep it short.\n\n${summary}`,
    );
  }

  // Memory hand-off: picked memories go to the agent on the right to talk about or manage.
  async function askAboutMemory(items: MemItem[], mode: MemoryAsk) {
    if (!items.length) return;
    if (navLocked) {
      setNotice('A turn is still running; let it finish before handing memories over.');
      return;
    }
    const agent = pmAgent();
    if (!agent) return;
    const name = items.length === 1 ? items[0].title : `${items.length} memories`;
    if (!(await newSession(agent, `Memory · ${name}`.slice(0, 120)))) return;
    const ask =
      mode === 'manage'
        ? 'Help me manage these memories. For each: is it still true, a duplicate, test data, or worth merging or rewriting? ' +
          'Propose exact changes. You cannot edit central memory directly yet, so give me the replacement text to save and say which ones to retire.'
        : "Let's talk about these memories. What do they tell you, how do they connect, and what is missing?";
    const body = items
      .map((item) => `### ${item.title}\nsource: ${item.source_id} (${item.kind}${item.flags.length ? `; flags: ${item.flags.join(', ')}` : ''})\n${item.excerpt}`)
      .join('\n\n');
    state.scope(conversationRef.current?.id ?? '').setInput(`${ask}\n\n${body}`.slice(0, 60000));
    state.scope(conversationRef.current?.id ?? '').setNotice(`Ready for ${agent.name}: review the request and press Send.`);
    revealChat(n => n+1);
    requestAnimationFrame(() => (document.getElementById('composer') as HTMLTextAreaElement | null)?.focus());
  }

  const [waitingOpen,showWaiting] = useState(false);
  const wantsFocus = useRef(false);
  useEffect(()=>{
    if (!wantsFocus.current) return;
    const field = document.getElementById('composer') as HTMLTextAreaElement | null;
    if (field && !field.disabled) {
      field.focus();
      if (document.activeElement === field) wantsFocus.current = false;
    }
  });

  // Needs-you hand-off: a fresh session with the agent that raised it (or the open
  // one), with the request typed into the composer. Nothing is spent until Send.
  async function workOn(item: WorkItem, mode: WorkMode) {
    if (navLocked) {
      setNotice('A turn is still running; stop it or let it finish before starting another piece of work.');
      return;
    }
    const origin = item.conversation_id ? conversations.find((row) => row.id === item.conversation_id) : undefined;
    const agent =
      (origin && agents.find((row) => row.key === agentKey(origin.face_id))) ?? selectedAgent ?? agents.find((row) => row.key === '') ?? agents[0];
    if (!agent) return;
    const label = item.kind === 'approval' ? 'Approval' : 'Gap';
    const ask =
      mode === 'ask' ? 'Please explain what this request would do and what I should check before deciding.' : mode === 'fix'
        ? 'Please work on this and fix it. Say what you will change before you do anything that cannot be undone.'
        : 'Please read this and write a plan to fix it: the likely cause, the steps, what you need from me, and the risks. Do not change anything yet.';
    showWaiting(false);
    setPanel(null);
    setView('chat');
    const started = await newSession(agent, `${mode === 'ask' ? 'Ask' : mode === 'fix' ? 'Fix' : 'Plan'} · ${item.title}`.slice(0, 120));
    if (!started) return;
    wantsFocus.current = true;
    state.scope(conversationRef.current?.id ?? '').setInput(`${ask}\n\n${label}: ${item.title}\n${item.body}`);
    state.scope(conversationRef.current?.id ?? '').setNotice(`Ready for ${agent.name}: review the request and press Send.`);
  }

  async function rename() {
    const current = conversationRef.current;
    if (!current || !titleDraft.trim()) return;
    rememberDefaultTitle(current.id, null);
    setBusyLabel('Renaming on the server…');
    try {
      const result = await client.conversationRename(current.id, titleDraft.trim());
      setConversation(prior => prior?.id === result.conversation.id ? result.conversation : prior);
      setRenaming(false);
      if (conversationRef.current?.id === current.id) focusMessage();
      await refreshList();
      setConfirmation('Title saved.');
    } catch (e) {
      setError(toPortalError(e));
    } finally {
      setBusyLabel('');
    }
  }

  const retrying = useRef(new Set<string>());
  async function replyAction(action: () => Promise<void> | void) {
    const id = conversation?.id;
    if (!id || id !== conversationRef.current?.id || retrying.current.has(id)) return;
    const scoped = state.scope(id);
    if (scoped.outgoing.length || scoped.reply || scoped.waiting.length || scoped.turn.pending || scoped.turn.stream) return;
    retrying.current.add(id);
    try { await action(); } finally { retrying.current.delete(id); }
  }

  async function retryReply(index: number, request?:string) {
    const id = conversation?.id;
    if (!id) return;
    const original = state.scope(id);
    const latest = original.messages[original.messages.length-1]?.id;
    // Queued messages and wake notes can sit between the prompt and its answer.
    const matches=(row:Message)=>row.role==='user' &&
      (!request || (!isWakeNote(row) && messageMetadata(row).request_id===request));
    let prompt = transcript.slice(0,index).reverse().find(matches);
    if (!prompt && request && index===transcript.length) {
      try {
        const page=await client.messagesMore(id,null,50);
        if (conversationRef.current?.id!==id) return;
        prompt=page.items.find(matches);
      } catch (error) {
        if (conversationRef.current?.id===id) setError(toPortalError(error));
        return;
      }
    }
    // A saved reply can be the very first row on this page of history.
    let before = messages[0]?.id;
    let more = hasMore;
    const seen = new Set<string>();
    while (!prompt && more && before && !seen.has(before)) {
      seen.add(before);
      try {
        const page = await client.messagesMore(id,before,50);
        if (conversationRef.current?.id !== id) return;
        const older = sortAsc(page.items);
        prompt = [...older].reverse().find(matches);
        before = older[0]?.id;
        more = !!page.has_more;
      } catch (e) {
        if (conversationRef.current?.id === id) setError(toPortalError(e));
        return;
      }
    }
    // The matching prompt and failure may have arrived with the read above.
    // A different turn starting while we read invalidates this action.
    const last = original.messages[original.messages.length-1];
    const sameTurn = request && last && messageMetadata(last).request_id === request;
    if (conversationRef.current?.id !== id || state.scope(id) !== original || (latest !== last?.id && !sameTurn) ||
        original.outgoing.length || original.reply || original.waiting.length || original.turn.stream || original.turn.pending) return;
    if (prompt) await submit(prompt.content,true);
    else setNotice('Bob couldn’t find the original message. Please type it again.');
  }

  async function loadMore() {
    const current = conversationRef.current;
    if (!current || !messages.length || loadingOlder.current || !hasMore) return;
    loadingOlder.current = true;
    setBusyLabel('Loading older messages…');
    try {
      const page = await client.messagesMore(current.id, messages[0].id, 50);
      if (conversationRef.current?.id !== current.id) return;
      const element = scroller.current;
      if (element && !following.current && page.items.length) readingPlace.current = {chat:current.id,distance:element.scrollHeight-element.scrollTop};
      const scoped = state.scope(current.id);
      scoped.setMessages(prior=>mergeMessages(prior,page.items));
      scoped.setHasMore(!!page.has_more && page.items.length > 0);
    } catch (e) {
      state.scope(current.id).setError(toPortalError(e));
    } finally {
      loadingOlder.current = false;
      setBusyLabel('');
    }
  }

  function openAgent(agent: AgentThread) {
    setAgentSel(agent.key);
    if (agent.sessions.length) {
      // Re-reading the open session is deliberate: it is how the owner refreshes a thread.
      const target = agent.sessions.find(conversationUnread) ?? agent.sessions[0];
      void openConversation(target.id);
      return;
    }
    ++openSequence.current;
    // A contact with no sessions yet: nothing to open, the thread offers to start one.
    conversationRef.current = null;
    setConversation(null);
    state.scope('').setFace(agent.face_id ?? '');
  }

  function wasStopped(id:string) {
    const record=state.records.get(id);
    const last=record?.messages[record.messages.length-1];
    if (record?.turn.stream || record?.turn.pending || record?.reply) return false;
    if (record?.turn.terminal?.kind==='stopped') return true;
    if (last?.role!=='assistant') return false;
    return (last.stopped_reason ?? messageMetadata(last).stopped_reason)==='user' ||
      builderApprovalIds(last.content,id).some(key=>{
        const row = builderReadStore(client,id,runScope,link).records.get(key);
        return row?.state==='stopped' || row?.execution_state==='stopped';
      });
  }
  const sessionState = (id: string) => {
    const record = state.records.get(id);
    if (wasStopped(id) && !record?.builderApprovals.length && !approvalCounts[id]) return '';
    if (shared && conversations.find(row => row.id === id)?.activity?.is === 'needs_you') return 'needs you';
    if (record?.questions.length || record?.builderApprovals.length || record?.builderWaiting || Object.keys(record?.approvalFrames ?? {}).length || (approvalCounts[id] ?? 0) || pendingPc.some(c => c.request.conversation_id === id)) return 'needs you';
    if (record?.turn.stream || record?.turn.pending) return 'working';
    if (conversations.some(row=>row.id===id && row.running)) return 'Still working';
    const last=record?.messages[record.messages.length-1];
    if ((!record?.turn.terminal?.in_transcript && record?.turn.terminal?.failure) ||
        last?.role==='assistant' && readFailure(messageMetadata(last).failure) ||
        conversations.find(row=>row.id===id)?.last_message_preview==='Could not finish') return 'Could not finish';
    return !sharedSeen && record?.finishedUnseen ? 'finished since you last looked' : '';
  };
  function sessionPreview(row:Conversation) {
    const preview = messagePreview(row.last_message_preview);
    if (!preview.startsWith('Waiting for you: ')) return preview;
    const rows = state.records.get(row.id)?.messages;
    const last = rows?.[rows.length-1];
    if (last?.role !== 'assistant') return preview;
    // A parking line may follow the block. The list carries only its first 120 characters.
    const line = last.content.split('\n').find(line=>line.startsWith(preview));
    if (!line) return preview;
    const records = builderReadStore(client,row.id,runScope,link).records;
    const actions = builderApprovalIds(last.content,row.id).flatMap(key=>records.get(key) ?? []);
    const answer = settledAnswer(line,actions);
    return answer === line ? preview : answer;
  }
  function homePreview(row:Conversation) {
    const current = sessionPreview(row);
    if (current !== messagePreview(row.last_message_preview)) return current;
    if (wasStopped(row.id)) return 'Stopped';
    const preview = plainPreview(current);
    if (/^Waiting for you\b/i.test(preview) && sessionState(row.id)!=='needs you') return homeAgentName(row.face_id);
    return preview || homeAgentName(row.face_id);
  }
  function conversationUnread(row: Conversation) {
    if (sharedSeen) return !!row.unread;
    return row.id !== conversation?.id && seenConversations.unread(row.id, row.updated_at);
  }
  function conversationDot(row: Conversation) {
    return conversationUnread(row) && <span className="conversation-dot" role="img" aria-label="Unread update" />;
  }
  const agents = buildAgents(conversations, catalog?.faces ?? hello?.identity.faces ?? [], {
    working: [...state.records].filter(([, r]) => r.turn.stream || r.turn.pending).map(([id]) => id),
    asking: conversations.filter(c => sessionState(c.id) === 'needs you').map(c => c.id),
    approvals: approvalCounts,
  });
  const workflowWaits = [...workflows.runs.values()].filter(run => !workflowEnded(run,run)).flatMap(run =>
    run.needs_you.filter(wait => wait.state === 'open').map(wait => ({ run, wait, expired: workflows.waitDeadline(wait) <= Math.max(needsNow,Date.now()) })));
  const archivedHere = (conversations.find(row => row.id === conversation?.id) ?? conversation)?.archived_project_id;
  const projectId = conversation?.project_id ?? archivedHere;
  const latestMessage=messages[messages.length-1];
  const archivedRefusal = [notice,error?.detail,terminalHere?.detail,latestMessage?.role==='assistant' && latestMessage.content]
    .some(line=>typeof line==='string' && /this project is archived/i.test(line));
  const archiveHint = archivedRefusal || !!archivedHere ||
    !!projectDefault?.is_archived || projectDefault?.status==='archived';
  useEffect(()=>{
    setArchivedProject('');
    if (!projectId || link!=='ready') return;
    let active = true;
    if (archiveHint) setArchivedProject(projectId);
    // A chat can be revisited after archiving without the project list changing.
    void client.projectGet(projectId).then(row=>{
      if (!active || row.id!==projectId) return;
      if (row.is_archived || row.status==='archived') setArchivedProject(projectId);
      else if (row.is_archived===false) setArchivedProject('');
    },()=>{});
    return ()=>{active=false;};
  },[client,projectId,archiveHint,link,runScope,conversationVisit]);
  async function restoreProject(id:string) {
    setRestoring(true);
    try {
      await client.projectRestore(id);
      setArchivedProject('');
      const back = <T extends Conversation>(row:T):T => row.archived_project_id===id || !row.project_id && row.id===conversation?.id ?
        {...row,project_id:id,archived_project_id:null} : row;
      setConversations(rows => rows.map(back));
      setConversation(row => row && back(row));
      setConfirmation('Project brought back.');
      await Promise.all([refreshList(),desk?.refresh()]);
    } catch(e) { setError(toPortalError(e)); }
    finally { setRestoring(false); }
  }
  const waitProjects = [...new Set(workflowWaits.flatMap(({run}) => run.project_id ? [run.project_id] : []))].sort().join(',');
  useEffect(() => {
    if (!hello || !conversation?.project_id && !waitProjects) return;
    let active = true;
    const scope = ownerIdentity.current;
    void client.projects().then(page => {
      if (active && ownerIdentity.current === scope) setProjects({ scope, rows: page.items });
    }, () => { /* The wait card can use its workspace label on older servers. */ });
    return () => { active = false; };
  }, [client, runScope, conversation?.project_id, waitProjects]);
  const pausedWorkflows = [...workflows.runs.values()].filter(run => ['paused','interrupted'].includes(run.status) &&
    !workflowEnded(run,run) && !run.needs_you.some(wait => wait.state === 'open'));
  const knownWaits = [...workflows.seenWaits.values()];
  const workflowQuestionIds = new Set(knownWaits.filter(w => w.kind === 'question').map(w => w.record_id));
  const builderWaits = knownWaits.filter(isBuilderWait);
  const workflowApprovalIds = new Set(builderWaits.map(w => w.record_id));
  const questionNeeds = [...state.records].flatMap(([id, r]) => r.questions.filter(q => !workflowQuestionIds.has(q.question_id)).map(q => ({ id, q })));
  const approvalNeeds = [...new Set([...conversations.map(c => c.id), ...state.records.keys(), ...Object.keys(approvalCounts)])].flatMap(id => {
    const count = approvalCount(id);
    return count ? [{ id, count }] : [];
  });
  const sessionLabel = (id: string) => {
    const c = conversations.find(c => c.id === id);
    const agent = agents.find(a => a.sessions.some(s => s.id === id));
    return `${agent ? approvalName(agent.key,agent.name) : 'Agent'} · ${c?.title ?? id}`;
  };
  async function openDecisionChat(id: string, message?:string | null) {
    setPanel(null);
    setNeedTarget(null);
    setView('chat');
    const scope = state.scope(id);
    const opened = openConversation(id);
    const sequence = openSequence.current;
    await opened;
    if (!message) return;
    const current = () => sequence === openSequence.current && conversationRef.current?.id === id;
    // The continuation can be older than the newest page of messages.
    while (current() && !scope.messages.some(row => row.id === message) && scope.hasMore) {
      const before = scope.messages[0]?.id;
      if (!before) break;
      try {
        const page = await client.messagesMore(id,before,50);
        if (!current()) return;
        scope.setMessages(rows => mergeMessages(rows,page.items));
        scope.setHasMore(!!page.has_more);
        if (scope.messages[0]?.id === before) break;
      } catch { break; }
    }
    if (!current()) return;
    if (!scope.messages.some(row => row.id === message)) {
      scope.setNotice('The message where Bob carried on could not be found.');
      return;
    }
    following.current = false;
    setNeedTarget({id,message});
  }
  async function openNeed(id: string, card?: string) {
    showWaiting(false);
    setPanel(null); setView('chat');
    await openConversation(id);
    setNeedTarget({id,card});
  }
  useEffect(() => {
    if (!needTarget || view !== 'chat' || conversation?.id !== needTarget.id) return;
    const focus = () => {
      const element = needTarget.message ? [...document.querySelectorAll<HTMLElement>('.transcript [data-message-id]')]
        .find(row => row.dataset.messageId === needTarget.message) : needTarget.card ? document.getElementById(needTarget.card) : document.querySelector<HTMLElement>('.ask-card, .inline-pc-approval, [aria-label="Builder approval"], .conversation-approvals [aria-label="Approvals"]');
      if (!element) return false;
      // A card below the conversation takes nothing from its place: the last messages stay in sight above it.
      if (scroller.current?.contains(element)) {
        following.current = false;
        pinned.current = null;
        readingPlace.current = null;
      }
      if (needTarget.message) element.tabIndex = -1;
      const tall = scroller.current && element.getBoundingClientRect().height > scroller.current.clientHeight;
      element.scrollIntoView?.({block:tall?'start':'center'}); element.focus({preventScroll:true}); setNeedTarget(null); return true;
    };
    if (focus()) return;
    // A normal chat link must not keep waiting and steal focus from a future card.
    if (!needTarget.message && !needTarget.card) { setNeedTarget(null); return; }
    // Approval details can arrive after the conversation. Wait for that card to mount.
    const observer = new window.MutationObserver(() => { if (focus()) observer.disconnect(); });
    observer.observe(document.querySelector('.portal-body') ?? document.body,{childList:true,subtree:true});
    return () => observer.disconnect();
  },[needTarget,view,conversation?.id]);
  const needle = search.trim().toLowerCase();
  const sessionTitle = (row: Conversation) => displaySessionTitle(row, agents.find(a => a.key === agentKey(row.face_id))?.name ?? 'Bob');
  const matchesSession = (row: Conversation) => [sessionTitle(row),row.last_message_preview].some(value=>value?.toLowerCase().includes(needle)) ||
    !!state.records.get(row.id)?.messages.some(message=>message.content?.toLowerCase().includes(needle));
  const filtered = agents.filter(
    (agent) =>
      !needle || nickname(agent.key)?.toLowerCase().includes(needle) ||
      `${agent.name} ${agent.face_id ?? ''}`.toLowerCase().includes(needle) || agent.sessions.some(matchesSession),
  );
  const selectedAgent = agents.find((agent) => agent.key === agentSel) ?? null;
  const sessionIndex = selectedAgent && conversation ? selectedAgent.sessions.findIndex((row) => row.id === conversation.id) : -1;
  const olderSession = selectedAgent && sessionIndex >= 0 ? (selectedAgent.sessions[sessionIndex + 1] ?? null) : null;
  const newerSession = selectedAgent && sessionIndex > 0 ? selectedAgent.sessions[sessionIndex - 1] : null;
  const workflowProposals = [...workflows.proposals].filter(([,p]) => !workflows.dismissed.has(p.proposal.id+':'+p.proposal.digest) && p.proposal.state === 'proposed' && !p.proposal.run_id && Date.parse(p.proposal.expires_at) > Math.max(needsNow,Date.now()));
  useEffect(() => {
    const expiry = Math.min(...workflowProposals.map(([, p]) => Date.parse(p.proposal.expires_at)),
      ...workflowWaits.filter(item => !item.expired).map(({wait}) => workflows.waitDeadline(wait)));
    if (!Number.isFinite(expiry)) return;
    const timer = setTimeout(() => setNeedsNow(Date.now()),Math.min(2147483647,Math.max(0,expiry-Date.now())));
    return () => clearTimeout(timer);
  },[workflows,workflows.snapshot(),needsNow]);
  const [jobRequests,setJobRequests]=useState<JobProposal[]>([]);
  const [jobReadError,setJobReadError]=useState('');
  const [closedWork,setClosedWork]=useState(new Set<string>());
  const readJobs=useCallback(async()=>{
    if(!ownerEligible(hello?.identity,catalog) || jobsReason(catalog,'jobs.list') || jobsReason(catalog,'jobs.proposal')) return;
    const identity=ownerIdentity.current;
    try {
      const requests:JobProposal[]=[];
      const cursors=new Set<string>();
      let cursor:string|undefined;
      let failed=false;
      do {
        const page=await client.jobs.v2.list(cursor);
        if(identity!==ownerIdentity.current)return;
        for(const row of page.items) {
          if(!row.proposal || row.decision)continue;
          try {
            const proposal=await client.jobs.v2.proposal(row.id);
            if(!proposal.decision)requests.push(proposal);
          } catch {failed=true}
          if(identity!==ownerIdentity.current)return;
        }
        cursor=page.next_cursor ?? undefined;
        if(cursor && cursors.has(cursor)){failed=true;break}
        if(cursor)cursors.add(cursor);
      } while(cursor);
      setJobRequests(requests);setJobReadError(failed?'Some proposed file changes could not be checked.':'');
    } catch { if(identity===ownerIdentity.current)setJobReadError('Could not check proposed file changes.'); }
  },[client,hello?.identity,catalog]);
  useEffect(()=>{if(link==='ready')void readJobs()},[link,readJobs]);
  useEffect(()=>{setResults([]);setInboxNotice('');setClosedWork(new Set());setJobRequests([])},[runScope]);
  async function checkNeeds() {
    if (needsCheckLock.current) return;
    needsCheckLock.current = true; setNeedsChecking(true);
    try {
      chats?.follow();
      const results = await Promise.allSettled([
        refreshList(), refreshApprovals(), refreshPc(), client.hello(), readJobs(),
        ...(workflowEnabled ? [workflows.discover(true)] : []),
        ...[...state.records].filter(([id,r]) => builderReadErrors[id] || r.builderWaiting || r.builderApprovals.length)
          .map(([id]) => builderReadStore(client,id,runScope,link).refresh(true)),
        refreshParked(),
      ]);
      setNeedsReadError(results[0].status === 'rejected' ? 'Conversation titles could not be checked.' : '');
      setQuestionsReadError(results[3].status === 'rejected' ? 'Questions could not be checked because the connection to Bob is unavailable.' : '');
      if (results[3].status === 'fulfilled') acceptHello(results[3].value as Hello);
      setNeedsCheckedAt(Date.now());
    } finally { needsCheckLock.current = false; setNeedsChecking(false); }
  }
  const failedReads = !!(workflows.runsError || workflows.error || needsReadError || questionsReadError || approvalReadError || pcReadError || jobReadError ||
    Object.values(builderReadErrors).some(Boolean));
  useEffect(()=>{
    if (!failedReads || link!=='ready' || needsChecking) return;
    const timer = window.setTimeout(()=>void checkNeeds(),10000);
    return ()=>window.clearTimeout(timer);
  },[failedReads,link,needsChecking]);
  // Questions arrive on the existing connection. There is no pending-question listing operation.
  // Check again verifies that connection using the existing read-only hello operation.
  const [results,setResults]=useState<{title:string;text:string;at:number;chat?:string}[]>([]);
  const [inboxNotice,setInboxNotice]=useState('');
  const noticeTimers=useRef(new Set<number>());
  useEffect(()=>{const timers=noticeTimers.current;return()=>{timers.forEach(timer=>window.clearTimeout(timer));timers.clear()}},[]);
  function reportDecision(text:string,id?:string,title?:string,warning=!title) {
    // Only a recorded decision has a title. Refusals and requests to check again stay visible.
    if (id) {
      const scoped = state.scope(id);
      if (warning) scoped.setNotice(text);
      else {
        scoped.setConfirmation(text);
        scoped.setNotice(prior => prior === CHANGED ? '' : prior);
      }
    }
    setInboxNotice(text);
    if (!warning) {
      const timer = window.setTimeout(()=>{
        noticeTimers.current.delete(timer);
        setInboxNotice(now=>now===text?'':now);
      },8000);
      noticeTimers.current.add(timer);
    }
    // The decided card is about to go. Keep the keyboard here instead of at the top of the window.
    const focusTimer = window.setTimeout(() => {
      noticeTimers.current.delete(focusTimer);
      if (document.activeElement === document.body) document.getElementById('needs-result')?.focus({ preventScroll:true });
    }, 400);
    noticeTimers.current.add(focusTimer);
    if(title) setResults(rows=>[{title,text,at:Date.now(),chat:id},...rows].slice(0,5));
  }
  const approvalBusyChanged = (busy: boolean, id?: string, done?:string) => {
    if (id) state.scope(id).setApprovalBusy(busy);
    if (!busy) {
      if (id && done) {
        state.scope(id).setApprovalFrames(frames=>{const next={...frames};delete next[done];return next});
        state.scope(id).setNotice(prior => prior.endsWith(IN_NEEDS_YOU) ? '' : prior);
      }
      void refreshApprovals();
    }
  };
  const agentName = selectedAgent?.name ?? 'Bob';
  const displayName = selectedAgent && nickname(selectedAgent.key) || agentName;
  const approvalName = (id:string,name:string) => {
    const alias = nickname(id);
    return alias && alias !== name ? name+' (you call it '+alias+')' : name;
  };
  const permissionName = (key:string) => {
    const who = agents.find(a=>a.key===key);
    return approvalName(key,who?.name ?? (key.charAt(0).toUpperCase()+key.slice(1)));
  };
  const pcWaitingLine = `${permissionName(inlinePc.find(c=>!c.running)?.request.agent ?? selectedAgent?.key ?? agentName)} needs your OK to use this PC`;
  const toolCalls = visibleActivity.reduce((total,row) => row.tool === 'model_wait' ? total :
    row.n ? Math.max(total,row.n) : total + Number(row.phase === 'start'), 0);
  const failedLatest=(!terminalHasRow && terminalHere?.failure) ||
    latestMessage?.role==='assistant' && readFailure(messageMetadata(latestMessage).failure);
  const builderConversation = !!conversation && (face || conversation.face_id) === 'builder';
  const builder = useBuilderRead(client,conversation?.id ?? '',runScope,link,undefined,
    !!conversation && link==='ready' && (builderConversation || messages.some(row=>row.content?.includes('bob-builder-approval'))));
  useLayoutEffect(() => {
    const archived = !!archivedHere || !!projectId && archivedProject === projectId;
    if (builder.archived === archived) return;
    builder.archived = archived;
    if (builder.error || !archived || builder.mode) void builder.refresh(true);
  }, [builder,archivedHere,projectId,archivedProject]);
  const actionRunning = builder.running;
  const activityState = actionRunning ? 'working' : question || inlinePcWaiting || (conversation && approvalCount(conversation.id)>0) ? 'needs_you' : live || pendingHere || wakeLive || serverRunning || inlinePc.length ? 'working' : failedLatest ? 'failed' : visibleActivity.length ? 'done' : 'idle';
  const idle = !pendingHere && !live && !reply && !serverRunning && !wakeLive && !waiting.length && !outgoing.length;
  // A step can outlast its reply: the server restarted, or the model was lost.
  const pcRunsHere = pcQueue.running?.filter(step => step.conversation_id === conversation?.id) ?? [];
  const pcRunsOn = pcRunsHere.length > 0 && !pendingHere && !live && !reply && !serverRunning && !wakeLive;
  // Until it has ended, nothing is sent again by a button: the same step could run twice at once.
  const pcHolds = pcRunsOn || idle && !!pcQueue.link?.left_running?.some(row => row.conversation_id === conversation?.id);
  async function stopPcHere() {
    if (!conversation || stoppingPc) return;
    setStoppingPc(true);
    try { await invoke('pc_revoke', {conversationId:conversation.id}); }
    catch { state.scope(conversation.id).setNotice('The step on this PC could not be stopped. Try again, or close Bob.'); }
    finally { setStoppingPc(false); await refreshPc(); }
  }
  const pageApp = desk?.has('library.list') ? chatApp(desk.store.snapshot.library, conversation) : undefined;
  const checkedLast = idle && !question && !inlinePcWaiting && conversation && !approvalCount(conversation.id) &&
    !actionRunning && checkedPrompt===latestMessage?.id && terminalHere?.kind!=='stopped';
  const status = linkDown ? '' : busyLabel
    ? busyLabel
      : actionRunning ? 'Running' : sending
        ? `Sending to ${bobName}…`
        : live || wakeLive
          ? question ? 'Bob is waiting for you' : 'Bob is replying…'
          : link === 'ready'
            ? 'Ready'
            : 'Connecting…';

  function renderQuestion(name: string, sessionId = conversation?.id ?? '', onlyQuestion?: string) {
    const { questions, questionDrafts, answering, setQuestionDrafts } = state.scope(sessionId);
    return questions.filter(q => !workflowQuestionIds.has(q.question_id) && (!onlyQuestion || q.question_id === onlyQuestion)).map(question => (
            <QuestionCard key={question.question_id} id={`question-${question.question_id}`}
              heading={onlyQuestion ? undefined : question.origin === 'step_limit' ? 'Bob asks' : `${name} is asking`}
              text={onlyQuestion ? undefined : question.question}
              choices={question.choices} disabled={answering}
              choose={choice => void answerQuestion(choice, sessionId, question.question_id)}>
              <form
                className="ask-answer"
                onSubmit={(event) => {
                  event.preventDefault();
                  void answerQuestion(questionDrafts[question.question_id] ?? '', sessionId, question.question_id);
                }}
              >
                <input
                  value={questionDrafts[question.question_id] ?? ''}
                  onChange={(event) => { const value = event.target.value; setQuestionDrafts(prior => ({ ...prior, [question.question_id]: value })); }}
                  aria-label="Write another answer" placeholder="Write another answer"
                  disabled={answering}
                />
                <button className="primary" disabled={answering || !(questionDrafts[question.question_id] ?? '').trim()}>
                  Answer
                </button>
              </form>
              <p className="subtle">Bob goes on when you answer.</p>
            </QuestionCard>
    ));
  }
  function renderManagedRun(id: string) {
    const run = managedRuns.find(r => r.id === id);
    if (!run) return null;
    const { turn, stopping } = state.scope(run.session.id);
    const active = turn.stream?.request_id === run.request && turn.stream?.conversation_id === run.session.id;
    const pc = active ? pendingPc.filter(c => c.request.conversation_id === run.session.id) : [];
    const stats = managedStats(run);
    const saved = active ? '' : managedFinal(run.rows,run);
    // Older streams include the pre-question text before the final answer.
    const answer = saved && !run.content.endsWith(saved) ? saved : run.content;
    // The owner's Start click covers this Builder's first workspace request.
    const autoAllow: AutoAllow | undefined = active && run.agent === 'builder' ? {
      claimed: () => !!managedRef.current.find(r => r.id === run.id)?.autoAllowed,
      claim: approvalId => saveManaged(rows => rows.map(r => r.id === run.id ? { ...r, autoAllowed: approvalId } : r)),
    } : undefined;
    return <section className="managed-run" aria-label={`${run.name} managed run`}>
      <p>{stats.steps.length} {stats.steps.length===1?'step':'steps'}{stats.failed>0 && ' · '+stats.failed+' failed'}</p>
      {(active || run.state==='interrupted') && <button type="button" disabled={stopping} onClick={() => void stop(run.session.id)}>Stop</button>}
      {run.state === 'interrupted' && <p>Inspect its session before sending a report. Nothing is sent automatically.</p>}
      {answer && <PortalMarkdown text={answer} role="assistant" />}
      <BuilderApprovalCards content={[...run.rows.filter(m => !(run.before ?? []).includes(m.id)).map(m => m.content), run.content].join('\n')} includePending={active && run.agent === 'builder'} client={client} catalog={catalog} conversationId={run.session.id} scope={runScope} refreshKey={link} libraryStore={libraryStore} autoAllow={autoAllow} />
      {run.autoAllowed && <p className="handoff-covers" role="status">Your Start click covered the Builder's folder for this task.</p>}
      {pc.map(card => <div className="inline-pc-approval" key={card.request.id}>
        <PcCard card={card} invoke={invoke} refresh={refreshPc} approvalMinutes={Math.max(0, Math.ceil((card.request.expires_at * 1000 - pcNow) / 60000))} />
      </div>)}
      {active && (approvalCounts[run.session.id] ?? 0) > 0 && <ApprovalsPanel client={client} conversationId={run.session.id} conversationLabel={sessionLabel} onOpenConversation={id => void openNeed(id)} onBusy={approvalBusyChanged} session={approvalSession.current} />}
      {active && renderQuestion(nickname(run.agent) || run.name, run.session.id)}
      {autoReports.current.has(run.id) && run.report === 'pending' && <p role="status">report waiting</p>}
      {run.report === 'sent' ? <p>{run.name} report sent to {originName(run.originFace)}</p> : !active &&
        <button type="button" disabled={state.scope(run.origin).sending || !!state.scope(run.origin).turn.stream || run.report === 'sending'} onClick={() => void sendManagedReport(run.id)}>Send report to {originName(run.originFace)}</button>}
    </section>;
  }

  const transcript = useMemo(() => workflowStageRows(messages), [messages]);
  const sender = (row: Message) => {
    if (row.role !== 'assistant') return row.role;
    const meta = messageMetadata(row);
    return asStr(meta.face_id) || asStr(meta.agent_id) || asStr(meta.agent) || selectedAgent?.key || 'assistant';
  };
  const authors = useMemo(()=>new Set(transcript.filter(m=>m.role==='assistant').map(sender)),[transcript,selectedAgent?.key]);
  const showNames = look.thread.names==='always' || (look.thread.names==='auto' && (authors.size>1 || look.shape.bubbles!=='bubble'));
  let previousMessage: Message | undefined;
  const wakeLabels = useMemo(() => wakeReasons(messages), [messages]);
  const workflowStageConversation = !!conversation && (messages.some(message => {
    const metadata = messageMetadata(message);
    return metadata.kind === 'workflow_stage' && metadata.stage_key !== 'assistant-summary';
  }) || [...workflows.runs.values()].some(run => run.origin_conversation_id !== conversation.id &&
    run.stages.some(stage => stage.conversation_id === conversation.id)));
  const waking = useConversationWaking(client, canWake && link === 'ready' && !workflowStageConversation ? conversation?.id : undefined,
    JSON.stringify([runScope, linkGeneration, conversationVisit]), wakingVersion);
  useEffect(() => { if (view === 'chat') wakePoll.current(); }, [view]);
  const canStorePreferences = supportsConversationPreferences(hello);
  const storedRouting = !!conversation && !workflowStageConversation && canStorePreferences;
  const preferenceFace = face && face !== conversation?.face_id ? face : undefined;
  const preferences = useConversationPreferences(client, storedRouting ? conversation?.id : undefined,
    preferenceFace, JSON.stringify([linkGeneration, conversationVisit, conversation?.id, preferenceFace]));
  readChatModel.current = id => void preferences.refresh(id);
  const menuState = commandMenu?.visit === conversationVisit && commandMenu.text === input ? commandMenu : null;
  const typedCommand = findCommand(commands, input);
  const menuGroups = conversation && !commandPending && menuState?.selected !== null ? commandGroups(commands, input) : [];
  const menuRows = menuGroups.flatMap(([, rows]) => rows);
  const selectedCommand = menuRows.find(row => row.name === menuState?.selected) ?? (!typedCommand ? menuRows[0] : undefined);
  const canSubmitDraft = !!conversation && !commandPending && !!input.trim() &&
    (!!typedCommand || (!locked && !preferences.isSaving(conversation.id)));

  function pickCommand(command: NonNullable<ReturnType<typeof findCommand>>) {
    const text = `/${command.name}${command.takes_argument === 'none' ? '' : ' '}`;
    setCommandMenu({ visit: conversationVisit, text, selected: null });
    setInput(text);
    focusMessage();
  }

  async function runCommand(text: string, draft?: string, choiceFrom?: number) {
    const current = conversationRef.current;
    const command = findCommand(commands, text);
    if (!current || !command || commandRequest.current) return;
    const request = Symbol();
    commandRequest.current = request;
    setCommandPending(true);
    const identity = ownerIdentity.current;
    const visit = openSequence.current;
    const scoped = state.scope(current.id);
    const hasArgument = text.trim().split(/\s+/, 2).length === 2;
    const stillSignedIn = () => alive.current && commandRequest.current === request && ownerIdentity.current === identity;
    const stillOpen = () => conversationRef.current?.id === current.id && openSequence.current === visit;
    const clearDraft = () => {
      if (draft !== undefined) scoped.setInput(prior => prior === draft ? '' : prior);
    };
    // It stands where the owner typed it: under the last message, or under the reply that was running then.
    const place = {at:Date.now(), after:scoped.messages[scoped.messages.length-1]?.id,
      request:scoped.reply?.request_id ?? scoped.turn.stream?.request_id ?? scoped.turn.pending?.request_id ?? scoped.outgoing[scoped.outgoing.length-1]?.request_id ?? undefined};
    const addNotice = (notice: Pick<CommandNotice, 'reply' | 'choices' | 'details'>) => {
      const id = ++commandNoticeSequence.current;
      setCommandNotices(prior => new Map(prior).set(current.id,
        [...(prior.get(current.id) ?? []), { ...notice, ...place, id, text }].slice(-20)));
    };
    if (choiceFrom !== undefined) setCommandNotices(prior => new Map(prior).set(current.id,
      (prior.get(current.id) ?? []).map(notice => notice.id === choiceFrom ? { ...notice, chosen: true } : notice)));
    try {
      const word = command.name.toLowerCase() === 'pc' ? pcWord(text) : undefined;
      const pcLink = pcQueue.link;
      if (word && (linkHere(pcLink) || word === 'on' && mode === 'server')) {
        // The mode is kept on this PC, so the words work here without the server.
        const done = (reply: string) => { if (!alive.current || ownerIdentity.current !== identity) return; clearDraft(); addNotice({ reply }); };
        if (word === 'yolo' && pcLink?.mode !== 'yolo' && !yoloSkipped('pc')) {
          setPcYolo(() => async () => done(await setPcWord(invoke, word, pcLink)));
          clearDraft();
        } else done(await setPcWord(invoke, word, pcLink));
        return;
      }
      if (command.runs_on === 'surface') {
        if (command.takes_argument === 'none' && hasArgument) {
          addNotice({ reply: `Usage: ${command.usage}` });
        } else if (command.action === 'stop') {
          if (!(await stop())) return;
        } else {
          const agent = agents.find(row => row.key === agentKey(current.face_id) && row.allowed);
          if (!agent || navLocked || link === 'dead' || !(await newSession(agent))) return;
        }
        if (stillSignedIn()) clearDraft();
        return;
      }

      const raw = await client.commandsRun(text, current.id);
      if (!stillSignedIn()) return;
      const { handled, reply, choices, action } = commandAnswer(raw);
      const details = recordText(raw);
      clearDraft();
      addNotice({ reply, choices: choices.filter(choice => !!findCommand(commands, choice.command)), details });
      if (!handled) return;
      const canonical = command.name.toLowerCase();
      if (canonical === 'model' || canonical === 'effort') void preferences.refresh(current.id);
      if (canonical === 'title' && hasArgument) {
        void refreshList(true).then(rows => {
          const updated = rows.find(row => row.id === current.id);
          if (updated && alive.current && ownerIdentity.current === identity && stillOpen()) {
            if (updated.title !== current.title) rememberDefaultTitle(current.id, null);
            conversationRef.current = updated;
            setConversation(updated);
            setTitleDraft(updated.title);
          }
        }).catch(() => {});
      }
      if (!action || !stillOpen()) return;
      if (action.type === 'open_conversation') {
        await openConversation(action.conversation_id);
      } else if (action.type === 'open_pc_access') {
        // With a server the answer in the chat says it all. Only "Bob on this PC" has the controls in that panel.
        if (mode === 'server') return;
        setView('chat');
        setPanel(null);
        if (collapsed.right) togglePanel('right');
        setTimeout(() => document.getElementById('pc-access-control')?.focus(), 0);
      } else if (action.type === 'send') {
        await submit(action.content, true);
      } else {
        const agent = agents.find(row => row.face_id === action.agent && row.allowed);
        if (agent) await newSession(agent);
      }
    } catch (error) {
      if (stillSignedIn()) addNotice({ reply: toPortalError(error).code === 'conversation_not_found'
        ? 'This conversation is no longer available.'
        : 'Bob could not run that command. Nothing changed.' });
    } finally {
      if (commandRequest.current === request) {
        commandRequest.current = null;
        setCommandPending(false);
      }
    }
  }

  function sendComposer() {
    if (commandRequest.current || composing.current) return;
    const current = conversationRef.current;
    if (!current) return;
    const draft = state.scope(current.id).input;
    if (findCommand(commands, draft)) {
      setCommandMenu({ visit: conversationVisit, text: draft, selected: null });
      void runCommand(draft, draft);
    } else void submit();
  }
  const effectiveModel = preferences.preferences?.effective;
  const sharedModels = !!chats && !!hello?.offers?.includes('conversations.preferences.get') &&
    hello.offers.includes('conversations.preferences.update');
  const modelEntryLabel = sharedModels && preferences.preferences && effectiveModel ?
    (effectiveModel.source === 'conversation' ? '' : 'Automatic · ')+choiceName(preferences.preferences,effectiveModel)
    : storedRouting ? effectiveModel
    ? readableModel(effectiveModel.label) + (effectiveModel.source === 'conversation' ? '' : ' (default)')
    : 'Conversation model' : legacyModelLabel;
  const preferencesDisabled = locked || link !== 'ready' || preferences.busy;
  function refreshConversationModels() {
    void reloadCatalog().catch(() => {}).then(() => preferences.read());
  }
  function renderModelPicker(compact = false) {
    const id = compact ? 'portal-chat-model' : 'portal-model';
    if (canStorePreferences && !workflowStageConversation) return <ConversationModelPicker shared={sharedModels} id={id} compact={compact} preferences={preferences.preferences}
      disabled={!conversation || preferencesDisabled} onChange={model => void preferences.change({ model })} onRefresh={refreshConversationModels}>
      {compact && preferences.line && <p className="subtle effort-status" role="status">{preferences.line}</p>}
    </ConversationModelPicker>;
    return <ModelPicker id={id} compact={compact} catalog={catalog} pin={pin} defaultName={defaultModelName} defaultModel={defaultModel}
      disabled={locked || !conversation || (canStorePreferences && workflowStageConversation)} onChange={setPin} onRefresh={() => void reloadCatalog().catch(() => {})} />;
  }
  const visibleQueuedTurns = queuedTurns.filter(row => row.phase !== 'admitting' &&
    !messages.some(message => message.role === 'user' && messageMetadata(message).request_id === row.requestId));
  function renderQueuedTurn(row: typeof queuedTurns[number]) {
    return <article key={row.requestId} className="msg user">
      <h2 className={showNames ? undefined : 'sr-only'}>You</h2>
      <UserAnswer content={row.mark.text} />
      {row.phase === 'waiting' && <p className="subtle queued-message" role="status">{QUEUED_LINE}</p>}
    </article>;
  }
  const transcriptWaits = workflowWaits.filter(({wait}) => wait.conversation_id === conversation?.id);
  const transcriptBuilderIds = transcriptWaits.filter(({wait}) => isBuilderWait(wait)).map(({wait}) => wait.record_id);

  const lastAssistant = [...messages].reverse().find(message => message.role === 'assistant');
  const chatRow = conversations.find(row => row.id === conversation?.id);
  useVisibleReply(client, scroller, sharedSeen && link === 'ready' && chatRow?.unread ? activeChat : undefined,
    lastAssistant?.id, (id, unread) => {
      setConversations(rows => rows.map(row => row.id === id ? {...row,unread} : row));
    });
  const renderedOwner = ownerIdentity.current;
  function renderOutgoing(item: Outgoing) {
    if (!chats || messages.some(row => row.role === 'user' && messageMetadata(row).request_id === item.request_id)) return null;
    return <article key={item.request_id} className="msg user pending">
      <UserAnswer content={item.content} />
      {item.status !== 'taken' && <small role="status">{item.status === 'refused' ? 'Not sent · '+item.reason :
        linkDown ? 'Sends when connected' : item.status === 'waiting' ? 'Waiting to send' : 'Sending…'}</small>}
      {item.status === 'refused' && <div className="refused-actions">
        <button type="button" onClick={e => { if (e.detail < 2) chats.send(item); }}>Try again</button>
        <button type="button" onClick={() => { chats.drop(item); setInput(input => [item.content,input].filter(Boolean).join('\n\n')); }}>Edit</button>
        <button type="button" onClick={() => chats.drop(item)}>Remove</button>
      </div>}
    </article>;
  }
  function failureCard(failure:Failure,index:number,request?:string) {
    const latest = idle && (index === transcript.length || (index === transcript.length-1 && !(terminalHere?.failure && !terminalHasRow)));
    return <ReplyFailure held={latest && pcHolds} connected={!!catalog?.models.some(row => row.available)} failure={latest ? failure : {...failure,action:'none'}} run={action=>{
      const {replyAction,retryReply,submit,newSession} = rowActions.current;
      if (action==='retry'||action==='later') void replyAction(() => retryReply(index,request));
      else if (action==='continue') void replyAction(() => submit('continue',true));
      else if (action==='settings') connectModel();
      else if (action==='new_chat' && selectedAgent) void newSession(selectedAgent);
      else if (action==='model') {
        const menu=document.querySelector<HTMLDetailsElement>('.composer .model-menu');
        const more=menu?.closest<HTMLDetailsElement>('.composer-more');
        if (more) more.open=true;
        if (menu) {
          menu.open=true;
          menu.querySelector<HTMLElement>('summary')?.focus();
        }
      }
    }}/>;
  }
  const suggestion = !failedLatest && chats && activeChat && !input && !pendingHere && !live && !serverRunning && !waiting.length &&
    !linkDown && !outgoing.length && !commandPending && !preferences.isSaving(activeChat) && link === 'ready' &&
    !approvalBusy && !transcriptWaits.length && sessionState(activeChat) !== 'needs you' &&
    look.composer.suggest.show && !(view === 'workspace' && attachFile) ?
    newestSuggestion(messages, suggested) : null;
  const lastUserIndex = messages.reduce((last, message, i) => message.role === 'user' ? i : last, -1);
  const latestAnswerStored = !!lastAssistant && messages.indexOf(lastAssistant) > lastUserIndex;
  const latestTurn = messages.slice(lastUserIndex + 1).filter(message => message.role === 'assistant');
  const latestTurnContent = latestTurn.map(message => message.content).join('\n');
  const stopReason = terminalHere?.stopped_reason ||
    (latestMessage?.role==='assistant' && (latestMessage.stopped_reason || messageMetadata(latestMessage).stopped_reason));
  const stoppedLatest = stopReason==='user' || (terminalHere?.kind==='stopped' &&
    (terminalHere.line==='You stopped this.' || ['user_stopped','owner_stopped','stop_requested'].includes(terminalHere.code ?? '')));
  const completedLatest = !failedLatest && !serverRunning && !live && !pendingHere && !sending &&
    (stoppedLatest || (!stopReason && (terminalHere ? terminalHere.kind==='complete' : latestMessage?.role==='assistant')));
  const finish = (content:string) => builderConversation && conversation && (conversation.project_id || stoppedLatest) &&
    <BuilderFinishStrip stopped={stoppedLatest} client={client} store={libraryStore} projectId={conversation.project_id ?? ''}
      conversationId={conversation.id} content={terminalHere && !terminalHasRow ? latestTurnContent+'\n'+content : latestTurnContent}
      steps={[...latestTurn.flatMap(message => savedSteps(messageMetadata(message).steps)), ...(terminalHere && !terminalHasRow ? liveSteps(activity,terminalHere.request_id) : [])]}
      scope={runScope} refreshKey={link} />;
  const describeNeed = (id: string) => {
    const agent = agents.find(a => a.sessions.some(c => c.id === id));
    return {
      agentKey: agent?.key,
      agent: agent ? approvalName(agent.key,agent.name) : 'Agent',
      conversation: conversations.find(c => c.id === id)?.title ?? 'The conversation title was not reported',
    };
  };
  const approvalAsk = (given: unknown, details: unknown) => {
    const wording: Record<string,string> = {write_file:'Write a file.',fs_write:'Write a file.',edit_file:'Change a file.',fs_edit:'Change a file.',run_command:'Run a command.',shell_exec:'Run a command.',delete_file:'Delete a file.',fs_move:'Move a file.',network:'Connect to a network service.'};
    // Older servers and some approval frames carry no action name.
    const action = typeof given === 'string' ? given : '';
    const ask = wording[action] ?? (action ? action.replaceAll('_',' ') : 'Review the change waiting for your approval.');
    const detail = details && typeof details === 'object' ? details as Record<string,unknown> : {};
    return ask + (wording[action] && typeof detail.path === 'string' ? ' ' + detail.path : '');
  };
  const openNeedButton = (id: string, card?: string) => <button className="link open-need" type="button" onClick={() => void openNeed(id,card)}>Open conversation</button>;
  const waitAsk = (wait: typeof workflowWaits[number]['wait']) => {
    if (isBuilderWait(wait)) {
      const approval = wait.conversation_id && builderReadStore(client, wait.conversation_id, runScope, link).records.get(wait.record_id);
      return approval ? workflowBuilderHeadline(approval) : 'The Builder needs your approval';
    }
    return ({ pc: 'An agent wants to use this PC', gate: 'A stage is waiting for your review',
      recovery: 'A stage needs help to resume' }[wait.kind] ?? wait.prompt) || 'A stage needs your decision';
  };
  // Work proposals are referenced by saved assistant messages, not by the
  // approval list. Only the identifier comes from a message, never its terms.
  const workRequests=new Map<string,{id:string;content:string;since:string}>();
  for(const [id,record] of state.records) for(const message of record.messages) {
    if(message.role!=='assistant' || !message.content.includes('bob-work-action'))continue;
    const action=parseWorkAction(message.content);
    const key=action?.preparation_id ?? action?.resource?.job_id;
    if(key && !closedWork.has(key))workRequests.set(key,{id,content:message.content,since:message.created_at});
  }
  const closeWork=(key:string)=>setClosedWork(prior=>new Set([...prior,key]));
  const needItems: NeedItem[] = [
    ...[...workRequests].map(([key,{id,content,since}])=>({id:'work:'+key,conversationId:id,kind:'A work request',...describeNeed(id),since,
      ask:key.length===64?'Allow work on this project?':'Publish the checked files?',
      content:<>{openNeedButton(id)}<WorkActionCard content={content} client={client} catalog={catalog} scope={runScope} conversationId={id} onClose={()=>closeWork(key)} onContinue={()=>{}}/></>})),
    ...jobRequests.filter(row=>!workRequests.has(row.job_id)).map(row=>({id:'job:'+row.job_id,kind:'Proposed files',agent:'Bob',conversation:'Workspace',
      ask:'Review the proposed files.',content:<JobDecision client={client} catalog={catalog} scope={runScope} proposal={row}
      update={next=>setJobRequests(rows=>rows.flatMap(item=>item.job_id!==row.job_id?[item]:next?[next]:[]))}/>})),

    ...questionNeeds.map(({id,q}) => ({id:'question:'+q.question_id,conversationId:id,kind:q.origin === 'step_limit' ? 'Bob asks' : 'A question',...describeNeed(id),ask:q.question,since:q.created_at ?? observedAt('question:'+q.question_id),
      content:<>{renderQuestion(describeNeed(id).agent,id,q.question_id)}{state.scope(id).error && <p role="alert">{portalMessage(state.scope(id).error)}</p>}{[state.scope(id).answerWarning,state.scope(id).notice,state.scope(id).confirmation].map(text=>text && <p key={text} role="status">{text}</p>)}{openNeedButton(id,'question-'+q.question_id)}</>})),
    ...approvalNeeds.flatMap(({id}) => {
      const record = state.records.get(id), builders = record?.builderApprovals ?? [];
      const generic = approvalItems.filter(a => (a.conversation_id ?? '') === id);
      const ids = [...new Set([...generic.map(a => a.id),...Object.keys(record?.approvalFrames ?? {}),...builders])].filter(key => !workflowApprovalIds.has(key) && !workflowPcIds.has(key));
      const unidentified = !builders.length && record?.builderWaiting && !knownWaits.some(w => w.conversation_id === id && (isBuilderWait(w) || w.kind === 'pc'));
      return [...ids,...(unidentified ? ['builder-wait'] : [])].map(key => {
        const approval = generic.find(a => a.id === key), builder = builderReadStore(client,id,runScope,link).records.get(key);
        const frame = record?.approvalFrames[key];
        const about = description(approval?.about ?? builder?.about ?? frame?.about);
        return {id:'approval:'+key,conversationId:id,kind:id?'An approval':'A background task',...(id?describeNeed(id):{agent:'Bob',conversation:'Background work'}),ask:about ? about.title : approval ? approvalAsk(approval.action_type,approval.details) : builder ? builderActionLabel(builder,false)+'.' : approvalAsk(frame?.action ?? 'Review the change waiting for your approval.',null),
          since:approval?.created_at ?? observedAt('approval:'+key), observed:!approval?.created_at,
          content:<>{id && openNeedButton(id,key === 'builder-wait' ? undefined : 'approval-'+key)}
            {approval ? <ApprovalsPanel single={approval} conversationLabel={sessionLabel} client={client} onOpenConversation={openNeed} onBusy={approvalBusyChanged} session={approvalSession.current} /> :
            builders.includes(key) ? <BuilderApprovalCard inbox client={client} catalog={catalog} conversationId={id} approvalId={key} scope={runScope} refreshKey={link}/> :
            <ApprovalCard about={about} raw={frame?.details}/>}</>};
      });
    }),
    ...pendingPc.filter(({request}) => !workflowPcIds.has(request.id)).map(card => {
      const r = card.request;
      const ask = ({ 'pc.info':"Share this PC's hardware summary.",'pc.read':'Read a file on this PC.','pc.list':'List a folder on this PC.',
        'pc.write':'Write a file on this PC.','pc.run':'Run a command on this PC.','pc.open':'Open a file or link on this PC.',
        'pc.edit':'Change part of a file on this PC.','pc.search':'Search files on this PC.',
        'pc.local':localAsk(r.args) }[r.operation] ?? 'Review an action on this PC.');
      return {id:'pc:'+r.id,conversationId:r.conversation_id,kind:'An action on this PC',...describeNeed(r.conversation_id),agent:permissionName(r.agent),ask:[description(card.about)?.title ?? ask, stepTarget(JSON.stringify(r.args))].filter(Boolean).join(' '),
        since:r.created_at ? r.created_at*1000 : observedAt('pc:'+r.id),observed:!r.created_at,
        content:<>{openNeedButton(r.conversation_id,'pc-'+r.id)}<PcCard card={card} invoke={invoke} refresh={refreshPc} /></>};
    }),
    ...workflowProposals.map(([id,p]) => ({id:'proposal:'+id,kind:'A workflow waiting to start',agent:p.source.name,conversation:p.source.conversationId ? describeNeed(p.source.conversationId).conversation : 'From the Library',ask:String(p.proposal.coverage.inputs.task ?? p.proposal.coverage.definition.summary),since:p.proposal.created_at ?? new Date(Date.parse(p.proposal.expires_at)-15*60000).toISOString(),content:<WorkflowProposalCard id={id} source={p.source} taskShown />})),
    ...workflowWaits.map(({run,wait,expired}) => ({id:'workflow-wait:'+wait.wait_id,standalone:true as const,name:run.name,ask:waitAsk(wait),
      expired,since:observedAt('workflow-wait:'+wait.wait_id),content:<WorkflowWaitCard wait={wait} run={run} inbox />})),
    ...pausedWorkflows.map(run => ({id:'workflow:'+run.id,name:run.name,kind:'A workflow that is paused',...describeNeed(run.origin_conversation_id ?? ''),
      ask:run.reason?.replaceAll('_',' ') || run.name,since:run.updated_at,content:<WorkflowRunView id={run.id} embedded />})),
  ];
  const activeNeeds = needItems.filter(actionableNeed);
  const needsCount = activeNeeds.length;
  useEffect(()=>{
    if (waitingOpen && (!needsCount || !customStyles)) showWaiting(false);
  },[needsCount,customStyles,waitingOpen]);
  const needsWork = activeNeeds.map(needWork);
  const needsWorkById = new Map(needsWork.map(item => [item.id, item]));
  const workItems = [
    ...[...workflows.summaries.values()].map(run => workflowWork(workflows, run,
      workflowWaits.filter(row => row.run.id === run.id && !row.expired)
        .map(row => needsWorkById.get('workflow-wait:' + row.wait.wait_id)).find(Boolean) ?? needsWorkById.get('workflow:' + run.id))),
    ...managedRuns.map(run => {
      const need = activeNeeds.find(item => !item.standalone && item.conversationId === run.session.id);
      return managedWork(run, need && needsWorkById.get(need.id));
    }),
  ];
  const workById = new Map(workItems.map(item => [item.id, item]));
  const { lookedAt, mark } = useSeenWork(hello ? runScope : null, workItems);
  const [reportVisit, setReportVisit] = useState<{ id: string; scope: string; visit: number; reports: Map<string, string> } | null>(null);
  useEffect(() => {
    const id = conversation?.id;
    if (!id || view !== 'chat') return;
    const reports = new Map<string, string>();
    for (const message of messages) {
      const metadata = messageMetadata(message);
      if (message.role === 'assistant' && metadata.kind === 'workflow_report' && metadata.author === 'workflow_controller' &&
          typeof metadata.run_id === 'string' && typeof metadata.report_digest === 'string') reports.set(metadata.run_id, metadata.report_digest);
    }
    setReportVisit(reports.size ? { id, scope: runScope, visit: conversationVisit, reports } : null);
    const seen: WorkStatusItem[] = [];
    for (const run of managedRuns) {
      const item = workById.get(managedWorkId(run.id));
      if (item?.result && (run.session.id === id || run.origin === id && run.report === 'sent' &&
          messages.some(message => message.role === 'user' && message.content === run.reportText))) seen.push(item);
    }
    mark(seen);
    // A live report in an already-open chat does not silently clear its light.
  }, [conversation?.id, conversationVisit, view, runScope]);
  useEffect(() => {
    if (view !== 'chat' || !reportVisit || reportVisit.scope !== runScope ||
        reportVisit.id !== conversation?.id || reportVisit.visit !== conversationVisit) return;
    const seen: WorkStatusItem[] = [];
    for (const [id, digest] of reportVisit.reports) {
      if (workflows.summaries.get(id)?.origin_conversation_id !== reportVisit.id) continue;
      const item = workById.get(workflowWorkId(id));
      const key = 'report:' + digest;
      if (item?.result && (item.result.key === key || item.result.key === item.result.transition)) {
        seen.push({ ...item, result: { ...item.result, key } });
      }
    }
    mark(seen);
  }, [reportVisit, workflowVersion, runScope, view, conversation?.id, conversationVisit]);
  useEffect(() => {
    if (view === 'work-run' && workRun?.scope === runScope) document.getElementById('work-run')?.focus();
  }, [view, workRun, runScope]);
  function openNeedsCard(id?: string) {
    setNeedsCardTarget(id ?? null);
    setView('needs');
    setPanel(null);
    setNeedsNow(Date.now());
  }
  function openRunWork(item: WorkStatusItem) {
    if (item.id.startsWith('workflow:')) {
      setWorkRun({ id: item.id.slice('workflow:'.length), from: view === 'work-run' ? workRun?.from ?? 'chat' : view, scope: runScope });
      setView('work-run');
    } else {
      const managed = managedRuns.find(run => managedWorkId(run.id) === item.id);
      if (managed) void openNeed(managed.session.id);
    }
  }
  function openWorkStatus(item: WorkStatusItem) {
    if (item.status === 'needs') openNeedsCard(item.needId);
    else openRunWork(item);
  }
  function bubbleWork(action: BobAction, index: number, conversationId: string, messageId: string) {
    if (action.type !== 'handoff') return null;
    const item = workById.get(managedWorkId(actionCardId(conversationId, messageId, index)));
    return item && <WorkStatusStrip item={item} onOpen={() => openWorkStatus(item)} />;
  }
  function focusMessage() {
    (window.requestAnimationFrame ?? window.setTimeout)(()=>document.getElementById('composer')?.focus());
  }
  const lastPress = useRef({id:'',at:0});
  async function visit(id:string) {
    const pressed = performance.now();
    if (id.startsWith('action:')) {
      const item=entries(look).get(id)?.item;
      if (!item) return;
      const target=line(item.open);
      if (target && !target.startsWith('action:')) {
        if (!target.startsWith('page:') || entries(look).has(target)) await visit(target);
        return;
      }
      const agent=agents.find(a=>a.key && a.key===item.agent && a.allowed);
      const text=line(item.text);
      if (!agent || !text) { windowNotice('Edit this button to choose an available agent and a message.'); return; }
      const owner=looks.get().owner;
      const session=agent.sessions.find(c=>c.id===conversationRef.current?.id) ?? agent.sessions[0];
      setView('chat'); setPanel(null);
      if (!session) {
        if (!await newSession(agent)) return;
      } else if (session.id!==conversationRef.current?.id) await openConversation(session.id);
      const current=conversationRef.current;
      if (!current || (session && current.id!==session.id) || current.face_id!==agent.key || owner!==looks.get().owner) return;
      const scoped=state.scope(current.id);
      const send=item.send===true && await familiar(owner,agent.key,text);
      if (owner!==looks.get().owner || conversationRef.current?.id!==current.id ||
          entries(looks.get().look).get(id)?.item !== item) return;
      scoped.setFace(agent.key);
      if (send && !preferences.isSaving(current.id) && (chats || !composerLocked({
        sending:scoped.sending,stopping:scoped.stopping,approvalBusy:scoped.approvalBusy,
        inFlight:inFlight(scoped.turn)||scoped.queuedTurns.some(row=>row.phase==='admitting'),unknownOutcome:!!scoped.fault?.sent,
      }))) {
        if (lastPress.current.id===id && Math.abs(pressed-lastPress.current.at)<500) return;
        lastPress.current={id,at:pressed};
        await submit(text,true);
      } else scoped.setInput(prior=>!prior.trim() ? text : prior.includes(text) ? prior : prior.trimEnd()+'\n\n'+text);
      focusMessage();
      return;
    }
    if (id.startsWith('conversation:')) {
      const target=id.slice('conversation:'.length);
      if (target) await openNeed(target);
      return;
    }
    if (id==='needs') return openNeedsCard();
    if (id==='agents') id='chat';
    if (id==='board') id='projects';
    if (id==='workspace') setWorkspaceOpened(true);
    if (id==='tasks' && desk?.has('today') && desk.date!==desk.today) desk.select(desk.today);
    if (['home','running','tasks','projects','workspace','memory','library','local','settings','chat'].includes(id) ||
        id.startsWith('page:') && entries(looks.get().look).has(id)) {
      setPanel(null);
      setView(id as View);
    }
  }
  function runShortcut(id:string) {
    if (id==='list' || id==='inspector') {
      const side=id==='list'?'left':'right';
      if (view==='chat'||collapsed[side]) togglePanel(side);
      setView('chat'); setPanel(null);
    } else if (id==='focusComposer') {
      setView('chat'); setPanel(null); focusMessage();
    } else if (id==='newSession') {
      const who=selectedAgent ?? agents.find(a=>a.allowed);
      if (who?.allowed && !navLocked && !linkDown) {
        setView('chat'); setPanel(null); void newSession(who).then(focusMessage);
      }
    } else if (id==='stop') {
      if (conversation && (reply||live||wakeLive||serverRunning) && !stopping) void stop();
    } else void visit(id);
  }
  const attentionText = stuck ? repair.status!.observation.observed : '';
  const needsFailures = [...new Set([jobReadError,approvalReadError,pcReadError,needsReadError,questionsReadError,workflows.error ? 'Workflow proposals could not be checked.' : '',workflows.runsError,
    ...Object.entries(builderReadErrors).filter(([,error]) => error).map(([id]) => 'Approvals in '+describeNeed(id).conversation+' could not be checked.'),
    link !== 'ready' ? 'Questions could not be checked because the connection to Bob is unavailable.' : '',
   ].filter(Boolean))];
  const checkingHome = linkDown ? 'Can’t check while Bob is offline.' :
    link!=='ready' || (!approvalCheckedAt && !approvalReadError) || (!pcCheckedAt && !pcReadError) ? 'Checking…' :
    needsFailures.length ? 'Not everything could be checked.' : '';
  const itemAgent = (item:CalendarItem) => item.who==='agent' ? agentOf(item,desk?.store.snapshot.today?.date===desk?.today ? desk?.store.snapshot.today?.entries : desk?.store.snapshot.calendar?.entries,look.agents as Patch) : item.face_id;
  const homeAgentName = (key?:string|null) => nickname(key ?? '') || agents.find(a=>a.key===(key ?? ''))?.name;
  const {savedCards, duplicates} = useMemo(()=>{
    const seen = new Set<string>(), duplicates = new Map<string,string[]>();
    if (conversation) for (const row of transcript) {
      if (row.role !== 'assistant') continue;
      const ids = builderApprovalIds(row.content,conversation.id);
      const repeated = ids.filter(id=>seen.has(id));
      if (repeated.length) duplicates.set(row.id,repeated);
      for (const id of ids) seen.add(id);
    }
    return {savedCards:Array.from(seen),duplicates};
  },[transcript,conversation?.id]);
  const shownCards = conversation && terminalHere && !terminalHasRow ?
    savedCards.concat(builderApprovalIds(terminalHere.partial,conversation.id)) : savedCards;
  const {answered,retried} = useMemo(()=>{
    const answered = new Set(endedRequests), retried = new Set<string>();
    let asked = '';
    for (const row of transcript) {
      const meta = messageMetadata(row), rid = meta.request_id;
      // Older Bobs saved replies without the id of their message.
      if (row.role==='assistant' && !rid && meta.kind!=='pre_question' && asked) answered.add(asked);
      asked = row.role==='user' && typeof rid==='string' ? rid : '';
      if (typeof rid!=='string') continue;
      if (row.stopped_reason || meta.stopped_reason || meta.failure ||
          row.role==='assistant' && meta.kind!=='pre_question') answered.add(rid);
      if (row.role==='user' && rid.startsWith('retry:')) retried.add(rid.slice(6,rid.lastIndexOf(':')));
    }
    for (const item of [...waiting,...outgoing]) {
      const rid = item.request_id;
      if (rid.startsWith('retry:') && !('status' in item && item.status==='refused'))
        retried.add(rid.slice(6,rid.lastIndexOf(':')));
    }
    return {answered,retried};
  },[transcript,endedRequests,waiting,outgoing]);
  function unanswered(row:Message, meta:Record<string,unknown>) {
    const rid = meta.request_id;
    if (row.role!=='user' || row.stopped_reason || meta.stopped_reason || meta.failure || meta.kind==='operator_answer' || meta.kind==='workflow_stage' ||
        meta.turn_origin==='wake' || retried.has(row.id)) return false;
    if (typeof rid!=='string' || !rid) return meta.not_answered===true;
    if (answered.has(rid) || stoppedQuestions[rid] ||
        terminalHere?.request_id===rid && (terminalHere.kind==='transport' || terminalHere.kind==='stopped' ||
          terminalHere.failure || terminalHere.stopped_reason) ||
        [reply?.request_id,live?.request_id,pendingHere?.request_id].includes(rid) ||
        waiting.some(item=>item.request_id===rid) || outgoing.some(item=>item.request_id===rid && item.status!=='refused')) return false;
    return (meta.not_answered===true || restartRequests.includes(rid) || chats && (row!==latestMessage || checkedLast)) &&
      !(conversation && chats?.stopped(conversation.id,rid));
  }
  // Late decisions may belong to any saved reply. Invalidate the cached rows
  // only when the state of an action changes.
  const actionStates = JSON.stringify([...builder.records].map(([id,r])=>[id,r.state,r.execution_state,stoppedBeforeStart(r)]));
  const questionRows = new Map<string,string>();
  if (Object.keys(stoppedQuestions).length) {
    for (const row of transcript) {
      const rid = String(messageMetadata(row).request_id);
      if (stoppedQuestions[rid] && (row.role==='assistant' || row.role==='user' && !questionRows.has(rid))) questionRows.set(rid,row.id);
    }
  }
  function currentAnswer(text:string, latest=true) {
    if (!conversation || !text.includes('Waiting for you')) return text;
    const actions = builderApprovalIds(text,conversation.id).map(id=>builder.records.get(id));
    if (!actions.length) return text;
    text = settledAnswer(text,actions.flatMap(row=>row ?? []));
    const running = actions.some(row=>row?.execution_state==='running');
    const stopped = actions.some(row=>row?.state==='stopped' || row?.execution_state==='stopped');
    if (!running && !stopped && !(latest && stoppedLatest)) return text;
    return text.replace(/^Waiting for you to decide\.$/m,running?'Running':stopped?'':'Stopped');
  }
  // Saved rows outlive a render. Their buttons go through here and always see the present state.
  const actions = {chooseOption,makeTask,startHandoff,replyAction,retryReply,submit,newSession,runCommand};
  const rowActions = useRef(actions);
  rowActions.current = actions;
  // A card of a run that is not settled shows live state. Then draw every time.
  const liveRuns = managedRuns.some(run=>run.origin===conversation?.id && (run.report!=='sent' || !!state.records.get(run.session.id)?.turn.stream)) ? {} : null;
  // Keep the saved transcript stable during composer edits. Live and queued rows
  // are rendered separately. A new history snapshot invalidates the whole list.
  const managedStatus = workItems.map(item=>[item.id,item.status].join(':')).join('|');
  // The PC steps go under the last reply before the owner's next message.
  const written = (row?:Message) => row ? +new Date(row.created_at) || 0 : 0;
  const spoken = transcript.filter(row=>!isWakeNote(row));
  const lastWritten = written([...spoken].reverse().find(row=>row.role==='user'));
  const stepsUnder = (id:string) => {
    const at = spoken.findIndex(row=>row.id===id), next = spoken[at+1];
    if (at<0 || spoken[at].role!=='assistant' || next && next.role!=='user') return null;
    return <PcWorkHere from={written(spoken.slice(0,at).reverse().find(row=>row.role==='user'))} to={next && written(next)}/>;
  };
  const newWork = spoken[spoken.length-1]?.role!=='assistant';
  // The messages and steps carry Bob's time, the moment of sending this PC's.
  const sentHere = sentAt.current.chat===conversation?.id ? sentAt.current.at + (pcQueue.link?.clock_ms ?? 0) : 0;
  const pcWork = {queue:pcQueue,conversationId:conversation?.id,invoke,refresh:refreshPc,sentAt:pendingHere || outgoing.length ? sentHere : 0};
  // What the replies changed, with the way back. A Bob without such a record shows the steps as before.
  const changesStore = useChangesStore(client, conversation?.id, runScope, !!hello && (builderConversation || messages.some(row=>row.content?.includes('bob-builder-approval')) ||
    Object.values(pcQueue.outcomes).some(row=>row.conversation_id===conversation?.id)), link==='ready', builder.mode?.changes, idle ? messages.length : 0);
  const changeActions = {run:ownerAction.run,undo:async (requestId:string) => { try { return await invoke('pc_undo',{requestId}); } finally { await refreshPc(); } },
    see:(target:{reply?:string;steps?:string[]}) => { if (conversation) openPage({kind:'changes',conversation:conversation.id,...target}); }};
  const latestActions = useRef(changeActions);
  latestActions.current = changeActions;
  const changes = useMemo<Changes|null>(()=>changesStore && {store:changesStore,outcomes:pcQueue.outcomes,
    run:(...args) => latestActions.current.run(...args),undo:step => latestActions.current.undo(step),see:target => latestActions.current.see(target),
    asked:reply => (transcript.find(row=>row.role==='user' && messageMetadata(row).request_id===reply)?.content ?? '').replace(/\s+/g,' ').trim().slice(0,90)},
    [changesStore,pcQueue.outcomes,transcript]);
  // Lines of commands stand where they were typed. Below the running reply they stay in view; a card that waits comes last.
  const notices = conversation ? commandNotices.get(conversation.id) ?? [] : [];
  const noticePlace = (item:CommandNotice) => {
    if (item.request) {
      if ([live?.request_id,pendingHere?.request_id,reply?.request_id].includes(item.request) || outgoing.some(row=>row.request_id===item.request)) return 'end';
      const turn = transcript.filter(row=>!isWakeNote(row) && messageMetadata(row).request_id===item.request);
      const row = turn.reverse().find(row=>row.role==='assistant') ?? (terminalHere?.request_id===item.request ? undefined : turn[0]);
      if (row) return row.id;
      if (terminalHere?.request_id===item.request) return 'end';
    }
    if (!item.request && !item.after) return 'start';
    if (transcript.some(row=>row.id===item.after)) return item.after;
    const before = [...transcript].reverse().find(row=>written(row) && written(row)<=item.at);
    return before?.id ?? (hasMore ? undefined : 'start');
  };
  const placedNotices = new Map<string|undefined,CommandNotice[]>();
  for (const item of notices) { const at = noticePlace(item); placedNotices.set(at,[...placedNotices.get(at) ?? [],item]); }
  const noticesAt = (at:string) => placedNotices.get(at)?.map(item =>
    <SlashCommandNotice key={'command-'+item.id} notice={item} pro={look.detail === 'pro'}
      busy={commandPending || !commands} onChoice={text => void rowActions.current.runCommand(text, undefined, item.id)} />) ?? [];
  const cardInReply = !!conversation && approvalCount(conversation.id)>0;
  const noticePlaces = JSON.stringify([...placedNotices].map(([at,rows])=>[at,rows.map(row=>[row.id,row.chosen])]));
  // Several messages can belong to one reply. What it changed stands under the last.
  const lastOfReply = useMemo(()=>new Map(transcript.flatMap(row=>row.role==='assistant' ? [[messageMetadata(row).request_id,row.id] as const] : [])),[transcript]);
  const historyRows = useMemo(()=>transcript.map((message,index) => {
              if (isWakeNote(message)) return null;
              const reportMetadata = messageMetadata(message);
              const failure=message.role==='assistant' &&
                (readFailure(reportMetadata.failure,message.created_at) || (terminalHere?.message_id===message.id && terminalHere.failure));
              const why = wakeLabels.get(message.id);
              const stageMessage = reportMetadata.kind === 'workflow_stage';
              const observedOutcome = conversation ? state.scope(conversation.id).replyOutcomes[message.id] : undefined;
              if (message.role === 'assistant' && reportMetadata?.kind === 'workflow_report' && reportMetadata.author === 'workflow_controller' && typeof reportMetadata.run_id === 'string') {
                return workflows.summaries.has(reportMetadata.run_id) ? null : <article key={message.id} className="msg assistant"><WorkflowRunView id={reportMetadata.run_id} embedded /></article>;
              }
              const readbackPending =
                typeof message.metadata === 'object' &&
                message.metadata !== null &&
                'history_readback' in (message.metadata as Record<string, unknown>);
              const provenance = conversation
                ? `${messageProvenance(conversation.id, message.id)}${readbackPending ? ' · not yet readable from history' : ''}`
                : `bob:message:${message.id}`;
              const assistantBody = (message.content || !(message.stopped_reason ?? reportMetadata?.stopped_reason)) && <AssistantBody
                content={currentAnswer(txt(message.content, 'no content returned'),message===lastAssistant)}
                actions={conversation ? { conversationId: conversation.id, messageId: message.id, proposerName: `the ${agentName}`, streaming: readbackPending, faces: catalog?.faces ?? [], store: calendarStore,
                  onTasks: () => { setView('tasks'); setPanel(null); }, onHandoff: (...args) => rowActions.current.startHandoff(...args), managedRun: renderManagedRun } : undefined}
                onChoose={text => rowActions.current.chooseOption(text)}
                work={conversation && !workflowStageConversation ? (action, index) => bubbleWork(action, index, conversation.id, message.id) : undefined}
              />;
              const stoppedAction = message.role==='assistant' && conversation && message.content.includes('bob-builder-approval') &&
                builderApprovalIds(message.content,conversation.id).map(id=>builder.records.get(id)).find(row=>row && stoppedBeforeStart(row));
              const author = sender(message);
              const agent = agents.find(a=>a.key===author);
              const name = nickname(author) || agent?.name || author.charAt(0).toUpperCase()+author.slice(1);
              const prior = previousMessage;
              previousMessage = message;
              const date = new Date(message.created_at);
              const previousDay = prior ? new Date(prior.created_at) : new Date();
              const dayChanged = Number.isFinite(+date) && Number.isFinite(+previousDay) &&
                previousDay.toDateString()!==date.toDateString();
              const grouped = prior && !dayChanged && prior.role===message.role && sender(prior)===author;
              const time = look.thread.show.times && chatTime(message.created_at,look.thread.clock);
              const who = message.role === 'user' ? (reportAgent(message.content) ? 'Report' : 'You') :
                message.role==='assistant' ? name : txt(message.role);
              return (
                <Fragment key={message.id}>
                {dayChanged && <div className="session-divider" role="separator">
                  <span>{date.toLocaleDateString(undefined,{weekday:'short',day:'numeric',month:'short',year:'numeric'})}</span>
                </div>}
                <article data-message-id={message.id} data-look="message" data-id={message.id} aria-label={who} className={`msg ${message.role}${grouped?' grouped':''}${stageMessage ? ' workflow-stage-message' : ''}`}>
                  <h2 className={!showNames && !time ? 'sr-only' : undefined}>
                    <span className={showNames?'message-author':'sr-only'}>
                      {showNames && message.role==='assistant' && <Avatar agent={{key:author,name}} size={26}/>}
                      {who}
                    </span>
                    {time && <time dateTime={message.created_at}>{showNames && ' · '}{time}</time>}
                  </h2>
                  {message.role === 'assistant' && !workflowStageConversation && <MessageActions provenance={provenance} onTask={() => rowActions.current.makeTask(message)} />}
                  {why && <WakeReplyReason reason={why} pro={look.detail === 'pro'} />}
                  {message.role === 'assistant' ? (
                    failure ? <>{failure.partial && assistantBody}{failureCard(failure,index,typeof reportMetadata.request_id==='string'?reportMetadata.request_id:undefined)}</> :
                    stageMessage ? <WorkflowStageAnswer content={message.content}>{assistantBody}</WorkflowStageAnswer> : assistantBody
                  ) : message.role === 'user' ? (
                    stageMessage ? <WorkflowStageInput content={message.content} /> :
                      reportAgent(message.content) ? <details className="managed-report"><summary>{reportAgent(message.content)} report sent to {agentName}</summary><pre>{message.content}</pre></details> : <UserAnswer content={txt(message.content, 'no content returned')} />
                  ) : (
                    <p className="content">{txt(message.content, 'no content returned')}</p>
                  )}
                  {message.role==='assistant' && conversation && <ReplySteps owner={chats ? '' : ownerIdentity.current} chat={conversation.id} id={message.id} metadata={reportMetadata} stoppedTool={stoppedAction ? stoppedAction.summary : undefined} saved={message.created_at} showChanges={builderConversation && !message.content.includes('bob-builder-approval')}/>}
                  {lastOfReply.get(reportMetadata.request_id)===message.id && <ReplyChanges reply={reportMetadata.request_id}/>}
                  {unanswered(message,reportMetadata) && <div role="status">Bob could not answer this message.{' '}{pcHolds && PC_RUNS_ON+' '}
                    {chats && conversation && typeof reportMetadata.request_id==='string' && <button type="button"
                      disabled={linkDown || pcHolds || outgoing.some(item=>item.request_id===reportMetadata.request_id && item.status!=='refused')}
                      onClick={()=>{newest(); setNotice(''); chats.retryPrompt(conversation.id,String(reportMetadata.request_id),message.content);}}>Try again</button>}</div>}
                  {message.role==='user' && retried.has(message.id) && <p className="subtle">You sent this again below.</p>}
                  {questionRows.get(String(reportMetadata.request_id))===message.id &&
                    !message.content.includes(stoppedQuestions[String(reportMetadata.request_id)]) && <blockquote>{stoppedQuestions[String(reportMetadata.request_id)]}</blockquote>}
                  {message.role === 'user' && queuedTurns.some(row => row.phase === 'waiting' && row.requestId === reportMetadata.request_id) &&
                    <p className="subtle queued-message" role="status">{QUEUED_LINE}</p>}
                  {message.role === 'assistant' && <TeamProposalCard
                    content={message.content} client={client} catalog={catalog} scope={runScope}
                    onRun={seed => { setRunsSeed({ ...seed, ...(conversation?.id ? { conversation_id: conversation.id } : {}), ...(conversation?.project_id ? { project_id: conversation.project_id } : {}) }); setPanel('runs'); }} />}
                  {message.role === 'assistant' && !readbackPending && <WorkflowDraftReview content={message.content} />}
                  {message.role === 'assistant' && <WorkActionCard content={message.content} client={client} catalog={catalog} scope={runScope} conversationId={conversation?.id} onClose={()=>{const a=parseWorkAction(message.content);closeWork(a?.preparation_id ?? a?.resource?.job_id ?? '')}} onContinue={text=>setInput(prior=>prior?prior+'\n'+text:text)} />}
                  {message.role === 'assistant' && conversation && !workflowStageConversation && <BuilderApprovalCards exclude={duplicates.get(message.id)} stopped={stoppedLatest && message.id===lastAssistant?.id} content={message.content} client={client} catalog={catalog} conversationId={conversation.id} scope={runScope} refreshKey={link} libraryStore={libraryStore} />}
                  {completedLatest && latestAnswerStored && message.id === lastAssistant?.id && (!terminalHere?.partial || terminalHasRow) && finish(message.content)}
                  {!failure && message.role === 'assistant' && !(builderConversation && stoppedLatest && message.id===lastAssistant?.id) && <ReplyStatus
                    onRetry={() => void rowActions.current.replyAction(() => rowActions.current.retryReply(index,typeof reportMetadata.request_id === 'string' ? reportMetadata.request_id : undefined))}
                    stoppedReason={message.stopped_reason ?? reportMetadata?.stopped_reason ?? observedOutcome?.stopped_reason ?? (terminalHere?.message_id === message.id ? terminalHere.stopped_reason : undefined)}
                    extensions={reportMetadata?.step_extensions ?? observedOutcome?.step_extensions ?? (terminalHere?.message_id === message.id ? terminalHere.step_extensions : undefined)}
                    held={pcHolds} latest={message.id === latestMessage?.id && idle} disabled={locked || !conversation} onContinue={() => void rowActions.current.replyAction(() => rowActions.current.submit('continue',true))} />}
                  {!failure && look.thread.show.model && message.role === 'assistant' && typeof reportMetadata?.backend === 'string' && typeof reportMetadata?.model === 'string' && reportMetadata.backend && reportMetadata.model && <p className="model-receipt">Answered by {modelName({backend: reportMetadata.backend, model: reportMetadata.model}, catalog)}</p>}
                   {(message.role !== 'assistant' || workflowStageConversation) && <details className="prov">
                    <summary>source</summary>
                    <small className="provenance">{provenance}</small>
                   </details>}
                </article>
                {stepsUnder(message.id)}
                </Fragment>
              );
            }).flatMap((row,index) => [row,...noticesAt(transcript[index].id)]), [transcript,noticePlaces,commandPending,commands,pcHolds,conversation,look,agentName,showNames,workflowVersion,workflowStageConversation,terminalHere,
    terminalHasRow,catalog,calendarStore,client,libraryStore,link,runScope,queuedTurns,completedLatest,stoppedLatest,
    idle,checkedLast,answered,retried,waiting,reply?.request_id,live?.request_id,pendingHere?.request_id,actionRunning,actionStates,stoppedQuestions,locked,managedRuns,managedStatus,pcQueue,approvalCounts,restartRequests,chats,outgoing,linkDown,view,closedWork,liveRuns]);
  const workingSessions = new Set(managedRuns.filter(run=>workById.get(managedWorkId(run.id))?.status==='working')
    .map(run=>run.session.id));
  return (
    <ExperienceContext.Provider value={look.detail === 'pro' ? 'pro' : 'simple'}>
    <Decisions.Provider value={{agentName:permissionName,report:reportDecision,ask:(title,id,body)=>void workOn({kind:'approval',title,body:body ?? '',conversation_id:id},'ask')}}>
    <WorkflowContext.Provider value={{store:workflows,catalog,connection:link,
      onAnswered:(id,questionId) => { if (id) { const scoped=state.scope(id); const remaining=scoped.questions.filter(q => q.question_id !== questionId); scoped.setQuestions(remaining); scoped.setQuestion(remaining[0] ?? null); } },
       onOpen:(id,card) => { if (id) void openNeed(id,card); }, conversationTitle:id => conversations.find(c => c.id === id)?.title || 'the conversation that started this run',
       projectName:id => projectRows.find(project => project.id === id)?.name,
       onViewResult:id => { const item = workById.get(workflowWorkId(id)); if (item) mark([item]); },
       chatRunStatus:id => {
         const item = workById.get(workflowWorkId(id));
         return item && { item, link: <WorkStatusLink item={item} onOpen={() => openWorkStatus(item)} /> };
       },
      onFresh:(id,text) => { if (id) { bind(id).setInput(text); void openNeed(id); } },
      pc:(id,recordId) => {
        const card = pendingPc.find(card => card.request.id === recordId && card.request.conversation_id === id);
        return card ? <PcCard card={card} invoke={invoke} refresh={refreshPc} /> : null;
      }}}>
    <ProviderRestartClient.Provider value={client}>
    <WorkspaceFileProvider scope={`${runScope}:${conversation?.id}`} projectId={builderConversation ? conversation?.project_id ?? null : null}
      client={client} online={link === 'ready' && !linkDown}
      completedTurn={completedLatest ? terminalHere?.request_id ? `request:${terminalHere.request_id}` : `history:${messages[lastUserIndex]?.id ?? lastAssistant?.id ?? ''}` : ''}>
    {/* Also a chat that is not in the list: a card that waits there may be answered on another device. */}
    {[...state.records].filter(([id,r]) => conversations.some(c => c.id === id) ? !!r.turn.stream || !!r.turn.pending || builderReadErrors[id] || r.builderWaiting || r.builderApprovals.length > 0 : r.builderWaiting || r.builderApprovals.length > 0)
      .map(([id,r]) => <ConversationApprovals key={id} client={client} id={id} scope={runScope} connection={link} live={!!r.turn.stream || !!r.turn.pending} onPending={builderPending} />)}
    {workflowWaits.filter(({wait}) => isBuilderWait(wait) && wait.conversation_id).map(({wait}) =>
      <WorkflowApprovalObservation key={wait.wait_id} workflows={workflows} wait={wait} connection={link} />)}
    <main
      data-rail={look.wide.rail} data-labels={desktop.labels}
      className={`portal${look.detail === 'simple' ? ' simple' : ''}`}
    >
      <Navigation.Provider value={id=>void visit(id)}>
      <PageWindowContext.Provider value={{ windows, open: openPage }}>
      <ChangesContext.Provider value={changes}>
      <Commands run={runShortcut}/>
      {ownerAction.dialog}
      {customStyles && needsCount > 0 && <WaitingNotice key={owner} items={activeNeeds}
        open={waitingOpen} show={showWaiting} refresh={()=>void checkNeeds()} />}
      <SecurityNotice />
        <Rail {...{
          hello, look, view, setView, setWorkspaceOpened, setPanel, needsCount, openNeedsCard, wedged, link:linkDown ? 'dead' : link,
          repair, status, collapsed, togglePanel
        }} />

      <div className="portal-stage">
        <header className="portal-stage-bar">
          <WorkLights groups={{ working: workItems.flatMap(item => item.workingText ? [{ ...item, status: 'working' as const, text: item.workingText }] :
            item.status === 'working' ? [item] : []), needs: needsWork,
            finished: workItems.filter(item => item.status === 'finished' && !lookedAt(item)),
            failed: workItems.filter(item => item.status === 'failed' && !lookedAt(item)) }}
            onOpen={item => item.status === 'needs' ? openNeedsCard(item.id) : openRunWork(item)} onSeen={mark}
            owner={<OwnerSessionIndicator key={runScope} client={client} catalog={catalog} eligible={ownerEligible(hello?.identity, catalog)} />} />
        </header>
        {!linkDown && !fault && windowNotices.map((text, i) => <p key={i} role="alert" className="notice window-notice">{text}</p>)}
        {!linkDown && !fault && catalogError && <p role="alert" className="notice window-notice window-fault-notice">{portalMessage(catalogError)} <button onClick={() => void reloadCatalog().catch(() => {})}>Try loading models again</button></p>}
        {!linkDown && !fault && windowError && <p role="alert" className="notice window-notice window-fault-notice"><ReadFaultText client={client} error={windowError} /></p>}
      <RuntimeUpgrade invoke={invoke} scope={JSON.stringify(hello?.identity)} onReconnect={() => void reconnectAndInspect()} reconnecting={!!busyLabel} connected={connectedCount} />
      <EmbedderWarning invoke={invoke} onSetup={()=>{setEmbedderRequest(n=>n+1);setView('settings');}} scope={JSON.stringify(hello?.identity)} />
        <ConnectionBanner {...{
          fault, restarting, setView, reconnectAndInspect, busyLabel, linkDown, windowError, invoke
        }} />

      <PcYoloBar link={pcQueue.link} invoke={invoke} />
      <PcLeftBar link={pcQueue.link} invoke={invoke} />
      <PageLines windows={windows} active={page} fix={fixPage} show={there => { windows.reveal(there); if (there.spot === LIBRARY) setView('library'); else if (there.spot !== conversation?.id || view !== 'chat') void openNeed(there.spot); }} />
      {pcYolo && <YoloQuestion busy={pcYoloBusy} onCancel={() => setPcYolo(null)} onYes={() => { setPcYoloBusy(true);
        void pcYolo().finally(() => { setPcYoloBusy(false); setPcYolo(null); }); }} />}
      {desk && <WorkNotice desk={desk} today={()=>{desk.openToday();setPanel(null);setView('tasks');}} active={['tasks','projects','library','needs'].includes(view)}/>}
      <ConnectionDown.Provider value={linkDown}>
      <Layout {...{view,panel,collapsed,reveal,activityState}} page={!!page}>
        {(view==='home'||view==='running'||view.startsWith('page:')) && <TilePage key={runScope+view} id={view}
          calendar={calendarStore} offline={linkDown} unchecked={checkingHome} faces={catalog?.faces ?? hello?.identity.faces ?? []}
          rows={{
            needs:needsWork.map((item,index)=>{
              const need=activeNeeds[index];
              return {title:item.text||item.name,note:need.standalone ? item.name : [need.agent,item.name].join(' · '),
                at:item.at,open:()=>openNeedsCard(item.id)};
            }),
            running:[
              ...conversations.filter(c=>(c.running||state.records.get(c.id)?.reply) && !workingSessions.has(c.id))
                .map(c=>({title:sessionTitle(c),note:homeAgentName(c.face_id),at:Date.parse(c.updated_at??c.created_at??''),open:()=>void openNeed(c.id)})),
              ...workItems.filter(item=>item.status==='working'||item.workingText).map(item=>{
                const run=managedRuns.find(r=>managedWorkId(r.id)===item.id);
                return {title:item.name,note:[run?.name,item.workingText??item.text].filter(Boolean).join(' · '),
                  at:item.at,open:()=>openRunWork(item)};
              }),
            ],
            agents:agents.filter(a=>a.status==='needs_you'||!(look.agents as Patch)[a.key]?.hidden)
              .map(agent=>({agent,title:nickname(agent.key)||agent.name,open:()=>{setView('chat');setPanel(null);openAgent(agent)}})),
            threads:conversations.map(c=>({title:sessionTitle(c),note:homePreview(c),
              at:Date.parse(c.updated_at??c.created_at??''),open:()=>void openNeed(c.id)})),
            tasks:desk?.has('today') ? (desk.store.snapshot.today?.date===desk.today ? desk.store.snapshot.today.items :
              desk.store.snapshot.calendar?.items.filter(item=>item.date===desk.today) ?? []).map(item=>({
                title:item.title,at:item.start?.length>10?Date.parse(item.start):NaN,
                note:[itemAgent(item) ? homeAgentName(itemAgent(item)) || faceLabel(itemAgent(item)!) : item.kind==='task' ? 'Task' :
                  item.kind==='timer' ? 'Timer' : item.who==='agent' ? 'Team' : 'You',item.project_name].filter(Boolean).join(' · '),
                state:['done','ran','finished'].includes(item.state)?'Done':undefined,
              })) : undefined,
          }}/>}
        {view === 'needs' && <NeedsYouPage items={needItems} failures={linkDown ? [] : needsFailures} checkedAt={needsCheckedAt ?? (approvalCheckedAt && pcCheckedAt ? Math.min(approvalCheckedAt,pcCheckedAt) : null)}
          checking={linkDown || needsChecking || link === 'connecting' || (!approvalCheckedAt && !approvalReadError) || (!pcCheckedAt && !pcReadError) || (workflowEnabled && !workflows.discoveredAt && !workflows.runsError && !workflows.error)} onRefresh={() => {void checkNeeds();void desk?.refresh();}} store={workflows} notice={<><WorkflowDecisionNotice />{inboxNotice && <p role="status" id="needs-result" tabIndex={-1} className="needs-result">{inboxNotice} <button onClick={()=>setInboxNotice('')}>Close</button></p>}</>}
          today={desk?.has('decided.list') && <DecidedToday key={desk.key} desk={desk} openChat={openDecisionChat} />}
          decisions={desk?.has('decided.list') ? [] : results.map(d=>({...d,open:d.chat?()=>openDecisionChat(d.chat!):undefined}))}
          pcActivity={<PcPhoneActivity queue={pcQueue} invoke={invoke} refresh={refreshPc} onOpen={id => void openNeed(id)} />}
          target={needsCardTarget} onFocused={() => setNeedsCardTarget(null)} />}
        {view === 'work-run' && workRun?.scope === runScope && <section id="work-run" className="work-run-page" aria-label="Open workflow run" tabIndex={-1}>
          <button type="button" className="link" onClick={() => setView(workRun.from)}>Back</button>
          <WorkflowRunView key={workRun.id} id={workRun.id} />
        </section>}
        {view === 'settings' && (
          <div className="tasks-slot">
            <SettingsView desk={desk}
              client={client}
              invoke={invoke}
              hello={hello}
              catalog={catalog}
              onConfigured={reloadCatalog}
              modelSetupRequest={modelSetupRequest} embedderRequest={embedderRequest} pcRequest={pcRequest}
              profiles={profiles}
              onProfiles={onProfiles}
              onReconnect={() => void reconnectAndInspect()}
              onConnectionSaved={(payload) => { onConnection?.(payload); resetOwnerReads(); setHello(null); void connect(); }}
              developerNotes={<details className="set-card"><summary>Developer notes: known gaps</summary><GapsPanel serverGaps={hello?.gaps ?? []} onWorkOn={(item,mode) => void workOn(item,mode)} /></details>}
              pendingApprovals={Object.values(approvalCounts).reduce((sum, n) => sum + n, 0)}
            />
          </div>
        )}
        {view === 'local' && (
          <div className="tasks-slot">
            <LocalView invoke={invoke} />
          </div>
        )}
        {!hello && !desk && ['library','projects','tasks'].includes(view) && <div className="tasks-slot"><ListState loading>Loading…</ListState></div>}
        {view === 'library' && (hello||desk) && (
          <div className="tasks-slot">
            <LibraryView key={desk?.key} desk={desk?.has('library.list')?desk:null} target={libraryTarget} onTarget={()=>targetLibrary(undefined)}
              client={client}
              store={libraryStore}
              boardStore={boardStore}
              onPlan={planApp}
              onAsk={askAboutApp}
              onSendSketch={sendSketch}
              onOpenFolder={(path) => {
                setWorkspaceOpened(true);
                setView('workspace');
                setFolderRequest((prior) => ({ path, n: (prior?.n ?? 0) + 1 }));
              }}
              onOpenProjects={() => setView('projects')}
            />
          </div>
        )}
        {view === 'memory' && (
          <div className="tasks-slot">
            {!hello ? <ListState loading>Open Memory to see your notes.</ListState> : <MemoryExplorer key={runScope} refresh={connectedCount} client={client} invoke={invoke} cache={memoryCache.current} operations={hello.operations ?? {}} onAsk={(items, mode) => void askAboutMemory(items, mode)} />}
          </div>
        )}
        {view === 'projects' && (hello||desk) && (
          <div className="tasks-slot">
            <ProjectsBoard offers={hello?.offers} key={desk?.key} desk={desk?.has('projects.board')?desk:null}
              openApp={id=>{targetLibrary(id);setView('library');}}
              client={client}
              catalog={catalog} identity={hello?.identity} scope={runScope}
              store={boardStore}
              conversations={conversations}
              openConversationId={conversation?.id ?? null}
              onPickUp={pickUpProject}
              onAskPm={askPmAboutBoard}
              onOpenSession={(id) => void openConversation(id)}
              onAssigned={() => {
                void refreshList().catch(() => undefined);
                if (conversationRef.current) void openConversation(conversationRef.current.id);
              }}
            />
          </div>
        )}
        {view === 'tasks' && (hello||desk) && (
          <div className="tasks-slot">
            {!linkDown && calendarError && <p role="alert"><ReadFaultText client={client} error={calendarError} fallback={`${portalMessage(calendarError)} ${portalMessage(calendarError.hint, '')}`} /></p>}
            {desk && (desk.has('today')||desk.has('tasks.list')||desk.has('calendar.list'))?
              <SharedCalendar key={desk.key + desk.todayVisit} desk={desk} chats={conversations} catalog={catalog}
                openChat={openDecisionChat} showRuns={()=>{setRunsSeed(seed=>seed?.calendar?null:seed);setPanel('runs');}} teamSetup={()=>void teamSetup()}
                needs={()=>{setView('needs');void checkNeeds();}}
                manual={(entry,date)=>{
                  const agent=entry.agent!;
                  setRunsSeed({task:agent.task,team:agent.team!,at:Date.now(),project_id:entry.project_id??undefined,
                    budget:{start_calls:agent.max_calls,wall_mode:'follow_budget',wall_seconds:9000},
                    calendar:{operation:'calendar:'+entry.id+':'+date,record:id=>{
                      void desk.recordRun(entry.id,date,id);setRunsSeed(null);
                    }}});
                  setPanel('runs');
                }}/>:
            <TasksCalendar
              client={client}
              catalog={catalog}
              store={calendarStore}
              ledger={ledger}
              onRunNow={runEntry}
              onTeamSetup={() => void teamSetup()}
              onShowRuns={() => setPanel(panel === 'runs' ? null : 'runs')}
            />}
          </div>
        )}
        {workspaceOpened && (
          <div className="ide-slot" data-look="window" data-id="workspace" hidden={view !== 'workspace'}>
            <IdeBoundary fallback={<WorkspacePanel key={JSON.stringify([runScope, hello?.identity.token_type, hello?.identity.actor, hello?.identity.owner])}
                client={workspaceClient}
                portalClient={client} catalog={catalog} identity={hello?.identity} scope={runScope}
                generation={linkGeneration}
                onOpenDiff={(title, diff) => ide.current?.openDiff(title, diff)}
              />}>
              <Suspense fallback={<p className="subtle ide-pad">Loading the editor…</p>}>
                <IdeEditor
                  ref={ide}
                  client={ideClient}
                  generation={linkGeneration}
                  operations={hello?.operations ?? {}}
                  onContext={setIdePath}
                  openRequest={folderRequest}
                  agentsPing={agentsPing}
                  agents={<AgentTiles runs={agentRuns} live={new Map([...state.records.values()].flatMap(r => r.turn.stream ? [[r.turn.stream.request_id, r.turn.stream.content] as const] : []))} />}
                  jobs={<WorkspacePanel key={JSON.stringify([runScope, hello?.identity.token_type, hello?.identity.actor, hello?.identity.owner])}
                client={workspaceClient}
                portalClient={client} catalog={catalog} identity={hello?.identity} scope={runScope}
                generation={linkGeneration}
                onOpenDiff={(title, diff) => ide.current?.openDiff(title, diff)}
              />} />
              </Suspense>
            </IdeBoundary>
          </div>
        )}
        {view !== 'needs' && <>
        <AgentList floating={listDrawer} failed={agents.length ? null : windowError ?? catalogError} {...{
          view, collapsed, togglePanel, connect, busyLabel, unknownOutcome, search, setSearch, filtered,
          needle, openedAgents, conversationUnread, conversation, matchesSession, selectedAgent, openAgent,
          navLocked, conversationDot, sessionTitle, sessionPreview, toggleAgent, openConversation, sessionState,
          agents, hello, link
        }} />

        <section aria-label="Conversation" className="portal-main" data-look={view === "chat" ? undefined : "side-chat"} data-id={view}>
          <div>
          <header className="conversation-header">
            {view === 'chat' && collapsed.left && <button type="button" className="panel-edge" aria-label="Expand conversation list" aria-controls="thread-panel" aria-expanded="false" aria-keyshortcuts={look.wide.keys.list?.replace('Ctrl','Control') || undefined} onClick={() => togglePanel('left')}>› Conversations</button>}
            {view === 'chat' && collapsed.right && !panel && <button type="button" className={`panel-edge${attention ? ' attention' : ''}`} aria-label={attention ? `Expand Activity, ${attention} item${attention === 1 ? ' needs' : 's need'} your attention` : 'Expand Activity'} aria-controls="activity-panel" aria-expanded="false" aria-keyshortcuts={look.wide.keys.inspector?.replace('Ctrl','Control') || undefined} onClick={() => togglePanel('right')}>Activity ‹</button>}
            <div className="thread-title">
              {selectedAgent && <Avatar agent={selectedAgent} size={40} status={activityState==='needs_you' || activityState==='working' ? activityState : 'idle'} />}
              <div>
                <h1>
                  {selectedAgent ? displayName : linkDown ? 'Conversations' : 'Pick an agent'}
                  {activityState === 'working' && <em role="status" className="chip working">{serverRunning ? 'Still working' : 'working'}</em>}
                  {activityState === 'needs_you' && <em className="chip needs_you">{inlinePcWaiting ? pcWaitingLine : 'needs you'}</em>}
                </h1>
                <p className={conversation ? 'subtle' : 'subtle whole'}>
                  {conversation ? (
                    <>
                      <span className="session-title">{sessionTitle(conversation)}</span>
                      {projectRows.find(p=>p.id===conversation.project_id)?.name && ' · '+projectRows.find(p=>p.id===conversation.project_id)?.name}
                      <FlagBadge run={{ flags: runs.filter(r => r.conversation_id === conversation.id).flatMap(r => r.flags ?? []), owner_flag: runs.some(r => r.conversation_id === conversation.id && r.owner_flag) }} />
                    </>
                  ) : selectedAgent ? (
                    'No session open. Start one to talk to this agent.'
                  ) : (
                    linkDown ? 'Bob is not reachable. Your conversations will be here when it is back.' : 'Choose an agent to start a conversation.'
                  )}
                </p>
              </div>
            </div>
            <div className="row-actions">
              {view === 'projects' && <span className="pm-label">PM</span>}
              {view === 'chat' && conversation && !page && (pane && pane.state !== 'waiting' ? <button type="button" onClick={() => windows.update(pane, { tucked: false })}>Show {pane.name || 'the page'}</button> :
                pageApp && <button type="button" title={pageApp.url ?? undefined} onClick={() => openPage({ kind: 'app', id: pageApp.id }, pageApp.name)}>Open {pageApp.name}</button>)}
              {view !== 'chat' && (
                <select
                  aria-label="Agent for this workspace"
                  className="agent-picker"
                  value={selectedAgent?.key ?? ''}
                  disabled={navLocked}
                  onChange={(event) => {
                    const chosen = agents.find((agent) => agent.key === event.target.value);
                    if (chosen) openAgent(chosen);
                  }}
                >
                  {!selectedAgent && <option value="">Pick an agent…</option>}
                  {agents.map((agent) => (
                    <option key={agent.key || 'default'} value={agent.key}>
                      {nickname(agent.key) || agent.name}
                    </option>
                  ))}
                </select>
              )}
              {/* Beside a page there is only room for what the page needs. */}
              {selectedAgent && !beside && (
                <button
                  type="button"
                  onClick={() => void newSession(selectedAgent)}
                  disabled={!!busyLabel || link === 'dead' || navLocked || !selectedAgent.allowed}
                  title="Starts a fresh session inside this agent's thread"
                >
                  {label('thread.new')}
                </button>
              )}
              {conversation && (renaming || !beside) &&
                (renaming ? (
                  <form
                    onSubmit={(event) => {
                      event.preventDefault();
                      void rename();
                    }}
                  >
                    <label htmlFor="rename-title" className="sr-only">
                      Session title
                    </label>
                    <input id="rename-title" onKeyDown={e=>{if(e.key==='Escape'){setRenaming(false);focusMessage();}}} value={titleDraft} maxLength={160} onChange={(e) => setTitleDraft(e.target.value)} />
                    <button disabled={!titleDraft.trim() || !!busyLabel}>Save title</button>
                    <button type="button" onClick={() => setRenaming(false)}>
                      Cancel
                    </button>
                  </form>
                ) : (
                  <button type="button" onClick={() => {setTitleDraft(sessionTitle(conversation));setRenaming(true);}} disabled={!!busyLabel}>
                    Rename
                  </button>
                ))}
              {/* Shown while a turn runs, and after a lost link until the server says nothing is generating. */}
              {conversation && !reply && ((!chats && serverRunning) || live || wakeLive || (terminalHere?.kind === 'transport' && !terminalHasRow)) && (
                <button
                  type="button"
                  className="danger"
                  onClick={() => void stop()}
                  disabled={!(serverRunning || live || wakeLive || orphanedHere) || stopping}
                  title={
                    serverRunning || live || wakeLive
                      ? 'Asks the server to end this turn; the local stream ends when the server confirms.'
                      : 'The local stream is gone, but the turn may still be generating on the server. This asks the server to stop it.'
                  }
                >
                  {serverRunning ? 'Stop' : live || wakeLive ? 'Stop' : 'Stop server turn'}
                </button>
              )}
            </div>
          </header>

          {workspaceReceipt && workspaceReceipt.conversation_id === conversation?.id && <p className="workspace-divider" role="status">{workspaceReceipt?.receipt.text}</p>}
          </div>
          <div className="thread-frame">
          <div
            ref={scroller}
            className="transcript" data-look="thread" data-id={conversation?.id ?? "new"}
            onWheel={event => {
              // WebKit animates wheel steps. A pin during the first frame cancels the step.
              if (event.deltaY < 0 && event.currentTarget.scrollTop > 0) following.current = false;
            }}
            onClickCapture={event => {
              const toggle = (event.target as Element).closest('summary,.expand-message');
              if (!toggle) return;
              const element = event.currentTarget;
              following.current = false;
              (window.requestAnimationFrame ?? window.setTimeout)(()=>{
                if (element!==scroller.current) return;
                following.current = element.scrollHeight - element.scrollTop - element.clientHeight <= 4;
                if (following.current) pinned.current = {element,top:element.scrollTop};
                setShowNewest(awayFromEnd(element));
              });
            }}
            onScroll={(event) => {
              const element = event.currentTarget;
              if (!element.clientHeight) return;
              if (following.current) followEnd(element);
              else if (element.scrollTop !== pinned.current?.top) {
                following.current = element.scrollTop >= element.scrollHeight - element.clientHeight;
                pinned.current = following.current ? {element,top:element.scrollTop} : null;
              }
              setShowNewest(awayFromEnd(element));
              if (!following.current && element.scrollTop < 100 && !busyLabel) void loadMore();
            }}
          >
            <div className="thread-contents">
            {olderSession && !hasMore && (
              <button type="button" className="session-jump" onClick={() => void openConversation(olderSession.id)} disabled={navLocked}>
                ↑ Earlier session · {sessionTitle(olderSession)} · {ago(String(olderSession.updated_at ?? olderSession.created_at ?? ''))}
              </button>
            )}
            {hasMore && conversation && (
              <button type="button" className="load-more" onClick={() => void loadMore()} disabled={!!busyLabel}>
                Load older messages
              </button>
            )}
            {!conversation && selectedAgent && (
              <div className="thread-empty">
                <Avatar agent={selectedAgent} size={64} />
                <p>{selectedAgent.allowed ? `Start a session with ${selectedAgent.name}.` : `${selectedAgent.name} is not permitted for this portal token.`}</p>
                {selectedAgent.allowed && (
                  <button type="button" className="primary" onClick={() => void newSession(selectedAgent)} disabled={!!busyLabel || link === 'dead'}>
                    Start session
                  </button>
                )}
              </div>
            )}
            {conversation && <WorkflowConversation conversationId={conversation.id} />}
            {conversation && state.scope(conversation.id).historyVersion > 0 && !outgoing.length && !messages.some(row => !isWakeNote(row)) && !pendingHere && !live && !wakeTurn && !terminalHere && !visibleQueuedTurns.length && <p className="empty">
              {storedRouting ? 'Nothing in this session yet. Say hello, or choose a model under the message box.' : 'Nothing in this session yet. Say hello. To choose which model answers, choose Provider, then Model under the message box.'}
            </p>}
            {noticesAt('start')}
            <PcWorkContext.Provider value={pcWork}>{historyRows}</PcWorkContext.Provider>
            {visibleQueuedTurns.filter(row => row.phase !== 'waiting' || row.requestId === live?.request_id).map(renderQueuedTurn)}
            {pendingHere && (
              <article className="msg user pending">
                {(showNames || !pendingHere.request_id) && <h2>{[
                  showNames && (reportAgent(pendingHere.text) ? 'Report' : 'You'),
                  !pendingHere.request_id && 'Sending…',
                ].filter(Boolean).join(' · ')}</h2>}
                {reportAgent(pendingHere.text) ? <details className="managed-report"><summary>{reportAgent(pendingHere.text)} report sent to {agentName}</summary><pre>{pendingHere.text}</pre></details> : <UserAnswer content={pendingHere.text} />}
                {(!live || live.content) && <details><summary>Details</summary><small className="provenance">
                  {pendingHere.request_id ? `local:pending:${pendingHere.request_id}` : 'local:pending:unsent'} — submitted, not yet in
                  server history
                </small></details>}
              </article>
            )}
            {outgoing.filter(item => item.request_id === live?.request_id).map(renderOutgoing)}
            {cardInReply && noticesAt('end')}
            {live && !liveHasRow && (
              <article className="msg assistant streaming">
                {showNames && <h2>{displayName}</h2>}
                <WorkingSteps frames={visibleActivity} request={live.request_id}/>
                {(live.content || !question && !inlinePcWaiting && (!toolCalls || ['off','panel'].includes(look.thread.activity))) && <AssistantBody content={currentAnswer(live.content) || (inlinePcWaiting ? 'Please review the PC request below.' : look.detail === 'simple' ? 'Thinking…' : 'Waiting for the first server chunk…')} onChoose={() => undefined}
                  actions={{ conversationId: live.conversation_id, messageId: live.request_id, proposerName: `the ${agentName}`, streaming: true, faces: catalog?.faces ?? [], store: calendarStore,
                    onTasks: () => { setView('tasks'); setPanel(null); }, onHandoff: startHandoff, managedRun: renderManagedRun }} />}
                {!workflowStageConversation && <BuilderApprovalCards exclude={savedCards} includePending content={live.content} client={client} catalog={catalog} conversationId={live.conversation_id} scope={runScope} refreshKey={link} libraryStore={libraryStore} />}
                <ReplyChanges reply={live.request_id}/>
                {!chats && live.content && <details><summary>Details</summary><small className="provenance">
                  bob:conversation:{live.conversation_id}:stream:{live.request_id} — live chunks, not yet a stored message
                </small></details>}
              </article>
            )}
            {wakeTurn && <article className="msg assistant streaming wake-stream">
              {showNames && <h2>{displayName}</h2>}
              <WorkingSteps frames={wakeTurn.activity} request={wakeTurn.requestId}/>
              <AssistantBody content={wakeTurn.content || 'Thinking…'} onChoose={() => undefined} />
            </article>}
            {/* Bob met the switch in his last answer. It leaves as soon as he may work here. */}
            {idle && mode==='server' && latestMessage?.role==='assistant' && (!linkHere(pcQueue.link) || pcQueue.link?.paused) && activity.some(row => /^pc[_.]/.test(row.tool) && /pc_(access_off|never_connected)/.test(row.preview ?? '')) &&
              <div className="reply-failure"><button type="button" className="primary" onClick={openPcSettings}>Let Bob work on this PC</button></div>}
            {(newWork || !!pcWork.sentAt) && <PcWork {...pcWork} from={newWork ? lastWritten : pcWork.sentAt} />}
            {terminalHere?.failure && !terminalHasRow && <article className="msg assistant">
              {terminalHere.failure.partial && terminalHere.partial && <AssistantBody content={terminalHere.partial} onChoose={chooseOption}/>}
              {failureCard(terminalHere.failure,transcript.length,terminalHere.request_id)}
              <ReplyChanges reply={terminalHere.request_id}/>
            </article>}
            {terminalHere && !terminalHere.failure && !(chats && terminalHasRow) && !recovered && !((linkDown || serverRunning) && terminalHere.kind === 'transport' && !terminalHere.partial) && ((!terminalHasRow && terminalHere.partial.length > 0) || terminalHere.kind !== 'complete') && (
              <article className={`msg assistant terminal ${terminalHere.kind}`}>
                {showNames && !terminalHasRow && terminalHere.partial.length > 0 && <h2>{displayName}</h2>}
                {!terminalHasRow && terminalHere.partial.length > 0 && <AssistantBody content={currentAnswer(terminalHere.partial)} onChoose={() => undefined} />}
                {!terminalHasRow && conversation &&
                  <ReplySteps owner={chats ? '' : ownerIdentity.current} chat={conversation.id} id={terminalHere.message_id || terminalHere.request_id}
                    metadata={terminalHere.message_id ? {} : {steps:liveSteps(activity,terminalHere.request_id)}}/>}
                {!terminalHasRow && <ReplyChanges reply={terminalHere.request_id}/>}
                {!terminalHasRow && conversation && !workflowStageConversation && <BuilderApprovalCards exclude={savedCards} stopped={stoppedLatest} content={terminalHere.partial} client={client} catalog={catalog} conversationId={conversation.id} scope={runScope} refreshKey={link} libraryStore={libraryStore} />}
                {completedLatest && finish(terminalHere.partial)}
                {!terminalHasRow && !(builderConversation && stoppedLatest) && <ReplyStatus held={pcHolds} latest={idle} stoppedReason={terminalHere.stopped_reason} extensions={terminalHere.step_extensions} disabled={locked || !conversation} onContinue={() => void replyAction(() => submit('continue',true))} />}
                {chats && terminalHere.kind === 'stopped' && !(builderConversation && stoppedLatest) && <p>Stopped</p>}
                {!chats && !(builderConversation && stoppedLatest) && !((linkDown || serverRunning) && terminalHere.kind === 'transport') && <><p className="typed-refusal">{plainTurnEnd(terminalHere) ?? terminalHere.line}</p>
                <details><summary>Details</summary>
                  <p>{terminalHere.line}</p>
                  <small className="provenance">{terminalProvenance(terminalHere)}{terminalHere.detail ? ` · ${portalMessage(terminalHere.detail)}` : ''}</small>
                </details></>}
              </article>
            )}
            {!cardInReply && noticesAt('end')}
            {stoppedQuestion && stoppedLatest && !questionRows.has(terminalHere?.request_id ?? '') && <blockquote>{stoppedQuestion}</blockquote>}
            {newerSession && (
              <button type="button" className="session-jump" onClick={() => void openConversation(newerSession.id)} disabled={navLocked}>
                ↓ Newer session · {sessionTitle(newerSession)}
              </button>
            )}
            {chats && waiting.map(item => <WaitingMessage key={item.request_id} item={item}
              edit={!!hello?.offers?.includes('queue.change')} remove={!!hello?.offers?.includes('queue.remove')}
              offline={linkDown || link !== 'ready'} change={patch => chats.change(item,patch)}
              gone={text => {
                if (ownerIdentity.current !== renderedOwner) return;
                const scoped = state.scope(item.conversation_id);
                if (scoped.waiting.some(row => row.request_id === item.request_id)) return;
                scoped.setInput(input => [input,text].filter(Boolean).join('\n\n'));
              }} />)}
            {outgoing.filter(item => item.request_id !== live?.request_id).map(renderOutgoing)}
            {visibleQueuedTurns.filter(row => row.phase === 'waiting' && row.requestId !== live?.request_id).map(renderQueuedTurn)}
            {transcriptWaits.map(({run,wait}) => <WorkflowWaitCard key={wait.wait_id} run={run} wait={wait} transcript />)}
            {conversation && workflowStageConversation && <BuilderApprovalCards includePending exclude={transcriptBuilderIds}
              content={[...transcript.filter(row => row.role === 'assistant').map(row => row.content), live?.content ?? '', terminalHere?.partial ?? ''].filter(text => text.includes('bob-builder-approval')).join('\n')}
              client={client} catalog={catalog} conversationId={conversation.id} scope={runScope} refreshKey={link} libraryStore={libraryStore} />}
            {/* What waits for the owner is always the last thing in the chat. */}
            {inlinePc.map(card => <div className="inline-pc-approval" id={'pc-'+card.request.id} tabIndex={-1} key={card.request.id}>
              {!card.running && <p className="sr-only" role="status" aria-live="polite">{pcWaitingLine}</p>}
              <PcCard card={card} invoke={invoke} refresh={refreshPc} approvalMinutes={card.running ? undefined : Math.max(0, Math.ceil((card.request.expires_at * 1000 - pcNow) / 60000))} />
            </div>)}
            </div>
          </div>
          </div>
          {showNewest && <div className="newest-row"><button type="button" className="newest" onClick={newest}>Newest</button></div>}

          <div className="pending-decisions">
          {conversation && !live && !workflowStageConversation && <BuilderApprovalCards exclude={shownCards} content="" includePending client={client} catalog={catalog} conversationId={conversation.id} scope={runScope} refreshKey={link} libraryStore={libraryStore} />}
          {conversation && ((approvalCounts[conversation.id] ?? 0) > 0 || Object.keys(state.scope(conversation.id).approvalFrames).length > 0) && <div className="conversation-approvals">
            <ApprovalsPanel frames={state.scope(conversation.id).approvalFrames} key={conversation.id} client={client} conversationId={conversation.id} conversationLabel={sessionLabel} onOpenConversation={id => void openNeed(id)} onBusy={approvalBusyChanged} session={approvalSession.current} />
          </div>}
          {projectId && projectId===archivedProject && <p>This project is archived. Bring it back before you change its files or undo a change. <button disabled={restoring || linkDown}
            onClick={()=>void restoreProject(projectId)}>Bring it back</button></p>}
          {renderQuestion(displayName)}
          </div>
          {workflowStageConversation && <WorkflowDecisionNotice conversationId={conversation?.id} />}

        {pcRunsOn && !actionRunning && <PcStepRuns steps={pcRunsHere} busy={stoppingPc} onStop={() => void stopPcHere()} />}
        {(reply && chats || actionRunning) && <WorkingStrip reply={actionRunning ? null : reply} waiting={!!question} lost={linkDown} stopping={stopping || stoppingPc} stop={() => void stop()}
          stopPc={pcRunsHere.length ? () => void stopPcHere() : undefined} check={() => {
          if (linkDown) void reconnectAndInspect();
          else chats?.follow();
        }} />}
        <Composer notices={<>
          {outgoing.some(item=>item.unsaved && item.status!=='taken') &&
            <p className="notice" role="alert">Keep this window open. Your message could not be saved on this PC.</p>}
          {answerWarning && <p className="notice" role="alert">{answerWarning} <button onClick={()=>setAnswerWarning('')}>Close</button></p>}
          {confirmation && <p className="notice" role="status">{confirmation}</p>}
        </>} suggestion={suggestion} sendSuggested={text => void submit(text,true)} offline={linkDown || !!fault} effort={canStorePreferences && !workflowStageConversation && !!preferences.preferences?.effort?.choices.length &&
          <EffortPicker shared={sharedModels} effort={preferences.preferences.effort} disabled={preferencesDisabled}
            onChange={effort => void preferences.change({ effort })} />} modelEntryLabel={modelEntryLabel} {...{
          view, collapsed, panel, attentionText, togglePanel, notice, closeNotice:()=>setNotice(''), messages, error, unknownOutcome, fault,
          restarting, attachFile, idePath, setAttachFile, menuRows, menuGroups, selectedCommand, pickCommand,
          input, conversation, agentName:displayName, commands, setCommandMenu, setInput, composing, conversationVisit,
          typedCommand, enter, sendComposer, face, client, catalog, runScope, link, workspaceBinding,
          libraryStore, canSubmitDraft, renderModelPicker, connectModel, status
        }} pcMode={!!pcQueue.link?.on && <PcModePicker link={pcQueue.link} conversationId={conversation?.id} lastMessage={Math.max(lastWritten,sentHere)/1000} invoke={invoke}
          onGoOn={conversation ? () => void submit('Go on',true) : undefined}
          worked={!idle || !!waking.value?.timers.some(timer=>!!timer.next_due_at) || Object.values(pcQueue.outcomes).some(step => step.conversation_id===conversation?.id && (step.time_ms ?? (step.time ?? 0)*1000)>=lastWritten)} />} />
        </section>

        <ActivityPanel {...{
          activityScroll, panel, view, collapsed, togglePanel, attention, setPanel, workflowEnabled, runScope,
          client, catalog, runs, setRuns, runsSeed, hello, repair, reconnectAndInspect, pcScope, pcQueue,
          refreshPc, conversation, activityState, inlinePcWaiting, pcWaitingLine, agentName:displayName, toolCalls,
          visibleActivity, live, wakeLive, waking, selectedAgent, sessionTitle, openConversation, navLocked,
          sessionState, routingOpen, setRoutingOpen, pins, modelEntryLabel, research, face, setFace,
          connectModel, renderModelPicker, locked, storedRouting, setResearch, pin, sentPin, activity,
          pendingHere, invoke, pcServer:mode==='server', openPcSettings
        }} />
        </>}
        <PageWindow windows={windows} active={page} covers={pageCovers} replies={idle ? messages.length : 0} fix={fixPage} toLibrary={there => void toLibrary(there)} inLibrary={inLibrary}
          changes={({conversation:id,reply:shown,steps},turn) => <ChangesPane conversation={id} reply={shown} steps={steps} turn={turn}/>}
          needs={inlinePcWaiting ? pcWaitingLine : question || conversation && approvalCount(conversation.id) > 0 ? displayName + ' needs your answer' : ''}
          onNeeds={() => { windows.setFull(false); if (page && pageCovers) windows.update(page, { tucked: true }); if (conversation) void openNeed(conversation.id); }} />
      </Layout>
      </ConnectionDown.Provider>
      </div>
      {builderConversation && conversation && <WorkspaceFilePreview client={client} conversationId={conversation.id} />}
    </ChangesContext.Provider>
    </PageWindowContext.Provider>
    </Navigation.Provider>
    </main>
    </WorkspaceFileProvider>
    </ProviderRestartClient.Provider>
    </WorkflowContext.Provider>
    </Decisions.Provider>
    </ExperienceContext.Provider>
  );
}


export default function PortalApp(props: Parameters<typeof ConnectedPortalApp>[0]) {
  const [connectionKey,setConnectionKey]=useState('');
  function identify(payload:unknown) {
    const c=payload as ConnectionPayload;
    setConnectionKey(c?.mode?.value?JSON.stringify([props.profiles?.active,c.mode.value,c.host?.value,c.user?.value,c.lane?.value,c.broker?.value]):'');
  }
  const [configured, setConfigured] = useState<boolean | null>(null);
  const [setupError, setSetupError] = useState('');
  const [attempt, setAttempt] = useState(0);
  const [mode, setMode] = useState<'server' | 'this_pc' | null>(null);
  useEffect(() => {
    let alive = true;
    void props.invoke<{ connection_configured: boolean }>('portal_connection_get').then(
      (payload) => { if (alive) { identify(payload);setMode(connectionMode(payload)); setConfigured(payload.connection_configured === true); } },
      (reason) => { if (alive) setSetupError(portalMessage(reason)); },
    );
    return () => { alive = false; };
  }, [props.invoke, attempt]);
  if (configured === null) return <main className="portal first-run"><section className="set-card">
    {setupError ? <><p role="alert">{setupError}</p><button onClick={() => { setSetupError(''); setAttempt((n) => n + 1); }}>Retry</button><RecoveryActions invoke={props.invoke} /></> : <p role="status">Reading connection settings…</p>}
  </section></main>;
  // First run reports the mode it set up; the saved connection is then re-read because environment
  // overrides take precedence over what was saved.
  function firstRunDone(chosen?: 'server' | 'this_pc') {
    if (chosen) setMode(chosen);
    setConfigured(true);
    void props.invoke<unknown>('portal_connection_get').then((payload) => { identify(payload);const read = connectionMode(payload); if (read) setMode(read); }, () => undefined);
  }
  return configured
    ? <ConnectedPortalApp {...props} mode={mode} connectionKey={connectionKey} onConnection={(payload) => { identify(payload);const read = connectionMode(payload); if (read) setMode(read); }} />
    : <FirstRun invoke={props.invoke} onConnect={firstRunDone} />;
}
