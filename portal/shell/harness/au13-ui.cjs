'use strict';
const assert = require('node:assert/strict');
const { JSDOM } = require('jsdom');
const dom = new JSDOM('<div id="root"></div>', { url: 'http://localhost' });
for (const key of ['window', 'document', 'HTMLElement', 'Event', 'CustomEvent', 'localStorage']) global[key] = dom.window[key];
global.IS_REACT_ACT_ENVIRONMENT = true;
const React = require('react'), { act } = React, { createRoot } = require('react-dom/client');
const { AgentModels, AGENT_MODELS_OLDER } = require('../src/portal/AgentModels.tsx');
const { SettingsView, DEFAULT_APPEARANCE } = require('../src/portal/SettingsView.tsx');
const { createPortalClient } = require('../src/portal/portal-client.ts');
const clone = value => JSON.parse(JSON.stringify(value));
const deferred = () => { let resolve, reject; const promise = new Promise((a, b) => { resolve = a; reject = b; }); return { promise, resolve, reject }; };
const pair = { backend: 'gpt', model: 'sol' }, other = { backend: 'ds', model: 'flash' };
const value = pair => JSON.stringify([pair.backend, pair.model]);
const unavailable = 'The local model service is offline.';
const caps = Object.fromEntries(['get', 'set', 'clear'].map(op => ['agents.models.' + op, { version: 1, contract_versions: [1], available: true }]));
const catalog = { faces: [], models: [], backends: [], capabilities: { operations: caps, actions: [], warnings: [] } };
const hello = { identity: { sub: 'owner', owner: 'owner', actor: 'owner', token_type: 'human', gateway: 'fixture' }, operations: caps };
function initial() { return { revision: 0, agents: ['reviewer', 'builder'].map(id => ({ id, label: id === 'reviewer' ? 'Reviewer' : 'Builder', assignment: null, effective: pair, source: 'default', runnable: true, reason: null })), choices: [
  { backend: 'gpt', provider_label: 'GPT', available: true, choices: [{ model: 'sol', label: 'Sol', default: true }] },
  { backend: 'ds', provider_label: 'DeepSeek', available: true, choices: [{ model: 'flash', label: 'Flash', default: true }] },
  { backend: 'local', provider_label: 'Local', available: false, reason: unavailable, extra_metadata: 'tolerated', choices: [{ model: 'qwen', label: 'Qwen', default: true }] },
] }; }
let root;
const flush = async (fn = () => {}) => act(async () => { await fn(); await Promise.resolve(); });
const text = () => document.body.textContent;
const button = label => [...document.querySelectorAll('button')].find(node => node.textContent === label);
async function click(label) { const node = button(label); assert.ok(node, label); assert.ok(!node.disabled, label + ' enabled'); await flush(() => node.click()); }
const select = id => document.getElementById('agent-model-' + id);
async function choose(id, choice) { assert.ok(!select(id).disabled); await flush(() => { select(id).value = choice; select(id).dispatchEvent(new Event('change', { bubbles: true })); }); }
async function mount(f, props = {}) { root = createRoot(document.getElementById('root')); await flush(() => root.render(React.createElement(AgentModels, { client: f.client, catalog, hello, ...props }))); }
async function unmount() { await flush(() => root.unmount()); }
function fixture(mode = 'this_pc') {
  const f = { mode, calls: [], state: initial(), refusal: null, write: null, readError: null, unknown: false };
  f.invoke = async (cmd, args) => {
    f.calls.push({ cmd, args: args && clone(args), mode });
    if (cmd === 'portal_agents_models_get_v1') { assert.deepEqual(args, {}); if (f.readError) throw f.readError; return clone(f.state); }
    if (cmd === 'portal_agents_models_set_v1' || cmd === 'portal_agents_models_clear_v1') {
      assert.deepEqual(Object.keys(args).sort(), (cmd.includes('_set_') ? ['agent_id', 'backend', 'model', 'expected_revision', 'request_key'] : ['agent_id', 'expected_revision', 'request_key']).sort());
      assert.match(args.request_key, /^[A-Za-z0-9_-]{8,128}$/);
      if (f.write) return f.write.promise;
      if (f.refusal) throw JSON.stringify(f.refusal);
      assert.equal(args.expected_revision, f.state.revision);
      const agent = f.state.agents.find(row => row.id === args.agent_id);
      agent.assignment = cmd.includes('_set_') ? { backend: args.backend, model: args.model } : null;
      agent.effective = agent.assignment ?? pair; agent.source = agent.assignment ? 'agent' : 'default'; agent.runnable = true; agent.reason = null;
      f.state.revision++;
      if (f.unknown) { f.unknown = false; throw { code: 'timeout_no_reply', detail: 'The reply did not arrive.' }; }
      return clone(f.state);
    }
    if (cmd === 'portal_connection_get') return { mode: { value: mode }, lane: { value: 'owner' }, user: { value: '' }, host: { value: '' }, broker: { value: '' } };
    if (cmd === 'portal_profiles' || cmd === 'runtime_repair_status') return null;
    if (cmd === 'runtime_model_providers') return require('./model-provider-fixture.cjs');
    if (cmd === 'runtime_model_status') return { lane: 'owner', providers: {}, ready: true, default_backend: 'gpt' };
    throw Error('Unexpected AU13 command: ' + cmd);
  };
  f.client = createPortalClient(f.invoke);
  f.count = suffix => f.calls.filter(call => call.cmd === 'portal_agents_models_' + suffix + '_v1').length;
  return f;
}
(async () => {
  let f = fixture(); await mount(f);
  assert.deepEqual([...document.querySelectorAll('.auth-list strong')].map(node => node.textContent), ['Reviewer', 'Builder'], 'backend order retained');
  assert.equal(f.count('get'), 1); assert.match(text(), /GPT \/ Sol/); assert.match(text(), /Uses the default model/);
  assert.match(text(), /next turn/); assert.match(text(), /running finishes on the model it started with/);
  assert.match(text(), /conversation’s own model choice still wins/); assert.match(text(), /Settings, Keys and sign-ins/);
  assert.equal(document.querySelector('label[for="agent-model-builder"]').textContent, 'Model for Builder');
  assert.deepEqual([...select('builder').querySelectorAll('optgroup')].map(node => node.label), ['GPT', 'DeepSeek', 'Local']);
  const disabled = [...select('builder').options].find(node => node.value === value({ backend: 'local', model: 'qwen' }));
  assert.ok(disabled.disabled); assert.ok(disabled.textContent.includes(unavailable));
  await choose('builder', value(other)); assert.equal(f.count('set'), 1); assert.equal(select('builder').value, value(other)); assert.match(text(), /Chosen for this agent/);
  const first = f.calls.find(call => call.cmd.endsWith('_set_v1')).args;
  assert.equal(first.expected_revision, 0); assert.equal(first.backend, 'ds'); assert.equal(first.model, 'flash');
  await choose('builder', ''); assert.equal(f.count('clear'), 1); assert.equal(select('builder').value, '');
  const cleared = f.calls.find(call => call.cmd.endsWith('_clear_v1')).args;
  assert.equal(cleared.expected_revision, 1); assert.notEqual(cleared.request_key, first.request_key);
  assert.equal(f.calls.filter(call => call.cmd.startsWith('runtime_')).length, 0, 'no native model helper or restart'); await unmount();

  f = fixture(); const agent = f.state.agents[1];
  agent.assignment = { backend: 'withdrawn', model: 'old-model' }; agent.effective = agent.assignment;
  agent.source = 'agent'; agent.runnable = false; agent.reason = 'Agent "builder" model "withdrawn / old-model" is unavailable: enrollment was removed.';
  await mount(f); const row = select('builder').closest('li');
  assert.ok(row.textContent.includes(agent.reason)); assert.match(row.textContent, /withdrawn \/ old-model/);
  assert.doesNotMatch(row.querySelector('p').textContent, /Sol|sol/); assert.equal(select('builder').value, value(agent.assignment));
  assert.ok(select('builder').selectedOptions[0].disabled); await choose('builder', ''); assert.equal(f.count('clear'), 1); await unmount();

  f = fixture(); await mount(f);
  f.refusal = { code: 'revision_conflict', detail: 'The agents’ models changed. Read them again before making this change.' };
  f.state.revision = 4; f.state.agents[1] = { ...f.state.agents[1], assignment: other, effective: other, source: 'agent' };
  await choose('builder', value(pair)); assert.equal(f.count('get'), 2); assert.equal(select('builder').value, value(other));
  assert.match(text(), /The list changed/); assert.ok(document.querySelector('[role="alert"]').textContent.includes(f.refusal.detail));
  f.refusal = null; await choose('builder', ''); assert.equal(f.calls.filter(call => call.cmd.endsWith('_clear_v1'))[0].args.expected_revision, 4); await unmount();

  f = fixture(); f.refusal = { code: 'owner_required', detail: 'Only the signed-in owner or the Assistant in the owner’s conversation can change agent models.' };
  await mount(f); await choose('builder', value(other));
  assert.equal(document.querySelector('[role="alert"]').textContent, f.refusal.detail); assert.equal(select('builder').value, ''); assert.ok(!select('builder').disabled); await unmount();

  f = fixture(); await mount(f); f.write = deferred();
  // Two events in one React batch must still send one write.
  await flush(() => { for (const choice of [other, pair]) { select('builder').value = value(choice); select('builder').dispatchEvent(new Event('change', { bubbles: true })); } });
  assert.equal(f.count('set'), 1); assert.ok(select('builder').disabled); assert.ok(select('reviewer').disabled);
  assert.equal(select('builder').closest('li').getAttribute('aria-busy'), 'true');
  assert.ok([...document.querySelectorAll('[role="status"]')].some(node => node.textContent === 'Saving…'));
  await flush(() => f.write.resolve(clone(f.state))); await unmount();

  f = fixture(); await mount(f); f.unknown = true; await choose('builder', value(other));
  assert.equal(f.count('get'), 2, 'unknown write outcome triggers a read'); assert.equal(select('builder').value, value(other));
  assert.ok(select('builder').disabled); assert.ok(button('Retry the same change')); assert.match(text(), /could not be confirmed/);
  const original = f.calls.find(call => call.cmd.endsWith('_set_v1')).args;
  await unmount(); await mount(f); assert.ok(select('builder').disabled, 'uncertain mutation survives a visit away');
  // Simulate the backend's idempotent receipt, despite the old expected revision.
  f.write = deferred(); await click('Retry the same change');
  const retried = f.calls.filter(call => call.cmd.endsWith('_set_v1'))[1].args;
  assert.deepEqual(retried, original); assert.equal(f.count('set'), 2);
  await flush(() => f.write.resolve(clone(f.state))); assert.ok(!select('builder').disabled); await unmount();

  f = fixture(); await mount(f); f.refusal = { code: 'revision_conflict', detail: 'The agents’ models changed. Read them again before making this change.' };
  f.readError = { code: 'transport_unavailable', detail: 'The connection is unavailable.' };
  await choose('builder', value(other)); assert.equal(select('builder'), null); assert.match(text(), /Read the agents’ models again before choosing/);
  f.readError = null; await click('Read the agents’ models again'); assert.ok(select('builder')); await unmount();

  for (const operations of [{}, Object.fromEntries(Object.keys(caps).map(op => [op, { version: 2, contract_versions: [2] }]))]) {
    f = fixture(); await mount(f, { catalog: { ...catalog, capabilities: { ...catalog.capabilities, operations } }, hello: { ...hello, operations } });
    assert.ok(text().includes(AGENT_MODELS_OLDER)); assert.equal(document.querySelectorAll('button,select,input').length, 0); assert.equal(f.calls.length, 0); await unmount();
  }
  f = fixture(); await mount(f, { catalog: null, hello: null }); assert.match(text(), /Reading Bob’s capabilities/); assert.equal(f.calls.length, 0); await unmount();
  f = fixture(); await mount(f, { catalog: null }); assert.ok(select('builder'), 'hello alone can advertise v1'); await unmount();

  f = fixture(); f.state.choices = [];
  for (const agent of f.state.agents) Object.assign(agent, { effective: { backend: null, model: null }, runnable: false, reason: 'None is not configured in this lane.' });
  await mount(f); assert.match(select('builder').closest('li').textContent, /No model connected yet/); assert.doesNotMatch(text(), /None is not|null/); await unmount();

  for (const mode of ['this_pc', 'server']) for (const experience of ['simple', 'pro']) {
    f = fixture(mode); root = createRoot(document.getElementById('root'));
    await flush(() => root.render(React.createElement(SettingsView, { invoke: f.invoke, client: f.client, catalog, hello, profiles: null,
      onProfiles() {}, onReconnect() {}, appearance: { ...DEFAULT_APPEARANCE, experience }, onAppearance() {}, pendingApprovals: 0 })));
    await click('Models'); assert.ok(select('builder')); assert.equal(f.count('get'), 1);
    const section = document.querySelector('[aria-label="Agents"]'), setup = document.querySelector('.model-setup');
    assert.ok(setup.compareDocumentPosition(section) & window.Node.DOCUMENT_POSITION_FOLLOWING, 'Agents follows the default model');
    await choose('builder', value(other)); await choose('builder', '');
    assert.equal(f.count('set'), 1); assert.equal(f.count('clear'), 1);
    assert.ok(f.calls.filter(call => call.cmd.startsWith('portal_agents_models_')).every(call => call.mode === mode)); await unmount();
  }
  console.log('AU13 UI: read/order, set/clear, labels, provider groups, disabled reasons, unavailable assignment, no model yet, conflicts/refusals, busy guard, exact retry/navigation, old Bob, both modes and experiences PASS');
})().catch(error => { console.error(error); process.exit(1); });
