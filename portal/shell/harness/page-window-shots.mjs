// The working window in a real browser, with a made-up server and a stand-in for the native side.
// The website is a picture that lies over everything Bob draws, as the real view does.
//   SHOTS=<folder> [ONLY=<text>] node harness/page-window-shots.mjs
import { createServer } from 'vite';
import { createRequire } from 'node:module';
import { homedir } from 'node:os';
import { resolve } from 'node:path';
import { mkdir } from 'node:fs/promises';
import { readFileSync, realpathSync } from 'node:fs';
import assert from 'node:assert/strict';
const require = createRequire(import.meta.url);
const { chromium } = require(process.env.PLAYWRIGHT ?? resolve(homedir(), 'Projects/napkincraft/node_modules/playwright-core'));
const { routes } = require('../../work-shared/examples.json');
const dir = resolve(process.env.SHOTS ?? 'harness/.artifacts/page-window');
await mkdir(dir, { recursive: true });
const vite = await createServer({ server: { host: '127.0.0.1', port: 0, strictPort: false, hmr: false, fs: { allow: [resolve('..'), realpathSync('node_modules')] } }, logLevel: 'error' });
await vite.listen();
const origin = vite.resolvedUrls.local[0];
const answer = op => structuredClone(routes.find(row => row.op === op).answer);

function fixture({ app, preview, page }) {
  const at = '2026-12-30T03:24:00Z';
  const faces = ['Builder', 'Assistant', 'Scout'].map(name => ({ id: name.toLowerCase(), name, allowed: true }));
  const make = (id, name, more) => ({ ...app, id, name, opens: null, app: null, picture_sha256: null, url: null, page: null, project_id: null, project_name: null, activity: null, used_at: null, ...more });
  const library = window.fakeLibrary = [
    make('recipe', 'Recipe box', { opens: 'anywhere', page: { version: 6, sha256: 'v6', size: 4000, at }, summary: 'The dishes we like, with the time and the number of people.', used_at: at, project_id: 'cooking' }),
    make('studio', 'Family Studio', { opens: 'anywhere', url: 'https://studio.example.com/', summary: 'Photos and films of the family.', used_at: at }),
    make('mail', 'Letter desk', { found_url: 'https://letters.example.com/', summary: 'Opens at https://letters.example.com/' }),
    make('cut', 'Shelf cut list', { summary: 'A list of boards for the shelf.' }),
  ];
  const chats = [
    ['builder', 'App · Recipe box', 'builder'], ['studio', 'App · Family Studio', 'assistant'], ['plain', 'Weekend plans', 'scout'],
  ].map(([id, title, face_id]) => ({ id, face_id, title, created_at: at, updated_at: at }));
  const text = [
    ['user', 'Please make the minutes larger, and let me change the number of people.'],
    ['assistant', 'Both are done. The minutes are larger and darker, and **Change servings** is now the main button.\n\nOpen Recipe box beside this chat and try it.'],
  ];
  const messages = () => text.map(([role, content], i) => ({ id: 'm' + i, role, content, created_at: at, metadata: { request_id: 'r1' }, ...(window.fakeFailure && i ? { content: '', metadata: { request_id: 'r1', failure: { code: 'model_not_set_up', action: 'settings', partial: false, text: window.fakeFailure } } } : {}) }));
  const offers = ['conversations.list', 'conversations.get', 'messages.page', 'queue.list', 'builder.preview', 'builder.project.result', 'library.list', 'library.create', 'library.change', 'library.delete', 'library.picture', 'library.picture_set', 'projects.list', 'work.undo'];
  const operations = Object.fromEntries(offers.map(name => [name, { contract_versions: [1], version: 1, implemented: true, available: true }]));
  const site = document.createElement('div');
  const log = window.fakeCalls = [];
  const html = window.fakePage = page;
  const hidden = () => { site.style.display = 'none'; };
  window.fixtureOverride = (cmd, args) => {
    log.push([cmd, args]);
    switch (cmd) {
      case 'portal_hello': return { identity: { sub: 'sample', gateway: 'fixture', faces, may_touch: [], may_not_touch: [], expires_at: '2099-01-01' }, operations, offers, server: {}, gaps: [] };
      case 'portal_catalog': return { faces, models: window.fakeNoModel ? [] : [{ id: 'local', backend: 'local', model: 'Fjord Pro', available: true }], backends: window.fakeNoModel ? [] : [{ id: 'local', available: true }], capabilities: { operations, actions: [], warnings: [] } };
      case 'portal_conversations': return { items: chats, limit: 50, offset: 0, total: chats.length };
      case 'portal_conversation_get': case 'portal_conversation_open': return { conversation: chats.find(c => c.id === args.id), messages: messages(), has_more: false };
      case 'portal_library_list': return { items: library.map(a => ({ ...a })), limit: 100, offset: 0, total: library.length };
      case 'portal_library_change': {
        const row = library.find(a => a.id === args.id), { id, saved, ...patch } = args;
        if (saved) return { id, saved: { rev: 2, size: 100 } };
        Object.assign(row, patch, patch.url ? { opens: 'anywhere', found_url: null } : {});
        return { item: { ...row }, change_id: null };
      }
      case 'portal_library_picture_set': return { picture_sha256: args.sha256 };
      case 'portal_library_picture': return null;
      case 'portal_projects': return { items: [{ id: 'cooking', name: 'Cooking', description: '', created_at: at, updated_at: at, board_column: 'building' }], limit: 100, offset: 0, total: 1 };
      case 'portal_builder_preview_v2': if (window.fakePageFault) throw JSON.stringify(window.fakePageFault); return { ...preview, path: 'recipes.html', mime: 'text/html', truncated: false, bytes_b64: btoa(html), size: html.length, provenance: { source: 'workspace', modified_at: 1, sha256: window.fakeSha ?? 'v6' }, ...(window.fakeUnsaved ? {} : { saved: { rev: 1, store: {} } }) };
      case 'site_open': case 'site_place': {
        if (cmd === 'site_open') {
          Object.assign(site.style, { position: 'fixed', zIndex: 999999, pointerEvents: 'none', overflow: 'hidden', background: 'linear-gradient(#f4f6fb,#dfe6f5)', color: '#1b2540', font: '16px sans-serif' });
          site.innerHTML = '<div style="padding:14px 22px;background:#1f3a8a;color:#fff;font-weight:700">Family Studio</div><div style="padding:24px 22px"><h1 style="margin:0 0 8px;font-size:26px">Songkran 2026</h1><p style="margin:0 0 18px">124 photos, 3 films</p><div style="display:grid;grid-template-columns:repeat(auto-fill,minmax(150px,1fr));gap:12px">' +
            ['#e8a87c', '#85cdca', '#d5a6bd', '#c38d9e', '#41b3a3', '#f6cd61', '#8e9aaf', '#cbc0d3'].map(c => '<div style="height:110px;border-radius:8px;background:' + c + '"></div>').join('') + '</div></div>';
          document.body.append(site);
          setTimeout(() => window.fixtureEmit('site://state', { id: 's1', url: args.url, title: 'Family Studio', loading: false }), 30);
        }
        const { x, y, width, height } = args.place;
        Object.assign(site.style, { left: x + 'px', top: y + 'px', width: width + 'px', height: height + 'px', display: args.visible === false ? 'none' : 'block' });
        return cmd === 'site_open' ? { id: 's1', host: 'pane' } : null;
      }
      case 'site_close': hidden(); return null;
      case 'page_open': return { token: 't' + log.length, url: 'data:text/html;charset=utf-8,' + encodeURIComponent('<script>parent.postMessage({bob:1,op:"ready",saves:true},"*");onerror=m=>parent.postMessage({bob:1,op:"console",level:"error",text:String(m)},"*")<\/script>' + args.html) };
      case 'page_stamp': return 1;
      case 'site_go': case 'site_forget': case 'page_close': case 'page_link': case 'page_window': case 'page_answer': return null;
      case 'portal_approvals': return { items: window.fakeApprovals ?? [] };
      case 'pc_poll': return window.fakePc ?? { requests: [], outcomes: {} };
      case 'runtime_model_status': return { lane: 'sample', providers: {}, ready: true, default_backend: 'local' };
      case 'runtime_model_providers': return [{ id: 'openai', label: 'OpenAI (ChatGPT)', method: 'signin' }, { id: 'claude', label: 'Claude (subscription)', method: 'signin' }];
      case 'local_auth_status': return [];
      case 'store_load': return args.name === 'library-local' ? '{}' : undefined;
    }
  };
}
const recipes = `<meta charset=utf-8><style>body{margin:0;padding:24px;background:#f6f1e7;color:#253d32;font:16px Georgia}h1{margin:0 0 16px;font-size:30px}input,button{font:inherit;padding:10px 14px;border-radius:10px;border:1px solid #253d32;background:#fffdf7}
button.main{background:#355237;color:#fff}.row{display:flex;gap:10px;margin:12px 0 18px}.row>*{flex:1}.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(150px,1fr));gap:14px}article{background:#fffdf7;border-radius:12px;overflow:hidden}article i{display:block;height:92px}article b,article span{display:block;padding:8px 12px 0}article span{padding:2px 12px 12px;color:#56705f}</style>
<h1>Recipe box</h1><input style="width:100%;box-sizing:border-box" placeholder="Find a recipe or ingredient"><div class=row><button>Surprise me</button><button class=main>Change servings</button></div><div class=grid>` +
  [['Pumpkin soup', '35', '#e9853a'], ['Tomato rice', '40', '#c9402b'], ['Herb omelette', '12', '#e3b341'], ['Ginger cookies', '25', '#b9733c'], ['Pea soup', '30', '#7fa650'], ['Saffron rice', '45', '#f0b429']].map(([n, m, c]) => `<article><i style="background:${c}"></i><b>${n}</b><span>${m} min, serves 4</span></article>`).join('') + '</div>';

// A small window has other names for some places.
const open = (page, name) => page.locator('.portal-rail button').filter({ hasText: { Agents: /^(Agents|Chats)$/, Library: /^(Library|Explore)$/ }[name] }).first().click();
const button = (page, name) => page.getByRole('button', { name, exact: true }).first();
const settled = page => page.waitForTimeout(450);
const ready = page => page.locator('.page-window:not([hidden]) iframe').waitFor();
async function again(page, first) { await page.addInitScript(first); await page.reload(); await page.locator('.portal-rail button').first().waitFor(); await page.waitForTimeout(500); }
async function inChat(page, title, face) {
  await open(page, 'Agents');
  await page.waitForTimeout(300);
  const row = page.locator('.portal-sidebar').getByText(title).first();
  if (!await row.isVisible()) await page.getByRole('button', { name: 'Expand conversation list' }).click();
  await row.click();
  await page.locator('.conversation-header h1').filter({ hasText: face }).waitFor();
}
const scenes = {
  'library-home': async page => { await open(page, 'Library'); await button(page, 'Open Recipe box').waitFor(); },
  'library-app': async page => { await open(page, 'Library'); await page.locator('.lib-tile').filter({ hasText: 'Recipe box' }).first().click(); await button(page, 'Open').waitFor(); },
  'library-page': async page => { await open(page, 'Library'); await button(page, 'Open Recipe box').click(); await ready(page); },
  'library-site': async page => { await open(page, 'Library'); await button(page, 'Open Family Studio').click(); await page.getByText('studio.example.com').first().waitFor(); },
  'library-found': async page => { await open(page, 'Library'); await page.locator('.lib-tile').filter({ hasText: 'Letter desk' }).first().click(); await button(page, 'Use this address').waitFor(); },
  'library-address': async page => { await open(page, 'Library'); await page.locator('.lib-tile').filter({ hasText: 'Shelf cut list' }).first().click(); await button(page, 'Edit').click(); await page.locator('#lib-url').fill('not an address'); await button(page, 'Save').click(); await page.getByText('Paste the whole link').waitFor(); },
  'chat-before': async page => { await inChat(page, 'Builder', 'Builder'); await button(page, 'Open Recipe box').waitFor(); },
  'chat-page': async page => { await scenes['chat-before'](page); await button(page, 'Open Recipe box').click(); await ready(page); },
  'chat-phone': async page => { await scenes['chat-page'](page); await button(page, 'Phone').click(); },
  'chat-tablet': async page => { await scenes['chat-page'](page); await button(page, 'Tablet').click(); },
  'chat-full': async page => { await scenes['chat-page'](page); await button(page, 'Full window').click(); },
  'chat-newer': async page => { await scenes['chat-page'](page); await page.evaluate(() => { fakeLibrary[0].page = { ...fakeLibrary[0].page, version: 7, sha256: 'v7' }; fixtureEvent({ event: 'work_changed', data: { type: 'work_changed', kind: 'app', id: 'recipe' } }); }); await page.getByText('A new version is ready').waitFor(); },
  'chat-error': async page => { await scenes['chat-page'](page); await frameSays(page, { bob: 1, op: 'console', level: 'error', text: 'ReferenceError: servings is not defined' }); await page.getByText('Something on this page did not work').waitFor(); },
  'chat-link': async page => { await scenes['chat-page'](page); await frameSays(page, { bob: 1, op: 'link', href: 'https://www.seriouseats.com/pumpkin-soup-with-ginger?utm_source=recipe-box&utm_campaign=autumn' }); await page.getByText('in your browser?').waitFor(); },
  'chat-site': async page => { await inChat(page, 'Assistant', 'Assistant'); await button(page, 'Open Family Studio').click(); await page.locator('.page-name').getByText('studio.example.com').waitFor(); await settled(page); },
  'chat-site-menu': async page => { await scenes['chat-site'](page); await button(page, 'More for this page').click(); await settled(page); },
  'chat-site-signin': async page => { await scenes['chat-site'](page); await page.evaluate(() => fixtureEmit('site://state', { id: 's1', url: 'https://accounts.google.com/signin?x=1', title: 'Sign in', loading: false })); await page.getByText('This sign-in is often refused').waitFor(); },
  'chat-site-elsewhere': async page => { await scenes['chat-site'](page); await page.evaluate(() => fixtureEmit('site://state', { id: 's1', url: 'https://www.wikipedia.org/', title: 'Wikipedia', loading: false })); await page.getByText('You are on').waitFor(); },
  'chat-site-forget': async page => { await scenes['chat-site-menu'](page); await page.getByRole('menuitem', { name: 'Forget sign-ins' }).click(); await page.getByText('Forget the sign-ins of').waitFor(); },
  'chat-site-browser': async page => { await scenes['chat-site-menu'](page); await page.getByRole('menuitem', { name: 'Always open in my browser' }).click(); await page.getByText('opened in your browser').waitFor(); },
  'chat-page-menu': async page => { await scenes['chat-before'](page); await page.evaluate(() => fixtureEmit('page://ask', { id: 'a2', conversation_id: 'builder', action: 'show', page: '/home/sam/Projects/Garden/garden plan.html', width: null, token: 'tf', url: 'data:text/html,<body style="font:18px sans-serif;padding:24px;background:white">Garden plan' })); await ready(page); await button(page, 'More for this page').click(); },
  'chat-failed': async page => { await page.evaluate(() => { fakePageFault = { code: 'page_unavailable', detail: 'The page of this app is not there any more. Ask Bob to make it again.', hint: '' }; }); await scenes['chat-before'](page); await button(page, 'Open Recipe box').click(); await button(page, 'Try again').waitFor(); },
  'chat-stopped': async page => { await again(page, () => sessionStorage.setItem('bob.page.running', JSON.stringify({ name: 'Recipe box', spot: 'builder', target: { kind: 'app', id: 'recipe' } }))); await inChat(page, 'Builder', 'Builder'); await page.getByText('This page stopped answering').waitFor(); },
  'chat-no-model': async page => { await again(page, () => { window.fakeNoModel = true; window.fakeFailure = 'Bob has no model yet, so he cannot answer. Connect one, then send this again.'; }); await inChat(page, 'Scout', 'Scout'); await page.locator('.reply-failure').getByRole('button', { name: 'Connect a model' }).waitFor(); },
  'chat-send-again': async page => { await again(page, () => { window.fakeFailure = 'Bob had no model, so he could not answer. Connect one, then send this again.'; }); await inChat(page, 'Scout', 'Scout'); await button(page, 'Send again').waitFor(); },
  'chat-needs': async page => { await again(page, () => { window.fakeApprovals = [{ id: 'ap1', conversation_id: 'builder', action_type: 'command', created_at: '2026-12-30T03:24:00Z', status: 'pending', details: { command: 'ls' }, about: { v: 1, title: 'Read the list?', risk: 'low', facts: [{ label: 'File', value: 'a.txt' }] } }]; }); await scenes['chat-page'](page); await button(page, 'Full window').click(); await page.getByText('needs your answer').last().waitFor(); },
  // The program's own start, in a window that belongs to one page.
  'own-window': async page => {
    await page.addInitScript(() => { window.__TAURI_INTERNALS__ = { metadata: { currentWindow: { label: 'page-1' } }, invoke: async cmd => { if (cmd !== 'page_info') throw 'no'; return { token: 't', name: 'Recipe box', url: fixtureOverride('page_open', { html: fakePage }).url }; } }; });
    await page.goto(origin); await page.locator('.page-alone iframe').waitFor();
    await frameSays(page, { bob: 1, op: 'link', href: 'https://www.seriouseats.com/pumpkin-soup' }); await page.getByText('in your browser?').waitFor();
  },
  'chat-list-over': async page => { await scenes['chat-page'](page); const list = page.getByRole('button', { name: /(Expand|Show) conversation list/ }); if (await list.count()) await list.first().click(); },
  'chat-waiting': async page => { await scenes['chat-before'](page); await page.evaluate(() => fixtureEmit('page://ask', { id: 'a1', conversation_id: 'studio', action: 'show', page: 'app:studio', width: null })); await page.getByText('Bob has a page for you').waitFor(); },
};
async function frameSays(page, message) {
  const frame = await (await page.locator('.page-window:not([hidden]) iframe').elementHandle()).contentFrame();
  await frame.evaluate(m => parent.postMessage(m, '*'), message);
}
let browser;
try {
  browser = await chromium.launch({ executablePath: process.env.CHROME ?? '/usr/bin/google-chrome-stable', headless: true });
  const sizes = (process.env.WIDTHS ?? '1440,1024,800').split(',').map(Number);
  const work = [];
  for (const width of sizes) for (const scheme of ['dark', 'light']) for (const name of Object.keys(scenes)) if (!process.env.ONLY || process.env.ONLY.split(',').some(part => name.includes(part))) work.push([width, scheme, name]);
  let failed = 0;
  await Promise.all(Array.from({ length: 4 }, async () => {
    for (let job; (job = work.shift());) {
      const [width, scheme, name] = job;
      const context = await browser.newContext({ viewport: { width, height: { 1440: 900, 1024: 768, 800: 700 }[width] ?? 800 }, timezoneId: 'Asia/Jakarta', locale: 'en-US', colorScheme: scheme, reducedMotion: 'reduce' });
      const page = await context.newPage(), errors = [];
      page.setDefaultTimeout(8000);
      page.on('pageerror', error => { if (!/servings/.test(error.message)) errors.push(error.message); });
      await page.route('**/*', route => /^(data|blob):/.test(route.request().url()) || route.request().url().startsWith(origin) ? route.continue() : route.abort());
      await page.addInitScript(fixture, { app: answer('library.list').items[0], preview: answer('builder.preview'), page: recipes });
      try {
        await page.goto(origin + 'harness/look.html');
        await page.locator('.portal-rail button').first().waitFor();
        await page.waitForTimeout(500);
        await scenes[name](page);
        await page.mouse.move(0, 0);
        await page.evaluate(() => document.fonts.ready);
        await settled(page);
        assert.equal(await page.evaluate(() => document.documentElement.scrollWidth), width, name + ' is wider than the window');
        const covered = await page.evaluate(() => [...document.querySelectorAll('.page-window:not([hidden]) > :is(header,.page-note) button')].filter(b => {
          const r = b.getBoundingClientRect(); return !b.contains(document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2)); }).map(b => b.textContent || b.title));
        assert.deepEqual(covered, [], name + ': something lies over the buttons of the page');
        assert.deepEqual(errors, []);
      } catch (e) { failed++; console.log('FAILED', name, width, scheme, String(e.message).split('\n').slice(0, 3).join(' | ')); }
      await page.screenshot({ path: resolve(dir, `${name}-${width}-${scheme}.png`), animations: 'disabled', caret: 'hide' });
      await context.close();
    }
  }));
  console.log(failed ? failed + ' scenes failed' : 'Working window shots done');
  process.exitCode = failed ? 1 : 0;
} finally { await browser?.close(); await vite.close(); }
