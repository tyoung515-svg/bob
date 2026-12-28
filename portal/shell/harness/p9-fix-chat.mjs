// Run with node harness/p9-chat.mjs --fix [case ...]. The review's two
// simulated connections share the same fixture as the original P9 checks.
import assert from 'node:assert/strict';
import {resolve} from 'node:path';
import {writeFile} from 'node:fs/promises';
import {measure} from './chat-measure.mjs';

const wait = ms => new Promise(r=>setTimeout(r,ms));
const event = (p,event,data) => p.evaluate(frame=>fixtureEvent(frame),{event,data});
const listener = (p,connected) => event(p,'wake_listener',{connected});
const disconnect = p => event(p,'transport_fault',{code:'transport_unavailable',detail:'Lost connection.'});
const sends = api => api.calls.filter(c=>c.cmd==='portal_send').map(c=>c.args);
const fail = (code,detail) => {throw Error(JSON.stringify({code,detail}));};
const refusal = 'The model “Fjord” is not offered by Valley.';
const ask = {question_id:'q1',question:'Which gate should we meet at?',choices:['North','West']};
const failure = {text:'The model took too long to answer.',action:'retry',partial:false};
const more = Array.from({length:51},(_,i)=>({id:'m'+i,role:'assistant',content:'Note '+i}));
const ids = {conversation_id:'assistant',request_id:'phone',turn_origin:'owner'};
const strip = '.reply-progress';
const card = '.msg.pending';
const outbox = p => p.evaluate(()=>Object.keys(localStorage).filter(k=>k.startsWith('bob-outbox:')));
const agent = (p,name) => p.locator('.agent-row').filter({hasText:name}).first().click();

export async function verify({server,windowFor,open,box,btn,iso,at,id,dir,errors,routes}) {
  const checks = {};
  const page = async (api,theme='dark',size=100) => {
    const p=await windowFor(api,1440,size,theme);
    await open(p);
    await p.locator('.transcript .msg').first().waitFor();
    return p;
  };
  const send = async (p,text) => {await box(p).fill(text); await box(p).press('Enter');};
  const reload = async p => {await p.reload();await p.locator('.portal-rail [data-id="agents"]').click();await open(p);};
  const need = async p => p.locator('.portal-rail [data-id="needs"]').click();
  const row = (name,role,content,metadata={},time=1) => ({id:name,role,content,metadata,created_at:iso(time)});
  const prompt = row('u','user','Please plan the walk.',{request_id:'phone'});
  const reply = row('r','assistant','Take the path to the left.',{request_id:'phone'},2);
  const note = 'Could not refresh this chat. Check again.';
  async function question(api) {
    await api.begin('phone','Please choose where to start.',80);
    Object.assign(api.running,{question:ask,seq:api.running.seq+1});
    await api.emit({...ids,type:'question',...ask,seq:api.running.seq});
  }

  checks.target = async () => { // real-1
    const api=server(), p=await page(api);
    api.delay.portal_conversation_open=1200;
    await agent(p,'Planner');
    assert.equal(await p.locator('.transcript').getAttribute('data-id'),'planner');
    assert.doesNotMatch(await p.locator('.transcript').innerText(),/courtyard|Nothing in this/);
    await send(p,'For the planner');
    await wait(200);
    assert.deepEqual(sends(api).map(x=>x.conversation_id),['planner']);
    await p.close();
  };

  checks.refresh = async () => { // real-2/10
    const api=server(), p=await page(api);
    await wait(250);
    api.hook=(_,cmd)=>{if(cmd==='portal_messages_more') fail('read_failed','Try again.');};
    await api.change('chat');
    await p.getByText(note).waitFor();
    await listener(p,false);
    const busy=new Set(['portal_chat_follow','portal_messages_more','portal_queue_list']);
    api.hook=(_,cmd)=>{if(busy.delete(cmd))fail('not_dispatched','8 requests already in flight');};
    await listener(p,true);
    await p.getByText(note).waitFor({state:'hidden'});
    assert.equal(busy.size,0);
    await p.close();
  };

  checks.changed = async () => { // real-3
    const api=server(), p=await page(api);
    await wait(300);
    api.messages.push(reply);
    await api.change('chat');
    await p.getByText(reply.content).waitFor();
    await p.close();
  };

  checks.approval = async () => { // code-1
    const api=server(), p=await page(api);
    await wait(300);
    await listener(p,false);
    api.approvals.push({id:'ok1',conversation_id:id,action_type:'command',created_at:at,
      status:'pending',details:{command:'change groceries'},about:{title:'Change the shopping list?',
        risk:'low',facts:[{label:'File',value:'groceries.txt'}],risk_reason:'This changes a file.'}});
    await listener(p,true);
    await p.locator('.approval-about').first().waitFor();
    await need(p);
    await p.locator('.needs-page .approval-about').first().waitFor();
    await p.close();
  };

  checks.offline = async () => { // real-4/5, code-3/4/6/8
    const api=server(), p=await page(api);
    await api.begin('phone','Let me check.',80);
    await btn(p,'Check again').waitFor();
    await listener(p,false);
    await p.getByText('Connection lost. Reconnecting…').waitFor();
    assert(await p.locator(strip+' button').isDisabled());
    assert.doesNotMatch(await p.locator('.portal-rail').innerText(),/online/i);
    assert.doesNotMatch(await p.locator(strip).innerText(),/Working|No update|Check again/);
    for(const text of ['one','two','three']) await send(p,text);
    assert.equal(sends(api).length,0);
    assert.equal((await outbox(p)).length,3);
    api.pages.delete(p);
    api.hello.identity.sub='other';
    await reload(p);
    await wait(300);
    assert.equal(sends(api).length,0);
    assert.equal(await p.locator(card).count(),0);
    api.pages.delete(p);
    api.hello.identity.sub='sample';
    api.hook=async (_,cmd,args)=>{if(cmd==='portal_send')await wait(({one:350,two:150})[args.content]??0);};
    await reload(p);
    await p.locator('.waiting-message').nth(2).waitFor();
    assert.deepEqual(api.queue.map(q=>q.content),['one','two','three']);
    assert.equal(sends(api).length,3);
    assert.deepEqual(await outbox(p),[]);
    await p.close();
  };

  checks.order = async () => { // code-4, uneven latency on a healthy connection
    const api=server(),p=await page(api);
    api.hook=async (_,cmd,args)=>{
      if(cmd==='portal_send')await wait(({one:550,two:200})[args.content]??0);
    };
    for(const text of ['one','two','three']) await send(p,text);
    await p.locator('.waiting-message').nth(2).waitFor();
    assert.deepEqual(api.queue.map(q=>q.content),['one','two','three']);
    await p.close();
  };

  checks.away = async () => { // real-4, code-8, both a thrown error and a failed send socket
    for(const callback of [true,false]){
      const api=server(),p=await page(api);
      api.hook=async (_,cmd,args)=>{
        if(cmd!=='portal_send')return;
        api.hook=undefined;
        if(!callback) fail('transport_unavailable','RemoteDisconnected');
        for(const name of ['error','stopped']) await event(p,name,{...args,code:'transport_unavailable',message:'URLError'});
        return {accepted:true,request_id:args.request_id};
      };
      await send(p,'Keep this message');
      await p.getByText('Sends when connected').waitFor();
      assert.doesNotMatch(await p.locator('.portal').innerText(),/URLError|RemoteDisconnected/);
      if(callback)await listener(p,true);
      await p.getByText('Runs next').waitFor({timeout:7000});
      assert.equal(sends(api).length,2);
      assert.equal(new Set(sends(api).map(x=>x.request_id)).size,1);
      assert.equal(api.queue.length,1);
      await p.close();
    }
  };

  checks.blink = async () => { // code-11
    for(const direct of [true,false]){
      const api=server(), p=await page(api);
      api.immediate=direct;
      await wait(200);
      api.delay={portal_messages_more:600,portal_queue_list:600};
      await p.evaluate(()=>{
        window.snapshots=[];
        const t=document.querySelector('.transcript');
        new MutationObserver(()=>snapshots.push(t.innerText.split('How far is the walk?').length-1))
          .observe(t,{subtree:true,childList:true,characterData:true});
      });
      await send(p,'How far is the walk?');
      await p.locator(direct?'.msg.streaming':'.waiting-message').waitFor();
      await p.locator(card).waitFor({state:'hidden'});
      const seen=await p.evaluate(()=>snapshots);
      assert(seen.includes(1) && seen.slice(seen.indexOf(1)).every(n=>n===1),JSON.stringify(seen));
      const text=await p.locator('.transcript').innerText();
      if(direct)assert(text.indexOf('How far')<text.indexOf('Here is a start.'));
      await p.close();
    }
  };

  checks.edit = async () => { // code-5
    const api=server(), p=await page(api);
    await api.begin();
    await send(p,'Buy apples');
    await p.locator('.waiting-message').getByText('Edit').click();
    await p.getByLabel('Edit waiting message').fill('Buy apples and pears');
    const [item]=api.queue.splice(0);
    await api.finish();
    await api.begin(item.request_id,'Apples it is.');
    await p.waitForFunction(()=>document.querySelector('#composer').value==='Buy apples and pears');
    await p.close();
  };

  checks.refused = async () => { // code-12
    const api=server(), p=await page(api);
    api.hook=(_,cmd)=>{if(cmd==='portal_send')fail('invalid_pin',refusal);};
    await send(p,'My draft');
    const pending=p.locator(card);
    await pending.getByText(refusal,{exact:false}).waitFor();
    await reload(p);
    await pending.getByText('Try again').dblclick();
    await wait(200);
    assert.equal(sends(api).length,2);
    assert.equal(sends(api)[0].request_id,sends(api)[1].request_id);
    await pending.getByText('Edit').click();
    assert.equal(await box(p).inputValue(),'My draft');
    await box(p).press('Enter');
    await pending.getByText('Remove').click();
    assert.deepEqual(await outbox(p),[]);
    await p.locator('.suggestion-send').waitFor();
    await p.close();
  };

  checks.fallback = async () => { // code-9
    const api=server(),p=await page(api);
    await api.begin();
    await p.locator(strip).waitFor();
    api.hello.offers=[];
    api.pages.delete(p);
    await disconnect(p);
    await send(p,'Preserve this');
    await p.waitForFunction(()=>document.querySelector('#composer')?.value==='Preserve this');
    assert.equal(await p.locator('.msg.streaming').count(),0);
    assert(await p.locator('.composer-send button').isEnabled());
    assert.equal(sends(api).length,0);
    const [key]=await outbox(p);
    assert(key);
    await reload(p);
    await p.waitForFunction(()=>document.querySelector('#composer')?.value==='Preserve this');
    api.hello.offers=server().hello.offers;
    await reload(p);
    await p.getByText('Runs next').waitFor();
    assert.deepEqual(sends(api).map(x=>x.content),['Preserve this']);
    assert(key.endsWith(sends(api)[0].request_id));
    assert.equal(await box(p).inputValue(),'');
    assert.deepEqual(await outbox(p),[]);
    await p.close();
  };

  checks.question = async () => { // code-7, real-8/9
    const api=server();
    api.messages.unshift(...more.map((m,i)=>({...m,created_at:iso(-500+i)})));
    const p=await page(api);
    await question(api);
    const late=await page(api);
    for (const w of [p,late]) {
      await w.locator('.ask-card').getByText(ask.question).waitFor();
      await w.getByText('Bob is waiting for you',{exact:true}).first().waitFor();
      assert.equal(await w.locator(strip).innerText().then(t=>t.split('\n')[0]),'Bob is waiting for you');
      await w.waitForFunction(()=>{const e=document.querySelector('.transcript');return e.scrollHeight-e.scrollTop-e.clientHeight<3;});
    }
    await api.emit({...ids,type:'tool_activity',phase:'result',tool:'ask_operator',n:2,step:'Asked you a question',since:at,ok:true,seq:api.running.seq+1});
    for(const w of [p,late]) assert.equal(await w.locator('.ask-card').count(),0);
    await api.emit({...api.running,question:ask,seq:api.running.seq+2});
    await btn(p,'Stop').click();
    await api.emit({...ids,type:'generation_stopped',code:'stopped',seq:api.running.seq+3,final:true});
    for(const w of [p,late]) {
      await w.locator('.ask-card').waitFor({state:'hidden'});
      assert.doesNotMatch(await w.locator('.agent-row').first().innerText(),/Needs you/);
      await w.close();
    }
  };

  checks.crash = async () => { // real-6/7
    const api=server();
    api.messages.push(prompt);
    const p=await page(api);
    await btn(p,'Send again').dblclick();
    await wait(250);
    assert.deepEqual(sends(api).map(x=>x.request_id),['phone']);
    await p.close();
    const saved=server();
    saved.messages.push(prompt);
    await saved.begin('phone','Almost finished');
    const w=await page(saved);
    await w.locator(strip).waitFor();
    await listener(w,false);
    saved.pages.delete(w);
    await saved.finish();
    saved.delay.portal_messages_more=600;
    await w.evaluate(()=>{
      window.cut=false;
      new MutationObserver(()=>window.cut ||= document.body.innerText.includes('cut short'))
        .observe(document.querySelector('.transcript'),{childList:true,subtree:true});
    });
    await listener(w,true);
    await w.locator('.msg.assistant:not(.streaming):not(.terminal)').getByText('Almost finished').waitFor();
    assert(!await w.evaluate(()=>window.cut));
    await w.close();
  };
  checks.empty = async () => { // real-11
    const stopped=server();
    stopped.messages.push(row('stop','assistant','',{stopped_reason:'user'}));
    const x=await page(stopped);
    await x.getByText('You stopped this.').waitFor();
    assert.doesNotMatch(await x.locator('.transcript').innerText(),/no content returned/);
    await x.close();
  };

  checks.twice = async () => { // code-2 and pages-2, including a delayed earlier page
    for(const action of ['Send','Continue','Send again','Try again'])for(const deep of [false,true]){
      if(deep && ['Send','Continue'].includes(action))continue;
      const api=server();
      api.hello.offers=[...api.hello.offers,'replies.failure'];
      api.messages.push(prompt,...(deep?more.map((m,i)=>({...m,created_at:iso(2+i)})):[]),
        row('cut','assistant','First half.',{request_id:'phone',...(action==='Try again'?{failure}:
          {stopped_reason:action==='Continue'?'tool_round_limit':'restarted'})},90));
      api.delay.portal_messages_more=300;
      const p=await page(api);
      if(action==='Send') await box(p).fill(prompt.content);
      await btn(p,action).dblclick();
      await wait(750);
      assert.deepEqual(sends(api).map(x=>x.content),[action==='Continue'?'continue':prompt.content],action);
      await api.begin(sends(api)[0].request_id);
      assert.equal(await p.locator('.reply-failure button,.reply-status button').count(),0);
      await p.close();
    }
    const api=server();
    api.hello.offers=[...api.hello.offers,'replies.failure'];
    api.messages.push(row('failed','assistant',failure.text,{failure}),reply);
    const p=await page(api);
    assert.equal(await p.locator('.reply-failure button').count(),0);
    await p.close();
  };
  checks.phone = async () => { // pages-2, missing prompt when the phone reports a failure
    const api=server();
    api.hello.offers=[...api.hello.offers,'replies.failure'];
    const p=await page(api);
    await wait(300);
    api.delay.portal_messages_more=900;
    api.messages.push(prompt,row('failed','assistant',failure.text,{request_id:'phone',failure},3));
    await api.emit({...ids,type:'error',code:'upstream_error',seq:199,final:true,failure,message:failure.text});
    await btn(p,'Try again').dblclick();
    await wait(1300);
    assert.deepEqual(sends(api).map(x=>x.content),[prompt.content]);
    await p.close();
  };
  const summary='.decided-today summary', modal='.opened-decision';
  function decisions(offered=true){
    const api=server();
    api.hello.offers=[...api.hello.offers,'decided.list','today',...(offered?['decided.open']:[])];
    api.messages.push(reply,...more.map((m,i)=>({...m,created_at:iso(10+i)})));
    const items=[
      {kind:'approval',title:'Check the market opening times?',result:'Bob found the Sunday hours.',
        data:{details:{command:'cat market/sunday-hours.txt'}}},
      {kind:'question',title:ask.question,decision:'answered',answer:'North',result:'Bob planned the route from the north gate.',
        data:{summary:ask.question,choices:ask.choices}},
      {kind:'builder',title:'Update the market guide?',result:'Builder saved the new opening times.',
        data:{details:{path:'market/guide.md',diff:'- Sunday from 9 am\n+ Sunday from 8 am'}}},
      {kind:'job',title:'Change the market map?',decision:'denied',result:null,data:{diff:'- East gate\n+ North gate'}},
    ].map((d,i)=>({id:'d'+i,decision:'approved',conversation_id:id,chat_title:'Weekend market',at,
      about:{title:d.title,facts:[{label:'File',value:d.data.details?.path??'sunday-hours.txt'}],
        risk:i?'high':'low',risk_reason:i?'This will change a file.':'This only reads a file.',raw:true},
      message_id:'r',...d}));
    api.hook=(_,cmd,args)=>{
      if(cmd==='portal_today')return routes.find(r=>r.op==='today').answer;
      if(cmd==='portal_decided_list')return {items:items.map(({about,data,result,message_id,...row})=>row),total:items.length,offset:0,limit:100,stamp:'d'};
      if(cmd==='portal_decided_open')return {items:items.filter(d=>d.kind+':'+d.id===args.id),total:1,offset:0,limit:100,stamp:'one'};
    };
    return api;
  }
  async function decisionChecks(p,shot){
    await need(p);
    await p.locator(summary).filter({hasText:'4'}).waitFor();
    assert(!await p.locator('.decided-today details').evaluate(e=>e.open));
    await p.locator(summary).click();
    for(const [i,kind] of ['approval','question','builder','job'].entries()){
      await p.locator('.decided-today details button').nth(i).click();
      const dialog=p.locator(modal);
      await dialog.locator('time').waitFor();
      assert.deepEqual(await dialog.locator('button').allInnerTexts(),['Back','Open chat']);
      if(kind==='question'){
        assert.match(await dialog.locator('.quick-reply strong').innerText(),/North/);
        assert.match(await dialog.innerText(),/West/);
      } else {
        await dialog.locator('summary').click();
        assert.match(await dialog.locator('pre').innerText(),[/cat market/,null,/Sunday from 8 am/,/East gate/][i]);
      }
      if(kind!=='job')await shot?.('decided-'+kind);
      if(i%2)await btn(p,'Back').click();
      else await p.keyboard.press('Escape');
      await dialog.waitFor({state:'hidden'});
    }
    await p.locator('.portal-rail [data-id="tasks"]').click();
    await p.locator(summary).click();
    await p.locator('.decided-today details button').first().click();
    await p.locator(modal).getByText('Bob found the Sunday hours.').waitFor();
    await btn(p,'Open chat').click();
    await p.waitForFunction(()=>document.activeElement?.dataset.messageId==='r');
    assert(await p.locator('[data-message-id="r"]').evaluate(e=>{
      const bounds=e.closest('.transcript').getBoundingClientRect(),r=e.getBoundingClientRect();
      return r.bottom>=bounds.top && r.top<=bounds.bottom;
    }));
  }
  checks.decisions=async()=>{
    const api=decisions(),p=await windowFor(api);
    await decisionChecks(p);
    await p.close();
    const legacy=decisions(false),w=await windowFor(legacy);
    await need(w);
    await w.locator(summary).click();
    await w.locator('.decided-today details button').first().click();
    await w.locator('#composer:enabled').waitFor();
    assert(!legacy.calls.some(c=>c.cmd==='portal_decided_open'));
    await w.close();
  };
  checks.pictures=async()=>{
    const rows=[];
    for(const theme of ['dark','light'])for(const size of [100,160]){
      const api=decisions();
      api.messages.splice(2);
      const p=await page(api,theme,size);
      const shotFor=w=>async name=>{
        await w.mouse.move(0,0);
        await w.evaluate(()=>document.fonts.ready);
        await wait(160);
        const file=[theme,size,name].join('-')+'.png';
        const audit=await w.evaluate(measure);
        await w.screenshot({path:resolve(dir,file),animations:'disabled',caret:'hide'});
        rows.push({file,...audit});
        assert.deepEqual(audit.overflow,[],file);
        assert.deepEqual(audit.pairs.filter(pair=>pair.ratio<(pair.kind==='text'?4.5:3)),[],file);
        assert(!await w.locator(modal).evaluateAll(ds=>ds.some(d=>d.scrollWidth>d.clientWidth+2)));
      };
      const shot=shotFor(p);
      api.messages.push(prompt,{...reply,metadata:{...reply.metadata,stopped_reason:'restarted'}});
      await api.change('chat');
      await btn(p,'Send again').waitFor();
      await shot('cut-short');
      const hook=api.hook;
      api.hook=(p,cmd,args)=>cmd==='portal_send'?fail('invalid_pin',refusal):hook(p,cmd,args);
      await send(p,'Please add the flower stalls to the walk.');
      await p.locator(card).getByText('Remove').waitFor();
      await shot('refused');
      await p.locator(card).getByText('Remove').click();
      api.messages.splice(2);
      await open(p);
      await question(api);
      await p.locator('.ask-card').waitFor();
      await shot('waiting');
      await listener(p,false);
      await send(p,'I’ll bring a map as well.');
      await p.getByText('Sends when connected').waitFor();
      await shot('connection-lost');
      await listener(p,true);
      await p.close();
      const d=await windowFor(decisions(),1440,size,theme);
      await decisionChecks(d,shotFor(d));
      await d.close();
    }
    await writeFile(resolve(dir,'measurements.json'),JSON.stringify(rows,null,2));
    assert.equal(rows.length,28);
  };
  const only=process.argv.slice(3);
  for(const [name,test] of Object.entries(checks)){
    if(only.length && !only.includes(name))continue;
    try {await test();assert.deepEqual(errors.splice(0),[]);console.log(name,'passed');}
    catch(e){console.error(name,e);process.exitCode=1;}
  }
}
