import { messageProblem } from './chat-text';
import { UserAnswer } from './turn-presentation';
import { Protected } from './look/Protected';
import { useEffect, useLayoutEffect, useRef, useState, type RefObject } from 'react';
import { noUpdate, type LiveReply } from './live-replies';
import type { PortalClient } from './portal-client';
import type { Message, QueueChange, QueuedMessage, Suggestion } from './portal-protocol';
import { messageMetadata } from './transcript-copies';

function duration(ms: number) {
  return ms < 60000 ? Math.max(0, Math.floor(ms/1000))+' s' : Math.floor(ms/60000)+' min';
}

export function WorkingStrip({reply, waiting, lost, stopping, check, stop, stopPc}: {
  reply: LiveReply | null; waiting: boolean; lost: boolean; stopping: boolean; check: () => void; stop: () => void;
  /** A step runs on this PC. That can be stopped here, also without a connection. */
  stopPc?: () => void;
}) {
  const [now, tick] = useState(Date.now);
  useEffect(() => {
    if (lost || waiting || !reply) return;
    const timer = window.setInterval(() => tick(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, [lost, waiting, !!reply]);
  const since = Date.parse(reply?.started_at ?? '') || reply?.updatedAt || now;
  const stale = waiting || lost || !reply ? null : noUpdate(reply, now);
  return <div className="reply-progress">
    <span>{lost ? 'Connection lost. Reconnecting…'+(stopPc ? ' The step on your PC is still running.' : '') : !reply ? 'Running' : waiting ? 'Bob is waiting for you' : <>Working {duration(now-since)} · {stale ?? 'last update '+duration(now-reply.updatedAt)+' ago'}</>}</span>
    {stale && <button type="button" onClick={check}>Check again</button>}
    <button type="button" className="danger" disabled={lost && !stopPc || stopping} onClick={lost && stopPc ? stopPc : stop}>Stop</button>
  </div>;
}

export function WaitingMessage({item, edit, remove, offline, change, gone}: {
  item: QueuedMessage; edit: boolean; remove: boolean; offline: boolean;
  gone: (text: string) => void;
  change: (patch: QueueChange | null) => Promise<boolean>;
}) {
  const [draft,setDraft] = useState<string | null>(null);
  const [busy,setBusy] = useState(false);
  const card = useRef<HTMLElement>(null);
  const editing = draft !== null;
  const problem = draft && messageProblem(draft,{id:item.conversation_id,request_id:item.request_id},'queue.change');
  const unsaved = useRef(() => {});
  unsaved.current = () => {
    if (draft !== null && draft !== item.content) gone(draft);
  };
  useEffect(() => () => unsaved.current(), []);
  useLayoutEffect(() => {
    if (editing) card.current?.scrollIntoView({block:'nearest'});
  }, [editing]);
  async function update(patch: QueueChange | null) {
    setBusy(true);
    try { if (await change(patch)) setDraft(null); }
    finally { setBusy(false); }
  }
  return <Protected label="Review waiting message"><article ref={card} className="waiting-message" aria-label="Waiting message">
    {draft === null ? <UserAnswer content={item.content}/> :
      <textarea aria-label="Edit waiting message" autoFocus value={draft} onChange={e => setDraft(e.target.value)} />}
    <div>
      {problem && <p role="alert">{problem}</p>}
      <strong>{item.position === 1 ? 'Runs next' : 'Waiting · '+item.position}</strong>
      {draft !== null ? <>
        <button type="button" disabled={offline || busy || !!problem || !draft.trim()} onClick={() => void update({content:draft})}>Save</button>
        <button type="button" disabled={busy} onClick={() => setDraft(null)}>Cancel</button>
      </> : <>
        {edit && <button type="button" disabled={offline || busy} onClick={() => setDraft(item.content)}>Edit</button>}
        {remove && <button type="button" disabled={offline || busy} onClick={() => void update(null)}>Remove</button>}
        {edit && <button type="button" disabled={offline || busy} onClick={() => void update({now:true})}>Stop and send this</button>}
      </>}
    </div>
  </article></Protected>;
}

export type SuggestedReply = Suggestion & {message_id:string};
export function newestSuggestion(messages: Message[], event: SuggestedReply | null): SuggestedReply | null {
  const last = messages[messages.length-1];
  if (last?.role !== 'assistant') return null;
  const saved = messageMetadata(last).suggestion;
  const line = saved && typeof saved === 'object' && 'text' in saved && 'send' in saved ?
    saved : event?.message_id === last.id ? event : null;
  return line && typeof line.text === 'string' && line.text.trim() && typeof line.send === 'boolean'
    ? {text:line.text,send:line.send,message_id:last.id} : null;
}

// A selected chat can be hidden behind another page or scrolled into older
// history. Mark only the newest saved answer when it actually intersects.
export function useVisibleReply(client: PortalClient, transcript: RefObject<HTMLDivElement>,
  chat: string | undefined, message: string | undefined, changed: (id:string, unread:boolean) => void) {
  const latest = useRef(changed);
  latest.current = changed;
  useEffect(() => {
    const root = transcript.current;
    if (!chat || !message || !root) return;
    const article = [...root.querySelectorAll<HTMLElement>('article[data-message-id]')]
      .find(element => element.dataset.messageId === message);
    if (!article) return;
    let sent = false, active = true;
    function check() {
      if (sent || !active || document.hidden || !article || !root || !article.isConnected) return;
      const box = article.getBoundingClientRect(), clip = root.getBoundingClientRect();
      if (!box.width || !box.height || Math.min(clip.bottom, box.bottom, innerHeight) <= Math.max(0,clip.top,box.top) ||
        Math.min(clip.right,box.right,innerWidth) <= Math.max(0,clip.left,box.left)) return;
      sent = true;
      void client.conversationSeen(chat!, message!).then(result => {
        if (active) latest.current(chat!,result.unread);
      }, () => { sent = false; });
    }
    const observer = typeof IntersectionObserver === 'undefined' ? null : new IntersectionObserver(check, {root});
    observer?.observe(article);
    const start = requestAnimationFrame(check);
    document.addEventListener('visibilitychange',check);
    window.addEventListener('focus',check);
    root.addEventListener('scroll',check);
    return () => {
      active = false;
      observer?.disconnect();
      cancelAnimationFrame(start);
      document.removeEventListener('visibilitychange',check);
      window.removeEventListener('focus',check);
      root.removeEventListener('scroll',check);
    };
  }, [client, transcript, chat, message]);
}
