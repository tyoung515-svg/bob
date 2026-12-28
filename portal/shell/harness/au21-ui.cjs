const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { JSDOM } = require('jsdom');

const dom = new JSDOM('<div id="root"></div>', { url: 'http://localhost', pretendToBeVisual: true });
for (const name of ['window', 'document', 'HTMLElement', 'Event', 'CustomEvent', 'localStorage']) global[name] = dom.window[name];
global.IS_REACT_ACT_ENVIRONMENT = true;
global.requestAnimationFrame = callback => setTimeout(callback, 0);
HTMLElement.prototype.scrollIntoView = () => {};
const events = require.resolve('@tauri-apps/api/event');
require.cache[events] = { id: events, filename: events, loaded: true, exports: { listen: async () => () => {} } };
const React = require('react');
const { act } = React;
const { createRoot } = require('react-dom/client');
const PortalApp = require('../src/portal/PortalApp.tsx').default;
const { DEFAULT_APPEARANCE } = require('../src/portal/SettingsView.tsx');

const get = 'portal_conversation_preferences_get';
const update = 'portal_conversation_preferences_update';
const capability = { available: true, implemented: true, contract_versions: [1] };
const operations = { 'conversations.preferences.get': capability, 'conversations.preferences.update': capability };
const faces = [{ id: 'assistant', name: 'Assistant' }];
const claude = { backend: 'claude_code', model: 'opus' };
const gpt = { backend: 'openai_codex', model: 'gpt-6.1-sol' };
const models = [
  { ...claude, available: true, provider_label: 'Claude subscription', choices: [
    { model: 'opus', label: 'Opus', default: true }, { model: 'sonnet', label: 'Sonnet' },
  ] },
  { ...gpt, available: true, provider_label: 'GPT (ChatGPT sign-in)' },
];
const assistant = { id: 'au21-assistant', title: 'Assistant effort choices', face_id: 'assistant', ...claude };
const noEffort = { ...assistant, ...gpt, id: 'au21-gpt', title: 'Assistant without effort choices' };
const stage = { ...assistant, id: 'au21-stage', title: 'Workflow stage' };
const sessions = [assistant, noEffort, stage];
const stageMessage = { id: 'stage-reply', role: 'assistant', content: 'Stage result.', created_at: '2026-11-22T10:00:00Z',
  metadata: { kind: 'workflow_stage', stage_key: 'review' } };
const choiceLabels = ['Default', 'Low', 'Medium', 'High', 'Extra high', 'adaptive'];
const levels = ['low', 'medium', 'high', 'xhigh', 'adaptive'];

let root, calls, supportsEffort, stored, selectedModel, failure;
const flush = (action = () => {}) => act(async () => { await action(); await new Promise(resolve => setTimeout(resolve, 0)); });
const prefs = id => {
  const effective = id === noEffort.id ? gpt : { ...claude, model: selectedModel };
  return { face_id: 'assistant', effective: { ...effective, source: 'conversation', label: effective.model, reason: null },
    choices: models.flatMap(row => (row.choices ?? [row]).map(choice => ({
      backend: row.backend, model: choice.model, label: choice.label ?? choice.model, available: true, reason: null,
    }))), effort: effective.model === 'opus' ? { choices: levels, value: stored } : { choices: [], value: null } };
};

async function invoke(cmd, args = {}) {
  calls.push({ cmd, args });
  switch (cmd) {
    case 'portal_connection_get': return { connection_configured: true };
    case 'portal_hello': return { identity: { sub: 'au21', gateway: 'fixture', token_type: 'portal', faces: ['assistant'] },
      server: {}, gaps: [], operations: supportsEffort ? operations : {} };
    case 'portal_catalog': return { faces, models, backends: [], capabilities: { actions: [], warnings: [] } };
    case 'portal_conversations': return { items: sessions };
    case 'portal_conversation_open': return { conversation: sessions.find(row => row.id === args.id),
      messages: args.id === stage.id ? [stageMessage] : [], has_more: false };
    case 'portal_pins': return args.conversation_id === noEffort.id ? gpt : claude;
    case 'portal_approvals':
    case 'portal_projects':
    case 'portal_runs_list': return { items: [] };
    case 'pc_poll': return { requests: [], outcomes: {} };
    case 'calendar_read': return [];
    case 'runtime_repair_status': return { repairable: true, observation: { state: 'healthy', observed: 'Healthy' } };
    case get: return prefs(args.id);
    case update:
      if (failure === 'conflict') {
        stored = 'xhigh';
        throw JSON.stringify({ code: 'preferences_changed', detail: 'These preferences changed.' });
      }
      if (failure === 'refused') throw JSON.stringify({ code: 'invalid_effort', detail: 'That effort is no longer offered.' });
      if ('model' in args.patch) selectedModel = args.patch.model.model;
      else stored = args.patch.effort;
      return prefs(args.id);
    default: throw new Error('Unexpected AU21 call ' + cmd);
  }
}

async function mount(experience, available = true) {
  calls = [];
  stored = 'medium';
  selectedModel = 'opus';
  failure = null;
  supportsEffort = available;
  localStorage.clear();
  localStorage.setItem('bobportal.appearance', JSON.stringify({ ...DEFAULT_APPEARANCE, experience }));
  root = createRoot(document.getElementById('root'));
  await flush(() => root.render(React.createElement(PortalApp, { invoke, profiles: null, onProfiles: () => {} })));
}

async function unmount() {
  if (root) await flush(() => root.unmount());
  root = null;
}

async function open(session) {
  const expander = document.querySelector('.conversation-list .agent-expander');
  if (expander.getAttribute('aria-expanded') === 'false') await flush(() => expander.click());
  const button = [...document.querySelectorAll('.agent-sessions button')].find(node => node.textContent.includes(session.title));
  assert.ok(button, session.title);
  await flush(() => button.click());
  await flush();
}

const effort = () => document.querySelector('#portal-chat-effort');
const status = () => document.querySelector('.effort-status');
const reads = () => calls.filter(call => call.cmd === get);
const writes = () => calls.filter(call => call.cmd === update);
const pick = (id, value) => flush(() => {
  const select = document.getElementById(id);
  assert.ok(select && !select.disabled);
  select.value = value;
  select.dispatchEvent(new Event('change', { bubbles: true }));
});
const choose = value => pick('portal-chat-effort', value);

function printComposer(label) {
  const composer = document.querySelector('.composer');
  const controls = [...composer.querySelectorAll('.provider-model-controls label')].map(row => {
    const select = row.querySelector('select');
    return `${row.querySelector('span').textContent} — ${select ? select.selectedOptions[0].textContent : row.querySelector('output').textContent}`;
  });
  const picker = composer.querySelector('.provider-model-picker');
  const lines = [composer.querySelector('textarea').placeholder, composer.querySelector('.composer-send button.primary').textContent.trim(),
    ...controls, picker.querySelector('button').textContent, ...[...composer.querySelectorAll('.composer-actions > p, .composer-actions > small')]
      .map(node => node.textContent.trim()).filter(Boolean)];
  if (effort()) lines.push('Effort options — ' + [...effort().options].map(option => option.textContent).join(', '));
  console.log(`AU21 composer ${label}\n${lines.join('\n')}`);
}

function dump() {
  const directory = process.env.AU_DUMP_DIR;
  if (!directory) return;
  fs.mkdirSync(directory, { recursive: true });
  const copy = document.documentElement.cloneNode(true);
  const styles = document.createElement('style');
  styles.textContent = ['styles.css', 'workbench.css', 'portal/portal.css', 'portal/workspace.css']
    .map(name => fs.readFileSync(path.join(__dirname, '../src', name), 'utf8')).join('\n');
  const charset = document.createElement('meta');
  charset.setAttribute('charset', 'utf-8');
  copy.querySelector('head').append(charset, styles);
  const selects = [...document.querySelectorAll('select')];
  copy.querySelectorAll('select').forEach((select, index) => {
    [...select.options].forEach((option, optionIndex) => option.toggleAttribute('selected', optionIndex === selects[index].selectedIndex));
  });
  fs.writeFileSync(path.join(directory, 'au21-effort.html'), '<!doctype html>\n<meta charset="utf-8">\n' + copy.outerHTML);
}

async function supported(experience) {
  await mount(experience);
  await open(assistant);
  assert.equal(reads().at(-1).args.id, assistant.id);
  assert.equal(effort().value, 'medium');
  assert.deepEqual([...effort().options].map(option => option.textContent), choiceLabels);
  assert.equal(effort().closest('label').previousElementSibling.querySelector('span').textContent, 'Model');
  if (experience === 'pro') { printComposer('with choices'); dump(); }

  await choose('high');
  assert.deepEqual(writes().at(-1).args, { id: assistant.id, patch: { effort: 'high' } });
  assert.equal(effort().value, 'high');
  await choose('');
  assert.deepEqual(writes().at(-1).args, { id: assistant.id, patch: { effort: null } });
  assert.equal(effort().value, '');

  failure = 'conflict';
  let before = reads().length;
  await choose('high');
  assert.equal(reads().length, before + 1);
  assert.equal(writes().length, 3);
  assert.equal(effort().value, 'xhigh');
  assert.equal(document.querySelectorAll('.effort-status').length, 1);
  assert.equal(status().textContent, 'Changed elsewhere; showing the current setting.');
  failure = 'refused';
  before = reads().length;
  await choose('high');
  assert.equal(writes().length, 4);
  assert.equal(reads().length, before);
  assert.equal(effort().value, 'xhigh');
  assert.equal(status().textContent, 'Could not change effort. That effort is no longer offered.');

  stored = 'low';
  await flush(() => window.dispatchEvent(new Event('focus')));
  assert.equal(reads().length, before + 1);
  assert.equal(effort().value, 'low');
  before = reads().length;
  failure = null;
  const sonnet = JSON.stringify(['claude_code', 'sonnet']);
  await pick('portal-chat-model', sonnet);
  assert.equal(reads().length, before);
  assert.equal(document.querySelector('#portal-chat-model').value, sonnet);
  assert.equal(effort(), null, 'the saved model reports no effort options');
  await pick('portal-chat-model', JSON.stringify(['claude_code', 'opus']));
  assert.equal(reads().length, before);
  assert.equal(effort().value, 'low');
  assert.equal(writes().length, 6, 'model changes use the preferences response directly');

  await open(noEffort);
  assert.equal(reads().at(-1).args.id, noEffort.id);
  assert.equal(effort(), null);
  if (experience === 'pro') printComposer('without choices');
  before = reads().length;
  await open(stage);
  await flush(() => window.dispatchEvent(new Event('focus')));
  assert.equal(effort(), null);
  assert.ok(document.querySelector('#portal-chat-model').disabled);
  assert.equal(reads().length, before);
  stored = 'adaptive';
  await open(assistant);
  assert.equal(reads().length, before + 1);
  assert.equal(effort().selectedOptions[0].textContent, 'adaptive');
  await unmount();
  console.log(`AU21 ${experience}: choices, exact updates, conflict, refusal, focus, model change, reopen, empty and stage PASS`);
}

(async () => {
  await supported('simple');
  await supported('pro');
  await mount('simple', false);
  await open(assistant);
  await pick('portal-chat-model-choice', 'sonnet');
  await flush(() => window.dispatchEvent(new Event('focus')));
  assert.equal(effort(), null);
  assert.equal(reads().length + writes().length, 0);
  console.log('AU21 older runtime: no Effort control and no preference calls PASS');
})().catch(error => {
  console.error(error);
  process.exitCode = 1;
}).finally(async () => {
  await unmount();
  dom.window.close();
});
