'use strict';
const assert = require('node:assert/strict');
const { JSDOM } = require('jsdom');
const dom = new JSDOM('<div id="root"></div>', { url: 'http://localhost' });
for (const k of ['window', 'document', 'HTMLElement', 'Event', 'MouseEvent', 'localStorage']) global[k] = dom.window[k];
global.IS_REACT_ACT_ENVIRONMENT = true;
const React = require('react'), { act } = React, { createRoot } = require('react-dom/client');
const { WorkflowContext, WorkflowRunView } = require('../src/portal/WorkflowViews.tsx');
const { WorkflowStore } = require('../src/portal/workflow-store.ts');
const { createPortalClient } = require('../src/portal/portal-client.ts');
const { ExperienceContext } = require('../src/portal/experience.ts');
const clone = v => JSON.parse(JSON.stringify(v));
const binding = { binding_id: 'b', backend: 'fixture', model: 'Test model', model_identity: 'test', family: 'test', face_ids: ['builder'], tool_capable: true, runnable: true, reasons: [] };
const flags = extra => ({ built: false, reviewed: false, checks_passed: false, joined: false, applied: false, ...extra });
const resource = (extra = {}) => ({ allocated: 10, spent: 2, reserved: 0, unknown: 0, available: 8, returned: 0, ...extra });
const spend = () => ({ calls: resource(), job_attempts: resource(), job_seconds: resource({ spent: 0.5 }), active_seconds: resource({ spent: 1.25 }) });
const stage = (key, ordinal = 0) => ({ key, ordinal, kind: 'foreach', state: 'running', unit_id: null, agent_alias: 'builder', conversation_id: null, request_id: null, actual_models: [binding], input_digest: 'input', output_artifact_id: null, snapshot: null, reason: null });
const child = (id, unit = 'one', extra = {}) => ({
  id, parent: { step: 0, child_id: null }, stage_key: `items/${unit}/${id}`, depth: 1, unit, attempt: 1, agent: 'builder', face: 'builder', model: binding, state: 'succeeded', reason: null,
  spend: { ...spend(), calls: { ...resource(), consumed: 2 } },
  times: { created_at: null, started_at: null, updated_at: null, finished_at: null, expires_at: null, released_at: null },
  workspace_handle: 'PRIVATE_TREE_HANDLE', base_digest: 'PRIVATE_BASE_DIGEST', result_digest: 'PRIVATE_RESULT_DIGEST', output_artifact_id: null, output_digest: null,
  spawn_receipt: {}, terminal_receipt: null, ...extra,
});
const page = (items, next_cursor = null, total = items.length) => ({ items, next_cursor, total, counts: { succeeded: total } });
const history = extra => ({ base_commit: 'PRIVATE_BASE_COMMIT', joined_commit: 'PRIVATE_JOINED_COMMIT', applied_commit: null, units: {}, progress: flags(), joins: [], applies: [], retained_trees: { items: [], total: 0 }, ...extra });
const run = (extra = {}) => {
  const value = {
  id: 'run', name: 'Sample workflow', status: 'running', reason: null, project_id: null, origin_conversation_id: null, revision: 1, event_seq: 1, created_at: '', updated_at: '',
  definition_ref: null, definition_digest: 'definition', grant: { id: 'grant', expires_at: '', active: true },
  budget: { limit: { calls: 20, active_seconds: 120, job_seconds: 60, max_job_attempts: 2 }, consumed_calls: 3, reserved_calls: 1, unknown_calls: 0, active_seconds: 10, job_seconds: 2, job_attempts: 1 },
  stages: [stage('items')], next_stage_cursor: null, needs_you: [], review: { policy: 'any', policy_met: true, violations: [], same_model_choice_required: false },
  report: { digest: 'report', artifact_id: 'artifact', outcome: 'completed', summary: 'The original report still shows.', units: [{ id: 'one', verdict: 'pass', reason: null }], checks: [], caveats: [], assistant_delivery: '' }, ...extra,
  };
  // Like the service, synthetic child pages point at per-item agent stages;
  // the full stage inventory is supplied on every read, even for unloaded children.
  const loaded = Array.isArray(value.children?.items) ? value.children.items : [];
  const inventory = [...new Map([...(extra.allChildren ?? []), ...loaded].map(c => [c.id, c])).values()];
  delete value.allChildren;
  for (const c of inventory) {
    if (value.stages.some(s => s.key === c.stage_key)) continue;
    const parent = value.stages.find(s => s.kind === 'foreach' && c.stage_key.startsWith(s.key + '/'));
    if (!parent) continue;
    value.stages.push({ ...stage(c.stage_key, value.stages.length), kind: 'agent', foreach_parent: parent.key, unit_id: c.unit,
      child_id: c.id, child_attempt: c.attempt, agent_alias: c.agent, actual_models: [c.model ?? binding], state: c.state, reason: c.reason });
  }
  return value;
};
let root, store, calls, serverRun, replies, pending, fullPending, opened;
const flush = async (fn = () => {}) => act(async () => { await fn(); await Promise.resolve(); });
const button = prefix => [...document.querySelectorAll('button')].find(b => b.textContent.startsWith(prefix));
const click = async prefix => { assert.ok(button(prefix), prefix); await flush(() => button(prefix).click()); };
const text = () => document.getElementById('root').textContent;
// Text outside Details, including simple-mode content, for identifier leakage checks.
function publicText() { const node = document.getElementById('root').cloneNode(true); for (const d of node.querySelectorAll('details')) if (d.querySelector('summary')?.textContent === 'Details') d.remove(); return node.textContent; }
const allAgentRows = () => [...document.querySelectorAll('.workflow-child-agents > li[data-kind="agent"]')];
const agentRows = () => allAgentRows().filter(n => n.textContent.includes('Model calls:'));
const progressLines = () => [...document.querySelectorAll('.workflow-item-progress')].map(p => p.textContent);
async function mount(value, experience = 'pro', View = WorkflowRunView, Context = WorkflowContext) {
  calls = []; replies = {}; pending = null; fullPending = null; opened = []; serverRun = clone(value);
  const client = createPortalClient(async (cmd, args) => {
    calls.push({ cmd, args: clone(args) });
    if (cmd === 'portal_workflow_watch_v1') return { watching: args.watch };
    if (cmd === 'portal_workflow_run_v1') {
      if (args.child_cursor) {
        if (pending) return pending;
        if (replies[args.child_cursor] instanceof Error) throw replies[args.child_cursor];
        return { run: { ...clone(serverRun), children: clone(replies[args.child_cursor]) } };
      }
      if (fullPending) { const held = fullPending; fullPending = null; return held; }
      return { run: clone(serverRun) };
    }
    throw Error('Unexpected AU17 command ' + cmd);
  });
  store = new WorkflowStore(client, 'au17'); store.putRun(clone(value));
  root = createRoot(document.getElementById('root'));
  const context = { store, catalog: null, onOpen: id => opened.push(id), onFresh: () => {}, pc: () => null };
  await flush(() => root.render(React.createElement(ExperienceContext.Provider, { value: experience }, React.createElement(Context.Provider, { value: context }, React.createElement(View, { id: value.id })))));
}
async function unmount() { if (root) { await flush(() => root.unmount()); root = null; store.dispose(); } }
async function refresh(value) { serverRun = clone(value); await flush(() => store.readRun(value.id)); }
const childReads = () => calls.filter(c => c.cmd === 'portal_workflow_run_v1' && c.args.child_cursor);
const warning = 'The agent details could not be read.';

(async () => {
  // Captured from the pre-AU17 WorkflowRunView, for this exact fixture in both experiences.
  const before = require('./au17-before-text.json');
  for (const experience of ['pro', 'simple']) {
    const expected = before[experience]
      .replace('Last reported usage: 3 of 20 model calls used; 1 reserved and 0 with unknown usage. 10 of 120 active seconds used. 2 of 60 check seconds used.',
        '3 of 20 model calls (1 reserved) · 10 s of 2 min of work time · 2 s of 1 min of check time')
      .replace('Builder using Test model.', '')
      // Keep the complete legacy records, now presented as labelled fields.
      .replace(/\{\n[\s\S]*?\n\}/g, raw => require('../src/portal/portal-protocol.ts').recordText(JSON.parse(raw)));
    await mount(run(), experience); assert.equal(text(), expected, 'legacy run preserves its structure with AU18 wording');
    assert.equal(agentRows().length, 0); assert.doesNotMatch(publicText(), /0 agents|agent details|not yet/); await unmount();
  }
  console.log('AU17 legacy text parity: PASS (pro and simple)');

  const children = [
    child('build-one', 'one', { progress: flags({ built: true }), reason: 'owner_stopped' }),
    child('review-one', 'one', { agent: 'reviewer', face: 'reviewer', progress: flags({ reviewed: true }), state: 'waiting' }),
    child('fix-one', 'one', { agent: 'fixer', face: 'fixer', attempt: '2', progress: flags({ checks_passed: true }), state: 'brand_new_state' }),
    child('build-two', 'two', { progress: flags({ built: true, reviewed: true, checks_passed: true, joined: true, applied: true }) }),
  ];
  await mount(run({ children: page(children), spend: spend() }));
  assert.deepEqual(progressLines(), [
    'Item one: built; reviewed; checks passed; joined: not yet; applied: not yet.',
    'Item two: built; reviewed; checks passed; joined; applied.',
  ]);
  assert.equal(agentRows().length, 4); assert.match(agentRows()[0].textContent, /Builder using Test model\. Finished successfully\.You stopped the run\./);
  assert.match(agentRows()[1].textContent, /Reviewer using Test model\. Waiting for your response\./);
  assert.match(agentRows()[2].textContent, /Fixer using Test model\. brand new state\. Attempt 2\./);
  assert.ok(agentRows().every(n => n.textContent.includes('Model calls: 2 used of 10 given.')));
  assert.doesNotMatch(agentRows()[0].textContent, /attempt 1/);
  assert.match(publicText(), /4 agents started · 2 model calls used\./);
  assert.doesNotMatch(publicText(), /PRIVATE_/); assert.equal(childReads().length, 0); await unmount();
  console.log('AU17 stage/item/agent order, states, progress, usage and totals: PASS');

  await mount(run({ stages: [stage('first', 0), stage('second', 1)], children: page([
    child('second-a', 'two', { stage_key: 'second/two/build' }), child('first-a', 'one', { stage_key: 'first/one/build' }),
    child('second-b', 'one', { stage_key: 'second/one/review', agent: 'reviewer', face: 'reviewer' }),
    child('second-c', 'two', { stage_key: 'second/two/fix', agent: 'fixer', face: 'fixer' }),
  ]) }));
  const stages = [...document.querySelectorAll('.workflow-run > ol > li')];
  assert.equal(stages[0].querySelectorAll('.workflow-child-agents > li').length, 1);
  const secondUnits = [...stages[1].querySelectorAll('.workflow-agent-items > li')];
  assert.match(secondUnits[0].querySelector('.workflow-item-state').textContent, /^Item two:/);
  assert.match(secondUnits[1].querySelector('.workflow-item-state').textContent, /^Item one:/);
  assert.match(secondUnits[0].querySelectorAll('.workflow-child-agents > li')[1].textContent, /Fixer using/);
  await unmount();
  console.log('AU17 multiple stages and service item order: PASS');

  await mount(run({ stages: [stage('items'), { ...stage('writer', 1), kind: 'agent', agent_alias: 'custom_writer' }],
    children: page([child('custom', 'one', { agent: 'custom_writer', face: 'builder' })]) }));
  assert.match(agentRows()[0].textContent, /^custom writer using Test model/);
  assert.match(document.querySelector('.workflow-run > ol > li[data-stage-key="writer"] > p').textContent, /^custom writer using Test model/); await unmount();

  const omitted = { dependency: { count: '9007199254740993', paths: ['node_modules'] }, credential: { count: 1, paths: ['.env'] }, link: { count: 2, paths: [] }, not_permitted: { count: 1, paths: ['restricted.txt'] }, too_large: { count: 2, paths: ['large.bin'] } };
  await mount(run({ children: page([child('omitted', 'one', { left_out: omitted })]) }));
  assert.match(publicText(), /Not in this agent's copy of the project: 9007199254740993 dependency or cache folders, 1 file that looks like a credential, 2 links, 1 file Bob may not read here, 2 files over the size limit\./);
  const disclosure = [...document.querySelectorAll('details')].find(d => d.querySelector('summary').textContent === "Paths not in this agent's copy");
  assert.equal(disclosure.open, false); assert.match(disclosure.textContent, /and 9007199254740992 more/); assert.match(disclosure.textContent, /and 2 more/); assert.match(disclosure.textContent, /and 1 more/);
  for (const path of ['node_modules', '.env', 'restricted.txt', 'large.bin']) assert.ok(disclosure.textContent.includes(path));
  assert.equal(document.querySelectorAll('script').length, 0); await unmount();
  console.log('AU17 omissions, bounded paths and lossless large counts: PASS');

  for (const [h, expected] of [
    [history(), 'The run’s result has not been applied to the project folder.'],
    [history({ applied_commit: 'PRIVATE_APPLIED_COMMIT', progress: flags({ applied: true }), applies: [{ paths: ['done.txt'], paths_total: 1, state: 'applied', recovery: null }] }), 'The run’s result was applied to the project folder.'],
    [history({ workspace_changed: { paths: ['outside.txt'], total: 3 } }), "The project changed outside this run. Nothing was applied; the run's result is kept."],
    [history({ joins: [{ unit: 'items/two', state: 'conflict', paths: ['same.txt'], paths_total: 2 }] }), 'Two agents changed the same files. Neither change was applied to the project.'],
  ]) {
    await mount(run({ history: h })); assert.ok(publicText().includes(expected)); assert.ok(publicText().includes('The original report still shows.'));
    assert.doesNotMatch(publicText(), /PRIVATE_/);
    if (h.workspace_changed) { const d = [...document.querySelectorAll('details')].find(d => d.querySelector('summary').textContent === 'Paths changed outside this run'); assert.equal(d.open, false); assert.match(d.textContent, /outside.txtand 2 more/); }
    if (h.joins.length) { assert.match(publicText(), /Item items\/two\./); assert.match(publicText(), /same.txtand 1 more/); }
    await unmount();
  }
  // Real SW4 stage keys carry foreach_parent; history supersedes stale attempt progress.
  const realStage = { ...stage('items/one/build', 1), kind: 'agent', foreach_parent: 'items', unit_id: 'one' };
  await mount(run({ stages: [stage('items'), realStage], children: page([child('real', 'one', { stage_key: realStage.key, progress: flags({ applied: true }) })]), history: history({ units: { 'items/one': { start: 'PRIVATE_START', head: 'PRIVATE_HEAD', progress: flags({ built: true, reviewed: true }) } } }) }));
  assert.deepEqual(progressLines(), ['Item one: built; reviewed; checks passed: not yet; joined: not yet; applied: not yet.']); await unmount();
  console.log('AU17 history applied/not applied, outside changes, conflict and authoritative item progress: PASS');

  const pagedRun = extra => run({ ...extra, allChildren: [child('a'), child('b', 'two'), child('c', 'three'), child('d', 'four'), ...(extra.children?.items ?? [])] });
  await mount(pagedRun({ children: page([child('a')], 'a', '3') }));
  assert.ok(button('Show more agents (1 of 3 shown)')); assert.equal(childReads().length, 0);
  replies.a = page([child('a'), child('b', 'two')], 'b', 3);
  await click('Show more agents'); assert.equal(agentRows().length, 2);
  assert.deepEqual(childReads()[0].args, { contract_version: 1, run_id: 'run', child_cursor: 'a', child_limit: 50 });
  assert.ok(button('Show more agents (2 of 3 shown)'));
  await refresh(pagedRun({ revision: 2, children: page([child('a', 'one', { state: 'paused' })], 'a', 3) }));
  assert.equal(agentRows().length, 2, 'requested page stays through first-page readback'); assert.match(agentRows()[0].textContent, /Paused\./);
  assert.equal(childReads().length, 1, 'refresh never fetches extra child pages');
  replies.b = page([child('b', 'two'), child('c', 'three')], null, 3);
  await click('Show more agents'); assert.equal(agentRows().length, 3); assert.equal(button('Show more agents'), undefined);
  await refresh(pagedRun({ revision: 3, children: page([child('a')], 'a', 3) })); assert.equal(agentRows().length, 3); assert.equal(button('Show more agents'), undefined);
  // A live run can append after an explicitly requested last page.
  await refresh(pagedRun({ revision: 4, children: page([child('a')], 'a', 4) })); assert.ok(button('Show more agents (3 of 4 shown)'));
  replies.c = page([child('d', 'four')], null, 4); await click('Show more agents'); assert.equal(childReads().at(-1).args.child_cursor, 'c'); assert.equal(agentRows().length, 4);
  await unmount();
  await mount(pagedRun({ children: page([child('a')], 'a', 3) })); assert.equal(agentRows().length, 1, 'pages expire when leaving the view'); await unmount();
  console.log('AU17 requested paging, exact cursor request, deduplication, refresh, live append and leaving: PASS');

  await mount(pagedRun({ children: page([child('a')], 'a', 2) }));
  replies.a = page([child('b', 'two')], 'b', 3); await click('Show more agents');
  assert.ok(button('Show more agents (2 of 3 shown)'), 'newer page total is displayed even before a first-page refresh'); await unmount();

  await mount(pagedRun({ children: page([child('a')], 'a', 2) }));
  let resolve; pending = new Promise(r => { resolve = r; });
  await click('Show more agents'); assert.ok(button('Show more agents').disabled); assert.equal(childReads().length, 1);
  await unmount(); await mount(pagedRun({ id: 'other', children: page([child('other')]) }));
  await flush(() => resolve({ run: pagedRun({ children: page([child('stale')]) }) }));
  assert.equal(agentRows().length, 1); assert.doesNotMatch(publicText(), /agent details/); await unmount();
  await mount(pagedRun({ children: page([child('a')], 'a', 2) })); replies.a = { items: 'wrong' };
  await click('Show more agents'); assert.ok(publicText().includes(warning)); assert.equal(agentRows().length, 1); assert.ok(button('Show more agents'));
  replies.a = page([child('b', 'two')], null, 2); await click('Show more agents'); assert.equal(agentRows().length, 2); assert.ok(!publicText().includes(warning)); await unmount();
  await mount(pagedRun({ children: page([child('a')], 'a', 2) })); replies.a = page([child('a')], 'a', 2);
  await click('Show more agents'); assert.ok(publicText().includes(warning)); assert.equal(childReads().length, 1); await unmount();
  console.log('AU17 pending/unmounted requests, malformed/repeated pages and retry: PASS');

  await mount(run({ children: page(children) }), 'simple'); assert.equal(progressLines().length, 2);
  const disclosures = [...document.querySelectorAll('details')].filter(d => d.querySelector('summary').textContent.startsWith('Agents for item'));
  assert.equal(disclosures.length, 2); assert.ok(disclosures.every(d => !d.open)); assert.ok(agentRows().every(n => n.closest('details')));
  await flush(() => disclosures[0].querySelector('summary').click()); assert.equal(disclosures[0].open, true);
  assert.equal(button('Stop run').textContent, 'Stop run'); assert.equal(button('Stop agent'), undefined); await unmount();
  console.log('AU17 simple experience and run-only controls: PASS');

  for (const extra of [
    { children: null }, { children: [] }, { children: { items: 'wrong' } },
    { children: page([child('bad', 'one', { model: null })]) },
    { children: page([child('bad', 'one', { progress: { built: 'yes' } })]) },
    { children: page([child('bad', 'one', { left_out: { link: { count: {}, paths: [] } } })]) },
    { children: { ...page([]), total: Number.MAX_SAFE_INTEGER + 1 } },
    { history: { workspace_changed: [] } }, { spend: { calls: { spent: {} } } },
    { children: [], spend: [], history: [] },
  ]) {
    await mount(run(extra)); assert.equal(publicText().split(warning).length - 1, 1); assert.match(publicText(), /Stage 1: Work on each planned item\./); assert.match(publicText(), /The original report still shows\./); await unmount();
  }
  await mount(run({ history: null, children: page([child('unknown', 'one', { state: 'not_seen_before' })]) }));
  assert.match(agentRows()[0].textContent, /not seen before\./); assert.ok(!publicText().includes(warning)); await unmount();
  console.log('AU17 malformed optional members and unknown state: PASS');

  // Existing stage paging still uses its own cursor, with no automatic child paging.
  const clientCalls = [];
  const pagingStore = new WorkflowStore({ workflowRun: async (...args) => { clientCalls.push(args); return { run: run({ stages: [stage(args[1] ? 'second' : 'first', args[1] ? 1 : 0)], next_stage_cursor: args[1] ? null : 'first' }) }; }, workflowWatch: async () => {} }, 'stage-pages');
  await pagingStore.readRun('run', false, undefined, 20);
  assert.deepEqual(clientCalls, [['run', undefined, undefined, 20], ['run', 'first', undefined, 20]]); assert.equal(pagingStore.runs.get('run').stages.length, 2); pagingStore.dispose();
  console.log('AU17 store stage paging and optional child limit forwarding: PASS');

  await mount(run()); serverRun = run({ revision: 2, event_seq: 2, children: page([child('live')]) });
  await flush(() => store.observe('workflow_event', { run_id: 'run', seq: 2, revision: 2, at: '', kind: 'child_spawn', payload: { child_id: 'live', receipt: {} } }));
  assert.equal(agentRows().length, 1, 'a newly spawned agent appears before the run ends');
  serverRun = run({ revision: 3, event_seq: 3, children: page([child('live', 'one', { state: 'running' })]) });
  await flush(() => store.observe('workflow_event', { run_id: 'run', seq: 3, revision: 3, at: '', kind: 'stage_state', payload: { stage: serverRun.stages.find(s => s.child_id === 'live') } }));
  assert.match(agentRows()[0].textContent, /Work is in progress\./);
  assert.equal(calls.filter(c => c.cmd === 'portal_workflow_run_v1').length, 1); assert.equal(childReads().length, 0); await unmount();
  console.log('AU17 live spawn and immediate stage display without child-page prefetch: PASS');

  const real = require('./au17-real-run-read.json');
  const numbered = () => [...document.querySelectorAll('.workflow-run > ol > li')];
  const itemRows = () => [...document.querySelectorAll('.workflow-agent-items > li')];
  const accounted = () => [...document.querySelectorAll('[data-stage-key]')].map(n => n.dataset.stageKey);
  const fullReads = () => calls.filter(c => c.cmd === 'portal_workflow_run_v1' && !c.args.child_cursor);
  await mount(real.run);
  assert.deepEqual(numbered().map(n => n.dataset.stageKey), ['board', 'units', 'owner', 'report']);
  assert.deepEqual(itemRows().map(n => n.querySelector('p').textContent), ['Item one: Accepted.', 'Item two: Accepted.']);
  assert.deepEqual(accounted().sort(), real.run.stages.map(s => s.key).sort());
  for (const [i, unit] of ['one', 'two'].entries()) {
    assert.deepEqual([...itemRows()[i].querySelectorAll('[data-stage-key]')].map(n => n.dataset.stageKey),
      ['work', 'work/build', 'work/review-0', 'work/fix-1', 'work/review-1', 'work/checks-1'].map(k => `units/${unit}/${k}`));
    assert.equal(itemRows()[i].querySelectorAll('[data-kind="agent"]').length, 4);
    assert.equal(itemRows()[i].querySelectorAll('[data-kind="check"]').length, 1);
    assert.deepEqual([...itemRows()[i].querySelectorAll('.workflow-child-agents > li')].map(n => n.textContent), [
      'Build, review and fix. Finished successfully.',
      `Builder using frozen-0. Finished successfully.Open in AgentsModel calls: 2 used of ${i ? 1993 : 1999} given.`,
      `Reviewer using frozen-0. Finished successfully.Open in AgentsModel calls: 1 used of ${i ? 1991 : 1997} given.`,
      `Builder using frozen-0. Finished successfully.Open in AgentsModel calls: 2 used of ${i ? 1990 : 1996} given.`,
      `Reviewer using frozen-0. Finished successfully.Open in AgentsModel calls: 1 used of ${i ? 1988 : 1994} given.`,
      'Run checks. Finished successfully.',
    ], 'the exact words for each item, agent, calls and checks occur once');
  }
  assert.equal(allAgentRows().length, 8); assert.equal(agentRows().length, 8);
  assert.doesNotMatch(publicText(), /not yet|could not be read/);
  const openButtons = [...document.querySelectorAll('.workflow-run > ol button')];
  assert.equal(openButtons.length, real.run.stages.filter(s => s.kind === 'agent' && s.conversation_id).length);
  for (const b of openButtons) await flush(() => b.click());
  assert.deepEqual(opened, [real.run.stages[0].conversation_id, ...real.run.stages.filter(s => s.key.startsWith('units/') && s.kind === 'agent').map(s => s.conversation_id)]);
  if (process.env.AU17_RENDERED_TEXT_PATH) {
    const visible = document.querySelector('.workflow-run').cloneNode(true);
    for (const d of visible.querySelectorAll('details')) d.replaceChildren(d.querySelector('summary').cloneNode(true));
    for (const n of [...visible.querySelectorAll('h3,h4,p,li,details,button,.preview-tag')]) { n.prepend('\n'); n.append('\n'); }
    require('fs').writeFileSync(process.env.AU17_RENDERED_TEXT_PATH, visible.textContent.replace(/\n\s*\n/g, '\n').trim() + '\n');
  }
  await unmount();
  console.log('AU17-FIX real read: four stages, ordered item work exactly once, no invented progress, all conversation buttons: PASS');

  const future = clone(real.run);
  future.history = history({ applied_commit: 'PRIVATE_APPLIED', progress: flags({ built: true, reviewed: true, checks_passed: true, joined: true, applied: true }),
    units: Object.fromEntries(['one', 'two'].map(unit => [`units/${unit}`, { start: 'PRIVATE_START', head: 'PRIVATE_HEAD', progress: flags({ built: true, reviewed: true, checks_passed: true, joined: true, applied: true }) }])) });
  for (const c of future.children.items) { c.progress = flags({ built: true, reviewed: true, checks_passed: true, joined: true, applied: true }); c.left_out = { dependency: { count: 2, paths: ['node_modules'] }, credential: { count: 1, paths: ['.env'] }, link: { count: 0, paths: [] }, not_permitted: { count: 0, paths: [] }, too_large: { count: 0, paths: [] } }; }
  await mount(future);
  assert.deepEqual(progressLines(), ['one', 'two'].map(unit => `Item ${unit}: built; reviewed; checks passed; joined; applied.`));
  assert.equal(publicText().split("Not in this agent's copy of the project: 2 dependency or cache folders, 1 file that looks like a credential.").length - 1, 8);
  assert.match(publicText(), /The run’s result was applied to the project folder\./); assert.doesNotMatch(publicText(), /PRIVATE_/); await unmount();
  // History alone supplies progress even when none of the child's progress records arrived.
  for (const c of future.children.items) delete c.progress;
  await mount(future); assert.equal(progressLines().length, 2); await unmount();
  console.log('AU17-FIX real read with SW4 progress, omissions, applied history and history-only progress: PASS');

  await mount(real.page);
  assert.equal(accounted().length, 16); assert.equal(allAgentRows().length, 8); assert.equal(agentRows().length, 2);
  assert.equal(fullReads().length, 0); assert.ok(button('Show more agents (2 of 8 shown)'));
  for (const n of allAgentRows()) {
    const s = real.page.stages.find(s => s.key === n.dataset.stageKey);
    assert.ok(n.textContent.includes(`${s.agent_alias === 'builder' ? 'Builder' : 'Reviewer'} using frozen-0. Finished successfully.`));
    assert.equal(n.querySelectorAll('button').length, 1);
    assert.equal(n.textContent.includes('Model calls:'), real.page.children.items.some(c => c.stage_key === s.key));
  }
  replies[real.page.children.next_cursor] = page(real.run.children.items.slice(2), null, 8);
  await click('Show more agents'); assert.equal(agentRows().length, 8); assert.equal(accounted().length, 16); assert.equal(button('Show more agents'), undefined);
  assert.equal(childReads().length, 1); assert.equal(childReads()[0].args.child_cursor, real.page.children.next_cursor); await unmount();
  console.log('AU17-FIX real page: every stage visible before paging, loaded calls only, requested completion: PASS');

  const odd = clone(real.run);
  odd.stages.push({ ...clone(odd.stages[5]), key: 'unplaceable/build', foreach_parent: 'missing', unit_id: 'lost', ordinal: 16, child_id: 'unloaded', conversation_id: null });
  await mount(odd); assert.equal(numbered().length, 5); assert.equal(numbered().at(-1).dataset.stageKey, 'unplaceable/build'); assert.equal(accounted().length, 17); await unmount();
  const fallback = clone(real.page);
  for (const s of fallback.stages.filter(s => s.key.startsWith('units/'))) { delete s.foreach_parent; delete s.unit_id; }
  fallback.stages.find(s => s.key === 'units').output.items.reverse();
  await mount(fallback); assert.equal(numbered().length, 4); assert.equal(accounted().length, 16); assert.match(itemRows()[0].querySelector('p').textContent, /^Item two:/); await unmount();
  const reasoned = clone(real.page); reasoned.stages.find(s => s.key === 'units').output.items[0] = { id: 'one', state: 'blocked', reason: 'unit_blocked' };
  await mount(reasoned); assert.match(itemRows()[0].textContent, /^Item one: Blocked\.A planned item could not be finished\./); assert.equal(progressLines().length, 0); await unmount();
  console.log('AU17-FIX unplaceable fallback, key-only placement, service item order and item reason: PASS');

  const messaging = clone(real.page); messaging.status = 'running';
  await mount(messaging);
  const options = [...document.querySelectorAll('select[aria-label="Workflow message stage"] option')];
  assert.equal(options.length, 16); assert.equal(options.find(o => o.value === 'units/one/work/build').textContent, 'Item one: Builder, first build');
  assert.equal(options.find(o => o.value === 'units/one/work/fix-1').textContent, 'Item one: Builder, fix 1');
  assert.equal(options.find(o => o.value === 'units/two/work/review-1').textContent, 'Item two: Reviewer, review 1');
  assert.equal(options.find(o => o.value === 'owner').textContent, 'Stage 3: Your review'); await unmount();
  await mount(real.page, 'simple'); assert.equal(itemRows().length, 2); assert.ok(allAgentRows().every(n => n.closest('details') && !n.closest('details').open)); await unmount();
  console.log('AU17-FIX message choices name every stage and simple experience keeps work in disclosures: PASS');

  const tolerant = clone(real.run);
  tolerant.children.items[0].future_member = { anything: true };
  for (const c of tolerant.children.items) {
    for (const k of ['unit', 'state', 'parent', 'depth', 'face', 'times', 'spawn_receipt', 'terminal_receipt', 'workspace_handle', 'base_digest', 'result_digest', 'output_artifact_id', 'output_digest']) delete c[k];
    c.model = { model: c.model.model };
    c.spend = { calls: { consumed: c.spend.calls.consumed, allocated: c.spend.calls.allocated } };
  }
  delete tolerant.children.counts;
  tolerant.spend = { calls: { allocated: 2000, spent: 13, returned: 0 } };
  await mount(tolerant); assert.equal(agentRows().length, 8); assert.doesNotMatch(publicText(), /could not be read/); await unmount();
  console.log('AU17-FIX unknown child members and absent unused members still render: PASS');

  // Own clock: deterministic leading/trailing throttling, no wall-clock waits.
  const native = { now: Date.now, setTimeout: global.setTimeout, clearTimeout: global.clearTimeout };
  let now = 0, nextTimer = 0; const timers = new Map();
  Date.now = () => now;
  global.setTimeout = (fn, ms) => { const id = ++nextTimer; timers.set(id, { fn, at: now + ms }); return id; };
  global.clearTimeout = id => timers.delete(id);
  const tick = async ms => {
    const end = now + ms;
    while (true) {
      const next = [...timers].filter(([,t]) => t.at <= end).sort((a,b) => a[1].at - b[1].at)[0];
      if (!next) break; now = next[1].at; timers.delete(next[0]); await flush(next[1].fn);
    }
    now = end;
  };
  try {
    await mount(messaging);
    let seq = Number(messaging.event_seq);
    for (let i = 0; i < 20; i++) {
      serverRun = clone(messaging); serverRun.revision = ++seq; serverRun.event_seq = seq;
      serverRun.children.items[0].spend.calls.consumed = i + 1;
      const changed = serverRun.stages.find(s => s.child_id === serverRun.children.items[0].id);
      changed.state = i === 19 ? 'last_reported_state' : 'running';
      await flush(() => store.observe('workflow_event', { run_id: messaging.id, seq, revision: seq, at: '', kind: 'stage_state', payload: { stage: changed } }));
      if (i < 19) await tick(200);
    }
    assert.equal(fullReads().length, 1); assert.match(publicText(), /last reported state\./);
    await tick(1200); assert.equal(fullReads().length, 2); assert.match(agentRows()[0].textContent, /Model calls: 20 used/);
    await tick(15000); assert.equal(fullReads().length, 2, 'no polling loop follows the last event');
    // Another stage event schedules a trailing read, but terminal readback cancels it.
    serverRun.revision = ++seq; serverRun.event_seq = seq;
    await flush(() => store.observe('workflow_event', { run_id: messaging.id, seq, revision: seq, at: '', kind: 'stage_state', payload: { stage: serverRun.stages[5] } }));
    assert.equal(fullReads().length, 3);
    serverRun.revision = ++seq; serverRun.event_seq = seq;
    await flush(() => store.observe('workflow_event', { run_id: messaging.id, seq, revision: seq, at: '', kind: 'stage_state', payload: { stage: serverRun.stages[5] } }));
    serverRun.status = 'completed'; serverRun.revision = ++seq; serverRun.event_seq = seq;
    await flush(() => store.observe('workflow_event', { run_id: messaging.id, seq, revision: seq, at: '', kind: 'run_state', payload: { status: 'completed' } }));
    assert.equal(fullReads().length, 4, 'terminal readback is immediate despite the throttle');
    await tick(5000); assert.equal(fullReads().length, 4, 'terminal readback consumes the queued trailing read');
    await flush(() => store.readRun(messaging.id, true)); assert.equal(fullReads().length, 5, 'reconnect remains immediate');
    await unmount(); assert.equal(timers.size, 0);

    await mount(messaging); seq = Number(messaging.event_seq);
    for (let i = 0; i < 30; i++) {
      serverRun.revision = ++seq; serverRun.event_seq = seq;
      await flush(() => store.observe('workflow_event', { run_id: messaging.id, seq, revision: seq, at: '', kind: 'stage_state', payload: { stage: serverRun.stages[5] } }));
      if (i < 29) await tick(500);
    }
    assert.equal(fullReads().length, 3, 'ongoing events read at 0, 5 and 10 seconds');
    await tick(500); assert.equal(fullReads().length, 4, 'last event has one trailing read at 15 seconds');
    await unmount();

    await mount(messaging); seq = Number(messaging.event_seq);
    let finishSlow;
    fullPending = new Promise(resolve => { finishSlow = resolve; });
    serverRun.revision = ++seq; serverRun.event_seq = seq; const earlier = clone(serverRun);
    await flush(() => store.observe('workflow_event', { run_id: messaging.id, seq, revision: seq, at: '', kind: 'stage_state', payload: { stage: serverRun.stages[5] } }));
    serverRun.revision = ++seq; serverRun.event_seq = seq; serverRun.children.items[0].spend.calls.consumed = 99;
    await flush(() => store.observe('workflow_event', { run_id: messaging.id, seq, revision: seq, at: '', kind: 'stage_state', payload: { stage: serverRun.stages[5] } }));
    await tick(5000); assert.equal(fullReads().length, 1, 'a trailing read waits for the slow request');
    await flush(() => finishSlow({ run: earlier })); assert.equal(fullReads().length, 2);
    assert.match(agentRows()[0].textContent, /Model calls: 99 used/); await unmount();

    await mount(messaging); seq = Number(messaging.event_seq);
    fullPending = new Promise(resolve => { finishSlow = resolve; });
    serverRun.revision = ++seq; serverRun.event_seq = seq; const beforeTerminal = clone(serverRun);
    await flush(() => store.observe('workflow_event', { run_id: messaging.id, seq, revision: seq, at: '', kind: 'stage_state', payload: { stage: serverRun.stages[5] } }));
    serverRun.revision = ++seq; serverRun.event_seq = seq; serverRun.status = 'completed'; serverRun.children.items[0].spend.calls.consumed = 77;
    await flush(() => store.observe('workflow_event', { run_id: messaging.id, seq, revision: seq, at: '', kind: 'run_state', payload: { status: 'completed' } }));
    assert.equal(fullReads().length, 2, 'terminal event starts a fresh immediate read while an older read is pending');
    await flush(() => finishSlow({ run: beforeTerminal })); assert.equal(store.runs.get(messaging.id).status, 'completed');
    assert.match(agentRows()[0].textContent, /Model calls: 77 used/); await unmount();

    await mount(messaging);
    fullPending = new Promise(resolve => { finishSlow = resolve; });
    let heldRead;
    await flush(() => { heldRead = store.readRun(messaging.id); });
    await flush(() => store.readRun(messaging.id, true)); assert.equal(fullReads().length, 2, 'reconnect starts a fresh read despite an older pending request');
    await flush(() => finishSlow({ run: clone(messaging) })); await heldRead; await unmount(); assert.equal(timers.size, 0);
  } finally { Date.now = native.now; global.setTimeout = native.setTimeout; global.clearTimeout = native.clearTimeout; }
  console.log('AU17-FIX twenty events, five-second bound, trailing current state, no polling, immediate terminal/reconnect and timer cleanup: PASS');
  console.log('AU17-FIX sustained events, slow-read trailing update, pending terminal/reconnect and stale response protection: PASS');
})().catch(error => { console.error(error); process.exitCode = 1; }).finally(async () => { await unmount(); dom.window.close(); });
