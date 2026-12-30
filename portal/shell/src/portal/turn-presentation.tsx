import { useLayoutEffect, useRef, useState } from 'react';
import type { TerminalNote } from './portal-state';

/** Only explicit completion/history metadata marks a reply unfinished. */
export const PC_RUNS_ON = 'What it started on your PC is still running. You can send your message again when that has ended.';
export function ReplyStatus({ stoppedReason, extensions, disabled, onContinue, onRetry, latest = true, held = false }: {
  stoppedReason?: unknown; extensions?: unknown; disabled: boolean; onContinue: () => void; onRetry?: () => void; latest?: boolean;
  /** A step of this reply still runs on the PC. Sending again now would start it a second time. */
  held?: boolean;
}) {
  const unfinished = stoppedReason === 'tool_round_limit';
  const count = typeof extensions === 'number' && Number.isInteger(extensions) && extensions > 0 ? extensions : 0;
  const stopped = typeof stoppedReason === 'string' && !!stoppedReason && !unfinished;
  if (!stopped && !unfinished && !count) return null;
  const reasons = new Map([
    ['superseded','Stopped because you sent a new message.'],
    ['user','You stopped this.'],
    ['question_unanswered',"Stopped because Bob's question was not answered."],
    ['approval_expired','Stopped because the approval ran out of time.'],
    ['model_usage_limit',"This model's plan limit is used up. Choose another model."],
    ['model_context_limit','This conversation is too long for this model. Start a new session.'],
    ['model_auth_rejected','This model needs you to sign in again.'],
    ['model_content_rules','The model declined this request.'],
    ['model_output_limit','The reply reached its length limit.'],
    ['signed_out','Stopped because you signed out.'],
    ...['time_limit','stream_deadline'].map(code =>
      [code,'Stopped after the time limit.'] as const),
  ]);
  const reason = stopped ? reasons.get(stoppedReason) : undefined;
  return <div className="reply-status">
    {stopped && <><small>{reason ?? 'This reply was cut short.'}</small>
      {latest && !reason && onRetry && <><small>{held ? PC_RUNS_ON : 'Steps Bob already finished may be done again.'}</small><button type="button" disabled={disabled || held} onClick={onRetry}>Send again</button></>}</>}
    {unfinished && <><small>Not finished: it reached the step limit for one reply.</small>{latest && <button type="button" disabled={disabled || held} onClick={onContinue}>Continue</button>}</>}
    {count > 0 && <small>Extended {count} {count === 1 ? 'time' : 'times'}.</small>}
  </div>;
}

/** Presentation only: the stored question/answer and the outbound payload stay intact. */
export function UserAnswer({ content }: { content: string }) {
  const [all, setAll] = useState(false);
  const toggle = useRef<HTMLButtonElement>(null);
  const foldTop = useRef<number | null>(null);
  useLayoutEffect(() => {
    const button = toggle.current;
    const thread = button?.closest('.transcript');
    if (button && thread && foldTop.current !== null) {
      thread.scrollTop += button.getBoundingClientRect().top - foldTop.current;
      foldTop.current = null;
    }
  }, [all]);
  const long = content.length > 3000 && Array.from(content.slice(0,6001)).length > 3000;
  if (long && !all)
    return <><p className="content">{Array.from(content.slice(0,600)).slice(0,300).join('')}…</p>
      <button ref={toggle} className="expand-message" type="button" onClick={()=>setAll(true)}>Show all</button></>;
  const match = /^Operator answer to: ([\s\S]+?)\r?\n([\s\S]*)$/.exec(content);
  return <>{match ? <>
    <div className="answered-question"><small>You answered</small><blockquote>{match[1]}</blockquote></div>
    <p className="content">{match[2]}</p>
  </> : <p className="content">{content}</p>}
    {long && <button type="button" className="expand-message" onClick={event=>{
      foldTop.current = event.currentTarget.getBoundingClientRect().top;
      setAll(false);
    }}>Show less</button>}</>;
}

export function plainTurnEnd(note: TerminalNote): string | null {
  if (note.code === 'approval_expired') return 'The approval request expired before you answered. What Bob wrote is kept above; send a message to carry on.';
  if (note.unanswered_question && note.kind !== 'complete') return 'The turn ended while Bob was waiting for your answer. What it wrote is kept above; send a message to carry on.';
  if (note.code === 'stream_deadline') return 'Bob ran out of time on this turn. What it wrote is kept above; send a message to carry on.';
  return null;
}
