import { useCallback, useEffect, useMemo, useState } from 'react';
import { localWakeTime } from './conversation-wakes';
import { toPortalError, type ConversationWaking, type WakingTimer } from './portal-protocol';
import type { PortalClient } from './portal-client';

const CHANGED_ELSEWHERE = 'Changed elsewhere.';

export function useConversationWaking(client: PortalClient, id: string | undefined, visit: string, refreshVersion: number) {
  const context = useMemo(() => ({ client, id, revision: 0, writing: false, readPending: false }), [client, id, visit]);
  const [snapshot, setSnapshot] = useState<{ context: typeof context; value: ConversationWaking }>();
  const [feedback, setFeedback] = useState<{ context: typeof context; line: string }>();
  const [busyFor, setBusyFor] = useState<typeof context>();
  const value = snapshot?.context === context ? snapshot.value : undefined;
  const line = feedback?.context === context ? feedback.line : '';
  const busy = busyFor === context;

  const read = useCallback(async () => {
    if (!context.id) return;
    if (context.writing) {
      context.readPending = true;
      return;
    }
    const revision = ++context.revision;
    try {
      const value = await context.client.conversationWaking(context.id);
      if (revision === context.revision) setSnapshot({ context, value });
    } catch {
      // A previous successful read remains visible during a temporary fault.
    }
  }, [context]);

  useEffect(() => {
    if (!id) return;
    const focus = () => { void read(); };
    window.addEventListener('focus', focus);
    return () => {
      context.revision++;
      window.removeEventListener('focus', focus);
    };
  }, [context, id, read]);
  useEffect(() => { void read(); }, [read, refreshVersion]);

  async function change(next: ConversationWaking['waking'], timerId?: string) {
    if (!id || !value || context.writing) return;
    context.writing = true;
    const revision = ++context.revision;
    setBusyFor(context);
    setFeedback({ context, line: '' });
    let refresh = !!timerId;
    try {
      if (timerId) await client.cancelConversationTimer(id, timerId);
      else {
        const updated = await client.updateConversationWaking(id, next, value.revision);
        if (revision === context.revision) setSnapshot({ context, value: updated });
      }
    } catch (error) {
      if (revision !== context.revision) return;
      const failure = toPortalError(error);
      const conflict = failure.code === 'gateway_http_409' || failure.code === 'waking_changed';
      setFeedback({ context, line: conflict ? CHANGED_ELSEWHERE : 'The timer change could not be confirmed.' });
      refresh = true;
    } finally {
      context.writing = false;
      if (revision === context.revision) {
        if (refresh || context.readPending) await read();
        setBusyFor(prior => prior === context ? undefined : prior);
      }
      context.readPending = false;
    }
  }

  return { value, line, busy, change };
}

function repeatLine(repeat: NonNullable<WakingTimer['repeat']>) {
  const seconds = repeat.every_seconds;
  const interval = seconds % 3600 === 0 ? `${seconds / 3600} hr` :
    seconds % 60 === 0 ? `${seconds / 60} min` : `${seconds} sec`;
  const ends = [
    localWakeTime(repeat.until_at),
    repeat.max_fires ? `${repeat.max_fires} ${repeat.max_fires === 1 ? 'occurrence' : 'occurrences'}` : '',
    repeat.until_run_terminal ? 'the run finishes' : '',
  ].filter(Boolean);
  return `repeats every ${interval}${ends.length ? ' until ' + ends.join(' or ') : ''}`;
}

function offReason({ pause_reason, limits }: ConversationWaking) {
  if (pause_reason === 'manual_stop') return 'Waking was stopped from this app or a phone.';
  if (pause_reason === 'owner_epoch_limit') {
    const limit = limits.autonomous_turns_per_owner_epoch;
    return limit ? `Bob reached the limit of ${limit} wake replies since your last message.` :
      'Bob reached the limit on wake replies since your last message.';
  }
  if (pause_reason === 'hourly_limit') {
    const limit = limits.autonomous_turns_per_hour;
    return limit ? `Bob reached the limit of ${limit} wake replies in one hour.` : 'Bob reached the hourly limit on wake replies.';
  }
  return 'Waking is paused for this conversation.';
}

function dueLine(timer: WakingTimer, now: number) {
  const due = localWakeTime(timer.next_due_at);
  if (!due) return timer.state === 'paused' ? 'Paused' : 'Queued';
  const minutes = (Date.parse(timer.next_due_at!) - now) / 60_000;
  if (timer.state === 'paused') return due + ' · Paused';
  if (minutes > 0 && minutes <= 60) return `${due} (in ${Math.ceil(minutes)} min)`;
  return due;
}

export function WakingTimers({ value, line, busy, change }: ReturnType<typeof useConversationWaking>) {
  const timers = value?.timers.filter(timer => ['scheduled', 'staged', 'pending', 'queued', 'paused'].includes(timer.state)) ?? [];
  const [now, setNow] = useState(Date.now);
  useEffect(() => {
    if (!timers.length) return;
    setNow(Date.now());
    const tick = window.setInterval(() => setNow(Date.now()), 30_000);
    return () => window.clearInterval(tick);
  }, [timers.length]);
  if (!value || value.waking === 'on' && !timers.length) return line ? <p className="subtle" role="status">{line}</p> : null;
  return <section className="waking-timers" aria-label="Timers">
    <h2>Timers</h2>
    {timers.length > 0 && <ul>
      {timers.map(timer => <li key={timer.timer_id}>
        <div>
          <strong>{dueLine(timer, now)}</strong>
          <span>{timer.note}</span>
          {timer.repeat && <small className="subtle">{repeatLine(timer.repeat)}</small>}
        </div>
        <button type="button" aria-label={`Cancel timer: ${timer.note}`} disabled={busy} onClick={() => void change(value.waking, timer.timer_id)}>Cancel</button>
      </li>)}
    </ul>}
    {value.waking === 'off' && <p className="subtle">{offReason(value)}</p>}
    <button type="button" disabled={busy} onClick={() => void change(value.waking === 'on' ? 'off' : 'on')}>
      {value.waking === 'on' ? 'Stop waking' : 'Resume waking'}
    </button>
    {line && <p className="subtle" role="status">{line}</p>}
  </section>;
}
