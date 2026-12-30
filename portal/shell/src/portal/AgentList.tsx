import { ListState } from './ListState';
import type { AgentListProps } from './desktop-props';
import { STATUS_LABEL, type AgentStatus, type AgentThread } from './agents';
import { LookIcon } from './look/LookIcon';
import { chatTime } from './local-time';
import { agentColor, agentShades, agentMark, word, type Patch } from './look/resolve';
import { looks, useLook } from './look/store';

export function Avatar({ agent, size = 44, status }: {
  agent: Pick<AgentThread, 'key' | 'name'>; size?: number; status?: AgentStatus;
}) {
  const { look, palette } = useLook();
  const colors = agentShades(agentColor(look,agent.key),palette);
  const mark = agentMark(look,agent.key,agent.name);
  return <span className={size < 40 ? 'avatar small' : 'avatar'} aria-hidden="true"
    style={{width:size,height:size,backgroundColor:colors.disc,color:colors.letters}}>
    {mark.icon ? <LookIcon name={mark.icon}/> : mark.letters}
    {status && status !== 'idle' && <span className={'disc-mark '+status}>{status==='needs_you' && '!'}</span>}
  </span>;
}

export function AgentList({
  view, collapsed, togglePanel, connect, busyLabel, unknownOutcome, search, setSearch, filtered,
  needle, openedAgents, conversationUnread, conversation, matchesSession, selectedAgent, openAgent,
  navLocked, conversationDot, sessionTitle, sessionPreview, toggleAgent, openConversation, sessionState,
  agents, hello, link, failed, floating
}: AgentListProps) {
  const {look,patch,narrowTabs,safe} = useLook();
  const label = (key:string) => word(safe ? {} : patch,narrowTabs?'narrow':'wide','agents.'+key,looks.device);
  const time = (iso:string) => chatTime(iso,look.thread.clock,true);
  return (
    <aside id="thread-panel" data-look="list" data-id="agents" aria-label="Agents" className="portal-sidebar" hidden={view === 'chat' && collapsed.left}>
      <div className="sidebar-head">
        <h1>{label('title')}</h1>
        <button type="button" className="panel-edge" aria-label="Collapse conversation list" aria-controls="thread-panel" aria-expanded="true" aria-keyshortcuts={look.wide.keys.list?.replace('Ctrl','Control') || undefined} onClick={() => togglePanel('left')} title="Hide conversations">‹</button>
        <button
          type="button"
          className="icon-button refresh-icon" aria-label="Refresh agents"
          onClick={() => void connect()}
          disabled={!!busyLabel || unknownOutcome}
          title={
            unknownOutcome
              ? 'Use Retry to check whether your message arrived.'
              : 'Refresh agents'
          }
        >
          <span className="sr-only">Refresh</span>
        </button>
      </div>
      <label htmlFor="conversation-search" className="sr-only">
        {label('search')}
      </label>
      <input id="conversation-search" type="search" value={search} onChange={(e) => setSearch(e.target.value)} placeholder={label('search')+'…'} />
      {needle && !filtered.length && <p role="status">No matches in chat names or loaded messages.</p>}
      <ul className="conversation-list">
        {filtered.map((agent) => {
          const name = (look.agents as Patch)[agent.key || 'assistant']?.name?.trim() || agent.name;
          const latest = agent.sessions[0];
          const expanded = !!needle || openedAgents[agent.key] === true;
          const unread = !expanded ? agent.sessions.find(conversationUnread) : undefined;
          const preview = unread ?? (conversation && agent.sessions.some(row => row.id === conversation.id) ? conversation : latest);
          const visibleSessions = needle && !`${name} ${agent.name} ${agent.face_id ?? ''}`.toLowerCase().includes(needle)
            ? agent.sessions.filter(matchesSession) : agent.sessions;
          const listId = `agent-conversations-${encodeURIComponent(agent.key || 'default')}`;
          return (
            <li key={agent.key || 'default'}>
              <div className="agent-contact">
              <button
                type="button"
                aria-current={selectedAgent?.key === agent.key ? 'page' : undefined}
                data-look="agent" data-id={agent.key} className={`agent-row ${agent.status}${selectedAgent?.key === agent.key ? ' selected' : ''}`}
                onClick={() => {if(floating)togglePanel('left');openAgent(agent)}}
                disabled={navLocked}
              >
                <Avatar agent={agent} status={agent.status} />
                <span className="agent-text">
                  <span className="agent-name">
                    <strong>{name}</strong>
                    <time>{time(agent.last_at)}</time>
                  </span>
                  <span className="agent-sub">
                    {agent.status !== 'idle' && !(agent.status === 'working' && agent.sessions.some(row=>row.running)) ? (
                      <em className={`chip ${agent.status}`}>{STATUS_LABEL[agent.status]}</em>
                    ) : null}
                    {agent.status === 'needs_you' && agent.sessions.some(c => sessionState(c.id)==='working') && <em className="chip working">working</em>}
                    {agent.sessions.some(row=>row.running && sessionState(row.id)!=='needs you') && <em className="chip working">Still working</em>}
                    <span className="agent-preview">{unread && conversationDot(unread)}{preview && sessionState(preview.id)==='Could not finish' ? <span className="conversation-preview">Could not finish</span> : unread && sessionPreview(unread) ? <span className="conversation-preview">{sessionPreview(unread)}</span> : preview ? sessionTitle(preview) : agent.allowed ? 'No conversations yet. Start one.' : 'This agent is not permitted for this account.'}</span>
                  </span>
                </span>
              </button>
              {agent.sessions.length > 1 && <button type="button" className="agent-expander" aria-label={`${expanded ? 'Hide' : 'Show all'} ${agent.sessions.length} conversations with ${name}`} aria-expanded={expanded} aria-controls={listId} disabled={!!needle} onClick={() => toggleAgent(agent.key)}><svg aria-hidden="true" viewBox="0 0 16 16"><path d={expanded ? 'M3 6l5 5 5-5' : 'M6 3l5 5-5 5'} /></svg><small>{agent.sessions.length}</small></button>}
              </div>
              {expanded && <ul id={listId} className="agent-sessions">{visibleSessions.map(row => <li key={row.id}><button type="button" aria-current={conversation?.id === row.id ? 'true' : undefined} disabled={navLocked} onClick={() => {if(floating)togglePanel('left');void openConversation(row.id)}}><span>{conversationDot(row)}{sessionTitle(row)}</span><time>{time(String(row.updated_at ?? row.created_at ?? ''))}</time>{sessionState(row.id) && <em>{sessionState(row.id)}</em>}
                {sessionState(row.id)!=='Could not finish' && conversationUnread(row) && sessionPreview(row) && <small className="conversation-preview">{sessionPreview(row)}</small>}
              </button></li>)}</ul>}
            </li>
          );
        })}
      </ul>
      {!filtered.length && <ListState loading={link === 'connecting' || !!busyLabel} failed={failed} retry={connect}>
        {agents.length ? 'Try a different agent or conversation name.' : 'Ask the person who set up Bob to add an agent so you can start chatting.'}
      </ListState>}
      {hello && <small className="identity">Signed in as {hello.identity.sub}</small>}
      <details className="aside-note">
        <summary>About this list</summary>
        <p>Bob shows conversations available to your account. This list doesn’t say who owns each conversation.</p>
      </details>
    </aside>
  );
}
