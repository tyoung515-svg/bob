import { Avatar } from './AgentList';
import { Fragment } from 'react';
import { EntryButton } from './look/entries';
import { useLook } from './look/store';
import { catalog as items, order } from './look/resolve';
import type { ActivityPanelProps } from './desktop-props';
import { SelfRepair } from './SelfRepair';
import { PcAccess, PcModeRow } from './PcAccess';
import { WorkflowRuns } from './WorkflowViews';
import { RunsPanel } from './DurableRunsPanel';
import { ActivityTrail } from './ActivityTrail';
import { WakingTimers } from './WakingTimers';
import { ago } from './agents';
import { pinLine } from './portal-state';


export function ActivityPanel({
  activityScroll, panel, view, collapsed, togglePanel, setPanel, workflowEnabled, runScope,
  client, catalog, runs, setRuns, runsSeed, hello, repair, reconnectAndInspect, pcScope, pcQueue,
  refreshPc, conversation, activityState, inlinePcWaiting, pcWaitingLine, agentName, toolCalls,
  visibleActivity, live, wakeLive, waking, selectedAgent, sessionTitle, openConversation, navLocked,
  sessionState, routingOpen, setRoutingOpen, pins, modelEntryLabel, research, face, setFace,
  connectModel, renderModelPicker, locked, storedRouting, setResearch, pin, sentPin, activity,
  pendingHere, invoke, pcServer, openPcSettings
}: ActivityPanelProps) {
  const {look} = useLook();
  const sections: Record<string,React.ReactNode> = {
    activity: <>
      <div className={`activity-state ${activityState}`}>
        {selectedAgent && <Avatar size={30} agent={selectedAgent}
          status={activityState==='working'||activityState==='needs_you'?activityState:'idle'}/>}
        <strong>
          {inlinePcWaiting ? pcWaitingLine : activityState === 'working'
            ? `${agentName} is working`
            : activityState === 'needs_you'
              ? `${agentName} needs you`
              : activityState === 'failed' ? 'Could not finish'
              : activityState === 'done'
                ? 'Done'
                : 'Idle'}
        </strong>
        <small>{toolCalls ? `${toolCalls} step${toolCalls === 1 ? '' : 's'}` : 'No steps yet'}</small>
      </div>
      {visibleActivity.length > 0 || Object.values(pcQueue.outcomes).some(r => r.conversation_id === conversation?.id) ? (
        <ActivityTrail activity={visibleActivity} queue={pcQueue} conversationId={conversation?.id} live={!!live || wakeLive} />
      ) : (
        <p className="subtle">When {agentName} uses tools, each step shows here as it happens.</p>
      )}
    </>,
    timers: <>
      <WakingTimers {...waking} />
    </>,
    sessions: <>
      {selectedAgent && selectedAgent.sessions.length > 0 && (
        <section className="session-list">
          <h2>Sessions in this thread · {selectedAgent.sessions.length}</h2>
          <ul>
            {selectedAgent.sessions.slice(0, 12).map((row) => {
              const title = sessionTitle(row);
              return <li key={row.id}>
                <button
                  type="button"
                  className={conversation?.id === row.id ? 'selected' : undefined}
                  onClick={() => void openConversation(row.id)}
                  disabled={navLocked}
                >
                  <span className="session-list-title" title={title}>{title}</span>
                  <em>{sessionState(row.id)}</em><time>{ago(String(row.updated_at ?? row.created_at ?? ''))}</time>
                </button>
              </li>;
            })}
          </ul>
        </section>
      )}
    </>,
    pc: <>
      <PcAccess invoke={invoke} scope={pcScope} queue={pcQueue} refresh={refreshPc} conversationId={conversation?.id} />
      <PcModeRow queue={pcQueue} conversationId={conversation?.id} invoke={invoke} refresh={refreshPc} server={pcServer} onSettings={openPcSettings} />
    </>,
    routing: <>
      <details id="model-routing" className="pin-bar" open={routingOpen} onToggle={(e) => setRoutingOpen(e.currentTarget.open)}>
        <summary>
          Model choices · {modelEntryLabel}
          {research ? ' · research on' : ''}
        </summary>
        {!conversation && (
          <p id="model-routing-no-session" className="pin-note" role="note">
            Open a conversation to choose the agent and model for your next message.
          </p>
        )}
        <label htmlFor="portal-face">Agent for the next message</label>
        <select id="portal-face" value={face} disabled={!conversation} aria-describedby={conversation ? undefined : 'model-routing-no-session'} onChange={(e) => setFace(e.target.value)}>
          <option value="">Use the default agent</option>
          {!!face && !(catalog?.faces ?? []).some((row) => row.id === face) && (
            <option value={face} disabled>
              {face} · previous choice, currently unavailable
            </option>
          )}
          {(catalog?.faces ?? []).map((row) => (
            <option key={row.id} value={row.id} disabled={row.allowed === false}>
              {row.allowed === false ? `${row.name} · ${row.id} · unavailable for this account` : `${row.name} · ${row.id}`}
            </option>
          ))}
        </select>
        {(catalog?.faces ?? []).some((row) => row.allowed === false) && (
          <p className="pin-note">
            {(catalog?.faces ?? []).filter((row) => row.allowed === false).length} agent
            {(catalog?.faces ?? []).filter((row) => row.allowed === false).length === 1 ? '' : 's'} can’t be used with this account.
          </p>
        )}
        {catalog && !catalog.models.length && !catalog.backends.length && <p>No models set up yet <button onClick={connectModel}>Add a provider</button></p>}
        {renderModelPicker()}
        {locked && <p id="portal-model-note" className="subtle">{storedRouting ? 'Model choice is locked while a message, turn or approval is in progress.' : 'Model choice is locked while a message, turn or approval is in progress; it applies to the next turn.'}</p>}
        <label className="check">
          <input type="checkbox" checked={research} disabled={!conversation} onChange={(e) => setResearch(e.target.checked)} /> Ask other agents to help with research
        </label>
        {!storedRouting && <p className="subtle">
          Next message · {pinLine(pin)}
          {sentPin ? ` · last send asked for ${pinLine(sentPin)}` : ''}. Your choice applies to the next message only.
        </p>}
        <p className="subtle">
          Providers{' '}
          {(catalog?.backends ?? [])
            .map((row) => `${row.id} ${row.available ? 'available' : `unavailable (${row.unavailable_reason ?? 'no reason reported'})`}`)
            .join(' · ') || 'catalog not loaded'}
        </p>
      </details>
    </>,
    audit: <>
      {conversation && (
        <details className="pin-bar">
          <summary>Audit · this session</summary>
          <dl className="facts">
            <dt>session</dt>
            <dd>
              <code>{conversation.id}</code>
            </dd>
            <dt>agent</dt>
            <dd>{pins?.face_id ?? conversation.face_id ?? 'server default'}</dd>
            <dt>model</dt>
            <dd>{pins?.model ?? conversation.model ?? 'server default'}</dd>
            <dt>provider</dt>
            <dd>{pins?.backend ?? conversation.backend ?? 'server default'}</dd>
            <dt>project</dt>
            <dd>{conversation.project_id ?? 'none'}</dd>
            <dt>identity</dt>
            <dd>{hello?.identity.sub ?? 'unknown'}</dd>
          </dl>
          <p className="subtle">Each message keeps its own server source under “source”.</p>
        </details>
      )}
    </>,
  };
  return (
    <aside id="activity-panel" data-look="inspector" data-id={panel || "activity"} ref={activityScroll.scroller} onScroll={activityScroll.onScroll} aria-label={panel ? 'Portal panel' : 'Activity'} className="portal-panel" hidden={view === 'chat' && collapsed.right && !panel}>
      {view === 'chat' && !panel && <button type="button" className="panel-edge" aria-label="Collapse Activity" aria-controls="activity-panel" aria-expanded="true" aria-keyshortcuts={look.wide.keys.inspector?.replace('Ctrl','Control') || undefined} onClick={() => togglePanel('right')} title="Hide Activity">›</button>}
      {panel && (
        <div className="panel-close">
          <button type="button" className="link" onClick={() => setPanel(null)}>
            {view === 'tasks' ? '← Back to the team assistant' : view === 'projects' ? '← Back to the PM' : view === 'memory' || view === 'library' ? '← Back to the agent' : '← Back to activity'}
          </button>
        </div>
      )}
      {panel === 'runs' && workflowEnabled && <WorkflowRuns />}
      {panel === 'runs' && <RunsPanel key={runScope} client={client} catalog={catalog} scope={runScope} runs={runs} onRuns={setRuns} seed={runsSeed} identity={hello?.identity} />}
      {!panel && (
        <div className="portal-panel-body activity">
          <h2>Activity</h2>
          <SelfRepair invoke={invoke} control={repair} onRepaired={() => void reconnectAndInspect()} />
          {order(items.inspector,look.wide.inspector).map(id => <Fragment key={id}>{sections[id] ?? <EntryButton id={id}/>}</Fragment>)}
        </div>
      )}
      {!panel && activityScroll.away && (activity.length > 0 || Object.values(pcQueue.outcomes).some(r => r.conversation_id === conversation?.id)) && <div className="activity-jump">
        <button type="button" onClick={activityScroll.jump}>{live || pendingHere ? 'Jump to latest ↓' : 'Skip to bottom ↓'}</button>
      </div>}
    </aside>
  );
}
