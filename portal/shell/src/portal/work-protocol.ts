import type { ChatActivity, Conversation, PageQuery, Priority, ProjectDetail, ServerEntry } from './portal-protocol';
import type { Repeat, Who } from './calendar';
import type { AppKind, AppStatus } from './library';

export type Scope = { server: string; person: string };
export type Page<T> = { items: T[]; total: number; limit: number; offset: number; stamp: string };
export type Column = 'backlog' | 'planned' | 'in_progress' | 'review' | 'done';
export type BoardMove = { column: Column; before_id: string | null };
export type BoardResult = { id: string; board_column: Column; board_position: number; revision: number; change_id: number };
export type ProjectFields = {
  name: string; description?: string; instructions?: string; priority?: Priority | null; default_face_id?: string | null; default_backend?: string | null;
};
export type Card = Pick<ProjectDetail, 'id' | 'name' | 'description' | 'priority' | 'default_face_id' | 'default_backend' | 'updated_at'> & {
  conversation_count: number; board_column: Column | null; board_position: number | null; due: string | null;
  tasks: { open: number; done: number }; next_task: { id: string; title: string } | null;
  faces: string[]; activity: ChatActivity | null;
};
export type FullProject = Card & ProjectDetail & {
  app: App | null; task_items: Task[]; chats: Conversation[]; stamp: string;
  files: { attachment_id: string; items: ServerEntry[]; more: boolean } | null;
};
type Row = {
  id: string; revision: number; project_id: string | null; project_name: string | null;
  created_by: { kind: string; name: string }; created_at: string; updated_at: string;
};
export type Task = Row & {
  title: string; notes: string; due: string | null; done_at: string | null; position: number;
  conversation_id: string | null; activity: ChatActivity | null;
};
export type Agent = { team: string | null; workflow: { id: string; name: string } | null; task: string; max_calls: number };
export type Entry = Row & {
  title: string; start: string; zone: string; minutes: number; who: Who; notes: string;
  repeat: Repeat; every: number; until: string | null; remind: number | null;
  agent: Agent | null; face_id: string | null; conversation_id: string | null;
};
export type App = Row & {
  name: string; kind: AppKind; status: AppStatus; summary: string; icon: string | null; opens: 'anywhere' | 'pc' | null;
  app: { conversation_id: string; path: string; updated_at: string } | null;
  picture_sha256: string | null; used_at: string | null; activity: ChatActivity | null;
  /** Missing on an older server. An app has one of them. */
  url?: string | null; page?: { version: number; sha256: string; size: number; at: string } | null;
  /** The one web address in the summary of an app that has nothing to open. */
  found_url?: string | null;
};
/** What was typed in a page, key by key. */
export type SavedChange = { set: Record<string, string>; remove: string[] };
export type Picture = { mime: 'image/png' | 'image/jpeg' | 'image/webp'; sha256: string; bytes_b64: string };
export type TaskFields = Pick<Task, 'title' | 'notes' | 'due' | 'project_id' | 'conversation_id'> &
  { done: boolean; before_id: string | null };
export type EntryFields = Pick<Entry, 'title' | 'notes' | 'start' | 'zone' | 'minutes' | 'who' | 'repeat' |
  'every' | 'until' | 'remind' | 'project_id' | 'conversation_id'> & { agent: Partial<Agent> | null };
export type AppFields = Pick<App, 'name' | 'kind' | 'status' | 'summary' | 'icon' | 'project_id' | 'used_at'> & { has_command: boolean; url: string | null };
export type Create<T, K extends keyof T> = { id: string } & Pick<T, K> & Partial<T>;
export type Patch<T> = Partial<T> & { revision?: number };
export type Changed<T> = { item: T; change_id: number | null };
export type Merged = Changed<Card> & { note?: string };
export type Deleted = { id: string; deleted: true; change_id: number | null };
export type Undo = Changed<Task | App | Entry | Card | null> & { kind: 'project' | 'task' | 'app' | 'calendar'; left: string[] };
export type RunNow = { date: string; run_id: string | null; proposal_id: string | null; state: 'ran' | 'waiting' };
export type CalendarItem = {
  kind: 'entry' | 'task' | 'timer' | 'run' | 'chat'; id: string; date: string | null; title: string;
  start: string; end: string | null; remind_at: string | null; who: Who; face_id: string | null;
  state: 'planned' | 'due' | 'past' | 'ran' | 'waiting' | 'done' | 'late' | 'open' | 'working' | 'needs_you' |
    'paused' | 'finished' | 'failed' | 'stopped';
  project_id: string | null; project_name: string | null; conversation_id: string | null; activity: ChatActivity | null;
  text: string | null; run_id: string | null; proposal_id: string | null; run_kind: 'team' | 'workflow' | 'wake' | null;
};
export type Dots = { date: string; you: boolean; agents: boolean };
export type CalendarPage = Page<CalendarItem> & {
  from: string; to: string; zone: string; days: Dots[]; entries: Record<string, Entry>;
};
export type Today = Omit<CalendarPage, 'days' | 'limit' | 'offset'> & {
  date: string; week: Dots[]; earlier: { finished: number; failed: number; stopped: number };
  map: (Pick<CalendarItem, 'id' | 'kind' | 'state' | 'who' | 'face_id'> & { from: string; to: string | null })[];
};
export type Decision = {
  id: string; kind: 'approval' | 'builder' | 'question' | 'job' | 'pc'; title: string; decision: string;
  answer: string | null; at: string; conversation_id: string | null; chat_title: string | null; face_id: string | null;
};
export type OpenDecision = Decision & {
  about: unknown; data: {summary?: string; choices?: string[]; details?: unknown; diff?: string};
  result: string | null; message_id: string | null;
};
export type DateQuery = { date: string; zone: string; known?: string };
export type TodayQuery = DateQuery & { week_from?: string };
export type CalendarQuery = PageQuery & { from: string; to: string; zone: string; kind?: Exclude<CalendarItem['kind'], 'chat'> };
export type Search = PageQuery & { q?: string };
export type TaskQuery = Search & { project_id?: string; done?: boolean };
export type LibraryQuery = Search & { kind?: AppKind };
// Import forwards even malformed legacy rows for the server's skipped-item report.
export type ImportPart = { device: string; zone: string; calendar?: unknown[]; board?: object; library?: unknown[] };
type Imported = { kind: 'calendar' | 'board' | 'app'; id: string };
export type ImportResult = {
  moved: { calendar: number; board: number; library: number };
  kept: (Imported & { same_as?: string })[];
  skipped: { kind: Imported['kind']; id: string | null; why: string }[];
};
