import { DateField, TimeField } from './CalendarFields';
import { Protected } from './look/Protected';
import { PageRow } from './PageRow';
import { DecidedToday } from './DecidedToday';
import { useContext, useEffect, useState } from 'react';
import type { Conversation, SavedTeam, Catalog } from './portal-protocol';
import { toPortalError } from './portal-protocol';
import { allTeams, supportsV2 } from './durable-runs';
import { WorkflowContext } from './WorkflowViews';
import { WorkflowRunForm } from './WorkflowLibrary';
import { faceLabel } from './workflow-library';
import type { WorkflowRecord } from './workflow-types';
import { useLook } from './look/store';
import { agentShades, agentColor, type Patch } from './look/resolve';
import { nextHour, parseYmd, REPEAT_LABEL, ymd, type Repeat, type Who } from './calendar';
import { agentOf, fromWall, plusDays, wallInput } from './work-time';
import type { Agent, CalendarItem, Entry, EntryFields, Today, Task, Dots } from './work-protocol';
import { chatTime } from './local-time';
import { TaskList, TaskEditor, CheckTask, Links, dueLabel } from './WorkControls';
import { changed, workError, zoneHere, type WorkDesk } from './work-desk';

type Props = {
  desk: WorkDesk;
  chats: Conversation[];
  catalog: Catalog | null;
  openChat: (id: string, message?: string | null) => void;
  showRuns: () => void;
  teamSetup: () => void;
  needs: () => void;
  manual: (entry: Entry, date: string) => void;
};
type Draft = { who: Who; entry?: Entry; task?: Task; time?: string };
const weekdays = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun'];
function EntryEditor({ desk, chats, catalog, edit, close }: { edit: Draft; close: () => void } & Props) {
  const { entry, who } = edit;
  const [id] = useState(() => crypto.randomUUID());
  const [zone, setZone] = useState(entry?.zone ?? zoneHere());
  const next = nextHour(desk.date);
  const initial = entry ? wallInput(entry.start, entry.zone)
    : edit.time ? desk.date + 'T' + edit.time : next.date + 'T' + next.start;
  const [date, setDate] = useState(initial.slice(0, 10)),
    [time, setTime] = useState(initial.slice(11));
  const [fields, set] = useState({
    title: entry?.title ?? '',
    notes: entry?.notes ?? '',
    minutes: entry?.minutes ?? 30,
    repeat: entry?.repeat ?? 'none',
    every: entry?.every ?? 1,
    until: entry?.until ?? null,
    remind: entry?.remind ?? null,
    project_id: entry?.project_id ?? null,
    conversation_id: entry?.conversation_id ?? null,
  });
  const [agent, setAgent] = useState<Agent>(entry?.agent ?? { team: null, workflow: null, task: '', max_calls: 50 });
  const [teams, setTeams] = useState<SavedTeam[]>([]),
    [flows, setFlows] = useState<WorkflowRecord[]>([]);
  const workflow = useContext(WorkflowContext);
  const [busy, setBusy] = useState(false);
  useEffect(() => {
    if (who !== 'agent' || !desk.online) return;
    let alive = true;
    if (supportsV2(catalog))
      void allTeams(desk.client).then(
        (rows) => {
          if (alive) setTeams(rows);
        },
        () => desk.warn('Could not load teams.'),
      );
    if (workflow)
      void (async () => {
        const records = new Map((await workflow.store.loadCatalog()).templates.map((r) => [r.id, r]));
        let cursor: string | undefined;
        const seen = new Set<string>();
        do {
          const page = await desk.client.workflowList(cursor);
          for (const r of page.items) records.set(r.id, r);
          cursor = page.next_cursor ?? undefined;
          if (cursor && seen.has(cursor)) throw Error();
          if (cursor) seen.add(cursor);
        } while (cursor && alive);
        if (alive) setFlows([...records.values()].filter((r) => !r.deleted));
      })().catch(() => {
        if (alive) desk.warn('Could not load saved workflows.');
      });
    return () => {
      alive = false;
    };
  }, [catalog, desk, who, workflow?.store]);
  const update = (patch: Partial<typeof fields>) => set({ ...fields, ...patch });
  async function save(remove = false) {
    if (busy) return;
    setBusy(true);
    try {
      if (remove && entry) {
        if (await desk.apply(entry.title + ' removed.', () => desk.store.remove('calendar', entry.id))) close();
        return;
      }
      const start = fromWall(date, time, zone, entry?.zone === zone ? entry.start : null);
      if (time && wallInput(start, zone) !== date + 'T' + time) {
        desk.warn('That time does not exist on this day in this time zone. Choose another time.');
        return;
      }
      const values: EntryFields = { ...fields, who, start, zone, agent: who === 'agent' ? agent : null };
      const patch: Partial<EntryFields> = entry ? changed<EntryFields>(entry, values) : values;
      if (entry?.agent && patch.agent) patch.agent = changed(entry.agent, patch.agent);
      if (
        !Object.keys(patch).length ||
        (await desk.apply(fields.title + (entry ? ' updated.' : ' added.'), () =>
          entry ? desk.store.change('calendar', entry, patch) : desk.store.createEntry({ id, ...values }),
        ))
      )
        close();
    } catch {
      desk.warn('Check the date, time and time zone.');
    } finally {
      setBusy(false);
    }
  }
  const custom = fields.remind != null && ![0, 10, 30, 60, 1440, -540].includes(fields.remind);
  return (
    <form
      className="cal-editor work-form"
      onSubmit={(e) => {
        e.preventDefault();
        if (e.currentTarget.checkValidity()) void save();
      }}
    >
      <h3>
        {entry ? 'Edit' : 'New'} {who === 'agent' ? 'agent task' : 'calendar item'}
      </h3>
      <label>
        Title
        <input required autoFocus value={fields.title} onChange={(e) => update({ title: e.target.value })} />
      </label>
      <div className="cal-row">
        <DateField label="First day" required value={date} onChange={setDate} />
        <label className="check">
          <input type="checkbox" checked={!time} onChange={(e) => setTime(e.target.checked ? '' : next.start)} />
          All day
        </label>
      </div>
      {!!time && (
        <>
          <div className="cal-row">
            <TimeField label="Start time" required value={time} onChange={setTime} />
            <label>
              Minutes
              <input
                type="number"
                required
                min={0}
                max={10080}
                value={fields.minutes}
                onChange={(e) => update({ minutes: Number(e.target.value) })}
              />
            </label>
          </div>
          <label>
            Time zone
            <input required value={zone} onChange={(e) => setZone(e.target.value)} />
          </label>
        </>
      )}
      <label>
        Repeats
        <select
          value={fields.repeat}
          onChange={(e) =>
            update({
              repeat: e.target.value as Repeat,
              ...(e.target.value === 'none' ? { until: null, every: 1 } : {}),
            })
          }
        >
          {Object.entries(REPEAT_LABEL).map(([id, label]) => (
            <option key={id} value={id}>
              {label}
            </option>
          ))}
        </select>
      </label>
      {fields.repeat !== 'none' && (
        <div className="cal-row">
          {fields.repeat !== 'weekdays' && (
            <label>
              Every{' '}
              <input
                type="number"
                min="1"
                max="99"
                required
                value={fields.every}
                onChange={(e) => update({ every: Number(e.target.value) })}
              />
            </label>
          )}
          <DateField label="Until" min={date} value={fields.until ?? ''} onChange={until => update({ until: until || null })} />
        </div>
      )}
      <label>
        Reminder
        <select
          value={custom ? 'custom' : (fields.remind ?? '')}
          onChange={(e) =>
            update({ remind: e.target.value === 'custom' ? 15 : e.target.value ? Number(e.target.value) : null })
          }
        >
          <option value="">Off</option>
          <option value={0}>{time ? 'At the start' : 'At midnight'}</option>
          {(!time || fields.remind === -540) && (
            <option value={-540}>{time ? '9 hours later' : '9 AM that day'}</option>
          )}
          {[10, 30, 60, 1440].map((n) => (
            <option key={n} value={n}>
              {n === 1440 ? '1 day' : n + ' minutes'} before
            </option>
          ))}
          <option value="custom">Other time</option>
        </select>
      </label>
      {custom && fields.remind !== null && (
        <label>
          Minutes before {time ? 'the start' : 'midnight'}
          <input type="number" value={fields.remind} onChange={(e) => update({ remind: Number(e.target.value) })} />
        </label>
      )}
      {who === 'agent' && (
        <>
          {(workflow || agent.workflow) && (
            <label>
              Workflow
              <select
                value={agent.workflow?.id ?? ''}
                onChange={(e) => {
                  const r = flows.find((x) => x.id === e.target.value);
                  setAgent({ ...agent, team: null, workflow: r ? { id: r.id, name: r.definition.name } : null });
                }}
              >
                <option value="">Use a team</option>
                {agent.workflow && !flows.some((r) => r.id === agent.workflow?.id) && (
                  <option value={agent.workflow.id}>{agent.workflow.name}</option>
                )}
                {flows.map((r) => (
                  <option key={r.id} value={r.id}>
                    {r.definition.name}
                  </option>
                ))}
              </select>
            </label>
          )}
          {!agent.workflow && (
            <>
              <label>
                Team
                {supportsV2(catalog) ? (
                  <select
                    required
                    value={agent.team ?? ''}
                    onChange={(e) => setAgent({ ...agent, team: e.target.value })}
                  >
                    <option value="">Choose a team</option>
                    {agent.team && !teams.some((t) => t.id === agent.team) && (
                      <option value={agent.team}>{agent.team}</option>
                    )}
                    {teams.map((t) => (
                      <option key={t.id} value={t.id}>
                        {t.id}
                        {!t.runnable ? ' · Unavailable' : ''}
                      </option>
                    ))}
                  </select>
                ) : (
                  <input
                    required
                    value={agent.team ?? ''}
                    onChange={(e) => setAgent({ ...agent, team: e.target.value })}
                  />
                )}
              </label>
              <label>
                Maximum calls
                <input
                  type="number"
                  required
                  min="1"
                  value={agent.max_calls}
                  onChange={(e) => setAgent({ ...agent, max_calls: Number(e.target.value) })}
                />
              </label>
            </>
          )}
          <label>
            What to do
            <textarea
              required
              rows={3}
              value={agent.task}
              onChange={(e) => setAgent({ ...agent, task: e.target.value })}
            />
          </label>
          <small>Waits for you to choose Run now.</small>
        </>
      )}
      <Links {...{ desk, chats, update }} value={fields} />
      <label>
        Notes
        <textarea rows={2} value={fields.notes} onChange={(e) => update({ notes: e.target.value })} />
      </label>
      <div className="row-actions">
        <button
          className="primary"
          disabled={busy || !fields.title.trim() || !desk.can(entry ? 'calendar.change' : 'calendar.create')}
        >
          Save
        </button>
        <button type="button" onClick={close}>
          Close
        </button>
        {entry && (
          <Protected label="Delete calendar item" when={!desk.has('work.undo')} context={<p>{entry.title}</p>}>
            <button type="button" disabled={busy || !desk.can('calendar.delete')} onClick={() => void save(true)}>
              Delete{entry.repeat !== 'none' ? ' series' : ''}
            </button>
          </Protected>
        )}
      </div>
    </form>
  );
}

function Dots({ day }: { day?: Dots }) {
  return (
    <span className="work-dots">
      {day?.you && <i aria-label="Your events" />}
      {day?.agents && <i className="others" aria-label="Agents and tasks" />}
    </span>
  );
}
type Bar = Today['map'][number];
function DayMap({ day, now, jump, agentName }: { day: Today; now: number; jump: (b: Bar) => void; agentName: (id: string) => string }) {
  const { look, palette } = useLook();
  const lane = (b: Bar) => (b.who === 'person' ? 'You' : (agentOf(b, day.entries, look.agents as Patch) ?? 'Teams'));
  const names = [...new Set(['You', ...day.map.map(lane)])];
  const lo = Date.parse(day.from),
    hi = Date.parse(day.to);
  const pct = (at: number) => Math.max(0, Math.min(100, ((at - lo) * 100) / (hi - lo)));
  return (
    <div className="work-map" data-look="day-map" data-id={day.from}>
      {names.slice(0, 6).map((id) => {
        const name = ['You', 'Teams'].includes(id) ? id : agentName(id);
        return (
          <div key={id}>
            <small title={name}>{look.type.size >= 130 ? name.slice(0, 2).toUpperCase() : name}</small>
            <div
              className="map-track"
              style={{ color: id === 'You' ? palette.own : agentShades(agentColor(look, id), palette).bar }}
            >
              {day.map
                .filter((b) => lane(b) === id)
                .map((b, i) => {
                  const left = pct(Date.parse(b.from)),
                    right = pct(b.to ? Date.parse(b.to) : now);
                  const title = day.items.find((x) => x.id === b.id && x.kind === b.kind)?.title ?? name;
                  return (
                    <button
                      key={i}
                      title={title}
                      aria-label={'Find ' + title}
                      className={b.state === 'planned' ? 'planned' : ''}
                      style={{ left: 'min(' + left + '%, 100% - 7px)', width: Math.max(0, right - left) + '%' }}
                      onClick={() => jump(b)}
                    >
                      {b.state === 'failed' && <span>×</span>}
                    </button>
                  );
                })}
              {now >= lo && now < hi && <i style={{ left: pct(now) + '%' }} />}
            </div>
          </div>
        );
      })}
      {names.length > 6 && <small>+{names.length - 6}</small>}
    </div>
  );
}
const states: Record<CalendarItem['state'], string> = {
  planned: 'Planned',
  past: 'Past',
  due: 'Due',
  waiting: 'Needs you',
  ran: 'Started',
  open: 'Open',
  done: 'Done',
  late: 'Late',
  working: 'Working',
  needs_you: 'Needs you',
  paused: 'Paused',
  finished: 'Finished',
  stopped: 'Stopped',
  failed: 'Failed',
};
const earlier = (i: CalendarItem) => ['past', 'finished', 'stopped', 'failed', 'done'].includes(i.state);
// A scheduled run and its entry describe the same work. Keep the title and
// edit target of the entry, and the live state of the run.
function foldRuns(items: CalendarItem[], desk: WorkDesk) {
  const linked = new Set(items.filter((i) => i.kind === 'entry' && i.run_id).map((i) => i.run_id));
  const runs = new Map(items.filter((i) => i.kind === 'run').map((i) => [i.id, i]));
  return items
    .filter((i) => i.kind !== 'run' || !linked.has(i.id))
    .map((i) => {
      if (i.kind !== 'entry') return i;
      const run = i.run_id && runs.get(i.run_id);
      if (run) return { ...i, state: run.state, text: run.text };
      if (!i.run_id && desk.pending(i.id, i.date)) return { ...i, state: 'waiting' as const };
      return i;
    });
}
export function SharedCalendar(props: Props) {
  const { desk, openChat, showRuns, teamSetup, needs } = props;
  const { look } = useLook(),
    clock = look.thread.clock;
  const [mode, setMode] = useState<'day' | 'month' | 'tasks'>(
    desk.has('today') ? 'day' : desk.has('calendar.list') ? 'month' : 'tasks',
  );
  const [draft, edit] = useState<Draft>();
  const [running, run] = useState('');
  const [flow, review] = useState<{ record: WorkflowRecord; entry: Entry; date: string }>();
  const workflow = useContext(WorkflowContext);
  const data = desk.data,
    day = desk.has('today') ? data.today : undefined,
    grid = desk.grid,
    month = parseYmd(grid[15]);
  const [show, setShow] = useState({ person: true, agent: true });
  const [past, setPast] = useState(false);
  const selected = desk.online ? desk.date : (day?.date ?? desk.date);
  const monthItems = new Map<string, CalendarItem[]>();
  if (data.calendar && (mode === 'month' || !desk.has('today'))) {
    for (const i of foldRuns(data.calendar.items, desk)) {
      if (!show[i.who]) continue;
      const date = wallInput(i.start, data.calendar.zone).slice(0, 10);
      if (!monthItems.has(date)) monthItems.set(date, []);
      monthItems.get(date)!.push(i);
    }
  }
  function choose(date: string) {
    edit(undefined);
    setPast(false);
    setMode('day');
    desk.select(date);
  }
  function shift(by: number) {
    if (mode === 'month') desk.select(selected, ymd(new Date(month.getFullYear(), month.getMonth() + by, 1)));
    else choose(plusDays(selected, by));
  }
  async function start(i: CalendarItem, entry: Entry) {
    if (!i.date || running) return;
    run(i.id);
    desk.clear();
    try {
      const receipt = await desk.store.run(i.id, i.date);
      desk.say(
        receipt.state === 'waiting' ? 'Review the proposal in Needs you.' : 'Started. Follow it in Run history.',
      );
      if (receipt.state === 'waiting') void workflow?.store.discover(true).catch(() => {});
      void desk.refresh();
    } catch (e) {
      if (toPortalError(e).code !== 'needs_pc') desk.warn(workError(e));
      else if (entry.agent?.workflow && workflow) {
        try {
          const { definition } = await desk.client.workflowGet(entry.agent.workflow.id);
          review({ record: definition, entry, date: i.date });
        } catch {
          desk.warn('Choose an available workflow in the calendar item.');
        }
      } else if (entry.agent?.team) props.manual(entry, i.date);
      else desk.warn('Choose a team or workflow first.');
    } finally {
      run('');
    }
  }
  if (flow && workflow)
    return (
      <section className="work-calendar">
        <WorkflowRunForm
          record={flow.record}
          initialInputs={{ task: flow.entry.agent?.task }}
          onClose={() => review(undefined)}
          onProposed={(id) => desk.trackProposal(workflow.store, id, flow.entry.id, flow.date)}
        />
      </section>
    );
  function agentName(id: string) {
    return (look.agents as Patch)[id]?.name || props.catalog?.faces.find((f) => f.id === id)?.name || faceLabel(id);
  }
  function row(i: CalendarItem, index: number) {
    const entry = i.kind === 'entry' ? (day ?? data.calendar)?.entries[i.id] : undefined;
    const task = i.kind === 'task' ? data.tasks.find((t) => t.id === i.id) : undefined;
    const activity = i.activity?.is ?? i.state;
    const agent = i.who === 'agent' ? agentOf(i, (day ?? data.calendar)?.entries, look.agents as Patch) : i.face_id;
    const label =
      i.start.length === 10
        ? 'All day'
        : i.end && wallInput(i.start, zoneHere()).slice(0, 10) < selected
          ? 'until ' + chatTime(i.end, clock)
          : chatTime(i.start, clock);
    const time =
      i.kind === 'task' && wallInput(i.start, zoneHere()).slice(0, 10) !== selected ? dueLabel(i.start, clock) : label;
    const text = [
      entry?.who === 'person' && entry.minutes === 0 && entry.start.length > 10
        ? 'Reminder'
        : entry?.agent?.workflow?.name ||
          entry?.agent?.team ||
          (i.kind === 'task'
            ? 'Task'
            : i.kind === 'timer'
              ? 'Timer'
              : agent
                ? agentName(agent)
                : i.who === 'agent'
                  ? 'Teams'
                  : 'You'),
      i.project_name,
      states[i.state],
      i.activity && activity !== i.state && states[activity],
      i.text || i.activity?.text,
    ]
      .filter(Boolean)
      .join(' · ');
    const target =
      entry || task
        ? () => edit({ entry, task, who: i.who })
        : i.conversation_id
          ? () => openChat(i.conversation_id!)
          : i.kind === 'run'
            ? showRuns
            : null;
    return (
      <article key={index} className={'work-row ' + activity} data-agenda={index} tabIndex={-1}>
        <time>{time}</time>
        {task && <CheckTask task={task} desk={desk} />}
        <PageRow
          disabled={!task && !entry && !desk.online}
          item={{ title: i.title, note: text, open: target ?? undefined }}
        />
        {entry &&
          i.who === 'agent' &&
          !i.run_id &&
          !i.proposal_id &&
          i.state !== 'waiting' &&
          desk.has('calendar.run') && (
            <button
              className={i.state === 'due' ? 'primary' : ''}
              disabled={!desk.online || !!running}
              onClick={() => void start(i, entry)}
            >
              {running === i.id ? 'Starting…' : 'Run now'}
            </button>
          )}
        {(i.state === 'waiting' || activity === 'needs_you') && <button onClick={needs}>Needs you</button>}
        {i.kind === 'timer' && i.conversation_id && desk.can('conversations.waking.timer.cancel') && (
          <button
            onClick={() =>
              void desk.client.cancelConversationTimer(i.conversation_id!, i.id).then(
                () => desk.refresh(),
                (e) => desk.warn(workError(e)),
              )
            }
          >
            Cancel timer
          </button>
        )}
      </article>
    );
  }
  function agenda(day: Today) {
    const folded = foldRuns(day.items, desk);
    const items = folded.map((i, index) => ({ i, index })).filter(({ i }) => show[i.who]);
    const before = items
      .filter(({ i }) => earlier(i))
      .sort((a, b) => Number(b.i.state === 'failed') - Number(a.i.state === 'failed'));
    const after = items.filter(({ i }) => !earlier(i));
    function jump(b: Bar) {
      const index = folded.findIndex(
        (i) =>
          (b.kind === 'run' && i.kind === 'entry' && i.run_id === b.id) ||
          (i.kind === b.kind &&
            i.id === b.id &&
            Math.max(Date.parse(day.from), Date.parse(i.start)) === Date.parse(b.from)),
      );
      if (index < 0) return;
      setPast(true);
      setShow({ ...show, [b.who]: true });
      requestAnimationFrame(() => document.querySelector<HTMLElement>('[data-agenda="' + index + '"]')?.focus());
    }
    const earlierCount = day.earlier;
    const now =
      selected === desk.today ? after.findIndex(({ i }) => i.start.length > 10 && Date.parse(i.start) > desk.now) : -1;
    const line = <div className="now-line">Now · {chatTime(new Date(desk.now).toISOString(), clock)}</div>;
    return (
      <>
        {look.today.week && (
          <div className="work-week">
            <button aria-label="Previous week" disabled={!desk.online} onClick={() => shift(-7)}>
              ‹
            </button>
            {day.week.map((d) => (
              <button
                key={d.date}
                disabled={!desk.online}
                aria-pressed={d.date === selected}
                onClick={() => choose(d.date)}
              >
                {parseYmd(d.date).toLocaleDateString(undefined, { weekday: 'short' })} {Number(d.date.slice(8))}
                <Dots day={d} />
              </button>
            ))}
            <button aria-label="Next week" disabled={!desk.online} onClick={() => shift(7)}>
              ›
            </button>
          </div>
        )}
        {look.today.map && !!day.map.length && <DayMap day={day} now={desk.now} jump={jump} agentName={agentName} />}
        <div className="work-agenda">
          {after.map(({ i, index }, n) => (
            <div key={index}>
              {n === now && line}
              {row(i, index)}
            </div>
          ))}
          {now === -1 && selected === desk.today && line}
          {selected === desk.today && desk.has('decided.list') && <DecidedToday desk={desk} openChat={openChat} />}
          {!after.length && <p className="subtle">Nothing else planned for this day.</p>}
          {(!!before.length || day.total > day.items.length) && (
            <details open={past} onToggle={(e) => setPast(e.currentTarget.open)}>
              <summary>
                Earlier{earlierCount.finished > 0 && ' · ' + earlierCount.finished + ' finished'}
                {earlierCount.failed > 0 && ' · ' + earlierCount.failed + ' failed'}
                {earlierCount.stopped > 0 && ' · ' + earlierCount.stopped + ' stopped'}
              </summary>
              {before.map(({ i, index }) => row(i, index))}
              {day.total > day.items.length && (
                <button disabled={!desk.online} onClick={showRuns}>
                  Run history
                </button>
              )}
            </details>
          )}
        </div>
      </>
    );
  }
  const title =
    mode === 'tasks'
      ? 'Tasks'
      : mode === 'month'
        ? month.toLocaleDateString(undefined, { month: 'long', year: 'numeric' })
        : parseYmd(selected).toLocaleDateString(undefined, { weekday: 'short', day: 'numeric', month: 'short' });
  return (
    <section className="work-calendar" aria-label="Tasks calendar">
      <header className="cal-toolbar">
        {mode !== 'tasks' && (
          <button disabled={!desk.online} aria-label="Previous" onClick={() => shift(-1)}>
            ‹
          </button>
        )}
        <h2 className="cal-title">{title}</h2>
        {mode !== 'tasks' && (
          <button disabled={!desk.online} aria-label="Next" onClick={() => shift(1)}>
            ›
          </button>
        )}
        <div className="seg">
          {(desk.has('today') || desk.has('calendar.list')) && (
            <button aria-pressed={mode === 'day' && selected === desk.today} onClick={() => choose(desk.today)}>
              Today
            </button>
          )}
          {desk.has('calendar.list') && (
            <button
              aria-pressed={mode === 'month'}
              onClick={() => {
                edit(undefined);
                setMode(mode === 'month' ? 'day' : 'month');
              }}
            >
              Month
            </button>
          )}
          {desk.has('tasks.list') && (
            <button
              aria-pressed={mode === 'tasks'}
              onClick={() => {
                edit(undefined);
                setMode('tasks');
              }}
            >
              All tasks
            </button>
          )}
        </div>
        <span className="spacer" />
        {mode === 'day' && (
          <>
            <button disabled={!desk.can('calendar.create')} onClick={() => edit({ who: 'person' })}>
              + For me
            </button>
            <button disabled={!desk.can('calendar.create')} onClick={() => edit({ who: 'agent' })}>
              + Agent task
            </button>
          </>
        )}
      </header>
      <div className={'work-body' + (draft ? ' editing' : '')}>
        <div className="work-scroll">
          {mode === 'tasks' ? (
            <TaskList {...props} />
          ) : mode === 'month' ? (
            <div className="cal-month">
              {weekdays.map((w) => (
                <small className="cal-weekday" key={w}>
                  {w}
                </small>
              ))}
              {grid.map((date) => {
                const page = data.calendar;
                const priority = (i: CalendarItem) => {
                  const entry = i.kind === 'entry' && page?.entries[i.id];
                  return !entry ? 1 : entry.repeat === 'none' ? 0 : 2;
                };
                const items = (monthItems.get(date) ?? []).sort((a, b) => priority(a) - priority(b));
                const name = parseYmd(date).toLocaleDateString(undefined, {
                  weekday: 'long',
                  day: 'numeric',
                  month: 'long',
                });
                return (
                  <button
                    key={date}
                    aria-label={
                      name + (items.length ? ', ' + items.length + (items.length === 1 ? ' item' : ' items') : '')
                    }
                    disabled={!desk.online && day?.date !== date}
                    className={
                      'cal-cell' +
                      (date === desk.today ? ' today' : '') +
                      (date.slice(0, 7) !== grid[15].slice(0, 7) ? ' other' : '')
                    }
                    onClick={() => choose(date)}
                  >
                    <strong>{Number(date.slice(8))}</strong>
                    {items.slice(0, 3).map((i, n) => (
                      <span className={'cal-chip ' + i.who + (n === 2 ? ' roomy' : '')} key={n} title={i.title}>
                        {i.start.length > 10 && <time>{chatTime(i.start, clock)} </time>}
                        {i.title}
                      </span>
                    ))}
                    {items.length > 3 && <small className="cal-more roomy">+{items.length - 3} more</small>}
                    {items.length > 2 && <small className="cal-more compact">+{items.length - 2} more</small>}
                  </button>
                );
              })}
            </div>
          ) : !desk.has('today') && data.calendar ? (
            <div className="work-agenda">
              {monthItems.get(selected)?.map(row) ?? <p>Nothing planned for this day.</p>}
            </div>
          ) : day && day.date === selected ? (
            agenda(day)
          ) : desk.failed ? (
            <p>Could not load this day.</p>
          ) : desk.loading || desk.online ? (
            <progress aria-label="Loading day" />
          ) : (
            <p>No day saved yet.</p>
          )}
        </div>
        {draft && (
          <aside className="cal-side" key={draft.task?.id ?? draft.entry?.id ?? draft.who}>
            {draft.task ? (
              <TaskEditor key={draft.task.id} {...props} task={draft.task} done={() => edit(undefined)} />
            ) : (
              <EntryEditor key={draft.entry?.id ?? draft.who} {...props} edit={draft} close={() => edit(undefined)} />
            )}
          </aside>
        )}
      </div>
      <footer className="cal-toolbar">
        {mode !== 'tasks' &&
          (['person', 'agent'] as const).map((w) => (
            <label className="cal-filter" key={w}>
              <input type="checkbox" checked={show[w]} onChange={() => setShow({ ...show, [w]: !show[w] })} />
              {w === 'person' ? 'Me' : 'Agents'}
            </label>
          ))}
        <span className="spacer" />
        <button className="link" disabled={!desk.online} onClick={showRuns}>
          Run history
        </button>
        <button className="link" disabled={!desk.online} onClick={teamSetup}>
          Set up a team
        </button>
      </footer>
    </section>
  );
}
