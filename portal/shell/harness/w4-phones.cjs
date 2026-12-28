'use strict';
const assert = require('node:assert/strict');
const { createHash } = require('node:crypto');
const { JSDOM } = require('jsdom');
const { phoneQr } = require('../src/portal/phone-qr.ts');
const fake = 'bob://pair?v=1&k=' + 'b7'.repeat(32) + '&r=https%3A%2F%2Frelay.example.org%2F&s=' + 'A'.repeat(22) + '&n=Bob';

// Each SVG was rasterized and decoded once with zbarimg. No external tools
// are needed by the harness. Run with --scan to repeat the round trip.
const sizes = [14,20,40,60,80,100,120,150,175,200,240,275,330,350,412];
const hashes = [
  '430c1111be52b72e433c','83958e47a279fe0ce84f','0f63b07f9ba8f3299a04',
  '94b39f1bcb72bdc5e562','e4ec6d7ba3f0c717d706','c0155f7543706a804746',
  '792bd2653dfafd8259c5','08245afd20b723b43d42','8eebe7cba6fd65e80a97',
  'dabe20e7cb8bccf5d60b','7d38c2d2e445b7a77ec1','749cd1415baf5472f99d',
  '9058dde935e3d8b97a27','b4eb07d974353c8d5ce0','f695f0d32c4bc67eda32','8413cdf520c06f767df8',
];
[...sizes.map(n => 'x'.repeat(n)), fake].forEach((text, i) => {
  const {size, path} = phoneQr(text);
  assert.equal(size, 25 + 4 * (i === 15 ? 8 : i + 1));
  assert.equal(createHash('sha256').update(path).digest('hex').slice(0,20), hashes[i]);
  if (process.argv.includes('--scan')) {
    const {execFileSync} = require('node:child_process');
    const svg = `<svg xmlns="http://www.w3.org/2000/svg" width="${size*8}" height="${size*8}" viewBox="0 0 ${size} ${size}"><path d="${path}"/></svg>`;
    const png = execFileSync('rsvg-convert', ['-b', 'white'], {input:svg});
    const scan = execFileSync('zbarimg', ['--quiet','--raw','-'], {input:png});
    assert.ok(scan.toString().trim() === text, 'scan ' + i);
  }
});
assert.throws(() => phoneQr('x'.repeat(413)), RangeError);
assert.equal(phoneQr('é'.repeat(8)).size, 33);

const dom = new JSDOM('<div id="root"></div>', {url:'http://localhost', pretendToBeVisual:true});
for (const key of ['window','document','HTMLElement','Event','MouseEvent','localStorage','sessionStorage']) global[key] = dom.window[key];
global.IS_REACT_ACT_ENVIRONMENT = true;
const React = require('react'), {act} = React, {createRoot} = require('react-dom/client');
const { SettingsView } = require('../src/portal/SettingsView.tsx');
const { createPortalClient } = require('../src/portal/portal-client.ts');
const { replacedProblems } = require('../src/portal/portal-protocol.ts');
const root = createRoot(document.getElementById('root'));
const $ = selector => document.querySelector(selector);
const text = () => $('.settings-pane').textContent;
const button = label => [...document.querySelectorAll('button')].find(b => b.textContent === label);
const flush = fn => act(async () => { await fn(); });
const click = label => flush(() => { assert.ok(button(label), label); button(label).click(); });
let time = new Date(2026,11,28,15,0).getTime(), seq = 0, hidden = false;
const timers = new Map();
Date.now = () => time;
window.setInterval = (fn, ms) => { timers.set(++seq,{fn,ms,at:time+ms}); return seq; };
window.clearInterval = id => timers.delete(id);
async function advance(ms) {
  const end = time + ms;
  for (;;) {
    const next = [...timers.values()].filter(t => t.at <= end).sort((a,b) => a.at-b.at)[0];
    if (!next) break;
    time = next.at;
    next.at += next.ms;
    await flush(next.fn);
  }
  time = end;
}
Object.defineProperty(document, 'hidden', {get: () => hidden});
const hide = value => flush(() => { hidden = value; document.dispatchEvent(new Event('visibilitychange')); });
let copied = false, leaked = false;
Object.defineProperty(navigator, 'clipboard', {value: {writeText: async link => { copied = link === fake; }}});
function check(value) {
  if (/bob:\/\/pair|A{22}/.test(value)) leaked = true;
}
for (const c of [console,window.console]) for (const name of ['info','debug','log','warn','error','trace']) {
  c[name] = (...args) => check(require('node:util').format(...args));
}
const put = window.Storage.prototype.setItem;
window.Storage.prototype.setItem = function(k,v) { check(k+v); put.call(this,k,v); };
function privateLink() {
  check(document.documentElement.outerHTML + document.title + window.location.href);
  check(JSON.stringify([localStorage,sessionStorage,replacedProblems]));
  assert.ok(!leaked, 'link stayed private');
}

const phone = {id:2**53-1, name:'Pixel 9', role:'approve', state:'waiting', digits:'0719', last_seen_at:null};
let rows = [], reads = 0, deletes = 0, inviteRole, inviteError, listError, lifetime = 540000, conflict;
const invoke = async (cmd, args) => {
  switch (cmd) {
    case 'portal_connection_get': return {mode:{value:'server'}, lane:{value:'fixture'},user:{value:''},host:{value:''},broker:{value:''}};
    case 'portal_phones_list_v1':
      reads++;
      if (listError) throw {code:listError, detail:fake};
      return {items:structuredClone(rows)};
    case 'portal_phones_invite_v1':
      inviteRole = args.role;
      if (inviteError) throw JSON.stringify({code:inviteError,detail:fake});
      return {link:fake, expires_at:new Date(time + lifetime).toISOString()};
    case 'portal_phones_allow_v1':
      if (conflict) { rows = []; throw {code:'gateway_http_404'}; }
      assert.deepEqual(args,{id:phone.id});
      return Object.assign(rows[0], {state:'allowed', digits:undefined});
    case 'portal_phones_update_v1':
      assert.deepEqual(Object.keys(args).sort(),['id','name','role']);
      return Object.assign(rows[0], args);
    case 'portal_phones_remove_v1':
      deletes++;
      return rows.splice(rows.findIndex(p => p.id === args.id),1)[0];
    default: return null;
  }
};
const client = createPortalClient(invoke);
const render = (old = false) => flush(() => root.render(React.createElement(SettingsView, {
  invoke, client, hello:{identity:{token_type:'portal', owner_controls_eligible:true, sub:'fixture', gateway:'fixture'},
    operations:old ? {} : {'phones.list':{contract_versions:[1],available:true}}},
  catalog:null, profiles:null, pendingApprovals:0, onProfiles(){}, onReconnect(){},
})));

(async () => {
  await render();
  assert.equal(button('Connection').nextElementSibling,button('Phones'));
  await click('Connection');
  assert.ok(!$('.phone-card'));
  await click('Manage phones, Telegram and Discord');
  assert.ok(text().includes('No phones yet.') && text().includes('Telegram and Discord'));
  assert.equal(reads,1);
  await advance(14999); assert.equal(reads,1);
  await advance(1); assert.equal(reads,2);
  await click('Add a phone');
  assert.ok($('.phone-invite input').checked);
  await click('Show code');
  assert.equal(inviteRole,'approve');
  assert.equal(document.querySelectorAll('.phone-invite svg path').length,1);
  assert.ok(text().includes('Works for 9 minutes, once.'));
  await click('Copy link'); assert.ok(copied); privateLink();
  const before = reads;
  await advance(1999); assert.equal(reads,before);
  await advance(1); assert.equal(reads,before+1);
  await hide(true); await advance(32000); assert.equal(reads,before+1);
  rows = [{...phone}];
  await hide(false);
  assert.ok(!$('.phone-invite') && text().includes('Allow Pixel 9?The phone should show 0719.'));
  assert.notEqual(document.activeElement,button('Allow'));
  const paused = reads;
  await advance(14999); assert.equal(reads,paused);
  await click('Allow');
  assert.ok(text().includes('Pixel 9 is connected.') && !button('Allow'));
  assert.ok(!text().includes('Not seen yet'));
  await click('Rename');
  await flush(() => {
    const input = $('.phone-device input');
    Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype,'value').set.call(input,'Kitchen tablet');
    input.dispatchEvent(new Event('input',{bubbles:true}));
  });
  await click('Save');
  assert.equal(rows[0].name,'Kitchen tablet');
  assert.ok(text().includes('Not seen yet'));
  await flush(() => {
    const select = $('.phone-device select');
    select.value = 'chat';
    select.dispatchEvent(new Event('change',{bubbles:true}));
  });
  assert.equal(rows[0].role,'chat');
  assert.equal($('.phone-device select').selectedOptions[0].textContent,'Can only chat');
  for (const [at,label] of [[time-119999,'Connected'],[new Date(2026,11,28,14,5),'Last seen today 14:05'],[new Date(2026,11,27,14,5),'Last seen 27 Dec']]) {
    rows[0].last_seen_at = new Date(at).toISOString();
    await hide(false); assert.ok($('.phone-device').textContent.includes(label));
  }
  await click('Remove');
  assert.ok(text().includes('Remove Kitchen tablet? It can no longer reach Bob.'));
  await click('Cancel'); assert.equal(deletes,0);
  await click('Remove'); await click('Remove'); assert.equal(deletes,1);
  assert.ok(text().includes('No phones yet.'));
  await click('Appearance');
  rows = [{...phone}];
  const away = reads;
  await advance(31000); assert.equal(reads,away);
  await click('Phones'); await click('Refuse');
  assert.equal(deletes,2);
  rows = [{...phone}]; await advance(15000);
  rows[0].state = 'allowed'; await click('Refuse');
  assert.equal(deletes,2); assert.ok(button('Rename'));
  rows = [{...phone}]; await advance(15000);
  conflict = true; await click('Allow');
  assert.ok(text().includes('No phones yet.') && !$('.phone-app [role=alert]'));
  await click('Add a phone');
  await flush(() => document.querySelectorAll('.phone-invite input')[1].click());
  lifetime = 3000;
  await click('Show code'); assert.equal(inviteRole,'chat');
  await advance(3000); assert.ok(text().includes('This code has expired.') && !button('Copy link'));
  const expired = reads; await advance(14000); assert.equal(reads,expired);
  await click('Make a new code'); await click('Close'); assert.ok(!$('.phone-invite'));
  await click('Add a phone');
  inviteError = 'gateway_http_503'; await click('Show code');
  assert.ok(text().includes("Bob's phone link is not running. Ask the person who looks after Bob's server."));
  privateLink();
  inviteError = null; await click('Show code');
  await click('Appearance'); await click('Phones'); assert.ok(!$('.phone-invite'));
  listError = 'gateway_http_403'; await hide(false);
  assert.ok(text().includes('Only the person who is signed in can add phones.') && !button('Add a phone'));
  listError = 'transport_unavailable'; await hide(false);
  assert.ok(text().includes('Could not reach Bob.'));
  await render(true);
  assert.ok(text().includes('This Bob is not ready for the phone app yet.') && !$('.phone-app'));
  const old = reads; await advance(31000); assert.equal(reads,old);
  await flush(() => root.unmount()); assert.equal(timers.size,0);
  privateLink();
  process.stdout.write('W4 Phones passed: QR versions 1–15 and link, visibility, pairing, decisions, editing, races, errors and privacy.\n');
})().catch(error => { process.stderr.write(error.stack+'\n'); process.exit(1); });
