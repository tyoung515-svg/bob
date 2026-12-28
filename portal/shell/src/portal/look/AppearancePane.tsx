import { StyleEditor } from './StyleEditor';
import { PageOptions } from './PageOptions';
import { entries } from './entries';
import { LayoutOptions } from './LayoutOptions';
import { useDesktop } from './desktop';
import { useEffect, useRef, useState } from 'react';
import { Avatar } from '../AgentList';
import { agentColor, forWidth, word, catalog, colors, contrast, ink_for, mix, tabs, warnings, type Mode, type Patch } from './resolve';
import { offers } from './apply';
import { computerName, labelNote, looks, useLook, type HistoryRow } from './store';

const names: Record<string,string> = Object.fromEntries(Object.entries(catalog.colors).map(([id,item]) => [id,item.label]));
const labels: Record<string,string> = {
  system:'Follow this device', auto:'Automatic', full:'Full', newline:'Start a new line', send:'Send the message',
  '12':'12-hour', '24':'24-hour', bubble:'Bubbles', lines:'Dividers', roomy:'Roomy', bob:'Barlow', mono:'Monospace',
};
const title = (s:string) => labels[s] || s.charAt(0).toUpperCase()+s.slice(1);
const read = (doc:Patch,path:string) => path.split('.').reduce<any>((v,key) => v?.[key],doc);
const nested = (path:string,value:unknown) => path.split('.').reduceRight<any>((v,k) => ({[k]:v}),value);
const fontNames: Record<string,string> = {bob:'Barlow',system:'System font',mono:'Monospace',serif:'Serif'};
function fontLabel(id:string, kind:string) {
  if (id === 'bob' && kind === 'title') return 'Barlow Semi Condensed';
  return Object.prototype.hasOwnProperty.call(fontNames,id) ? fontNames[id] : id;
}
const rules:Record<string,(string|number)[]> = catalog.rules;

function History({faces}:{faces:{id:string;name:string}[]}) {
  const {revision, online, look} = useLook();
  const author = (row:HistoryRow) => {
    if (row.author_kind === 'owner' || row.author === 'owner') return 'You';
    const id = row.author ?? '';
    return (look.agents as Patch)[id]?.name || faces.find(face=>face.id===id)?.name || (id==='assistant'?'Assistant':'Bob');
  };
  const [rows,setRows] = useState<HistoryRow[]>([]);
  const [error,setError] = useState(false);
  useEffect(() => {
    let active = true;
    setError(false);
    void looks.history().then(items => { if (active) setRows(items); },() => { if (active) setError(true); });
    return () => { active = false; };
  },[revision,online]);
  return <section className="set-card"><h3>History</h3>
    {error ? <p>History is unavailable right now.</p> : !rows.length ? <p>No changes yet.</p> :
      rows.map(row => <div className="look-row" key={row.revision}>
        <div><strong>{row.saved_name || row.note || 'Recommended look'}</strong>
          <p className="subtle">{[author(row),row.created_at && new Date(row.created_at).toLocaleString()].filter(Boolean).join(' · ')}</p></div>
        {row === rows[0] && row.revision > 0 ? <small>Current</small> :
          <button onClick={() => void looks.action('restore',row.revision)}>Restore</button>}
      </div>)}
  </section>;
}

export function AppearancePane({faces=[]}:{faces?:{id:string;name:string}[]}) {
  const {look, mine, mode, online, owner, patch, problems, future, message, narrowTabs, safe} = useLook();
  const desktop = useDesktop();
  const [onlyHere,setOnlyHere] = useState(false);
  const [editing,setEditing] = useState<Mode>(mode);
  useEffect(() => setEditing(mode),[mode]);
  const device = patch.devices?.[looks.device];
  const local = device?.look ?? {};
  const deviceLabel = typeof device?.label === 'string' && device.label.trim() || computerName();
  const palette = colors(look,mine,editing);
  const low = warnings(palette);
  const width = narrowTabs ? 'narrow' : 'wide';
  const {start:resolvedStart,bar,more} = tabs(look,mine,width,offers);
  const chosen=mine[width]?.tabs?.start ?? mine.tabs?.start;
  const start=typeof chosen==='string' && chosen.startsWith('page:') && entries(look).has(chosen)?chosen:resolvedStart;
  const drawn = forWidth(safe?{}:patch,width,looks.device);
  const fields:Record<string,{label:string;choices?:Record<string,string>;unset?:string}> = catalog.settings;
  const [face,chooseFace] = useState('');
  const agent = faces.find(f=>f.id===face) ?? faces[0];
  const agentPath = 'agents.'+agent?.id;
  const tabIds = catalog.tabs.filter(t=>[...bar,...more].includes(t.id));
  const startPath = width === 'narrow' || mine.wide?.tabs?.start ? width+'.tabs.start' : 'tabs.start';

  const pending = useRef<{path:string; patch:Patch; note:string; owner:string}>();
  const timer = useRef<number>();
  const [draft,setDraft] = useState<{path:string; value:string|number}>();
  function commit() {
    window.clearTimeout(timer.current);
    const edit = pending.current;
    if (!edit) return;
    pending.current = undefined;
    setDraft(undefined);
    if (edit.owner === looks.get().owner) void looks.change(edit.patch,edit.note);
  }
  useEffect(() => {
    // Native colour pickers stream input events, then send change on acceptance.
    const finish = (e:Event) => { if ((e.target as HTMLInputElement).type === 'color') commit(); };
    document.addEventListener('change',finish);
    window.addEventListener('pagehide',commit);
    return () => {
      document.removeEventListener('change',finish);
      window.removeEventListener('pagehide',commit);
      commit();
    };
  },[owner]);

  function editFor(path:string,value:unknown,label:string) {
    if (path === 'deviceLabel') return {patch:{devices:{[looks.device]:{label:String(value).trim() || computerName()}}},note:labelNote};
    // An existing device override takes precedence over a shared edit.
    const here = onlyHere || read(local,path) !== undefined;
    const data = nested(path,value);
    return {patch:here ? {devices:{[looks.device]:{look:data}}} : data,note:'Changed '+label.toLowerCase()};
  }
  function set(path:string,value:unknown,label:string) {
    commit();
    const edit = editFor(path,value,label);
    void looks.change(edit.patch,edit.note);
  }
  function saveAfterPause() {
    window.clearTimeout(timer.current);
    timer.current = window.setTimeout(commit,500);
  }
  function preview(path:string,value:string|number,label:string,typing=false) {
    if (pending.current?.path !== path) commit();
    const edit = editFor(path,value,label);
    pending.current = {...edit,path,owner};
    setDraft({path,value});
    // Zooming mid-drag would move the slider underneath the pointer.
    if (path !== 'wide.scale' && path !== 'deviceLabel') looks.previewChange(edit.patch);
    if (typing) saveAfterPause();
  }
  function select(path:string,label:string) {
    const unset = fields[path]?.unset;
    const inspector = path === 'wide.inspector.open';
    const current = unset && read(mine,path) === undefined ? '' : read(look,path);
    return <label>{label}<select value={inspector && current === 'auto' ? 'closed' : current} onChange={e => set(path,e.target.value || null,label)}>
      {unset && <option value="">{unset}</option>}
      {rules[path].slice(1).map(String).filter(v=>!inspector || v!=='auto').map(v => <option key={v} value={v}>{fields[path]?.choices?.[v] ?? title(v)}</option>)}
    </select></label>;
  }
  function slider(path:string,label:string,unit='%',current=read(look,path)) {
    const [,min,max] = rules[path];
    const value = draft?.path === path ? draft.value : current;
    return <label>{label} · {value}{unit}
      <input type="range" min={min} max={max} value={value} onChange={e => preview(path,e.target.valueAsNumber,label)}
        onPointerUp={commit} onPointerCancel={commit} onLostPointerCapture={commit} onKeyDown={() => window.clearTimeout(timer.current)} onKeyUp={saveAfterPause} onBlur={commit} />
    </label>;
  }
  function check(path:string,label:string) {
    return <label className="look-check"><input type="checkbox" checked={read(look,path)}
      onChange={e => set(path,e.target.checked,label)}/>{label}</label>;
  }
  function swatch(path:string,label:string,value:string) {
    return <div className="look-row"><label>{label}<input type="color" value={value} onInput={e => preview(path,e.currentTarget.value,label)} onBlur={commit} /></label>
      {read(mine,path) && <button className="link" aria-label={'Reset '+label} onClick={() => set(path,null,label)}>Reset</button>}</div>;
  }
  function textField(path:string,label:string,value:string,max:number,write:(v:string)=>void) {
    return <label>{label}<input key={path+value} type="text" maxLength={max} defaultValue={value}
      onKeyDown={event=>{if(event.key==='Enter')event.currentTarget.blur()}}
      onBlur={event=>{const next=event.target.value.trim();if(next!==value)write(next)}}/></label>;
  }
  function fix(pair:string) {
    const [fg,bg] = pair.split('/');
    const end = ink_for(palette[bg]);
    const surfaces = fg === 'ink' ? ['canvas','raised','panel',bg] : [bg];
    let ink = palette[fg];
    for (let p=5;p<=100 && surfaces.some(key => contrast(ink,palette[key]) < 4.5);p+=5) ink=mix(palette[fg],end,p);
    set('colors.'+editing+'.'+fg,ink,names[fg]);
  }

  return <>
    <div className="look-row"><div><h1>Appearance</h1>
      <p className="subtle">{online ? 'Changes are saved automatically.' : 'Changes are saved on this device.'}</p></div>
      <button onClick={() => { desktop.save({labels:true,list:undefined,inspector:undefined,sideChat:undefined}); void looks.action('reset'); }}>Back to recommended</button>
    </div>
    {message && <p role="alert">{message}</p>}
    {future && <p>This look was made with a newer version of Bob. Update Bob to edit it.</p>}
    {safe && <p>Choose “Use my look” to see your changes.</p>}
    {!!problems.length && <p role="status">Some settings used the recommended value instead. Check {problems.map(path => {
      const field = path.split('.').pop()!;
      return names[field] || ({size:'text size',line:'line spacing',family:'text font',mono:'code font',title:'title font',
        width:'width',density:'spacing',detail:'detail',shape:'shape',accent:'accent',type:'text',theme:'theme',motion:'motion'} as Record<string,string>)[field] || 'your other devices';
    }).join(', ')}.</p>}
    <section className="set-card">
      <div className="look-row"><h3>Look and feel</h3>
        {online && <label className="look-check"><input type="checkbox" checked={onlyHere} onChange={e=>setOnlyHere(e.target.checked)}/>Only on this device</label>}
      </div>
      <label>This computer is called<input value={draft?.path === 'deviceLabel' ? draft.value : deviceLabel}
        onChange={e => preview('deviceLabel',e.target.value,'',true)} onBlur={commit}/></label>
      <div className="look-grid">{select('theme','Theme')}{select('detail','Detail')}{select('motion','Motion')}</div>
      <div className="look-row">{swatch('accent','Accent colour',look.accent ?? look.colors[mode].action)}
        {check('mascot','Show Bob’s mascot')}</div>
      <div className="set-preview" aria-label="Live preview">
        <article className="msg user"><h2>You</h2>What’s on today?</article>
        <article className="msg assistant"><h2>Bob</h2>Meet at the market at nine.</article>
      </div>
      <details><summary>Individual colours</summary>
        <label>Colours to edit<select value={editing} onChange={e=>setEditing(e.target.value as Mode)}>
          <option value="light">Light</option><option value="dark">Dark</option></select></label>
        <div className="look-grid">{Object.entries(names).filter(([key])=>!['mark','markInk','markEdge','highlight','highlightInk','live','liveInk','fail','failInk','suggest'].includes(key)).map(([key,label]) =>
          <div key={key}>{swatch('colors.'+editing+'.'+key,label,palette[key])}</div>)}</div>
        {slider('shape.scrimOpacity.'+editing,'Dimming behind dialogs')}
      </details>
      {low.map(pair => <div className="look-row look-warning" key={pair} style={{color:ink_for(palette.raised),background:palette.raised}}><p>{names[pair.split('/')[0]]} may be hard to read on {names[pair.split('/')[1]].toLowerCase()}.</p>
        <button onClick={() => fix(pair)}>Fix for me</button></div>)}
    </section>
    <section className="set-card"><h3>Text and size</h3>
      <div className="look-grid">{slider('wide.scale','Interface size')}{slider(read(mine,width+'.type.size')===undefined?'type.size':width+'.type.size','Text size','%',drawn.type.size)}{slider('type.line','Line spacing')}
        {select('type.weight','Text weight')}
        {Object.entries({family:'Text font',title:'Title font',mono:'Code font'}).map(([k,label]) =>
          <label key={k}>{label}<input list={'look-fonts-'+k} maxLength={80} value={fontLabel(read(look,'type.'+k),k)}
            onBlur={commit} onChange={e => preview('type.'+k,Object.keys(catalog.fonts).find(id => fontLabel(id,k) === e.target.value) ?? e.target.value,label,true)}/>
            <datalist id={'look-fonts-'+k}>{Object.keys(catalog.fonts).map(id => <option key={id} value={fontLabel(id,k)}/>)}</datalist>
          </label>)}
      </div>
      <details><summary>Text in this window size</summary>
        {slider(width+'.type.size','Text size in '+(narrowTabs?'small':'wide')+' windows','%',drawn.type.size)}
        {read(mine,width+'.type.size')!==undefined && <button onClick={()=>set(width+'.type.size',null,'Text size')}>Use shared text size</button>}
        <div className="look-grid">{Object.keys(drawn.type.steps).map(key=>{
          const path=width+'.type.steps.'+key;
          return <div key={key}>{slider(path,fields[path].label,' px',drawn.type.steps[key])}</div>;
        })}</div>
      </details>
      <p className="subtle">Choose a font or enter the name of one installed on this device.</p>
    </section>
    <PageOptions key={'pages:'+owner} faces={faces} set={set}/>
    <section className="set-card"><h3>Layout</h3><div className="look-grid">
      {select('shape.density','Spacing')}{select('shape.border','Borders')}{select('shape.bubbles','Message style')}
      {slider(narrowTabs?'narrow.shape.radius':'shape.radius','Rounded corners',' px',drawn.shape.radius)}
      {select('shape.disc','Letters on agent discs')}
      <label>Open Bob on<select value={start} onChange={e=>set(startPath,e.target.value,'Starting screen')}>
        {Array.from(entries(look).values()).filter(e=>e.id.startsWith('page:')).map(e=><option key={e.id} value={e.id}>{e.name}</option>)}
        {tabIds.map(t=><option key={t.id} value={t.id}>{word(patch,width,'tab.'+t.id,looks.device)}</option>)}
      </select></label>
    </div><LayoutOptions set={set} select={select} />
      <details><summary>Names on tabs</summary><div className="look-grid">
        {[...tabIds,{id:'more',word:'More'}].map(t=>{
          const id = 'tab.'+t.id;
          const path = narrowTabs?'narrow.words':'words';
          return <div key={id}>{textField(id,t.word,word(patch,width,id,looks.device),200,
            value=>set(path,{[id]:value||null},t.word))}</div>;
        })}
      </div></details>
    </section>
    <section className="set-card"><h3>Today</h3><div className="look-grid">
      {check('today.week','Week strip')}{check('today.map','Day map')}</div></section>
    <section className="set-card"><h3>Conversation</h3><div className="look-grid">
      {select('thread.replies',fields['thread.replies'].label)}{select('thread.names',fields['thread.names'].label)}
      {select('thread.steps.done','Steps after a reply')}{slider('thread.steps.working','Recent steps while working','')}
      {check('thread.steps.times','Show how long each step took')}
      {select('composer.layout.wide','Message box in wide windows')}{select('composer.layout.narrow','Message box in small windows')}
      {check('composer.suggest.show','Suggested replies')}{select('composer.accept.wide','Send a suggested reply')}
      {select('thread.width','Message width')}{select('thread.clock','Clock')}
      {select('composer.enter.wide','Enter in wide windows')}{select('composer.enter.narrow','Enter in small windows')}
      {check('thread.show.times','Show times')}{check('thread.show.model','Show model')}{check('thread.show.sources','Show message sources')}
    </div>
    {agent && <details><summary>Agent names and discs</summary>
      <div className="look-row"><Avatar agent={{key:agent.id,name:agent.name}}/>
        <label>Agent<select value={agent.id} onChange={e=>chooseFace(e.target.value)}>
          {faces.map(f=><option key={f.id} value={f.id}>{f.name}</option>)}
        </select></label>
      </div>
      <div className="look-grid">
        {textField(agentPath+'.name','Name',read(look,agentPath+'.name')||'',60,v=>set(agentPath+'.name',v||null,'Agent name'))}
        {swatch(agentPath+'.color','Disc colour',agentColor(look,agent.id))}
        {textField(agentPath+'.letters','Letters',read(look,agentPath+'.letters')||'',2,v=>set(agentPath+'.letters',v||null,'Disc letters'))}
        <label>Icon<select value={read(look,agentPath+'.icon')||''} onChange={e=>set(agentPath+'.icon',e.target.value||null,'Disc icon')}>
          <option value="">Use letters</option>{catalog.icons.map(icon=><option key={icon} value={icon}>{title(icon)}</option>)}
        </select></label>
      </div>
    </details>}
    </section>
    <StyleEditor key={'styles:'+owner} edit={css=>{
      commit();
      return editFor('css',css,catalog.settings.css.label).patch;
    }}/>
    <History key={owner} faces={faces} />
  </>;
}
