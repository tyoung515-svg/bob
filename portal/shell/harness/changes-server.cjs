'use strict';
// A made-up server that answers after the record of changes, from fixtures/changes-sample.json. Used by the test and by the pictures.
// One function without anything from outside, so that it can also run inside a page.
function changesServer(sample, conversation) {
  const copy = value => JSON.parse(JSON.stringify(value));
  const list = copy(sample.list), records = copy(sample.records), refuse = (code, detail) => { throw JSON.stringify({ code, detail, hint: '' }); };
  list.conversation_id = conversation;
  for (const row of Object.values(records)) row.conversation_id = conversation;
  const server = { list, records, asked: [], pressed: [], next: null, old: false, before: {}, start: { conversation_id: 'new-chats', mode: 'approve', revision: 1 } };
  const words = (n, one = 'file') => n + ' ' + one + (n === 1 ? '' : 's');
  function settle(id) {
    const row = list.replies.find(r => r.id === id), all = records['change-' + id].replies[0], undone = all.files.filter(f => f.state === 'undone').length;
    const state = !undone ? 'changed' : undone === all.files.length ? 'undone' : 'partly_undone';
    for (const r of [row, all]) {
      r.state = state;
      r.line = words(r.count) + ' changed' + (state === 'undone' ? ', taken back' : state === 'partly_undone' ? ', ' + undone + ' taken back' : '');
      r.undo = state === 'undone' ? null : 'undo-' + id; r.back = undone ? 'back-' + id : null;
    }
    for (const file of row.files) Object.assign(file, { state: all.files[file.n].state, text: all.files[file.n].text });
    list.revision = 'r' + (server.pressed.length + 1);
  }
  server.get = id => {
    server.asked.push(id);
    if (server.old) refuse('gateway_http_404', 'approval_not_found');
    if (id === 'changes-' + conversation) return copy(list);
    if (records[id]) return copy(records[id]);
    if (sample.lines[id]) return copy(sample.lines[id]);
    if (server.before[id]) return { schema_version: 1, kind: 'before', conversation_id: conversation, id, display: { title: 'Go back', lines: [], scope: '' }, ...server.before[id] };
    return refuse('gateway_http_404', 'approval_not_found');
  };
  server.approve = (id, decision, key) => {
    server.pressed.push([id, decision, key]);
    const said = (execution_state, status, detail, files = [], error) => ({ approval_id: id, state: 'allowed', result_ref: 'x', execution_state, result: { status, detail, files, ...(error ? { error: { code: error } } : {}) } });
    if (server.next) { const next = server.next; server.next = null; if (typeof next === 'string') refuse(next, ''); return copy(next); }
    if (id.startsWith('before-')) return said('completed', 'completed', 'Everything is as it was before this reply.');
    const [, kind, reply, one] = /^(undo|back)-([0-9a-f]{32})(?:-(\d+))?$/.exec(id) ?? [];
    if (!kind || !records['change-' + reply]) return refuse('gateway_http_404', 'approval_not_found');
    const files = records['change-' + reply].replies[0].files.filter(f => (one === undefined || f.n === Number(one)) && (kind === 'undo' ? f.state !== 'undone' : f.state === 'undone'));
    if (!files.length) return said('failed', 'refused', kind === 'undo' ? 'This is already taken back.' : 'This is already there again.', [], 'nothing_to_undo');
    const stay = f => kind === 'undo' && ['same_lines', 'later_reply'].includes(f.now), told = [];
    for (const f of files) {
      if (stay(f)) { f.state = 'stays'; f.text = 'Stays: ' + (f.now === 'same_lines' ? 'somebody changed the same lines since.' : 'a later reply changed the same lines.'); }
      else { f.state = kind === 'undo' ? 'undone' : 'changed'; f.text = kind === 'undo' ? 'Taken back.' : ''; }
      told.push({ n: f.n, state: f.state, text: f.text });
    }
    settle(reply);
    const done = files.filter(f => !stay(f)), left = files.filter(stay);
    const first = kind === 'back' ? words(done.length) + (done.length === 1 ? ' is' : ' are') + ' changed again.' : !done.length ? 'Nothing was taken back.' : done.length === 1 ? done[0].path + ' is back as it was.' : words(done.length) + ' are back.';
    return said('completed', 'completed', [first, ...left.map(f => f.path + ' stays: ' + f.text.slice(7))].join(' '), told);
  };
  return server;
}
module.exports = { changesServer };
