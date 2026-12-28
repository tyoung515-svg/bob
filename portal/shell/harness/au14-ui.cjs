'use strict';
const assert = require('node:assert/strict');
const { JSDOM } = require('jsdom');
const dom = new JSDOM('<div id="root"></div>', { url: 'http://bob.example' });
for (const key of ['window', 'document', 'HTMLElement', 'Event', 'MouseEvent']) global[key] = dom.window[key];
global.IS_REACT_ACT_ENVIRONMENT = true;
const React = require('react'), { act } = React, { createRoot } = require('react-dom/client');
const { PhoneCard, PHONE_PRIVACY, PHONE_AVAILABILITY } = require('../src/portal/PhoneCard.tsx');
const { SettingsView, DEFAULT_APPEARANCE } = require('../src/portal/SettingsView.tsx');
const fs = require('node:fs');
const originalNow = Date.now;
let time = 1800000000000, timerId = 0;
const timers = new Map();
Date.now = () => time;
window.setInterval = (fn, ms) => { const id = ++timerId; timers.set(id, { fn, ms, at: time + ms }); return id; };
window.clearInterval = id => timers.delete(id);
window.setTimeout = (fn, ms) => { const id = ++timerId; timers.set(id, { fn, ms: 0, at: time + ms }); return id; };
window.clearTimeout = id => timers.delete(id);
const flush = async (fn = () => {}) => act(async () => { await fn(); await Promise.resolve(); });
async function advance(ms) {
  const end = time + ms;
  for (;;) {
    const next = [...timers.entries()].filter(([,t]) => t.at <= end).sort((a,b) => a[1].at - b[1].at)[0];
    if (!next) break;
    time = next[1].at;
    if (next[1].ms) next[1].at += next[1].ms; else timers.delete(next[0]);
    await flush(next[1].fn);
  }
  time = end;
}
const empty = { ok: true, enrolled: false, bot: null, paired_accounts: [], account_ids: [], approvals: null, privacy_notice: PHONE_PRIVACY };
const connected = { ...empty, enrolled: true, bot: { id: '12345', username: 'owner_bot' }, approvals: 'notify' };
const TOKEN = '12345:abcdefghijklmnopqrst';
const clone = value => JSON.parse(JSON.stringify(value));
const text = () => document.body.textContent;
const buttons = label => [...document.querySelectorAll('button')].filter(node => node.textContent === label);
const button = label => buttons(label)[0];
const click = async label => { assert.ok(button(label), label); await flush(() => button(label).click()); };
const count = name => calls.filter(call => call.cmd === name && call.args?.kind === 'telegram').length;
const deferred = () => { let resolve; const promise = new Promise(r => { resolve = r; }); return { promise, resolve }; };
let root, calls, state, failure, pending, statusPending, pairDuration;
function reset(value = empty) { calls = []; state = clone(value); failure = null; pending = null; statusPending = null; pairDuration = 600; assert.equal(timers.size, 0); }
const invoke = async (cmd, args) => {
  // Keep only redacted test receipts; even the harness never records the credential.
  calls.push({ cmd, args: args && { ...args, ...(args.token ? { token: '[stdin only]' } : {}) }, at: time });
  if (args?.kind === 'discord') {
    if (state.error) throw state.error;
    return clone(empty);
  }
  if (cmd === 'runtime_channel_status') {
    if (statusPending) return statusPending.promise;
    if (state.error) throw state.error;
    return clone(state);
  }
  if (pending) return pending.promise;
  if (failure) return { ok: false, error: failure };
  if (cmd === 'runtime_channel_set_token') {
    assert.equal(args.token, TOKEN);
    state = { ...clone(connected), approvals: args.approvals };
    return clone(state);
  }
  if (cmd === 'runtime_channel_pair') return { ok: true, pair_code: 'ABCD2345', expires_at: time / 1000 + pairDuration, expires_in_seconds: pairDuration };
  if (cmd === 'runtime_channel_options') { state.approvals = args.approvals; return clone(state); }
  if (cmd === 'runtime_channel_unpair') { state.account_ids = state.account_ids.filter(id => id !== args.accountId); state.paired_accounts = []; return { ok: true, removed: true }; }
  if (cmd === 'runtime_channel_clear') { state = clone(empty); return { ok: true, cleared: true }; }
  throw Error(cmd);
};
async function mount(server = false) { root = createRoot(document.getElementById('root')); await flush(() => root.render(React.createElement(PhoneCard, { invoke, server }))); if (button('Connect Telegram')) await click('Connect Telegram'); }
async function unmount() { await flush(() => root.unmount()); assert.equal(timers.size, 0, 'all card timers stop on leaving'); }
async function token(value = TOKEN) { await flush(() => {
  const node = document.getElementById('phone-telegram-token');
  Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value').set.call(node, value);
  node.dispatchEvent(new Event('input', { bubbles: true }));
}); }
async function choose(mode) { await flush(() => document.querySelector(`input[value="${mode}"]`).click()); }
function noToken() {
  assert.ok(!document.getElementById('phone-telegram-token')?.value, 'password field is cleared');
  assert.ok(!document.body.innerHTML.includes(TOKEN));
  const container = document.getElementById('root');
  const rootKey = Object.keys(container).find(k => k.startsWith('__reactContainer'));
  function checkFiber(fiber) {
    if (!fiber) return;
    if (fiber.type === PhoneCard) {
      for (let hook = fiber.memoizedState; hook; hook = hook.next) {
        assert.notEqual(hook.memoizedState, TOKEN, 'no token in React state');
        if (hook.memoizedState && typeof hook.memoizedState === 'object' && !('current' in hook.memoizedState) && !('create' in hook.memoizedState)) {
          assert.ok(!JSON.stringify(hook.memoizedState).includes(TOKEN), 'no token in structured React state');
        }
      }
    }
    checkFiber(fiber.child); checkFiber(fiber.sibling);
  }
  checkFiber(container[rootKey]?.current ?? container[rootKey]?.stateNode?.current);
  assert.equal(window.localStorage.length, 0); assert.equal(window.sessionStorage.length, 0);
}
(async () => {
  for (const mode of ['notify', 'decide']) {
    reset(); await mount();
    assert.equal(document.querySelectorAll('ol li').length, 3);
    assert.equal(document.querySelector('input[type="password"]').getAttribute('type'), 'password');
    assert.ok([...document.querySelectorAll('input[type="radio"]')].every(node => !node.checked));
    assert.ok(button('Connect').disabled); assert.ok(text().includes(PHONE_PRIVACY)); assert.ok(text().includes(PHONE_AVAILABILITY));
    await choose(mode); await token(); await click('Connect'); noToken();
    assert.equal(calls.find(c => c.cmd === 'runtime_channel_set_token').args.approvals, mode);
    assert.match(text(), /@owner_bot/); assert.match(text(), /No phones are paired/);
    assert.match(document.activeElement.textContent, /bot is connected/);
    await unmount();
  }
  for (const [code, detail] of [
    ['telegram_token_rejected', 'Telegram rejected that token. Copy the current token from BotFather and try again.'],
    ['telegram_unreachable', 'Telegram could not be reached from this PC. Check the internet connection and try again.'],
    ['app_error', 'The PC could not start the phone action.'],
  ]) {
    reset(); await mount(); await choose('decide'); await token(); failure = { code, detail };
    await click('Connect'); noToken(); assert.equal(document.querySelector('input[value="decide"]').checked, true);
    assert.equal(document.querySelector('[role="alert"]').textContent, detail);
    assert.equal(document.activeElement.getAttribute('role'), 'alert'); await unmount();
  }
  reset(connected); await mount(); await click('Pair a phone');
  assert.match(text(), /ABCD2345/); assert.match(text(), /10:00 left/);
  assert.match(text(), /https:\/\/t.me\/owner_bot\?start=ABCD2345/);
  assert.match(text(), /Open Telegram on the phone, find the bot, and send it this code\./);
  await advance(2000); assert.equal(count('runtime_channel_status'), 1); assert.match(text(), /9:58 left/);
  state.account_ids = ['9223372036854775807'];
  await advance(1000); assert.equal(count('runtime_channel_status'), 2); assert.match(text(), /9223372036854775807/);
  assert.doesNotMatch(text(), /ABCD2345/); assert.match(text(), /The phone is paired/); assert.equal(timers.size, 0);
  await click('Remove'); assert.equal(calls.find(c => c.cmd === 'runtime_channel_unpair').args.accountId, '9223372036854775807');
  assert.match(text(), /No phones are paired/);
  await choose('decide'); await click('Save phone choice'); assert.equal(state.approvals, 'decide');
  await click('Disconnect'); assert.equal(count('runtime_channel_clear'), 0); assert.match(text(), /stops the bot, unpairs every phone, and removes the token/);
  assert.equal(document.activeElement, button('Confirm disconnect'));
  await click('Cancel'); assert.equal(count('runtime_channel_clear'), 0);
  await click('Disconnect'); await click('Confirm disconnect'); assert.equal(count('runtime_channel_clear'), 1); noToken(); assert.ok(button('Connect Telegram')); await unmount();

  reset(connected); pairDuration = 4; await mount(); await click('Pair a phone'); await advance(3000);
  // The read made while a code is showing leaves the message and the buttons alone.
  assert.equal(count('runtime_channel_status'), 2); assert.match(text(), /pairing code is ready/); assert.ok(!button('Pair a phone').disabled);
  assert.match(text(), /0:01 left/); await advance(1000); assert.doesNotMatch(text(), /ABCD2345/); assert.match(text(), /code expired/);
  assert.equal(timers.size, 0); const reads = count('runtime_channel_status'); await advance(9000); assert.equal(count('runtime_channel_status'), reads); await unmount();
  reset(connected); await mount(); await click('Pair a phone'); await click('Pair a phone'); assert.equal(count('runtime_channel_pair'), 2); await unmount(); await advance(9000);

  // One write at a time, and the field is empty even before a result arrives.
  reset(); await mount(); await choose('notify'); await token(); pending = deferred();
  await click('Connect'); noToken(); assert.match(text(), /Connecting…/); assert.ok(button('Connect').disabled);
  await flush(() => { button('Connect').click(); button('Connect').click(); }); assert.equal(count('runtime_channel_set_token'), 1);
  await flush(() => pending.resolve(clone(connected))); pending = null; noToken(); await unmount();

  const serviceFailure = { code: 'channel_service_failed', detail: 'The channel change was saved, but its service operation failed; retry the command.' };
  reset(); await mount(); await choose('decide'); await token(); failure = serviceFailure; await click('Connect'); noToken();
  assert.match(text(), /Paste the token again/); await token(); failure = null; await click('Retry');
  assert.equal(state.approvals, 'decide'); noToken(); await unmount();
  for (const action of ['options', 'unpair', 'clear']) {
    reset({ ...connected, account_ids: ['11223344'], paired_accounts: [11223344] }); await mount(); failure = serviceFailure;
    if (action === 'options') { await choose('decide'); await click('Save phone choice'); }
    if (action === 'unpair') await click('Remove');
    if (action === 'clear') { await click('Disconnect'); await click('Confirm disconnect'); }
    assert.equal(document.querySelector('[role="alert"]').textContent, serviceFailure.detail);
    const first = calls.find(c => c.cmd === `runtime_channel_${action}`); failure = null; await click('Retry');
    assert.equal(count(`runtime_channel_${action}`), 2);
    assert.deepEqual(calls.filter(c => c.cmd === first.cmd)[1].args, first.args); await unmount();
  }
  reset({ error: { code: 'channel_not_supported', detail: 'This Bob is older than the app. Update Bob to connect a phone.' } });
  await mount(); assert.match(text(), /older than the app/); assert.equal(document.querySelectorAll('input,button').length, 0); assert.ok(text().includes(PHONE_PRIVACY)); await unmount();
  reset(); await mount(true); assert.match(text(), /Set up a phone on the Bob server itself/); assert.equal(calls.length, 0); assert.equal(document.querySelectorAll('input,button').length, 0); await unmount();

  // Leaving also cancels a polling request's UI work; no follow-up calls are started.
  reset(connected); await mount(); await click('Pair a phone'); statusPending = deferred(); await advance(3000);
  const before = calls.length; await unmount(); await flush(() => statusPending.resolve(clone(connected))); await advance(9000); assert.equal(calls.length, before);

  // Both experiences expose the card to the signed-in owner; guests do not get controls.
  for (const experience of ['simple','pro']) for (const mode of ['this_pc','server']) for (const owner of [true,false]) {
    reset();
    const settingsInvoke = async (cmd,args) => {
      if (cmd === 'portal_connection_get') return { mode: { value: mode }, lane: { value: 'owner' }, user: { value: '' }, host: { value: '' }, broker: { value: '' } };
      if (['portal_profiles','runtime_repair_status'].includes(cmd)) return null;
      if (cmd === 'runtime_link_status') return { ok: true, enrolled: false };
      return invoke(cmd,args);
    };
    root = createRoot(document.getElementById('root'));
    await flush(() => root.render(React.createElement(SettingsView, { invoke: settingsInvoke, client: {}, hello: { identity: { token_type: 'human', owner: 'owner', actor: owner ? 'owner' : 'guest', sub: owner ? 'owner' : 'guest' } }, catalog: null, profiles: null, onProfiles() {}, onReconnect() {}, appearance: { ...DEFAULT_APPEARANCE, experience }, onAppearance() {}, pendingApprovals: 0 })));
    await click('Connection'); assert.equal(!!document.querySelector('[aria-label="Phone"]'), owner);
    if (owner && mode === 'server') assert.equal(count('runtime_channel_status'), 0);
    await click('Appearance'); const left = calls.length; await advance(9000); assert.equal(calls.length, left); await unmount();
  }
  const source = fs.readFileSync(require.resolve('../src/portal/PhoneCard.tsx'), 'utf8');
  assert.doesNotMatch(source, /localStorage|sessionStorage|console\./);
  Date.now = originalNow;
  console.log('AU14 UI: setup, both choices, refusals, token clearing, focus, pairing/countdown/expiry/poll cleanup, exact account ids, removal, options, confirmed disconnect, service retries, older Bob, server, owner placement and busy guard PASS');
})().catch(error => { Date.now = originalNow; console.error(error); process.exit(1); });
