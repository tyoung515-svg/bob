import { useSyncExternalStore } from 'react';
import { catalog } from './resolve';
import { useLook } from './store';

export const panels = ['list','inspector','sideChat'] as const;
export type PanelName = typeof panels[number];
type LocalLayout = Partial<Record<PanelName,{base:number; width:number}>> & {labels?:boolean};
const listeners = new Set<() => void>();
const layouts = new Map<string,LocalLayout>();
function subscribe(listener: () => void) {
  listeners.add(listener);
  return () => { listeners.delete(listener); };
}
function local(owner:string) {
  if (!layouts.has(owner)) {
    let item;
    try { item = JSON.parse(localStorage.getItem('bob:layout:'+owner) ?? 'null'); } catch { /* Optional storage */ }
    layouts.set(owner,item ?? {});
  }
  return layouts.get(owner)!;
}

export function useDesktop() {
  const {owner,look,safe,width,scale} = useLook();
  const device = useSyncExternalStore(subscribe, () => local(owner));
  function save(patch:LocalLayout) {
    const value = {...device,...patch};
    layouts.set(owner,value);
    try { localStorage.setItem('bob:layout:'+owner,JSON.stringify(value)); } catch { /* Keep in memory */ }
    listeners.forEach(listener => listener());
  }
  const {wide} = look;
  const labels = safe || device.labels !== false;
  const available = width - (wide.rail === 'top' ? 0 : labels ? 84*Math.max(1,scale) : 56);
  function clamp(id:PanelName, value:number) {
    const [,min,max] = catalog.rules[`wide.${id}.width`];
    return Math.max(+min,Math.min(+max,Math.round(value)));
  }
  function size(id:PanelName) {
    const here = device[id];
    return !safe && here?.base === wide[id].width && Number.isFinite(here.width)
      ? clamp(id,here.width) : wide[id].width;
  }
  function resize(id:PanelName, value?:number) {
    save({[id]:value === undefined ? undefined : {base:wide[id].width,width:clamp(id,value)}});
  }
  return {labels,save,size,resize,available};
}
