// Faults seen on screenshots of the whole program, 29 December 2026.
const assert=require('node:assert/strict'),{JSDOM}=require('jsdom');
process.env.TZ='Asia/Jakarta';
const dom=new JSDOM('<div id="root"></div>',{url:'http://localhost'});
for(const key of ['window','document','HTMLElement','Event','MouseEvent','KeyboardEvent','CustomEvent','localStorage'])global[key]=dom.window[key];
global.IS_REACT_ACT_ENVIRONMENT=true;
const React=require('react'),{act}=React,{createRoot}=require('react-dom/client');
const {requestRows,RequestDetails}=require('../src/portal/RequestDetails.tsx');
const {previewHtml}=require('../src/portal/BuilderPreview.tsx');
const {localDay}=require('../src/portal/local-time.ts');
const {ago}=require('../src/portal/agents.ts');
const {agentOf}=require('../src/portal/work-time.ts');
const plain=value=>Object.fromEntries(requestRows(value).rows.map(row=>[row.label,row.text]));

(async()=>{
// 1. The details of a request are a list. A server of today sends words, an older one the stored change.
assert.deepEqual(requestRows({What:'Change Drive to the lake',When:'Saturday 2 January, 8:15 (was 8:30)','Asked by':'Assistant'}),
  {rows:[{label:'What',text:'Change Drive to the lake',code:undefined},{label:'When',text:'Saturday 2 January, 8:15 (was 8:30)',code:undefined},
    {label:'Asked by',text:'Assistant',code:undefined}],left:false});
const older={schema_version:1,kind:'entry',action:'change',id:'0f8b2c4e-7a51-4a0e-9d3b-1c2d3e4f5a6b',fields:{title:'Drive to the lake'},revision:3,summary:'Change Drive to the lake',
  changes:{minutes:[165,180],start:['2027-01-02T08:30:00+07:00','2027-01-02T08:15:00+07:00'],remind:[null,30],repeat:['none','weekly'],every:[1,2]},
  note:'The valley road takes longer.',author:{kind:'agent',name:'Assistant'},change_id:'0f8b2c4e-7a51-4a0e-9d3b-1c2d3e4f5a6b'};
const read=requestRows(older),rows=plain(older);
assert.deepEqual(read.rows.map(row=>row.label),['What','When','Length','Repeats','Reminder','Why','Asked by']);
assert.equal(rows.Length,'3 hours (was 2 h 45 min)');assert.equal(rows.Repeats,'every 2 weeks (was does not repeat)');
assert.equal(rows.Reminder,'30 minutes before (was no reminder)');assert.match(rows.When,/2 January 2027|January 2, 2027/);assert.equal(read.left,true);
// Words that somebody chose are never folded away, whatever their field is called; a real number or code may be.
assert.equal(plain({change_id:'delete everything'})['Change id'],'delete everything');
assert.deepEqual(requestRows({revision:4}),{rows:[],left:true});
assert.equal(plain({command:'rm Plan.md'}).Command,'rm Plan.md');
assert.deepEqual(plain({steps:[{path:'a',tool:'read'},{path:'b'}],who:{name:'Sam'}}),{'Steps 1, path':'a','Steps 1, tool':'read','Steps 2, path':'b','Who, name':'Sam'});
const root=createRoot(document.getElementById('root'));
await act(async()=>root.render(React.createElement(RequestDetails,{value:older})));
assert.equal(document.querySelectorAll('.request-details > dl > div').length,7);
const record=document.querySelector('.request-details > details');
assert.equal(record.open,false);assert.match(record.textContent,/^The stored record.*revision\s+3/s);assert.ok(!document.querySelector('dl').textContent.includes('{'));
await act(async()=>root.render(React.createElement(RequestDetails,{value:{What:'<b>Hello</b>'}})));
assert.equal(document.querySelector('dd').textContent,'<b>Hello</b>');assert.equal(document.querySelector('.request-details > details'),null);

// 2. A drawing keeps its shapes and colours. Nothing in it can reach the network or run.
const drawing=previewHtml('<svg viewBox="0 0 10 5"><defs><linearGradient id="wood"><stop offset="0" stop-color="#c84"/></linearGradient></defs>'+
  '<rect width="9" height="4" fill="url(#wood)" stroke="rgb(1, 2, 3)" transform="rotate(4 1 1)"/><path d="M0 0L5 5" stroke-dasharray="2 1"/><use href="#wood"/></svg>');
for(const kept of ['viewBox="0 0 10 5"','offset="0"','stop-color="#c84"','fill="url(#wood)"','stroke="rgb(1, 2, 3)"','transform="rotate(4 1 1)"','d="M0 0L5 5"','stroke-dasharray="2 1"','href="#wood"'])
  assert.ok(drawing.includes(kept),kept);
assert.match(drawing,/default-src 'none'/);
for(const [html,gone] of [
  ['<rect fill="url(https://evil.example/a)"/>','evil'],['<rect fill="url( \'//evil.example/a\')"/>','evil'],['<rect fill="u\\72l(//evil.example)"/>','evil'],
  ['<rect fill="url(#a) image-set(\'//evil.example/b\' 1x)"/>','evil'],['<use href="https://evil.example/a.svg#x"/>','evil'],['<use xlink:href="data:image/svg+xml,evil"/>','evil'],
  ['<image href="https://evil.example/a.png"/>','evil'],['<a href="https://evil.example"><rect/></a>','evil'],['<rect onload="evil()" onclick="evil()"/>','evil'],
  ['<filter><feImage href="//evil.example/a"/></filter>','evil'],['<foreignObject><iframe src="//evil.example"></iframe></foreignObject>','evil'],
  ['<animate attributeName="href" to="javascript:evil()"/>','evil'],['<script>evil()</script>','evil'],['<rect fill="red/**/evil"/>','evil']])
  assert.ok(!previewHtml('<svg>'+html+'</svg>').includes(gone),html);
assert.ok(!previewHtml('<p fill="red" viewBox="0 0 1 1">Words</p>').includes('viewBox'),'only a drawing has these');
// Long values are read once from end to end.
let began=performance.now();previewHtml(`<svg><path d="${'M'.repeat(400000)}"/><path d="M0 0"/><rect fill="${'a('.repeat(100000)}"/></svg>`);
assert.ok(performance.now()-began<3000,'a long value does not hold up the window');
// A drawing made of itself many times over does not hold up the window.
let bomb='<g id="a0"><rect/></g>';for(let i=1;i<12;i++)bomb+=`<g id="a${i}">${`<use href="#a${i-1}"/>`.repeat(9)}</g>`;
assert.ok(!previewHtml('<svg>'+bomb+'</svg>').includes('<use'));

// 3. The day is the day where the PC is.
assert.match(localDay('2026-12-28T20:15:00Z'),/29/);assert.equal(localDay('no date'),'no date');
assert.match(ago('2026-11-01T20:15:00Z'),/2/);assert.ok(!/^\d{4}-/.test(ago('2026-11-01T20:15:00Z')));

// 4. What an agent put in the calendar carries its name, also from an older server.
const made=(created_by,agent=null)=>({e:{created_by,agent}}),line={id:'e',kind:'entry',face_id:null};
assert.equal(agentOf(line,made({kind:'agent',name:'Planner'}),{}),'planner');
assert.equal(agentOf(line,made({kind:'agent',name:'Miso'}),{researcher:{name:'Miso'}}),'researcher');
assert.equal(agentOf({...line,face_id:'builder'},made({kind:'agent',name:'Planner'}),{}),'builder');
assert.equal(agentOf(line,made({kind:'agent',name:'Planner'},{team:'home'}),{}),null);
assert.equal(agentOf(line,made({kind:'person',name:'Sam'}),{}),null);
await act(async()=>root.unmount());
console.log('PASS: request details, drawings in pages, local days, names in the calendar');
process.exit(0);
})().catch(error=>{console.error(error);process.exit(1);});
