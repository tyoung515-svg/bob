// Two isolated PC windows, one in-memory server. Only the local Vite origin is reachable.
import { createServer } from 'vite';
import { createRequire } from 'node:module';
import { homedir } from 'node:os';
import { resolve } from 'node:path';
import { mkdir, writeFile } from 'node:fs/promises';
import assert from 'node:assert/strict';
import { measure } from './chat-measure.mjs';
const require = createRequire(import.meta.url);
const { chromium } = require(resolve(homedir(),'Projects/napkincraft/node_modules/playwright-core'));
const { routes } = require('../../work-shared/examples.json');
const dir = resolve(process.env.P9_SHOTS_DIR ?? (process.argv[2]==='--fix' ? './shots/p9-fix' : './shots/p9'));
await mkdir(dir,{recursive:true});
const vite = await createServer({server:{host:'127.0.0.1',port:0,strictPort:false,hmr:false,fs:{allow:[resolve('..')]}}});
await vite.listen();
const origin = vite.resolvedUrls.local[0];
const offers = ['conversations.list','conversations.get','messages.page','conversations.seen','queue.list','queue.change','queue.remove',
  'conversations.preferences.get','conversations.preferences.update'];
const id = 'assistant';
const at = '2026-12-27T02:20:00Z';
const iso = seconds => new Date(Date.parse(at)+seconds*1000).toISOString();
const step = {n:1,tool:'web_search',text:'Checked the market opening times',since:iso(-260),ms:9000,ok:true};
const suggest = 'Which stalls have fresh fruit in the morning?';
const rows = [], errors = [];
let browser;
function server() {
  const pages = new Set(), calls = [], chats = new Map();
  const faces = ['Assistant','Builder','Planner'].map(name => ({id:name.toLowerCase(),name,allowed:true}));
  for (const [i,face] of faces.entries()) chats.set(face.id, {id:face.id,face_id:face.id,unread:false,
    title:['Weekend market','Market map','Recipe ideas'][i],updated_at:iso(-320-i),created_at:iso(-410)});
  const messages = [
    {id:'q',role:'user',content:'Where can we get coffee at the market?',created_at:iso(-370)},
    {id:'a',role:'assistant',content:'Try the courtyard next to the bookshop. There are tables in the shade.',
      created_at:iso(-320),metadata:{steps:[step],suggestion:{text:suggest,send:true}}},
  ];
  const preferences = structuredClone(routes.find(r => r.op==='conversations.preferences.get').answer);
  preferences.choices.push({...preferences.choices[0],backend:'valley',label:'Valley / Fjord Flash'});
  preferences.effort.choices=['low','medium','high','xhigh','max','ultra'];
  const hello = {identity:{sub:'sample',gateway:'fixture',faces,may_touch:[],may_not_touch:[]},
    operations:Object.fromEntries(offers.map(name => [name,{contract_versions:[1]}])),server:{},gaps:[],offers};
  const queue = [];
  let seq=100, running=null, version=1;
  const send = async (page,frame) => page.evaluate(frame => fixtureEvent({
    event:['following','queued','reply_suggestion','work_changed','waiting_changed'].includes(frame.type)?frame.type:'wake_turn',data:frame
  }),frame);
  const emit = frame => Promise.all([...pages].map(page => send(page,frame)));
  const change = kind => emit({type:'work_changed',kind,id});
  const api = {pages,calls,chats,queue,messages,emit,change,send,hello,delay:{},approvals:[],
    get running() {return running;},
    async begin(rid='from-phone',text='The fruit stalls are by the west gate.',age=3) {
      running = {type:'reply_so_far',conversation_id:id,request_id:rid,seq:++seq,turn_origin:'owner',
        text,started_at:iso(-240),updated_at:iso(-age),steps:[step],face_id:id};
      chats.get(id).running=true;
      await emit(running);
    },
    async notice() {
      await emit({...running,type:'error',seq:++seq,code:'upstream_error',message:'Trying again.'});
    },
    async chunk(text) {
      running.seq=++seq;
      running.text+=text;
      const frame={...running,type:'chunk',content:text};
      await emit(frame); await emit(frame);
    },
    async finish(kind='message_complete') {
      const mid='answer-'+seq;
      messages.push({id:mid,created_at:iso(seq),role:'assistant',content:running.text,
        metadata:{steps:running.steps,request_id:running.request_id,...(kind==='generation_stopped'?{stopped_reason:'user'}:{})}});
      Object.assign(chats.get(id),{running:false,unread:true,updated_at:iso(seq)});
      const frame={...running,type:kind,message_id:mid,seq:++seq,final:true};
      running=null;
      await emit(frame); await emit(frame);
    },
    async invoke(page,cmd,args) {
      calls.push({page,cmd,args,at:Date.now()});
      if (api.delay[cmd]) await new Promise(r=>setTimeout(r,api.delay[cmd]));
      const override=await api.hook?.(page,cmd,args);
      if (override!==undefined) return override;
      const chat=chats.get(args.id);
      const log=args.id===id ? messages : [];
      switch (cmd) {
        case 'portal_hello': return api.hello;
        case 'portal_reconnect': return {hello:api.hello,target:'fixture'};
        case 'portal_approvals': return {items:api.approvals};
        case 'portal_parked_list': return {items:[],undelivered:[],park_seconds:null,live_wait:90};
        case 'portal_catalog': return {faces,models:[],backends:[],capabilities:{operations:hello.operations}};
        case 'portal_conversations': return {items:[...chats.values()],total:chats.size};
        case 'portal_conversation_open': return {conversation:chat,messages:log.slice(-50),has_more:log.length>50};
        case 'portal_messages_more': {
          const end=args.before ? log.findIndex(m=>m.id===args.before) : log.length;
          return {items:log.slice(Math.max(0,end-50),end),has_more:end>50};
        }
        case 'portal_chat_follow': {
          if (api.refuse) throw new Error(JSON.stringify({code:'operation_unavailable',detail:'Unavailable.'}));
          pages.add(page);
          await send(page,{type:'following',offers,chats:args.chats,running:running?[running]:[]});
          if (running) await send(page,{...running,text:args.chats.includes(id)?running.text:null});
          return args;
        }
        case 'portal_queue_list': return {items:args.id===id?queue:[],stamp:String(version),total:queue.length};
        case 'portal_queue_change':
        case 'portal_queue_remove': {
          const i=queue.findIndex(q=>q.request_id===args.request_id);
          const [item]=queue.splice(i,1);
          if (cmd==='portal_queue_change') {
            if (args.content) item.content=args.content;
            queue.splice(args.now?0:i,0,item);
          }
          queue.forEach((q,i)=>q.position=i+1);
          version++;
          await change('queue');
          if (api.loseChange) { api.loseChange=false; throw Error('lost acknowledgement'); }
          return {item};
        }
        case 'portal_conversation_seen':
          chat.unread=false; await change('chat'); return {conversation_id:chat.id,unread:false};
        case 'portal_conversation_preferences_get': return preferences;
        case 'portal_conversation_preferences_update': {
          const {model,effort}=args.patch;
          if (model!==undefined) {
            preferences.effective=model?{...preferences.choices.find(c=>c.backend===model.backend),source:'conversation'}:preferences.automatic;
            preferences.effort.choices=model?.backend==='local'?[]:['low','high'];
          } else preferences.effort.value=effort;
          return preferences;
        }
        case 'portal_send': {
          if (api.loseSend) { api.loseSend=false; return new Promise(()=>{}); }
          const {request_id,content,conversation_id}=args;
          if (api.immediate) {
            messages.push({id:'user-'+seq,role:'user',content,created_at:iso(seq),metadata:{request_id}});
            await api.begin(request_id,'Here is a start.');
            return {request_id,accepted:true};
          }
          const item={request_id,content,conversation_id,mine:true,position:queue.length+1};
          if (!queue.some(q=>q.request_id===request_id)) queue.push(item);
          version++;
          await send(page,{...item,type:'queued',code:'turn_queued'});
          await change('queue');
          return {request_id,accepted:true};
        }
        case 'portal_stop': return {stopped:true};
      }
    }
  };
  return api;
}
async function windowFor(api,width=1440,size=100,theme='dark') {
  const page=await browser.newPage({viewport:{width,height:900},timezoneId:'Asia/Jakarta',locale:'en-US',colorScheme:theme,reducedMotion:'reduce'});
  page.setDefaultTimeout(9000);
  page.on('pageerror',e=>errors.push(e.message));
  await page.route('**/*',route=>route.request().url().startsWith(origin)?route.continue():route.abort());
  await page.clock.setFixedTime(new Date(at));
  if (api) {
    await page.exposeFunction('routeChat',(cmd,args)=>api.invoke(page,cmd,args));
    await page.addInitScript(() => {
      window.fixtureOverride=(cmd,args)=>/^portal_(hello|catalog|reconnect|conversations|conversation_open|messages_more|conversation_seen|chat_follow|queue_.*|send|stop|approvals|parked_list|decided_list|decided_open|today|conversation_preferences_.*)$/.test(cmd)?
        window.routeChat(cmd,args):undefined;
    });
  }
  await page.goto(origin+'harness/look.html');
  await page.locator('.portal-rail [data-id="agents"]').click();
  await page.locator('.agent-row').first().waitFor({state:'attached'});
  await page.evaluate(async size=>{ const {looks}=await import('/src/portal/look/store.ts'); await looks.change({type:{size}}); },size);
  return page;
}
const btn=(page,name)=>page.getByRole('button',{name,exact:true}).first();
const box=page=>page.locator('#composer');
async function open(page,name='Assistant') {
  if (!await page.locator('.portal-sidebar').isVisible()) await btn(page,'Expand conversation list').click();
  await page.locator('.agent-row').filter({hasText:name}).first().click();
  await page.locator('#composer:enabled').waitFor();
}
async function shot(page,theme,width,size,state) {
  await page.mouse.move(0,0);
  await page.evaluate(()=>document.fonts.ready);
  await page.waitForTimeout(150);
  const file=[theme,width,size,state].join('-')+'.png';
  const audit=await page.evaluate(measure);
  assert.deepEqual(audit.size,[width,900]);
  assert.deepEqual(errors,[]);
  await page.screenshot({path:resolve(dir,file),animations:'disabled',caret:'hide'});
  rows.push({file,...audit});
  if(audit.overflow.length) console.log(file,audit.overflow);
}
async function pictures(theme,width,size) {
  const api=server();
  api.chats.get('builder').unread=true;
  const page=await windowFor(api,width,size,theme);
  await open(page);
  const capture=state=>shot(page,theme,width,size,state);
  await page.locator('.suggestion-send:enabled').waitFor();
  await capture('suggested');
  await btn(page,'Send').click();
  await capture('undo');
  await btn(page,'Undo').click();
  await page.locator('.model-menu summary').click();
  await page.locator('.chat-choices').first().waitFor();
  await capture('models');
  await page.keyboard.press('Escape');
  await box(page).fill('');
  api.messages.push({id:'phone',role:'user',content:suggest,created_at:iso(-242),metadata:{request_id:'from-phone'}});
  await api.begin();
  await page.locator('.msg.user').filter({hasText:suggest}).waitFor();
  await page.getByText('Working 4 min · last update 3 s ago').waitFor();
  await capture('working');
  await box(page).fill('Can we get breakfast there too?');
  await box(page).press('Enter');
  await page.getByText('Runs next').waitFor();
  await capture('waiting');
  await page.clock.setFixedTime(new Date(iso(60)));
  await btn(page,'Check again').waitFor();
  await capture('quiet');
  await btn(page,'Check again').click();
  await btn(page,'Edit').click();
  await capture('editing');
  assert(await page.locator('.waiting-message').evaluate(el => {
    const box=el.getBoundingClientRect(), clip=el.closest('.transcript').getBoundingClientRect();
    return box.top >= clip.top-1 && box.bottom <= clip.bottom+1;
  }), 'editing controls are inside the transcript');
  await page.close();
  console.log(theme,width,size,'passed');
}
async function checks() {
  const api=server();
  const one=await windowFor(api), two=await windowFor(api);
  await open(one); await open(two);
  const sends=()=>api.calls.filter(c=>c.cmd==='portal_send');
  const field=box(one);
  await field.press('Enter');
  assert.equal(await btn(one,'Undo').count(),0);
  await one.locator('.suggestion-send:enabled').waitFor();
  await field.press('Enter');
  await btn(one,'Undo').click();
  assert.equal(await field.inputValue(),suggest);
  await field.fill(''); await field.press('Tab');
  assert.equal(await field.inputValue(),suggest);
  await field.fill(''); await field.click();
  assert.equal(await field.inputValue(),suggest);
  await field.fill(''); await field.press('X');
  assert.equal((await field.inputValue()).toLowerCase(),'x');
  await field.fill('');
  await one.locator('.suggestion-send:enabled').waitFor();
  await btn(one,'Send').click();
  await one.waitForTimeout(2500);
  assert.equal(sends().length,0);
  await one.getByText('Runs next').waitFor();
  assert.equal(sends()[0].args.content,suggest);
  assert.equal(sends()[0].args.when_busy,'queue');
  await two.getByText('Runs next').waitFor();
  await btn(two,'Edit').click();
  await two.getByLabel('Edit waiting message').fill('Changed on the other PC');
  await btn(two,'Save').click();
  await one.getByText('Changed on the other PC').waitFor();
  await btn(one,'Stop and send this').click();
  await one.waitForTimeout(200);
  assert(api.calls.find(c=>c.cmd==='portal_queue_change'&&c.args.now));
  api.loseChange=true;
  await btn(one,'Remove').click();
  await one.getByText('Runs next').waitFor({state:'hidden'});
  assert.equal(api.queue.length,0);
  console.log('Two windows, queue changes, lost remove receipt and suggestion controls passed');
  api.messages.at(-1).metadata.suggestion.send=false;
  await open(one);
  await one.locator('.suggestion-send:enabled').waitFor();
  await btn(one,'Send').click();
  assert.equal(await field.inputValue(),suggest);
  assert.equal(sends().length,1);
  await field.fill('');
  await api.begin();
  await api.chunk(' Look for the yellow awning.');
  for (const page of [one,two]) {
    await page.getByText('The fruit stalls are by the west gate. Look for the yellow awning.').waitFor();
    assert.equal(await page.locator('.suggestion-send').count(),0);
  }
  await one.evaluate(()=>fixtureEvent({event:'wake_listener',data:{connected:false}}));
  api.pages.delete(one);
  await api.chunk(' The path is covered.');
  await one.evaluate(()=>fixtureEvent({event:'wake_listener',data:{connected:true}}));
  await one.getByText(/The path is covered/).waitFor();
  await one.reload(); await one.locator('.portal-rail [data-id="agents"]').click(); await one.locator('.agent-row').first().waitFor();
  await open(one);
  await one.getByText(/The path is covered/).waitFor();
  await btn(one,'Stop').click();
  assert.equal(api.calls.findLast(c=>c.cmd==='portal_stop').args.request_id,'from-phone');
  await api.finish('generation_stopped');
  await one.getByText('You stopped this.').waitFor();
  assert.equal(await one.locator('.reply-progress').count(),0);
  assert.equal(await one.getByText(/The path is covered/).count(),1);
  console.log('Duplicate frames, restart, lost connection and request-specific Stop passed');
  await one.locator('.model-menu summary').click();
  await one.getByRole('button',{name:/Automatic.*Fjord/}).click();
  await one.waitForTimeout(150);
  assert.equal(api.calls.findLast(c=>c.cmd==='portal_conversation_preferences_update').args.patch.model,null);
  await one.getByRole('button',{name:/Cedar 8B/}).click();
  await one.locator('#portal-chat-effort').waitFor({state:'hidden'});
  await one.keyboard.press('Escape');
  api.loseSend=true;
  await field.fill('Check the bookshop hours'); await field.press('Enter');
  await one.getByText('Runs next').waitFor({timeout:15000});
  assert.equal(sends().length,3);
  assert.equal(sends()[1].args.request_id,sends()[2].args.request_id);
  console.log('Model choices, hidden effort and lost send receipt with same-id retry passed');
  await one.close(); await two.close();
  await edges();
}
async function edges(){
  const saved=server();
  delete saved.messages[1].metadata.suggestion;
  const pc=await windowFor(saved);
  await open(pc);
  await pc.locator('.msg.assistant').waitFor();
  const line={type:'reply_suggestion',conversation_id:id,message_id:'a',text:suggest,send:true};
  await saved.emit({...line,message_id:'older'});
  assert.equal(await pc.locator('.suggestion-send').count(),0);
  await saved.emit(line);
  await pc.locator('.suggestion-send:enabled').waitFor();
  await btn(pc,'Send').click();
  await saved.begin();
  await pc.locator('.reply-progress').waitFor();
  await pc.waitForTimeout(3100);
  assert(!saved.calls.find(c=>c.cmd==='portal_send'),'a newer turn cancels Undo delivery');
  await saved.notice();
  await pc.getByText('Trying again.').waitFor();
  assert.equal(await pc.locator('.reply-progress').count(),1);
  await saved.chunk(' Follow the signs.');
  await saved.finish();
  await pc.locator('.reply-progress').waitFor({state:'hidden'});
  assert.equal(await pc.locator('.suggestion-send').count(),0);
  await saved.emit({...line,message_id:saved.messages.at(-1).id});
  await pc.locator('.suggestion-send:enabled').waitFor();
  await pc.evaluate(async()=>{const {looks}=await import('/src/portal/look/store.ts');await looks.change({composer:{suggest:{show:false}}});});
  await pc.locator('.suggestion-send').waitFor({state:'hidden'});
  await pc.evaluate(async()=>{const {looks}=await import('/src/portal/look/store.ts');await looks.change({composer:{suggest:{show:true},accept:{wide:'button'}}});});
  await pc.locator('.suggestion-send:enabled').waitFor();
  await box(pc).press('Enter');
  assert.equal(await btn(pc,'Undo').count(),0);
  await pc.setViewportSize({width:520,height:900});
  await pc.evaluate(async()=>{const {looks}=await import('/src/portal/look/store.ts');await looks.change({type:{size:160}});});
  const longLine='Could we visit the bookshop after breakfast and walk back through the covered market before it starts to rain?';
  await saved.emit({...line,message_id:saved.messages.at(-1).id,text:longLine});
  await pc.locator('.suggestion-send:enabled').waitFor();
  await btn(pc,'Send').click();
  assert.equal(await box(pc).inputValue(),longLine,'three lines only fill');
  await box(pc).fill('');
  await saved.begin('restart','This part survived.');
  await pc.getByText('This part survived.').waitFor();
  await pc.evaluate(()=>fixtureEvent({event:'transport_fault',data:{code:'transport_unavailable',detail:'Fixture disconnected.'}}));
  saved.pages.delete(pc);
  await saved.finish();
  await pc.locator('.reply-progress').waitFor({state:'hidden'});
  await pc.getByText('This part survived.').waitFor();
  assert.equal(await pc.getByText('This part survived.').count(),1);
  await pc.close();
  console.log('Live suggestion, cancellation, notice, settings, wrapping and missed final on broker reconnect passed');
  const old=await windowFor(null);
  await open(old); await box(old).fill('Old chat'); await box(old).press('Enter');
  await old.waitForFunction(()=>fixtureSends.length===1);
  assert.equal(await old.evaluate(()=>('when_busy' in fixtureSends[0]||'request_id' in fixtureSends[0])),false);
  await old.close();
  const refused=server();
  refused.refuse=true;
  const older=await windowFor(refused);
  await open(older);
  await box(older).fill('An ordinary send');
  await box(older).press('Enter');
  await older.waitForTimeout(200);
  const legacy=refused.calls.find(c=>c.cmd==='portal_send').args;
  assert(!('when_busy' in legacy || 'request_id' in legacy));
  await older.close();

  const direct=server();
  direct.immediate=true;
  const other=await windowFor(direct);
  await open(other);
  await box(other).fill('How far is the walk?');
  await box(other).press('Enter');
  await other.getByText('Here is a start.').waitFor();
  await other.getByText('How far is the walk?').waitFor();
  const request=direct.calls.find(c=>c.cmd==='portal_send').args.request_id;
  assert.match(request,/^[a-z0-9-]+$/);
  await direct.chunk(' About ten minutes.');
  await direct.finish();
  await other.locator('.reply-progress').waitFor({state:'hidden'});
  await other.locator('.msg.assistant:not(.streaming):not(.terminal)').filter({hasText:'About ten minutes.'}).waitFor();
  assert.equal(await other.getByText('How far is the walk?').count(),1);
  assert.equal(await other.getByText(/About ten minutes/).count(),1);
  assert.equal(await other.locator('.reply-steps').count(),2);
  assert.equal(await other.evaluate(()=>Object.keys(localStorage).filter(k=>k.startsWith('bobportal.steps.')).length),0);
  await other.close();
  console.log('Rejected follow, immediate reply before send receipt, saved steps and no local step copy passed');
  const blocked=server();
  blocked.chats.get(id).activity={is:'needs_you',conversation_id:id};
  const quiet=await windowFor(blocked);
  await open(quiet);
  await quiet.locator('.msg.assistant').waitFor();
  assert.equal(await quiet.locator('.suggestion-send').count(),0,'no suggestion when the chat needs you');
  await quiet.close();
  const long=server();
  long.messages.splice(0,2,...Array.from({length:500},(_,i)=>({id:'m'+i,role:i%2?'assistant':'user',created_at:iso(i-500),content:'Message '+i})));
  long.chats.get(id).unread=true;
  const page=await windowFor(long);
  assert.equal(long.calls.filter(c=>c.cmd==='portal_conversation_seen').length,0);
  await open(page);
  await page.getByText('Message 499',{exact:true}).waitFor();
  await page.waitForTimeout(250);
  assert.deepEqual(long.calls.filter(c=>c.cmd==='portal_conversation_seen').map(c=>c.args.message_id),['m499']);
  for(let i=1;i<=9;i++){
    await btn(page,'Load older messages').click();
    await page.waitForFunction(n=>document.querySelectorAll('.msg').length===n,(i+1)*50);
  }
  assert.equal(await page.locator('.msg').count(),500);
  await page.locator('.transcript').evaluate(el=>el.scrollTop=0);
  await page.waitForTimeout(100);
  await long.begin('last','At the bottom');
  await long.finish();
  await btn(page,'Refresh agents').click();
  await page.locator('.conversation-dot').first().waitFor();
  await page.waitForTimeout(300);
  assert.equal(long.calls.filter(c=>c.cmd==='portal_conversation_seen').length,1,'off-screen reply remains unread');
  await page.locator('.transcript').evaluate(el=>el.scrollTop=el.scrollHeight);
  await page.locator('.conversation-dot').first().waitFor({state:'hidden'});
  assert.equal(long.calls.filter(c=>c.cmd==='portal_conversation_seen').length,2);
  await page.close();
  console.log('Older server, visible read mark and 500 saved messages passed');
}
try {
  browser=await chromium.launch({executablePath:'/usr/bin/google-chrome-stable',headless:true});
  if (process.argv[2]==='--fix') {
    const { verify } = await import('./p9-fix-chat.mjs');
    await verify({server,windowFor,open,box,btn,iso,at,id,dir,errors,routes});
  } else {
    if (!process.env.PICTURES_ONLY) await checks();
    if (!process.env.TEST_ONLY) for (const theme of ['dark','light']) for (const width of [960,1024,1440]) for(const size of [100,160]) {
      if (process.env.SAMPLE && (theme!=='dark'||width!==+process.env.SAMPLE||size!==+(process.env.SIZE||100)))continue;
      await pictures(theme,width,size);
    }
  }
  assert.deepEqual(errors,[]);
} finally {
  await browser?.close();await vite.close();
  if(rows.length) await writeFile(resolve(dir,'measurements.json'),JSON.stringify(rows,null,1));
  const low=new Set(rows.flatMap(r=>r.pairs.filter(p=>p.ratio<(p.kind==='text'?4.5:3)).map(p=>[p.kind,p.ratio.toFixed(3),p.where,p.fg,p.ground].join(' '))));
  console.log([...low].join('\n'));
  if(low.size||rows.some(r=>r.overflow.length))process.exitCode=1;
}
