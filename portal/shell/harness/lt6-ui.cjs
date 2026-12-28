'use strict';
// LT6-B: the llama-server settings with their own fields, and model cards with the sampling
// settings they suggest. LT_DUMP_DIR=<dir> writes styled page dumps.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { JSDOM } = require('jsdom');

const dom = new JSDOM('<!doctype html><div class="portal"><div id="root"></div></div>', { url: 'http://localhost', pretendToBeVisual: true });
for (const name of ['window', 'document', 'HTMLElement', 'Event', 'MouseEvent', 'HTMLInputElement', 'HTMLSelectElement']) global[name] = dom.window[name];
global.IS_REACT_ACT_ENVIRONMENT = true;
const React = require('react'), { act } = React, { createRoot } = require('react-dom/client');
const { LocalView } = require('../src/portal/LocalView.tsx');
const { defaultProfile, joinArgs, splitArgs, suggestedLine, withSuggested, withoutSampling } = require('../src/portal/local.ts');

const HF = 'C:\\hf\\models--unsloth--Qwen3.5-9B-GGUF\\snapshots\\38';
const QWEN = HF + '\\Qwen3.5-9B-UD-Q4_K_XL.gguf';
const engine = (over) => ({ id: 'x', kind: 'llamacpp', label: 'x', path: null, version: null, url: null, installed: true, running: false, served: [], loaded: [], detail: null,
  managed: false, started_at: null, pid: null, exit: null, model_path: null, ...over });
const model = (over) => ({ id: over.name, name: 'm', file: null, folder: HF, source: 'gguf', size_bytes: 6e9, parts: 1, missing_parts: false, quant: 'UD-Q4_K_XL',
  architecture: 'qwen35', size_label: '9B', title: null, context_length: 262144, projector: false, role: 'chat', error: null,
  runs_in: [{ engine: 'llamacpp-1', served_as: null }], loaded_in: [], ...over });
const snapshot = () => ({
  scanned_at: '2026-12-02T10:00:00Z', folders: [], tests: [],
  settings: { model_folders: [], engine_folders: [], custom_servers: [], hidden_folders: [], profiles: {} },
  engines: [engine({ id: 'llamacpp-1', label: 'llama.cpp b9509', version: 'b9509', path: 'C:\\llama\\llama-server.exe' })],
  models: [model({ id: QWEN, name: 'Qwen3.5-9B-UD-Q4_K_XL' }), model({ id: 'C:\\m\\other.gguf', name: 'Other-8B', folder: 'C:\\m' })],
});
const SUGGESTED = { temp: 1.0, top_p: 0.95, top_k: 20, min_p: 0.0, repeat_penalty: 1.0, presence_penalty: 1.5 };
const qwenCard = () => ({
  repo: 'unsloth/Qwen3.5-9B-GGUF', url: 'https://huggingface.co/unsloth/Qwen3.5-9B-GGUF', source: 'huggingface',
  text: '# Qwen3.5-9B\n\nThinking mode: `temperature=1.0, top_p=0.95, top_k=20`.\n\n```\nllama-server -m x.gguf --jinja\n```',
  license: 'apache-2.0', base_model: 'Qwen/Qwen3.5-9B', suggested: SUGGESTED, suggested_from: null, note: null,
});

let calls, snap, cardReply, root, opendeck;
async function invoke(cmd, args) {
  calls.push({ cmd, args });
  switch (cmd) {
    case 'local_snapshot': return snap;
    case 'local_telemetry': return { gpus: [], ram_used_gb: 1, ram_total_gb: 64, cpu: 1, engines: [], at: '2026-12-02T10:00:01Z' };
    case 'local_benches': return { folder: 'C:/bob/benches', files: [], results: [] };
    case 'local_engine_install_status': return { state: 'idle' };
    case 'local_link_status': return { enabled: false, running: false, ready: false, url: '', started_at: null, requests: 0, last_error: null, models: [], default_model: null };
    case 'local_model_card': return cardReply(args);
    case 'local_model_page': return null;
    case 'local_engine_start': return snap;
    case 'local_engine_logs': return { managed: true, exit: null, lines: [] };
    case 'local_opendeck_scan': return opendeck;
    case 'local_settings_save': snap = { ...snap, settings: args.settings }; return snap;
    case 'local_engine_stop': return snap;
    default: throw new Error('unexpected command ' + cmd);
  }
}
async function flush(fn) { await act(async () => { if (fn) await fn(); await new Promise((r) => setTimeout(r, 0)); }); }
const all = (sel, el = document) => [...el.querySelectorAll(sel)];
const button = (text, el = document) => all('button', el).find((b) => b.textContent.trim().startsWith(text));
const row = (name) => all('.model-table tbody tr').find((tr) => tr.querySelector('.model-name').firstChild.textContent === name);
const labelled = (text, el) => all('label', el).find((l) => l.firstChild && l.firstChild.textContent.trim() === text);
const text = (el = document.body) => el.textContent;
async function setValue(el, value) {
  const proto = el.tagName === 'SELECT' ? HTMLSelectElement.prototype : HTMLInputElement.prototype;
  Object.getOwnPropertyDescriptor(proto, 'value').set.call(el, value);
  await flush(() => el.dispatchEvent(new Event(el.tagName === 'SELECT' ? 'change' : 'input', { bubbles: true })));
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
  // Helpers: sampling belongs to a model, speed settings carry over.
  const m = snapshot().models[0];
  const prev = { model: 'C:\\m\\other.gguf', ctx: 8192, ngl: 999, port: 0, extra: '', mmproj: null, opts: { flash_attn: 'on', cache_k: 'q8_0', temp: 0.2 } };
  assert.deepEqual(defaultProfile(m, prev).opts, { flash_attn: 'on', cache_k: 'q8_0' }, 'speed settings carry over, sampling does not');
  assert.deepEqual(withoutSampling({ temp: 1, threads: 8 }), { threads: 8 });
  assert.deepEqual(withSuggested({ threads: 8, temp: 0.1 }, { temp: 0.6, top_k: 20 }), { threads: 8, temp: 0.6, top_k: 20 });
  assert.equal(suggestedLine(SUGGESTED), 'temperature 1 · top-p 0.95 · top-k 20 · min-p 0 · repeat penalty 1 · presence penalty 1.5');
  assert.equal(suggestedLine({}), '');

  calls = []; snap = snapshot(); cardReply = () => qwenCard();
  root = createRoot(document.getElementById('root'));
  await flush(() => root.render(React.createElement(LocalView, { invoke })));
  await flush();
  assert.ok(!calls.some((c) => c.cmd === 'local_model_card'), 'cards are read only when asked for');

  // A card from the model table: repository, licence, base, suggested settings, the README.
  await flush(() => button('Card', row('Qwen3.5-9B-UD-Q4_K_XL')).click());
  await flush();
  const panel = document.querySelector('.model-card');
  assert.ok(panel);
  assert.deepEqual(calls.find((c) => c.cmd === 'local_model_card').args, { model: QWEN, refresh: false });
  assert.match(text(panel), /unsloth\/Qwen3\.5-9B-GGUF · licence apache-2\.0 · base Qwen\/Qwen3\.5-9B · from huggingface\.co/);
  assert.match(text(panel), /The card suggests: temperature 1 · top-p 0\.95/);
  assert.equal(button('Use these settings', panel), undefined, 'outside the launch form there is nothing to apply to');
  assert.ok(panel.querySelector('.card-text h1, .card-text h2, .card-text h3'), 'the README renders as Markdown');
  assert.ok(panel.querySelector('.code-block'));
  await flush(() => button('Open on Hugging Face', panel).click());
  assert.deepEqual(calls.at(-1), { cmd: 'local_model_page', args: { repo: 'unsloth/Qwen3.5-9B-GGUF' } });
  await flush(() => button('Fetch again', panel).click());
  assert.deepEqual(calls.filter((c) => c.cmd === 'local_model_card').at(-1).args, { model: QWEN, refresh: true });
  dump('lt6-model-card');
  await flush(() => button('Close', panel).click());
  assert.equal(document.querySelector('.model-card'), null);

  // A model without a known repository says so; an error is shown, not thrown.
  cardReply = () => ({ repo: null, url: null, source: null, text: '', license: null, base_model: null, suggested: {}, suggested_from: null,
    note: 'BoB cannot tell which Hugging Face repository this file came from.' });
  await flush(() => button('Card', row('Other-8B')).click());
  await flush();
  assert.match(text(document.querySelector('.model-card')), /cannot tell which Hugging Face repository/);
  assert.equal(button('Open on Hugging Face', document.querySelector('.model-card')), undefined);
  cardReply = () => { throw 'could not fetch the card for x/y: timed out'; };
  await flush(() => button('Fetch again', document.querySelector('.model-card')).click());
  assert.match(document.querySelector('.model-card [role="alert"]').textContent, /timed out/);
  await flush(() => button('Close', document.querySelector('.model-card')).click());

  // The launch form: more settings, the card's suggestions in one click, all sent to the engine.
  cardReply = () => qwenCard();
  await flush(() => button('Start', row('Qwen3.5-9B-UD-Q4_K_XL')).click());
  const form = document.querySelector('.launch-panel');
  assert.ok(form.querySelector('details.launch-more'));
  const more = form.querySelector('.launch-more');
  await setValue(labelled('Flash attention', more).querySelector('select'), 'on');
  await setValue(labelled('KV cache (K)', more).querySelector('select'), 'q8_0');
  await setValue(labelled('KV cache (V)', more).querySelector('select'), 'q8_0');
  await setValue(labelled('MoE layers on CPU', more).querySelector('input'), '12');
  await setValue(labelled('Thinking budget', more).querySelector('input'), '0');
  const jinja = all('label.check', more).find((l) => /chat template/.test(l.textContent)).querySelector('input');
  assert.equal(jinja.checked, true, 'the chat template is on unless turned off');
  await flush(() => button('Model card and suggested settings', form).click());
  await flush();
  const inForm = form.querySelector('.model-card');
  assert.ok(inForm);
  await flush(() => button('Use these settings', inForm).click());
  assert.equal(labelled('Temperature', more).querySelector('input').value, '1');
  assert.equal(labelled('Top-k', more).querySelector('input').value, '20');
  await setValue(labelled('Top-p', more).querySelector('input'), '');
  assert.ok(form.checkValidity());
  dump('lt6-launch-settings');
  await flush(() => button('Start', form).click());
  const start = calls.filter((c) => c.cmd === 'local_engine_start').at(-1);
  assert.deepEqual(start.args.profile.opts, { flash_attn: 'on', cache_k: 'q8_0', cache_v: 'q8_0', n_cpu_moe: 12, reasoning_budget: 0,
    temp: 1, top_p: null, top_k: 20, min_p: 0, repeat_penalty: 1, presence_penalty: 1.5 }, 'a cleared field goes back to the default');
  await flush(() => root.unmount());

  // LT6-C: linked engines.
  assert.deepEqual(splitArgs('serve.py --config "C:\\my dir\\c.json"  --port 8096'), ['serve.py', '--config', 'C:\\my dir\\c.json', '--port', '8096']);
  assert.deepEqual(splitArgs('a "" b'), ['a', '', 'b']);
  assert.equal(joinArgs(['serve.py', 'C:\\my dir\\c.json', '']), 'serve.py "C:\\my dir\\c.json" ""');
  const OTHER = { name: 'OtherEngine', exe: 'C:\\Users\\o\\AppData\\Local\\OtherEngine\\terminal\\current\\python\\python.exe', args: ['otherengine.py', 'launch', '--preset', 'P', '--yes', '--no-tui'],
    cwd: 'C:\\Users\\o\\AppData\\Local\\OtherEngine', port: 8090, health: '/health', env: { PYTHONUTF8: '1' }, env_remove: ['PYTHONHOME'], stop_args: ['otherengine.py', 'launch', '--stop', '--preset', 'P'], source: 'OpenDeck: local.otherengine.toggle' };
  opendeck = [
    { plugin: 'local.otherengine.toggle', engine: OTHER, note: null, linked: false, exists: true },
    { plugin: 'local.llamaswap.toggle', engine: { ...OTHER, name: 'llama-swap', exe: 'C:\\x\\llama-swap.exe', stop_args: null }, note: 'BoB finds this engine by itself', linked: false, exists: true },
    { plugin: 'local.broken.toggle', engine: null, note: 'its program is not a fixed path', linked: false, exists: false },
  ];
  calls = []; snap = snapshot();
  root = createRoot(document.getElementById('root'));
  await flush(() => root.render(React.createElement(LocalView, { invoke })));
  await flush();
  const linkedBox = () => document.querySelector('.linked-engines');
  assert.match(text(linkedBox()), /can be linked/);
  assert.ok(!calls.some((c) => c.cmd === 'local_opendeck_scan'), 'OpenDeck is read only when asked');
  await flush(() => button('Import from OpenDeck', linkedBox()).click());
  const list = document.querySelector('.import-list');
  assert.match(text(list), /OtherEngine · 127\.0\.0\.1:8090 · has its own stop command/);
  assert.match(text(list), /BoB finds this engine by itself/);
  assert.match(text(list), /its program is not a fixed path/);
  assert.equal(all('button', list).filter((b) => b.textContent === 'Link').length, 1, 'only the usable one can be linked');
  await flush(() => button('Link', list).click());
  const saved = calls.filter((c) => c.cmd === 'local_settings_save').at(-1).args.settings;
  assert.deepEqual(saved.linked_engines, [OTHER]);
  assert.match(text(linkedBox()), /OtherEngine · 127\.0\.0\.1:8090 · OpenDeck: local\.otherengine\.toggle/);
  assert.match(text(document.querySelector('.import-list')), /OtherEngine.*linked/, 'the list says so right away');
  assert.equal(button('Link', document.querySelector('.import-list')), undefined);
  dump('lt6-import');
  await flush(() => button('Done', document.querySelector('.import-list')).click());

  // By hand: name, program, arguments with quotes, port.
  await flush(() => button('Link an engine', linkedBox()).click());
  const lf = document.querySelector('.linked-form');
  const input = (label) => labelled(label, lf).querySelector('input');
  assert.equal(button('Link', lf).disabled, true);
  await setValue(input('Name'), 'ThirdEngine');
  await setValue(input('Program'), 'C:\\a\\bin\\server.exe');
  await setValue(input('Arguments'), 'serve --config "C:\\a\\my config.json"');
  await setValue(input('Port'), '8095');
  assert.equal(button('Link', lf).disabled, false);
  await flush(() => button('Link', lf).click());
  const added = calls.filter((c) => c.cmd === 'local_settings_save').at(-1).args.settings.linked_engines.find((l) => l.name === 'ThirdEngine');
  assert.deepEqual(added, { env: {}, env_remove: [], stop_args: null, source: null, name: 'ThirdEngine', exe: 'C:\\a\\bin\\server.exe',
    args: ['serve', '--config', 'C:\\a\\my config.json'], cwd: null, port: 8095, health: '/health' });
  // Edit keeps what the form does not show (environment, stop command).
  const otherRow = all('.linked-engines li').find((li) => /OtherEngine/.test(li.textContent));
  await flush(() => button('Edit', otherRow).click());
  await setValue(labelled('Port', document.querySelector('.linked-form')).querySelector('input'), '8091');
  await flush(() => button('Save', document.querySelector('.linked-form')).click());
  const edited = calls.filter((c) => c.cmd === 'local_settings_save').at(-1).args.settings.linked_engines.find((l) => l.name === 'OtherEngine');
  assert.deepEqual(edited, { ...OTHER, port: 8091 });

  // A linked engine running outside BoB can be stopped from its card.
  snap = { ...snap, engines: [...snap.engines, engine({ id: 'linked-otherengine', kind: 'linked', label: 'OtherEngine', path: OTHER.exe, url: 'http://127.0.0.1:8091', running: true, served: ['otherengine-model'], loaded: ['otherengine-model'], detail: OTHER.source })] };
  await flush(() => button('Rescan').click());
  await flush();
  const otherCard = document.querySelector('.engine-card[aria-label="OtherEngine"]');
  assert.match(text(otherCard), /Started outside Bob · Bob uses it and can stop it/);
  await flush(() => button('Stop', otherCard).click());
  assert.deepEqual(calls.filter((c) => c.cmd === 'local_engine_stop').at(-1).args, { id: 'linked-otherengine' });
  dump('lt6-linked');
  await flush(() => root.unmount());
  console.log('lt6-ui: ok');
})().catch((e) => { console.error(e); process.exit(1); });
