const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { JSDOM } = require('jsdom');

const dom = new JSDOM('<div id="root"></div>', { url: 'http://localhost', pretendToBeVisual: true });
for (const name of ['window', 'document', 'HTMLElement', 'Event', 'localStorage']) global[name] = dom.window[name];
global.IS_REACT_ACT_ENVIRONMENT = true;
global.requestAnimationFrame = callback => setTimeout(callback, 0);
HTMLElement.prototype.scrollIntoView = () => {};
let hidden = false;
Object.defineProperty(document, 'hidden', { get: () => hidden });
const intervals = new Map();
const realInterval = window.setInterval.bind(window);
const realClear = window.clearInterval.bind(window);
window.setInterval = (callback, delay, ...args) => {
  const timer = realInterval(callback, delay, ...args);
  if (delay === 5000) intervals.set(timer, callback);
  return timer;
};
window.clearInterval = timer => { intervals.delete(timer); realClear(timer); };

const listeners = new Set();
const events = require.resolve('@tauri-apps/api/event');
require.cache[events] = { id: events, filename: events, loaded: true, exports: {
  listen: async (_, handler) => { listeners.add(handler); return () => listeners.delete(handler); },
} };
const React = require('react');
const { act } = React;
const { createRoot } = require('react-dom/client');
const PortalApp = require('../src/portal/PortalApp.tsx').default;
const { looks } = require('../src/portal/look/store.ts');

const first = 'main-conversation', other = 'other-conversation';
const get = 'portal_conversation_waking_get';
const update = 'portal_conversation_waking_update';
const cancel = 'portal_conversation_timer_cancel';
const capability = { implemented: true, available: true, contract_versions: [1] };
const wakingOps = {
  'conversations.waking.get': capability,
  'conversations.waking.update': capability,
  'conversations.waking.timer.cancel': capability,
};
const assistant = { id: 'assistant', name: 'Assistant' };
const model = { backend: 'openai_codex', model: 'gpt-6.1-sol', available: true };
const limits = { autonomous_turns_per_owner_epoch: 200, autonomous_turns_per_hour: 60 };
const ordinary = { waking: 'on', revision: 0, pause_reason: null, timers: [], limits, pending_count: 0, last_wake: null };
let calls, sessions, history, waking, conflict, root, advertised, owner, sendHook, clock;

function reset() {
  localStorage.clear();
  hidden = false;
  owner = 'au23-owner';
  clock = Date.now() + 1000;
  const old = new Date(clock - 86_400_000).toISOString();
  sessions = new Map([
    [first, { id: first, title: 'Build chat', face_id: 'assistant', created_at: old, updated_at: old }],
    [other, { id: other, title: 'Other chat', face_id: 'assistant', created_at: old, updated_at: old }],
  ]);
  history = new Map([[first, [{ id: 'first-prompt', role: 'user', content: 'Please keep me posted.', created_at: old }]], [other, []]]);
  waking = new Map();
  advertised = { ...wakingOps, 'chat.queued': capability };
  calls = [];
  conflict = null;
  sendHook = null;
}

function save(id, ...messages) {
  for (const message of messages) {
    message.created_at = new Date(++clock).toISOString();
    history.get(id).push(message);
  }
  const latest = messages[messages.length - 1];
  sessions.set(id, { ...sessions.get(id), updated_at: latest.created_at, last_message_preview: latest.content.slice(0, 120) });
}

async function invoke(cmd, args = {}) {
  calls.push({ cmd, args });
  switch (cmd) {
    case 'portal_connection_get': return { connection_configured: true };
    case 'portal_hello': return { identity: { sub: owner, gateway: 'fixture', token_type: 'portal', faces: ['assistant'] },
      server: {}, gaps: [], operations: advertised };
    case 'portal_catalog': return { faces: [assistant], models: [model], backends: [], capabilities: { actions: [], warnings: [] } };
    case 'portal_conversations': return { items: [...sessions.values()].sort((a, b) => b.updated_at.localeCompare(a.updated_at)) };
    case 'portal_conversation_open': return { conversation: sessions.get(args.id), messages: [...history.get(args.id)], has_more: false };
    case 'portal_pins': return model;
    case 'portal_approvals':
    case 'portal_projects':
    case 'portal_runs_list': return { items: [] };
    case 'pc_poll': return { requests: [], outcomes: {} };
    case 'calendar_read': return [];
    case 'runtime_repair_status': return { repairable: true, observation: { state: 'healthy' } };
    case get: return waking.get(args.id) ?? ordinary;
    case update: {
      if (conflict) {
        waking.set(args.id, conflict);
        conflict = null;
        throw { code: 'gateway_http_409', detail: 'Waking changed.' };
      }
      const previous = waking.get(args.id) ?? ordinary;
      const off = args.waking === 'off';
      const value = { ...previous, waking: args.waking, revision: previous.revision + 1,
        pause_reason: off ? 'manual_stop' : null, timers: previous.timers.map(timer => ({ ...timer, state: off ? 'paused' : 'scheduled' })) };
      waking.set(args.id, value);
      return value;
    }
    case cancel: {
      const previous = waking.get(args.id);
      waking.set(args.id, { ...previous, timers: previous.timers.filter(timer => timer.timer_id !== args.timer_id) });
      return { state: 'cancelled' };
    }
    case 'portal_send': {
      const request_id = 'own-' + calls.filter(call => call.cmd === cmd).length;
      sendHook?.(request_id, args);
      return { request_id, accepted: true };
    }
    case 'portal_stop':
      wakeFrame(args.conversation_id, 'stop-wake', 'stopped', { code: 'stopped' });
      return { stopped: true, code: 'stop_requested' };
    default: throw new Error('Unexpected AU23 call ' + cmd);
  }
}

function emit(event, data) {
  for (const handler of listeners) handler({ payload: JSON.stringify({ event, data }) });
}
function wakeFrame(conversation_id, request_id, type, data = {}) {
  emit('wake_turn', { type, conversation_id, request_id, turn_origin: 'wake', ...data });
}
function ownFrame(conversation_id, request_id, type, data = {}) {
  emit(type, { conversation_id, request_id, ...data });
}
function savedWake(id, request_id, kind, content, note) {
  const refs = [{ kind, source_id: 'source-' + request_id, event_id: 'event-' + request_id, refs: {} }];
  const message_id = 'message-' + request_id;
  save(id,
    { id: 'note-' + request_id, role: 'system', content: JSON.stringify({ events: [{ ...note, source: { id: refs[0].source_id } }], remaining: 0 }),
      metadata: JSON.stringify({ kind: 'wake_note', request_id, turn_origin: 'wake', wake_references: refs }) },
    { id: message_id, role: 'assistant', content, metadata: JSON.stringify({ request_id, turn_origin: 'wake', wake_references: refs }) });
  return { message_id, wake_references: refs };
}

const flush = (run = () => {}) => act(async () => { await run(); await new Promise(resolve => setTimeout(resolve, 0)); });
const qa = (selector, scope = document) => [...scope.querySelectorAll(selector)];
const button = (label, scope = document) => qa('button', scope).find(node => node.textContent.trim() === label || node.getAttribute('aria-label') === label);
const one = selector => document.querySelector(selector);
const compose = () => one('#composer');
const transcript = () => one('.transcript');
const timers = () => one('.waking-timers');
const reads = cmd => calls.filter(call => call.cmd === cmd).length;
const sessionRow = title => qa('.agent-sessions button').find(node => node.textContent.includes(title));
const hasDot = title => !!sessionRow(title)?.querySelector('.conversation-dot');
const messagesWith = text => qa('article.msg.assistant', transcript()).filter(node => node.textContent.includes(text));
const focus = () => flush(() => window.dispatchEvent(new Event('focus')));
const tick = () => flush(() => [...intervals.values()].forEach(callback => callback()));
const visibility = next => flush(() => { hidden = next; document.dispatchEvent(new Event('visibilitychange')); });

async function open(title) {
  const expander = one('.agent-expander');
  if (expander?.getAttribute('aria-expanded') === 'false') await flush(() => expander.click());
  const row = sessionRow(title);
  assert.ok(row, title);
  await flush(() => row.click());
}

async function mount(experience = 'simple', title) {
  root = createRoot(document.getElementById('root'));
  await flush(() => root.render(React.createElement(PortalApp, { invoke, profiles: null, onProfiles: () => {} })));
  await flush(() => one('.portal-rail [data-id="agents"]').click());
  await flush(() => looks.change({ detail: experience }));
  if (title) await open(title);
}
async function unmount() {
  if (root) await flush(() => root.unmount());
  root = null;
}

function dump(name) {
  if (!process.env.AU_DUMP_DIR) return;
  const copy = document.documentElement.cloneNode(true);
  const style = document.createElement('style');
  style.textContent = fs.readFileSync(path.join(__dirname, '../src/portal/portal.css'), 'utf8');
  copy.querySelector('head').appendChild(style);
  fs.mkdirSync(process.env.AU_DUMP_DIR, { recursive: true });
  fs.writeFileSync(path.join(process.env.AU_DUMP_DIR, name + '.html'), '<!doctype html>\n<meta charset="utf-8">\n' + copy.outerHTML);
}

async function type(text, caret = text.length) {
  await flush(() => {
    compose().focus();
    Object.getOwnPropertyDescriptor(window.HTMLTextAreaElement.prototype, 'value').set.call(compose(), text);
    compose().dispatchEvent(new Event('input', { bubbles: true }));
    compose().setSelectionRange(caret, caret);
  });
}

async function testDelivery() {
  reset();
  await mount('simple', 'Build chat');
  assert.equal(timers(), null);
  assert.equal(reads(get), 1);
  assert.equal(intervals.size, 1);
  const scrollbox = transcript();
  Object.defineProperties(scrollbox, { scrollHeight: { value: 1000 }, clientHeight: { value: 200 } });
  const draft = '  Draft\nKeep ☕ exactly  ';
  await type(draft, 7);
  scrollbox.scrollTop = 800;
  await flush(() => scrollbox.dispatchEvent(new Event('scroll')));
  await flush(() => wakeFrame(first, 'build-timer', 'chunk', { content: 'The build ' }));
  assert.match(one('.wake-stream').textContent, /The build/);
  assert.equal(scrollbox.scrollTop, 1000, 'follow an arrival at the bottom');
  scrollbox.dispatchEvent(new window.WheelEvent('wheel',{bubbles:true,deltaY:-40}));
  scrollbox.scrollTop = 760;
  await flush(() => scrollbox.dispatchEvent(new Event('scroll')));
  await flush(() => wakeFrame(first, 'build-timer', 'chunk', { content: 'passed.' }));
  assert.equal(scrollbox.scrollTop, 760, 'leave a reader’s scroll position alone even near the bottom');
  const note = { kind: 'timer_due', agent_note: 'Check the build.', late: true,
    scheduled_at: '2026-11-22T17:32:37Z', observed_at: '2026-11-22T17:34:37Z' };
  const completion = savedWake(first, 'build-timer', 'timer', 'The build passed.', note);
  await flush(() => wakeFrame(first, 'build-timer', 'message_complete', completion));
  assert.equal(one('.wake-stream'), null);
  assert.equal(messagesWith('The build passed.').length, 1);
  assert.match(one('.wake-reason').textContent, /^Bob came back on a timer · “Check the build\.” · late \(planned for /);
  assert.equal(one('.wake-reason details'), null);
  assert.equal(one('.msg.system'), null);
  assert.equal(transcript().textContent.includes('agent_note'), false);
  assert.equal(compose().value, draft);
  assert.equal(document.activeElement, compose());
  assert.equal(compose().selectionStart, 7);
  assert.equal(compose().selectionEnd, 7);
  assert.equal(scrollbox.scrollTop, 760);
  assert.equal(reads('portal_send'), 0);
  assert.equal(reads(get), 2, 'refresh timers at live completion');
  await flush(() => wakeFrame(first, 'build-timer', 'message_complete', completion));
  await open('Build chat');
  assert.equal(messagesWith('The build passed.').length, 1, 'transcript reread and repeated completion deduplicate');
  dump('au23-wake-reply');
  console.log('AU23 live wake reply: ' + one('.wake-reason').textContent + '\n' + messagesWith('The build passed.')[0].querySelector('.content')?.textContent);

  await flush(() => wakeFrame(other, 'run-changed', 'chunk', { content: 'The workflow shipped.' }));
  assert.equal(messagesWith('The workflow shipped.').length, 0);
  assert.equal(hasDot('Other chat'), false);
  const remote = savedWake(other, 'run-changed', 'workflow', 'The workflow shipped.', { kind: 'workflow', run_name: 'Release check' });
  await flush(() => wakeFrame(other, 'run-changed', 'message_complete', remote));
  assert.equal(messagesWith('The workflow shipped.').length, 0);
  assert.equal(hasDot('Other chat'), true);
  assert.equal(sessionRow('Other chat').querySelector('.conversation-preview').textContent, 'The workflow shipped.');
  dump('au23-conversation-dot');
  console.log('AU23 closed list row: ● Other chat\n' + sessionRow('Other chat').querySelector('.conversation-preview').textContent);
  await unmount();
  await mount('pro');
  const expander = one('.agent-expander');
  if (expander.getAttribute('aria-expanded') === 'false') await flush(() => expander.click());
  assert.equal(hasDot('Other chat'), true, 'owner mark survives a remount');
  await open('Other chat');
  assert.equal(hasDot('Other chat'), false);
  assert.equal(one('.wake-stream'), null);
  assert.match(one('.wake-reason').textContent, /^Bob came back because the run changed · Release check/);
  await open('Build chat');
  const details = one('.wake-reason details');
  assert.equal(details.querySelector('summary').textContent, 'Details');
  assert.equal(details.open, false);
  await flush(() => { details.open = true; });
  assert.deepEqual(qa('th', details).map(node => node.textContent), ['Kind', 'Source', 'Planned', 'Observed', 'Late']);
  assert.equal(one('.msg.system'), null);

  await visibility(true);
  savedWake(first, 'while-away', 'future-source', 'Here is the missed update.', { kind: 'future-source' });
  const before = reads('portal_conversations');
  await tick();
  assert.equal(reads('portal_conversations'), before);
  assert.equal(messagesWith('Here is the missed update.').length, 0);
  await visibility(false);
  assert.equal(messagesWith('Here is the missed update.').length, 1);
  assert.match(messagesWith('Here is the missed update.')[0].textContent, /Bob came back by itself/);
  await tick();
  assert.equal(messagesWith('Here is the missed update.').length, 1);
  assert.equal(one('.msg.system'), null);
  await open('Other chat');
  assert.equal(hasDot('Build chat'), false, 'visible read advances the seen watermark');

  await unmount();
  owner = 'other-owner';
  await mount('simple', 'Build chat');
  assert.ok(Object.keys(localStorage).some(key => key.startsWith('bob:conversation-seen:v1:') && key.includes('other-owner')));
  console.log('AU23 delivery: live and saved, deduplication, other conversation, draft and caret, scroll, reasons, Pro details, hidden/focus reconciliation and scoped seen marks PASS');
}

async function testQueueAndStop() {
  reset();
  await mount('simple', 'Build chat');
  await flush(() => wakeFrame(first, 'busy-wake', 'chunk', { content: 'Wake in progress' }));
  sendHook = request => ownFrame(first, request, 'queued', { code: 'turn_queued' });
  await type('A queued question');
  assert.equal(button('Send').disabled, false);
  await flush(() => button('Send').click());
  assert.match(one('.queued-message').textContent, /Queued\. Bob is finishing something/);
  const wake = savedWake(first, 'busy-wake', 'timer', 'Wake in progress. Done.', { kind: 'timer_due' });
  await flush(() => wakeFrame(first, 'busy-wake', 'message_complete', wake));
  await open('Other chat');
  save(first, { id: 'own-prompt', role: 'user', content: 'A queued question', metadata: { request_id: 'own-1' } },
    { id: 'own-answer', role: 'assistant', content: 'Reply to your question.', metadata: { request_id: 'own-1', turn_origin: 'owner' } });
  await flush(() => {
    ownFrame(first, 'own-1', 'chunk', { content: 'Reply to your question.' });
    ownFrame(first, 'own-1', 'complete', { message_id: 'own-answer' });
  });
  assert.equal(hasDot('Build chat'), false, 'my own turn finishing elsewhere stays seen');
  await open('Build chat');
  assert.equal(messagesWith('Reply to your question.').length, 1);
  const before = reads(get);
  sendHook = null;
  await type('One more question');
  await flush(() => button('Send').click());
  save(first, { id: 'second-prompt', role: 'user', content: 'One more question', metadata: { request_id: 'own-2' } },
    { id: 'second-answer', role: 'assistant', content: 'Second reply.', metadata: { request_id: 'own-2' } });
  await flush(() => {
    ownFrame(first, 'own-2', 'chunk', { content: 'Second reply.' });
    ownFrame(first, 'own-2', 'complete', { message_id: 'second-answer' });
  });
  assert.equal(reads(get), before + 1, 'an owner turn refreshes waking');
  await flush(() => wakeFrame(first, 'stop-wake', 'chunk', { content: 'This should stop.' }));
  await flush(() => button('Stop').click());
  assert.deepEqual(calls.find(call => call.cmd === 'portal_stop').args, { conversation_id: first });
  assert.equal(one('.wake-stream'), null);
  assert.equal(messagesWith('This should stop.').length, 0);
  assert.match(document.body.textContent, /Wake reply stopped\./);
  console.log('AU23 queue and stop: AU22 mark during wake, owner reply stays seen, owner refresh, scoped Stop PASS');
}

async function testTimers() {
  reset();
  await mount('simple', 'Build chat');
  assert.equal(timers(), null);
  const now = Date.now();
  const repeat = { every_seconds: 600, until_at: new Date(now + 4 * 3_600_000).toISOString() };
  waking.set(first, { ...ordinary, timers: [
    { timer_id: 'build', state: 'scheduled', note: 'Check the build.', next_due_at: new Date(now + 3.9 * 60_000).toISOString(), repeat: null },
    { timer_id: 'release', state: 'scheduled', note: 'Check the release.', next_due_at: new Date(now + 2 * 3_600_000).toISOString(), repeat },
  ] });
  await focus();
  assert.equal(qa('li', timers()).length, 2);
  assert.match(timers().textContent, /in 4 min/);
  assert.match(timers().textContent, /repeats every 10 min until /);
  dump('au23-two-timers');
  const timerText = () => qa('h2, li strong, li span, li small, p, button', timers()).map(node => node.textContent).join('\n');
  console.log('AU23 two timers:\n' + timerText());
  await flush(() => button('Cancel timer: Check the release.', timers()).click());
  assert.deepEqual(calls.find(call => call.cmd === cancel).args, { id: first, timer_id: 'release' });
  assert.equal(qa('li', timers()).length, 1);
  await flush(() => button('Stop waking', timers()).click());
  assert.deepEqual(calls.find(call => call.cmd === update).args, { id: first, waking: 'off', expected_revision: 0 });
  assert.match(timers().textContent, /Paused.*Waking was stopped from this app or a phone/s);
  dump('au23-waking-off');
  console.log('AU23 waking off:\n' + timerText());
  await flush(() => button('Resume waking', timers()).click());
  assert.deepEqual(calls.filter(call => call.cmd === update)[1].args, { id: first, waking: 'on', expected_revision: 1 });
  assert.ok(button('Stop waking', timers()));
  conflict = { ...ordinary, waking: 'off', revision: 8, pause_reason: 'owner_epoch_limit' };
  const before = reads(get);
  await flush(() => button('Stop waking', timers()).click());
  assert.equal(reads(get), before + 1);
  assert.match(timers().textContent, /limit of 200 wake replies since your last message/);
  assert.equal(qa('[role=status]', timers())[0].textContent, 'Changed elsewhere.');
  assert.ok(button('Resume waking', timers()));
  console.log('AU23 waking off after conflict:\n' + timerText());
  await flush(() => button('Resume waking', timers()).click());
  assert.deepEqual(calls.filter(call => call.cmd === update).slice(-1)[0].args,
    { id: first, waking: 'on', expected_revision: 8 });
  assert.equal(timers(), null);
  console.log('AU23 timers: open and focus reads, absent ordinary, repeat/time, scoped cancel, revision-guarded Stop and Resume, manual and budget reasons, 409 reread PASS');

  await unmount();
  advertised = {};
  calls = [];
  waking.set(first, { ...ordinary, waking: 'off' });
  await mount('simple', 'Build chat');
  await focus();
  assert.equal(timers(), null);
  assert.equal(reads(get) + reads(update) + reads(cancel), 0);
  assert.equal(intervals.size, 0);
  console.log('AU23 older runtime: no Timers section, waking calls or catch-up poll PASS');
}

(async () => {
  try {
    await testDelivery();
    await unmount();
    await testQueueAndStop();
    await unmount();
    await testTimers();
  } finally {
    await unmount();
    dom.window.close();
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
