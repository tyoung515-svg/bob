'use strict';
// The working window against a stand-in for the native side: what opens, where, and what a page may do.
const assert = require('node:assert/strict');
const { JSDOM } = require('jsdom');
const dom = new JSDOM('<div id="root"></div>', { url: 'http://localhost', pretendToBeVisual: true });
for (const key of ['window', 'document', 'HTMLElement', 'Element', 'Node', 'Event', 'MouseEvent', 'MessageEvent', 'KeyboardEvent', 'CustomEvent', 'localStorage', 'sessionStorage', 'requestAnimationFrame'])
  global[key] = typeof dom.window[key] === 'function' && /^[a-z]/.test(key) ? dom.window[key].bind(dom.window) : dom.window[key];
Object.defineProperty(global, 'navigator', { value: dom.window.navigator, configurable: true });
dom.window.HTMLElement.prototype.scrollIntoView = () => {};
dom.window.HTMLDialogElement.prototype.showModal ??= function () { this.open = true; };
dom.window.HTMLDialogElement.prototype.close ??= function () { this.open = false; };
global.IS_REACT_ACT_ENVIRONMENT = true;
const stub = (name, exports) => { const id = require.resolve(name); require.cache[id] = { id, filename: id, loaded: true, exports }; };
const heard = {};
stub('@tauri-apps/api/event', { listen: async (event, tell) => { (heard[event] ??= new Set()).add(tell); return () => heard[event].delete(tell); } });
const React = require('react'), { act } = React, { createRoot } = require('react-dom/client');
const PortalApp = require('../src/portal/PortalApp.tsx').default;
const { PageAlone } = require('../src/portal/PageWindow.tsx');
const W = require('../src/portal/page-window.ts');
const { routes } = require('../../work-shared/examples.json');
const sample = structuredClone(routes.find(row => row.op === 'library.list').answer.items[0]);

const pause = ms => new Promise(done => setTimeout(done, ms));
const flush = (fn = () => {}, ms = 5) => act(async () => { await fn(); await pause(ms); });
async function until(what, ms = 6000) {
  const end = Date.now() + ms;
  for (;;) { const found = what(); if (found) return found; if (Date.now() > end) throw new Error('never: ' + what + '\n' + text().slice(-500)); await flush(undefined, 15); }
}
const emit = (event, payload) => flush(() => { for (const tell of heard[event] ?? []) tell({ payload }); });
const frameEvent = data => emit('portal://event', JSON.stringify(data));
const $ = (s, root = document) => root.querySelector(s), $$ = (s, root = document) => [...root.querySelectorAll(s)];
const label = node => node.getAttribute('aria-label') || node.textContent.trim();
const button = (name, root = document) => $$('button', root).find(b => label(b) === name && !b.closest('[hidden]'));
const click = async (name, root) => { const b = await until(() => button(name, root)); await flush(() => { b.focus(); b.click(); }); return b; };
/** The yes to a question counts only after it stood there for a second. */
const yes = async (name, root) => { const b = await until(() => { const b = button(name, root); return b?.getAttribute('aria-disabled') === 'false' && b; }); await flush(() => b.click()); };
const pane = () => $('.page-window:not([hidden])');
const text = (node = document.body) => node.textContent.replace(/\s+/g, ' ');

// The place of the pane, and what lies over it.
let over = null;
const box = { left: 700, top: 100, right: 1000, bottom: 700, width: 300, height: 600, x: 700, y: 100 };
let lower = 0;
dom.window.Element.prototype.getBoundingClientRect = function () { return this.classList.contains('page-slot') ? box : { left: 0, top: lower, right: 0, bottom: 0, width: 0, height: 0, x: 0, y: 0 }; };
document.elementFromPoint = () => over ?? $('.page-window:not([hidden]) .page-slot');

const calls = [], named = name => calls.filter(([cmd]) => cmd === name).map(([, args]) => args);
const last = name => named(name).at(-1);
let library, native, refuse, setup, sitesOpen;
const at = '2026-12-30T03:24:00Z';
const make = (id, name, more) => ({ ...sample, id, name, opens: null, app: null, picture_sha256: null, project_id: null, project_name: null, activity: null, used_at: null, url: null, page: null, ...more });
const stored = v => ({ version: v, sha256: 'v' + v, size: 40, at });
function start() {
  library = [make('recipe', 'Recipe box', { opens: 'anywhere', page: stored(6), project_id: 'cooking' }), make('studio', 'Family Studio', { opens: 'anywhere', url: 'https://studio.example.com/' }),
    make('mail', 'Letter desk', { found_url: 'https://letters.example.com/' }), make('cut', 'Shelf cut list')];
  native = 'pane'; refuse = {}; setup = {}; sitesOpen = 0; over = null; calls.length = 0;
  localStorage.clear(); sessionStorage.clear();
}
const chats = [['builder', 'App · Recipe box', 'builder'], ['studio', 'App · Family Studio', 'assistant'], ['plain', 'Weekend plans', 'scout']].map(([id, title, face_id]) => ({ id, face_id, title, created_at: at, updated_at: at }));
// What the broker passes on: only names of operations.
const offers = ['conversations.list', 'conversations.get', 'messages.page', 'queue.list', 'builder.preview', 'builder.project.result', 'library.list', 'library.create', 'library.change', 'library.delete', 'library.picture', 'library.picture_set', 'projects.list', 'work.undo'];
const operations = Object.fromEntries(offers.map(name => [name, { contract_versions: [1], version: 1, implemented: true, available: true }]));
const faces = ['Builder', 'Assistant', 'Scout'].map(name => ({ id: name.toLowerCase(), name, allowed: true }));
const html = '<!doctype html><title>Recipe box</title><h1>Recipe box</h1><script>let n=1</script>';
async function invoke(cmd, args = {}) {
  calls.push([cmd, structuredClone(args)]);
  if (refuse[cmd]) { const e = refuse[cmd]; if (e.once) delete refuse[cmd]; throw typeof e.say === 'string' ? e.say : JSON.stringify(e.say); }
  switch (cmd) {
    case 'portal_connection_get': return { connection_configured: true, mode: { value: 'server' } };
    case 'portal_hello': return { identity: { sub: 'sam', token_type: 'human', owner: 'sam', actor: 'sam', gateway: 'fixture', faces, may_touch: [], may_not_touch: [], expires_at: '2099-01-01' }, operations, offers, server: { version: 'test', boot: 'one' }, gaps: [] };
    case 'portal_catalog': return { faces, models: setup.noModel ? [] : [{ id: 'local', backend: 'local', model: 'Fjord', available: true }], backends: setup.noModel ? [] : [{ id: 'local', available: true }], capabilities: { operations, actions: [], warnings: [] } };
    case 'portal_conversations': return { items: chats, limit: 50, offset: 0, total: chats.length };
    case 'portal_conversation_get': case 'portal_conversation_open': return { conversation: chats.find(c => c.id === args.id), messages: setup.messages ?? [], has_more: false };
    case 'portal_messages_more': return { items: setup.messages ?? [], has_more: false };
    case 'portal_library_list': return { items: structuredClone(library), limit: 100, offset: 0, total: library.length };
    case 'portal_library_change': {
      const { id, saved, revision, ...patch } = args, row = library.find(a => a.id === id);
      if (saved) return { id, saved: { rev: 2, size: 10 } };
      Object.assign(row, patch, patch.url ? { opens: 'anywhere', found_url: null } : {});
      return { item: structuredClone(row), change_id: null };
    }
    case 'portal_library_create': library.push(make('new' + library.length, args.name, { ...args, id: 'new' + library.length })); return { item: structuredClone(library.at(-1)), change_id: null };
    case 'portal_library_picture_set': return { picture_sha256: args.sha256 };
    case 'portal_library_picture': return null;
    case 'portal_approvals': return { items: setup.approvals ?? [] };
    case 'portal_projects': return { items: [{ id: 'cooking', name: 'Cooking', description: '', created_at: at, updated_at: at }], limit: 100, offset: 0, total: 1 };
    case 'portal_builder_preview_v2': return { path: args.path ?? 'recipe.html', mime: 'text/html', truncated: false, size: html.length, bytes_b64: btoa(html), provenance: { source: 'workspace', modified_at: 1, sha256: setup.sha ?? 'v6' },
      ...(setup.unsaved ? {} : { saved: { rev: 1, store: { servings: '4' } } }), ...setup.preview };
    case 'site_open': sitesOpen++; return { id: 'site-' + args.key.replace(/\W/g, ''), host: args.host === 'window' ? 'window' : native };
    case 'page_open': return { token: 'tok' + calls.length, url: 'bobpage://localhost/tok' + calls.length + '/index.html' };
    case 'page_stamp': return setup.stamp ?? 1;
    case 'portal_send': return { request_id: 'sent', accepted: true };
    case 'site_place': case 'site_go': case 'site_close': case 'site_forget': case 'page_close': case 'page_link': case 'page_window': case 'page_answer': return null;
    case 'pc_poll': return { requests: [], outcomes: {} };
    case 'runtime_model_status': return { lane: 'sam', providers: {}, ready: !setup.noModel, default_backend: 'local' };
    case 'runtime_model_providers': return [];
    case 'local_auth_status': return [];
    case 'runtime_embedder_status': return { ready: true, selected_model: '4b', recommended_model: '4b' };
    case 'store_load': return args.name === 'library-local' ? '{}' : '[]';
    case 'portal_chat_follow': throw JSON.stringify({ code: 'unknown_op', detail: 'fixture', hint: '' });
    default: throw JSON.stringify({ code: 'not_found', detail: 'fixture ' + cmd, hint: '' });
  }
}
let root, mounts = 0;
async function mount(first = start) {
  if (root) await flush(() => root.unmount());
  first();
  root = createRoot($('#root'));
  await flush(() => root.render(React.createElement(PortalApp, { key: ++mounts, invoke, profiles: null, onProfiles: () => {} })));
  await until(() => $('.portal-rail button'));
}
const go = async name => { const b = await until(() => $$('.portal-rail button').find(x => x.textContent.trim().startsWith(name))); await flush(() => b.click()); };
const tile = async name => { const t = await until(() => $$('.lib-tile').find(x => text(x).includes(name))); await flush(() => t.click()); };
async function chat(title) {
  await go('Agents');
  const row = await until(() => $$('.conversation-list button').find(b => b.textContent.includes(title)));
  await flush(() => row.click());
}
const say = data => flush(() => window.dispatchEvent(new MessageEvent('message', { data: { bob: 1, ...data }, source: $('iframe', pane()).contentWindow })));
const page = () => until(() => pane() && $('iframe', pane()));
const ask = (id, more) => emit('page://ask', { id, conversation_id: 'builder', action: 'show', page: 'app:recipe', width: null, ...more });
const answered = async id => (await until(() => named('page_answer').find(a => a.id === id), 9000)).result;

const checks = [];
const check = (name, fn) => checks.push([name, fn]);

check('web addresses and names', () => {
  const good = { 'github.com': 'https://github.com/', ' http://192.168.1.5:8123/a ': 'http://192.168.1.5:8123/a', 'localhost:3000': 'https://localhost:3000/', 'HTTPS://Example.com/x?y=1#z': 'https://example.com/x?y=1#z' };
  for (const [typed, url] of Object.entries(good)) assert.equal(W.webAddress(typed), url, typed);
  for (const bad of ['', 'not an address', 'word', 'javascript:alert(1)', 'file:///etc/passwd', 'data:text/html,x', 'https://me:pw@example.com/', 'me@example.com', 'mailto:a@b.co', 'https://a.co/' + 'x'.repeat(2000)]) assert.equal(W.webAddress(bad), null, bad);
  assert.equal(W.sameSite('https://docs.example.com/', 'https://www.example.com/'), true);
  assert.equal(W.sameSite('https://one.co.uk/', 'https://two.co.uk/'), false);
  assert.equal(W.sameSite('http://192.168.1.5/', 'http://192.168.2.5/'), false);
  assert.equal(W.sameSite('https://example.com.evil.net/', 'https://example.com/'), false);
  assert.ok(W.refusesSignIn('https://accounts.google.com/signin') && W.refusesSignIn('https://auth.openai.com/x'));
  assert.ok(!W.refusesSignIn('https://accounts.google.com.evil.net/') && !W.refusesSignIn('https://google.com/'));
});
check('the app of a chat', () => {
  const a = make('a', 'One', { page: stored(1), project_id: 'p' }), b = make('b', 'Two', { url: 'https://b.co/', project_id: 'p' }), empty = make('c', 'Three', { project_id: 'q' });
  assert.equal(W.chatApp([a, b], { title: 'App · Two', project_id: 'p' }), b);
  assert.equal(W.chatApp([a, b], { title: 'Else', project_id: 'p' }), undefined, 'two apps in the project: none is guessed');
  assert.equal(W.chatApp([a, empty], { title: 'Else', project_id: 'p' }), a);
  assert.equal(W.chatApp([empty], { title: 'App · Three', project_id: 'q' }), undefined, 'nothing to open');
  assert.equal(W.chatApp([a], null), undefined);
});
check('one click in the Library opens a page', async () => {
  await mount();
  await go('Library');
  await click('Open Recipe box');
  const frame = await page();
  assert.match(frame.getAttribute('src'), /^bobpage:/);
  assert.equal(frame.getAttribute('sandbox'), 'allow-scripts allow-forms');
  assert.equal(frame.hasAttribute('srcdoc'), false);
  const opened = last('page_open');
  assert.equal(opened.name, 'Recipe box'); assert.equal(opened.html, html); assert.deepEqual(opened.store, { servings: '4' });
  assert.match(text(pane()), /What you type is kept/);
  assert.equal(document.activeElement, pane(), 'the keyboard goes along');
  assert.equal(pane().getAttribute('aria-label'), 'Recipe box');
  assert.equal(named('site_open').length, 0);
  await click('Close Recipe box');
  assert.equal(pane(), null);
  assert.equal(label(document.activeElement), 'Open Recipe box', 'and comes back');
  await until(() => named('page_close').length);
});
check('one click in the Library opens a website', async () => {
  await mount();
  await go('Library');
  await click('Open Family Studio');
  await until(() => named('site_open').length);
  assert.deepEqual(last('site_open'), { key: 'app:studio', url: 'https://studio.example.com/', name: 'Family Studio', place: { x: 700, y: 100, width: 300, height: 600 }, host: 'pane' });
  await emit('site://state', { id: 'site-appstudio', url: 'https://studio.example.com/a', title: 'Songkran', loading: false });
  assert.match(text($('.page-name')), /Family Studio.*Secure connection to.*studio\.example\.com/);
  assert.equal($('iframe', pane()), null);
  await click('Back'); assert.deepEqual(last('site_go'), { id: 'site-appstudio', action: 'back' });
  await click('Reload'); assert.deepEqual(last('site_go'), { id: 'site-appstudio', action: 'reload' });
  await emit('site://state', { id: 'site-appstudio', url: 'http://studio.example.com/a', title: 'x', loading: false });
  assert.match(text($('.page-name')), /not secure/);
  await click('Close Family Studio');
  assert.deepEqual(last('site_close'), { id: 'site-appstudio' });
});
check('one click in the chat opens its app beside it', async () => {
  await mount();
  await chat('App · Recipe box');
  await click('Open Recipe box');
  await page();
  assert.ok($('.page-beside, .page-over'), 'beside the chat or over it');
  await click('PC'); assert.equal(button('PC').getAttribute('aria-pressed'), 'true');
  await click('Phone');
  assert.equal(button('Phone').getAttribute('aria-pressed'), 'true'); assert.equal(button('PC').getAttribute('aria-pressed'), 'false');
  assert.equal($('iframe', pane()).style.width, '390px');
  await click('Phone'); assert.equal($('iframe', pane()).style.width, '');
  await click('Full window'); assert.ok(pane().classList.contains('full'));
  await flush(() => document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true })));
  assert.ok(!pane().classList.contains('full'), 'Escape leaves the full window');
  await chat('Weekend plans');
  assert.equal(pane(), null, 'the page belongs to its chat');
  assert.equal($$('iframe').length, 1, 'and stays alive behind it');
  await chat('App · Recipe box');
  assert.ok(pane());
});
check('nothing of Bob is ever covered by a website', async () => {
  await mount();
  await chat('App · Family Studio');
  await click('Open Family Studio');
  await until(() => last('site_place')?.visible === true);
  over = document.body;
  await until(() => last('site_place').visible === false);
  over = null;
  await until(() => last('site_place').visible === true);
  await chat('Weekend plans');
  await until(() => last('site_place').visible === false);
  assert.equal(named('site_close').length, 0, 'it is hidden, not closed');
  await emit('site://state', { id: 'site-appstudio', url: '', title: '', loading: false, closed: true });
  await chat('App · Family Studio');
  await until(() => named('site_open').length === 2);
  assert.equal(pane().getAttribute('aria-label'), 'Family Studio', 'closed to save memory, it opens again');
  await emit('site://state', { id: 'site-appstudio', url: '', title: '', loading: false, closed: true });
  assert.equal(pane(), null, 'a website that closes itself is gone');
});
check('the menu of a website, by keyboard', async () => {
  await mount();
  await go('Library'); await click('Open Family Studio'); await until(() => last('site_place'));
  const trigger = await click('More for this page');
  const items = $$('[role=menuitem]', pane());
  assert.deepEqual(items.map(label), ['Open in browser', 'Always open in my browser', 'Forget sign-ins']);
  assert.equal(document.activeElement, items[0]);
  const press = key => flush(() => document.activeElement.dispatchEvent(new KeyboardEvent('keydown', { key, bubbles: true, cancelable: true })));
  await press('ArrowDown'); assert.equal(document.activeElement, items[1]);
  await press('ArrowUp'); await press('ArrowUp'); assert.equal(document.activeElement, items[2]);
  await press('Escape'); assert.equal($('[role=menu]'), null); assert.equal(document.activeElement, trigger); assert.ok(pane());
  await click('More for this page'); await click('Open in browser');
  assert.deepEqual(last('page_link'), { url: 'https://studio.example.com/' });
  await click('More for this page'); await click('Forget sign-ins');
  assert.equal(named('site_forget').length, 0, 'it asks first');
  await click('Keep them'); assert.equal(named('site_forget').length, 0);
  await click('More for this page'); await click('Forget sign-ins'); await yes('Forget');
  await until(() => named('site_forget').length);
  assert.deepEqual(last('site_forget'), { key: 'app:studio' });
  await until(() => /sign-ins of Family Studio are gone/.test(text(pane())));
  await click('More for this page'); await click('Always open in my browser');
  assert.equal(pane(), null);
  await until(() => /Family Studio opened in your browser/.test(text()));
  const before = sitesOpen;
  await click('Open Family Studio'); assert.equal(sitesOpen, before, 'the choice holds');
  await click('Open in Bob instead');
  await until(() => sitesOpen === before + 1);
  assert.ok(pane());
});
check('a question is never hidden behind a page', async () => {
  await mount(() => { start(); setup.approvals = [{ id: 'ap1', conversation_id: 'builder', action_type: 'command', created_at: at, status: 'pending', details: { command: 'ls' }, about: { v: 1, title: 'Read the list?', risk: 'low', facts: [{ label: 'File', value: 'a.txt' }] } }]; });
  await chat('App · Recipe box'); await click('Open Recipe box'); await page();
  await click('Full window');
  await until(() => /Builder needs your answer/.test(text(pane())));
  await click('Show', pane());
  assert.ok(!pane()?.classList.contains('full'));
});
check('a website that does not open', async () => {
  await mount();
  refuse.site_open = { once: true, say: 'This website could not be opened. Try again in a moment.' };
  await go('Library'); await click('Open Family Studio');
  await until(() => button('Try again'));
  assert.equal($('.page-empty [role=alert]').textContent, 'This website could not be opened. Try again in a moment.');
  await click('Try again'); await until(() => last('site_place')?.visible);
  assert.equal(button('Try again'), undefined);
});
check('another site, and a sign-in that is often refused', async () => {
  await mount();
  await go('Library'); await click('Open Family Studio'); await until(() => last('site_place'));
  const at = url => emit('site://state', { id: 'site-appstudio', url, title: 'x', loading: false });
  await at('https://photos.example.com/'); assert.doesNotMatch(text(pane()), /You are on/, 'the same website');
  await at('https://www.wikipedia.org/'); assert.match(text(pane()), /You are on wikipedia\.org/);
  await click('Back to Family Studio'); assert.deepEqual(last('site_go'), { id: 'site-appstudio', action: 'home' });
  await at('https://accounts.google.com/signin?x'); assert.match(text(pane()), /This sign-in is often refused inside other programs\. If it does not work, open Family Studio in your browser\./);
  await click('Open in browser'); await click('Always for this app'); assert.equal(named('page_link').length, 0, 'the second half of a double-click is no choice');
  await yes('Open in browser'); assert.deepEqual(last('page_link'), { url: 'https://studio.example.com/' });
  await yes('Always for this app'); assert.equal(pane(), null);
  assert.deepEqual(JSON.parse(localStorage['bobportal.window.browser']), ['app:studio']);
  await go('Library');
});
check('a website asks', async () => {
  await mount();
  await go('Library'); await click('Open Family Studio'); await until(() => last('site_place'));
  const tell = more => emit('site://ask', { id: 'site-appstudio', url: '', name: '', ...more });
  await tell({ kind: 'link', url: 'https://other.example.org/a?b=1' });
  assert.match(text(pane()), /Open other\.example\.org in your browser\?https:\/\/other\.example\.org\/a\?b=1/);
  await click('No'); assert.equal(named('page_link').length, 0);
  await tell({ kind: 'link', url: 'https://other.example.org/' }); await yes('Open in browser', $('.page-note'));
  assert.deepEqual(last('page_link'), { url: 'https://other.example.org/' });
  await tell({ kind: 'saved', name: 'photo.jpg' }); assert.match(text(pane()), /photo\.jpg is in your Downloads folder/); await click('Close this line');
  await tell({ kind: 'refused', name: 'setup.exe' }); assert.match(text(pane()), /setup\.exe was not saved/); await click('Close this line');
  await tell({ kind: 'approve', name: 'x' }); assert.equal($('.page-note', pane()), null, 'nothing else is heard');
});
check('a double-click on a website does not answer the question that comes up there', async () => {
  await mount();
  await go('Library'); await click('Open Family Studio'); await until(() => last('site_place'));
  await emit('site://ask', { id: 'site-appstudio', kind: 'link', url: 'https://other.example.org/a', name: '' });
  const open = button('Open in browser', $('.page-note')), off = () => open.getAttribute('aria-disabled') === 'true';
  const send = (type, to = open) => flush(() => to.dispatchEvent(new Event(type, { bubbles: true })));
  const press = async () => { await send('pointerdown'); await send('pointerup'); await flush(() => open.click()); };
  await press(); assert.equal(named('page_link').length, 0, 'at once');
  await flush(undefined, 600); await press();
  await flush(undefined, 600); assert.ok(off(), 'a press starts the second again');
  await until(() => !off()); lower = 40; await until(off); await press(); assert.equal(named('page_link').length, 0, 'the bar moved');
  await flush(undefined, 100); await send('pointerdown'); await flush(undefined, 1300); assert.ok(off(), 'held down');
  await send('pointerup', document.body); await until(() => !off()); lower = 0;
  await until(off); await until(() => !off()); await press();
  assert.deepEqual(named('page_link'), [{ url: 'https://other.example.org/a' }]);
});
check('a website saves files', async () => {
  await mount();
  await go('Library'); await click('Open Family Studio'); await until(() => last('site_place'));
  const tell = (kind, name) => emit('site://ask', { id: 'site-appstudio', kind, url: 'https://studio.example.com/' + name, name });
  await tell('refused', 'setup.exe'); await tell('saved', 'a.jpg');
  assert.match(text(pane()), /a\.jpg is in your Downloads folder/, 'the newest line is the one to see');
  await tell('saved', 'b.jpg'); assert.match(text(pane()), /b\.jpg and 1 more file are in/);
  await tell('saved', 'c.jpg'); assert.match(text(pane()), /c\.jpg and 2 more files are in/);
  for (const name of ['d.jpg', 'e.jpg', 'f.jpg']) await tell('more', name);
  assert.match(text(pane()), /wants to save more files in your Downloads folder\. The next one is d\.jpg/);
  assert.ok(!named('site_go').length);
  await yes('Allow more files'); assert.deepEqual(last('site_go'), { id: 'site-appstudio', action: 'save' });
  assert.match(text(pane()), /While Bob asked, d\.jpg and 2 more files were not saved\. Now press the download on the website again/);
  for (const name of ['d.jpg', 'e (2).jpg']) await tell('saved', name);
  assert.match(text(pane()), /f\.jpg was not saved\. Now press/, 'it stays until the last one came'); await tell('saved', 'f.jpg');
  assert.match(text(pane()), /f\.jpg and 5 more files are in/); await click('Close this line'); await click('Close this line');
  for (const name of ['a.jpg', 'b.jpg', 'c.jpg']) await tell('saved', name);
  await tell('large', 'film.iso'); assert.match(text(pane()), /film\.iso was not saved\. It is larger than 2 GB/);
  await click('Close this line'); assert.match(text(pane()), /c\.jpg and 2 more/); await click('Close this line');
  await tell('more', 'g.jpg'); await click('No'); assert.deepEqual(named('site_go').slice(1), [{ id: 'site-appstudio', action: 'no' }]);
  assert.equal($('.page-note', pane()), null, 'after a no nothing is asked of the person');
  // In a window of its own the lines stand in Bob's.
  await click('Own window'); await until(() => !pane());
  await tell('saved', 'h.jpg'); await tell('saved', 'i.jpg'); assert.match(text(), /i\.jpg and 1 more file are in/);
  await tell('more', 'j.jpg'); await tell('more', 'k.jpg'); assert.match(text(), /The next one is j\.jpg/);
  await yes('Allow more files'); assert.equal(last('site_go').action, 'save'); assert.equal(named('page_link').length, 0);
  assert.match(text(), /While Bob asked, j\.jpg and 1 more file were not saved/);
  await tell('saved', 'j.jpg'); await tell('saved', 'k.jpg'); assert.doesNotMatch(text(), /While Bob asked/);
});
check('no file is lost without a word: twelve photos, and a file the page made itself', async () => {
  for (const address of [n => 'https://studio.example.com/photo' + n + '.jpg', n => 'blob:https://studio.example.com/' + n]) {
    await mount();
    await go('Library'); await click('Open Family Studio'); await until(() => last('site_place'));
    const tell = (kind, n) => emit('site://ask', { id: 'site-appstudio', kind, url: address(n), name: 'photo' + n + '.jpg' });
    const all = Array.from({ length: 12 }, (_, i) => i + 1);
    await tell('saved', 1); for (const n of all.slice(1)) await tell('more', n);
    await yes('Allow more files');
    assert.match(text(pane()), /photo2\.jpg and 10 more files were not saved\. Now press the download on the website again/);
    for (const n of all) await tell('saved', n);
    assert.match(text(pane()), /photo12\.jpg and 12 more files are in your Downloads folder/);
  }
});
check('a website wants to print', async () => {
  await mount();
  await go('Library'); await click('Open Family Studio'); await until(() => last('site_place'));
  await emit('site://ask', { id: 'site-appstudio', kind: 'print', url: 'https://studio.example.com/ticket', name: '' });
  assert.match(text(pane()), /Bob cannot print\. Open this page in your browser and print it there\./);
  await yes('Open in browser', $('.page-note')); assert.deepEqual(last('page_link'), { url: 'https://studio.example.com/ticket' });
  assert.equal($('.page-note', pane()), null);
});
check('a website that cannot be reached', async () => {
  await mount();
  await chat('App · Recipe box');
  const failed = (url, why = 'unreached') => emit('site://state', { id: 'site-hostgoneexample', url, title: '', loading: false, failed: why });
  await ask('u1', { page: 'https://gone.example/' }); await until(() => last('site_place')); await failed('https://gone.example/');
  assert.deepEqual(await answered('u1'), { status: 'failed', code: 'window_site_unreached', reason: 'gone.example could not be reached. Check the address and the internet connection, or try again in a moment.' });
  assert.match($('.page-empty [role=alert]').textContent, /^gone\.example could not be reached/);
  assert.deepEqual(last('site_close'), { id: 'site-hostgoneexample' }, 'nothing white lies over these words');
  // Before the native side has answered.
  const opened = sitesOpen; await failed('https://gone.example/'); await click('Try again');
  await until(() => sitesOpen > opened && button('Try again'));
  await click('Try again'); await until(() => last('site_place')?.visible && !button('Try again'));
  // Later: what was on the screen stays there.
  await emit('site://state', { id: 'site-hostgoneexample', url: 'https://gone.example/a', title: 'x', loading: false });
  const closed = named('site_close').length; await failed('http://192.168.1.1/admin', 'near');
  assert.match(text($('.page-note', pane())), /This leads to 192\.168\.1\.1, on this PC or in the home network\. Bob does not let websites go there/);
  assert.match(text($('.page-name')), /gone\.example/); assert.equal(named('site_close').length, closed);
  await failed('https://gone.example/b', 'unsafe'); assert.match(text($('.page-note', pane())), /gone\.example could not prove that it is the real one: its certificate is not valid/);
});
check('a page that sends without end is closed', async () => {
  await mount();
  await chat('App · Recipe box'); await click('Open Recipe box'); await page();
  const flood = (n, data) => flush(() => { const source = $('iframe', pane())?.contentWindow; for (let i = 0; i < n; i++) window.dispatchEvent(new MessageEvent('message', { data, source })); });
  await flood(60, { bob: 1, op: 'save', set: { a: '1' }, remove: [] }); assert.ok($('iframe', pane()));
  await flood(200, { some: 'thing' });
  assert.equal($('iframe', pane()), null); assert.match(text(pane()), /This page sent more than Bob can take, so he closed it\./); assert.ok(named('page_close').length);
  await click('Try again'); await page();
  await flood(9, { bob: 1, op: 'save', set: { a: 'x'.repeat(500_000) }, remove: [] });
  assert.equal($('iframe', pane()), null, 'few and large');
});
check('a website app opens without the server', () => {
  const { canOpen } = require('../src/portal/LibraryPage.tsx'), away = { can: () => false };
  assert.equal(canOpen(away, make('a', 'A', { url: 'https://a.example/' })), true);
  assert.equal(canOpen(away, make('b', 'B', { page: stored(1), opens: 'anywhere' })), false);
});
check('a page: only its own words, kept in order', async () => {
  await mount();
  await go('Library'); await click('Open Recipe box'); await page();
  const saves = () => named('portal_library_change').filter(a => a.saved).map(a => a.saved);
  await flush(() => window.dispatchEvent(new MessageEvent('message', { data: { bob: 1, op: 'save', set: { x: 'y' }, remove: [] }, source: window })));
  assert.equal(saves().length, 0, 'not from this frame');
  await say({ op: 'save', set: { servings: '6', bad: 5 }, remove: ['old', 3] });
  await until(() => saves().length === 1);
  assert.deepEqual(saves()[0], { set: { servings: '6' }, remove: ['old'] });
  refuse.portal_library_change = { once: true, say: { code: 'transport_unavailable', detail: 'x', hint: '' } };
  await say({ op: 'save', set: { a: '1', b: '1' }, remove: [] });
  await until(() => /Not kept yet\. Bob is not reachable/.test(text(pane())));
  await say({ op: 'save', set: { b: '2' }, remove: ['a'] });
  await until(() => saves().length === 3, 8000);
  assert.deepEqual(saves()[2], { set: { b: '2' }, remove: ['a'] }, 'the newer change wins');
  assert.match(text(pane()), /What you type is kept/);
  refuse.portal_library_change = { once: true, say: { code: 'saved_too_large', detail: 'This app keeps more than 1 MB. It was not saved.', hint: '' } };
  await say({ op: 'save', set: { big: 'x' }, remove: [] });
  await until(() => /more than 1 MB/.test(text($('footer', pane()))));
  // Typed, and closed at once.
  const n = saves().length;
  const gone = $('iframe', pane()).contentWindow;
  await click('Close Recipe box');
  assert.equal(pane(), null);
  await flush(() => window.dispatchEvent(new MessageEvent('message', { data: { bob: 1, op: 'save', set: { late: '1' }, remove: [] }, source: gone })));
  await until(() => saves().length > n);
  assert.deepEqual(saves().at(-1), { set: { late: '1' }, remove: [] });
  await until(() => $$('iframe').length === 0);
});
check('a small app says at once that Bob is away', async () => {
  await mount();
  await go('Library'); await click('Open Recipe box'); await page();
  assert.match(text($('footer', pane())), /What you type is kept/);
  await frameEvent({ event: 'transport_fault', data: { code: 'transport_unavailable', detail: 'x' } });
  await until(() => /Bob is not reachable\. What you type now is kept when he is back, so leave this window of Bob open until then/.test(text($('footer', pane()))));
});
check('a page asks to open a link, and something on it fails', async () => {
  await mount();
  await chat('App · Recipe box'); await click('Open Recipe box'); await page();
  await say({ op: 'link', href: 'javascript:alert(1)' }); assert.equal($('.page-note', pane()), null);
  await say({ op: 'link', href: 'https://www.example.org/soup?from=bob' });
  await say({ op: 'link', href: 'https://second.example.org/' });
  assert.equal($$('.page-note', pane()).length, 1);
  assert.match(text(pane()), /Open example\.org in your browser\?https:\/\/www\.example\.org\/soup\?from=bob/);
  assert.equal(named('page_link').length, 0, 'only the yes opens it');
  await yes('Open in browser'); assert.deepEqual(last('page_link'), { url: 'https://www.example.org/soup?from=bob' });
  await say({ op: 'console', level: 'warn', text: 'old' }); assert.equal($('.page-note', pane()), null);
  await say({ op: 'console', level: 'error', text: 'ReferenceError: servings is not defined' });
  assert.match(text(pane()), /Something on this page did not work/);
  await click('Ask Bob to fix it');
  const draft = await until(() => $('.composer textarea')?.value);
  assert.match(draft, /Recipe box/); assert.match(draft, /servings is not defined/);
  assert.equal(named('portal_send').length, 0, 'the person sends it');
});
check('a changed page waits for the person', async () => {
  await mount();
  await chat('App · Recipe box'); await click('Open Recipe box'); const first = (await page()).getAttribute('src');
  library[0].page = stored(7); library[0].revision++;
  await frameEvent({ event: 'work_changed', data: { type: 'work_changed', kind: 'app', id: 'recipe', revision: library[0].revision, conversation_id: null, by: 'agent' } });
  await until(() => /A new version is ready/.test(text(pane())));
  assert.equal($('iframe', pane()).getAttribute('src'), first);
  await click('Show', pane());
  await until(() => $('iframe', pane()) && $('iframe', pane()).getAttribute('src') !== first);
  await until(() => !/A new version is ready/.test(text(pane())));
});
check("Bob's step shows an app, a website and a file", async () => {
  await mount();
  await chat('App · Recipe box');
  await flush(() => $('.composer textarea').focus());
  await ask('a1', { width: 'phone' });
  await page(); await say({ op: 'ready', saves: true });
  await say({ op: 'console', level: 'error', text: 'boom' }); await say({ op: 'console', level: 'blocked', text: 'https://cdn.example.com/x.js' });
  assert.deepEqual(await answered('a1'), { status: 'done', kind: 'page', title: 'Recipe box', errors: ['boom', 'Blocked: https://cdn.example.com/x.js'], shown: 'pane' });
  assert.equal(button('Phone').getAttribute('aria-pressed'), 'true');
  assert.equal(document.activeElement, $('.composer textarea'), 'the person goes on typing');
  await ask('a2', { page: 'https://docs.example.com/x' });
  await until(() => named('site_open').length);
  assert.equal(last('site_open').key, 'host:docs.example.com');
  await emit('site://state', { id: 'site-hostdocsexamplecom', url: 'https://docs.example.com/x', title: 'Docs', loading: false });
  assert.deepEqual(await answered('a2'), { status: 'done', kind: 'website', title: 'Docs', url: 'https://docs.example.com/x', errors: [], shown: 'pane' });
  await ask('a3', { page: '/home/sam/site/index.html', token: 'filetok', url: 'bobpage://localhost/filetok/index.html' });
  await until(() => pane() && $('iframe', pane())); await say({ op: 'ready', saves: true });
  assert.equal((await answered('a3')).title, 'index.html');
  assert.match(text(pane()), /What you type is not kept yet/);
  const opened = named('page_open').length;
  await ask('a4', { action: 'close', page: null });
  assert.equal((await answered('a4')).status, 'done'); assert.equal(pane(), null);
  assert.deepEqual(last('page_close'), { token: 'filetok' }); assert.equal(named('page_open').length, opened);
});
check("Bob's step says plainly what did not open", async () => {
  await mount();
  await chat('App · Recipe box');
  const fails = async (id, more, code) => { await ask(id, more); const r = await answered(id); assert.equal(r.status, 'failed', id); assert.equal(r.code, code, id); assert.ok(r.reason.length > 10); return r; };
  await fails('b1', { page: 'app:cut' }, 'window_app_empty');
  await fails('b2', { page: 'project:notes.txt' }, 'window_other_kind');
  await fails('b3', { page: 'javascript:alert(1)' }, 'window_other_kind');
  refuse.portal_builder_preview_v2 = { say: { code: 'page_unavailable', detail: 'The page of this app is not there any more.', hint: '' } };
  assert.equal((await fails('b4', {}, 'page_unavailable')).reason, 'The page of this app is not there any more.');
  assert.match(text(pane()), /not there any more/); assert.ok(button('Try again') && button('Ask Bob to fix it'));
  delete refuse.portal_builder_preview_v2;
  await click('Try again'); await page();
  await fails('b5', { page: 'app:nothing' }, 'window_app_unknown');
});
check('a page for another chat waits', async () => {
  await mount();
  await chat('Weekend plans');
  await ask('c1');
  assert.equal((await answered('c1')).shown, 'waiting');
  assert.equal(pane(), null); assert.equal(named('page_open').length, 0);
  assert.match(text(), /Bob has a page for you: Recipe box/);
  await click('Show', $('.page-line'));
  await page();
  assert.doesNotMatch(text(), /Bob has a page for you/);
});
check('own window, and back', async () => {
  await mount();
  await chat('App · Recipe box'); await click('Open Recipe box'); await page();
  await click('Own window');
  await until(() => named('page_window').length);
  const { token, name } = last('page_window'); assert.equal(name, 'Recipe box'); assert.equal(pane(), null);
  assert.ok(!named('page_close').some(a => a.token === token), 'the page goes on there');
  await emit('page://saved', { token, set: { servings: '8' }, remove: [] });
  await until(() => named('portal_library_change').some(a => a.saved?.set.servings === '8'));
  await emit('page://closed', { token });
  await click('Open Recipe box'); await page();
  await chat('App · Family Studio'); await click('Open Family Studio'); await until(() => last('site_place')?.visible);
  await click('Own window');
  await until(() => last('site_open').host === 'window');
  assert.equal(pane(), null); assert.equal(named('site_close').length, 0, 'it only moves');
  await emit('site://ask', { id: 'site-appstudio', kind: 'link', url: 'https://x.example.org/', name: '' });
  assert.match(text($('.page-line')), /Open x\.example\.org in your browser/); await click('No');
  // Without room in Bob's window the native side makes a window of its own.
  await emit('site://state', { id: 'site-appstudio', url: '', title: '', loading: false, closed: true });
  native = 'window'; const n = sitesOpen;
  await click('Open Family Studio'); await until(() => sitesOpen > n); await until(() => !pane());
});
check('the view of a page in its own window', async () => {
  await flush(() => root.unmount()); root = createRoot($('#root'));
  let saved; const seen = [], alone = async (cmd, args) => { seen.push([cmd, args]); if (cmd === 'page_save' && saved) return saved; if (cmd === 'page_info') return { token: 't', name: 'Recipe box', url: 'bobpage://localhost/t/index.html' }; if (cmd === 'page_save') throw 'This page is no longer open.'; return null; };
  await flush(() => root.render(React.createElement(PageAlone, { invoke: alone })));
  const frame = await page();
  assert.equal(frame.getAttribute('sandbox'), 'allow-scripts allow-forms');
  await flush(() => window.dispatchEvent(new MessageEvent('message', { data: { bob: 1, op: 'link', href: 'https://x.co/' }, source: window }))); assert.equal($('.page-note'), null);
  await say({ op: 'link', href: 'https://x.example.org/a' }); assert.equal(seen.length, 1);
  await yes('Open in browser'); assert.deepEqual(seen.at(-1), ['page_link', { url: 'https://x.example.org/a' }]);
  await say({ op: 'save', set: { a: '1' }, remove: [] }); assert.deepEqual(seen.at(-1), ['page_save', { set: { a: '1' }, remove: [] }]);
  assert.match(text(), /no longer open/);
  // Closed for sending too much: the answers still on their way do not wipe the reason.
  let done; saved = new Promise(end => { done = end; });
  await flush(() => { const source = $('iframe', pane()).contentWindow; for (let i = 0; i < 200; i++) window.dispatchEvent(new MessageEvent('message', { data: { bob: 1, op: 'save', set: { a: 'x' }, remove: [] }, source })); });
  assert.equal($('iframe'), null); await flush(done);
  assert.match(text(), /This page sent more than Bob can take, so he closed it\./);
  assert.deepEqual([...new Set(seen.map(([cmd]) => cmd))].sort(), ['page_info', 'page_link', 'page_save']);
  // The program's own start decides by the name of the window.
  await flush(() => root.unmount()); seen.length = 0;
  stub('@tauri-apps/api/core', { invoke: alone }); stub('@tauri-apps/api/window', { getCurrentWindow: () => ({ label: 'page-3' }) });
  await flush(() => { require('../src/main.tsx'); });
  assert.match((await page()).getAttribute('src'), /^bobpage:/);
  assert.ok(!seen.some(([cmd]) => cmd === 'app_developer_mode')); assert.equal($('.portal-rail'), null);
  document.body.replaceChildren(Object.assign(document.createElement('div'), { id: 'root' })); root = undefined;
});
check('after a page that stopped answering', async () => {
  await mount(() => { start(); sessionStorage['bob.page.running'] = JSON.stringify({ name: 'Recipe box', spot: 'builder', target: { kind: 'app', id: 'recipe' } }); });
  await until(() => /Recipe box · This page stopped answering, so Bob closed it\./.test(text()));
  assert.equal($$('iframe').length, 0, 'it does not open by itself');
  await until(() => last('portal_conversation_open')?.id === 'builder'); assert.ok(button('Open Recipe box'), 'back in its chat');
  await click('Ask Bob to fix it');
  assert.match(await until(() => $('.composer textarea')?.value), /stopped answering/);
  await click('Open Recipe box'); await page();
  assert.ok(sessionStorage['bob.page.running']);
  await flush(() => window.dispatchEvent(new Event('pagehide')));
  assert.equal(sessionStorage['bob.page.running'], undefined, 'a normal end is no hang');
});
check('after a page that stopped answering the person is where he was', async () => {
  await mount();
  await chat('App · Recipe box'); await click('Open Recipe box'); await page();
  await chat('Weekend plans');
  const left = sessionStorage['bob.page.running']; assert.ok(left);
  await mount(() => { start(); sessionStorage['bob.page.running'] = left; });
  await until(() => last('portal_conversation_open')); await flush(undefined, 60);
  assert.equal(last('portal_conversation_open').id, 'plain');
  const there = { ...JSON.parse(left), at: { view: 'library' } };
  await mount(() => { start(); sessionStorage['bob.page.running'] = JSON.stringify(there); });
  await until(() => $('.lib-tile'));
});
check('the Web address of an app', async () => {
  await mount();
  await go('Library');
  await tile('Letter desk');
  assert.match(text(), /This app has a web address in its text: letters\.example\.com/);
  await click('Use this address');
  await until(() => library[2].url === 'https://letters.example.com/');
  await until(() => button('Open')); await flush(() => $('.lib-home').click());
  await go('Library');
  await tile('Shelf cut list');
  assert.equal(button('Open'), undefined, 'nothing to open yet');
  await click('Edit');
  const field = await until(() => $('#lib-url')), set = Object.getOwnPropertyDescriptor(dom.window.HTMLInputElement.prototype, 'value').set;
  const type = value => flush(() => { set.call(field, value); field.dispatchEvent(new Event('input', { bubbles: true })); });
  assert.equal(label($('label[for=lib-url]')).startsWith('Web address'), true);
  await type('not an address'); const changes = named('portal_library_change').length;
  await click('Save'); assert.equal(named('portal_library_change').length, changes); assert.ok($('[role=alert]'));
  await type('cuts.example.com/list'); await click('Save');
  await until(() => library[3].url === 'https://cuts.example.com/list');
  await click('Open'); await until(() => last('site_open')?.url === 'https://cuts.example.com/list');
});
check('no model: the way to one, then the message again', async () => {
  const failure = { code: 'model_not_set_up', action: 'settings', text: 'Bob has no model yet. Connect one, then send this again.', partial: false };
  const failed = noModel => () => {
    start(); setup.noModel = noModel;
    setup.messages = [{ id: 'm1', role: 'user', content: 'Make a list', created_at: at, metadata: { request_id: 'r1' } },
      { id: 'm2', role: 'assistant', content: '', created_at: at, metadata: { request_id: 'r1', failure } }];
  };
  await mount(failed(true)); await chat('Weekend plans');
  const card = await until(() => $('.reply-failure'));
  assert.match(text(card), /Bob has no model yet/);
  assert.deepEqual($$('button', card).map(label), ['Connect a model']);
  const asked = named('runtime_model_providers').length;
  await click('Connect a model', card);
  await until(() => named('runtime_model_providers').length > asked);
  await mount(failed(false)); await chat('Weekend plans');
  const again = await until(() => $('.reply-failure'));
  assert.deepEqual($$('button', again).map(label), ['Send again', 'Connect a model']);
  assert.equal(named('portal_send').length, 0);
  await click('Send again', again);
  await until(() => named('portal_send').length || named('portal_retry').length);
});

check('what the person set for the window holds', async () => {
  const { looks } = require('../src/portal/look/store.ts');
  await mount();
  await chat('App · Recipe box');
  await flush(() => looks.previewChange({ window: { open: 'closed' } }));
  await ask('d1');
  assert.equal((await answered('d1')).shown, 'waiting');
  assert.equal(pane(), null); assert.match(text(), /Bob has a page for you: Recipe box/);
  await click('Show', $('.page-line')); await page();
  await click('Close Recipe box');
  await flush(() => looks.previewChange({ window: { open: 'auto' } }));
  await ask('d2'); await page(); await say({ op: 'ready' });
  assert.equal((await answered('d2')).shown, 'pane');
});
check('into the Library', async () => {
  await mount();
  await chat('App · Recipe box');
  await ask('e1', { page: 'https://docs.example.com/x' }); await until(() => named('site_open').length);
  await emit('site://state', { id: 'site-hostdocsexamplecom', url: 'https://docs.example.com/x', title: 'Docs', loading: false });
  await click('More for this page'); await click('Add to Library');
  await until(() => named('portal_library_create').length);
  assert.equal(last('portal_library_create').name, 'Docs'); assert.equal(last('portal_library_create').url, 'https://docs.example.com/x');
  await until(() => /Docs is in your Library/.test(text(pane())));
  await click('More for this page'); assert.ok(button('In your Library').disabled);
  await ask('e2', { page: '/home/sam/site/index.html', token: 'filetok', url: 'bobpage://localhost/filetok/index.html' });
  await until(() => pane() && $('iframe', pane()));
  await click('More for this page'); await click('Put in my Library');
  assert.match(await until(() => $('.composer textarea')?.value), /Please put the page \/home\/sam\/site\/index\.html from this PC in my Library/);
});
check('Bob was not allowed to work on this PC', async () => {
  await mount();
  await chat('Weekend plans');
  const live = (event, data) => frameEvent({ event, data: { request_id: 'sent', ...data } });
  const field = $('.composer textarea'), set = Object.getOwnPropertyDescriptor(dom.window.HTMLTextAreaElement.prototype, 'value').set;
  await flush(() => { set.call(field, 'Open my letter'); field.dispatchEvent(new Event('input', { bubbles: true })); });
  await flush(() => field.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true, cancelable: true })));
  await until(() => named('portal_send').length);
  const sent = { id: 'm1', role: 'user', content: 'Open my letter', created_at: at, metadata: { request_id: 'sent' } };
  setup.messages = [sent];
  await flush(undefined, 50);
  await live('tool_activity', { phase: 'start', tool: 'pc_open', n: 1 });
  await live('tool_activity', { phase: 'result', tool: 'pc_open', n: 1, ok: false, preview: '{"code":"pc_access_off","reason":"Working on this PC is off."}' });
  await live('chunk', { content: 'I may not work on this PC yet.' });
  assert.equal(button('Let Bob work on this PC'), undefined, 'not while he answers');
  setup.messages = [sent, { id: 'm2', role: 'assistant', content: 'I may not work on this PC yet.', created_at: at, metadata: { request_id: 'sent' } }];
  await live('complete', { message_id: 'm2' });
  await click('Let Bob work on this PC');
  await until(() => /This PC/.test(text()) && named('pc_link_status').length + named('pc_link_get').length + named('pc_poll').length);
});
check('new steps in plain words', () => {
  const { toolLabel, pcRequestLabel, stepTarget } = require('../src/portal/ActivityTrail.tsx');
  assert.equal(toolLabel('pc_window', true), "Showed a page in Bob's window"); assert.equal(toolLabel('pc.files', true), 'Moved, copied or deleted files');
  assert.equal(pcRequestLabel('pc.app'), 'Open or close a program');
  const about = args => stepTarget(JSON.stringify(args));
  assert.equal(about({ page: 'app:Recipe box' }), 'Recipe box'); assert.equal(about({ page: 'project:web/index.html' }), 'index.html');
  assert.equal(about({ action: 'open', app: 'Firefox' }), 'Firefox');
  assert.equal(about({ action: 'move', paths: ['/a/b.txt', '/a/c.txt'], to: '/home/sam/Old' }), '2 files to Old');
});
(async () => {
  const wanted = process.argv[2]; let failed = 0;
  for (const [name, fn] of checks) {
    if (wanted && !new RegExp(wanted).test(name)) continue;
    try { await fn(); console.log('ok   ' + name); }
    catch (e) { failed++; console.log('FAIL ' + name + '\n' + e.stack.split('\n').slice(0, 14).join('\n')); }
  }
  console.log(failed ? failed + ' failed' : 'Working window checks passed');
  process.exit(failed ? 1 : 0);
})();
