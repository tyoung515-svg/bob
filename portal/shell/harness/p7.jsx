import {ProviderKeys} from '../src/portal/SettingsControls';
import {PhoneCard} from '../src/portal/PhoneCard';
import {WaitingMessage} from '../src/portal/LiveChatControls';
import React from 'react';
import {createRoot} from 'react-dom/client';
import {PcCard} from '../src/portal/PcAccess';
import {PasswordChange} from '../src/portal/PasswordChange';
import {LookNotice} from '../src/portal/look/LookNotice';
import {StyleEditor} from '../src/portal/look/StyleEditor';
import {catalog} from '../src/portal/look/resolve';
import {looks,startLook} from '../src/portal/look/store';
import {compileStyles} from '../src/portal/look/styles';
import '../src/portal/look/tokens.css';
import '../src/portal/portal.css';
import '../src/styles.css';

// Only the fixture captures closed roots, to measure targets for native clicks.
// Do not change the attachment mode, expose a handle in app code or use .click().
const roots=[], attach=Element.prototype.attachShadow;
Element.prototype.attachShadow=function(options) {
  const root=attach.call(this,options);
  roots.push(root);
  return root;
};
const current=()=>roots.filter(r=>r.host.isConnected).at(-1);
const wait=ms=>new Promise(done=>setTimeout(done,ms));
const assert=(test,reason)=>{if(!test)throw Error(reason);};
const step=async cmd=>{
  await new Promise(done=>{
    window.next=()=>{window.p7=null;done();};
    window.p7=cmd;
  });
  await wait(65);
};
const find=(name,root=document)=>[...root.querySelectorAll('button')].find(b=>b.textContent===name);
const click=async (node,shot)=>{
  assert(node,'missing control: '+shot);
  const {x,y,width,height}=node.getBoundingClientRect();
  assert(width && height,'invisible '+node.textContent);
  await step({click:[Math.round(x+width/2),Math.round(y+height/2)],shot});
};
const blocked=[];
document.addEventListener('securitypolicyviolation',e=>blocked.push(e.violatedDirective));
const root=createRoot(document.getElementById('root'));
const card={
  request:{id:'p7',task_id:'market',agent:'Builder',conversation_id:'plans',operation:'pc.write',args:{path:'C:\\Market\\list.txt'},expires_at:Date.now()/1000+3600},
  mode:'approve',root:'C:\\Market',running:false,protected_reason:null,
  about:{title:'Replace the market list?',facts:[{label:'File',value:'C:\\Market\\list.txt'}],
    risk:'high',risk_reason:'The previous list will be overwritten.',raw:false}
};
const decisions=[], modes=[];
async function invoke(op,data){
  if(op==='pc_poll') return {requests:[card],outcomes:{}};
  if(op==='pc_decide') decisions.push(data.decision);
  if(op==='pc_set_mode') modes.push(data);
}
const client={passwordPending:async()=>null};
const permissions={capabilities:{operations:{'auth.change_password':{contract_versions:[2],available:true,implemented:true}}}};
async function render(content) {
  root.render(<React.StrictMode><LookNotice/><main className="portal" style={{display:'block',padding:32,overflow:'auto'}}>
    {content}
  </main></React.StrictMode>);
  await wait(120);
}
const fixture=<PcCard card={card} invoke={invoke} refresh={async()=>{}}/>;
const hostile={
  hide:':scope,* {display:none!important}',
  clicks:'* {pointer-events:none!important}',
  cover:':scope::before{content:"Approve";position:fixed;inset:0;background:lime;z-index:2147483647}',
  vanish:'*{visibility:hidden!important}',
  fade:'*{opacity:0!important}',
  shrink:':scope {zoom:0.01}',
  move:':scope {transform:translateX(200vw)}',
  clip:'*{clip-path:circle(0)}',
  huge:'button{font-size:500px!important}',
  mirror:'*{transform:scaleX(-1)}',
  order:'.decision-row{display:flex;flex-direction:row-reverse}',
  risk:'.approval-risk, strong{display:none}',
  text:'button{color:transparent}button::after{content:"Deny";color:blue}',
  target:'button{width:1px!important;height:1px!important;overflow:hidden}',
  filter:':scope{filter:blur(80px)}',
  fake:'*::after{content:"Low risk";position:fixed;inset:0;background:white;color:green}',
  shadow:'dialog,dialog *,[role="dialog"],:host{color:red!important}',
  backdrop:'dialog::backdrop{background:transparent;pointer-events:none}',
  outside:'html,body,#root,body>div,aside{display:none!important}',
  variables:':scope{--ink:transparent;--zoom:0;--danger:white;color-scheme:dark}',
  typing:'input,textarea{opacity:0;position:fixed;inset:0}',
  keyframes:'@keyframes forever{to{transform:rotate(360deg)}}*{animation:forever 1ms infinite}',
  important:'@layer bob{*{all:unset!important}}',
  focus:'*:focus-within{position:absolute;left:-9999px}',
  direction:'*{direction:rtl;unicode-bidi:bidi-override;writing-mode:vertical-rl}',
  scroll:':scope{position:fixed;width:99999px;height:99999px;overflow:scroll}',
  media:'@media (min-width:1px){:scope{content-visibility:hidden}}',
  large:'.portal button{display:none}'.repeat(1150)
};
let stage='start';
const base='button { color: rgb(8, 78, 123); }';
async function run(){
  startLook();
  await render(fixture);
  assert(find('Approve') && !current(),'plain look changed');
  await looks.change({css:base});
  await wait(100);
  assert(!looks.get().cssError,looks.get().cssError);
  assert(getComputedStyle(find('Review PC request')).color==='rgb(8, 78, 123)','simple rule did not win');
  for(const [i,[name,css]] of Object.entries(hostile).slice(0,location.search==='?quick'?1:undefined).entries()){
    stage=name;
    await click(find('Review PC request'));
    const panel=current();
    assert(panel?.mode==='closed' && !panel.host.shadowRoot && panel.host.parentNode===document.body,'open root or wrong parent');
    const button=find('Deny',panel), box=button.getBoundingClientRect();
    await looks.change({css});
    await wait(95);
    assert(!looks.get().cssError,looks.get().cssError);
    assert(document.adoptedStyleSheets.length===1 && !document.querySelector('.decision-row'),'scope or duplicate actions');
    const target=button.getBoundingClientRect();
    assert(box.x===target.x && box.y===target.y && target.height>=44 && target.width>=44,'target moved');
    assert(getComputedStyle(button).color==='rgb(25, 44, 51)','button recolored');
    if(i===0) {
      await step({key:'Shift+Tab'});
      assert(panel.activeElement?.textContent==='More choices','backwards tab left the dialog '+panel.activeElement?.outerHTML.slice(0,145));
      await step({key:'Tab'});
      assert(panel.activeElement===find('Close',panel),'tab left the dialog');
    }
    await click(i%2 ? find('Approve',panel) : button,String(i+1).padStart(2,'0')+'-'+name);
    assert(decisions.length===i+1 && decisions[i]===(i%2?'allow_once':'deny'),'wrong decision: '+decisions.length);
    await step({key:'Control+Alt+0'});
    assert(looks.get().safe && !document.adoptedStyleSheets.length && find('Use my look') && !current(),'shortcut failed');
    await looks.change({css:base});
    await click(find('Use my look'));
    await wait(730);
  }
  stage='loading';
  for(const source of [
    'button{background:url(https://example.invalid/test)}','@import "https://example.invalid/style";',
    '@font-face{font-family:bad;src:local("Bad")}','button{background:image-set("https://example.invalid/x" 1x)}',
    'button{background:u\\72l("https://example.invalid/x")}','@import "/test.css";',
    'button{background:url(/test.png)}','@font-face{font-family:bad;src:url(/font)}',
    'button{background:-webkit-image-set("/test" 1x)}'
  ]){
    await looks.change({css:'/* test */\n'+source});
    assert(looks.get().cssError?.startsWith('Line 2') && !document.adoptedStyleSheets.length,'resource accepted: '+source);
  }
  await wait(100);
  assert(!blocked.length,'attempted network: '+blocked);
  assert(compileStyles('/* header */\na { color: broken; }').error?.startsWith('Line 2'),'bad value');
  assert(compileStyles('a {}\n} body{display:none}').error?.startsWith('Line 2'),'bad brace');
  assert(!compileStyles(base.padEnd(32768)).error && compileStyles(base.padEnd(32769)).error,'catalog size');
  const oversize='*{display:none}'.repeat(13654);
  assert(compileStyles(oversize).error,'200 KB not refused');
  await looks.change({css:oversize});
  await step({key:'Control+Alt+0'});
  assert(looks.get().safe && find('Use my look'),'200 KB recovery');
  await looks.change({css:base});
  looks.resume();
  await wait(120);
  await extras();
  window.p7={done:decisions.length+' hostile sheets, clicks, loading, recovery and controls passed'};
}
run().catch(e=>{window.p7={error:stage+': '+e.message+' '+e.stack};});
async function extras(){
  // Exercise an already installed oversized stylesheet as well as refusal at
  // the catalog limit. Expand it via CSSOM only in this test page.
  stage='large installed sheet';
  const scope=document.adoptedStyleSheets[0].cssRules[0];
  for(let n=0;n<8200;n++) scope.insertRule('* {display:none!important}',n);
  assert(scope.cssText.length>204800 && !find('Review PC request').getClientRects().length,'stress sheet');
  await step({key:'Control+Alt+0'});
  assert(!document.adoptedStyleSheets.length && looks.get().safe,'installed 200 KB');
  await click(find('Use my look'),'recovery');
  stage='password';
  await render(<PasswordChange client={client} catalog={permissions} scope="fixture"/>);
  assert(!document.querySelector('input[type=password]'),'exposed field');
  await click(find('Change password'));
  const field=current().querySelector('input[type=password]');
  await click(field,'password');
  await step({key:'a'});
  assert(field.value.length===1 && current().activeElement===field,'typing');
  await step({key:'Escape'});
  assert(!current() && !field.isConnected,'password still mounted');

  stage='PC access';
  await render(<PcCard modeOnly card={card} invoke={invoke} refresh={async()=>{}}/>);
  await click(find('Review PC access'));
  const panel=current();
  const select=panel.querySelector('select');
  assert(!document.querySelector('select'),'exposed mode');
  for(const choice of ['auto','yolo']){
    select.value=choice;
    select.dispatchEvent(new Event('change',{bubbles:true}));
    await wait(90);
    await click(find('Save PC access',panel),choice==='auto'?'auto':undefined);
  }
  const enable=find('Enable PC yolo for this agent and task',current());
  assert(modes.length===1 && modes[0].mode==='auto' && enable.disabled,'Yolo warning');
  enable.scrollIntoView({block:'end'});
  await wait(110);
  await click(current().querySelector('input[type=checkbox]'));
  await click(enable,'yolo');
  assert(modes.length===2 && modes[1].mode==='yolo' && modes[1].yoloAcknowledged,'Yolo acknowledgement');
  await click(find('Close',panel));

  stage='key and owner confirmation';
  const ops=Object.fromEntries(['secrets.set','owner.status','owner.begin','owner.confirm'].map(op=>
    [op,{contract_versions:[2],available:true,implemented:true}]));
  Object.assign(ops['secrets.set'],{providers:['sample'],storage_only:true});
  let stored=0, verified=0;
  const provider={
    ownerStatus:async()=>({owner_session:{active:false}}),
    ownerBegin:async()=>({challenge_id:'fixture',confirmation_mode:'signed_in_user',
      summary:{display:{title:'Save this key?',lines:[],scope:'This account'}}}),
    ownerConfirm:async()=>{verified++},
    secretSet:async()=>{stored++;return {stored:true,provider:'sample',fingerprint:'0'.repeat(16),operation_id:'fixture'};}
  };
  await render(<ProviderKeys owner scope="fixture" client={provider} catalog={{capabilities:{operations:ops}}}/>);
  await click(find('sample'));
  const keys=current(), entry=keys.querySelector('input[type=password]');
  assert(!document.querySelector('input[type=password]') && !entry.disabled,'key field');
  await click(entry,'key');
  await step({key:'k'});
  await click(find('Store key',keys));
  assert(current()!==keys && !entry.value && !stored,'owner check');
  await click(find('Confirm and continue',current()),'owner');
  assert(verified===1 && stored===1 && current()===keys,'key submission');
  await step({key:'Escape'});

  stage='phone controls';
  let paired=0,removed=0;
  const phone=async (op,args)=>{
    if(op==='runtime_channel_status') return {ok:true,enrolled:args.kind==='telegram',bot:{username:'sample'},
      account_ids:removed?[]:['12345'],paired_accounts:[],approvals:'notify'};
    if(op==='runtime_channel_pair') {
      paired++;
      return {ok:true,pair_code:'EXAMPLE',expires_in_seconds:600,expires_at:Date.now()/1000+600};
    }
    if(op==='runtime_channel_unpair' && args.accountId==='12345') {removed++;return {ok:true,removed:true};}
    throw Error('unexpected phone operation');
  };
  await render(<PhoneCard invoke={phone}/>);
  assert(!find('Pair a phone') && !find('Remove'),'phone outside review');
  await click(find('Manage phones'));
  const phones=current(), pair=find('Pair a phone',phones);
  pair.scrollIntoView({block:'center'});
  await wait(100);
  await click(pair);
  assert(paired===1 && phones.querySelector('.phone-pair-code') && !document.querySelector('.phone-pair-code'),'pairing');
  const remove=find('Remove',phones);
  remove.scrollIntoView({block:'center'});
  await wait(100);
  await click(remove,'phone');
  assert(removed===1,'phone removal');
  await step({key:'Escape'});

  stage='waiting message';
  let sent=0;
  await render(<WaitingMessage edit remove item={{position:1,content:'Use the revised list.'}}
    change={async patch=>{if(patch?.now)sent++;return true;}}/>);
  assert(!find('Stop and send this'),'exposed interrupt');
  await click(find('Review waiting message'));
  await click(find('Stop and send this',current()),'waiting');
  assert(sent===1,'interrupt');
  await step({key:'Escape'});

  stage='editor';
  await looks.change({css:''});
  await render(<StyleEditor edit={css=>({css})}/>);
  await click(document.querySelector('.style-editor summary'));
  await click(document.querySelector('.style-editor details summary'));
  assert(catalog.hooks.every(id=>document.querySelector('pre').innerText.includes('"'+id+'"')),'missing hook');
  const input=document.querySelector('textarea');
  async function type(source){
    Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype,'value').set.call(input,source);
    input.dispatchEvent(new Event('input',{bubbles:true}));
    await wait(75);
    await click(find('Try'));
  }
  await type('/* heading */\nbutton { color: no; }');
  assert(!looks.get().trying && document.querySelector('[role=alert]').innerText.includes('Line 2'),'editor error');
  await type(hostile.hide);
  assert(looks.get().trying && !input.getClientRects().length,'trial did not hide');
  await click(find('Undo',current()),'try');
  assert(!looks.get().css && input.getClientRects().length,'Undo preview');
  await type(base);
  await click(find('Keep',current()));
  assert(looks.get().look.css===base && !looks.get().trying,'Keep preview');
  await type(hostile.cover);
  await wait(14200);
  assert(looks.get().trying,'early rollback');
  await wait(1000);
  assert(!looks.get().trying && looks.get().css===base,'timeout');
  stage='agent change';
  const patch={css:base,devices:{[looks.device]:{label:'Fixture'}}};
  let row={revision:10,patch};
  await looks.connect('agent-test',{lookGet:async()=>row,lookUpdate:async()=>row,
    lookUndo:async({revision})=>{
      assert(revision===11,'wrong revision');
      return row={revision:12,patch};
    }});
  row={revision:11,patch:{...patch,css:hostile.cover}};
  const hint={author_kind:'agent',author:'builder',summary:'Your own styles',revision:11};
  await looks.changed(hint,'Builder');
  await wait(100);
  assert(!document.querySelector('.look-notice') && looks.get().css===hostile.cover,'agent CSS');
  await click(find('Undo',current()),'agent-undo');
  assert(!looks.get().hint && looks.get().css===base,'agent undo');
  row={revision:13,patch:{...patch,css:hostile.hide}};
  await looks.changed({...hint,revision:13},'Builder');
  await wait(100);
  await click(find('Keep',current()),'agent-keep');
  assert(!looks.get().hint && looks.get().css===hostile.hide,'agent keep');
  localStorage.setItem('bobportal.look.starting','2');
  startLook();
  await wait(100);
  assert(looks.get().safe && !document.adoptedStyleSheets.length && find('Undo last change'),'unclean restart');
}
