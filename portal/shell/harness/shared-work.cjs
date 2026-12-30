'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { execFileSync } = require('node:child_process');
const { cases, routes, frames, errors } = require('../../work-shared/examples.json');
const { createPortalClient, liveFrame } = require('../src/portal/portal-client.ts');
const { SharedWork, place, extensions, workFiles } = require('../src/portal/shared-work.ts');
const { importParts } = require('../src/portal/work-import.ts');
const { occurrences, entryState, taskState, todayAtMinute } = require('../src/portal/work-time.ts');
const { createLibraryStore, newApp } = require('../src/portal/library.ts');
const { createCalendarStore, newEntry } = require('../src/portal/calendar.ts');
const { createBoardStore, moveCard, EMPTY_BOARD } = require('../src/portal/board.ts');
const scope = { server: 'server', person: 'sam' };
const zone = 'Asia/Jakarta';
const now = Date.parse('2026-12-27T03:24:00Z');
const offers = [...new Set(routes.map(x => x.op).filter(Boolean))];
const stamp = 's';
const page = (items, fields) => ({ items, offset: 0, limit: 100, total: items.length, stamp, ...fields });
function storage() {
  const data = new Map();
  return { getItem: k => data.get(k), setItem: (k, v) => data.set(k, v) };
}
// Exercise the app against the frozen reference for server-owned calculations.
// Run locally, including when no gateway or database is installed.
function reference(rule, input) {
  return JSON.parse(execFileSync(process.env.PY || (process.platform === 'win32' ? 'python' : 'python3'),
    ['-B', '-c', 'import sys,json,ref; print(json.dumps(ref.run(json.load(sys.stdin))))'],
    { cwd: path.join(__dirname, '../../work-shared'), input: JSON.stringify({ rule, input }) }));
}
const conflict = { ...errors[0].answer.error, fields: errors[0].answer.fields, item: errors[0].answer.item };
const answer = op => routes.find(r => r.op === op).answer;
const task = answer('tasks.list').items[1];
async function vectors() {
  let checked = 0;
  for (const { rule, name, input: x, expect } of cases) {
    let result;
    switch (rule) {
      case 'occurrences': result = occurrences(x.entry, x.first, x.last, x.zone); break;
      case 'entry_state': result = entryState(x.i, x.zone, Date.parse(x.now)); break;
      case 'place': result = place(x.columns, x.card, x.to, x.before, x.loose); break;
      case 'extensions': result = extensions(x.look); break;
      case 'today': result = todayAtMinute(reference(rule, x), x.zone, Date.parse(x.now)); break;
      case 'dots': {
        const store = new SharedWork(scope, storage());
        await store.show({ calendar: { from: x.first, to: x.last } });
        await store.connect({ calendarList: async q => page([], { ...q, entries: {}, days: reference(rule, x) }) },
          ['calendar.list'], x.zone, Date.parse(x.now));
        result = store.minute(Date.parse(x.now)).calendar.days;
        break;
      }
      case 'change': {
        const store = new SharedWork(scope, storage());
        const expand = flat => {
          const row = {};
          for (const [k, v] of Object.entries(flat)) {
            if (k.startsWith('agent.')) (row.agent ??= {})[k.slice(6)] = v;
            else row[k] = v;
          }
          return row;
        };
        const agent = !!expand(x.wanted).agent;
        const edit = async (id, { revision, ...patch }) => {
          const wanted = {};
          for (const [k, v] of Object.entries(patch)) {
            if (k === 'agent') for (const [field, value] of Object.entries(v)) wanted['agent.' + field] = value;
            else wanted[k] = v;
          }
          const choice = reference(rule, { ...x, seen: revision, wanted });
          const item = { id, revision: x.revision, ...expand(x.now) };
          if (choice.conflict) throw { ...conflict, fields: choice.conflict, item };
          return { item: { ...item, ...expand(choice.set) }, change_id: 1, choice };
        };
        await store.connect({ taskChange: edit, calendarChange: edit }, ['tasks.change', 'calendar.change'], zone);
        const reply = await store.change(agent ? 'calendar' : 'task',
          { id: 'row', ...expand(x.base || x.now), revision: x.seen }, expand(x.wanted));
        result = reply.code === 'changed' ? { conflict: reply.fields } : reply.choice;
        if (reply.code) assert.deepEqual(reply['Keep the new one'](), reply.item);
        break;
      }
      case 'undo': {
        const store = new SharedWork(scope, storage());
        await store.connect({ workUndo: async change_id => {
          const change = reference(rule, x);
          return { change_id, kind: 'task', item: { ...task, ...x.now, ...change.set }, left: change.left };
        } }, ['work.undo'], zone);
        const reply = await store.undo(55);
        const restored = store.snapshot.tasks[0];
        result = { set: Object.fromEntries(Object.keys(x.now).filter(k => restored[k] !== x.now[k]).map(k => [k, restored[k]])), left: reply.left };
        break;
      }
      case 'move_in': {
        const { calendar, board, library, zone } = x.files;
        const parts = importParts('PC', zone, calendar || [], board, library || []);
        const files = Object.assign({ zone }, ...parts);
        result = reference(rule, { files, server: x.server });
        break;
      }
      default: continue; // Live replies have their own harness. Suggestions are generated on the server.
    }
    assert.deepEqual(result, expect, name);
    checked++;
  }
  assert.equal(checked, 54);
}

async function bindings() {
  const calls = [];
  const c = createPortalClient(async (cmd, args) => {
    if (cmd === 'portal_hello') return { offers };
    calls.push([cmd, args]);
    if (cmd === 'portal_tasks_change' && args.title === 'conflict') throw JSON.stringify(conflict);
    if (cmd === 'portal_projects' && !args.known) return { total: 2, items: [{ id: 'p' + args.offset, name: 'Garden' }] };
    if (cmd === 'portal_project_get' && !args.full) return { instructions: 'Use metres' };
    return args.known ? { stamp: args.known, unchanged: true } : {};
  });
  await c.hello();
  const methods = {
    'projects.list': 'projectList', 'projects.board': 'projectBoard', 'projects.get': 'projectFull',
    'projects.create': 'projectCreate', 'projects.update': 'projectUpdate', 'projects.delete': 'projectDelete',
    'projects.restore': 'projectRestore', 'projects.merge': 'projectMerge',
    'tasks.list': 'taskList', 'tasks.create': 'taskCreate', 'tasks.change': 'taskChange', 'tasks.delete': 'taskDelete',
    'calendar.list': 'calendarList', 'calendar.create': 'calendarCreate', 'calendar.change': 'calendarChange',
    'calendar.delete': 'calendarDelete', 'calendar.run': 'calendarRun', today: 'today',
    'library.list': 'libraryList', 'library.create': 'libraryCreate', 'library.change': 'libraryChange',
    'library.delete': 'libraryDelete', 'library.picture': 'libraryPicture', 'library.picture_set': 'libraryPictureSet',
    'work.undo': 'workUndo', 'work.import': 'workImport', 'decided.list': 'decidedList', 'decided.open': 'decidedOpen',
  };
  let count = 0;
  for (const { op, path, body } of routes.filter(x => methods[x.op])) {
    const url = new URL(path, 'http://example.invalid');
    const id = !op.startsWith('work.') && url.pathname.split('/')[2];
    const query = Object.fromEntries([...url.searchParams].map(([k, v]) =>
      [k, /^\d+$/.test(v) ? Number(v) : k === 'done' ? v === 'true' : v]));
    const args = { ...query, ...body, ...(id ? { id } : {}) };
    if (op === 'work.import') args.library = importParts(args.device, args.zone, [], null, body.library)[0].library;
    const method = c[methods[op]];
    if (op === 'calendar.run') await method(id, body.date, body.run_id);
    else if (op === 'work.undo') await method(body.change_id);
    else if (body?.saved) await c.librarySave(id, body.saved);
    else if (op === 'projects.merge') {
      await method(id, body.into);
      delete args.description; // Bob can send one text for both. The app keeps both texts.
    }
    else if (id) await method(id, body || undefined);
    else await method(args);
    const cmd = ({ 'projects.get': 'project_get', 'projects.list': 'projects' })[op] || op.replace('.', '_');
    assert.deepEqual(calls.pop(), ['portal_' + cmd, args], op);
    count++;
  }
  assert.equal(count, 40 + Number(routes.some(r => r.op === 'decided.open')));
  await c.decidedOpen({id:'question:q-12', known:stamp});
  assert.deepEqual(calls.pop(), ['portal_decided_open', {id:'question:q-12',known:stamp}]);
  await c.libraryPreview('app');
  assert.deepEqual(calls.pop(), ['portal_builder_preview_v2', { contract_version: 2, library_id: 'app' }]);
  // Every page of the list is read.
  assert.deepEqual((await c.projects()).items.map(p => [p.id, p.instructions]), [['p0', 'Use metres'], ['p1', 'Use metres']]);
  const bytes_b64 = Buffer.alloc(180 * 1024).toString('base64');
  await c.libraryPictureSet('app', { mime: 'image/png', sha256: 'a'.repeat(64), bytes_b64 });
  assert.equal(calls.pop()[1].bytes_b64, bytes_b64);
  assert.deepEqual(await c.projectFull('p', stamp), { stamp, unchanged: true });
  await assert.rejects(c.taskChange('x', { title: 'conflict' }), e => {
    for (const k of ['code', 'detail', 'fields', 'item']) assert.deepEqual(e[k], conflict[k]);
    return true;
  });
}

async function state() {
  const cache = storage();
  const store = new SharedWork(scope, cache);
  const calls = [];
  const tasks = answer('tasks.list').items;
  const calendar = answer('calendar.list');
  const client = {
    taskList: async q => {
      calls.push(q);
      const stamp = 'page' + q.offset;
      return q.known ? { stamp, unchanged: true } : page([tasks[q.offset]], { stamp, offset: q.offset, total: 2 });
    },
    calendarList: async q => {
      assert.equal(q.kind, 'entry');
      assert.equal(Date.parse(q.to) - Date.parse(q.from), 61 * 86400000);
      return q.known ? { stamp: q.known, unchanged: true } : calendar;
    },
    today: async q => q.known ? { stamp: q.known, unchanged: true } : answer('today'),
  };
  const read = ['tasks.list', 'calendar.list', 'today'];
  await store.connect(client, read, zone, now);
  assert.deepEqual(store.snapshot.tasks, tasks);
  const event = liveFrame(JSON.stringify({ event: 'work_changed', data: frames.find(x => x.frame.type === 'work_changed').frame }));
  await store.event(event, now + 1);
  assert.deepEqual(calls.slice(-2).map(x => x.known), ['page0', 'page1']);
  await store.event(event, now + 5000);
  assert.equal(calls.length, 4);
  await store.event(event, now + 5001);
  assert.equal(calls.length, 6);
  // Two quick changes of another device give one more read, not none.
  await store.event(event, now + 9990);
  await store.event(event, now + 9991);
  assert.equal(calls.length, 6);
  await new Promise(done => setTimeout(done, 60));
  assert.equal(calls.length, 8);
  await store.event(event, now + 14990); // Dropped by the disconnect below.
  calls.length = 6;
  await store.dayOrZoneChanged('America/New_York', now);
  assert.equal(calls.length, 8);
  store.disconnect();
  await store.event(event, now + 20000);
  await new Promise(done => setTimeout(done, 60));
  await assert.rejects(store.remove('task', task.id), /Reconnect/);
  assert.equal(calls.length, 8);
  await store.connect(client, read, zone, now);
  assert.equal(calls.length, 10);
  const offline = new SharedWork(scope, cache);
  assert.deepEqual(offline.snapshot.tasks, tasks);
  assert.deepEqual(new SharedWork({ ...scope, person: 'other' }, cache).snapshot.tasks, []);
  assert.deepEqual(new SharedWork({ ...scope, server: 'other' }, cache).snapshot.tasks, []);
  const ring = Date.parse(calendar.items.find(i => i.remind_at).remind_at);
  assert.equal(offline.remindersBetween(now, ring - 1).length, 0);
  assert.equal(offline.remindersBetween(now, ring).length, 1);
  assert.equal(offline.remindersBetween(ring - 1, ring + 1).length, 0);
  assert.equal(new SharedWork(scope, cache).remindersBetween(now, ring + 1000).length, 0);
  assert.equal(offline.minute(ring).tasks[1].state, 'open');
  assert.equal(offline.minute(ring + 86400000).tasks[1].state, 'late');
  assert.equal(offline.minute(ring).reminders.items.at(-1).state, 'past');
  assert.equal(taskState({ due: new Date(now).toISOString() }, zone, now), 'open');
  assert.equal(taskState({ due: new Date(now).toISOString() }, zone, now + 1), 'late');
  assert.equal(calls.length, 10);
  await assert.rejects(offline.createApp({ name: 'test' }), /Reconnect/);
  await assert.rejects(offline.change('task', task, { done: true }), /Reconnect/);
  await assert.rejects(offline.run('e', '2026-12-27'), /Reconnect/);
  const late = new SharedWork(scope, cache);
  let finish;
  const r = late.connect({ taskList: () => new Promise(resolve => { finish = resolve; }) }, ['tasks.list'], zone);
  late.disconnect();
  finish(page([]));
  await r;
  assert.deepEqual(late.snapshot.tasks, tasks);
}

// Re-read yesterday rather than resurrecting an occurrence from the old window.
async function catchUp() {
  const cache = storage();
  const store = new SharedWork(scope, cache);
  const base = answer('calendar.list').items.find(i => i.remind_at);
  const date = '2026-12-26';
  const timed = (id, date, time) => {
    const at = date+'T'+time+':00+07:00';
    return {...base, id, date, start:at, end:at, remind_at:at};
  };
  const daily = timed('daily', date, '08:00');
  const moved = timed('dentist', date, '09:00');
  let rows = [daily, moved, timed('removed', date, '08:00')];
  const client = { calendarList: async q => page(rows.filter(i=>i.date>=q.from&&i.date<=q.to),{...q, entries:{}}) };
  const after = Date.parse('2026-12-26T06:00:00+07:00');
  await store.connect(client, ['calendar.list'], zone, after);
  store.disconnect();
  rows = [daily, timed('daily','2026-12-27','08:00'), timed('dentist','2026-12-27','13:00')];
  await store.connect(client, ['calendar.list'], zone, now);
  assert.deepEqual(store.remindersBetween(after,now).map(x=>x.id),['daily','daily']);
  assert.deepEqual(new SharedWork(scope,cache).remindersBetween(after,now),[]);
  assert.deepEqual(store.remindersBetween(now,now+3*3600000).map(x=>x.id),['dentist']);
}

async function reminderChanges() {
  const store = new SharedWork(scope,storage());
  const day='2026-12-27', id='moved';
  let item={...answer('calendar.list').items[0],id,date:day,start:day+'T10:00:00+07:00',remind_at:day+'T10:00:00+07:00'};
  const client={calendarList:async q=>page([item],{...q,entries:{[id]:{remind:-540}}})};
  const refresh=()=>store.connect(client,['calendar.list'],zone,now);
  await refresh();
  assert.equal(store.remindersBetween(now-3600000,now).length,1);
  item.remind_at=day+'T03:00:00Z';
  await refresh();
  assert.equal(store.remindersBetween(now-3600000,now).length,0);
  item.start=item.remind_at=day+'T12:00:00+07:00';
  await refresh();
  assert.equal(store.remindersBetween(now,now+7200000).length,1);
  assert.equal(store.remindersBetween(now,now+7200000).length,0);
  item={...item,id:'all',start:day,remind_at:day+'T09:00:00+07:00'};
  await store.connect({calendarList:async q=>page([item],{...q,entries:{all:{remind:-540}}})},['calendar.list'],zone,now);
  const ny=Date.parse(day+'T09:00:00-05:00');
  assert.equal(store.remindersBetween(now,ny-1,'America/New_York').length,0);
  assert.equal(store.remindersBetween(now,ny,'America/New_York').length,1);
  assert.equal(store.remindersBetween(now,ny+36000000,'America/Los_Angeles').length,0);
}

async function independentLists() {
  const store=new SharedWork(scope,storage());
  let peak=0, active=0, broken=false;
  const read=async rows=>{
    peak=Math.max(peak,++active);
    await new Promise(done=>setTimeout(done,5));
    active--;
    return page(rows);
  };
  const client={taskList:()=>read([{id:broken?'new':'old'}]), libraryList:()=>read([]),projectList:()=>read([]),
    decidedList:async()=>{if(broken)throw Error('one list failed');return read([{id:'cached'}])}};
  const ops=['tasks.list','projects.board','library.list','decided.list'];
  await store.connect(client,ops,zone,now);
  broken=true;
  const first=store.show({},now);
  await assert.rejects(store.show({},now),/one list/);
  await first;
  assert.equal(peak,3);
  assert.equal(store.snapshot.tasks[0].id,'new');
  assert.equal(store.snapshot.decisions[0].id,'cached');
  assert(store.online);
}

async function repairMove() {
  const original='bob-action:'+JSON.stringify([crypto.randomUUID(),crypto.randomUUID(),0]);
  const files={calendar:[{id:'short'},{id:original}],moved:[{...scope,complete:true}]};
  const disk=async(op,{name,data})=>{
    if(op==='store_load')return JSON.stringify(files[name]??null);
    files[name]=JSON.parse(data);
  };
  const parts=[];
  const client={workImport:async part=>{parts.push(part);return {moved:{calendar:1,library:0,board:0},kept:[],skipped:[]}}};
  for(let i=0;i<2;i++)await workFiles(disk,scope).firstUse(client,['work.import'],'PC',zone);
  assert.equal(parts.length,1);
  assert.deepEqual(parts[0].calendar,[{id:await require('../src/portal/work-import.ts').shortId(original)}]);
  assert.equal(files.calendar[1].id,original);
}
async function sleepAndReconnect() {
  const cache = storage();
  const store = new SharedWork(scope, cache);
  const from = '2026-12-26', date = '2026-12-27';
  const entry = { ...answer('calendar.create').item, start: from, remind: -540, minutes: 0 };
  const item = { ...answer('calendar.list').items[0], id: entry.id, start: from, end: null, date: from, remind_at: from + 'T09:00:00+07:00' };
  let request;
  const client = {
    calendarList: async q => q.from === from ? page([item], { ...q, entries: { [entry.id]: entry } }) : page([], { ...q, entries: {} }),
    taskCreate: async args => {
      if (!request) {
        request = args;
        throw { code: 'transport_unavailable' };
      }
      throw { code: 'not_dispatched' };
    },
  };
  const ops = ['tasks.create', 'calendar.list'];
  await store.connect(client, ops, zone, now - 86400000);
  assert.equal(store.minute(now, 'America/New_York').reminders.items[0].remind_at, from + 'T09:00:00-05:00');
  const lost = store.createTask({ title: 'Once' });
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(store.online, false);
  const restored = { ...client, taskCreate: async args => {
    assert.deepEqual(args, request);
    return { item: { ...task, ...args }, change_id: 403 };
  }, taskList: async () => page([{ ...task, ...request }]) };
  await store.connect(restored, [...ops, 'tasks.list'], zone, now);
  assert.equal((await lost).item.id, request.id);
  assert.equal(store.snapshot.tasks.length, 1);
  assert.equal(store.snapshot.reminders.from, date);
  const offline = new SharedWork(scope, cache);
  assert.equal(offline.remindersBetween(Date.parse(from), now).length, 1);
  assert.equal(offline.remindersBetween(Date.parse(from), now).length, 0);
}

async function edits() {
  const cache = storage();
  const store = new SharedWork(scope, cache);
  let refuse;
  const client = {
    taskList: async () => page([task]),
    taskChange: () => new Promise((_, reject) => { refuse = reject; }),
  };
  await store.connect(client, ['tasks.list', 'tasks.create', 'tasks.change', 'tasks.delete', 'work.undo'], zone, now);
  const first = store.change('task', task, { done: true });
  assert.ok(store.snapshot.tasks[0].done_at);
  assert.equal(new SharedWork(scope, cache).snapshot.tasks[0].done_at, null);
  refuse({ code: 'invalid_args', detail: 'Check that day.', field: 'due' });
  await assert.rejects(first, { code: 'invalid_args', field: 'due' });
  assert.deepEqual(store.snapshot.tasks, [task]);
  const second = store.change('task', task, { title: 'Mine' });
  assert.equal(store.snapshot.tasks[0].title, 'Mine');
  refuse(conflict);
  const clash = await second;
  assert.equal(clash.mine.title, 'Mine');
  assert.deepEqual(clash.item, conflict.item);
  assert.deepEqual(store.snapshot.tasks, [conflict.item]);
  client.taskChange = async (id, patch) => {
    assert.deepEqual(patch, { title: 'Mine', revision: conflict.item.revision });
    return { item: { ...conflict.item, title: patch.title, revision: 58 }, change_id: 400 };
  };
  await clash['Use mine']();
  assert.equal(store.snapshot.tasks[0].title, 'Mine');
  assert.equal(store.changeId, 400);
  const attempts = [];
  client.taskCreate = async args => {
    attempts.push(args);
    if (attempts.length === 1) throw { code: 'timeout_no_reply' };
    return { item: { ...task, ...args }, change_id: 401 };
  };
  const create = store.createTask({ title: 'New' });
  assert.equal(store.snapshot.tasks.length, 2);
  await create;
  assert.match(attempts[0].id, /^[0-9a-f-]{36}$/);
  assert.deepEqual(attempts, [attempts[0], attempts[0]]);
  client.workUndo = async id => {
    assert.equal(id, 401);
    return { kind: 'task', item: null, left: [], change_id: 402 };
  };
  await store.undo();
  assert.equal(store.snapshot.tasks.length, 1);
  client.taskDelete = async () => { throw { code: 'not_found' }; };
  const deletion = store.remove('task', task.id);
  assert.equal(store.snapshot.tasks.length, 0);
  await assert.rejects(deletion, { code: 'not_found' });
  assert.equal(store.snapshot.tasks.length, 1);
  const cal = answer('calendar.list');
  const entry = cal.entries['cal-water'];
  const app = answer('library.list').items[0];
  const cards = answer('projects.list').items;
  Object.assign(client, {
    projectList: async () => page(cards), libraryList: async () => page([app]), calendarList: async () => cal,
    calendarChange: async () => { throw { code: 'invalid_args' }; },
    projectBoard: async () => { throw { code: 'invalid_args' }; },
    libraryChange: async () => { throw { code: 'invalid_args' }; },
  });
  await store.connect(client, ['calendar.list', 'calendar.change', 'projects.board', 'library.list', 'library.change'], zone, now);
  const a = store.change('calendar', entry, { title: 'New title' });
  const b = store.change('app', app, { name: 'New app' });
  const c = store.move(cards[0].id, { column: 'review', before_id: null });
  assert.equal(store.snapshot.projects[0].board_column, 'review');
  assert.equal(store.snapshot.library[0].name, 'New app');
  assert.equal(store.snapshot.reminders.items.find(i => i.id === entry.id).title, 'New title');
  await Promise.all([a,b,c].map(p => assert.rejects(p, { code: 'invalid_args' })));
  assert.deepEqual(store.snapshot.projects, cards);
  assert.deepEqual(store.snapshot.library, [app]);
  assert.deepEqual(store.snapshot.reminders, cal);
  const invalid = store.change('calendar', entry, { zone: 'Unknown/Zone' });
  assert.deepEqual(store.snapshot.reminders, cal);
  await assert.rejects(invalid, { code: 'invalid_args' });
  const archived = new SharedWork(scope, cache);
  await archived.show({ project: 'gone' });
  await archived.connect({ ...client, projectFull: async () => { throw { code: 'gateway_http_404' }; } },
    ['projects.get', 'tasks.list'], zone, now);
  assert.equal(archived.snapshot.project, undefined);
  assert.deepEqual(archived.snapshot.tasks, [task]);
}

async function files() {
  const local = { command: 'local-only', folder: 'folder-only', launches: 7, sketch_id: 'sketch-only' };
  const dir = fs.mkdtempSync(path.join(require('node:os').tmpdir(), 'pc-work-'));
  const file = name => path.join(dir, name + '.json');
  const invoke = async (op, { name, data }) => {
    if (op === 'store_load') return fs.existsSync(file(name)) ? fs.readFileSync(file(name), 'utf8') : 'null';
    assert.equal(op, 'store_save');
    fs.writeFileSync(file(name), data);
    return file(name);
  };
  try {
    const entries = Array.from({ length: 5 }, (_, i) => ({ ...newEntry('2026-12-31', 'agent'),
      title: 'Entry ' + i, notes: '字'.repeat(30000) }));
    const board = moveCard(EMPTY_BOARD, 'project', 'doing');
    const library = [{ ...newApp('Page'), ...local, project_id: 'p', launch: 'open_result' },
      { ...newApp('Tool'), ...local, summary: 'x'.repeat(120000) }, { ...newApp('Other'), summary: 'x'.repeat(120000) }];
    await createCalendarStore(invoke).save(entries);
    await createBoardStore(invoke).save(board);
    await createLibraryStore(invoke).saveApps(library);
    const originals = Object.fromEntries(['calendar', 'board', 'library'].map(k => [k, fs.readFileSync(file(k), 'utf8')]));
    const parts = importParts('PC', zone, entries, board, library);
    assert.equal(parts.length, 6);
    assert.equal(parts.filter(p => p.board).length, 1);
    assert.deepEqual(parts.flatMap(p => p.calendar || []), entries);
    assert.deepEqual(parts.at(-1).board, board);
    assert.equal(parts.flatMap(p => p.library || [])[0].command, true);
    for (const part of parts) {
      const raw = JSON.stringify(part);
      assert.ok(Buffer.byteLength(raw) <= 200 * 1024);
      assert.doesNotMatch(raw, /local-only|folder-only|sketch-only|launches/);
    }
    const first = workFiles(invoke, scope);
    const other = workFiles(invoke, { ...scope, person: 'person2' });
    const elsewhere = workFiles(invoke, { ...scope, server: 'server2' });
    assert.equal((await first.firstUse({}, [], 'PC', zone)).state, 'legacy');
    assert.equal(fs.existsSync(file('moved')), false);
    const moved = { calendar: 0, board: 0, library: 0 };
    let count, stop;
    const client = { workImport: async part => {
      assert.deepEqual(part, parts[count++ % parts.length]);
      if (stop === count) throw Error('interrupted');
      const kept = part.library?.some(x => x.id === library[0].id) ? [{ kind: 'app', id: library[0].id, same_as: 'server-id' }] : [];
      return { moved, kept, skipped: [] };
    } };
    const args = [client, ['work.import'], 'PC', zone];
    for (stop = 1; stop <= parts.length; stop++) {
      count = 0;
      await assert.rejects(first.firstUse(...args), /interrupted/);
      assert.equal((await other.firstUse(...args)).state, 'offer');
      assert.equal((await elsewhere.firstUse(...args)).state, 'offer');
      assert.equal(JSON.parse(fs.readFileSync(file('moved')))[0].complete, false);
      count = 0;
      const broken = workFiles(async (op, a) => {
        if (a.name === 'moved' && op === 'store_save' && JSON.parse(a.data)[0].complete) throw Error('power loss');
        return invoke(op, a);
      }, scope);
      const pause = stop;
      stop = 0;
      await assert.rejects(broken.firstUse(...args), /power loss/);
      stop = pause;
    }
    count = 0;
    stop = 0;
    assert.equal((await workFiles(invoke, scope).firstUse(...args)).state, 'moved');
    assert.equal((await first.firstUse(...args)).state, 'already');
    assert.equal((await first.moveHere(...args)).state, 'already');
    assert.equal(count, parts.length);
    assert.deepEqual((await first.library())['server-id'], local);
    assert.deepEqual((await first.library())[library[1].id], local);
    assert.equal((await first.library())[library[0].id], undefined);
    assert.deepEqual(await other.library(), {});
    assert.equal((await elsewhere.firstUse(...args)).state, 'offer');
    assert.equal((await other.moveHere(...args)).state, 'moved');
    assert.equal(count, 2 * parts.length);
    await first.saveLaunch('server-id', { ...local, launches: 10 });
    assert.equal((await first.library())['server-id'].launches, 10);
    assert.equal((await other.library())['server-id'].launches, 7);
    for (const [k, text] of Object.entries(originals)) assert.equal(fs.readFileSync(file(k), 'utf8'), text);
    for (const k of [...Object.keys(originals), 'moved', 'library-local']) {
      const before = fs.readFileSync(file(k), 'utf8');
      for (const invalid of ['{', '42']) {
        fs.writeFileSync(file(k), invalid);
        await assert.rejects(elsewhere.moveHere(...args), /could not be read/);
        assert.equal(fs.readFileSync(file(k), 'utf8'), invalid);
      }
      fs.writeFileSync(file(k), before);
    }
    assert.equal(count, 2 * parts.length);
    assert.throws(() => importParts('PC', zone, [{ notes: '字'.repeat(100000) }], null, []), /too large/);
  } finally {
    fs.rmSync(dir, { recursive: true });
  }
}

(async () => {
  await vectors();
  await bindings();
  await state();
  await sleepAndReconnect();
  await edits();
  await files();
  const regressions = await Promise.allSettled([catchUp(),reminderChanges(),independentLists(),repairMove()]);
  assert.deepEqual(regressions.map(r=>r.status === "rejected" ? r.reason.message : "passed"),Array(4).fill("passed"));
  console.log('Shared work passed 54 cases, bindings, refresh, offline, edits, reminders and file migration');
})().catch(e => { console.error(e); process.exitCode = 1; });
