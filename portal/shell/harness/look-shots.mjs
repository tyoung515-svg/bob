import { checkFixes, capturePages } from './p5-fixes.mjs';
import { checkDesktop } from './desktop-checks.mjs';
// From portal/shell: node harness/look-shots.mjs before|tokens|after
import { createServer } from 'vite';
import { createRequire } from 'node:module';
import { homedir } from 'node:os';
import { resolve } from 'node:path';
import { mkdir, readFile } from 'node:fs/promises';
import assert from 'node:assert/strict';
import { checkAppearance, checkRemote } from './look-interaction.mjs';
const { chromium } = createRequire(import.meta.url)(resolve(homedir(), 'Projects/napkincraft/node_modules/playwright-core'));
const stage = process.argv[2];
assert(['before', 'tokens', 'after'].includes(stage));
const extra = !!process.env.P5_EXTRA;
const desktop = !!process.env.P5;
const dir = resolve(process.env.LOOK_SHOTS_DIR ?? './shots',desktop ? 'p5-fix' : stage);
await mkdir(dir, {recursive:true});
const vite = await createServer({server:{host:'127.0.0.1', port:0, strictPort:false, hmr:false, fs:{allow:[resolve('..')]}}});
await vite.listen();
let browser;
try {
  // launch creates an isolated temporary Chromium profile, removed on close.
  browser = await chromium.launch({executablePath:'/usr/bin/google-chrome-stable', headless:true, args:stage==='after'?[]:['--disable-gpu','--disable-lcd-text','--disable-threaded-scrolling']});
  for (const colorScheme of stage === 'after' ? ['dark','light'] : ['dark']) for (const width of extra ? [960,1024,1440] : [1440,1024]) {
    if (process.env.P5_CHECK_ONLY && (width!==1440 || colorScheme!=='dark')) continue;
    if (process.env.LOOK_CHECK_ONLY && (width !== 1024 || colorScheme !== 'light')) continue;
    const page = await browser.newPage({viewport:{width,height:900}, timezoneId:'Asia/Jakarta', locale:'en-US', colorScheme, reducedMotion:'reduce'});
    const errors = [];
    page.on('pageerror', e => { errors.push(e.message); console.error(e.message); });
    page.on('console', m => { if(m.type()==='error') console.error(m.text().slice(0,250)); });
    const origin = vite.resolvedUrls.local[0];
    await page.route('**/*', route => route.request().url().startsWith(origin) ? route.continue() : route.abort());
    await page.clock.setFixedTime(new Date('2026-12-27T02:20:00Z'));
    await page.goto(origin+'harness/look.html');
    await page.locator('.portal-rail [data-id="agents"]').click();
    page.setDefaultTimeout(10000);
    const shot = async screen => {
      await page.mouse.move(0,0);
      await page.evaluate(() => document.fonts.ready);
      await page.waitForTimeout(stage === 'after' ? (extra ? 180 : 350) : 750);
      // Full repaint for pixel comparisons. Partial hover damage otherwise
      // changes antialiasing along rounded edges in headless Chrome.
      if (stage !== 'after') await page.evaluate(async () => {
        const frame = () => new Promise(requestAnimationFrame);
        document.body.style.visibility = 'hidden';
        await frame(); await frame();
        document.body.style.visibility = '';
        await frame(); await frame();
      });
      if (stage === 'after') {
        assert.equal(await page.evaluate(() => document.documentElement.scrollWidth),width);
        assert.equal(await page.evaluate(() => document.documentElement.scrollHeight),900);
        assert.equal(await page.evaluate(() => getComputedStyle(document.documentElement).colorScheme),colorScheme);
        assert(await page.evaluate(() => document.fonts.check('14px Barlow')));
      }
      const file = [width,colorScheme,screen].join('-')+'.png';
      if (process.env.LOOK_CHECK_ONLY) return;
      const png = await page.screenshot({path:resolve(dir,file), animations:'disabled', caret:'hide'});
      if(stage === 'tokens') assert(png.equals(await readFile(resolve(dir,'../before',file))), file+' changed');
      console.log(file);
    };
    if (extra) {
      await capturePages(page,shot,width);
      assert.deepEqual(errors,[]);
      await page.close();
      continue;
    }
    await page.locator('.agent-contact button').first().waitFor();
    if (stage === "after") await page.evaluate(() => document.fonts.ready);
    const distinct = async (selector,property,n) => {
      const values = await page.locator(selector).evaluateAll((els,prop)=>els.map(el=>getComputedStyle(el)[prop]),property);
      assert.equal(new Set(values).size,n,selector+' '+JSON.stringify(values));
    };
    if(stage==='after'){
      await distinct('.agent-contact .avatar','backgroundColor',4);
      assert(await page.locator('.composer-send .primary').evaluate(el=>{
        const style=getComputedStyle(el);
        const probe=document.createElement('button');
        probe.className='danger';
        probe.disabled=true;
        el.after(probe);
        const dim=el.disabled && style.backgroundColor===getComputedStyle(probe).backgroundColor &&
          style.backgroundColor===getComputedStyle(el.closest('.composer')).backgroundColor;
        probe.remove();
        return dim;
      }));
    }
    if(process.env.P5_FIX_CHECK) { await checkFixes(page,process.env.P5_FIX_CHECK); assert.deepEqual(errors,[]); await page.close(); continue; }
    if (!process.env.P5_CHECK_ONLY) {
    await shot('agents');
    await page.locator('.agent-contact button').filter({hasText:'Weekend market'}).first().click();
    await page.locator('.msg.assistant').first().waitFor();
    await shot('thread');
    await page.locator('#composer').fill('Add the coffee stop to the plan.');
    await page.locator('#composer').press('Enter');
    await page.getByRole('button',{name:/^Stop/}).first().waitFor();
    await shot('running');
    for (const name of ['Needs you','Tasks',...(desktop?['Projects']:[]),'Memory','Library','Workspace',...(desktop?['Local']:[]),'Settings']) {
      await page.locator('.portal-rail button').filter({hasText:name}).first().click();
      if(name==='Needs you') await page.locator('.ask-card').first().waitFor();
      if(stage==='after' && name==='Memory') {
        await page.locator('.kind.bob_event').waitFor({state:'attached'});
        await distinct('.mem-health .kind','color',2);
        await distinct('.mem-row .dot','backgroundColor',2);
      }
      if(stage==='after' && name==='Library') {
        await page.locator('.lib-cover:not(.plus)').first().waitFor();
        await distinct('.lib-cover:not(.plus)','backgroundColor',2);
      }
      if (desktop && ['Memory','Tasks','Projects','Workspace','Library'].includes(name)) {
        const chat = page.locator('.portal-main');
        assert.equal(await chat.isVisible(),width>=1280);
        const main = page.locator(name==='Workspace'?'.ide-slot':'.tasks-slot');
        const size = (await main.boundingBox()).width;
        assert(size>=640,name+' work area '+size);
        if(width===1024) {
          await page.getByRole('button',{name:'Open side chat'}).click();
          assert.equal((await main.boundingBox()).width,size+34);
        }
        assert((await page.locator('#composer').boundingBox()).width>=200);
        if(width===1024) await page.getByRole('button',{name:'Close side chat'}).click();
      }
      if(name==='Workspace') await page.waitForTimeout(1200);
      await shot(name.toLowerCase().replace(' ','-'));
    }
    if (desktop) {
      await page.getByRole('button',{name:'Appearance',exact:true}).click();
      await page.getByRole('heading',{name:'Layout',exact:true}).evaluate(el=>el.scrollIntoView({block:'start'}));
      await shot('layout');
    }
    if (stage === "after" && width === 1024 && colorScheme === 'light') await checkAppearance(page);
    if(stage==='after') await checkRemote(page,shot,width);
    }
    if (desktop) {
      await page.setViewportSize({width,height:900});
      await checkDesktop(page,shot);
    }
    assert.deepEqual(errors,[]);
    await page.close();
  }
} finally { await browser?.close(); await vite.close(); }
