import { entries, Navigation } from './look/entries';
import { useContext, useState } from 'react';
import { catalog, tabs, word as label } from './look/resolve';
import { offers } from './look/apply';
import { LookIcon as RailIcon } from './look/LookIcon';
import { looks, useLook } from './look/store';
import type { RailProps, View } from './desktop-props';


export function Rail({
  hello, look, view, setView, setWorkspaceOpened, setPanel, needsCount, openNeedsCard, wedged, link,
  repair, status, collapsed, togglePanel
}: RailProps) {
  function go(next: View) {
    setView(next);
    setPanel(null);
  }
  const {mine,narrowTabs,patch,safe} = useLook();
  const title = (id:string) => label(safe ? {} : patch,narrowTabs ? 'narrow' : 'wide','tab.'+id,looks.device);
  const moreLabel = title('more');
  const [expanded,expand] = useState(false);
  const custom=entries(look);
  const visit=useContext(Navigation);
  const navigate: Record<string,()=>void> = {
    home:()=>go('home'), running:()=>go('running'),
    agents:() => setView('chat'),
    workspace:() => { setWorkspaceOpened(true); setView('workspace'); },
    needs:() => openNeedsCard(),
    tasks:() => go('tasks'), projects:() => go('projects'), memory:() => go('memory'),
    library:() => go('library'), local:() => go('local'), settings:() => go('settings'),
  };
  const places = catalog.tabs.filter(t => Object.prototype.hasOwnProperty.call(navigate,t.id)).map(t =>
    ({...t,icon:narrowTabs && t.narrow_icon || t.icon,open:navigate[t.id]}));
  const resolved = tabs(look,mine,narrowTabs ? 'narrow' : 'wide',offers);
  // Narrow desktop windows also need access to the wide-only destinations.
  const more = [...resolved.more, ...places.filter(t => !t.scope.includes('narrow') && narrowTabs).map(t => t.id)]
    .filter(id => custom.has(id) || places.some(t => t.id === id));
  for (const id of custom.keys()) if (!resolved.bar.includes(id) && !more.includes(id)) more.push(id);
  const waiting = more.includes('needs') ? needsCount : 0;
  function tab(id:string) {
    const extra=custom.get(id);
    const place = extra ? {icon:extra.icon,open:()=>visit(id)} : places.find(t => t.id === id);
    if (!place) return null;
    const {icon,open} = place;
    const word = extra?.name ?? title(id);
    const active = view === (id === 'agents' ? 'chat' : id);
    const needs = id === 'needs';
    const count = needs ? needsCount : 0;
    return <button key={id} data-look="tab" data-id={id} type="button" title={count ? word+' · '+count+' waiting' : word} onClick={() => { expand(false); open(); }}
      role={needs ? undefined : 'tab'} aria-selected={needs ? undefined : active}
      aria-pressed={needs ? active : undefined} aria-current={needs && active ? 'page' : undefined}
      aria-label={needs ? word + (count ? ', ' + count + ' waiting' : '') : undefined}
      >
      <RailIcon name={icon} /><span>{word}</span>
      {!!count && <b className="rail-badge" data-count={count} aria-hidden="true" />}
    </button>;
  }
  return (
    <nav data-look="rail" data-id="main" aria-label="Bob areas" className="portal-rail">
      <div className="rail-brand" title={hello ? `identity ${hello.identity.sub} · gateway ${hello.identity.gateway}` : undefined}>
        {look.mascot && <svg className="bob-mascot" viewBox="0 0 32 26" aria-hidden="true">
          <path d="M16 2v5M4 13H1v6h3m24 0h3v-6h-3" stroke="currentColor" strokeWidth="2"/>
          <rect x="4" y="6" width="24" height="18" rx="7" fill="currentColor"/>
          <path d="M12 13v4m8-4v4" stroke="var(--panel)" strokeWidth="3" strokeLinecap="round"/>
        </svg>}Bob
      </div>
      <div role="tablist" aria-label="Bob surfaces" className="rail-group">
        {resolved.bar.map(tab)}
        {!!more.length && <button type="button" title={moreLabel} aria-expanded={expanded}
          aria-label={waiting ? moreLabel+', '+waiting+' waiting in '+title('needs') : moreLabel} onClick={()=>expand(!expanded)}>
          <RailIcon name="more" /><span>{moreLabel}</span>
          {!!waiting && <b className="rail-badge" data-count={waiting} aria-hidden="true" />}
        </button>}
        {expanded && more.map(tab)}
      </div>
      <div className="rail-group rail-foot">
        <button hidden={!wedged && link === 'dead'} className={`rail-link ${wedged ? 'stuck' : link}`} title={wedged ? repair.status?.observation.observed : status}
          onClick={() => { setView('chat'); setPanel(null); if (collapsed.right) togglePanel('right'); setTimeout(() => document.getElementById('repair-card')?.focus(), 0); }}>
          {wedged ? 'stuck' : link === 'ready' ? 'online' : link === 'dead' ? 'offline' : '…'}
        </button>
      </div>
    </nav>
  );
}
