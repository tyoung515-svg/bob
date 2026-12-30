// Work on this PC over a server connection, as the owner meets it in a chat: commands stand where they were typed and a
// waiting card comes last; a new label never refuses an answer; Stop and "Send again" while a step still runs; "Go on".
const assert = require('node:assert/strict'), { JSDOM } = require('jsdom');
const dom = new JSDOM('<div id="root"></div>', { url: 'http://localhost' });
for (const key of ['window', 'document', 'HTMLElement', 'Event', 'MouseEvent', 'KeyboardEvent', 'CustomEvent', 'localStorage']) global[key] = dom.window[key];
global.IS_REACT_ACT_ENVIRONMENT = true;
global.requestAnimationFrame = fn => setTimeout(fn, 0);
const eventModule = require.resolve('@tauri-apps/api/event');
let receive;
require.cache[eventModule] = { id: eventModule, filename: eventModule, loaded: true, exports: { listen: async (name, callback) => { if (name === 'portal://event') receive = callback; return () => {}; } } };
const React = require('react'), { act } = React, { createRoot } = require('react-dom/client');
const { PcCard } = require('../src/portal/PcAccess.tsx'), { CHANGED, Decisions } = require('../src/portal/ApprovalCard.tsx');
const PortalApp = require('../src/portal/PortalApp.tsx').default;
let root = createRoot(document.getElementById('root'));
const wait = ms => new Promise(r => setTimeout(r, ms));
const flush = (fn = () => {}) => act(async () => { await fn(); await wait(5); });
const $ = s => document.querySelector(s), $$ = s => [...document.querySelectorAll(s)];
const button = (name, from = document) => [...from.querySelectorAll('button')].find(b => b.textContent.trim() === name || b.getAttribute('aria-label') === name);
const click = (name, from) => flush(() => { assert.ok(button(name, from), 'button ' + name); button(name, from).click(); });
const until = async (test, what) => { for (let i = 0; i < 200; i++) { if (test()) return; await flush(); } assert.fail('waited for ' + what); };
const press = () => wait(1010); // two presses in a row never answer two cards

const DAY = '/home/fixture/bob-tree', old = 'PRICES = {"mint": 30}', next = 'PRICES = {"mint": 30, "coriander": 35}';
const say = (title, facts, risk, risk_reason) => ({ v: 1, title, facts: facts.map(([label, value]) => ({ label, value })), risk, risk_reason, raw: true });
const make = (id, operation, args, about, more = {}) => ({ request: { id: id.repeat(32), task_id: 't', operation, args, args_sha256: id.repeat(64), agent: 'assistant', conversation_id: 'c',
  created_at: Date.now() / 1000, expires_at: Date.now() / 1000 + 594, lane: 'l', owner: 'o', principal: 'o', credential_epoch: 1 }, mode: 'approve', root: null, until: null, protected_reason: null, running: false,
  ask: { reason: 'change', path: null, folder: null, note: null }, about, ...more });
const CHANGE = ['risky', 'This can replace existing work.'], UNKNOWN = ['risky', 'Bob could not tell what this does.'];
const edit = (about = say('Edit a file on your PC?', [['Path', 'shop/prices.py'], ['Replace', old], ['With', next]], ...CHANGE)) =>
  make('a', 'pc.edit', { path: 'shop/prices.py', old, new: next }, about, { preview: `--- a/prices.py\n+++ b/prices.py\n@@ -3 +3 @@\n-${old}\n+${next}\n` });
const write = (more, preimage_sha256 = null, content = '# Changes\n\n- coriander is new\n') => make('b', 'pc.write', { path: 'shop/CHANGES.md', content, preimage_sha256 },
  say('Write a file on your PC?', [['Path', 'shop/CHANGES.md'], ['Bytes', '30']], ...CHANGE), more);
const run = (command, about) => make('d', 'pc.run', { shell: 'bash', argv: ['-lc', command], cwd: '.', timeout_s: 120 }, say('Run this command?', [['Command', command], ['Folder', '.']], ...about));

async function cards() {
  let queue, decided = [], reports = [], shown;
  const invoke = async (cmd, args) => { if (cmd === 'pc_poll') return queue; assert.equal(cmd, 'pc_decide'); decided.push(args.decision); return {}; };
  const report = (...row) => reports.push(row);
  const show = (card, key = card.request.id) => { shown = card; return flush(() => root.render(React.createElement(Decisions.Provider, { value: { report, ask: () => {}, agentName: id => id } },
    React.createElement(PcCard, { key, card: { start: DAY, ...card }, invoke, refresh: async () => {} })))); };
  const text = () => $('.pc-link-card').textContent;
  const queued = card => { queue = { requests: card ? [card] : [], outcomes: {}, tasks: [], link: { on: true, mode: 'ask' } }; };

  // The change is there once, its place in plain words, and the buttons come after it.
  await show(edit());
  assert.equal(text().split('"coriander": 35').length, 2, 'the change once'); assert.ok(!text().includes('--- a/'));
  assert.ok($('.pc-diff').compareDocumentPosition(button('Allow once')) & 4 && $('.pc-answers').contains(button('No')));
  assert.match(text(), /Low risk.*It can be undone/);
  // Bob installs a version of himself: one yes for this one time, and what an undo costs is said once.
  const undo = 'An undo later loses nothing.', install = run('bob-self install v0.99.2-dev-1234567', ['risky', 'x']);
  await show({ ...install, link_mode: 'yolo', ask: { reason: 'change', path: null, folder: null, note: undo },
    about: say('Install this new version of Bob?', [['Version', 'v0.99.2-dev-1234567'], ['Undo', undo]], 'risky', 'It is for the whole family: everyone’s Bob is away for about a minute.') });
  assert.match(text(), /Install this new version of Bob\?.*whole family/s);
  assert.equal(text().split(undo).length, 2, 'the undo once');
  assert.ok(!text().includes('cannot be undone here') && button('Allow once') && !button('For this chat') && !button('Always'));
  await show(run('npm test', UNKNOWN)); assert.ok(text().includes('cannot be undone here'));
  // A new file shows its text; what the PC found on its disk decides if it is new.
  await show(write());
  assert.match(text(), /Create a file on your PC\?.*This is a new file\. Its text, 3 lines:.*coriander is new/s);
  await show(write({}, 'e'.repeat(64)));
  assert.match(text(), /Replace a file on your PC\?.*This replaces the file\. Its whole new text, 3 lines:/s);
  await show(write({ file: { kind: 'replaces', bytes: 30, text: '# Changes\n', cut: false }, preview: '@@ -1 +1 @@\n-# Old\n+# Changes\n' }));
  assert.match(text(), /Replace a file.*This replaces the file\. The change:.*# Old/s);
  await show(write({ file: { kind: 'new', bytes: 90000, text: 'one\ntwo\n', cut: true } }));
  assert.match(text(), /This is a new file\. The first 2 lines of its text, which has 88 KB:.*This is only the beginning\./s);
  assert.ok($$('.pc-link-card summary').some(el => el.textContent === 'Show the details'), 'the whole text can be read before the answer');
  await show(write({ file: { kind: 'replaces', bytes: 90000, text: 'one\n', cut: true }, preview: '--- a/c\n+++ b/c\n@@ -1 +1 @@\n-old\n+one\n[diff truncated]\n' }));
  assert.match(text(), /The change:.*This is only the beginning\./s); assert.ok(!text().includes('truncated'));
  assert.ok($$('.pc-link-card summary').some(el => el.textContent === 'Show the details'));
  // Written again as it is: the engine sends a change without a changed line.
  await show(write({ file: { kind: 'replaces', bytes: 30, text: '# Changes\n', cut: false }, preview: '--- a/c\n+++ b/c\n' }));
  assert.match(text(), /This replaces the file\. Its whole new text, 1 line:/);
  await show(write({}, null, ''));
  assert.match(text(), /This is a new file\. It is empty\./);
  // The PC writes about many files in lines: what, from where, which ones.
  const files = 'Move 3 files (2 KB) into Old?\nFrom: /home/fixture/notes\nNames: a.txt, b.txt, c.txt';
  await show(make('f', 'pc.files', { action: 'move', paths: ['a.txt', 'b.txt', 'c.txt'], to: 'Old' }, say('Move 3 items on your PC?', [['On the PC', 'Move 3 files (2 KB) into Old?'], ['To', 'Old'], ['From', '/home/fixture/notes'], ['First', 'a.txt, b.txt, c.txt'], ['New name', 'older']], 'low', 'x'), { ask: { reason: 'protected', path: null, folder: null, note: files } }));
  assert.equal($('.pc-why').textContent, files + '\nThis is always asked.');
  assert.ok(!text().includes('First') && !text().includes('On the PC'), 'said once'); assert.match(text(), /Move 3 items on your PC\?.*New name.*older/s);
  // A place with keys is never "Low risk", whatever the server says about a copy.
  const keys = 'Copy 1 file (1 KB) into .ssh?\nThis touches a place with keys, passwords, a browser profile or Bob\'s own settings.';
  const copy = note => make('k', 'pc.files', { action: 'copy', paths: ['a'], to: '~/.ssh' }, say('Copy 1 item on your PC?', [['To', '~/.ssh']], 'low', 'Nothing is lost.'), { ask: { reason: 'protected', path: null, folder: null, note } });
  await show(copy(keys)); assert.match($('.approval-risk').textContent, /^Risky · It reaches a protected place\.$/); assert.ok($('.approval-about.risky'));
  await show(copy('Another agent asks.')); assert.match($('.approval-risk').textContent, /^Low risk/);
  // A letter that turns the text around is written out.
  await show(write({}, null, 'ok \u202e gnihton\n'));
  assert.match($('.pc-diff').textContent, /\\u\{202e\}/);

  // "Risky" is for what is known to be risky. What nobody can judge is said in neutral words.
  for (const about of [UNKNOWN, ['unknown', 'Bob cannot judge this command.']]) {
    await show(run('make test', about), about[0]);
    assert.match(text(), /Bob cannot judge this command\. Read it before you allow it\./); assert.ok(!/risk/i.test(text()));
    assert.match(text(), /bob-tree \(the start folder\)/); assert.equal(button('Allow once').className, 'primary');
  }
  await show(run('rm -r old', ['risky', 'This can permanently delete files.']), 'risky');
  assert.match(text(), /Risky · This can permanently delete files\./); assert.equal(button('Allow once').className, 'caution');
  // In Auto it is not the mode that waits.
  await show({ ...edit(), link_mode: 'auto' }, 'auto');
  assert.ok(!text().includes('The mode is Ask'));

  // Bob's server describes the step a moment later: that is a label, and the answer counts.
  await show(edit()); await press();
  queued({ ...edit(say('Edit shop/prices.py?', [['Path', 'shop/prices.py']], 'low', 'This changes one file. It can be undone on the PC.')) });
  await click('Allow once');
  assert.deepEqual(decided, ['allow_once']); assert.ok(!$('.pc-link-card [role="alert"]'));
  // What is approved really changed: arguments, place, reason, note or the change itself.
  const real = [c => { c.request.args.new = 'PRICES = {}'; }, c => { c.ask.path = '/home/fixture/other'; }, c => { c.ask.reason = 'protected'; }, c => { c.ask.note = 'Another reason.'; }, c => { c.preview += '-more\n'; }];
  for (const change of real) {
    const other = structuredClone(edit()); change(other);
    await show(edit(), String(change)); await press(); queued(other); reports = [];
    await click('Allow once');
    assert.equal(decided.length, 1, String(change)); assert.equal($('.pc-link-card [role="alert"]').textContent, CHANGED);
    assert.ok(!reports.some(row => row[0] === CHANGED), 'said on the card, not above the message box');
  }
  // The new step is on the card now: the answer counts, and the sentence is gone.
  await show(queue.requests[0], String(real.at(-1))); await press();
  await click('Allow once');
  assert.equal(decided.length, 2); assert.ok(!$('.pc-link-card [role="alert"]'), 'the sentence goes away');
  // "No" is right for whatever it became.
  await show(edit(), 'no'); await press(); queued({ ...edit(), preview: null });
  await click('No');
  assert.equal(decided.at(-1), 'deny');
}

/** Times and words beside an answer. */
async function words() {
  const { ReplySteps } = require('../src/portal/ReplySteps.tsx'), { ActivityTrail } = require('../src/portal/ActivityTrail.tsx'), { PcModeRow } = require('../src/portal/PcAccess.tsx');
  const text = () => $('#root').textContent, show = (part, props) => flush(() => root.render(React.createElement(part, props)));
  const start = Date.parse('2026-12-29T01:00:00Z'), at = s => new Date(start + s * 1000).toISOString();
  const steps = [{ n: 1, tool: 'pc_read', text: 'Read a file on this PC', since: at(0), ms: 20, ok: true }, { n: 2, tool: 'pc_edit', text: 'Changed a file on this PC', since: at(30), ms: 25, ok: true }];
  await show(ReplySteps, { key: 1, owner: 'o', chat: 'c', id: 'm', metadata: { steps }, saved: at(40), showChanges: true });
  assert.match(text(), /2 steps taken · 40 s/, 'the time of the work, not the sum of its steps');
  assert.ok(!$('.reply-changes'), 'the list of the steps on this PC names the file already');
  await show(ReplySteps, { key: 2, owner: 'o', chat: 'c', id: 'm', metadata: { steps: [{ n: 1, tool: 'project_edit', text: 'Changed shop.py', ms: 20, ok: true }] }, showChanges: true });
  assert.ok($('.reply-changes'), 'work in a project is said as before');
  const outcome = (time, elapsed_ms, request_args) => ({ status: 'done', operation: 'pc.search', conversation_id: 'c', time, elapsed_ms, request_args });
  await show(ActivityTrail, { activity: [], conversationId: 'c', queue: { requests: [], outcomes: { a: outcome(1, 0, { path: '.' }), b: outcome(2, 5458, { path: 'shop' }), c: outcome(3, 23, { path: 'shop' }) } } });
  assert.match(text(), /Steps in this chat/); assert.ok(!text().includes('last answer was produced')); assert.match(text(), /the start folder/);
  assert.deepEqual($$('.ms').map(el => el.textContent), ['5 s', '23 ms'], 'a time that is not known is left out');
  const row = props => show(PcModeRow, { queue: { requests: [], outcomes: {}, tasks: [] }, conversationId: 'c', invoke: async () => {}, refresh: async () => {}, ...props });
  await row({ server: true }); assert.match(text(), /Your agents cannot work on this PC/); assert.ok(!$('[aria-label="PC task modes"]'));
  await row({ queue: { requests: [], outcomes: {}, tasks: [], link: { on: true, mode: 'auto' } }, server: true }); assert.match(text(), /Mode for all chats: Auto/);
}

const iso = ago => new Date(Date.now() - ago * 1000).toISOString();
const conversation = { id: 'c', face_id: 'assistant', title: 'Prices', created_at: iso(9000), updated_at: iso(5) };
const second = { id: 'other', face_id: 'assistant', title: 'Garden', created_at: iso(9000), updated_at: iso(50) };
const offers = ['conversations.list', 'conversations.get', 'messages.page', 'queue.list', 'conversations.waking.get'];
const operations = Object.fromEntries([...offers, 'commands.list', 'commands.run'].map(name => [name, { contract_versions: [1] }]));
const hello = { identity: { sub: 'fixture', gateway: 'fixture', faces: [{ id: 'assistant', name: 'Assistant', allowed: true }], may_touch: [], may_not_touch: [], expires_at: '2099-01-01' }, operations, server: { version: 'test', boot: 'one' }, gaps: [], offers };
let messages, link, queue, sent, set, revoked, ran, onFails, action, timers, stoppedAt, seq = 0;
const emit = (event, data) => flush(() => receive({ payload: JSON.stringify({ event, data }) }));
const fail = code => { throw JSON.stringify({ code, detail: 'fixture', hint: '' }); };
const invoke = async (cmd, args) => {
  switch (cmd) {
    case 'portal_connection_get': return { connection_configured: true, mode: { value: 'server' } };
    case 'portal_hello': return hello;
    case 'portal_reconnect': return { hello, target: 'fixture' };
    case 'portal_catalog': return { faces: hello.identity.faces, models: [], backends: [], capabilities: { operations, actions: [], warnings: [] } };
    case 'portal_conversations': return { items: [conversation, second], total: 2 };
    case 'portal_conversation_open': return args.id === 'other' ? { conversation: second, messages: [], has_more: false } : { conversation, messages: [...messages], has_more: false };
    case 'portal_conversation_waking_get': return { waking: 'on', revision: 0, pause_reason: null, timers: args.id === 'c' ? timers : [], limits: {}, pending_count: 0, last_wake: null };
    case 'portal_messages_more': return { items: [...messages], has_more: false };
    case 'portal_chat_follow': return { chats: args.chats };
    case 'portal_queue_list': return { items: [], stamp: '1', total: 0 };
    case 'portal_commands_list': return [{ name: 'pc', aliases: [], usage: '/pc', description: 'This PC', group: 'This PC', takes_argument: 'optional', runs_on: 'service' },
      { name: 'usage', aliases: [], usage: '/usage', description: 'Usage', group: 'Chat', takes_argument: 'none', runs_on: 'service' }];
    case 'portal_commands_run': ran.push(args.text); return { handled: true, reply: 'Answer to ' + args.text, choices: [], action };
    case 'portal_send': sent.push(args); return { request_id: args.request_id, accepted: true };
    case 'pc_poll': return structuredClone({ ...queue, link });
    case 'pc_link_get': return { available: true, on: !!link?.on, platform: 'linux', default_folder: DAY, start_folder: DAY, folders: [], chat_folders: [], mode: link?.mode, state: 'ready', state_text: 'Ready.', running: 0, stopped_at: stoppedAt };
    case 'pc_phone_approvals_get': return { enabled: true };
    case 'pc_link_set': set.push(args.change); if (args.change.do === 'go_on') { stoppedAt = null; link.stopped = {}; } if (args.change.do === 'on' && onFails) throw 'choose_folder'; if (args.change.mode) link.mode = args.change.mode; if (args.change.do === 'on') link = { on: true, mode: 'ask', state: 'ready' };
      return { on: true, mode: link?.mode, start_folder: DAY };
    case 'pc_revoke': revoked.push(args.conversationId); queue.running = []; if (link) link.left_running = undefined; return { revoked: true };
    case 'pc_decide': return {};
    case 'store_load': return '[]';
    default: return fail('bad_request');
  }
};
const row = (id, role, content, ago, metadata = {}) => ({ id, role, content, created_at: iso(ago), metadata });
const first = () => [row('u1', 'user', 'Which plants?', 900, { request_id: 'r1' }), row('a1', 'assistant', 'Basil and mint.', 890, { request_id: 'r1' })];
let mounts = 0;
async function app(rows = first(), state = {}) {
  messages = rows; sent = []; set = []; revoked = []; ran = []; onFails = false; action = null; timers = state.timers ?? []; stoppedAt = state.stoppedAt ?? null;
  link = { on: true, mode: 'ask', state: 'ready', stopped: {}, start_folder: DAY }; queue = { requests: [], outcomes: {}, tasks: [], running: [] };
  if (state.link !== undefined) link = state.link && { ...link, ...state.link };
  Object.assign(queue, state.queue);
  await flush(() => root.unmount()); localStorage.clear(); document.body.innerHTML = '<div id="root"></div>'; root = createRoot($('#root'));
  await flush(() => root.render(React.createElement(PortalApp, { key: ++mounts, invoke, profiles: null, onProfiles: () => {} })));
  if ($('.portal-rail [data-id="agents"]')) await flush(() => $('.portal-rail [data-id="agents"]').click());
  await until(() => $('.agent-row'), 'the chat list');
  await flush(() => ($('.agent-row button') ?? $('.agent-row')).click());
  await until(() => $('#composer') && !$('#composer').disabled, 'the message box');
  await emit('following', { type: 'following', offers, chats: ['c'], running: [] });
  await flush(() => window.dispatchEvent(new dom.window.Event('bob-pc-changed')));
}
const changed = () => flush(() => window.dispatchEvent(new dom.window.Event('bob-pc-changed')));
const say_ = async value => {
  const box = $('#composer');
  await flush(() => { Object.getOwnPropertyDescriptor(dom.window.HTMLTextAreaElement.prototype, 'value').set.call(box, value); box.dispatchEvent(new dom.window.Event('input', { bubbles: true })); });
  await flush(() => box.dispatchEvent(new dom.window.KeyboardEvent('keydown', { key: 'Escape', bubbles: true })));
  await click('Send');
};
const working = (rid, text, extra = {}) => emit('wake_turn', { type: 'reply_so_far', conversation_id: 'c', request_id: rid, seq: ++seq, turn_origin: 'owner', text, started_at: iso(3), updated_at: iso(0), steps: [], face_id: 'assistant', ...extra });
const ended = (rid, text, extra = {}) => { messages.push(row('m' + rid, 'assistant', text, 0, { request_id: rid, ...extra }));
  return emit('wake_turn', { type: 'message_complete', conversation_id: 'c', request_id: rid, seq: ++seq, turn_origin: 'owner', final: true, text, message_id: 'm' + rid, ...extra }); };
const order = () => $$('.transcript .msg, .transcript .slash-command-notice, .transcript .inline-pc-approval').map(el => el.matches('.inline-pc-approval') ? 'card' : el.matches('.msg') ? (el.matches('.user') ? 'user' : 'bob') : el.querySelector('code').textContent);

async function chat() {
  // Commands stand under what was there when they were typed; a card is always the last thing.
  await app();
  await say_('/pc'); await until(() => $$('.slash-command-notice').length === 1, 'the answer of the command');
  await say_('/usage'); await until(() => $$('.slash-command-notice').length === 2, 'the second command');
  assert.deepEqual(order(), ['user', 'bob', '/pc', '/usage']); assert.deepEqual(ran, ['/pc', '/usage']);
  await say_('Add coriander.'); await until(() => sent.length === 1, 'the message');
  const rid = sent[0].request_id; messages.push(row('u2', 'user', 'Add coriander.', 0, { request_id: rid }));
  await working(rid, 'I look first.');
  queue.requests = [edit()]; await changed();
  await until(() => $('.inline-pc-approval'), 'the card');
  assert.deepEqual(order().slice(0, 5), ['user', 'bob', '/pc', '/usage', 'user'], 'typed before the message, stands before it');
  assert.equal(order().at(-1), 'card');
  // Typed while the reply runs: under that reply, above the card, and it stays there when the reply is saved and more is said.
  await say_('/usage'); await until(() => $$('.slash-command-notice').length === 3, 'the third command');
  assert.deepEqual(order().slice(-2), ['/usage', 'card'], 'the card stays last');
  assert.equal($('.thread-contents').lastElementChild.querySelector('.pc-link-card') !== null || $('.thread-contents').lastElementChild.matches('.inline-pc-approval'), true);
  queue.requests = []; await changed();
  await ended(rid, 'Coriander is in the list.');
  await until(() => $('.transcript').textContent.includes('Coriander is in the list.'), 'the saved reply');
  assert.deepEqual(order(), ['user', 'bob', '/pc', '/usage', 'user', 'bob', '/usage'], 'the line stays under its reply');
  await say_('Thank you.'); await until(() => sent.length === 2, 'the next message');
  await until(() => order().at(-1) === 'user', 'the next message is below the line');
  assert.deepEqual(order(), ['user', 'bob', '/pc', '/usage', 'user', 'bob', '/usage', 'user']);

  // The mode words are done by this window, for all chats; only a bare "/pc" and a missing link go to the server.
  await app();
  await say_('/pc auto'); await until(() => $('.slash-command-notice'), 'the answer');
  assert.deepEqual(set, [{ do: 'mode', mode: 'auto', understood: false }]); assert.deepEqual(ran, []);
  assert.match($('.slash-command-notice').textContent, /Auto is on for this PC, in all chats\./);
  assert.match($('.pc-mode-picker').textContent, /On this PC, all chats/);
  await say_('/pc yolo'); await until(() => $('[role="dialog"]'), 'the question');
  assert.equal(set.length, 1, 'Yolo waits for the question'); assert.equal($$('.slash-command-notice').length, 1);
  await click('Switch on Yolo', $('[role="dialog"]')); await until(() => $$('.slash-command-notice').length === 2, 'the answer to /pc yolo');
  assert.deepEqual(set.at(-1), { do: 'mode', mode: 'yolo', understood: true }); assert.ok(!$('[role="dialog"]'));
  await say_('/pc off'); await until(() => $$('.slash-command-notice').length === 3, 'the answer to /pc off');
  assert.deepEqual(set.at(-1), { do: 'off' });
  // Off: "on" switches it on here, or says where the folder is chosen.
  await app(first(), { link: null });
  onFails = true; await say_('/pc on'); await until(() => $('.slash-command-notice'), 'the answer to /pc on');
  assert.match($('.slash-command-notice').textContent, /need a folder to start in.*Settings, This PC/);
  onFails = false; await say_('/pc on'); await until(() => $$('.slash-command-notice').length === 2, 'the second answer');
  assert.deepEqual(set, [{ do: 'on' }, { do: 'on' }]); assert.match($$('.slash-command-notice')[1].textContent, /can work on this PC now, in all chats\. They start in \/home\/fixture\/bob-tree\. The mode is Ask\./);
  await app(first(), { link: null });
  await say_('/pc auto'); await until(() => $('.slash-command-notice'), 'the server answers'); assert.deepEqual(ran, ['/pc auto']); assert.deepEqual(set, []);
  // Used by another Bob: this window says nothing it cannot know.
  await app(first(), { link: { state: 'other' } });
  await say_('/pc auto'); await until(() => $('.slash-command-notice'), 'the server answers'); assert.deepEqual(set, []);

  // "Go on" after Stop is a message to this chat, so the agent goes on where the owner sees it.
  const stopped = [...first(), row('u2', 'user', 'Run the long check.', 60, { request_id: 'r2' }), row('a2', 'assistant', 'I have started it.', 30, { request_id: 'r2', stopped_reason: 'user' })];
  await app(stopped, { link: { stopped: { c: Date.now() / 1000 - 25 } } });
  await until(() => button('Go on'), 'Go on');
  assert.match($('.pc-mode-picker').textContent, /You stopped the work here\./);
  await click('Go on'); await until(() => sent.length === 1, 'the message');
  assert.equal(sent[0].content, 'Go on', JSON.stringify(sent)); assert.equal(sent[0].conversation_id, 'c'); assert.deepEqual(set, []);
  await until(() => !button('Go on'), 'the button leaves once the message is there');
  // An old Stop, from before the last message, shows nothing.
  await app(stopped, { link: { stopped: { c: Date.now() / 1000 - 500 } } }); assert.ok(!button('Go on'));

  // "Stop everything" while a timer waits here: a message in another chat does not take the way on away.
  const at = Date.now() / 1000 - 100, day = new Date(at * 1000).toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' });
  const timer = { timer_id: 't', state: 'scheduled', note: 'Water', next_due_at: new Date(Date.now() + 6e4).toISOString(), repeat: null };
  const open = async title => { await flush(() => $$('.agent-row, .chat-row, .portal-list button, .rail-chat').concat($$('button')).find(el => el.textContent.includes(title)).click()); };
  await app(first(), { link: { stopped: { '': at } }, stoppedAt: at }); assert.ok(!button('Go on'), 'nothing was stopped in this chat');
  await app(first(), { link: { stopped: { '': at } }, stoppedAt: at, timers: [timer] });
  await until(() => button('Go on'), 'Go on for the timer of this chat');
  await open('Garden'); await until(() => !button('Go on') && !$('.transcript').textContent.includes('Which plants?'), 'the other chat');
  await until(() => $('#composer') && !$('#composer').disabled, 'its message box');
  await say_('Hello.'); await until(() => sent.length === 1, 'the message'); assert.equal(sent[0].conversation_id, 'other');
  await open('Prices'); await until(() => $('.transcript').textContent.includes('Which plants?'), 'the chat of the timer');
  await until(() => button('Go on'), 'Go on is still there');
  // Settings names the Stop as long as it holds, and ends it.
  const { PcLinkSettings } = require('../src/portal/PcLink.tsx');
  await flush(() => root.render(React.createElement(PcLinkSettings, { key: 'settings', invoke })));
  await until(() => $('.pc-link-state'), 'Settings');
  assert.ok($('.pc-link-state').textContent.includes(`Timers and replies from before your Stop at ${day} do not use this PC. New messages work.`), $('.pc-link-state').textContent);
  await click('Let them use this PC again'); assert.deepEqual(set, [{ do: 'go_on' }]);
  await until(() => !button('Let them use this PC again'), 'the note leaves'); assert.ok(!$('.pc-link-state').textContent.includes('Stop'));
  // A bare "/pc" is answered in the chat; no panel opens over it.
  await app(); action = { type: 'open_pc_access' };
  await click('Collapse Activity'); assert.ok($('#activity-panel').hidden, 'the arrow closes the panel');
  await say_('/pc'); await until(() => $('.slash-command-notice'), 'the answer'); await flush(() => wait(30));
  assert.ok($('#activity-panel').hidden, 'the panel stays closed');
  // The arrow that closes the panel stays in reach, beside the scrollbar and not under it.
  const css = require('node:fs').readFileSync(require('node:path').join(__dirname, '../src/portal/portal.css'), 'utf8').match(/\.portal \.portal-panel > \.panel-edge \{([^}]*)\}/)[1];
  assert.match(css, /position:sticky; top:/); assert.match(css, /margin-inline-end:var\(--gap-20\)/);

  // The reply was lost while its command goes on: Stop stays, and nothing is sent twice.
  const lost = [...first(), row('u2', 'user', 'Run the long check.', 60, { request_id: 'r2' }), row('a2', 'assistant', 'Bob lost contact with the model.', 20, { request_id: 'r2', stopped_reason: 'model_unreachable' })];
  const step = { id: 'y', conversation_id: 'c', operation: 'pc.run', args: { argv: ['-lc', './long_check.sh'] }, started: Date.now() / 1000 - 50 };
  await app(lost, { queue: { running: [step, { ...step, id: 'z', conversation_id: 'other' }] } });
  await until(() => $('.pc-step-runs'), 'the line of the running step');
  assert.match($('.pc-step-runs').textContent, /This command is still running on your PC: .*long_check\.sh/);
  assert.equal(button('Send again').disabled, true); assert.match($('.transcript').textContent, /What it started on your PC is still running\. You can send your message again when that has ended\./);
  await click('Stop', $('.pc-step-runs')); assert.deepEqual(revoked, ['c']);
  await until(() => !$('.pc-step-runs'), 'the line leaves'); assert.equal(button('Send again').disabled, false);
  assert.ok(!$('.transcript').textContent.includes('still running'));
  // A step of another chat holds nothing here.
  await app(lost, { queue: { running: [{ ...step, conversation_id: 'other' }] } });
  assert.ok(!$('.pc-step-runs')); assert.equal(button('Send again').disabled, false);
  // A message without any answer.
  await app(lost.slice(0, 3), { queue: { running: [step] } });
  await until(() => $('.pc-step-runs'), 'the line'); if (button('Try again')) assert.equal(button('Try again').disabled, true);
  // While a reply runs there is one Stop, its own.
  await app(lost.slice(0, 3), { queue: { running: [step] } }); await working('r2', 'It runs.');
  assert.ok(!$('.pc-step-runs')); assert.equal($$('.portal-main button, .portal button').filter(b => b.textContent.trim() === 'Stop').length, 1);

  // The app was closed while a command ran, and it could not be ended.
  await app(lost, { link: { left_running: [{ id: 'z', conversation_id: 'c', what: './long_check.sh --all' }] } });
  await until(() => $('.pc-left'), 'the sentence');
  assert.match($('.pc-left').textContent, /Bob was closed while a command ran on this PC\. It could not be ended and still runs: \.\/long_check\.sh --all\. Bob cannot tell how it ends\./);
  assert.equal(button('Send again').disabled, true);
  await click('Stop', $('.pc-left')); assert.deepEqual(revoked, ['c']);
  await until(() => !$('.pc-left'), 'the sentence leaves');

  // A PC whose clock is hours ahead of Bob's: cards, steps and "Go on" follow Bob's clock, which the engine names.
  const hours = 7 * 3600, late = first().map((r, i) => ({ ...r, created_at: iso(hours + 900 - i * 10) })), early = edit();
  early.request.expires_at -= hours;
  await app(late, { link: { clock_ms: -hours * 1000 }, queue: { requests: [early] } });
  await until(() => $('.inline-pc-approval .pc-link-card'), 'the card'); assert.match($('.approval-countdown').textContent, /^(9|10) minutes left/);
  await press(); await click('Allow once'); assert.ok(!$('.transcript').textContent.includes('no longer waits'));
  queue.requests = []; await changed();
  await say_('Go.'); await until(() => sent.length === 1, 'the message');
  queue.outcomes = { q: { status: 'done', operation: 'pc.read', conversation_id: 'c', request_args: { path: 'a.txt' }, time_ms: Date.now() - hours * 1000 + 50, elapsed_ms: 1 } }; await changed();
  await until(() => $('.pc-work'), 'the step of the running reply');
  assert.ok(!$('[data-message-id="a1"]').contains($('.pc-work')), 'it belongs to the new message, not to the answer before it');
  link.stopped = { c: Date.now() / 1000 - hours + 1 }; await changed(); assert.ok(button('Go on'), 'a Stop after the message');

  // Off on a server: where it is switched on, with the way there.
  await app(first(), { link: null });
  if (!$('#pc-access-control')) await flush(() => $$('button').find(b => /^Activity/.test(b.textContent.trim())).click());
  assert.match($('#pc-access-control').textContent, /cannot work on this PC/);
  await click('Open Settings, This PC'); await until(() => /Let my agents work on this PC/.test(document.body.textContent), 'Settings');
}

// Geometry: "Newest" and a card in view never stand together.
async function newest() {
  await app();
  const view = $('.transcript'), rect = (top, height) => ({ top, bottom: top + height, height, left: 0, right: 600, width: 600, x: 0, y: top });
  let top = 0;
  Object.defineProperties(view, { clientHeight: { configurable: true, get: () => 400 }, scrollHeight: { configurable: true, get: () => 1400 }, scrollTop: { configurable: true, get: () => top, set: v => { top = Math.max(0, Math.min(1000, v)); } } });
  view.getBoundingClientRect = () => rect(0, 400);
  const scroll = to => flush(() => { view.dispatchEvent(new dom.window.WheelEvent('wheel', { deltaY: to - top, bubbles: true })); top = to; view.dispatchEvent(new dom.window.Event('scroll')); });
  await scroll(1000); await scroll(500);
  assert.ok($('.newest') || button('Newest'), 'away from the end, without a card');
  queue.requests = [edit()]; await changed(); await until(() => $('.inline-pc-approval'), 'the card');
  let at = 100;
  $('.inline-pc-approval').getBoundingClientRect = () => rect(at, 250);
  await scroll(520); await scroll(480);
  assert.ok(!button('Newest'), 'the card is in view');
  at = 900; await scroll(300); await scroll(200);
  assert.ok(button('Newest'), 'the card is below: this is the way to it');
}
(async () => {
  await cards(); await words(); await chat(); await newest();
  await flush(() => root.unmount());
  console.log('PC link in the chat: order, answers, Stop, Go on, words and labels OK');
  process.exit(0);
})().catch(error => { console.error(error); process.exit(1); });
