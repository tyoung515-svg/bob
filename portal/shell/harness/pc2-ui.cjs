// P-PC2. Run the real portal controls with local fixtures and no native connection.
const assert = require('node:assert/strict');
const { JSDOM } = require('jsdom');
const { window } = new JSDOM('<div id="root"></div><div id="test"></div>', {
  url: 'http://localhost', pretendToBeVisual: true,
});
for (const name of ['window','document','HTMLElement','Event','MouseEvent','KeyboardEvent','localStorage',
                    'getComputedStyle','requestAnimationFrame','cancelAnimationFrame']) global[name] = window[name];
global.IS_REACT_ACT_ENVIRONMENT = true;
const React = require('react');
const { act, createElement: h } = React;
const { createRoot } = require('react-dom/client');
const root = createRoot(document.getElementById('test'));
const render = element => act(async () => { root.render(element); });
const find = selector => document.querySelector('#test ' + selector);
const click = node => act(async () => { node.click(); });
const input = (node, text) => act(async () => {
  Object.getOwnPropertyDescriptor(Object.getPrototypeOf(node), 'value').set.call(node, text);
  node.dispatchEvent(new Event('input', {bubbles:true}));
});
const { readDate, readTime } = require('../src/portal/CalendarFields.tsx');
const { nextHour } = require('../src/portal/calendar.ts');
const { TaskEditor } = require('../src/portal/WorkControls.tsx');
const { PortalMarkdown, plainPreview } = require('../src/portal/PortalMarkdown.tsx');
const { Composer } = require('../src/portal/Composer.tsx');
const { ModelSetup } = require('../src/portal/ModelSetup.tsx');
const { ProjectsBoard } = require('../src/portal/ProjectsBoard.tsx');
const { AppearancePane } = require('../src/portal/look/AppearancePane.tsx');
const { looks } = require('../src/portal/look/store.ts');
const { portalMessage, recordText } = require('../src/portal/portal-protocol.ts');

async function calendar() {
  const today = new Date(2026, 11, 31, 23, 59);
  for (const [text, expected] of Object.entries({
    '1136a':'11:36', '11:36':'11:36', '23:05':'23:05', '9pm':'21:00',
    '12am':'00:00', '12pm':'12:00', '936p':'21:36', '0000':'00:00',
  })) assert.equal(readTime(text), expected, text);
  for (const bad of ['1','11:','9:6','13pm','00am','24:00','12:60','12345','11:36m','1p!'])
    assert.equal(readTime(bad), null, bad);
  for (const text of ['12302026','12/30','30 dec','Dec 30, 2026','2026-12-30'])
    assert.equal(readDate(text, today, 'en-US'), '2026-12-30', text);
  assert.equal(readDate('tomorrow', today), '2027-01-01');
  const december = new Date(2026, 11, 28), january = new Date(2027, 0, 3);
  assert.equal(readDate('2 jan', december, 'en-US'), '2027-01-02', 'the near January, not the past one');
  assert.equal(readDate('1/2', december, 'en-US'), '2027-01-02');
  assert.equal(readDate('20 dec', december, 'en-US'), '2026-12-20', 'a few days ago stays');
  assert.equal(readDate('2 jan 2026', december, 'en-US'), '2026-01-02', 'a written year is kept');
  assert.equal(readDate('20 mar', january, 'en-US'), '2027-03-20');
  assert.equal(readDate('03042026', today, 'en-GB'), '2026-04-03');
  assert.equal(readDate('03042026', today, 'en-US'), '2026-03-04');
  assert.equal(readDate('20260228', today, 'ja-JP'), '2026-02-28');
  assert.equal(readDate('29/2/2028', today, 'en-GB'), '2028-02-29');
  for (const bad of ['','2/29','2/30/2028','12/','123020','12/30/26','31 apr','tomorrow!'])
    assert.equal(readDate(bad, today, 'en-US'), null, bad);
  assert.deepEqual(nextHour('2026-12-31', today), {date:'2027-01-01', start:'00:00'});
  assert.deepEqual(nextHour('2027-04-30', new Date(2026,11,31,14,0)), {date:'2027-04-30', start:'15:00'});

  const saved = [];
  const desk = { can:()=>true, store:{snapshot:{projects:[]},createTask:task=>saved.push(task)},
    apply:async (_,fn)=>{await fn();return true;} };
  await render(h(TaskEditor,{desk,chats:[],done:()=>{}}));
  const form = find('form');
  const fields = () => [...form.querySelectorAll('input[type=text]')];
  assert.equal(fields().length, 2);
  for (const field of fields()) {
    assert.equal(field.dataset.empty, 'true');
    assert.ok(field.labels.length && document.getElementById(field.getAttribute('aria-describedby')));
  }
  assert.ok(fields()[1].disabled);
  await input(find('input[required]'), 'Call');
  const date = fields()[0];
  await input(date,'30 dec 2026');
  assert.match(document.getElementById(date.getAttribute('aria-describedby')).textContent,/December.*2026|2026.*December/);
  const time = fields()[1];
  assert.ok(!time.disabled);
  await input(time,'1136a');
  assert.ok(form.checkValidity());
  await input(time,'11:3');
  assert.equal(time.getAttribute('aria-invalid'),'true');
  assert.match(form.textContent,/Could not read that time/);
  await click(find('button.primary'));
  assert.equal(saved.length,0);
  await input(time,'9pm');
  await input(date,'31 Feb');
  await click(find('button.primary'));
  assert.equal(saved.length,0);
  assert.equal(readDate('31/12',today,'en-US'),'2026-12-31');
  await input(date,'2026-12-20');
  await click(find('[aria-label="Choose due date"]'));
  assert.equal(find('.day-choices small').textContent,'Mon');
  await click([...form.querySelectorAll('.day-choices button')].find(b=>b.textContent==='30' && b.ariaLabel?.includes('December')));
  await click(find('[aria-label="Choose due time"]'));
  assert.equal(form.querySelectorAll('.time-choices button').length,96);
  await click(form.querySelectorAll('.time-choices button')[84]);
  assert.ok(form.checkValidity());
  await click(find('button.primary'));
  assert.equal(saved.length,1);
  assert.match(saved[0].due,/^2026-12-30T21:00/);
}

async function chat() {
  const text = '**photo page** *blue* ~~red~~ `code` [notes](https://example.org/a_(b))';
  await render(h(PortalMarkdown, {text,role:'assistant'}));
  assert.equal(find('em').textContent,'blue');
  assert.equal(find('del').textContent,'red');
  assert.match(find('.md').textContent,/notes \(https:\/\/example.org\/a_\(b\)\)/);
  assert.equal(find('.md a'), null);
  assert.equal(plainPreview(text),'photo page blue red code notes');
  function Box() {
    const [value,setInput] = React.useState('');
    return h(Composer, {input:value,setInput,menuRows:[],conversation:{id:'a'},collapsed:{},
      renderModelPicker:()=>null,setCommandMenu:()=>{},suggestion:value ? null : {message_id:'m',text:'yes please'}});
  }
  await render(h(Box));
  const box = find('#composer');
  await click(box);
  await new Promise(resolve => requestAnimationFrame(resolve));
  assert.equal(box.value,'yes please');
  await input(box, box.value.slice(0,box.selectionStart) + 'no thanks' + box.value.slice(box.selectionEnd));
  assert.equal(box.value,'no thanks');
}

async function settings() {
  const fail = JSON.stringify({code:'bad_request',detail:'Run with --admin-lane'});
  assert.equal(portalMessage({code:'memory_scope_required'}),'Memory is not set up for this Bob.');
  assert.equal(portalMessage({code:'bad_request',detail:'memory_scope_required'}),'Memory is not set up for this Bob.');
  assert.doesNotMatch(portalMessage(fail),/admin-lane|bad_request|[{}]/);
  const { replacedProblems } = require('../src/portal/portal-protocol.ts');
  assert.equal(portalMessage('Could not read my_notes.txt.'),'Could not read my_notes.txt.','a file name is not a code');
  assert.equal(portalMessage('Bob expected {name} here.'),'Bob expected {name} here.');
  assert.equal(portalMessage({code:'odd_new_code',detail:'odd_new_code'}),'Bob could not complete this request.');
  assert.ok(replacedProblems.some(row => row.text === 'odd_new_code'),'the replaced code can still be looked up');
  assert.equal(recordText({note:'one\ncall ceiling  No limit',call_ceiling:5}),'note  one\n    | call ceiling  No limit\ncall ceiling  5','a line break cannot pose as a field');
  assert.equal(recordText({reason:'Needs my_notes.txt {draft}'}),'reason  Needs my_notes.txt {draft}');
  assert.doesNotMatch(recordText({error:{code:'memory_scope_required'}}),/memory_scope_required|[{}]/);
  let checks = 0;
  const invoke = async name => {
    if (name === 'runtime_model_providers') return [];
    assert.equal(name,'runtime_model_status');
    if (++checks === 1) throw fail;
    return {ready:false,providers:{},lane:'local'};
  };
  await render(h(ModelSetup, {invoke,signinOnly:true}));
  assert.equal(findAllStatus().filter(s=>s==='Could not check the sign-in.').length, 2);
  assert.doesNotMatch(document.body.textContent,/Checking|--admin-lane/);
  await click([...document.querySelectorAll('button')].find(b => b.textContent==='Check again'));
  assert.equal(checks,2);
  assert.doesNotMatch(document.body.textContent,/Could not check|Checking/);
  function findAllStatus() {return [...document.querySelectorAll('[role=status]')].map(n=>n.textContent);}

  // A native read may never settle. Expire just that deadline, then ignore a late result.
  const schedule = window.setTimeout;
  let expire, finish;
  window.setTimeout = (fn, ms, ...args) => {
    if (ms !== 15000) return schedule(fn,ms,...args);
    expire = fn;
    return -1;
  };
  const stalled = async name => name === 'runtime_model_providers' ? [] : new Promise(resolve=>{ finish = resolve; });
  await render(h(ModelSetup, {key:'stalled',invoke:stalled,signinOnly:true}));
  assert.match(document.body.textContent,/Checking ChatGPT/);
  await act(async()=>expire());
  await act(async()=>finish({ready:true,providers:{},lane:'late'}));
  assert.equal(findAllStatus().filter(s=>s==='Could not check the sign-in.').length,2);
  window.setTimeout = schedule;

  await render(h(ProjectsBoard,{client:{projects:async()=>({items:[]})},
    store:{load:async()=>({columns:{},order:[]})},conversations:[]}));
  const more = find('.project-options');
  await click(more.querySelector('summary'));
  await click(more.querySelector('input'));
  assert.ok(more.open);
  await click(document.body);
  assert.ok(!more.open);
  await click(more.querySelector('summary'));
  document.dispatchEvent(new KeyboardEvent('keydown',{key:'Escape',bubbles:true}));
  assert.ok(!more.open);
  assert.equal(document.activeElement,more.querySelector('summary'));

  await render(h(AppearancePane));
  const slider = [...document.querySelectorAll('input[type=range]')].find(n=>n.labels[0].textContent.includes('Interface size'));
  const changes = [], change = looks.change;
  looks.change = patch => changes.push(patch);
  for (const value of ['101','102','103']) {
    slider.dispatchEvent(new KeyboardEvent('keydown',{key:'ArrowRight',bubbles:true}));
    await input(slider, value);
    slider.dispatchEvent(new KeyboardEvent('keyup',{key:'ArrowRight',bubbles:true}));
  }
  assert.equal(changes.length,0);
  await act(async()=>{ await new Promise(resolve=>setTimeout(resolve,550)); });
  assert.equal(changes.length,1);
  assert.equal(changes[0].wide.scale,103);
  looks.change = change;
}

function drops() {
  // Enter the real bootstrap, stopping at the first native availability read.
  const core = require.resolve('@tauri-apps/api/core');
  require.cache[core] = {id:core,filename:core,loaded:true,exports:{invoke:()=>new Promise(()=>{})}};
  const own = require.resolve('@tauri-apps/api/window');
  require.cache[own] = {id:own,filename:own,loaded:true,exports:{getCurrentWindow:()=>({label:'main'})}};
  require('../src/main.tsx');
  for (const target of [document.body,document.createElement('textarea')]) {
    if (!target.isConnected) document.body.appendChild(target);
    for (const type of ['dragover','drop']) {
      const event = new Event(type,{bubbles:true,cancelable:true});
      event.dataTransfer = {types:['Files'],dropEffect:'copy'};
      target.dispatchEvent(event);
      assert.ok(event.defaultPrevented);
      assert.equal(event.dataTransfer.dropEffect,'none');
    }
  }
}
(async()=>{
  await calendar();
  await chat();
  await settings();
  await act(async()=>root.unmount());
  drops();
  console.log('P-PC2 passed: calendar, chat, sign-in, projects, appearance and window drops');
  window.close();
})().catch(e=>{console.error(e);process.exitCode=1;window.close();});
