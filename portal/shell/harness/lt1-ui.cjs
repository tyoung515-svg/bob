'use strict';
// LT1: the Local tab shows engines and models found on this PC, filters them, and saves
// folder / server settings only through local_settings_save.
// LT_DUMP_DIR=<dir> writes a styled page dump; LT_SNAPSHOT=<file> renders a real snapshot
// (the output of `cargo test --lib this_pc -- --ignored --nocapture`) into that dump.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { JSDOM } = require('jsdom');

const dom = new JSDOM('<!doctype html><div class="portal"><div id="root"></div></div>', { url: 'http://localhost', pretendToBeVisual: true });
for (const name of ['window', 'document', 'HTMLElement', 'Event', 'MouseEvent', 'HTMLInputElement', 'HTMLSelectElement']) global[name] = dom.window[name];
global.IS_REACT_ACT_ENVIRONMENT = true;
const React = require('react'), { act } = React, { createRoot } = require('react-dom/client');
const { LocalView } = require('../src/portal/LocalView.tsx');
const { filterModels, formatBytes, formatContext, shortFolder } = require('../src/portal/local.ts');

const engine = (over) => ({ id: 'x', kind: 'llamacpp', label: 'x', path: null, version: null, url: null, installed: true, running: false, served: [], loaded: [], detail: null, ...over });
const model = (over) => ({ id: over.name, name: 'm', file: `${over.name}.gguf`, folder: 'C:\\models', source: 'gguf', size_bytes: 1e9, parts: 1, missing_parts: false,
  quant: 'Q4_K_M', architecture: 'qwen3', size_label: null, title: null, context_length: 32768, projector: false, role: 'chat', error: null,
  runs_in: [{ engine: 'llamacpp-1', served_as: null }], loaded_in: [], ...over });
function fixture() {
  return {
    scanned_at: '2026-12-01T10:00:00Z',
    settings: { model_folders: ['D:\\gguf'], engine_folders: [], custom_servers: [], hidden_folders: [] },
    folders: [
      { path: 'C:\\dev\\models', source: 'lmstudio', exists: true, hidden: false },
      { path: 'C:\\Users\\T\\.cache\\huggingface\\hub', source: 'huggingface', exists: true, hidden: false },
      { path: 'D:\\gguf', source: 'owner', exists: false, hidden: false },
    ],
    engines: [
      engine({ id: 'ollama', kind: 'ollama', label: 'Ollama', path: 'C:\\Ollama\\ollama.exe', url: 'http://127.0.0.1:11434', running: true, version: '0.13.1', served: ['qwen3:4b'], loaded: ['qwen3:4b'] }),
      engine({ id: 'lmstudio', kind: 'lmstudio', label: 'LM Studio', installed: false, url: 'http://127.0.0.1:1234' }),
      engine({ id: 'llamacpp-1', label: 'llama.cpp b9509', version: 'b9509', path: 'C:\\dev\\tools\\llama.cpp-b9509\\llama-server.exe' }),
    ],
    models: [
      model({ name: 'Qwen3.6-35B-A3B-UD-IQ2_M', quant: 'UD-IQ2_M', size_bytes: 11.9e9, context_length: 262144, architecture: 'qwen35moe', size_label: '35B-A3B' }),
      model({ name: 'gemma-4-12b-it-UD-Q5_K_XL', quant: 'UD-Q5_K_XL', size_bytes: 8.6e9, architecture: 'gemma4' }),
      model({ id: 'ollama:qwen3:4b', name: 'qwen3:4b', file: null, source: 'ollama', size_bytes: 2.5e9, runs_in: [{ engine: 'ollama', served_as: 'qwen3:4b' }], loaded_in: ['ollama'] }),
      model({ name: 'Qwen3-Embedding-4B-Q8_0', role: 'embedding' }),
      model({ name: 'mmproj-F16', role: 'projector', projector: true, runs_in: [] }),
      model({ name: 'big-Q4_K_M', parts: 3, missing_parts: true, runs_in: [] }),
      model({ name: 'broken', error: 'not a GGUF file', runs_in: [] }),
    ],
  };
}

let calls, snap, failNext, picked, root;
async function invoke(cmd, args) {
  calls.push({ cmd, args });
  if (cmd === 'local_snapshot') { if (failNext) { failNext = false; throw 'APPDATA is not set'; } return snap; }
  if (cmd === 'ide_pick_folder') return picked;
  if (cmd === 'local_telemetry') return { gpus: [], ram_used_gb: 18.6, ram_total_gb: 66.2, cpu: 3, engines: [], at: '2026-12-01T10:00:00Z' };
  if (cmd === 'local_benches') return { folder: 'C:/bob/benches', files: [], results: [] };
  if (cmd === 'local_link_status') return { enabled: false, running: false, ready: false, url: '', started_at: null, requests: 0, last_error: null, models: [], default_model: null };
  if (cmd === 'local_settings_save') { snap = { ...snap, settings: args.settings }; return snap; }
  throw new Error('unexpected command ' + cmd);
}
async function flush(fn) { await act(async () => { if (fn) await fn(); await new Promise((r) => setTimeout(r, 0)); }); }
const all = (sel) => [...document.querySelectorAll(sel)];
const button = (text) => all('button').find((b) => b.textContent.trim().startsWith(text));
const rows = () => all('.model-table tbody tr').map((tr) => tr.querySelector('.model-name').firstChild.textContent);
const text = () => document.body.textContent;
async function setValue(el, value) {
  const proto = el.tagName === 'SELECT' ? HTMLSelectElement.prototype : HTMLInputElement.prototype;
  Object.getOwnPropertyDescriptor(proto, 'value').set.call(el, value);
  await flush(() => el.dispatchEvent(new Event(el.tagName === 'SELECT' ? 'change' : 'input', { bubbles: true })));
}
async function mount(s) {
  calls = []; snap = s; failNext = false; picked = null;
  root = createRoot(document.getElementById('root'));
  await flush(() => root.render(React.createElement(LocalView, { invoke })));
}

function dump(name) {
  const dir = process.env.LT_DUMP_DIR;
  if (!dir) return;
  fs.mkdirSync(dir, { recursive: true });
  const copy = document.documentElement.cloneNode(true);
  const style = document.createElement('style');
  style.textContent = ['styles.css', 'portal/portal.css', 'portal/local.css'].map((f) => fs.readFileSync(path.join(__dirname, '../src', f), 'utf8')).join('\n')
    + '\nbody{margin:0;background:var(--canvas)} .portal{display:block!important;height:auto!important;min-height:100vh}';
  copy.querySelector('head').append(style);
  for (const d of copy.querySelectorAll('details')) d.setAttribute('open', '');
  fs.writeFileSync(path.join(dir, name + '.html'), '<!doctype html>\n<meta charset="utf-8">\n' + copy.outerHTML);
}

(async () => {
  // Helpers
  assert.equal(formatBytes(11.9e9), '11.9 GB'); assert.equal(formatBytes(4e8), '400 MB'); assert.equal(formatBytes(1.2e11), '120 GB');
  assert.equal(formatContext(262144), '256K'); assert.equal(formatContext(1048576), '1M'); assert.equal(formatContext(null), '');
  assert.equal(shortFolder('C:\\Users\\T\\.cache\\huggingface\\hub\\models--unsloth--Qwen3.6-35B-GGUF\\snapshots\\5bc3'), 'HF unsloth/Qwen3.6-35B-GGUF');
  assert.equal(shortFolder('C:\\dev\\models\\Qwen\\Qwen3.5-9B-GGUF'), 'Qwen\\Qwen3.5-9B-GGUF');
  assert.deepEqual(filterModels(fixture().models, 'chat', 'qwen iq2').map((m) => m.name), ['Qwen3.6-35B-A3B-UD-IQ2_M']);

  await mount(fixture());
  assert.deepEqual(calls.map((c) => c.cmd).filter((c) => c !== 'local_telemetry').sort(), ['local_benches', 'local_engine_install_status', 'local_link_status', 'local_snapshot'], 'opening the tab only reads');
  // Engines: running with what is loaded, not installed, stopped.
  const cards = all('.engine-card');
  assert.deepEqual(cards.map((c) => c.className.split(' ')[1]), ['on', 'missing', 'off']);
  assert.match(cards[0].textContent, /Running · 1 loaded · 127\.0\.0\.1:11434/);
  assert.match(cards[0].textContent, /Loaded: qwen3:4b/);
  assert.match(cards[1].textContent, /Not installed/);
  assert.match(cards[2].textContent, /llama\.cpp b9509/); assert.match(cards[2].textContent, /Stopped/);

  // Models: chat by default, with counts per role; helpers are one click away.
  assert.deepEqual(rows(), ['Qwen3.6-35B-A3B-UD-IQ2_M', 'gemma-4-12b-it-UD-Q5_K_XL', 'qwen3:4b', 'big-Q4_K_M', 'broken']);
  assert.match(button('Chat').textContent, /5$/); assert.match(button('Embedding').textContent, /1$/);
  assert.match(text(), /7 on disk/);
  assert.ok(all('.model-table tr.loaded').length === 1, 'the loaded model stands out');
  assert.match(text(), /Some parts of this split model are missing/);
  assert.match(text(), /Cannot read this file: not a GGUF file/);
  await flush(() => button('Vision projector').click());
  assert.deepEqual(rows(), ['mmproj-F16']); assert.match(text(), /used with its model/);
  await flush(() => button('All').click());
  assert.equal(rows().length, 7);

  // Search, sort, and "models this engine can run".
  await setValue(document.querySelector('input[type="search"]'), 'gemma');
  assert.deepEqual(rows(), ['gemma-4-12b-it-UD-Q5_K_XL']);
  await setValue(document.querySelector('input[type="search"]'), '');
  await setValue(document.querySelector('select[aria-label="Sort"]'), 'size');
  assert.equal(rows()[0], 'Qwen3.6-35B-A3B-UD-IQ2_M'); assert.equal(rows()[1], 'gemma-4-12b-it-UD-Q5_K_XL');
  await flush(() => cards[0].querySelector('.engine-actions button').click());
  assert.deepEqual(rows(), ['qwen3:4b']); assert.match(text(), /Showing models Ollama can run/);
  await flush(() => button('Show all').click());
  assert.equal(rows().length, 7);

  // Folders: add through the desktop chooser; defaults can be skipped, owner folders removed.
  picked = 'E:\\more-models';
  await flush(() => button('Add model folder').click());
  let save = calls.filter((c) => c.cmd === 'local_settings_save').at(-1);
  assert.deepEqual(save.args.settings.model_folders, ['D:\\gguf', 'E:\\more-models']);
  const lmRow = all('.folder-list li').find((li) => li.textContent.includes('C:\\dev\\models'));
  await flush(() => [...lmRow.querySelectorAll('button')].find((b) => b.textContent.includes('scan')).click());
  save = calls.filter((c) => c.cmd === 'local_settings_save').at(-1);
  assert.deepEqual(save.args.settings.hidden_folders, ['C:\\dev\\models']);
  assert.match(text(), /not found/, 'a missing owner folder says so');
  picked = null;
  const before = calls.length;
  await flush(() => button('Add engine folder').click());
  assert.equal(calls.slice(before).filter((c) => c.cmd === 'local_settings_save').length, 0, 'cancelling the chooser saves nothing');

  // Other servers: only addresses on this PC can be added.
  const addr = document.querySelector('input[aria-label="Server address"]');
  await setValue(addr, 'http://192.168.1.20:8000');
  assert.ok(button('Add server').disabled);
  await setValue(document.querySelector('input[aria-label="Server name"]'), 'vLLM');
  await setValue(addr, 'http://127.0.0.1:8000');
  assert.ok(!button('Add server').disabled);
  await flush(() => button('Add server').click());
  save = calls.filter((c) => c.cmd === 'local_settings_save').at(-1);
  assert.deepEqual(save.args.settings.custom_servers, [{ name: 'vLLM', url: 'http://127.0.0.1:8000' }]);
  dump('lt1-local-fixture');
  await flush(() => root.unmount());

  // A failed scan says why and can be retried.
  calls = []; snap = fixture(); failNext = true;
  root = createRoot(document.getElementById('root'));
  await flush(() => root.render(React.createElement(LocalView, { invoke })));
  assert.match(document.querySelector('[role="alert"]').textContent, /APPDATA is not set/);
  await flush(() => button('Rescan').click());
  assert.equal(document.querySelector('[role="alert"]'), null);
  assert.equal(all('.engine-card').length, 3);
  await flush(() => root.unmount());

  if (process.env.LT_SNAPSHOT) {
    const raw = fs.readFileSync(process.env.LT_SNAPSHOT, 'utf8');
    await mount(JSON.parse(raw.slice(raw.indexOf('{'), raw.lastIndexOf('}') + 1)));
    dump('lt1-local-this-pc');
    await flush(() => root.unmount());
  }
  console.log('lt1-ui: ok');
})().catch((e) => { console.error(e); process.exit(1); });
