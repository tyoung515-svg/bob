import type { ReactNode } from 'react';
import { chatTime } from './local-time';
import { useLook } from './look/store';

export type PageItem = { title:string; note?:string; at?:number; state?:string; open?:(from:HTMLButtonElement)=>void };

export function PageRow({item, disabled, children}: {item:PageItem; disabled?:boolean; children?:ReactNode}) {
  const {look} = useLook();
  const date = Number.isFinite(item.at) ? new Date(item.at!).toISOString() : '';
  return <button type="button" className="page-row" disabled={disabled || !item.open}
    title={[item.title,item.note].filter(Boolean).join(' · ')} onClick={event=>item.open?.(event.currentTarget)}>
    {children}
    <span className="row-copy">
      <span>{item.title}</span>
      {item.note && <small>{item.note}</small>}
    </span>
    {item.state ? <small>{item.state}</small> : date && <time dateTime={date}>{chatTime(date,look.thread.clock,true)}</time>}
  </button>;
}
