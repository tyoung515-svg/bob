'use strict';
// Small things where the server half and the app half meet: errors in a code file, a moved file, and buttons that do nothing for a second.
const assert = require('node:assert/strict');
const { JSDOM } = require('jsdom');
const dom = new JSDOM('<div id="root"></div>', { url: 'http://localhost', pretendToBeVisual: true });
for (const key of ['window', 'document', 'HTMLElement', 'Element', 'Node', 'Event', 'MouseEvent', 'KeyboardEvent', 'CustomEvent', 'localStorage', 'navigator'])
  Object.defineProperty(global, key, { value: dom.window[key], configurable: true });
global.self = global.window;
global.IS_REACT_ACT_ENVIRONMENT = true;
const colorize = async text => text.split('\n').map(line => '<span class="mtk1">' + line.replace(/</g, '&lt;') + '</span><br/>').join('');
const Module = require('node:module'), load = Module._load;
Module._load = function (request, ...rest) {
  if (request === 'monaco-editor/esm/vs/editor/editor.api') return { languages: {}, editor: { defineTheme() {}, setTheme() {}, colorize } };
  if (request.startsWith('monaco-editor/')) return {};
  return load.call(this, request, ...rest);
};
const React = require('react'), { act, createElement: el } = React, { createRoot } = require('react-dom/client');
const { BuilderPreview } = require('../src/portal/BuilderPreview.tsx');
const { builderActionLabel, workflowBuilderHeadline } = require('../src/portal/BuilderApprovalCard.tsx');
const { toolLabel } = require('../src/portal/ActivityTrail.tsx');
const approval = require('../src/portal/ApprovalCard.tsx');
const pause = ms => new Promise(done => setTimeout(done, ms)), flush = (fn = () => {}) => act(async () => { await fn(); await pause(5); });
const one = s => document.querySelector(s), all = s => [...document.querySelectorAll(s)], button = text => all('button').find(b => b.textContent.trim() === text);
const root = createRoot(one('#root')), show = node => flush(() => root.render(node));

(async () => {
  // ---- marks of builder.preview ----
  const text = 'def fee(x:\n    return x\n\nprint("<b>")\n', message = "'(' was never closed";
  const file = { path: 'fee.py', mime: 'text/x-python', bytes_b64: Buffer.from(text).toString('base64'), size: text.length, truncated: false,
    provenance: { source: 'workspace', modified_at: 1, sha256: 'a' } };
  let told = { ...file, marks: [{ line: 1, column: 8, end_line: 1, end_column: 9, message }] };
  const client = { builderPreview: async () => told }, preview = key => el(BuilderPreview, { key, client, conversationId: 'c', initialPath: 'fee.py', autoLoad: true });
  await show(preview(1)); await flush(() => pause(30));
  assert.equal(one('.preview-marks').textContent, '1 error in this fileLine 1: ' + message);
  assert.deepEqual(all('.preview-wrong').map(row => [row.dataset.line, row.textContent, row.title]), [['1', 'def fee(x:', message]]);
  assert.equal(one('[data-line="4"]').textContent, 'print("<b>")', 'the text of the file is shown as text');
  let seen = 0;
  one('[data-line="1"]').scrollIntoView = () => { seen++; };
  await flush(() => button('Line 1').click());
  assert.equal(seen, 1);
  told = { ...file, marks: [] };
  await show(preview(2)); await flush(() => pause(30));
  assert.ok(!one('.preview-marks') && all('pre').some(box => box.textContent.includes('def fee(x:')), 'a file without errors looks as before');
  told = file;
  await show(preview(3)); await flush(() => pause(30));
  assert.ok(!one('.preview-marks'), 'an older Bob sends no marks');

  // ---- a moved file ----
  const moved = { kind: 'edit', summary: 'fs_move', detail: { path: 'a.txt', to: 'docs/b.txt' } };
  assert.equal(builderActionLabel(moved, false), 'Move a.txt to docs/b.txt');
  assert.equal(builderActionLabel(moved), 'Moved a.txt to docs/b.txt');
  assert.equal(workflowBuilderHeadline(moved), 'The Builder wants to move a.txt');
  assert.equal(toolLabel('fs_move', true), 'Moved a project file');

  // ---- after an answer the next card waits a second, and looks like it ----
  let until = 0; // The register switches the guard off for the other tests.
  Object.defineProperty(approval.pressGuard, 'until', { get: () => until, set: value => { until = value; }, configurable: true });
  const answers = [], row = name => el(approval.DecisionRow, { key: name, title: name, decide: async yes => { answers.push([name, yes]); } });
  const grey = () => all('button').map(b => b.textContent + (b.disabled ? ' grey' : ''));
  await show(el('div', null, row('one'), row('two')));
  assert.deepEqual(grey(), ['Deny', 'Ask', 'Approve', 'Deny', 'Ask', 'Approve']);
  await flush(() => button('Approve').click());
  assert.deepEqual(answers, [['one', true]]);
  assert.deepEqual(grey(), ['Deny grey', 'Ask', 'Approve grey', 'Deny grey', 'Ask', 'Approve grey']);
  await show(el('div', null, row('two'), row('three')));
  assert.deepEqual(grey(), ['Deny grey', 'Ask', 'Approve grey', 'Deny grey', 'Ask', 'Approve grey'], 'a card that comes now is grey as well');
  await flush(() => pause(1050));
  assert.deepEqual(grey(), ['Deny', 'Ask', 'Approve', 'Deny', 'Ask', 'Approve'], 'and then it can be answered');
  await flush(() => button('Deny').click());
  assert.deepEqual(answers.at(-1), ['two', false]);

  await act(async () => root.unmount());
  console.log('coder-join-ui: ok');
  process.exit(0);
})().catch(error => { console.error(error); process.exit(1); });
