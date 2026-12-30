import { useMemo } from 'react';
import { toolLabel } from './ActivityTrail';
import type { ToolActivity } from './conversation-state';
import { object } from './look/resolve';
import { useLook } from './look/store';
import { useTold } from './ChangesView';

export type ReplyStep = { tool?:string; warning?:string; n:number; text:string; since?:number; ms?:number; ok?:boolean; running?:boolean };
const validMs = (ms:unknown) => typeof ms === 'number' && Number.isFinite(ms) && ms >= 0 ? ms : undefined;
export function duration(ms:number) {
  const seconds = Math.round(ms/1000);
  if (!seconds) return ms ? '<1 s' : '0 s';
  return [seconds >= 60 && Math.floor(seconds/60)+' min', seconds%60 && seconds%60+' s'].filter(Boolean).join(' ');
}

export function savedSteps(value:unknown): ReplyStep[] {
  if (!Array.isArray(value)) return [];
  const rows = new Map<number,ReplyStep>();
  for (const step of value) {
    if (!object(step) || step.tool === 'model_wait' || typeof step.text !== 'string' || !step.text.trim()) continue;
    if (/^Saving a version first[.…]*$/i.test(step.text.trim())) continue;
    const n = Number.isSafeInteger(step.n) && step.n > 0 ? step.n : rows.size+1;
    rows.set(n,{n,tool:typeof step.tool==='string'?step.tool:undefined,text:step.text,warning:typeof step.warning==="string"?step.warning.trim():undefined,since:Date.parse(String(step.since)) || undefined,ms:validMs(step.ms),ok:typeof step.ok==='boolean'?step.ok:undefined});
  }
  return [...rows.values()].sort((a,b)=>a.n-b.n);
}

/** A command of these steps ended with an error. In Auto most commands have no card. */
export const commandFailed = (steps:ReplyStep[]) => steps.some(step=>step.ok===false && /^Ran a command/.test(step.text));

export function liveSteps(frames:ToolActivity[], request:string): ReplyStep[] {
  const rows = new Map<number,ReplyStep>();
  const pending = new Map<string,number[]>();
  for (const frame of frames) {
    if (frame.tool === 'model_wait' || (frame.request_id && frame.request_id !== request)) continue;
    const running = frame.phase === 'start';
    const starts = pending.get(frame.tool) ?? [];
    const n = frame.n ?? (running ? undefined : starts.shift()) ?? rows.size+1;
    if (running && !frame.n) { starts.push(n); pending.set(frame.tool,starts); }
    const label = toolLabel(frame.tool,true);
    const text = frame.step || (label === frame.tool ? running ? 'Using a tool' : 'Used a tool' : label);
    rows.set(n,{n,text,warning:frame.warning,ms:validMs(frame.elapsed_ms),ok:frame.ok,running});
  }
  return [...rows.values()].sort((a,b)=>a.n-b.n);
}

// Older servers only stream activity. Keep plain labels and timing under the
// exact account, conversation and reply. Never cache arguments or results.
const prefix = 'bobportal.steps.';
const limit = 500;
function account(owner:string) {
  const [person,server] = JSON.parse(owner);
  return prefix+JSON.stringify([person,server])+'.';
}
const cacheKey = (owner:string,chat:string,id:string) => account(owner)+JSON.stringify([chat,id]);

function trimCache(scope:string, writing?:string) {
  const keys = Object.keys(localStorage).filter(k=>k.startsWith(scope) && k!==writing);
  const excess = keys.length + Number(!!writing) - limit;
  if (excess <= 0) return;
  const dated = keys.map(key=>{
    let at = 0;
    try { at = Number(JSON.parse(localStorage.getItem(key)!).at) || 0; } catch { /* evict invalid entries first */ }
    return {key,at};
  });
  for (const row of dated.sort((a,b)=>a.at-b.at).slice(0,excess)) localStorage.removeItem(row.key);
}

// Migrate this account's older permission-specific keys even if storage is
// already full. Shorter replacement keys leave room for decision receipts.
export function prepareStepCache(owner:string) {
  try {
    const scope = account(owner);
    for (const key of Object.keys(localStorage)) {
      if (!key.startsWith(prefix+'["[')) continue;
      try {
        const [previous,chat,id] = JSON.parse(key.slice(prefix.length));
        if (account(previous)!==scope) continue;
        const next = cacheKey(owner,chat,id);
        const value = localStorage.getItem(key);
        localStorage.removeItem(key);
        if (value && !localStorage.getItem(next)) localStorage.setItem(next,value);
      } catch { /* A malformed key must not prevent cleanup. */ }
    }
    trimCache(scope);
  } catch { /* Storage is optional. */ }
}
export function rememberSteps(owner:string,chat:string,id:string,steps:ReplyStep[],elapsed?:unknown) {
  if (!owner || !chat || !id || !steps.length) return;
  try {
    const key = cacheKey(owner,chat,id);
    trimCache(account(owner),key);
    localStorage.setItem(key,JSON.stringify({at:Date.now(),steps,elapsed:validMs(elapsed)}));
  } catch { /* History remains authoritative if device storage is unavailable. */ }
}
export function ReplySteps({owner,chat,id,metadata,showChanges,stoppedTool,saved:savedAt}:{
  owner:string;chat:string;id:string;metadata:Record<string,unknown>;showChanges?:boolean;stoppedTool?:string;
  /** When the reply was saved: it ended then. */
  saved?:string;
}) {
  const {look} = useLook();
  // The record of changes says it better, and with a way back.
  const told = useTold(metadata.request_id);
  const saved = savedSteps(metadata.steps);
  const cached = useMemo(()=>{
    if (!owner || Array.isArray(metadata.steps)) return null;
    try { return JSON.parse(localStorage.getItem(cacheKey(owner,chat,id)) ?? 'null'); }
    catch { return null; }
  },[owner,chat,id,metadata.steps]);
  const steps = saved.length ? saved : savedSteps(cached?.steps);
  if (!steps.length) return null;
  if (stoppedTool) {
    // A saved step has a tool name but no approval ID. Only the latest
    // matching attempt belongs to the stopped card. Keep older failures.
    const attempt = [...steps].reverse().find(step=>step.tool === stoppedTool ||
      !step.tool && /^(Running a command|Deleting |Changing |Going back )/.test(step.text));
    if (attempt && attempt.ok !== true) {
      attempt.text = 'Not run, you stopped it';
      attempt.ok = undefined;
    }
  }
  const count = steps[steps.length-1].n;
  // The steps alone are shorter than the work: the model thinks between them. Only the first step kept says when it began.
  const span = count === steps.length && steps[0].since ? Date.parse(savedAt ?? '')-steps[0].since : undefined;
  const elapsed = validMs(metadata.elapsed_ms) ?? validMs(cached?.elapsed) ?? validMs(span) ??
    (count === steps.length && !steps[0].since && steps.every(s=>s.ms!==undefined) ? steps.reduce((sum,s)=>sum+s.ms!,0) : undefined);
  // Steps on this PC have a list of their own, with the names of the files.
  const changes = showChanges && !told && steps.filter(step=>step.ok!==false && !/^pc[_.]/.test(step.tool ?? '') && !/ on (this|your) PC$/.test(step.text) &&
    /^(Changed|Deleted|Added|Wrote) /i.test(step.text));
  return <><details className="reply-steps" open={look.thread.steps.done==='open'}>
    <summary>{count} {count===1?'step':'steps'} taken{elapsed!==undefined && ' · '+duration(elapsed)}</summary>
    {count>steps.length && <small>Showing the last {steps.length} steps</small>}
    <StepList steps={steps}/>
  </details>
    {changes && changes.length>0 && <p className="reply-changes">{[...new Set(changes.map(step=>step.text))].join(' · ')}</p>}
    <StepWarnings steps={steps}/>
  </>;
}

function StepWarnings({steps}:{steps:ReplyStep[]}) {
  return <>{[...new Set(steps.map(s=>s.warning?.trim()).filter(Boolean))].map(text=>
    <p key={text} className="receipt-warning">{text}</p>)}</>;
}

function StepList({steps}:{steps:ReplyStep[]}) {
  const {look} = useLook();
  return <ol className="step-list">{steps.map(step=><li key={step.n} className={step.running?'running':undefined}>
    <span>{step.text.replace(/^(Ran a command.*) that (did not pass|ended with an error)$/,'$1')}{step.running && '…'}
      {step.ok===false && <strong> · {/^Ran a command/.test(step.text) ? 'Ended with an error' : 'Failed'}</strong>}</span>
    {look.thread.steps.times && step.ms!==undefined && <small>{duration(step.ms)}</small>}
  </li>)}</ol>;
}

export function WorkingSteps({frames,request}:{frames:ToolActivity[];request:string}) {
  const {look} = useLook();
  if (['off','panel'].includes(look.thread.activity)) return null;
  const steps = liveSteps(frames,request);
  if (!steps.length) return null;
  const count = steps[steps.length-1].n;
  const shown = Math.min(look.thread.steps.working,steps.length);
  return <div className="working-steps">
    {count>shown && <details className="reply-steps">
      <summary>{count} {count===1?'step':'steps'} so far{shown>0 && ', last '+shown+' shown'}</summary>
      {count>steps.length && <small>Showing the last {steps.length} steps</small>}
      {steps.length>shown && <StepList steps={steps.slice(0,steps.length-shown)}/>}
    </details>}
    {shown>0 && <StepList steps={steps.slice(-shown)}/>}
    <StepWarnings steps={steps}/>
  </div>;
}
