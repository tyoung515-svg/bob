// Run in portal/shell. The only network origin the fixture may load is its local Vite server.
import { createServer } from 'vite';
import { createRequire } from 'node:module';
import { homedir } from 'node:os';
import { resolve } from 'node:path';
import { mkdir, writeFile } from 'node:fs/promises';
import assert from 'node:assert/strict';
const { chromium } = createRequire(import.meta.url)(resolve(homedir(),'Projects/napkincraft/node_modules/playwright-core'));
const dir = resolve(process.env.P8_SHOTS_DIR ?? './shots/p8');
await mkdir(dir,{recursive:true});
const vite=await createServer({server:{host:'127.0.0.1',port:0,strictPort:false,hmr:false,fs:{allow:[resolve('..')]}}});
await vite.listen();
const origin=vite.resolvedUrls.local[0];
const themes={dark:{},light:{},purple:{accent:'#7b3fe4'},black:{colors:{dark:{canvas:'#000000',panel:'#090909',raised:'#151515',field:'#050505'}}},round:{shape:{radius:28}}};
const rows=[];
import { measure } from './chat-measure.mjs';
let browser;
try {
  browser=await chromium.launch({executablePath:'/usr/bin/google-chrome-stable',headless:true});
  for (const [theme,patch] of Object.entries(themes)) for (const width of [960,1024,1440,2200]) for (const size of [100,160]) {
    if(width===2200 && size!==100)continue;
    if(process.env.SAMPLE && (theme!=='dark' || width!==+process.env.SAMPLE || size!==+(process.env.SIZE||100)))continue;
    if(!['light','dark'].includes(theme) && (width!==1440 || size!==100))continue;
    const page=await browser.newPage({viewport:{width,height:900},timezoneId:'Asia/Jakarta',locale:'en-US',colorScheme:theme==='light'?'light':'dark',reducedMotion:'reduce'});
    page.setDefaultTimeout(7000);
    const errors=[];
    page.on('pageerror',e=>errors.push(e.message));
    await page.route('**/*',route=>route.request().url().startsWith(origin)?route.continue():route.abort());
    await page.clock.setFixedTime(new Date('2026-12-27T02:20:00Z'));
    const load=async()=>{
      await page.goto(origin+'harness/look.html');
      await page.locator('.portal-rail [data-id="agents"]').click();
      await page.locator('.agent-row').first().waitFor({state:'attached'});
      await page.evaluate(async ({size,patch})=>{
        const {looks}=await import('/src/portal/look/store.ts');
        await looks.change({...patch,type:{size}});
        const {messages,sessions}=fixtureData;
        const turn=(n,tool,text,ms)=>({n,tool,text,ms,ok:true,since:'2026-12-27T02:12:00Z'});
        const steps=[turn(1,'web_search','Found the market map',9000),turn(2,'web_fetch','Checked the opening times',21000),
          turn(3,'fs_read','Read your shopping list',12000),turn(4,'fs_write','Saved the route to the project',30000)];
        messages[3].metadata={steps};
        sessions[2].running=true;
        sessions[2].updated_at='2026-12-27T02:18:00Z';
        sessions[3].updated_at='2026-12-26T02:15:00Z';
        sessions[1].updated_at='2026-12-27T02:05:00Z';
      },{size,patch});
      await page.getByRole('button',{name:'Refresh agents'}).click();
      await page.locator('.agent-row.working').first().waitFor({state:'attached'});
    };
    const tab=name=>page.locator('.portal-rail button').filter({hasText:name}).first().click();
    const open=async()=>{
      if(!await page.locator('.portal-sidebar').isVisible())await page.getByRole('button',{name:'Expand conversation list'}).click();
      await page.locator('.agent-row').filter({hasText:'Weekend market'}).click();
      await page.locator('.msg.assistant').first().waitFor();
    };
    const shot=async screen=>{
      await page.mouse.move(0,0);
      await page.evaluate(()=>document.fonts.ready);
      await page.waitForTimeout(120);
      const file=[theme,width,size,screen].join('-')+'.png';
      const audit=await page.evaluate(measure);
      assert(await page.evaluate(()=>{
        const pending=document.querySelector('.pending-decisions'), chat=document.querySelector('.transcript');
        return !pending?.offsetHeight || !chat || chat.getBoundingClientRect().bottom <= pending.getBoundingClientRect().top + 1;
      }),file+' decision overlaps the transcript');
      assert.deepEqual(audit.size,[width,900]);
      assert.deepEqual(errors,[]);
      if(audit.overflow.length)console.log(file,'overflow',audit.overflow);
      rows.push({file,...audit});
      await page.screenshot({path:resolve(dir,file),animations:'disabled',caret:'hide'});
    };
    const emit=(event,data)=>page.evaluate(([event,data])=>fixtureEvent({event,data:{request_id:'sample-turn',conversation_id:'assistant',...data}}),[event,data]);
    const apply=patch=>page.evaluate(async p=>(await import('/src/portal/look/store.ts')).looks.change(p),patch);
    const box=page.locator('#composer');
    const stop=page.getByRole('button',{name:'Stop',exact:true});
    const check=theme==='dark' && width===1440 && size===100;
    await load();
    await shot('list');
    await open();
    const fold=page.locator('.reply-steps summary');
    assert.equal(await fold.innerText(),'4 steps taken · 1 min 12 s');
    assert.equal(await page.locator('.session-divider').count(),0);
    await shot('short');
    if(width===2200 && theme==='dark'){
      for(const [mode,px] of [['narrow',540],['full',1804],['comfortable',760]]){
        await apply({thread:{width:mode}});
        const reply=await page.locator('.msg.assistant').first().boundingBox();
        assert.equal(reply.width,px,mode);
      }
    }
    await fold.press('Enter');
    await page.locator('.step-list li').first().waitFor();
    await shot('steps-open');
    await page.evaluate(()=>{
      const {messages}=fixtureData;
      messages[0].created_at=messages[1].created_at='2026-12-26T02:15:00Z';
      messages.push({id:'4',role:'assistant',created_at:'2026-12-27T02:16:00Z',content:
        'Here’s a route that keeps the walk short.\n\n| Time | Stop | What to do |\n| --- | --- | --- |\n| 9:00 | West gate | Pick up fruit |\n| 9:20 | Flower stand | Meet the others |\n| 9:45 | Courtyard | Coffee in the shade |\n\n**Bring a bag for the herbs.** The stall by the gate has fresh basil and mint, and the bookshop sells postcards.\n\nIf it rains, take the covered walkway past the bakery. It leads straight to the courtyard.'});
    });
    await open();
    await page.locator('.msg.grouped').waitFor();
    assert.equal(await page.locator('.session-divider').count(),2);
    await shot('long');
    await page.evaluate(()=>{
      const {messages}=fixtureData;
      messages.splice(4);
      messages[1].metadata={face_id:'assistant'};
      messages[3].metadata={face_id:'researcher'};
      messages.push({id:'5',role:'assistant',created_at:'2026-12-27T02:17:00Z',metadata:{face_id:'builder'},content:'I added the coffee stop to the map.'});
    });
    await open();
    await page.locator('.message-author .avatar').nth(2).waitFor();
    await shot('three-agents');
    await load(); await open();
    await box.fill('Can you check the route for Sunday?');
    const before=await box.boundingBox();
    await box.press('Enter');
    await page.getByRole('button',{name:'Stop',exact:true}).waitFor();
    await emit('tool_activity',{phase:'start',tool:'web_search',n:1,step:'Looking for Sunday opening hours'});
    await emit('tool_activity',{phase:'result',tool:'web_search',n:1,step:'Checked Sunday opening hours',elapsed_ms:4200,ok:true});
    await emit('tool_activity',{phase:'start',tool:'web_fetch',n:2,step:'Reading the market map'});
    await page.locator('.working-steps').waitFor();
    assert.deepEqual(await box.boundingBox(),before);
    assert(!await page.locator('#activity-panel').isVisible());
    await shot('running');
    if(check){
      const buttons=page.locator('.conversation-header button');
      assert(await buttons.evaluateAll(rows=>rows.every(el=>el.offsetHeight===30 && getComputedStyle(el).backgroundColor==='rgba(0, 0, 0, 0)')));
      assert(await stop.evaluate(el=>getComputedStyle(el).borderColor===getComputedStyle(el).color));
      await stop.hover();
      assert.notEqual(await stop.evaluate(el=>getComputedStyle(el).backgroundColor),'rgba(0, 0, 0, 0)');
      await box.press('Shift+Tab');
      await stop.focus();
      assert(await stop.evaluate(el=>getComputedStyle(el).outlineStyle!=='none'));
      await apply({agents:{assistant:{name:'Ada'}}});
    }
    await emit('question',{question_id:'q',question:'Which entrance should we meet at?',choices:['West gate','Riverside']});
    await page.locator('.pending-decisions .ask-card').first().waitFor();
    await shot('question');
    if(check){
      assert.equal(await page.locator('.ask-card h2').innerText(),'Ada is asking');
      await page.keyboard.press('Control+Alt+b');
      await page.getByText('Ada needs you',{exact:true}).waitFor();
      await page.keyboard.press('Control+Alt+b');
      await apply({agents:{assistant:null}});
    }
    await emit('error',{code:'timeout',detail:'The market map took too long to load. Try again in a moment.'});
    await page.locator('.terminal').first().waitFor();
    assert.equal(await page.locator('.terminal summary').first().innerText(),'2 steps taken');
    await shot('error');
    await load(); await open();
    await box.fill('Can you check the route for Sunday?'); await box.press('Enter');
    await stop.waitFor();
    await page.evaluate(()=>{
      for(let n=1;n<=5;n++)for(const phase of ['start','result']){
        if(n===5 && phase==='result')break;
        fixtureEvent({event:'tool_activity',data:{request_id:'sample-turn',conversation_id:'assistant',phase,tool:'web_fetch',
          step:['Found the market map','Checked the ferry timetable','Read the opening times','Checked the riverside entrance','Looking for a covered walkway'][n-1]}});
      }
    });
    const progress=page.locator('.working-steps');
    assert.equal(await progress.locator('summary').innerText(),'5 steps so far, last 3 shown');
    assert.equal(await progress.locator('li:visible').count(),3);
    assert.equal(await progress.locator('li.running').count(),1);
    await progress.locator('summary').press('Enter');
    assert.equal(await progress.locator('li:visible').count(),5);
    await progress.locator('summary').press('Enter');
    assert.deepEqual(await box.boundingBox(),before);
    await shot('running-long');
    await emit('chunk',{content:'The riverside entrance opens at nine on Sunday.'});
    await stop.click();
    await page.waitForFunction(()=>window.fixtureStop==='assistant');
    await emit('stopped',{code:'stopped'});
    await page.locator('.terminal').waitFor();
    assert.equal(await page.locator('.terminal summary').first().innerText(),'5 steps taken');
    await shot('stopped');
    await load(); await open();
    await page.evaluate(()=>{
      const about={v:1,title:'Read the shopping list?',facts:[{label:'File',value:'groceries.txt'}],risk:'low',risk_reason:'This only reads a file.',says:'I can check the ingredients.'};
      const id='00001111-2222-3333-4444-555566667777';
      fixtureData.approvals.push({id,conversation_id:'assistant',action_type:'read_file',status:'pending',details:{path:'groceries.txt'},about});
      fixtureEvent({event:'approval_request',data:{conversation_id:'assistant',approval_id:id.replaceAll('-',''),about}});
    });
    await page.locator('.conversation-approvals .approval-row').waitFor();
    if(check) {
      await apply({agents:{assistant:{name:'Ada'}}});
      assert.match(await page.locator('.conversation-approvals').innerText(),/Assistant \(you call it Ada\)/);
    }
    await shot('approval');
    await tab('Needs you');await page.locator('.need-card').first().waitFor();await shot('needs');
    if(check){
      const approval=page.locator('.need-card').filter({hasText:'Read the shopping list?'});
      assert.match(await approval.locator('.need-author').innerText(),/Assistant \(you call it Ada\)/);
      await page.evaluate(()=>{
        const {messages}=fixtureData;
        for(let i=4;i<32;i++) messages.push({...messages[i%4],id:String(i)});
      });
      await approval.getByText('Open conversation').click();
      await page.locator('.approval-row:focus').waitFor();
      assert.equal(await page.locator('.portal-body').evaluate(e=>e.scrollTop),0);
      assert((await page.locator('.conversation-header').boundingBox()).y>=0);
      await apply({agents:{assistant:null}});
    }
    await tab('Projects');await page.locator('.project-options summary').waitFor();await shot('projects');
    await tab('Library');await page.locator('.lib-item').first().waitFor();await shot('library');
    if(check){
      await load();await open();
      await box.fill('Save the route.'); await box.press('Enter');
      await page.getByRole('button',{name:'Stop',exact:true}).waitFor();
      await emit('tool_activity',{phase:'start',tool:'model_wait'});
      await emit('tool_activity',{phase:'start',tool:'fs_write',args:'private argument'});
      await emit('tool_activity',{phase:'result',tool:'fs_write',elapsed_ms:6500,preview:'private result',ok:true});
      const addReply=()=>page.evaluate(()=>fixtureData.messages.push({
        id:'saved',role:'assistant',content:'The route is ready.',metadata:JSON.stringify({request_id:'sample-turn'}),created_at:'2026-12-27T02:21:00Z'
      }));
      await addReply();
      await emit('chunk',{content:'The route is ready.'});
      await emit('complete',{message_id:'saved',elapsed_ms:9000});
      await page.getByText('1 step taken · 9 s').waitFor();
      assert(!await page.evaluate(()=>Object.entries(localStorage).filter(([k])=>k.startsWith('bobportal.steps.')).some(([,v])=>v.includes('private'))));
      await load();await addReply();await open();
      assert.deepEqual(await fold.allInnerTexts(),['4 steps taken · 1 min 12 s','1 step taken · 9 s']);
      await checkFixes(page,load,open,box,apply,emit,tab,stop);
      await load();await addReply();await open();
      await apply({thread:{replies:'compact',names:'always',steps:{done:'open',times:false}},shape:{disc:'one'},
        agents:{assistant:{letters:'AX',name:'Avery'}},words:{'tab.agents':'People'},composer:{layout:{wide:'line'}}});
      await page.getByRole('tab',{name:'People'}).waitFor();
      assert.equal(await page.locator('.reply-steps[open]').count(),2);
      assert.equal(await page.locator('.step-list small').count(),0);
      assert.equal(await page.locator('.thread-title .avatar').innerText(),'A');
      assert.equal(await page.locator('.msg.assistant').first().evaluate(e=>getComputedStyle(e).fontSize),'13px');
      assert.equal(await page.locator('.composer-content').getAttribute('data-layout'),'line');
      await apply({thread:{replies:'bubble'},agents:{assistant:{icon:'leaf'}}});
      await page.locator('.thread-title .avatar svg').waitFor();
      assert.equal(await page.locator('.msg.assistant').first().evaluate(e=>getComputedStyle(e).backgroundColor),'rgb(35, 40, 43)');
      await page.setViewportSize({width:780,height:900});
      await apply({narrow:{words:{'tab.agents':'Team'},tabs:{order:['agents','tasks','needs','library','memory','settings'],hidden:['needs']}}});
      await page.getByRole('tab',{name:'Team'}).waitFor();
      assert.equal(await page.locator('.portal-rail [role=tab]').count(),5);
      await page.getByRole('button',{name:/More.*waiting/}).click();
      await page.getByRole('button',{name:/Needs you.*waiting/}).waitFor();
      console.log('Reload, live and saved steps, privacy, appearance overrides and narrow bar passed');
    }
    await page.close();
    console.log(theme,width,size,'passed');
  }
} finally {
  await browser?.close();await vite.close();
  await writeFile(resolve(dir,'measurements.json'),JSON.stringify(rows,null,1));
  const low=new Set(rows.flatMap(r=>r.pairs.filter(p=>p.ratio<(p.kind==='text'?4.5:3)).map(p=>[p.kind,p.ratio.toFixed(3),p.where,p.fg,p.ground].join(' '))));
  console.log([...low].join('\n'));
  if(low.size||rows.some(r=>r.overflow.length))process.exitCode=1;
}

async function checkFixes(page,load,open,box,apply,emit,tab,stop) {
  for(const bubbles of ['plain','lines']){
    await apply({shape:{bubbles},thread:{show:{times:false}}});
    assert.equal(await page.locator('.message-author:visible').count(),5);
    assert(await page.locator('.msg').evaluateAll((rows,lines)=>rows.every(e=>
      parseFloat(getComputedStyle(e).borderBottomWidth)===(lines?1:0)),bubbles==='lines'));
  }
  const frame=page.locator('.composer-content');
  const borders=()=>frame.evaluate(e=>[getComputedStyle(e).borderColor!=='rgba(0, 0, 0, 0)',
    parseFloat(getComputedStyle(e.querySelector('textarea')).borderTopWidth)>0]);
  assert.deepEqual(await borders(),[false,true]);
  await apply({composer:{layout:{wide:'inside'}}});
  assert.deepEqual(await borders(),[true,false]);
  await apply({composer:{layout:{wide:'line'}}});
  assert((await box.boundingBox()).width>(await frame.boundingBox()).width*.65);
  await apply({composer:{layout:{wide:'below'}},shape:{bubbles:null},thread:{show:null}});
  await page.locator('.agent-row').filter({hasText:'Market map'}).click();
  await page.keyboard.press('Control+Alt+b');
  await page.setViewportSize({width:1366,height:900});
  await page.locator('#activity-panel').waitFor();
  assert(await frame.evaluate(e=>e.getBoundingClientRect().right-e.querySelector('.composer-send').getBoundingClientRect().right<14));
  await page.keyboard.press('Control+Alt+b');
  await page.setViewportSize({width:1440,height:900});
  await load();await open();
  await page.evaluate(()=>{
    window.fixtureOverride=cmd=>cmd==='portal_send'?new Promise(resolve=>{
      window.accept=()=>resolve({request_id:'sample-turn',accepted:true});
    }):undefined;
  });
  await box.fill('Check the route.'); await box.press('Enter');
  await page.locator('.pending h2').filter({hasText:'Sending…'}).waitFor();
  await page.evaluate(()=>window.accept());
  await stop.waitFor();
  assert.equal(await page.locator('.pending h2').count(),0);
  await page.evaluate(()=>{
    for(let i=0;i<60;i++)for(const phase of ['start','result'])
      fixtureEvent({event:'tool_activity',data:{request_id:'sample-turn',conversation_id:'assistant',phase,tool:'fs_read'}});
  });
  assert.equal(await page.locator('.working-steps summary').innerText(),'60 steps so far, last 3 shown');
  await apply({wide:{inspector:{open:'closed'}}});
  for(const activity of ['off','panel','both','inline']){
    await apply({thread:{activity}});
    assert.equal(await page.locator('#activity-panel').isVisible(),['panel','both'].includes(activity));
    assert.equal(await page.locator('.working-steps').isVisible(),['inline','both'].includes(activity));
    if(['panel','off'].includes(activity))assert.match(await page.locator('.streaming').innerText(),/Thinking/);
    if(activity==='panel')assert.match(await page.locator('.turn-activity > summary').textContent(),/60 steps · Showing the last 25 steps/);
  }
  await emit('stopped',{code:'stopped'});
  await page.locator('.terminal summary').first().press('Enter');
  assert.match(await page.locator('.terminal').innerText(),/60 steps taken[\s\S]*Showing the last 25 steps/);
  await load(); await open();
  await apply({agents:{assistant:{name:'Ada'}}});
  await page.evaluate(()=>{
    const request={id:'files',task_id:'test',agent:'assistant',conversation_id:'assistant',
      operation:'pc.list',args:{path:'C:/Users'},expires_at:Date.now()/1000+600};
    window.fixtureOverride=cmd=>cmd==='pc_poll'?{requests:[{request,mode:'approve'}],outcomes:{}}:undefined;
    window.dispatchEvent(new Event('bob-pc-changed'));
  });
  const who='Assistant (you call it Ada)';
  await page.locator('.inline-pc-approval h3').waitFor();
  assert((await page.locator('.inline-pc-approval h3').innerText()).includes(who));
  assert((await page.locator('.thread-title').innerText()).includes(who));
  await tab('Needs you');
  assert((await page.locator('[data-need-id="pc:files"] .need-author').innerText()).includes(who));
  await apply({agents:{assistant:null},wide:{inspector:null}});

  // Simulate an upgrade and a different permission set on the next login.
  await page.evaluate(()=>{
    const old=JSON.stringify(['sample','fixture',['extra'],[]]);
    localStorage.setItem('bobportal.steps.'+JSON.stringify([old,'assistant','legacy']),
      JSON.stringify({steps:[{n:2,text:'Read the map'}]}));
  });
  await load();await open();
  await page.evaluate(()=>fixtureData.messages.push({...fixtureData.messages[1],id:'legacy'}));
  await open();
  await page.getByText('2 steps taken',{exact:true}).waitFor();
  const cache=await page.evaluate(async()=>{
    const {rememberSteps}=await import('/src/portal/ReplySteps.tsx');
    const {mutationKey}=await import('/src/portal/durable-runs.ts');
    const save=(person,server,permission,id)=>rememberSteps(JSON.stringify([person,server,[permission],[]]),
      'test',String(id),[{n:1,text:'Saved '+id}]);
    const keys=()=>Object.keys(localStorage).filter(k=>k.startsWith('bobportal.steps.'));
    const before=keys().length;
    save('one','host','a',0);save('one','host','b',0);
    const shared=keys().length-before;
    save('other','host','a',0);save('one','other','a',0);
    for(let n=1;n<=505;n++)save('one','host','a',n);
    return [shared,keys().length-before,keys().some(k=>localStorage[k].includes('Saved 505')),
      !!mutationKey('test','approve',{})];
  });
  assert.deepEqual(cache,[1,502,true,true]);
}
