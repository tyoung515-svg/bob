import { TimedNotice } from './TimedNotice';
import { DateField, TimeField } from './CalendarFields';
import { Protected } from './look/Protected';
import { PageRow } from './PageRow';
import { useState } from 'react';
import type { WorkDesk } from './work-desk';
import { changed, zoneHere } from './work-desk';
import type { Conversation } from './portal-protocol';
import type { Task, TaskFields } from './work-protocol';
import { fromWall, wallInput } from './work-time';
import { parseYmd } from './calendar';
import { chatTime } from './local-time';
import { useLook } from './look/store';

export function WorkNotice({ desk, active, today }: { desk: WorkDesk; active: boolean; today: () => void }) {
  const { look } = useLook();
  const { last, conflict, online } = desk;
  const missed = desk.missed > 0 && (
    <button onClick={today}>
      {desk.missed} {desk.missed === 1 ? 'reminder' : 'reminders'} while Bob was closed
    </button>
  );
  if (!missed && !active && !desk.note && !desk.error && !conflict && !last && !desk.moved) return null;
  const time = desk.store.savedAt && chatTime(new Date(desk.store.savedAt).toISOString(), look.thread.clock);
  if (!online && active)
    return (
      <div className="work-note" role="status">
        {desk.loading ? 'Loading…' : time ? 'Offline, from ' + time : 'Offline. No saved copy yet.'}
        {missed}
      </div>
    );
  if (conflict)
    return (
      <div className="work-note" role="alert">
        This was changed on another device.
        <button disabled={!online} onClick={() => void desk.resolve(false)}>
          Keep the new one
        </button>
        <button disabled={!online} onClick={() => void desk.resolve(true)}>
          Use mine
        </button>
      </div>
    );
  const content = <>
      {missed}
      {active && desk.loading && <progress aria-label="Loading shared work" />}
      {active && desk.failed && (
        <>
          Could not load. <button onClick={() => void desk.refresh()}>Try again</button>
        </>
      )}
      {active && desk.offerMove && (
        <>
          The calendar saved on this PC was already moved to another sign-in or server.
          <button disabled={desk.moving} onClick={() => void desk.moveIn(true)}>
            Move my calendar here
          </button>
        </>
      )}
      {active && desk.moveError && (
        <>
          {desk.moveError}
          <button disabled={desk.moving} onClick={() => void desk.moveIn(false)}>
            Try again
          </button>
        </>
      )}
      {desk.error || desk.note || desk.moved || last?.label}
      {last && desk.has('work.undo') && (
        <button
          disabled={!online || desk.reverting}
          onClick={(event) => {
            if (event.detail < 2) void desk.revert();
          }}
        >
          {desk.error || desk.note || desk.moved || missed || desk.failed || desk.moveError || desk.offerMove
            ? 'Undo: ' + last.label
            : 'Undo'}
        </button>
      )}
      {(last || desk.error || desk.note || desk.moved) && (
        <button
          className="link"
          onClick={() => {
            desk.clear();
            desk.forget();
          }}
        >
          Dismiss
        </button>
      )}
    </>;
  if (last && !desk.error && !desk.reverting && !desk.failed && !desk.moveError && !desk.offerMove)
    return <TimedNotice key={last.label} dismiss={()=>{desk.clear(); desk.forget();}}>{content}</TimedNotice>;
  return <div className="work-note" role="status">{content}</div>;
}

export function Links({
  desk,
  chats,
  value,
  update,
}: {
  desk: WorkDesk;
  chats: Conversation[];
  value: Pick<TaskFields, 'project_id' | 'conversation_id'>;
  update: (fields: Partial<TaskFields>) => void;
}) {
  return (
    <>
      <label>
        Project
        <select value={value.project_id ?? ''} onChange={(e) => update({ project_id: e.target.value || null })}>
          <option value="">None</option>
          {desk.store.snapshot.projects.map((p) => (
            <option key={p.id} value={p.id}>
              {p.name}
            </option>
          ))}
        </select>
      </label>
      <label>
        Chat
        <select
          value={value.conversation_id ?? ''}
          onChange={(e) => update({ conversation_id: e.target.value || null })}
        >
          <option value="">None</option>
          {value.conversation_id && !chats.some((c) => c.id === value.conversation_id) && (
            <option value={value.conversation_id}>Linked chat</option>
          )}
          {chats.map((c) => (
            <option key={c.id} value={c.id}>
              {c.title || 'Untitled chat'}
            </option>
          ))}
        </select>
      </label>
    </>
  );
}
export function dueLabel(value: string | null, clock: string) {
  if (!value) return '';
  const d = value.length === 10 ? parseYmd(value) : new Date(value);
  return (
    d.toLocaleDateString(undefined, { month: 'short', day: 'numeric' }) +
    (value.length > 10 ? ' · ' + chatTime(value, clock) : '')
  );
}
type TasksProps = { desk: WorkDesk; chats: Conversation[]; openChat: (id: string) => void };
export function TaskEditor({
  desk,
  chats,
  openChat,
  task,
  project,
  done,
}: { task?: Task; project?: string; done: () => void } & TasksProps) {
  const [id] = useState(() => crypto.randomUUID());
  const [fields, set] = useState({
    title: task?.title ?? '',
    notes: task?.notes ?? '',
    project_id: task?.project_id ?? project ?? null,
    conversation_id: task?.conversation_id ?? null,
  });
  const zone = zoneHere(),
    due = task?.due ? wallInput(task.due, zone) : '';
  const [date, setDate] = useState(due.slice(0, 10)),
    [time, setTime] = useState(due.slice(11));
  const [busy, setBusy] = useState(false);
  const update = (patch: Partial<typeof fields>) => set({ ...fields, ...patch });
  async function save(remove = false) {
    if (busy) return;
    const values = { ...fields, due: !remove && date ? fromWall(date, time, zone, task?.due) : null };
    if (values.due && time && wallInput(values.due, zone) !== date + 'T' + time) {
      desk.warn('That time does not exist on this day in this time zone. Choose another time.');
      return;
    }
    setBusy(true);
    const patch = task ? changed(task, values) : values;
    const ok =
      (!remove && !Object.keys(patch).length) ||
      (await desk.apply(fields.title + (remove ? ' removed.' : task ? ' updated.' : ' added.'), () =>
        task
          ? remove
            ? desk.store.remove('task', task.id)
            : desk.store.change('task', task, patch)
          : desk.store.createTask({ id, ...values }),
      ));
    setBusy(false);
    if (ok) done();
  }
  return (
    <form
      className="cal-editor work-form"
      onSubmit={(e) => {
        e.preventDefault();
        if (e.currentTarget.checkValidity()) void save();
      }}
    >
      <h3>{task ? 'Edit task' : 'New task'}</h3>
      <label>
        Task title
        <input required autoFocus value={fields.title} onChange={(e) => update({ title: e.target.value })} />
      </label>
      <div className="cal-row">
        <DateField label="Due date" value={date} onChange={d => { setDate(d); if (!d) setTime(''); }} />
        <TimeField key={String(!!date)} label="Due time" disabled={!date} value={time} onChange={setTime} />
      </div>
      <Links {...{ desk, chats, update }} value={fields} />
      {task?.conversation_id && (
        <button type="button" disabled={!desk.online} onClick={() => openChat(task.conversation_id!)}>
          Open chat
        </button>
      )}
      <label>
        Notes
        <textarea rows={3} value={fields.notes} onChange={(e) => update({ notes: e.target.value })} />
      </label>
      <div className="row-actions">
        <button
          className="primary"
          disabled={busy || !fields.title.trim() || !desk.can(task ? 'tasks.change' : 'tasks.create')}
        >
          Save
        </button>
        <button type="button" onClick={done}>
          Close
        </button>
        {task && (
          <Protected label="Delete task" when={!desk.has('work.undo')} context={<p>{task.title}</p>}>
            <button type="button" disabled={busy || !desk.can('tasks.delete')} onClick={() => void save(true)}>
              Delete task
            </button>
          </Protected>
        )}
      </div>
    </form>
  );
}
export function CheckTask({ task, desk }: { task: Task; desk: WorkDesk }) {
  return (
    <input
      type="checkbox"
      aria-label={(task.done_at ? 'Reopen ' : 'Complete ') + task.title}
      checked={!!task.done_at}
      disabled={!desk.can('tasks.change') || !task.revision}
      onChange={() =>
        void desk.apply(task.title + (task.done_at ? ' reopened.' : ' completed.'), () =>
          desk.store.change('task', task, { done: !task.done_at }),
        )
      }
    />
  );
}
export function TaskList({ project, ...props }: { project?: string } & TasksProps) {
  const { desk } = props;
  const { look } = useLook();
  const [edit, setEdit] = useState<{ task?: Task }>();
  const [filter, setFilter] = useState('');
  const rows = desk.data.tasks.filter(
    (t) => (!project || t.project_id === project) && t.title.toLowerCase().includes(filter.toLowerCase()),
  );
  const list = (done: boolean) =>
    rows
      .filter((t) => !!t.done_at === done)
      .map((t) => {
        const peers = rows.filter((p) => p.project_id === t.project_id && !!p.done_at === done);
        const i = peers.indexOf(t);
        const move = (before_id: string | null) =>
          void desk.apply('Task moved.', () => desk.store.change('task', t, { before_id }));
        return (
          <div className="work-row" key={t.id}>
            <CheckTask task={t} desk={desk} />
            <PageRow
              item={{
                title: t.title,
                open: () => setEdit({ task: t }),
                note: [
                  !project && t.project_name,
                  t.state === 'late' && 'Late',
                  dueLabel(t.due, look.thread.clock),
                  t.activity && (t.activity.is === 'needs_you' ? 'Needs you' : 'Working'),
                ]
                  .filter(Boolean)
                  .join(' · '),
              }}
            />
            {!filter && peers.length > 1 && desk.can('tasks.change') && (
              <>
                <button aria-label={'Move up ' + t.title} disabled={!i} onClick={() => move(peers[i - 1].id)}>
                  ↑
                </button>
                <button
                  aria-label={'Move down ' + t.title}
                  disabled={i === peers.length - 1}
                  onClick={() => move(peers[i + 2]?.id ?? null)}
                >
                  ↓
                </button>
              </>
            )}
          </div>
        );
      });
  const completed = list(true);
  if (edit) return <TaskEditor {...props} project={project} task={edit.task} done={() => setEdit(undefined)} />;
  return (
    <section className="work-tasks" aria-label="Tasks">
      <header className="cal-toolbar">
        <h3>Tasks</h3>
        <span className="spacer" />
        {!project && (
          <input
            className="board-search"
            type="search"
            placeholder="Search tasks"
            aria-label="Search tasks"
            value={filter}
            onChange={(e) => setFilter(e.target.value)}
          />
        )}
        <button disabled={!desk.can('tasks.create')} onClick={() => setEdit({})}>
          Add task
        </button>
      </header>
      {list(false)}
      {!rows.length && !desk.loading && (
        <p className="subtle">{filter ? 'No tasks match your search.' : 'No tasks yet.'}</p>
      )}
      {!!completed.length && (
        <details>
          <summary>Done · {completed.length}</summary>
          {completed}
        </details>
      )}
    </section>
  );
}
