import type { LiveFrame, ReplyIds, ReplyStep } from './portal-protocol';

export type LiveReply = ReplyIds & {
  text: string;
  seq: number;
  ended: boolean;
  queued: number | null; // position while waiting
  steps: readonly ReplyStep[];
  updatedAt: number;
  turn_origin?: string;
  face_id?: string | null;
  started_at?: string;
};

export type LiveReplies = ReadonlyMap<string, LiveReply>;
export const replyKey = ({ conversation_id, request_id }: ReplyIds) => JSON.stringify([conversation_id, request_id]);

/** refresh names chats whose newest saved messages should be read again.
 * The caller owns the clock, requests and subscriptions. */
export function applyLiveFrame(replies: LiveReplies, frame: LiveFrame, now: number):
    { replies: LiveReplies; refresh: string[] } {
  const unchanged = { replies, refresh: [] };
  if (frame.type === 'following') {
    const running = new Set(frame.running.map(replyKey));
    const next = new Map(replies);
    const refresh = new Set<string>();
    for (const [key, reply] of replies) {
      if (!reply.ended && reply.queued === null && !running.has(key)) {
        next.set(key, { ...reply, ended: true });
        refresh.add(reply.conversation_id);
      }
    }
    return { replies: next, refresh: [...refresh] };
  }
  if (!('request_id' in frame)) return unchanged;

  const key = replyKey(frame);
  const prior = replies.get(key);
  const reply: LiveReply = prior ?? {
    conversation_id: frame.conversation_id, request_id: frame.request_id,
    text: '', seq: 0, ended: false, queued: null, steps: [], updatedAt: now,
  };
  function update(patch: Partial<LiveReply>, refresh = !prior) {
    return { replies: new Map(replies).set(key, { ...reply, ...patch }),
      refresh: refresh ? [reply.conversation_id] : [] };
  }

  if (frame.type === 'queued') {
    // The send socket can acknowledge after the listener already saw it start.
    if (reply.seq || reply.ended || reply.queued === frame.position) return unchanged;
    return update({ queued: frame.position });
  }
  if (frame.seq === undefined) {
    // A replay may report removal without a final frame. It withdraws only
    // the waiting message, never a running reply with the same identifiers.
    if (!frame.final && frame.code === 'message_removed' && reply.queued !== null) {
      const next = new Map(replies);
      next.delete(key);
      return { replies: next, refresh: [reply.conversation_id] };
    }
    // Stop acknowledgements and admission notices aren't reply completions.
    return frame.final && !reply.ended ? update({ ended: true, queued: null }, true) : unchanged;
  }
  const { seq, turn_origin } = frame;
  if (seq < reply.seq) return unchanged;
  if (frame.type === 'reply_so_far') {
    // A new subscription can reveal text at the same sequence number.
    const updated = Date.parse(frame.updated_at);
    const updatedAt = seq === reply.seq && prior ? prior.updatedAt :
      Number.isFinite(updated) ? Math.min(updated, now) : now;
    return update({
      seq, turn_origin, updatedAt, face_id: frame.face_id, started_at: frame.started_at,
      text: frame.text ?? reply.text, steps: frame.steps ?? [], queued: null,
      ended: reply.ended && seq === reply.seq,
    }, !prior || reply.queued !== null || (seq > reply.seq && frame.text !== null && reply.text !== frame.text));
  }
  if (seq === reply.seq) return unchanged;

  const patch: Partial<LiveReply> = {
    seq, turn_origin, updatedAt: now, ended: reply.ended || !!frame.final, queued: null,
  };
  if (frame.type === 'chunk') patch.text = reply.text + frame.content;
  if (frame.type === 'tool_activity') {
    const running = frame.phase === 'start';
    const step: ReplyStep = {
      n: frame.n, tool: frame.tool, text: frame.step, ...(typeof frame.warning==='string' ? {warning:frame.warning}:{}), since: frame.since,
      ms: running ? null : frame.elapsed_ms ?? 0, ok: running ? null : !!frame.ok,
    };
    const steps = [...reply.steps];
    const index = steps.findIndex(old => old.n === step.n);
    if (index < 0) steps.push(step);
    else steps[index] = step;
    patch.steps = steps;
  }
  return update(patch, !prior || !!frame.final);
}

export function noUpdate(reply: LiveReply, now: number) {
  return !reply.ended && reply.queued === null && now - reply.updatedAt >= 60_000 ? 'No update for 1 min' : null;
}

export function unread(newestReplyAt: string | null, seenAt: string | null) {
  return !!newestReplyAt && (!seenAt || Date.parse(newestReplyAt) > Date.parse(seenAt));
}

export function seen(old: string | null, next: string) {
  return !old || Date.parse(next) > Date.parse(old) ? next : old;
}
