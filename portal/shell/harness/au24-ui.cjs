const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { JSDOM } = require('jsdom');

const dom = new JSDOM('<div id="root"></div>', { url: 'http://localhost', pretendToBeVisual: true });
for (const name of ['window', 'document', 'HTMLElement', 'Event', 'CustomEvent', 'localStorage']) global[name] = dom.window[name];
global.IS_REACT_ACT_ENVIRONMENT = true;
global.requestAnimationFrame = callback => setTimeout(callback, 0);
HTMLElement.prototype.scrollIntoView = () => {};
const listeners = new Set();
const events = require.resolve('@tauri-apps/api/event');
require.cache[events] = { id: events, filename: events, loaded: true, exports: {
  listen: async (_, handler) => { listeners.add(handler); return () => listeners.delete(handler); },
} };
const React = require('react');
const { act } = React;
const { createRoot } = require('react-dom/client');
const PortalApp = require('../src/portal/PortalApp.tsx').default;
const { DEFAULT_APPEARANCE } = require('../src/portal/SettingsView.tsx');

const first = '00000000-0000-4000-8000-000000000001';
const other = '00000000-0000-4000-8000-000000000002';
const create = 'portal_conversation_new';
const list = 'portal_commands_list';
const run = 'portal_commands_run';
const send = 'portal_send';
const stop = 'portal_stop';
const model = { backend: 'openai_codex', model: 'gpt-first', label: 'GPT First', available: true, reason: null };
const otherModel = { backend: 'deepseek_v4_flash', model: 'flash', label: 'DeepSeek Flash', available: true, reason: null };
const faces = [{ id: 'assistant', name: 'Assistant' }, { id: 'planner', name: 'Planner' }];
const capability = { implemented: true, available: true, contract_versions: [1] };
const operations = Object.fromEntries([
  'commands.list', 'commands.run', 'chat.queued', 'conversations.preferences.get',
  'conversations.preferences.update', 'conversations.waking.get',
].map(op => [op, capability]));
const hello = { identity: { sub: 'au24', gateway: 'fixture', token_type: 'portal', faces: faces.map(face => face.id) },
  server: {}, gaps: [], operations };
const catalog = [
  ['new', [], '/new', 'start a conversation', 'Chatting', 'none', 'new_conversation'],
  ['stop', [], '/stop', 'stop the current reply', 'Chatting', 'none', 'stop'],
  ['agent', ['agents'], '/agent [id]', 'choose an agent', 'Chatting', 'optional'],
  ['model', [], '/model [number, name, or default]', 'show or choose the model for this conversation', 'Chatting', 'optional'],
  ['effort', ['reasoning'], '/effort [number, level, or default]', 'show or choose reasoning effort for this conversation', 'Chatting', 'optional'],
  ['help', ['commands'], '/help [command]', 'show these commands', 'Chatting', 'optional'],
  ['title', [], '/title [text]', 'show or set the title of this conversation', 'Chatting', 'optional'],
  ['retry', [], '/retry', 'send your last message again', 'Chatting', 'none'],
  ['sessions', ['conversations'], '/sessions [number]', 'list or open recent conversations', 'Runs', 'optional'],
  ['usage', [], '/usage', 'show turn and token counts for this conversation', 'Bob', 'none'],
  ['version', [], '/version', 'show the build, host, and Windows app connection', 'Bob', 'none'],
  ['platforms', [], '/platforms', 'show phone links and the Windows app connection', 'Bob', 'none'],
].map(([name, aliases, usage, description, group, takes_argument, action]) =>
  ({ name, aliases, usage, description, group, takes_argument, runs_on: action ? 'surface' : 'service', ...(action ? { action } : {}) }));

const answer = (reply, choices = [], action = null) => ({ handled: true, reply, choices, action });
let root, calls, sessions, effort, effective, listReply, runReply, queueSend;

function emit(event, data) {
  for (const listener of listeners) listener({ payload: JSON.stringify({ event, data }) });
}

function ownedReply({ text, conversation_id }) {
  switch (text) {
    case '/effort':
      return answer('The next turn will use gpt-first with its default reasoning effort.', [
        { label: 'low', command: '/effort low' }, { label: 'high', command: '/effort high' },
        { label: 'Default', command: '/effort default' },
      ]);
    case '/effort high':
    case '/reasoning high':
      effort = 'high';
      return answer('Reasoning effort for the next turn with gpt-first is high (pinned here).');
    case '/model flash':
      effective = otherModel;
      return answer('The next turn will use flash.');
    case '/title New name':
      sessions.set(conversation_id, { ...sessions.get(conversation_id), title: 'New name' });
      return answer('The title is now “New name”.');
    case '/sessions':
      return answer('1. New name — just now\n2. Weekend — 2 days ago');
    case '/sessions 2':
      return answer('Opening “Weekend”.', [], { type: 'open_conversation', conversation_id: other });
    case '/agent planner':
      return answer('Starting a conversation with Planner.', [], { type: 'new_conversation', agent: 'planner' });
    case '/retry':
      return answer('Sending your last message again.', [], { type: 'send', content: 'Make a shopping list.' });
    default: return answer('Bob build 0.99.2');
  }
}

async function invoke(cmd, args = {}) {
  calls.push({ cmd, args });
  switch (cmd) {
    case 'portal_connection_get': return { connection_configured: true };
    case 'portal_hello': return hello;
    case 'portal_reconnect': return { target: 'Bob', hello };
    case 'portal_catalog': return { faces, models: [model, otherModel], backends: [], capabilities: { actions: [], warnings: [] } };
    case 'portal_conversations': return { items: [...sessions.values()] };
    case 'portal_conversation_open': return { conversation: sessions.get(args.id), messages: [{
      id: 'prior-' + args.id, role: 'user', content: 'Make a shopping list.', created_at: sessions.get(args.id).created_at,
    }], has_more: false };
    case create: {
      const row = { ...args, id: 'new-' + count(create), created_at: new Date().toISOString() };
      sessions.set(row.id, row);
      return { conversation: row };
    }
    case list: return listReply();
    case run: return runReply(args);
    case 'portal_pins': return model;
    case 'portal_conversation_preferences_get': return { face_id: sessions.get(args.id).face_id,
      effective: { ...effective, source: 'conversation' }, choices: [model, otherModel],
      effort: { choices: ['low', 'high'], value: effort } };
    case 'portal_conversation_waking_get': return { waking: 'on', revision: 0, timers: [], limits: {}, pending_count: 0 };
    case send: {
      const request_id = 'send-' + count(send);
      if (queueSend) emit('queued', { request_id, conversation_id: args.conversation_id, code: 'turn_queued' });
      return { request_id, accepted: true };
    }
    case stop:
      emit('stopped', { request_id: 'send-' + count(send), conversation_id: args.conversation_id, code: 'stopped' });
      return { stopped: true };
    case 'portal_approvals':
    case 'portal_projects':
    case 'portal_runs_list': return { items: [] };
    case 'pc_poll': return { requests: [], outcomes: {} };
    case 'calendar_read': return [];
    case 'runtime_repair_status': return { repairable: true, observation: { state: 'healthy' } };
    default: throw new Error('Unexpected AU24 call ' + cmd);
  }
}

const flush = (fn = () => {}) => act(async () => { await fn(); await new Promise(resolve => setTimeout(resolve, 0)); });
const one = selector => document.querySelector(selector);
const all = (selector, scope = document) => [...scope.querySelectorAll(selector)];
const composer = () => one('#composer');
const menu = () => one('#slash-commands');
const notices = () => all('.slash-command-notice');
const lastNotice = () => notices().at(-1);
const sendButton = () => one('.composer-send button.primary');
const count = cmd => calls.filter(call => call.cmd === cmd).length;
const lastCall = cmd => calls.filter(call => call.cmd === cmd).at(-1)?.args;
const active = () => one('#slash-commands [aria-selected="true"]')?.querySelector('code').textContent;
const setValue = Object.getOwnPropertyDescriptor(dom.window.HTMLTextAreaElement.prototype, 'value').set;

function type(text) {
  return flush(() => {
    composer().focus();
    setValue.call(composer(), text);
    composer().dispatchEvent(new Event('input', { bubbles: true }));
  });
}

function key(value, options = {}) {
  const event = new dom.window.KeyboardEvent('keydown', { key: value, bubbles: true, cancelable: true, ...options });
  composer().dispatchEvent(event);
  return event.defaultPrevented;
}

async function open(title) {
  let row = all('.agent-sessions button').find(button => button.textContent.includes(title));
  if (!row) {
    for (const expander of all('.conversation-list .agent-expander[aria-expanded="false"]')) await flush(() => expander.click());
    row = all('.agent-sessions button').find(button => button.textContent.includes(title));
  }
  assert.ok(row, title);
  await flush(() => row.click());
}

async function mount({ experience = 'simple', listing = () => catalog, strict = false } = {}) {
  calls = [];
  effort = null;
  effective = model;
  listReply = listing;
  runReply = ownedReply;
  queueSend = false;
  const created_at = '2026-11-21T10:00:00Z';
  sessions = new Map([
    [first, { id: first, title: 'Kitchen plan', face_id: 'assistant', created_at }],
    [other, { id: other, title: 'Weekend', face_id: 'assistant', created_at }],
  ]);
  localStorage.clear();
  localStorage.setItem('bobportal.appearance', JSON.stringify({ ...DEFAULT_APPEARANCE, experience }));
  root = createRoot(one('#root'));
  const app = React.createElement(PortalApp, { invoke, profiles: null, onProfiles: () => {} });
  await flush(() => root.render(strict ? React.createElement(React.StrictMode, null, app) : app));
  await open('Kitchen plan');
}

async function command(text, click = false) {
  await type(text);
  await flush(() => { if (click) sendButton().click(); else key('Enter'); });
}

function dump(name, lines) {
  const text = lines.join('\n');
  console.log(`${name}\n${text}`);
  const directory = process.env.AU_DUMP_DIR;
  if (!directory) return;
  fs.mkdirSync(directory, { recursive: true });
  const copy = document.documentElement.cloneNode(true);
  const style = document.createElement('style');
  style.textContent = ['styles.css', 'workbench.css', 'portal/portal.css', 'portal/workspace.css']
    .map(file => fs.readFileSync(path.join(__dirname, '../src', file), 'utf8')).join('\n');
  copy.querySelector('head').append(style);
  if (composer()) copy.querySelector('#composer').textContent = composer().value;
  fs.writeFileSync(path.join(directory, name + '.html'), '<!doctype html>\n<meta charset="utf-8">\n' + copy.outerHTML);
  fs.writeFileSync(path.join(directory, name + '.txt'), text + '\n');
}

function dumpNotice(name) {
  const notice = lastNotice();
  dump(name, [...all('small, code, p, .slash-command-choices button', notice)].map(node => node.textContent.trim()));
}

async function menuAndOrdinaryText() {
  await mount({ strict: true });
  assert.equal(count(list), 1);
  await flush(() => one('.sidebar-head button').click());
  assert.equal(count(list), 1);
  assert.match(composer().placeholder, /Type \/ for commands\.$/);
  await type('/');
  assert.deepEqual(all('[role="group"]', menu()).map(node => node.getAttribute('aria-label')), ['Chatting', 'Runs', 'Bob']);
  dump('au24-menu', all('[role="group"]', menu()).flatMap(group => [
    group.getAttribute('aria-label'), ...all('button', group).map(row => `${row.querySelector('code').textContent} — ${row.querySelector('span').textContent}`),
  ]));
  assert.equal(active(), '/new');
  await flush(() => key('ArrowDown'));
  assert.equal(active(), '/stop');
  await flush(() => key('ArrowUp'));
  assert.equal(active(), '/new');
  await flush(() => key('Enter'));
  assert.equal(composer().value, '/new');
  assert.equal(count(create), 0);
  await type('/re');
  assert.equal(active(), '/effort [number, level, or default]');
  await flush(() => key('Tab'));
  assert.equal(composer().value, '/effort ');
  await type('/ersi');
  assert.equal(active(), '/version');
  await flush(() => menu().querySelector('button').click());
  assert.equal(composer().value, '/version');
  await type('/mo');
  await flush(() => key('Escape'));
  assert.equal(menu(), null);
  assert.equal(composer().value, '/mo');
  for (const text of ['look /effort', 'later\n/effort', '/eff\n', '/etc/hosts is odd']) {
    await type(text);
    assert.equal(menu(), null, text);
  }
  await flush(() => key('Enter'));
  assert.equal(lastCall(send).content, '/etc/hosts is odd');
  assert.equal(count(run), 0);
  await flush(() => emit('stopped', { request_id: 'send-1', conversation_id: first, code: 'stopped' }));
  await command('/unknown');
  assert.equal(lastCall(send).content, '/unknown');
  assert.equal(count(run), 0);
}

async function commandNoticesAndPreferences() {
  await mount();
  await command('/effort');
  assert.deepEqual(lastCall(run), { text: '/effort', conversation_id: first });
  assert.equal(composer().value, '');
  assert.equal(lastNotice().querySelector('details'), null);
  assert.equal(lastNotice().closest('.msg'), null);
  assert.deepEqual(all('button', lastNotice()).map(row => row.textContent), ['low', 'high', 'Default']);
  dumpNotice('au24-effort');
  await type('Keep this draft');
  await flush(() => all('button', lastNotice())[1].click());
  assert.equal(lastCall(run).text, '/effort high');
  assert.equal(one('#portal-chat-effort').value, 'high');
  assert.equal(composer().value, 'Keep this draft');
  assert.ok(all('button', notices()[0]).every(row => row.disabled));
  await command('/model flash');
  assert.match(one('#portal-chat-model').textContent, /DeepSeek Flash/);
  await command('/title New name', true);
  assert.match(lastNotice().textContent, /The title is now “New name”\./);
  assert.match(one('.conversation-header').textContent, /New name/);
  await command('/sessions');
  dumpNotice('au24-sessions');
  assert.equal(count(send), 0);
  await open('Weekend');
  assert.equal(notices().length, 0);
  await open('New name');
  assert.equal(notices().length, 5);
  assert.equal(count(list), 1);
  await flush(() => root.unmount());
  root = createRoot(one('#root'));
  await flush(() => root.render(React.createElement(PortalApp, { invoke, profiles: null, onProfiles: () => {} })));
  await open('New name');
  assert.equal(notices().length, 0);
}

async function actionsAndSurfaceControls() {
  await mount({ experience: 'pro' });
  await command('/sessions 2');
  assert.equal(lastCall('portal_conversation_open').id, other);
  await open('Kitchen plan');
  assert.match(lastNotice().querySelector('details pre').textContent, /type\s+open_conversation/);
  assert.equal(lastNotice().querySelector('details').open, false);
  await command('/new');
  assert.equal(lastCall(create).face_id, 'assistant');
  await command('/agent planner');
  assert.equal(lastCall(create).face_id, 'planner');
  await command('/new');
  assert.equal(lastCall(create).face_id, 'planner');
  assert.equal(count(run), 2);
  await open('Kitchen plan');
  await flush(() => emit('wake_turn', { conversation_id: first, request_id: 'wake', type: 'chunk', content: 'Background reply' }));
  queueSend = true;
  await command('/retry');
  assert.equal(lastCall(send).content, 'Make a shopping list.');
  assert.match(one('.queued-message').textContent, /Queued/);
  await command('/stop');
  assert.deepEqual(lastCall(stop), { conversation_id: first });
  assert.equal(count(run), 3);
  assert.equal(count(send), 1);
}

async function failuresAndReconnect() {
  await mount();
  runReply = () => { throw { code: 'conversation_not_found' }; };
  await command('/effort');
  assert.match(lastNotice().textContent, /This conversation is no longer available\./);
  assert.equal(composer().value, '/effort');
  runReply = () => { throw { code: 'transport_unavailable' }; };
  await command('/effort', true);
  assert.match(lastNotice().textContent, /Bob could not run that command\. Nothing changed\./);
  assert.equal(composer().value, '/effort');
  assert.equal(count(send), 0);
  await flush(() => emit('transport_fault', { code: 'transport_unavailable', detail: 'Fixture disconnected' }));
  const retry = one('[data-testid="link-reconnect"]');
  assert.ok(retry);
  listReply = () => { throw { code: 'operation_unavailable' }; };
  await flush(() => retry.click());
  assert.equal(count(list), 2);
  assert.equal(composer().value, '/effort');
  assert.doesNotMatch(composer().placeholder, /Type \//);
  await flush(() => key('Enter'));
  assert.equal(lastCall(send).content, '/effort');
  assert.equal(count(run), 2);
}

async function fallbackAndMalformedPayloads() {
  for (const [listing, prompt] of [
    [() => { throw { code: 'operation_unavailable' }; }, '/effort'],
    [() => { throw { code: 'transport_unavailable' }; }, 'Normal send after an unreachable list'],
    [() => [catalog[0], { name: 'effort', aliases: {} }], 'Normal send after malformed list'],
  ]) {
    await mount({ listing });
    await type('/');
    assert.equal(menu(), null);
    assert.doesNotMatch(composer().placeholder, /Type \//);
    await command(prompt);
    assert.equal(lastCall(send).content, prompt);
    assert.equal(count(run), 0);
    await flush(() => root.unmount());
    root = null;
  }
  await mount();
  runReply = () => answer('Malformed action.', [], { type: 'send', content: [] });
  await command('/effort');
  assert.match(lastNotice().textContent, /Bob could not run that command/);
  assert.equal(composer().value, '/effort');
  assert.equal(count(send), 0);
  await command('Normal send after malformed answer');
  assert.equal(lastCall(send).content, 'Normal send after malformed answer');
}

async function imeDraftAndDoubleEnter() {
  await mount();
  await type('/eff');
  await flush(() => {
    composer().dispatchEvent(new dom.window.CompositionEvent('compositionstart', { bubbles: true }));
    assert.equal(key('Enter'), false);
    assert.equal(key('ArrowDown'), false);
    composer().dispatchEvent(new dom.window.CompositionEvent('compositionend', { bubbles: true }));
    assert.equal(key('Enter', { isComposing: true }), false);
    assert.equal(key('Enter', { shiftKey: true }), false);
  });
  assert.equal(composer().value, '/eff');
  assert.equal(count(run), 0);
  let finish;
  runReply = () => new Promise(resolve => { finish = resolve; });
  await type('/reasoning high');
  await flush(() => { key('Enter'); key('Enter'); });
  assert.equal(count(run), 1);
  assert.equal(composer().value, '/reasoning high');
  assert.equal(sendButton().disabled, true);
  await type('A newer draft');
  await flush(() => finish(answer('High')));
  assert.equal(composer().value, 'A newer draft');
  runReply = ownedReply;
  for (let index = 0; index < 21; index++) await command('/version');
  assert.equal(notices().length, 20);
  assert.ok(notices().every(notice => notice.querySelector('code').textContent === '/version'));
}

(async () => {
  for (const test of [menuAndOrdinaryText, commandNoticesAndPreferences, actionsAndSurfaceControls, failuresAndReconnect,
    fallbackAndMalformedPayloads, imeDraftAndDoubleEnter]) {
    try {
      await test();
      console.log('AU24 ' + test.name + ' PASS');
    } finally {
      if (root) await flush(() => root.unmount());
      root = null;
    }
  }
})().catch(error => { console.error(error); process.exitCode = 1; }).finally(() => dom.window.close());
