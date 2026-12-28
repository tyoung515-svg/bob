'use strict';
// LT4: benches. Files in a folder, pick a running model and benches, run them one after another,
// results with the engine build and launch settings. LT_DUMP_DIR=<dir> writes a styled page dump.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { JSDOM } = require('jsdom');

const dom = new JSDOM('<!doctype html><div class="portal"><div id="root"></div></div>', { url: 'http://localhost', pretendToBeVisual: true });
for (const name of ['window', 'document', 'HTMLElement', 'Event', 'MouseEvent', 'HTMLInputElement', 'HTMLSelectElement']) global[name] = dom.window[name];
global.IS_REACT_ACT_ENVIRONMENT = true;
const React = require('react'), { act } = React, { createRoot } = require('react-dom/client');
const { LocalView } = require('../src/portal/LocalView.tsx');
const { benchTargets, latestResults, summary, tone, settingsLine } = require('../src/portal/benches.ts');

const QWEN = 'C:\\hf\\Qwen3.5-9B-UD-Q4_K_XL.gguf';
const engine = (over) => ({ id: 'x', kind: 'llamacpp', label: 'x', path: null, version: null, url: null, installed: true, running: false, served: [], loaded: [], detail: null,
  managed: false, started_at: null, pid: null, exit: null, model_path: null, ...over });
const model = (over) => ({ id: over.name, name: 'm', file: null, folder: null, source: 'gguf', size_bytes: 6e9, parts: 1, missing_parts: false, quant: 'Q4', architecture: 'qwen35',
  size_label: '9B', title: null, context_length: 262144, projector: false, role: 'chat', error: null, runs_in: [], loaded_in: [], ...over });
const snapshot = {
  scanned_at: '2026-12-01T10:00:00Z', folders: [], tests: [],
  settings: { model_folders: [], engine_folders: [], custom_servers: [], hidden_folders: [], profiles: {} },
  engines: [
    engine({ id: 'llamacpp-1', label: 'llama.cpp 1.1.0-dev', version: '1.1.0-dev', running: true, managed: true, url: 'http://127.0.0.1:8100', served: ['Qwen3.5-9B-UD-Q4_K_XL'] }),
    engine({ id: 'ollama', kind: 'ollama', label: 'Ollama', url: 'http://127.0.0.1:11434', running: true, served: ['qwen3:4b', 'bge-m3'] }),
  ],
  models: [
    model({ id: QWEN, name: 'Qwen3.5-9B-UD-Q4_K_XL', runs_in: [{ engine: 'llamacpp-1', served_as: 'Qwen3.5-9B-UD-Q4_K_XL' }] }),
    model({ id: 'ollama:bge-m3', name: 'bge-m3', role: 'embedding', source: 'ollama', runs_in: [{ engine: 'ollama', served_as: 'bge-m3' }] }),
  ],
};
const bench = (id, title, kind) => ({ id, title, kind, repeat: 1, prompts: [{}] });
const view = () => ({
  folder: 'C:\\Users\\me\\AppData\\Roaming\\com.canopyseed.bob\\benches',
  files: [
    { file: 'exact-basics.json', bench: bench('exact-basics', 'Answers: basics', 'exact') },
    { file: 'my-broken.json', error: 'prompt 1: an exact bench needs "expect"' },
    { file: 'speed-short.json', bench: bench('speed-short', 'Speed: short answer', 'speed') },
    { file: 'tool-call-basics.json', bench: bench('tool-call-basics', 'Tool calls', 'tool_call') },
  ],
  results: [old],
});
const profile = { model: QWEN, ctx: 16384, ngl: 999, port: 0, extra: '--jinja', mmproj: null };
const base = { model: QWEN, served: 'Qwen3.5-9B-UD-Q4_K_XL', engine_kind: 'llamacpp', engine_label: 'llama.cpp 1.1.0-dev', engine_version: '1.1.0-dev', profile,
  seconds: 3, passed: null, total: 1, ttft_s: null, tokens_per_s: null, prompt_per_s: null, prompt_tokens: null, approx: false, failures: [], error: null };
const old = { ...base, bench: 'speed-short', bench_title: 'Speed: short answer', kind: 'speed', at: '2026-11-30T09:00:00Z', tokens_per_s: 98.2, ttft_s: 0.05, prompt_per_s: 140 };
const replies = {
  'speed-short': { ...base, bench: 'speed-short', bench_title: 'Speed: short answer', kind: 'speed', at: '2026-12-01T16:14:17Z', tokens_per_s: 114, ttft_s: 0.04, prompt_per_s: 149, prompt_tokens: 26 },
  'exact-basics': { ...base, bench: 'exact-basics', bench_title: 'Answers: basics', kind: 'exact', at: '2026-12-01T16:12:55Z', passed: 4, total: 5,
    failures: ['5: "2" does not match /^\\s*3\\s*$/'] },
};

let calls, root, current, failRun;
async function invoke(cmd, args) {
  calls.push({ cmd, args });
  switch (cmd) {
    case 'local_snapshot': return snapshot;
    case 'local_telemetry': return { gpus: [], ram_used_gb: null, ram_total_gb: null, cpu: null, engines: [], at: '' };
    case 'local_link_status': return { enabled: false, running: false, ready: false, url: '', started_at: null, requests: 0, last_error: null, models: [], default_model: null };
    case 'local_benches': return current;
    case 'local_benches_open': return null;
    case 'local_benches_restore': return current;
    case 'local_bench_run': if (failRun) throw failRun; return replies[args.bench];
    default: throw new Error('unexpected command ' + cmd);
  }
}
async function flush(fn) { await act(async () => { if (fn) await fn(); await new Promise((r) => setTimeout(r, 0)); }); }
const panel = () => document.querySelector('.bench-panel');
const button = (t, el = panel()) => [...el.querySelectorAll('button')].find((b) => b.textContent.trim().startsWith(t));
const pick = (title) => [...panel().querySelectorAll('label.bench-pick')].find((l) => l.textContent.includes(title)).querySelector('input');
function dump(name) {
  const dir = process.env.LT_DUMP_DIR;
  if (!dir) return;
  fs.mkdirSync(dir, { recursive: true });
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
  // Helpers: only chat models running now are targets; words for results.
  const targets = benchTargets(snapshot.engines, snapshot.models);
  assert.deepEqual(targets.map((t) => [t.engine, t.served, t.model]), [['llamacpp-1', 'Qwen3.5-9B-UD-Q4_K_XL', QWEN], ['ollama', 'qwen3:4b', 'qwen3:4b']],
    'embedding models are not bench targets');
  assert.equal(summary(replies['speed-short']), '114 tok/s · first token 0.04 s · prompt 149 tok/s');
  assert.equal(summary({ ...replies['speed-short'], approx: true, tokens_per_s: 41.3 }), '~41.3 tok/s · first token 0.04 s · prompt 149 tok/s');
  assert.equal(summary(replies['exact-basics']), '4 / 5 passed');
  assert.deepEqual([tone(replies['speed-short']), tone(replies['exact-basics']), tone({ ...replies['exact-basics'], passed: 0 })], ['good', 'mixed', 'bad']);
  assert.equal(settingsLine(replies['speed-short']), 'llama.cpp 1.1.0-dev · ctx 16384 · ngl 999 · --jinja');
  assert.equal(latestResults([old, replies['speed-short']]).length, 1, 'the latest run per bench, model and engine');
  assert.equal(latestResults([old, replies['speed-short']], true).length, 2);

  calls = []; current = view(); failRun = null;
  root = createRoot(document.getElementById('root'));
  await flush(() => root.render(React.createElement(LocalView, { invoke })));
  await flush();
  assert.ok(panel());
  assert.match(panel().textContent, /3 in the folder/);
  assert.match(panel().textContent, /com\.canopyseed\.bob\\benches/);
  assert.match(panel().querySelector('.bench-broken').textContent, /my-broken\.json: prompt 1: an exact bench needs "expect"/, 'a broken file says why');
  assert.equal(panel().querySelector('select[aria-label="Bench model"]').value, 'llamacpp-1\u0000Qwen3.5-9B-UD-Q4_K_XL');
  assert.ok(button('Run bench').disabled, 'nothing picked yet');
  assert.match(panel().querySelector('.bench-results').textContent, /98\.2 tok\/s/, 'earlier results show');

  await flush(() => button('Open folder').click());
  assert.ok(calls.some((c) => c.cmd === 'local_benches_open'));

  // Run two benches one after another; each result lands as it finishes.
  await flush(() => pick('Speed: short answer').click());
  await flush(() => pick('Answers: basics').click());
  assert.equal(button('Run 2').textContent, 'Run 2 benches');
  await flush(() => button('Run 2').click());
  await flush();
  const runs = calls.filter((c) => c.cmd === 'local_bench_run').map((c) => c.args);
  assert.deepEqual(runs, [
    { engine: 'llamacpp-1', served: 'Qwen3.5-9B-UD-Q4_K_XL', model: QWEN, bench: 'exact-basics' },
    { engine: 'llamacpp-1', served: 'Qwen3.5-9B-UD-Q4_K_XL', model: QWEN, bench: 'speed-short' },
  ]);
  const rows = [...panel().querySelectorAll('.bench-results tbody tr')].map((tr) => tr.textContent);
  assert.equal(rows.length, 2, 'the newer speed run replaces the older one');
  assert.match(rows[0], /Speed: short answer.*114 tok\/s · first token 0\.04 s/);
  assert.match(rows[1], /Answers: basics.*4 \/ 5 passed.*does not match/);
  assert.match(rows[0], /ctx 16384 · ngl 999 · --jinja/);
  assert.ok(panel().querySelector('.bench-score.mixed'));
  dump('lt4-local-benches');

  // Every run, and a failure that stops the run says why.
  await flush(() => panel().querySelector('label.bench-all input').click());
  assert.equal(panel().querySelectorAll('.bench-results tbody tr').length, 3);
  failRun = 'Ollama is not running';
  await flush(() => button('Run 2').click());
  await flush();
  assert.match(panel().querySelector('[role="alert"]').textContent, /not running/);
  assert.equal(button('Run 2').disabled, false, 'the button comes back');
  await flush(() => root.unmount());
  console.log('lt4-ui: ok');
  process.exit(0);
})().catch((e) => { console.error(e); process.exit(1); });
