// What a reply changed, in a real browser: the whole window with a made-up server that answers after the record of changes.
//   SHOTS=<folder> [ONLY=<text>] [WIDTHS=1440,1024,800,420] [LARGE=1] node harness/changes-shots.mjs
import { createServer } from 'vite';
import { createRequire } from 'node:module';
import { homedir } from 'node:os';
import { resolve } from 'node:path';
import { mkdir } from 'node:fs/promises';
import { realpathSync } from 'node:fs';
import assert from 'node:assert/strict';
const require = createRequire(import.meta.url);
const { chromium } = require(process.env.PLAYWRIGHT ?? resolve(homedir(), 'Projects/napkincraft/node_modules/playwright-core'));
const { changesServer } = require('./changes-server.cjs');
const sample = require('./fixtures/changes-sample.json');
// Real pictures instead of the two made-up ones, so that something is there to see.
Object.assign(Object.values(sample.lines).find(row => row.before), { before: { mime: 'image/png', size: 301, data: 'iVBORw0KGgoAAAANSUhEUgAAAHgAAABQCAIAAABd+SbeAAAA9ElEQVR42u3cQRHDQAwDQMEpxMIpur4DoRTyic+1d0YAMvu8WMp1faUgQQAatIAGDZoCaNACGjTo1t/3en/uB/Szvn8hnkm+ncUzWLmVdQYTt+LOBuUO1tlA3IE7q5QPWmeb8inrLFQ+Yp2dyvXWoCdCt1Iuts5m5Upr0LOg2yqXWYdyjTVo0KDnKRdYgwYNeqTy09agQYMGDRo0aNCgQYMGDRo0aNCgQYPeCe09GjRo0P6CgwYN2u3dwNs716SgJ0K7+NdhAQ1az1BzVnNWF9y6gb0Oex0WaGwq2VSyEmb3zpKjJUcBDRq0gAYtoEGDFtBD8gMKL07EPQDrqwAAAABJRU5ErkJggg==' },
  after: { mime: 'image/png', size: 374, data: 'iVBORw0KGgoAAAANSUhEUgAAAHgAAABQCAIAAABd+SbeAAABPUlEQVR42u3cu23FQAwEwC3sVeKKXYljleDAsVOKnwFYwUAQ7o7k5nl+VEEFAWjQCjRo0BRA/1ffXx/QFcp/BbpCeZx15irPss5o5UHWma48xToLlEdYZ4dyf+usUW5unU3Kna2zTLmtdfYp97TOSuWG1tmq3M06i5VbWWe3ch/rrFduYp0Lyh2sc0T5devcUX7XOqeUX7TONeW3rHNQ+RXr3FSut85Z5WLrXFautM5x5TLrUK6xDuUa61CusQ7lGutQrrEO5RrrUK6x9kWP/aL9o506Np46nKPdDDfeDL11eL3b+HrnPVqH5aNnqGeoC26uw1yHSSWzd6ZJTZOajzbxb+LfDoutLHuG9gxtztoFtwsu3UBehwQaCTQylaSEgZZ7NwFakqNsUmm7oOVHS0QH/cj4V6BBg1agp9cvfNSxTich9AAAAAAASUVORK5CYII=' } });
const dir = resolve(process.env.SHOTS ?? 'harness/.artifacts/changes');
await mkdir(dir, { recursive: true });
const vite = await createServer({ server: { host: '127.0.0.1', port: 0, strictPort: false, hmr: false, fs: { allow: [resolve('..'), realpathSync('node_modules')] } }, logLevel: 'error' });
await vite.listen();
const origin = vite.resolvedUrls.local[0], CHAT = sample.list.conversation_id;

function fixture({ sample, code, CHAT }) {
  const at = n => new Date(1798617000000 + n * 60000).toISOString(), changes = window.fakeChanges = new Function('return ' + code)()(sample, CHAT);
  if (sessionStorage.getItem('old')) changes.old = true;
  const faces = ['Builder', 'Assistant'].map(name => ({ id: name.toLowerCase(), name, allowed: true }));
  const chats = [[CHAT, 'Family budget', 'builder'], ['7f1d2c3b-4a59-4687-9786-a5b4c3d2e1f0', 'Site on this PC', 'assistant']].map(([id, title, face_id]) => ({ id, face_id, title, created_at: at(0), updated_at: at(9), project_id: face_id === 'builder' ? 'budget' : null }));
  const said = [['req-many', 'Give every month page the new heading.', 'Done, all 24 pages have it.'], ['req-kinds', 'Tidy the folders and write a test.', 'The plan is in **docs** now, the old notes are gone, and there is a test for the budget.'],
    ['req-picture', 'Make a better logo.', 'The new logo is in place.'], ['req-since', 'Use the new colours everywhere.', 'All three files use them.'], ['req-one', 'Put the tax into the budget.', 'The budget now adds **7 % tax** to the sum.']];
  const step = { fs_edit: 'Changed budget.py' };
  const messages = said.flatMap(([rid, q, a], i) => [['user', q], ['assistant', a]].map(([role, content], n) => ({ id: rid + n, role, content, created_at: at(i * 3 + n), metadata: { request_id: rid, ...(n ? { steps: [{ n: 1, text: step.fs_edit, ok: true, tool: 'fs_edit' }] } : {}) } })));
  const pc = ['Change the title of my site and put the old pages away.', 'Done. The title is new and the two old pages are in **old**.'].map((content, n) => ({ id: 'pc' + n, role: n ? 'assistant' : 'user', content, created_at: at(n * 3), metadata: { request_id: 'req-here' } }));
  const base = 'C:\\Users\\anna\\site\\', row = (n, more) => ({ status: 'done', conversation_id: chats[1].id, time_ms: +new Date(at(1)) + n * 1000, agent: 'assistant', ...more });
  const outcomes = window.fakeOutcomes = {
    ['a'.repeat(32)]: row(1, { operation: 'pc.edit', path: base + 'index.html', diff: '@@ -1,4 +1,4 @@\n <html>\n-<title>Home</title>\n+<title>Anna and Ben</title>\n <body>\n', undo: 'possible' }),
    ['b'.repeat(32)]: row(2, { operation: 'pc.files', done: 2, request_args: { action: 'move', paths: ['a', 'b'], to: 'old' }, changed: ['2024', '2025'].map(y => ({ path: base + 'old\\' + y + '.html', from: base + y + '.html', what: 'moved' })), undo: 'possible' }),
    ['c'.repeat(32)]: row(3, { operation: 'pc.run', exit_code: 0, request_args: { argv: ['npm run build'] }, stdout: 'built', changed: [{ path: base + 'out.css', what: 'changed' }], changed_total: 1 }),
  };
  const offers = ['conversations.list', 'conversations.get', 'messages.page', 'queue.list', 'projects.list', 'builder.preview'];
  const operations = Object.fromEntries([...offers, 'builder.approve', 'builder.mode.get', 'builder.mode.set', 'builder.approval.get', 'owner.status', 'owner.begin', 'owner.confirm'].map(name => [name, { contract_versions: [1, 2], version: 2, implemented: true, available: true }]));
  const mode = id => ({ conversation_id: id, project_id: 'budget', mode: 'auto', revision: 1, expires_at: null, session_until: null, network: { allowlist: [], project_extra: [] }, result_path: null, workspace_receipt: null, approvals: [], approval_records: [], approvals_truncated: false });
  window.fixtureOverride = (cmd, args) => {
    switch (cmd) {
      case 'portal_hello': return { identity: { sub: 'sample', gateway: 'fixture', faces, may_touch: [], may_not_touch: [], expires_at: '2099-01-01' }, operations, offers, server: {}, gaps: [] };
      case 'portal_catalog': return { faces, models: [{ id: 'local', backend: 'local', model: 'Fjord Pro', available: true }], backends: [{ id: 'local', available: true }], capabilities: { operations, actions: [], warnings: [] } };
      case 'portal_conversations': return { items: chats, limit: 50, offset: 0, total: chats.length };
      case 'portal_conversation_get': case 'portal_conversation_open': return { conversation: chats.find(c => c.id === args.id), messages: args.id === CHAT ? messages : pc, has_more: false };
      case 'portal_projects': return { items: [{ id: 'budget', name: 'Family budget', description: '', created_at: at(0), updated_at: at(0), board_column: 'building' }], limit: 100, offset: 0, total: 1 };
      case 'portal_builder_mode_get_v2': if (args.conversation_id === 'new-chats') { if (changes.old) throw JSON.stringify({ code: 'gateway_http_422', detail: 'invalid_args', hint: '' }); return { ...changes.start }; } return mode(args.conversation_id);
      case 'portal_builder_mode_set_v2': return changes.start = { conversation_id: args.conversation_id, mode: args.mode, revision: args.expected_revision + 1 };
      case 'portal_builder_approval_get_v2': if (args.approval_id === 'changes-' + chats[1].id && !changes.old) return { ...changes.list, conversation_id: chats[1].id, replies: [], more: 0 }; return changes.get(args.approval_id);
      case 'portal_builder_approve_v2': return changes.approve(args.approval_id, args.decision, args.request_key);
      case 'portal_owner_status_v2': return { owner_session: { active: true, expires_at: Date.now() / 1000 + 900, allowed_operations: ['builder.approve', 'builder.mode.set'] } };
      case 'portal_approvals': return { items: [] };
      case 'pc_poll': return { requests: [], outcomes: window.fakeOutcomes, link: { on: true, mode: 'auto', paused: false, state: 'online' } };
      case 'pc_undo': window.fakeOutcomes = { ...window.fakeOutcomes, [args.requestId]: { ...window.fakeOutcomes[args.requestId], undo: 'done' } }; return { undone: true };
      case 'runtime_model_status': return { lane: 'sample', providers: {}, ready: true, default_backend: 'local' };
      case 'runtime_model_providers': case 'local_auth_status': return [];
      case 'store_load': return args.name === 'library-local' ? '{}' : undefined;
    }
  };
}

const button = (page, name, within = page) => within.getByRole('button', { name, exact: true }).first();
const settled = page => page.waitForTimeout(450);
async function inChat(page, title) {
  await page.locator('.portal-rail button').filter({ hasText: /^(Agents|Chats)$/ }).first().click();
  await page.waitForTimeout(300);
  const row = page.locator('.portal-sidebar').getByText(title).first();
  if (!await row.isVisible()) await page.getByRole('button', { name: 'Expand conversation list' }).click();
  await row.click();
  await page.locator('.transcript .msg').first().waitFor();
  await page.waitForTimeout(400);
}
const under = (page, id) => page.locator(`[data-message-id="${id}1"] .change-line`);
const side = page => page.locator('.page-window:not([hidden])');
async function seen(page, id) { await inChat(page, 'Family budget'); await under(page, id).waitFor(); await button(page, 'See changes', under(page, id)).click(); await side(page).locator('.change-file').waitFor(); await settled(page); }
const scenes = {
  'line': async page => { await inChat(page, 'Family budget'); await under(page, 'req-one').waitFor(); },
  'line-undone': async page => { await scenes.line(page); await button(page, 'Undo', under(page, 'req-one')).click(); await under(page, 'req-one').getByText('is back as it was').waitFor(); },
  'line-stays': async page => { await scenes.line(page); await button(page, 'Undo', under(page, 'req-since')).click(); await under(page, 'req-since').getByText('a later reply').waitFor(); await under(page, 'req-since').scrollIntoViewIfNeeded(); },
  'view-one': async page => { await seen(page, 'req-one'); },
  'view-kinds': async page => { await seen(page, 'req-kinds'); },
  'view-many': async page => { await seen(page, 'req-many'); },
  'view-picture': async page => { await seen(page, 'req-picture'); await side(page).locator('img').first().waitFor(); },
  'view-since': async page => { await seen(page, 'req-since'); await side(page).getByText('Changed since in other places').waitFor(); },
  'view-some-back': async page => { await seen(page, 'req-since'); await button(page, 'Undo all', side(page)).click(); await side(page).getByText('Bring all back').waitFor(); },
  'versions': async page => { await seen(page, 'req-one'); await button(page, 'All versions', side(page)).click(); await side(page).locator('.change-versions').waitFor(); },
  'go-back': async page => { await page.evaluate(() => { const row = fakeChanges.list.replies.find(r => r.reply === 'req-many'); fakeChanges.list.replies.shift(); row.before = 'before-' + row.id; fakeChanges.before[row.before] = { names: ['notes.txt', 'img/logo.png'], count: 2 }; });
    await scenes.versions(page); await side(page).locator('.change-versions > li').nth(1).getByRole('button', { name: 'Go back to before this' }).click(); await side(page).getByText('Somebody else changed').waitFor(); },
  'full': async page => { await seen(page, 'req-one'); await button(page, 'Full window', side(page)).click(); },
  'pc': async page => { await inChat(page, 'Site on this PC'); await page.locator('.change-line').waitFor(); await button(page, 'See changes').click(); await side(page).locator('.change-file').waitFor(); },
  'pc-back': async page => { await scenes.pc(page); await button(page, 'Undo all', side(page)).click(); await side(page).getByText('are back as they were').waitFor(); },
  'setting': async page => { const place = () => page.locator('.portal-rail button').filter({ hasText: /^Settings$/ }).first(); if (!await place().isVisible()) { await page.locator('.portal-rail').getByText('More', { exact: true }).first().click(); await settled(page); }
    await page.getByText('Settings', { exact: true }).filter({ visible: true }).first().click(); await page.locator('.settings-nav button').filter({ hasText: 'Approvals' }).click(); await page.getByText('New chats start in:').waitFor(); },
  // Without a mouse: into the view, to another file, and back to where the person was.
  'keys': async page => {
    const at = () => page.evaluate(() => { const e = document.activeElement; return { name: e.getAttribute('aria-label') || e.textContent.trim(), side: !!e.closest('.page-window'), ring: getComputedStyle(e).outlineStyle !== 'none' || getComputedStyle(e).boxShadow !== 'none' }; });
    const tabTo = async name => { for (let n = 0; n < 40; n++) { await page.keyboard.press('Tab'); const now = await at(); if (now.name.includes(name)) { assert.ok(now.ring, name + ' shows that it is chosen'); return; } } assert.fail('Tab never reaches ' + name); };
    await inChat(page, 'Family budget'); await under(page, 'req-kinds').waitFor();
    await button(page, 'See changes', under(page, 'req-kinds')).focus(); await page.keyboard.press('Enter'); await side(page).locator('.change-file').waitFor(); await settled(page);
    assert.ok((await at()).side, 'the view takes the keyboard');
    await tabTo('old.txt'); await page.keyboard.press('Enter'); await side(page).locator('.change-files button[aria-current="true"]').filter({ hasText: 'old.txt' }).waitFor();
    await tabTo('Undo this file'); await page.keyboard.press('Enter'); await side(page).getByRole('button', { name: 'Bring this file back' }).waitFor(); assert.equal((await at()).name, 'Bring this file back', 'the keyboard stays there');
    if (process.env.ARIA) console.log(await side(page).ariaSnapshot());
    await button(page, 'Close Changes', side(page)).focus(); await page.keyboard.press('Enter'); await page.waitForTimeout(200); assert.equal((await at()).name, 'See changes', 'and goes back to the reply');
  },
  'old-server': async page => { await page.evaluate(() => sessionStorage.setItem('old', '1')); await page.reload(); await page.locator('.portal-rail button').first().waitFor(); await inChat(page, 'Family budget'); await page.locator('.reply-changes').first().waitFor(); assert.equal(await page.locator('.change-line').count(), 0); },
};
/** Words of the new parts with less than 4.5 to 1 against what is behind them. */
function faint() {
  const dot = Object.assign(document.createElement('canvas'), { width: 1, height: 1 }).getContext('2d', { willReadFrequently: true });
  const rgba = color => { dot.clearRect(0, 0, 1, 1); dot.fillStyle = color; dot.fillRect(0, 0, 1, 1); return [...dot.getImageData(0, 0, 1, 1).data].map((v, i) => i < 3 ? v : v / 255); };
  const over = (top, under) => [0, 1, 2].map(i => top[i] * top[3] + under[i] * (1 - top[3])).concat(1);
  const light = c => { const [r, g, b] = c.slice(0, 3).map(v => (v /= 255) <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4); return 0.2126 * r + 0.7152 * g + 0.0722 * b; };
  const bad = new Set();
  for (const part of document.querySelectorAll('.change-line, .changes, .set-choice')) for (const e of [part, ...part.querySelectorAll('*')]) {
    if (!e.getClientRects().length || ![...e.childNodes].some(n => n.nodeType === 3 && n.textContent.trim()) || e.closest('[aria-disabled="true"], :disabled')) continue;
    const layers = []; for (let up = e; up; up = up.parentElement) { const c = rgba(getComputedStyle(up).backgroundColor); if (c[3]) layers.push(c); if (c[3] === 1) break; }
    const back = layers.reverse().reduce((under, top) => over(top, under), [255, 255, 255, 1]), front = over(rgba(getComputedStyle(e).color), back);
    const [a, b] = [light(back), light(front)].sort((x, y) => y - x), ratio = (a + 0.05) / (b + 0.05);
    if (ratio < 4.5) bad.add(`${e.tagName}.${e.className} "${e.textContent.trim().slice(0, 20)}" ${ratio.toFixed(2)}`);
  }
  return [...bad];
}
let browser;
try {
  browser = await chromium.launch({ executablePath: process.env.CHROME ?? '/usr/bin/google-chrome-stable', headless: true });
  const work = [], large = !!process.env.LARGE;
  for (const width of (process.env.WIDTHS ?? '1440,1024,800').split(',').map(Number)) for (const scheme of ['dark', 'light']) for (const name of Object.keys(scenes))
    if (!process.env.ONLY || process.env.ONLY.split(',').some(part => name.includes(part))) work.push([width, scheme, name]);
  let failed = 0;
  await Promise.all(Array.from({ length: 6 }, async () => {
    for (let job; (job = work.shift());) {
      const [width, scheme, name] = job, file = `${dir}/${name}-${width}-${scheme}${large ? '-large' : ''}.png`;
      const context = await browser.newContext({ viewport: { width, height: { 1440: 900, 1024: 768, 800: 700 }[width] ?? 800 }, timezoneId: 'Asia/Jakarta', locale: 'en-US', colorScheme: scheme, reducedMotion: 'reduce' });
      const page = await context.newPage(), errors = [];
      page.setDefaultTimeout(9000);
      page.on('pageerror', error => errors.push(error.message));
      await page.route('**/*', route => /^(data|blob):/.test(route.request().url()) || route.request().url().startsWith(origin) ? route.continue() : route.abort());
      await page.addInitScript(fixture, { sample, code: changesServer.toString(), CHAT });
      try {
        await page.goto(origin + 'harness/look.html');
        await page.locator('.portal-rail button').first().waitFor({ timeout: 30000 });
        await page.waitForTimeout(500);
        if (large) { await page.evaluate(async () => { const { looks } = await import('/src/portal/look/store.ts'); await looks.change({ type: { size: 160 } }); }); await settled(page); }
        await scenes[name](page);
        await page.mouse.move(0, 0);
        await page.evaluate(() => document.fonts.ready);
        await settled(page);
        assert.equal(await page.evaluate(() => document.documentElement.scrollWidth), width, name + ' is wider than the window');
        const wide = await page.evaluate(() => [...document.querySelectorAll('.page-window:not([hidden]) .page-slot.drawn')].filter(slot => slot.scrollWidth > slot.clientWidth + 1).length);
        assert.equal(wide, 0, name + ': the view scrolls sideways');
        assert.deepEqual(await page.evaluate(faint), [], name + ': words that are hard to read');
        assert.deepEqual(errors, []);
      } catch (error) { failed++; console.error('FAILED', width, scheme, name, String(error.message).slice(0, 400)); }
      await page.screenshot({ path: file }).catch(() => undefined);
      await context.close();
    }
  }));
  console.log(failed ? failed + ' failed' : 'changes: all pictures taken in ' + dir);
  process.exitCode = failed ? 1 : 0;
} finally { await browser?.close(); await vite.close(); }
