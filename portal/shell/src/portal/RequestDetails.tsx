import type { SyntheticEvent } from 'react';
import { chatTime } from './local-time';
import { recordText } from './portal-protocol';

type Row = { label: string; text: string; code?: boolean };
type Pair = [old: unknown, now: unknown];

const isRecord = (value: unknown): value is Record<string, unknown> => !!value && typeof value === 'object' && !Array.isArray(value);
const TIME = /^\d{4}-\d\d-\d\dT\d\d:\d\d(:\d\d(\.\d+)?)?(Z|[+-]\d\d:?\d\d)$/;
const DAY = /^\d{4}-\d\d-\d\d$/;

function words(value: unknown): string {
  if (value === null || value === undefined) return 'nothing';
  if (value === '') return 'empty';
  if (typeof value === 'boolean') return value ? 'yes' : 'no';
  if (typeof value === 'string' && (TIME.test(value) || DAY.test(value))) return moment(value);
  return String(value);
}
function moment(value: string): string {
  const day = DAY.test(value), date = new Date(day ? value + 'T12:00:00' : value);
  if (!Number.isFinite(+date)) return value;
  return date.toLocaleDateString(undefined, { weekday: 'long', day: 'numeric', month: 'long', year: 'numeric' }) + (day ? '' : ', ' + chatTime(value, 'auto'));
}

// Bob's own bookkeeping. Folded away only when the value really is a number or a code, because an agent
// chooses some of these values: words are always shown.
const SETTLED = new Set(['schema_version', 'contract_version', 'v', 'revision', 'base_revision', 'expected_revision', 'change_id',
  'thread_id', 'session_id', 'conversation_id', 'request_key', 'about', 'critic_backend']);
function bookkeeping(key: string, value: unknown) {
  if (key === 'about') return true;
  const code = value == null || typeof value === 'number' || typeof value === 'string' && /^(?=.*\d)[0-9a-f-]{16,}$/i.test(value);
  return code && (SETTLED.has(key) || /(^|_)(id|digest|sha256)$/.test(key));
}
const CODE = /(^|_)(command|diff|patch|content|old|new|css|code|script)$/;
const sentence = (text: string) => text.charAt(0).toUpperCase() + text.slice(1);
const spoken = (key: string) => /[ A-Z]/.test(key.charAt(0)) || key.includes(' ') ? key :
  key.replace(/([a-z])([A-Z])/g, '$1 $2').replaceAll('_', ' ').toLowerCase();

/** Every field as a label with its value; a field inside a field carries both names. */
function flat(value: Record<string, unknown>, path: string[], out: { rows: Row[]; left: boolean }) {
  for (const [key, item] of Object.entries(value)) {
    if (bookkeeping(key, item)) { out.left ||= key !== 'about'; continue; }
    const here = key === 'patch' && isRecord(item) ? path : [...path, spoken(key)], label = sentence(here.join(', '));
    if (isRecord(item) && Object.keys(item).length) flat(item, here, out);
    else if (Array.isArray(item) && item.some(row => row && typeof row === 'object')) item.forEach((row, index) => {
      const name = [...here.slice(0, -1), `${here[here.length - 1] ?? 'part'} ${index + 1}`];
      if (isRecord(row)) flat(row, name, out);
      else out.rows.push({ label: sentence(name.join(', ')), text: Array.isArray(row) ? recordText(row) : words(row) });
    });
    else {
      const text = Array.isArray(item) ? item.map(words).join('\n') || 'none' : isRecord(item) ? 'none' : words(item);
      out.left ||= typeof item === 'string' && text !== item && item !== '';
      out.rows.push({ label: label || 'Part', text, code: CODE.test(key) && typeof item === 'string' || undefined });
    }
  }
}

// A server from before 29 December 2026 sends a calendar, task or board change as it is stored: field names with
// [old, new]. A newer one sends labels with words, which need no translation here.
const LABELS: Record<string, string> = { title: 'Title', name: 'Name', start: 'When', due: 'Due', minutes: 'Length', repeat: 'Repeats', every: 'Repeats',
  until: 'Until', remind: 'Reminder', who: 'For', zone: 'Time zone', done: 'Done', before_id: 'Place', place: 'Place', project_id: 'Project', conversation_id: 'Chat',
  kind: 'Type', status: 'Status', summary: 'About', icon: 'Icon', notes: 'Notes', picture: 'Picture',
  'agent.task': 'Task', 'agent.team': 'Team', 'agent.workflow': 'Workflow', 'agent.max_calls': 'Limit' };
const ORDER = Object.keys(LABELS);
const REPEATS: Record<string, string> = { none: 'does not repeat', daily: 'every day', weekdays: 'Monday to Friday', weekly: 'every week', monthly: 'every month' };
const UNITS: Record<string, string> = { daily: 'days', weekly: 'weeks', monthly: 'months' };

function length(minutes: number) {
  const parts = ([[Math.floor(minutes / 1440), 'day', 'days'], [Math.floor(minutes / 60) % 24, 'hour', 'h'], [minutes % 60, 'minute', 'min']] as const).filter(part => part[0]);
  return parts.length === 1 ? `${parts[0][0]} ${parts[0][1]}${parts[0][0] === 1 ? '' : 's'}` : parts.map(([n, one, short]) => `${n} ${n === 1 && one === 'day' ? one : short}`).join(' ');
}
function changed(key: string, value: unknown, side: 0 | 1, changes: Record<string, Pair>): string {
  if (key === 'picture') return value ? 'another picture' : 'no picture';
  if (key === 'who') return value === 'person' ? 'you' : 'an agent';
  if (key === 'before_id') return value ? 'above ' + words(value) : 'at the end';
  if (key === 'remind' && value == null) return 'no reminder';
  if (typeof value === 'number') {
    if (key === 'minutes') return value ? length(value) : 'no set length';
    if (key === 'remind') {
      // On an entry for the whole day it counts from midnight.
      if (value < 0) return chatTime(new Date(2026, 0, 1, 0, -value).toISOString(), 'auto') + ' on the day';
      return value ? length(value) + ' before' : 'at the start';
    }
    if (key === 'agent.max_calls') return `at most ${value} steps`;
    if (key === 'every') return value === 1 ? 'every time' : `every ${value} times`;
  }
  if (key === 'repeat') {
    const every = changes.every?.[side];
    return typeof every === 'number' && every > 1 && UNITS[String(value)] ? `every ${every} ${UNITS[String(value)]}` : REPEATS[String(value)] ?? words(value);
  }
  return value === '' || value == null ? 'nothing' : words(value);
}
function stored(value: Record<string, unknown>): Row[] | null {
  const changes = value.changes;
  if (typeof value.kind !== 'string' || !isRecord(changes) || !Object.values(changes).every(pair => Array.isArray(pair) && pair.length === 2)) return null;
  const pairs = changes as Record<string, Pair>;
  const rows: Row[] = typeof value.summary === 'string' ? [{ label: 'What', text: value.summary }] : [];
  const place = (key: string) => ORDER.includes(key) ? ORDER.indexOf(key) : ORDER.length;
  for (const key of Object.keys(pairs).sort((a, b) => place(a) - place(b))) {
    if (key === 'every' && pairs.repeat) continue;
    const [old, now] = pairs[key];
    const text = changed(key, now, 1, pairs), was = changed(key, old, 0, pairs);
    rows.push({ label: LABELS[key] ?? sentence(spoken(key)), text: value.action === 'create' || was === text ? text : `${text} (was ${was})` });
  }
  if (typeof value.note === 'string' && value.note) rows.push({ label: 'Why', text: value.note });
  if (isRecord(value.author) && typeof value.author.name === 'string') rows.push({ label: 'Asked by', text: value.author.name });
  return rows;
}

/** What a request says, field by field. `left`: the stored record has more than these rows show. */
export function requestRows(value: unknown): { rows: Row[]; left: boolean } {
  const out = { rows: [] as Row[], left: false };
  if (Array.isArray(value)) flat({ part: value }, [], out);
  else if (isRecord(value)) {
    const change = stored(value);
    if (change) return { rows: change, left: true };
    flat(value, [], out);
  }
  return out;
}

/** What was opened near the edge of a card that scrolls would otherwise stay out of sight. */
export function showOpened(event: SyntheticEvent<HTMLDetailsElement>) {
  const opened = event.currentTarget;
  if (opened.open && event.target === opened) opened.scrollIntoView?.({ block: 'nearest' });
}

/** The whole request as a list a person can read. The stored record is one more click away, if it has more. */
export function RequestDetails({ value }: { value: unknown }) {
  if (value == null) return null;
  if (typeof value !== 'object') return <pre>{String(value)}</pre>;
  const { rows, left } = requestRows(value);
  return <div className="request-details">
    {rows.length ? <dl>{rows.map(({ label, text, code }, index) => <div key={index}><dt>{label}</dt><dd>{code ? <pre>{text}</pre> : text}</dd></div>)}</dl>
      : <p>There is nothing more to show.</p>}
    {left && <details><summary>The stored record</summary><pre>{recordText(value)}</pre></details>}
  </div>;
}
