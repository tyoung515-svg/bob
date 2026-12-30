import { Avatar } from './AgentList';
import { useEffect, useRef, useState } from 'react';
import type { PortalClient } from './portal-client';
import { readableModel } from './model-names';
import { isDefiniteRefusal, portalMessage, toPortalError } from './portal-protocol';
import type { AgentModels as ModelList, AgentModelPair, AgentModelSet, AgentModelClear, Catalog, Hello } from './portal-protocol';

const OPERATIONS = ['agents.models.get', 'agents.models.set', 'agents.models.clear'];
export const AGENT_MODELS_OLDER = 'Update Bob to choose a model for each agent.';
type Mutation = { kind: 'set'; args: AgentModelSet; flight?: Promise<void> } | { kind: 'clear'; args: AgentModelClear; flight?: Promise<void> };
// Keep uncertain requests when the owner leaves and reopens Models. An exact
// replay resolves the receipt; a fresh read alone cannot prove who made a change.
const pendingChanges = new WeakMap<PortalClient, Mutation>();
const refusals = new Set(['invalid_args', 'revision_conflict', 'request_key_used', 'configured_lane_required',
  'owner_required', 'agent_models_unavailable', 'unknown_agent', 'model_unavailable']);
const pairKey = (pair: AgentModelPair) => JSON.stringify([pair.backend, pair.model]);

export function AgentModels({ client, catalog, hello }: { client: PortalClient; catalog: Catalog | null; hello: Hello | null }) {
  const [data, setData] = useState<ModelList | null>(null);
  const [waiting, setWaiting] = useState(''), [saving, setSaving] = useState('');
  const [error, setError] = useState(''), [message, setMessage] = useState('');
  const [pending, setPending] = useState<Mutation | undefined>(() => pendingChanges.get(client));
  const active = useRef(false), running = useRef(false);
  const operations = { ...hello?.operations, ...catalog?.capabilities.operations };
  const known = !!hello || !!catalog;
  const supported = OPERATIONS.every(op => {
    const cap = operations[op];
    return cap?.version === 1 || cap?.contract_versions?.includes(1);
  });

  async function load() {
    const next = await client.agentModels();
    if (active.current) setData(next);
  }
  useEffect(() => {
    active.current = true;
    if (supported) {
      running.current = true; setWaiting('Reading the agents’ models…');
      void (async () => {
        // A request from the previous visit may still be in flight.
        await pendingChanges.get(client)?.flight;
        if (!active.current) return;
        setPending(pendingChanges.get(client));
        await load();
      })().catch(reason => { if (active.current) setError(portalMessage(reason)); })
        .finally(() => { running.current = false; if (active.current) setWaiting(''); });
    }
    return () => { active.current = false; };
  }, [client, supported]);

  useEffect(() => {
    const changed = () => { if (supported) void refresh(); };
    window.addEventListener('bob-model-changed', changed);
    return () => window.removeEventListener('bob-model-changed', changed);
  }, [client, supported]);

  async function refresh() {
    if (running.current) return;
    running.current = true; setWaiting('Reading the agents’ models…'); setError('');
    try { await load(); }
    catch (reason) { if (active.current) { setError(portalMessage(reason)); setData(null); } }
    finally { running.current = false; if (active.current) setWaiting(''); }
  }
  async function send(change: Mutation) {
    if (running.current || change.flight) return;
    running.current = true; pendingChanges.set(client, change);
    setPending(change); setSaving(change.args.agent_id); setError(''); setMessage('');
    const work = (async () => {
      try {
        const next = change.kind === 'set' ? await client.agentModelSet(change.args) : await client.agentModelClear(change.args);
        pendingChanges.delete(client);
        if (active.current) { setData(next); setPending(undefined); setMessage('The model choice was saved. It applies from the agent’s next turn.'); }
      } catch (reason) {
        const failure = toPortalError(reason);
        const definite = refusals.has(failure.code) || isDefiniteRefusal(failure);
        if (definite) pendingChanges.delete(client);
        if (active.current) {
          setError(portalMessage(failure));
          if (definite) setPending(undefined);
          if (failure.code === 'revision_conflict') {
            setMessage('The list changed. The latest agents’ models are shown below. Choose again.');
            try { await load(); }
            catch (readError) { if (active.current) { setData(null); setMessage('The list changed. Read the agents’ models again before choosing.'); setError(portalMessage(failure) + ' ' + portalMessage(readError)); } }
          } else if (!definite) {
            setMessage('The change could not be confirmed. Retry the same change to check its result before choosing another model.');
            try { await load(); }
            catch (readError) { if (active.current) setError(portalMessage(failure) + ' ' + portalMessage(readError)); }
          }
        }
      } finally {
        change.flight = undefined; running.current = false;
        if (active.current) setSaving('');
      }
    })();
    change.flight = work;
    await work;
  }
  function choose(agent_id: string, value: string) {
    if (running.current || pendingChanges.has(client) || !data) return;
    const pair = data.choices.flatMap(provider => (provider.choices ?? []).filter(choice => provider.available && choice.available !== false)
      .map(choice => ({ backend: provider.backend, model: choice.model }))).find(pair => pairKey(pair) === value);
    if (value && !pair) return;
    const args = { agent_id, expected_revision: data.revision, request_key: crypto.randomUUID() };
    void send(pair ? { kind: 'set', args: { ...args, ...pair } } : { kind: 'clear', args });
  }
  const busy = !!waiting || !!saving;
  function modelName(pair: AgentModelPair) {
    const provider = data?.choices.find(row => row.backend === pair.backend);
    const choice = provider?.choices?.find(row => row.model === pair.model);
    const label = choice?.label || pair.model;
    const slug = label.toLowerCase().startsWith(pair.model.toLowerCase()) ? '' : ` (${pair.model})`;
    return `${provider?.provider_label || provider?.label || pair.backend} / ${readableModel(label)}${slug}`;
  }
  return <section className="set-card" aria-label="Agents">
    <h3>Agents</h3>
    {!known ? <p role="status">Reading Bob’s capabilities…</p> : !supported ? <p>{AGENT_MODELS_OLDER}</p> : <>
      <p>A change applies from the agent’s next turn. A reply that is running finishes on the model it started with.</p>
      <p>A conversation’s own model choice still wins over the agent’s choice.</p>
      <p>Manage keys and sign-ins under Settings, Keys and sign-ins.</p>
      <p role="status" aria-live="polite">{waiting || (saving ? 'Saving…' : message)}</p>
      {error && <p role="alert">{error}</p>}
      <ul className="auth-list">{(data?.agents ?? []).map(agent => {
        const chosen = agent.assignment ?? agent.effective;
        const value = agent.assignment ? pairKey(agent.assignment) : '';
        const listed = data!.choices.some(provider => provider.backend === chosen.backend && provider.choices?.some(choice => choice.model === chosen.model));
        return <li key={agent.id} aria-busy={saving === agent.id}>
          <Avatar agent={{key:agent.id,name:agent.label}} size={30}/> <strong>{agent.label}</strong>
          {chosen.backend === null ? <p className="how">No model connected yet</p> : <>
            <p className="how">{modelName(chosen)}</p>
            <p className="how">{agent.source === 'agent' ? 'Chosen for this agent' : 'Uses the default model'}</p>
            {!agent.runnable && agent.reason && <p className="how">{agent.reason}</p>}
          </>}
          <label className="how" htmlFor={`agent-model-${agent.id}`}>Model for {agent.label}</label>
          <select id={`agent-model-${agent.id}`} value={value} disabled={busy || !!pending} onChange={event => choose(agent.id, event.target.value)}>
            <option value="">Use the default model</option>
            {agent.assignment && !listed && <option value={value} disabled>{modelName(agent.assignment)}. {agent.reason || 'This model is not in the current list.'}</option>}
            {data!.choices.map(provider => <optgroup key={provider.backend} label={provider.provider_label || provider.label || provider.backend}>
              {(provider.choices ?? []).map(choice => {
                const unavailable = !provider.available || choice.available === false;
                const reason = choice.reason || provider.reason || provider.unavailable_reason || 'This model is unavailable.';
                return <option key={choice.model} value={pairKey({ backend: provider.backend, model: choice.model })} disabled={unavailable}>
                  {readableModel(choice.label || choice.model)}{unavailable ? `. ${reason}` : ''}
                </option>;
              })}
            </optgroup>)}
          </select>
        </li>;
      })}</ul>
      <div className="row-actions">
        <button type="button" disabled={busy} onClick={() => void refresh()}>Read the agents’ models again</button>
        {pending && <button type="button" disabled={busy} onClick={() => void send(pending)}>Retry the same change</button>}
      </div>
    </>}
  </section>;
}
