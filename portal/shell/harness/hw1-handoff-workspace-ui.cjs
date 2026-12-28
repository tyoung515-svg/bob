// HW1: a managed Builder hand-off whose first step is a workspace request.
// The permission card must show after the Start click.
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
const faces=['assistant','builder','fixer','orchestrator'].map(id=>({id,name:id[0].toUpperCase()+id.slice(1)}));
const hello={identity:{sub:'hw1',gateway:'fixture',faces,may_touch:[],may_not_touch:[]},server:{},gaps:[]};
hello.operations=Object.fromEntries(['builder.approve','owner.status'].map(op=>[op,{contract_versions:[2],available:true,implemented:true}]));
const block=(tag,a)=>'```'+tag+'\n'+JSON.stringify(a)+'\n```';
const action={type:'handoff',agent:'builder',title:'Build: Marble Run bench',manage:true,brief:'Build the marble bench in a marble-run-bench workspace.'};
let root,calls,sessions,history,serial,requests,records;
const originalTimeout=global.setTimeout,originalClear=global.clearTimeout,timers=new Map();
global.setTimeout=(fn,ms,...args)=>{if(ms>=1000){const id={ms};timers.set(id,fn);return id;}return originalTimeout(fn,ms,...args);};
global.clearTimeout=id=>{if(timers.has(id))timers.delete(id);else originalClear(id);};
const clone=x=>JSON.parse(JSON.stringify(x));
const row=(id,role,content)=>({id,role,content,created_at:new Date(1800000000000+(++serial)*1000).toISOString()});
// Shape of core/builder/store.py card() for a workspace request.
const card=(id,c)=>({schema_version:1,approval_id:id,conversation_id:c,agent:'builder',kind:'workspace',summary:'workspace_create',
  detail:{name:'marble-run-bench',action:'create',root_label:'marble-run-bench',from_project_id:null},
  display:{title:'Create and switch to workspace “marble-run-bench” (empty folder in your lane)',lines:['Permissions reset to Approve. Existing workspace files are kept.'],scope:'Allow once covers only this workspace change.'},
  mode:'approve',expires_at:Date.now()/1000+600,session_until:Date.now()/1000+7200});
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
    case 'portal_builder_mode_get_v2':return {conversation_id:args.conversation_id,project_id:null,mode:'approve',expires_at:null,network:{allowlist:[],project_extra:[]},revision:0,
      approvals:Object.values(records).filter(r=>r.conversation_id===args.conversation_id&&r.state==='pending').map(({state,execution_state,...c})=>c),
      approval_records:clone(Object.values(records).filter(r=>r.conversation_id===args.conversation_id))};
    case 'portal_builder_approval_get_v2':return clone(records[args.approval_id]);
    case 'portal_builder_approve_v2':records[args.approval_id]={...records[args.approval_id],state:'allowed',execution_state:'completed'};return {approval_id:args.approval_id,state:'allowed',execution_state:'completed'};
    default:return {};
  }
}
const flush=async(fn=()=>{})=>act(async()=>{await fn();await new Promise(r=>originalTimeout(r,0));});
const button=(label,scope=document)=>[...scope.querySelectorAll('button')].find(b=>b.textContent===label);
const run=()=>document.querySelector('.managed-run');
async function click(n){assert.ok(n,'click target');await flush(()=>n.click());}
async function emit(event,data){await flush(()=>{for(const fn of listeners)fn({payload:JSON.stringify({event,data})});});}
async function mount(){root=createRoot(document.getElementById('root'));await flush(()=>root.render(React.createElement(PortalApp,{invoke,profiles:null,onProfiles:()=>{}})));await click([...document.querySelectorAll('.conversation-list button')].find(b=>b.textContent.includes('Assistant')));}
(async()=>{
  for(const experience of ['simple','pro']){
    localStorage.clear();timers.clear();calls=[];serial=0;requests=0;records={};
    sessions=[{id:'a',face_id:'assistant',title:'Assistant testing'}];history={a:[row('card','assistant','Both specs are ready.\n'+block('bob-action',action))]};
    localStorage.setItem('bobportal.appearance',JSON.stringify({...DEFAULT_APPEARANCE,experience}));
    await mount();
    assert.ok(document.querySelector('.bob-action-card.handoff-waiting'),'an unclicked hand-off is highlighted');
    assert.equal(button('Start Builder').className,'handoff-start','Start button is the neon one');
    assert.match(document.querySelector('.bob-action-card').textContent,/Starting also lets the Builder create its own folder/);
    await click(button('Start Builder'));
    assert.equal(document.querySelector('.handoff-waiting'),null,'highlight ends once started');
    const c=sessions.find(s=>s.face_id==='builder').id;
    assert.ok(run(),experience+': managed run renders in the hand-off card');
    // What core/builder/service.py emits for a workspace request: the block as a token, then builder_wait.
    records.w={...card('w',c),state:'pending',execution_state:'pending'};
    await emit('chunk',{request_id:'r1',content:'I’ll create the marble-run-bench workspace.\n'});
    await emit('chunk',{request_id:'r1',content:block('bob-builder-approval',card('w',c))+'\n'});
    await emit('builder_wait',{request_id:'r1',agent:'builder',approval_id:'w',waiting:true,expires_at:Date.now()/1000+600});
    await flush(()=>window.dispatchEvent(new CustomEvent('bob-builder-changed',{detail:{conversation_id:c}})));
    const shown=run()?.querySelector('[aria-label="Builder approval"]');
    assert.ok(shown,experience+': the workspace request shows inside the hand-off card');
    // The Start click covers the Builder's first folder request: "Allow for task", once.
    for(let i=0;i<3;i++)await flush();
    const approves=()=>calls.filter(x=>x.cmd==='portal_builder_approve_v2');
    assert.equal(approves().length,1,experience+': the covered request is decided once');
    assert.equal(approves()[0].args.approval_id,'w');assert.equal(approves()[0].args.decision,'allow_session');
    await flush(()=>window.dispatchEvent(new CustomEvent('bob-builder-changed',{detail:{conversation_id:c}})));
    assert.match(run().textContent,/Your Start click covered the Builder's folder/);
    // A second workspace request in the same run still needs the owner.
    records.w2={...card('w2',c),state:'pending',execution_state:'pending'};
    await emit('chunk',{request_id:'r1',content:block('bob-builder-approval',card('w2',c))+'\n'});
    await flush(()=>window.dispatchEvent(new CustomEvent('bob-builder-changed',{detail:{conversation_id:c}})));
    for(let i=0;i<3;i++)await flush();
    assert.equal(approves().length,1,experience+': only the first folder request is covered');
    const stored=JSON.parse(Object.entries(localStorage).find(([k])=>k.startsWith('bob:managed:v1:'))[1]);
    assert.equal(stored[0].autoAllowed,'w','the covered request is remembered across reloads');
    await flush(()=>root.unmount());
  }
  console.log('HW1 UI: PASS');
  process.exit(0);
})().catch(e=>{console.error(e);process.exit(1);});
