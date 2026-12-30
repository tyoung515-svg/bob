import { TimedNotice } from './TimedNotice';
import { PageRow } from './PageRow';
import { Avatar } from './AgentList';
import { faceLabel } from './workflow-library';
import { ListState } from './ListState';
import { ReadFaultText } from './provider-restart';
// Projects as a Kanban board (owner request 2026-11-02). Agent teams are the
// workers; a PM agent works this screen with the owner in the right column.
import { changed, workError, type WorkDesk } from './work-desk';
import { TaskList, dueLabel } from './WorkControls';
import { stages, word } from './look/resolve';
import { looks, useLook } from './look/store';
import type { Column as Stage } from './work-protocol';
const stage=(id:Column):Stage=>id==='doing'?'in_progress':id;
const column=(id:Stage|null):Column=>id==='in_progress'?'doing':id??'backlog';
import { useCallback, useEffect, useRef, useState } from 'react';
import type { PortalClient } from './portal-client';
import { portalMessage, toPortalError, txt } from './portal-protocol';
import type { Catalog, Conversation, Identity, PortalError, Priority, Project } from './portal-protocol';
import { ownerEligible } from './durable-runs';
import { ProjectBudget } from './ProjectBudget';
import { BuilderNetworkSettings } from './BuilderNetworkSettings';
import { COLUMNS, EMPTY_BOARD, boardSummary, cardsIn, columnOf, moveCard, shiftColumn } from './board';
import type { Board, BoardStore, Column } from './board';
import { ago } from './agents';

type SortKey = 'name' | 'status' | 'priority' | 'sessions' | 'updated';

const COLUMN_RANK: Record<Column, number> = { backlog: 0, planned: 1, doing: 2, review: 3, done: 4 };
const PRIORITY_RANK: Record<Priority, number> = { low: 1, medium: 2, high: 3 };
const rankOf = (project: Project) => (project.priority ? PRIORITY_RANK[project.priority] : 0);

function PrioritySelect({ project, short, disabled, set }: { project: Project; short: boolean; disabled: boolean; set: (value: Priority | null) => void }) {
  const word = short ? '' : ' priority';
  return (
    <select
      className={`priority ${project.priority ?? 'none'}`}
      aria-label={`Priority of ${project.name}`}
      disabled={disabled}
      value={project.priority ?? ''}
      onClick={(event) => event.stopPropagation()}
      onChange={(event) => set((event.target.value || null) as Priority | null)}
    >
      <option value="high">High{word}</option>
      <option value="medium">Medium{word}</option>
      <option value="low">Low{word}</option>
      <option value="">{short ? 'None' : 'No priority'}</option>
    </select>
  );
}

export function ProjectsBoard({
  client,desk,openApp,offers,
  store,
  conversations,
  openConversationId,
  onPickUp,
  onAskPm,
  onOpenSession,
  onAssigned,
  catalog, identity, scope = '',
}: {
  client: PortalClient;
  offers?: string[];
  desk?: WorkDesk|null;
  openApp?:(id:string)=>void;
  catalog?: Catalog | null;
  identity?: Identity | null;
  scope?: string;
  store: BoardStore;
  conversations: Conversation[];
  openConversationId: string | null;
  /** Start a PM session inside the project. */
  onPickUp: (project: Project) => void;
  /** Talk to the PM about the whole board. */
  onAskPm: (summary: string) => void;
  onOpenSession: (id: string) => void;
  onAssigned: () => void;
}) {
  const options = useRef<HTMLDetailsElement>(null);
  useEffect(() => {
    function outside(e: MouseEvent) {
      const menu = options.current;
      if (menu?.open && !menu.contains(e.target as Node)) menu.open = false;
    }
    function escape(e: KeyboardEvent) {
      const menu = options.current;
      if (menu?.open && e.key === 'Escape') {
        menu.open = false;
        menu.querySelector('summary')?.focus();
      }
    }
    document.addEventListener('pointerdown', outside, true);
    document.addEventListener('click', outside, true);
    document.addEventListener('keydown', escape);
    return () => {
      document.removeEventListener('pointerdown', outside, true);
      document.removeEventListener('click', outside, true);
      document.removeEventListener('keydown', escape);
    };
  }, []);
  const [loading,setLoading] = useState(true);
  const [legacyProjects, setProjects] = useState<Project[]>([]);
  const [legacyBoard, setBoard] = useState<Board>(EMPTY_BOARD);
  const [error, setError] = useState<PortalError | null>(null);
  const [message, setMessage] = useState('');
  const [selected, setSelected] = useState<string | null>(null);
  const [dragging, setDragging] = useState<string | null>(null);
  const [over, setOver] = useState<Column | null>(null);
  const [search, setSearch] = useState('');
  const [newName, setNewName] = useState('');
  const [projectId, setProjectId] = useState(() => crypto.randomUUID());
  const [edit, setEdit] = useState<{ name: string; description: string; instructions: string } | null>(null);
  const [opened,setOpened] = useState(edit);
  const [merging, setMerging] = useState<string | null>(null); // The project chosen to merge into, '' while none is.
  const [busy, setBusy] = useState(false);
  // Board or a plain list of the same server projects; nothing is added to the list that the server did not return.
  const [layout, setLayout] = useState<'board' | 'list'>('board');
  const [sort, setSort] = useState<{ key: SortKey; desc: boolean }>({ key: 'updated', desc: true });

  const {look,patch,safe,narrowTabs}=useLook();
  const snapshot=desk?.store.snapshot;
  const shared=snapshot?.projects;
  const offline=!!desk && !desk.online;
  const detail=snapshot?.project?.id===selected?snapshot.project:null;
  const allProjects:Project[]=shared?.map(p=>({...p,description:p.description??'',
    instructions:detail?.id===p.id?detail.instructions??'':''}))??legacyProjects;
  const canRestore = desk?.has('projects.restore') ?? offers?.includes('projects.restore');
  const [archived,setArchived] = useState<Project[]>([]);
  const [archiveVersion,refreshArchive] = useState(0);
  useEffect(()=>{
    let active = true;
    if (canRestore && !offline) void client.archivedProjects().then(
      rows=>{ if (active) setArchived(rows); },
      ()=>{ if (active) setArchived([]); }); // Older brokers reject the filter.
    return ()=>{ active = false; };
  },[client,canRestore,offline,archiveVersion,shared?.length]);
  const projects = allProjects.filter(p=>!p.is_archived && p.status!=='archived');
  const ranked = !!desk && projects.some(p=>p.priority!==undefined);
  const [undoArchive,setUndoArchive] = useState<Project|null>(null);
  const board:Board=shared?{columns:Object.fromEntries(shared.map(p=>[p.id,column(p.board_column)])),
    order:shared.filter(p=>p.board_column).sort((a,b)=>a.board_position!-b.board_position!).map(p=>p.id)}:legacyBoard;
  const all=COLUMNS.map(c=>({...c,label:word(safe?{}:patch,narrowTabs?'narrow':'wide','board.'+stage(c.id),looks.device)||c.label}));
  const visible=stages(look).map(id=>all.find(c=>stage(c.id)===id)!);
  const shift=(id:Column,by:number)=>desk?visible[visible.findIndex(c=>c.id===id)+by]?.id:shiftColumn(id,by);
  useEffect(()=>{setEdit(null);setMerging(null);desk?.selectProject(selected??undefined);},[desk,selected]);
  function info(id:string) {
    const card=shared?.find(p=>p.id===id);
    if(!card) return null;
    return <>
      {card.next_task && <span>{card.next_task.title}</span>}
      <small>{card.tasks.open} open{card.due && ' · '+dueLabel(card.due,look.thread.clock)}</small>
      {card.activity && <small className="work-activity">{card.activity.is==='needs_you'?'Needs you':'Working'}</small>}
    </>;
  }
  const load = useCallback(async () => {
    if(desk) return desk.refresh();
    setLoading(true);
    setError(null);
    try {
      setProjects((await client.projects()).items);
    } catch (e) {
      setError(toPortalError(e));
    } finally { setLoading(false); }
  }, [client,desk]);

  useEffect(() => {
    if(desk) return;
    void load();
    store
      .load()
      .then(setBoard)
      .catch((e: unknown) => setMessage(`The board layout could not be read: ${portalMessage(e)}`));
  }, [desk,load,store]);

  async function place(id: string, column: Column, before_id:string|null=null) {
    if(desk) {
      if(!desk.can('projects.board') || before_id===id) return;
      const count=shared?.find(x=>x.id===id)?.tasks.open??0;
      const label=column==='done' ? 'Moved to Done. '+count+' '+(count===1?'task stays':'tasks stay')+' open.' : 'Project moved.';
      await desk.apply(label,()=>desk.store.move(id,{column:stage(column),before_id}));
      return;
    }
    const next = moveCard(board, id, column);
    setBoard(next);
    try {
      await store.save(next);
    } catch (e) {
      setMessage(`Not saved: ${portalMessage(e)}`);
    }
  }

  async function archive(project:Project, restore=false) {
    setBusy(true);
    setError(null);
    try {
      if (restore) await client.projectRestore(project.id);
      else await client.projectDelete(project.id);
      setSelected(null);
      refreshArchive(n=>n+1);
      setUndoArchive(restore ? null : project);
      setMessage(restore ? 'Project brought back.' : '');
      await load();
      onAssigned();
    } catch(e) { setError(toPortalError(e)); }
    finally { setBusy(false); }
  }

  function priority(project: Project, short = false) {
    if (!desk || project.priority === undefined) return null;
    return <PrioritySelect project={project} short={short} disabled={!desk.can('projects.update')} set={(value) =>
      void desk.apply(`Set ${project.name} to ${value ?? 'no'} priority.`, () => desk.store.prioritize(project.id, value))} />;
  }

  async function merge(project: Project, into: Project) {
    if (!desk || busy) return;
    setBusy(true);
    let note = '';
    await desk.apply(`Merged ${project.name} into ${into.name}.`, async () => {
      const result = await desk.store.merge(project.id, into.id);
      note = result.note ?? '';
      return result;
    }, async (undo) => {
      if (undo) {
        if (note) undo.label += ' ' + note;
        undo.local = async () => onAssigned(); // Its chats go back too.
      }
      setSelected(into.id);
      onAssigned();
    });
    setBusy(false);
  }

  async function create() {
    const name = newName.trim();
    if (!name || busy || (desk && !desk.can('projects.create'))) return;
    setBusy(true);
    setError(null);
    try {
      // Preserve the request ID if a reply is lost after the project was created.
      const result = desk
        ? await client.projectCreate({ id:projectId, name, board_column: 'backlog' })
        : await client.projectSave({ name, description: '', instructions: '' });
      setProjectId(crypto.randomUUID());
      setNewName('');
      await load();
      if (result.project) {
        if(!desk) await place(result.project.id, 'backlog');
        setSelected(result.project.id);
      }
      setMessage(`Created “${name}” on the server.`);
    } catch (e) {
      const fault = toPortalError(e);
      setError(desk ? { ...fault, detail: workError(e) } : fault);
    } finally {
      setBusy(false);
    }
  }

  async function saveEdit(project: Project) {
    if (!edit || !opened) return;
    setError(null);
    setBusy(true);
    try {
      if (desk) {
        const patch = changed(opened, edit);
        if (Object.keys(patch).length) await client.projectUpdate(project.id,patch);
      }
      else await client.projectSave({ id: project.id, name: edit.name, description: edit.description, instructions: edit.instructions });
      setEdit(null);
      await load();
      setMessage(`Saved “${edit.name}” on the server.`);
    } catch (e) {
      setError(toPortalError(e));
    } finally {
      setBusy(false);
    }
  }

  async function assignOpen(project: Project) {
    if (!openConversationId) return;
    setBusy(true);
    try {
      await client.conversationAssignProject(openConversationId, project.id);
      onAssigned();
      await load();
      setMessage(`The open chat session now belongs to “${project.name}”.`);
    } catch (e) {
      setError(toPortalError(e));
    } finally {
      setBusy(false);
    }
  }

  function pickUp(project: Project) {
    const column = columnOf(board, project.id);
    if (column === 'backlog' || column === 'planned') void place(project.id, 'doing');
    onPickUp(project);
  }

  const needle = search.trim().toLowerCase();
  const shown = projects.filter((project) => !needle || `${project.name} ${project.description}`.toLowerCase().includes(needle));
  function sessionSummary(project:Project) {
    const count=project.conversation_count ?? conversations.filter(c=>c.project_id===project.id).length;
    const time=project.updated_at ? ago(project.updated_at) : '';
    const full=time.replace(/^(\d+)([mhd])$/,(_,n,u:string)=>n+' '+({m:'minute',h:'hour',d:'day'} as Record<string,string>)[u]+(n==='1'?'':'s')+' ago');
    return count+' '+(count===1?'session':'sessions')+(full?', last used '+full:'');
  }
  const current = projects.find((project) => project.id === selected) ?? null;
  const sessions = [...new Map([...(detail?.chats??[]), ...conversations.filter(row=>row.project_id===current?.id)].map(c=>[c.id,c])).values()];

  const controls = current && !offline && <><ProjectBudget simple={look.detail==='simple'} key={`${scope}:${current.id}`} client={client} catalog={catalog} scope={scope} projectId={current.id} owner={ownerEligible(identity, catalog)} />
          <BuilderNetworkSettings key={`network:${scope}:${current.id}`} client={client} catalog={catalog} scope={scope} projectId={current.id} conversationId={sessions[0]?.id} owner={ownerEligible(identity, catalog)} />
          </>;
  return (
    <section data-look="board" data-id="projects" className={desk?"board work-board":"board"} aria-label="Projects board">
      <header className="cal-toolbar">
        <h2 className="cal-title">Projects</h2>
        <span className="spacer" /><details ref={options} className="project-options"><summary>More</summary><div>
        {canRestore && !!archived.length && <section><h3>Archived projects</h3>{archived.map(project=>
          <p key={project.id}>{project.name} <button disabled={busy || offline} onClick={()=>void archive(project,true)}>Bring it back</button></p>)}</section>}
        <div className="seg" role="group" aria-label="Projects layout">
          <button type="button" aria-pressed={layout === 'board'} onClick={() => setLayout('board')}>
            Board
          </button>
          <button type="button" aria-pressed={layout === 'list'} onClick={() => setLayout('list')}>
            List
          </button>
        </div>
        <span className="spacer" />
        <input
          className="board-search"
          type="search"
          aria-label="Search projects"
          placeholder="Search projects…"
          value={search}
          onChange={(e) => setSearch(e.target.value)}
        />
        <form
          className="board-new"
          onSubmit={(event) => {
            event.preventDefault();
            void create();
          }}
        >
          <input aria-label="New project name" placeholder="New project name" value={newName} onChange={(e) => setNewName(e.target.value)} />
          <button disabled={busy || !newName.trim() || !!desk&&!desk.can('projects.create')}>Add</button>
        </form>
        </div></details>
        <button type="button" className="primary" disabled={offline} onClick={() => onAskPm(boardSummary(board, projects))}>
          Ask the project manager…
        </button>
      </header>
      {!projects.length && <ListState loading={desk?desk.loading:loading} failed={error} retry={load}>No projects yet.{' '}
        <button type="button" onClick={()=>{ if (options.current) { options.current.open = true; options.current.querySelector<HTMLInputElement>('.board-new input')?.focus(); } }}>Add a project</button></ListState>}
      {!!projects.length && error && (
        <p role="alert" className="fault-inline">
          {desk ? workError(error) : <ReadFaultText client={client} error={error} />}
        </p>
      )}

      {!!projects.length && layout === 'list' && (
        <div className="project-list">
          {shown.length ? (
            <table>
              <thead>
                <tr>
                  {(
                    [
                      ['name', 'Project'],
                      ['status', 'Status'],
                      ['priority', 'Priority'],
                      ['sessions', 'Sessions'],
                      ['updated', 'Updated'],
                    ] as [SortKey, string][]
                  ).filter(([key]) => key !== 'priority' || ranked).map(([key, label]) => (
                    <th key={key} aria-sort={sort.key === key ? (sort.desc ? 'descending' : 'ascending') : 'none'}>
                      <button type="button" onClick={() => setSort({ key, desc: sort.key === key ? !sort.desc : key !== 'name' })}>
                        {label}
                        {sort.key === key ? (sort.desc ? ' ▾' : ' ▴') : ''}
                      </button>
                    </th>
                  ))}
                  <th>Summary</th>
                  <th />
                </tr>
              </thead>
              <tbody>
                {[...shown]
                  .sort((a, b) => {
                    const by =
                      sort.key === 'name'
                        ? a.name.localeCompare(b.name)
                        : sort.key === 'status'
                          ? COLUMN_RANK[columnOf(board, a.id)] - COLUMN_RANK[columnOf(board, b.id)]
                          : sort.key === 'priority'
                            ? rankOf(a) - rankOf(b)
                            : sort.key === 'sessions'
                              ? a.conversation_count - b.conversation_count
                              : String(a.updated_at).localeCompare(String(b.updated_at));
                    return sort.desc ? -by : by;
                  })
                  .map((project) => (
                    <tr key={project.id} className={selected === project.id ? 'selected' : undefined} onClick={() => setSelected(project.id)}>
                      <td>
                        <strong>{txt(project.name, 'Untitled project')}</strong>
                      </td>
                      <td>
                        <select
                          disabled={offline} aria-label={`Status of ${project.name}`}
                          value={columnOf(board, project.id)}
                          onClick={(event) => event.stopPropagation()}
                          onChange={(event) => void place(project.id, event.target.value as Column)}
                        >
                          {all.map((column) => (
                            <option key={column.id} value={column.id}>
                              {column.label}
                            </option>
                          ))}
                        </select>
                      </td>
                      {ranked && <td>{priority(project, true)}</td>}
                      <td>{project.conversation_count}</td>
                      <td>{project.updated_at ? ago(project.updated_at) : '—'}</td>
                      <td className="summary">{project.description || <span className="subtle">—</span>}</td>
                      <td>
                        <button
                          type="button"
                          disabled={offline} onClick={(event) => {
                            event.stopPropagation();
                            pickUp(project);
                          }}
                        >
                          Pick up
                        </button>
                      </td>
                    </tr>
                  ))}
              </tbody>
            </table>
          ) : (
            <p className="board-empty list-empty">
              {projects.length
                ? 'No project matches the search.'
                : 'No projects on the server yet. Add one above, or ask the PM to help you shape one.'}
            </p>
          )}
        </div>
      )}

      <div className="board-columns" style={{gridTemplateColumns:"repeat("+visible.length+", minmax(max(142px,9em),1fr))"}} hidden={!projects.length || layout !== 'board'}>
        {visible.map((column) => {
          const cards = cardsIn(board, shown, column.id);
          return (
            <div
              key={column.id} data-id={stage(column.id)}
              className={`board-column ${column.id}${over === column.id ? ' over' : ''}`}
              onDragOver={(event) => {
                event.preventDefault();
                setOver(column.id);
              }}
              onDragLeave={() => setOver((now) => (now === column.id ? null : now))}
              onDrop={(event) => {
                event.preventDefault();
                const id = desk ? dragging : event.dataTransfer.getData('text/plain') || dragging;
                setOver(null);
                setDragging(null);
                if (id) void place(id, column.id);
              }}
            >
              <header title={column.hint}>
                <h3>{column.label}</h3>
                <small>{desk?cards.reduce((sum,p)=>sum+(shared?.find(c=>c.id===p.id)?.tasks.open??0),0)+' open':cards.length}</small>
              </header>
              <div className="board-cards">
                {cards.map((project) => (
                  <article
                    key={project.id}
                    className={`board-card${selected === project.id ? ' selected' : ''}${dragging === project.id ? ' dragging' : ''}`}
                    draggable={!offline}
                    onDrop={desk?event=>{
                      event.preventDefault();event.stopPropagation();
                      if(dragging) void place(dragging,column.id,project.id);
                      setDragging(null);setOver(null);
                    }:undefined}
                    onDragStart={(event) => {
                      event.dataTransfer.setData('text/plain', project.id);
                      setDragging(project.id);
                    }}
                    onDragEnd={() => setDragging(null)}
                  >
                    <button type="button" className="card-main" onClick={() => setSelected(selected === project.id ? null : project.id)}>
                      <strong>{txt(project.name, 'Untitled project')}</strong>
                      {desk ? info(project.id) : <>{project.description && <span className="card-desc">{project.description}</span>}
                      <small>
                        {column.label} · {sessionSummary(project)}
                      </small></>}
                    </button>
                    {priority(project)}
                    <div className="card-actions">
                      <button
                        type="button"
                        aria-label="Move left"
                        disabled={offline||!shift(column.id, -1)}
                        onClick={() => {
                          const to = shift(column.id, -1);
                          if (to) void place(project.id, to);
                        }}
                      >
                        ◂
                      </button>
                      <button type="button" disabled={offline} className="pick" onClick={() => pickUp(project)} title="Open a PM session for this project">
                        Pick up
                      </button>
                      <button
                        type="button"
                        aria-label="Move right"
                        disabled={offline||!shift(column.id, 1)}
                        onClick={() => {
                          const to = shift(column.id, 1);
                          if (to) void place(project.id, to);
                        }}
                      >
                        ▸
                      </button>
                    </div>
                  </article>
                ))}
                {!cards.length && <p className="board-empty">{column.hint}</p>}
              </div>
            </div>
          );
        })}
      </div>

      {current && (
        <section className="board-detail" aria-label="Project detail">
          <header>
            <h3>{txt(current.name, 'Untitled project')}</h3>
            <small className="subtle">
              {desk?<label>Move to<select disabled={offline} value={columnOf(board,current.id)}
                onChange={e=>void place(current.id,e.target.value as Column)}>
                {all.map(c=><option key={c.id} value={c.id}>{c.label}</option>)}</select></label>:
                <>{COLUMNS.find((row) => row.id === columnOf(board, current.id))?.label} · <code>{current.id}</code></>}
              {ranked && <label>Priority{priority(current, true)}</label>}
            </small>
            <span className="spacer" />
            <button type="button" className="primary" disabled={offline} onClick={() => pickUp(current)}>
              Pick up with the PM
            </button>
            {!edit && canRestore && (desk ? desk.has('projects.delete') : offers?.includes('projects.delete')) && <button type="button" disabled={busy || offline}
              onClick={()=>void archive(current)}>Archive project</button>}
            {!edit && desk?.has('projects.merge') && projects.length > 1 && <button type="button" disabled={busy || offline}
              aria-expanded={merging !== null} onClick={()=>setMerging(merging === null ? '' : null)}>Merge into…</button>}
            {!edit && (
              <button type="button" disabled={!!desk&&(!detail||!desk.can('projects.update'))} onClick={() => {
                const initial = { name: current.name, description: current.description, instructions: current.instructions };
                setOpened(initial);
                setEdit(initial);
              }}>
                Edit
              </button>
            )}
            <button type="button" onClick={() => void assignOpen(current)} disabled={busy || !openConversationId || !!desk&&!desk.can('conversations.assign_project')} title="Moves the chat session open on the right into this project">
              Add open chat to project
            </button>
            <button type="button" className="link" onClick={() => setSelected(null)}>
              Close
            </button>
          </header>
          {merging !== null && !edit && (
            <form className="board-merge" onSubmit={(event) => {
              event.preventDefault();
              const into = projects.find((p) => p.id === merging);
              if (into) void merge(current, into);
            }}>
              <label htmlFor="board-merge">Merge {current.name} into</label>
              <select id="board-merge" value={merging} onChange={(e) => setMerging(e.target.value)}>
                <option value="">Choose a project</option>
                {projects.filter((p) => p.id !== current.id).sort((a, b) => a.name.localeCompare(b.name))
                  .map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}
              </select>
              <p>Its {detail?.app?.opens === 'anywhere' ? 'chats, tasks and calendar entries' : 'chats, tasks, calendar entries and apps'}
                {' '}move there, and its text is added to that project’s.{detail?.files && ' Its files stay in its own folder.'}
                {detail?.app?.opens === 'anywhere' && ' Its Library cards open a page there, so they stay too.'} {current.name} is
                then archived. You can undo this right after, or ask Bob to undo it later.</p>
              <div className="row-actions">
                <button className="primary" disabled={offline || busy || !merging}>Merge</button>
                <button type="button" onClick={() => setMerging(null)}>Cancel</button>
              </div>
            </form>
          )}
          {desk?.has('tasks.list') && <TaskList key={current.id} desk={desk} project={current.id} chats={conversations} openChat={onOpenSession}/>}
          {detail?.app && <button className="link" onClick={()=>openApp?.(detail.app!.id)}>Open {detail.app.name} in Library</button>}
          {detail?.files && <details><summary>Files · {detail.files.items.length}{detail.files.more?'+':''}</summary>
            {detail.files.items.map(f=><p key={f.path}>{f.name}</p>)}</details>}
          {look.detail === 'pro' && controls}
          {edit ? (
            <form
              className="board-edit"
              onSubmit={(event) => {
                event.preventDefault();
                void saveEdit(current);
              }}
            >
              <label htmlFor="board-name">Name</label>
              <input id="board-name" value={edit.name} onChange={(e) => setEdit({ ...edit, name: e.target.value })} />
              <label htmlFor="board-desc">Summary</label>
              <textarea id="board-desc" rows={3} value={edit.description} onChange={(e) => setEdit({ ...edit, description: e.target.value })} />
              <label htmlFor="board-instr">Instructions for the agents</label>
              <textarea id="board-instr" rows={4} value={edit.instructions} onChange={(e) => setEdit({ ...edit, instructions: e.target.value })} />
              <div className="row-actions">
                <button className="primary" disabled={offline || busy || !edit.name.trim()}>
                  Save to server
                </button>
                <button type="button" onClick={() => setEdit(null)}>
                  Cancel
                </button>
              </div>
            </form>
          ) : (
            <div className="board-detail-body">
              <div>
                <h4>Summary</h4>
                <p className="pre">{current.description || <span className="subtle">No summary yet — ask the PM to write one.</span>}</p>
                <h4>Instructions for the agents</h4>
                <p className="pre">{current.instructions || <span className="subtle">None.</span>}</p>
              </div>
              <div>
                <h4>Sessions · {sessions.length}</h4>
                {sessions.length ? (
                  <ul className="board-sessions">
                    {sessions.map((row) => (
                      <li key={row.id}>
                        <PageRow disabled={offline} item={{
                          title:txt(row.title, 'Untitled session'),
                          note:(row.face_id ? faceLabel(row.face_id) : 'Bob') + (row.running ? ' · Working' : ''),
                          state:ago(String(row.updated_at ?? row.created_at ?? '')),
                          open:()=>onOpenSession(row.id),
                        }}>
                          <Avatar agent={{key:row.face_id ?? '',name:row.face_id ? faceLabel(row.face_id) : 'Bob'}} size={26} status={row.running?'working':'idle'}/>
                        </PageRow>
                      </li>
                    ))}
                  </ul>
                ) : (
                  <p className="subtle">No sessions yet. Pick it up to start one with the project manager.</p>
                )}
              </div>
            </div>
          )}
          {look.detail === 'simple' && controls && ownerEligible(identity,catalog) &&
            <details><summary>For experts</summary>{controls}</details>}
        </section>
      )}
      {undoArchive && <TimedNotice key={undoArchive.id} dismiss={()=>setUndoArchive(null)}>
        Archived “{undoArchive.name}”. <button disabled={busy || offline} onClick={()=>void archive(undoArchive,true)}>Bring it back</button>
      </TimedNotice>}
      {message.startsWith('Created ') || message==='Project brought back.' ? <TimedNotice key={message} dismiss={()=>setMessage('')}>{message}</TimedNotice> : <p className="cal-message">
        {message || (desk?'':
          'Drag cards between columns or use ◂ ▸. Pick up a project to work with the project manager.')}
      </p>}
    </section>
  );
}
