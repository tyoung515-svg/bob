// Exercise the actual card handlers. Reads return independent snapshots.
const assert=require('node:assert/strict'),path=require('node:path');
const {JSDOM}=require('jsdom');
const dom=new JSDOM('<div id="root"></div>',{url:'http://localhost'});
for(const key of ['window','document','HTMLElement','Event','CustomEvent','MouseEvent','localStorage'])global[key]=dom.window[key];
global.IS_REACT_ACT_ENVIRONMENT=true;
const {createElement:h,act}=require('react'),{createRoot}=require('react-dom/client');
const {WorkflowContext,WorkflowProposalCard,WorkflowWaitCard}=require('../src/portal/WorkflowViews.tsx');
const {WorkflowStore}=require('../src/portal/workflow-store.ts');
const {WorkActionCard}=require('../src/portal/WorkActionCard.tsx');
const {JobDecision}=require('../src/portal/JobDecision.tsx');
const {ApprovalsPanel}=require('../src/portal/PortalPanels.tsx');
const {BuilderApprovalCard}=require('../src/portal/BuilderApprovalCard.tsx');
const {PcCard}=require('../src/portal/PcAccess.tsx');
const {Decisions,CHANGED}=require('../src/portal/ApprovalCard.tsx');
const {ReplyStatus}=require('../src/portal/turn-presentation.tsx');
const fixture=name=>structuredClone(require(path.resolve(__dirname,'fixtures/workflow/'+name+'.result.json')));
const ops=['owner.status','owner.begin','owner.confirm','workflows.grant_start','workflows.gate','builder.approve','jobs.decide','work.publish','grants.prepare','grants.issue'];
const catalog={capabilities:{execution_v2:{job_time:{version:1,available:true,presets_seconds:[900]}},operations:Object.fromEntries(ops.map(op=>[op,{contract_versions:[op.startsWith('workflows.')?1:2],available:true,implemented:true,job_grants_available:true,job_grant_matcher_version:3}]))}};
const root=createRoot(document.getElementById('root'));
const flush=fn=>act(async()=>{fn();await new Promise(resolve=>setTimeout(resolve,0))});
let seq=0;
async function check(kind,risk,inbox,scenario) {
  const scope='p5-test-'+(++seq),writes=[],notices=[];
  const about={v:1,title:'Check the work?',facts:[{label:'Folder',value:'garden'}],risk,risk_reason:'Review the garden.'};
  const id='a'.repeat(32),prep='b'.repeat(64),expires_at=Date.now()/1000+600;
  const approval={id,about,conversation_id:kind==='background'?null:'c',action_type:kind,details:{path:'work'},status:'pending'};
  const builder={schema_version:1,approval_id:id,conversation_id:'c',kind:'write',summary:'fs_write',display:{title:'Write a file',lines:['Item'],scope:'Ends in two hours.'},detail:{path:'app/hello.html',diff:'+Added\n-Removed'},mode:'approve',state:'pending',expires_at,about};
  const pc={request:{id,agent:'Assistant',task_id:'task',conversation_id:'c',operation:'pc.edit',args:{old:'Milk\nEggs',new:'Milk\nBread'},expires_at},preview:'-Eggs\n+Bread',mode:'approve',root:'C:\\task',until:null,protected_reason:'Check the file.',running:false,about};
  const proposal=fixture('propose-assistant').proposal; Object.assign(proposal,{about,expires_at:new Date(expires_at*1000).toISOString()});
  const wait={wait_id:'wait',kind:'gate',prompt:'Continue?',state:'open',stage_key:'a',conversation_id:'c',about};
  const run={...fixture('run-accepted').run,needs_you:[wait]};
  const job={job_id:id,about,digest:'c'.repeat(64),revision:2,diff:'changes',checks_passed:true,check_runs:[],stale_paths:[],diff_truncated:false};
  const preparation={preparation_id:prep,target:'bob-lane-workspace',task:'Task',proposal:{proposal_id:id,revision:2,coverage:{request:{job_coverage:{},budget:{start_calls:20}}},about}};
  let changed=false,asked=0;
  const read=row=>structuredClone(changed?{...row,about:{...about,title:'New terms'}}:row);
  const write=(payload,result={})=>{writes.push(payload);if(scenario==='failed')throw JSON.stringify({code:'transport_unavailable',detail:'Connection lost.'});return result};
  const client={
    ownerStatus:async()=>({owner_session:{active:true,expires_at,allowed_operations:ops}}),
    ownerBegin:async()=>({confirmation_mode:'signed_in_user',summary:{},challenge_id:'challenge'}),
    approvals:async()=>({items:[read(approval)]}),approvalGet:async()=>({approval:read(approval)}),
    approvalDecide:async(id,decision)=>write({id,decision},{decision:'recorded',agent_resume:'ok'}),
    builderModeGet:async()=>({conversation_id:'c',mode:'approve',project_id:null,revision:1,expires_at:null,network:{allowlist:[],project_extra:[]},approvals:[],approval_records:[read(builder)]}),
    builderApprovalGet:async()=>read(builder), builderApprove:async(id,decision)=>write({id,decision},{approval_id:id,state:decision==='deny'?'denied':'allowed'}),
    workflowCatalog:async()=>({...fixture('catalog'),available:true}),workflowProposal:async()=>({proposal:read(proposal)}),
    workflowRun:async()=>({run:{...run,needs_you:[read(wait)]}}),workflowGate:async p=>write(p,{run:{...run,needs_you:[]}}),
    workflowStart:async p=>write(p,{run}),workflowWatch:async()=>({}),
    work:async(op,args)=>op==='preparation'?{...preparation,proposal:read(preparation.proposal)}:op==='status'?{status:'completed'}:op==='start'?{id,status:'running'}:write(args),
    jobs:{v2:{proposal:async()=>read(job),decide:async p=>write(p)}},grantsIssue:async p=>write(p),
  };
  const store=new WorkflowStore(client,scope);store.activate();
  const common={client,catalog,scope,inbox,conversationId:'c'};
  const source={conversationId:'c',name:'Assistant',revision:proposal.revision,digest:proposal.digest};
  const action=kind==='publish'?{operation:'work.publish',resource:{job_id:id}}:{operation:'grants.issue',preparation_id:prep};
  const content='```bob-work-action\n'+JSON.stringify({...action,schema_version:1})+'\n```';
  const component=kind==='builder'?h(BuilderApprovalCard,{...common,approvalId:id}):
    kind==='pc'?h(PcCard,{card:pc,refresh:async()=>{},invoke:async(op,args)=>op==='pc_poll'?{requests:[read(pc)],outcomes:{}}:write(args)}):
    kind==='workflow'?h(WorkflowProposalCard,{id:proposal.id,source,inChat:!inbox}):
    kind==='gate'?h(WorkflowWaitCard,{wait,run,inbox,transcript:!inbox}):
    kind==='job'?h(JobDecision,{...common,proposal:job,update:()=>{}}):
    kind==='publish'||kind==='grant'?h(WorkActionCard,{...common,content,onContinue:()=>{}}):
    h(ApprovalsPanel,{...common,single:inbox?approval:undefined,session:{decided:{},refusals:{}}});
  try {
    await flush(()=>root.render(h(Decisions.Provider,{key:scope,value:{ask:()=>asked++,report:t=>notices.push(t)}},
      h(WorkflowContext.Provider,{value:{store,catalog,onOpen:()=>{},onFresh:()=>{}}},h('div',{className:inbox?'need-card':'conversation-approvals'},component)))));
    const buttons=[...document.querySelectorAll('.decision-row button')];
    assert.deepEqual(buttons.map(b=>b.textContent),['Deny','Ask','Approve']);
    assert.ok(document.body.textContent.includes('garden'));
    assert.ok(buttons[2].classList.contains(risk==='low'?'primary':'caution'));
    assert.notEqual(document.activeElement,buttons[2]);
    if(kind==='builder'){assert.equal([...document.querySelectorAll('p')].some(p=>p.textContent==='Ends in two hours.'),!inbox);assert.match(document.body.textContent,/Show change/);assert.equal(document.body.textContent.includes('Allow for session'),!inbox)}
    if(kind==='pc'){assert.match(document.body.textContent,/Eggs/);assert.match(document.body.textContent,/Bread/);assert.ok(document.querySelector('[aria-label="PC task folder"]'))}
    await flush(()=>buttons[1].click());assert.equal(asked,1);assert.equal(writes.length,0);
    changed=scenario==='changed';
    const yes=scenario!=='deny',button=buttons[yes?2:0];
    assert.equal(button.disabled,false);
    await flush(()=>{button.click();button.click()});
    if(kind==='grant' && yes && !changed)await flush(()=>[...document.querySelectorAll('button')].find(b=>b.textContent==='Allow and start').click());
    if(changed){assert.equal(writes.length,0);assert.ok([...notices,document.body.textContent].join('').includes(CHANGED));return}
    if(!yes && ['workflow','publish','grant'].includes(kind)){assert.equal(writes.length,0);assert.match(notices.join(''),/Declined/);return}
    assert.equal(writes.length,1);
    const [sent]=writes;
    if(kind==='workflow'){assert.equal(sent.proposal_digest,proposal.digest);assert.equal(sent.proposal_revision,proposal.revision)}
    else if(kind==='grant'){assert.equal(sent.proposal_id,id);assert.equal(sent.proposal_revision,2)}
    else if(kind==='publish'||kind==='job'){assert.equal(sent.proposal_digest,job.digest);assert.equal(sent.expected_revision,2);if(kind==='job')assert.equal(sent.decision,yes?'approve':'deny')}
    else if(kind==='gate'){assert.equal(sent.wait_id,'wait');assert.equal(sent.decision,yes?'approve':'reject')}
    else if(['pc','builder'].includes(kind)){assert.equal(sent.id??sent.requestId,id);assert.equal(sent.decision,yes?'allow_once':'deny')}
    else assert.deepEqual(sent,{id,decision:yes?'approve':'reject'});
    if(scenario==='failed')assert.ok(document.querySelector('[role="alert"]')||notices.some(t=>t.includes('confirm')));
  } catch(error){console.error({kind,risk,inbox,scenario},document.body.textContent.slice(-360));throw error}
  finally{await flush(()=>root.render(null));store.dispose()}
}
(async()=>{
  for(const reason of ['model_rate_limited','model_provider_error','model_stopped','other','model_auth_rejected','model_usage_limit','model_context_limit','model_output_limit','model_content_rules','approval_expired','question_unanswered','user','signed_out','superseded','stream_deadline']){
    for(const latest of [true,false]){
      await flush(()=>root.render(h(ReplyStatus,{stoppedReason:reason,latest,onRetry:()=>{}})));
      assert.equal(!!document.querySelector('button'),latest&&['model_rate_limited','model_provider_error','model_stopped','other'].includes(reason));
    }
  }
  for(const kind of ['email_send','look_change','background','builder','pc','gate','workflow','job','publish','grant'])
    for(const inbox of kind==='background'?[true]:[true,false]) for(const risk of ['low','risky'])
      for(const scenario of ['approve','deny','changed','failed'])await check(kind,risk,inbox,scenario);
  console.log('P5 decision matrix passed',seq,'cases and 30 reply states');
})().catch(e=>{console.error(e);process.exitCode=1}).finally(async()=>{await act(async()=>root.unmount());dom.window.close()});
