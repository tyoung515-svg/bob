// Run from portal/shell. Production build of the desktop with look-fixture's local IPC.
// Copy both p7-fix files into an unmodified checkout to run the same assertions there.
import {build,preview} from 'vite';
import {spawn} from 'node:child_process';
import {mkdtemp,mkdir} from 'node:fs/promises';
import {resolve} from 'node:path';
import {homedir,tmpdir} from 'node:os';
import {createRequire} from 'node:module';
import assert from 'node:assert/strict';
const require=createRequire(import.meta.url);
const dir=resolve(process.env.P7_SHOTS_DIR ?? './shots/p7-fix/after');
const outDir=await mkdtemp(resolve(tmpdir(),'p7-fix-'));
const config={logLevel:'error',build:{outDir,rollupOptions:{input:'harness/p7.html'}},
  plugins:[{name:'p7-fix',transformIndexHtml:{order:'pre',handler:html=>html.replace('./p7.jsx','./p7-fix.jsx')}}]};
await build(config);
const server=await preview({...config,preview:{host:'127.0.0.1',port:0,strictPort:false}});
const origin=server.resolvedUrls.local[0];
const url=origin+'harness/p7.html?desk=approval';
async function chrome(){
  const {chromium}=require(resolve(homedir(),'Projects/napkincraft/node_modules/playwright-core'));
  const browser=await chromium.launch({headless:true,executablePath:'/usr/bin/google-chrome-stable'});
  try {
    const context=await browser.newContext({viewport:{width:1024,height:900}});
    const errors=[];
    await context.route('**/*',route=>route.request().url().startsWith(origin)?route.continue():route.abort());
    async function start(){
      const page=await context.newPage();
      page.on('pageerror',e=>{console.error(e.message);errors.push(e.message);});
      await page.goto(url+'&chrome=1');
      return page;
    }
    let page=await start();
    for(;;){
      const step=await (await page.waitForFunction(()=>window.p7,null,{timeout:120000})).jsonValue();
      if(step.error) throw Error(step.error);
      if(step.done) {console.log('Chrome',browser.version(),step.done);break;}
      if(step.restart){await page.close();page=await start();continue;}
      if(step.log) console.log(step.log);
      if(step.size) await page.setViewportSize({width:step.size,height:900});
      if(step.shot) await page.screenshot({path:resolve(dir,'chrome',step.shot+'.png'),animations:'disabled',caret:'hide'});
      if(step.click) await page.mouse.click(...step.click);
      if(step.key) await page.keyboard.press(step.key);
      await page.evaluate(()=>window.next());
    }
    assert.deepEqual(errors,[]);
  } finally {await browser.close();}
}
async function webkit(){
  const child=spawn('xvfb-run',['-a','-s','-screen 0 1600x1000x24 -extension GLX','python3','harness/p7-webkit.py',url,resolve(dir,'webkit')],
    {stdio:'inherit',env:{...process.env,__EGL_VENDOR_LIBRARY_FILENAMES:'/usr/share/glvnd/egl_vendor.d/50_mesa.json',GDK_BACKEND:'x11',GSETTINGS_BACKEND:'memory',XDG_CACHE_HOME:outDir,WEBKIT_DISABLE_DMABUF_RENDERER:'1'}});
  assert.equal(await new Promise(done=>child.on('exit',done)),0);
}
try {
  const results=await Promise.allSettled(Object.entries({chrome,webkit}).filter(([name])=>!process.argv[2]||name===process.argv[2])
    .map(async ([name,test])=>{await mkdir(resolve(dir,name),{recursive:true});await test();}));
  for(const result of results) if(result.status==='rejected') throw result.reason;
} finally {server.httpServer.close();}
