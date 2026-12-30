let tooLate=false;
const assert=require('node:assert/strict'),{JSDOM}=require('jsdom');
const dom=new JSDOM('<div id="root"></div>',{url:'http://localhost'});
for(const key of ['window','document','HTMLElement','Event','MouseEvent','KeyboardEvent','CustomEvent','localStorage'])global[key]=dom.window[key];
global.IS_REACT_ACT_ENVIRONMENT=true;
const eventModule=require.resolve('@tauri-apps/api/event');
let receive;
require.cache[eventModule]={id:eventModule,filename:eventModule,loaded:true,exports:{listen:async(name,callback)=>{if(name==='portal://event')receive=callback;return ()=>{};}}};
const React=require('react'),{act}=React,{createRoot}=require('react-dom/client');
global.requestAnimationFrame=fn=>setTimeout(fn,0);
const PortalApp=require('../src/portal/PortalApp.tsx').default;
const root=createRoot(document.getElementById('root'));
const $=s=>document.querySelector(s);
async function flush(fn){await act(async()=>{await fn();await new Promise(r=>setTimeout(r,5));});}
const button=name=>[...document.querySelectorAll('button')].find(b=>b.textContent.trim()===name);
const block='\x60\x60\x60bob-builder-approval\n'+JSON.stringify({schema_version:1,conversation_id:'c',approval_id:'a'})+'\n\x60\x60\x60';
const record={schema_version:1,conversation_id:'c',approval_id:'a',kind:'command',summary:'shell_run',
  detail:{command:'check'},mode:'suggest',state:'allowed',expires_at:Date.now()/1000+300,execution_state:'running'};
const offers=['chat.follow','conversations.list','projects.restore'];
const emit=(event,data)=>flush(()=>receive({payload:JSON.stringify({event,data})}));
const frame=data=>emit('wake_turn',{conversation_id:'c',request_id:'q',turn_origin:'user',...data});
const invoke=async(cmd,args)=>{
  switch(cmd){
    case 'portal_connection_get':return {connection_configured:true};
    case 'portal_send':sent.push(args);return {accepted:true,request_id:args.request_id};
    case 'portal_answer':if(tooLate) throw JSON.stringify({code:'gateway_http_409',detail:'question_closed'});return {resolved:false};
    case 'runtime_embedder_status':return {ready:false,selected_model:'4b',recommended_model:'4b'};
    case 'portal_chat_follow':return {chats:[]};
    case 'portal_hello':return {offers,identity:{sub:'fixture',gateway:'fixture',faces:['builder'],may_touch:[],may_not_touch:[],expires_at:'2099-01-01'},server:{version:'test',boot:'test'},gaps:[]};
    case 'portal_catalog':return {faces:[{id:'builder',name:'Builder',allowed:true}],backends:[],models:[],capabilities:{warnings:[],actions:[]}};
    case 'portal_conversations':return {items:[conversation],limit:50,offset:0};
    case 'portal_messages_more':return {items:messages,has_more:false};
    case 'portal_conversation_open':return {conversation,messages,has_more:false};
    case 'portal_pins':return {face_id:null,backend:null,model:null,profile:null,locale:null};
    case 'portal_project_get':throw JSON.stringify({code:'not_found',detail:'Not found',hint:''});
    case 'portal_projects_restore':return {project:{id:'p',is_archived:false}};
    case 'portal_builder_mode_get_v2':return {conversation_id:'c',project_id:'p',mode:'suggest',revision:1,expires_at:null,
      network:{allowlist:[],project_extra:[]},approval_records:[{...record}]};
    case 'portal_builder_approval_get_v2':return {...record};
    case 'store_load':return '[]';
    default:throw JSON.stringify({code:'bad_request',detail:'fixture '+cmd,hint:''});
  }
};
const conversation={id:'c',face_id:'builder',title:'Garden',created_at:'2026-11-16T00:00:00Z'};
const sent=[];
let messages=[],mountNumber=0;
const row=(rid,role='user',extra={},content=rid)=>({role,content,metadata:{request_id:rid,...extra}});
const follow=()=>emit('following',{type:'following',chats:['c'],running:[],offers});
async function mount(rows) {
  messages=rows.map((m,i)=>({...m,id:'m'+i,created_at:new Date(1700000000000+i*1000).toISOString()}));
  await flush(()=>root.render(React.createElement(PortalApp,{key:++mountNumber,invoke,profiles:null,onProfiles:()=>{}})));
  await flush(()=>$('.conversation-list button').click());
  await follow();
}
const retry=id=>[...document.querySelectorAll('[data-message-id="'+id+'"] button')].find(b=>b.textContent==='Try again');
const text=()=>$('.transcript').textContent;
const checks=[];
function check(number,fn){checks.push([number,fn]);}
check(1,async()=>{
  await mount([row('asked'),row('asked','assistant',{kind:'pre_question',stopped_reason:'user'}),
    row('ans','user',{kind:'operator_answer',not_answered:true}),row('wf','user',{kind:'workflow_stage'}),
    row('failed'),row('failed','assistant',{kind:'pre_question',failure:{code:'failed'}}),
    row('q'),row('new'),row('new','assistant')]);
  await frame({type:'generation_stopped',seq:1,final:true,code:'superseded'});
  await follow();
  assert.doesNotMatch(text(),/Bob could not answer this message/);
  await mount(messages);
  assert.doesNotMatch(text(),/Bob could not answer this message/,'reopen a superseded turn');
  await mount([row('older'),{role:'assistant',content:'An answer saved by an older Bob.',metadata:{}},row('lost'),row('new'),row('new','assistant')]);
  assert.equal(text().split('Bob could not answer this message').length-1,1,'only the message without an answer is marked');
  await mount([row('a'),row('a','assistant',{kind:'pre_question',stopped_reason:'connection_closed'})]);
  assert.match(text(),/cut short/);
  assert.doesNotMatch(text(),/Bob could not answer this message/);
});
check(2,async()=>{
  const rows=[row('old'),row('next'),row('next','assistant'),row('last','user',{not_answered:true})];
  await mount(rows);
  await flush(()=>retry('m0').click());
  const first=sent.at(-1);
  assert.equal(first.content,'old');
  assert.notEqual(first.request_id,'old');
  assert.ok(!retry('m0'));
  await mount([...rows,row(first.request_id,'user',{},'old'),row(first.request_id,'assistant')]);
  assert.ok(!retry('m0'),'saved retry survives reopening');
  await mount(rows);
  await flush(()=>retry('m3').click());
  assert.equal(sent.at(-1).request_id,'last');
});
function dimensions(el) {
  let top=0;
  Object.defineProperties(el,{scrollTop:{configurable:true,get:()=>top,set:value=>{top=Math.min(value,el.scrollHeight-el.clientHeight);}},
    clientHeight:{value:200,configurable:true},scrollHeight:{value:800,configurable:true}});
}
check(3,async()=>{
  await mount([row('a'),row('a','assistant')]);
  const el=$('.transcript');dimensions(el);
  await frame({type:'chunk',seq:1,content:'First'});
  assert.equal(el.scrollTop,600);
  // A keyboard or selection scroll can move by just one pixel before a chunk.
  document.body.dispatchEvent(new window.KeyboardEvent('keydown',{key:'ArrowUp',bubbles:true}));el.scrollTop=599;
  await frame({type:'chunk',seq:2,content:' next'});
  await flush(()=>el.dispatchEvent(new Event('scroll')));
  assert.equal(el.scrollTop,599);
  await flush(()=>button('Newest').click());
  Object.defineProperty(el,'scrollHeight',{value:920});
  await flush(()=>el.dispatchEvent(new Event('scroll')));
  assert.equal(el.scrollTop,720,'growth keeps following');
  Object.defineProperty(el,'clientHeight',{value:300});
  el.scrollTop=617; // the browser clamped the old position mid-resize
  await flush(()=>el.dispatchEvent(new Event('scroll')));
  assert.equal(el.scrollTop,620);
});
check(4,async()=>{
  const sentence='Waiting for you to send the guest list.';
  await mount([row('a','assistant',{},sentence+'\nWaiting for you to decide.\n'+block),
    row('b','assistant',{},'Waiting for you to decide.\n'+block.replace('"c"','"elsewhere"'))]);
  assert.ok(text().includes(sentence));
  assert.equal(text().split('Waiting for you to decide.').length,2);
});
const {ProjectsBoard}=require('../src/portal/ProjectsBoard.tsx');
const {createPortalClient}=require('../src/portal/portal-client.ts');
const project={id:'p',name:'Garden',description:'',instructions:'',conversation_count:0};
const board=(client,offers)=>flush(()=>root.render(React.createElement(ProjectsBoard,{key:++mountNumber,client,offers,
  store:{load:async()=>({columns:{},order:[]})},conversations:[],onAssigned:()=>{}})));
check(5,async()=>{
  for(const list of [undefined,['projects.delete']]){
    await board({projects:async()=>({items:[project]})},list);
    await flush(()=>$('.card-main, .selected, tbody tr').click());
    assert.ok(!button('Archive project'));
  }
});
let scrolled=[];
HTMLElement.prototype.scrollIntoView=function(){
  scrolled.push(this);
  if(this.id==='approval-a') {const el=$('.transcript');dimensions(el);el.scrollTop=140;}
};
check(6,async()=>{
  await mount([]);
  for(let i=0;i<2;i++){
    scrolled=[];
    await flush(()=>button('Set up the embedder').click());
    const card=$('.embedder-setup');
    assert.ok(card && !card.closest('details') && scrolled.includes(card));
  }
});
check(7,async()=>{
  const real=window.setTimeout,save=window.Storage.prototype.setItem;
  const timers=[];
  window.setTimeout=(fn,ms,...args)=>ms===8000?timers.push(fn):real(fn,ms,...args);
  const expire=()=>flush(()=>timers.splice(0).forEach(fn=>fn()));
  try {
    await mount([row('retry','user',{not_answered:true})]);
    await frame({type:'reply_so_far',seq:1,text:'Please choose.',steps:[],question:{question_id:'which',question:'Which?',choices:['Roses']}});
    tooLate=true; // The server refuses an answer to a question that has ended.
    await flush(()=>button('Roses').click());
    assert.match(document.body.textContent,/no longer waiting for this answer/);
    assert.doesNotMatch(document.body.textContent,/gateway|HTTP|could not complete/i);
    tooLate=false;
    await flush(()=>button('Roses').click());
    await expire();
    assert.match(document.body.textContent,/no longer waiting for this answer/);
    window.Storage.prototype.setItem=()=>{throw Error('Storage full');};
    await flush(()=>retry('m0').click());
    await expire();
    assert.doesNotMatch(document.body.textContent,/no longer waiting for this answer/);
    assert.match(document.body.textContent,/Keep this window open/);
    await emit('queued',{type:'queued',conversation_id:'c',request_id:'retry',position:1});
    assert.doesNotMatch(document.body.textContent,/Keep this window open/);
  } finally {window.setTimeout=real;window.Storage.prototype.setItem=save;}
});
check(8,async()=>{
  let reads=0, archived=true;
  const client=createPortalClient(async(cmd,args)=>{
    if(cmd==='portal_projects_restore'){archived=false;return {};}
    assert.equal(cmd,'portal_projects');
    if(args?.archived){reads++;return {items:[archived?{...project,is_archived:true}:project]};}
    return {items:[]};
  });
  await board(client,['projects.restore','projects.delete']);
  assert.match($('.project-options').textContent,/Archived projects/);
  await flush(()=>button('Bring it back').click());
  assert.equal(reads,2);
  assert.doesNotMatch($('.project-options').textContent,/Archived projects/);
});
check(9,async()=>{
  record.state=record.execution_state='pending';
  await mount([row('a','assistant',{},block),row('later'),row('later','assistant')]);
  await emit('builder_wait',{conversation_id:'c',waiting:true});
  await flush(()=>$('nav[aria-label="Bob areas"] button[title^="Needs you"]').click());
  await flush(()=>$('.open-need').click());
  assert.equal(document.activeElement.id,'approval-a');
  await frame({type:'chunk',seq:1,content:'more'});
  assert.equal($('.transcript').scrollTop,140);
});
check(10,async()=>{
  const {BuilderReadStore}=require('../src/portal/builder-read-store.ts');
  const calls=[];
  const store=new BuilderReadStore({
    builderModeGet:async()=>{
      calls.push(Date.now());
      const mode=await invoke('portal_builder_mode_get_v2');
      mode.approval_records=calls.length===1?['a','b'].map(approval_id=>({...record,approval_id,state:'allowed',execution_state:'running'})):[];
      return mode;
    },
    builderApprovalGet:async id=>{
      if (id==='b') return {...record,approval_id:id,state:'allowed',execution_state:'completed'};
      throw JSON.stringify({code:'approval_not_found',detail:'Gone'});
    }
  },'c');
  const off=store.subscribe(()=>{},'a');
  try {
    await store.read();assert.ok(store.running);
    await store.read();store.setLive(true);await store.read();
    await new Promise(resolve=>setTimeout(resolve,1550));
    assert.equal(calls.length,2);
    assert.ok(calls[1]-calls[0]>=990);
    assert.ok(!store.running);
    assert.ok(!store.records.has('a'));
    assert.equal(store.records.get('b').execution_state,'completed');
  } finally {off();}
});
(async()=>{
  for(const [n,fn] of checks){
    try {await fn();console.log('ok W5',n);}
    catch(error){console.error('FAIL W5',n,error);process.exitCode=1;}
    await flush(()=>root.render(null));localStorage.clear();sent.length=0;
  }
})().finally(()=>flush(()=>root.unmount()));
