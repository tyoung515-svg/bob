// AR1: the Assistant (or Planner) hands research to the Researcher.
// Real PortalApp, face rows in core's /api/faces shape.
const assert=require('node:assert/strict');
const {JSDOM}=require('jsdom');
const dom=new JSDOM('<div id="root"></div>',{url:'http://localhost',pretendToBeVisual:true});
for(const k of ['window','document','HTMLElement','Event','MouseEvent','KeyboardEvent','CustomEvent','localStorage'])global[k]=dom.window[k];
global.requestAnimationFrame=fn=>setTimeout(fn,0);global.IS_REACT_ACT_ENVIRONMENT=true;
const listeners=new Set(),events=require.resolve('@tauri-apps/api/event');
require.cache[events]={id:events,filename:events,loaded:true,exports:{listen:async(_,fn)=>{listeners.add(fn);return()=>listeners.delete(fn);}}};
const React=require('react'),{act}=React,{createRoot}=require('react-dom/client');
const PortalApp=require('../src/portal/PortalApp.tsx').default;
const {DEFAULT_APPEARANCE}=require('../src/portal/SettingsView.tsx');
const {validateAction,HANDOFF_AGENTS}=require('../src/portal/ActionCard.tsx');
const {reportAgent}=require('../src/portal/managed-handoff.ts');
// Dumped from FaceRegistry().list_faces() (core /api/faces) on 2026-12-13, plus the
// gateway's display keys. Note: no `allowed` key, as the real catalog row has none.
const face=(id,name)=>({id,name,avatar:'\u{1f916}',preferred_backend:'',ui_theme:'grey',display_name:null,blurb:null,simple_slot:null,bot:false});
const faces=[face('assistant','Assistant'),face('planner','Planner'),face('builder','Builder'),face('fixer','Fixer'),face('orchestrator','Orchestrator'),face('researcher','Researcher'),face('reviewer','Reviewer')];
const hello={identity:{sub:'ar1',gateway:'fixture',faces,may_touch:[],may_not_touch:[]},server:{},gaps:[]};
hello.operations=Object.fromEntries(['builder.approve','owner.status'].map(op=>[op,{contract_versions:[2],available:true,implemented:true}]));
const block=a=>'```bob-action\n'+JSON.stringify(a)+'\n```';
const action={type:'handoff',agent:'researcher',title:'Compare quantizers',brief:'Compare IQ3 and Q4 quantizers for a 16 GB graphics card; cite the pages you read.'};
// The gateway's _MANAGED_REPORT and core.handoff_status.REPORT both parse this shape.
const GATEWAY_REPORT=/^[^\n]+ report: [^\n]+\nsession: [^\n]+\noutcome: (?:finished|stopped|ran_out_of_time|approval_expired|question_unanswered|error)\nsteps: \d+ \(\d+ failed\)\n--- report ---\n/;
let root,calls,sessions,history,serial,requests,originFace='assistant',originLabel='Assistant';
const originalTimeout=global.setTimeout,originalClear=global.clearTimeout,timers=new Map();
global.setTimeout=(fn,ms,...args)=>{if(ms>=1000){const id={ms};timers.set(id,fn);return id;}return originalTimeout(fn,ms,...args);};
global.clearTimeout=id=>{if(timers.has(id))timers.delete(id);else originalClear(id);};
const clone=x=>JSON.parse(JSON.stringify(x));
const row=(id,role,content)=>({id,role,content,created_at:new Date(1800000000000+(++serial)*1000).toISOString()});
async function invoke(cmd,args){
  calls.push({cmd,args});
  switch(cmd){
    case 'portal_connection_get':return {connection_configured:true};
    case 'portal_hello':return hello;
    case 'portal_catalog':return {faces,models:[],backends:[],capabilities:{actions:[],warnings:[]}};
    case 'portal_conversations':return {items:sessions,limit:50,offset:0};
    case 'portal_conversation_open':return {conversation:sessions.find(c=>c.id===args.id),messages:clone(history[args.id]??[]),has_more:false};
    case 'portal_messages_more':return {items:clone(history[args.id]??[]),has_more:false};
    case 'portal_conversation_new':{const conversation={id:'c'+(++serial),title:args.title,face_id:args.face_id};sessions=[conversation,...sessions];history[conversation.id]=[];return {conversation};}
    case 'portal_pins':return {};
    case 'portal_approvals':return {items:[]};
    case 'portal_owner_status_v2':return {owner_session:{active:true,expires_at:Date.now()/1000+300,allowed_operations:['builder.approve']}};
    case 'pc_poll':return {requests:[],outcomes:{}};
    case 'runtime_repair_status':return {repairable:true,observation:{state:'healthy',observed:'Healthy'}};
    case 'portal_send':{const request_id='r'+(++requests);history[args.conversation_id].push(row('u'+serial,'user',args.content));return {request_id,accepted:true};}
    case 'portal_stop':return {stopped:true,code:'stopped'};
    // Every managed run reads the conversation's Builder record (existing behaviour); none exists here.
    case 'portal_builder_mode_get_v2':return {conversation_id:args.conversation_id,project_id:null,mode:'approve',expires_at:null,network:{allowlist:[],project_extra:[]},revision:0,approvals:[],approval_records:[]};
    default:throw Error('Unexpected AR1 fixture '+cmd);
  }
}
const flush=async(fn=()=>{})=>act(async()=>{await fn();await new Promise(r=>originalTimeout(r,0));});
const button=(label,scope=document)=>[...scope.querySelectorAll('button')].find(b=>b.textContent===label);
const run=()=>document.querySelector('.managed-run');
const sends=()=>calls.filter(c=>c.cmd==='portal_send');
const current=()=>document.querySelector('.thread-title .session-title').textContent;
async function click(n){assert.ok(n,'click target');await flush(()=>n.click());}
async function emit(event,data){await flush(()=>{for(const fn of listeners)fn({payload:JSON.stringify({event,data})});});}
async function mount(){root=createRoot(document.getElementById('root'));await flush(()=>root.render(React.createElement(PortalApp,{invoke,profiles:null,onProfiles:()=>{}})));await click([...document.querySelectorAll('.conversation-list button')].find(b=>b.textContent.includes(originLabel)));}
async function unmount(){await flush(()=>root.unmount());root=null;}
function reset(experience,card=action){localStorage.clear();timers.clear();calls=[];serial=0;requests=0;sessions=[{id:'a',face_id:originFace,title:originLabel+' chat'}];history={a:[row('card','assistant','I can hand this to the Researcher.\n'+block(card))]};localStorage.setItem('bobportal.appearance',JSON.stringify({...DEFAULT_APPEARANCE,experience}));}
(async()=>{
  // Validation: Researcher joins the existing agents; nothing else is widened.
  assert.deepEqual([...HANDOFF_AGENTS],['builder','fixer','orchestrator','researcher']);
  for(const agent of HANDOFF_AGENTS)assert.ok(validateAction(JSON.stringify({...action,agent}),faces),agent+' hand-off is accepted');
  for(const agent of ['reviewer','planner','assistant','Researcher','custom-agent'])assert.equal(validateAction(JSON.stringify({...action,agent}),faces),null,agent+' is not a hand-off agent');
  assert.equal(validateAction(JSON.stringify(action),faces.filter(f=>f.id!=='researcher')),null,'not installed: no card');
  assert.equal(validateAction(JSON.stringify(action),faces.map(f=>f.id==='researcher'?{...f,allowed:false}:f)),null,'outside the token: no card');
  assert.equal(validateAction(JSON.stringify({...action,extra:1}),faces),null);
  for(const origin of ['assistant','planner'])for(const experience of ['simple','pro']){
    originFace=origin;originLabel=origin==='planner'?'Planner':'Assistant';
    reset(experience);await mount();
    assert.equal(sends().length,0,'rendering sends nothing');
    const card=document.querySelector('.bob-action-card');
    assert.ok(card.classList.contains('handoff-waiting'),'unclicked Researcher hand-off is highlighted');
    assert.match(card.textContent,/Researcher/);assert.match(card.textContent,/Compare quantizers/);
    assert.equal(card.querySelector('.handoff-covers'),null,'no Builder folder text on a Researcher card');
    assert.doesNotMatch(card.textContent,/folder/);
    assert.ok(button('Open in Researcher instead',card));
    await click(button('Start Researcher',card));
    assert.equal(document.querySelector('.handoff-waiting'),null);
    const created=calls.filter(c=>c.cmd==='portal_conversation_new');
    assert.equal(created.length,1);assert.deepEqual(created[0].args,{title:action.title,face_id:'researcher'});
    const c=sessions.find(s=>s.face_id==='researcher').id;
    assert.equal(sends().length,1);assert.deepEqual(sends()[0].args,{conversation_id:c,face_id:'researcher',content:action.brief});
    assert.match(current(),new RegExp(originLabel+' chat'),'the owner stays in the originating conversation');
    assert.ok(run(),'managed run renders');assert.doesNotMatch(run().textContent,/covered the Builder/);
    assert.equal(run().querySelector('[aria-label="Builder approval"]'),null,'no Builder approval in a Researcher run');
    await emit('tool_activity',{request_id:'r1',phase:'start',tool:'web_search'});
    await emit('tool_activity',{request_id:'r1',phase:'result',tool:'web_search',ok:true});
    await emit('tool_activity',{request_id:'r1',phase:'start',tool:'web_fetch'});
    await emit('tool_activity',{request_id:'r1',phase:'result',tool:'web_fetch',ok:false});
    const answer='Q4_K_M keeps more accuracy than IQ3_XXS. Read: two pages. Could not open: one.';
    await emit('chunk',{request_id:'r1',content:answer});
    history[c].push({...row('final'+serial,'assistant',answer),metadata:{request_id:'r1'}});
    await emit('complete',{request_id:'r1',message_id:'final'});
    assert.equal(sends().length,2,'one automatic report');
    const report=sends()[1].args;
    assert.equal(report.conversation_id,'a');assert.equal(report.face_id,originFace);
    assert.equal(report.content,`Researcher report: Compare quantizers\nsession: ${c}\noutcome: finished\nsteps: 2 (1 failed)\n--- report ---\n${answer}`);
    assert.match(report.content,GATEWAY_REPORT,'the gateway recognises the report');
    assert.equal(reportAgent(report.content),'Researcher');
    assert.match(document.querySelector('.managed-report summary').textContent,new RegExp('Researcher report sent to '+originLabel));
    await unmount();
    // Open in Researcher instead: the brief waits unsent, as for other agents.
    reset(experience);await mount();await click(button('Open in Researcher instead'));
    assert.equal(sends().length,0);assert.equal(document.getElementById('composer').value,action.brief);assert.match(current(),/Compare quantizers/);
    await unmount();
    // A Builder card keeps its folder text (no narrowing of the existing hand-off).
    reset(experience,{type:'handoff',agent:'builder',title:'Build Dayline',brief:'Build it.'});await mount();
    assert.match(document.querySelector('.bob-action-card').textContent,/Starting also lets the Builder create its own folder/);
    await unmount();
  }
  console.log('AR1 UI: PASS');
  process.exit(0);
})().catch(e=>{console.error(e);process.exit(1);});
