import React from 'react';
import {createRoot} from 'react-dom/client';
import {looks} from '../src/portal/look/store';
import {WakingTimers} from '../src/portal/WakingTimers';
import {SelfRepair} from '../src/portal/SelfRepair';
import {PcPhoneApprovals,PcCard} from '../src/portal/PcAccess';
import {BuilderApprovalCard} from '../src/portal/BuilderApprovalCard';
import {WorkflowWaitCard,WorkflowContext} from '../src/portal/WorkflowViews';
import {WorkflowStore} from '../src/portal/workflow-store';

const chrome=location.search.includes('chrome');
const roots=[], attach=Element.prototype.attachShadow;
Element.prototype.attachShadow=function(options){
  const root=attach.call(this,options);
  roots.push(root);
  return root;
};
const surface=label=>roots.find(r=>r.host.isConnected && r.querySelector('dialog,aside')?.ariaLabel===label);
const modal=()=>roots.filter(r=>r.host.isConnected && r.querySelector('dialog[open]')).at(-1);
const wait=ms=>new Promise(done=>setTimeout(done,ms));
const check=(ok,text)=>{if(!ok)throw Error(text)};
async function until(fn,reason,timeout=3000){
  const end=performance.now()+timeout;
  while(!fn()){check(performance.now()<end,reason);await wait(40)}
  return fn();
}
async function step(command){
  await new Promise(resolve=>{
    window.next=()=>{window.p7=null;resolve()};
    window.p7=command;
  });
  await wait(110);
}
const button=(text,root=document)=>[...root.querySelectorAll('button')].find(b=>b.textContent.trim()===text);
const click=async(node,shot)=>{
  check(node,'control missing for '+shot);
  node.scrollIntoView({block:'center',behavior:'instant'});
  await wait(100);
  const b=node.getBoundingClientRect();
  check(b.width && b.height,'control hidden for '+shot);
  await step({shot,click:[Math.round(b.x+b.width/2),Math.round(b.y+b.height/2)]});
};
const base='[data-look="message"]{border-radius:18px}';
const draft='[data-look="message"]{padding:17px}';
const risky='Change the shopping list?';
const tab=async id=>{document.querySelector('.portal-rail [data-id="'+id+'"]').click();await wait(180)};
const change=async patch=>{await looks.change(patch);await wait(130)};
const chat=async()=>{
  await tab('agents');
  if(!document.querySelector('.msg.assistant')) {
    const contact=await until(()=>[...document.querySelectorAll('.agent-contact button')].find(b=>b.textContent.includes('Weekend market')),'chat');
    contact.click();
  }
  await until(()=>document.querySelector('.msg.assistant'),'chat messages');
};
const editor=async()=>{
  await tab('settings');
  button('Appearance')?.click();
  const details=await until(()=>document.querySelector('.style-editor'),'editor');
  details.open=true;
  details.scrollIntoView({block:'center'});
  await wait(150);
  return details.querySelector('textarea');
};
function type(field,text){
  Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype,'value').set.call(field,text);
  field.dispatchEvent(new Event('input',{bubbles:true}));
}
const aux=document.createElement('div');
aux.className='portal';
aux.style.cssText='position:fixed;left:0;top:0;display:block;width:52vw;height:auto;z-index:99;padding:20px';
const root=createRoot(aux);
async function render(content){
  document.body.append(aux);
  root.render(content);
  await wait(190);
}
const card={request:{id:'write',task_id:'task',agent:'Builder',conversation_id:'assistant',operation:'pc.write',
  args:{path:'C:\\Shop\\list.txt'},expires_at:Date.now()/1000+300},mode:'approve',root:'C:\\Shop',running:false,protected_reason:null,
  about:{title:risky,risk:'risky',facts:[{label:'File',value:'groceries.txt'}],risk_reason:'This replaces the previous file.',raw:false}};
const results=JSON.parse(localStorage.getItem('results')||'[]');
async function test(id,run){
  let result='PASS';
  try{await run()}catch(e){result='FAIL '+e.message}
  results.push('css-'+id+' '+result);
  localStorage.setItem('results',JSON.stringify(results));
  if(chrome)await step({log:results.at(-1)});
  for(let i=0;modal() && i<3;i++)await step({key:'Escape'});
  root.render(null);aux.remove();
  looks.keep();looks.resume();looks.undoStyles();
  await change({type:null,wide:null,css:null,devices:{[looks.device]:{look:null}}});
}
async function run(){
  await import('./look-fixture.jsx');
  await until(()=>document.querySelector('.portal-rail') && looks.get().owner,'boot',9000);
  await wait(450);
  if(!localStorage.getItem('restart')){
    await test(1,async()=>{
      const records=[];
      await change({css:base});
      let resumed=false;
      await render(<WakingTimers value={{waking:'off',timers:[]}} change={mode=>resumed=mode==='on'}/>);
      await click(button('Resume waking',aux));
      check(resumed && !modal(),'waking must stay inline');
      const observation={state:'wedged',observed:'Needs repair'};
      const invoke=async(op,args)=>{
        if(args)records.push([op,args]);
        return op==='pc_phone_approvals'?!!args?.enabled:{observation,verification:observation};
      };
      await change({css:'[aria-label="Confirm backup restore"] button,[aria-label="PC access"],[aria-label="Confirm all WSL shutdown"] {opacity:0}'});
      for(const action of ['restore','shutdown']){
        const status={repairable:true,needs:action+'_confirmation',observation,backup:{id:'sample',path:'Backup folder',time:1798334400}};
        await render(<SelfRepair key={action} settings control={{status,setStatus:()=>{},refresh:()=>{}}} invoke={invoke}/>);
        await click(button(action==='restore'?'Review backup restore':'Review WSL shutdown',aux));
        check(modal() && !aux.querySelector('[role=dialog]'),action+' confirmation exposed');
        await click(button('Cancel',modal()));
        check(records.length===(action==='restore'?0:1),'cancel wrote');
        await click(button(action==='restore'?'Review backup restore':'Review WSL shutdown',aux));
        await click(modal().querySelector('[role=dialog] button:last-child'),'01-'+action);
      }
      await render(<PcPhoneApprovals invoke={invoke}/>);
      check(!aux.querySelector('input'),'phone approval switch exposed');
      await click(button('Phone approvals for this PC',aux));
      await click(modal().querySelector('input'),'01-phone');
      check(records.length===3 && records[0][1].backupId==='sample' && records[1][1].shutdownConfirmed && records[2][1].enabled,'wrong repair or phone receipt');
    });
    await test(2,async()=>{
      await step({size:960});
      await chat();
      await change({type:{size:160},css:'[data-look=tile],[data-id=needs],.approval-row,.needs-page,.ask-card {display:none}'});
      const notice=()=>surface('Waiting for you');
      check(notice()?.textContent.includes('4 waiting'),'no independent waiting count');
      const box=notice().querySelector('aside');
      check(box.scrollWidth<=box.clientWidth+1 && box.offsetHeight<85,'count clipped');
      const b=box.getBoundingClientRect();
      for(const selector of ['#composer','.composer-send button']){
        const r=document.querySelector(selector).getBoundingClientRect();
        check(r.width>0 && (r.bottom<=b.top||r.top>=b.bottom||r.left>=b.right||r.right<=b.left),'covered '+selector);
      }
      await click(notice().querySelector('button[aria-label=Close]'),'02-count');
      check(!notice(),'count did not close');
      const rows=fixtureData.approvals;
      const saved=structuredClone(rows);
      const add=id=>rows.push({...saved[0],id,about:{...saved[0].about,title:id+'?'}});
      const refresh=async()=>{button('Check again',modal()||document).click();await wait(320)};
      await tab('needs');
      rows.pop();await refresh();check(!notice(),'dismissal lost after removal');
      add('New');await refresh();
      await click(button('Review',notice()));
      const list=modal();
      check(list && list.textContent.includes('Which route should I draw?') && list.textContent.includes(risky),'list missing question or approval');
      const changed=async()=>{
        fixtureEvent({event:'waiting_changed',data:{type:'waiting_changed'}});
        await wait(400);
      };
      rows.splice(1,1);await changed();
      check(modal()===list && !list.textContent.includes(risky) && list.textContent.includes('3 waiting'),'phone answer stale');
      add('Another');await changed();
      check(modal()===list && list.textContent.includes('Another?') && list.textContent.includes('4 waiting'),'new arrival missing');
      await click(button('Approve',list),'02-list');
      await until(()=>rows.length===2 && !list.textContent.includes('Read the shopping list?'),'approval receipt');
      saved[0].id='fresh';rows.splice(0,rows.length,...saved);await refresh();
      await click(button('Open conversation',list),'02-updated');
      check(!modal(),'conversation left list open');
    });
    await test(3,async()=>{
      await tab('home');
      for(const [i,css] of [base,'[data-look="rail"]{gap:8px}','[data-look=tab][data-id=settings]{font-weight:bold}'].entries()){
        await step({size:[620,960,1440][i]});
        await change({css,theme:['light','dark','system'][i],wide:{rail:['left','top','right'][i]},type:{size:160}});
        document.querySelector('.portal').dataset.labels='false';
        await wait(1150);
        check(!surface('Your styles'),'false alarm on example '+i);
      }
      const page=document.createElement('dialog');
      document.querySelector('.portal').append(page);page.showModal();await wait(1200);
      check(!surface('Your styles'),'false alarm under a modal');
      page.close();page.remove();
      // Simulate the visibility signal a minimised WebView sends.
      Object.defineProperty(document,'hidden',{value:true,configurable:true});
      document.dispatchEvent(new Event('visibilitychange'));
      try {
        await change({css:'*{visibility:hidden}'});await wait(1200);
        check(!surface('Your styles'),'checked a hidden window');
      } finally {
        delete document.hidden;
        document.dispatchEvent(new Event('visibilitychange'));
      }
      for(const css of ['*{display:none}','*{opacity:0}','*{pointer-events:none}',':scope::before{content:"";position:fixed;inset:0;background:white;z-index:2147483647}', '.portal-rail{transform:translateX(200vw)}']){
        await change({css});
        const warning=await until(()=>surface('Your styles'),'no recovery for '+css,1800);
        check(warning.textContent.includes('Ctrl+Alt+0'),'shortcut omitted');
        await click(button('Use the recommended look',warning),css.startsWith('*{display')?'03-hidden':undefined);
        check(looks.get().safe && !document.adoptedStyleSheets.length,'did not recover');
        await change({css:base});looks.resume();
      }
    });
    await test(4,async()=>{
      await step({size:1024});await tab('needs');await change({css:base});
      await click(button(risky));
      const review=modal();
      check(review,'decision missing');
      await looks.changed({author_kind:'agent',author:'builder',summary:'New colours',note:'Notes on colours. '.repeat(22),revision:31},'Builder');
      await wait(220);await step({shot:'04-review'});
      check(!surface('Look change') && modal()===review,'agent note covers decision');
      await click(button('Close',review));
      await click(button('Keep',surface('Look change')),'04-notice');
      check(!looks.get().hint,'inert Keep');
    });
    await test(9,async()=>{
      await step({size:1440});await change({css:base,type:{size:160},wide:{scale:150}});
      await tab('needs');await click(button(risky));
      const panel=modal(), r=panel.querySelector('dialog').getBoundingClientRect();
      await step({shot:'09-large'});
      check(parseFloat(getComputedStyle(panel.querySelector('dd')).fontSize)>=38 && r.width<=innerWidth && r.height<=innerHeight,'protected review ignored text size');
    });
    if(chrome){
      await test(7,async()=>{
        await step({size:1180});await change({css:base});
        await render(<PcCard card={card} invoke={async()=>{}} refresh={async()=>{}}/>);
        await click(button('Review PC request',aux));
        const panel=modal();
        panel.querySelector('.more-decisions').open=true;
        const select=panel.querySelector('select');select.value='yolo';select.dispatchEvent(new Event('change',{bubbles:true}));
        await wait(110);await click(button('Save PC access',panel));
        const next=modal();
        await step({shot:'07-yolo'});
        check(next!==panel && next.querySelector('button:last-child').getBoundingClientRect().bottom<=innerHeight,'Yolo warning outside own window');
      });
      await test(8,async()=>{
        await tab('needs');
        looks.tryStyles(base,{css:base});await looks.changed({author_kind:'human'});await wait(140);
        const survived=looks.get().trying;
        if(!survived){looks.tryStyles(base,{css:base});await wait(140)}
        await click(button(risky));const review=modal();
        await wait(15300);
        check(survived && modal()===review && !!review && !surface('Style preview'),'unrelated change or timeout cancelled review');
        await click(button('Close',review));await until(()=>!looks.get().trying,'expiry did not resume');
      });
      await test(10,async()=>{
        await tab('needs');
        for(const css of ['  \n','p {colr:red}']){
          await change({css});
          check(document.querySelectorAll('.needs-page .decision-row').length===3 && !document.adoptedStyleSheets.length,'unapplied styles changed inline decisions');
        }
        const alert=surface('Your styles');
        check(alert?.textContent.includes('Line 1'),'no reason');
        await click(button('Close',alert),'10-refused');
        check(!surface('Your styles'),'reason still open');
      });
      await test(11,async()=>{
        await change({css:base});
        const waitRow={wait_id:'stage',kind:'gate',prompt:'Continue?',state:'open',stage_key:'a',conversation_id:'assistant'};
        const client={builderModeGet:async()=>({}),builderApprovalGet:async()=>({})};
        const store=new WorkflowStore(client,'sample');
        await render(<><BuilderApprovalCard client={client} approvalId="b1" conversationId="assistant" scope="sample"/>
          <WorkflowContext.Provider value={{store}}><WorkflowWaitCard wait={waitRow} run={{id:'a',name:'Sample',stages:[]}} transcript/></WorkflowContext.Provider></>);
        for(const id of ['approval-b1','workflow-wait-stage']){
          const target=document.getElementById(id);
          check(target?.matches('button[aria-haspopup=dialog]'),'missing '+id);target.focus();check(document.activeElement===target,'cannot focus '+id);
        }
        root.render(null);aux.remove();
        for(const place of ['chat','needs','waiting']){
          if(place==='waiting')await click(button('Review',surface('Waiting for you')));
          else {
            await tab('needs');
            if(place==='chat'){
              await click(button(risky).closest('.need-card').querySelector('.open-need'));
              await until(()=>document.activeElement.id==='approval-decision1','approval jump');
            }
            await click(await until(()=>button(risky),'decision in '+place));
          }
          await click(button('Ask',modal()));
          await until(()=>document.activeElement.id==='composer','Ask lost focus from '+place);
          await step({key:'x'});check(document.activeElement.value.includes('x'),'typing lost');
          if(place==='waiting')await step({shot:'11-ask'});
        }

      });
      await test(6,async()=>{
        const device=looks.device;
        await change({css:base,devices:{[device]:{look:{css:draft}}}});
        await change({theme:'dark',mascot:false});
        await step({key:'Control+Alt+0'});
        const before=looks.get().revision;
        check(button('Remove my styles'),'remove missing in recommended look');
        await click(button('Remove my styles'),'06-remove');
        const state=looks.get();
        check(!state.safe && !state.css && !state.patch.css && state.revision===before+1 && state.look.theme==='dark' && !state.look.mascot,'wrong recovery edit');
        await looks.action('undo');
        check(looks.get().css===draft && looks.get().patch.css===base,'undo did not restore both sheets');
      });
      type(await editor(),draft);await wait(200);await tab('home');
      localStorage.setItem('restart','draft');await step({restart:true});
    }
  }else{
    if(localStorage.getItem('restart')==='draft') await test(5,async()=>{
      let box=await editor();
      check(box.value===draft && document.querySelector('.style-editor summary').textContent.includes('Unsaved'),'draft lost on restart');
      await step({shot:'05-draft'});
      await click(button('Try'));await chat();await wait(15200);box=await editor();
      check(!looks.get().trying && box.value===draft,'draft lost after preview');
      await change({css:base});check(box.value===draft,'draft overwritten by other styles');
      const owner=looks.get().owner;
      const row={patch:looks.get().patch,revision:60};
      await looks.connect(owner,{lookGet:async()=>row,lookUpdate:async()=>{throw Error('declined')}});
      await click(button('Try'));await click(button('Keep',surface('Style preview')));
      check(looks.get().message && box.value===draft,'draft lost on failed save');
      await looks.connect('different',{});await wait(100);check((await editor()).value!==draft,'draft shared between owners');
      await looks.connect(owner,{});box=await editor();check(box.value===draft,'draft missing for owner');
      await click(button('Try'));await click(button('Keep',surface('Style preview')));
      check(looks.get().css===draft && !looks.getDraft() && !localStorage.getItem('bobportal.look.draft.'+owner),'draft not cleared after save');
      type(box,base);await wait(150);
      await click(button('Discard'));if(modal())await click(button('Discard',modal()));
      check(box.value===draft && looks.getDraft()===undefined,'discard failed');
    });
    if(localStorage.getItem('restart')==='draft'){
      await change({css:'*{display:none}'});
      localStorage.setItem('restart','cache');await step({restart:true});
    }
    await test('3 startup',async()=>{
      const warning=await until(()=>surface('Your styles'),'cached hidden look',2000);
      await click(button('Use the recommended look',warning),'03-cache');
      const {owner,patch,revision}=looks.get();
      const remote={patch:{...patch,css:'*{opacity:0}'},revision:revision+3,author_kind:'agent',author:'Builder',note:'New colours'};
      await looks.connect(owner,{lookGet:async()=>remote,lookUpdate:async()=>remote});
      looks.resume();await wait(1300);
      const hint=surface('Look change');
      check(hint?.textContent.includes('Builder') && hint.textContent.includes('Ctrl+Alt+0'),'missed agent edit on restart');
      await click(button('Keep',hint),'03-agent');
      check(!looks.get().hint,'startup hint stuck');
      await looks.connect(owner,{});
    });
    await test(12,async()=>{
      const {messages}=fixtureData;
      while(messages.length<500)messages.push({...messages[1],id:String(messages.length),content:'Market note '+messages.length});
      await chat();
      await until(()=>document.querySelectorAll('[data-look=message]').length===500,'long chat',9000);
      const css=Array.from({length:20},(_,i)=>':scope:has(p:nth-child('+(i+2)+') ~ li ~ div) *{padding:1px}').join('\n');
      const start=performance.now();await change({css});
      const took=Math.round(performance.now()-start);
      await step({log:'500 messages, apply '+took+' ms'});
      check(looks.get().cssError?.includes('too slow') && !document.adoptedStyleSheets.length,'slow sheet stayed installed ('+took+'ms)');
      await step({shot:'12-slow',key:'Control+Alt+0'});check(looks.get().safe,'shortcut failed');
    });
  }
  const summary=results.join('\n');
  window.p7=results.some(r=>r.includes('FAIL'))?{error:summary}:{done:summary};
}
run().catch(e=>window.p7={error:e.message+' '+e.stack});
