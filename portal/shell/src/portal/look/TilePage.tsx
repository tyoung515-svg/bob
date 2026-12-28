import { useContext, useEffect, useRef, useState } from 'react';
import { PageRow, type PageItem } from '../PageRow';
import { Avatar } from '../AgentList';
import type { AgentThread } from '../agents';
import { occurrencesOn, ymd, type CalendarStore } from '../calendar';
import { catalog, equal, recommended, object, word, type Patch } from './resolve';
import { entries, line, madeBy, Navigation, tiles, tileTarget } from './entries';
import { joinEntries, looks, useLook } from './store';
import { LookIcon } from './LookIcon';

type Row = PageItem & { agent?: AgentThread };
type Contents = { needs: Row[]; running: Row[]; threads: Row[]; agents: Row[]; tasks?: Row[] };
const sizes = catalog.tile_sizes;
const names = { s: 'Small', m: 'Medium', l: 'Large', wide: 'Full width' };
const kinds = new Map(Object.entries(catalog.tiles));
const icons: Record<string, string> = {
  threads: 'chat',
  tasks: 'calendar',
  note: 'book',
  list: 'check',
  usage: 'board',
  action: 'bolt',
};
function sizeOf(tile: Patch): keyof typeof names {
  const size = line(tile.size, kinds.get(tile.kind)?.size);
  return Object.hasOwnProperty.call(names, size) ? (size as keyof typeof names) : 'm';
}

// Keep the input mounted across saves, and flush before a shortcut or reload.
function TileField({value, save, multiline, placeholder}: {
  value:string; save:(text:string)=>void; multiline?:boolean; placeholder?:string;
}) {
  const [draft,type] = useState<string>();
  const timer = useRef<number>();
  const flush = useRef(()=>{});
  flush.current = () => {
    window.clearTimeout(timer.current);
    if (draft !== undefined && draft !== value) save(draft);
    type(undefined);
  };
  useEffect(() => {
    const finish = () => { flush.current(); looks.checkpoint(); };
    window.addEventListener('pagehide',finish,true);
    return () => {
      window.clearTimeout(timer.current);
      window.removeEventListener('pagehide',finish,true);
    };
  },[]);
  const props = {
    value:draft ?? value, placeholder,
    onChange:(e:React.ChangeEvent<HTMLInputElement|HTMLTextAreaElement>)=>{
      type(e.target.value);
      window.clearTimeout(timer.current);
      timer.current = window.setTimeout(()=>flush.current(),700);
    },
    onBlur:()=>flush.current(),
  };
  return multiline ? <textarea {...props}/> : <input {...props}/>;
}

export function TilePage({
  id,
  rows,
  calendar,
  faces,
  offline,
  unchecked,
}: {
  id: string;
  rows: Contents;
  calendar: CalendarStore;
  faces: { id: string; name: string }[];
  offline: boolean;
  unchecked: string;
}) {
  const { look, patch, narrow, narrowTabs, safe, online, future, message } = useLook();
  const go = useContext(Navigation);
  const custom = entries(look);
  const home = id === 'home',
    running = id === 'running';
  const page = home ? look.home : custom.get(id)?.item;
  const list = page ? tiles(page) : [];
  const label = (key: string) => word(safe ? {} : patch, narrowTabs ? 'narrow' : 'wide', key, looks.device);
  const title = home
    ? label('home.greeting') || label('tab.home')
    : running
      ? label('tab.running')
      : custom.get(id)?.name;
  const [editing, edit] = useState(!!page && !home && !list.length && !future && !safe);
  const [past, remember] = useState<{before:Patch[]; after:Patch[]; implicit:boolean}[]>([]);
  const [selected, select] = useState('');
  const [adding, add] = useState('note');
  const [expanded, expand] = useState<Patch>();
  const [local, assign] = useState<Row[]>([]);
  const drag = useRef<number>();
  const grid = useRef<HTMLDivElement>(null);
  const detail = useRef<HTMLDialogElement>(null);
  const needsLocal = rows.tasks === undefined && list.some((t) => t.kind === 'tasks' && t.hidden !== true);
  useEffect(() => {
    if (!needsLocal) return;
    let alive = true;
    void calendar
      .load()
      .then((items) => {
        if (alive) assign(occurrencesOn(items, ymd(new Date())).map(({entry,date}) => ({
          title:entry.title, note:entry.notes, at:entry.start ? Date.parse(date+'T'+entry.start) : NaN,
          state:entry.runs?.some(run=>run.date===date)?'Done':undefined,
        })));
      })
      .catch(() => {});
    return () => {
      alive = false;
    };
  }, [needsLocal, calendar]);
  useEffect(() => {
    if (expanded) detail.current?.showModal();
  }, [expanded]);
  const columns = sizes.columns[narrow ? 'narrow' : narrowTabs ? 'mid' : 'wide'];
  const device = patch.devices?.[looks.device]?.look;
  const defaults = device?.home ? patch.home?.tiles ?? recommended.home.tiles : recommended.home.tiles;
  function save(next: Patch[] | null, back=false) {
    const path = home ? 'home' : 'pages';
    const change = home
      ? { home: { tiles: next } }
      : { pages: (look.pages as Patch[]).map((p) => (p === page ? { ...p, tiles: next ?? [] } : p)) };
    const implicit = home && !(device?.home ?? patch.home)?.tiles;
    remember(back ? past.slice(0,-1) : [...past,{before:list,after:next ?? defaults,implicit}]);
    void looks.change(
      device?.[path] !== undefined ? { devices: { [looks.device]: { look: change } } } : change,
      'Changed tiles',
    );
  }
  function undo() {
    const {before,after,implicit} = past[past.length-1];
    const previous = joinEntries(after,before,list);
    save(implicit && equal(previous,defaults) ? null : previous,true);
  }
  function move(index: number, to: number) {
    if (!list[index] || to === index || to < 0 || to >= list.length) return;
    const copy = [...list];
    const [tile] = copy.splice(index, 1);
    copy.splice(to, 0, tile);
    select(tile.id);
    save(copy);
    requestAnimationFrame(() => grid.current?.querySelectorAll<HTMLButtonElement>('.tile-move')[to]?.focus());
  }
  const current = list.find((t) => t.id === selected);
  function update(change: Patch) {
    if (current) save(list.map((t) => (t === current ? { ...t, ...change } : t)));
  }
  const now = Date.now();
  const rank = (r:Row) => r.state==='Done' ? 3 : !Number.isFinite(r.at) ? 1 : r.at! < now ? 2 : 0;
  const today = [...(rows.tasks ?? local)].sort((a,b)=>rank(a)-rank(b) || (a.at||0)-(b.at||0))
    .map(row=>({...row,open:()=>go('tasks'),state:row.state || (!Number.isFinite(row.at)?'All day':undefined)}));
  const standard = home && !editing && equal(list,recommended.home.tiles);
  const quiet = standard && !unchecked && !today.length && !rows.running.length && !rows.needs.length;
  const welcome = quiet && !rows.threads.length && !!rows.agents.length;
  const display = welcome ? [...list].sort((a,b)=>Number(b.kind==='agents')-Number(a.kind==='agents')) : list;
  const visible = (tile:Patch) => editing || (tile.hidden!==true &&
    (tile.kind!=='action' || tile.options?.action==='' || custom.has(tileTarget(tile))));
  function contents(tile: Patch) {
    const kind = line(tile.kind);
    const known = kinds.get(kind);
    const target = kind === 'action' && tile.options?.action!=='' ? custom.get(tileTarget(tile)) : undefined;
    const title = line(tile.title, target?.name || known?.word || '');
    const icon = target?.icon || line(icons[kind]) || catalog.tabs.find((t) => t.id === kind)?.icon || 'book';
    const options = object(tile.options) ? tile.options : {};
    const data = kind==='tasks' ? today :
      ['needs','running','agents','threads'].includes(kind) ? rows[kind as Exclude<keyof Contents,'tasks'>] : [];
    const empty = !unchecked && !quiet && !data.length &&
      (kind==='agents' || kind==='needs' || kind==='running') ? label(kind+'.empty') : '';
    const text =
      kind === 'note'
        ? line(options.text, 'Add a note in Edit.')
        : kind === 'list'
          ? (Array.isArray(options.items)
              ? options.items
                  .filter((v: unknown) => line(v))
                  .map((v: string) => '• ' + v)
                  .join('\n')
              : '') || 'Add list items in Edit.'
          : kind === 'usage'
            ? unchecked && !rows.threads.length ? '' : rows.threads.length + (rows.threads.length === 1 ? ' chat' : ' chats')
            : kind === 'action'
                ? target && tile.title
                  ? target.name
                  : target
                    ? ''
                    : 'Choose a button in Edit.'
                : '';
    function open() {
      if (target) go(target.id);
      else if (['note', 'list'].includes(kind)) expand(tile);
      else if (kind === 'threads' || kind === 'usage') go('agents');
      else if (['agents','needs','running','tasks'].includes(kind)) go(kind);
    }
    const count = kind === 'needs' || kind === 'running' ? data.length : 0;
    return { title, icon, open, known, data, empty, text, count };
  }
  const heading = (
    <header className="look-row">
      <h1>{title}</h1>
      {!running && !safe && !future && (
        <div className="page-tools">
          {editing && home && <button onClick={() => save(null)}>Back to recommended</button>}
          {!!past.length && <button onClick={undo}>Undo</button>}
          <button
            className={editing ? 'primary' : ''}
            onClick={() => {
              if (!editing) select(list[0]?.id ?? '');
              edit(!editing);
            }}
          >
            {editing ? 'Done' : 'Edit'}
          </button>
        </div>
      )}
    </header>
  );
  if (running)
    return (
      <section className="tile-page">
        {heading}
        <div className="running-list">
          {unchecked && <p role="status">{unchecked}</p>}
          {!unchecked && !rows.running.length && <p>{label('running.empty')}</p>}
          {rows.running.map((item,i)=><PageRow key={i} item={item}/>)}
        </div>
      </section>
    );
  if (!page) return null;
  const options = object(current?.options) ? current.options : {};
  const text =
    current?.kind === 'list'
      ? Array.isArray(options.items)
        ? options.items.filter((i: unknown) => typeof i === 'string').join('\n')
        : ''
      : line(options.text);
  return (
    <section className="tile-page" data-look="page" data-id={id}>
      {heading}
      {madeBy(page, faces)}
      {unchecked && display.some(t=>visible(t) && ['needs','running','agents','threads','usage'].includes(t.kind)) &&
        <p className="home-status" role="status">{unchecked}</p>}
      {quiet && <p className="home-status">{welcome ? 'Choose an agent to start a chat.' :
        rows.threads.length ? 'You’re caught up. Pick up a recent chat.' : label('agents.empty')}</p>}
      {message && <p role="alert">{message}</p>}
      {editing && (
        <div className="set-card tile-editor">
          <div className="page-tools">
            <label>
              Tile type{' '}
              <select value={adding} onChange={(e) => add(e.target.value)}>
                {Array.from(kinds).map(([key, value]) => (
                  <option key={key} value={key}>
                    {value.word}
                  </option>
                ))}
              </select>
            </label>
            <button
              onClick={() => {
                const tile = { id: crypto.randomUUID(), kind: adding, size: kinds.get(adding)!.size, ...(adding==='action'?{options:{action:''}}:{}) };
                select(tile.id);
                save([...list, tile]);
              }}
            >
              Add tile
            </button>
            <small>
              {offline || !online ? 'Changes are saved on this device. ' : ''}Drag a tile, or choose it and press Move earlier or Move later.
            </small>
          </div>
          {current && (
            <div className="look-grid" key={current.id}>
              <label>
                Tile title
                <TileField value={line(current.title)} placeholder={contents(current).title} save={title=>update({title})}/>
              </label>
              <label>
                Size
                <select value={sizeOf(current)} onChange={(e) => update({ size: e.target.value })}>
                  {Object.entries(names).map(([id, name]) => (
                    <option key={id} value={id}>
                      {name}
                    </option>
                  ))}
                </select>
              </label>
              {['list', 'note'].includes(current.kind) && (
                <label>
                  {current.kind === 'note' ? 'Note' : 'List items, one per line'}
                  <TileField multiline value={text} save={value=>update({
                    options:{...options,...(current.kind==='note'?{text:value}:{items:value.split('\n')})},
                  })}/>
                </label>
              )}
              {current.kind === 'action' && (
                <label>
                  Button or page
                  <select
                    value={options.action===''?'':tileTarget(current)}
                    onChange={(e) =>
                      update({ options: { ...options, action: e.target.value.replace(/^action:/, '') } })
                    }
                  >
                    <option value="">{custom.size?'Choose a button or page':'No buttons yet'}</option>
                    {Array.from(custom.values()).map((e) => (
                      <option key={e.id} value={e.id}>
                        {e.name}
                      </option>
                    ))}
                  </select>
                  {!custom.size && <small>Make a button in Settings under Appearance, Pages and buttons.</small>}
                </label>
              )}
              <button disabled={current===list[0]} onClick={()=>move(list.indexOf(current),list.indexOf(current)-1)}>Move earlier</button>
              <button disabled={current===list[list.length-1]} onClick={()=>move(list.indexOf(current),list.indexOf(current)+1)}>Move later</button>
              <button onClick={() => save(list.filter((t) => t !== current))}>Remove tile</button>
            </div>
          )}
        </div>
      )}
      <div className="tile-grid" ref={grid} style={{ gridTemplateColumns: 'repeat(' + columns + ', minmax(0,1fr))' }}>
        {display.map((tile, index) => {
          const { title, open, icon, known, text, data, empty, count } = contents(tile);
          if (!visible(tile)) return null;
          const compact = standard && !data.length && (quiet || (unchecked && tile.size==='wide'));
          const size = sizeOf(tile);
          const [width, height] = sizes[size];
          const limit = size === 's' ? 1 : size === 'm' ? 2 : size === 'wide' ? 9 : tile.kind==='tasks' ? 5 : 3;
          return (
            <article
              key={tile.id}
              data-look="tile"
              data-id={tile.id}
              data-size={size}
              className={
                'look-tile' +
                (compact ? ' compact' : '') +
                (editing && current === tile ? ' chosen' : '') +
                (count && tile.kind === 'needs' ? ' waiting' : '')
              }
              style={{
                gridColumn: 'span ' + (width === 'full' ? columns : Math.min(+width, columns)),
                gridRow: 'span ' + (compact ? 1 : height),
              }}
              draggable={editing}
              onDragStart={(e) => {
                drag.current = index;
                e.dataTransfer.setData('text/plain', String(index));
              }}
              onDragEnd={() => {
                drag.current = undefined;
              }}
              onDragOver={(e) => {
                if (editing) e.preventDefault();
              }}
              onDrop={(e) => {
                e.preventDefault();
                if (editing && drag.current !== undefined) move(drag.current, index);
              }}
            >
              {editing && (
                <div className="page-tools">
                  <button
                    className="tile-move"
                    aria-label={'Move ' + title}
                    onClick={() => select(tile.id)}
                    onKeyDown={(e) => {
                      if (!e.key.startsWith('Arrow')) return;
                      e.preventDefault();
                      move(index, index + (['ArrowLeft', 'ArrowUp'].includes(e.key) ? -1 : 1));
                    }}
                  >
                    ↕
                  </button>
                  <label className="look-check">
                    <input
                      type="checkbox"
                      checked={tile.hidden !== true}
                      aria-label={'Show ' + title}
                      onChange={() => save(list.map((t) => (t === tile ? { ...t, hidden: t.hidden !== true } : t)))}
                    />
                    Show
                  </label>
                </div>
              )}
              {known || editing ? (
                <button type="button" className="tile-heading" onClick={() => (editing ? select(tile.id) : open())}>
                  <LookIcon name={icon} />
                  <strong>{title || 'Tile'}</strong>
                  {!!count && <b>{count}</b>}
                </button>
              ) : null}
              {!known ? (
                <p>This tile needs a newer app</p>
              ) : (
                <>
                  {text && <p>{text}</p>}
                  {empty && !data.length && <p className="subtle">{empty}</p>}
                  {!!data.length && (
                    <div className={tile.kind === 'agents' ? 'tile-agents' : 'tile-rows'}>
                      {data.slice(0, limit).map((row, i) => (
                        <PageRow key={i} item={row} disabled={editing}>
                          {row.agent && <Avatar agent={row.agent} size={32} status={row.agent.status} />}
                        </PageRow>
                      ))}
                      {data.length>limit && <button className="tile-more" disabled={editing} onClick={open}>{data.length-limit} more</button>}
                    </div>
                  )}
                </>
              )}
              {madeBy(tile, faces)}
            </article>
          );
        })}
      </div>
      {!editing && !list.some(visible) && (
        <p>No tiles yet. Choose Edit to add one.</p>
      )}
      {expanded && (
        <dialog className="command-search" ref={detail} onClose={() => expand(undefined)}>
          <h2>{contents(expanded).title}</h2>
          <p>{contents(expanded).text}</p>
          <button onClick={() => detail.current?.close()}>Close</button>
        </dialog>
      )}
    </section>
  );
}
