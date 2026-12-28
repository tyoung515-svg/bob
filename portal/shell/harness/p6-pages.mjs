// Real PC shell, isolated Chrome profiles and a loopback-only fixture.
import { createServer } from 'vite';
import { createRequire } from 'node:module';
import { homedir } from 'node:os';
import { resolve } from 'node:path';
import { mkdir, writeFile } from 'node:fs/promises';
import assert from 'node:assert/strict';
import { measure } from './chat-measure.mjs';
const require = createRequire(import.meta.url);
const { chromium } = require(resolve(homedir(), 'Projects/napkincraft/node_modules/playwright-core'));
const catalog = require('../../look-shared/catalog.json');
const fix = process.argv.includes('--fix');
const dir = resolve(process.env.P6_SHOTS_DIR ?? (fix ? './shots/p6-fix' : './shots/p6'));
await mkdir(dir, { recursive: true });
const vite = await createServer({
  server: { host: '127.0.0.1', port: 0, strictPort: false, hmr: false, fs: { allow: [resolve('..')] } },
});
await vite.listen();
const origin = vite.resolvedUrls.local[0];
const browser = await chromium.launch({ executablePath: '/usr/bin/google-chrome-stable', headless: true });
const at = '2026-12-27T02:20:00Z';
const rows = [],
  errors = [],
  blocked = [];
const custom = {
  id: 'plan',
  label: 'Plan my day',
  icon: 'sun',
  agent: 'assistant',
  text: 'What should I do first?',
  send: true,
  by: 'builder',
};
const tile = (kind, size) => ({
  id: kind,
  kind,
  size,
  options: { text: 'Meet at the west gate at nine.', items: ['Mangoes', 'Mint', 'Coffee'], action: 'plan' },
});
const sheet = {
  id: 'market',
  title: 'Market day',
  icon: 'cart',
  by: 'builder',
  tiles: ['note', 'list', 'action', 'tasks'].map((k) => ({ ...tile(k, 'm'), by: 'builder' })),
};
const patch = {
  pages: [sheet],
  actions: [custom],
  tabs: { order: ['home', 'page:market', 'action:plan'] },
  composer: { order: ['action:plan', 'page:market'] },
  wide: {
    inspector: { order: ['action:plan', 'page:market'] },
    keys: { 'action:plan': 'Ctrl+J', 'page:market': 'Ctrl+M' },
  },
};
function merge(base, patch) {
  if (!patch || Array.isArray(patch) || typeof patch !== 'object') return patch;
  const next = { ...base };
  for (const [key, value] of Object.entries(patch)) {
    if (value === null) delete next[key];
    else next[key] = merge(base?.[key], value);
  }
  return next;
}
function server() {
  let current = { revision: 0, patch: {} };
  const history = [current];
  const api = {
    sends: [],
    calls: [],
    legacy: false,
    write(patch, details = {}) {
      current = { revision: history.length, patch: merge(current.patch, patch), ...details };
      history.push(current);
      return current;
    },
    async invoke(cmd, args) {
      api.calls.push(cmd);
      const offers = api.legacy ? [] : ['replies.failure', 'messages.page', 'conversations.list'];
      const faces = ['Assistant', 'Builder', 'Researcher', 'Reviewer'].map((name) => ({
        name,
        id: name.toLowerCase(),
        allowed: true,
      }));
      switch (cmd) {
        case 'portal_hello':
          return {
            identity: { gateway: 'fixture', sub: 'sample', faces, may_touch: [], may_not_touch: [] },
            operations: Object.fromEntries(
              ['look.get', 'look.update', 'look.history', 'look.undo', 'parked.list'].map((id) => [
                id,
                { contract_versions: [1] },
              ]),
            ),
            offers,
            server: {},
            gaps: [],
          };
        case 'portal_look_get_v1':
          return current;
        case 'portal_look_update_v1': {
          if (api.disconnect)
            throw Error(JSON.stringify({ code: 'transport_unavailable', detail: 'Lost connection.' }));
          const doc = args.patch;
          if (doc.devices) doc.devices = { ...current.patch.devices, ...doc.devices };
          return api.write(doc, { note: args.note });
        }
        case 'portal_look_history_v1':
          return { items: [...history].reverse() };
        case 'portal_look_undo_v1': {
          const prior = history[args.revision - 1];
          current = { revision: history.length, patch: prior.patch, undoes: args.revision };
          history.push(current);
          return current;
        }
        case 'portal_send':
          api.sends.push(args);
          return { request_id: args.request_id || 'local', accepted: true };
        case 'portal_chat_follow':
          return args;
      }
    },
  };
  return api;
}
async function launch(api, width = 1440, theme = 'dark') {
  const p = await browser.newPage({
    viewport: { width, height: 900 },
    timezoneId: 'Asia/Jakarta',
    locale: 'en-US',
    colorScheme: theme,
    reducedMotion: 'reduce',
  });
  p.setDefaultTimeout(6500);
  p.on('pageerror', (e) => {
    errors.push(e.message);
    console.log(e.message);
  });
  await p.route('**/*', (route) => {
    if (route.request().url().startsWith(origin)) return route.continue();
    blocked.push(route.request().url());
    return route.abort();
  });
  await p.clock.setFixedTime(new Date(at));
  if (api) {
    await p.exposeFunction('testInvoke', (cmd, args) => api.invoke(cmd, args));
    await p.addInitScript(() => {
      window.fixtureOverride = (cmd, args) => {
        if (cmd === 'runtime_model_providers') return [{ id: 'openai', label: 'Example', method: 'signin' }];
        if (cmd === 'runtime_model_status')
          return { providers: {}, lane: 'fixture', ready: false, default_backend: null };
        // A native send receipt alone no longer releases the next message.
        if (cmd === 'portal_send') return window.testInvoke(cmd,args).then(receipt => {
          const {request_id, conversation_id, content} = args;
          if (request_id) {
            window.sentRow = {id:request_id, role:'user', content, metadata:{request_id}, created_at:new Date().toISOString()};
            fixtureEvent({event:'wake_turn', data:{type:'message_complete', conversation_id, request_id,
              turn_origin:'owner', seq:1, final:true, message_id:null}});
          }
          return receipt;
        });
        if (cmd === 'portal_messages_more' && window.sentRow) {
          const row = window.sentRow;
          window.sentRow = null;
          return {items:[...fixtureData.messages,row],has_more:false};
        }
        if (cmd === 'portal_messages_more')
          return { items: window.delayHistory ? [] : fixtureData.messages, has_more: false };
        if (cmd === 'portal_pins') return { face_id: args.id };
        if (cmd === 'portal_conversations') fixtureData.sessions[2].running = true;
        if (/^portal_(hello|look_.*|chat_follow)$/.test(cmd)) return window.testInvoke(cmd, args);
      };
    });
  }
  await api?.prepare?.(p);
  await p.goto(origin + 'harness/look.html' + (api?.query ?? ''));
  if (api?.query) {
    await p.locator('.tile-page').waitFor();
    return p;
  }
  await p.locator('.agent-row').first().waitFor({ state: 'attached' });
  await p.waitForFunction(async () => !!(await import('/src/portal/look/store.ts')).looks.get().owner);
  return p;
}
const change = (p, patch) =>
  p.evaluate(async (patch) => (await import('/src/portal/look/store.ts')).looks.change(patch), patch);
const event = (p, data, event = 'wake_turn') =>
  p.evaluate(({ event, data }) => fixtureEvent({ event, data }), { event, data });
const rail = (p, id) => p.locator('.portal-rail [data-id="' + id + '"]');
const button = (p, name) => p.getByRole('button', { name, exact: true }).first();
const open = async (p) => {
  await rail(p, 'agents').click();
  await p.locator('.agent-row').filter({ hasText: 'Assistant' }).first().click();
  await p.locator('#composer:enabled').waitFor();
};
const options = async (p) => {
  await rail(p, 'settings').click();
  await button(p, 'Appearance').click();
  return p.locator('.page-options');
};
async function shot(p, name) {
  await p.mouse.move(0, 0);
  await p.evaluate(() => document.fonts.ready);
  await p.waitForTimeout(120);
  const audit = await p.evaluate(measure);
  const file = name + '.png';
  const overflow = await p.evaluate(() =>
    [
      ...document.querySelectorAll(
        '.tile-page,.look-tile,.page-options,.reply-failure,.tile-heading,.tile-editor,.tile-grid,.opened-decision,.page-row,.decided-today',
      ),
    ]
      .filter((e) => e.clientWidth && e.scrollWidth > e.clientWidth + 2)
      .map((e) => e.className),
  );
  await p.screenshot({ path: resolve(dir, file), animations: 'disabled', caret: 'hide' });
  rows.push({ file, ...audit, overflow: [...audit.overflow, ...overflow] });
  assert.deepEqual(audit.size, [p.viewportSize().width, 900], file);
  assert.deepEqual(rows.at(-1).overflow, [], file);
  assert.deepEqual(errors, []);
}
async function pictures(theme, width, size) {
  const api = server();
  const p = await launch(api, width, theme);
  const name = [theme, width, size].join('-');
  await change(p, { type: { size }, actions: [custom] });
  await shot(p, name + '-home');
  for (const dim of ['s', 'm', 'l', 'wide']) {
    const tiles = Object.keys(catalog.tiles).map((k) => tile(k, dim));
    await change(p, { home: { tiles } });
    await p
      .locator('.look-tile[data-size="' + dim + '"]')
      .first()
      .waitFor();
    assert.equal(await p.locator('.look-tile').count(), 9);
    await p.locator('.tile-page').evaluate((e) => (e.scrollTop = 0));
    const seen = new Set();
    for (let i = 0; i < 9; i++) {
      const visible = await p.locator('.look-tile').evaluateAll((tiles) =>
        tiles.flatMap((t, i) => {
          const r = t.getBoundingClientRect();
          return r.top >= t.closest('.tile-page').getBoundingClientRect().top - 1 && r.bottom <= innerHeight + 1
            ? [i]
            : [];
        }),
      );
      visible.forEach((j) => seen.add(j));
      await shot(p, name + '-' + dim + '-' + i);
      if (seen.size === 9) break;
      await p
        .locator('.look-tile')
        .nth(tiles.findIndex((_, j) => !seen.has(j)))
        .evaluate((e) => e.scrollIntoView({ block: 'start' }));
    }
    assert.equal(seen.size, 9);
  }
  await change(p, { ...patch });
  await p.keyboard.press('Control+m');
  await button(p, 'Edit').click();
  await button(p, 'Move Note').click();
  await shot(p, name + '-edit');
  await p.close();
  console.log(name, 'passed');
}
async function tests() {
  const api = server(),
    p = await launch(api),
    q = await launch(api);
  await p.locator('[data-look=page][data-id=home]').waitFor();
  const revision = api.write(patch);
  for (const w of [p, q]) {
    await event(
      w,
      {
        type: 'look_changed',
        revision: revision.revision,
        author_kind: 'agent',
        author: 'builder',
        summary: '1 page, 4 tiles, 1 button',
      },
      'look_changed',
    );
    await w.getByText('Builder changed your look: 1 page, 4 tiles, 1 button').waitFor();
    await rail(w, 'page:market').click();
    await w.getByText('Made by Builder').first().waitFor();
    assert.equal(await w.locator('.look-tile').count(), 4);
  }
  await shot(p, 'builder-change');
  await button(p, 'Keep').click();
  await button(q, 'Undo').click();
  await q.locator('[data-look=page][data-id=home]').waitFor();
  await event(p, { author_kind: 'human' }, 'look_changed');
  await p.locator('[data-look=page][data-id=home]').waitFor();
  await change(p, patch);
  await rail(p, 'action:plan').click();
  await p.waitForFunction((text) => document.querySelector('#composer').value === text, custom.text);
  assert.equal(api.sends.length, 0);
  await p.locator('#composer').press('Enter');
  await p.waitForFunction(() => Object.keys(localStorage).some((k) => k.startsWith('bob.button.')));
  await button(p.locator('.composer'), 'Plan my day').click();
  await p.waitForTimeout(180);
  assert.deepEqual(
    api.sends.map((s) => s.content),
    [custom.text, custom.text],
  );
  await event(q, { author_kind: 'human' }, 'look_changed');
  await rail(q, 'action:plan').click();
  await q.waitForFunction((text) => document.querySelector('#composer').value === text, custom.text);
  assert.equal(api.sends.length, 2, 'a different device must fill only');
  await change(p, { actions: [{ ...custom, text: 'Two more ideas' }] });
  await p.keyboard.press('Control+j');
  await p.waitForFunction(() => document.querySelector('#composer').value === 'Two more ideas');
  await change(p, { actions: [{ ...custom, agent: 'builder' }] });
  await p.keyboard.press('Control+m');
  await p.locator('.look-tile[data-id=action] .tile-heading').click();
  await p.waitForFunction((text) => document.querySelector('#composer').value === text, custom.text);
  assert.equal(api.sends.length, 2);
  await p.keyboard.press('Control+Alt+b');
  await button(p.locator('#activity-panel'), 'Market day').click();
  await button(p, 'Edit').press('Enter');
  const move = button(p, 'Move Note');
  await move.press('ArrowRight');
  assert.equal(await p.locator('.look-tile').first().getAttribute('data-id'), 'list');
  await p.getByRole('combobox', { name: 'Size' }).selectOption('l');
  await move.dragTo(button(p, 'Move List'));
  await p.waitForFunction(() => document.querySelector('.look-tile').dataset.id === 'note');
  await p.getByLabel('Show Note').uncheck();
  await button(p, 'Done').click();
  assert.equal(await p.locator('.look-tile').count(), 3);
  await button(p, 'Undo').click();
  await p.locator('.look-tile[data-id=note]').waitFor();
  console.log(
    'Two windows, agent Keep and Undo, removal, button trust, inspector, keyboard, drag, size and switch passed',
  );
  await button(p, 'Edit').click();
  api.disconnect = true;
  await button(p, 'Add tile').click();
  await p.getByText(/Changes are saved on this device/).waitFor();
  assert.equal(await p.locator('.look-tile').count(), 5);
  await p.getByLabel('Note', { exact: true }).fill('Coffee at nine');
  await button(p, 'Done').click();
  await p.getByText('Coffee at nine').waitFor();
  api.disconnect = false;
  await event(p, { author_kind: 'human' }, 'look_changed');
  await p.reload();
  await rail(p, 'page:market').click();
  await p.getByText('Coffee at nine').waitFor();
  await button(p, 'Edit').click();
  assert.equal(await button(p,'Back to recommended').count(),0);
  await p.getByText('Coffee at nine').waitFor();
  const panel = await options(p);
  await button(panel, 'Add page').click();
  await panel.getByLabel('Page name').fill('Errands');
  await button(panel, 'Save page').click();
  await p.getByRole('heading',{name:'Errands'}).waitFor();
  await p.locator('.tile-editor').waitFor();
  await options(p);
  await button(panel, 'Add button').click();
  await panel.getByLabel('Button name').fill('Groceries');
  await panel.getByLabel('Message text').fill('Find the nearest shop');
  await panel.getByLabel('Send on press').check();
  await panel.evaluate((e) => e.scrollIntoView({ block: 'start' }));
  await shot(p, 'buttons');
  await button(panel, 'Save button').click();
  await panel.getByText('Keyboard shortcuts').click();
  await panel.getByLabel('Agent list shortcut').press('Control+g');
  await panel.getByLabel('Settings shortcut').press('Control+g');
  await panel
    .getByText(/is also set/)
    .first()
    .waitFor();
  await panel.locator('.key-editor').evaluate((e) => e.scrollIntoView({ block: 'start' }));
  await shot(p, 'keys');
  await panel.getByLabel('Settings shortcut').press('Control+y');
  await p.keyboard.press('Control+Alt+0');
  await button(p, 'Use my look').click();
  await rail(p, 'home').click();
  await p.keyboard.press('Control+y');
  await button(p, 'Appearance').waitFor();
  await button(p, 'More').click();
  await p.locator('.portal-rail button').filter({ hasText: 'Groceries' }).click();
  await p.waitForTimeout(300);
  assert.equal(api.sends.at(-1).content, 'Find the nearest shop');
  await p.keyboard.press('Control+k');
  await p.getByLabel('Search commands').fill('Errands');
  await p.keyboard.press('Enter');
  await p.getByRole('heading', { name: 'Errands' }).waitFor();
  await change(p, { tabs: { start: 'page:market' } });
  await p.reload();
  await p.getByRole('heading', { name: 'Market day' }).waitFor();
  console.log(
    'Lost look write, reconnect, custom page retained, hand editing, shortcut collision, recovery, palette and start passed',
  );
  await p.close();
  await q.close();
  const stress = await launch();
  const pages = Array.from({ length: 20 }, (_, i) => ({
    id: 'p' + i,
    title: i ? 'Page ' + i : {},
    tiles: i
      ? []
      : Array.from({ length: 40 }, (_, n) => ({
          id: 't' + n,
          kind: n === 0 ? 'unknown' : n === 1 ? 'note' : 'list',
          options: { items: [null, [], {}, 'Milk'], text: '<img src="https://example.invalid">' },
          title: n ? {} : [],
          size: 'oops',
        })),
  }));
  await change(stress, {
    pages,
    actions: [{ id: 'broken', label: [], text: {}, agent: null }],
    tabs: { order: ['page:p0'] },
  });
  await rail(stress, 'page:p0').click();
  await stress.getByText('This tile needs a newer app').waitFor();
  assert.equal(await stress.locator('.look-tile').count(), 40);
  assert.equal(await stress.locator('.look-tile img').count(), 0);
  for (const [width, cols] of [
    [960, 6],
    [720, 4],
    [480, 2],
  ]) {
    await stress.setViewportSize({ width, height: 900 });
    await stress.waitForFunction(
      (n) => getComputedStyle(document.querySelector('.tile-grid')).gridTemplateColumns.split(' ').length === n,
      cols,
    );
    if (width < 960) await shot(stress, 'columns-' + cols);
  }
  await stress.close();
  assert.deepEqual(blocked, []);
  console.log('20 pages, 40 tiles, malformed entries, plain text, unknown tile and 6/4/2 columns passed');
}
async function keyboard() {
  const p = await launch(server());
  await change(p, patch);
  const press = (key) => p.keyboard.press(key);
  async function reach(selector) {
    for (let i = 0; i < 80; i++) {
      if (await p.evaluate((s) => document.activeElement?.matches(s), selector)) return;
      await press('Tab');
    }
    assert.fail('Tab did not reach ' + selector);
  }
  await press('Control+m');
  await p.locator('.tile-page[data-id="page:market"]').waitFor();
  await reach('.tile-page header button:last-child');
  await press('Enter');
  await reach('.tile-move');
  await press('ArrowRight');
  await p.waitForFunction(() => document.querySelector('.look-tile').dataset.id === 'list');
  await reach('.tile-page header button:last-child');
  await press('Enter');
  await p.locator('.tile-editor').waitFor({ state: 'detached' });
  await press('Control+k');
  await p.keyboard.type('Settings');
  await press('Enter');
  await button(p, 'Appearance').waitFor();
  const panel = await options(p);
  const row = panel.locator('.look-row').filter({ hasText: 'Market day' }).first();
  await button(row, 'Edit').click();
  await panel.getByLabel('Page name').fill('Shopping');
  await panel.getByRole('combobox', { name: 'Icon', exact: true }).selectOption('sun');
  await button(panel, 'Save page').click();
  await panel.getByLabel('Show Shopping').uncheck();
  await rail(p, 'page:market').waitFor({ state: 'detached' });
  await button(panel, 'Undo').click();
  await rail(p, 'page:market').waitFor();
  await button(panel, 'Add button').click();
  await panel.getByLabel('Button name').fill('See shopping');
  await panel.getByRole('combobox', { name: 'What it does', exact: true }).selectOption('open');
  await panel.getByRole('combobox', { name: 'Open', exact: true }).selectOption('page:market');
  await button(panel, 'Save button').click();
  await button(p, 'More').click();
  await p.locator('.portal-rail button').filter({ hasText: 'See shopping' }).click();
  await p.getByRole('heading', { name: 'Shopping' }).waitFor();
  await options(p);
  await button(panel.locator('.look-row').filter({ hasText: 'Shopping' }).first(), 'Remove').click();
  await rail(p, 'page:market').waitFor({ state: 'detached' });
  await button(panel, 'Undo').click();
  await rail(p, 'page:market').waitFor();
  await rail(p, 'home').click();
  const count = await p.locator('.look-tile').count();
  await button(p, 'Edit').click();
  await button(p, 'Remove tile').click();
  assert.equal(await p.locator('.look-tile').count(), count - 1);
  await button(p, 'Back to recommended').click();
  assert.equal(await p.locator('.look-tile').count(), count);
  await p.close();
  console.log('Keyboard-only editing and navigation, rename, icon, hide, open by button, remove and Undo passed');
}
async function failures() {
  const api = server();
  let p;
  const reason = {
    code: 'model_timeout',
    text: 'The model took too long to answer.',
    action: 'retry',
    partial: false,
    retry_at: null,
  };
  const save = (failure) =>
    p.evaluate((failure) => {
      fixtureData.messages.at(-2).metadata = { request_id: 'test' };
      const m = fixtureData.messages.at(-1);
      m.content = failure.partial ? 'Here are the first two items.' : failure.text;
      m.metadata = { failure, request_id: 'test', suggestion: { text: 'Never suggest this', send: true } };
    }, failure);
  for (const action of ['none', 'unknown', 'later', 'continue', 'retry', 'model', 'settings', 'new_chat']) {
    const failure = {
      ...reason,
      action,
      partial: action === 'continue',
      retry_at: action === 'later' ? '2026-12-27T02:22:00Z' : null,
    };
    await p?.close();
    p = await launch(api);
    await save(failure);
    await open(p);
    const card = p.locator('.reply-failure');
    await card.waitFor();
    assert.equal(await p.locator('.transcript').getByText(reason.text, { exact: true }).count(), 1);
    assert.equal(await card.locator('button').count(), ['none', 'unknown'].includes(action) ? 0 : 1);
    assert.equal(await p.locator('.suggestion-send').count(), 0);
    await p.locator('.agent-preview').getByText('Could not finish').waitFor();
    if (['none', 'unknown'].includes(action)) continue;
    if (action === 'later') {
      assert(await card.locator('button').isDisabled());
      assert.match(await card.innerText(), /9:22/);
      await shot(p, 'failure-later');
      continue;
    }
    if (action === 'continue') {
      await p.getByText('Here are the first two items.', { exact: true }).waitFor();
      await shot(p, 'failure-partial');
    }
    await card.locator('button').click();
    if (action === 'retry' || action === 'continue') {
      await p.waitForTimeout(100);
      assert.equal(api.sends.at(-1).content, action === 'retry' ? 'Where can we stop for coffee?' : 'continue');
      assert.notEqual(api.sends.at(-1).request_id, 'test');
    }
    if (action === 'model') {
      await p.locator('.model-menu[open]').waitFor();
      await p.locator('.model-menu summary').click();
    }
    if (action === 'new_chat') await p.getByText(/New session started/).waitFor();
    if (action === 'settings') await button(p, 'Sign in with Example').waitFor();
  }
  await p.close();
  p = await launch(api);
  // A missing retry time is one minute from the recorded failure, including after reload.
  await save({ ...reason, action: 'later' });
  for (const age of [59, 61]) {
    await p.evaluate(
      (created) => (fixtureData.messages.at(-1).created_at = created),
      new Date(Date.parse(at) - age * 1000).toISOString(),
    );
    await open(p);
    const retry = p.locator('.reply-failure button');
    await retry.waitFor();
    await p.waitForFunction(
      (disabled) => document.querySelector('.reply-failure button')?.disabled === disabled,
      age < 60,
    );
  }
  await p.close();
  for (const type of ['error', 'message_complete']) {
    const live = await launch(server());
    await open(live);
    await live.evaluate(() => (window.delayHistory = true));
    const ids = { conversation_id: 'assistant', request_id: 'test', turn_origin: 'owner' };
    await event(live, {
      ...ids,
      type: 'reply_so_far',
      text: 'A partial answer',
      steps: [],
      seq: 10,
      started_at: at,
      updated_at: at,
    });
    await event(live, {
      ...ids,
      seq: 11,
      type,
      code: 'upstream_error',
      message: 'Technical detail',
      final: true,
      failure: { ...reason, partial: true },
    });
    await live.locator('.reply-failure').waitFor();
    assert.equal(await live.locator('.working-strip').count(), 0);
    assert(!/Technical detail/.test(await live.locator('.portal').innerText()));
    await live.getByText('A partial answer', { exact: true }).waitFor();
    await live.close();
  }
  const old = server();
  old.legacy = true;
  const prior = await launch(old);
  await prior.evaluate((failure) => (fixtureData.messages.at(-1).metadata = { failure }), reason);
  await open(prior);
  assert.equal(await prior.locator('.reply-failure').count(), 0);
  await prior.close();
  console.log('Failure actions, local retry time, partial answers, both live finals and older server passed');
}
try {
  if (fix) {
    const {verify} = await import('./p6-fix.mjs');
    await verify({server,launch,change,event,rail,button,open,options,shot,patch,sheet,custom,tile,at});
  } else if (!process.env.PICTURES_ONLY) {
    if (!process.env.FAILURES_ONLY) {
      await tests();
      await keyboard();
    }
    await failures();
  }
  if (!process.env.TEST_ONLY && !fix)
    for (const theme of ['dark', 'light'])
      for (const width of [960, 1024, 1440]) for (const size of [100, 160]) await pictures(theme, width, size);
  assert.deepEqual(errors, []);
  assert.deepEqual(blocked, []);
  await writeFile(
    resolve(dir, process.env.TEST_ONLY ? 'checks.json' : 'measurements.json'),
    JSON.stringify(rows, null, 2),
  );
  const bad = rows.flatMap((r) =>
    r.pairs.filter((p) => p.ratio < (p.kind === 'text' ? 4.5 : 3)).map((p) => [r.file, p]),
  );
  assert.deepEqual(bad.slice(0, 4), []);
  console.log(rows.length, 'pictures and contrast checks passed');
} finally {
  await browser.close();
  await vite.close();
}
