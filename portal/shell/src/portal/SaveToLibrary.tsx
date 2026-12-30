import { useEffect, useState } from 'react';
import type { PortalClient } from './portal-client';
import { newApp } from './library';
import type { LibraryStore } from './library';
import { BuilderPreview } from './BuilderPreview';
import { useBuilderRead } from './builder-read-store';
import { builderApprovalIds, builderOutcome } from './BuilderApprovalCard';
import { portalMessage } from './portal-protocol';
import { commandFailed } from './ReplySteps';
import type { ReplyStep } from './ReplySteps';

/** A user click is required. Agent text can propose this action but cannot save. */
export function SaveToLibrary({ client, store, projectId }: { client: PortalClient; store: LibraryStore; projectId: string }) {
  const [note, setNote] = useState(''), [busy, setBusy] = useState(false);
  const [saved, setSaved] = useState(false);
  useEffect(() => {
    let alive = true;
    const refresh = () => { void store.apps().then(apps => { if (alive) setSaved(apps.some(a => a.project_id === projectId && a.status === 'ready' && a.launch === 'open_result')); }, () => {}); };
    refresh(); window.addEventListener('bob-library-changed', refresh);
    return () => { alive = false; window.removeEventListener('bob-library-changed', refresh); };
  }, [store, projectId]);
  async function save() {
    setBusy(true); setNote('');
    try {
      const result = await client.builderProjectResult(projectId);
      if (result.project_id !== projectId || !/\.html$/i.test(result.path)) throw new Error('This project has no successful HTML result yet.');
      if(store.saveResult) {
        await store.saveResult(projectId);
        setNote('Saved to Library.');
        return;
      }
      const apps = await store.apps();
      const project = (await client.projects()).items.find(p => p.id === projectId);
      const prior = apps.find(a => a.project_id === projectId);
      const app = { ...(prior ?? newApp(project?.name ?? 'Builder result')), project_id: projectId, status: 'ready' as const,
        launch: 'open_result' as const, command: '', folder: '' };
      await store.saveApps(prior ? apps.map(a => a.id === prior.id ? app : a) : [app, ...apps]);
      setSaved(true); window.dispatchEvent(new Event('bob-library-changed'));
      setNote('Saved to Library.');
    } catch (e) { setNote(`Not saved: ${portalMessage(e)}`); }
    finally { setBusy(false); }
  }
  return <span><button disabled={busy || saved || store.canSaveResult?.()===false} onClick={() => void save()}>{saved ? 'Saved to Library' : 'Save to Library'}</button>{note && <p role="status">{note}</p>}</span>;
}

export function BuilderFinishStrip({ client, store, projectId, conversationId, content, scope, refreshKey, stopped, steps = [] }: {
  client: PortalClient; store: LibraryStore; projectId: string; conversationId: string; content: string; stopped?: boolean; scope: string; refreshKey?: string;
  /** What Bob did in this reply, also what needed no card. */
  steps?: ReplyStep[];
}) {
  const read = useBuilderRead(client, conversationId, scope, refreshKey);
  const ids = builderApprovalIds(content, conversationId);
  const rows = ids.map(id=>read.records.get(id));
  const changed = rows.some(row=>row && builderOutcome(row)==='Done' &&
    (row.kind==='write' || row.kind==='edit' || row.summary==='checkpoint_restore'));
  if (read.running) return null;
  if (stopped || rows.some(row=>row?.state==='stopped' || row?.execution_state==='stopped')) {
    // The stop receipt stays with its card, even on a previous reply.
    if (rows.some(row=>row?.state==='stopped' || row?.execution_state==='stopped')) return null;
    if (rows.some(row=>!row || row.state==='pending' || row.execution_state==='unknown' || row.execution_state==='running' || row.execution_state==='failed' || row.result?.status==='unknown'))
      return <p role="status">Stopped. Check the steps to see what changed.</p>;
    const finished = rows.filter(row=>row && builderOutcome(row)==='Done' && ['write','edit','command'].includes(row.kind));
    if (!finished.length) return <p role="status">Stopped. Nothing more was changed.</p>;
    return <p role="status">Stopped after {finished.length===1?'one step was':finished.length+' steps were'} already done.</p>;
  }
  if (!changed || rows.some(row=>!row || builderOutcome(row)!=='Done')) return null;
  if (read.mode?.project_id!==projectId || !/\.html$/i.test(read.mode.result_path ?? '')) {
    // Single receipts already show the filename. Grouped receipts are folded.
    const names = [...new Set(rows.filter(row=>row?.summary!=='checkpoint_restore').map(row=>row?.detail.path).filter(Boolean))];
    return rows.length>1 && names.length ? <p role="status">{names.join(', ')}</p> : null;
  }
  // Bob's records say how the commands ended, a repaired one too. Without that only the steps tell.
  const wrong = rows.some(row=>row?.reply_check) ? rows.some(row=>row?.reply_check==='failed') : commandFailed(steps);
  return <section className="builder-finish" aria-label="Builder task result"><strong role="status">{wrong ? 'A command ended with an error. The steps show which one.' : 'Job done'}</strong>
    <LibraryResult client={client} projectId={projectId} />
    <SaveToLibrary client={client} store={store} projectId={projectId} />
  </section>;
}

export function LibraryResult({ client, projectId }: { client: PortalClient; projectId: string }) {
  const [result, setResult] = useState<{ conversation_id: string; path: string } | null>(null), [error, setError] = useState('');
  async function open() {
    setError('');setResult(null);
    try { const result = await client.builderProjectResult(projectId); if (result.project_id !== projectId || !/\.html$/i.test(result.path)) throw new Error('Invalid project result');setResult(result); }
    catch (e) { setError(portalMessage(e)); }
  }
  return <><button className="primary play" onClick={() => void open()}>Open result</button>
    {result && <BuilderPreview key={`${projectId}:${result.conversation_id}:${result.path}`} client={client} conversationId={result.conversation_id} initialPath={result.path} autoLoad readOnlyPath onWindow={() => setResult(null)} />}
    {error && <p role="alert">{error}</p>}</>;
}
