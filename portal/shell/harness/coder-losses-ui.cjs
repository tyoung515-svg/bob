'use strict';
// Nothing gets lost in the Workspace, a card shows its change, and marks say only what Bob knows.
// The real IdeEditor over a made-up disk that answers like src-tauri/src/ide.rs. Monaco and xterm are doubles.
const assert = require('node:assert/strict');
const { JSDOM } = require('jsdom');
const dom = new JSDOM('<div id="root"></div>', { url: 'http://localhost', pretendToBeVisual: true });
for (const key of ['window', 'document', 'HTMLElement', 'Element', 'Node', 'Event', 'MouseEvent', 'KeyboardEvent', 'CustomEvent', 'localStorage', 'navigator'])
  Object.defineProperty(global, key, { value: dom.window[key], configurable: true });
global.self = global.window;
global.IS_REACT_ACT_ENVIRONMENT = true;
global.ResizeObserver = class { observe() {} disconnect() {} };
global.requestAnimationFrame = fn => { fn(); return 0; };

const nothing = { dispose() {} };
/** A text the way Monaco keeps it: one kind of line end, the mark at the start of a file left out, versions, undo. */
class Text {
  constructor(content, language) { this.language = language; this.version = 1; this.top = 1; this.heard = new Set(); this.steps = []; this.load(content); }
  load(content) { this.eol = content.includes('\r\n') ? '\r\n' : '\n'; this.text = content.replace(/^\uFEFF/, '').replace(/\r\n|\n/g, this.eol); }
  getValue() { return this.text; }
  setValue(content) { this.load(content); this.steps = []; this.next(); }
  getEOL() { return this.eol; }
  getLanguageId() { return this.language ?? 'python'; }
  getAlternativeVersionId() { return this.version; }
  onDidChangeContent(fn) { this.heard.add(fn); return nothing; }
  next() { this.version = ++this.top; for (const fn of this.heard) fn(); }
  // As Monaco: steps up to the next pushStackElement are taken back together, by counting characters in the text as it is then.
  pushStackElement() { this.step = null; }
  change(at, old, text, eol = this.eol) {
    if (!this.step) this.steps.push(this.step = { eol: this.eol, version: this.version, changes: [] });
    this.step.changes.unshift([at, old, text]);
    this.text = (this.text.slice(0, at) + text + this.text.slice(at + old.length)).replace(/\r\n|\n/g, eol); this.eol = eol; this.next();
  }
  type(text) { this.pushStackElement(); this.change(0, this.text, text); this.undone = []; }
  redo() { const { step, text, eol, version } = this.undone.pop(); this.steps.push(step); this.text = text; this.eol = eol; this.version = version; for (const fn of this.heard) fn(); }
  undo() {
    const step = this.steps.pop(), { eol, version, changes } = step; this.step = null;
    (this.undone ??= []).push({ step, text: this.text, eol: this.eol, version: this.version });
    for (const [at, old, text] of changes) this.text = this.text.slice(0, at) + old + this.text.slice(at + text.length);
    this.text = this.text.replace(/\r\n|\n/g, eol); this.eol = eol; this.version = version; for (const fn of this.heard) fn();
  }
  getPositionAt(at) { const lines = this.text.slice(0, at).split(this.eol); return { lineNumber: lines.length, column: lines.at(-1).length + 1 }; }
  at(line, column) { return this.text.split(this.eol).slice(0, line - 1).reduce((n, l) => n + l.length + this.eol.length, 0) + column - 1; }
  pushEditOperations(_, [{ range: r, text }]) {
    this.edited = r; const at = this.at(r.startLineNumber, r.startColumn);
    this.change(at, this.text.slice(at, this.at(r.endLineNumber, r.endColumn)), text);
  }
  pushEOL(eol) { this.change(0, '', '', eol); }
  dispose() { assert.ok(!this.gone, 'thrown away twice'); this.gone = true; }
}
const uris = new Map(), shown = {};
const monaco = {
  languages: { getLanguages: () => [], register() {}, setMonarchTokensProvider() {} },
  Uri: { file: path => 'file:' + path, parse: path => path },
  editor: {
    EndOfLineSequence: { LF: '\n', CRLF: '\r\n' }, defineTheme() {}, setTheme() {},
    createModel(content, language, uri) {
      assert.ok(!uri || !uris.has(uri) || uris.get(uri).gone, 'Cannot add model because it already exists: ' + uri);
      const model = new Text(content, language); if (uri) uris.set(uri, model); return model;
    },
    create: () => ({ updateOptions(o) { Object.assign(shown, o); }, setModel(m) { shown.model = m; }, onDidChangeCursorPosition: () => nothing, getSelection: () => null, focus() { shown.focused = !$('.ide-editor').hidden; }, dispose() {} }),
    createDiffEditor: () => ({ updateOptions() {}, setModel(pair) { shown.pair = pair; }, dispose() {} }),
  },
};
const Module = require('node:module'), load = Module._load;
Module._load = function (request, ...rest) {
  if (request.includes('monaco-editor')) return request.endsWith('?worker') ? class {} : monaco;
  if (request === '@tauri-apps/api/event') return { listen: async () => () => {} };
  if (request === '@xterm/xterm') return { Terminal: class { loadAddon() {} open() {} write() {} dispose() {} onData() { return nothing; } onResize() { return nothing; } } };
  if (request === '@xterm/addon-fit') return { FitAddon: class { fit() {} } };
  return load.call(this, request, ...rest);
};

const React = require('react'), { act, createElement: el } = React, { createRoot } = require('react-dom/client');
const { createIdeClient, gitMark, baseName, folderPath } = require('../src/portal/ide-client.ts');
const IdeEditor = require('../src/portal/IdeEditor.tsx').default;
const { BuilderApprovalCard, builderActionLine, builderOutcome, builderStepsSummary } = require('../src/portal/BuilderApprovalCard.tsx');
const { BuilderFinishStrip } = require('../src/portal/SaveToLibrary.tsx');
const { ReplySteps } = require('../src/portal/ReplySteps.tsx');
const { ExperienceContext } = require('../src/portal/experience.ts');

const pause = ms => new Promise(done => setTimeout(done, ms));
const flush = (fn = () => {}) => act(async () => { await fn(); await pause(5); });
async function until(what, ms = 5000) {
  const end = Date.now() + ms;
  for (;;) { const found = what(); if (found) return found; if (Date.now() > end) throw new Error('never: ' + what + '\n' + document.body.textContent.slice(0, 900)); await flush(() => pause(20)); }
}
const $ = (s, root = document) => root.querySelector(s), $$ = (s, root = document) => [...root.querySelectorAll(s)];
const button = text => $$('button').find(b => b.textContent.trim() === text || b.getAttribute('aria-label') === text);
const click = async text => { const b = await until(() => button(text)); await flush(() => b.click()); };
const tabs = () => $$('.ide-tabs [role=tab]').map(b => b.textContent);
const note = () => $('.ide-note')?.textContent ?? '';
const said = () => $('.msg-line')?.textContent ?? '';
const ctrlS = () => flush(() => window.dispatchEvent(new KeyboardEvent('keydown', { key: 's', ctrlKey: true })));

// The disk of a Windows PC. A file keeps its time on purpose: only its bytes tell that it changed.
const HOME = 'C:\\Users\\Mia\\shop', BUDGET = HOME + '\\src\\budget.py', NOTES = HOME + '\\my notes.md';
const disk = new Map(), calls = [], BOM = '\uFEFF';
let slowWrite = null, roots = [], rootsFail = false, serverText = 'one';
const on = path => { const content = disk.get(path); return content === undefined ? null : { path, content, binary: content.includes('\0'), too_large: false, stamp: 'sha:' + content, seen: String(content.length) }; };
const git = { repo: true, branch: 'main', changes: { 'apps/src/budget.py': ' M', 'apps/my notes.md': '??' }, top: 'C:/Users/Mia', root: HOME, prefix: 'apps/' };
async function invoke(cmd, args = {}) {
  calls.push([cmd, args]);
  switch (cmd) {
    case 'ide_list_dir': return args.path === HOME ? [{ name: 'src', path: HOME + '\\src', dir: true, size: 0 }, { name: 'my notes.md', path: NOTES, dir: false, size: 1 }, { name: 'same.txt', path: HOME + '\\same.txt', dir: false, size: 1 }]
      : [{ name: 'budget.py', path: BUDGET, dir: false, size: 1 }];
    case 'ide_read_file': { const file = on(args.path); if (!file) throw 'cannot read'; return file; }
    case 'ide_write_file': {
      const now = on(args.path), known = args.known;
      if (slowWrite) await slowWrite;
      if ((now?.stamp ?? null) !== known && now?.content !== args.content) return { saved: false, disk: now };
      disk.set(args.path, args.content); return { saved: true, disk: on(args.path) };
    }
    case 'ide_files_changed': return args.files.filter(f => on(f.path)?.stamp !== f.stamp).map(f => ({ path: f.path, disk: on(f.path) }));
    case 'ide_git_status': return git;
    case 'ide_term_open': return 'term';
    case 'portal_files_roots': if (rootsFail) throw JSON.stringify({ code: 'gateway_http_500', detail: 'x', hint: '' }); return { items: roots };
    case 'portal_files_list': return { items: [{ name: 'app.py', path: 'app.py', dir: false, size: 3 }], next_cursor: null };
    case 'portal_files_read': return { content: serverText, encoding: 'utf-8', revision: 'r-' + serverText, truncated: false, next_offset: null };
    default: return null;
  }
}

function names() {
  assert.equal(gitMark(git, BUDGET), 'M', 'a changed file is marked on Windows');
  assert.equal(gitMark(git, NOTES), 'U');
  assert.equal(gitMark(git, HOME + '\\same.txt'), null);
  assert.equal(gitMark({ ...git, root: 'C:/Users/Mia/shop' }, 'C:/Users/Mia/shop\\src\\budget.py'), 'M', 'a folder typed with "/"');
  assert.equal(gitMark({ ...git, root: 'D:\\', prefix: '', changes: { 'a.py': ' M' } }, 'D:\\a.py'), 'M', 'the top of a drive');
  const linux = { ...git, root: '/home/mia/shop', prefix: '', changes: { 'src/a.py': 'M ', 'odd\\name': ' M' } };
  assert.equal(gitMark(linux, '/home/mia/shop/src/a.py'), 'M');
  assert.equal(gitMark(linux, '/home/mia/shop/odd\\name'), 'M', 'on Linux "\\" is part of a name');
  assert.equal(gitMark(linux, '/home/mia/shopping/src/a.py'), null);
  assert.equal(gitMark(null, BUDGET), null);
  assert.deepEqual([BUDGET, HOME + '\\', '/a/b/', '/a/odd\\name', '\\\\nas\\share\\x.txt'].map(baseName), ['budget.py', 'shop', 'b', 'odd\\name', 'x.txt']);
  assert.deepEqual([HOME + '\\', 'C:\\', 'c:', ' /home/mia/ ', '/', '~/x/'].map(folderPath), [HOME, 'C:\\', 'c:\\', '/home/mia', '/', '~/x']);
}

async function workspace(root) {
  disk.set(BUDGET, BOM + 'rent = 1\r\nfood = 2\r\n'); disk.set(NOTES, 'milk\n');
  const client = createIdeClient(invoke), operations = Object.fromEntries(['files.roots', 'files.list', 'files.read'].map(op => [op, { implemented: true, readable: true }]));
  await flush(() => root.render(el(IdeEditor, { client, operations, openRequest: { path: HOME + '\\', n: 1 } })));
  await click('▸src'); await until(() => $('.git-M .mark'));
  assert.equal($('.git-M').textContent, 'budget.pyM'); assert.equal($('.git-U').textContent, 'my notes.mdU');
  assert.ok($('.ide-root').textContent.startsWith('shop'), 'the name of the folder, not its whole path');
  await flush(() => $('.git-M').click());
  await until(() => tabs().length); assert.deepEqual(tabs(), ['budget.py']);
  const model = shown.model;

  // Nothing unsaved: the new text comes by itself, in one step that can be taken back, and only its lines move.
  disk.set(BUDGET, BOM + 'rent = 1\r\nfood = 9\r\n');
  await until(() => model.getValue().includes('food = 9'));
  assert.deepEqual(model.edited, { startLineNumber: 2, startColumn: 1, endLineNumber: 3, endColumn: 1 });
  assert.deepEqual(tabs(), ['budget.py']); assert.match(said(), /budget\.py changed on the disk\. You see the new text\./); assert.equal(note(), '');
  // Other line ends come along too.
  disk.set(BUDGET, BOM + 'rent = 1\nfood = 9\n'); await until(() => model.getEOL() === '\n');
  disk.set(BUDGET, BOM + 'rent = 1\r\nfood = 9\r\n'); await until(() => model.getEOL() === '\r\n');

  // Unsaved text: a quiet line, and the text stays.
  await flush(() => model.type('rent = 1\r\nfood = 9\r\n# mine\r\n'));
  disk.set(BUDGET, BOM + 'rent = 5\r\nfood = 9\r\n');
  await until(note); assert.match(note(), /^budget\.py changed on the disk\. Your unsaved text is still here/);
  assert.equal($('.ide-note button'), null); assert.match(model.getValue(), /# mine/);
  // Save asks. Bob's edit is still on the disk.
  await ctrlS(); await until(() => button('Keep mine'));
  assert.deepEqual($$('.ide-choice button').map(b => b.textContent), ['Keep mine', 'Keep the one on disk', 'Compare']);
  assert.equal(disk.get(BUDGET), BOM + 'rent = 5\r\nfood = 9\r\n', "Save did not wipe Bob's edit");
  // Compare: the disk on the left, mine on the right.
  await click('Compare'); assert.deepEqual(tabs(), ['budget.py ●', 'budget.py ↔ On the disk']);
  assert.equal(shown.pair.original.getValue(), 'rent = 5\r\nfood = 9\r\n'); assert.equal(shown.pair.modified, model);
  assert.match(note(), /Lines with − are on the disk, lines with \+ are yours/);
  // Bob writes once more while the person thinks: the answer was given for another text, so it is asked again.
  disk.set(BUDGET, BOM + 'rent = 6\r\nfood = 9\r\n');
  await click('Keep mine'); assert.equal(disk.get(BUDGET), BOM + 'rent = 6\r\nfood = 9\r\n'); assert.equal(shown.pair.original.getValue(), 'rent = 6\r\nfood = 9\r\n');
  shown.focused = false; await click('Keep mine');
  await until(() => !button('Keep mine')); await until(() => shown.focused); assert.equal(disk.get(BUDGET), BOM + 'rent = 1\r\nfood = 9\r\n# mine\r\n', 'with the mark Windows programs put at the start'); assert.deepEqual(tabs(), ['budget.py']); assert.equal(shown.model, model);
  // And the other way: the one on the disk, with other line ends too, and Ctrl+Z brings mine back to the letter.
  for (const [mine, bobs] of [['all\nmine', 'all Bob\r\n'], ['all\r\nmine', 'all Bob\n']]) {
    disk.set(BUDGET, mine + '!'); await until(() => model.getValue() === mine + '!');
    await flush(() => model.type(mine)); disk.set(BUDGET, bobs);
    await ctrlS(); await click('Compare'); shown.focused = false; await click('Keep the one on disk'); await until(() => shown.focused);
    assert.equal(model.getValue(), bobs); assert.equal(disk.get(BUDGET), bobs); assert.deepEqual(tabs(), ['budget.py']); assert.equal(note(), '');
    await flush(() => model.undo()); assert.equal(model.getValue(), mine); assert.deepEqual(tabs(), ['budget.py ●']);
    await ctrlS(); await until(() => button('Keep mine')); assert.equal(disk.get(BUDGET), bobs, 'the text on the disk is not in mine, so Save asks');
    await click('Keep mine'); await until(() => !tabs()[0].includes('●')); assert.equal(disk.get(BUDGET), mine);
  }

  // Bob's text came by itself. Ctrl+Z, meant for the own last words, goes back past it: Save asks before Bob's lines go.
  await flush(() => model.type('my words\r\n')); await ctrlS(); await until(() => disk.get(BUDGET) === 'my words\r\n');
  disk.set(BUDGET, 'my words\r\nBob\r\n'); await until(() => model.getValue() === 'my words\r\nBob\r\n');
  disk.set(BUDGET, 'my words\r\nBob\r\nBob again\r\n'); await until(() => model.getValue().includes('again'));
  for (const back of [1, 2]) {
    await flush(() => { for (let i = 0; i < back; i++) model.undo(); }); assert.deepEqual(tabs(), ['budget.py ●']);
    await until(note); assert.ok(!button('Keep mine'), 'a quiet line until Save is pressed');
    await ctrlS(); await until(() => button('Keep mine')); assert.equal(disk.get(BUDGET), 'my words\r\nBob\r\nBob again\r\n');
    // Forward again it is the text on the disk, and the question is over.
    await flush(() => { for (let i = 0; i < back; i++) model.redo(); }); assert.deepEqual(tabs(), ['budget.py']);
    await until(() => !note()); await ctrlS(); assert.ok(!button('Keep mine')); assert.equal(disk.get(BUDGET), 'my words\r\nBob\r\nBob again\r\n');
  }
  await flush(() => model.undo()); await flush(() => model.type('my words\r\nBob\r\nmore\r\n'));  // Typing after it does not hide it.
  await ctrlS(); await click('Keep the one on disk'); assert.equal(model.getValue(), 'my words\r\nBob\r\nBob again\r\n');
  await flush(() => model.type('my words\r\nBob\r\nBob again\r\nmore\r\n')); await ctrlS(); await until(() => disk.get(BUDGET).includes('more')); assert.equal(button('Keep mine'), undefined, 'typed on top of it: nothing to ask');

  // What is typed while a save is under way is still unsaved after it, and a second save asks nothing.
  let release; slowWrite = new Promise(done => { release = done; });
  await flush(() => model.type('one\r\n')); await ctrlS(); await flush(() => model.type('two\r\n')); await ctrlS();
  slowWrite = null; await flush(release); await until(() => disk.get(BUDGET) === 'two\r\n');
  assert.equal(button('Keep mine'), undefined); assert.deepEqual(tabs(), ['budget.py']);
  slowWrite = new Promise(done => { release = done; });
  await flush(() => model.type('three\r\n')); await ctrlS(); await flush(() => model.type('four\r\n')); slowWrite = null; await flush(release);
  assert.equal(disk.get(BUDGET), 'three\r\n'); assert.deepEqual(tabs(), ['budget.py ●']);

  // Gone from the disk.
  disk.delete(BUDGET); await until(() => /is no longer on the disk/.test(note())); await ctrlS();
  assert.deepEqual($$('.ide-choice button').map(b => b.textContent), ['Keep mine', 'Close it']); assert.ok(!disk.has(BUDGET));
  await click('Keep mine'); assert.equal(disk.get(BUDGET), 'four\r\n');
  disk.delete(BUDGET); await ctrlS(); await click('Close it'); assert.deepEqual(tabs(), []); assert.ok(model.gone); assert.ok(!disk.has(BUDGET));

  // A file whose tab is closed while it is still compared keeps its text and can be opened again.
  disk.set(BUDGET, 'a\n'); await flush(() => $('.git-M').click()); await until(() => tabs().length);
  await flush(() => shown.model.type('b\n')); disk.set(BUDGET, 'c\n'); await ctrlS(); await click('Compare');
  await click('Close budget.py'); assert.deepEqual(tabs(), ['budget.py ↔ On the disk']);
  await flush(() => $('.git-M').click()); assert.deepEqual(tabs(), ['budget.py ↔ On the disk', 'budget.py ●']); assert.equal(shown.model.getValue(), 'b\n');
  await click('Close budget.py ↔ On the disk'); await click('Close budget.py'); assert.match(said(), /unsaved changes/); await click('Close budget.py'); assert.deepEqual(tabs(), []);

  // Projects on the server: a failed look can be repeated, and a file opened again shows what is there now.
  rootsFail = true; roots = [{ attachment_id: 'shop', project_id: 'p', label: 'Shop', read_only: true }];
  const choose = async (label, value) => { const s = await until(() => $(`select[aria-label="${label}"]`)); await flush(() => { s.value = value; s.dispatchEvent(new Event('change', { bubbles: true })); }); };
  await choose('File source', 'server'); await until(() => button('Look again')); assert.equal($('select[aria-label="Server project"]'), null);
  rootsFail = false; await click('Look again'); await choose('Server project', 'shop'); await click('app.py');
  await until(() => tabs().length); assert.equal(shown.model.getValue(), 'one'); assert.equal(shown.readOnly, true);
  serverText = 'two'; await click('app.py'); await until(() => shown.model.getValue() === 'two'); assert.equal(tabs().length, 1); assert.match(note(), /^Read-only server file · Shop\. Saving/);
  rootsFail = true; await choose('File source', 'pc'); await choose('File source', 'server'); await until(() => button('Look again')); rootsFail = false; await click('Look again'); await until(() => !button('Look again')); assert.ok(button('app.py'), 'the open project stays');
  await flush(() => root.render(null));
}

const base = { schema_version: 1, approval_id: 'a', conversation_id: 'c', kind: 'edit', summary: 'fs_edit', mode: 'approve', state: 'pending', expires_at: Date.now() / 1000 + 300,
  // As the server sends it (builder/display.py): always with its own summary, never with the change in it.
  display: { title: 'Edit budget.py (+1/−1 lines)', lines: ['Workspace: Shop'], scope: 'Allow writes, edits and bounded checks in Shop for this task.' },
  detail: { path: 'budget.py', operation: 'fs_edit', diff: '--- a/budget.py\n+++ b/budget.py\n@@ -1,2 +1,2 @@\n-rent = 1\n+rent = 2\n food = 2\n' } };
const network = { allowlist: [], project_extra: [] };
const reads = record => ({ builderModeGet: async () => ({ conversation_id: 'c', project_id: 'p', result_path: 'index.html', mode: 'approve', revision: 1, expires_at: null, network, approval_records: [record] }), builderApprovalGet: async () => record });
let n = 0;
const card = (root, record, experience = 'simple') => flush(() => root.render(el(ExperienceContext.Provider, { value: experience, key: ++n }, el(BuilderApprovalCard, { client: reads(record), catalog: null, conversationId: 'c', scope: 's' + n, approvalId: 'a' }))));

async function cards(root) {
  const about = { schema: 1, title: 'Change budget.py?', what: 'Builder wants to change a file.', facts: [], risk: 'low', risk_reason: 'It can be undone.' };
  for (const [record, experience] of [[base, 'simple'], [{ ...base, about }, 'simple'], [{ ...base, about }, 'pro']]) {
    await card(root, record, experience);
    const change = await until(() => $$('details').find(d => $('summary', d)?.textContent === 'Show change'));
    assert.equal($('.add', change)?.textContent, '+rent = 2\n', 'the new line is on the card'); assert.equal($('.del', change)?.textContent, '-rent = 1\n');
    // The full record is under "Details". A second drawer with the same in raw words only when the card cut something.
    assert.deepEqual($$('summary').map(s => s.textContent).filter(text => /details/i.test(text)), ['Details']);
    assert.match(change.textContent, /1 line added · 1 line removed/); assert.ok(!change.textContent.includes('+++ b/'), 'without the lines for machines');
  }
  await card(root, { ...base, about: { ...about, facts: [{ label: 'File', value: 'budg… (shortened)' }] } }); assert.ok(await until(() => $$('details[open] summary').find(s => s.textContent === 'Show the details')), 'cut: all of it is open');
  await card(root, base, 'pro'); assert.ok(await until(() => $('.pc-diff .add')));
  // Not a change: going back carries the request itself, a command says itself in the title.
  await card(root, { ...base, summary: 'checkpoint_restore', detail: { path: 'this project', operation: 'checkpoint_restore', diff: '{"operation":"checkpoint_restore"}' } });
  await until(() => $('summary')); assert.equal($('.pc-diff'), null);
  await card(root, { ...base, kind: 'command', summary: 'shell_run', detail: { command: 'ls', cwd: '.' }, display: { ...base.display, title: 'Run: ls' } });
  const command = await until(() => $$('details').find(d => $('summary', d)?.textContent === 'Show command')); assert.equal(command.textContent.match(/Run: ls/g).length, 1);
}

/** A card that parked or got more time while it was read is the same request: one press is enough. Another command is not. */
async function press(root) {
  const operations = Object.fromEntries(['owner.status', 'builder.approve'].map(op => [op, { contract_versions: [2], available: true, implemented: true }]));
  const ownerStatus = async () => ({ owner_session: { active: true, expires_at: Date.now() / 1000 + 600, allowed_operations: Object.keys(operations) } });
  for (const [later, sent] of [[{ expires_at: base.expires_at + 86400, parked_at: Date.now() / 1000 }, 1], [{ detail: { ...base.detail, diff: '+ more\n' } }, 0]]) {
    let decided = 0;
    const client = { ...reads(base), ownerStatus, builderApprovalGet: async () => ({ ...base, ...later }), builderApprove: async () => { decided++; return { approval_id: 'a', state: 'denied' }; } };
    await flush(() => root.render(el(BuilderApprovalCard, { key: ++n, client, catalog: { capabilities: { operations } }, conversationId: 'c', scope: 'p' + n, approvalId: 'a' })));
    await click('Deny'); await flush(() => pause(1100));  // The next card takes no press within a second.
    assert.equal(decided, sent);
    assert.equal(/This request changed\. Please look again\./.test(document.body.textContent), !sent);
  }
}

async function marks(root) {
  const ran = (approval_id, exit_code, more) => ({ ...base, approval_id, kind: 'command', state: 'allowed', detail: { command: 'python3 -m pytest | tail', cwd: '.' }, execution_state: exit_code ? 'failed' : 'completed', result: { status: 'completed', exit_code }, ...more });
  const [good, bad] = [ran('g', 0), ran('b', 1)], wrote = { ...base, approval_id: 'w', kind: 'write', state: 'allowed', execution_state: 'completed', result: { status: 'completed' } };
  // The end of a command is no verdict about tests: "No module named pytest" can end well, and a search without a hit ends with 1.
  assert.equal(builderActionLine(good), 'Ran a command'); assert.equal(builderActionLine(bad), 'Ran a command · ended with an error');
  assert.match(builderOutcome(bad), /^The command ended with an error \(exit code 1\)/);
  assert.equal(builderStepsSummary([good, wrote]), '2 steps · all done');
  assert.equal(builderStepsSummary([bad, bad, wrote, good]), '4 steps · 2 ended with an error, the last one went through');
  assert.equal(builderStepsSummary([wrote, good, bad]), '3 steps · 1 ended with an error');
  assert.equal(builderStepsSummary([{ ...wrote, execution_state: 'failed', result: { error: 'x' } }, bad]), '2 steps · 2 did not work');
  // The same page was made, once with a test run that failed without a card.
  const strip = (steps, more) => flush(() => root.render(el(BuilderFinishStrip, { key: ++n, client: reads({ ...wrote, ...more }), store: { apps: async () => [] }, projectId: 'p', conversationId: 'c', scope: 'f' + n, steps,
    content: '```bob-builder-approval\n' + JSON.stringify({ schema_version: 1, approval_id: 'w', conversation_id: 'c' }) + '\n```' })));
  const step = (text, ok) => ({ n: 1, text, ok });
  await strip([step('Read app.py', false), step('Ran a command', true)]); assert.equal((await until(() => $('.builder-finish strong'))).textContent, 'Job done');
  // Bob's record knows more than the steps: the test failed first and was repaired, or a command ran without a card.
  await strip([step('Ran a command', false)], { reply_check: 'passed' }); assert.equal((await until(() => $('.builder-finish strong'))).textContent, 'Job done');
  await strip([], { reply_check: 'failed' }); assert.match((await until(() => $('.builder-finish strong'))).textContent, /^A command ended with an error/);
  await strip([step('Ran a command that did not pass', false), step('Changed index.html', true)]);
  assert.equal((await until(() => $('.builder-finish strong'))).textContent, 'A command ended with an error. The steps show which one.'); assert.ok(button('Open result'));
  await flush(() => root.render(el(ReplySteps, { key: ++n, metadata: { steps: [step('Ran a command that did not pass', false), { ...step('Could not change a.py', false), n: 2 }, { ...step('Ran a command that ended with an error', false), n: 3 }] } })));
  assert.deepEqual((await until(() => $$('.step-list li span').length && $$('.step-list li span'))).map(e => e.textContent), ['Ran a command · Ended with an error', 'Could not change a.py · Failed', 'Ran a command · Ended with an error']);
  // Opening a project keeps the mode of the chat; the server says so, the app no longer says something else.
  await card(root, { ...base, kind: 'workspace', summary: 'workspace_create', session_until: 1, detail: { action: 'create', name: 'Shop', root_label: 'Shop', from_project_id: null }, display: { ...base.display, title: 'Switch to workspace', lines: ['The mode of this chat stays Auto. Existing files are kept.'] } });
  await until(() => /The mode of this chat stays Auto/.test(document.body.textContent)); assert.ok(!/reset to Approve/.test(document.body.textContent)); assert.match(document.body.textContent, /ends two hours after the last step/);
}

(async () => {
  names();
  const root = createRoot($('#root'));
  await workspace(root); await cards(root); await press(root); await marks(root);
  await flush(() => root.unmount());
  console.log('PASS: Save asks before it goes over another text, also after Ctrl+Z, one press on a card is enough, open files follow the disk, marks on Windows paths, server projects can be looked at again, cards show the change, marks and "Job done" say what is known');
  process.exit(0);
})().catch(error => { console.error(error); process.exit(1); });
