'use strict';
// LT2: live numbers, starting and stopping engines, the llama.cpp launch form, logs, and the
// one-message Test that fills the Works column. LT_DUMP_DIR=<dir> writes styled page dumps.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { JSDOM } = require('jsdom');

const dom = new JSDOM('<!doctype html><div class="portal"><div id="root"></div></div>', { url: 'http://localhost', pretendToBeVisual: true });
for (const name of ['window', 'document', 'HTMLElement', 'Event', 'MouseEvent', 'HTMLInputElement', 'HTMLSelectElement']) global[name] = dom.window[name];
global.IS_REACT_ACT_ENVIRONMENT = true;
const React = require('react'), { act } = React, { createRoot } = require('react-dom/client');
const { LocalView } = require('../src/portal/LocalView.tsx');
const { defaultProfile, speed, testTarget } = require('../src/portal/local.ts');

const HF = 'C:\\hf\\models--unsloth--Qwen3.5-9B-GGUF\\snapshots\\38';
const QWEN = HF + '\\Qwen3.5-9B-UD-Q4_K_XL.gguf';
const engine = (over) => ({ id: 'x', kind: 'llamacpp', label: 'x', path: null, version: null, url: null, installed: true, running: false, served: [], loaded: [], detail: null,
  managed: false, started_at: null, pid: null, exit: null, model_path: null, ...over });
const model = (over) => ({ id: over.name, name: 'm', file: null, folder: HF, source: 'gguf', size_bytes: 6e9, parts: 1, missing_parts: false, quant: 'UD-Q4_K_XL',
  architecture: 'qwen35', size_label: '9B', title: null, context_length: 262144, projector: false, role: 'chat', error: null,
  runs_in: [{ engine: 'llamacpp-1', served_as: null }], loaded_in: [], ...over });
function stopped() {
  return {
    scanned_at: '2026-12-01T10:00:00Z', folders: [], tests: [],
    settings: { model_folders: [], engine_folders: [], custom_servers: [], hidden_folders: [], profiles: {} },
    engines: [
      engine({ id: 'llamacpp-1', label: 'llama.cpp b9509', version: 'b9509', path: 'C:\\llama\\llama-server.exe' }),
      engine({ id: 'ollama', kind: 'ollama', label: 'Ollama', path: 'C:\\Ollama\\ollama.exe', url: 'http://127.0.0.1:11434', running: true, version: '0.13.1', served: ['qwen3:4b'], loaded: [] }),
      engine({ id: 'lmstudio', kind: 'lmstudio', label: 'LM Studio', path: 'C:\\lms.exe', url: 'http://127.0.0.1:1234' }),
    ],
    models: [
      model({ id: QWEN, name: 'Qwen3.5-9B-UD-Q4_K_XL' }),
      model({ id: HF + '\\mmproj-F16.gguf', name: 'mmproj-F16', role: 'projector', projector: true, runs_in: [], size_bytes: 9e8, context_length: null }),
      model({ id: 'ollama:qwen3:4b', name: 'qwen3:4b', source: 'ollama', folder: null, runs_in: [{ engine: 'ollama', served_as: 'qwen3:4b' }] }),
    ],
  };
}
function running(s) {
  const next = structuredClone(s);
  Object.assign(next.engines[0], { running: true, managed: true, url: 'http://127.0.0.1:8100', served: ['Qwen3.5-9B-UD-Q4_K_XL'], loaded: ['Qwen3.5-9B-UD-Q4_K_XL'], started_at: '2026-12-01T10:01:00Z', pid: 4242, model_path: QWEN });
  next.models[0].runs_in = [{ engine: 'llamacpp-1', served_as: 'Qwen3.5-9B-UD-Q4_K_XL' }];
  next.models[0].loaded_in = ['llamacpp-1'];
  return next;
}
const telemetry = (engines = []) => ({
  gpus: [{ name: 'NVIDIA GeForce RTX 3060', mem_used_mb: 4096, mem_total_mb: 12288, util: 96, temp_c: 47.5, power_w: 76.1, power_limit_w: 170 }],
  ram_used_gb: 18.6, ram_total_gb: 66.2, cpu: 3, engines, at: '2026-12-01T10:01:05Z',
});

let calls, snap, tele, testReply, startFails, root;
async function invoke(cmd, args) {
  calls.push({ cmd, args });
  switch (cmd) {
    case 'local_snapshot': return snap;
    case 'local_telemetry': return tele;
    case 'local_engine_start': if (startFails) throw startFails; snap = args.id === 'llamacpp-1' ? running(snap) : snap; return snap;
    case 'local_engine_stop': snap = stopped(); return snap;
    case 'local_engine_logs': return { managed: true, exit: null, lines: ['> llama-server.exe -m ' + QWEN, 'main: server is listening on http://127.0.0.1:8100'] };
    case 'local_model_test': return testReply(args);
    default: throw new Error('unexpected command ' + cmd);
  }
}
async function flush(fn) { await act(async () => { if (fn) await fn(); await new Promise((r) => setTimeout(r, 0)); }); }
const all = (sel, el = document) => [...el.querySelectorAll(sel)];
const button = (text, el = document) => all('button', el).find((b) => b.textContent.trim().startsWith(text));
const card = (label) => document.querySelector(`.engine-card[aria-label="${label}"]`);
const row = (name) => all('.model-table tbody tr').find((tr) => tr.querySelector('.model-name').firstChild.textContent === name);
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
  fs.writeFileSync(path.join(dir, name + '.html'), '<!doctype html>\n<meta charset="utf-8">\n' + copy.outerHTML);
}

(async () => {
  // Helpers
  const m = stopped().models[0];
  assert.deepEqual(defaultProfile(m), { model: QWEN, ctx: 32768, ngl: 999, port: 0, extra: '', mmproj: null, opts: {} }, 'context is capped at 32K by default');
  assert.equal(defaultProfile(m, { model: QWEN, ctx: 65536, ngl: 30, port: 8200, extra: '--jinja', mmproj: null }).ctx, 65536, 'the last settings for the same model come back');
  assert.equal(defaultProfile(m, { model: 'other', ctx: 4096, ngl: 1, port: 1, extra: '--jinja', mmproj: null }).extra, '--jinja', 'extra arguments carry over to another model');
  assert.equal(speed({ tokens_per_s: 111.6, approx: false }), '112 tok/s');
  assert.equal(speed({ tokens_per_s: 4.3, approx: true }), '~4.3 tok/s');

  calls = []; snap = stopped(); tele = telemetry(); startFails = null;
  testReply = (args) => ({ model: args.model, engine_kind: args.engine === 'ollama' ? 'ollama' : 'llamacpp', engine_label: 'x', served: args.served, ok: true,
    at: '2026-12-01T10:02:00Z', seconds: 0.9, reply: 'Ready.', tokens_per_s: 111.6, prompt_per_s: 66, approx: false, error: null });
  root = createRoot(document.getElementById('root'));
  await flush(() => root.render(React.createElement(LocalView, { invoke })));
  await flush();

  // Live numbers: GPU, memory and CPU, refreshed on a timer.
  const strip = document.querySelector('.telemetry-strip');
  assert.match(text(strip), /RTX 3060/); assert.doesNotMatch(text(strip), /NVIDIA GeForce/);
  assert.match(text(strip), /4\.0 \/ 12 GB/); assert.match(text(strip), /Load 96%/); assert.match(text(strip), /48 °C/); assert.match(text(strip), /76 \/ 170 W/);
  assert.match(text(strip), /18\.6 \/ 66 GB/); assert.match(text(strip), /CPU 3%/);
  assert.equal(document.querySelector('.meter[aria-label="VRAM"]').getAttribute('aria-valuenow'), '33');

  // Ollama running outside BoB: used, never stopped by BoB. LM Studio can be started.
  assert.match(text(card('Ollama')), /Running outside Bob/);
  assert.equal(button('Stop', card('Ollama')), undefined);
  assert.ok(button('Start', card('LM Studio')));
  assert.ok(button('Test', row('qwen3:4b')), 'a model a running engine serves can be tested');
  assert.equal(button('Test', row('Qwen3.5-9B-UD-Q4_K_XL')), undefined, 'not served by anything yet');
  assert.ok(button('Start', row('Qwen3.5-9B-UD-Q4_K_XL')), 'but it can be run in llama.cpp');

  // Run a model in llama.cpp: the form, a projector from the same folder, a refused start.
  await flush(() => button('Run a model', card('llama.cpp b9509')).click());
  const form = document.querySelector('.launch-panel');
  assert.ok(form);
  assert.equal(form.querySelector('select').value, QWEN);
  assert.equal(form.querySelector('input[type="number"]').value, '32768');
  assert.match(text(form), /model max 256K/);
  assert.ok(text(form).includes('mmproj-F16'), 'the projector beside the model is offered');
  assert.match(text(form), /127\.0\.0\.1 only/);
  assert.ok(form.checkValidity(), 'the defaults pass the form checks a real click runs');
  await setValue(form.querySelector('input[type="number"]'), '128000');
  assert.ok(form.checkValidity(), 'any context size is accepted (128000 is not a multiple of 1024)');
  await setValue(form.querySelector('input[type="number"]'), '32768');
  await setValue(form.querySelector('input:not([type])'), '--flash-attn on --jinja');
  startFails = 'port 8100 is in use';
  await flush(() => button('Start', form).click());
  assert.match(document.querySelector('[role="alert"]').textContent, /port 8100 is in use/);
  assert.ok(document.querySelector('.launch-panel'), 'a refused start keeps the form');
  startFails = null;
  tele = telemetry([{ id: 'llamacpp-1', url: 'http://127.0.0.1:8100', metrics: { tokens_per_s: 111.6, prompt_per_s: 66.2, busy: 1, waiting: 0 } }]);
  await flush(() => button('Start', document.querySelector('.launch-panel')).click());
  const start = calls.filter((c) => c.cmd === 'local_engine_start').at(-1);
  assert.deepEqual(start.args, { id: 'llamacpp-1', profile: { model: QWEN, ctx: 32768, ngl: 999, port: 0, extra: '--flash-attn on --jinja', mmproj: null, opts: {} } });
  assert.equal(document.querySelector('.launch-panel'), null);
  const llama = card('llama.cpp b9509');
  assert.match(text(llama), /Running Qwen3\.5-9B-UD-Q4_K_XL/); assert.match(text(llama), /Started by Bob · stops when Bob closes/);
  assert.match(text(llama), /127\.0\.0\.1:8100/);
  assert.ok(row('Qwen3.5-9B-UD-Q4_K_XL').classList.contains('loaded'));

  // Logs open after a start and follow the engine.
  await flush();
  const logs = document.querySelector('.logs-panel');
  assert.ok(logs); assert.match(text(logs), /server is listening on http:\/\/127\.0\.0\.1:8100/);
  assert.ok(calls.some((c) => c.cmd === 'local_engine_logs' && c.args.id === 'llamacpp-1'));

  // The strip shows the engine's own speed once telemetry refreshes.
  await flush(() => new Promise((r) => setTimeout(r, 2100)));
  assert.match(text(document.querySelector('.telemetry-strip')), /112 tok\/s/);
  assert.match(text(document.querySelector('.telemetry-strip')), /working/);

  // Test fills the Works column; a failure says so.
  await flush(() => button('Test', row('Qwen3.5-9B-UD-Q4_K_XL')).click());
  const test = calls.filter((c) => c.cmd === 'local_model_test').at(-1);
  assert.deepEqual(test.args, { engine: 'llamacpp-1', served: 'Qwen3.5-9B-UD-Q4_K_XL', model: QWEN });
  assert.match(text(row('Qwen3.5-9B-UD-Q4_K_XL')), /✓ 112 tok\/s/);
  testReply = (args) => ({ model: args.model, engine_kind: 'ollama', engine_label: 'Ollama', served: args.served, ok: false, at: '2026-12-01T10:03:00Z', seconds: 0.1,
    reply: null, tokens_per_s: null, prompt_per_s: null, approx: false, error: "HTTP 404: model 'qwen3:4b' not found" });
  await flush(() => button('Test', row('qwen3:4b')).click());
  const bad = row('qwen3:4b').querySelector('.works.bad');
  assert.ok(bad); assert.match(bad.title, /not found/);
  dump('lt2-local-running');

  // Stop ends it; the card goes back to stopped.
  await flush(() => button('Stop', card('llama.cpp b9509')).click());
  assert.ok(calls.some((c) => c.cmd === 'local_engine_stop' && c.args.id === 'llamacpp-1'));
  assert.match(text(card('llama.cpp b9509')), /Stopped/);
  await flush(() => root.unmount());

  // An engine that stopped by itself says why, and its logs stay readable.
  calls = []; snap = stopped(); snap.engines[0].exit = 'stopped by itself after 3s (exit code: 1): error: failed to load model'; tele = telemetry();
  root = createRoot(document.getElementById('root'));
  await flush(() => root.render(React.createElement(LocalView, { invoke })));
  assert.match(text(card('llama.cpp b9509')), /Stopped: stopped by itself after 3s .*failed to load model/);
  assert.ok(button('Logs', card('llama.cpp b9509')));
  assert.equal(testTarget(snap.models[0], new Map(snap.engines.map((e) => [e.id, e]))), null);
  await flush(() => root.unmount());
  console.log('lt2-ui: ok');
  process.exit(0);
})().catch((e) => { console.error(e); process.exit(1); });
