// Work on this PC over a server connection, in a real browser: every card shows its buttons at 1440x940 and 1024x700,
// "Newest" never pushes a waiting card up, and the change is there once. Made-up folders, one in-memory server.
//   PL2_SHOTS=<folder> [PLAYWRIGHT=<folder of playwright-core>] node harness/pl2-shots.mjs
import { createServer } from 'vite';
import { createRequire } from 'node:module';
import { homedir } from 'node:os';
import { resolve } from 'node:path';
import { mkdir } from 'node:fs/promises';
import assert from 'node:assert/strict';
const { chromium } = createRequire(import.meta.url)(process.env.PLAYWRIGHT ?? resolve(homedir(), 'Projects/napkincraft/node_modules/playwright-core'));
const dir = resolve(process.env.PL2_SHOTS ?? 'harness/.artifacts/pl2'), only = process.argv.slice(2);
await mkdir(dir, { recursive: true });
const vite = await createServer({ server: { host: '127.0.0.1', port: 0, strictPort: false, hmr: false, fs: { allow: [resolve('..')] } }, logLevel: 'error' });
await vite.listen();
const origin = vite.resolvedUrls.local[0], errors = [];

function fixture() {
  const now = Date.now(), iso = ago => new Date(now - ago * 1000).toISOString(), HOME = '/home/garden', DAY = HOME + '/bob-tree';
  const offers = ['conversations.list', 'conversations.get', 'messages.page', 'queue.list'];
  const operations = Object.fromEntries([...offers, 'commands.list', 'commands.run'].map(name => [name, { contract_versions: [1] }]));
  const faces = ['Assistant', 'Builder', 'Researcher'].map(name => ({ id: name.toLowerCase(), name, allowed: true }));
  const hello = { identity: { sub: 'garden', gateway: 'fixture', faces, may_touch: [], may_not_touch: [], expires_at: '2099-01-01' }, operations, server: {}, gaps: [], offers };
  const chats = faces.map((face, i) => ({ id: face.id, face_id: face.id, title: ['Prices of the plant stall', 'Add coriander to the stall', 'Soil'][i], created_at: iso(9000), updated_at: iso(300 + i) }));
  const messages = [
    { id: 'u1', role: 'user', content: 'Which plants do we sell?', created_at: iso(900), metadata: { request_id: 'r1' } },
    { id: 'a1', role: 'assistant', content: 'Basil, mint and lemon grass. The list is in `shop/prices.py`, and `README.md` says how to add a new one.', created_at: iso(860),
      metadata: { request_id: 'r1', steps: [{ n: 1, tool: 'pc_read', text: 'Read a file on this PC', since: iso(892), ms: 21, ok: true }] } },
    { id: 'u2', role: 'user', content: 'Add coriander at 35 THB, and write the change into the change log.', created_at: iso(60), metadata: { request_id: 'r2' } },
  ];
  const step = (id, operation, args, ask, extra = {}) => ({ request: { id: id.repeat(32), task_id: 't', operation, args, args_sha256: id.repeat(64), agent: 'assistant', conversation_id: 'assistant',
    created_at: now / 1000, expires_at: now / 1000 + 594, lane: 'l', owner: 'o', principal: 'o', credential_epoch: 1 }, mode: 'approve', root: null, until: null, protected_reason: null, running: false, ask: { path: null, folder: null, note: null, ...ask }, ...extra });
  const say = (title, facts, risk, risk_reason, says) => ({ v: 1, title, facts: facts.map(([label, value]) => ({ label, value })), risk, risk_reason, raw: true, ...(says ? { says } : {}) });
  const UNKNOWN = ['risky', 'Bob could not tell what this does.'], CHANGE = ['risky', 'This can replace existing work.'];
  const old = 'PRICES = {"basil": 40, "mint": 30, "lemon grass": 25}', next = 'PRICES = {"basil": 40, "mint": 30, "lemon grass": 25, "coriander": 35}';
  const cards = {
    edit: step('a', 'pc.edit', { path: 'shop/prices.py', old, new: next }, { reason: 'change' }, {
      preview: `--- a/prices.py\n+++ b/prices.py\n@@ -3,7 +3,7 @@\n # Prices in THB. One line for each plant.\n \n \n-${old}\n+${next}\n \n \n def price(name):\n`,
      about: say('Edit a file on your PC?', [['Path', 'shop/prices.py'], ['Replace', old], ['With', next]], ...CHANGE) }),
    newfile: step('b', 'pc.write', { path: 'shop/CHANGES.md', content: '# Changes\n\n- 29 December: coriander is new, 35 THB.\n- 20 December: mint costs 30 THB.\n', preimage_sha256: null }, { reason: 'change' },
      { about: say('Write a file on your PC?', [['Path', 'shop/CHANGES.md'], ['Bytes', '78']], ...CHANGE) }),
    replace: step('c', 'pc.write', { path: 'shop/README.md', content: '# Plant stall\n\nPrices are in prices.py.\nRun the tests after every change.\n', preimage_sha256: 'd'.repeat(64) }, { reason: 'change' },
      { about: say('Write a file on your PC?', [['Path', 'shop/README.md'], ['Bytes', '74']], ...CHANGE) }),
    run: step('d', 'pc.run', { shell: 'bash', argv: ['-lc', 'PYTHONPATH=shop python3 -m unittest discover -s tests'], cwd: '.', timeout_s: 120 }, { reason: 'change' },
      { about: say('Run this command?', [['Command', 'PYTHONPATH=shop python3 -m unittest discover -s tests'], ['Folder', '.']], ...UNKNOWN) }),
    risky: step('e', 'pc.run', { shell: 'bash', argv: ['-lc', 'rm -r old-photos'], cwd: '.', timeout_s: 120 }, { reason: 'change', note: 'This deletes a whole folder, or a place only the running command knows.' },
      { about: say('Delete files or folders?', [['Command', 'rm -r old-photos'], ['Folder', '.']], 'risky', 'This can permanently delete files.') }),
    outside: step('f', 'pc.read', { path: HOME + '/recipes/soup.txt' }, { reason: 'outside', path: HOME + '/recipes/soup.txt', folder: HOME + '/recipes' },
      { about: say('Read a file on your PC?', [['Outside the allowed folders', HOME + '/recipes/soup.txt'], ['Path', HOME + '/recipes/soup.txt']], 'low', 'This only reads information.') }),
  };
  // A whole program in one file: longer than any window. And a long command, outside, with a note.
  cards.long = step('1', 'pc.write', { path: 'shop/stock.py', content: Array.from({ length: 90 }, (_, i) => `ROW_${i} = ${i} * 5  # the plants of day ${i}`).join('\n') + '\n', preimage_sha256: null }, { reason: 'change' },
    { file: { kind: 'new', bytes: 3200, text: Array.from({ length: 90 }, (_, i) => `ROW_${i} = ${i} * 5  # the plants of day ${i}`).join('\n'), cut: false }, about: say('Write a file on your PC?', [['Path', 'shop/stock.py'], ['Bytes', '3200']], ...CHANGE) });
  cards.longrun = step('2', 'pc.run', { shell: 'bash', argv: ['-lc', Array.from({ length: 14 }, (_, i) => `cp shop/part_${i}.py ${HOME}/recipes/part_${i}.py`).join(' && ')], cwd: 'shop', timeout_s: 120 }, { reason: 'outside', path: HOME + '/recipes/part_0.py', folder: HOME + '/recipes', note: 'The command also writes there.' },
    { about: say('Run this command?', [['Command', Array.from({ length: 14 }, (_, i) => `cp shop/part_${i}.py ${HOME}/recipes/part_${i}.py`).join(' && ')], ['Folder', 'shop']], 'unknown', 'Bob cannot judge this command.') });
  const link = { on: true, mode: 'ask', paused: false, state: 'ready', stopped: {}, from: null, start_folder: DAY };
  const s = window.pl2 = { cards, messages, chats, hello, link, queue: { requests: [], outcomes: {}, tasks: [], running: [], link }, calls: [], view: { stopped_at: null, running: 0 }, now, iso, running: [], stopped: [] };
  s.done = (id, operation, ago, extra) => { s.queue.outcomes[id] = { status: 'done', operation, conversation_id: 'assistant', time: (now - ago * 1000) / 1000, time_ms: now - ago * 1000, elapsed_ms: 20, ...extra }; };
  s.changed = () => window.dispatchEvent(new Event('bob-pc-changed'));
  s.emit = (event, data) => window.fixtureEvent({ event, data });
  s.reply = (rid, text, more = {}) => { const frame = { type: 'reply_so_far', conversation_id: 'assistant', request_id: rid, seq: Date.now() % 1e9, turn_origin: 'owner', text, started_at: iso(42), updated_at: new Date().toISOString(), steps: [], face_id: 'assistant', ...more };
    s.running = [frame]; chats[0].running = true; return s.emit('wake_turn', frame); };
  window.fixtureOverride = (cmd, args) => {
    s.calls.push([cmd, args]);
    switch (cmd) {
      case 'portal_connection_get': return { connection_configured: true, mode: { value: 'server' } };
      case 'portal_hello': return hello;
      case 'portal_reconnect': return { hello, target: 'fixture' };
      case 'portal_catalog': return { faces, models: [{ id: 'claude', backend: 'claude', model: 'sonnet', label: 'sonnet', available: true }], backends: [{ id: 'claude', available: true }], capabilities: { operations, actions: [], warnings: [] } };
      case 'portal_conversations': return { items: chats, total: chats.length };
      case 'portal_conversation_open': return { conversation: chats.find(c => c.id === args.id), messages: args.id === 'researcher' ? [] : messages, has_more: false };
      case 'portal_messages_more': return { items: messages, has_more: false };
      case 'portal_chat_follow': setTimeout(() => { s.emit('following', { type: 'following', offers, chats: args.chats, running: s.running }); for (const frame of s.running) s.emit('wake_turn', frame); }); return args;
      case 'portal_queue_list': return { items: [], stamp: '1', total: 0 };
      case 'portal_commands_list': return [{ name: 'pc', aliases: [], usage: '/pc', description: 'See how your agents may use this PC', group: 'This PC', takes_argument: 'optional', runs_on: 'service' },
        { name: 'model', aliases: [], usage: '/model', description: 'Choose the model', group: 'Chat', takes_argument: 'optional', runs_on: 'service' }];
      case 'portal_commands_run': return { handled: true, reply: 'Your agents can work on garden-pc. Mode Ask. Start folder: ' + DAY + '.', choices: [], action: null };
      case 'portal_send': messages.push({ id: 'm' + messages.length, role: 'user', content: args.content, created_at: new Date().toISOString(), metadata: { request_id: args.request_id } }); s.last = args.request_id; return { request_id: args.request_id, accepted: true };
      case 'pc_poll': return structuredClone(s.queue);
      case 'pc_link_get': return { available: true, on: true, platform: 'linux', default_folder: DAY, start_folder: DAY, folders: [{ path: HOME + '/recipes', added_from: 'pc', at: now / 1000 }], mode: s.queue.link?.mode ?? 'ask', state: 'ready', state_text: 'Your agents can work on this PC.', running: 0, chat_folders: [], left_running: s.queue.link?.left_running, ...s.view };
      case 'pc_phone_approvals': return true;
      case 'pc_link_set': if (args.change.mode) s.queue.link.mode = args.change.mode; s.changed(); return {};
      case 'pc_revoke': s.queue.running = []; s.queue.link.stopped = { [args.conversationId]: Date.now() / 1000 }; s.changed(); return { revoked: true };
      case 'pc_decide': s.queue.requests = s.queue.requests.filter(c => c.request.id !== args.requestId); return {};
    }
  };
}

const browser = await chromium.launch({ executablePath: '/usr/bin/google-chrome-stable', headless: true });
const SIZES = [[1440, 940], [1024, 700]], THEMES = ['light', 'dark'];
async function windowFor(width, height, theme) {
  const page = await browser.newPage({ viewport: { width, height }, colorScheme: theme, locale: 'en-US', timezoneId: 'Asia/Jakarta', reducedMotion: 'reduce' });
  page.setDefaultTimeout(9000);
  page.on('pageerror', e => errors.push(e.message));
  await page.route('**/*', route => route.request().url().startsWith(origin) ? route.continue() : route.abort());
  await page.addInitScript(fixture);
  await page.goto(origin + 'harness/look.html');
  await page.locator('.portal-rail [data-id="agents"]').click();
  await page.locator('.agent-row').first().waitFor({ state: 'attached' });
  return page;
}
async function open(page, name = 'Assistant') {
  if (!await page.locator('.portal-sidebar').isVisible()) await page.getByRole('button', { name: 'Expand conversation list' }).first().click();
  await page.locator('.agent-row').filter({ hasText: name }).first().click();
  await page.locator('#composer:enabled').waitFor();
}
/** The card asks, `reply` runs. */
async function ask(page, name, who = 'assistant') {
  await page.evaluate(([name, who]) => { const s = window.pl2, card = structuredClone(s.cards[name]); card.request.agent = card.request.conversation_id = who;
    s.reply('r2', '', { conversation_id: who, steps: [{ n: 1, tool: 'pc_read', text: 'Read a file on this PC', since: s.iso(40), ms: 21, ok: true }] }); s.queue.requests = [card]; s.changed(); }, [name, who]);
  await page.locator('.transcript .pc-link-card').waitFor();
  await page.waitForTimeout(250);
}
async function command(page, text) {
  await page.locator('#composer').fill(text); await page.keyboard.press('Escape'); await page.keyboard.press('Enter');
}
const box = locator => locator.evaluate(el => { const r = el.getBoundingClientRect(); return { top: r.top, bottom: r.bottom, left: r.left, right: r.right, height: r.height }; });
/** What the owner can press is in view, under its title, and nothing lies on it. */
async function sees(page, label, buttons) {
  const thread = await box(page.locator('.transcript')), card = page.locator('.transcript .inline-pc-approval').last();
  for (const name of buttons) {
    const button = card.getByRole('button', { name, exact: true }), r = await box(button);
    assert.ok(r.top >= thread.top - 1 && r.bottom <= thread.bottom + 1, `${label}: "${name}" is in view (${Math.round(r.top)}-${Math.round(r.bottom)} in ${Math.round(thread.top)}-${Math.round(thread.bottom)})`);
    assert.ok(await button.evaluate(el => { const r = el.getBoundingClientRect(); return el.contains(document.elementFromPoint(r.left + r.width / 2, r.top + 3)) && el.contains(document.elementFromPoint(r.left + r.width / 2, r.bottom - 3)); }), `${label}: nothing lies on "${name}"`);
  }
  const title = await box(card.locator('h3').first());
  assert.ok(title.top >= thread.top - 1 && title.bottom <= thread.bottom + 1, `${label}: the title is in view`);
  assert.equal(await page.locator('.newest').count(), 0, `${label}: no "Newest" while the card is in view`);
}
const STATES = {
  async edit(page, label) { await open(page); await ask(page, 'edit'); await sees(page, label, ['No', 'Allow once']);
    const text = await page.locator('.transcript .pc-link-card').innerText(); assert.equal(text.split('"coriander": 35').length, 2, 'the change is there once'); assert.match(text, /Low risk/); },
  async builder(page, label) { await open(page, 'Builder'); await ask(page, 'edit', 'builder'); await sees(page, label, ['No', 'Allow once']); },
  async newfile(page, label) { await open(page); await ask(page, 'newfile'); await sees(page, label, ['No', 'Allow once']); assert.match(await page.locator('.transcript .pc-link-card').innerText(), /This is a new file[\s\S]*coriander is new/); },
  async replace(page, label) { await open(page); await ask(page, 'replace'); await sees(page, label, ['No', 'Allow once']); },
  async run(page, label) { await open(page); await ask(page, 'run'); await sees(page, label, ['No', 'Allow once']); assert.match(await page.locator('.transcript .pc-link-card').innerText(), /Bob cannot judge this command[\s\S]*bob-tree|bob-tree[\s\S]*Bob cannot judge this command/); },
  async risky(page, label) { await open(page); await ask(page, 'risky'); await sees(page, label, ['No', 'Allow once']); },
  async outside(page, label) { await open(page); await ask(page, 'outside'); await sees(page, label, ['No', 'Allow once', 'For this chat', 'Always']); },
  async long(page, label) { await open(page); await ask(page, 'long'); await sees(page, label, ['No', 'Allow once']); },
  async longrun(page) { await open(page); await ask(page, 'longrun'); await page.locator('.transcript').hover(); await page.mouse.wheel(0, 900); await page.waitForTimeout(300); for (const name of ['No', 'Allow once', 'For this chat', 'Always']) { const r = await box(page.locator('.transcript .pc-link-card').getByRole('button', { name, exact: true })), t = await box(page.locator('.transcript')); assert.ok(r.top >= t.top - 1 && r.bottom <= t.bottom + 1, name); } },
  async needs(page) { await open(page); await ask(page, 'edit'); await page.locator('.portal-rail [data-id="needs"], .portal-rail [data-id="needs_you"], .portal-rail [data-id="attention"]').first().click(); await page.waitForTimeout(300); },
  async off(page) { await page.evaluate(() => { window.pl2.queue.link = null; window.pl2.changed(); }); await open(page); if (await page.locator('#activity-panel').isHidden()) await page.getByRole('button', { name: /Activity/ }).first().click(); await page.locator('#pc-access-control').scrollIntoViewIfNeeded(); },
  async scrolled(page, label) { await open(page); await ask(page, 'edit'); await page.locator('.transcript').hover(); await page.mouse.wheel(0, -400); await page.waitForTimeout(300);
    const newest = page.locator('.newest'); if (await newest.count()) { const card = page.locator('.transcript .inline-pc-approval'), a = await box(newest), c = await box(card); assert.ok(a.top >= c.bottom || a.bottom <= c.top || (await box(page.locator('.transcript'))).bottom <= a.top, 'not on the card'); } },
  async commands(page, label) {
    await open(page); await page.evaluate(() => { window.pl2.messages.push({ id: 'a2', role: 'assistant', content: 'Coriander is in the list now.', created_at: window.pl2.iso(20), metadata: { request_id: 'r2' } }); window.pl2.running = []; });
    await page.locator('.agent-row').filter({ hasText: 'Builder' }).first().click(); await open(page);
    for (let i = 1; i <= 8; i++) { await command(page, '/pc'); await page.waitForFunction(n => document.querySelectorAll('.slash-command-notice').length === n, i); }
    await page.locator('#composer').fill('Now raise the price of mint to 32 THB.'); await page.keyboard.press('Enter');
    await page.waitForFunction(() => window.pl2.last);
    await page.evaluate(() => { const s = window.pl2, card = structuredClone(s.cards.edit); s.reply(s.last, 'I look at the price list first.'); s.queue.requests = [card]; s.changed(); });
    await page.locator('.transcript .pc-link-card').waitFor(); await page.waitForTimeout(250);
    await sees(page, label, ['No', 'Allow once']);
    const order = await page.locator('.transcript').evaluate(el => { const all = [...el.querySelectorAll('.slash-command-notice, .msg, .inline-pc-approval')]; return all.map(x => x.classList.contains('inline-pc-approval') ? 'card' : x.classList.contains('msg') ? 'message' : 'command').join(' '); });
    assert.match(order, /command message (message )?card$/, order);
  },
  async stopped(page) {
    await open(page); await page.evaluate(() => { const s = window.pl2; s.messages.push({ id: 'a2', role: 'assistant', content: 'I have started the long check.', stopped_reason: 'user', created_at: s.iso(20), metadata: { request_id: 'r2', stopped_reason: 'user' } }); s.done('x1', 'pc.run', 22, { status: 'stopped', elapsed_ms: 5400, request_args: { argv: ['-lc', './long_check.sh'] } }); s.queue.link.stopped = { assistant: Date.now() / 1000 - 18 }; });
    await page.locator('.agent-row').filter({ hasText: 'Builder' }).first().click(); await open(page); await page.evaluate(() => window.pl2.changed());
    await page.getByRole('button', { name: 'Go on', exact: true }).waitFor();
  },
  async goon(page) {
    await STATES.stopped(page); await page.getByRole('button', { name: 'Go on', exact: true }).click();
    await page.locator('.msg.user').filter({ hasText: 'Go on' }).waitFor();
    assert.equal(await page.evaluate(() => window.pl2.calls.filter(c => c[0] === 'portal_send').length), 1);
    await page.waitForFunction(() => window.pl2.last); await page.evaluate(() => window.pl2.reply(window.pl2.last, 'I run the check again from the start: it had not written anything.'));
    await page.getByRole('button', { name: 'Go on', exact: true }).waitFor({ state: 'detached' });
  },
  async restarted(page) {
    await open(page); await page.evaluate(() => { const s = window.pl2; s.messages.push({ id: 'a2', role: 'assistant', content: 'Bob lost contact with the model. Please try again.', created_at: s.iso(10), metadata: { request_id: 'r2', stopped_reason: 'model_unreachable', steps: [{ n: 1, tool: 'pc_run', text: 'Ran a command on this PC', since: s.iso(44), ms: 34000, ok: false }] } });
      s.queue.running = [{ id: 'y1', conversation_id: 'assistant', operation: 'pc.run', args: { argv: ['-lc', './long_check.sh --all'] }, started: s.now / 1000 - 44 }]; });
    await page.locator('.agent-row').filter({ hasText: 'Builder' }).first().click(); await open(page); await page.evaluate(() => window.pl2.changed());
    await page.locator('.pc-step-runs').waitFor(); assert.ok(await page.getByRole('button', { name: 'Send again' }).isDisabled());
  },
  async left(page) {
    await open(page); await page.evaluate(() => { const s = window.pl2; s.queue.link.mode = 'yolo'; s.queue.link.left_running = [{ id: 'z1', conversation_id: 'assistant', what: './long_check.sh --all' }]; s.changed(); });
    await page.locator('.pc-left').waitFor();
  },
  async settings(page) {
    await page.evaluate(() => { const s = window.pl2; s.view = { stopped_at: Date.now() / 1000 - 600, left_running: [{ id: 'z1', conversation_id: 'assistant', what: './long_check.sh --all' }] }; });
    await page.locator('.portal-rail [data-id="settings"]').click(); await page.getByRole('button', { name: 'This PC', exact: true }).first().click(); await page.getByText('Let my agents work on this PC').waitFor();
  },
  async activity(page) {
    await open(page); await page.evaluate(() => { const s = window.pl2; s.messages.push({ id: 'a2', role: 'assistant', content: 'Coriander is in the list, and the change log has a new line.', created_at: s.iso(20), metadata: { request_id: 'r2', steps: [{ n: 1, tool: 'pc_search', text: 'Searched files on this PC', since: s.iso(58), ms: 0, ok: true }, { n: 2, tool: 'pc_edit', text: 'Changed a file on this PC', since: s.iso(40), ms: 23, ok: true }] } });
      s.done('x1', 'pc.search', 58, { elapsed_ms: 0, request_args: { path: '.', pattern: 'basil' } }); s.done('x2', 'pc.edit', 40, { path: '/home/garden/bob-tree/shop/prices.py', undo: 'possible', diff: s.cards.edit.preview }); s.done('x3', 'pc.run', 25, { elapsed_ms: 5458, request_args: { argv: ['-lc', 'python3 -m unittest'] }, stdout: 'OK' }); });
    await page.locator('.agent-row').filter({ hasText: 'Builder' }).first().click(); await open(page); await page.evaluate(() => window.pl2.changed());
    await page.locator('.pc-work').first().waitFor(); if (await page.locator('#activity-panel').isHidden()) await page.getByRole('button', { name: /Activity/ }).first().click();
    // The arrow stays at the top, clear of a scrollbar that lies over the edge, and nothing lies on it.
    assert.ok(await page.getByRole('button', { name: 'Collapse Activity' }).evaluate(el => { const panel = el.parentElement; panel.scrollTop = panel.scrollHeight;
      const r = el.getBoundingClientRect(), p = panel.getBoundingClientRect(), seen = el.contains(document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2));
      panel.scrollTop = 0; return seen && r.top >= p.top && p.right - r.right >= 16; }), 'the arrow of the Activity panel is in reach');
  },
  async yoloword(page) { await open(page); await command(page, '/pc yolo'); await page.getByRole('dialog', { name: 'Switch on Yolo' }).waitFor(); },
};
let failed = 0;
for (const [width, height] of SIZES) for (const theme of THEMES) for (const [name, run] of Object.entries(STATES)) {
  const label = [name, width, theme].join('-');
  if (only.length && !only.includes(name)) continue;
  const page = await windowFor(width, height, theme);
  try { await run(page, label); assert.deepEqual(errors.splice(0), []); }
  catch (error) { failed++; console.error('FAIL', label, String(error.message).split('\n').slice(0, 6).join('\n')); }
  await page.mouse.move(0, 0); await page.screenshot({ path: resolve(dir, label + '.png'), animations: 'disabled' });
  await page.close();
}
await browser.close(); await vite.close();
console.log(failed ? failed + ' failed' : 'PC link in a real browser: buttons in view, change once, commands in order OK');
process.exit(failed ? 1 : 0);
