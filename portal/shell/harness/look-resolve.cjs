const assert = require('node:assert/strict');
const f = require('../../look-shared/fixtures.json');
const ref = require('../src/portal/look/resolve.ts');
let n=0,bad=0; const t=(name,a,b)=>{n++;try{assert.deepEqual(a,b)}catch(e){bad++;console.log('FAIL',name,String(e.message).slice(0,500))}};
const W=['wide','narrow'],M=['dark','light'];
for(const x of f.until)t('until',ref.until(...x.slice(0,5)),x[5]);
for(const x of f.resolve){const {look,mine,problems}=ref.resolve(x.patch,x.device);t(x.name,look,x.look);t(x.name,problems,x.problems);
 for(const m of M){const c=ref.colors(look,mine,m);t(x.name+' '+m,c,x.colors[m]);t(x.name,ref.warnings(c),x.low_contrast[m])}
 for(const w of W)t(x.name+' '+w,ref.tabs(look,mine,w),x.tabs[w])}
for(const x of f.bars){const {look,mine}=ref.resolve(x.patch);for(const w of W)t(x.name+' '+w,ref.tabs(look,mine,w,x.offers),x[w])}
for(const x of f.text){const r=ref.text(x.patch,x.width,x.device,x.system);t(x.name,r,{steps:x.steps,large:x.large});t(x.name,ref.forWidth(x.patch,x.width,x.device).shape.radius,x.radius)}
for(const x of f.agents){const {look,mine}=ref.resolve(x.patch),color=ref.agentColor(look,x.id);t(x.name,color,x.color);t(x.name,ref.agentMark(look,x.id,x.called),x.mark);for(const m of M)t(x.name,ref.agentShades(color,ref.colors(look,mine,m)),x[m])}
for(const x of f.words)for(const w of W)t(x.name,x.ids.map(i=>ref.word(x.patch,w,i,x.device)),x[w]);
for(const x of f.screens){const {look,mine}=ref.resolve(x.patch);t(x.name,ref.messages(look,mine),x.messages);for(const w of W)t(x.name,ref.box(look,mine,w),x.box[w]);
 for(const [k,v] of Object.entries(x.dock))t(x.name+k,ref.dock(look,k,x.agents),v);t(x.name,ref.stages(look),x.stages);t(x.name,ref.tools(look),x.tools);
 t(x.name,Object.fromEntries([['home',ref.shown(look.home.tiles).map(y=>y.id)],...ref.shown(look.pages).map(p=>['page:'+p.id,ref.shown(p.tiles??[]).map(y=>y.id)])]),x.tiles)}
for(const x of f.save)t(x.name,ref.save(x.current,x.at_base,x.patch),x.result);
for(const x of f.undo)t(x.name,ref.undo(x.current,x.before,x.after),x.result);
for (const [a,b,p,c] of f.mix) t('mix',ref.mix(a,b,p),c);
for (const [fill,ink] of f.ink_for) t('ink_for',ref.ink_for(fill),ink);
assert.equal(bad,0);
console.log('All shared look fixtures passed: '+n);

// The marks of agents and Library entries stay readable on every page colour.
for (const canvas of ['#ffffff','#000000','#fff8ec','#808080',...Object.values(ref.recommended.colors).map(c=>c.canvas)])
  for (const color of ref.catalog.agent_colors) {
    const {disc,letters} = ref.agentShades(color,{canvas});
    assert(ref.contrast(disc,letters)>=4.5,canvas+' '+color);
  }
