import { createContext, useContext, useEffect, useRef, useState, type ReactNode } from 'react';
import { RequestDetails, showOpened } from './RequestDetails';

export type About = {
  v?: number;
  title: string;
  facts: {label:string; value:string}[];
  risk: string;
  risk_reason: string;
  says?: string;
  raw?: boolean;
};

export function description(value:unknown): About | undefined {
  const data = value as About | undefined;
  if (!data || typeof data.title !== 'string' || !Array.isArray(data.facts) ||
    data.facts.some(row => !row || typeof row.label !== 'string' || typeof row.value !== 'string') ||
    typeof data.risk !== 'string' || typeof data.risk_reason !== 'string') return;
  return data;
}

/** Not known to be risky, only not known. Red words on everyday steps teach people to pass over them. */
export const notJudged = (card:Pick<About,'risk'|'risk_reason'>) => card.risk === 'unknown' || card.risk !== 'low' && /^Bob could not tell what this does\.?$/.test(card.risk_reason);

// Keep actions in their owning surface. A description never authorizes a decision.
export function ApprovalCard({about,raw,children}: {about?:unknown; raw:unknown; children?:ReactNode}) {
  const card = description(about);
  if (!card) return <>{children}</>;
  const shortened = [...card.facts.map(row=>row.value),card.says].some(value=>typeof value==='string' && value.includes('(shortened)'));
  const low = card.risk === 'low', unjudged = notJudged(card);
  return <section className={'approval-about '+(low ? 'low' : unjudged ? 'unjudged' : 'risky')}>
    <h3>{card.title}</h3>
    <dl>{card.facts.map(({label,value},index) => <div key={index}><dt>{label}</dt><dd>{value}</dd></div>)}</dl>
    <p className="approval-risk">{unjudged ? 'Bob cannot judge '+(/command/i.test(card.title) ? 'this command' : 'this step')+'. Read it before you allow it.' :
      <><strong>{low ? 'Low risk' : 'Risky'}</strong> · {card.risk_reason}</>}</p>
    {typeof card.says === 'string' && !!card.says && <blockquote>{card.says}</blockquote>}
    {(shortened || card.raw !== false) && raw != null && <details open={shortened || undefined} onToggle={showOpened}><summary>Show the details</summary>
      <RequestDetails value={raw} />
    </details>}
  </section>;
}

export const CHANGED = 'This request changed. Please look again.';
export const UNCERTAIN = 'We couldn’t confirm your decision. Refresh to check what happened.';

export const Decisions = createContext({
  agentName: (id:string)=>id,
  ask: (_title:string,_id?:string,_body?:string)=>{},
  report: (_text:string,_id?:string,_title?:string,_warning?:boolean)=>{},
});
// When a decided card leaves, the next one takes its place. A second press must not decide that one too.
export const pressGuard = { until: 0 };
const looking = new Set<() => void>();
export function guardPresses() { pressGuard.until = performance.now()+1000; for (const look of looking) look(); }
/** True for that second. The buttons are grey, so nobody presses for nothing. */
export function usePressGuard() {
  const [, look] = useState(0);
  const left = pressGuard.until-performance.now();
  useEffect(() => { const again = () => look(n=>n+1); looking.add(again); return () => { looking.delete(again); }; },[]);
  useEffect(() => { if (left<=0) return; const timer = setTimeout(()=>look(n=>n+1),left); return () => clearTimeout(timer); });
  return left>0;
}
export function DecisionRow({about,title,conversationId,disabled,blocked,decide,ask}: {
  about?:unknown; title:string; conversationId?:string; disabled?:boolean; blocked?:boolean;
  decide:(yes:boolean)=>Promise<void>; ask?:()=>void;
}) {
  const context = useContext(Decisions);
  const lock = useRef(false), wait = usePressGuard();
  const card=description(about);
  async function press(yes:boolean) {
    if(lock.current || disabled || (yes && blocked) || performance.now()<pressGuard.until) return;
    lock.current=true;
    try { await decide(yes); } finally { lock.current=false; guardPresses(); }
  }
  return <div className="decision-row">
    <button type="button" disabled={disabled || wait} onClick={()=>void press(false)}>Deny</button>
    <button type="button" className="link" disabled={disabled} onClick={ask ?? (()=>context.ask(card?.title ?? title,conversationId,card && [...card.facts.map(f=>f.label+': '+f.value),card.risk_reason,card.says].filter(Boolean).join('\n')))}>Ask</button>
    <button type="button" className={card && (card.risk==='low' || notJudged(card))?'primary':'caution'} disabled={disabled || blocked || wait}
      onClick={()=>void press(true)}>Approve</button>
  </div>;
}
