async function selectTab(page,name) {
  if(name==='Agents' && await page.getByRole('tab',{name:'Chats',exact:true}).count())name='Chats';
  const tab = page.getByRole('tab',{name,exact:true});
  if (!await tab.isVisible()) await page.getByRole('button',{name:/^More(,|$)/}).click();
  await tab.click();
}
import assert from 'node:assert/strict';

// Additional checks on the same fixture after taking the visual baselines.
export async function checkAppearance(page) {
  const theme = page.locator('.settings-pane label').filter({hasText:/^Theme/}).locator('select');
  const scheme = () => page.evaluate(()=>getComputedStyle(document.documentElement).colorScheme);
  const setting = name => page.locator('.settings-pane label').filter({hasText:name});
  // Throw during a refresh, verify the actual shell notice and the recovery key.
  await page.evaluate(async()=>{
    const {looks}=await import('/src/portal/look/store.ts');
    const media=window.matchMedia;
    window.matchMedia=()=>{window.matchMedia=media; throw Error('draw failed');};
    looks.refresh();
  });
  await page.getByText('Using the recommended look').waitFor();
  await page.getByText('Use my look',{exact:true}).click();
  await page.evaluate(() => window.fixtureEvent({event:'look_changed',data:{
    type:'look_changed', revision:1, author:'builder', author_kind:'agent', summary:'colours', note:'Evening',
  }}));
  assert.match(await page.locator('.look-notice').innerText(),/Builder changed your look: colours[\s\S]*Builder says: Evening/);
  await page.getByRole('button',{name:'Keep',exact:true}).click();
  await theme.selectOption('dark');
  assert.equal(await scheme(),'dark');
  await page.keyboard.press('Control+Alt+0');
  await page.getByText('Using the recommended look').waitFor();
  assert.equal(await scheme(),'light');
  await page.getByText('Use my look',{exact:true}).click();
  assert.equal(await scheme(),'dark');
  await page.keyboard.press('Control+Alt+0');
  await page.getByText('Undo last change').click();
  assert.equal(await scheme(),'light');
  await page.emulateMedia({colorScheme:'dark'});
  await page.waitForFunction(()=>document.documentElement.style.colorScheme==='dark');
  await page.emulateMedia({colorScheme:'light'});
  await page.waitForFunction(()=>document.documentElement.style.colorScheme==='light');
  await page.getByText('Individual colours').click();
  await page.getByLabel('Text',{exact:true}).fill('#ffffff');
  assert(await page.locator('.look-warning').first().evaluate(row=>{
    const style=getComputedStyle(row), button=getComputedStyle(row.querySelector('button'));
    return style.color==='rgb(0, 0, 0)' && style.color===button.color && style.backgroundColor===button.backgroundColor;
  }));
  await page.getByRole('button',{name:'Fix for me'}).first().click();
  assert.equal(await page.getByRole('button',{name:'Fix for me'}).count(),0);
  await page.getByText('Individual colours').click();
  const inspector = setting('Activity panel when Bob opens').locator('select');
  assert.equal(await inspector.inputValue(),'closed');
  assert.deepEqual((await inspector.locator('option').allTextContents()).sort(),['Closed','Open']);
  await page.getByText('Text in this window size').click();
  const shared = setting(/^Text size ·/).locator('input');
  const wide = setting('Text size in wide windows').locator('input');
  await wide.press('ArrowRight');
  assert.equal(await shared.inputValue(),await wide.inputValue());
  await shared.press('End');
  assert.equal(await wide.inputValue(),'160');
  assert.equal(await page.evaluate(()=>document.documentElement.style.getPropertyValue('--type-scale')),'1.6');
  await page.getByRole('button',{name:'Use shared text size'}).click();
  await setting('Enter in wide').locator('select').selectOption('newline');
  await setting('Open Bob on').locator('select').selectOption('workspace');
  await page.reload();
  await page.locator('.mode-workspace .ide-slot').waitFor();
  await selectTab(page,'Agents');
  await page.locator('.agent-contact button').filter({hasText:'Weekend market'}).first().click();
  const composer=page.locator('#composer');
  await composer.fill('Hello');
  await composer.press('Enter');
  assert.equal(await composer.inputValue(),'Hello\n');
  await selectTab(page,'Settings');
  await setting('Interface size').locator('input').press('End');
  await selectTab(page,'Agents');
  const bounds = await composer.boundingBox();
  assert(bounds && bounds.y + bounds.height <= 900 && bounds.x + bounds.width <= 1024,JSON.stringify(bounds));
  await page.keyboard.press('Control+Alt+0');
  await page.getByText('Using the recommended look').waitFor();
  await page.getByText('Use my look',{exact:true}).click();
  await selectTab(page,'Settings');
  await page.getByRole('button',{name:'Back to recommended'}).click();
  await page.getByRole('button',{name:'Restore',exact:true}).first().click();
  await page.waitForFunction(()=>document.documentElement.style.getPropertyValue('--zoom')==='1.6');
  console.log('Chrome controls, colour repair, system theme, recovery, cached Workspace, Enter, scale, reset and history passed');
}

export async function checkRemote(page, shot, width) {
  await page.evaluate(()=>localStorage.clear());
  await page.goto(page.url().split('?')[0]+'?remote');
  const tab = name=>page.getByRole('tab',{name,exact:true});
  const setting = name => page.locator('.settings-pane label').filter({hasText:name==='Text size'?/^Text size ·/:name}).locator('input');
  const count = () => page.evaluate(()=>window.lookUpdates.length);
  await selectTab(page,'Settings');
  await page.evaluate(()=>window.finishConnect());
  await page.waitForFunction(()=>window.lookUpdates.length > 0);
  await page.getByText('Changes are saved automatically.').waitFor();
  assert.equal(await tab('Settings').getAttribute('aria-selected'),'true');
  const label = setting('This computer is called');
  assert.equal(await label.inputValue(),'This computer (Linux)');
  await label.fill('My laptop');
  await label.press('Tab');
  assert.equal(await count(),2);
  assert.equal(await page.evaluate(()=>Object.values(window.lookUpdates.at(-1).patch.devices)[0].label),'My laptop');
  await page.getByText('No changes yet.').waitFor();
  const zoom = () => page.evaluate(()=>document.documentElement.style.getPropertyValue('--zoom'));
  const drag = async (name,percent) => {
    const slider = setting(name);
    await slider.scrollIntoViewIfNeeded();
    const {x,y,width:w,height:h} = await slider.boundingBox();
    const [min,max] = await slider.evaluate(el=>[Number(el.min),Number(el.max)]);
    const at = value => x+8+(w-16)*(value-min)/(max-min);
    const before = await count();
    await page.mouse.move(at(Number(await slider.inputValue())),y+h/2);
    await page.mouse.down();
    await page.mouse.move(at(percent),y+h/2,{steps:30});
    await page.waitForTimeout(550);
    assert.equal(await count(),before,name+' saved while dragging');
    const draft=Number(await slider.inputValue());
    assert(Math.abs(draft-percent)<=2,name+' preview '+draft);
    if(name==='Interface size') assert.equal(await zoom(),'1');
    else assert.equal(await page.evaluate(()=>Number(document.documentElement.style.getPropertyValue('--type-scale'))),draft/100);
    await page.mouse.up();
    assert.equal(await count(),before+1);
    assert.equal(Number(await slider.inputValue()),draft);
    if(name==='Interface size') assert.equal(await zoom(),String(draft/100));
  };
  await drag('Text size',123);
  await drag('Interface size',127);
  const font=setting('Text font');
  const before=await count();
  await font.fill('');
  await font.pressSequentially('Comic Sans MS',{delay:20});
  assert.equal(await count(),before);
  await page.waitForTimeout(600);
  assert.equal(await count(),before+1);
  await font.fill('Barlow');
  await font.press('Tab');
  const swatch=setting('Accent colour');
  await swatch.evaluate(input=>{
    for(let i=0;i<60;i++){
      input.value='#ab12'+String(i).padStart(2,'0');
      input.dispatchEvent(new Event('input',{bubbles:true}));
    }
  });
  assert.equal(await count(),before+2);
  assert.equal(await page.evaluate(()=>document.documentElement.style.getPropertyValue('--action')),'#ab1259');
  await swatch.dispatchEvent('change');
  assert.equal(await count(),before+3);
  await page.getByRole('button',{name:'Reset Accent colour'}).click();
  await page.evaluate(async()=>{
    const {looks}=await import('/src/portal/look/store.ts');
    await looks.change({agents:{builder:{name:'Max'}},type:{size:100}});
    window.fixtureEvent({type:'look_changed',revision:window.lookUpdates.length,author:'builder',author_kind:'agent',summary:'colours, 2 tiles',note:'Evening'});
  });
  assert.match(await page.locator('.look-notice').innerText(),/Max changed your look: colours, 2 tiles[\s\S]*Max says: Evening/);
  await page.getByRole('button',{name:'Keep',exact:true}).click();
  await setting('Interface size').press('End');
  assert.equal(await zoom(),'1.6');
  await selectTab(page,'Agents');
  // The P5 blank overlay opens its list after the tab's first paint.
  await page.locator('.portal-sidebar').waitFor({state:'visible'});
  await shot('agents-160');
  await page.locator('.agent-contact button').filter({hasText:'Weekend market'}).first().click();
  await page.locator('.msg.assistant').first().waitFor();
  assert.equal(await page.locator('.portal-sidebar').isVisible(),false);
  for(const size of [100,160]) {
    if(size===160){
      await selectTab(page,'Settings');
      await setting('Text size').press('End');
      await selectTab(page,'Agents');
    }
    const suffix=size===100?'160':'160-text-160';
    const transcript = await page.locator('.transcript').boundingBox();
    const area = await page.locator('.composer-area').boundingBox();
    assert(transcript.height>=150 && transcript.y+transcript.height<=area.y+1,'conversation remains readable above composer');
    const send = page.locator('.composer-send .primary');
    const box = await send.boundingBox();
    assert(box && box.x+box.width<=width && box.y+box.height<=900,JSON.stringify(box));
    assert(await send.evaluate(el=>{
      const rect=el.getBoundingClientRect();
      return el===document.elementFromPoint(rect.x+rect.width/2,rect.y+rect.height/2);
    }));
    const sizes=await page.locator('.provider-model-controls label :is(span,output)').evaluateAll(els=>els.map(e=>parseFloat(getComputedStyle(e).fontSize)));
    assert(sizes.length>=3 && sizes.every(px=>Math.abs(px-12*size/100)<.01),JSON.stringify(sizes));
    await shot('thread-'+suffix);
    await selectTab(page,'Memory');
    await page.locator('.mem-row').first().waitFor();
    assert(await page.locator('.mem .seg button, .mem-row button').evaluateAll(els=>els.every(el=>el.scrollWidth<=el.clientWidth+1)));
    await shot('memory-'+suffix);
    await selectTab(page,'Agents');
  }
  await page.setViewportSize({width:1760,height:900});
  await page.waitForFunction(()=>document.documentElement.dataset.layout.includes('columns'));
  assert(await page.locator('.portal-sidebar').isVisible());
  console.log('Chrome relay, connect, device name, agent name, mouse drags, colour and font saves, scaled panels and model labels passed');
}
