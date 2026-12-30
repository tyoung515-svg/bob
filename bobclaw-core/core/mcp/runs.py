"""Runs of teams, workflows and chats for outside agents, under one set of names.

Bob keeps them in different stores with different rules, so an id says what it is: `team-` a saved team,
`oldteam-` a fixed team of the first kind, `flow-` a workflow, `chat-` an answer an agent is still writing.
"""
import asyncio
import hashlib
import re
import time
import uuid

from mcp.server.fastmcp import Context
from mcp.types import ToolAnnotations as Marks

from core.mcp import answers
from core.mcp.answers import Refused, answer, drop_empty, dump

WAIT = 45  # clients give up between one and five minutes
WORKING = {'accepted', 'queued', 'running', 'recovering', 'pausing', 'stopping', 'cancelling', 'working'}
KEEP_CHATS = 100
V2 = {'contract_version': 2}
FLOW = {'contract_version': 1}
UUID = re.compile(r'[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}')


def split(value):
    """`team-…` into kind and id. An id without a kind comes from an old name; the stores are asked in turn."""
    found = re.fullmatch(r'(?:(team|oldteam|flow|chat)-)?([A-Za-z0-9][A-Za-z0-9_.:-]{0,127})', str(value or '').strip())
    if not found or (found[1] in {'team', 'oldteam', 'chat'} and not UUID.fullmatch(found[2])):
        raise Refused(f'{str(value)[:60]!r} is not the id of a run.', 'run_list() shows the ids, such as team-… or flow-….')
    return found[1] or '', found[2]


def key_of(*parts):
    return 'mcp-' + hashlib.sha256(dump(parts).encode()).hexdigest()[:40]


async def hold(wait, ctx, look):
    """Ask again until something is decided or `wait` seconds are over; the client hears that we are still here."""
    wait = max(0, min(wait, WAIT))
    end, told, pause = time.monotonic() + wait, time.monotonic(), 0.3
    while True:
        value, busy = await look()
        left = end - time.monotonic()
        if not busy or left <= 0:
            return value
        await asyncio.sleep(min(pause, left))
        pause = min(2, pause * 1.5)
        if ctx is not None and time.monotonic() - told > 9:
            told = time.monotonic()
            await ctx.report_progress(wait - left, wait, 'still working')


# ---- chats: the answer keeps coming in while the agent does something else

class Chat:
    def __init__(self, face):
        self.face, self.asks, self.asked, self.task = face, None, False, None

    def heard(self, event):
        kind = event.get('type')
        if kind == 'question':
            self.asks = {'question': event.get('question'), 'choices': event.get('choices')}
        elif kind == 'approval_request':
            self.asks = {'approval': (event.get('about') or {}).get('title') or 'a step that needs a yes'}
        elif kind == 'chunk':
            self.asks = None
        self.asked = self.asked or bool(self.asks)


def chat_page(id, chat, cursor=''):
    head = {'id': 'chat-' + id, 'conversation_id': id, 'agent': chat.face}
    if not chat.task.done():
        if chat.asks:
            return answer({**head, 'state': 'asks', 'waits_for_the_owner': chat.asks}, next=f"tell the owner, who answers in this chat in the app; run_read(id='chat-{id}') after that")
        return answer({**head, 'state': 'working'}, next=f"run_read(id='chat-{id}', wait={WAIT})")
    said = chat.task.result()
    fault = re.search(r'(?:^|\n)\[error:([^\]]*)\] ([^\n]*)$', said)
    if fault:
        before = said[:fault.start()]
        raise Refused(f'The agent stopped: {fault[2]} [{fault[1]}]' + (f' It had written: {before[:4000]}' if before else ''),
                      f"chat_with_face(message=..., conversation_id='{id}') goes on in the same conversation, or bob_map(area='models').",
                      'Repeat: yes, if the reason is over.', code=fault[1])
    return answers.text(said, cursor, head={**head, 'state': 'done'})


def register(mcp, cfg, call, chat_turn, new_conversation):
    chats = {}

    def chat_begin(face, id, message):
        for old in [k for k, c in chats.items() if c.task.done()][:max(0, len(chats) - KEEP_CHATS)]:
            del chats[old]
        chat = chats[id] = Chat(face)
        chat.task = asyncio.create_task(chat_turn(message, face, id, chat.heard))
        return chat

    async def saved_chat(id, face, cursor):
        rows = (await call('GET', f'/conversations/{id}/messages', params={'limit': 1}))['items']  # the newest one
        head, said = {'id': 'chat-' + id, 'conversation_id': id, 'agent': face}, rows[0]['content'] if rows else ''
        if rows and rows[0]['role'] == 'user':
            return answer({**head, 'state': 'working'}, next=f"run_read(id='chat-{id}') in a minute")
        if not said:
            return answer({**head, 'state': 'broken off', 'text': ''}, next=f"chat_with_face(message=..., conversation_id='{id}') asks again")
        return answers.text(said, cursor, head={**head, 'state': 'done'})

    async def chat_read(id, cursor, wait, ctx):
        chat = chats.get(id)
        if chat is None or chat.asked and chat.task.done():
            # After a restart of this door, or when a late answer woke the agent again, the saved chat knows more.
            # Only chats an outside agent opened are read, never one of the owner's own.
            about = await call('GET', '/conversations/' + id)
            face = str(about.get('title') or '')
            if face.startswith('mcp:') and cfg.face_allowed(face[4:]):
                return await saved_chat(id, face[4:], cursor)
            if chat is None:
                raise Refused('This conversation was not opened by an outside agent, so it is not read here.',
                              f"chat_with_face(message=..., conversation_id='{id}') asks in it.")

        async def look():
            return None, not chat.task.done() and not chat.asks
        await hold(wait, ctx, look)
        return chat_page(id, chat, cursor)

    @mcp.tool(annotations=Marks(readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=True))
    async def chat_with_face(message: str, face_id: str = 'assistant', conversation_id: str = '', wait: int = WAIT,
                             ctx: Context = None) -> str:
        """Let one of Bob's agents answer. It may use its tools and is saved as a chat; for facts, reading tools are cheaper. No conversation_id opens a new chat; the answer carries its id. After 45 seconds you get an id for run_read."""
        kind, id = split(conversation_id) if conversation_id else ('', '')
        if not cfg.face_allowed(face_id):
            raise Refused(f"Your access does not cover the agent '{face_id}'.", "bob_map(area='agents') lists yours.")
        if not message.strip():
            raise Refused('The message is empty.', 'say what you want.')
        if id in chats and not chats[id].task.done():
            raise Refused('This chat still works on your last message.', f"run_read(id='chat-{id}', wait={WAIT}), then send it.",
                          'Repeat: yes, after that.')
        id = id or await new_conversation(face_id)
        chat_begin(face_id, id, message)
        return await chat_read(id, '', wait, ctx)

    # ---- one run of each kind

    async def team(id, part, cursor):
        params = dict(V2)
        if cursor and part == 'events':
            params['after_event_seq'] = answers.place(cursor)
        if cursor and part == 'steps':
            params['receipt_cursor'] = answers.place(cursor)
        step = re.fullmatch(r'step:(\d{1,6})', part)
        if step:
            params['receipt_cursor'] = int(step[1])
        try:
            value = await call('GET', '/agent-services/runs/' + id, params=params)
        except Refused as no:
            if step and no.code == 'invalid_integer':
                raise not_yet(f'team-{id}', step[1]) from no
            raise
        run = value['run']
        head = drop_empty({'id': 'team-' + id, 'team': run['team'], 'state': run['status'], 'why': run.get('reason'),
            'steps': f"{run.get('completed_steps', 0)} of {run['planned_calls']}" if run.get('planned_calls') else run.get('completed_steps'),
            'calls': f"{run.get('calls_used', 0)} of {run.get('effective_call_limit')}", 'project_id': run.get('project_id'),
            'waits_for_the_owner': [f.get('cause') for f in run.get('flags') or []], 'changed': run.get('updated_at')})
        busy = run['status'] in WORKING
        if part == 'events':
            return busy, answers.items(value['events'], head=head, cursor=lambda n: str(value['events'][n - 1]['seq']),
                                       after=str(value['next_cursor']) if value.get('next_cursor') else None)
        rows = [{'step': r['step'], 'role': r['role'], 'model': r.get('model_pin'), 'checks': r.get('check_receipts'),
                 'text': r.get('output') or ''} for r in value['receipts']]
        if step:
            row = next((r for r in rows if r['step'] == int(step[1])), None)
            if row is None:
                raise not_yet(f'team-{id}', step[1])
            return busy, answers.text(row.pop('text'), cursor, head={**head, **drop_empty(row)})
        if part == 'steps':
            return busy, steps(rows, head, id='team-' + id, after=value.get('next_receipt_cursor'), cursor=lambda n: str(rows[n - 1]['step'] + 1))
        return busy, state(head, run.get('result'), cursor, busy)

    async def oldteam(id, part, cursor):
        run = await call('GET', '/agent-services/runs/' + id)
        head = drop_empty({'id': 'oldteam-' + id, 'team': run['team'], 'state': run['status'], 'why': run.get('error'),
            'steps': f"{len(run['receipts'])} of {run['max_model_calls']}", 'conversation_id': run.get('conversation_id')})
        busy = run['status'] in WORKING
        rows = [{'step': n, 'role': r['role'], 'model': r.get('model_pin'), 'text': r['output']} for n, r in enumerate(run['receipts'])]
        if step := re.fullmatch(r'step:(\d{1,2})', part):
            if int(step[1]) >= len(rows):
                raise not_yet(f'oldteam-{id}', step[1])
            row = rows[int(step[1])]
            return busy, answers.text(row.pop('text'), cursor, head={**head, **drop_empty(row)})
        if part in ('steps', 'events'):
            start = answers.place(cursor)
            return busy, steps(rows[start:], head, id='oldteam-' + id, cursor=lambda n: str(start + n))
        return busy, state(head, run.get('result'), cursor, busy)

    def not_yet(id, step):
        return Refused(f'Step {step} has not ended yet, or there is none.', f"run_read(id='{id}', part='steps').", 'Repeat: later.')

    def steps(rows, head, *, id, **more):
        rows = [{**drop_empty(r), 'text': r['text'][:1500]} | ({'whole': f"part='step:{r['step']}'"} if len(r['text']) > 1500 else {}) for r in rows]
        if more.get('after') is not None:
            more['after'] = str(more['after'])
        return answers.items(rows, head=head, **more)

    def state(head, result, cursor, busy):
        if busy:
            return answer(head, next=f"run_read(id='{head['id']}', wait={WAIT})")
        note = {} if head['state'] != 'completed' else {'checked': 'by models only, nobody ran it'}
        return answers.text(result or '', cursor, head={**head, **note}, next=None if result else f"run_read(id='{head['id']}', part='steps')")

    async def flow(id, part, cursor):
        path = '/workflow-runs/' + id
        try:
            run = (await call('GET', path, params={**FLOW, 'view': 'summary',
                   **({'stage_cursor': cursor} if cursor and part == 'steps' else {})}))['run']
        except Refused as no:
            waiting = await planned(id) if no.status == 404 else None
            if waiting is None:
                raise
            return False, answer({'id': 'flow-' + id, 'name': waiting['name'], 'state': 'proposed', 'waits_for_the_owner': 'the Start button in the app, under Needs you',
                                  'until': waiting['until']}, next='tell the owner; run_read again after that.')
        head = drop_empty({'id': 'flow-' + id, 'state': run['status'], 'why': run.get('reason'), 'stages': run['counts']['stages'],
            'calls': f"{run['budget'].get('consumed_calls', 0)} of {(run['budget'].get('limit') or {}).get('calls')}",
            'waits_for_the_owner': [drop_empty({k: w.get(k) for k in ('stage_key', 'kind', 'prompt', 'how_to_answer')}) for w in run['needs_you']]})
        busy = run['status'] in WORKING and not run['needs_you']
        if part == 'steps':
            names = run['stage_fields']
            rows = [drop_empty({('step' if n == 'key' else n): v for n, v in zip(names, row)}) for row in run['stages']]
            return busy, answers.items(rows, head=head, after=run.get('next_stage_cursor'), cursor=lambda n: rows[n - 1]['step'],
                                       next=f"run_read(id='flow-{id}', part='step:<name>') shows one whole.")
        if part == 'events':
            value = await call('GET', path + '/events', params={**FLOW, 'view': 'summary', 'limit': 16, **({'after_seq': cursor} if cursor else {})})
            return busy, answers.items([drop_empty(e) for e in value['events']], head=head, cursor=lambda n: str(value['events'][n - 1]['seq']),
                                       after=str(value['next_seq']) if value.get('has_more') else None)
        if part.startswith('step:'):
            value = await call('GET', path, params={**FLOW, 'view': 'stage', 'stage_key': part[5:], **({'cursor': cursor} if cursor else {})})
            return busy, answer({**head, 'step': part[5:], 'text': value['chunk']}, more=value.get('next_cursor'))
        if busy:
            return busy, answer(head, next=f"run_read(id='flow-{id}', wait={WAIT})")
        value = await call('GET', path, params={**FLOW, 'view': 'report', **({'cursor': cursor} if cursor else {})})
        text = value['chunk'] if 'chunk' in value else dump(value['report']) if value.get('report') else ''
        return busy, answer({**head, 'text': text}, more=value.get('next_cursor'), next=None if text else f"run_read(id='flow-{id}', part='steps')")

    async def proposals():
        rows, cursor = [], None
        for _ in range(4):
            value = await call('GET', '/workflow-proposals', params={**FLOW, 'limit': 50, **({'cursor': cursor} if cursor else {})})
            rows += value['items']
            cursor = value.get('next_cursor')
            if not cursor:
                break
        return [{'id': 'flow-' + p['planned_run_id'], 'name': p['coverage']['definition']['name'], 'until': p['expires_at']}
                for p in rows if p.get('planned_run_id')]

    async def planned(id):
        return next((p for p in await proposals() if p['id'] == 'flow-' + id), None)

    async def all_runs(state='', project_id=''):
        """Newest first. The stores list by id, so up to 200 of each are read and sorted here."""
        only = {k: v for k, v in (('status', state), ('project_id', project_id)) if v}

        async def pages(path, version):
            rows, cursor = [], None
            for _ in range(4):
                value = await call('GET', path, params={**version, 'limit': 50, **only, **({'cursor': cursor} if cursor else {})})
                rows += value['items']
                cursor = value.get('next_cursor')
                if not cursor:
                    return rows, False
            return rows, True

        async def waiting():
            return [] if only and state != 'proposed' else await proposals()

        async def none():
            return [], False
        source = none if state == 'proposed' else None
        (teams, a), (flows, b), open_ones = await asyncio.gather(source() if source else pages('/agent-services/runs', V2),
                                                                 source() if source else pages('/workflow-runs', FLOW), waiting())
        rows = [drop_empty({'id': 'team-' + r['id'], 'name': r['team'], 'state': r['status'], 'why': r.get('reason'), 'task': r.get('task_excerpt'),
                            'project_id': r.get('project_id'), 'changed': r.get('updated_at')}) for r in teams]
        rows += [drop_empty({'id': 'flow-' + r['id'], 'name': r.get('name'), 'state': r['status'], 'why': r.get('reason'),
                             'project_id': r.get('project_id'), 'changed': r.get('updated_at')}) for r in flows]
        rows.sort(key=lambda r: r.get('changed') or '', reverse=True)
        rows = [{**p, 'state': 'proposed', 'waits_for_the_owner': 'the Start button in the app, under Needs you'} for p in open_ones] + rows
        if not only:
            rows = [drop_empty({'id': 'chat-' + k, 'name': c.face, 'state': 'working', 'waits_for_the_owner': c.asks})
                    for k, c in chats.items() if not c.task.done()] + rows
        return rows, a or b

    @mcp.tool(annotations=Marks(readOnlyHint=True, idempotentHint=True, openWorldHint=False))
    async def run_read(id: str, part: str = '', cursor: str = '', wait: int = 0, ctx: Context = None) -> str:
        """Read a run or a chat that still answers: state and result. part: "steps", "step:<number or name>" for one step whole, or "events". wait (up to 45) returns as soon as it ends or needs the owner."""
        kind, name = split(id)
        if part not in ('', 'steps', 'events') and not re.fullmatch(r'step:[A-Za-z0-9_.:/-]{1,200}', part):
            raise Refused(f'There is no part {part[:40]!r}.', 'leave part out, or use steps, step:<number or name> or events.')
        if kind == 'chat':
            return await chat_read(name, cursor, wait, ctx)
        if not cfg.face_allowed('researcher'):
            raise answers.refusal(403, 'researcher_face_not_authorized')
        ways = {'team': [team], 'oldteam': [oldteam], 'flow': [flow]}.get(kind) or [team, flow, oldteam]

        async def look():
            for way in ways:
                try:
                    busy, value = await way(name, part, cursor)
                    ways[:] = [way]
                    return value, busy
                except Refused as no:
                    if way is ways[-1] or (no.status != 404 and no.code != 'workflow_contract_required'):
                        raise
        return await hold(wait, ctx, look)

    if not cfg.face_allowed('researcher'):
        return all_runs  # The gateway refuses all of the rest without it.

    @mcp.tool(annotations=Marks(readOnlyHint=True, idempotentHint=True, openWorldHint=False))
    async def run_list(state: str = '', project_id: str = '', cursor: str = '') -> str:
        """Your runs of teams and workflows, newest first, with what waits for the owner. state: running, paused, completed, failed or proposed."""
        rows, cut = await all_runs(state, project_id)
        return answers.listed(rows, cursor, head={'not_all': 'only 200 of each kind were read; name a state or project'} if cut else None)

    @mcp.tool(annotations=Marks(readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False))
    async def run_start(team: str, task: str, calls: int = 10, minutes: int = 60, project_id: str = '', acceptance: str | dict = '',
                        evidence_ids: list[str] | None = None, conversation_id: str = '', worker: str = '',
                        revision: int = 0, request_key: str = '') -> str:
        """Give a team one bounded task with the evidence in it; teams reason, they do not touch files. At most 200 calls, and not inside a project: those the owner starts in the app. The same call again returns the same run; a new request_key starts another. Loop teams need acceptance.criteria."""
        fixed, saved = await asyncio.gather(call('GET', '/agent-services/catalog', params=V2), saved_teams(call))
        mine = next((t for t in saved if t['id'] == team), None)
        old = next((t for t in fixed['teams'] if t['id'] == team), None)
        if mine is None and old is None:
            names = ', '.join([t['id'] for t in saved if t.get('runnable')] + [t['id'] for t in fixed['teams'] if t.get('runnable')])
            raise Refused(f"Team '{team[:60]}' does not exist." + (f' You may use: {names}.' if names else ' No team can run now.'),
                          'run_start(team=...).' if names else "save_team makes one, bob_map(area='models') shows the models.", 'Repeat: yes, with the right name.')
        key = request_key or key_of(team, revision, task, calls, minutes, project_id, acceptance, evidence_ids, conversation_id, worker)
        if mine is None:
            body = drop_empty({'team': team, 'task': task, 'worker': worker, 'conversation_id': split(conversation_id)[1] if conversation_id else '', 'project_id': project_id})
            run = await call('POST', '/agent-services/runs', body={**body, 'max_model_calls': 4, 'max_seconds': 900, 'require_bulk': False})
            return answer({'id': 'oldteam-' + run['id'], 'state': run['status'], 'calls': 4}, next=f"run_read(id='oldteam-{run['id']}', wait={WAIT})")
        body = {**V2, 'team': team, 'team_revision': revision or mine['revision'], 'task': task, 'budget': {'start_calls': calls,
                **({'wall_mode': 'fixed', 'wall_seconds': minutes * 60} if minutes else {'wall_mode': 'none', 'wall_seconds': None})},
                **drop_empty({'project_id': project_id, 'conversation_id': split(conversation_id)[1] if conversation_id else '',
                              'evidence_ids': evidence_ids, 'acceptance': acceptance})}
        try:
            run = (await call('POST', '/agent-services/runs', body={**body, 'request_key': key}))['run']
        except Refused as no:
            if no.code == 'confirmation_required' or project_id and no.code == 'resource_not_found':
                # A saved wish (prepare_execution_grant) would wait unseen: no page of the app lists it.
                raise Refused('A run with more than 200 calls, or inside a project, needs the owner first, and the app does not show such a wish from outside yet.',
                              'at most 200 calls and no project_id, with what matters in the task; or ask the owner to start it in the app under Runs.') from no
            raise
        return answer({'id': 'team-' + run['id'], 'state': run['status'], 'calls': calls, 'request_key': key}, next=f"run_read(id='team-{run['id']}', wait={WAIT})")

    @mcp.tool(annotations=Marks(readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=False))
    async def run_message(id: str, text: str, step: str = '', request_key: str = '', ctx: Context = None) -> str:
        """Send words to a run. A workflow takes them while it works, for the step you name; an oldteam- run only after it ended, and its manager answers; a team- run takes none."""
        kind, name = split(id)
        if kind == 'chat':
            raise Refused('A chat takes messages in another way.', f"chat_with_face(message=..., conversation_id='{name}').")
        if kind == 'team':
            raise Refused('A run of a saved team takes no messages.', 'wait for its end, then run_start with a new task that holds the result.')
        if kind == 'oldteam':
            run = await call('GET', '/agent-services/runs/' + name)
            if run['status'] in WORKING:
                raise answers.refusal(409, '{"error":{"code":"run_busy"}}')

            async def reply():
                try:
                    return (await call('POST', f'/agent-services/runs/{name}/messages', body={'content': text}, timeout=900))['text']
                except Refused as no:
                    return f'[error:{no.code or "refused"}] {no}'
            chat = chats[run['conversation_id']] = Chat('team manager')
            chat.task = asyncio.create_task(reply())
            return await chat_read(run['conversation_id'], '', WAIT, ctx)
        key = request_key or 'mcp-' + uuid.uuid4().hex
        if not step:
            run = (await call('GET', '/workflow-runs/' + name, params={**FLOW, 'view': 'summary'}))['run']
            rows = [dict(zip(run['stage_fields'], s)) for s in run['stages']]
            busy = [s['key'] for s in rows if s['state'] in WORKING | {'needs_you', 'waiting'}]
            if len(busy) != 1:
                raise Refused('Say which step the words are for.', 'run_message(step=...) with one of: ' + ', '.join(busy or [s['key'] for s in rows][:20]) + '.', 'Repeat: yes, with step.')
            step = busy[0]
        try:
            await call('POST', f'/workflow-runs/{name}/messages', body={**FLOW, 'stage_key': step, 'text': text, 'request_key': key})
        except Refused as no:
            if no.status == 0 or no.status >= 500:
                raise Refused('Nobody knows whether the message arrived.', f"the same call with request_key='{key}'.", 'Repeat: yes, it is not sent twice then.') from no
            raise
        return answer({'id': 'flow-' + name, 'step': step, 'state': 'the step reads it on its next turn'}, next=f"run_read(id='flow-{name}', part='step:{step}')")

    @mcp.tool(annotations=Marks(readOnlyHint=False, destructiveHint=True, idempotentHint=True, openWorldHint=False))
    async def run_stop(id: str) -> str:
        """Stop a run of yours. What it finished stays. It is over when its state says so."""
        kind, name = split(id)
        if kind == 'chat':
            raise Refused('A chat cannot be stopped from here.', 'the owner can stop it in the app.')
        ways = [kind] if kind else ['team', 'flow', 'oldteam']
        for kind in ways:
            try:
                if kind == 'team':
                    state = (await call('POST', f'/agent-services/runs/{name}/cancel', body={**V2, 'request_key': key_of('stop', name)}))['run']['status']
                elif kind == 'flow':
                    value = await call('POST', f'/workflow-runs/{name}/stop', body={**FLOW, 'request_key': key_of('stop', name)})
                    state = (value.get('run') or value).get('status', 'stopping')
                else:
                    state = (await call('POST', f'/agent-services/runs/{name}/cancel'))['status']
                break
            except Refused as no:
                if kind == ways[-1] or (no.status != 404 and no.code != 'workflow_contract_required'):
                    raise
        return answer({'id': f'{kind}-{name}', 'state': state}, next=f"run_read(id='{kind}-{name}', wait={WAIT})" if state in WORKING else None)

    return all_runs


async def saved_teams(call):
    rows, cursor = [], ''
    for _ in range(4):
        value = await call('GET', '/teams', params={**V2, 'cursor': cursor, 'limit': 50})
        rows += value['items']
        cursor = value.get('next_cursor') or ''
        if not cursor:
            break
    return rows
