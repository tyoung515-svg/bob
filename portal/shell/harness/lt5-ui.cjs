'use strict';
// LT5 (app): "Add an engine". BoB installs llama.cpp (newest build, the flavour this PC should
// use pre-selected, progress, cancel, a refusal kept visible) and opens the Ollama / LM Studio
// download pages. LT_DUMP_DIR=<dir> writes a styled page dump.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { JSDOM } = require('jsdom');

const dom = new JSDOM('<!doctype html><div class="portal"><div id="root"></div></div>', { url: 'http://localhost', pretendToBeVisual: true });
for (const name of ['window', 'document', 'HTMLElement', 'HTMLDetailsElement', 'Event', 'MouseEvent', 'HTMLInputElement', 'HTMLSelectElement']) global[name] = dom.window[name];
global.IS_REACT_ACT_ENVIRONMENT = true;
const React = require('react'), { act } = React, { createRoot } = require('react-dom/client');
const { LocalView } = require('../src/portal/LocalView.tsx');
const { progressText, percent, busy } = require('../src/portal/install.ts');

const engine = (over) => ({ id: 'x', kind: 'llamacpp', label: 'x', path: null, version: null, url: null, installed: true, running: false, served: [], loaded: [], detail: null,
  managed: false, started_at: null, pid: null, exit: null, model_path: null, ...over });
const snapshot = () => ({
  scanned_at: '2026-12-01T10:00:00Z', folders: [], tests: [], models: [],
  settings: { model_folders: [], engine_folders: [], custom_servers: [], hidden_folders: [], profiles: {} },
  engines: [
    engine({ id: 'ollama', kind: 'ollama', label: 'Ollama', installed: true, url: 'http://127.0.0.1:11434' }),
    engine({ id: 'lmstudio', kind: 'lmstudio', label: 'LM Studio', installed: false }),
  ],
});
const MB = 1e6;
const offer = { tag: 'b12900', published_at: '2026-12-01T14:18:39Z', recommended: 'cuda-13.5', installed: [],
  flavours: [
    { id: 'cuda-13.5', label: 'NVIDIA CUDA 13.5', size: 660 * MB, assets: [] },
    { id: 'cuda-12.4', label: 'NVIDIA CUDA 12.4', size: 766 * MB, assets: [] },
    { id: 'vulkan', label: 'Vulkan (AMD, Intel, NVIDIA)', size: 40 * MB, assets: [] },
    { id: 'cpu', label: 'CPU only', size: 25 * MB, assets: [] },
  ] };
const progress = (over) => ({ tag: 'b12900', flavour: 'cuda-13.5', stage: 'downloading', file: 'llama-b12900-bin-win-cuda-13.5-x64.zip', done_bytes: 0,
  total_bytes: 660 * MB, path: null, error: null, ...over });

let calls, status, steps, installFails, root;
async function invoke(cmd, args) {
  calls.push({ cmd, args });
  switch (cmd) {
    case 'local_snapshot': return snapshot();
    case 'local_telemetry': return { gpus: [], ram_used_gb: null, ram_total_gb: null, cpu: null, engines: [], at: '' };
    case 'local_link_status': return { enabled: false, running: false, ready: false, url: '', started_at: null, requests: 0, last_error: null, models: [], default_model: null };
    case 'local_benches': return { folder: 'C:/b', files: [], results: [] };
    case 'local_engine_offer': return offer;
    case 'local_engine_install': if (installFails) throw installFails; status = steps.shift(); return status;
    case 'local_engine_install_status': if (status && steps.length && status.stage !== 'cancelled') status = steps.shift(); return status;
    case 'local_engine_install_cancel': steps = []; status = { ...status, stage: 'cancelled' }; return status;
    case 'local_engine_download_page': return null;
    default: throw new Error('unexpected command ' + cmd);
  }
}
async function flush(fn) { await act(async () => { if (fn) await fn(); await new Promise((r) => setTimeout(r, 0)); }); }
const wait = (ms) => flush(() => new Promise((r) => setTimeout(r, ms)));
const panel = () => document.querySelector('.engine-setup');
const card = (title) => [...panel().querySelectorAll('.setup-card')].find((c) => c.querySelector('h4').textContent === title);
const button = (t, el = panel()) => [...el.querySelectorAll('button')].find((b) => b.textContent.trim().startsWith(t));
async function choose(select, value) {
  Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, 'value').set.call(select, value);
  await flush(() => select.dispatchEvent(new Event('change', { bubbles: true })));
}
async function openPanel() {
  panel().open = true;
  await flush(() => panel().dispatchEvent(new Event('toggle')));
  await flush();
}
function dump(name) {
  const dir = process.env.LT_DUMP_DIR;
  if (!dir) return;
  fs.mkdirSync(dir, { recursive: true });
  for (const el of document.querySelectorAll('option')) el.toggleAttribute('selected', el.selected);
  const copy = document.documentElement.cloneNode(true);
  const style = document.createElement('style');
  style.textContent = ['styles.css', 'portal/portal.css', 'portal/local.css'].map((f) => fs.readFileSync(path.join(__dirname, '../src', f), 'utf8')).join('\n')
    + '\nbody{margin:0;background:var(--canvas)} .portal{display:block!important;height:auto!important;min-height:100vh}';
  copy.querySelector('head').append(style);
  fs.writeFileSync(path.join(dir, name + '.html'), '<!doctype html>\n<meta charset="utf-8">\n' + copy.outerHTML);
}

(async () => {
  // Words.
  assert.equal(progressText(progress({ done_bytes: 330 * MB })), 'Downloading llama-b12900-bin-win-cuda-13.5-x64.zip · 330 MB of 660 MB');
  assert.equal(percent(progress({ done_bytes: 330 * MB })), 50);
  assert.match(progressText(progress({ stage: 'checking' })), /against GitHub's published digest/);
  assert.match(progressText(progress({ stage: 'failed', error: 'does not match the digest' })), /^Not installed: does not match/);
  assert.equal(progressText(progress({ stage: 'cancelled' })), 'Cancelled. Nothing was installed.');
  assert.equal(busy(progress({ stage: 'unpacking' })), true);
  assert.equal(busy(progress({ stage: 'done' })), false);

  calls = []; status = null; steps = []; installFails = null;
  root = createRoot(document.getElementById('root'));
  await flush(() => root.render(React.createElement(LocalView, { invoke })));
  await flush();
  assert.ok(panel(), 'the panel is under the engines');
  assert.equal(calls.some((c) => c.cmd === 'local_engine_offer'), false, 'GitHub is asked only when the owner opens the panel');

  await openPanel();
  assert.ok(calls.some((c) => c.cmd === 'local_engine_offer'));
  const llama = card('llama.cpp');
  assert.match(llama.textContent, /Newest build b12900/);
  const select = llama.querySelector('select');
  assert.equal(select.value, 'cuda-13.5', 'the build this PC should use is chosen');
  assert.match([...select.options].find((o) => o.value === 'cuda-13.5').textContent, /recommended for this PC/);
  assert.match(button('Install', llama).textContent, /Install 660 MB/);
  assert.match(card('Ollama').textContent, /Installed/);
  assert.ok(button('Open the download page', card('LM Studio')));
  await flush(() => button('Open the download page', card('LM Studio')).click());
  assert.deepEqual(calls.filter((c) => c.cmd === 'local_engine_download_page').at(-1).args, { kind: 'lmstudio' });

  // A refusal shows; nothing is in progress.
  installFails = 'llama.cpp b12900 is no longer the newest build (b12901 is); look again';
  await flush(() => button('Install', llama).click());
  assert.match(panel().querySelector('[role="alert"]').textContent, /no longer the newest build/);
  installFails = null;

  // Install: progress while it runs, then the engine list is read again.
  await choose(select, 'vulkan');
  steps = [progress({ flavour: 'vulkan', total_bytes: 40 * MB, done_bytes: 10 * MB }), progress({ flavour: 'vulkan', total_bytes: 40 * MB, done_bytes: 40 * MB, stage: 'checking' }),
    progress({ flavour: 'vulkan', stage: 'unpacking', total_bytes: 40 * MB, done_bytes: 40 * MB }),
    progress({ flavour: 'vulkan', stage: 'done', total_bytes: 40 * MB, done_bytes: 40 * MB, path: 'C:/x/BoB/engines/llama.cpp-b12900-vulkan' })];
  await flush(() => button('Install', card('llama.cpp')).click());
  assert.deepEqual(calls.filter((c) => c.cmd === 'local_engine_install').at(-1).args, { tag: 'b12900', flavour: 'vulkan' });
  assert.match(panel().querySelector('.install-progress').textContent, /10 MB of 40 MB/);
  assert.ok(button('Cancel', card('llama.cpp')), 'a running install can be cancelled');
  assert.ok(card('llama.cpp').querySelector('select').disabled);
  dump('lt5-local-installing');
  const scansBefore = calls.filter((c) => c.cmd === 'local_snapshot').length;
  await wait(2400);
  assert.match(panel().querySelector('.install-progress').textContent, /Installed llama\.cpp b12900 \(vulkan\)/);
  assert.equal(calls.filter((c) => c.cmd === 'local_snapshot').length, scansBefore + 1, 'the engine list is read again once');

  // Cancel.
  steps = [progress({ done_bytes: 5 * MB }), progress({ done_bytes: 50 * MB })];
  await choose(card('llama.cpp').querySelector('select'), 'cuda-13.5');
  await flush(() => button('Install', card('llama.cpp')).click());
  await flush(() => button('Cancel', card('llama.cpp')).click());
  assert.match(panel().querySelector('.install-progress').textContent, /Cancelled\. Nothing was installed\./);
  await flush(() => root.unmount());

  // An install still running when the tab opens again is shown, panel open.
  calls = []; status = progress({ done_bytes: 200 * MB }); steps = [progress({ done_bytes: 220 * MB })];
  root = createRoot(document.getElementById('root'));
  await flush(() => root.render(React.createElement(LocalView, { invoke })));
  await flush();
  assert.equal(panel().open, true);
  assert.match(panel().querySelector('.install-progress').textContent, /of 660 MB/);
  await flush(() => root.unmount());
  console.log('lt5-ui: ok');
  process.exit(0);
})().catch((e) => { console.error(e && e.message ? e.message : e); process.exit(1); });
