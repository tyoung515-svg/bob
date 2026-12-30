import type { CalendarItem, Entry, Task, Today } from './work-protocol';
import { faceLabel } from './workflow-library';

const DAY = 86400000, MINUTE = 60000;
const clocks = new Map<string, Intl.DateTimeFormat>();
// A wall time is represented as a UTC number only while doing civil date
// arithmetic. Never let the operating system's zone choose an occurrence.
function wall(time: number, zone: string) {
  let clock = clocks.get(zone);
  if (!clock) {
    clock = new Intl.DateTimeFormat('en-CA', { timeZone: zone, hourCycle: 'h23', year: 'numeric',
      month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', second: '2-digit' });
    clocks.set(zone, clock);
  }
  const p = Object.fromEntries(clock.formatToParts(time).map(x => [x.type, x.value]));
  return Date.parse(p.year + '-' + p.month + '-' + p.day + 'T' + p.hour + ':' + p.minute + ':' + p.second + 'Z');
}
const civil = (ms: number) => new Date(ms).toISOString().slice(0, 10);
export const dayIn = (time: number, zone: string) => civil(wall(time, zone));
export const plusDays = (date: string, n: number) => civil(Date.parse(date) + n * DAY);
function instant(local: number, zone: string) {
  // Try the earlier offset first. In a fold it gives the first occurrence,
  // in a gap it carries the skipped minutes forward.
  const early = local - (wall(local - DAY, zone) - (local - DAY));
  if (wall(early, zone) === local) return early;
  const late = local - (wall(local + DAY, zone) - (local + DAY));
  return wall(late, zone) === local ? late : early;
}
function iso(ms: number, zone: string) {
  const local = wall(ms, zone);
  const offset = Math.round((local - ms) / MINUTE);
  const pad = (n: number) => String(n).padStart(2, '0');
  return new Date(local).toISOString().slice(0, 19) + (offset < 0 ? '-' : '+') +
    pad(Math.floor(Math.abs(offset) / 60)) + ':' + pad(Math.abs(offset) % 60);
}

type Schedule = Pick<Entry, 'start' | 'zone' | 'minutes' | 'repeat' | 'every' | 'until' | 'remind'>;
export type Occurrence = Pick<CalendarItem, 'start' | 'end' | 'remind_at'> & { date: string };

function repeats(e: Schedule, first: string, day: string) {
  if (day < first || (e.until && day > e.until)) return false;
  if (day === first) return true;
  const days = (Date.parse(day) - Date.parse(first)) / DAY;
  const every = e.every || 1;
  switch (e.repeat) {
    case 'daily': return days % every === 0;
    case 'weekly': return days % (7 * every) === 0;
    case 'weekdays': return ![0, 6].includes(new Date(day).getUTCDay());
    case 'monthly': {
      const month = (d: string) => Number(d.slice(0, 4)) * 12 + Number(d.slice(5, 7));
      return first.slice(8) === day.slice(8) && (month(day) - month(first)) % every === 0;
    }
    default: return false;
  }
}

export function remindAt(start: string, minutes: number | null, zone: string) {
  if (minutes == null) return null;
  const when = Date.parse(start) - minutes * MINUTE;
  return iso(start.length === 10 ? instant(when, zone) : when, zone);
}

// The server supplies occurrences. Rebuild only when projecting a local edit
// or changing the viewer's zone offline. The first timestamp includes its fold.
export function occurrences(e: Schedule, first: string, last: string, zone: string): Occurrence[] {
  const allDay = e.start.length === 10;
  const local = allDay ? Date.parse(e.start) : wall(Date.parse(e.start), e.zone);
  const origin = civil(local), clock = local - Date.parse(origin);
  const lo = instant(Date.parse(first), zone), hi = instant(Date.parse(last) + DAY, zone);
  const out: Occurrence[] = [];
  const until = allDay ? last : plusDays(last, 2);
  for (let date = allDay ? first : plusDays(first, -2 - Math.floor(e.minutes / 1440));
       date <= until; date = plusDays(date, 1)) {
    if (!repeats(e, origin, date)) continue;
    if (allDay) {
      out.push({ date, start: date, end: null, remind_at: remindAt(date, e.remind, zone) });
    } else {
      const a = date === origin ? Date.parse(e.start) : instant(Date.parse(date) + clock, e.zone);
      const b = a + e.minutes * MINUTE;
      if (a < hi && (b > lo || a >= lo)) {
        const start = iso(a, zone);
        out.push({ date, start, end: iso(b, zone), remind_at: remindAt(start, e.remind, zone) });
      }
    }
  }
  return out;
}

export function entryState(i: Pick<CalendarItem, 'start' | 'end' | 'run_id' | 'proposal_id' | 'who'>,
                           zone: string, now: number) {
  if (i.run_id) return 'ran';
  if (i.proposal_id) return 'waiting';
  const day = dayIn(now, zone);
  const come = i.end ? Date.parse(i.start) <= now : i.start <= day;
  const over = i.end ? Date.parse(i.end) <= now : i.start < day;
  if (i.who === 'person' || !come) return over ? 'past' : 'planned';
  if (!i.end) return over ? 'past' : 'due';
  const start = Date.parse(i.start);
  return dayIn(start, zone) === day || now - start < DAY / 2 ? 'due' : 'past';
}
export function taskState(t: Pick<Task, 'done_at' | 'due'>, zone: string, now: number) {
  if (t.done_at) return 'done';
  if (!t.due) return 'open';
  return (t.due.length === 10 ? t.due < dayIn(now, zone) : Date.parse(t.due) < now) ? 'late' : 'open';
}

export function atMinute(items: CalendarItem[], zone: string, now: number, entries: Record<string, Entry>) {
  return items.map((i): CalendarItem => {
    if (i.kind === 'entry') {
      const entry = entries[i.id];
      const remind_at = entry && i.start.length === 10 ? remindAt(i.start, entry.remind, zone) : i.remind_at;
      return { ...i, state: entryState(i, zone, now), remind_at };
    }
    if (i.kind === 'task' && i.state !== 'done') return { ...i, state: taskState({ done_at: null, due: i.start }, zone, now) };
    return i;
  });
}

export function todayAtMinute(today: Today, zone: string, now: number): Today {
  const items = atMinute(today.items, zone, now, today.entries);
  const map = today.map.map(bar => {
    const item = items.find(i => i.kind === bar.kind && i.id === bar.id &&
      Math.max(Date.parse(i.start), Date.parse(today.from)) === Date.parse(bar.from));
    return item ? { ...bar, state: item.state } : bar;
  });
  return { ...today, items, map };
}

/** The agent behind a line of the calendar, or null for a person or a team. A server from before 29 December 2026 only
 * keeps the name of the agent that added an entry, not which agent it was. */
export function agentOf(item: { id: string; kind: string; face_id: string | null }, entries: Record<string, Entry> | undefined,
  agents: Record<string, { name?: string } | undefined>): string | null {
  const entry = item.kind === 'entry' ? entries?.[item.id] : undefined;
  if (item.face_id || !entry || entry.agent?.team || entry.agent?.workflow || entry.created_by?.kind !== 'agent') return item.face_id;
  const name = entry.created_by.name, id = name.toLowerCase();
  return Object.keys(agents).find(key => agents[key]?.name === name) ?? (faceLabel(id) === name ? id : name || null);
}

// Round-trip the entry's own civil time, including the offset of a saved fold.
export function wallInput(value: string, zone: string) {
  return value.length === 10 ? value : new Date(wall(Date.parse(value), zone)).toISOString().slice(0, 16);
}
export function fromWall(date: string, time: string, zone: string, original?: string | null) {
  if (!time) return date;
  const value = date + 'T' + time;
  if (original && wallInput(original, zone) === value) return original;
  return iso(instant(Date.parse(value + ':00Z'), zone), zone);
}
