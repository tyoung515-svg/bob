import type { useConversationStates } from './conversation-state';
import { applyLiveFrame, replyKey, type LiveReplies, type LiveReply } from './live-replies';
import type { PortalClient, SendArgs } from './portal-client';
import { isTransportFault, toPortalError, type LiveFrame, type Message, type QueueChange, type QueuedMessage } from './portal-protocol';
import { messageMetadata } from './transcript-copies';

export type Outgoing = SendArgs & { unsaved?: boolean; request_id: string; at: number; status: 'waiting' | 'sending' | 'taken' | 'refused'; reason?: string };
type State = ReturnType<typeof useConversationStates>;
type Callbacks = {
  reachable: (online: boolean) => void;
  refresh: () => Promise<unknown>;
  decisions: () => void;
  model: (id: string) => void;
  accepted?: (message: SendArgs) => void;
  failed: (id: string, request: string) => void;
  history: (id: string, messages: Message[], more: boolean) => void;
  project: (reply: LiveReply, frame: LiveFrame) => void;
  fallback: () => void;
};

const STALE = 'Could not refresh this chat. Check again.';
const unsent = (item: Outgoing) => item.status === 'waiting' || item.status === 'sending';

// Each key belongs to a single message. Another window writing a different
// message never overwrites the queue. Only restore after an identified hello.
function restore(box: string): Outgoing[] {
  const rows: Outgoing[] = [];
  try {
    for (const key of Object.keys(localStorage)) {
      if (!key.startsWith(box)) continue;
      try {
        const row = JSON.parse(localStorage.getItem(key) ?? 'null');
        if (row && typeof row.request_id === 'string' && key === box + row.request_id &&
            typeof row.conversation_id === 'string' && typeof row.content === 'string' && Number.isFinite(row.at))
          rows.push({...row, status:row.status === 'refused' ? 'refused' : 'waiting'});
      } catch { /* An unreadable item must not hide the others. */ }
    }
  } catch { /* Storage can be unavailable in a private window. */ }
  return rows.sort((a,b) => a.at-b.at);
}

type Scope = ReturnType<State['scope']>;

function restoreOutbox(state: State, box: string) {
  let last = 0;
  for (const item of restore(box)) {
    last = Math.max(last, item.at);
    const scoped = state.scope(item.conversation_id);
    if (!scoped.outgoing.some(row => row.request_id === item.request_id))
      scoped.setOutgoing(rows => [...rows, item].sort((a,b) => a.at-b.at));
  }
  return last;
}

// A helper without live replies cannot safely replay request IDs. Leave
// the originals on disk until the owner takes over or a live link returns.
export function returnDrafts(state: State, box: string) {
  restoreOutbox(state, box);
  for (const [id, record] of state.records) {
    const scoped = state.scope(id);
    const drafts = record.outgoing.filter(item => item.status !== 'taken');
    if (drafts.length && !scoped.returnedDraft) {
      const text = [...drafts.map(item => item.content), scoped.input].filter(Boolean).join('\n\n');
      scoped.setReturnedDraft({text, prior:scoped.input, keys:drafts.map(item => box + item.request_id)});
      scoped.setInput(text);
      scoped.setNotice('Not sent yet. Your message is back in the box.');
    }
    if (record.outgoing.length) scoped.setOutgoing([]);
  }
}

export function takeDraft(scoped: Scope) {
  if (!scoped.returnedDraft) return;
  for (const key of scoped.returnedDraft.keys) {
    try { localStorage.removeItem(key); } catch { /* Storage may be disabled. */ }
  }
  scoped.setReturnedDraft(null);
}

// A listener and a sending socket can both deliver a turn. Only sequence-checked
// frames get to change the transcript or trigger a question, approval or finish.
export class LiveChat {
  private replies: LiveReplies = new Map();
  private open?: string;
  private active = false;
  private online = false;
  private lastWritten = 0;
  private epoch = 0;
  private timers = new Map<string, number>();
  private stamps = new Map<string, string>();
  private reading = new Set<string>();
  private dirty = new Map<string,boolean>();
  private last = new Map<string, number>();
  private pending = new Map<string, number>();
  private following = Promise.resolve();

  constructor(private client: PortalClient, private state: State, private callbacks: Callbacks,
    private offers: string[], private box: string) {}

  connect(online: boolean) {
    this.active = this.online = online;
    ++this.epoch;
    this.timers.forEach(timer => window.clearTimeout(timer));
    this.timers.clear();
    this.pending.forEach(timer => window.clearTimeout(timer));
    this.pending.clear();
    this.reading.clear();
    this.dirty.clear();
    this.last.clear();
    if (!online) return;
    for (const [id, record] of this.state.records) {
      const draft = record.returnedDraft;
      if (!draft) continue;
      const scoped = this.state.scope(id);
      if (draft.text === scoped.input) {
        scoped.setInput(draft.prior);
        scoped.setReturnedDraft(null);
      } else takeDraft(scoped);
      scoped.setNotice('');
    }
    this.lastWritten = Math.max(this.lastWritten, restoreOutbox(this.state, this.box));
    // A replacement broker gets a new controller. A reply absent from its
    // first "following" must still retire the stream from the previous link.
    const replies = new Map(this.replies);
    for (const [id,record] of this.state.records) {
      this.state.scope(id).setCheckedPrompt(null);
      if (record.reply) replies.set(replyKey(record.reply), record.reply);
      this.dispatch(id);
    }
    this.replies = replies;
  }

  // Listener loss is recoverable on the same native link. Follow must
  // still run so its snapshot can confirm that the server is back.
  unavailable() {
    if (!this.active || !this.online) return;
    this.online = false;
    this.callbacks.reachable(false);
    for (const record of this.state.records.values()) {
      const first = record.outgoing.find(unsent);
      if (first) this.retry(first);
    }
  }

  follow(id = this.open) {
    this.open = id;
    const epoch = this.epoch;
    // Serialize navigation so a late subscription cannot replace a newer one.
    this.following = this.following.then(async () => {
      if (!this.active || epoch !== this.epoch || id !== this.open) return;
      const answer = await this.client.follow(id ? [id] : []);
      if (!answer && epoch === this.epoch) this.callbacks.fallback();
    }).catch(() => {
      if (epoch === this.epoch && id) this.state.scope(id).setNotice('Could not check live replies. Try again.');
    });
  }

  // A read racing a save must be followed by another read, even when the
  // native client coalesces identical concurrent requests.
  private read(key: string, action: (current: () => boolean) => Promise<unknown>, immediate = false) {
    if (!this.online) return;
    if (this.reading.has(key)) { this.dirty.set(key, immediate || !!this.dirty.get(key)); return; }
    const delay = (this.last.get(key) ?? 0) + 5000 - Date.now();
    if (!immediate && delay > 0) {
      if (!this.timers.has(key)) this.timers.set(key, window.setTimeout(() => this.read(key, action, true), delay));
      return;
    }
    window.clearTimeout(this.timers.get(key));
    this.timers.delete(key);
    this.last.set(key, Date.now());
    this.reading.add(key);
    const epoch = this.epoch;
    const current = () => epoch === this.epoch;
    void action(current).catch(() => {
      if (current() && this.open && key.endsWith(':'+this.open))
        this.state.scope(this.open).setNotice(STALE);
    }).finally(() => {
      if (!current()) return;
      this.reading.delete(key);
      const again = this.dirty.get(key);
      if (this.dirty.delete(key)) this.read(key, action, again);
    });
  }

  private history(id: string) {
    this.read('history:'+id, async current => {
      const page = await this.client.messagesMore(id, null);
      if (!current()) return;
      this.callbacks.history(id, page.items, page.has_more);
      // Absence from "following" alone cannot distinguish a finished reply
      // from a crash. Wait for the saved rows read after that snapshot.
      const scope = this.state.scope(id);
      const last = scope.messages[scope.messages.length-1];
      if (!this.dirty.has('history:'+id))
        scope.setCheckedPrompt(!scope.reply && last?.role === 'user' ? last.id : null);
      scope.setNotice(text => text === STALE ? '' : text);
      for (const message of page.items) {
        const rid = messageMetadata(message).request_id;
        if (typeof rid === 'string' && message.role === 'user') this.taken(id, rid, true);
      }
    }, true);
  }

  private queue(id: string, immediate = false) {
    if (!this.offers.includes('queue.list')) return;
    this.read('queue:'+id, async current => {
      const page = await this.client.queueList(id, { known: this.stamps.get(id) });
      if (!current() || 'unchanged' in page) return;
      this.stamps.set(id, page.stamp);
      this.state.scope(id).setWaiting(page.items.filter(item => {
        this.taken(id, item.request_id, true);
        const reply = this.replies.get(replyKey(item));
        return !reply?.ended && !reply?.seq;
      }));
    }, immediate);
  }

  async change(item: QueuedMessage, patch: QueueChange | null) {
    const {conversation_id: id, request_id: rid} = item;
    const epoch = this.epoch;
    const previous = this.state.scope(id).reply?.request_id;
    try {
      if (patch) await this.client.queueChange(id, rid, patch);
      else await this.client.queueRemove(id, rid);
      if (patch?.now && previous && epoch === this.epoch)
        this.ended(id, previous);
      return true;
    } catch (error) {
      const failure = toPortalError(error);
      if (epoch === this.epoch) this.state.scope(id).setNotice(
        ['already_started','gateway_http_409'].includes(failure.code) ? 'Bob has already started on this message.' :
        'Could not confirm the change. Check the waiting messages.');
      return false;
    } finally {
      if (epoch === this.epoch) this.queue(id, true);
    }
  }

  // Superseding a reply before its first word leaves no assistant row.
  // Keep the explicit stop receipt per owner and chat, even after reopening.
  private ended(id:string, rid:string) {
    this.state.scope(id).setEndedRequests(rows=>rows.includes(rid) ? rows : [...rows,rid]);
    try { localStorage.setItem(this.endingKey(id,rid),'1'); } catch { /* Still known in this window. */ }
  }

  private endingKey(id:string, rid:string) {
    return 'bob-stopped:'+JSON.stringify([this.box,id,rid]);
  }

  stopped(id:string,rid:string) {
    try { return localStorage.getItem(this.endingKey(id,rid)) === '1'; } catch { return false; }
  }

  private save(item: Outgoing) {
    delete item.unsaved;
    try { localStorage.setItem(this.box + item.request_id, JSON.stringify(item)); }
    catch { item.unsaved = true; }
  }

  private replace(item: Outgoing) {
    const scope = this.state.scope(item.conversation_id);
    scope.setOutgoing(rows => rows.map(row => row.request_id === item.request_id ? item : row));
  }

  private clear(item: Outgoing) {
    const key = replyKey(item);
    window.clearTimeout(this.pending.get(key));
    this.pending.delete(key);
  }

  private taken(id: string, rid: string, shown = false) {
    const scoped = this.state.scope(id);
    const item = scoped.outgoing.find(row => row.request_id === rid);
    if (!item) return;
    this.clear(item);
    try { localStorage.removeItem(this.box + rid); } catch { /* Replays carry the same id. */ }
    if (shown) scoped.setOutgoing(rows => rows.filter(row => row !== item));
    else this.replace({...item, status:'taken'});
    this.dispatch(id);
  }

  drop(item: Outgoing) {
    this.taken(item.conversation_id, item.request_id, true);
  }

  private fail(id: string, rid: string, reason?: string) {
    const item = this.state.scope(id).outgoing.find(row => row.request_id === rid);
    if (!item || (!unsent(item) && !this.state.scope(id).restartRequests.includes(rid))) return;
    this.clear(item);
    const refused: Outgoing = {...item, status:'refused', reason:reason && /\s/.test(reason) && !/[{}]|\w_\w/.test(reason) ? reason : 'Bob could not accept this message.'};
    this.save(refused);
    this.replace(refused);
    this.callbacks.failed(id,rid);
    this.dispatch(id);
  }

  send(args: SendArgs & { request_id: string }) {
    const scoped = this.state.scope(args.conversation_id);
    const prior = scoped.outgoing.find(row => row.request_id === args.request_id);
    if (prior && prior.status !== 'refused') return;
    if (prior && scoped.restartRequests.includes(args.request_id)) {
      const next = new Map(this.replies);
      next.delete(replyKey(args));
      this.replies = next;
    }
    scoped.setAnswerWarning('');
    scoped.setConfirmation('');
    this.lastWritten = Math.max(Date.now(), this.lastWritten+1);
    const item: Outgoing = {...args, at:this.lastWritten, status:'waiting', reason:undefined};
    this.save(item);
    scoped.setOutgoing(rows => [...rows.filter(row => row !== prior), item]);
    this.dispatch(args.conversation_id);
  }

  retryPrompt(id:string, rid:string, content:string) {
    const scope = this.state.scope(id);
    const prompt = scope.messages.find(row=>row.role==='user' && messageMetadata(row).request_id===rid);
    if (!prompt) return;
    const prior = scope.outgoing.find(row=>row.request_id===rid);
    if (prior && unsent(prior)) return;
    const next = new Map(this.replies);
    next.delete(replyKey({conversation_id:id,request_id:rid}));
    this.replies = next;
    if (prior) this.drop(prior);
    // Older requests are acknowledged without running again. Link the new
    // request to the saved row, so two identical prompts remain distinct.
    const request_id = prompt === scope.messages[scope.messages.length-1] ? rid : 'retry:'+prompt.id+':'+crypto.randomUUID();
    this.send({conversation_id:id,request_id,content});
  }

  private retry(item: Outgoing) {
    this.clear(item);
    this.replace({...item, status:'waiting'});
    this.pending.set(replyKey(item), window.setTimeout(() => {
      this.clear(item);
      if (!this.online) this.follow();
      this.dispatch(item.conversation_id, true);
    }, 5000));
  }

  // Only the head of each chat may be in flight. A native receipt means
  // the helper took the call. Only Bob's frame or a saved row releases it.
  private dispatch(id: string, probe = false) {
    if (!this.active) return;
    const item = this.state.scope(id).outgoing.find(unsent);
    if (!item) return;
    const key = replyKey(item);
    if (this.pending.has(key)) return;
    if (!this.online && !probe) { this.retry(item); return; }
    this.replace({...item, status:'sending'});
    const timer = window.setTimeout(() => {
      this.clear(item);
      this.dispatch(id, true);
    }, 5000);
    this.pending.set(key, timer);
    const {status, reason, at, unsaved, ...send} = item;
    const current = () => this.pending.get(key) === timer;
    void this.client.send({...send, when_busy:'queue'}, current).then(receipt => {
      if (this.active && receipt.accepted) this.callbacks.accepted?.(send);
    }, error => {
      if (!current()) return;
      const fault = toPortalError(error);
      if (isTransportFault(fault) || fault.code === 'not_dispatched') {
        this.unavailable();
        this.retry(item);
      } else this.fail(id, item.request_id, fault.detail);
    });
  }

  receive(frame: LiveFrame) {
    if (!this.active) return;
    if (frame.type === 'following' && !this.online) {
      this.online = true;
      this.callbacks.reachable(true);
      for (const [id,record] of this.state.records) {
        const head = record.outgoing.find(unsent);
        if (head?.status === 'waiting') this.clear(head);
        this.dispatch(id);
      }
    }
    if (frame.type === 'waiting_changed') {
      this.read('decisions', async () => this.callbacks.decisions());
      this.read('list', this.callbacks.refresh);
      return;
    }
    if (frame.type === 'work_changed') {
      if (frame.kind === 'chat') {
        this.read('list', this.callbacks.refresh);
        if (frame.id === this.open) { this.callbacks.model(frame.id); this.history(frame.id); }
      }
      if (frame.kind === 'queue') this.queue(frame.id);
      return;
    }
    if (frame.type === 'reply_suggestion') {
      const scoped = this.state.scope(frame.conversation_id);
      scoped.setSuggested(frame);
      if (!scoped.messages.some(m => m.id === frame.message_id)) this.history(frame.conversation_id);
      return;
    }
    const before = this.replies;
    const result = applyLiveFrame(before, frame, Date.now());
    this.replies = result.replies;
    if (frame.type === 'following') {
      this.read('decisions', async () => this.callbacks.decisions());
      this.read('list', this.callbacks.refresh);
      for (const id of result.refresh) {
        this.state.scope(id).setCheckedPrompt(null);
        const prior = this.state.scope(id).reply;
        const ended = prior && this.replies.get(replyKey(prior));
        if (ended?.ended) this.callbacks.project(ended, frame);
      }
      for (const id of new Set([...result.refresh, ...frame.chats])) {
        this.history(id);
        this.queue(id, true);
      }
      return;
    }
    const {conversation_id:id, request_id:rid} = frame;
    const key = replyKey(frame);
    const scoped = this.state.scope(id);
    if (frame.type==='generation_stopped' && frame.final && before !== this.replies) this.ended(id,rid);
    if (frame.type==='error' && frame.code==='core_restarting' && (!frame.final || before !== this.replies)) {
      scoped.setRestartRequests(rows=>[...new Set([...rows,rid])]);
      const item = scoped.outgoing.find(row=>row.request_id===rid);
      if (item) this.fail(id,rid,'Bob is restarting.');
      this.history(id);
    }
    if (frame.type === 'error' && frame.seq === undefined && !frame.final) {
      if (frame.code === 'transport_unavailable') this.interrupted(id, rid, frame.message, frame.code);
      else if (frame.code === 'no_active_generation') this.follow();
      else this.fail(id, rid, frame.message);
      return;
    }
    if ((frame.type === 'queued' || frame.type === 'reply_so_far' || frame.final) &&
        !(frame.type==='error' && frame.code==='core_restarting')) this.taken(id, rid);
    if (before === this.replies) return;
    const reply = this.replies.get(key);
    if (!reply || frame.type === 'queued') {
      this.queue(id, true);
      return;
    }
    if (scoped.waiting.some(item => item.request_id === rid)) {
      scoped.setWaiting(items => items.filter(item => item.request_id !== rid));
      this.stamps.delete(id);
      this.queue(id, true);
    }
    if (result.refresh.length) {
      this.history(id);
      this.read('list', this.callbacks.refresh);
    }
    if (reply.ended && before.get(key)?.ended) return;
    if (reply.ended && frame.type === 'error') this.callbacks.failed(id,rid);
    if (!reply.ended) scoped.setCheckedPrompt(null);
    this.callbacks.project(reply, frame);
    if (reply.ended) {
      this.queue(id, true);
      // Retain sequence numbers to reject delayed frames without retaining
      // another copy of every answer.
      const next = new Map(this.replies);
      next.set(key, {...reply, text:'', steps:[]});
      this.replies = next;
    }
  }

  interrupted(id: string, rid: string, reason?: string, code?: string) {
    const scoped = this.state.scope(id);
    const item = scoped.outgoing.find(row => row.request_id === rid);
    if (code === 'core_restarting') {
      scoped.setRestartRequests(rows=>[...new Set([...rows,rid])]);
      this.history(id);
    }
    if (code === 'transport_unavailable' || code === 'connection_closed' || code === 'transport_timeout') {
      this.unavailable();
      if (item && unsent(item)) this.retry(item);
    } else this.fail(id, rid, reason);
    if (scoped.reply?.request_id === rid) this.follow();
  }
}
