// Two isolated PC windows, one in-memory server. Only the local Vite origin is reachable.
import { createServer } from 'vite';
import { createRequire } from 'node:module';
import { homedir } from 'node:os';
import { resolve } from 'node:path';
import { mkdir, writeFile } from 'node:fs/promises';
import assert from 'node:assert/strict';
import { measure } from './chat-measure.mjs';
const require = createRequire(import.meta.url);
const { chromium } = require(resolve(homedir(), 'Projects/napkincraft/node_modules/playwright-core'));
const { routes } = require('../../work-shared/examples.json');
const fix = process.argv.includes('--fix') || process.argv[1].endsWith('p9-fix-work.mjs');
const dir = resolve(
  process.env.P9_SHOTS_DIR ?? (fix ? './shots/p9-fix-work' : './shots/p9/work'),
);
await mkdir(dir, { recursive: true });
const vite = await createServer({
  server: { host: '127.0.0.1', port: 0, strictPort: false, hmr: false, fs: { allow: [resolve('..')] } },
});
await vite.listen();
const origin = vite.resolvedUrls.local[0];
const at = '2026-12-27T03:24:00Z',
  rows = [],
  errors = [];
const fixture = (op) => structuredClone(routes.find((r) => r.op === op).answer);
const offers = [...new Set(routes.map((r) => r.op).filter(Boolean))];
const tab = (p, name) => p.locator('.portal-rail button').filter({ hasText: name }).first().click();
const button = (p, name) => p.getByRole('button', { name, exact: true }).first();
const click = (p, name) => button(p, name).click();
const event = (page, type, extra = {}) =>
  page.evaluate((data) => fixtureEvent({ event: data.type, data }), { type, ...extra });
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
let browser;
function server() {
  const calls = [],
    pages = [],
    changes = new Map(),
    pictures = new Map(),
    starts = new Map();
  const projects = fixture('projects.list').items,
    tasks = fixture('tasks.list').items,
    library = fixture('library.list').items;
  const today = fixture('today'),
    decisions = fixture('decided.list').items;
  const recipe = projects.find((p) => p.name === 'Recipe box'),
    garden = projects[0];
  const faces = ['Assistant', 'Builder', 'Scout', 'Writer'].map((name) => ({
    id: name.toLowerCase(),
    name,
    allowed: true,
  }));
  const chats = faces.map((f) => ({
    id: f.id,
    face_id: f.id,
    title: f.name + ' plans',
    created_at: at,
    updated_at: at,
  }));
  const messages = Array.from({ length: 500 }, (_, n) => ({
    id: 'm' + n,
    role: n % 2 ? 'assistant' : 'user',
    content: 'Message ' + n,
    created_at: new Date(Date.parse(at) - (500 - n) * 1000).toISOString(),
  }));
  const preview = fixture('builder.preview');
  const html =
    '<style>body{padding:28px;background:#f6f1e7;color:#253d32;font-family:Georgia}h1{font-size:44px}p{font-size:20px}article{padding:16px;background:white;border-radius:12px}</style><small>THE FAMILY KITCHEN</small><h1>Recipe box</h1><p>Sunday lunch · Serves 4</p><article><h2>Garden tomato soup</h2><p>Ripe tomatoes, basil, olive oil and garlic</p></article><script>parent.postMessage("unexpected","*")</script>';
  preview.size = Buffer.byteLength(html);
  preview.bytes_b64 = Buffer.from(html).toString('base64');
  library[0].picture_sha256 = null;
  for (const [i, name] of [
    'Shelf cut list',
    'Garden planner',
    'Weekend trips',
    'Photo captions',
    'Market notes',
  ].entries())
    library.push({
      ...fixture('library.create').item,
      id: 'pc-' + i,
      name,
      opens: i ? null : 'pc',
      project_id: null,
      project_name: null,
      summary: 'A place to keep our plans.',
    });
  projects.push(
    { ...recipe, id: 'trip', name: 'Weekend trips', board_column: 'planned', activity: null },
    { ...garden, id: 'photo', name: 'Photo captions', board_column: 'review', activity: null },
    { ...garden, id: 'market', name: 'Market notes', board_column: 'done', activity: null },
  );
  for (const t of today.items.filter((i) => i.kind === 'task'))
    tasks.push({ ...tasks[0], ...t, due: t.start, activity: null });
  const entries = Object.values(today.entries);
  const receipts = new Map();
  let seq = 100;
  const api = {
    calls,
    preview,
    today,
    pages,
    tasks,
    entries,
    projects,
    library,
    starts,
    pictures,
    decisions,
    person: 'sample',
    async emit(kind = 'task') {
      await Promise.all(pages.filter((p) => !p.isClosed()).map((p) => event(p, 'work_changed', { kind, id: 'item' })));
    },
    async invoke(page, cmd, args, local) {
      calls.push({ page, cmd, args });
      const hello = {
        identity: { faces, gateway: 'fixture', sub: api.person, may_touch: [], may_not_touch: [] },
        operations: {},
        offers: api.legacy ? [] : (api.only ?? offers),
        server: {},
        gaps: [],
      };
      const list = (items) => ({
        items: items.slice(args.offset ?? 0, (args.offset ?? 0) + (args.limit ?? 100)),
        limit: args.limit ?? 100,
        offset: args.offset ?? 0,
        total: items.length,
        stamp: 's' + seq,
      });
      const once = (k, f) => {
        if (!receipts.has(k)) receipts.set(k, f());
        return receipts.get(k);
      };
      const receipt = (kind, item, prior) => {
        const change_id = ++seq;
        changes.set(change_id, { kind, item: prior, id: item?.id ?? prior.id });
        return { item, change_id };
      };
      const events = () =>
        [
          ...today.items.filter((i) => !['entry', 'task'].includes(i.kind)),
          ...entries.map((e) => ({
            ...today.items.find((i) => i.id === e.id),
            kind: 'entry',
            date: e.start.slice(0, 10),
            start: e.start,
            end: e.start.length === 10 ? null : e.start,
            ...today.items.find((i) => i.id === e.id),
            title: e.title,
            who: e.who,
            id: e.id,
            ...starts.get(e.id),
          })),
          ...tasks
            .filter((t) => t.due)
            .map((t) => ({ ...t, kind: 'task', who: 'person', state: t.done_at ? 'done' : 'open', start: t.due })),
        ].sort((a, b) => a.start.localeCompare(b.start));
      const full = () => Object.fromEntries(entries.map((e) => [e.id, e]));
      switch (cmd) {
        case 'portal_connection_get':
          return {
            connection_configured: true,
            mode: { value: 'server' },
            lane: { value: 'sample' },
            host: { value: api.host ?? 'fixture' },
          };
        case 'portal_hello':
          if (api.down) throw Error(JSON.stringify({ code: 'transport_unavailable', detail: 'Disconnected.' }));
          return hello;
        case 'portal_reconnect':
          if (api.down) throw Error(JSON.stringify({ code: 'transport_unavailable' }));
          return { hello, target: 'fixture' };
        case 'portal_catalog':
          return { faces, models: [], backends: [], capabilities: { operations: {} } };
        case 'portal_conversations':
          return list(chats);
        case 'portal_conversation_open':
          return { conversation: chats.find((c) => c.id === args.id), messages: messages.slice(-50), has_more: true };
        case 'portal_messages_more': {
          const n = args.before ? messages.findIndex((m) => m.id === args.before) : messages.length;
          return { items: messages.slice(n - 50, n), has_more: n > 50 };
        }
        case 'portal_chat_follow':
          await event(page, 'following', { running: [], chats: args.chats, offers: hello.offers });
          return args;
        case 'portal_conversation_seen':
          return { unread: false };
        case 'portal_queue_list':
          return list([]);
        case 'store_load':
          return JSON.stringify(local[args.name] ?? null);
        case 'store_save':
          local[args.name] = JSON.parse(args.data);
          return 'ok';
        case 'calendar_notify':
          return;
        case 'portal_work_import':
          return {
            moved: {
              calendar: args.calendar?.length ?? 0,
              library: args.library?.length ?? 0,
              board: args.board ? 1 : 0,
            },
            kept: args.library ? [{ id: 'old', kind: 'app', same_as: 'pc-0' }] : [],
            skipped: [],
          };
        case 'portal_decided_list':
          return list(decisions);
        case 'portal_tasks_list':
          return list(tasks);
        case 'portal_projects':
          for (const p of projects) {
            const open = tasks.filter((t) => t.project_id === p.id && !t.done_at);
            p.next_task = open[0] ?? null;
            p.tasks = { open: open.length, done: 0 };
            p.due = open.find((t) => t.due)?.due ?? null;
          }
          return list(projects);
        case 'portal_project_get':
          return { ...fixture('projects.get'), ...projects.find((p) => p.id === args.id), stamp: 's' + seq };
        case 'portal_projects_update': {
          const project = projects.find((p) => p.id === args.id);
          Object.assign(project, args);
          return { project };
        }
        case 'portal_builder_project_result_v2':
          return { project_id: args.project_id, conversation_id: 'builder', path: 'index.html' };
        case 'portal_builder_open_temp_copy_v2':
          return { opened: true };
        case 'portal_projects_create': {
          const project = once(args.id, () => {
            const row = { ...recipe, ...args, board_position: 2 };
            projects.push(row);
            return row;
          });
          if (api.loseProject) {
            api.loseProject = false;
            throw Error(JSON.stringify({ code: 'timeout_no_reply' }));
          }
          return { project };
        }
        case 'portal_projects_board': {
          const p = projects.find((p) => p.id === args.id);
          const prior = { ...p };
          p.board_column = args.column;
          p.board_position = 1;
          return { ...p, ...receipt('project', p, prior) };
        }
        case 'portal_calendar_list': {
          const items = events().filter(
            (i) =>
              (!args.kind || args.kind === i.kind) &&
              i.start.slice(0, 10) >= args.from &&
              i.start.slice(0, 10) <= args.to,
          );
          return { ...args, ...list(items), days: today.week, entries: full() };
        }
        case 'portal_today': {
          const items = events().filter(
            (i) => i.start.startsWith(args.date) || (i.kind === 'task' && i.start < args.date),
          );
          const week = Array.from({ length: 7 }, (_, n) => {
            const date = new Date(Date.parse(args.week_from) + n * 86400000).toISOString().slice(0, 10);
            return today.week.find((d) => d.date === date) ?? { date };
          });
          return {
            ...today,
            week,
            items,
            date: args.date,
            total: items.length,
            entries: full(),
            map: args.date === today.date ? today.map : [],
            stamp: 's' + seq,
          };
        }
        case 'portal_calendar_run':
          if (!starts.has(args.id)) starts.set(args.id, { ...fixture('calendar.run'), date: args.date });
          if (api.loseRun) {
            api.loseRun = false;
            throw Error(JSON.stringify({ code: 'timeout_no_reply' }));
          }
          return starts.get(args.id);
        case 'portal_library_list':
          return list(library);
        case 'portal_builder_preview_v2':
          return preview;
        case 'page_open':
          return { token: 'page', url: 'data:text/html;charset=utf-8,' + encodeURIComponent(args.html) };
        case 'page_close':
          return null;
        case 'portal_library_picture_set':
          assert.equal(args.sha256, preview.provenance.sha256);
          assert(Buffer.from(args.bytes_b64, 'base64').length <= 180000);
          pictures.set(args.id, args);
          library.find((a) => a.id === args.id).picture_sha256 = args.sha256;
          return { picture_sha256: args.sha256 };
        case 'portal_library_picture':
          return pictures.get(args.id);
        case 'portal_work_undo': {
          const { kind, item, id } = changes.get(args.change_id);
          const rows = { task: tasks, project: projects, app: library, calendar: entries }[kind];
          const n = rows.findIndex((x) => x.id === id);
          if (n >= 0) rows.splice(n, 1);
          if (item) rows.push(item);
          return { kind, item, left: [], change_id: ++seq };
        }
      }
      const [, type, verb] = cmd.match(/^portal_(tasks|calendar|library)_(create|change|delete)$/) ?? [];
      if (!type) throw Error(cmd);
      const [rows, kind] = { tasks: [tasks, 'task'], calendar: [entries, 'calendar'], library: [library, 'app'] }[type];
      const n = rows.findIndex((t) => t.id === args.id),
        prior = rows[n];
      if (verb === 'delete') {
        rows.splice(n, 1);
        return { ...receipt(kind, null, prior), id: args.id, deleted: true };
      }
      if (verb === 'change' && args.revision !== prior.revision && args.title && args.title !== prior.title)
        throw Error(
          JSON.stringify({
            code: 'changed',
            detail: 'This was changed on another device.',
            item: prior,
            fields: ['title'],
          }),
        );
      if (verb === 'change' && args.used_at) {
        prior.used_at = args.used_at;
        return { item: prior, change_id: null };
      }
      const answer = once(JSON.stringify([cmd, args]), () => {
        const item = { ...(prior ?? fixture(type + '.create').item), ...args, revision: seq + 1 };
        if (prior?.agent && args.agent) item.agent = { ...prior.agent, ...args.agent };
        if ('done' in args) item.done_at = args.done ? at : null;
        if (n < 0) rows.push(item);
        else rows[n] = item;
        return receipt(kind, item, prior ?? null);
      });
      if (api.lose) {
        api.lose = false;
        throw Error(JSON.stringify({ code: 'timeout_no_reply' }));
      }
      return answer;
    },
  };
  return api;
}
async function launch(api, width = 1440, size = 100, theme = 'dark', local = {}) {
  const p = await browser.newPage({
    viewport: { width, height: 900 },
    timezoneId: 'Asia/Jakarta',
    locale: 'en-US',
    colorScheme: theme,
    reducedMotion: 'reduce',
  });
  p.setDefaultTimeout(7000);
  api.pages.push(p);
  p.on('pageerror', (e) => {
    errors.push(e.message);
    console.error(e.message);
  });
  await p.route('**/*', (route) => (route.request().url().startsWith(origin) ? route.continue() : route.abort()));
  await p.clock.setFixedTime(new Date(at));
  await p.exposeFunction('workInvoke', (cmd, args) => api.invoke(p, cmd, args, local));
  await p.addInitScript((delay) => {
    window.fixtureDelay = delay;
    window.fixtureOverride = (cmd, args) =>
      /^(calendar_notify|store_load|store_save|portal_(connection_get|hello|catalog|reconnect|conversations|conversation_open|conversation_seen|messages_more|chat_follow|queue_list|projects|project_get|projects_create|projects_update|projects_board|builder_project_result_v2|builder_open_temp_copy_v2|workflow_proposal_v1|teams_list_v2|runs_list_v2|runs_start_v2|decided_list|tasks_.*|calendar_.*|today|library_.*|builder_preview_v2|work_import|work_undo))$/.test(
        cmd,
      )
        ? window.workInvoke(cmd, args)
        : undefined;
  }, api.delay);
  await p.goto(origin + 'harness/look.html');
  await p.locator('.portal-rail [data-id="agents"]').click();
  await p.locator('.agent-row').first().waitFor({ state: 'attached' });
  await p.evaluate(async (size) => {
    const { looks } = await import('/src/portal/look/store.ts');
    await looks.change({ type: { size } });
  }, size);
  if (!api.legacy)
    await p.waitForFunction(() => Object.keys(localStorage).some((k) => k.startsWith('bobportal.work.')));
  return p;
}
async function pictures(theme, width, size) {
  const api = server();
  if (fix) {
    const lunch = api.today.items.find((i) => i.id === 'cal-lunch');
    for (const [day, title, hour, repeat] of [
      [30, 'Tea', '07', 'daily'],
      [30, 'Stretch', '08', 'daily'],
      [30, 'Dentist', '14', 'none'],
      [28, 'Take the train', '09', 'none'],
      [29, 'Visit the market', '08', 'none'],
      [31, 'Dinner', '18', 'none'],
    ]) {
      const date = '2026-12-' + day,
        start = date + 'T' + hour + ':00:00+07:00';
      const row = { ...lunch, id: title, title, date, start, end: start, remind_at: null };
      api.entries.push({ ...api.entries[0], ...row, repeat, remind: null });
      api.today.items.push(row);
    }
  }
  const p = await launch(api, width, size, theme);
  async function shot(state) {
    await p.mouse.move(0, 0);
    await p.evaluate(() => document.fonts.ready);
    await sleep(170);
    const file = [theme, width, size, state].join('-') + '.png';
    const audit = await p.evaluate(measure);
    assert.deepEqual(audit.size, [width, 900]);
    assert.deepEqual(errors, []);
    audit.overflow.push(
      ...(await p.evaluate(() =>
        [...document.querySelectorAll('.work-calendar,.work-scroll,.cal-editor,.board-detail,.lib-stage,.work-tasks')]
          .filter((e) => e.clientWidth && e.scrollWidth > e.clientWidth + 2)
          .map((e) => e.className),
      )),
    );
    await p.screenshot({ path: resolve(dir, file), animations: 'disabled', caret: 'hide' });
    rows.push({ file, ...audit });
    if (audit.overflow.length) console.log(file, audit.overflow);
  }
  await tab(p, 'Tasks');
  await button(p, 'Run now').waitFor();
  await shot('today');
  await click(p, 'Month');
  if (fix) {
    await p.locator('.cal-chip:visible').filter({ hasText: 'Dentist' }).waitFor();
    assert(
      await p
        .locator('.cal-cell')
        .evaluateAll((cells) => cells.length === 42 && cells.every((c) => c.clientHeight + 1 >= c.scrollHeight)),
    );
  }
  await shot('month');
  await click(p, 'Today');
  await p.locator('.work-row').filter({ hasText: 'Lunch with grandparents' }).locator('button').first().click();
  if (!fix) await shot('entry');
  await click(p, 'Close');
  await click(p, 'All tasks');
  if (!fix) await shot('tasks');
  await tab(p, 'Projects');
  await shot('board');
  await p.locator('.card-main').filter({ hasText: 'Recipe box' }).click();
  await p.getByText('Open Recipe box in Library').waitFor();
  await shot('project');
  await tab(p, 'Library');
  await p.locator('.lib-item').first().click();
  await click(p, 'Open');
  await p.locator('iframe[title="Recipe box"]').waitFor();
  await shot('page');
  await click(p, 'Close Recipe box');
  if (fix) {
    await tab(p, 'Projects');
    const sample = api.today.items.find((i) => i.id === 'cal-lunch');
    for (let i = 0; i < 12; i++) {
      const id = 'past-' + i,
        start = '2026-12-28T' + String(i + 6).padStart(2, '0') + ':00:00+07:00';
      api.entries.push({ ...api.entries[0], id, start });
      api.today.items.push({ ...sample, id, start, date: '2026-12-28', remind_at: start });
    }
    await p.clock.setFixedTime(new Date('2026-12-29T01:00:00Z'));
    await p.evaluate(() => window.dispatchEvent(new Event('focus')));
    await p.getByText('14 reminders while Bob was closed').waitFor();
    await shot('reminders');
    await p.close();
    return;
  }
  await click(p, 'Home');
  await shot('library');
  await tab(p, 'Needs you');
  await p.getByText('Decided today').first().waitFor();
  await shot('decisions');
  await tab(p, 'Tasks');
  api.down = true;
  await event(p, 'transport_fault', { code: 'transport_unavailable', detail: 'Disconnected.' });
  await p.getByText(/Offline, from/).waitFor();
  await shot('offline');
  await p.close();
  console.log(theme, width, size, 'captured');
}
try {
  browser = await chromium.launch({ executablePath: '/usr/bin/google-chrome-stable', headless: true });
  if (fix) {
    const { fixes } = await import('./p9-fix-work.mjs');
    await fixes({ server, launch, event, tab, click, button, sleep, pictures, at });
  } else if (!process.env.PICTURES_ONLY) await checks();
  if (!fix && !process.env.TEST_ONLY)
    for (const theme of ['dark', 'light'])
      for (const width of [960, 1024, 1440])
        for (const size of [100, 160]) {
          if (
            process.env.SAMPLE &&
            (theme !== 'dark' || width !== +process.env.SAMPLE || size !== +(process.env.SIZE || 100))
          )
            continue;
          await pictures(theme, width, size);
        }
  assert.deepEqual(errors, []);
} finally {
  await browser?.close();
  await vite.close();
  if (rows.length) await writeFile(resolve(dir, 'measurements.json'), JSON.stringify(rows, null, 1));
  const low = new Set(
    rows.flatMap((r) =>
      r.pairs
        .filter((p) => p.ratio < (p.kind === 'text' ? 4.5 : 3))
        .map((p) => [p.kind, p.ratio.toFixed(3), p.where, p.fg, p.ground].join(' ')),
    ),
  );
  console.log([...low].join('\n'));
  if (low.size || rows.some((r) => r.overflow.length)) process.exitCode = 1;
}

async function checks() {
  const api = server();
  const local = {
    calendar: [{ title: 'Check the garden' }],
    board: { columns: {}, order: [] },
    library: [
      {
        name: 'Shelf',
        id: 'old',
        command: 'local-only-command',
        folder: 'local-only-folder',
        sketch_id: 'sketch-private',
        launches: 13,
      },
    ],
  };
  const p = await launch(api, 1440, 100, 'dark', local),
    q = await launch(api);
  const calls = (cmd, page = p) => api.calls.filter((c) => c.page === page && c.cmd === cmd);
  const row = (page, s) => page.locator('.work-row').filter({ hasText: s }).locator('.page-row').first();
  const wait = async (fn, note) => {
    for (let i = 0; i < 200; i++) {
      if (fn()) return;
      await sleep(60);
    }
    assert.fail(note);
  };
  const save = async (page) => {
    await page.locator('.work-form .primary').click();
    await page.locator('.work-form').waitFor({ state: 'hidden' });
  };
  await p.getByText(/Moved 1 calendar/).waitFor();
  assert(local.moved[0].complete);
  assert.equal(calls('portal_work_import').length, 3);
  assert.equal(calls('portal_work_import').find((c) => c.args.library).args.library[0].command, true);
  assert.equal(local['library-local']['["fixture","sample"]']['pc-0'].command, 'local-only-command');
  assert(calls('portal_calendar_list').some((c) => c.args.kind === 'entry' && c.args.to === '2027-02-26'));
  await click(p, 'Dismiss');
  await p.locator('.agent-row').first().click();
  await p.getByText('Message 499', { exact: true }).waitFor();
  await sleep(300);
  for (let n = 2; n <= 10; n++) {
    await click(p, 'Load older messages');
    await p.waitForFunction((n) => document.querySelectorAll('.msg').length === n * 50, n);
  }
  for (const page of [p, q]) {
    await tab(page, 'Tasks');
    await click(page, 'All tasks');
    await row(page, 'Round to spoons').click();
  }
  await p.getByLabel('Task title').fill('First edit');
  await q.getByLabel('Task title').fill('Second edit');
  await save(p);
  await api.emit();
  await save(q);
  await q.getByText('This was changed on another device.').waitFor();
  await click(q, 'Use mine');
  await row(q, 'Second edit').waitFor();
  assert.equal(api.tasks[0].title, 'Second edit');
  await click(q, 'Undo');
  await row(q, 'First edit').waitFor();
  await row(q, 'First edit').click();
  await q.getByLabel('Task title').fill('Leave this draft');
  const serverTask = api.tasks.find((t) => t.title === 'First edit');
  serverTask.title = 'Keep this one';
  serverTask.revision += 10;
  await save(q);
  await click(q, 'Keep the new one');
  await row(q, 'Keep this one').waitFor();
  console.log('Two PCs, 500 messages, revision conflicts, both choices and Undo passed');
  api.lose = true;
  await click(p, 'Add task');
  await p.getByLabel('Task title').fill('Make a list');
  await p.getByLabel('Due date').fill('2026-12-27');
  await p.getByLabel('Due time').fill('17:15');
  await save(p);
  await row(p, 'Make a list').waitFor();
  assert.equal(calls('portal_tasks_create').length, 2);
  assert.equal(new Set(calls('portal_tasks_create').map((c) => c.args.id)).size, 1);
  await click(p, 'Today');
  await row(p, 'Make a list').waitFor();
  api.loseRun = true;
  await click(p, 'Run now');
  await wait(() => calls('portal_calendar_run').length === 2, 'lost Run now acknowledgement');
  assert.equal(api.starts.size, 1);
  assert.equal(calls('portal_calendar_run')[0].args.date, '2026-12-27');
  await row(p, 'Water the seedlings').click();
  assert.equal(await p.getByLabel('First day').inputValue(), '2026-12-23');
  await p.getByLabel('Notes', { exact: true }).fill('Keep watering');
  await save(p);
  assert.deepEqual(Object.keys(calls('portal_calendar_change').at(-1).args).sort(), ['id', 'notes', 'revision']);
  await click(p, '+ For me');
  await p.getByLabel('Title', { exact: true }).fill('Book club');
  await p.getByLabel('All day').check();
  await p.getByLabel('Repeats').selectOption('weekly');
  await p.getByRole('combobox', { name: 'Reminder', exact: true }).selectOption('-540');
  await save(p);
  assert.equal(calls('portal_calendar_create').at(-1).args.remind, -540);
  await row(p, 'Book club').click();
  await click(p, 'Delete series');
  await row(p, 'Book club').waitFor({ state: 'hidden' });
  await click(p, 'Undo');
  await row(p, 'Book club').waitFor();
  console.log('Lost replies, due tasks, Run now, first repeat, calendar creation, change, removal and Undo passed');
  await tab(p, 'Projects');
  api.loseProject = true;
  await p.locator('.project-options summary').click();
  await p.getByLabel('New project name').fill('Make a photo book');
  await click(p, 'Add');
  await p.locator('.board .fault-inline').waitFor();
  await click(p, 'Add');
  await p.locator('.board-detail h3').filter({ hasText: 'Make a photo book' }).waitFor();
  assert.equal(calls('portal_projects_create').length, 2);
  assert.equal(api.projects.filter((t) => t.name === 'Make a photo book').length, 1);
  await p.locator('.project-options summary').click();
  await p.locator('.card-main').filter({ hasText: 'Recipe box' }).click();
  await p.getByRole('combobox', { name: 'Move to' }).selectOption('done');
  await p.getByText(/Moved to Done/).waitFor();
  assert.equal(api.projects.find((t) => t.name === 'Recipe box').board_column, 'done');
  await click(p, 'Undo');
  await wait(() => api.projects.find((t) => t.name === 'Recipe box').board_column === 'in_progress', 'board Undo');
  await click(p, 'Add task');
  await p.getByLabel('Task title').fill('Buy pears');
  await save(p);
  assert.equal(
    calls('portal_tasks_create').at(-1).args.project_id,
    api.projects.find((t) => t.name === 'Recipe box').id,
  );
  await p.getByLabel('Complete Buy pears').click();
  await wait(() => api.tasks.find((t) => t.title === 'Buy pears').done_at, 'complete');
  await click(p, 'Open Recipe box in Library');
  await click(p, 'Open');
  await wait(() => api.pictures.size, 'picture was not sent');
  assert.equal(calls('portal_builder_preview_v2')[0].args.library_id, 'app-recipe');
  assert(calls('portal_library_change').some((c) => c.args.used_at));
  assert.equal(await p.locator('iframe[title="Recipe box"]').getAttribute('sandbox'), 'allow-scripts allow-forms');
  await click(p, 'Close Recipe box');
  await click(p, 'Open');
  await p.locator('iframe[title="Recipe box"]').waitFor();
  await sleep(350);
  assert.equal(calls('portal_library_picture_set').length, 1);
  await click(p, 'Close Recipe box');
  await p.locator('.lib-item').filter({ hasText: 'Shelf cut list' }).click();
  await button(p, 'Launch on this PC').waitFor();
  await click(p, 'Edit');
  await p.locator('#lib-summary').fill('Sawing plan');
  await p.locator('#lib-folder').fill('local-only-folder-changed');
  await p.locator('.lib-form .primary').click();
  await p.getByText('Sawing plan', { exact: true }).waitFor();
  assert.equal(local['library-local']['["fixture","sample"]']['pc-0'].folder, 'local-only-folder-changed');
  assert(
    !api.calls
      .filter((c) => c.cmd.startsWith('portal_'))
      .some((c) => /local-only|sketch-private|launches/.test(JSON.stringify(c.args))),
  );
  await tab(q, 'Library');
  await q.locator('.lib-item').filter({ hasText: 'Shelf cut list' }).click();
  await q.getByText('Opens on your PC').waitFor();
  assert.equal(await button(q, 'Launch on this PC').count(), 0);
  await click(p, 'Add existing');
  await p.locator('#lib-name').fill('Local viewer');
  await p.locator('#lib-command').fill('local-only-new');
  await p.locator('.lib-form .primary').click();
  await p.locator('.lib-hero h1').filter({ hasText: 'Local viewer' }).waitFor();
  const added = calls('portal_library_create').at(-1).args;
  assert.equal(added.has_command, true);
  assert(!JSON.stringify(added).includes('local-only'));
  await click(p, 'Edit');
  await click(p, 'Remove from library');
  await wait(() => !api.library.find((x) => x.id === added.id), 'removed app');
  await click(p, 'Undo');
  await p.locator('.lib-item').filter({ hasText: 'Local viewer' }).click();
  await button(p, 'Launch on this PC').waitFor();
  await tab(p, 'Needs you');
  await p.locator('.decided-today summary').click();
  await p.getByText(/Tuesday, 6:00 PM/).waitFor();
  api.decisions.unshift({ ...api.decisions[0], id: 'another', title: 'Allow the update?' });
  await event(p, 'waiting_changed');
  await p.getByText(/Allow the update/).waitFor();
  console.log('Project tasks, board move, local command isolation, remote page, picture and Decided today passed');
  await tab(p, 'Tasks');
  api.down = true;
  await event(p, 'transport_fault', { code: 'transport_unavailable', detail: 'Disconnected.' });
  await p.getByText(/Offline, from/).waitFor();
  assert(await button(p, '+ For me').isDisabled());
  await p.clock.setFixedTime(new Date('2026-12-27T05:00:00Z'));
  for (let i = 0; i < 2; i++) await p.evaluate(() => window.dispatchEvent(new Event('focus')));
  await wait(() => calls('calendar_notify').length > 0, 'after sleep');
  assert.equal(calls('calendar_notify').length, 1);
  assert.match(calls('calendar_notify')[0].args.title, /^Lunch with grandparents · Dec 27 · 12:30 PM$/);
  api.down = false;
  await click(p, 'Retry');
  await p.getByText(/Offline, from/).waitFor({ state: 'hidden' });
  await tab(p, 'Settings');
  await p.getByLabel('Calendar reminders on this PC').uncheck();
  await p.getByLabel('Day map', { exact: true }).uncheck();
  await p.getByLabel('Week strip').uncheck();
  await p.getByText('Board stages', { exact: true }).click();
  await p.getByLabel('Hide Review').check();
  await tab(p, 'Projects');
  assert.equal(await p.locator('.board-column.review').count(), 0);
  await tab(p, 'Tasks');
  assert.equal(await p.locator('.work-map,.work-week').count(), 0);
  await p.clock.setFixedTime(new Date('2026-12-27T10:10:00Z'));
  await p.evaluate(() => window.dispatchEvent(new Event('focus')));
  await sleep(200);
  assert.equal(calls('calendar_notify').length, 1);
  assert.equal(calls('portal_work_import').length, 3);
  await q.close();
  api.down = true;
  await p.reload();
  await tab(p, 'Tasks');
  await p.getByText(/Offline, from/).waitFor();
  await p.locator('.work-agenda summary').filter({ hasText: 'Earlier' }).click();
  await row(p, 'Lunch with grandparents').waitFor();
  assert(await button(p, '+ For me').isDisabled());
  assert.equal(calls('calendar_notify').length, 1);
  api.host = 'different';
  await p.reload();
  await tab(p, 'Tasks');
  await sleep(350);
  assert.equal(await row(p, 'Lunch with grandparents').count(), 0);
  await p.close();
  api.down = false;
  api.host = 'fixture';
  api.person = 'second';
  const other = await launch(api, 1440, 100, 'dark', local);
  await tab(other, 'Tasks');
  await button(other, 'Move my calendar here').waitFor();
  assert.equal(calls('portal_work_import', other).length, 0);
  await click(other, 'Move my calendar here');
  await other.getByText(/Moved 1 calendar/).waitFor();
  assert.equal(calls('portal_work_import', other).length, 3);
  await other.close();
  console.log('Offline copy, wake once, settings, reconnect and another owner passed');
  for (const op of ['tasks.list', 'calendar.list']) {
    const partial = server();
    partial.only = [op];
    const pc = await launch(partial);
    await tab(pc, 'Tasks');
    if (op === 'tasks.list') {
      await pc.locator('.work-tasks .work-row').first().waitFor();
      assert(await button(pc, 'Add task').isDisabled());
    } else {
      await pc.locator('.cal-month').waitFor();
      await click(pc, 'Today');
      await row(pc, 'Lunch with grandparents').waitFor();
      assert(await button(pc, '+ For me').isDisabled());
    }
    assert(!partial.calls.some((c) => ['portal_today', 'portal_work_import', 'portal_library_list'].includes(c.cmd)));
    await pc.close();
  }
  console.log('Separate read-only task and calendar offers passed');
  const legacy = server();
  legacy.legacy = true;
  const old = await launch(legacy);
  await tab(old, 'Tasks');
  await old.locator('.cal-month').waitFor();
  await tab(old, 'Library');
  await old.locator('.lib-empty').waitFor();
  await tab(old, 'Projects');
  await old.locator('.board-columns').waitFor();
  assert(
    !legacy.calls.some((c) =>
      /^portal_(work_import|calendar_list|today|library_list|decided_list|tasks_list)$/.test(c.cmd),
    ),
  );
  await old.close();
  console.log('Older server passed');
}
