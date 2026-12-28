import { Protected } from './look/Protected';
import { useContext, useState } from 'react';
import { ApprovalCard, CHANGED, DecisionRow, Decisions, UNCERTAIN } from './ApprovalCard';
import { canonical, mutationKey, mutationDone } from './durable-runs';
import { useOwnerAction } from './OwnerControls';
import type { PortalClient } from './portal-client';
import type { Proposal } from './workspace-v2-protocol';
import { jobsReason } from './workspace-v2-client';
import { toPortalError, type Catalog } from './portal-protocol';

export function JobDecision({client,catalog,scope,proposal,update}:{
  client:PortalClient;catalog:Catalog|null;scope:string;proposal:Proposal;update:(row:Proposal|null)=>void;
}) {
  const owner=useOwnerAction(client,catalog);
  const decisions=useContext(Decisions);
  const [busy,setBusy]=useState(false);
  const [error,setError]=useState('');
  const id=proposal.job_id;
  async function decide(yes:boolean) {
    setBusy(true);setError('');
    try {
      const fresh=await client.jobs.v2.proposal(id);
      if(canonical(fresh)!==canonical(proposal) || fresh.decision){
        update(fresh.decision?null:fresh); decisions.report(CHANGED); setError(CHANGED); return;
      }
      const operation='jobs.decide:'+id;
      const payload={contract_version:2 as const,job_id:id,expected_revision:proposal.revision,
        proposal_digest:proposal.digest,decision:yes?'approve' as const:'deny' as const};
      await owner.run('jobs.decide',{job_id:id},()=>client.jobs.v2.decide({...payload,request_key:mutationKey(scope,operation,payload)}));
      mutationDone(scope,operation);
      decisions.report(yes?'Approved. The files have not been applied.':'Denied.',undefined,'File changes');
      update(null);
    } catch(e) {if(toPortalError(e).code!=='owner_cancelled')setError(UNCERTAIN)} finally {setBusy(false)}
  }
  return <Protected key={id} label="Review proposed files"><>
    <ApprovalCard about={proposal.about} raw={proposal.diff}><pre>{proposal.diff}</pre></ApprovalCard>
    {proposal.diff_truncated && <p>The full change isn’t available here.</p>}
    {!!proposal.stale_paths.length && <p>These files have changed since the request was made.</p>}
    <DecisionRow about={proposal.about} title="Review the proposed files" disabled={busy || !!jobsReason(catalog,'jobs.decide')}
      blocked={proposal.diff_truncated || !!proposal.stale_paths.length} decide={decide}/>
    {error && <p role="alert">{error}</p>}{owner.dialog}
  </></Protected>;
}
