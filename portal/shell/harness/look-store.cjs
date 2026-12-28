const assert = require('node:assert/strict');
const {JSDOM} = require('jsdom');
const dom = new JSDOM('<main></main>',{url:'http://localhost'});
const {window} = dom;
Object.assign(global,{window,document:window.document});
const storage = window.localStorage;
const {LookStore, migration, startLook, labelNote, computerName} = require('../src/portal/look/store.ts');
const {oldDefaults} = require('../src/portal/look/tokens.ts');
const {merge,tidy} = require('../src/portal/look/resolve.ts');
const {localMessageTime} = require('../src/portal/local-time.ts');
const old = {...oldDefaults,experience:'pro',accent:'#c8dccd',density:'compact',scale:120};
assert.deepEqual(migration(oldDefaults,false,'pc'),{});
assert.deepEqual(migration(old,false,'pc'),{detail:'pro',shape:{density:'compact'},devices:{pc:{look:{wide:{scale:120}}}}});
assert.deepEqual(migration({...old,accent:'#facade'},true,'pc'),{devices:{pc:{look:{detail:'pro',accent:'#facade',shape:{density:'compact'},wide:{scale:120}}}}});
assert.notEqual(localMessageTime('2026-12-27T17:01',new Date(),'12'),localMessageTime('2026-12-27T17:01',new Date(),'24'));

async function checks() {
  const local = new LookStore();
  await local.connect('local',{});
  const changed = local.change({theme:'dark',wide:{list:{width:300}}});
  assert.equal(local.get().mode,'dark','instant preview');
  await changed;
  const cached = new LookStore();
  assert.equal(cached.get().look.wide.list.width,300,'cache before any read');
  await cached.connect('local',{lookGet:async()=>{throw Error('offline')}});
  await cached.change({theme:'light'});
  assert.equal(cached.get().mode,'light');
  await cached.action('undo');
  assert.equal(cached.get().mode,'dark');
  await cached.action('reset');
  assert.deepEqual(cached.get().patch,{});
  await cached.action('restore',1);
  assert.equal(cached.get().look.wide.list.width,300);
  await cached.connect('other',{});
  assert.equal(cached.get().look.wide.list.width,280,'per person');
  await cached.connect('local',{});
  assert.equal(cached.get().look.wide.list.width,300);

  const devices = {[local.device]:{label:'Study'}};
  const calls = [];
  let row = {revision:7, patch:{devices,future:{kept:1},theme:'dark'}}, reads=0, conflicts=1;
  const client = {
    lookGet:async()=>{ reads++; return row; },
    lookUpdate:async request=>{
      calls.push(request);
      if (conflicts-- > 0) {
        row = {revision:8,patch:{...row.patch,theme:'light',motion:'off'}};
        throw {code:'look_conflict'};
      }
      row = {revision:row.revision+1,patch:tidy(merge(row.patch,request.patch))};
      return row;
    },
    lookHistory:async()=>({items:[row]}),
    lookUndo:async ({revision})=>{assert.equal(revision,11);return {revision:12,patch:{theme:'light'}};},
  };
  const store = new LookStore();
  await store.connect('remote',client);
  await store.change({theme:'system',type:{size:138}},'Resize text');
  assert.equal(reads,2);
  assert.deepEqual(calls.map(x=>x.base_revision),[7,8]);
  assert.equal(store.get().patch.motion,'off');
  assert.deepEqual(store.get().patch.future,{kept:1});
  await Promise.all([store.change({theme:'system',type:{size:137}}),store.change({type:{weight:'bold'}})]);
  assert.deepEqual(calls[2].patch,{type:{size:137}});
  assert.deepEqual(calls[3].patch,{type:{weight:'bold'}});
  assert.equal(calls[3].base_revision,10);
  assert.equal((await store.history())[0].revision,11);
  await store.changed({type:'look_changed',revision:11,summary:'colours',author:'planner',author_kind:'agent',note:'Evening'},'Planner');
  assert.equal(reads,3);
  assert.equal(store.get().hint.note,'Evening');
  await store.action('undo',11);
  assert.equal(store.get().hint,undefined);
  assert.equal(store.get().look.theme,'light');
  conflicts=2;
  const count = calls.length;
  await store.change({theme:'system'});
  assert.equal(calls.length,count+2,'retry once');
  assert.match(store.get().message,/could not/);

  storage.setItem('bobportal.appearance',JSON.stringify(old));
  row={revision:2,patch:{devices,detail:'simple'}};
  await store.connect('migrate',client);
  assert.deepEqual(calls.at(-1).patch,migration(old,true,store.device));
  const n=calls.length;
  await store.connect('migrate',client);
  assert.equal(calls.length,n,'one migration');
  assert.equal(storage.getItem('bobportal.appearance'),JSON.stringify(old));
  assert.equal(store.get().look.detail,'pro');
  row={revision:3,patch:{v:2,theme:'dark'}};
  await store.connect('future',client);
  await store.change({theme:'light'});
  await store.action('reset');
  assert.equal(calls.length,n);
  assert.equal(store.get().look.theme,'dark');

  // Offline migration survives restart and a failed upload, even after an edit.
  const offline = new LookStore();
  await offline.connect('offline',{});
  await offline.change({shape:{density:'roomy'},type:{size:124}});
  assert.equal(storage.getItem('bobportal.look.moved.offline'),null);
  row = {revision:1,patch:{shape:{density:'comfortable',radius:5},devices}};
  const retry = new LookStore();
  await retry.connect('offline',{...client,lookUpdate:async()=>{throw Error('offline')}});
  assert.equal(retry.get().look.shape.density,'roomy');
  assert.equal(storage.getItem('bobportal.look.moved.offline'),null);
  await retry.connect('offline',client);
  assert.equal(storage.getItem('bobportal.look.moved.offline'),'true');
  assert.equal(row.patch.detail,'pro');
  assert.equal(row.patch.devices[local.device].look.wide.scale,120);
  assert.equal(row.patch.type.size,124);
  assert.deepEqual(row.patch.shape,{density:'comfortable',radius:5});
  const restored = new LookStore();
  await restored.connect('offline',client);
  const conflict = (await restored.history()).find(item=>item.note==='From this computer');
  assert(conflict);
  await restored.action('restore',conflict.revision);
  assert.deepEqual(row.patch.shape,{density:'roomy',radius:5});
  storage.removeItem('bobportal.appearance');
  // Failed read with a shared baseline. A concurrent server edit on retry wins.
  await restored.connect('offline',{...client,lookGet:async()=>{throw Error('offline')}});
  await restored.change({type:{size:null,weight:'bold'},theme:'dark'});
  conflicts=1;
  await restored.connect('offline',client);
  assert.equal(row.patch.theme,'light');
  assert.deepEqual(row.patch.type,{weight:'bold'});
  assert.equal(row.patch.motion,'off');

  // Cache from the earlier local-only format, with its premature moved flag.
  storage.setItem('bobportal.look.moved.before','true');
  const prior = {revision:1,patch:{accent:'#abcdef'},note:'Moved appearance settings'};
  storage.setItem('bobportal.look.cache.before',JSON.stringify(prior));
  storage.setItem('bobportal.look.local.before',JSON.stringify([prior,{revision:0,patch:{}}]));
  row={revision:0,patch:{}};
  await restored.connect('before',client);
  assert.equal(row.patch.accent,'#abcdef');
  assert.equal(row.patch.devices[local.device].label,'This computer (Linux)');
  assert.equal(calls.at(-1).note,labelNote);
  const once=calls.length;
  await restored.connect('before',client);
  assert.equal(calls.length,once,'existing label is kept');

  await restored.connect('before',{});
  await restored.change({devices:{[local.device]:{label:'Library'}}},labelNote);
  await restored.connect('before',client);
  assert.equal(row.patch.devices[local.device].label,'Library');
  assert.equal(calls.at(-1).note,labelNote,'offline name is not an appearance change');
  Object.defineProperty(window.navigator,'userAgent',{value:'Windows NT',configurable:true});
  assert.equal(computerName(),'This computer (Windows)');
  delete window.navigator.userAgent;

  // The relay sends metadata only. Skip labels, saves, no-ops and previous undos.
  const history = [6,5,4,3,2,1].map(revision=>({revision,author:'owner',author_kind:'human',
    note:revision===6?labelNote:'Change',created_at:null,summary:revision===4?'no changes':'colours',
    saved_name:revision===5?'Saved':null,undoes:null}));
  const undone=[];
  row={revision:6,patch:{devices}};
  await restored.connect('undo',{...client,lookHistory:async()=>({items:history}),lookUndo:async({revision})=>{
    undone.push(revision);
    row={...row,revision:row.revision+1};
    history.unshift({...history.at(-1),revision:row.revision,undoes:revision});
    return row;
  }});
  assert.equal((await restored.history()).length,5);
  for(let i=0;i<4;i++) await restored.action('undo');
  assert.deepEqual(undone,[3,2,1]);
  await restored.connect('undo-local',{});
  await restored.change({theme:'light'});
  await restored.change({mascot:false});
  await restored.action('undo');
  await restored.action('undo');
  assert.deepEqual(restored.get().patch,{});

  // Force a real exception independent of which malformed leaves the resolver repairs.
  const apply = require('../src/portal/look/apply.ts');
  const draw = apply.drawing;
  apply.drawing = (patch,id)=>{if(patch.broken) throw Error('failed draw');return draw(patch,id);};
  storage.setItem('bobportal.look.cache.undo-local',JSON.stringify({revision:4,patch:{broken:true}}));
  const failed = new LookStore();
  assert(failed.get().safe);
  assert.equal(failed.get().look.theme,'system');
  await failed.connect('refresh',{});
  failed.resume();
  await failed.change({broken:true});
  assert(failed.get().safe);
  failed.resume();
  assert(failed.get().safe,'a failed retry returns to the recommended look');
  apply.drawing=draw;

  row={revision:3,patch:{v:2,theme:"dark"}};
  let finish;
  const slow=store.connect('slow',{lookGet:()=>new Promise(done=>{finish=done})});
  await Promise.resolve();
  await store.connect('future',client);
  finish({revision:10,patch:{theme:'light'}});
  await slow;
  assert.equal(store.get().look.theme,'dark','late read ignored');

  startLook(store);
  const event = new window.KeyboardEvent('keydown',{ctrlKey:true,altKey:true,key:'0',cancelable:true});
  window.dispatchEvent(event);
  assert(event.defaultPrevented);
  assert(store.get().safe);
  assert.equal(store.get().look.theme,'system');
  store.resume();
  assert.equal(store.get().look.theme,'dark');
  storage.setItem('bobportal.look.starting','2');
  startLook(store);
  assert(store.get().safe,'two unclean startups');
  console.log('Look store: cache, owner isolation, migration, conflict, local and server history, hints, recovery and future versions passed');
}
checks().catch(e=>{console.error(e);process.exitCode=1;}).finally(()=>window.close());
