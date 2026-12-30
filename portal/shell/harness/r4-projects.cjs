'use strict';
const assert = require('node:assert/strict');
const { JSDOM } = require('jsdom');
const dom = new JSDOM('<div id="root" class="portal"></div>', { url: 'http://localhost' });
for (const key of ['window', 'document', 'HTMLElement', 'Event', 'MouseEvent', 'KeyboardEvent', 'CustomEvent', 'localStorage'])
  global[key] = dom.window[key];
global.IS_REACT_ACT_ENVIRONMENT = true;
const React = require('react'), { act } = React, { createRoot } = require('react-dom/client');
const { createPortalClient } = require('../src/portal/portal-client.ts');
const { WorkDesk } = require('../src/portal/work-desk.ts');
const { ProjectsBoard } = require('../src/portal/ProjectsBoard.tsx');
const { WorkNotice } = require('../src/portal/WorkControls.tsx');
const { routes } = require('../../work-shared/examples.json');
const root = createRoot(document.getElementById('root'));
const $ = (s) => document.querySelector(s), $$ = (s) => [...document.querySelectorAll(s)];
const button = (name) => $$('button').find((b) => b.textContent.trim() === name);
const card = (name) => $$('.board-card').find((c) => c.querySelector('strong').textContent === name);
const flush = (fn) => act(async () => { await fn?.(); await new Promise((r) => setTimeout(r, 15)); });
const choose = (select, value) => flush(() => {
  Object.getOwnPropertyDescriptor(window.HTMLSelectElement.prototype, 'value').set.call(select, value);
  select.dispatchEvent(new Event('change', { bubbles: true }));
});

const example = routes.find((r) => r.op === 'projects.list').answer.items[0];
const { priority: _, ...older } = example;
const row = (id, name, extra) => ({ ...older, id, name, description: name + ' text', board_column: 'planned',
  activity: null, due: null, next_task: null, ...extra });
function server(newer) {
  const priority = (value) => newer ? { priority: value } : {};
  const calls = [], past = new Map();
  let seq = 0;
  const api = {
    calls, busy: false, archived: [],
    projects: [row('a', 'Garden', { board_position: 1, ...priority('low') }), row('b', 'Glue', { board_position: 2, ...priority(null) }),
      row('c', 'Shelves', { board_position: 3, ...priority('high') })],
    offers: ['projects.list', 'projects.board', 'projects.get', 'projects.update', 'projects.delete', 'projects.restore', 'work.undo',
      ...(newer ? ['projects.merge'] : [])],
    async invoke(cmd, args = {}) {
      calls.push([cmd, args]);
      const find = () => api.projects.find((p) => p.id === args.id);
      const keep = () => { past.set(++seq, structuredClone([api.projects, api.archived])); return seq; };
      switch (cmd) {
        case 'portal_hello': return { offers: api.offers };
        case 'portal_projects': {
          const items = args.archived ? api.archived : api.projects;
          return { items: structuredClone(items), offset: 0, limit: 100, total: items.length, stamp: 's' + seq };
        }
        case 'portal_project_get':
          return { ...structuredClone(find()), instructions: '', app: args.id === 'c' ? { id: 'shelf', name: 'Shelf page', opens: 'anywhere' } : null, task_items: [], chats: [], files: null, stamp: 'p' };
        case 'portal_projects_update': {
          const change_id = keep();
          Object.assign(find(), args);
          return { project: { ...find(), change_id } };
        }
        case 'portal_projects_merge': {
          if (api.busy) throw JSON.stringify({ code: 'busy', detail: 'Work in Glue is not finished. Stop it or let it finish, then try again.' });
          const change_id = keep(), into = api.projects.find((p) => p.id === args.into);
          api.archived.push({ ...find(), is_archived: true });
          api.projects = api.projects.filter((p) => p.id !== args.id);
          return { item: into, change_id, note: 'The files of Glue stay in its own folder, with the archived project.' };
        }
        case 'portal_work_undo': {
          [api.projects, api.archived] = past.get(args.change_id);
          return { kind: 'project', item: api.projects[0], left: [], change_id: ++seq };
        }
      }
      throw Error(cmd);
    },
  };
  return api;
}
let assigned = 0;
async function open(newer) {
  const api = server(newer), client = createPortalClient(api.invoke);
  await client.hello();
  const desk = new WorkDesk(client, async () => { throw Error('Nothing to move in.'); }, { server: 's' + newer, person: 'sam' }, api.offers);
  function Page() {
    const [, render] = React.useReducer((n) => n + 1, 0);
    React.useEffect(() => desk.subscribe(render), []);
    return React.createElement(React.Fragment, null, React.createElement(WorkNotice, { desk, active: true, today() {} }),
      React.createElement(ProjectsBoard, { client, desk, offers: api.offers, store: {}, conversations: [], openConversationId: null,
        onPickUp() {}, onAskPm: (text) => { api.asked = text; }, onOpenSession() {}, onAssigned: () => { assigned++; } }));
  }
  await flush(() => root.render(React.createElement(Page, { key: String(newer) })));
  await flush(() => desk.connect());
  return api;
}
const writes = (api) => api.calls.filter(([cmd]) => /update|merge|undo|board/.test(cmd));

(async () => {
  // An older server: no word about priority, no merge and nothing empty.
  let api = await open(false);
  await flush(() => card('Garden').querySelector('.card-main').click());
  assert.ok(button('Archive project'));
  assert.ok(!$('select.priority') && !button('Merge into…'));
  assert.doesNotMatch(document.body.textContent, /priority/i);

  api = await open(true);
  const shown = (name) => card(name).querySelector('select.priority').selectedOptions[0].textContent;
  assert.deepEqual(['Garden', 'Glue', 'Shelves'].map(shown), ['Low priority', 'No priority', 'High priority']);
  // Within a column the owner's own order stays.
  assert.deepEqual($$('.board-card strong').map((e) => e.textContent), ['Garden', 'Glue', 'Shelves']);
  await choose(card('Garden').querySelector('select.priority'), 'medium');
  assert.deepEqual(writes(api), [['portal_projects_update', { id: 'a', priority: 'medium' }]]);
  assert.equal(shown('Garden'), 'Medium priority');
  assert.match($('.work-note').textContent, /Set Garden to medium priority\./);
  await flush(() => button('Undo').click());
  assert.equal(shown('Garden'), 'Low priority');
  await choose(card('Garden').querySelector('select.priority'), '');
  assert.deepEqual(writes(api).at(-1)[1], { id: 'a', priority: null });
  assert.match($('.work-note').textContent, /Set Garden to no priority\./);
  await choose(card('Garden').querySelector('select.priority'), 'medium');

  const heading = () => $$('th button').find((b) => b.textContent.startsWith('Priority'));
  const names = () => $$('tbody strong').map((e) => e.textContent);
  await flush(() => button('List').click());
  await flush(() => heading().click());
  assert.deepEqual(names(), ['Shelves', 'Garden', 'Glue']);
  await flush(() => heading().click());
  assert.deepEqual(names(), ['Glue', 'Garden', 'Shelves']);
  await flush(() => button('Board').click());
  await flush(() => button('Ask the project manager…').click());
  assert.match(api.asked, /- Garden \(medium priority\): Garden text\n- Glue: Glue text/);

  // Nothing is sent before a project is chosen. A refusal says why and keeps the choice.
  await flush(() => card('Glue').querySelector('.card-main').click());
  assert.equal($('.board-detail select.priority').value, '');
  await flush(() => button('Merge into…').click());
  assert.ok(button('Merge').disabled);
  assert.deepEqual([...$('#board-merge').options].map((o) => o.textContent), ['Choose a project', 'Garden', 'Shelves']);
  assert.equal($('.board-merge p').textContent, 'Its chats, tasks, calendar entries and apps move there, and its text is added ' +
    'to that project’s. Glue is then archived. You can undo this right after, or ask Bob to undo it later.');
  // Library cards that open a page of the project stay with it.
  await flush(() => card('Shelves').querySelector('.card-main').click());
  await flush(() => button('Merge into…').click());
  assert.match($('.board-merge p').textContent, /^Its chats, tasks and calendar entries move there.*Its Library cards open a page there, so they stay too\. Shelves is/);
  await flush(() => card('Glue').querySelector('.card-main').click());
  await flush(() => button('Merge into…').click());
  await choose($('#board-merge'), 'a');
  api.busy = true;
  await flush(() => button('Merge').click());
  assert.match($('.work-note').textContent, /Work in Glue is not finished/);
  assert.equal($('#board-merge').value, 'a');
  api.busy = false;
  await flush(() => button('Merge').click());
  await flush();
  assert.deepEqual(writes(api).at(-1), ['portal_projects_merge', { id: 'b', into: 'a' }]);
  assert.ok(!card('Glue') && !$('.board-merge'));
  assert.equal($('.board-detail h3').textContent, 'Garden');
  assert.match($('.work-note').textContent, /Merged Glue into Garden\. The files of Glue stay in its own folder/);
  assert.match($('.project-options').textContent, /Archived projects.*Glue/);
  assert.equal(assigned, 1);
  await flush(() => button('Undo').click());
  await flush();
  assert.ok(card('Glue'));
  assert.doesNotMatch($('.project-options').textContent, /Archived projects/);
  assert.equal(assigned, 2, 'the chats are read again');
  await flush(() => root.unmount());
  console.log('Projects passed: priority on cards, page and list, undo, merge, older server');
  process.exit(0);
})().catch((e) => { console.error(e); process.exit(1); });
