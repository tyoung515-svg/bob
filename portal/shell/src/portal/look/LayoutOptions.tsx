import { entries } from './entries';
import { offers } from './apply';
import { tabs as resolveTabs, word, catalog, merge, order, recommended, type Patch } from './resolve';
import { looks, useLook } from './store';
import { panels, useDesktop } from './desktop';

const names:Record<string,string> = {
  ...Object.fromEntries(catalog.tabs.map(t=>[t.id,t.word])),
  list:'Agent list', inspector:'Activity panel', sideChat:'Side chat',
  activity:'Activity', timers:'Timers', sessions:'Conversations', pc:'PC access', routing:'Model choices', audit:'Conversation details',
  add:'Include a file in Workspace', model:'Model', asks:'Builder permissions', effort:'Effort',
};
type SetField = (path:string,value:unknown,label:string)=>void;
export function LayoutOptions({set,select}: {set:SetField;select:(path:string,label:string)=>React.ReactNode}) {
  const {look,mine,narrowTabs,patch,safe} = useLook();
  const {labels,save,size,resize} = useDesktop();
  const custom=entries(look);
  function list(path:string,title:string,items:string[],setting:Patch) {
    if (path!=='board.columns') items=[...items,...Array.from(custom.keys()).filter(id=>setting.order?.includes(id))];
    const small=path==='narrow.tabs';
    const smallTabs = resolveTabs(look,mine,'narrow',offers);
    const included = smallTabs.bar.filter(id=>items.includes(id));
    const all = small ? [...included,...smallTabs.more.filter(id=>items.includes(id))] : order(items,{order:setting.order});
    const visible = all.filter(id => items.includes(id) && id!=='board');
    const hidden:string[] = small ? visible.filter(id=>!included.includes(id)) : setting.hidden ?? [];
    const tabName = (id:string) => custom.get(id)?.name ?? (path.endsWith('tabs')
      ? word(safe?{}:patch,small?'narrow':'wide','tab.'+id,looks.device) : path==='board.columns'?word(safe?{}:patch,narrowTabs?'narrow':'wide','board.'+id,looks.device):names[id]);
    function update(id:string,hide:boolean) {
      if (!small) return set(path+'.hidden',hide?[...hidden,id]:hidden.filter(key=>key!==id),title);
      const order = hide ? included.filter(key=>key!==id) : [...included,id];
      set(path,{order,hidden:(setting.hidden ?? []).filter((key:string)=>key!==id)},title);
    }
    function move(id:string,offset:number) {
      const next = [...all], from = next.indexOf(id), to = next.indexOf(visible[visible.indexOf(id)+offset]);
      [next[from],next[to]] = [next[to],next[from]];
      set(path+'.order',small ? next.filter(key=>included.includes(key)) : next,title);
    }
    return <details><summary>{title}</summary>
      {small && <p className="subtle">Choose up to {look.narrow.more.place==='tab'?4:5} tabs. Hide one to make room for another.</p>}
      {visible.map((id,index) => <div className="look-row layout-item" key={id}>
        <span>{tabName(id)}</span>
        <button aria-label={'Move '+tabName(id)+' up'} disabled={!index || (small && hidden.includes(id))} onClick={()=>move(id,-1)}>↑</button>
        <button aria-label={'Move '+tabName(id)+' down'} disabled={index===visible.length-1 || (small && index>=included.length-1)} onClick={()=>move(id,1)}>↓</button>
        {path!=='narrow.more' && <label className="look-check"><input type="checkbox" aria-label={'Hide '+tabName(id)} checked={hidden.includes(id)}
          disabled={small && hidden.includes(id) && included.length>=(look.narrow.more.place==='tab'?4:5)}
          onChange={e=>update(id,e.target.checked)}/>Hide</label>}
      </div>)}
      {['tabs','wide.tabs','composer','wide.inspector','narrow.composer','narrow.tabs'].includes(path) &&
        Array.from(custom.values()).map(({id,name})=><label key={id} className="look-check">
          <input type="checkbox" checked={items.includes(id)} onChange={e=>{
            const next=small?included:all;
            set(path,{order:e.target.checked?[...next,id]:next.filter(v=>v!==id),hidden:hidden.filter(v=>v!==id)},title);
          }}/>Include {name}</label>)}
      {path === 'wide.tabs' && <button onClick={()=>set(path,null,title)}>Use shared tabs</button>}
    </details>;
  }
  const tabs = catalog.tabs.filter(t=>t.scope.includes('wide')).map(t=>t.id);
  return <>
    <div className="look-grid">{select('wide.rail','Navigation position')}
      <label className="look-check"><input type="checkbox" checked={labels} onChange={e=>save({labels:e.target.checked})}/>Show labels on this device</label>
    </div>
    {list('board.columns','Board stages',catalog.board,look.board.columns)}
    {panels.map(id => {
      const path = 'wide.'+id;
      const [,min,max] = catalog.rules[`wide.${id}.width`];
      return <div key={id} className="look-grid">
        {select(path+'.side',names[id]+' side')}{select(path+'.open',names[id]+' when Bob opens')}
        <label>{names[id]} width
          <select value={size(id)<recommended.wide[id].width?'narrow':size(id)>recommended.wide[id].width?'wide':'medium'}
            onChange={e=>{resize(id);set(path+'.width',e.target.value==='narrow'?min:e.target.value==='wide'?max:recommended.wide[id].width,names[id]+' width')}}>
            <option value="narrow">Narrow</option><option value="medium">Medium</option><option value="wide">Wide</option>
          </select>
        </label>
        <details><summary>More</summary><label>{names[id]} width in pixels
          <input type="number" key={size(id)} min={min} max={max} defaultValue={size(id)}
            onKeyDown={e=>{if(e.key==='Enter') e.currentTarget.blur();}}
            onBlur={e=>{
              const input = e.currentTarget;
              if (input.value && input.checkValidity() && input.valueAsNumber !== size(id)) {
                resize(id);
                set(path+'.width',input.valueAsNumber,names[id]+' width');
              } else input.value = String(size(id));
            }}/>
        </label></details>
      </div>;
    })}
    <p className="subtle">Dragging an edge changes only this device. Hidden tabs and message options move to More.</p>
    <button style={{justifySelf:'start',width:'auto'}} onClick={()=>save({list:undefined,inspector:undefined,sideChat:undefined})}>Use saved widths</button>
    {narrowTabs && list('narrow.tabs','Tabs in a small window',catalog.tabs.filter(t=>t.scope.includes('narrow')).map(t=>t.id),look.narrow.tabs)}
    {narrowTabs && select('narrow.more.place','More in small windows')}
    {narrowTabs && list('narrow.more','More menu order',catalog.tabs.filter(t=>t.scope.includes('narrow')).map(t=>t.id),look.narrow.more)}
    {narrowTabs && list('narrow.composer','Small window message options',catalog.composer,look.narrow.composer)}
    {list('tabs','Shared tabs',tabs,look.tabs)}
    {list('wide.tabs','Wide window tabs',tabs,merge(look.tabs,mine.wide?.tabs ?? {}))}
    {list('wide.inspector','Activity panel sections',catalog.inspector,look.wide.inspector)}
    {list('composer','Message options',catalog.composer,look.composer)}
  </>;
}
