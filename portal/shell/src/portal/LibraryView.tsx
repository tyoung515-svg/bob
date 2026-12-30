import { Protected } from './look/Protected';
import { ListState } from './ListState';
import { ReadFaultText } from './provider-restart';
// Library (owner request 2026-11-02): a Steam/Xbox-style home for the apps and
// workflows Bob builds — browse, launch, open in the Workspace, and hand to an
// agent to drive or manage. "+ New app" plans one and starts a server project.
// The Workflow builder sketches what you want for the agent; it is not wired.
import { useEffect, useRef, useState } from 'react';
import type { PortalClient } from './portal-client';
import { portalMessage, toPortalError } from './portal-protocol';
import type { PortalError, Project } from './portal-protocol';
import { KIND_LABEL, STATUS_LABEL, newApp, newSketch } from './library';
import type { AppKind, AppStatus, LibraryApp, LibraryStore, Sketch } from './library';
import { moveCard } from './board';
import type { BoardStore } from './board';
import { WorkflowSketch } from './WorkflowSketch';
import { WorkflowLibrary } from './WorkflowLibrary';
import { agentShades, catalog } from './look/resolve';
import { LookIcon } from './look/LookIcon';
import { useLook } from './look/store';
import { ago, hue, initials } from './agents';
import { localDay } from './local-time';
import { LibraryPage, canOpen, coverTimes, coverUrl } from './LibraryPage';
import { opensHere, useOpenPage, webAddress } from './page-window';
import { workError, type WorkDesk } from './work-desk';
import type { App } from './work-protocol';
import { LibraryResult } from './SaveToLibrary';

export type AppAsk = 'drive' | 'manage' | 'fix';

function Cover({ app, desk, big = false }: { desk?:WorkDesk|null; app: Pick<LibraryApp, 'id' | 'name' | 'kind'>; big?: boolean }) {
  const { palette } = useLook();
  const [url,setUrl]=useState('');
  const saved=desk?.store.snapshot.library.find(a=>a.id===app.id), sha=saved?.picture_sha256, times=coverTimes(app.id);
  useEffect(()=>{
    let alive=true; setUrl('');
    if(sha && desk) void coverUrl(desk,app.id,sha).then(src=>{if(alive)setUrl(src);});
    return ()=>{alive=false;};
  },[desk,desk?.online,sha,app.id,times]);
  if(url) return <img className={'lib-cover'+(big?' big':'')} alt="" src={url}/>;
  const colors=agentShades(catalog.agent_colors[hue(app.id)%catalog.agent_colors.length],palette);
  return (
    <div
      style={{backgroundColor:colors.disc,color:colors.letters}}
      className={`lib-cover ${app.kind}${big ? ' big' : ''}`}
      aria-hidden="true"
    >
      {saved?.icon && catalog.icons.includes(saved.icon) ? <LookIcon name={saved.icon}/> : <span>{initials(app.name || '?')}</span>}
    </div>
  );
}

function stepCount(count: number) {
  return `${count} ${count === 1 ? 'step' : 'steps'}`;
}

function launched(at:string) {
  const since=ago(at);
  return /^\d+[mhd]$/.test(since)?since+' ago':since;
}
type Form = { projectId?:string; base?:App; prior?:LibraryApp; mode: 'new' | 'add' | 'edit'; app: LibraryApp; idea: string; badAddress?: boolean };

export function LibraryView({
  client,desk,target,onTarget,
  store,
  boardStore,
  onPlan,
  onAsk,
  onSendSketch,
  onOpenFolder,
  onOpenProjects,
}: {
  client: PortalClient;desk?:WorkDesk|null;target?:string;onTarget?:()=>void;
  store: LibraryStore;
  boardStore: BoardStore;
  /** A new app's first PM session, inside its new server project. */
  onPlan: (app: LibraryApp, idea: string) => void;
  onAsk: (app: LibraryApp, mode: AppAsk) => void;
  onSendSketch: (sketch: Sketch, app: LibraryApp | null) => void;
  onOpenFolder: (folder: string) => void;
  onOpenProjects: () => void;
}) {
  const [tab, setTab] = useState<'library' | 'workflows' | 'builder'>('library');
  const [legacyApps, setApps] = useState<LibraryApp[]>([]);
  const [sketches, setSketches] = useState<Sketch[]>([]);
  const [legacyProjects, setProjects] = useState<Project[]>([]);
  const apps=desk?.apps??legacyApps;
  const projects=desk?.store.snapshot.projects??legacyProjects;
  const offline=!!desk&&!desk.online;
  const [selected, setSelected] = useState<string | null>(null);
  const page = useOpenPage();
  const [sketchId, setSketchId] = useState<string | null>(null);
  const [kindFilter, setKindFilter] = useState<AppKind | 'all'>('all');
  const [search, setSearch] = useState('');
  useEffect(()=>{if(target) {setSelected(target);onTarget?.();}},[target]);
  const [form, setForm] = useState<Form | null>(null);
  const [saving,setSaving]=useState(false);
  const [error, setError] = useState<PortalError | null>(null);
  const [message, setMessage] = useState('');
  const [attempt,retry] = useState(0);
  const [appsRead,readApps] = useState<'loading'|'ready'|PortalError>('loading');
  const [sketchesRead,readSketches] = useState<'loading'|'ready'|PortalError>('loading');
  useEffect(()=>{if(offline) setTab('library');},[offline]);
  const saveTimer = useRef<number | null>(null);

  useEffect(() => {
    readApps('loading');
    readSketches('loading');
    if(desk) readApps('ready');
    else void store.apps().then(rows => {setApps(rows);readApps('ready');}).catch(e=>readApps(toPortalError(e)));
    void store
      .sketches()
      .then((rows) => {
        readSketches('ready');
        setSketches(rows);
        setSketchId((current) => current ?? rows[0]?.id ?? null);
      })
      .catch(e => readSketches(toPortalError(e)));
    if(!desk) void client
      .projects()
      .then((page) => setProjects(page.items))
      .catch(() => undefined);
  }, [desk,store,client,attempt]);

  async function saveApps(next: LibraryApp[], note?: string) {
    if(desk) {
      for(const row of next) {
        const prior=apps.find(a=>a.id===row.id);
        if(row!==prior) await desk.saveApp(row,desk.store.snapshot.library.find(a=>a.id===row.id),prior);
      }
      return;
    }
    setApps(next);
    try {
      await store.saveApps(next);
      if (note) setMessage(note);
    } catch (e) {
      setMessage(`Not saved: ${portalMessage(e)}`);
    }
  }

  function changeSketch(next: Sketch) {
    setSketches((rows) => {
      const all = rows.some((row) => row.id === next.id) ? rows.map((row) => (row.id === next.id ? next : row)) : [...rows, next];
      // Dragging changes a sketch many times a second; write once it settles.
      if (saveTimer.current !== null) window.clearTimeout(saveTimer.current);
      saveTimer.current = window.setTimeout(() => void store.saveSketches(all).catch(() => setMessage('The sketch could not be saved.')), 600);
      return all;
    });
  }

  function addSketch(app: LibraryApp | null) {
    const sketch = newSketch(app ? `${app.name} workflow` : `Sketch ${sketches.length + 1}`);
    changeSketch(sketch);
    setSketchId(sketch.id);
    setTab('builder');
    if (app) void saveApps(apps.map((row) => (row.id === app.id ? { ...row, sketch_id: sketch.id } : row)));
  }

  async function launch(app: LibraryApp) {
    try {
      setMessage('');
      const pid = await store.launch(app.command, app.folder);
      await saveApps(
        apps.map((row) => (row.id === app.id ? { ...row, launches: row.launches + 1, last_launched: new Date().toISOString() } : row)),
        `Started ${app.name} (process ${pid}).`,
      );
    } catch (e) {
      setMessage('Could not start ' + app.name + '. Check the launch command and folder.');
    }
  }

  async function submit() {
    if (!form || !form.app.name.trim()) return;
    setError(null);
    const app = { ...form.app, name: form.app.name.trim() };
    if (app.url?.trim()) {
      app.url = webAddress(app.url);
      if (!app.url) { setForm({ ...form, badAddress: true }); document.getElementById('lib-url')?.focus(); return; }
    } else if ('url' in app) app.url = null;
    if (form.mode === 'new') {
      try {
        const created = desk?await client.projectCreate({id:form.projectId,name:app.name,description:form.idea.trim(),board_column:'planned'}):await client.projectSave({ name: app.name, description: form.idea.trim(), instructions: '' });
        const project = created.project ?? null;
        const entry: LibraryApp = { ...app, status: 'planned', project_id: project?.id ?? null, summary: form.idea.trim() };
        if(desk) {
          if(!await desk.saveApp(entry)) return;
        } else await saveApps([entry, ...apps], `Planned ${entry.name}${project ? ' and started its project' : ''}.`);
        if (project && !desk && 'conversation_count' in project) {
          try {
            await boardStore.save(moveCard(await boardStore.load(), project.id, 'planned'));
          } catch {
            // The project exists either way; its board column is a convenience.
          }
          setProjects((rows) => [project, ...rows]);
        }
        setSelected(entry.id);
        setForm(null);
        onPlan(entry, form.idea.trim());
      } catch (e) {
        setError(toPortalError(e));
      }
      return;
    }
    if(desk) {
      if(await desk.saveApp(app,form.base,form.prior)) {setSelected(app.id);setForm(null);}
      return;
    }
    const exists = apps.some((row) => row.id === app.id);
    await saveApps(exists ? apps.map((row) => (row.id === app.id ? app : row)) : [app, ...apps], exists ? `Saved ${app.name}.` : `Added ${app.name}.`);
    setSelected(app.id);
    setForm(null);
  }

  async function remove(app: LibraryApp) {
    if(desk) {
      if(!await desk.apply(app.name + ' removed from Library.',()=>desk.store.remove('app',app.id))) return;
    } else await saveApps(
      apps.filter((row) => row.id !== app.id),
      `Removed ${app.name} from the library (its project and files are untouched).`,
    );
    setSelected(null);
    setForm(null);
  }

  const needle = search.trim().toLowerCase();
  const shown = apps.filter(
    (app) => (kindFilter === 'all' || app.kind === kindFilter) && (!needle || `${app.name} ${app.summary}`.toLowerCase().includes(needle)),
  );
  const current = apps.find((app) => app.id === selected) ?? null;
  const recent = [...apps].filter((app) => app.last_launched).sort((a, b) => String(b.last_launched).localeCompare(String(a.last_launched))).slice(0, 6);
  const sketch = sketches.find((row) => row.id === sketchId) ?? null;
  const projectName = (id: string | null) => (id ? projects.find((row) => row.id === id)?.name ?? (desk?'Linked project':id) : null);

  function formView(state: Form) {
    const set = (change: Partial<LibraryApp>) => setForm({ ...state, app: { ...state.app, ...change } });
    return (
      <form
        className="lib-form"
        onSubmit={(event) => {
          event.preventDefault();
          if(!saving) {setSaving(true);void submit().finally(()=>setSaving(false));}
        }}
      >
        <h3>{state.mode === 'new' ? 'Plan a new app' : state.mode === 'add' ? 'Add an existing app' : `Edit ${state.app.name}`}</h3>
        <label htmlFor="lib-name">Name</label>
        <input id="lib-name" autoFocus value={state.app.name} onChange={(e) => set({ name: e.target.value })} />
        <label htmlFor="lib-kind">Kind</label>
        <select id="lib-kind" value={state.app.kind} onChange={(e) => set({ kind: e.target.value as AppKind })}>
          {(Object.keys(KIND_LABEL) as AppKind[]).map((kind) => (
            <option key={kind} value={kind}>
              {KIND_LABEL[kind]}
            </option>
          ))}
        </select>
        {state.mode === 'new' ? (
          <>
            <label htmlFor="lib-idea">What should it do? Rough is fine — the PM will ask.</label>
            <textarea id="lib-idea" rows={4} value={state.idea} onChange={(e) => setForm({ ...state, idea: e.target.value })} />
            <p className="subtle">Creates a project on the server, puts it in Planned on the board, and opens a PM session to plan it with you.</p>
          </>
        ) : (
          <>
            <label htmlFor="lib-summary">Summary</label>
            <textarea id="lib-summary" rows={2} value={state.app.summary} onChange={(e) => set({ summary: e.target.value })} />
            {desk?.keepsAddresses && (
              <>
                <label htmlFor="lib-url">Web address (optional)</label>
                <input
                  id="lib-url"
                  inputMode="url"
                  autoCapitalize="off"
                  spellCheck={false}
                  placeholder="e.g. example.com"
                  value={state.app.url ?? ''}
                  aria-invalid={state.badAddress || undefined}
                  aria-describedby="lib-url-note"
                  onChange={(e) => setForm({ ...state, badAddress: false, app: { ...state.app, url: e.target.value } })}
                />
                <p id="lib-url-note" className={state.badAddress ? 'fault-inline' : 'subtle'} role={state.badAddress ? 'alert' : undefined}>
                  {state.badAddress ? 'This is not a web address. Paste the whole link.' : 'Open then shows this website inside Bob.'}
                </p>
              </>
            )}
            <label htmlFor="lib-command">Launch command on this PC (optional)</label>
            <input id="lib-command" placeholder="e.g. ./run.sh or xdg-open http://localhost:3000" value={state.app.command} onChange={(e) => set({ command: e.target.value })} />
            <label htmlFor="lib-folder">Folder on this PC (optional)</label>
            <input id="lib-folder" placeholder="~/Projects/…" value={state.app.folder} onChange={(e) => set({ folder: e.target.value })} />
            <label htmlFor="lib-status">Status</label>
            <select id="lib-status" value={state.app.status} onChange={(e) => set({ status: e.target.value as AppStatus })}>
              {(Object.keys(STATUS_LABEL) as AppStatus[]).map((status) => (
                <option key={status} value={status}>
                  {STATUS_LABEL[status]}
                </option>
              ))}
            </select>
            <label htmlFor="lib-project">Project</label>
            <select id="lib-project" value={state.app.project_id ?? ''} onChange={(e) => set({ project_id: e.target.value || null })}>
              <option value="">None</option>
              {projects.map((project) => (
                <option key={project.id} value={project.id}>
                  {project.name}
                </option>
              ))}
            </select>
          </>
        )}
        {error && (
          <p role="alert" className="fault-inline">
            {desk ? workError(error) : <ReadFaultText client={client} error={error} />}
          </p>
        )}
        <div className="row-actions">
          <button className="primary" disabled={saving || !state.app.name.trim() || offline || !!desk&&(!desk.can(state.mode==='edit'?'library.change':'library.create') || state.mode==='new'&&!desk.can('projects.create'))}>
            {state.mode === 'new' ? 'Plan it with the PM' : 'Save'}
          </button>
          <button type="button" onClick={() => setForm(null)}>
            Cancel
          </button>
          {state.mode === 'edit' && (
            <Protected label="Remove from library" when={!desk?.has('work.undo')} context={<p>{state.app.name}</p>}>
            <button type="button" className="danger" disabled={!!desk&&!desk.can('library.delete')} onClick={() => void remove(state.app)}>
              Remove from library
            </button></Protected>
          )}
        </div>
      </form>
    );
  }

  function tile(app: LibraryApp, note: string) {
    const base = desk?.store.snapshot.library.find(a => a.id === app.id);
    return (
      <div key={app.id} className="lib-tile-slot">
        <button type="button" className="lib-tile" onClick={() => setSelected(app.id)}>
          <Cover desk={desk} app={app} />
          <strong>{app.name}</strong>
          <small>{note}</small>
        </button>
        {page && base && opensHere(base) && (
          <button type="button" className="lib-tile-open" aria-label={'Open ' + app.name} disabled={!canOpen(desk!, base)} onClick={() => page.open({ kind: 'app', id: app.id }, app.name)}>
            Open
          </button>
        )}
      </div>
    );
  }

  function detail(app: LibraryApp) {
    const project = projectName(app.project_id);
    const base=desk?.store.snapshot.library.find(a=>a.id===app.id);
    const launchButton = <Protected label="Launch on this PC" when={!!app.command}
      context={<><strong>{app.name}</strong><p>{app.folder}</p><pre>{app.command}</pre></>}>
      <button type="button" className={desk?undefined:'primary play'} disabled={offline||!app.command}
        onClick={()=>void launch(app)} title={app.command || 'Add a launch command in Edit'}>
        {desk?'Launch on this PC':'▶ Launch'}
      </button>
    </Protected>;
    const attached = sketches.find((row) => row.id === app.sketch_id) ?? null;
    return (
      <div className="lib-detail">
        <div className="lib-hero">
          <Cover desk={desk} app={app} big />
          <div className="lib-hero-text">
            <small>
              {KIND_LABEL[app.kind]} · {STATUS_LABEL[app.status]}
            </small>
            <h1>{app.name}</h1>
            <div className="lib-play">
              {desk && base ? <>
                <LibraryPage key={app.id} desk={desk} app={base}/>
                {app.command && launchButton}
                {app.folder && <button disabled={offline} onClick={()=>onOpenFolder(app.folder)}>Open in Workspace</button>}
                {!app.command && !opensHere(base) && !base.found_url && <span>{base.opens==='pc'?'Opens on your PC':'Nothing to open yet'}</span>}
                {base.activity && <span>{base.activity.is==='working'?'Being changed':'Needs you'}</span>}
              </>:app.project_id ? <LibraryResult client={client} projectId={app.project_id} /> : <>{launchButton}
              <button type="button" disabled={!app.folder} onClick={() => onOpenFolder(app.folder)}>
                Open in Workspace
              </button></>}
              <button disabled={offline||desk?.moving} type="button" onClick={() => setForm({ mode: 'edit', base, prior:app, app, idea: '' })}>
                Edit
              </button>
            </div>
          </div>
        </div>
        <div className="lib-body">
          <section>
            <h4>About</h4>
            <p>{app.summary || <span className="subtle">No summary yet.</span>}</p>
            <h4>Agents</h4>
            <div className="work-on-it">
              <button type="button" disabled={offline} onClick={() => onAsk(app, 'drive')} title="Use it or run something with it">
                Drive it
              </button>
              <button type="button" disabled={offline} onClick={() => onAsk(app, 'manage')} title="Review, update, document">
                Manage it
              </button>
              <button type="button" disabled={offline} onClick={() => onAsk(app, 'fix')}>
                Fix a problem
              </button>
            </div>
            <h4>Workflow sketch</h4>
            {attached ? (
              <p>
                <button
                  type="button"
                  className="link" disabled={offline}
                  onClick={() => {
                    setSketchId(attached.id);
                    setTab('builder');
                  }}
                >
                  {attached.name}
                </button>{' '}
                <small className="subtle">{stepCount(attached.nodes.length)}</small>
              </p>
            ) : (
              <button type="button" disabled={offline} onClick={() => addSketch(app)}>
                Sketch its workflow
              </button>
            )}
          </section>
          <dl className="facts lib-stats">
            <dt>launches</dt>
            <dd>{app.launches}</dd>
            <dt>last launched</dt>
            <dd>{app.last_launched ? launched(app.last_launched) : 'never'}</dd>
            <dt>project</dt>
            <dd>
              {project ? (
                <button type="button" className="link" onClick={onOpenProjects}>
                  {project}
                </button>
              ) : (
                'none'
              )}
            </dd>
            <dt>folder</dt>
            <dd>{app.folder ? <code>{app.folder}</code> : '—'}</dd>
            <dt>command</dt>
            <dd>{app.command ? <code>{app.command}</code> : '—'}</dd>
            {app.url && <><dt>web address</dt>
            <dd><code>{app.url}</code></dd></>}
            <dt>added</dt>
            <dd>{localDay(app.created_at)}</dd>
          </dl>
        </div>
      </div>
    );
  }

  return (
    <section className={desk?'lib work-lib':'lib'} aria-label="Library">
      <header className="cal-toolbar">
        <h2 className="cal-title">Library</h2>
        <div className="seg" role="group" aria-label="Library section">
          <button type="button" aria-pressed={tab === 'library'} onClick={() => setTab('library')}>
            Apps
          </button>
          <button type="button" aria-pressed={tab === 'builder'} disabled={offline} onClick={() => setTab('builder')}>
            Workflow builder
          </button>
          <button type="button" aria-pressed={tab === 'workflows'} disabled={offline} onClick={() => setTab('workflows')}>Workflows</button>
        </div>
        <span className="spacer" />
        {tab === 'library' && (
          <>
            <input className="board-search" type="search" aria-label="Search the library" placeholder="Search…" value={search} onChange={(e) => setSearch(e.target.value)} />
            <button type="button" disabled={offline||desk?.moving} onClick={() => setForm({ mode: 'add', app: { ...newApp(''), status: 'ready' }, idea: '' })}>
              Add existing
            </button>
            <button type="button" className="primary" disabled={offline||desk?.moving} onClick={() => setForm({ mode: 'new', projectId:desk?crypto.randomUUID():undefined, app: newApp(''), idea: '' })}>
              + New app
            </button>
          </>
        )}
        {tab === 'builder' && (
          <button type="button" className="primary" onClick={() => addSketch(null)}>
            + New sketch
          </button>
        )}
      </header>

      {tab === 'workflows' ? <WorkflowLibrary onSketch={async sketch => {
        if (saveTimer.current !== null) {window.clearTimeout(saveTimer.current);saveTimer.current=null;}
        const all=[...sketches,sketch];await store.saveSketches(all);setSketches(all);setSketchId(sketch.id);setTab('builder');
      }} /> : tab === 'library' ? (
        <div className="lib-main">
          <nav className="lib-list" aria-label="Library items">
            <div className="lib-filters">
              {(['all', 'app', 'workflow', 'tool'] as const).map((kind) => (
                <button key={kind} type="button" aria-pressed={kindFilter === kind} onClick={() => setKindFilter(kind)}>
                  {kind === 'all' ? 'All' : `${KIND_LABEL[kind]}s`}
                </button>
              ))}
            </div>
            <button type="button" className={`lib-home${selected === null ? ' active' : ''}`} onClick={() => setSelected(null)}>
              Home
            </button>
            {shown.map((app) => (
              <button key={app.id} type="button" className={`lib-item${selected === app.id ? ' active' : ''}`} onClick={() => setSelected(app.id)}>
                <Cover desk={desk} app={app} />
                <span>
                  <strong>{app.name}</strong>
                  <small>
                    {KIND_LABEL[app.kind]} · {STATUS_LABEL[app.status]}
                  </small>
                </span>
              </button>
            ))}

          </nav>
          <div className="lib-stage">
            {form ? (
              formView(form)
            ) : current ? (
              detail(current)
            ) : apps.length ? (
              <div className="lib-home-view">
                {recent.length > 0 && (
                  <>
                    <h3>Jump back in</h3>
                    <div className="lib-tiles recent">
                      {recent.map((app) => tile(app, app.last_launched ? launched(app.last_launched) : ''))}
                    </div>
                  </>
                )}
                <h3>All {kindFilter === 'all' ? 'items' : `${KIND_LABEL[kindFilter].toLowerCase()}s`} · {shown.length}</h3>
                <div className="lib-tiles">
                  {shown.map((app) => tile(app, `${KIND_LABEL[app.kind]} · ${STATUS_LABEL[app.status]}`))}
                  <button type="button" className="lib-tile add" disabled={offline||desk?.moving} onClick={() => setForm({ mode: 'new', projectId:desk?crypto.randomUUID():undefined, app: newApp(''), idea: '' })}>
                    <div className="lib-cover plus">+</div>
                    <strong>New app</strong>
                    <small>Plan it with the PM</small>
                  </button>
                </div>
              </div>
            ) : appsRead !== 'ready' ? <ListState loading failed={typeof appsRead==='object' ? appsRead : null} retry={()=>retry(attempt+1)}>Add an app to your library.</ListState> : (
              <div className="lib-empty">
                <h1>Your library is empty</h1>
                <p>Apps and workflows Bob builds for you live here, ready to launch and manage with your agents.</p>
                <div className="row-actions">
                  <button type="button" className="primary" disabled={offline||desk?.moving} onClick={() => setForm({ mode: 'new', projectId:desk?crypto.randomUUID():undefined, app: newApp(''), idea: '' })}>
                    + Plan a new app
                  </button>
                  <button type="button" disabled={offline||desk?.moving} onClick={() => setForm({ mode: 'add', app: { ...newApp(''), status: 'ready' }, idea: '' })}>
                    Add an existing app
                  </button>
                </div>
                {!desk && <p className="subtle">The server has no list of built apps yet, so the library holds what you add here (kept on this PC).</p>}
              </div>
            )}
          </div>
        </div>
      ) : (
        <div className="lib-builder">
          <nav className="lib-list" aria-label="Sketches">
            {sketches.map((row) => (
              <div key={row.id} className={`lib-sketch-row${row.id === sketchId ? ' active' : ''}`}>
                <button type="button" onClick={() => setSketchId(row.id)}>
                  <strong>{row.name}</strong>
                  <small>
                    {stepCount(row.nodes.length)} · {ago(row.updated_at)}
                  </small>
                </button>
              </div>
            ))}
            {!sketches.length && <ListState loading={sketchesRead==='loading'} failed={typeof sketchesRead==='object' ? sketchesRead : null} retry={()=>retry(attempt+1)}>Choose New sketch to begin.</ListState>}
            {sketch && (
              <div className="lib-sketch-meta">
                <label htmlFor="sk-name">Name</label>
                <input id="sk-name" value={sketch.name} onChange={(e) => changeSketch({ ...sketch, name: e.target.value })} />
                <label htmlFor="sk-app">For app</label>
                <select
                  id="sk-app"
                  value={apps.find((app) => app.sketch_id === sketch.id)?.id ?? ''}
                  onChange={(e) =>
                    void saveApps(
                      apps.map((app) =>
                        app.id === e.target.value ? { ...app, sketch_id: sketch.id } : app.sketch_id === sketch.id ? { ...app, sketch_id: null } : app,
                      ),
                    )
                  }
                >
                  <option value="">None</option>
                  {apps.map((app) => (
                    <option key={app.id} value={app.id}>
                      {app.name}
                    </option>
                  ))}
                </select>
                <Protected key={sketch.id} label="Delete sketch" context={<p>{sketch.name}</p>}>
                <button
                  type="button"
                  className="link danger-link"
                  onClick={() => {
                    if(saveTimer.current!==null) window.clearTimeout(saveTimer.current);
                    const rest = sketches.filter((row) => row.id !== sketch.id);
                    setSketches(rest);
                    void store.saveSketches(rest);
                    setSketchId(rest[0]?.id ?? null);
                  }}
                >
                  Delete sketch
                </button></Protected>
              </div>
            )}
          </nav>
          {sketch ? (
            <WorkflowSketch
              sketch={sketch}
              onChange={changeSketch}
              onSend={(row) => onSendSketch(row, apps.find((app) => app.sketch_id === row.id) ?? null)}
            />
          ) : (
            <div className="lib-empty">
              <h1>Workflow builder</h1>
              <p>Sketch what you want when words are hard: drop in steps, link them, and send the drawing to an agent to build from.</p>
              <button type="button" className="primary" onClick={() => addSketch(null)}>
                + New sketch
              </button>
            </div>
          )}
        </div>
      )}
      <p className="cal-message">{message || (tab === 'library' ? desk?'Commands and folders stay on this PC.':'Launch, open, and hand apps to your agents. Kept on this PC until the server has an app list.' : tab === 'workflows' ? 'Workflow definitions are saved on Bob. Review a proposal before starting work.' : 'Sketches are saved on this PC. They are drawings for the agent, not running workflows.')}</p>
    </section>
  );
}

