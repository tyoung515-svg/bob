'use strict';
const assert = require('node:assert/strict');
const { JSDOM } = require('jsdom');
const dom = new JSDOM('<div id="root"></div>', { url: 'http://bob.example' });
for (const key of ['window', 'document', 'HTMLElement', 'Event', 'MouseEvent']) global[key] = dom.window[key];
global.IS_REACT_ACT_ENVIRONMENT = true;
const React = require('react'), { act } = React, { createRoot } = require('react-dom/client');
const { PhoneCard, PHONE_PRIVACY, DISCORD_PRIVACY, PHONE_AVAILABILITY } = require('../src/portal/PhoneCard.tsx');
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
    const next = [...timers.entries()].filter(([, t]) => t.at <= end).sort((a, b) => a[1].at - b[1].at)[0];
    if (!next) break;
    time = next[1].at;
    if (next[1].ms) next[1].at += next[1].ms; else timers.delete(next[0]);
    await flush(next[1].fn);
  }
  time = end;
}
const empty = kind => ({ ok: true, kind, enrolled: false, bot: null, account_ids: [], approvals: null, privacy_notice: kind === 'discord' ? DISCORD_PRIVACY : PHONE_PRIVACY });
const connected = kind => ({ ...empty(kind), enrolled: true, bot: { id: '1234567890123456789', username: kind === 'discord' ? 'Bob Phone' : 'owner_bot' }, approvals: 'notify' });
const TOKEN = 'ABCDEFGHIJKLMNOP.abcd.ZYXWVUTSRQPONMLK';
const ACCOUNT = '2234567890123456789';
const clone = value => JSON.parse(JSON.stringify(value));
const part = kind => document.querySelector(`[aria-label="${kind === 'discord' ? 'Discord' : 'Telegram'}"]`);
const text = kind => (kind ? part(kind) : document.body).textContent;
const button = (kind, label) => [...part(kind).querySelectorAll('button')].find(node => node.textContent === label);
const click = async (kind, label) => { assert.ok(button(kind, label), label); await flush(() => button(kind, label).click()); };
const count = (kind, cmd) => calls.filter(call => call.cmd === `runtime_channel_${cmd}` && call.args.kind === kind).length;
const deferred = () => { let resolve; const promise = new Promise(r => { resolve = r; }); return { promise, resolve }; };
let root, calls, state, failure, pending, statusPending, pairDuration, expectedToken;
function reset(telegram = empty('telegram'), discord = empty('discord')) {
  assert.equal(timers.size, 0); calls = []; state = { telegram: clone(telegram), discord: clone(discord) };
  failure = {}; pending = null; statusPending = null; pairDuration = 600; expectedToken = TOKEN;
}
const invoke = async (cmd, args) => {
  assert.ok(['telegram', 'discord'].includes(args.kind));
  assert.equal(args.lane, undefined, 'the page never chooses an owner');
  calls.push({ cmd, args: { ...args, ...(args.token ? { token: '[stdin only]' } : {}) }, at: time });
  const kind = args.kind;
  if (cmd === 'runtime_channel_status') {
    if (statusPending?.kind === kind) return statusPending.promise;
    if (state[kind].error) throw state[kind].error;
    return clone(state[kind]);
  }
  if (pending) return pending.promise;
  if (failure[kind]) {
    if (failure[kind].code === 'app_error') throw failure[kind];
    return { ok: false, error: failure[kind] };
  }
  if (cmd === 'runtime_channel_set_token') {
    assert.equal(args.token, expectedToken);
    state[kind] = { ...connected(kind), approvals: args.approvals }; return clone(state[kind]);
  }
  if (cmd === 'runtime_channel_pair') return { ok: true, kind, pair_code: 'ABCD2345', expires_at: time / 1000 + pairDuration, expires_in_seconds: pairDuration };
  if (cmd === 'runtime_channel_options') { state[kind].approvals = args.approvals; return clone(state[kind]); }
  if (cmd === 'runtime_channel_unpair') { state[kind].account_ids = state[kind].account_ids.filter(id => id !== args.accountId); return { ok: true, removed: true }; }
  if (cmd === 'runtime_channel_clear') { state[kind] = empty(kind); return { ok: true, cleared: true }; }
  throw Error('Unexpected phone command');
};
async function mount(server = false) { root = createRoot(document.getElementById('root')); await flush(() => root.render(React.createElement(PhoneCard, { invoke, server }))); }
async function unmount() { await flush(() => root.unmount()); assert.equal(timers.size, 0, 'leaving stops every timer'); }
async function token(kind, value = TOKEN) { await flush(() => {
  const node = document.getElementById(`phone-${kind}-token`);
  Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value').set.call(node, value);
  node.dispatchEvent(new Event('input', { bubbles: true }));
}); }
async function choose(kind, mode) { await flush(() => part(kind).querySelector(`input[value="${mode}"]`).click()); }
function noToken() {
  assert.ok([...document.querySelectorAll('input[type="password"]')].every(node => !node.value));
  assert.ok(!document.body.innerHTML.includes(expectedToken));
  const container = document.getElementById('root');
  const rootKey = Object.keys(container).find(k => k.startsWith('__reactContainer'));
  function check(fiber) {
    if (!fiber) return;
    if (fiber.type === PhoneCard) for (let hook = fiber.memoizedState; hook; hook = hook.next) {
      const value = hook.memoizedState;
      assert.notEqual(value, expectedToken, 'no credential in React state');
      if (value && typeof value === 'object' && !('current' in value) && !('create' in value)) assert.ok(!JSON.stringify(value).includes(expectedToken));
    }
    check(fiber.child); check(fiber.sibling);
  }
  check(container[rootKey]?.current ?? container[rootKey]?.stateNode?.current);
  assert.equal(window.localStorage.length, 0); assert.equal(window.sessionStorage.length, 0);
}
const oldDiscord = 'This Bob cannot connect Discord yet. Update Bob, then try again.';
const serviceFailure = { code: 'channel_service_failed', detail: 'The change was saved, but the phone service did not restart. Try again.' };
(async () => {

  for (const mode of ['notify', 'decide']) {
    reset(); await mount();
    assert.equal(document.querySelectorAll('input').length, 0, 'both unconnected parts start short');
    assert.ok(button('telegram', 'Connect Telegram')); assert.ok(button('discord', 'Connect Discord'));
    assert.equal(text().split(PHONE_AVAILABILITY).length - 1, 1);
    assert.ok(text('discord').includes(DISCORD_PRIVACY)); assert.ok(text('telegram').includes(PHONE_PRIVACY));
    await click('discord', 'Connect Discord');
    assert.equal(document.activeElement.id, 'phone-discord-token');
    assert.equal(part('discord').querySelectorAll('ol li').length, 3);
    for (const sentence of [
      "In the Discord Developer Portal, create an application, open its Bot page and copy the bot's token.",
      'Add the bot to a server you are in. A private server of your own is fine. Discord needs this before you can message the bot.',
      'Paste the token here and choose what the phone may do.',
      'Bob answers only in a direct message with the bot. It ignores messages in server channels. No switches under Privileged Gateway Intents are needed.',
      'The phone can also approve or reject, by typing the command each card shows.',
    ]) assert.ok(text('discord').includes(sentence));
    assert.equal(part('discord').querySelector('input[type="password"]').type, 'password');
    assert.ok([...part('discord').querySelectorAll('input[type="radio"]')].every(n => !n.checked));
    assert.ok(button('discord', 'Connect').disabled);
    await choose('discord', mode); await token('discord'); await click('discord', 'Connect'); noToken();
    assert.equal(state.discord.approvals, mode); assert.match(text('discord'), /connected as Bob Phone\./); assert.doesNotMatch(text('discord'), /@Bob/);
    assert.ok(button('telegram', 'Connect Telegram')); assert.match(document.activeElement.textContent, /bot is connected/);
    assert.doesNotMatch(text('discord'), /own account/, 'only the route Discord documents is offered');
    await unmount();
  }

  // A token pasted with spaces around it is sent without them; spaces alone are no token.
  for (const kind of ['telegram', 'discord']) {
    reset(); await mount(); await click(kind, `Connect ${kind === 'discord' ? 'Discord' : 'Telegram'}`); await choose(kind, 'notify');
    await token(kind, `  ${TOKEN} `); await click(kind, 'Connect'); noToken();
    assert.equal(count(kind, 'set_token'), 1); assert.match(text(kind), /The bot is connected as/); await unmount();
    reset(); await mount(); await click(kind, `Connect ${kind === 'discord' ? 'Discord' : 'Telegram'}`); await choose(kind, 'notify');
    await token(kind, '   '); await click(kind, 'Connect'); noToken();
    assert.equal(count(kind, 'set_token'), 0); assert.match(part(kind).querySelector('[role="alert"]').textContent, /^Paste the bot token/);
    assert.equal(part(kind).querySelector('input[value="notify"]').checked, true); await unmount();
  }

  for (const [code, detail] of [
    ['discord_token_rejected', "Discord rejected that token. Reset the token on your application's Bot page, copy the new one and try again."],
    ['discord_unreachable', 'Discord could not be reached from this PC. Check the internet connection and try again.'],
    ['invalid_token', "That does not look like a Discord bot token. Copy the whole token from your application's Bot page in the Discord Developer Portal."],
    ['app_error', 'The PC could not start the phone action.'],
  ]) {
    reset(); await mount(); await click('discord', 'Connect Discord'); await choose('discord', 'decide');
    if (code === 'invalid_token') expectedToken = 'wrong-shape';
    await token('discord', expectedToken); failure.discord = { code, detail }; await click('discord', 'Connect'); noToken();
    assert.equal(part('discord').querySelector('input[value="decide"]').checked, true);
    assert.equal(part('discord').querySelector('[role="alert"]').textContent, detail);
    assert.equal(document.activeElement.getAttribute('role'), 'alert'); await unmount();
  }

  reset(connected('telegram'), connected('discord')); await mount();
  assert.match(text('telegram'), /@owner_bot/); assert.match(text('discord'), /Bob Phone/);
  await click('discord', 'Pair a phone'); assert.match(text('discord'), /10:00 left/);
  assert.ok(text('discord').includes('https://discord.com/users/1234567890123456789'));
  assert.ok(text('discord').includes('This opens the bot\'s profile, where you can start the message.'));
  assert.match(text('discord'), /Open Discord on the phone, open a direct message with the bot, and send it this code\./);
  assert.doesNotMatch(text('discord'), /t\.me/);
  await advance(2000); assert.equal(count('discord', 'status'), 1); assert.match(text('discord'), /9:58 left/);
  state.discord.account_ids = [ACCOUNT]; await advance(1000);
  assert.equal(count('telegram', 'status'), 1); assert.equal(count('discord', 'status'), 2);
  assert.match(text('discord'), /The phone is paired/); assert.ok(text('discord').includes(ACCOUNT)); assert.equal(timers.size, 0);
  assert.ok(text('discord').includes('A number is what Discord gives for each account, not a name.'));
  await click('discord', 'Remove'); assert.equal(calls.find(c => c.cmd === 'runtime_channel_unpair').args.accountId, ACCOUNT);
  assert.match(text('discord'), /No phones are paired/);
  await choose('discord', 'decide'); await click('discord', 'Save phone choice'); assert.equal(state.discord.approvals, 'decide'); assert.equal(state.telegram.approvals, 'notify');
  await unmount();

  for (const kind of ['discord', 'telegram']) {

    const other = kind === 'discord' ? 'telegram' : 'discord';
    reset(connected('telegram'), connected('discord')); await mount(); await click(other, 'Pair a phone');
    await click(kind, 'Disconnect'); assert.equal(count(kind, 'clear'), 0);
    assert.ok(text(kind).includes(`Disconnecting ${kind === 'discord' ? 'Discord' : 'Telegram'} stops the bot, unpairs every phone, and removes the token from this PC.`));
    assert.equal(document.activeElement, button(kind, 'Confirm disconnect'));
    await click(kind, 'Cancel'); assert.ok(document.activeElement === button(kind, 'Disconnect'), `Cancel focus: ${document.activeElement.tagName} ${document.activeElement.textContent}`);
    await click(kind, 'Disconnect'); await click(kind, 'Confirm disconnect');
    assert.ok(button(kind, `Connect ${kind === 'discord' ? 'Discord' : 'Telegram'}`)); assert.ok(state[other].enrolled);
    assert.match(text(other), /bot is connected/); assert.match(text(other), /ABCD2345/);
    assert.equal(count(other, 'clear'), 0); await unmount();
  }

  reset(connected('telegram'), connected('discord')); pairDuration = 4; await mount(); await click('discord', 'Pair a phone');
  await advance(3000); assert.match(text('discord'), /0:01 left/); await advance(1000);
  assert.doesNotMatch(text('discord'), /ABCD2345|https:\/\/discord.com\/users/); assert.match(text('discord'), /code expired/);
  assert.equal(timers.size, 0); const expiredCalls = calls.length; await advance(9000); assert.equal(calls.length, expiredCalls); await unmount();

  // Starting pairing on the other part moves polling and removes the old displayed code.
  reset(connected('telegram'), connected('discord')); await mount(); await click('telegram', 'Pair a phone'); await advance(3000);
  await click('discord', 'Pair a phone'); assert.doesNotMatch(text('telegram'), /ABCD2345/);
  const telegramReads = count('telegram', 'status'); await advance(3000); assert.equal(count('telegram', 'status'), telegramReads);
  assert.equal(count('discord', 'status'), 2);
  statusPending = { kind: 'discord', ...deferred() }; await advance(3000);
  const beforeLeaving = calls.length; await unmount(); await flush(() => statusPending.resolve(connected('discord'))); await advance(9000); assert.equal(calls.length, beforeLeaving);

  reset(connected('telegram')); await mount(); await click('discord', 'Connect Discord'); await choose('discord', 'notify'); await token('discord');
  pending = deferred(); await click('discord', 'Connect'); noToken();
  assert.ok(button('telegram', 'Pair a phone').disabled); assert.match(text('discord'), /Connecting…/);
  await flush(() => { button('telegram', 'Pair a phone').click(); button('discord', 'Connect').click(); });
  assert.equal(count('telegram', 'pair'), 0); assert.equal(count('discord', 'set_token'), 1);
  await flush(() => pending.resolve(connected('discord'))); pending = null; noToken(); await unmount();
  reset(connected('telegram'), connected('discord')); await mount(); pending = deferred();
  // Click both before React paints disabled controls: the synchronous shared guard still wins.
  await flush(() => { button('discord', 'Pair a phone').click(); button('telegram', 'Pair a phone').click(); });
  assert.equal(count('discord', 'pair'), 1); assert.equal(count('telegram', 'pair'), 0);
  await flush(() => pending.resolve({ pair_code: 'ABCD2345', expires_at: time / 1000 + 600, expires_in_seconds: 600 })); pending = null; await unmount();

  for (const action of ['set_token', 'options', 'unpair', 'pair', 'clear']) {
    reset(connected('telegram'), action === 'set_token' ? empty('discord') : { ...connected('discord'), account_ids: [ACCOUNT] }); await mount();
    failure.discord = serviceFailure;
    if (action === 'set_token') { await click('discord', 'Connect Discord'); await choose('discord', 'decide'); await token('discord'); await click('discord', 'Connect'); noToken(); }
    if (action === 'options') { await choose('discord', 'decide'); await click('discord', 'Save phone choice'); }
    if (action === 'unpair') await click('discord', 'Remove');
    if (action === 'pair') await click('discord', 'Pair a phone');
    if (action === 'clear') { await click('discord', 'Disconnect'); await click('discord', 'Confirm disconnect'); }
    assert.equal(part('discord').querySelector('[role="alert"]').textContent, serviceFailure.detail);
    const first = calls.find(c => c.cmd === `runtime_channel_${action}`);
    failure.discord = null; if (action === 'set_token') await token('discord'); await click('discord', 'Retry'); noToken();
    assert.equal(count('discord', action), 2); assert.deepEqual(calls.filter(c => c.cmd === first.cmd)[1].args, first.args);
    assert.ok(state.telegram.enrolled); await unmount();
  }
  for (const code of ['channel_not_available', 'channel_not_supported']) {
    reset(connected('telegram'), { error: { code, detail: oldDiscord } }); await mount();
    assert.ok(text('discord').includes(oldDiscord)); assert.equal(part('discord').querySelectorAll('input,button').length, 0);
    assert.ok(button('telegram', 'Pair a phone')); await unmount();
  }
  reset({ error: { code: 'channel_not_supported', detail: 'This Bob is older than the app. Update Bob to connect a phone.' } }, { error: { code: 'channel_not_supported', detail: oldDiscord } });
  await mount(); assert.equal(document.querySelectorAll('input,button').length, 0); assert.ok(text('discord').includes(oldDiscord)); await unmount();
  reset(); await mount(true); assert.equal(calls.length, 0); assert.equal(document.querySelectorAll('input,button').length, 0);
  assert.match(text(), /Set up a phone on the Bob server itself/); await unmount();
  const source = fs.readFileSync(require.resolve('../src/portal/PhoneCard.tsx'), 'utf8');
  assert.doesNotMatch(source, /localStorage|sessionStorage|console\./);
  Date.now = originalNow;
  console.log('AU15 UI: independent links, Discord setup/choices/refusals, token clearing, focus, 19-digit profile/account ids, pairing/poll/expiry cleanup, options, isolated disconnects, retries, older Bob, server and shared action guard PASS');
})().catch(error => { Date.now = originalNow; console.error(error); process.exit(1); });
