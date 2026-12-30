"""Owner event and waiting feeds, and the narrow PC request decision route."""
import json
import time
from datetime import datetime

from aiohttp import web
from app_state import POSTGRES_POOL_KEY
from core.execution.api import lane_id
from core.execution.attention import describe, readable, SHORT
from core.execution.models import ExecutionError
from core.execution.owner import current_epoch, owner_mapping
from core.execution.pc import PC, SUMMARIES, phone_details
import channel_auth
import logging

log = logging.getLogger(__name__)
router = web.RouteTableDef()


@router.post(channel_auth.PC_DECIDE[1])
async def decide_pc_request(request):
    claims = request.get('user', {})
    if (claims.get('token_type') != 'channel' or claims.get('approvals') != 'decide'
            or channel_auth.is_app(claims) and claims.get('device_role') != 'approve'):
        return channel_auth.refusal('Decide this in the app.')
    denied = channel_auth.check(request)
    if denied is not None:
        return denied
    account = channel_auth.account(request)
    if account is None:
        return channel_auth.refusal('This request has no paired account number; decide this in the app.')
    try:
        body = await request.json()
        if (not isinstance(body, dict) or body.keys() != {'decision'}
                or body['decision'] not in ('allow_once', 'allow_chat', 'allow_folder', 'deny')):
            raise ValueError()
    except (ValueError, TypeError):
        return web.json_response({'error': {'code': 'invalid_args'}}, status=422)
    pool = request.app[POSTGRES_POOL_KEY]
    if pool is None:
        raise web.HTTPServiceUnavailable()
    owner = claims['sub']
    lane = lane_id()
    request_id = request.match_info['request_id']
    receipt = await channel_auth.audit(request, 'pc.decide', {'request_id': request_id, **body})
    try:
        epoch = await current_epoch(lane, owner)
        result = await PC(pool).decide_from_channel(lane, owner, epoch, channel_auth.origin(claims, account),
                                                   request_id, body['decision'])
    except ExecutionError as exc:
        await channel_auth.audit_result(receipt, exc.code)
        return web.json_response({'error': {'code': exc.code}}, status=exc.status)
    await channel_auth.audit_result(receipt, result['status'])
    return web.json_response(result)


def expired(data):
    deadline = data.get('expires_at')
    if deadline is None:
        return False
    try:
        if isinstance(deadline, str):
            deadline = datetime.fromisoformat(deadline).timestamp()
        return deadline <= time.time()
    except (TypeError, ValueError, OverflowError):
        return True


def _attach_about(item):
    # The channel triggers store action_type and cause in the field named
    # summary. Decode that wire convention here, never infer an action from prose.
    kind, data = item['kind'], item['data']
    if (kind in ('builder','question','gate','approval','proposal','pc')
            and data.get('status', 'pending') in ('pending','proposed','open') and expired(data)):
        item.update(status='expired', decidable=False, needs_you=False)
        data['status'] = 'expired'
    if kind == 'approval':
        data = {'action_type': data.get('summary'), 'details': data.get('details')}
    elif kind == 'builder':
        data = {'details': data.get('details')}
    elif kind == 'flag':
        data = {'cause': data.get('summary')}
    if kind not in ('reply', 'receipt') and 'about' not in item:
        item['about'] = describe(kind, data)
    shown = data['details'] if kind == 'approval' else None
    if shown:
        # Both apps print the details as they are. The stored proposal stays in the database.
        shown = item['data']['details'] = readable(data['action_type'], shown)
    if kind == 'approval' and data['action_type'] in ('look_change','work_change'):
        if 'summary' in item:
            # The generic waiting summary includes raw detail values, including CSS.
            item['summary'] = item['about']['title']
        if any(SHORT in f['value'] for f in item['about']['facts']) and shown is not data['details']:
            # The phone shows "text" whole before it lets anyone approve a shortened card.
            # The later lines of a note stand back, so that none of them looks like a line of the request.
            item['data']['text'] = '\n'.join(f'{label}: {value}'.replace('\n', '\n    ') for label, value in shown.items())
    # A phone may announce gates from a run before polling the waiting feed.
    # Keep the original needs_you rows untouched.
    if kind == 'run' and 'seq' in item:
        gates = {w['wait_id']: describe('gate', w) for w in data.get('needs_you', [])
                 if w.get('kind') == 'gate' and w.get('state') == 'open' and not expired(w)}
        if gates:
            item['gate_about'] = gates
    return item


async def follow_conversation(conn, conversation, owner):
    # Take the reader lock before touching follower rows: hourly cleanup
    # and concurrent renewals must use the same lock order.
    await conn.execute('SELECT channel_number_events()')
    await conn.execute('''INSERT INTO channel_follows(conversation_id,owner,last_read) VALUES($1,$2,clock_timestamp())
        ON CONFLICT(conversation_id) DO UPDATE SET owner=EXCLUDED.owner,last_read=EXCLUDED.last_read
        WHERE channel_follows.owner<>EXCLUDED.owner
           OR channel_follows.last_read<clock_timestamp()-interval '1 hour' ''',conversation,owner)


@router.get('/channel/events')
async def events(request):
    if request.get('user',{}).get('token_type') != 'channel':
        raise web.HTTPForbidden()
    import uuid
    try:
        if set(request.query) - {'conversation_id','after','since','through'}:
            raise ValueError()
        conversation = uuid.UUID(request.query['conversation_id'])
        after = int(request.query.get('after','0'))
        since = float(request.query.get('since','0'))
        through = int(request.query['through']) if 'through' in request.query else None
        if after < 0 or since < 0 or (through is not None and through<0):
            raise ValueError()
    except (ValueError,KeyError):
        raise web.HTTPBadRequest()
    pool = request.app[POSTGRES_POOL_KEY]
    if pool is None:
        raise web.HTTPServiceUnavailable()
    owner = request['user']['sub']
    async with pool.acquire() as conn, conn.transaction(isolation='read_committed'):
        # Ownership is checked before following, numbering, or reading anything.
        if not await conn.fetchval('SELECT 1 FROM conversations WHERE id=$1 AND user_id=$2',conversation,owner):
            raise web.HTTPNotFound()
        await follow_conversation(conn, conversation, owner)
        if through is None:
            through = await conn.fetchval('SELECT COALESCE(max(seq),0) FROM channel_events WHERE owner=$1',owner)
        rows = await conn.fetch('''SELECT e.seq,e.kind,e.source_id,
         CASE WHEN e.kind='reply' THEN e.payload || jsonb_build_object('content',m.content)
            || CASE WHEN m.metadata->'failure' IS NOT NULL
                    THEN jsonb_build_object('failure',m.metadata->'failure') ELSE '{}'::jsonb END
        WHEN e.kind='run' THEN e.payload || jsonb_build_object(
            'name',COALESCE(e.payload->>'name',r.workflow_state->'run'->>'name',r.team),
            'summary',COALESCE(r.workflow_state->'run'->'report'->>'summary',
                (SELECT output FROM agent_run_steps s WHERE (s.lane,s.owner,s.run_id)=(r.lane,r.owner,r.id)
                    ORDER BY ordinal DESC LIMIT 1),e.payload->>'summary'))
        ELSE e.payload END AS payload,
        extract(epoch from e.created_at) AS at
        FROM channel_events e JOIN conversations c ON c.id=e.conversation_id AND c.user_id=e.owner
        LEFT JOIN messages m ON m.id=CASE WHEN e.kind='reply'
            AND e.source_id ~* '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
            THEN e.source_id::uuid END AND m.conversation_id=e.conversation_id
        LEFT JOIN agent_runs r ON e.kind='run' AND r.owner=e.owner AND r.id=e.source_id AND r.lane=$6
        WHERE e.owner=$1 AND e.conversation_id=$2 AND e.seq>$3 AND e.created_at>=to_timestamp($4) AND e.seq<=$5
        ORDER BY e.seq LIMIT 100''',owner,conversation,after,since,through,lane_id())
    from core.execution.pc_modes import follow, phone_origin
    origin = phone_origin(request['user'], channel_auth.account(request))
    if origin:
        try:
            await follow(pool, owner, conversation, origin)
        except Exception:
            log.warning('Phone PC follow could not be recorded')
    return web.json_response({'head':str(through),'events':[_attach_about({'seq':str(r['seq']),'kind':r['kind'],'id':r['source_id'],
        'data':json.loads(r['payload']) if isinstance(r['payload'],str) else r['payload'],'at':float(r['at'])}) for r in rows]})



@router.get('/channel/waiting')
async def waiting(request):
    if request.get('user', {}).get('token_type') != 'channel':
        raise web.HTTPForbidden()
    owner = request['user']['sub']
    pool = request.app[POSTGRES_POOL_KEY]
    if pool is None:
        raise web.HTTPServiceUnavailable()
    claims = request['user']
    chat_only = channel_auth.is_app(claims) and claims.get('device_role') != 'approve'
    items = await waiting_items(pool, owner, app=channel_auth.is_app(claims),
                                decide=claims.get('approvals') == 'decide' and not chat_only)
    if chat_only:
        for item in items:
            item['decidable'] = False
    return web.json_response({'items': items, **await pc_state(pool, owner)})


async def pc_state(pool, owner):
    """Whether agents can work on the owner's PC now, and how freely. For the sign on the phone."""
    from core.execution import pc_link
    try:
        entry = await pc_link.stored(pool, lane_id(), owner) if owner_mapping(owner) else None
    except Exception:
        log.warning('PC state left out of the phone waiting feed', exc_info=True)
        entry = None
    if not entry:
        return {}
    link = entry['link']
    return {'pc': {'on': link['on'], 'reachable': pc_link.reachable(entry), 'mode': link['mode'],
                   'paused': bool(link['paused_by']), 'name': link['name']}}


def at(row):
    value = row.get('at')
    return float(value) if value is not None else None


def obj(value):
    return json.loads(value) if isinstance(value,str) else value or {}


def waiting_item(kind, row):
    """One approval, question, Builder request or tool job as the waiting feed lists it."""
    if kind == 'approval':
        details = row['details']
        if isinstance(details, str):
            details = json.loads(details)
        return {'kind': 'approval', 'id': str(row['id']), 'status': 'pending','conversation_id':str(row['conversation_id']) if row.get('conversation_id') else None,
            'summary': str(row['action_type']) + ' ' + ', '.join(str(k) + '=' + str(v)[:80]
                for k, v in list(details.items())[:3])[:240] if isinstance(details, dict) else str(row['action_type']),
            'decidable': True, 'data':{'summary':str(row['action_type']),'details':details,'status':'pending'}, 'at': at(row)}
    if kind == 'question':
        return {'kind': 'question', 'id': row['id'], 'status': 'pending','conversation_id':str(row['conversation_id']) if row.get('conversation_id') else None, 'summary': row['question'], 'decidable': True,
            'data':{'summary':row['question'],'choices':json.loads(row['choices']) if isinstance(row.get('choices'),str) else row.get('choices',[]),
                    'expires_at':row.get('expires_at')},'at':at(row)}
    if kind == 'builder':
        payload = obj(row['payload'])
        data={'summary':row['summary'],'details':obj(row['detail']),'expires_at':row['expires_at'],
              'status':'pending','app_only':isinstance(payload,dict) and payload.get('operation')=='network_request'}
        return {'kind':'builder','about':describe('builder', {'payload':payload, 'detail':data['details']}),
                'id':row['id'],'conversation_id':str(row['conversation_id']),'summary':row['summary'],'status':'pending','data':data,'at':at(row)}
    return {'kind':'job','id':row['job_id'],'summary':'Tool-job proposal','status':'pending',
        'conversation_id':row.get('conversation_id'),
        'data':{**obj(row['payload']),'proposal_digest':row['digest'],'status':'pending'},'at':at(row)}


def decided_card(kind, row):
    """What the waiting feed told about an item, for opening it after the decision."""
    if kind == 'pc':
        details = phone_details(row)  # None: too long for a card, the facts name it.
        ask = {'reason': 'protected'} if row['guarded'] else None
        return {'about': describe('pc', {'operation': row['operation'], 'args': obj(row['args']), 'ask': ask}),
                'data': {'summary': SUMMARIES.get(row['operation'], 'A step on your PC')} | ({'details': details} if details else {})}
    item = _attach_about(waiting_item(kind, row))
    return {'about': item['about'], 'data': item['data']}


async def waiting_items(pool, owner, *, decide, app=False):
    approvals = await pool.fetch("SELECT id,conversation_id,action_type,details,extract(epoch from created_at) AS at FROM approvals WHERE user_id=$1 AND status='pending' ORDER BY created_at DESC,id LIMIT 100", owner)
    questions = await pool.fetch('''SELECT q.id,q.question,q.choices,q.expires_at,q.conversation_id,extract(epoch from q.created_at) AS at FROM chat_questions q JOIN conversations c
        ON c.id=q.conversation_id AND c.user_id=q.user_id
        WHERE q.user_id=$1 AND q.answer IS NULL AND q.expires_at>$2 ORDER BY q.created_at DESC,q.id LIMIT 100''', owner, time.time())
    # Work in progress and work waiting for the owner, plus what finished in the last two days.
    # Never the whole history: this is read every few seconds.
    runs = await pool.fetch('''SELECT id,status,reason,team,request,workflow_state,
        (SELECT output FROM agent_run_steps s WHERE (s.lane,s.owner,s.run_id)=(agent_runs.lane,agent_runs.owner,agent_runs.id)
            ORDER BY ordinal DESC LIMIT 1) AS result_summary,
        extract(epoch from updated_at) AS at FROM agent_runs
        WHERE owner=$1 AND lane=$2
        AND (status IN ('accepted','queued','running','recovering','needs_you','paused','unknown','blocked')
            OR (status IN ('completed','failed','stopped','cancelled','expired')
                AND updated_at > clock_timestamp() - interval '2 days'))
        ORDER BY updated_at DESC,id LIMIT 200''', owner, lane_id())
    flags = await pool.fetch("SELECT id,cause,run_id,revision,extract(epoch from updated_at) AS at FROM agent_flags WHERE owner=$1 AND lane=$2 AND status='open' ORDER BY updated_at DESC,id LIMIT 100", owner, lane_id())
    items = []
    if owner_mapping(owner):
        lane = lane_id()
        try:
            epoch = await current_epoch(lane, owner)
            items.extend(await PC(pool).phone_cards(lane, owner, epoch, decide=decide, app=app))
        except ExecutionError as exc:
            # PC authority is independent of the other Needs you items.
            if exc.status != 503:
                raise
        except Exception:
            # Approvals, questions and runs must still reach the phone when PC cards cannot be read.
            log.warning('PC request cards left out of the phone waiting feed', exc_info=True)

    items += [waiting_item('approval', row) for row in approvals]
    items += [waiting_item('question', row) for row in questions]
    for row in runs:
        task = row.get('request') or {}
        if isinstance(task, str):
            task = json.loads(task)
        workflow = row.get('workflow_state') or {}
        if isinstance(workflow,str): workflow=json.loads(workflow)
        run = workflow.get('run') or {}
        items.append({'kind': 'run', 'id': str(row['id']), 'status': row['status'],
            'conversation_id':run.get('origin_conversation_id') or task.get('conversation_id'),
            'data':{'name':run.get('name',row.get('team')),'status':row['status'],
                'summary':(run.get('report') or {}).get('summary') or row.get('result_summary'),
                'reason':run.get('reason') or row.get('reason'), 'revision':run.get('revision'),
                'needs_you':[w for w in run.get('needs_you',[]) if w.get('state')=='open' and not expired(w)],
                'next_step':'Review the run in the app, then resume it with guidance or stop it.'},
            'summary': str(row.get('team') or 'Run') + ': ' + str(task.get('task') or task.get('goal') or row['id'])[:240]
                + ' (' + row['status'] + ').', 'decidable': False, 'at': at(row)})
    items += [{'kind': 'flag', 'id': str(r['id']), 'status': 'pending',
        'summary': str(r['cause']) + ' for run ' + str(r['run_id']) + '.', 'decidable': True,
        'data':{'summary':str(r['cause']),'revision':r['revision'],'run_id':str(r['run_id']),'status':'open'},'at':at(r)} for r in flags]
    builders = await pool.fetch("SELECT id,conversation_id,summary,detail,expires_at,payload,extract(epoch from created_at) AS at FROM builder_approvals WHERE owner=$1 AND lane=$2 AND state='pending' AND decision_key IS NULL AND expires_at>extract(epoch FROM now()) ORDER BY created_at,id LIMIT 100",owner,lane_id())
    proposals = await pool.fetch("SELECT workflow_coverage->'proposal' AS proposal,extract(epoch from created_at) AS at FROM agent_admission_intents WHERE owner=$1 AND lane=$2 AND workflow_coverage->'proposal'->>'state'='proposed' AND (workflow_coverage->'proposal'->>'expires_at')::timestamptz > clock_timestamp() ORDER BY created_at DESC,id DESC LIMIT 100",owner,lane_id())
    jobs = await pool.fetch("""SELECT p.job_id,p.payload,p.digest,j.run_id,
            r.request->>'conversation_id' AS conversation_id,extract(epoch from j.created_at) AS at
        FROM job_proposals p JOIN tool_jobs j ON (j.lane,j.owner,j.id)=(p.lane,p.owner,p.job_id)
        JOIN agent_runs r ON (r.lane,r.owner,r.id)=(j.lane,j.owner,j.run_id)
        WHERE p.owner=$1 AND p.lane=$2 AND NOT EXISTS(
            SELECT 1 FROM job_decisions d WHERE (d.lane,d.owner,d.job_id)=(p.lane,p.owner,p.job_id))
        ORDER BY j.created_at,p.job_id LIMIT 100""",owner,lane_id())
    items += [waiting_item('builder', row) for row in builders]
    for row in proposals:
        p=obj(row['proposal'])
        items.append({'kind':'proposal','id':p['id'],'summary':str(p.get('coverage',{}).get('definition',{}).get('name','Workflow proposal')),
                      'conversation_id':p.get('origin_conversation_id'),'status':p['state'],'data':p,'at':at(row)})
    items += [waiting_item('job', row) for row in jobs]
    for row in runs:
        w=obj(row.get('workflow_state')).get('run',{})
        for wait in w.get('needs_you',[]):
            if wait.get('kind')=='gate' and wait.get('state')=='open' and not expired(wait):
                items.append({'kind':'gate','id':wait['wait_id'],'summary':str(wait.get('prompt') or 'Continue the workflow?'),
                    'status':'pending','data':{**wait,'run_id':str(row['id']),'revision':w['revision']},'at':at(row)})
    if app:
        origins = {i["id"]: i.get("conversation_id") for i in items if i["kind"] == "run"}
        decisions = {row["run_id"] for row in jobs}
        for item in items:
            if item["kind"] in {"gate", "flag"}:
                run_id = item["data"]["run_id"]
                item["conversation_id"] = origins.get(run_id)
                decisions.add(run_id)
        ids = {str(i["conversation_id"]) for i in items if i.get("conversation_id")}
        chats = {}
        if ids:
            records = await pool.fetch("""SELECT id,title,face_id FROM conversations
                WHERE user_id=$1 AND id::text=ANY($2::text[]) AND NOT is_archived""", owner, list(ids))
            chats = {str(r["id"]): dict(id=str(r["id"]), title=r["title"], face_id=r["face_id"]) for r in records}
        for item in items:
            item["chat"] = chats.get(str(item.get("conversation_id")))
            item["needs_you"] = item.get("status") in {"pending", "needs_you", "proposed"} and not (
                item["kind"] == "run" and item["id"] in decisions)
    # One order for every device: what has waited longest comes first.
    items.sort(key=lambda item: (item.get('at') is None, item.get('at') or 0))
    return [_attach_about(item) for item in items
            if item.get('status') not in ('pending','proposed') or not expired(item['data'])]
