"""Sentence projections and thin adapters to the app's work operations."""
from datetime import datetime, timezone
import math
import re
import time
from urllib.parse import quote
import uuid


REASONS = {
    'review_policy_requires_explicit_same_model_choice': 'The review would use the same model that did the work; review this choice in the app',
    'canonical_model_identity_unavailable': 'Bob cannot confirm that these are different models',
    'workflow_turn_adapter_unavailable': 'This model cannot run workflow stages in this build',
    'execution_storage_unavailable': 'Run storage is unavailable right now',
    'owner_stopped': 'You stopped the run', 'owner_rejected': 'You did not approve it',
    'unit_blocked': 'A planned item could not be finished',
    'worker_outcome_unknown': 'The worker stopped responding; inspect the work before retrying',
}


def short(identifier):
    return str(identifier)[:8]


def words(value, fallback=''):
    """Only selected prose leaves reach the phone. Structured values stay in the app."""
    if not isinstance(value, (str, int, float)) or isinstance(value, bool):
        return fallback
    text = REASONS.get(str(value), str(value))
    if any(c in text for c in '{}') or re.search(r'"[^"\n]+"\s*:', text) or re.search(r'Traceback|\b\w*(?:Error|Exception)\b',text):
        return fallback or 'More in the app.'
    text = re.sub(r'\b[0-9a-f]{8}-[0-9a-f-]{27,}\b', lambda m: short(m[0]), text, flags=re.I)
    text = re.sub(r'\b[0-9a-f]{16,}\b', lambda m: short(m[0]), text, flags=re.I)
    text = re.sub(r'\b\d{10,}(?:\.\d+)?\b', 'a time shown in the app', text)
    return text.replace('_', ' ')


def duration(value):
    try:
        seconds = float(value)
        if not math.isfinite(seconds) or seconds <= 0: return 'no limit set'
    except (TypeError, ValueError):
        return 'no limit set'
    if seconds < 60: return str(math.ceil(seconds))+' seconds'
    if seconds < 3600: return str(math.ceil(seconds/60))+' minutes'
    return str(round(seconds/3600, 1)).removesuffix('.0')+' hours'


def literal_excerpt(value, limit=1800):
    """A command/path/diff is quoted exactly up to its cut, never rewritten."""
    if not isinstance(value,str): return ''
    hidden=re.search(r'[{}]|"[^"\n]+"\s*:|\b\d{10,}\b|\b[0-9a-f]{16,}\b|\b[0-9a-f]{8}-[0-9a-f-]{27,}\b|Traceback|\b\w*(?:Error|Exception)\b',value,re.I)
    end=min(limit,hidden.start() if hidden else len(value))
    return value[:end]+('… more in the app.' if end<len(value) else '')


def expiry(value, now=None):
    try:
        at = float(value)
    except (ValueError, TypeError):
        try:
            date = datetime.fromisoformat(str(value).replace('Z','+00:00'))
            at = (date if date.tzinfo else date.replace(tzinfo=timezone.utc)).timestamp()
        except (ValueError, TypeError): return 'Expiry is shown in the app.'
    left = at - (time.time() if now is None else now)
    return 'This expired.' if left <= 0 else 'Expires in '+duration(left)+'.'


def stage_lines(stages, agents, bindings, offset=0):
    def binding(alias):
        agent = agents.get(alias, {})
        b = bindings.get(alias, {})
        model = b.get('model') if isinstance(b, dict) else b
        return words(agent.get('face_id', alias)).capitalize()+' using '+words(model, 'a model not yet reported')
    pending = list(stages); ordered=[]; done=set()
    while pending:
        ready = [s for s in pending if not isinstance(s,dict) or all(d in done for d in s.get('depends_on',[]))]
        ready.sort(key=lambda s:s.get('id','') if isinstance(s,dict) else s)
        if not ready: ready = pending[:1]
        s=ready[0]; pending.remove(s); ordered.append(s)
        if isinstance(s,dict): done.add(s.get('id'))
    lines=[]
    labels={'agent':'Agent work','repair':'Build, review and fix','foreach':'Work on each planned item','check':'Run checks','gate':'Your review','report':'Report'}
    for s in ordered:
        if isinstance(s,str): text=words(s)
        else:
            text=labels.get(s.get('kind'),words(s.get('kind'),'Work'))
            if s.get('agent'): text+=': '+binding(s['agent'])
            for role in ('build','review','fix'):
                if s.get(role): text+='; '+role.capitalize()+': '+binding(s[role]['agent'])
            if s.get('prompt'): text+=': '+words(s['prompt'])
        lines.append(str(offset+len(lines)+1)+'. '+text+'.')
        if isinstance(s,dict) and s.get('body'):
            lines.extend(stage_lines(s['body'], agents, bindings,offset+len(lines)))
    return lines


def render_about(about):
    """Both phone transports display the server's words without reclassifying."""
    lines = [about['title']]
    lines.extend(f"{row['label']}: {row['value']}" for row in about['facts'])
    lines.append(('Risky' if about['risk'] == 'risky' else 'Low risk') + ' — ' + about['risk_reason'])
    if about.get('says'):
        lines.append('The agent says: ' + about['says'])
    return '\n'.join(lines)


def describe(item, *, prefix='/'):
    kind, identifier, d = item['kind'], short(item['id']), item.get('data',item)
    about = item.get('about')
    body = render_about(about) if about else None
    if kind == 'pc':
        lines = ['PC request ' + identifier, body or d['summary'] + '.',
                 'Agent: ' + d['agent'], 'PC: ' + d['host']]
        if d['details']:
            lines.append('```text\n' + d['details'] + '\n```' if prefix == '!' else d['details'])
        status = d['status']
        if status == 'pending':
            expires = datetime.fromtimestamp(d['expires_at'], tz=timezone.utc)
            lines.append('Expires ' + expires.strftime('%Y-%m-%d %H:%M:%S UTC') + '.')
            lines.append('The Windows app must be connected to run this request. Bob cannot check its connection here.')
            if d['app_only']:
                lines.append('This request needs the Windows app.')
            elif d['decidable']:
                if d['needs_folder_scope']:
                    lines.append('The Windows app checks the path and asks on the PC for protected actions.')
                lines.append('Approve only this request or reject it.')
                lines.append(prefix + 'approve ' + item['id'] + ' or ' + prefix + 'reject ' + item['id'] + '.')
            else:
                lines.append('This request is waiting. Decide in the Windows app.')
        else:
            lines.append({'awaiting_pc': 'One-time decision recorded. Waiting for the Windows app to pick up the request.',
                          'running': 'The Windows app claimed the request. Waiting for its result.',
                          'done': 'The Windows app reported completion.', 'denied': 'Rejected.',
                          'expired': 'This request expired.', 'stopped': 'This request was stopped.',
                          'failed': 'The Windows app reported a failure.',
                          'unknown': 'The outcome is unknown. Check the Windows app before retrying.'}[status])
            if d.get('decision_channel'):
                lines.append('Decision recorded in ' + d['decision_channel'].title() + '.')
        return '\n'.join(lines)
    if kind=='reply':
        content = d.get('content')
        if problem := d.get('failure'):
            return (content + '\n\n' if problem['partial'] and content else '') + problem['text']
        return content or 'The reply is available in the app.'
    if kind=='proposal':
        c=d.get('coverage') or {}; definition=c.get('definition') or {}
        lines=[body or words(definition.get('name'),'Workflow')+' ('+identifier+')']
        lines+=stage_lines(definition.get('stages',[]),definition.get('agents',{}),c.get('bindings',{}))
        review=c.get('review') or {}
        policies={'any':'Any model may review the work.', 'different_model':'A different model must review the work.', 'different_family':'A different model family must review the work.'}
        reviewers=[words(a.get('face_id',alias)).capitalize()+' using '+words((c.get('bindings',{}).get(alias) or {}).get('model'),'a model not yet reported')
                   for alias,a in definition.get('agents',{}).items() if 'review' in alias or a.get('face_id')=='reviewer']
        lines.append('Reviewer: '+(', '.join(reviewers) if reviewers else 'shown in the stages above')+'. '+policies.get(review.get('policy'),''))
        b=c.get('budget') or {}
        calls=b.get('calls',b.get('start_calls'))
        lines.append('Budget: '+(str(calls)+' model calls' if calls is not None else 'no limit set')+'; active work: '+duration(b.get('active_seconds'))+'; checks: '+duration(b.get('job_seconds'))+'.')
        w=c.get('workspace') or {}
        if isinstance(w,str): w={'path_label':w}
        lines.append('Work will take place in '+words(w.get('path_label',w.get('path',w.get('create'))),'the workspace shown in the app')+'.')
        lines.append(expiry(d.get('expires_at')))
        if c.get('grant_expires_at'): lines.append('Work permission: '+expiry(c['grant_expires_at']).lower())
        if c.get('checks_notice'): lines.append(words(c['checks_notice']))
        lines.extend(words(r)+'.' for r in d.get('reasons',[]) if words(r))
        if review.get('policy_met') is False: lines.append('The review policy cannot be met. Review the model choice in the app.')
        lines+=['The full card is in the app.', prefix+'start '+identifier+' to start; '+prefix+'reject '+identifier+' for Not now.']
        return '\n'.join(lines)
    if kind=='question':
        choices=[words(c.get('label',c.get('value'))) if isinstance(c,dict) else words(c) for c in d.get('choices',[])]
        return 'Question '+identifier+': '+(body or words(d.get('summary'), 'Bob has a question for you.'))+'\n'+'\n'.join('- '+c for c in choices)+'\n'+prefix+'answer '+identifier+' your answer. '+expiry(d.get('expires_at'))
    if kind=='run':
        status=words(d.get('status',item.get('status')),'unknown')
        if body:
            lines = ['Run ' + identifier, body]
            if status in {'blocked','failed','unknown','paused','needs you'}:
                lines.append('Review the run in the app, then resume it with guidance or stop it.')
            return '\n'.join(lines)
        lines=[words(d.get('name'),'Run')+' '+identifier+' is '+status+'.']
        if words(d.get('summary',item.get('summary'))): lines.append(words(d.get('summary',item.get('summary'))))
        if words(d.get('reason')): lines.append(words(d['reason'])+'.')
        if status in {'blocked','failed','unknown','paused','needs you'}:
            lines.append(words(d.get('next_step'),'Review the run in the app, then resume it with guidance or stop it.'))
        for wait in d.get('needs_you',[]):
            if wait.get('state')=='open': lines.append(words(wait.get('prompt',wait.get('summary')),'Your review is needed in the app.'))
        return '\n'.join(lines)
    if kind=='receipt':
        r=d.get('result') or {}
        return words(r.get('summary',r.get('message')),'The work result is available in the app.') if isinstance(r,dict) else words(r,'The work result is available in the app.')
    labels={'approval':'Approval','builder':'Builder approval','job':'Tool work','gate':'Your review','flag':'Run needs attention'}
    if body:
        lines = [labels.get(kind, 'Review') + ' ' + identifier, body]
    else:
        # Existing cached cards and older gateways have no server description.
        summary=d.get('summary',d.get('prompt'))
        if kind=='approval':
            summary={'email_send':'Send the drafted email.','email_reply':'Send the drafted reply.',
                'form_submit':'Submit the completed form.','purchase':'Place the proposed order.',
                'file_delete':'Delete the proposed files.','shell_dangerous':'Run the proposed shell command.',
                'cc_edit':'Apply the proposed code changes.','task_approval':'Carry out the proposed task.',
                'merge_to_main':'Merge the reviewed changes into the main branch.',
                'forest_archive':'Archive this program and keep its files.',
                'forest_fork':'Create the proposed program branch.',
                'forest_experiment':'Run the proposed experiment.',
                'forest_crystallize':'Save the proposed reusable result.'}.get(summary,summary) if isinstance(summary,str) else None
        if kind=='job': summary='Review the proposed workspace changes.'
        lines=[labels.get(kind,'Review')+' '+identifier+': '+words(summary,'Review this action in the app.')]
    if not body or kind=='builder':
        detail=d.get('details') or d.get('changes') or d
        if isinstance(detail,dict):
            for key,label in [('command','Run this command: '),('path','Change this file: '),('diff','Proposed change:\n')]:
                text=literal_excerpt(detail.get(key))
                if text:
                    lines.append(label+text)
            if not body:
                for key,label in [('to','Send to: '),('subject','About: '),('action','Proposed action: '),
                        ('reason','Why: '),('rationale','Why: '),('description','')]:
                    text=words(detail.get(key))
                    if text:
                        lines.append(label+text[:1800]+('… more in the app.' if len(text)>1800 else ''))
            files=detail.get('files',detail.get('file_paths',[]))
            if isinstance(files,list):
                for file in files[:6]:
                    path=literal_excerpt(file.get('path')) if isinstance(file,dict) else literal_excerpt(file)
                    operation={'create':'Create','delete':'Delete','replace':'Replace'}.get(file.get('operation'),'Change') if isinstance(file,dict) else 'Change'
                    if path: lines.append(operation+' '+path+'.')
                if len(files)>6 or detail.get('diff_truncated'): lines.append('More changes are shown in the app.')
    if kind=='flag':
        lines+=['Mark inspected records that you checked the failure.', 'Resume with guidance records your advice for recovery.', 'Cancel records that you want the work ended. These choices record a decision; use the run controls to resume or stop it.', prefix+'resolve '+identifier+' inspected|resume_with_guidance|cancel your guidance.']
    elif d.get('status','pending')!='pending':
        lines.append({'allowed':'Approved.','approved':'Approved.','denied':'Rejected.','rejected':'Rejected.',
            'expired':'This expired.'}.get(d['status'],'This decision was recorded.'))
    else:
        lines.append('Your review is needed to accept or reject these changes. This records a proposal decision.' if kind=='job' else
            'Your approval is needed before this work can proceed.' if kind!='gate' else 'The workflow is waiting for your review before it continues.')
        lines.append('Decide this in the app.' if d.get('app_only') else prefix+'approve '+identifier+' or '+prefix+'reject '+identifier+'.')
    if d.get('expires_at') is not None: lines.append(expiry(d['expires_at']))
    if d.get('execution_state') and d['execution_state']!='pending':
        lines.append({'running':'The approved work is running.','completed':'The approved work finished.',
            'unknown':'The outcome is unknown. Inspect the work in the app before retrying.'}.get(d['execution_state'],'Review the execution result in the app.'))
    result=d.get('result')
    if isinstance(result,dict):
        receipt=result.get('receipt') or {}
        summary=words(result.get('summary',result.get('message'))) or (words(receipt.get('text')) if isinstance(receipt,dict) else '')
        if summary: lines.append(summary)
        if result.get('status') in {'failed','blocked','unknown','error'}:
            lines.append('The approved work could not finish. Review the result in the app before retrying.')
    return '\n'.join(lines)

def actions(item):
    k, d = item['kind'],item.get('data',{})
    if d.get('app_only'): return []
    if k == 'pc':
        return [('Approve once','approve'), ('Reject','reject')] if d['decidable'] and d['status'] == 'pending' else []
    if k=='proposal':
        return [('Start','start'),('Not now','dismiss')] if d.get('state')=='proposed' and d.get('runnable') else []
    if k=='question':
        return [(words(c.get('label',c.get('value',''))) if isinstance(c,dict) else words(c),
            'answer:'+str(c.get('value',c.get('label',''))) if isinstance(c,dict) else 'answer:'+str(c))
            for c in d.get('choices',[])]
    if k in {'approval','builder','job'} and d.get('status','pending')=='pending':
        return [('Approve once' if k=='builder' else 'Approve','approve'),('Reject','reject')]
    if k=='flag' and d.get('status')=='open': return [('Mark inspected','inspected')]
    if k=='gate': return [('Approve','approve'),('Reject','reject')]
    return []


async def act(gateway, item, action, answer=None):
    k, identifier, d = item['kind'],str(item['id']),item.get('data',{})
    ident=quote(identifier,safe='')
    key=uuid.uuid4().hex
    if action=='dismiss': return {'status':'Not now; nothing started.'}
    if k == 'pc':
        if d['app_only']:
            raise ValueError('This request needs the Windows app.')
        if action not in ('approve', 'reject'):
            raise ValueError('Choose Approve once or Reject.')
        return await gateway.request('POST', '/channel/pc-requests/' + ident + '/decide',
                                     {'decision': 'allow_once' if action == 'approve' else 'deny'})
    if k=='approval': return await gateway.decide(identifier,action)
    if k=='question':
        return await gateway.request('POST','/chat/questions/'+ident+'/answer',{'answer':answer or action.removeprefix('answer:')})
    if k=='builder':
        return await gateway.request('POST','/api/builder/approve',{'contract_version':2,'approval_id':identifier,
            'decision':'allow_once' if action=='approve' else 'deny','request_key':key})
    if k=='job':
        p=await gateway.request('GET','/api/tool-jobs/'+ident+'/proposal?contract_version=2')
        return await gateway.request('POST','/api/tool-jobs/'+ident+'/proposal/decision',{'contract_version':2,
            'decision':'approve' if action=='approve' else 'deny','expected_revision':p['revision'],
            'proposal_digest':p.get('proposal_digest',p.get('digest')),'request_key':key})
    if k=='proposal':
        if action!='start': return {'status':'Not now; nothing started.'}
        p=(await gateway.request('GET','/workflow-proposals/'+ident+'?contract_version=1'))['proposal']
        # Bind the press to the card actually shown, not a freshly changed proposal.
        if p['digest']!=d.get('digest') or p['revision']!=d.get('revision') or p['state']!='proposed':
            raise ValueError('Proposal changed or expired; review its current card.')
        return await gateway.request('POST','/workflow-proposals/'+ident+'/start',{'contract_version':1,
            'proposal_revision':d['revision'],'proposal_digest':d['digest'],
            'allow_same_model_review':False,'request_key':key})
    if k=='gate':
        return await gateway.request('POST','/workflow-runs/'+quote(d['run_id'],safe='')+'/gates/'+ident,
            {'contract_version':1,'decision':action,'expected_revision':d['revision'],'request_key':key})
    if k=='flag':
        return await gateway.request('POST','/agent-services/flags/'+ident+'/resolve',
            {'contract_version':2,'decision':action,'guidance':answer or 'Owner inspected this failure from the phone.',
             'expected_revision':d['revision'],'request_key':key})
    raise ValueError('Decide this in the app.')


async def control(gateway, identifier, action, text=None, team=False):
    ident=quote(identifier,safe=''); key=uuid.uuid4().hex
    if team:
        if action=='message': return await gateway.request('POST','/agent-services/runs/'+ident+'/messages',{'content':text})
        body={'contract_version':2,'request_key':key}
        if action=='stop':
            from .gateway_client import GatewayError
            try:
                return await gateway.request('POST','/agent-services/runs/'+ident+'/cancel',body)
            except GatewayError as exc:
                if exc.code not in {'not_found','run_not_found'}: raise
                return await gateway.request('POST','/agent-services/runs/'+ident+'/cancel',{})
        p=await gateway.request('GET','/agent-services/runs/'+ident+'?contract_version=2')
        if action=='resume': body['expected_revision']=p.get('run',p)['revision']
        return await gateway.request('POST','/agent-services/runs/'+ident+'/'+('cancel' if action=='stop' else action),body)
    p=(await gateway.request('GET','/workflow-runs/'+ident+'?contract_version=1'))['run']
    body={'contract_version':1,'request_key':key}
    if action in {'pause','resume'}: body['expected_revision']=p['revision']
    if action=='resume' and p.get('status')=='needs_you':
        waits=[w for w in p.get('needs_you',[]) if w.get('kind')=='recovery' and w.get('state')=='open']
        if len(waits)==1: body['wait_id']=waits[0]['wait_id']
    if action=='message':
        from .gateway_client import GatewayError
        stages=[s for s in p.get('stages',[]) if s.get('kind')=='agent' and s.get('state') in {'running','waiting','pending','queued'}]
        active=[s for s in stages if s.get('state') in {'running','waiting'}]
        if text and text.startswith('stage='):
            target,_,text=text.partition(' ');stage=target[6:]
        elif len(active)==1:
            stage=active[0]['key']
        elif len(stages)==1:
            stage=stages[0]['key']
        else:
            raise GatewayError('Choose a stage: /message '+identifier+' stage=key your words; available: '+', '.join(s['key'] for s in stages))
        body.update(text=text,stage_key=stage)
    return await gateway.request('POST','/workflow-runs/'+ident+'/'+('messages' if action=='message' else action),body)
