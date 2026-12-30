import { useEffect, useState } from 'react';
import { object } from './look/resolve';
import { PC_RUNS_ON } from './turn-presentation';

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
  return { action, code: typeof value.code === 'string' ? value.code : '', text: value.text, partial: value.partial === true, at, showTime: Number.isFinite(given) };
}
type Read = NonNullable<ReturnType<typeof readFailure>>;
export type Failure = Omit<Read, 'code'> & Partial<Read>;

export function ReplyFailure({ failure, run, held = false, connected = false }: {
  failure: Failure; run: (action: string) => void; held?: boolean;
  /** A model can answer now, so the same message can go again. */
  connected?: boolean;
}) {
  const { action, code, text, at, showTime } = failure;
  const noModel = code === 'model_not_set_up' && action !== 'none';
  const label = noModel ? undefined : buttons.get(action);
  const [now, tick] = useState(Date.now);
  const wait = action === 'later' && now < at;
  // These send something, and a step of this reply still runs on the PC.
  const hold = held && (noModel ? connected : ['retry', 'later', 'continue'].includes(action));
  useEffect(() => {
    if (!wait) return;
    const timer = window.setTimeout(() => tick(Date.now()), Math.min(2147483647, Math.max(1, at - Date.now())));
    return () => window.clearTimeout(timer);
  }, [wait, at, now]);
  return (
    <div className="reply-failure">
      <p role="status">{text}</p>
      {hold && <small>{PC_RUNS_ON}</small>}
      {(showTime || wait) && (
        <small>Try again at {new Date(at).toLocaleString(undefined, { dateStyle: 'short', timeStyle: 'short' })}</small>
      )}
      {noModel && (
        <div className="row-actions">
          {connected && (
            <button className="primary" disabled={held} onClick={() => run('retry')}>
              Send again
            </button>
          )}
          <button className={connected ? undefined : 'primary'} onClick={() => run('settings')}>
            Connect a model
          </button>
        </div>
      )}
      {label && (
        <button disabled={wait || hold} onClick={() => run(action)}>
          {label}
        </button>
      )}
    </div>
  );
}
