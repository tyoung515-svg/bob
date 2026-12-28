import { useEffect, useState } from 'react';
import { object } from './look/resolve';

const buttons = new Map([
  ['model', 'Choose another model'],
  ['settings', 'Check sign-in'],
  ['new_chat', 'Start a new chat'],
  ['retry', 'Try again'],
  ['later', 'Try again'],
  ['continue', 'Continue'],
]);

export function readFailure(value: unknown, created?: string) {
  if (!object(value) || typeof value.text !== 'string' || !value.text.trim()) return;
  const given = Date.parse(value.retry_at);
  const at = Number.isFinite(given) ? given : (Date.parse(created ?? '') || Date.now()) + 60000;
  const action = typeof value.action === 'string' ? value.action : 'none';
  return { action, text: value.text, partial: value.partial === true, at, showTime: Number.isFinite(given) };
}
export type Failure = NonNullable<ReturnType<typeof readFailure>>;

export function ReplyFailure({ failure, run }: { failure: Failure; run: (action: string) => void }) {
  const { action, text, at, showTime } = failure;
  const label = buttons.get(action);
  const [now, tick] = useState(Date.now);
  const wait = action === 'later' && now < at;
  useEffect(() => {
    if (!wait) return;
    const timer = window.setTimeout(() => tick(Date.now()), Math.min(2147483647, Math.max(1, at - Date.now())));
    return () => window.clearTimeout(timer);
  }, [wait, at, now]);
  return (
    <div className="reply-failure">
      <p role="status">{text}</p>
      {(showTime || wait) && (
        <small>Try again at {new Date(at).toLocaleString(undefined, { dateStyle: 'short', timeStyle: 'short' })}</small>
      )}
      {label && (
        <button disabled={wait} onClick={() => run(action)}>
          {label}
        </button>
      )}
    </div>
  );
}
