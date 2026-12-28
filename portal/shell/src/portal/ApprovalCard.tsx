import { createContext, useContext, useRef, type ReactNode } from 'react';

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

// Keep actions in their owning surface. A description never authorizes a decision.
export function ApprovalCard({about,raw,children}: {about?:unknown; raw:unknown; children?:ReactNode}) {
  const card = description(about);
  if (!card) return <>{children}</>;
  const shortened = [...card.facts.map(row=>row.value),card.says].some(value=>typeof value==='string' && value.includes('(shortened)'));
  const low = card.risk === 'low';
  return <section className={'approval-about '+(low ? 'low' : 'risky')}>
    <h3>{card.title}</h3>
    <dl>{card.facts.map(({label,value},index) => <div key={index}><dt>{label}</dt><dd>{value}</dd></div>)}</dl>
    <p className="approval-risk"><strong>{low ? 'Low risk' : 'Risky'}</strong> · {card.risk_reason}</p>
    {typeof card.says === 'string' && !!card.says && <blockquote>{card.says}</blockquote>}
    {(shortened || card.raw !== false) && raw != null && <details open={shortened || undefined}><summary>Show the details</summary>
      <pre>{plainDetails(raw)}</pre>
    </details>}
  </section>;
}

export const CHANGED = 'This request changed. Please look again.';
export const UNCERTAIN = 'We couldn’t confirm your decision. Refresh to check what happened.';
export function plainDetails(value:unknown):string {
  if (Array.isArray(value)) return value.map(plainDetails).join('\n');
  if (value && typeof value==='object') return Object.entries(value).filter(([key])=>key!=='about').map(([key,item])=>
    key.replaceAll('_',' ')+': '+plainDetails(item)).join('\n');
  // A line break inside a value must not look like the next field.
  return String(value ?? '').replace(/\r\n?|\n/g, '\n    ');
}

export const Decisions = createContext({
  agentName: (id:string)=>id,
  ask: (_title:string,_id?:string,_body?:string)=>{},
  report: (_text:string,_id?:string,_title?:string,_warning?:boolean)=>{},
});
// When a decided card leaves, the next one takes its place. A second press must not decide that one too.
export const pressGuard = { until: 0 };
export function DecisionRow({about,title,conversationId,disabled,blocked,decide,ask}: {
  about?:unknown; title:string; conversationId?:string; disabled?:boolean; blocked?:boolean;
  decide:(yes:boolean)=>Promise<void>; ask?:()=>void;
}) {
  const context = useContext(Decisions);
  const lock = useRef(false);
  const card=description(about);
  async function press(yes:boolean) {
    if(lock.current || disabled || (yes && blocked) || performance.now()<pressGuard.until) return;
    lock.current=true;
    try { await decide(yes); } finally { lock.current=false; pressGuard.until=performance.now()+1000; }
  }
  return <div className="decision-row">
    <button type="button" disabled={disabled} onClick={()=>void press(false)}>Deny</button>
    <button type="button" className="link" disabled={disabled} onClick={ask ?? (()=>context.ask(card?.title ?? title,conversationId,card && [...card.facts.map(f=>f.label+': '+f.value),card.risk_reason,card.says].filter(Boolean).join('\n')))}>Ask</button>
    <button type="button" className={card?.risk==='low'?'primary':'caution'} disabled={disabled || blocked}
      onClick={()=>void press(true)}>Approve</button>
  </div>;
}
