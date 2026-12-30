// The storage a page gets in Bob's window (src-tauri/src/page_bridge.js), and what the page tells Bob.
const fs = require('fs'), path = require('path'), vm = require('vm'), assert = require('assert');
const source = fs.readFileSync(path.join(__dirname, '../src-tauri/src/page_bridge.js'), 'utf8');

function page(store, name = '', at = 'bobpage://localhost/aaaa/index.html') {
  const told = [], hears = {}, timers = [];
  const add = (event, does) => (hears[event] ??= []).push(does);
  const window = {
    name, __BOB__: { store }, console: { error() {}, warn() {}, log() {} }, addEventListener: add,
    location: new URL(at), document: { baseURI: at }, parent: { postMessage: m => told.push(JSON.parse(JSON.stringify(m))) },
    setTimeout: does => timers.push(does), clearTimeout: n => { delete timers[n - 1]; }, URL, DOMException, JSON, Error, Object, Map, Set, Proxy, String, TextEncoder,
  };
  window.window = window;
  vm.runInNewContext(source, window);
  const wait = () => { for (const does of timers.splice(0)) does?.(); };
  const tell = (event, detail = {}) => { for (const does of hears[event] ?? []) does(detail); };
  return { window, keep: window.localStorage, told, wait, tell, saves: () => told.filter(m => m.op === 'save') };
}

{ // what Bob kept is there, and it behaves like a browser's storage
  const { window, keep } = page({ a: '1', b: '2' });
  assert.strictEqual(window.__BOB__, undefined);
  assert.deepStrictEqual([keep.length, keep.a, keep.getItem('b'), keep.getItem('c'), keep.key(1), keep.key(9), 'a' in keep], [2, '1', '2', null, 'b', null, true]);
  keep.n = 5; assert.strictEqual(keep.getItem('n'), '5');
  delete keep.a; assert.deepStrictEqual(Object.keys(keep), ['b', 'n']);
  keep.setItem('length', 'x'); assert.strictEqual(keep.length, 3);
  keep.clear(); assert.strictEqual(keep.length, 0);
}
{ // only what changed goes to Bob, once, after a moment
  const p = page({ a: '1', b: '2' });
  p.keep.setItem('a', '1'); p.keep.setItem('__probe', '1'); p.keep.removeItem('__probe'); p.wait();
  assert.deepStrictEqual(p.saves(), []);
  p.keep.setItem('c', '3'); p.keep.setItem('c', '4'); p.keep.removeItem('b'); assert.deepStrictEqual(p.saves(), []);
  p.wait(); assert.deepStrictEqual(p.saves(), [{ bob: 1, op: 'save', set: { c: '4' }, remove: ['b'] }]);
  p.keep.setItem('d', '5'); p.tell('pagehide'); assert.strictEqual(p.saves().length, 2);
  p.window.sessionStorage.setItem('s', '1'); p.wait(); assert.strictEqual(p.saves().length, 2);
}
{ // from one file of the page to the next, but never to another page
  const first = page({ list: 'old' });
  first.keep.setItem('list', 'new'); first.window.sessionStorage.setItem('s', '1'); first.tell('pagehide');
  const next = page({ list: 'old' }, first.window.name, 'bobpage://localhost/aaaa/add.html');
  assert.deepStrictEqual([next.keep.list, next.window.sessionStorage.s, next.window.name], ['new', '1', '']);
  assert.strictEqual(page({ list: 'other' }, first.window.name, 'bobpage://localhost/bbbb/index.html').keep.list, 'other');
  assert.strictEqual(page({ list: 'old' }, 'a name of the page').window.name, 'a name of the page');
}
{ // the same limits as in the Library
  const { keep } = page({});
  for (let i = 0; i < 200; i++) keep.setItem('k' + i, 'x');
  const full = e => e.name === 'QuotaExceededError';
  assert.throws(() => keep.setItem('one more', 'x'), full); keep.setItem('k0', 'y'); keep.clear();
  assert.throws(() => keep.setItem('big', 'x'.repeat(512 * 1024)), full); assert.strictEqual(keep.length, 0);
}
{ // counted in bytes, as the server does; what is taken away makes room again
  const { keep } = page({ old: 'x'.repeat(200 * 1024) });
  assert.throws(() => keep.setItem('thai', '\u0e01'.repeat(120 * 1024)), e => e.name === 'QuotaExceededError');
  keep.removeItem('old'); keep.setItem('thai', '\u0e01'.repeat(120 * 1024)); keep.setItem('thai', '\u0e02'.repeat(120 * 1024));
  keep.setItem('cut', 'a\ud83d'); assert.strictEqual(keep.cut, 'a\ufffd');
}
{ // links and errors
  const { window, told, tell } = page({}); let stopped = 0;
  const click = href => tell('click', { target: { closest: () => ({ href }) }, preventDefault: () => stopped++ });
  assert.deepStrictEqual(told[0], { bob: 1, op: 'ready', saves: true });
  click('https://example.com/a'); click('bobpage://localhost/aaaa/add.html'); click('javascript:alert(1)'); assert.strictEqual(stopped, 1);
  assert.strictEqual(window.open('http://example.com/b'), null); window.open(); window.open('file:///etc/passwd');
  assert.deepStrictEqual(told.filter(m => m.op === 'link').map(m => m.href), ['https://example.com/a', 'http://example.com/b']);
  window.console.error('said', { a: 1 }); tell('error', { message: 'Oops', filename: 'bobpage://localhost/aaaa/a.js', lineno: 3 }); tell('error', { target: { src: 'bobpage://localhost/aaaa/pics/x.png' } });
  tell('securitypolicyviolation', { violatedDirective: 'connect-src', blockedURI: 'https://example.com' });
  assert.deepStrictEqual(told.filter(m => m.op === 'console').map(m => m.level + ' ' + m.text),
    ['error said {"a":1}', 'error Oops at a.js:3', 'error could not load pics/x.png', 'blocked connect-src https://example.com']);
}
{ // no dialog of the engine: the words stand in the page, and whoever builds it hears what does not work
  const { window, told } = page({}), shown = [];
  const element = () => { const kids = {}; return { style: {}, append() {}, attachShadow: () => ({ querySelector: s => kids[s] ??= element() }) }; };
  window.document.createElement = element; window.document.documentElement = { append: host => { if (!shown.includes(host)) shown.push(host); } };
  assert.strictEqual(window.alert('Saved'), undefined); window.alert('Again'); assert.strictEqual(shown.length, 1);
  assert.deepStrictEqual([window.confirm('Sure?'), window.prompt('Name?'), window.print()], [false, null, undefined]);
  const heard = () => told.filter(m => m.op === 'console');
  assert.deepStrictEqual(heard().map(m => m.level + ' ' + m.text.split(' does')[0]), ['error confirm()', 'error prompt()', 'error print()']);
  for (let i = 0; i < 1000; i++) window.console.error('again');
  assert.strictEqual(heard().length, 50);
}
{ // warnings and blocked addresses do not hide a real error behind them
  const { window, told, tell } = page({});
  for (let i = 0; i < 60; i++) { window.console.warn('old'); tell('securitypolicyviolation', { violatedDirective: 'img-src', blockedURI: 'https://example.com/' + i }); }
  tell('error', { message: 'ReferenceError: x', filename: 'bobpage://localhost/aaaa/a.js', lineno: 1 });
  const heard = told.filter(m => m.op === 'console');
  assert.strictEqual(heard.at(-1).text, 'ReferenceError: x at a.js:1'); assert.ok(!heard.some(m => m.level === 'warn') && heard.length < 40);
}
{ // the old way to print is closed, every other command still works
  const run = [], world = { Document: class { execCommand(...all) { run.push(all); return true; } } };
  vm.runInNewContext(fs.readFileSync(path.join(__dirname, '../src-tauri/src/no_print.js'), 'utf8'), world);
  const page = new world.Document();
  let times = 0;
  for (const name of ['print', 'PRINT', { toString: () => times++ ? 'print' : 'Print' }]) assert.strictEqual(page.execCommand(name), false);
  assert.strictEqual(page.execCommand('insertText', false, 'x'), true);
  assert.deepStrictEqual(run, [['insertText', false, 'x']]);
}
console.log('page bridge: ok');
