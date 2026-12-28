'use strict';
const assert = require('node:assert/strict');
const { cases, frames } = require('../../work-shared/examples.json');
const { createPortalClient, liveFrame } = require('../src/portal/portal-client.ts');
const { applyLiveFrame, replyKey, noUpdate, unread, seen } = require('../src/portal/live-replies.ts');
const { extractOptions } = require('../src/portal/quick-replies.ts');

const ids = { conversation_id: 'chat', request_id: 'r' };
const get = type => frames.find(row => row.frame.type === type).frame;
const now = Date.parse(get('reply_so_far').updated_at);
let count = 0;
for (const { rule, name, input, expect } of cases) {
  let result;
  switch (rule) {
    case 'shown': {
      let replies = new Map();
      for (const frame of input.frames) {
        ({ replies } = applyLiveFrame(replies, { ...ids, ...frame }, now));
      }
      const { text, seq, ended } = replies.get(replyKey(ids));
      result = { text, seq, ended };
      break;
    }
    case 'options': result = extractOptions(input.text); break;
    case 'unread': result = unread(input.newest_reply_at, input.seen_at); break;
    case 'seen': result = seen(input.old, input.new); break;
    default: continue; // server rules and later parts
  }
  assert.deepEqual(result, expect, name);
  count++;
}
assert.equal(count, 15);

const lines = [];
for (const { from, frame } of frames) {
  if (from !== 'bob') continue;
  const event = ['following', 'work_changed', 'waiting_changed', 'reply_suggestion', 'queued'].includes(frame.type)
    ? frame.type : 'wake_turn';
  const line = JSON.stringify({ event, data: frame });
  assert.deepEqual(liveFrame(line), frame);
  lines.push(line);
}
for (const line of ['bad json', 'null', '{"event":"pins"}', '{"event":"wake_turn","data":{"type":"chunk"}}',
  '{"event":"queued","data":{"conversation_id":"old","request_id":"r"}}']) assert.equal(liveFrame(line), null);

let replies = new Map();
function apply(frame, at = now) {
  const result = applyLiveFrame(replies, frame, at);
  replies = result.replies;
  return result.refresh;
}
const read = frame => replies.get(replyKey(frame));
const snapshot = get('reply_so_far'), chunk = get('chunk'), queued = get('queued');
const other = { ...snapshot, conversation_id: 'another', text: null };
assert.deepEqual(apply(snapshot), [snapshot.conversation_id]);
assert.deepEqual(apply(other), ['another']); // same request id in two chats
assert.equal(read(other).text, '');
apply({ ...other, text: 'Now open' });
assert.equal(read(other).text, 'Now open');
apply(other);
assert.equal(read(other).text, 'Now open', 'a background snapshot without text preserves the partial reply');
apply(queued);
assert.equal(read(queued).queued, 1);
assert.equal(noUpdate(read(queued), now + 70_000), null);
apply(chunk, now + 1000);
const previous = replies;
apply(chunk, now + 30_000);
apply(snapshot, now + 40_000);
assert.equal(previous, replies);
assert.equal(read(snapshot).text, snapshot.text + chunk.content);
assert.equal(noUpdate(read(snapshot), now + 60_999), null);
assert.equal(noUpdate(read(snapshot), now + 61_000), 'No update for 1 min');
const [start, result] = frames.filter(f => f.frame.type === 'tool_activity').map(f => f.frame);
apply(start);
assert.equal(read(snapshot).steps.length, 2);
apply(result);
assert.deepEqual(read(snapshot).steps[1], { n: 2, tool: result.tool, since: result.since,
  text: result.step, ok: true, ms: 400 });
assert.equal(previous.get(replyKey(snapshot)).steps[1].ms, null);
apply(get('error'));
apply(frames.find(f => f.frame.code === 'stopped').frame);
assert.equal(read(snapshot).ended, false);
assert.deepEqual(apply(get('following')), ['another']);
assert.equal(read(other).ended, true);
assert.equal(read(queued).queued, 1);
assert.equal(read(snapshot).ended, false);
assert.deepEqual(apply(get('message_complete')), [snapshot.conversation_id]);
assert.equal(noUpdate(read(snapshot), now + 70_000), null);
assert.equal(read(snapshot).ended, true);
apply({ ...snapshot, request_id: queued.request_id });
apply(queued);
assert.equal(read(queued).queued, null);
apply({ ...get('generation_stopped'), request_id: queued.request_id });
assert.equal(read(queued).ended, true);
apply({ ...other, seq: other.seq + 1, text: '', steps: [] });
assert.equal(read(other).ended, false);
assert.equal(read(other).text, '');
assert.deepEqual(read(other).steps, []);
replies = new Map();
apply(queued);
const removed = frames.find(f => f.frame.code === 'message_removed').frame;
apply({ ...removed, final: undefined });
assert.equal(replies.size, 0);
apply(queued);
apply(removed);
assert.equal(read(queued).ended, true);
assert.equal(read(queued).queued, null);
apply(frames.find(f => f.frame.code === 'queue_full').frame);
assert.equal(replies.size, 1);

async function bindings() {
  let hello = { offers: ['queue.list'] };
  const calls = [];
  const client = createPortalClient(async (command, args) => {
    calls.push([command, args]);
    if (command === 'portal_hello') return hello;
    if (command === 'portal_reconnect') return { hello };
    if (command === 'portal_chat_follow') return args;
    if (args?.known) return { unchanged: true, stamp: args.known };
    return {};
  });
  const check = async (promise, command, args) => {
    const value = await promise;
    assert.deepEqual(calls.pop(), ['portal_' + command, args]);
    return value;
  };
  const events = require.resolve('@tauri-apps/api/event');
  let handler;
  require.cache[events] = { id: events, filename: events, loaded: true, exports: {
    listen: async (topic, receive) => {
      assert.equal(topic, 'portal://event');
      handler = receive;
      return () => { handler = null; };
    },
  } };
  const received = [];
  const unsubscribe = await client.listenLive(frame => received.push(frame));
  for (const payload of [...lines, 'bad json']) handler({ payload });
  unsubscribe();
  assert.equal(handler, null);
  assert.deepEqual(received, frames.filter(row => row.from === 'bob').map(row => row.frame));
  await client.hello();
  const chats = ['a', 'b'];
  await check(client.follow(chats), 'chat_follow', { chats });
  await check(client.follow([]), 'chat_follow', { chats: [] });
  const query = { limit: 100, offset: 50, face_id: 'builder', project_id: 'p', q: 'Hi',
    unread: 1, running: 1, needs_you: 1, known: 's' };
  assert.deepEqual(await check(client.conversationList(query), 'conversations', query), { stamp: 's', unchanged: true });
  await check(client.conversations(), 'conversations', { limit: 30, offset: 0 });
  await check(client.conversationFull('a', 'stamp'), 'conversation_get', { id: 'a', full: 1, known: 'stamp' });
  const create = { id: 'a', title: 'Hi', project_id: 'p' };
  await check(client.conversationNew(create), 'conversation_new', create);
  for (const message_id of [null, 'm']) await check(client.conversationSeen('a', message_id), 'conversation_seen', { id: 'a', message_id });
  await check(client.queueList('a', { known: 'q' }), 'queue_list', { id: 'a', known: 'q' });
  for (const change of [{ now: true }, { content: 'Hello' }]) {
    await check(client.queueChange('a', 'r', change), 'queue_change', { id: 'a', request_id: 'r', ...change });
  }
  await check(client.queueRemove('a', 'r'), 'queue_remove', { id: 'a', request_id: 'r' });
  await check(client.projectGet('p'), 'project_get', { id: 'p' });
  await check(client.projectCreate({ name: 'New' }), 'project_save', { name: 'New' });
  await check(client.projectUpdate('p', { name: 'New' }), 'project_save', { id: 'p', name: 'New' });
  await check(client.projectDelete('p'), 'project_save', { id: 'p', delete: true });
  await check(client.filesRoots(), 'files_roots', undefined);
  await check(client.filesList('root'), 'files_list', { attachment_id: 'root', path: '' });
  await check(client.filesRead('root', 'file'), 'files_read', { attachment_id: 'root', path: 'file', offset: 0, max_bytes: 65536 });
  const send = { ...ids, content: 'Hi', when_busy: 'queue' };
  await check(client.send(send), 'send', send);
  await check(client.stop('chat', 'r'), 'stop', ids);
  hello = {};
  await client.reconnect();
  const before = calls.length;
  assert.equal(await client.follow(chats), null);
  assert.equal(calls.length, before);
  await check(client.send(send), 'send', { conversation_id: 'chat', content: 'Hi' });
  await check(client.stop('chat', 'r'), 'stop', { conversation_id: 'chat' });
  hello = { offers: ['queue.list'] };
  await client.reconnect();
  await check(client.follow(chats), 'chat_follow', { chats });
  await check(client.send(send), 'send', send);
  const old = createPortalClient(async (command, args) => {
    if (command === 'portal_chat_follow') throw { code: 'unknown_op' };
    return args;
  });
  assert.equal(await old.follow(chats), null);
  assert.deepEqual(await old.send(send), { conversation_id: 'chat', content: 'Hi' });
  console.log('Live replies passed', count, 'shared cases and', lines.length, 'event examples, multi-chat state and client bindings');
}
bindings().catch(error => { console.error(error); process.exitCode = 1; });
