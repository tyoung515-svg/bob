const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { JSDOM } = require('jsdom');

const dom = new JSDOM('<div id="root"></div>', { url: 'http://localhost', pretendToBeVisual: true });
for (const name of ['window', 'document', 'HTMLElement', 'Event', 'KeyboardEvent', 'CustomEvent', 'localStorage']) global[name] = dom.window[name];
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

const get = 'portal_conversation_preferences_get';
const update = 'portal_conversation_preferences_update';
const capability = { available: true, implemented: true, contract_versions: [1] };
const operations = { 'conversations.preferences.get': capability, 'conversations.preferences.update': capability, 'chat.queued': capability };
const faces = [{ id: 'assistant', name: 'Assistant' }];
const claude = { backend: 'claude_code', model: 'opus' };
const gpt = { backend: 'openai_codex', model: 'gpt-6.1-sol' };
const down = { backend: 'offline', model: 'sleeping' };
const choices = [
  { ...claude, label: 'Claude subscription / Opus', available: true, reason: null },
  { ...gpt, label: 'GPT (ChatGPT sign-in) / gpt-6.1-sol', available: true, reason: null },
  { ...down, label: 'Offline provider / Sleeping', available: false, reason: 'Sign-in expired' },
];
const models = [
  { ...claude, available: true, provider_label: 'Claude subscription' },
  { ...gpt, available: true, provider_label: 'GPT (ChatGPT sign-in)' },
];
const session = { id: 'session-1', title: 'Existing session', face_id: 'assistant' };
const queuedLine = 'Queued. Bob is finishing something; this runs next.';
const scopeLine = 'This message was not sent: the conversation or sign-in changed while it waited.';
let root, calls, sessions, stored, history, advertised, failure, beforePatch, nextSend;

function preferences(id) {
  assert.ok(sessions.some(row => row.id === id), 'the server row must already exist');
  const model = stored.get(id);
  const option = choices.find(row => row.model === (model ?? gpt).model);
  return {
    face_id: 'assistant',
    effective: { backend: option.backend, model: option.model, label: option.label, reason: option.reason,
      source: model ? 'conversation' : 'agent' },
    choices,
    effort: option.backend === claude.backend ? { choices: ['low', 'medium', 'high', 'xhigh'], value: 'medium' }
      : { choices: ['low', 'high'], value: 'high' },
  };
}

async function invoke(cmd, args = {}) {
  calls.push({ cmd, args });
  switch (cmd) {
    case 'portal_connection_get': return { connection_configured: true };
    case 'portal_hello': return { identity: { sub: 'au22', gateway: 'fixture', token_type: 'portal', faces: ['assistant'] },
      server: {}, gaps: [], operations: advertised };
    case 'portal_catalog': return { faces, models, backends: [], capabilities: { actions: [], warnings: [] } };
    case 'portal_conversations': return { items: sessions };
    case 'portal_conversation_open': return { conversation: sessions.find(row => row.id === args.id),
      messages: history.get(args.id) ?? [], has_more: false };
    case 'portal_conversation_new': {
      const conversation = { id: 'new-session', title: args.title, face_id: args.face_id };
      sessions.push(conversation);
      return { conversation };
    }
    case 'portal_conversation_rename': return { conversation: { ...sessions.find(row => row.id === args.id), title: args.title } };
    case 'portal_pins': return gpt;
    case 'portal_approvals':
    case 'portal_projects':
    case 'portal_runs_list': return { items: [] };
    case 'pc_poll': return { requests: [], outcomes: {} };
    case 'calendar_read': return [];
    case 'runtime_repair_status': return { repairable: true, observation: { state: 'healthy' } };
    case get: return preferences(args.id);
    case update:
      if (beforePatch) await beforePatch;
      if (failure === 'conflict') {
        stored.set(args.id, gpt);
        throw { code: 'preferences_changed', detail: 'Guard rejected the update.' };
      }
      if (failure === 'invalid_pin') throw { code: 'invalid_pin', detail: 'Opus is no longer offered.' };
      stored.set(args.id, args.patch.model);
      return preferences(args.id);
    case 'portal_send': {
      const request_id = 'request-' + calls.filter(call => call.cmd === 'portal_send').length;
      nextSend?.(request_id);
      return { accepted: true, request_id };
    }
    default: throw new Error('Unexpected AU22 call ' + cmd);
  }
}

function reset(capabilities = operations) {
  calls = [];
  sessions = [session, { ...session, id: 'session-2', title: 'Other session' }];
  stored = new Map();
  history = new Map();
  advertised = capabilities;
  failure = null;
  beforePatch = null;
  nextSend = null;
  localStorage.clear();
}

const flush = (run = () => {}) => act(async () => { await run(); await new Promise(resolve => setTimeout(resolve, 0)); });
const button = label => [...document.querySelectorAll('button')].find(node =>
  node.textContent.trim() === label || node.getAttribute('aria-label') === label);
const picker = () => document.getElementById('portal-chat-model');
const effort = () => document.getElementById('portal-chat-effort');
const { readableModel: shown } = require('../src/portal/model-names.ts');
const currentModel = () => picker().selectedOptions[0].textContent;
const status = () => document.querySelector('.effort-status')?.textContent;
const reads = () => calls.filter(call => call.cmd === get);
const writes = () => calls.filter(call => call.cmd === update);
const sends = () => calls.filter(call => call.cmd === 'portal_send');
const queueMarks = () => [...document.querySelectorAll('.queued-message')];
const selectModel = pin => pin ? JSON.stringify([pin.backend, pin.model]) : '';
const pick = (value, id = 'portal-chat-model') => flush(() => {
  const select = document.getElementById(id);
  assert.ok(select && !select.disabled, id);
  select.value = value;
  select.dispatchEvent(new Event('change', { bubbles: true }));
});
const type = text => flush(() => {
  const textarea = document.getElementById('composer');
  Object.getOwnPropertyDescriptor(window.HTMLTextAreaElement.prototype, 'value').set.call(textarea, text);
  textarea.dispatchEvent(new Event('input', { bubbles: true }));
});
const clickSend = () => flush(() => {
  const send = button('Send');
  assert.ok(!send.disabled, 'the composer should accept the send');
  send.click();
});

function frame(event, request_id, data = {}) {
  for (const handler of listeners) handler({ payload: JSON.stringify({ event, data: { request_id, conversation_id: session.id, ...data } }) });
}

function queued(requestId) {
  frame('queued', requestId, { code: 'turn_queued', message: 'Bob is working; your message is queued for the next turn.' });
}

async function mount(experience = 'simple') {
  localStorage.setItem('bobportal.appearance', JSON.stringify({ ...DEFAULT_APPEARANCE, experience }));
  root = createRoot(document.getElementById('root'));
  await flush(() => root.render(React.createElement(PortalApp, { invoke, profiles: null, onProfiles: () => {} })));
  const expander = document.querySelector('.conversation-list .agent-expander');
  if (expander.getAttribute('aria-expanded') === 'false') await flush(() => expander.click());
  const open = [...document.querySelectorAll('.agent-sessions button')].find(node => node.textContent.includes(session.title));
  assert.ok(open, [...document.querySelectorAll('.agent-sessions button')].map(node => node.textContent).join(' | '));
  await flush(() => open.click());
}

async function unmount() {
  if (root) await flush(() => root.unmount());
  root = null;
}

function dump(name) {
  const directory = process.env.AU_DUMP_DIR;
  if (!directory) return;
  fs.mkdirSync(directory, { recursive: true });
  const copy = document.documentElement.cloneNode(true);
  const style = document.createElement('style');
  style.textContent = ['styles.css', 'workbench.css', 'portal/portal.css', 'portal/workspace.css']
    .map(file => fs.readFileSync(path.join(__dirname, '../src', file), 'utf8')).join('\n');
  const charset = document.createElement('meta');
  charset.setAttribute('charset', 'utf-8');
  copy.querySelector('head').append(charset, style);
  const selects = document.querySelectorAll('select');
  copy.querySelectorAll('select').forEach((select, index) => {
    [...select.options].forEach((option, optionIndex) => option.toggleAttribute('selected', optionIndex === selects[index].selectedIndex));
  });
  fs.writeFileSync(path.join(directory, name + '.html'), '<!doctype html>\n<meta charset="utf-8">\n' + copy.outerHTML);
}

async function modelFlow(experience) {
  reset();
  await mount(experience);
  assert.equal(picker().labels[0].querySelector('span').textContent, 'Model');
  assert.equal(currentModel(), shown(choices[1].label) + ' · default');
  assert.equal(effort().value, 'high');
  const unavailable = [...picker().options].find(option => option.value === selectModel(down));
  assert.ok(unavailable.disabled);
  assert.match(unavailable.textContent, /Sign-in expired/);
  assert.equal([...picker().options].filter(option => !option.disabled).length, 3);

  await pick(selectModel(claude), experience === 'pro' ? 'portal-model' : undefined);
  assert.equal(JSON.stringify(writes().at(-1).args.patch), '{"model":{"backend":"claude_code","model":"opus"}}');
  assert.equal(currentModel(), shown(choices[0].label));
  assert.equal(effort().value, 'medium');
  assert.deepEqual([...effort().options].map(option => option.textContent), ['Default', 'Low', 'Medium', 'High', 'Extra high']);
  if (experience === 'pro') {
    const composer = document.querySelector('.composer');
    const lines = [composer.querySelector('textarea').placeholder, button('Send').textContent.trim(),
      'Model — ' + currentModel(), 'Effort — ' + effort().selectedOptions[0].textContent, 'Refresh models',
      composer.querySelector('.status').textContent, composer.querySelector('.composer-actions > small').textContent.trim(),
      'Effort options — ' + [...effort().options].map(option => option.textContent).join(', ')];
    console.log('AU22 composer\n' + lines.join('\n'));
    dump('au22-composer');
  }

  await pick('');
  assert.equal(JSON.stringify(writes().at(-1).args.patch), '{"model":null}');
  assert.equal(currentModel(), shown(choices[1].label) + ' · default');
  assert.equal(effort().value, 'high');
  stored.set(session.id, claude);
  let count = reads().length;
  await flush(() => window.dispatchEvent(new Event('focus')));
  assert.equal(reads().length, count + 1);
  assert.equal(currentModel(), shown(choices[0].label));
  assert.equal(effort().value, 'medium');
  count = reads().length;
  await flush(() => button('Refresh models').click());
  assert.equal(reads().length, count + 1);

  failure = 'conflict';
  count = reads().length;
  await pick(selectModel(gpt));
  assert.equal(reads().length, count + 1);
  assert.equal(status(), 'Changed elsewhere; showing the current setting.');
  assert.equal(currentModel(), shown(choices[1].label));
  failure = 'invalid_pin';
  count = reads().length;
  await pick(selectModel(claude));
  assert.equal(reads().length, count);
  assert.equal(status(), 'Could not change model. Opus is no longer offered.');
  assert.equal(currentModel(), shown(choices[1].label));
  failure = null;
  await pick(selectModel(claude));
  await type('Use the stored model');
  await clickSend();
  assert.equal(JSON.stringify(sends()[0].args), '{"conversation_id":"session-1","content":"Use the stored model"}');
  await unmount();
  console.log('AU22 ' + experience + ' preferences: effective, exact model/default updates, effort, unavailable, focus, refresh, 409, invalid_pin and exact unpinned send PASS');
}

async function newSessionFlow() {
  reset();
  await mount();
  await flush(() => button('New session').click());
  assert.equal(reads().at(-1).args.id, 'new-session');
  let releasePatch;
  beforePatch = new Promise(resolve => { releasePatch = resolve; });
  await pick(selectModel(claude));
  await type('First turn');
  assert.ok(button('Send').disabled);
  await flush(() => document.getElementById('composer').dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true })));
  assert.equal(sends().length, 0);
  await flush(() => releasePatch());
  await clickSend();
  const sequence = calls.filter(call => ['portal_conversation_new', update, 'portal_send'].includes(call.cmd));
  assert.deepEqual(sequence.map(call => call.cmd), ['portal_conversation_new', update, 'portal_send']);
  assert.deepEqual(sequence[1].args, { id: 'new-session', patch: { model: claude } });
  assert.equal(JSON.stringify(sequence[2].args), '{"conversation_id":"new-session","content":"First turn"}');
  assert.deepEqual(stored.get('new-session'), claude);
  await unmount();
  console.log('AU22 new session: create, save before the first send, block click and Enter during save PASS');
}

async function legacyFlow() {
  reset({ 'conversations.preferences.get': capability });
  await mount();
  await pick('claude_code');
  assert.equal(document.getElementById('portal-chat-model-choice').value, 'opus');
  await type('Legacy turn');
  await clickSend();
  assert.equal(JSON.stringify(sends()[0].args), '{"conversation_id":"session-1","content":"Legacy turn","backend":"claude_code","model":"opus"}');
  assert.equal(reads().length + writes().length, 0);
  assert.equal(effort(), null);
  await unmount();
  console.log('AU22 older runtime: exact legacy send and capability pair required PASS');
}

function saveTurn(requestId, content, answer) {
  const at = Date.UTC(2026, 10, 23, 9, 0, Number(requestId.split('-').at(-1)) * 2);
  const rows = [{ id: 'user-' + requestId, role: 'user', content, created_at: new Date(at).toISOString(), metadata: { request_id: requestId } }];
  if (answer) rows.push({ id: 'reply-' + requestId, role: 'assistant', content: answer, created_at: new Date(at + 1000).toISOString(), metadata: { request_id: requestId } });
  history.set(session.id, [...(history.get(session.id) ?? []).filter(row => !rows.some(next => next.id === row.id)), ...rows]);
}

async function queueFlow() {
  reset();
  await mount();
  // First acknowledgement overtakes the native send reply.
  nextSend = queued;
  await type('First queued message');
  await clickSend();
  assert.deepEqual(queueMarks().map(node => node.textContent), [queuedLine]);
  assert.match(queueMarks()[0].parentElement.textContent, /^YouFirst queued message/);
  assert.equal(document.querySelector('.msg.assistant.streaming'), null);
  console.log('AU22 queued message\n' + [...queueMarks()[0].parentElement.children].map(node => node.textContent).join('\n'));
  dump('au22-queued');

  nextSend = null;
  await type('Second queued message');
  await clickSend();
  await flush(() => queued('request-2'));
  assert.deepEqual(queueMarks().map(node => node.parentElement.querySelector('h2').nextElementSibling.textContent),
    ['First queued message', 'Second queued message']);
  saveTurn('request-1', 'First queued message');
  const reopen = [...document.querySelectorAll('.agent-sessions button')].find(node => node.textContent.includes(session.title));
  await flush(() => reopen.click());
  assert.equal(queueMarks().length, 2, 'a saved prompt keeps its mark until the first reply chunk');
  assert.equal([...document.querySelectorAll('.msg.user')].filter(node => node.textContent.includes('First queued message')).length, 1);
  await flush(() => frame('chunk', 'request-1', { content: 'First reply' }));
  assert.equal(queueMarks().length, 1);
  assert.match(queueMarks()[0].parentElement.textContent, /Second queued message/);
  assert.match(document.querySelector('.msg.assistant.streaming').textContent, /First reply/);
  await flush(() => frame('chunk', 'request-2', { content: 'Second ' }));
  assert.equal(queueMarks().length, 1, 'a second socket cannot bypass the active reply');
  saveTurn('request-1', 'First queued message', 'First reply');
  await flush(() => {
    frame('complete', 'request-1', { message_id: 'reply-request-1' });
    frame('chunk', 'request-2', { content: 'reply' });
  });
  assert.equal(queueMarks().length, 0);
  assert.match(document.querySelector('.msg.assistant.streaming').textContent, /Second reply/);
  saveTurn('request-2', 'Second queued message', 'Second reply');
  await flush(() => frame('complete', 'request-2', { message_id: 'reply-request-2' }));
  const rendered = [...document.querySelectorAll('.msg')].map(node => node.textContent);
  for (const content of ['First queued message', 'First reply', 'Second queued message', 'Second reply']) {
    assert.equal(rendered.filter(text => text.includes(content)).length, 1);
  }

  await type('Restore my queued draft');
  nextSend = queued;
  await clickSend();
  await type('My newer draft');
  await flush(() => {
    frame('error', 'request-3', { code: 'turn_scope_changed', message: 'Gateway wording' });
    frame('stopped', 'request-3', { code: 'turn_scope_changed' });
  });
  assert.equal(queueMarks().length, 0);
  assert.equal(document.querySelector('.fault-inline').textContent, scopeLine);
  assert.equal(document.getElementById('composer').value, 'My newer draft\n\nRestore my queued draft');

  await type('Queued across restart');
  await clickSend();
  assert.equal(queueMarks().length, 1);
  await unmount();
  await mount();
  assert.equal(queueMarks().length, 0);
  assert.ok(!document.querySelector('.portal').textContent.includes('Queued across restart'));
  saveTurn('request-4', 'Queued across restart');
  await unmount();
  await mount();
  assert.equal(queueMarks().length, 0);
  assert.ok([...document.querySelectorAll('.msg.user')].some(node => node.textContent.includes('Queued across restart')));
  await unmount();
  console.log('AU22 queue: early frame, mark and ordered second send, interleaved sockets, first chunks, deduplicated history, refusal draft recovery and remount PASS');
}

(async () => {
  await modelFlow('simple');
  await modelFlow('pro');
  await newSessionFlow();
  await legacyFlow();
  await queueFlow();
})().catch(error => {
  console.error(error);
  process.exitCode = 1;
}).finally(async () => {
  await unmount();
  dom.window.close();
});
