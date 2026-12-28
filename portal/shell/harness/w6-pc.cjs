const assert=require('node:assert/strict'),{JSDOM}=require('jsdom');
const dom=new JSDOM('<div id="root"></div>',{url:'http://localhost'});
for(const key of ['window','document','HTMLElement','Event','MouseEvent','KeyboardEvent','CustomEvent','localStorage'])global[key]=dom.window[key];
global.IS_REACT_ACT_ENVIRONMENT=true;
const eventModule=require.resolve('@tauri-apps/api/event');
let receive;
require.cache[eventModule]={id:eventModule,filename:eventModule,loaded:true,exports:{listen:async(_,callback)=>{receive=callback;return ()=>{};}}};
const React=require('react'),{act}=React,{createRoot}=require('react-dom/client');
global.requestAnimationFrame=fn=>setTimeout(fn,0);
const PortalApp=require('../src/portal/PortalApp.tsx').default;
const root=createRoot(document.getElementById('root'));
const $=s=>document.querySelector(s);
async function flush(fn){await act(async()=>{await fn();await new Promise(r=>setTimeout(r,5));});}
const button=name=>[...document.querySelectorAll('button')].find(b=>b.textContent.trim()===name);
const block='\x60\x60\x60bob-builder-approval\n'+JSON.stringify({schema_version:1,conversation_id:'c',approval_id:'a'})+'\n\x60\x60\x60';
const base={schema_version:1,conversation_id:'c',approval_id:'a',kind:'command',summary:'shell_run',
  detail:{command:'rm Plan.md'},mode:'suggest',state:'allowed',expires_at:Date.now()/1000+300,execution_state:'running'};
const offers=['chat.follow','conversations.list','projects.restore'];
const emit=(event,data)=>flush(()=>receive({payload:JSON.stringify({event,data})}));
const invoke=async(cmd)=>{
  switch(cmd){
    case 'portal_connection_get':return {connection_configured:true};
    case 'portal_owner_status_v2':return {owner_session:{active:true,expires_at:Date.now()/1000+500,allowed_operations:['builder.approve']}};
    case 'portal_builder_approve_v2':return new Promise(resolve=>answer=resolve);
    case 'portal_stop':return {stopped:true};
    case 'runtime_embedder_status':return {ready:false,selected_model:'4b',recommended_model:'4b'};
    case 'portal_chat_follow':return {chats:[]};
    case 'portal_hello':return {offers,operations:{'owner.status':{contract_versions:[2]},'builder.approve':{contract_versions:[2]}},identity:{sub:'fixture',token_type:'human',owner:'fixture',actor:'fixture',gateway:'fixture',faces:['builder'],may_touch:[],may_not_touch:[],expires_at:'2099-01-01'},server:{version:'test',boot:'test'},gaps:[]};
    case 'portal_catalog':return {faces:[{id:'builder',name:'Builder',allowed:true}],backends:[],models:[],capabilities:{warnings:[],actions:[]}};
    case 'portal_conversations':return {items:[conversation],limit:50,offset:0};
    case 'portal_messages_more':return {items:messages,has_more:false};
    case 'portal_conversation_open':return {conversation,messages,has_more:false};
    case 'portal_pins':return {face_id:null,backend:null,model:null,profile:null,locale:null};
    case 'portal_project_get':throw JSON.stringify({code:'not_found',detail:'Not found',hint:''});
    case 'portal_projects_restore':return {project:{id:'p',is_archived:false}};
    case 'portal_builder_mode_get_v2':if(modeError)throw modeError;return {conversation_id:'c',project_id:'p',mode:'suggest',revision:1,expires_at:null,
      network:{allowlist:[],project_extra:[]},approval_records:[{...record}]};
    case 'portal_builder_approval_get_v2':if(modeError)throw modeError;return {...record};
    case 'store_load':return '[]';
    default:throw JSON.stringify({code:'bad_request',detail:'fixture '+cmd,hint:''});
  }
};
const conversation={id:'c',face_id:'builder',title:'Garden',created_at:'2026-11-16T00:00:00Z'};
let record, answer, modeError;
const parked='Waiting for you: Run: rm Plan.md. It is in Needs you; I will continue when you answer.';
const about={title:'Delete files or folders?',facts:[{label:'Command',value:'rm Plan.md'}],risk:'risky',risk_reason:'This can delete files.'};
let messages=[],mountNumber=0;
const row=(rid,role='user',extra={},content=rid)=>({role,content,metadata:{request_id:rid,...extra}});
const follow=()=>emit('following',{type:'following',chats:['c'],running:[],offers});
async function mount(rows,approval={...base,state:'denied',execution_state:'pending'}) {
  record=approval;
  messages=rows.map((m,i)=>({...m,id:'m'+i,created_at:new Date(1700000000000+i*1000).toISOString()}));
  await flush(()=>root.render(React.createElement(PortalApp,{key:++mountNumber,invoke,profiles:null,onProfiles:()=>{}})));
  await flush(()=>$('.conversation-list button').click());
  await follow();
}
const checkRows=[];
const check=(id,fn)=>checkRows.push([id,fn]);
const text=()=>$('.transcript').textContent;
const reply=(content,steps=[])=>row('a','assistant',{steps},content+'\n'+block);
const stopped={...base,state:'stopped',execution_state:'stopped',result:{status:'stopped'}};
check('1 Stop and reopen',async()=>{
  for(const [kind,summary,label,end] of [
    ['command','shell_run','Running a command','run'],
    ['write','fs_delete','Deleting Plan.md','changed'],
    ['edit','checkpoint_restore','Going back to an earlier version','brought back']
  ]) {
    const saved=[reply('Waiting for you to decide.',[{n:1,tool:'web_search',text:'Looked up the weather',ok:false},
      {n:2,tool:summary,text:label,ok:false}])];
    const action={...stopped,kind,summary,detail:{...base.detail,path:'Plan.md'}};
    for(let i=0;i<2;i++) {
      await mount(saved,action);
      assert.doesNotMatch(text(),/already started/);
      assert.ok(text().includes('You stopped this. Nothing was '+end+'.'));
      assert.match($('.step-list li:last-child').textContent,/Not run, you stopped it/);
      assert.equal($('.step-list li:last-child strong'),null);
      assert.match($('.step-list li:first-child').textContent,/Failed/);
    }
  }
  for(const [state,result,started] of [['allowed',{},true],['allowed',{started:false},false],['allowed',{detail:'Stopped before changing the files.'},false],['stopped',{started:true},false],
    ['allowed',{started:true},true],['allowed',{detail:'The command had already started. One file differs.'},true]]) {
    await mount([reply('')],{...stopped,state,result});
    assert.equal(text().includes('already started'),started);
  }
});
check('2 Restore',async()=>{
  for(const [restored,applied,words] of [[false,0,'Nothing could be brought back.'],[false,3,'Went back, but not everything could be brought back.'],[true,3,'Went back to an earlier version']]){
    const detail='Cannot come back: big.zip. Cannot check: .hidden (changed since, no copy).';
    await mount([reply('')],{...base,kind:'edit',detail:{path:'project'},summary:'checkpoint_restore',
      execution_state:'completed',result:{restored,applied,detail}});
    const line=$('.builder-step-line span').textContent;
    assert.ok(line.includes(words.replace(/\.$/,'')),line);
    assert.ok(line.includes(detail));
  }
});
check('4 Late answer and preview',async()=>{
  const original='Waiting for you: please send the guest list.';
  conversation.last_message_preview=parked;
  try {
    for(const [change,expected] of [
      [{state:'denied',execution_state:'pending'},'You said no. Nothing was run.'],
      [{state:'expired',execution_state:'pending'},'Nobody answered in time. Nothing was run.'],
      [stopped,'You stopped this. Nothing was run.'],[{},'Running'],[{execution_state:'completed'},'Approved']
    ]) {
      await mount([row('other','assistant',{},parked+'\n'+block.replace('"c"','"other"')),
        reply(original+'\n'+parked)],{...base,...change});
      const last=$('[data-message-id="m1"]').textContent;
      assert.ok(last.includes(original) && !last.includes(parked) && last.includes(expected),last);
      assert.ok($('[data-message-id="m0"]').textContent.includes(parked));
      await flush(()=>$('.portal-rail [data-id="home"]').click());
      assert.ok($('.tile-page').textContent.includes(expected),$('.tile-page').textContent);
    }
    await mount([row('late','assistant',{},block+'\n'+parked)],{...base,display:{title:'Run: rm Plan.md'},state:'denied',execution_state:'pending'});
    await flush(()=>$('.portal-rail [data-id="home"]').click());
    assert.match($('.tile-page').textContent,/You said no. Nothing was run./);
    await mount([reply(parked+' More text.')]);
    assert.ok(text().includes(parked+' More text.'));
    await mount([reply(parked)],{...base,state:'pending',execution_state:'pending'});
    assert.ok(text().includes(parked));
  } finally {delete conversation.last_message_preview;}
});
check('5 Simple and Pro approvals',async()=>{
  const {looks}=require('../src/portal/look/store.ts');
  await mount([]);
  await flush(()=>button('Settings').click());
  await flush(()=>[...document.querySelectorAll('.settings-nav button')].find(b=>b.textContent.startsWith('Approvals')).click());
  const draft=()=>document.querySelector('[aria-label="Policy draft"]');
  assert.ok(draft().closest('details.set-advanced:not([open])'));
  assert.ok(button('Approvals'));
  const pane=$('.settings-pane').cloneNode(true);
  pane.querySelector('details.set-advanced').remove();
  for(const term of ['message box','Suggest','Approve','Auto','Yolo'])assert.ok(pane.textContent.includes(term),term);
  await flush(()=>looks.change({detail:'pro'}));
  assert.equal(draft().closest('details.set-advanced'),null);
  assert.ok(button('Approvals & scope'));
  await flush(()=>looks.change({detail:'simple'}));
});
check('6 Fold in place',async()=>{
  await mount([row('long','user',{},'abc '.repeat(2000)),row('next')]);
  await flush(()=>button('Show all').click());
  const el=$('.transcript'),rect=HTMLElement.prototype.getBoundingClientRect;
  Object.defineProperties(el,{scrollTop:{value:2200,writable:true},scrollHeight:{value:5000},clientHeight:{value:500}});
  HTMLElement.prototype.getBoundingClientRect=function(){
    if(this.classList.contains('expand-message'))return {top:(this.textContent==='Show less'?2450:950)-el.scrollTop,height:30};
    return {top:0,bottom:500};
  };
  try {
    await flush(()=>button('Show less').click());
    assert.equal(button('Show all').getBoundingClientRect().top,250);
  } finally {HTMLElement.prototype.getBoundingClientRect=rect;}
});
check('7 H14 Archived project',async()=>{
  conversation.archived_project_id='p';
  try {
    modeError=JSON.stringify({code:'gateway_http_409',detail:'builder_project_binding_changed'});
    await mount([reply('')]);
    assert.match(document.body.textContent,/This project is archived/);
    assert.doesNotMatch(document.body.textContent,/Reconnecting/);
    modeError=JSON.stringify({code:'timeout_no_reply',detail:'timeout'});
    await mount([reply('')]);
    assert.match(document.body.textContent,/Reconnecting/);
  } finally {delete conversation.archived_project_id;modeError=null;}
});
const pending={...base,state:'pending',execution_state:'pending',about};
check('7 H15 Tall card',async()=>{
  await mount([reply('')],pending);
  const el=$('.transcript'),card=el.querySelector('.builder-pending');
  Object.defineProperties(el,{scrollTop:{value:600,writable:true},scrollHeight:{value:800},clientHeight:{value:200}});
  el.getBoundingClientRect=()=>({top:50,bottom:250,height:200});
  card.getBoundingClientRect=()=>({top:450-el.scrollTop,bottom:830-el.scrollTop,height:380});
  await flush(()=>el.dispatchEvent(new Event('scroll')));
  assert.equal(card.getBoundingClientRect().top,50);
});
check('7 H16 Stop during Approve',async()=>{
  await mount([reply('')],pending);
  await flush(()=>button('Approve').click());
  assert.ok(answer,'approval call in flight');
  record={...base,about};
  await flush(()=>window.dispatchEvent(new CustomEvent('bob-builder-changed',{detail:{conversation_id:'c'}})));
  await flush(()=>button('Stop').click());
  record={...base,execution_state:'stopped',result:{status:'stopped',started:true}};
  // The response may just acknowledge permission, with no execution details.
  await flush(()=>answer({approval_id:'a',state:'allowed'}));
  assert.doesNotMatch(document.body.textContent,/Approved\./);
  // The pending card unmounts when the running step replaces it. W5 polls in a second.
  await flush(()=>new Promise(resolve=>setTimeout(resolve,1200)));
  assert.match(text(),/already started/);
  assert.doesNotMatch(document.body.textContent,/Approved\./);
});
(async()=>{
  for(const [id,run] of checkRows) {
    try {await run();console.log('PASS',id);}
    catch(e){console.error('FAIL',id,e);process.exitCode=1;}
  }
  await flush(()=>root.unmount());
})().catch(e=>{console.error(e);process.exitCode=1;});
