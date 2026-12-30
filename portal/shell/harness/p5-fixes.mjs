import assert from 'node:assert/strict';

export async function checkFixes(page,group) {
  const root=page.url().split('?')[0];
  const load=async (state='normal',width=1024)=>{
    await page.setViewportSize({width,height:800});
    await page.evaluate(()=>localStorage.clear());
    await page.goto(root+'?desk='+state);
    await page.locator('.portal-rail [data-id="agents"]').click();
    await page.locator('.agent-contact').first().waitFor({state:'attached'});
  };
  const tab=name=>page.locator('.portal-rail button').filter({hasText:name}).first().click();
  const button=name=>page.getByRole('button',{name,exact:true}).first();
  const thread=async()=>{await page.locator('.agent-row').filter({hasText:'Weekend market'}).first().click();await page.locator('.msg.assistant').first().waitFor()};
  const box=page.locator('#composer');
  const send=async()=>{await box.fill('Hello');await box.press('Enter');await page.waitForFunction(()=>fixtureSends.length)};
  const emit=(event,data={})=>page.evaluate(([event,data])=>fixtureEvent({event,data:{request_id:'sample-turn',conversation_id:'assistant',...data}}),[event,data]);
  const drop=async()=>{await emit('transport_fault',{code:'transport_unavailable'});await page.locator('.connection-banner').waitFor()};
  const retry=async()=>{await button('Retry').click();await page.locator('.connection-banner').waitFor({state:'detached'})};
  if(group==='1'){
    await load();
    await tab('Memory');
    await page.locator('.mem-row button').first().click();
    await button('Talk about it').click();
    await page.waitForFunction(()=>document.activeElement?.id==='composer');
    assert.match(await box.inputValue(),/talk about/);
    await load();
    await tab('Memory'); await button('New memory').click();
    const draft=page.getByLabel('New memory',{exact:true});
    await draft.fill('Birthday in March');
    await drop(); await retry();
    assert.equal(await draft.inputValue(),'Birthday in March');
    assert.doesNotMatch(await page.locator('body').innerText(),/Reconnected to/);
    await load();
    await page.evaluate(()=>{window.fixtureOverride=cmd=>{if(cmd==='portal_memory_status') throw JSON.stringify({code:'not_ready',detail:'Memory is not set up yet.'})}});
    await tab('Memory');
    await page.locator('.mem-list').getByText(/Memory is not set up/).waitFor();
    await load();
    await page.evaluate(()=>{window.retries=0; window.fixtureOverride=cmd=>{if(cmd==='portal_reconnect'){retries++;throw JSON.stringify({code:'auth_expired',detail:'Sign in again.',hint:'Check the account.'})}}});
    await drop();await button('Retry').click();
    await page.locator('.connection-banner').getByText('Open Settings').first().waitFor();
    assert.match(await page.locator('.connection-banner').innerText(),/Sign in again.*Check the account/);
    await page.waitForTimeout(15100);
    assert.equal(await page.evaluate(()=>retries),1);
    await load();await thread();
    await page.evaluate(()=>{window.fixtureOverride=(cmd,args)=>{if(cmd==='portal_send'){
      fixtureSends.push(args);fixtureData.messages.push({id:'5',role:'user',content:args.content,created_at:'2026-12-27T02:20:00Z'});
      throw JSON.stringify({code:'transport_unavailable',detail:'Dropped.'});
    }}});
    await send();await button('Retry').click();
    await page.locator('.connection-banner').getByText(/confirm whether/).waitFor();
    await box.fill('New draft');
    await page.evaluate(()=>{fixtureData.messages.push({id:'6',role:'assistant',content:'Here!',created_at:'2026-12-27T02:21:00Z'});window.dispatchEvent(new Event('focus'))});
    await page.locator('.connection-banner').waitFor({state:'detached'});
    assert.equal(await box.inputValue(),'New draft');
    assert.equal(await page.locator('.composer-send .primary').isEnabled(),true);
    assert.equal(await page.evaluate(()=>fixtureSends.length),1);
    await load();await thread();await send();await emit('chunk',{content:'Half the'});
    await drop();
    await page.evaluate(()=>fixtureData.messages.push({id:'6',role:'assistant',content:'Half the story.',metadata:{request_id:'sample-turn'},created_at:'2026-12-27T02:21:00Z'}));
    await retry();
    assert.equal(await page.locator('.msg.assistant').filter({hasText:'Half the'}).count(),1);
    assert.equal(await button('Stop server turn').count(),0);
    await load('running');await thread();await send();
    await emit('stopped',{code:'stopped'});
    await page.waitForTimeout(150);
    assert.doesNotMatch(await page.locator('.conversation-header').innerText(),/Still working/);
    await load('reasons');await thread();
    assert.deepEqual(await page.locator('.reply-status button').allTextContents(),['Send again']);
    assert.match(await page.locator('body').innerText(),/Steps Bob already finished/);
    await load();await thread();
    await page.evaluate(()=>{
      fixtureData.approvals.push({id:'00001111-2222-3333-4444-555566667777',status:'pending',conversation_id:'assistant',action_type:'email_send',details:{},about:{title:'Send the invitation?',facts:[],risk:'risky',risk_reason:'Other people will see it.'}});
      fixtureEvent({event:'approval_request',data:{conversation_id:'assistant',approval_id:'00001111222233334444555566667777',about:fixtureData.approvals[0].about}});
    });
    await page.locator('.conversation-approvals .approval-row').waitFor();
    assert.equal(await page.locator('.conversation-approvals .approval-about').count(),1);
    await tab('Needs you');
    assert.equal(await page.locator('[data-need-id^="approval:"]').count(),1);
    await tab('Agents');await button('Approve').click();
    await page.locator('.composer').getByText(/Approved.*carrying on/).waitFor();
    assert.equal(await page.locator('.conversation-approvals').count(),0);
  }
  if(group==='2'){
    await load('approval');
    await page.evaluate(()=>{
      const rows=fixtureData.approvals;
      rows[1].about.facts[0].value='file (shortened)';
      rows[1].details.command='First line\n'+'Long line\n'.repeat(130)+'Last line';
      rows.push({...rows[0],id:'background',conversation_id:null});
      fixtureEvent({event:'approval_request',data:{conversation_id:'assistant',approval_id:rows[1].id,about:rows[1].about}});
    });
    await thread();
    const row=page.locator('.conversation-approvals .decision-row');
    await row.last().waitFor();
    const details=page.locator('.conversation-approvals .risky details');
    assert(await details.evaluate(el=>el.open));
    assert.match(await details.innerText(),/First line\nLong line/);
    assert(await details.locator('pre').evaluate(el=>el.scrollHeight>el.clientHeight));
    await row.last().scrollIntoViewIfNeeded();
    assert((await box.boundingBox()).y<800);
    for(const item of [row.first(),row.nth(1)]) {
      const b=item.locator('button');
      assert.deepEqual(await b.allTextContents(),['Deny','Ask','Approve']);
      const dims=await b.evaluateAll(els=>els.map(el=>el.getBoundingClientRect().toJSON()));
      assert(dims.every(r=>r.height>=44));assert(dims[2].x-dims[1].right>12);
      await b.first().focus();await page.keyboard.press('Tab');
      assert.equal(await page.evaluate(()=>document.activeElement.textContent),'Ask');
    }
    await tab('Needs you');
    const bg=page.locator('[data-need-id="approval:background"]');
    await bg.waitFor();assert.match(await bg.innerText(),/A background task/i);
    assert.doesNotMatch(await bg.innerText(),/Open conversation/);
    await bg.getByText('Deny',{exact:true}).click();
    await bg.waitFor({state:'detached'});
    await page.getByText('Decided today').waitFor();
    assert.match(await page.locator('.needs-page').innerText(),/Denied/);
    const risky=page.locator('[data-need-id="approval:decision1"]');
    await risky.locator('summary').first().press('Enter');
    assert.equal(await page.evaluate(()=>fixtureData.approvals.length),3);
    await page.waitForTimeout(1050);
    await page.evaluate(()=>{
      const previous=fixtureData.approvals[1];
      fixtureData.approvals[1]={...previous,about:{...previous.about,title:'Replace the shopping list?'}};
    });
    await risky.getByText('Approve',{exact:true}).click();
    await risky.getByRole('heading',{name:'Replace the shopping list?',exact:true}).waitFor();
    assert.match(await page.locator('.needs-page').innerText(),/This request changed. Please look again./);
    assert.equal(await page.evaluate(()=>fixtureData.approvals.length),3);
    await page.evaluate(()=>{window.fixtureOverride=cmd=>{
      if(cmd==='portal_approval_decide')throw JSON.stringify({code:'transport_unavailable',detail:'Dropped.'});
    }});
    await page.waitForTimeout(1050);
    await risky.getByText('Approve',{exact:true}).click();
    await page.getByText(/couldn’t confirm your decision/).first().waitFor();
    assert.equal(await page.evaluate(()=>fixtureData.approvals.length),3);
  }
  if(group==='3'){
    const apply=patch=>page.evaluate(async patch=>(await import('/src/portal/look/store.ts')).looks.change(patch),patch);
    await load('normal',960);
    // Nothing is chosen yet, so the list is what the window shows.
    assert(await page.locator('.portal-sidebar').isVisible());await thread();
    assert(!await page.locator('.portal-sidebar').isVisible());
    for(const [width,name,dx] of [[1024,'Agent list',80],[1440,'Activity',-200]]){
      await load('normal',width);
      if(name==='Activity')await apply({wide:{inspector:{open:'open'}}});
      const edge=page.locator('[title="Resize '+name+'"]');
      await edge.waitFor();
      const rect=await edge.boundingBox();
      await page.mouse.move(rect.x+3,rect.y+80);await page.mouse.down();
      await page.mouse.move(rect.x+dx,rect.y+80,{steps:10});await page.mouse.up();
      assert(await edge.isVisible());assert((await page.locator('.portal-main').boundingBox()).width>=640);
    }
    await load();await thread();
    const menu=page.locator('.model-menu > summary');
    await menu.click();await page.keyboard.press('Escape');
    assert.equal(await page.locator('.model-menu[open]').count(),0);
    assert(await menu.evaluate(el=>el===document.activeElement));
    await menu.click();await box.click();assert.equal(await page.locator('.model-menu[open]').count(),0);
    await apply({composer:{hidden:['model']}});
    await page.locator('.composer-more > summary').click();await page.keyboard.press('Escape');
    assert.equal(await page.locator('.composer-more[open]').count(),0);
    await tab('Tasks');await button('Open side chat').click();await send();await button('Close side chat').click();
    await page.locator('.side-toggle').filter({hasText:'working'}).waitFor();
    await emit('question',{question_id:'q',question:'Which day?'});
    await page.locator('.side-toggle').filter({hasText:'needs you'}).waitFor();
    await load('normal',1280);await tab('Settings');await button('Appearance').click();
    await apply({wide:{scale:160}});
    await page.getByText('Tabs in a small window',{exact:true}).click();
    const small=page.locator('details').filter({has:page.getByText('Tabs in a small window',{exact:true})}).last();
    await small.getByLabel('Hide Needs you').check();
    await page.waitForFunction(()=>!document.querySelector('.portal-rail button[aria-label^="Needs you"]'));
    assert(await page.locator('.portal-rail button[aria-label^="More"]').isVisible());
  }
  if(group==='4'){
    await load('normal',1440);await thread();
    assert(await page.locator('.portal-body.right-collapsed').count());
    assert(await page.getByText('Not confirmed as owner',{exact:true}).first().isVisible());
    assert.equal(await page.locator('.composer-send .primary').innerText(),'Send');
    await send();await button('Stop').waitFor();
    assert.equal(await page.locator('.msg.streaming details, .msg.pending details').count(),0);
    await tab('Needs you');
    const choice=page.locator('.ask-card .quick-reply').first();
    await choice.waitFor();
    assert.notEqual(await choice.evaluate(e=>getComputedStyle(e,'::before').content),'none');
    assert(await page.getByPlaceholder('Write another answer').isVisible());
    await load('approval');await tab('Needs you');
    const risk=page.locator('.need-card:has(.approval-about.risky)').first();
    await risk.waitFor();
    assert.equal(await risk.evaluate(e=>getComputedStyle(e).borderLeftWidth),'3px');
    assert.equal((await risk.locator('dt').first().boundingBox()).y,(await risk.locator('dd').first().boundingBox()).y);
    await load();await tab('Library');
    const item=page.locator('.lib-item').first();
    const tile=await item.locator('.lib-cover').boundingBox();
    const title=await item.locator('strong').boundingBox();
    assert.equal(tile.width,32);assert.equal(tile.height,32);
    assert(title.x-tile.x-32<=12,JSON.stringify({tile,title}));
    await tab('Tasks');
    assert.equal(await page.locator('.cal-month').evaluate(e=>getComputedStyle(e).gap),'1px');
    assert.doesNotMatch(await page.locator('body').innerText(),/Update Bob on the server to use saved teams/);
    await tab('Projects');await page.locator('.project-options summary').waitFor();
    await page.getByText(/sessions?, last used/).first().waitFor();
    await tab('Workspace');
    const term=await page.locator('.ide-terms').boundingBox(),footer=await page.locator('.ide-status').boundingBox();
    assert(Math.abs(term.y+term.height-footer.y)<=2,JSON.stringify({term,footer}));
    assert.equal(await page.locator('.attach-chip').count(),0);
    await tab('Local');await page.locator('.local-page summary').first().waitFor();
    assert.equal(await page.locator('.local-page details[open]').count(),0);
    await tab('Settings');await button('Appearance').click();
    assert.equal(await page.locator('option[value=medium]').count()>=3,true);
    assert.equal(await page.getByLabel(/width in pixels/).first().isVisible(),false);
    await tab('Memory');await page.locator('.mem-row').first().waitFor();
    assert.match(await page.locator('.memory-overview').innerText(),/2 memories/);
    assert.equal(await page.locator('.mem-health').isVisible(),false);
    await page.evaluate(async()=> (await import('/src/portal/look/store.ts')).looks.change({type:{size:160}}));
    await page.waitForFunction(()=>getComputedStyle(document.querySelector('.mem-flat')).gridTemplateColumns.split(' ').length===1);
    await page.evaluate(async()=> (await import('/src/portal/look/store.ts')).looks.change({wide:{scale:160}}));
    await page.waitForFunction(()=>document.documentElement.dataset.layout.includes('small'));
    assert(await page.locator('.mem-tree').evaluate(e=>e.clientHeight>=e.scrollHeight-1));
    await page.locator('.mem-side').scrollIntoViewIfNeeded();
    assert(await page.locator('.mem-side').evaluate(e=>e.getBoundingClientRect().bottom<=innerHeight+1));
  }
  if(group==='5'){
    // A second press after the decided card left must not decide the one that moved up.
    await load('approval',1440);
    await page.evaluate(()=>{
      const row=fixtureData.approvals[1];
      fixtureData.approvals.push(...[1,2,3].map(n=>({...row,id:'more'+n,about:{...row.about,title:'Request '+n}})));
      window.fixtureOverride=(cmd,args)=>{if(cmd==='portal_approval_decide')(window.decided??=[]).push(args)};
      window.dispatchEvent(new Event('focus'));
    });
    await tab('Needs you');await button('Check again').click();
    await page.locator('[data-need-id="approval:more3"]').waitFor();
    const first=page.locator('.need-card').getByText('Approve',{exact:true}).first();
    await first.scrollIntoViewIfNeeded();
    const at=await first.boundingBox();
    const count=await page.locator('.need-card').count();
    await page.mouse.click(at.x+at.width/2,at.y+at.height/2);
    await page.waitForFunction(n=>document.querySelectorAll('.need-card').length<n,count);
    await page.waitForTimeout(250);
    for(const box of await page.locator('.need-card').getByText('Approve',{exact:true}).all()) await box.click({force:true});
    assert.equal(await page.evaluate(()=>decided.length),1);
    await page.waitForTimeout(1100);
    await page.locator('.need-card').getByText('Approve',{exact:true}).first().click();
    await page.waitForFunction(()=>decided.length===2);
    // The result is on screen wherever the page is scrolled to, and holds the keyboard.
    const result=page.locator('#needs-result');
    await page.waitForFunction(()=>document.activeElement?.id==='needs-result');
    assert.match(await result.innerText(),/Approved/);
    const seen=await result.boundingBox();assert(seen.y>=0 && seen.y+seen.height<=800);
    // Answered on the phone: the live copy leaves with the next read.
    await load();
    await emit('approval_request',{approval_id:'00001111222233334444555566667777',about:{title:'Send the invitation?',facts:[],risk:'risky',risk_reason:'Others will see it.'}});
    await tab('Needs you');await button('Check again').click();
    await page.locator('[data-need-id^="approval:"]').waitFor({state:'detached'});
    // Where the chat covers the page, it stays only on the page that opened it.
    await load('normal',1024);await tab('Memory');await page.locator('.mem-row button').first().click();
    await button('Talk about it').click();
    await page.waitForFunction(()=>document.activeElement?.id==='composer');
    await tab('Projects');await button('Open side chat').waitFor();
  }
  console.log('P5 group '+group+' passed');
}

export async function capturePages(page,shot,width) {
  const root=page.url().split('?')[0];
  for (const size of width===960 ? [100,160] : [160]) {
    const capture=name=>shot(name+(size===100?'':'-text-160'));
    const load=async state=>{
      await page.evaluate(()=>localStorage.clear());
      await page.goto(root+'?desk='+state);
      await page.locator('.portal-rail [data-id="agents"]').click();
      await page.locator('.agent-row').first().waitFor({state:'attached'});
      await page.evaluate(async size=>(await import('/src/portal/look/store.ts')).looks.change({type:{size}}),size);
    };
    const tab=name=>page.locator('.portal-rail button').filter({hasText:name}).first().click();
    await load('normal');
    if(!await page.locator('.portal-sidebar').isVisible()) await page.getByRole('button',{name:'Expand conversation list'}).click();
    await capture('agents');
    await page.locator('.agent-row').filter({hasText:'Weekend market'}).first().click();
    await page.locator('.msg.assistant').first().waitFor();
    await capture('thread');
    await page.locator('#composer').fill('Add the coffee stop to the plan.');
    await page.locator('#composer').press('Enter');
    await page.getByRole('button',{name:/^Stop/}).first().waitFor();
    await capture('running');
    for(const name of ['Needs you','Tasks','Projects','Memory','Library','Workspace','Local','Settings']) {
      await tab(name);
      if(name==='Workspace') await page.waitForTimeout(1200);
      await capture(name.toLowerCase().replace(' ','-'));
    }
    await page.getByRole('button',{name:'Appearance',exact:true}).click();
    await page.getByRole('heading',{name:'Layout',exact:true}).evaluate(el=>el.scrollIntoView({block:'start'}));
    await capture('layout');
    await load('approval');
    await tab('Needs you');
    await page.locator('.needs-page .approval-about.risky').waitFor();
    await capture('approvals');
  }
}
