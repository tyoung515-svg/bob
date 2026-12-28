import { useEffect, useMemo, useState } from 'react';
import { messageMetadata } from './transcript-copies';
import type { Message } from './portal-protocol';

function record(value: unknown): Record<string, unknown> {
  return value && typeof value === 'object' && !Array.isArray(value) ? value as Record<string, unknown> : {};
}

function text(value: unknown): string {
  return typeof value === 'string' ? value.trim() : '';
}

export function localWakeTime(value: unknown): string {
  const time = new Date(text(value));
  return Number.isFinite(time.getTime()) ? time.toLocaleString(undefined, { dateStyle: 'medium', timeStyle: 'short' }) : '';
}

export function isWakeNote(row: Message) {
  return row.role === 'system' && messageMetadata(row).kind === 'wake_note';
}

function noteEvents(content: string) {
  try {
    const note = record(JSON.parse(content));
    return Array.isArray(note.events) ? note.events.map(record) : [note];
  } catch {
    return [];
  }
}

export function messagePreview(value: string | null | undefined) {
  const preview = value?.trim();
  if (preview?.includes('```bob-builder-approval')) return preview.split('```bob-builder-approval')[0].trim() || 'Builder request';
  // The gateway can list a saved wake note while its reply is still in flight.
  return preview && !/^\{\s*"events"\s*:\s*\[/.test(preview) ? preview : '';
}

type WakeReason = { line: string; fields: [string, string][] };

export function wakeReasons(messages: Message[]) {
  const reasons = new Map<string, WakeReason>();
  const notes = new Map<unknown, Message>();
  let previous: Message | undefined;
  for (const row of messages) {
    const metadata = messageMetadata(row);
    if (isWakeNote(row) && metadata.request_id) notes.set(metadata.request_id, row);
    if (row.role === 'assistant' && metadata.turn_origin === 'wake') {
      const reference = record(Array.isArray(metadata.wake_references) ? metadata.wake_references[0] : undefined);
      const refs = record(reference.refs);
      const kind = text(reference.kind);
      const sourceId = text(reference.source_id);
      const adjacent = previous && isWakeNote(previous) &&
        (!metadata.request_id || !messageMetadata(previous).request_id) ? previous : undefined;
      const note = notes.get(metadata.request_id) ?? adjacent;
      const events = note ? noteEvents(note.content) : [];
      const event = events.find(candidate => {
        const source = record(candidate.source);
        return sourceId && (source.id === sourceId || candidate.source_id === sourceId ||
          !!reference.event_id && candidate.event_id === reference.event_id);
      }) ?? (events.length === 1 ? events[0] : {});
      const source = record(event.source);
      const eventRefs = record(event.refs);
      const summary = record(event.summary);
      const noteText = text(event.agent_note) || text(event.note);
      const runName = text(event.run_name) || text(event.run_title) || text(source.name) ||
        text(summary.run_name) || text(eventRefs.run_name) || text(refs.run_name);
      const planned = localWakeTime(event.scheduled_at ?? refs.scheduled_at);
      const observed = localWakeTime(event.observed_at ?? refs.observed_at);
      const late = event.late === true || refs.late === true;
      let line = 'Bob came back by itself';
      if (kind === 'timer') {
        line = 'Bob came back on a timer';
        if (noteText) line += ` · “${noteText}”`;
        if (late) line += planned ? ` · late (planned for ${planned})` : ' · late';
      } else if (kind === 'workflow') {
        line = 'Bob came back because the run changed';
        if (runName) line += ` · ${runName}`;
      }
      const fields: [string, string][] = [
        ['Kind', kind || text(event.kind) || 'Unknown'],
        ['Source', sourceId || text(source.id) || text(event.source_id)],
        ['Run', runName],
        ['Planned', planned],
        ['Observed', observed],
        ['Late', late ? 'Yes' : ''],
      ];
      reasons.set(row.id, { line, fields: fields.filter(([, value]) => value) });
    }
    previous = row;
  }
  return reasons;
}

export function WakeReplyReason({ reason, pro }: { reason: WakeReason; pro: boolean }) {
  return <div className="wake-reason subtle">
    <span>{reason.line}</span>
    {pro && <details><summary>Details</summary><table><tbody>
      {reason.fields.map(([field, value]) => <tr key={field}><th scope="row">{field}</th><td>{value}</td></tr>)}
    </tbody></table></details>}
  </div>;
}

// Keep the server's fractional seconds when comparing watermarks.
export function conversationTime(value?: string) {
  if (!value) return 0;
  const time = Date.parse(value);
  const fraction = value.match(/\.(\d{3})(\d+)/)?.[2];
  return Number.isFinite(time) ? time + (fraction ? Number(`0.${fraction}`) : 0) : 0;
}

export function useSeenConversations(scope: string | null) {
  const [, changed] = useState(0);
  const key = scope ? 'bob:conversation-seen:v1:' + scope : null;
  const seen = useMemo(() => {
    if (!key) return null;
    try {
      const stored = JSON.parse(localStorage.getItem(key) ?? 'null');
      if (Number.isFinite(stored?.installedAt) && stored?.opened && typeof stored.opened === 'object') {
        return { installedAt: stored.installedAt as number, opened: new Map<string, number>(
          Object.entries(stored.opened).filter((entry): entry is [string, number] => Number.isFinite(entry[1])),
        ) };
      }
    } catch { /* Storage may be unavailable. */ }
    return { installedAt: Date.now(), opened: new Map<string, number>() };
  }, [key]);
  useEffect(() => {
    // Persist the initial watermark even when no session has been opened yet.
    if (seen && key) {
      try { localStorage.setItem(key, JSON.stringify({ ...seen, opened: Object.fromEntries(seen.opened) })); }
      catch { /* Window state still works. */ }
    }
  }, [key, seen]);

  return {
    unread: (id: string, time?: string) => !!seen && conversationTime(time) > (seen.opened.get(id) ?? seen.installedAt),
    mark(id: string, time?: string) {
      const version = conversationTime(time);
      if (!seen || !key || version <= (seen.opened.get(id) ?? 0)) return;
      seen.opened.set(id, version);
      try { localStorage.setItem(key, JSON.stringify({ ...seen, opened: Object.fromEntries(seen.opened) })); }
      catch { /* Window state still works. */ }
      changed(n => n + 1);
    },
  };
}
