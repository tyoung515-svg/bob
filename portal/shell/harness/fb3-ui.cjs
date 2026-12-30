'use strict';
// FB F3: pc.edit approval card shows the diff; pc.search and paged reads say what they do.
const assert = require('node:assert/strict');
const { JSDOM } = require('jsdom');
const dom = new JSDOM('<!doctype html><div id="root"></div>', { url: 'http://localhost' });
for (const name of ['window','document','HTMLElement','Event','MouseEvent','localStorage']) global[name]=dom.window[name];
global.IS_REACT_ACT_ENVIRONMENT=true;
const React=require('react'),{act}=React,{createRoot}=require('react-dom/client');
const {PcCard}=require('../src/portal/PcAccess.tsx');
const {pcRequestLabel}=require('../src/portal/ActivityTrail.tsx');
let root;
async function flush(fn){await act(async()=>{if(fn)await fn();await Promise.resolve();});}
async function mount(component,props){root=createRoot(document.getElementById('root'));await flush(()=>root.render(React.createElement(component,props)));}
async function unmount(){await flush(()=>root.unmount());}
(async()=>{
  const invoke=async()=>({});
  const base={request:{id:'request',task_id:'task',agent:'builder',conversation_id:'conversation',operation:'pc.edit',
    args:{path:'C:\\task\\a.py',old:'x = 1',new:'x = 2'},expires_at:Date.now()/1000+600},mode:'approve',root:'C:\\task',until:null,protected_reason:null,running:false};
  const diff='--- a/a.py\n+++ b/a.py\n@@ -1,2 +1,2 @@\n def f():\n-    x = 1\n+    x = 2\n';
  await mount(PcCard,{card:{...base,preview:diff},invoke,refresh:async()=>{}});
  const pre=document.querySelector('pre.pc-diff');
  assert.ok(pre,'an edit card shows the change as a diff');
  assert.equal(pre.querySelector('span.add').textContent,'+    x = 2\n');
  assert.equal(pre.querySelector('span.del').textContent,'-    x = 1\n');
  assert.equal(pre.querySelector('span.hunk').textContent,'@@ -1,2 +1,2 @@\n');
  assert.match(document.body.textContent,/1 line added · 1 line removed/);
  assert.match(document.body.textContent,/change only the text shown below/);
  assert.ok([...document.querySelectorAll('summary')].some(s=>s.textContent==='Request details'),'raw arguments stay one click away');
  await unmount();
  await mount(PcCard,{card:{...base,preview:'This edit would not apply to the file as it is now: old was not found'},invoke,refresh:async()=>{}});
  assert.match(document.querySelector('pre.pc-diff').textContent,/would not apply/,'a stale edit says so before approval');
  await unmount();
  await mount(PcCard,{card:{...base,request:{...base.request,operation:'pc.search',args:{path:'C:\\task\\src',pattern:'needle'}},root:null},invoke,refresh:async()=>{}});
  assert.match(document.body.textContent,/search the files in this folder/);
  assert.equal(document.querySelector('input[aria-label="PC task folder"]').value,'C:\\task\\src','a folder search suggests that folder');
  await unmount();
  await mount(PcCard,{card:{...base,request:{...base.request,operation:'pc.read',args:{path:'C:\\task\\a.py',offset:101,limit:50}}},invoke,refresh:async()=>{}});
  assert.match(document.body.textContent,/read lines 101–150 of this file/);
  await unmount();
  assert.equal(pcRequestLabel('pc.edit'),'Change a file on this PC');
  assert.equal(pcRequestLabel('pc.search'),'Search files on this PC');
  console.log('fb3-ui ok');
})().catch(error=>{console.error(error);process.exit(1);});
