"""Bounded workflow observations for model tools."""
from collections import Counter
import json
import re

from .models import ExecutionError, canonical, digest, wire_integers

RESPONSE_CHARS = 20_000
# A little slack for outer tool formatting.
PAGE_CHARS = 19_500
DETAIL_CHARS = 8_000
STAGE_FIELDS = ('key','unit','face','model','state','started_at','finished_at','reason','tool_calls','applied')


def size(value):
    return len(json.dumps(wire_integers(value)))


def short(value, limit):
    if value is None:
        return None
    value = str(value)
    if len(canonical(value)) <= limit:
        return value
    # JSON-escaped length, including control characters and non-ASCII text.
    lo, hi = 0, min(len(value),limit)
    while lo < hi:
        mid = (lo+hi+1)//2
        if len(canonical(value[:mid]+'...')) <= limit:
            lo = mid
        else:
            hi = mid-1
    return value[:lo]+'...'


def _stage_row(stage, record):
    aliases = record['coverage']['definition']['agents']
    model = next(iter(reversed(stage.get('actual_models') or [])), stage.get('binding') or {})
    history = (record['run'].get('history') or {}).get('units',{})
    unit = history.get(stage.get('foreach_parent','')+'/'+str(stage.get('unit_id')), {})
    applied = stage.get('applied') or (stage.get('access')=='write' and unit.get('progress',{}).get('applied'))
    return [stage['key'],short(stage.get('unit_id'),48),
            short(stage.get('face') or aliases.get(stage.get('agent_alias'),{}).get('face_id'),28),
            short(model.get('provider_reported_model') or model.get('model'),64),
            stage['state'],short(stage.get('started_at'),38),short(stage.get('finished_at'),38),
            short(stage.get('reason'),72),max(stage.get('tool_calls',0),len(stage.get('receipts',[]))),bool(applied)]


def _after(items, key, field):
    if key is None:
        return items
    for index, item in enumerate(items):
        if item[field] == key:
            return items[index+1:]
    raise ExecutionError('invalid_cursor')


def _child_row(child):
    model = child.get('model') or {}
    return {'id': child['id'], 'stage_key': child['stage_key'], 'unit': short(child.get('unit'),48),
            'state': child['state'], 'face': short(child.get('face'),28), 'model': short(model.get('model'),64),
            'attempt':child.get('attempt'),'applied':bool(child.get('progress',{}).get('applied')),
            'reason':short(child.get('reason'),72),'output_artifact_id':child.get('output_artifact_id'),
            'details_omitted':True}


def run_summary(record, args, children, spend):
    run = record['run']
    stages = run['stages']
    report = run.get('report')
    waits = [w for w in run['needs_you'] if w.get('state')=='open']
    w = {k:run.get(k) for k in ('id','status','revision','event_seq')}
    w.update(reason=short(run.get('reason'),240), stages=[], stage_fields=STAGE_FIELDS,
             next_stage_cursor=None, next_wait_cursor=None, needs_you=[],
             counts={'stages':dict(Counter(s['state'] for s in stages)), 'waiting':len(waits)},
             budget=run['budget'], spend=spend,
             report={'artifact_id':report['artifact_id'],'digest':report['digest']} if report else None)
    if 'notification_mode' in run:
        w.update(notification_mode=run['notification_mode'], notification_revision=run['notification_revision'])
    value = {'view':'summary','run':w}
    answers = {'approval':'Use the Builder approval card in the app.',
               'question':'Answer the question in the stage conversation.',
               'gate':'Answer the workflow gate in the app.',
               'recovery':'Use Resume or Stop on the recovery card in the app.'}
    for wait in _after(waits,args.get('wait_cursor'),'wait_id'):
        view = {k:wait.get(k) for k in ('wait_id','stage_key','kind','record_id','conversation_id','revision')}
        view.update(how_to_answer=answers.get(wait['kind'],'Use the Needs you card in the app.'),
                    prompt=short(wait.get('prompt'),200))
        w['needs_you'].append(view)
        if size(w['needs_you']) > 3_500:
            w['needs_you'].pop()
            w['next_wait_cursor']=w['needs_you'][-1]['wait_id']
            break

    w['children'] = {**children,'items':[]}
    for child in children['items']:
        w['children']['items'].append(child if size(child)<=2_800 else _child_row(child))
        if size(w['children']['items']) > 4_500:
            w['children']['items'].pop()
            w['children']['next_cursor']=w['children']['items'][-1]['id']
            break

    candidates = _after(stages,args.get('stage_cursor'),'key')
    for s in candidates:
        old_cursor = w['next_stage_cursor']
        w['stages'].append(_stage_row(s,record))
        w['next_stage_cursor']=s['key']
        if size(value) > PAGE_CHARS:
            w['stages'].pop()
            w['next_stage_cursor']=old_cursor
            break
    if len(w['stages']) == len(candidates):
        w['next_stage_cursor']=None
    return bounded(value)


def bounded(value):
    if size(value) > RESPONSE_CHARS:
        raise ExecutionError('workflow_view_too_large',413)
    return value


def detail_page(data, cursor, **head):
    # Slice one canonical JSON document. Offsets preserve even a single large
    # answer or tool receipt. A changed document invalidates its old cursor.
    body = canonical(data)
    signature = digest([head,body])
    offset = 0
    if cursor is not None:
        match = re.fullmatch(r'([0-9a-f]{64}):([1-9][0-9]{0,9})',cursor) if isinstance(cursor,str) else None
        if not match or match[1] != signature or int(match[2]) >= len(body):
            raise ExecutionError('invalid_cursor')
        offset = int(match[2])
    end = min(len(body),offset+DETAIL_CHARS)
    return bounded({**head,'format':'json','chunk_chars':DETAIL_CHARS,'offset':offset,
                    'chunk':body[offset:end],'next_cursor':f'{signature}:{end}' if end<len(body) else None})


def event_page(rows, limit, after):
    events = []
    for row in rows[:limit]:
        payload = row['payload']
        if size(payload) > 525:
            payload = {k:short(payload[k],250 if k=='content' else 73)
                       for k in ('type','content','phase','tool','status','reason') if k in payload}
            payload['omitted'] = True
        event = {**{k:row.get(k) for k in ('seq','revision','at','kind','stage_key','conversation_id','request_id')},
                 'payload':payload}
        events.append(event)
    return bounded({'events':events,'next_seq':events[-1]['seq'] if events else (after or 0),
                    'has_more':after is not None and len(rows)>limit})
