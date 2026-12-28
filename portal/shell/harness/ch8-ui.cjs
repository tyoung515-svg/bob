'use strict';

const assert = require('node:assert/strict');
const { JSDOM } = require('jsdom');
const dom = new JSDOM('<div id="root"></div>', { url: 'http://localhost', pretendToBeVisual: true });
for (const name of ['window', 'document', 'HTMLElement', 'Event', 'MouseEvent', 'KeyboardEvent', 'localStorage']) {
  global[name] = dom.window[name];
}
global.IS_REACT_ACT_ENVIRONMENT = true;
const tauriEvents = require.resolve('@tauri-apps/api/event');
require.cache[tauriEvents] = { id: tauriEvents, filename: tauriEvents, loaded: true, exports: { listen: async () => () => {} } };
const React = require('react');
const { act } = React;
const { createRoot } = require('react-dom/client');
const PortalApp = require('../src/portal/PortalApp.tsx').default;
const { PcModeRow } = require('../src/portal/PcAccess.tsx');

const conversation = { id: 'phone-chat', title: 'Phone request fixture', face_id: 'assistant' };
const faces = [{ id: 'assistant', name: 'Assistant' }];
const origin = { channel: 'telegram', decided_at: new Date(2026, 10, 23, 14, 32).getTime() / 1000 };
const fixture = {
  request: {
    id: 'phone-request', task_id: 'phone-task', agent: 'assistant', conversation_id: conversation.id,
    operation: 'pc.info', args: {}, expires_at: Date.now() / 1000 + 600,
  },
  mode: 'approve', root: null, until: null, protected_reason: null, running: false,
};
const legacy = { requests: [fixture], outcomes: {} };
const baseOutcome = { agent: 'assistant', operation: 'pc.info', conversation_id: conversation.id, time: origin.decided_at };
const rejected = 'Rejected from Telegram at 14:32.';
const running = 'Approved once from Telegram. Running on this PC.';
const off = 'Approved once from Telegram, but this request needs a decision on this PC: phone approvals are turned off on this PC.';
const needs = () => document.querySelector('#needs-you');
const writes = [];
let queue = legacy, savedPreference, root;
async function invoke(command, args) {
  switch (command) {
    case 'portal_connection_get': return { connection_configured: true, mode: { value: 'this_pc' } };
    case 'portal_hello': return { identity: { sub: 'ch8', gateway: 'fixture', faces, may_touch: [], may_not_touch: [] }, server: { boot: 'fixture' }, gaps: [] };
    case 'portal_catalog': return { faces, models: [], backends: [], capabilities: { actions: [], warnings: [] } };
    case 'portal_conversations': return { items: [conversation], limit: 50, offset: 0, excluded: 0 };
    case 'portal_conversation_open': return { conversation, messages: [], has_more: false };
    case 'portal_pins': return {};
    case 'pc_poll': return queue;
    case 'pc_phone_approvals':
      if (args?.enabled !== undefined) {
        savedPreference = args.enabled;
        writes.push(savedPreference);
      }
      return savedPreference ?? true;
    case 'pc_decide': throw new Error('The UI must not claim or decide a phone approval.');
    default: throw new Error('Unsupported fixture ' + command);
  }
}

const flush = (run) => act(async () => { if (run) await run(); });
async function button(name) {
  const node = [...document.querySelectorAll('button')].find(node => node.textContent.trim() === name);
  assert.ok(node, name);
  await flush(() => node.click());
}
async function publish(next) {
  queue = next;
  await flush(() => window.dispatchEvent(new Event('bob-pc-changed')));
}
async function mount() {
  root = createRoot(document.getElementById('root'));
  await flush(() => root.render(React.createElement(PortalApp, { invoke, profiles: null, onProfiles() {} })));
}
async function unmount() {
  if (root) await flush(() => root.unmount());
  root = undefined;
}
async function openSwitch() {
  await button('Settings');
  await button('Approvals');
  const control = document.querySelector('[aria-label="PC access"] [role="switch"]');
  assert.ok(control);
  assert.equal(control.closest('label').textContent.trim(), 'Let my phone approve and set PC access');
  assert.equal(control.disabled, false);
  return control;
}

(async () => {
  await mount();
  await button('Needs you');
  assert.ok(needs().querySelector('[data-need-id="pc:phone-request"]'));
  assert.doesNotMatch(needs().textContent, /Approved once from|Rejected from|Finished PC requests/);
  console.log('CH8 older runtime: ordinary pending card and no phone text PASS');

  await publish({ requests: [fixture], outcomes: {
    [fixture.request.id]: { ...baseOutcome, status: 'denied', reason: rejected, phone_rejection: origin },
  } });
  assert.equal(needs().querySelector('[data-need-id="pc:phone-request"]'), null, 'cached rejection leaves pending');
  assert.match(needs().querySelector('[aria-label="Finished PC requests"]').textContent, /denied · Rejected from Telegram at 14:32\./);
  console.log(rejected);

  await publish({ requests: [{ ...fixture, running: true, phone_approval: { ...origin, review_reason: null } }], outcomes: {} });
  assert.equal(needs().querySelector('[aria-label="Running on this PC"] [role="status"]').textContent, running);
  assert.equal(needs().querySelector('[data-need-id="pc:phone-request"]'), null, 'running is not waiting for you');
  console.log(running);

  await publish({ requests: [], outcomes: {
    [fixture.request.id]: { ...baseOutcome, status: 'done', phone_approval: origin },
  } });
  const finished = needs().querySelector('[aria-label="Finished PC requests"]');
  assert.match(finished.textContent, /done · Approved once from Telegram/);
  console.log(finished.querySelector('li p').textContent);

  let control = await openSwitch();
  assert.equal(control.checked, true);
  await flush(() => control.click());
  assert.equal(control.checked, false);
  await unmount();
  await mount();
  control = await openSwitch();
  assert.equal(control.checked, false, 'native off setting survives remount');
  await button('Needs you');

  await publish({ requests: [{ ...fixture, phone_approval: { ...origin, review_reason: 'phone approvals are turned off on this PC.' } }], outcomes: {} });
  const review = needs().querySelector('[data-need-id="pc:phone-request"]');
  assert.ok(review.textContent.includes(off));
  assert.equal([...review.querySelectorAll('button')].find(node => node.textContent === 'Approve').disabled, false);
  assert.equal([...review.querySelectorAll('button')].find(node => node.textContent === 'Deny').disabled, false);
  console.log(off);

  const protectedReason = 'The requested folder must be an existing directory.';
  await publish({ requests: [{ ...fixture, phone_approval: { ...origin, channel: 'discord', review_reason: protectedReason } }], outcomes: {} });
  assert.ok(needs().textContent.includes('Approved once from Discord, but this request needs a decision on this PC: ' + protectedReason));
  control = await openSwitch();
  await flush(() => control.click());
  assert.equal(control.checked, true);
  await unmount();
  await mount();
  assert.equal((await openSwitch()).checked, true, 'native on setting survives remount');
  assert.deepEqual(writes, [false, true]);
  await unmount();
  root = createRoot(document.getElementById('root'));
  const modeQueue = { requests: [], outcomes: {}, mode_grants: [{
    conversation_id: conversation.id, mode: 'yolo', folder: 'C:' + String.fromCharCode(92) + 'task',
    until: Date.now() / 1000 + 1800, phone_origin: origin,
  }] };
  await flush(() => root.render(React.createElement(PcModeRow, {
    queue: modeQueue, conversationId: conversation.id, invoke, refresh: async () => {},
  })));
  const mode = document.getElementById('pc-access-control').textContent;
  assert.match(mode, /PC yolo.*Set from Telegram at .*Ends at/);
  assert.ok(mode.includes(modeQueue.mode_grants[0].folder));
  await unmount();
  dom.window.close();
  console.log('CH8 UI: Telegram and Discord decisions, removal from pending, normal native buttons, switch defaults/on/off/remount PASS');
})().catch(async error => {
  console.error(error);
  await unmount();
  dom.window.close();
  process.exitCode = 1;
});
