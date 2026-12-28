'use strict';
process.env.TZ = 'America/New_York';
const assert = require('node:assert/strict');
const { JSDOM } = require('jsdom');
const dom = new JSDOM('<div id="root"></div>', { url: 'http://bob.example' });
for (const key of ['window', 'document', 'HTMLElement', 'Event', 'MouseEvent']) global[key] = dom.window[key];
global.IS_REACT_ACT_ENVIRONMENT = true;
const React = require('react'), { act } = React, { createRoot } = require('react-dom/client');
const { PhoneCard, PHONE_PRIVACY, DISCORD_PRIVACY } = require('../src/portal/PhoneCard.tsx');
const originalNow = Date.now, originalTime = Date.prototype.toLocaleTimeString, originalDate = Date.prototype.toLocaleString;
Date.prototype.toLocaleTimeString = function (_, options) { return originalTime.call(this, 'en-GB', options); };
Date.prototype.toLocaleString = function (_, options) { return originalDate.call(this, 'en-GB', options); };
const START = Date.UTC(2026, 10, 20, 16), SINCE = Date.UTC(2026, 10, 20, 15, 15) / 1000;
let time = START, timerId = 0, hidden = false;
const timers = new Map();
Date.now = () => time;
Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => hidden ? 'hidden' : 'visible' });
window.setInterval = (fn, ms) => { const id = ++timerId; timers.set(id, { fn, ms, at: time + ms }); return id; };
window.clearInterval = id => timers.delete(id);
window.setTimeout = (fn, ms) => { const id = ++timerId; timers.set(id, { fn, ms: 0, at: time + ms }); return id; };
window.clearTimeout = id => timers.delete(id);
const flush = async (fn = () => {}) => act(async () => { await fn(); await Promise.resolve(); });
async function advance(ms) {
  const end = time + ms;
  for (;;) {
    const next = [...timers.entries()].filter(([, t]) => t.at <= end).sort((a, b) => a[1].at - b[1].at)[0];
    if (!next) break;
    time = next[1].at;
    if (next[1].ms) next[1].at += next[1].ms; else timers.delete(next[0]);
    await flush(next[1].fn);
  }
  time = end;
}
const kinds = ['telegram', 'discord'];
const title = kind => kind === 'discord' ? 'Discord' : 'Telegram';
const empty = kind => ({ ok: true, kind, enrolled: false, bot: null, account_ids: [], approvals: null, privacy_notice: kind === 'discord' ? DISCORD_PRIVACY : PHONE_PRIVACY, link: null });
const connected = (kind, state = 'online') => ({ ...empty(kind), enrolled: true, bot: { id: '1234567890123456789', username: kind === 'discord' ? 'Bob Phone' : 'owner_bot' }, approvals: 'notify', account_ids: ['2234567890123456789'], link: state ? { state, since: SINCE } : null });
const TOKEN = 'ABCDEFGHIJKLMNOP.abcd.ZYXWVUTSRQPONMLK';
const clone = value => JSON.parse(JSON.stringify(value));
const part = kind => document.querySelector(`[aria-label="${title(kind)}"]`);
const text = kind => part(kind).textContent;
const line = kind => part(kind).querySelector('[aria-live="polite"]');
const button = (kind, label) => [...part(kind).querySelectorAll('button')].find(node => node.textContent === label);
const click = async (kind, label) => { assert.ok(button(kind, label), label); await flush(() => button(kind, label).click()); };
const count = (kind, cmd = 'status') => calls.filter(call => call.cmd === `runtime_channel_${cmd}` && call.args.kind === kind).length;
const deferred = () => { let resolve, reject; const promise = new Promise((r, j) => { resolve = r; reject = j; }); return { promise, resolve, reject }; };
let root, calls, state, failures, pending, statusPending, activeReads, maxReads;
function reset(telegram = empty('telegram'), discord = empty('discord')) {
  assert.equal(timers.size, 0); time = START; hidden = false; calls = []; state = { telegram: clone(telegram), discord: clone(discord) };
  failures = {}; pending = null; statusPending = null; activeReads = 0; maxReads = 0;
}
const invoke = async (cmd, args) => {
  const kind = args.kind;
  assert.ok(kinds.includes(kind)); assert.equal(args.lane, undefined);
  if (args.token) assert.equal(args.token, TOKEN, 'trimmed token reaches IPC');
  calls.push({ cmd, args: { ...args, ...(args.token ? { token: '[stdin only]' } : {}) }, at: time });
  if (cmd === 'runtime_channel_status') {
    activeReads++; maxReads = Math.max(maxReads, activeReads);
    try {
      if (statusPending?.kind === kind) return await statusPending.promise;
      if (failures[kind]) throw failures[kind];
      return clone(state[kind]);
    } finally { activeReads--; }
  }
  if (pending) return pending.promise;
  if (failures[kind]) return { ok: false, error: failures[kind] };
  if (cmd === 'runtime_channel_set_token' || cmd === 'runtime_channel_options') {
    state[kind].approvals = args.approvals; state[kind].link = { state: 'connecting', since: SINCE };
    return clone(state[kind]);
  }
  if (cmd === 'runtime_channel_pair') return { ok: true, pair_code: 'ABCD2345', expires_at: time / 1000 + 600, expires_in_seconds: 600 };
  if (cmd === 'runtime_channel_clear') { state[kind] = empty(kind); return { ok: true, cleared: true }; }
  throw Error('Unexpected phone command');
};
async function mount(server = false) { root = createRoot(document.getElementById('root')); await flush(() => root.render(React.createElement(PhoneCard, { invoke, server }))); }
async function unmount() { await flush(() => root.unmount()); assert.equal(timers.size, 0, 'no timer survives unmount'); }
async function token(kind, value) { await flush(() => {
  const node = document.getElementById(`phone-${kind}-token`);
  Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value').set.call(node, value);
  node.dispatchEvent(new Event('input', { bubbles: true }));
}); }
async function choose(kind, mode) { await flush(() => part(kind).querySelector(`input[value="${mode}"]`).click()); }
function noToken() {
  assert.ok([...document.querySelectorAll('input[type="password"]')].every(node => !node.value));
  assert.ok(!document.body.innerHTML.includes(TOKEN));
  const container = document.getElementById('root');
  const rootKey = Object.keys(container).find(k => k.startsWith('__reactContainer'));
  function check(fiber) {
    if (!fiber) return;
    if (fiber.type === PhoneCard) for (let hook = fiber.memoizedState; hook; hook = hook.next) {
      const value = hook.memoizedState;
      assert.notEqual(value, TOKEN);
      if (value && typeof value === 'object' && !('current' in value) && !('create' in value)) assert.ok(!JSON.stringify(value).includes(TOKEN), 'no token in React state');
    }
    check(fiber.child); check(fiber.sibling);
  }
  check(container[rootKey]?.current ?? container[rootKey]?.stateNode?.current);
  assert.equal(window.localStorage.length, 0); assert.equal(window.sessionStorage.length, 0);
}
const rejected = kind => kind === 'telegram'
  ? 'Telegram refused the bot token, so the bot is off. Paste a new token from BotFather to turn it on again.'
  : "Discord refused the bot token, so the bot is off. Reset the token on your application's Bot page in the Discord Developer Portal and paste the new one.";
function only(kind, status) { reset(kind === 'telegram' ? status : empty('telegram'), kind === 'discord' ? status : empty('discord')); }
function pass(name) { console.log(`AU16 UI: ${name} PASS`); }
(async () => {
  for (const kind of kinds) {
    const name = kind === 'telegram' ? '@owner_bot' : 'Bob Phone';
    for (const mode of ['online', 'connecting', 'token_rejected', 'stopped', null, 'absent']) {
      const status = connected(kind, mode === 'absent' ? null : mode); if (mode === 'absent') delete status.link;
      only(kind, status); await mount();
      const expected = mode === 'online' ? `Online as ${name}.` : mode === 'connecting'
        ? `Connecting as ${name}. This usually takes a few seconds. If it stays like this, check this PC's internet connection.`
        : mode === 'token_rejected' ? `${rejected(kind)} Off since 10:15.`
        : mode === 'stopped' ? 'The bot is off: its service on this PC stopped. Off since 10:15.'
        : `The bot is connected as ${name}.`;
      assert.equal(line(kind).textContent, expected); assert.equal(line(kind).getAttribute('role'), 'status');
      assert.equal(Boolean(button(kind, 'Use new token')), mode === 'token_rejected');
      assert.equal(part(kind).querySelectorAll('input[type="password"]').length, mode === 'token_rejected' ? 1 : 0);
      assert.equal(Boolean(button(kind, 'Start it again')), mode === 'stopped');
      for (const control of ['Pair a phone', 'Disconnect', 'Save phone choice', 'Remove']) assert.ok(button(kind, control), control);
      assert.equal(part(kind).querySelectorAll('input[type="radio"]').length, 2);
      if (mode === 'stopped' || mode === 'token_rejected') assert.equal(line(kind).querySelector('time').dateTime, '2026-11-20T15:15:00.000Z');
      if (!mode || mode === 'absent') { await advance(90000); assert.equal(count(kind), 1); assert.equal(timers.size, 0); }
      await unmount();
    }
    only(kind, { ...connected(kind, 'stopped'), link: { state: 'stopped', since: SINCE - 86400 } }); await mount();
    assert.equal(line(kind).querySelector('time').textContent, '19 Nov 2026, 10:15');
    assert.equal(line(kind).querySelector('time').dateTime, '2026-11-19T15:15:00.000Z'); await unmount();
    pass(`${kind}: all state sentences, controls, legacy and local time`);

    only(kind, connected(kind, 'token_rejected')); await mount(); await choose(kind, 'decide');
    await token(kind, `  ${TOKEN}  `); pending = deferred(); await click(kind, 'Use new token'); noToken();
    assert.equal(count(kind, 'set_token'), 1);
    assert.equal(calls.find(c => c.cmd === 'runtime_channel_set_token').args.approvals, 'notify');
    assert.ok(button(kind, 'Pair a phone').disabled);
    assert.match(text(kind), /Saving the new token…/);
    await flush(() => pending.resolve({ ...connected(kind, 'connecting') })); pending = null;
    // Not the first-connection sentence: the phones are still paired.
    assert.match(text(kind), /The new token was saved\. The bot is starting\./); assert.doesNotMatch(text(kind), /Pair a phone to use it/);
    assert.equal(part(kind).querySelector('input[value="decide"]').checked, true); noToken(); await unmount();
    for (const failure of [{ code: 'invalid_token', detail: 'Token refused.' }, { code: 'channel_service_failed', detail: 'Service failed.' }]) {
      only(kind, connected(kind, 'token_rejected')); await mount(); failures[kind] = failure;
      await token(kind, TOKEN); await click(kind, 'Use new token'); noToken();
      assert.equal(part(kind).querySelector('[role="alert"]').textContent, failure.detail); await unmount();
    }
    only(kind, connected(kind, 'token_rejected')); await mount();
    await token(kind, '   '); await click(kind, 'Use new token'); noToken(); assert.equal(count(kind, 'set_token'), 0);
    assert.equal(part(kind).querySelector('[role="alert"]').textContent, kind === 'telegram' ? 'Paste the bot token from BotFather.' : "Paste the bot token from your application's Bot page in the Discord Developer Portal.");
    await token(kind, TOKEN); const detached = document.getElementById(`phone-${kind}-token`); await unmount(); assert.equal(detached.value, '');
    only(kind, connected(kind, 'token_rejected')); await mount(); pending = deferred();
    await token(kind, TOKEN); await click(kind, 'Use new token'); noToken();
    await flush(() => pending.reject({ code: 'app_error', detail: 'Transport failed.' })); pending = null; noToken();
    assert.equal(part(kind).querySelector('[role="alert"]').textContent, 'Transport failed.'); await unmount();
    pass(`${kind}: replacement token trimmed, cleared, refused empty and cleared on unmount`);

    only(kind, connected(kind, 'stopped')); await mount(); await choose(kind, 'decide'); await click(kind, 'Start it again');
    assert.equal(calls.find(c => c.cmd === 'runtime_channel_options').args.approvals, 'notify');
    assert.match(text(kind), /The bot is starting again\./); assert.doesNotMatch(text(kind), /phone choice was saved/);
    assert.equal(part(kind).querySelector('input[value="decide"]').checked, true); assert.equal(state[kind].approvals, 'notify');
    assert.ok(!button(kind, 'Save phone choice').disabled); await unmount();
    pass(`${kind}: restart uses saved choice and preserves unsaved radios`);

    only(kind, connected(kind, 'connecting')); await mount();
    await advance(4999); assert.equal(count(kind), 1); await advance(1); assert.equal(count(kind), 2);
    state[kind].link.state = 'online'; await advance(5000); assert.equal(count(kind), 3); assert.match(line(kind).textContent, /^Online/);
    await advance(29999); assert.equal(count(kind), 3); await advance(1); assert.equal(count(kind), 4);
    state[kind].link.state = 'connecting'; await advance(30000); assert.equal(count(kind), 5); assert.match(line(kind).textContent, /^Connecting/);
    await advance(5000); assert.equal(count(kind), 6); await unmount();
    for (const mode of ['online', 'token_rejected', 'stopped']) {
      only(kind, connected(kind, mode)); await mount(); await advance(29999); assert.equal(count(kind), 1);
      await advance(1); assert.equal(count(kind), 2); await unmount();
    }
    pass(`${kind}: 5s connecting and 30s other states with transitions`);

    only(kind, connected(kind, 'connecting')); await mount(); hidden = true; await advance(20000); assert.equal(count(kind), 1);
    hidden = false; await advance(5000); assert.equal(count(kind), 2);
    pending = deferred(); await click(kind, 'Pair a phone'); const before = count(kind); await advance(30000); assert.equal(count(kind), before);
    await flush(() => pending.resolve({ pair_code: 'ABCD2345', expires_at: time / 1000 + 600, expires_in_seconds: 600 })); pending = null;
    state[kind].link.state = 'online'; await advance(3000); assert.equal(count(kind), before + 1); assert.match(line(kind).textContent, /^Online/);
    await advance(27000); assert.equal(count(kind), before + 10, 'only pairing reads every 3s');
    await unmount();
    pass(`${kind}: hidden/busy suppression and pairing answers update link without extra reads`);

    only(kind, connected(kind, 'connecting')); await mount(); await choose(kind, 'decide');
    failures[kind] = { code: 'channel_service_failed', detail: 'Keep this error.' }; await click(kind, 'Save phone choice');
    const beforeHtml = part(kind).innerHTML, beforeFocus = document.activeElement;
    await advance(5000); assert.equal(part(kind).innerHTML, beforeHtml); assert.equal(document.activeElement, beforeFocus);
    failures[kind] = null; state[kind].link.state = 'online'; await advance(5000);
    assert.match(line(kind).textContent, /^Online/); assert.equal(document.activeElement, beforeFocus);
    assert.equal(part(kind).querySelector('[role="alert"]').textContent, 'Keep this error.');
    assert.equal(part(kind).querySelector('input[value="decide"]').checked, true);
    await click(kind, 'Pair a phone'); state[kind].account_ids.push('99'); await advance(3000);
    assert.match(text(kind), /The phone is paired/); await choose(kind, 'decide');
    const focus = button(kind, 'Pair a phone'); focus.focus(); state[kind].link.state = 'connecting'; await advance(30000);
    assert.match(text(kind), /The phone is paired/); assert.equal(document.activeElement, focus);
    assert.equal(part(kind).querySelector('input[value="decide"]').checked, true); await unmount();
    pass(`${kind}: failed read changes nothing; success preserves error/note/focus/unsaved choice`);

    only(kind, connected(kind, 'connecting')); await mount(); statusPending = { kind, ...deferred() };
    await advance(5000); assert.equal(activeReads, 1); await advance(20000); assert.equal(count(kind), 2, 'pending read is not repeated');
    assert.equal(document.querySelectorAll('input[type="password"]').length, 0);
    await unmount(); const callsBefore = calls.length; await flush(() => statusPending.resolve(connected(kind))); await advance(90000); assert.equal(calls.length, callsBefore);
    only(kind, connected(kind, 'connecting')); await mount(); state[kind] = empty(kind); await advance(5000); assert.equal(timers.size, 0);
    const reads = count(kind); await advance(60000); assert.equal(count(kind), reads); await unmount();
    pass(`${kind}: single-flight, pending unmount and unenrolment timer cleanup`);
  }
  reset(connected('telegram', 'connecting'), connected('discord', 'connecting')); await mount();
  statusPending = { kind: 'telegram', ...deferred() }; await advance(5000); assert.equal(activeReads, 1); assert.equal(count('discord'), 1);
  await flush(() => statusPending.resolve(connected('telegram', 'connecting'))); statusPending = null;
  assert.equal(count('discord'), 2); assert.equal(maxReads, 1);
  await advance(5000); assert.equal(count('telegram'), 3); assert.equal(count('discord'), 3); assert.equal(maxReads, 1); await unmount();
  for (const kind of kinds) {
    const other = kind === 'telegram' ? 'discord' : 'telegram';
    reset(connected('telegram'), connected('discord')); state[other].link.state = 'connecting'; await mount();
    await advance(5000); state[other].link.state = 'online'; await advance(5000);
    await advance(20000); assert.equal(count(kind), 2, 'other state transition does not reset the 30s cadence'); await unmount();

    reset(connected('telegram'), connected('discord')); await mount(); await click(other, 'Pair a phone');
    statusPending = { kind: other, ...deferred() }; await advance(3000); await advance(27000);
    assert.equal(count(kind), 1, 'background waits behind pairing read'); assert.equal(activeReads, 1);
    await flush(() => statusPending.resolve(connected(other))); statusPending = null;
    assert.equal(count(kind), 2); assert.equal(maxReads, 1); await unmount();

    only(kind, connected(kind, 'token_rejected')); await mount(); statusPending = { kind, ...deferred() };
    await advance(30000); await token(kind, TOKEN); await click(kind, 'Use new token'); noToken();
    assert.equal(count(kind, 'set_token'), 0, 'owner action waits for status single-flight');
    await flush(() => statusPending.resolve(connected(kind, 'token_rejected'))); statusPending = null;
    assert.equal(count(kind, 'set_token'), 1); noToken(); await unmount();
  }
  reset(); await mount(); await advance(90000); assert.equal(calls.length, 2); assert.equal(timers.size, 0); await unmount();
  reset(connected('telegram'), connected('discord')); await mount(true); await advance(90000); assert.equal(calls.length, 0); assert.equal(timers.size, 0); await unmount();
  pass('independent cadence, shared pairing/action single-flight, immediate token clearing; no reads for unenrolled/server');
  const source = require('node:fs').readFileSync(require.resolve('../src/portal/PhoneCard.tsx'), 'utf8');
  assert.doesNotMatch(source, /localStorage|sessionStorage|console\./);
})().then(() => {
  Date.now = originalNow; Date.prototype.toLocaleTimeString = originalTime; Date.prototype.toLocaleString = originalDate;
}).catch(error => { console.error(error); process.exit(1); });

