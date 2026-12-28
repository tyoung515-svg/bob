import { useState } from 'react';
import type { NeedItem } from '../NeedsYouPage';
import { Surface, useReviewOpen } from './Protected';

export function WaitingNotice({items,open,show,refresh}:{
  items:NeedItem[]; open:boolean; show:(open:boolean)=>void; refresh:()=>void;
}) {
  const reviewing = useReviewOpen();
  const [dismissed,dismiss] = useState<Set<string>>();
  if (open) return <Surface label="Waiting for you" close={()=>show(false)}>
    <h1 aria-live="polite">{items.length} waiting for you</h1>
    <button type="button" onClick={refresh}>Check again</button>
    {items.map(item=><section className="waiting-item" key={item.id}>
      <h2>{item.ask}</h2>
      <p>{item.standalone ? item.name : item.agent+' · '+item.conversation}</p>
      {item.content}
    </section>)}
  </Surface>;
  if (reviewing || items.every(item=>dismissed?.has(item.id))) return null;
  return <Surface label="Waiting for you" corner>
    <span>{items.length} waiting</span>
    <button type="button" onClick={()=>{show(true); refresh();}}>Review</button>
    <button type="button" aria-label="Close" onClick={()=>dismiss(new Set(items.map(item=>item.id)))}>×</button>
  </Surface>;
}
