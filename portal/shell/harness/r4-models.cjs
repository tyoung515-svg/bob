// Model lists that stay current: a made-up server with the new fields, one without them, and an expired sign-in.
'use strict';
const assert=require('node:assert/strict');
const {JSDOM}=require('jsdom');
const dom=new JSDOM('<div id="root"></div>',{url:'http://localhost',pretendToBeVisual:true});
for(const k of ['window','document','HTMLElement','Event','CustomEvent','localStorage'])global[k]=dom.window[k];
global.IS_REACT_ACT_ENVIRONMENT=true;
const listeners=new Set(),events=require.resolve('@tauri-apps/api/event');
require.cache[events]={id:events,filename:events,loaded:true,exports:{listen:async(_,fn)=>{listeners.add(fn);return()=>listeners.delete(fn);}}};
const React=require('react'),{act}=React,{createRoot}=require('react-dom/client');
const {ModelSetup}=require('../src/portal/ModelSetup.tsx');
const {ConversationModelPicker,ModelPicker,modelName}=require('../src/portal/ModelPicker.tsx');
const {readableModel}=require('../src/portal/model-names.ts');
const flush=async(fn=()=>{})=>act(async()=>{await fn();await Promise.resolve();});
let root,calls,gpt,claude,chosen,gate;
const status=()=>({lane:'fixture',providers:{openai_signin:true},ready:true,default_backend:'openai_codex',signin_in_progress:false,
  chatgpt:{signed_in:true,selected_model:'gpt-6.2-sol',last_refresh:'2026-12-03T09:00:00+00:00',model_selection_required:false},
  claude:{signed_in:true,selected_model:chosen,last_checked:null,model_selection_required:false}});
const list=(slugs,extra={})=>({...status().chatgpt,ok:true,account_default:slugs[0],
  models:slugs.map((slug,i)=>({slug,account_default:i===0,selected:slug==='gpt-6.2-sol'})),...extra});
const OLD=['gpt-6.2-sol','gpt-6.1-sol'],NEW=['gpt-6.3-astra','gpt-6.2-sol'];
const FULL=[['default','Account default'],['opus','Opus (now Opus 5.6)'],['haiku','Haiku (now Haiku 5.5)'],['claude-opus-5-6','Opus 5.6'],['claude-sonnet-5','Sonnet 5']].map(([slug,label])=>({slug,label}));
const FOUR=['default','fable','opus','sonnet'].map(slug=>({slug,label:slug==='default'?'Account default':slug}));
async function invoke(cmd,args){calls.push({cmd,args});switch(cmd){
  case 'runtime_model_providers':return require('./model-provider-fixture.cjs');
  case 'runtime_model_status':return status();
  case 'runtime_model_openai_models':if(gate)await gate.promise;return gpt;
  case 'runtime_model_claude_models':return claude;
  case 'runtime_model_claude_set_model':chosen=args.model;return{ok:true};
  case 'runtime_model_openai_login':gpt=list(NEW,{read_at:'2026-12-29T10:30:00+00:00',problem:null,change:null});return{ok:true};
  default:throw Error('Unexpected '+cmd);
}}
const text=()=>document.body.textContent;
const count=cmd=>calls.filter(c=>c.cmd===cmd).length;
const buttons=label=>[...document.querySelectorAll('button')].filter(b=>b.textContent===label);
const labelled=label=>document.querySelector(`button[aria-label="${label}"]`);
const options=select=>[...select.options].slice(1).map(o=>o.textContent);
async function show(element){if(root)await flush(()=>root.unmount());root=createRoot(document.getElementById('root'));await flush(()=>root.render(element));await flush();}
const open=()=>{calls=[];return show(React.createElement(ModelSetup,{invoke}));};
module.exports=(async()=>{
  for(const [raw,name] of [['gpt-6.3-astra','GPT-6.3 Astra'],['gpt-6-luna','GPT-6 Luna'],['GPT (ChatGPT sign-in) / gpt-6.3-astra','GPT (ChatGPT sign-in) / GPT-6.3 Astra'],
    ['claude-opus-5-6','Opus 5.6'],['claude-sonnet-5','Sonnet 5'],['claude-haiku-5-5-20261001','Haiku 5.5'],['opus · claude-opus-5-5','opus · Opus 5.5'],
    ['Opus (now Opus 5.6)','Opus (now Opus 5.6)'],['gpt-4o','gpt-4o'],['gpt-oss-20b','gpt-oss-20b'],['my-claude-opus-5-mix','my-claude-opus-5-mix'],['openai/gpt-6.1','openai/gpt-6.1'],['','']])
    assert.equal(readableModel(raw),name);

  // A server with the new fields.
  chosen='claude-opus-5-6';gpt=list(OLD,{read_at:'2026-12-03T09:00:00+00:00',problem:null,change:null});claude={ok:true,models:FULL,program:'2.1.358'};
  await open();
  const pick=()=>document.getElementById('chatgpt-model');
  assert.deepEqual(options(pick()),['GPT-6.2 Sol (account default)','GPT-6.1 Sol']);
  assert.match(text(),/Signed in · GPT-6\.2 Sol/);assert.match(text(),/List last read: .*2026/);
  const card=document.querySelector('[aria-label="Claude sign-in"]'),choice=card.querySelector('select');
  assert.deepEqual(options(choice),FULL.map(row=>row.label));assert.equal(choice.value,'claude-opus-5-6');
  assert.deepEqual([...choice.querySelectorAll('optgroup option')].map(o=>o.value),['claude-opus-5-6','claude-sonnet-5']);
  assert.match(card.textContent,/Chosen model: Opus 5\.6/);assert.match(card.textContent,/Claude Code 2\.1\.358/);
  assert.doesNotMatch(text(),/is out|Update/,'no line while Bob has the newest');
  // Refresh: busy while it reads, then the new model, its date, what changed, and every picker is told.
  let told=0;const heard=()=>{told++;};window.addEventListener('bob-model-changed',heard);
  let finish;gate={promise:new Promise(resolve=>{finish=resolve;})};
  gpt=list(NEW,{read_at:'2026-12-29T10:30:00+00:00',problem:null,change:{at:'2026-12-29T10:30:00+00:00',new:['gpt-6.3-astra'],gone:['gpt-6.1-sol']}});
  await flush(()=>labelled('Refresh list of ChatGPT models').click());
  assert.ok(labelled('Refresh list of ChatGPT models').disabled);assert.match(text(),/Reading the list…/);
  await flush(()=>labelled('Refresh list of ChatGPT models').click());
  await flush(()=>finish());gate=null;await flush();
  assert.equal(count('runtime_model_openai_models'),2);assert.equal(told,1);
  assert.deepEqual(options(pick()),['GPT-6.3 Astra (account default)','GPT-6.2 Sol']);
  assert.match(text(),/New: GPT-6\.3 Astra\. No longer offered: GPT-6\.1 Sol\./);
  assert.equal(pick().value,'gpt-6.2-sol','the chosen model stays');
  claude={...claude,newer_program:'2.1.360'};
  await flush(()=>labelled('Refresh list of Claude models').click());assert.equal(count('runtime_model_claude_models'),2);
  assert.match(card.textContent,/Claude Code 2\.1\.360 is out; Bob uses 2\.1\.358\./);assert.doesNotMatch(text(),/Update/,'a plain line, no button');
  await flush(()=>{choice.value='haiku';choice.dispatchEvent(new Event('change',{bubbles:true}));});
  assert.deepEqual(calls.find(c=>c.cmd==='runtime_model_claude_set_model').args,{model:'haiku'});

  // The account asks for a new sign-in: one sentence, one button beside the old list.
  told=0;gpt=list(OLD,{ok:false,read_at:'2026-12-03T09:00:00+00:00',problem:'ChatGPT asks you to sign in again.',change:null,error:{code:'chatgpt_models_unavailable',detail:'ChatGPT models could not be read. Try refreshing or sign in again.'}});
  await open();
  assert.equal(text().split('ChatGPT asks you to sign in again.').length,2);assert.doesNotMatch(text(),/could not be read/);
  assert.match(text(),/Sign-in expired · GPT-6\.2 Sol/);assert.deepEqual(options(pick()),['GPT-6.2 Sol (account default)','GPT-6.1 Sol']);assert.ok(pick().disabled);
  assert.equal(buttons('Sign in with OpenAI (ChatGPT)').length,0);assert.equal(buttons('Sign in again').length,1);
  await flush(()=>labelled('Refresh list of ChatGPT models').click());assert.equal(told,0,'a failed reading changes no picker');
  await flush(()=>buttons('Sign in again')[0].click());await flush();await flush();
  assert.equal(count('runtime_model_openai_login'),1);assert.doesNotMatch(text(),/sign in again|expired/);
  assert.ok(options(pick()).includes('GPT-6.3 Astra (account default)'));
  gpt=list(OLD,{ok:false,read_at:null,problem:'ChatGPT could not be reached.',change:null,error:{code:'chatgpt_models_unavailable',detail:'x'}});
  await open();assert.match(text(),/ChatGPT could not be reached\./);assert.equal(buttons('Sign in again').length,0);assert.doesNotMatch(text(),/expired/);

  // Today's server: none of the new fields.
  chosen='opus';gpt=list(OLD);claude={ok:true,models:FOUR};
  await open();
  assert.equal((text().match(/List last read/g)??[]).length,1,'only the Claude list, which was read just now');
  assert.doesNotMatch(text(),/Changed on|is out|undefined|null|Invalid Date/);
  assert.match(text(),/list the Claude program accepts, not a list read from the account/);
  assert.equal(document.querySelectorAll('[aria-label="Claude sign-in"] optgroup').length,0);
  gpt={...list([]),ok:false,account_default:null,error:{code:'chatgpt_models_unavailable',detail:'ChatGPT models could not be read. Try refreshing or sign in again.'}};
  const now=Date.now;Date.now=()=>now()+70000; // Past the minute in which a restarting Bob is asked again.
  await open();assert.match(text(),/could not be read/);Date.now=now;assert.equal(buttons('Sign in with OpenAI (ChatGPT)').length,1);
  window.removeEventListener('bob-model-changed',heard);

  // Pickers in the chat.
  const row={id:'openai_codex',backend:'openai_codex',provider_label:'GPT',model:'gpt-6.2-sol',available:true,reason:null,choices:NEW.map((model,i)=>({model,label:model,default:i===1}))};
  const catalog={faces:[],models:[row],backends:[],capabilities:{}};
  assert.equal(modelName({backend:'openai_codex',model:'gpt-6.3-astra'},catalog),'GPT / GPT-6.3 Astra');
  let picked;await show(React.createElement(ModelPicker,{id:'m',catalog,pin:{backend:'openai_codex',model:'gpt-6.2-sol'},defaultName:null,disabled:false,onChange:pin=>{picked=pin;}}));
  const model=document.getElementById('m-choice');assert.deepEqual([...model.options].map(o=>o.textContent),['GPT-6.3 Astra','GPT-6.2 Sol · default']);
  await flush(()=>{model.value='gpt-6.3-astra';model.dispatchEvent(new Event('change',{bubbles:true}));});assert.deepEqual(picked,{backend:'openai_codex',model:'gpt-6.3-astra'});
  const choices=[['openai_codex','gpt-6.3-astra','gpt-6.3-astra'],['claude_code','opus','Opus (now Opus 5.6)']].map(([backend,model,name])=>({backend,model,name,label:backend+' / '+name,available:true,reason:null,where:'online'}));
  const effective={...choices[0],source:'default'};
  await show(React.createElement(ConversationModelPicker,{id:'c',shared:true,preferences:{face_id:'assistant',effective,automatic:effective,choices,effort:{choices:[],value:null}},disabled:false,onChange:pin=>{picked=pin;},onRefresh:()=>{}}));
  assert.match(text(),/Automatic.*GPT-6\.3 Astra/);const opus=[...document.querySelectorAll('button')].find(b=>b.textContent.startsWith('Opus (now Opus 5.6)'));
  await flush(()=>opus.click());assert.deepEqual(picked,{backend:'claude_code',model:'opus'});
  console.log('R4 model lists: PASS (readable names, dates, refresh and what changed, expired sign-in, exact Claude names, older server, chat pickers)');
})().catch(error=>{console.error(error);process.exitCode=1;}).finally(async()=>{if(root)await flush(()=>root.unmount());dom.window.close();});
