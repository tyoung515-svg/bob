// Work on this PC over a server connection: settings, cards, the Yolo bar and what was done.
const assert = require('node:assert/strict'), { JSDOM } = require('jsdom');
const dom = new JSDOM('<div id="root"></div>', { url: 'http://localhost' });
for (const key of ['window', 'document', 'HTMLElement', 'Event', 'MouseEvent', 'KeyboardEvent', 'CustomEvent', 'localStorage']) global[key] = dom.window[key];
global.IS_REACT_ACT_ENVIRONMENT = true;
const eventModule = require.resolve('@tauri-apps/api/event');
require.cache[eventModule] = { id: eventModule, filename: eventModule, loaded: true, exports: { listen: async () => () => {} } };
const React = require('react'), { act } = React, { createRoot } = require('react-dom/client');
const { PcLinkSettings, PcModePicker, PcYoloBar, PcWork, PcWorkContext, PcWorkHere } = require('../src/portal/PcLink.tsx');
const { PcCard } = require('../src/portal/PcAccess.tsx');
const root = createRoot(document.getElementById('root'));
const flush = fn => act(async () => { await fn(); await new Promise(r => setTimeout(r, 5)); });
const show = (part, props) => flush(() => root.render(React.createElement(part, props)));
const text = () => document.getElementById('root').textContent;
const button = name => [...document.querySelectorAll('button')].find(b => b.textContent.trim() === name || b.getAttribute('aria-label') === name);
const click = name => flush(() => { assert.ok(button(name), 'button ' + name); button(name).click(); });
const type = (input, value) => flush(() => {
  Object.getOwnPropertyDescriptor(dom.window.HTMLInputElement.prototype, 'value').set.call(input, value);
  input.dispatchEvent(new Event('input', { bubbles: true }));
});

(async () => {
  // Settings: off until switched on, a folder when there is no bob-tree, Yolo only after the question.
  let view = { available: true, on: false }, noFolder = true;
  const changes = [];
  const settings = async (cmd, args) => {
    if (cmd === 'pc_link_get') return view;
    if (cmd === 'pc_phone_approvals_get') return { enabled: true };
    if (cmd === 'ide_pick_folder') return '/home/fixture/recipes';
    assert.equal(cmd, 'pc_link_set');
    const change = args.change; changes.push(change);
    if (change.do === 'on') {
      if (noFolder && !change.folder) throw 'choose_folder';
      view = { ...view, on: true, state: 'ready', state_text: 'Your agents can work on this PC.', mode: 'ask', start_folder: change.folder, folders: [], running: 0 };
    }
    if (change.do === 'mode') { if (change.mode === 'yolo') assert.equal(change.understood, true); view = { ...view, mode: change.mode }; }
    if (change.do === 'add_folder') view = { ...view, folders: [{ path: change.folder, at: 1700000000, added_from: 'phone' }] };
    if (change.do === 'remove_folder') view = { ...view, folders: [] };
    if (change.do === 'off') view = { available: true, on: false };
    return view;
  };
  await show(PcLinkSettings, { invoke: settings });
  const main = () => document.querySelector('[role="switch"]');
  assert.equal(main().checked, false);
  assert.ok(!text().includes('How much should they ask?'));
  await flush(() => main().click());
  assert.match(text(), /Which folder should your agents start in\?/);
  assert.equal(view.on, false);
  await type(document.querySelector('[aria-label="Start folder"]'), '/home/fixture/bob-tree');
  await click('Use this folder');
  assert.deepEqual(changes.at(-1), { do: 'on', folder: '/home/fixture/bob-tree' });
  assert.match(text(), /Your agents can work on this PC\./);
  const modes = () => [...document.querySelectorAll('[name="pc-link-mode"]')];
  assert.deepEqual(modes().map(m => m.checked), [true, false, false]);
  await flush(() => modes()[1].click());
  assert.equal(view.mode, 'auto');
  await flush(() => modes()[2].click());
  assert.equal(view.mode, 'auto', 'Yolo waits for the question');
  assert.match(document.querySelector('[role="dialog"]').textContent, /anywhere your account on this PC can, without asking you/);
  await click('Cancel');
  assert.equal(view.mode, 'auto');
  await flush(() => modes()[2].click());
  await click('Switch on Yolo');
  assert.equal(view.mode, 'yolo');
  await flush(() => [...document.querySelectorAll('button')].filter(b => b.textContent === 'Choose…')[1].click());
  assert.deepEqual(changes.at(-1), { do: 'add_folder', folder: '/home/fixture/recipes' });
  assert.match(text(), /added from your phone/);
  await click('Remove /home/fixture/recipes');
  assert.deepEqual(changes.at(-1), { do: 'remove_folder', folder: '/home/fixture/recipes' });
  await flush(() => main().click());
  assert.deepEqual(changes.at(-1), { do: 'off' });

  // The bar: only in Yolo, says where it came from, one press ends it.
  const sent = [];
  const bar = async (cmd, args) => { sent.push([cmd, args]); };
  await show(PcYoloBar, { link: { on: true, mode: 'auto' }, invoke: bar });
  assert.equal(text(), '');
  await show(PcYoloBar, { link: { on: true, mode: 'yolo', from: 'phone' }, invoke: bar });
  assert.match(text(), /without asking \(switched on from your phone\)/);
  await click('Switch off');
  assert.deepEqual(sent, [['pc_link_set', { change: { do: 'yolo_off' } }]]);
  // The owner may hide the bar. That switches nothing off, holds after a new start, and Settings brings it back.
  await click('Hide this');
  assert.equal(text(), '');
  assert.equal(sent.length, 1);
  await show(PcYoloBar, { key: 'again', link: { on: true, mode: 'yolo' }, invoke: bar });
  assert.equal(text(), '');
  await flush(() => require('../src/portal/yolo-skip.ts').resetYoloSkips());
  assert.match(text(), /your agents work on this PC without asking/);

  // A card names the place and gives the four answers; what is always asked has no wide answer.
  const request = { id: 'a'.repeat(32), task_id: 't', operation: 'pc.read', args: { path: '../recipes/soup.txt' }, args_sha256: 'x', agent: 'assistant',
    conversation_id: 'c', expires_at: Date.now() / 1000 + 300, lane: 'l', owner: 'o', principal: 'o', credential_epoch: 1 };
  const card = reason => ({ request, mode: 'approve', root: null, until: null, protected_reason: null, running: false,
    ask: { reason, path: '/home/fixture/recipes/soup.txt', folder: reason === 'outside' ? '/home/fixture/recipes' : null, note: null } });
  let queue;
  const decided = [];
  const decide = async (cmd, args) => { if (cmd === 'pc_poll') return queue; assert.equal(cmd, 'pc_decide'); decided.push(args.decision); return {}; };
  const answers = [['Allow once', 'allow_once'], ['For this chat', 'allow_chat'], ['Always', 'allow_folder'], ['No', 'deny']];
  for (const [name, decision] of answers) {
    await new Promise(r => setTimeout(r, 1010)); // two presses in a row never answer two cards
    queue = { requests: [card('outside')], outcomes: {}, tasks: [], link: { on: true, mode: 'ask' } };
    await show(PcCard, { key: decision, card: card('outside'), invoke: decide, refresh: async () => {} });
    assert.match(text(), /outside the folders your agents may use/);
    assert.match(text(), /\/home\/fixture\/recipes\/soup\.txt/);
    await click(name);
    assert.equal(decided.at(-1), decision);
  }
  for (const reason of ['change', 'protected', 'system']) {
    await show(PcCard, { key: reason, card: card(reason), invoke: decide, refresh: async () => {} });
    assert.ok(button('Allow once') && button('No'));
    assert.ok(!button('Always') && !button('For this chat'), reason);
  }
  // The step changed while the owner looked at it: nothing is allowed.
  await new Promise(r => setTimeout(r, 1010));
  queue = { requests: [{ ...card('outside'), ask: { ...card('outside').ask, path: '/home/fixture/other.txt' } }], outcomes: {}, tasks: [], link: { on: true, mode: 'ask' } };
  await show(PcCard, { key: 'stale', card: card('outside'), invoke: decide, refresh: async () => {} });
  await click('Allow once');
  assert.equal(decided.length, answers.length);
  assert.ok(document.querySelector('[role="alert"]'));

  // What was done, in order, with undo.
  const undone = [];
  const outcomes = {
    b: { status: 'done', operation: 'pc.edit', conversation_id: 'c', time: 10, time_ms: 10200, path: '/home/fixture/bob-tree/water.py', diff: '-12\n+15', undo: 'possible' },
    a: { status: 'done', operation: 'pc.read', conversation_id: 'c', time: 10, time_ms: 10100, path: '/home/fixture/bob-tree/water.py' },
    d: { status: 'failed', operation: 'pc.run', conversation_id: 'c', time: 11, request_args: { command: 'python3 test.py' }, stderr: 'one test failed', reason: 'Exit code 1' },
    e: { status: 'denied', operation: 'pc.write', conversation_id: 'c', time: 12, request_args: { path: 'notes.txt' } },
    f: { status: 'done', operation: 'pc.read', conversation_id: 'other', time: 9, path: '/home/fixture/other' },
  };
  const work = { queue: { requests: [], tasks: [], outcomes, link: { on: true, mode: 'ask' } }, conversationId: 'c', refresh: async () => {},
    invoke: async (cmd, args) => { assert.equal(cmd, 'pc_undo'); undone.push(args.requestId); if (undone.length > 1) throw 'The file changed after this step, so nothing was put back.'; } };
  await show(PcWork, work);
  assert.match(text(), /On this PC · 4 steps · 1 file change · 1 command/);
  const rows = [...document.querySelectorAll('li')].map(r => r.textContent);
  assert.match(rows[0], /^Read.*done/); assert.match(rows[1], /^Changed.*Undo/); assert.match(rows[2], /^Run python3 test\.py did not work/); assert.match(rows[3], /^Write notes\.txt you said no/);
  assert.ok(!text().includes('/home/fixture/other'));
  await click('Undo');
  assert.deepEqual(undone, ['b']);
  assert.match(text(), /Put back as it was/);
  await click('Undo');
  assert.match(text(), /changed after this step/);
  await show(PcWork, { ...work, queue: { ...work.queue, link: undefined } });
  assert.equal(text(), '', 'Bob on this PC shows its work as before');

  // Moved files: the way back stands in sight while the steps are folded, and does not come up again after a no.
  const moved = { status: 'done', operation: 'pc.files', conversation_id: 'c', time: 13, request_args: { action: 'move', paths: ['/a'], to: '/b' }, done: 4, undo: 'possible' }, back = [];
  await show(PcWork, { ...work, key: 'moved', invoke: async (cmd, args) => { back.push([cmd, args.requestId]); }, queue: { ...work.queue, outcomes: { ...outcomes, g: moved } } });
  const line = document.querySelector('.pc-back'); assert.match(line.textContent, /^Moved 4 items\.Undo$/); assert.ok(!line.closest('details'));
  await act(async () => line.querySelector('button').click()); assert.deepEqual(back, [['pc_undo', 'g']]);
  assert.match(document.querySelector('.pc-back').textContent, /Put back as it was/);
  // Two moves in one answer: each has its own way back.
  await show(PcWork, { ...work, key: 'two', invoke: async (cmd, args) => { back.push([cmd, args.requestId]); }, queue: { ...work.queue, outcomes: { ...outcomes, g: { ...moved, done: 3 }, h: { ...moved, time: 14, done: 1 } } } });
  const lines = () => [...document.querySelectorAll('.pc-back')].map(line => line.textContent); assert.deepEqual(lines(), ['Moved 3 items.Undo', 'Moved 1 item.Undo']);
  await act(async () => document.querySelectorAll('.pc-back button')[1].click()); assert.deepEqual(back[1], ['pc_undo', 'h']);
  assert.match(lines()[1], /Put back as it was/); assert.equal(lines()[0], 'Moved 3 items.Undo');
  await show(PcWork, { ...work, key: 'back', queue: { ...work.queue, outcomes: { ...outcomes, g: { ...moved, undo: 'done' } } } });
  assert.equal(document.querySelector('.pc-back'), null);

  // The steps stand under the answer they belong to, also after a new message is sent.
  const steps = { ...work, queue: { ...work.queue, link: { on: true, mode: 'ask' }, running: [{ id: 'z', conversation_id: 'c', operation: 'pc.run', args: { command: 'make' } }] } };
  const under = (sentAt, props) => show(PcWorkContext.Provider, { value: { ...steps, sentAt }, children: React.createElement(PcWorkHere, props) });
  await under(0, { from: 0, to: 11000 });
  assert.match(text(), /On this PC · 2 steps/); assert.ok(!text().includes('make'));
  await under(0, { from: 11000 });
  assert.match(text(), /On this PC · 3 steps.*working/); assert.match(text(), /cannot be undone here/);
  await under(11500, { from: 11000 });
  assert.match(text(), /On this PC · 1 step ·/); assert.ok(!text().includes('make'), 'what runs now belongs to the new message');

  // Beside the message box: the mode, and the way on after Stop.
  const set = [];
  const picker = (link, lastMessage = 0) => show(PcModePicker, { link, conversationId: 'c', lastMessage, invoke: async (cmd, args) => { set.push(args.change); } });
  const choose = value => flush(() => { const box = document.querySelector('[aria-label="Mode on this PC"]');
    Object.getOwnPropertyDescriptor(dom.window.HTMLSelectElement.prototype, 'value').set.call(box, value); box.dispatchEvent(new Event('change', { bubbles: true })); });
  await picker({ on: true, mode: 'ask', state: 'ready' });
  assert.match(text(), /^On this PC/); assert.ok(!button('Go on'));
  await choose('auto');
  assert.deepEqual(set.at(-1), { do: 'mode', mode: 'auto', understood: false });
  await choose('yolo');
  assert.equal(set.length, 1, 'Yolo waits for the question');
  assert.match(text(), /Bob reads the command text only\. A script can reach everything your account can\./);
  await click('Switch on Yolo');
  assert.deepEqual(set.at(-1), { do: 'mode', mode: 'yolo', understood: true });
  await picker({ on: true, mode: 'ask', state: 'ready', stopped: { c: 100, other: 900 } }, 50);
  await click('Go on');
  assert.deepEqual(set.at(-1), { do: 'go_on' });
  await picker({ on: true, mode: 'ask', state: 'ready', stopped: { c: 100, other: 900 } }, 200);
  assert.ok(!button('Go on'), 'a newer message goes on by itself');
  await picker({ on: true, mode: 'ask', state: 'other' });
  assert.equal(text(), '');

  // Settings: used by another Bob means off here; folders of one chat can be taken back; a changed file is said.
  const seen = [];
  const other = { available: true, on: true, mode: 'ask', state: 'other', state_text: 'This connection belongs to another Bob.', start_folder: '/home/fixture/bob-tree', folders: [],
    chat_folders: [{ path: '/home/fixture/recipes', conversation_id: 'c', added_from: 'phone' }], notice: 'The settings file for this PC was changed by another program.' };
  await show(PcLinkSettings, { key: 'other', invoke: async (cmd, args) => { if (cmd === 'pc_link_set') seen.push(args.change); return cmd === 'pc_phone_approvals_get' ? { enabled: true } : other; } });
  assert.equal(main().checked, false);
  await flush(() => main().click());
  assert.equal(seen.at(-1).do, 'on');
  assert.match(text(), /allowed from your phone/);
  await click('Remove /home/fixture/recipes for one chat');
  assert.deepEqual(seen.at(-1), { do: 'remove_chat_folder', folder: '/home/fixture/recipes', conversation: 'c' });
  await click('OK');
  assert.deepEqual(seen.at(-1), { do: 'notice_read' });

  // Activity: no dash for a time that is not known, and the answer that was given.
  const { ActivityTrail } = require('../src/portal/ActivityTrail.tsx');
  await show(ActivityTrail, { activity: [], conversationId: 'c', queue: { requests: [], outcomes: { g: { status: 'done', operation: 'pc.read', conversation_id: 'c', time: 9,
    phone_approval: { channel: 'app', decided_at: 1, answer: 'allow_chat' } } } } });
  assert.match(text(), /Folder allowed for this chat from your phone/); assert.ok(!text().includes('—'));
  root.unmount();
  console.log('PC link screens: settings, bar, cards and work list OK');
  process.exit(0);
})().catch(error => { console.error(error); process.exit(1); });
