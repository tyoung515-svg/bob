// Run with node harness/p6-pages.mjs --fix. Uses the same isolated shell and mock IPC as P6.
import assert from 'node:assert/strict';
import {createRequire} from 'node:module';
const require=createRequire(import.meta.url);
const {routes}=require('../../work-shared/examples.json');
const long='ตลาดเช้า'.padEnd(200,'ก');
const question='Which route should I draw?';
const clickTwice=locator=>locator.evaluate(el=>{el.click();el.click();});
const thai=(p,key,code,altKey=false)=>p.evaluate(({key,code,altKey})=>
  document.activeElement.dispatchEvent(new KeyboardEvent('keydown',{key,code,altKey,ctrlKey:true,bubbles:true,cancelable:true})),
  {key,code,altKey});
const byKind=(p,kind)=>p.locator('.look-tile[data-id="'+kind+'"]');
const current=p=>p.evaluate(async()=>(await import('/src/portal/look/store.ts')).looks.get().look);
const labels=['Weekend market','Market map','Local produce','Check the route','Photo captions','Balcony planters',
  'ซื้อของที่ตลาด','Family lunch','Shelf cut list','Change servings','Sunday shopping',long];
const faces=['Assistant','Builder','Researcher','Reviewer','Planner','Writer','Scout','ผู้ช่วย',long]
  .map((name,i)=>({name,id:i<7?name.toLowerCase():'agent'+i,allowed:true}));
function scene(api,mode,at) {
  if (mode==='offline'||mode==='loading') {
    api.query='?desk='+mode;
    api.prepare=p=>p.addInitScript(()=>{delete window.fixtureOverride;});
    return api;
  }
  const full=mode==='full';
  const day=structuredClone(routes.find(r=>r.op==='today').answer);
  day.items=full?labels.map((title,i)=>({...day.items[0],id:'entry'+i,title,date:day.date,
    start:new Date(+new Date(at)+(i-3)*1800000).toISOString(),state:i===3?'done':'open',
    project_name:i%2?'Garden planner':'Weekend plans'})):[];
  Object.assign(day,{total:day.items.length,map:[]});
  const items=labels.slice(0,8).map((title,i)=>({id:'d'+i,kind:'question',title:i===0?'Where should the walk start?':i===1?long:title,
    decision:'answered',answer:'North gate',conversation_id:'assistant',chat_title:i===1?long:'Weekend market',
    at:new Date(+new Date(at)-i*60000).toISOString(),data:{choices:['North gate','West gate']},result:'Bob planned the walk from the north gate.'}));
  const invoke=api.invoke;
  api.invoke=async(cmd,args)=>{
    if(cmd==='portal_hello') {
      const hello=await invoke(cmd,args);
      hello.identity.faces=faces;
      hello.offers.push('today','decided.list','decided.open');
      return hello;
    }
    if(cmd==='portal_today')return day;
    if(cmd==='portal_decided_list'||cmd==='portal_decided_open') {
      const list=cmd==='portal_decided_list'?items:items.filter(i=>args.id===i.kind+':'+i.id);
      return {items:list,total:list.length,offset:0,limit:100,stamp:'rows'};
    }
    return invoke(cmd,args);
  };
  api.prepare=p=>p.addInitScript(({faces,mode,at,labels,long})=>{
    const base=window.fixtureOverride;
    window.fixtureOverride=(cmd,args)=>{
      if(cmd==='portal_catalog')return {faces,models:[],backends:[],capabilities:{actions:[],warnings:[]}};
      if(cmd==='portal_conversations'){
        const rows=Array.from({length:mode==='new'?0:mode==='quiet'?3:40},(_,i)=>({
          id:i<faces.length?faces[i].id:'c'+i,face_id:faces[i%faces.length].id,
          title:i===5?long:labels[i%labels.length],running:mode==='full'&&i<6,
          created_at:at,updated_at:new Date(Date.parse(at)-i*180000).toISOString(),
          last_message_preview:['Meet at the west gate.','The route follows the river.','มะม่วงและกาแฟ','Bring the list for Nok.'][i%4],
        }));
        fixtureData.sessions.splice(0,fixtureData.sessions.length,...rows);
        return {items:rows,limit:50,offset:0};
      }
      if(cmd==='portal_parked_list' && mode!=='full')return {items:[],undelivered:[]};
      if(/^portal_(today|decided_.*)$/.test(cmd))return window.testInvoke(cmd,args);
      return base(cmd,args);
    };
  },{faces,mode,at,labels,long});
  return api;
}
export async function verify({server,launch,change,event,rail,button,open,options,shot,patch,sheet,custom,tile,at}) {
  const goRunning=async p=>{
    await button(p,'More').click();
    await rail(p,'running').click();
    await p.locator('.tile-page h1').filter({hasText:'Running'}).waitFor();
  };
  const checks={
    2:async p=>{
      await p.evaluate(()=>{
        const rows=fixtureData.messages;
        for (const action of ['retry','continue']) rows.unshift({id:action,role:'assistant',created_at:new Date(Date.parse(rows[0].created_at)-1000).toISOString(),
          content:'A first attempt',metadata:{request_id:action,failure:{text:'Could not finish.',action,partial:true}}});
      });
      await open(p);
      await p.locator('.reply-failure').nth(1).waitFor();
      assert.equal(await p.locator('.reply-failure button').count(),0);
    },
    3:async p=>{
      await change(p,patch); await open(p);
      const draft='Dear teacher, Robin will be away on Friday because';
      await p.locator('#composer').fill(draft);
      await rail(p,'action:plan').click();
      await button(p.locator('.composer'),custom.label).click();
      await p.waitForTimeout(160);
      assert.equal(await p.locator('#composer').inputValue(),draft+'\n\n'+custom.text);
    },
    4:async(p,api)=>{
      await change(p,{...patch,home:{tiles:[tile('action','l')]}});
      await open(p);
      await p.evaluate(async({agent,text})=>{
        const {looks}=await import('/src/portal/look/store.ts');
        await (await import('/src/portal/look/entries.tsx')).rememberPair(looks.get().owner,agent,text);
      },custom);
      for(const source of ['composer','rail','home']) {
        if(source==='home')await rail(p,'home').click();
        const before=api.sends.length;
        await clickTwice(source==='composer'?button(p.locator('.composer'),custom.label):
          source==='home'?p.locator('.tile-heading'):rail(p,'action:plan'));
        await p.waitForTimeout(600);
        assert.equal(api.sends.length-before,1,source);
      }
    },
    5:async p=>{
      await change(p,{home:{tiles:[tile('note','l'),tile('list','l')]}});
      await button(p,'Edit').click();
      const field=p.locator('.tile-editor textarea');
      await field.fill(long);
      await p.keyboard.press('Control+b');
      await rail(p,'home').click();
      assert.equal((await current(p)).home.tiles[0].options.text,long);
      await button(p,'Edit').click();
      await button(p,'Move List').click();
      await field.fill('Milk\nกาแฟ');
      await p.waitForTimeout(1000);
      assert.deepEqual((await current(p)).home.tiles[1].options.items,['Milk','กาแฟ']);
      assert(await field.evaluate(e=>e===document.activeElement));
      await field.fill('Milk\nMint');
      await p.reload();
      await byKind(p,'list').getByText(/Mint/).waitFor();
      assert.deepEqual((await current(p)).home.tiles[1].options.items,['Milk','Mint']);
      await button(p,'Edit').click();
      await p.getByLabel('Tile title').fill('Notes for Nok');
      await p.keyboard.press('Control+b');
      assert.equal((await current(p)).home.tiles[0].title,'Notes for Nok');
    },
    6:async(p,api)=>{
      await change(p,{theme:'light',type:{size:120}});
      assert.equal(await button(p.locator('.tile-page'),'Undo').count(),0);
      const before=(await current(p)).home.tiles;
      await button(p,'Edit').click();
      await p.locator('.tile-move').first().press('ArrowRight');
      await button(p,'Done').click();
      const agent={author:'builder',author_kind:'agent',summary:'Changed colour'};
      const row=api.write({accent:'#b04050'},agent);
      await event(p,{...agent,revision:row.revision},'look_changed');
      await button(p,'Keep').click();
      await button(p,'Undo').click();
      const look=await current(p);
      assert.deepEqual(look.home.tiles,before);
      assert.equal(look.accent,'#b04050');
      assert.equal(look.theme,'light');
      assert.equal(await button(await options(p),'Undo').count(),0);
    },
    7:async p=>{
      assert.doesNotMatch(await p.locator('.tile-page').innerText(),/Nothing needs|Nothing is running|No agents yet|recent chats will/i);
      assert.match(await p.locator('.tile-page').innerText(),/offline/i);
      const w=await launch(scene(server(),'loading',at));
      try {assert.match(await w.locator('.tile-page').innerText(),/Checking/);}finally{await w.close();}
    },
    8:async(p,api)=>{
      await p.evaluate(()=>{
        const action={type:'handoff',agent:'builder',title:'Build the tracker',brief:'Build a shopping tracker.'};
        fixtureData.messages.at(-1).content='I can hand this to Builder.\n```bob-action\n'+JSON.stringify(action)+'\n```';
        const base=window.fixtureOverride;
        window.fixtureOverride=(cmd,args)=>cmd==='portal_send'?window.testInvoke(cmd,args):base(cmd,args);
      });
      await open(p);
      await button(p,'Start Builder').click();
      await p.locator('.managed-run').waitFor();
      const send=api.sends.at(-1);
      await event(p,{type:'reply_so_far',request_id:send.request_id||'local',conversation_id:send.conversation_id,
        turn_origin:'owner',text:'Building',steps:[],seq:1,started_at:at,updated_at:at});
      await rail(p,'home').click();
      assert.equal(await byKind(p,'running').getByText('Build the tracker',{exact:true}).count(),1);
      assert.equal(await byKind(p,'running').locator('b').innerText(),'2');
      await goRunning(p);
      assert.equal(await p.locator('.tile-page').getByText('Build the tracker',{exact:true}).count(),1);
    },
    9:async p=>{
      assert.match(await byKind(p,'needs').innerText(),/Which route should I draw/);
      assert.equal(await byKind(p,'agents').locator('.page-row').count(),9);
      assert.equal(await byKind(p,'threads').locator('.tile-more').innerText(),'31 more');
      const tasks=byKind(p,'tasks');
      assert.match(await tasks.locator('.page-row').first().innerText(),/Photo captions/);
      await button(tasks,'7 more').click();
      await p.locator('.work-calendar').waitFor();
      for(const id of ['tasks','needs']){
        await rail(p,id).click();
        await p.locator('.decided-today summary').click();
        const row=p.locator('.decided-today .page-row').nth(1);
        for(const back of ['Escape','Back']){
          await row.click();
          await p.locator('.opened-decision time').waitFor();
          assert.equal(await p.locator('dialog.opened-decision').count(),0);
          assert.equal(await p.locator('.opened-decision h1').innerText(),long);
          assert(!await row.isVisible());
          if(back==='Back')await button(p,'Back').click(); else await p.keyboard.press('Escape');
          await row.waitFor();
          await p.waitForFunction(()=>document.activeElement===document.querySelectorAll('.decided-today .page-row')[1]);
        }
      }
      await goRunning(p);
      assert.equal(await p.locator('.running-list .page-row').count(),6);
    },
    10:async p=>{
      assert.deepEqual(await p.locator('.look-tile').evaluateAll(ts=>ts.map(t=>t.dataset.id)),['needs','tasks','running','threads','agents']);
      assert(!await rail(p,'running').isVisible() && !await rail(p,'local').isVisible());
      await p.setViewportSize({width:960,height:720});
      assert((await rail(p,'settings').boundingBox()).y<680);
      await button(p,'More').click();
      assert(await rail(p,'running').isVisible() && await rail(p,'local').isVisible());
      assert.match(await byKind(p,'threads').innerText(),/Meet at the west gate/);
    },
    11:async p=>{
      await p.keyboard.press('Control+b');
      assert(await p.locator('.agent-row').first().isVisible());
      await thai(p,'า','KeyK');
      await p.getByLabel('Search commands').waitFor();
      await p.keyboard.press('Escape');
      const panel=await options(p);
      await panel.locator('.key-editor summary').click();
      const input=panel.getByLabel('Settings shortcut');
      await input.focus(); await thai(p,'ห','KeyS',true);
      assert.equal(await input.inputValue(),'Ctrl+Alt+S');
      await input.press('Control+c');
      await panel.getByText(/keeps its usual job/).waitFor();
      await open(p);
      await p.locator('#composer').fill('Keep this');
      assert(await thai(p,'แ','KeyC'));
      assert(await p.locator('#composer').isVisible());
    },
    12:async(p,api)=>{
      await button(p,'Edit').click();
      await p.getByLabel('Tile type').selectOption('action');
      await button(p,'Add tile').click();
      assert.match(await p.locator('.tile-editor').innerText(),/Settings/);
      await button(p,'Done').click();
      await p.getByText('Choose a button in Edit.').waitFor();
      const panel=await options(p);
      await button(panel,'Add page').click();
      await panel.getByLabel('Page name').fill(long);
      await button(panel,'Save page').click();
      await p.locator('.tile-editor').waitFor();
      assert.equal(await p.locator('.tile-page h1').innerText(),long);
      await options(p);
      await button(panel,'Add button').click();
      await panel.getByLabel('Button name').fill('Ask Reviewer');
      await panel.getByLabel('Message text').fill('ตรวจรายการ');
      await panel.getByLabel('Send to').selectOption('reviewer');
      await panel.getByLabel('Send on press').check();
      await button(panel,'Save button').click();
      await button(p,'More').click();
      await p.locator('.portal-rail button').filter({hasText:'Ask Reviewer'}).click();
      await p.waitForTimeout(350);
      assert.equal(api.sends.at(-1)?.content,'ตรวจรายการ');
    },
    13:async p=>{
      assert.equal(require('../src-tauri/tauri.conf.json').app.windows[0].dragDropEnabled,false);
      await button(p,'Edit').click();
      await button(p,'Move later').click();
      assert.equal(await p.locator('.look-tile').first().getAttribute('data-id'),'tasks');
      await button(p,'Move earlier').click();
      assert.equal(await p.locator('.look-tile').first().getAttribute('data-id'),'needs');
    },
    14:async p=>{
      await change(p,patch);
      await rail(p,'page:market').click();
      await button(p,'Edit').click();
      assert.equal(await button(p,'Back to recommended').count(),0);
      assert.deepEqual((await current(p)).pages[0].tiles,sheet.tiles);
    },
  };
  const only=process.argv.slice(3), failures=[];
  if (!process.env.PICTURES_ONLY) for(const [n,check] of Object.entries(checks)) {
    if(only.length && !only.includes(n))continue;
    const api=n==='7'?scene(server(),'offline',at):['9','10'].includes(n)?scene(server(),'full',at):server();
    const p=await launch(api);
    try { await check(p,api); console.log('pages-'+n,'passed'); }
    catch(e){console.error('pages-'+n,e.message,(await p.locator('.tile-page').allInnerTexts()).join('').slice(0,220));failures.push(n);}
    finally {await p.close();}
  }
  assert.deepEqual(failures,[]);
  if(process.env.TEST_ONLY)return;
  for(const theme of ['dark','light'])for(const width of [1440,960,2200])for(const size of [100,160]){
    if(only.length && !only.includes([theme,width,size].join('-')))continue;
    const capture=(p,name)=>shot(p,[theme,width,size,name].join('-'));
    for(const mode of ['full','quiet','new','offline']){
      const p=await launch(scene(server(),mode,at),width,theme);
      await change(p,{type:{size}});
      if(mode==='full')await byKind(p,'needs').getByText(question).waitFor();
      if(mode==='new')await p.getByText('Choose an agent to start a chat.').waitFor();
      await capture(p,'home-'+mode);
      if(mode==='full'){
        await button(p,'Edit').click();
        await capture(p,'editing');
        await button(p,'Done').click();
        await goRunning(p);
        await capture(p,'running');
        await rail(p,'needs').click();
        await p.locator('.decided-today summary').click();
        await capture(p,'decided');
        await p.locator('.decided-today .page-row').first().click();
        await p.locator('.opened-decision time').waitFor();
        await capture(p,'opened');
        await p.keyboard.press('Escape');
        await rail(p,'tasks').click();
        await p.locator('.decided-today summary').click();
        await p.locator('.decided-today').evaluate(e=>e.scrollIntoView({block:'start'}));
        await capture(p,'today-decided');
      }
      await p.close();
    }
    console.log(theme,width,size,'pictures passed');
  }
}
