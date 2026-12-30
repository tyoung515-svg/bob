import React from 'react';
import { createRoot } from 'react-dom/client';
import { PortalShell } from '../src/portal/PortalShell';
import { merge, tidy } from '../src/portal/look/resolve';
import { startLook } from '../src/portal/look/store';
import '../src/styles.css';
import '../src/workbench.css';

// Everything, including native events, stays inside the fixture window.
const callbacks = [], heard = {};
window.fixtureEmit = (event, payload) => heard[event]?.forEach(tell => tell({payload}));
window.__TAURI_INTERNALS__ = {
  transformCallback: fn => callbacks.push(fn)-1,
  invoke: async (name, args) => {
    if (name === 'plugin:event|listen') {
      (heard[args.event] ??= []).push(callbacks[args.handler]);
      if (args.event === 'portal://event') window.fixtureEvent = frame => callbacks[args.handler]({payload:JSON.stringify(frame)});
    }
    return 1;
  },
};
window.__TAURI_EVENT_PLUGIN_INTERNALS__ = { unregisterListener() {} };
const faces = ['Assistant', 'Builder', 'Researcher', 'Reviewer'].map(name => ({ name, id: name.toLowerCase(), allowed: true }));
const created_at = '2026-12-27T02:15:00Z';
const sessions = faces.map(({id}, i) => ({ id, face_id: id, created_at, updated_at: created_at,
  title: ['Weekend market', 'Market map', 'Local produce', 'Check the route'][i] }));
const messages = [
  'Could you plan a morning at the market?',
  'Start at **the west gate** around nine. The fruit stalls are on your left.\n\n- Pick up mangoes and fresh herbs.\n- Meet everyone by the flower stand.',
  'Where can we stop for coffee?',
  'Try the courtyard next to the bookshop. There are tables in the shade.',
].map((content, i) => ({ content, id: String(i), role: i % 2 ? 'assistant' : 'user', created_at }));
const desk = new URLSearchParams(location.search).get('desk');
if(desk==='empty'){ faces.length=0; sessions.length=0; }
if(desk==='running') sessions[0].running=true;
if(desk==='paged') messages.splice(0,messages.length,{id:'reply',role:'assistant',content:'Partial',stopped_reason:'other',created_at});
if(desk==='reasons') {
  messages.length=0;
  for(const [index,reason] of ['superseded','user','signed_out','time_limit','stream_deadline','question_unanswered','approval_expired','other'].entries()){
    messages.push({id:'pair'+index+'0',role:'user',content:'Question '+index,created_at},
      {id:'pair'+index+'1',role:'assistant',content:'Answer '+index,metadata:{stopped_reason:reason},created_at});
  }
}
window.fixtureSends=[];
const approvals = desk !== 'approval' ? [] : ['low','risky','legacy'].map((risk,index)=>({
  id:'decision'+index,conversation_id:'assistant',action_type:'command',created_at,status:'pending',
  details:{command:index===1?'change '+ 'x'.repeat(1024)+'-end':'list fruit'},
  about:index===2?undefined:{v:1,title:index?'Change the shopping list?':'Read the shopping list?',risk,
    facts:[{label:'File',value:'groceries.txt'}],raw:true,risk_reason:index?'This can change a file.':'This only reads a file.',
    says:index?'Let me make the change.':'I can check the ingredients.'},
}));
window.fixtureData={sessions,messages,approvals};
const operations = Object.fromEntries(['parked.list', 'memory.list'].map(name => [name, { contract_versions:[1], version: 1, implemented: true, available: true }]));
const remote = location.search === '?remote';
const updates = window.lookUpdates = [];
const history = [];
let row = {revision:0,patch:{},author:'owner',author_kind:'human',note:'',created_at:null,problems:[]};
let connected;
if (remote) {
  for (const op of ['look.get','look.update','look.history']) operations[op]=operations['memory.list'];
  connected = new Promise(resolve => { window.finishConnect = resolve; });
}
const stored = {
  library: ['Market map', 'Recipe box'].map((name,i) => ({ id: String(i), name, kind: 'app', status: i ? 'ready' : 'building',
    summary: i ? 'Keep favourite dishes together.' : 'Find the stalls you like.', command: '', folder: '', launches: 0, created_at })),
  calendar: [{ id:'one', title:'Visit the market', date:'2026-12-27', who:'person', start:'09:00', minutes:60, repeat:'none', notes:'Bring a bag', runs:[], created_at }],
};
// Match the native portal relay for all fixture users. Tests can also
// model a broker returning one answer at a time, at a chosen latency.
const relay = window.fixtureRelay = {active:0, work:0, peak:0, workPeak:0, refused:[], order:[]};
let tail = Promise.resolve();
async function invoke(cmd, args = {}) {
  if (!(cmd.startsWith('portal_') || cmd === 'pc_poll') ||
      ['portal_connection_get','portal_profiles'].includes(cmd)) return dispatch(cmd,args);
  if (relay.active >= 8) {
    relay.refused.push(cmd);
    throw JSON.stringify({code:'not_dispatched',detail:'portal link busy: 8 requests already in flight; nothing was sent'});
  }
  const work = /^portal_(calendar_list|today|projects|project_get|decided_list|tasks_list|library_list)$/.test(cmd);
  relay.peak = Math.max(relay.peak, ++relay.active);
  if (work) relay.workPeak = Math.max(relay.workPeak, ++relay.work);
  try {
    if (window.fixtureDelay) {
      tail = tail.then(() => new Promise(done => setTimeout(done,window.fixtureDelay)));
      await tail;
    }
    return await dispatch(cmd,args);
  } finally {
    if (window.fixtureDelay) relay.order.push(cmd);
    if (work) relay.work--;
    relay.active--;
  }
}
async function dispatch(cmd, args) {
  const override = window.fixtureOverride?.(cmd,args);
  if (override !== undefined) return override;
  switch(cmd) {
    case 'portal_conversation_new': {
      const conversation={...sessions[0],...args,id:'new-'+sessions.length};
      sessions.push(conversation);
      return {conversation};
    }
    case 'portal_approval_get': return {approval:approvals.find(a=>a.id===args.approval_id)};
    case 'portal_approval_decide': {
      const [approval]=approvals.splice(approvals.findIndex(a=>a.id===args.approval_id),1);
      return {approval:{...approval,status:'approved'},decision:'recorded',agent_resume:'ok'};
    }
    case 'portal_approvals': return {items:approvals};
    case 'portal_stop': window.fixtureStop=args.conversation_id; sessions[0].running=false; return {stopped:true};
    case 'portal_reconnect': return {target:'fixture',hello:{identity:{ sub:'sample', gateway:'fixture', faces, may_touch:[], may_not_touch:[] }, operations, server:{}, gaps:[]}};
    case 'local_snapshot': return {engines:[],models:[],folders:[],settings:{model_folders:[],engine_folders:[],custom_servers:[],hidden_folders:[]},scanned_at:created_at};
    case 'local_telemetry': return {gpus:[],engines:[],ram_used_gb:null,ram_total_gb:null,cpu:null};
    case 'local_engine_install_status': return null;
    case 'local_link_status': return {enabled:false,models:[]};
    case 'portal_projects': return {items:[{id:'market',name:'Weekend market',description:'Plan a morning at the market',updated_at:created_at,created_at}]};
    case 'portal_profiles': return { active:'bob_server', profiles:[], developer_mode:false };
    case 'portal_connection_get': return { connection_configured:true, mode:'server' };
    case 'portal_look_get_v1': return row;
    case 'portal_look_update_v1': {
      updates.push(args);
      row = {...row,revision:row.revision+1,patch:tidy(merge(row.patch,args.patch)),note:args.note,created_at};
      const {revision,author,author_kind,note} = row;
      history.unshift({revision,author,author_kind,note,created_at,summary:'layout',undoes:null,saved_name:null});
      return row;
    }
    case 'portal_look_history_v1': return {items:history};
    case 'portal_hello':
      if(desk==='offline') throw JSON.stringify({code:'transport_unavailable',detail:'connection test detail'});
      if(desk==='loading') return new Promise(()=>{});
      await connected; return { identity:{ sub:'sample', gateway:'fixture', faces, may_touch:[], may_not_touch:[] }, operations, server:{}, gaps:[] };
    case 'portal_catalog': return { faces, models:[{ id:'local', backend:'local', model:'Sample', available:true }],
      backends:[{id:'local', available:true}], capabilities:{ actions:[], warnings:[], operations } };
    case 'portal_conversations': return { items:sessions, limit:50, offset:0 };
    case 'portal_conversation_open': return { conversation:sessions.find(s => s.id === args.id), messages, has_more:desk==='paged' };
    case 'portal_messages_more': return {items:desk==='paged'?[{id:'prompt',role:'user',content:'Earlier question',created_at}]:[],has_more:false};
    case 'portal_send': window.fixtureSends.push(args); return {request_id:'sample-turn', accepted:true};
    case 'portal_builder_mode_get_v2': return {conversation_id:args.conversation_id,project_id:null,mode:'approve',revision:1,expires_at:null,session_until:null,network:{allowlist:[],project_extra:[]},result_path:null,workspace_receipt:null,approvals:[],approval_records:[],approvals_truncated:false};
    case 'portal_parked_list': return {items:[{ kind:'question', id:'question', conversation_id:'builder',
      question:'Which route should I draw?', choices:['Riverside','Old town'], created_at, parked_at:1798338600, expires_at:1800000000 }], undelivered:[], park_seconds:2592000, live_wait:90};
    case 'pc_poll': return { requests:[], outcomes:{} };
    case 'runtime_repair_status': return {repairable:true, observation:{state:'healthy',observed:'Healthy'}};
    case 'store_load': return JSON.stringify(stored[args.name] ?? []);
    case 'calendar_read': return [];
    case 'runtime_embedder_status': return {selected_model:'4b', ready:true, embedding_dimension:2560};
    case 'portal_memory_status': return {};
    case 'portal_memory_list': return { snapshot:'sample', coverage:{}, items:['Meet at the flower stand','The west gate opens at nine'].map((excerpt,i) => ({source_id:'market'+i, kind:i ? 'bob_event' : 'family_memory', excerpt, created_at})) };
    default: return {items:[], next_cursor:null, has_more:false};
  }
}
startLook();
createRoot(document.getElementById('root')).render(<PortalShell invoke={invoke}/>);
