'use strict';
const assert = require('node:assert/strict');
const { JSDOM } = require('jsdom');
const dom = new JSDOM('<div id="root"></div>', { url: 'http://bob-server.example' });
for (const key of ['window','document','HTMLElement','Event','MouseEvent']) global[key] = dom.window[key];
global.IS_REACT_ACT_ENVIRONMENT = true;
const React = require('react'), { act } = React, { createRoot } = require('react-dom/client');
const { LinkedBobServer, LINK_HTTP_WARNING } = require('../src/portal/LinkedBobServer.tsx');
const { SettingsView, DEFAULT_APPEARANCE } = require('../src/portal/SettingsView.tsx');
const { retryModelRead, beginModelRestart, checkedModelCatalog } = require('../src/portal/model-reload.ts');
const URL = 'http://bob-server.example:8443/mcp';
const clone = value => JSON.parse(JSON.stringify(value));
const tools = [{ name: 'read', description: 'Read a source.' }, { name: 'lookup', description: 'Find a source.' }];
const probe = { ok: true, lane: 'example', url: URL, encrypted: false, server: { name: 'example-bob', version: '1' }, tools };
const empty = { ok: true, lane: 'example', enrolled: false, label: null, url: null, encrypted: null, server: null, tools: [], reachable: null, check_error: null };
const linked = { ...probe, enrolled: true, label: 'Home server', reachable: true, check_error: null, tools: tools.map(tool => ({ ...tool, inputSchema: { type: 'object' }, state: 'unchanged' })) };
const unreachable = 'The linked server could not be reached; ask the owner to check its address and network path.';
const deferred = () => { let resolve, reject; const promise = new Promise((a,b) => { resolve = a; reject = b; }); return { promise, resolve, reject }; };
let root, calls, state, refusal, pending, writePending, readError, statusFailures;
const flush = async (fn = () => {}) => act(async () => { await fn(); await Promise.resolve(); });
const text = () => document.body.textContent;
const button = label => [...document.querySelectorAll('button')].find(node => node.textContent === label);
const click = async label => { assert.ok(button(label), label); await flush(() => button(label).click()); };
const checks = () => [...document.querySelectorAll('input[type="checkbox"]')];
async function input(id, value) { await flush(() => {
  const node = document.getElementById(id);
  Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value').set.call(node, value);
  node.dispatchEvent(new Event('input', { bubbles: true }));
}); }
function reset(value = empty) { calls = []; state = clone(value); refusal = null; pending = null; writePending = null; readError = null; statusFailures = 0; }
const invoke = async (cmd, args) => {
  calls.push({ cmd, args });
  if (cmd === 'runtime_link_status') {
    if (readError) throw readError;
    if (statusFailures-- > 0) throw { code: 'core_restarting', detail: 'The core is restarting.' };
    if (state.error) throw state.error;
    return clone(state);
  }
  if (cmd === 'runtime_link_probe') return pending ? pending.promise : clone(probe);
  if (cmd === 'runtime_link_set') {
    if (writePending) return writePending.promise;
    if (refusal) return { ok: false, error: refusal };
    state = { ...clone(linked), label: args.label, tools: clone(linked.tools.filter(tool => args.allTools || args.tools.includes(tool.name))) };
    return clone(state);
  }
  if (cmd === 'runtime_link_clear') { state = clone(empty); return { ok: true, lane: 'example', enrolled: false, cleared: true }; }
  throw Error(cmd);
};
async function mount() { root = createRoot(document.getElementById('root')); await flush(() => root.render(React.createElement(LinkedBobServer, { invoke }))); }
async function unmount() { await flush(() => root.unmount()); }
async function enter() { await input('linked-bob-url', URL); await input('linked-bob-name', '-Home server'); await click('Check server'); }
const count = name => calls.filter(call => call.cmd === name).length;
(async () => {
  reset(); await mount();
  assert.match(text(), /A link gives this Bob’s agents the tools/);
  assert.equal(document.getElementById('linked-bob-url').placeholder, URL);
  assert.equal(button('Link'), undefined); await enter();
  assert.ok(text().includes(LINK_HTTP_WARNING)); assert.match(text(), /example-bob, version 1/);
  assert.equal(checks().length, 2); assert.ok(checks().every(node => node.checked));
  await click('Select none'); assert.ok(checks().every(node => !node.checked)); assert.ok(button('Link').disabled);
  await click('Select all'); await click('Link');
  assert.equal(count('runtime_link_set'), 0); assert.match(text(), /Link -Home server at http:\/\/bob-server.example:8443\/mcp/);
  assert.match(text(), /stops any reply in progress/); assert.ok(checks().every(node => node.closest('fieldset').disabled));
  await click('Cancel'); await click('Link'); await click('Confirm link');
  assert.deepEqual(calls.find(call => call.cmd === 'runtime_link_set').args, { url: URL, label: '-Home server', tools: null, allTools: true });
  assert.equal(count('runtime_link_set'), 1); assert.equal(count('runtime_link_status'), 2); assert.match(text(), /reachable/);
  await click('Remove link'); assert.equal(count('runtime_link_clear'), 0); await click('Cancel');
  await click('Remove link'); await click('Confirm removal'); assert.equal(count('runtime_link_clear'), 1); assert.ok(document.getElementById('linked-bob-url')); await unmount();

  reset({ ...linked, tools: [linked.tools[0]] }); await mount(); await click('Change');
  assert.deepEqual(checks().map(node => node.checked), [true,false]);
  await click('Link'); await click('Confirm link');
  assert.deepEqual(calls.find(call => call.cmd === 'runtime_link_set').args.tools, ['read']);
  assert.equal(calls.find(call => call.cmd === 'runtime_link_set').args.allTools, false); await unmount();

  reset(linked); await mount(); assert.match(text(), /Home server/); assert.match(text(), /Read a source/);
  assert.doesNotMatch(text(), /now describes|no longer offers/); await click('Check again'); assert.equal(count('runtime_link_status'), 2); await unmount();
  reset({ ...linked, reachable: false, check_error: { code: 'linked_server_unreachable', detail: unreachable }, tools: linked.tools.map(tool => ({ ...tool, state: 'unknown' })) });
  await mount(); assert.match(text(), /not reachable/); assert.ok(text().includes(unreachable)); assert.doesNotMatch(text(), /now describes|no longer offers/); await unmount();
  reset({ ...linked, tools: [{ ...linked.tools[0], state: 'changed' }, { ...linked.tools[1], state: 'missing' }] });
  await mount(); assert.match(text(), /The server now describes this tool differently/); assert.match(text(), /The server no longer offers this tool/); await unmount();

  for (const error of [
    { code: 'link_not_supported', detail: 'This runtime is older than the app. Update the runtime to link a Bob server.' },
    { code: 'link_this_pc_only', detail: 'Linking a Bob server is available only in This PC mode.' },
  ]) {
    reset({ error }); await mount(); assert.ok(text().includes(error.detail)); assert.equal(document.querySelectorAll('button,input').length, 0); await unmount();
  }
  reset(); await mount(); await enter(); refusal = { code: 'linked_tool_missing', detail: 'An enrolled or requested tool is no longer listed by the linked server.' };
  await click('Link'); await click('Confirm link'); assert.ok(text().includes(refusal.detail)); assert.equal(count('runtime_link_set'), 1); assert.ok(button('Cancel')); await unmount();

  reset(); await mount(); await input('linked-bob-url', URL); pending = deferred();
  await click('Check server'); assert.match(text(), /Asking the server…/); assert.ok(button('Check server').closest('fieldset').disabled);
  await flush(() => { button('Check server').click(); button('Check server').click(); }); assert.equal(count('runtime_link_probe'), 1);
  await flush(() => pending.resolve(clone(probe))); pending = null;
  await input('linked-bob-url', 'https://bob-server.example/mcp'); assert.equal(checks().length, 0); assert.equal(button('Link'), undefined); await unmount();

  reset(); await mount(); await enter(); await click('Link'); writePending = deferred();
  await click('Confirm link'); assert.match(text(), /Saving the link and restarting…/);
  assert.ok(button('Confirm link').disabled); assert.ok(button('Cancel').disabled);
  await flush(() => button('Confirm link').click()); assert.equal(count('runtime_link_set'), 1);
  state = clone(linked); await flush(() => writePending.resolve(clone(state))); writePending = null; await unmount();

  reset(); await mount(); await enter(); await click('Link');
  readError = { code: 'link_storage_failed', detail: 'The link could not be read or saved; check the runtime file permissions.' };
  await click('Confirm link'); assert.ok(text().includes(readError.detail));
  assert.ok(button('Remove link'), 'the successful save remains visible if its follow-up read fails');
  assert.equal(count('runtime_link_set'), 1); await unmount();

  // Core restart reads recover, while the explicit write is sent exactly once.
  reset(); await mount(); await enter(); await click('Link');
  const originalTimeout = global.setTimeout;
  global.setTimeout = (fn, ms, ...args) => originalTimeout(fn, Math.min(ms, 1), ...args);
  try {
    statusFailures = 1;
    await click('Confirm link'); await act(async () => { await new Promise(resolve => originalTimeout(resolve, 30)); });
    assert.equal(count('runtime_link_set'), 1); assert.equal(count('runtime_link_status'), 3); assert.ok(button('Change'));
    let attempts = 0; beginModelRestart(invoke);
    assert.equal(await retryModelRead(invoke, async () => { if (++attempts === 1) throw { code: 'core_restarting', detail: 'The core is restarting.' }; return 'ready'; }), 'ready');
    assert.throws(() => checkedModelCatalog({ capabilities: { warnings: ['models: core_restarting'] } }));
  } finally { global.setTimeout = originalTimeout; }
  await unmount();

  // The card belongs to signed-in owner Connection settings only.
  for (const identity of [
    { token_type: 'human', owner: 'example', actor: 'guest', sub: 'guest' },
    { token_type: 'human', owner: 'example', actor: 'example', sub: 'example' },
    { token_type: 'portal', sub: 'example', owner_controls_eligible: true },
    { token_type: 'portal', sub: 'example', owner_controls_eligible: false },
  ]) {
    const owner = identity.actor === 'example' || identity.owner_controls_eligible === true;
    reset();
    const settingsInvoke = async (cmd,args) => {
      if (cmd === 'portal_connection_get') return { mode: { value: 'this_pc' }, lane: { value: 'example' }, user: { value: '' }, host: { value: '' }, broker: { value: '' } };
      if (cmd === 'portal_profiles') return null;
      if (cmd === 'runtime_repair_status') return null;
      return invoke(cmd,args);
    };
    root = createRoot(document.getElementById('root'));
    await flush(() => root.render(React.createElement(SettingsView, { invoke: settingsInvoke, client: {}, hello: { identity }, catalog: null, profiles: null, onProfiles() {}, onReconnect() {}, appearance: DEFAULT_APPEARANCE, onAppearance() {}, pendingApprovals: 0 })));
    await click('Connection'); assert.equal(!!document.querySelector('[aria-label="Linked Bob server"]'), owner); await unmount();
  }
  console.log('AU12 UI: enrollment, probe, HTTP warning, grants, confirmation, status/drift, refusals, legacy/server mode, busy guards, restart recovery and owner placement PASS');
})().catch(error => { console.error(error); process.exit(1); });
