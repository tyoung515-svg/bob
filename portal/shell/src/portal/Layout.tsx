import { useEffect, useState, type ReactNode } from 'react';
import type { Panel, View } from './desktop-props';
import type { PanelCollapse } from './panel-collapse';
import { useDesktop, type PanelName } from './look/desktop';
import { useLook } from './look/store';

const PAGE = 360;
const widthKey = (owner:string) => 'bob:page-width:'+owner;
/** Beside a page the chat keeps a width of its own and the page gets the rest. */
export function usePageRoom() {
  const {look,owner,width} = useLook();
  const {available,size} = useDesktop();
  const base = look.wide.window.chat;
  const [drawn,draw] = useState<{owner:string;base:number;px:number}>();
  let mine = drawn?.owner === owner ? drawn : undefined;
  if (!mine) try { mine = JSON.parse(localStorage.getItem(widthKey(owner)) ?? 'null') ?? undefined; } catch { /* Optional storage */ }
  const fit = (px:number) => Math.round(Math.max(PAGE,Math.min(900,available-PAGE,px)));
  const chat = fit(mine?.base === base && Number.isFinite(mine.px) ? mine.px : base);
  return {chat, covers:width < 900, keepsList:available-size('list')-chat >= 800, resize(px:number) {
    const next = {owner,base,px:fit(px)};
    draw(next);
    try { localStorage.setItem(widthKey(owner),JSON.stringify(next)); } catch { /* Keep in memory */ }
  }};
}
function PageEdge({room}: {room:ReturnType<typeof usePageRoom>}) {
  const {look,zoom} = useLook();
  const right = look.wide.window.side === 'right';
  return <div className={'resize-edge edge-'+(right?'left':'right')} data-page="" style={{gridArea:'main'}} title="Resize the chat beside the page"
    onPointerDown={event => {
      const edge = event.currentTarget, x = event.clientX, start = room.chat;
      edge.setPointerCapture(event.pointerId);
      edge.onpointermove = e => room.resize(start+(right?1:-1)*(e.clientX-x)/zoom);
      edge.onlostpointercapture = () => { edge.onpointermove = null; };
    }} />;
}

const panelLabels = {list:'Agent list',inspector:'Activity',sideChat:'Side chat'};
function Edge({id,area,other=0}: {id:PanelName; area:string;other?:number}) {
  const {look,zoom} = useLook();
  const {resize,size,available} = useDesktop();
  const side = look.wide[id].side;
  return <div className={'resize-edge edge-'+side} style={{gridArea:area}} title={'Resize '+panelLabels[id]}
    onPointerDown={event => {
      const edge = event.currentTarget;
      edge.setPointerCapture(event.pointerId);
      const x = event.clientX, start = size(id);
      edge.onpointermove = e => resize(id,Math.min(Math.floor(available-640-other),start+(side==='left'?1:-1)*(e.clientX-x)/zoom));
      edge.onlostpointercapture = () => { edge.onpointermove = null; };
    }} />;
}

export function Layout({ view, panel, collapsed, children, reveal, activityState, page = false }: {
  view: View; panel: Panel; collapsed: PanelCollapse; children: ReactNode; reveal: number; activityState:string;
  /** A website or page is shown: beside the chat, over it in a small window, or over the Library. */
  page?: boolean;
}) {
  const {look,owner,width,overlay} = useLook();
  const {available,size} = useDesktop();
  const {list,inspector,sideChat} = look.wide;
  const room = usePageRoom();
  const beside = page && view === 'chat' && !room.covers;
  const split = ['tasks','projects','memory','library','workspace'].includes(view);
  const mode = view === 'chat' ? [
    'panels-resizable', collapsed.left && 'left-collapsed', collapsed.right && !panel && 'right-collapsed',
  ] : view === 'workspace' ? ['mode-workspace'] : split ? ['mode-split','mode-' + view] : ['mode-full'];
  const auto = width >= 1280 && available-size('sideChat') >= 640;
  const cramped = available-size('sideChat') < 640;
  // Where the chat covers the page, opening it is for that page only.
  const key = JSON.stringify([owner,sideChat.open,auto,cramped && view]);
  const [override,toggle] = useState<{key:string;open:boolean}>();
  useEffect(() => {
    if (!reveal) return;
    toggle({key,open:true});
    const timer = window.setTimeout(() => document.getElementById('composer')?.focus(),50);
    return () => window.clearTimeout(timer);
  }, [reveal]);
  const open = !!panel || (override?.key === key ? override.open : sideChat.open === 'auto' ? auto : sideChat.open === 'open');
  const strip=activityState==='working'?'Chat · working':activityState==='needs_you'?'Chat · needs you':'Chat';
  const columns = [{area:'main',track:'minmax(0,1fr)'}];
  function place(area:string,side:string,px:number) {
    const column = {area,track:px+'px'};
    if (side === 'left') columns.unshift(column);
    else columns.push(column);
  }
  const listDrawer = overlay || available-size('list') < 640 || beside && !room.keepsList;
  const activity = !panel && !collapsed.right && !beside;
  const inspectorWidth = activity ? Math.min(size('inspector'),Math.floor(available*.42)) : size('inspector');
  const inspectorDrawer = beside || !activity && (overlay || available-inspectorWidth -
    (listDrawer || collapsed.left ? 0 : size('list')) < 640);
  const hideList = activity && available-inspectorWidth-size('list')<480;
  if (beside) {
    columns[0].track = room.chat+'px';
    const column = {area:'window',track:'minmax(0,1fr)'};
    if (look.wide.window.side === 'left') columns.unshift(column);
    else columns.push(column);
  }
  if (view === 'chat') {
    place('list',list.side,collapsed.left || listDrawer || hideList ? 0 : size('list'));
    place('inspector',inspector.side,(collapsed.right && !panel) || inspectorDrawer ? 0 : inspectorWidth);
  }
  const drawer = open && cramped;
  if (split) place('side',sideChat.side,drawer ? 0 : open ? size('sideChat') : 34);
  const style = {
    gridTemplateAreas:'"'+columns.map(c=>c.area).join(' ')+'"',
    gridTemplateColumns:columns.map(c=>c.track).join(' '),
    '--list-width':size('list')+'px','--inspector-width':size('inspector')+'px','--side-width':size('sideChat')+'px',
  };
  return <div style={style} data-list={list.side} data-inspector={inspector.side} data-side={sideChat.side}
    className={['portal-body', ...mode, hideList && 'hide-list', activity && 'dock-activity', panel && 'with-panel', listDrawer && 'float-list', inspectorDrawer && 'float-inspector', split && (drawer ? 'side-overlay' : !open && 'side-closed'), page && (beside ? 'page-beside' : 'page-over')].filter(Boolean).join(' ')}>
    {children}
    {beside && <PageEdge room={room} />}
    {view==='chat' && !listDrawer && !hideList && !collapsed.left && <Edge area="list" id="list" other={!inspectorDrawer && (!collapsed.right || panel)?size("inspector"):0} />}
    {view==='chat' && !inspectorDrawer && (!collapsed.right || panel) && <Edge area="inspector" id="inspector" other={!listDrawer && !collapsed.left?size("list"):0} />}
    {split && open && !drawer && <Edge area="side" id="sideChat" />}
    {split && !panel && <button type="button" className="side-toggle" title={open?'Close side chat':'Open side chat'}
      aria-label={open?'Close side chat':'Open side chat'+strip.slice(4)} aria-expanded={open}
      onClick={()=>toggle({key,open:!open})}>{open?'×':strip}</button>}
  </div>;
}
