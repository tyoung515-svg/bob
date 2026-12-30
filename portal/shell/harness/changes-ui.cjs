'use strict';
// What a reply changed: the line under it, the view beside the chat, the versions, the card, and folders on this PC.
// The server is harness/changes-server.cjs, which answers after the agreed form.
const assert = require('node:assert/strict');
const { JSDOM } = require('jsdom');
const dom = new JSDOM('<div id="root"></div>', { url: 'http://localhost', pretendToBeVisual: true });
for (const key of ['window', 'document', 'HTMLElement', 'Element', 'Node', 'Event', 'MouseEvent', 'KeyboardEvent', 'CustomEvent', 'localStorage', 'navigator'])
  Object.defineProperty(global, key, { value: dom.window[key], configurable: true });
global.self = global.window;
global.IS_REACT_ACT_ENVIRONMENT = true;
global.ResizeObserver = class { observe() {} disconnect() {} };
Object.defineProperty(global, 'crypto', { value: require('node:crypto').webcrypto, configurable: true });
const Module = require('node:module'), load = Module._load;
Module._load = function (request, ...rest) {
  if (request === '@tauri-apps/api/event') return { listen: async () => () => {} };
  return load.call(this, request, ...rest);
};
const React = require('react'), { act, createElement: el, useState } = React, { createRoot } = require('react-dom/client');
const { changesServer } = require('./changes-server.cjs');
const sample = require('./fixtures/changes-sample.json');
const { ChangesContext, ChangesStore, changesFiles, lookAgain, pcRecord, undoHere, useChangesStore } = require('../src/portal/changes.ts');
const { ChangesPane, ReplyChanges } = require('../src/portal/ChangesView.tsx');
const { DiffBlock } = require('../src/portal/DiffBlock.tsx');
const { ReplySteps } = require('../src/portal/ReplySteps.tsx');
const { PcWork } = require('../src/portal/PcLink.tsx');
const { PageWindows } = require('../src/portal/page-window.ts');
const { PageWindow } = require('../src/portal/PageWindow.tsx');
const { BuilderApprovalCard } = require('../src/portal/BuilderApprovalCard.tsx');
const { NewChatsStart } = require('../src/portal/SettingsView.tsx');

const CHAT = sample.list.conversation_id, pause = ms => new Promise(done => setTimeout(done, ms));
const flush = (fn = () => {}) => act(async () => { await fn(); await pause(5); });
async function until(what, ms = 5000) {
  const end = Date.now() + ms;
  for (;;) { const found = what(); if (found) return found; if (Date.now() > end) throw new Error('never: ' + what + '\n' + document.body.textContent.slice(0, 1500)); await flush(() => pause(20)); }
}
const $ = (s, root = document) => root.querySelector(s), $$ = (s, root = document) => [...root.querySelectorAll(s)];
const button = (text, root = document) => $$('button', root).find(b => b.textContent.trim() === text || b.getAttribute('aria-label') === text);
const press = async (text, root) => { const b = await until(() => button(text, root)); await flush(() => { b.focus(); b.click(); }); return b; };
const words = (root = document.body) => root.textContent.replace(/\s+/g, ' ');

const operations = Object.fromEntries(['builder.approve', 'builder.mode.set', 'owner.status', 'owner.begin', 'owner.confirm'].map(name => [name, { contract_versions: [1, 2], version: 2, implemented: true, available: true }]));
const catalog = { faces: [], models: [], backends: [], capabilities: { operations, actions: [], warnings: [] } };
const run = (_operation, _resource, action) => action();
const client = server => ({
  builderApprovalGet: async id => server.get(id), builderApprove: async (...args) => server.approve(...args),
  ownerStatus: async () => ({ owner_session: { active: true, expires_at: Date.now() / 1000 + 900, allowed_operations: ['builder.approve', 'builder.mode.set'] } }),
  builderModeGet: async id => { if (id !== 'new-chats' || server.old) throw JSON.stringify({ code: 'gateway_http_422', detail: 'invalid_args' }); return { ...server.start }; },
  builderModeSet: async args => { server.pressed.push(['mode', args]); return server.start = { conversation_id: args.conversation_id, mode: args.mode, revision: args.expected_revision + 1 }; },
});
/** One chat with its line under a reply and the view beside it, wired like PortalApp. */
function Chat({ api, outcomes = {}, undo = async () => ({}), on = true, revision, ended = 1, children }) {
  const store = useChangesStore(api, CHAT, 'me', on, true, revision, ended), [target, see] = useState(null);
  const asked = reply => ({ 'req-one': 'Put the tax into the budget', 'req-since': 'Tidy up' })[reply] ?? '';
  return el(ChangesContext.Provider, { value: store && { store, outcomes, run, undo, see, asked } },
    el('div', { id: 'chat' }, children), el('div', { id: 'side' }, target && el(ChangesPane, { conversation: CHAT, turn: 0, ...target })));
}
const line = reply => el('article', { key: reply, id: reply }, el(ReplyChanges, { reply }));

(async () => {
  let root;
  const show = async element => { if (root) await act(async () => root.unmount()); root = createRoot($('#root')); await act(async () => { root.render(element); await pause(5); }); };
  const fresh = () => { const server = changesServer(sample, CHAT); return [server, client(server)]; };

  // ---- the line under a reply ----
  let [server, api] = fresh();
  await show(el(Chat, { api }, ['req-command', 'req-one', 'req-undone', 'req-nothing', 'req-none'].map(line)));
  const names = id => $$('button', $('#' + id)).map(b => b.textContent);
  await until(() => $('#req-one .change-line'));
  assert.match(words($('#req-one')), /1 file changed \+5 −1 lines/);
  assert.deepEqual(names('req-one'), ['See changes', 'Undo']);
  assert.match(words($('#req-command')), /2 files changed so far/); assert.deepEqual(names('req-command'), ['See changes'], 'nothing to press while Bob works on it');
  assert.deepEqual(names('req-undone'), ['See changes', 'Undo', 'Bring it back']);
  assert.match(words($('#req-nothing')), /No way back for this one/); assert.deepEqual(names('req-nothing'), ['See changes']);
  assert.equal($('#req-none').textContent, '', 'a reply without changes has no line');

  // Undo asks nothing, says what became of it, and is itself taken back.
  const undo = button('Undo', $('#req-one')); await flush(() => { undo.focus(); undo.click(); });
  await until(() => button('Bring it back', $('#req-one')));
  assert.deepEqual(server.pressed.map(p => p.slice(0, 2)), [['undo-80bf9d09b59eb1ed4a0bb6a47d4b901d', 'allow_once']]);
  assert.match(words($('#req-one')), /1 file changed, taken back/); assert.match($('#req-one [role=status]').textContent, /budget\.py is back as it was\./);
  assert.ok($('#req-one').contains(document.activeElement), 'the keyboard stays there');
  await press('Bring it back', $('#req-one')); await until(() => button('Undo', $('#req-one')));
  assert.notEqual(server.pressed[0][2], server.pressed[1][2], 'every press has a key of its own');

  // What was changed since stays and is named, in Bob's words.
  await show(el(Chat, { api }, line('req-since')));
  await press('Undo'); await until(() => $('.change-said'));
  assert.match($('.change-said').textContent, /budget\.py is back as it was\. notes\.txt stays: somebody changed the same lines since\. style\.css stays: a later reply/);
  // A refusal, a cut and a lost line.
  server.next = sample.presses.refused.answer; await press('Undo');
  assert.match((await until(() => $('.change-said.warn[role=alert]'))).textContent, /still working on this reply/);
  server.next = 'timeout_no_reply'; await press('Undo'); await until(() => /did not answer/.test($('.change-said')?.textContent));
  const lost = server.pressed.at(-1)[2]; await press('Undo'); await until(() => !/did not answer/.test($('.change-said')?.textContent ?? 'did not answer'));
  assert.equal(server.pressed.at(-1)[2], lost, 'a press without an answer goes out again as the same press');
  assert.ok(!document.body.textContent.includes('timeout'), 'no words of the program');

  // ---- reading: not more than needed ----
  [server, api] = fresh();
  await show(el(Chat, { api }, line('req-one'))); await until(() => $('.change-line'));
  assert.deepEqual(server.asked, ['changes-' + CHAT]);
  for (let n = 0; n < 6; n++) { lookAgain(CHAT); lookAgain('another chat'); }
  await flush(() => pause(300)); assert.equal(server.asked.length, 1, 'at most every two seconds');
  server.list.replies.find(r => r.reply === 'req-one').line = '7 files changed so far'; server.list.revision = 'next';
  await until(() => /7 files changed so far/.test(words())); assert.equal(server.asked.length, 2, 'many steps, one look');
  assert.ok(['fs_write', 'fs_edit', 'fs_delete', 'fs_move', 'shell_run', 'checkpoint_restore'].every(changesFiles)); assert.ok(!['fs_read', 'builder_wait', 'pc_write', 'web_search'].some(changesFiles));

  // ---- an older Bob ----
  [server, api] = fresh(); server.old = true;
  const steps = { request_id: 'req-one', steps: [{ n: 1, text: 'Changed budget.py', ok: true, tool: 'fs_edit' }] };
  const old = el(ReplySteps, { key: 's', owner: '', chat: CHAT, id: 'm1', metadata: steps, showChanges: true });
  const pcSteps = { step1: { status: 'done', operation: 'pc.edit', conversation_id: CHAT, path: '/home/me/a.txt', diff: '@@ -1 +1 @@\n-a\n+b', undo: 'possible', time_ms: 5 } };
  const queue = { link: { state: 'online' }, requests: [], outcomes: pcSteps }, pc = { queue, conversationId: CHAT, invoke: async () => ({}), refresh: async () => {} };
  await show(el(Chat, { api, outcomes: pcSteps }, [line('req-one'), old, el(PcWork, { key: 'p', ...pc })])); await until(() => server.asked.length);
  await flush(() => pause(50));
  assert.equal($('.change-line'), null); assert.match($('.reply-changes').textContent, /Changed budget\.py/, 'as today'); assert.ok(!button('See changes'));
  for (let n = 0; n < 3; n++) lookAgain(CHAT); await flush(() => pause(2100)); assert.equal(server.asked.length, 1, 'it is not asked again and again');
  // The same reply with a record: the names stand in the line, and only there.
  [server, api] = fresh(); await show(el(Chat, { api }, [line('req-one'), old])); await until(() => $('.change-line')); assert.equal($('.reply-changes'), null);

  // ---- the view ----
  [server, api] = fresh();
  await show(el(Chat, { api }, ['req-kinds', 'req-many', 'req-picture', 'req-since', 'req-one', 'req-command'].map(line)));
  await press('See changes', await until(() => $('#req-kinds .change-line')));
  const side = $('#side');
  await until(() => $('.pc-diff .add', side));
  assert.equal($('h2', side).textContent, '3 files changed');
  assert.deepEqual($$('.change-files li', side).map(li => $('.what', li).textContent + ' ' + $('.name', li).textContent), ['New test_budget.py', 'Deleted old.txt', 'Moved plan.md']);
  assert.ok($('.change-files', side).compareDocumentPosition($('.change-file', side)) & 4, 'the files are on top');
  // The arrow keys go through the files.
  const first = $('.change-files button', side); first.focus();
  await flush(() => first.dispatchEvent(new dom.window.KeyboardEvent('keydown', { key: 'ArrowDown', bubbles: true })));
  assert.equal(document.activeElement, $$('.change-files button', side)[1]); await until(() => /old\.txt/.test($('.change-file h3', side).textContent) && $('.change-file .pc-diff .del', side));
  // One file, not the others.
  await press('Undo this file', side); await until(() => button('Bring this file back', side));
  assert.equal(server.pressed.at(-1)[0], 'undo-42e2c71d6681b6b4a38bb20437d213b3-1'); assert.match($('h2', side).textContent, /3 files changed, 1 taken back/);
  assert.equal($$('.change-files .undone', side).length, 1); assert.match($('.change-file .change-said', side).textContent, /notes\/old\.txt is back/);
  await press('Undo all', side); await until(() => /, taken back/.test($('h2', side).textContent)); await press('Bring all back', side); await until(() => $('h2', side).textContent === '3 files changed');
  // All 24 files, the list has only 20; then a picture, a file somebody changed since, and lines with their numbers.
  await press('See changes', $('#req-many')); await until(() => $$('.change-files li', side).length === 24); assert.ok(!/more file/.test(words(side)));
  await press('See changes', $('#req-picture')); await until(() => $$('.change-pictures img', side).length === 2); assert.match($('img', side).src, /^data:image\/png;base64,/); assert.ok(!button('Undo this file', side), 'one file has one Undo');
  await press('See changes', $('#req-since')); await until(() => /Changed since in other places/.test(words(side))); assert.match(words(side), /“Tidy up”/);
  await press('See changes', $('#req-one')); await until(() => $('.pc-diff .del[data-n="3"]', side));
  assert.deepEqual($$('.pc-diff .add', side).map(l => l.dataset.n), ['3', '4', '5', '6', '7']); assert.ok(!/^\d/.test($('.pc-diff .add', side).textContent), 'the numbers are not part of the text');
  await press('See changes', $('#req-command')); await until(() => /No way back for git here\./.test(words(side))); assert.match(words(side), /Changed by a command\./); assert.match(words(side), /Bob is still working on this reply\./);

  // ---- versions ----
  server.list.replies.find(r => r.reply === 'req-command').running = false;
  Object.assign(server.list.replies.find(r => r.reply === 'req-command'), { undo: 'undo-f28873f0d3cf55d15ec7a431eab88f46' });
  Object.assign(server.records['change-f28873f0d3cf55d15ec7a431eab88f46'].replies[0], { running: false }); server.list.revision = 'v'; await flush(() => pause(2100)); lookAgain(CHAT);
  await press('All versions', side);
  await until(() => button('Go back to before this', side));
  assert.match(words(side), /8 replies changed at least \d+ files in this chat/); assert.match(words(side), /Put the tax into the budget/);
  const row = $$('.change-versions > li', side)[1]; server.pressed.length = 0;
  await press('Go back to before this', row); assert.match(words(row), /takes this reply back and the one after it, the newest first/); assert.ok(!button('Go back', row), 'only what this Bob can do');
  assert.ok(row.contains(document.activeElement));
  await press('Go back, keep my files', row); await until(() => $('.change-said', side));
  assert.deepEqual(server.pressed.map(p => p[0]), ['undo-f28873f0d3cf55d15ec7a431eab88f46', 'undo-80bf9d09b59eb1ed4a0bb6a47d4b901d'], 'the newest first'); assert.match($('.change-said', side).textContent, /^2 replies are taken back\.$/);
  // A Bob who can go back in one step says first what else would go.
  const many = server.list.replies.find(r => r.reply === 'req-many'); many.before = 'before-' + many.id; server.before[many.before] = { names: ['notes.txt', 'img/logo.png'], count: 2, command: { names: [], count: 0 }, display: { title: 'Go back', lines: ['Somebody else changed these since, and that goes too: notes.txt.', 'Changed in the chat "Garden", and that goes too: img/logo.png.'], scope: '' } }; server.list.revision = 'w'; await flush(() => pause(2100)); lookAgain(CHAT);
  await until(() => server.asked.filter(id => id.startsWith('changes-')).length > 5); await flush();
  const third = () => $$('.change-versions > li', side)[2];
  await press('Go back to before this', third()); await until(() => /Somebody else changed these since, and that goes too: notes\.txt\.Changed in the chat "Garden", and that goes too: img\/logo\.png\./.test(words(third()))); assert.ok(button('Go back, keep my files', third())); assert.match(button('Go back', third()).className, /caution/);
  await press('Go back', third()); await until(() => /as it was before this reply/.test($('.change-said', side)?.textContent)); assert.equal(server.pressed.at(-1)[0], many.before);
  // Something in between refuses: it stops there and says so.
  server.next = sample.presses.refused.answer; await press('Go back to before this', $$('.change-versions > li', side)[3]); await press('Go back, keep my files', $$('.change-versions > li', side)[3]);
  await until(() => $('.change-said.warn', side)); assert.match($('.change-said', side).textContent, /still working on this reply/);
  // Files that only a command of Bob touched are nobody else's. "Keep my files" is there all the same.
  const own = server.list.replies.find(r => r.reply === 'req-kinds'); own.before = 'before-' + own.id;
  server.before[own.before] = { names: [], count: 0, command: { names: ['a.log'], count: 1 }, display: { title: 'Go back', lines: ['Changed while a command of Bob ran: a.log.'], scope: '' } };
  server.list.revision = 'w2'; await flush(() => pause(2100)); lookAgain(CHAT); await flush(() => pause(100));
  const kinds = () => $$('.change-versions > li', side)[server.list.replies.indexOf(own)];
  await press('Go back to before this', kinds()); await until(() => /Changed while a command of Bob ran: a\.log\./.test(words(kinds())));
  assert.ok(!/Somebody else/.test(words(kinds()))); assert.ok(button('Go back, keep my files', kinds()));

  // An Undo of very many files outlasts one question. Bob says that he is at it, and his answer comes afterwards.
  [server, api] = fresh(); await show(el(Chat, { api }, line('req-one'))); await until(() => button('Undo'));
  const slow = server.list.replies.find(r => r.reply === 'req-one'), whole = { line: slow.line, undo: slow.undo }, approve = server.approve;
  let backs = 0; const heard = () => backs++; window.addEventListener('bob-files-back', heard);
  server.approve = (...args) => {
    server.approve = approve; server.pressed.push(args); server.list.revision = 'at it';
    Object.assign(slow, { line: '1 file changed, being taken back now', undo: null, running: true, pressing: true, why_not: 'Bob is changing the files right now.' });
    throw JSON.stringify({ code: 'timeout_no_reply', detail: '', hint: '' });
  };
  await press('Undo'); await until(() => /being taken back now/.test(words())); assert.match(words(), /Bob is changing the files right now\./); assert.ok(!/did not answer/.test(words()) && !button('Undo'));
  Object.assign(slow, whole, { running: false, pressing: false, why_not: '' }); server.list.revision = 'done';
  await until(() => /budget\.py is back as it was\./.test($('.change-said')?.textContent), 9000);
  assert.equal(server.pressed.length, 2); assert.equal(server.pressed[0][2], server.pressed[1][2], 'the same press again, so nothing runs twice');
  assert.equal(backs, 1, 'an open page looks again'); window.removeEventListener('bob-files-back', heard);

  // ---- lines ----
  await show(el(DiffBlock, { diff: '--- a/x.sql\n+++ b/x.sql\n@@ -4,3 +4,2 @@\n one\n--- old note\n-two\n+++ 2\n' }));
  assert.deepEqual($$('.pc-diff span').map(s => [s.className, s.dataset.n]), [['file', undefined], ['file', undefined], ['hunk', undefined], ['ctx', '4'], ['del', '5'], ['del', '6'], ['add', '5']]); assert.match(words(), /1 line added · 2 lines removed/);

  // ---- folders on this PC ----
  const at = (n, more) => ({ status: 'done', conversation_id: CHAT, time_ms: 1000 * n, ...more });
  const outcomes = {
    a: at(1, { operation: 'pc.write', path: 'C:\\Users\\anna\\site\\new.html', diff: '--- a/new.html\n+++ b/new.html\n@@ -0,0 +1,900 @@\n+<h1>\n+Hi\n[...]', changed: [{ path: 'C:\\Users\\anna\\site\\new.html', what: 'new', added: 900, removed: 0 }], undo: 'possible' }),
    b: at(2, { operation: 'pc.edit', path: 'C:\\Users\\anna\\site\\index.html', diff: '@@ -1 +1 @@\n-a\n+b', undo: 'possible' }),
    c: at(3, { operation: 'pc.edit', path: 'C:\\Users\\anna\\site\\index.html', diff: '@@ -1 +1 @@\n-b\n+c', undo: 'possible' }),
    d: at(4, { operation: 'pc.files', done: 2, request_args: { action: 'move', paths: ['x', 'y'], to: 'old' }, changed: [{ path: 'C:\\old\\x.txt', from: 'C:\\x.txt', folder: true }, { path: 'C:\\old\\y.txt', from: 'C:\\y.txt' }], undo: 'possible' }),
    e: at(5, { operation: 'pc.run', exit_code: 0, changed: [{ path: 'C:\\Users\\anna\\site\\out.css', what: 'changed' }], changed_total: 3 }),
    f: at(6, { operation: 'pc.read', path: 'C:\\z' }),
  };
  const record = pcRecord(Object.entries(outcomes));
  assert.equal(record.line, '7 files changed on this PC'); assert.deepEqual(record.files.map(f => [f.what, f.by, f.state]), [['new', 'bob', 'changed'], ['changed', 'bob', 'changed'], ['moved', 'bob', 'changed'], ['moved', 'bob', 'changed'], ['changed', 'command', 'changed']]);
  assert.deepEqual([record.added, record.removed, record.more], [902, 2, 2], 'a long one counts whole'); assert.equal(record.files[0].diff, '@@ -0,0 +1,900 @@\n+<h1>\n+Hi'); assert.equal(record.files[2].text, 'A folder, with all that is in it.'); assert.equal(pcRecord([['f', outcomes.f]]), null);
  // The same file by Bob and by a command is one file, and nobody says that it is whole again. What Bob deleted lies in the Recycle Bin.
  const both = {
    g: at(1, { operation: 'pc.edit', path: '/home/me/a.py', diff: '@@ -1 +1 @@\n-a\n+b', undo: 'possible' }),
    h: at(2, { operation: 'pc.run', changed: [{ path: '/home/me/a.py', what: 'changed' }, { path: '/home/me/c.py', what: 'changed' }], changed_total: 2 }),
    i: at(3, { operation: 'pc.edit', path: '/home/me/c.py', diff: '@@ -1 +1 @@\n-a\n+b', undo: 'possible' }),
    j: at(4, { operation: 'pc.files', done: 1, request_args: { action: 'delete', paths: ['old'] }, changed: [{ path: '/home/me/old', folder: true }] }),
  };
  const mixed = pcRecord(Object.entries(both)); assert.equal(mixed.line, '3 files changed on this PC');
  assert.deepEqual(mixed.files.map(f => [f.path, f.by, !!f.mixed]), [['/home/me/a.py', 'bob', true], ['/home/me/c.py', 'bob', true], ['/home/me/old', 'bob', false]]);
  assert.match(mixed.files[0].text, /A command changed this file too, and Bob cannot undo that part/); assert.match(mixed.files[2].text, /It is in the Recycle Bin\. You can put it back from there\./);
  assert.ok(!/No copy of the old file/.test(mixed.files[2].text)); assert.equal(mixed.notes.length, 2, 'said before the press');
  const halfway = await undoHere(mixed.files, both, async () => ({})); assert.equal(halfway.bad, true);
  assert.equal(halfway.text, 'a.py, c.py are not fully back: a command changed them too, and that stays. Still in the Recycle Bin: old.');
  for (const key of ['g', 'i']) both[key] = { ...both[key], undo: 'done' };
  assert.equal(pcRecord(Object.entries(both)).line, '3 files changed on this PC, 2 taken back in part');
  assert.equal(pcRecord(Object.entries({ ...both, i: { ...both.i, undo: 'possible' }, k: at(5, { operation: 'pc.edit', path: '/home/me/d.py', diff: '@@ -1 +1 @@\n-a\n+b', undo: 'done' }), g: { ...both.g, undo: 'possible' } })).line, '4 files changed on this PC, 1 taken back', 'a file that is whole again is not "in part"');
  [server, api] = fresh();
  let fail = '';
  function Pc() {
    const [now, setNow] = useState(outcomes), undone = React.useRef([]); Pc.undone = undone.current;
    const undo = async step => { undone.current.push(step); if (step === fail) throw 'The file changed after this step, so nothing was put back.'; setNow(all => ({ ...all, [step]: { ...all[step], undo: 'done' } })); };
    return el(Chat, { api, outcomes: now, undo }, el(PcWork, { queue: { link: { state: 'online' }, requests: [], outcomes: now }, conversationId: CHAT, invoke: async () => ({}), refresh: async () => {} }));
  }
  await show(el(Pc)); await until(() => $('.change-line'));
  assert.match(words($('.change-line')), /7 files changed on this PC/); assert.equal($('.pc-back'), null, 'one line, not two');
  await press('See changes', $('.change-line')); const view = $('#side');
  assert.match(words(view), /What a command changed stays/); assert.equal($('.change-files .name', view).textContent, 'new.html', 'Windows paths'); assert.match($('.change-files small', view).textContent, /^C:\\Users\\anna\\site$/);
  assert.equal($$('.pc-diff .add', view).length, 2); assert.match(words(view), /This is only the beginning/);
  await flush(() => $$('.change-files button', view)[4].click()); assert.match(words($('.change-file', view)), /Changed by a command on the PC\. Bob cannot undo this\./); assert.ok(!button('Undo this file', view));
  await flush(() => $$('.change-files button', view)[2].click()); assert.match(words($('.change-file', view)), /Was C:\\x\.txt/); await press('Undo these 2', view); await until(() => $$('.change-files .undone', view).length === 2); assert.deepEqual(Pc.undone, ['d']);
  // Newest first; a file changed since stays whole, with all its older steps, and the rest still goes back.
  fail = 'c'; await press('Undo all', view); await until(() => $('.change-head .change-said', view)); assert.deepEqual(Pc.undone, ['d', 'c', 'a']);
  assert.match($('.change-head .change-said', view).textContent, /new\.html is back as it was\. index\.html stays: The file changed after this step/); assert.match($('h2', view).textContent, /7 files changed on this PC, 3 taken back/);
  assert.ok(!button('Bring it back', view) && !button('Bring all back', view));
  const listed = server.list.replies; server.list.replies = []; server.list.revision = 'none'; await flush(() => lookAgain(CHAT, true)); await press('All versions', view); await until(() => /There are no versions in this chat yet\. What Bob changes on this PC has its own Undo/.test(words(view))); server.list.replies = listed;
  // On another PC, or after its notes are gone, the server's words stand alone.
  [server, api] = fresh(); server.list.replies.unshift(structuredClone(sample.pc_reply)); await show(el(Chat, { api }, line('req-pc'))); await until(() => $('.change-line')); assert.deepEqual($$('.change-line button').map(b => b.textContent), ['See changes']);
  await press('See changes'); await until(() => /Undo this on the PC\./.test(words($('#side')))); assert.match(words($('#side')), /index\.html/);

  // ---- the side window ----
  const windows = new PageWindows({ invoke: async (cmd, a) => cmd === 'site_open' ? { id: 's1', host: 'pane' } : null, client: {}, desk: () => null, sees: () => true, opens: () => 'auto' });
  windows.open({ kind: 'site', url: 'https://example.com/' }, CHAT, 'Example'); const sitePane = windows.pane(CHAT); await windows.begin(sitePane, { x: 0, y: 0, width: 9, height: 9 });
  windows.open({ kind: 'changes', conversation: CHAT, reply: 'x' }, CHAT); const pane = windows.pane(CHAT); assert.equal(pane.name, 'Changes'); assert.equal(pane.state, 'ready');
  const props = { windows, covers: false, needs: '', onNeeds() {}, replies: 0, toLibrary() {}, inLibrary: () => 'can', fix() {}, changes: target => el('p', { id: 'drawn' }, target.reply) };
  await show(el(PageWindow, { ...props, active: pane })); assert.equal($('#drawn').textContent, 'x');
  assert.deepEqual($$('.page-window:not([hidden]) header button').map(b => b.getAttribute('aria-label')), ['Full window', 'Close Changes'], 'no reload, no width, no Library');
  await flush(() => windows.open({ kind: 'changes', conversation: CHAT, reply: 'y' }, CHAT)); assert.equal(windows.panes.length, 2); assert.equal(pane.target.reply, 'y'); assert.equal(pane.turn, 1);
  await flush(() => windows.close(pane)); assert.equal(windows.pane(CHAT), sitePane, 'the page is still there below'); assert.equal(sitePane.state, 'ready');

  // ---- the card of "go back" ----
  [server, api] = fresh();
  const id = sample.go_back_card.approval_id, sent = [];
  const card = { schema_version: 1, approval_id: id, conversation_id: CHAT, kind: 'write', summary: 'checkpoint_restore', mode: 'approve', state: 'pending', expires_at: Date.now() / 1000 + 3600, detail: { ...sample.go_back_card.detail, diff: '' } };
  let answered = null;
  const cards = { ...api, builderModeGet: async () => ({ conversation_id: CHAT, project_id: 'p', mode: 'approve', expires_at: null, revision: 1, network: { allowlist: [], project_extra: [] }, approval_records: [answered ?? card], approvals: [] }),
    builderApprovalGet: async () => answered ?? card, builderApprove: async (key, decision) => { sent.push([key, decision]); answered = { ...card, state: 'allowed', execution_state: 'completed', result: { status: 'completed', detail: 'Restored 4 items. 2 files stay as they are: notes.txt, logo.png.' } }; return { approval_id: key, state: 'allowed', execution_state: 'completed', result: answered.result }; } };
  await show(el(BuilderApprovalCard, { client: cards, catalog, conversationId: CHAT, approvalId: id, scope: 'me' }));
  await until(() => button('Go back, keep my files')); assert.match(words(), /These stay as they are: notes\.txt, img\/logo\.png\./); assert.ok(button('Approve') && button('Deny'), 'the two known answers stay');
  await flush(() => pause(1100)); await press('Go back, keep my files'); await until(() => sent.length); assert.deepEqual(sent, [['keep-' + id, 'allow_once']]);
  await until(() => !button('Go back, keep my files')); assert.match(words(), /2 files stay as they are: notes\.txt, logo\.png\./);

  // ---- new chats start in ----
  [server, api] = fresh();
  await show(el(NewChatsStart, { client: api, catalog })); await until(() => button('Auto')); assert.equal(button('Ask first').getAttribute('aria-pressed'), 'true');
  await press('Auto'); await until(() => button('Auto').getAttribute('aria-pressed') === 'true'); const { request_key, ...asked } = server.pressed[0][1]; assert.ok(request_key);
  assert.deepEqual(asked, { conversation_id: 'new-chats', mode: 'auto', expected_revision: 1 }); assert.match(words(), /Chats you already have keep their mode/);
  server.old = true; await show(el(NewChatsStart, { client: api, catalog })); await flush(() => pause(30)); assert.equal(document.body.textContent.trim(), '', 'an older Bob shows no such setting');

  await act(async () => root.unmount());
  console.log('changes-ui: ok');
  process.exit(0);
})().catch(error => { console.error(error); process.exit(1); });
