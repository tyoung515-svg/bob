import { useEffect, useRef, useState, type ReactNode } from 'react';
import { createPortal } from 'react-dom';
import { useLook } from './look/store';
import { chatTime } from './local-time';
import { PageRow } from './PageRow';
import { ApprovalCard } from './ApprovalCard';
import { RequestDetails } from './RequestDetails';
import type { Decision, OpenDecision } from './work-protocol';
import type { WorkDesk } from './work-desk';

export function QuestionCard({id, heading, text, choices, answer, choose, disabled, children}: {
  id?:string; heading?:string; text?:string; choices:string[]; answer?:string | null;
  choose?:(text:string)=>void; disabled?:boolean; children?:ReactNode;
}) {
  return <section id={id} tabIndex={-1} className="ask-card" aria-live="polite">
    {heading && <h2>{heading}</h2>}
    {text && <p>{text}</p>}
    <div className="quick-replies">
      {choices.map(choice => choose ?
        <button key={choice} type="button" className="quick-reply" disabled={disabled} onClick={() => choose(choice)}>{choice}</button> :
        <span key={choice} className="quick-reply">{answer === choice ? <strong>✓ {choice}</strong> : choice}</span>)}
    </div>
    {children}
  </section>;
}

function verdict(d: Decision) {
  return d.decision === 'approved' ? 'Approved' : d.decision === 'denied' ? 'Denied' :
    d.answer ? 'Answered “'+d.answer+'”' : 'Answered';
}

type OpenChat = (id:string, message?:string | null) => void;
function DecisionView({desk, row, back, openChat}: {
  desk:WorkDesk; row:Decision; back:()=>void; openChat:OpenChat;
}) {
  const {look} = useLook();
  const headline = useRef<HTMLHeadingElement>(null);
  const [item, setItem] = useState<OpenDecision>();
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    headline.current?.focus();
    const escape = (e:KeyboardEvent) => {
      if (e.key === 'Escape' && !e.defaultPrevented && !document.querySelector('dialog[open]')) back();
    };
    window.addEventListener('keydown',escape);
    return () => window.removeEventListener('keydown',escape);
  },[]);
  useEffect(() => {
    let current = true;
    void desk.client.decidedOpen({id:row.kind+':'+row.id}).then(page => {
      if (!current) return;
      const detail = 'items' in page && page.items.find(d => d.id === row.id && d.kind === row.kind);
      if (detail) setItem(detail);
      else setFailed(true);
    }, () => { if (current) setFailed(true); });
    return () => { current = false; };
  }, [desk.client, row.id, row.kind]);
  const date = item && new Date(item.at);
  const day = date?.toDateString() === new Date(desk.now).toDateString() ? 'Today' :
    date?.toLocaleDateString(undefined,{month:'short',day:'numeric',year:'numeric'});
  const detail = item?.data.details ?? item?.data.diff;
  const chat = (item ?? row).conversation_id;
  return <section className="opened-decision" aria-label="Decision">
    <div>
    <header className="look-row">
      <h1 ref={headline} tabIndex={-1}>{row.title}</h1>
      <button type="button" onClick={back}>Back</button>
    </header>
    {failed ? <p role="alert">This decision could not be opened.</p> : !item ?
      <p role="status">Opening decision…</p> :
      <>
        {item.kind === 'question' ?
          <QuestionCard heading="Choices" text={item.data.summary !== row.title ? item.data.summary : undefined}
            choices={item.data.choices ?? []} answer={item.answer} /> :
          <ApprovalCard about={item.about} raw={detail}>
            {item.title!==row.title && <h2>{item.title}</h2>}
            <RequestDetails value={detail} />
          </ApprovalCard>}
        <p><strong>{verdict(item)}</strong> · <time dateTime={item.at}>{day}, {chatTime(item.at,look.thread.clock)}</time></p>
        {item.result && <p>{item.result}</p>}
      </>}
    {chat && <button type="button" disabled={!desk.online || (!item && !failed)}
      onClick={() => { back(); openChat(chat,item?.message_id); }}>Open chat</button>}
  </div></section>;
}

export function DecidedToday({desk, openChat}: {desk:WorkDesk; openChat:OpenChat}) {
  const [selected, select] = useState<{row:Decision; host:Element; from:HTMLElement}>();
  function back() {
    select(undefined);
    requestAnimationFrame(()=>selected?.from.focus());
  }
  const rows = desk.store.snapshot.decisions.filter(d => new Date(d.at).toDateString() === new Date(desk.now).toDateString());
  const offered = desk.has('decided.open');
  return <section className="decided-today">
    <details>
      <summary>Decided today · {rows.length}</summary>
      {rows.map(row => {
        const open = !desk.online ? undefined : offered ? (from:HTMLButtonElement) => {
          const host = from.closest('.portal-body');
          if (host) select({row,host,from});
        } : row.conversation_id ? () => openChat(row.conversation_id!) : undefined;
        return <PageRow key={row.kind+':'+row.id} item={{title:row.title,at:Date.parse(row.at),
          note:[verdict(row),row.chat_title].filter(Boolean).join(' · '),open}}/>;
      })}
    </details>
    {selected && createPortal(<DecisionView desk={desk} row={selected.row} back={back} openChat={openChat}/>,selected.host)}
  </section>;
}
