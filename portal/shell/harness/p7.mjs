// Run from portal/shell. Bundle the real components with the production CSS
// transform and serve them only on loopback under the exact native content policy.
import {build} from 'vite';
import {createServer} from 'node:http';
import {mkdir, mkdtemp,readFile} from 'node:fs/promises';
import {tmpdir,homedir} from 'node:os';
import {resolve,extname} from 'node:path';
import {createRequire} from 'node:module';
import {spawn} from 'node:child_process';
import assert from 'node:assert/strict';

const require=createRequire(import.meta.url);
const dir=resolve(process.env.P7_SHOTS_DIR ?? './shots/p7');
const outDir=await mkdtemp(resolve(tmpdir(),'p7-build-'));
const csp=require('../src-tauri/tauri.conf.json').app.security.csp;
await build({publicDir:false,logLevel:'error',build:{outDir,rollupOptions:{input:'harness/p7.html'}}});
const unexpected=[];
const types={'.html':'text/html','.js':'text/javascript','.css':'text/css','.woff2':'font/woff2','.woff':'font/woff'};
const server=createServer(async(req,res)=>{
  const path=new URL(req.url,'http://localhost').pathname;
  if(path==='/favicon.ico') return res.writeHead(204).end();
  try {
    if(!/^\/(assets\/[\w.-]+|harness\/p7.html)$/.test(path)) throw Error();
    const bytes=await readFile(outDir+path);
    res.writeHead(200,{'Content-Security-Policy':csp,'Content-Type':types[extname(path)]}).end(bytes);
  } catch {unexpected.push(path); res.writeHead(404).end();}
});
await new Promise(done=>server.listen(0,'127.0.0.1',done));
const origin='http://127.0.0.1:'+server.address().port;
const url=origin+'/harness/p7.html'+(process.env.P7_QUICK?'?quick':'');
async function chrome() {
  const {chromium}=require(resolve(homedir(),'Projects/napkincraft/node_modules/playwright-core'));
  const browser=await chromium.launch({headless:true,executablePath:'/usr/bin/google-chrome-stable'});
  try {
    const page=await browser.newPage({viewport:{width:1024,height:900}});
    page.on('pageerror',e=>console.error(e.message));
    page.on('console',m=>{if(m.type()==='error')console.error(m.text().slice(0,240));});
    await page.route('**/*',r=>{
      if(r.request().url().startsWith(origin+'/')) return r.continue();
      unexpected.push('external'); return r.abort();
    });
    await page.goto(url);
    for (;;) {
      const step=await (await page.waitForFunction(()=>window.p7)).jsonValue();
      if(step.error) throw Error(step.error);
      if(step.done) return console.log('Chrome',browser.version(),step.done);
      if(step.size) await page.setViewportSize({width:step.size,height:900});
      if(step.shot) await page.screenshot({path:resolve(dir,'chrome',step.shot+'.png')});
      if(step.key) await page.keyboard.press(step.key);
      if(step.click) await page.mouse.click(...step.click);
      await page.evaluate(()=>window.next());
    }
  } finally {await browser.close();}
}
async function webkit(){
  const child=spawn('xvfb-run',['-a','-s','-screen 0 1600x1000x24 -extension GLX','python3','harness/p7-webkit.py',url,resolve(dir,'webkit')],
    {stdio:'inherit',env:{...process.env,__EGL_VENDOR_LIBRARY_FILENAMES:'/usr/share/glvnd/egl_vendor.d/50_mesa.json',GDK_BACKEND:'x11',GSETTINGS_BACKEND:'memory',XDG_CACHE_HOME:outDir,WEBKIT_DISABLE_DMABUF_RENDERER:'1'}});
  assert.equal(await new Promise(done=>child.on('exit',done)),0);
}
try {
  const checks={chrome,webkit};
  const results=await Promise.allSettled(Object.entries(checks).filter(([key])=>!process.argv[2] || process.argv[2]===key)
    .map(async ([name,run])=>{await mkdir(resolve(dir,name),{recursive:true});await run();}));
  assert.deepEqual(unexpected,[]);
  for(const r of results) if(r.status==='rejected') throw r.reason;
} finally {server.close();}
