'use strict';
// LT3: "Use with Bob". The switch links Bob's runtime to the engines on this PC through the
// app's relay; the panel says what Bob can use and keeps a refusal visible. LT_DUMP_DIR dumps.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { JSDOM } = require('jsdom');

const dom = new JSDOM('<!doctype html><div class="portal"><div id="root"></div></div>', { url: 'http://localhost', pretendToBeVisual: true });
for (const name of ['window', 'document', 'HTMLElement', 'Event', 'MouseEvent', 'HTMLInputElement', 'HTMLSelectElement']) global[name] = dom.window[name];
global.IS_REACT_ACT_ENVIRONMENT = true;
const React = require('react'), { act } = React, { createRoot } = require('react-dom/client');
const { LocalView } = require('../src/portal/LocalView.tsx');
const { linkState } = require('../src/portal/local.ts');

const engine = (over) => ({ id: 'x', kind: 'llamacpp', label: 'x', path: null, version: null, url: null, installed: true, running: false, served: [], loaded: [], detail: null,
  managed: false, started_at: null, pid: null, exit: null, model_path: null, ...over });
const snapshot = {
  scanned_at: '2026-12-01T10:00:00Z', folders: [], tests: [], models: [],
  settings: { model_folders: [], engine_folders: [], custom_servers: [], hidden_folders: [], profiles: {} },
  engines: [
    engine({ id: 'llamacpp-1', label: 'llama.cpp 1.1.0-dev', running: true, managed: true, url: 'http://127.0.0.1:8100', served: ['Qwen3.5-9B-UD-Q4_K_XL'] }),
    engine({ id: 'ollama', kind: 'ollama', label: 'Ollama', url: 'http://127.0.0.1:11434', running: true, served: ['qwen3:4b'] }),
  ],
};
const MODELS = [{ id: 'Qwen3.5-9B-UD-Q4_K_XL', engine: 'llama.cpp 1.1.0-dev' }, { id: 'qwen3:4b', engine: 'Ollama' }];
const off = { enabled: false, running: false, ready: false, url: 'http://127.0.0.1:11500', started_at: null, requests: 0, last_error: null, models: [], default_model: null };

let calls, link, setFails, root;
async function invoke(cmd, args) {
  calls.push({ cmd, args });
  switch (cmd) {
    case 'local_snapshot': return snapshot;
    case 'local_telemetry': return { gpus: [], ram_used_gb: null, ram_total_gb: null, cpu: null, engines: [], at: '' };
    case 'local_link_status': return link;
    case 'local_link_set':
      if (setFails) throw setFails;
      link = args.enabled ? { ...link, enabled: true, running: true, ready: true, started_at: '2026-12-01T10:05:00Z', models: MODELS, default_model: args.model ?? link.default_model }
        : { ...off, default_model: link.default_model };
      return link;
    default: throw new Error('unexpected command ' + cmd);
  }
}
async function flush(fn) { await act(async () => { if (fn) await fn(); await new Promise((r) => setTimeout(r, 0)); }); }
const panel = () => document.querySelector('.link-panel');
const text = (el) => el.textContent;
async function click(el) { await flush(() => el.click()); }
async function choose(select, value) {
  Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, 'value').set.call(select, value);
  await flush(() => select.dispatchEvent(new Event('change', { bubbles: true })));
}
function dump(name) {
  const dir = process.env.LT_DUMP_DIR;
  if (!dir) return;
  fs.mkdirSync(dir, { recursive: true });
  // Form state lives in properties; copy it into attributes so the dump shows it.
  for (const el of document.querySelectorAll('input[type="checkbox"]')) el.toggleAttribute('checked', el.checked);
  for (const el of document.querySelectorAll('option')) el.toggleAttribute('selected', el.selected);
  const copy = document.documentElement.cloneNode(true);
  const style = document.createElement('style');
  style.textContent = ['styles.css', 'portal/portal.css', 'portal/local.css'].map((f) => fs.readFileSync(path.join(__dirname, '../src', f), 'utf8')).join('\n')
    + '\nbody{margin:0;background:var(--canvas)} .portal{display:block!important;height:auto!important;min-height:100vh}';
  copy.querySelector('head').append(style);
  fs.writeFileSync(path.join(dir, name + '.html'), '<!doctype html>\n<meta charset="utf-8">\n' + copy.outerHTML);
}

(async () => {
  // States in words.
  assert.match(linkState(off).text, /^Off/);
  assert.match(linkState({ ...off, enabled: true }).text, /Waiting for Bob’s runtime/);
  assert.match(linkState({ ...off, enabled: true, last_error: 'relay stopped (exit code: 1)' }).text, /Not linked: relay stopped/);
  assert.match(linkState({ ...off, enabled: true, running: true }).text, /no model is running/);
  assert.equal(linkState({ ...off, enabled: true, running: true, models: MODELS, requests: 1 }).text, 'Linked · 2 models available to Bob · 1 request so far');

  calls = []; link = off; setFails = null;
  root = createRoot(document.getElementById('root'));
  await flush(() => root.render(React.createElement(LocalView, { invoke })));
  await flush();
  assert.ok(panel(), 'the panel shows under the engines');
  const box = panel().querySelector('input[type="checkbox"]');
  assert.equal(box.checked, false);
  assert.match(text(panel()), /Off\. Bob uses only the providers in Settings/);
  assert.match(text(panel()), /nothing is opened to your network/);
  assert.equal(panel().querySelector('select'), null, 'no model choice while off');

  // A refusal from Bob's runtime leaves the switch off and says why.
  setFails = "Bob's settings were not saved";
  await click(box);
  assert.match(document.querySelector('.link-panel [role="alert"]').textContent, /not saved/);
  assert.equal(panel().querySelector('input[type="checkbox"]').checked, false);

  // On: linked, the running models are listed, the default can be picked.
  setFails = null;
  await click(panel().querySelector('input[type="checkbox"]'));
  assert.deepEqual(calls.filter((c) => c.cmd === 'local_link_set').at(-1).args, { enabled: true, model: null });
  assert.equal(panel().querySelector('input[type="checkbox"]').checked, true);
  assert.match(text(panel()), /Linked · 2 models available to Bob/);
  assert.equal(panel().querySelector('[role="alert"]'), null, 'the old refusal is cleared');
  const select = panel().querySelector('select');
  assert.deepEqual([...select.options].map((o) => o.value), ['', 'Qwen3.5-9B-UD-Q4_K_XL', 'qwen3:4b']);
  const save = [...panel().querySelectorAll('button')].find((b) => b.textContent === 'Save');
  assert.ok(save.disabled, 'nothing to save yet');
  await choose(select, 'qwen3:4b');
  assert.equal(save.disabled, false);
  await click(save);
  assert.deepEqual(calls.filter((c) => c.cmd === 'local_link_set').at(-1).args, { enabled: true, model: 'qwen3:4b' });
  assert.equal(panel().querySelector('select').value, 'qwen3:4b');
  dump('lt3-local-linked');

  // The chosen model stops: it stays chosen and says so.
  link = { ...link, models: [MODELS[0]] };
  await flush(() => new Promise((r) => setTimeout(r, 5100)));
  assert.match(text(panel()), /Linked · 1 model available/);
  assert.ok([...panel().querySelectorAll('option')].some((o) => o.textContent === 'qwen3:4b (not running)'));

  // Off again: the runtime is unlinked; the default is remembered for next time.
  await click(panel().querySelector('input[type="checkbox"]'));
  assert.deepEqual(calls.filter((c) => c.cmd === 'local_link_set').at(-1).args, { enabled: false, model: 'qwen3:4b' });
  assert.match(text(panel()), /Off\./);
  await flush(() => root.unmount());
  console.log('lt3-ui: ok');
  process.exit(0);
})().catch((e) => { console.error(e); process.exit(1); });
