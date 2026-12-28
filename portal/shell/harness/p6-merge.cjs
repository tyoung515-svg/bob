// Exercise the real store against the shared save rule, including stale revisions.
const assert = require('node:assert/strict');
const { JSDOM } = require('jsdom');
const { window } = new JSDOM('<main/>', { url: 'http://localhost' });
Object.assign(global, { window, document: window.document });
const { LookStore } = require('../src/portal/look/store.ts');
const { save, recommended, equal } = require('../src/portal/look/resolve.ts');
let seed = 617;
function random(n) {
  seed = (Math.imul(1664525, seed) + 1013904223) >>> 0;
  return Math.floor(seed * n / 2 ** 32);
}
async function pairs() {
  let lost = 0, offline = 0, conflicts = 0, deviceOnly = 0;
  const schedule = Array.from({length:400}, (_, i) => i < 204);
  for (let i = 399; i > 0; --i) {
    const j = random(i+1);
    [schedule[i], schedule[j]] = [schedule[j], schedule[i]];
  }
  for (const disconnected of schedule) {
    window.localStorage.clear();
    let pc = new LookStore();
    const device = pc.device;
    const local = random(2);
    const page = { id:'market', title:'Market', icon:'book', tiles:['bags','cash','list'].map(id =>
      ({id, kind:'note', size:'m', options:{text:id}})) };
    const old = { id:'old', title:'Yesterday', icon:'book', tiles:[] };
    const trip = { id:'trip', title:'Trip', icon:'book', tiles:[], by:'builder' };
    const mine = structuredClone(page), theirs = structuredClone(page), expected = structuredClone(page);
    const index = random(3);
    mine.tiles[index].options.text = expected.tiles[index].options.text = 'รายการ '+seed;
    theirs.tiles[index].size = expected.tiles[index].size = 'l';
    theirs.title = expected.title = 'Market day';
    const reorder = random(2) ? mine : theirs;
    const move = random(2)+1;
    for (const p of [reorder, expected]) p.tiles.unshift(...p.tiles.splice(move,1));
    const removeHere = random(2);
    const wrap = pages => local ? {devices:{[device]:{look:{pages}}}} : {pages};
    const read = patch => local ? patch.devices[device].look : patch;
    let row = {revision:1, patch:{...wrap([page,old]), devices:{[device]:{...wrap([page,old]).devices?.[device], label:'Study'}}}};
    const base = row;
    const api = {
      lookGet:async()=>row,
      lookUpdate:async({base_revision,patch})=>{
        const result = save(row.patch,base_revision===1 ? base.patch : row.patch,patch);
        if ('conflict' in result) { conflicts++; throw {status:409}; }
        return row = {revision:row.revision+1, patch:result.patch};
      }
    };
    await pc.connect('person',api);
    if (disconnected) { offline++; await pc.connect('person',{}); }
    if (local) deviceOnly++;
    row = {revision:2, patch:save(base.patch,base.patch,{...wrap([theirs,...(removeHere?[old]:[]),trip]),theme:'light'}).patch};
    const reading = !disconnected && random(2) ? pc.changed({author_kind:'agent',author:'builder',summary:'Added Trip'}) : null;
    await pc.change(wrap([mine,...(removeHere?[]:[old])]));
    await reading;
    if (disconnected) { pc = new LookStore(); await pc.connect('person',api); }
    if (!equal(read(row.patch).pages,[expected,trip]) || !equal(pc.get().patch,row.patch) ||
        row.patch.theme !== 'light' || (local && row.patch.pages)) lost++;
  }
  console.log({pairs:400,offline,deviceOnly,conflicts,lost});
  assert.equal(lost,0);
  // Both sides start from implicit Home defaults. A queued edit must preserve the agent's new tile.
  window.localStorage.clear();
  const pc = new LookStore();
  const tiles = recommended.home.tiles;
  const added = {id:'note',kind:'note',size:'s',by:'builder'};
  let current = {revision:1,patch:{devices:{[pc.device]:{label:'Study'}}}};
  await pc.connect('person',{lookGet:async()=>current,lookUpdate:async({patch})=>
    current={revision:current.revision+1,patch:save(current.patch,current.patch,patch).patch}});
  current={revision:2,patch:{...current.patch,home:{tiles:[...tiles,added]}}};
  const updated = tiles.map((t,i)=>i?t:{...t,title:'Waiting'});
  await Promise.all([pc.changed({author_kind:'agent'}),pc.change({home:{tiles:updated}}),
    pc.change({home:{tiles:updated.slice(0,-1)}})]);
  assert.deepEqual(current.patch.home.tiles,[...updated.slice(0,-1),added]);
  // Reset still removes our custom title when a new agent tile arrives.
  const later = {...added,id:'later'};
  current={revision:current.revision+1,patch:{...current.patch,home:{tiles:[...current.patch.home.tiles,later]}}};
  await Promise.all([pc.changed({author_kind:'agent'}),pc.change({home:{tiles:null}})]);
  assert.deepEqual(current.patch.home.tiles,[...tiles,later]);

  const button={id:'shopping',label:'List',agent:'assistant',text:'Plan',send:false};
  await pc.change({actions:[button]});
  await pc.connect('person',{});
  await pc.change({actions:[{...button,label:'Notes'}]});
  current={revision:current.revision+1,patch:{...current.patch,actions:[{...button,text:'Groceries'}]}};
  await pc.connect('person',{lookGet:async()=>current,lookUpdate:async({patch})=>
    current={revision:current.revision+1,patch:save(current.patch,current.patch,patch).patch}});
  assert.deepEqual(current.patch.actions,[{...button,label:'Notes',text:'Groceries'}]);
  window.close();
}
pairs().catch(error=>{console.error(error);process.exitCode=1;});
