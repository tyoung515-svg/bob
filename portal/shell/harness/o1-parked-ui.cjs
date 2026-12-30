// O1: parked questions and Builder approvals reach Needs you after the turn ended.
// Item and record shapes are the backend's own output (test_o1_parked_waits fixtures:
// parking.parked_items and builder.mode.get on a parked approval), with ids and times
// remapped to this fixture's conversations and clock.
const assert = require('node:assert/strict');
const {JSDOM} = require('jsdom');
const dom = new JSDOM('<div id="root"></div>',{url:'http://localhost',pretendToBeVisual:true});
for (const k of ['window','document','HTMLElement','Event','MouseEvent','KeyboardEvent','CustomEvent','localStorage','MutationObserver']) global[k] = dom.window[k];
global.IS_REACT_ACT_ENVIRONMENT = true;
const listeners = new Set(), events = require.resolve('@tauri-apps/api/event');
require.cache[events] = {id:events,filename:events,loaded:true,exports:{listen:async(_,fn)=>{listeners.add(fn);return()=>listeners.delete(fn);}}};
const React = require('react'), {act} = React, {createRoot} = require('react-dom/client');
const PortalApp = require('../src/portal/PortalApp.tsx').default;
const {DEFAULT_APPEARANCE} = require('../src/portal/SettingsView.tsx');
const {mergeQuestions, parkedQuestions, parkedApprovalConversations} = require('../src/portal/parked-waits.ts');
const realTimeout = global.setTimeout;
let now = Date.parse('2026-12-13T12:00:00Z'); Date.now = () => now;
const timers = new Map();
function timeout(fn,ms=0,...args) {const id={due:now+Math.max(1,ms),ms,interval:false};timers.set(id,()=>fn(...args));return id;}
function interval(fn,ms=0,...args) {const id={due:now+Math.max(1,ms),ms,interval:true};timers.set(id,()=>fn(...args));return id;}
global.setTimeout=window.setTimeout=timeout; global.clearTimeout=window.clearTimeout=id=>timers.delete(id);
global.setInterval=window.setInterval=interval; global.clearInterval=window.clearInterval=id=>timers.delete(id);
global.requestAnimationFrame=fn=>timeout(fn,16);
const clone=x=>JSON.parse(JSON.stringify(x));
const faces=['assistant','builder'].map(id=>({id,name:id[0].toUpperCase()+id.slice(1)}));
const sessions=[{id:'a',face_id:'assistant',title:'Plan the garden'},{id:'b',face_id:'builder',title:'Build the garden'}];
const MONTH=2592000, t=now/1000;
// parking.parked_items output (question and approval rows), remapped.
const parkedQuestion={kind:'question',id:'8cb332e1b26445a58d0a32efc92d0f2e',conversation_id:'a',question:'Which colour?',choices:['red','blue'],
  origin:null,created_at:new Date(now-3600000).toISOString(),parked_at:t-3500,expires_at:t-3500+MONTH};
const parkedApproval={kind:'approval',id:'1ea2cd522eb446a9bc26769161494911',conversation_id:'b',summary:'fs_write',approval_kind:'write',
  display:{title:'Write garden.txt (+1/−0 lines)',lines:['Workspace: this workspace'],scope:'Allow writes, edits and bounded checks in this workspace for this task.'},
  created_at:new Date(now-7200000).toISOString(),parked_at:t-7100,expires_at:t-7100+MONTH};
// builder.mode.get approval_records entry for the same parked approval, remapped.
const approvalRecord={schema_version:1,approval_id:parkedApproval.id,conversation_id:'b',agent:'builder',kind:'write',summary:'fs_write',
  detail:{diff:'--- a/garden.txt\n+++ b/garden.txt\n@@ -0,0 +1 @@\n+Plant roses',path:'garden.txt',operation:'fs_write',workspace:'/srv/projects/garden'},
  display:parkedApproval.display,mode:'approve',expires_at:parkedApproval.expires_at,session_until:t+600,parked_at:parkedApproval.parked_at,
  state:'pending',execution_state:'pending',outcome:'waiting_for_you',result:null};
let root,calls,operations,parked,records;
const count=cmd=>calls.filter(c=>c.cmd===cmd).length;
const flush=async(fn=()=>{})=>act(async()=>{await fn();await new Promise(r=>realTimeout(r,0));});
const button=(label,scope=document)=>[...scope.querySelectorAll('button')].find(b=>b.textContent.trim()===label);
const needs=()=>document.querySelector('nav[aria-label="Bob areas"] button[title^="Needs you"]');
const page=()=>document.querySelector('.needs-page');
const cards=()=>[...page().querySelectorAll('.need-card')];
async function click(node) {assert.ok(node,'click target');await flush(()=>node.click());await flush();}
async function emit(event,data) {await flush(()=>{for(const fn of listeners)fn({payload:JSON.stringify({event,data})});});}
async function mount() {root=createRoot(document.getElementById('root'));await flush(()=>root.render(React.createElement(PortalApp,{invoke,profiles:null,onProfiles:()=>{}})));await flush();await flush();}
async function unmount() {if(root){await flush(()=>root.unmount());root=null;}}
function reset(supported) {
  localStorage.clear();timers.clear();calls=[];records={a:[],b:[]};
  operations=supported?{'parked.list':{version:1,contract_versions:[1],implemented:true,available:true}}:{};
  parked={items:[],undelivered:[],park_seconds:MONTH,live_wait:90};
  localStorage.setItem('bobportal.appearance',JSON.stringify({...DEFAULT_APPEARANCE,experience:'simple'}));
}
async function invoke(cmd,args={}) {
  calls.push({cmd,args:clone(args)});
  switch(cmd) {
    case 'portal_connection_get':return {connection_configured:true};
    case 'portal_hello':return {identity:{sub:'o1',gateway:'fixture',faces,may_touch:[],may_not_touch:[]},operations,server:{},gaps:[]};
    case 'portal_catalog':return {faces,models:[],backends:[],capabilities:{actions:[],warnings:[],operations}};
    case 'portal_conversations':return {items:clone(sessions),limit:50,offset:0};
    case 'portal_conversation_open':return {conversation:sessions.find(c=>c.id===args.id),messages:[],has_more:false};
    case 'portal_messages_more':return {items:[],has_more:false};
    case 'portal_pins':return {};
    case 'portal_approvals':return {items:[]};
    case 'portal_runs_list':return {items:[]};
    case 'portal_teams_list_v2':return {items:[],next_cursor:null};
    case 'calendar_read':return [];
    case 'pc_poll':return {requests:[],outcomes:{}};
    case 'runtime_repair_status':return {repairable:true,observation:{state:'healthy',observed:'Healthy'}};
    case 'portal_parked_list':
      assert.ok(operations['parked.list'],'parked.list is read only when the server advertises it');
      assert.deepEqual(args,{});return clone(parked);
    case 'portal_answer':return {resolved:true,question_id:args.question_id,delivered_to_turn:false};
    case 'portal_builder_mode_get_v2':return {conversation_id:args.conversation_id,project_id:null,mode:'approve',revision:1,expires_at:null,
      session_until:t+600,network:{allowlist:[],project_extra:[]},result_path:null,workspace_receipt:null,
      approvals:clone(records[args.conversation_id]),approval_records:clone(records[args.conversation_id]),approvals_truncated:false};
    default:throw Error('Unexpected O1 fixture '+cmd);
  }
}
function helperChecks() {
  const list={items:[parkedQuestion,parkedApproval],undelivered:[],park_seconds:MONTH,live_wait:90};
  const byConversation=parkedQuestions(list);
  assert.deepEqual([...byConversation.keys()],['a']);
  assert.deepEqual(byConversation.get('a'),[{question_id:parkedQuestion.id,question:'Which colour?',choices:['red','blue'],created_at:parkedQuestion.created_at}]);
  assert.deepEqual(parkedApprovalConversations(list),['b']);
  const live={question_id:'live',question:'Live one?',choices:[]};
  // A live question is never dropped; a previously parked one goes once it is no longer parked.
  assert.deepEqual(mergeQuestions([live],byConversation.get('a'),new Set()).map(q=>q.question_id),['live',parkedQuestion.id]);
  assert.deepEqual(mergeQuestions([live,...byConversation.get('a')],[],new Set([parkedQuestion.id])).map(q=>q.question_id),['live']);
  assert.deepEqual(mergeQuestions(byConversation.get('a'),byConversation.get('a'),new Set([parkedQuestion.id])).length,1,'no duplicates');
}
async function answeredElsewhere() {
  // The chat is not in the list of this window (an older one). Its card was the last word of Needs you until the app was opened again.
  reset(true);parked.items=[{...parkedApproval,conversation_id:'old'}];records.old=[{...approvalRecord,conversation_id:'old'}];
  await mount();await click(needs());
  assert.equal(cards().length,1);
  assert.equal(cards()[0].dataset.needId,'approval:'+parkedApproval.id,'the card itself, not only a line about it');
  // Answered on the phone. Nobody presses "Check again" and no reply ends here.
  parked.items=[];records.old=[{...approvalRecord,conversation_id:'old',state:'allowed',execution_state:'completed',outcome:'done',result:{status:'completed'}}];
  now+=16000;
  for(let round=0;round<4;round++) await flush(async()=>{for(const [id,fn] of [...timers]) if(id.due<=now){timers.delete(id);fn();}});
  await flush();
  assert.equal(cards().length,0);assert.equal(page().querySelector('h1').textContent,'Nothing needs you right now.');
  await unmount();
}
async function olderServer() {
  reset(false);parked.items=[parkedQuestion];await mount();await click(needs());
  assert.equal(count('portal_parked_list'),0,'an older server is not asked');
  assert.equal(page().querySelector('h1').textContent,'Nothing needs you right now.');
  await unmount();
}
async function parkedChecks() {
  reset(true);parked.items=[parkedQuestion,parkedApproval];records.b=[approvalRecord];
  await mount();
  assert.ok(count('portal_parked_list')>=1,'read on connect');
  await click(needs());
  assert.equal(page().querySelector('h1').textContent,'2 things need you');
  const ids=cards().map(c=>c.dataset.needId).sort();
  assert.deepEqual(ids,['approval:'+parkedApproval.id,'question:'+parkedQuestion.id]);
  const question=cards().find(c=>c.dataset.needId==='question:'+parkedQuestion.id);
  assert.match(question.textContent,/Which colour\?/);assert.match(question.textContent,/Assistant · Plan the garden/);
  const approval=cards().find(c=>c.dataset.needId==='approval:'+parkedApproval.id);
  assert.match(approval.textContent,/Builder · Build the garden/);
  // The same question arriving live again (e.g. on reconnect) is not shown twice.
  await emit('question',{conversation_id:'a',question_id:parkedQuestion.id,question:'Which colour?',choices:['red','blue']});
  assert.equal(cards().filter(c=>c.dataset.needId==='question:'+parkedQuestion.id).length,1);
  // Answering uses the existing answer path; the parked answer note replaces "moved on".
  parked.items=[parkedApproval];
  await flush(()=>button('blue',question).click());await flush();
  assert.deepEqual(calls.filter(c=>c.cmd==='portal_answer').map(c=>c.args),[{question_id:parkedQuestion.id,answer:'blue'}]);
  assert.equal(cards().filter(c=>c.dataset.needId.startsWith('question:')).length,0);
  // Answered elsewhere (phone) or auto-denied: the next read drops it, without touching live questions.
  parked.items=[{...parkedQuestion,id:'q-phone',question:'Which bed?'},parkedApproval];
  await click(button('Check again'));
  assert.ok(cards().some(c=>c.dataset.needId==='question:q-phone'));
  await emit('question',{conversation_id:'a',question_id:'q-live',question:'Live question?',choices:[]});
  parked.items=[parkedApproval];
  await click(button('Check again'));
  assert.ok(!cards().some(c=>c.dataset.needId==='question:q-phone'),'no longer parked, so no longer shown');
  assert.ok(cards().some(c=>c.dataset.needId==='question:q-live'),'a live question is kept');
  assert.equal(count('portal_approval_decide')+count('portal_builder_approve_v2'),0,'nothing decided by reading');
  await unmount();
}
(async()=>{
  helperChecks();
  await olderServer();
  await parkedChecks();
  await answeredElsewhere();
  console.log('o1 parked waits ui: ok');
  process.exit(0);
})().catch(e=>{console.error(e);process.exit(1);});
