// O1: approvals, questions and PC requests wait live briefly, then park on the
// server until the owner answers (or the auto-deny limit passes). These helpers
// fold the server's parked.list read into the existing Needs-you state; nothing
// here decides anything.
import type { ParkedList } from './portal-protocol';
import type { Question } from './conversation-state';

/** Parked questions grouped by conversation, in the shape the answer UI already uses. */
export function parkedQuestions(list: ParkedList): Map<string, Question[]> {
  const out = new Map<string, Question[]>();
  for (const item of list.items) {
    if (item.kind !== 'question') continue;
    const rows = out.get(item.conversation_id) ?? [];
    rows.push({ question_id: item.id, question: item.question, choices: Array.isArray(item.choices) ? item.choices : [],
      ...(item.origin ? { origin: item.origin } : {}), created_at: item.created_at });
    out.set(item.conversation_id, rows);
  }
  return out;
}

/**
 * Keep every question already shown, add parked ones not yet shown, and drop only
 * questions that came from an earlier parked read and are no longer parked
 * (answered elsewhere, or auto-denied).
 */
export function mergeQuestions(existing: Question[], parked: Question[], previouslyParked: ReadonlySet<string>): Question[] {
  const current = new Set(parked.map(q => q.question_id));
  const kept = existing.filter(q => current.has(q.question_id) || !previouslyParked.has(q.question_id));
  const shown = new Set(kept.map(q => q.question_id));
  return [...kept, ...parked.filter(q => !shown.has(q.question_id))];
}

/** Conversations whose Builder approvals are parked: their approval cards should be read. */
export function parkedApprovalConversations(list: ParkedList): string[] {
  return [...new Set(list.items.filter(item => item.kind === 'approval').map(item => item.conversation_id))];
}

