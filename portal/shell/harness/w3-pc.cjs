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
const {waitingUntil,builderActionLine}=require('../src/portal/BuilderApprovalCard.tsx');
const {DateField,TimeField}=require('../src/portal/CalendarFields.tsx');
const {ymd}=require('../src/portal/calendar.ts');
const root=createRoot(document.getElementById('root'));
const $=s=>document.querySelector(s);
async function flush(fn){await act(async()=>{await fn();await new Promise(r=>setTimeout(r,5));});}
const button=name=>[...document.querySelectorAll('button')].find(b=>b.textContent.trim()===name);
const key=(el,key)=>flush(()=>el.dispatchEvent(new KeyboardEvent('keydown',{key,bubbles:true})));

// As the server sends the chat of an archived project.
const conversation={id:'c',face_id:'builder',project_id:null,archived_project_id:'p',title:'Garden',last_message_preview:'Waiting for you. Old request.',created_at:'2026-11-16T00:00:00Z'};
const block='\x60\x60\x60bob-builder-approval\n'+JSON.stringify({schema_version:1,conversation_id:'c',approval_id:'a'})+'\n\x60\x60\x60';
const warning='Going back does not cover: Trip.jpg.';
const messages=[
  {id:'u',role:'user',content:'Make a note'},
  {id:'s',role:'assistant',content:'I saved the note.\nPick one\n- Roses\n- Lilies',metadata:{steps:[1,2].map(n=>({n,text:'Changed hello.txt',warning}))}},
  {id:'u2',role:'user',content:'Check it'},
  {id:'s2',role:'assistant',content:'Waiting for you to decide.\n'+block},
  {id:'u3',role:'user',content:'One more note'},
  {id:'s3',role:'assistant',content:'Done.\n'+block.replace('"a"','"b"')}
].map((m,i)=>({...m,created_at:new Date(1700000000000+i*1000).toISOString()}));
const record={schema_version:1,conversation_id:'c',approval_id:'a',kind:'command',summary:'shell_run',
  detail:{command:'check'},mode:'suggest',state:'allowed',expires_at:Date.now()/1000+300,execution_state:'running'};
const write={...record,approval_id:'b',kind:'write',summary:'fs_write',detail:{path:'second.txt'},execution_state:'completed'};
const calls=[];
const offers=['chat.follow','conversations.list','projects.restore'];
const emit=(event,data)=>flush(()=>receive({payload:JSON.stringify({event,data})}));
const frame=data=>emit('wake_turn',{conversation_id:'c',request_id:'q',turn_origin:'user',...data});
const invoke=async(cmd,args)=>{
  calls.push(cmd);
  switch(cmd){
    case 'portal_connection_get':return {connection_configured:true};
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
      network:{allowlist:[],project_extra:[]},approval_records:record.execution_state==='running'?[write,{...record}]:[write]};
    case 'portal_builder_approval_get_v2':return {...record};
    case 'portal_stop':
      record.execution_state='stopped';
      record.result={detail:'The command had already started. Two files changed.'};
      return {stopped:true};
    case 'store_load':return '[]';
    default:throw JSON.stringify({code:'bad_request',detail:'fixture '+cmd,hint:''});
  }
};
(async()=>{
  const day=n=>new Date(2027,0,n,12).getTime();
  assert.match(waitingUntil(day(27),day(1)),/^Waiting until January 27$/);
  assert.match(waitingUntil(day(2),day(1)),/January 2 at/);
  assert.match(waitingUntil(day(1),day(1)-1000),/^Expires at/);
  assert.equal(builderActionLine({...record,summary:'checkpoint_restore',execution_state:'completed',
    result:{status:'completed',detail:'Cannot come back: photo.jpg'}}),'Went back to an earlier version. Cannot come back: photo.jpg');
  await flush(()=>root.render(React.createElement(PortalApp,{invoke,profiles:null,onProfiles:()=>{}})));
  await flush(()=>$('.conversation-list button').click());
  await emit('following',{type:'following',chats:['c'],running:[],offers});
  assert.match($('.reply-progress').textContent,/Running/);
  assert.doesNotMatch($('.transcript').textContent,/Waiting for you/);
  assert.equal(document.querySelectorAll('.receipt-warning').length,1);
  assert.equal($('.receipt-warning').closest('details'),null);
  assert.match($('.reply-steps').textContent,/Changed hello.txt/);
  assert.match($('.reply-changes').textContent,/Changed hello.txt/);
  assert.match($('.transcript').textContent,/Wrote second.txt/);
  assert.ok(!button('Open result') && !button('Save to Library'));
  assert.ok(!button('Stop').disabled);
  await flush(()=>button('Stop').click());
  const after=calls.slice(calls.indexOf('portal_stop')+1);
  assert.ok(after.includes('portal_builder_mode_get_v2') && after.includes('portal_builder_approval_get_v2'));
  assert.match($('.transcript').textContent,/Two files changed/);
  assert.doesNotMatch($('.transcript').textContent,/running|Waiting for you/i);
  assert.ok(!button('Stop'));
  await flush(()=>button('Bring it back').click());
  assert.ok(calls.includes('portal_projects_restore'));
  assert.ok(!button('Bring it back'));

  const editor=$('#composer');
  await flush(()=>{
    Object.getOwnPropertyDescriptor(window.HTMLTextAreaElement.prototype,'value').set.call(editor,'Keep this');
    editor.dispatchEvent(new Event('input',{bubbles:true}));
  });
  await flush(()=>button('Roses').click());
  assert.equal(editor.value,'Keep this\nRoses');
  messages.push(...['first','second','q'].map((id,i)=>({id,role:'user',content:id,metadata:{request_id:id},
    created_at:new Date(1700000100000+i*1000).toISOString()})));
  await emit('following',{type:'following',chats:['c'],running:[],offers});
  const retries=()=>[...document.querySelectorAll('.msg.user button')].filter(b=>b.textContent==='Try again');
  assert.equal(retries().length,3,'every unanswered message');
  await frame({type:'reply_so_far',seq:1,text:'I need one thing from you.',steps:[],updated_at:new Date().toISOString(),
    question:{question_id:'which',question:'Which hotel do you want?',choices:[]}});
  assert.equal(retries().length,2,'no retry on the active question');
  assert.match(document.body.textContent,/Which hotel/);
  await flush(()=>button('Stop').click());
  await frame({type:'generation_stopped',seq:2,final:true,code:'user_stopped'});
  assert.equal($('.transcript blockquote')?.textContent,'Which hotel do you want?');

  await flush(()=>$('.portal-rail [data-id="home"]').click());
  assert.doesNotMatch($('.tile-page').textContent,/Old request/);
  assert.match($('.tile-page').textContent,/Stopped/);

  const {BuilderApprovalCards}=require('../src/portal/BuilderApprovalCard.tsx');
  const client={builderModeGet:async()=>({...await invoke('portal_builder_mode_get_v2'),approval_records:[{...record,result:{started:true}}]})};
  await flush(()=>root.render(React.createElement(BuilderApprovalCards,{content:block,client,conversationId:'c',scope:'test'})));
  assert.match(document.body.textContent,/The command had already started. It may have changed files. Say "go back" to undo./);
  for(const [type,value] of [[DateField,ymd(new Date())],[TimeField,'19:08']]){
    await flush(()=>root.render(React.createElement(type,{label:'Start',value,onChange:()=>{}})));
    await flush(()=>button('Pick').click());
    const selected=$('[aria-pressed="true"]');
    assert.ok(selected);
    if(type===DateField) assert.equal(selected.getAttribute('aria-current'),'date');
    await key($('input'),'ArrowDown');
    assert.equal(document.activeElement,selected);
    await key(selected,'ArrowRight');
    assert.notEqual(document.activeElement,selected);
    await key(document.activeElement,'Escape');
    assert.equal(document.activeElement,$('input'));
    assert.ok(!$('[role=group]'));
  }
  const {ProjectsBoard}=require('../src/portal/ProjectsBoard.tsx');
  const project={id:'p',name:'Garden',description:'',instructions:'',conversation_count:0};
  let archived=false;
  const offersForBoard=['projects.delete','projects.restore'];
  const projects={archivedProjects:async()=>archived?[{...project,is_archived:true}]:[],projects:async()=>({items:archived?[]:[project]}),
    projectDelete:async id=>{assert.equal(id,'p');archived=true;},
    projectRestore:async id=>{assert.equal(id,'p');archived=false;}};
  await flush(()=>root.render(React.createElement(ProjectsBoard,{client:projects,offers:offersForBoard,
    store:{load:async()=>({columns:{},order:[]})},conversations:[],onAssigned:()=>{}})));
  await flush(()=>$('.card-main, .selected, tbody tr').click());
  await flush(()=>button('Archive project').click());
  assert.equal(archived,true);
  await flush(()=>button('Bring it back').click());
  assert.equal(archived,false);
  archived=true;
  const list={...projects,projects:async()=>({items:[{...project,is_archived:archived}]})};
  await flush(()=>root.render(React.createElement(ProjectsBoard,{client:list,offers:offersForBoard,
    store:{load:async()=>({columns:{},order:[]})},conversations:[],onAssigned:()=>{}})));
  assert.match($('.project-options').textContent,/Archived projects/);
  await flush(()=>$('.project-options summary').click());
  await flush(()=>button('Bring it back').click());
  assert.equal(archived,false);
  console.log('W3 desktop checks passed');
})().catch(e=>{console.error(e);process.exitCode=1;}).finally(()=>flush(()=>root.unmount()));
