// Full desktop, local IPC fixture. No personal browser profile or Bob connection.
import {createServer} from 'vite';
import {createRequire} from 'node:module';
import {homedir} from 'node:os';
import {resolve} from 'node:path';
import {mkdir} from 'node:fs/promises';
import assert from 'node:assert/strict';
const {chromium}=createRequire(import.meta.url)(resolve(homedir(),'Projects/napkincraft/node_modules/playwright-core'));
const dir=resolve(process.env.P7_SHOTS_DIR ?? './shots/p7','desk');
await mkdir(dir,{recursive:true});
const vite=await createServer({server:{host:'127.0.0.1',port:0,strictPort:false,hmr:false,fs:{allow:[resolve('..')]}}});
await vite.listen();
const origin=vite.resolvedUrls.local[0];
const url=origin+'harness/look.html?desk=approval';
let browser;
try {
  browser=await chromium.launch({executablePath:'/usr/bin/google-chrome-stable',headless:true});
  const context=await browser.newContext({viewport:{width:1024,height:900}});
  await context.route('**/*',r=>r.request().url().startsWith(origin)?r.continue():r.abort());
  const page=await context.newPage();
  page.setDefaultTimeout(9000);
  const errors=[];
  page.on('pageerror',e=>errors.push(e.message));
  await page.goto(url);
  const tab=id=>page.locator('.portal-rail [data-id="'+id+'"]').first().click();
  await tab('agents');
  await page.locator('.agent-contact button').filter({hasText:'Weekend market'}).first().click();
  await page.locator('.msg.assistant').first().waitFor();
  for(const hook of ['rail','tab','list','agent','thread','message','composer','inspector','dock'])
    assert(await page.locator('[data-look="'+hook+'"][data-id]').count(),hook);
  await tab('settings');
  await page.getByRole('button',{name:'Appearance',exact:true}).click();
  await page.locator('.style-editor > summary').click();
  const editor=page.locator('.style-editor textarea');
  const css='[data-look="message"] {\n  padding: 12px;\n  border-radius: 16px;\n}\n\n[data-look="tab"][data-id="settings"] {\n  font-weight: bold;\n}';
  const change=patch=>page.evaluate(async patch=>{
    const {looks}=await import('/src/portal/look/store.ts');
    await looks.change(patch);
  },patch);
  await editor.fill(css);
  for(const theme of ['dark','light']) for(const width of [960,1024,1440]) for(const size of [100,160]){
    await page.setViewportSize({width,height:900});
    await change({theme,type:{size}});
    await page.evaluate(()=>document.fonts.ready);
    await page.locator('.style-editor').evaluate(e=>e.scrollIntoView({block:'center'}));
    await page.waitForTimeout(180);
    const name=[theme,width,size].join('-');
    assert.equal(await editor.inputValue(),css);
    assert(await page.locator('.style-editor').evaluate(e=>{
      const b=e.getBoundingClientRect();
      return b.left>=0 && b.right<=innerWidth && b.top>=0 && b.bottom<=innerHeight && e.scrollWidth<=e.clientWidth+1;
    }),name+' editor clipped');
    await page.screenshot({path:resolve(dir,name+'.png'),animations:'disabled',caret:'hide'});
  }
  await change({theme:'dark',type:{size:100}});
  await editor.fill('/* A message */\nbutton { color: incorrect; }');
  await page.getByRole('button',{name:'Try',exact:true}).click();
  assert.match(await page.locator('.style-editor [role=alert]').innerText(),/Line 2/);
  await editor.fill(css);
  await page.getByRole('button',{name:'Try',exact:true}).click();
  await page.waitForFunction(()=>document.adoptedStyleSheets.length);
  await page.keyboard.press('Control+Alt+0');
  await page.getByText('Using the recommended look').waitFor();
  await page.getByText('Use my look',{exact:true}).click();
  assert.equal(await page.evaluate(()=>document.adoptedStyleSheets.length),0);
  await change({css});
  await tab('agents');
  await page.locator('[data-look=message]').first().waitFor();
  assert.equal(await page.locator('[data-look=message]').first().evaluate(e=>getComputedStyle(e).borderRadius),'16px');
  await page.screenshot({path:resolve(dir,'chat.png')});
  await tab('needs');
  assert.equal(await page.locator('.decision-row').count(),0);
  await page.getByRole('button',{name:'Change the shopping list?',exact:true}).first().click();
  await page.waitForTimeout(180);
  await page.screenshot({path:resolve(dir,'approval.png')});
  await page.keyboard.press('Escape');
  await change({css:':scope,* {display:none!important}'});
  await page.reload();
  await page.waitForFunction(()=>document.adoptedStyleSheets.length && document.querySelector('.portal-rail'));
  await page.keyboard.press('Control+Alt+0');
  await page.locator('.portal-rail').waitFor();
  assert.deepEqual(errors,[]);
  console.log('Desktop editor, hooks, chat, risky approval, cache, shortcut and 12 layouts passed');

  // Two actual renderer exits in this throwaway Chrome context, without
  // pagehide, followed by a fresh renderer using the same cached look.
  await page.close();
  const started=Date.now();
  for(let i=0;i<2;i++){
    const app=await context.newPage();
    await app.goto(url);
    await app.waitForFunction(()=>document.adoptedStyleSheets.length);
    const session=await context.newCDPSession(app);
    const crashed=app.waitForEvent('crash',{timeout:5000});
    void session.send('Page.crash').catch(()=>{});
    await crashed;
    await app.close();
  }
  assert(Date.now()-started<10000);
  const after=await context.newPage();
  await after.goto(url);
  await after.getByText('Using the recommended look').waitFor({timeout:5000});
  await after.locator('.portal-rail').waitFor();
  assert.equal(await after.evaluate(()=>document.adoptedStyleSheets.length),0);
  await after.screenshot({path:resolve(dir,'after-crashes.png')});
  console.log('Recovered after two Chrome renderer crashes in',Date.now()-started,'ms');
  await checkWindows(browser);
} finally {
  await browser?.close();
  await vite.close();
}

// Two isolated desktop caches with an in-memory look endpoint. The write
// succeeds once, but the first PC loses its receipt. The second misses a hint.
async function checkWindows(browser) {
  let revision=1, patch={}, offline=false, lost=true, writes=0;
  const screens=[];
  for(const device of ['first','second']){
    const app=await browser.newPage();
    screens.push(app);
    app.setDefaultTimeout(10000);
    await app.route('**/*',r=>r.request().url().startsWith(origin)?r.continue():r.abort());
    await app.exposeFunction('relay',(cmd,args)=>{
      if(device==='second' && offline) return null;
      if(cmd==='portal_look_update_v1'){
        patch={...patch,...args.patch,devices:{...patch.devices,...args.patch.devices}};
        revision++;
        if(args.patch.css){
          writes++;
          if(lost){lost=false;return null;}
        }
      }
      return {revision,patch};
    });
    await app.goto(origin+'harness/look.html?remote');
    await app.waitForFunction(()=>window.finishConnect && window.fixtureEvent);
    await app.evaluate(async ()=>{
      window.fixtureOverride=(op,args)=>{
        if(['portal_look_get_v1','portal_look_update_v1'].includes(op))
          return window.relay(op,args).then(row=>{
            if(!row) throw JSON.stringify({code:'transport_unavailable',detail:'Offline'});
            return row;
          });
      };
      const {looks}=await import('/src/portal/look/store.ts');
      window.store=looks;
      const {messages}=window.fixtureData;
      for(let i=messages.length;i<500;i++)messages.push({...messages[1],id:String(i),content:'Market note '+i});
      window.finishConnect();
    });
    await app.waitForFunction(()=>window.store.get().online);
    await app.locator('.portal-rail [data-id="agents"]').first().click();
    await app.locator('.agent-contact button').filter({hasText:'Weekend market'}).first().click();
    await app.waitForFunction(()=>document.querySelectorAll('[data-look="message"]').length===500);
  }
  const [first,second]=screens;
  const hint=app=>app.evaluate(revision=>window.fixtureEvent({event:'look_changed',data:{revision,author_kind:'human'}}),revision);
  const css='[data-look="message"] {border-radius:23px}';
  offline=true;
  await first.evaluate(css=>window.store.change({css}),css);
  assert.equal(await first.evaluate(()=>window.store.get().online),false);
  await hint(second);
  await second.waitForTimeout(350);
  assert.equal(await second.evaluate(()=>window.store.get().css),'');
  offline=false;
  await Promise.all(screens.map(hint));
  for(const app of screens) await app.waitForFunction(()=>window.store.get().online &&
    getComputedStyle(document.querySelector('[data-look="message"]')).borderRadius==='23px');
  assert.equal(writes,1);
  await first.keyboard.press('Control+Alt+0');
  await first.getByText('Using the recommended look').waitFor();
  assert.equal(await second.evaluate(()=>window.store.get().safe),false);
  await Promise.all(screens.map(app=>app.close()));
  console.log('Two PCs, 500 messages each, disconnected look read, lost save receipt, no duplicate write and independent recovery passed');
}
