// The model lists in a real browser, with a made-up server: current, sign-in expired, older server, and the chat pickers.
//   SHOTS=<folder> node harness/r4-models-shots.mjs
import { createServer } from 'vite';
import { createRequire } from 'node:module';
import { homedir } from 'node:os';
import { resolve } from 'node:path';
import { mkdir } from 'node:fs/promises';
import { realpathSync } from 'node:fs';
import assert from 'node:assert/strict';
const { chromium } = createRequire(import.meta.url)(process.env.PLAYWRIGHT ?? resolve(homedir(), 'Projects/napkincraft/node_modules/playwright-core'));
const dir = resolve(process.env.SHOTS ?? 'harness/.artifacts/r4-models');
await mkdir(dir, { recursive: true });
const vite = await createServer({ server: { host: '127.0.0.1', port: 0, strictPort: false, hmr: false, fs: { allow: [resolve('..'), realpathSync('node_modules')] } }, logLevel: 'error' });
await vite.listen();
const origin = vite.resolvedUrls.local[0];

function fixture(kind) {
  const older = kind === 'older', expired = kind === 'expired';
  const gpt = expired || older ? ['gpt-6.2-sol', 'gpt-6.2-astra', 'gpt-6.1-sol'] : ['gpt-6.3-astra', 'gpt-6.3-sol', 'gpt-6.2-sol', 'gpt-6-luna'];
  const four = ['default', 'fable', 'opus', 'sonnet'].map(slug => ({ slug, label: slug === 'default' ? 'Account default' : slug }));
  const full = [['default', 'Account default'], ['opus', 'Opus (now Opus 5.6)'], ['sonnet', 'Sonnet (now Sonnet 5.6)'], ['haiku', 'Haiku (now Haiku 5.5)'], ['fable', 'Fable (now Fable 5.2)'],
    ['claude-opus-5-6', 'Opus 5.6'], ['claude-opus-5-5', 'Opus 5.5'], ['claude-sonnet-5-6', 'Sonnet 5.6'], ['claude-haiku-5-5', 'Haiku 5.5']].map(([slug, label]) => ({ slug, label }));
  const claude = older ? four : full;
  const chatgpt = { signed_in: true, selected_model: 'gpt-6.2-sol', last_refresh: '2026-12-03T03:15:00+00:00', model_selection_required: false };
  const rows = [
    { id: 'claude_code', backend: 'claude_code', provider_label: 'Claude (subscription)', label: 'Claude (subscription)', model: 'opus', available: true, reason: null, choices: claude.map(row => ({ model: row.slug, label: row.label, default: row.slug === 'opus' })) },
    { id: 'openai_codex', backend: 'openai_codex', provider_label: 'GPT (ChatGPT sign-in)', label: 'GPT (ChatGPT sign-in)', model: 'gpt-6.2-sol', available: true, reason: null, choices: gpt.map(model => ({ model, label: model, default: model === 'gpt-6.2-sol' })) },
  ];
  const offers = ['conversations.preferences.get', 'conversations.preferences.update', 'conversations.list', 'conversations.get', 'messages.page', 'queue.list'];
  const operations = Object.fromEntries([...offers, 'agents.models.get', 'agents.models.set', 'agents.models.clear'].map(name => [name, { contract_versions: [1], version: 1, implemented: true, available: true }]));
  const faces = ['Assistant', 'Builder', 'Researcher'].map(name => ({ id: name.toLowerCase(), name, allowed: true }));
  const choices = rows.flatMap(row => row.choices.map(choice => ({ backend: row.backend, model: choice.model, label: row.provider_label + ' / ' + choice.label, name: choice.label, available: true, reason: null, where: 'online' })));
  const effective = { ...choices.find(row => row.model === 'opus'), source: 'default' };
  window.fixtureOverride = cmd => {
    switch (cmd) {
      case 'portal_hello': return { identity: { sub: 'sample', gateway: 'fixture', faces, may_touch: [], may_not_touch: [], expires_at: '2099-01-01' }, operations, offers: window.sharedPicker ? offers : [], server: {}, gaps: [] };
      case 'portal_catalog': return { faces, models: rows, backends: rows.map(row => ({ id: row.backend, label: row.label, model: row.model, kind: 'cli', available: true, unavailable_reason: null })), capabilities: { operations, actions: [], warnings: [] } };
      case 'portal_agents_models_get_v1': return { revision: 1, choices: rows, agents: faces.map((face, i) => ({ id: face.id, label: face.name, assignment: i === 1 ? { backend: 'openai_codex', model: 'gpt-6.2-sol' } : null,
        effective: i === 1 ? { backend: 'openai_codex', model: 'gpt-6.2-sol' } : { backend: 'claude_code', model: 'opus' }, source: i === 1 ? 'agent' : 'default', runnable: true, reason: null })) };
      case 'portal_conversation_preferences_get': return { face_id: 'assistant', effective, automatic: effective, choices, effort: { choices: ['low', 'medium', 'high'], value: null } };
      case 'runtime_model_providers': return [{ id: 'openai', label: 'OpenAI (ChatGPT)', method: 'signin' }, { id: 'claude', label: 'Claude (subscription)', method: 'signin' }, { id: 'deepseek', label: 'DeepSeek', method: 'key' }];
      case 'runtime_model_status': return { lane: 'sample', providers: { openai_signin: true }, ready: true, default_backend: 'claude_code', signin_in_progress: false, chatgpt,
        claude: { signed_in: true, selected_model: 'opus', last_checked: null, model_selection_required: false } };
      case 'runtime_model_openai_models': return { ...chatgpt, ok: !expired, account_default: gpt[0], models: gpt.map((slug, i) => ({ slug, account_default: i === 0, selected: slug === 'gpt-6.2-sol' })),
        ...(older ? {} : { read_at: expired ? '2026-12-03T03:15:00+00:00' : '2026-12-29T10:30:00+00:00', problem: expired ? 'ChatGPT asks you to sign in again.' : null,
          change: expired ? null : { at: '2026-12-29T10:30:00+00:00', new: ['gpt-6.3-astra', 'gpt-6.3-sol'], gone: ['gpt-6.1-sol'] } }),
        ...(expired ? { error: { code: 'chatgpt_models_unavailable', detail: 'ChatGPT models could not be read. Try refreshing or sign in again.' } } : {}) };
      case 'runtime_model_claude_models': return { ok: true, models: claude, ...(older ? {} : { program: '2.1.358' }) };
      case 'local_auth_status': return [];
    }
  };
}
let browser;
try {
  browser = await chromium.launch({ executablePath: process.env.CHROME ?? '/usr/bin/google-chrome-stable', headless: true });
  for (const [width, height] of [[1440, 940], [960, 800]]) for (const kind of ['current', 'expired', 'older']) {
    const page = await browser.newPage({ viewport: { width, height }, timezoneId: 'Asia/Jakarta', locale: 'en-US', colorScheme: 'dark', reducedMotion: 'reduce' });
    page.setDefaultTimeout(8000);
    const errors = [];
    page.on('pageerror', error => errors.push(error.message));
    await page.route('**/*', route => route.request().url().startsWith(origin) ? route.continue() : route.abort());
    await page.clock.setFixedTime(new Date('2026-12-29T10:32:00Z'));
    await page.addInitScript(fixture, kind);
    const shot = async (name, target = page) => {
      await page.mouse.move(0, 0); await page.evaluate(() => document.fonts.ready); await page.waitForTimeout(150);
      await target.screenshot({ path: resolve(dir, `${name}-${kind}-${width}.png`), animations: 'disabled', caret: 'hide' });
      assert.equal(await page.evaluate(() => document.documentElement.scrollWidth), width, name + ' is wider than the window');
    };
    await page.goto(origin + 'harness/look.html');
    await page.locator('.portal-rail [data-id="settings"]').click();
    await page.getByRole('button', { name: 'Keys & sign-ins' }).click();
    const card = page.locator('.model-setup');
    await card.getByText('List last read').first().waitFor();
    await shot('1-settings');
    await shot('2-card', card);
    await page.getByRole('button', { name: 'Models', exact: true }).click();
    await page.locator('#agent-model-builder').waitFor();
    await page.locator('#agent-model-builder').scrollIntoViewIfNeeded();
    await shot('3-agents');
    if (kind !== 'expired') for (const shared of [false, true]) {
      if (shared) await page.addInitScript(() => { window.sharedPicker = true; });
      await page.goto(origin + 'harness/look.html');
      await page.locator('.portal-rail [data-id="agents"]').click();
      if (!await page.locator('.portal-sidebar').isVisible()) await page.getByRole('button', { name: 'Expand conversation list' }).click();
      await page.locator('.agent-row').first().click();
      await page.locator('#composer').waitFor();
      await shot(shared ? '5-chat-shared' : '4-chat');
      if (!shared) continue;
      await page.locator('summary[aria-label^="Choose model"]').click();
      await page.getByRole('group', { name: 'Model' }).waitFor();
      await shot('6-chat-choices');
    }
    assert.deepEqual(errors, []);
    await page.close();
  }
} finally { await browser?.close(); await vite.close(); }
console.log('shots in ' + dir);
