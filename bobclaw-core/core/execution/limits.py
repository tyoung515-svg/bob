"""Read-only lane limits registry. No storage, provider calls, or setting writes.

Policy consumers use value(); catalog adapters observe other processes at their
existing authenticated boundary. Unmigrated consumers have source readers in the
inventory, never an invented effective setting. All changes apply to future
admissions; a workflow's coverage/grant remains its frozen snapshot.
"""
from __future__ import annotations

import ast
import hashlib
import importlib
import json
import math
import os
import re
from pathlib import Path
from functools import lru_cache

ROOT = Path(__file__).resolve().parents[3]
REPRESENTATION_MAX = 9223372036854775807
REVISION = 'limits/1'
SPECS = {}


def _policy(name, default, unit, enforcers, *, old=None, env=None, nullable=False,
            process='core', representation_max=REPRESENTATION_MAX):
    SPECS[name] = dict(name=name, default=default, old_default=old,
        unit=unit, type='number' if unit == 'USD' else 'integer', env=env,
        nullable=nullable, process=process, enforcers=enforcers.split(','),
        registry_backed=True, representation_max=representation_max)


for name, default, old, unit, env, consumer in [
    ('builder.version_bytes',8*1024**3,None,'bytes/project','BOB_BUILDER_VERSION_BYTES','builder/versions.py:scan'),
    ('builder.reserve_bytes',10*1024**3,None,'bytes','BOB_BUILDER_RESERVE_BYTES','builder/versions.py:Versions.capture'),
    ('workflow.import_files',50000,None,'files',None,'execution/child_workspaces.py:imported'),
    ('workflow.import_bytes',1073741824,None,'bytes',None,'execution/child_workspaces.py:imported'),
    ('workflow.import_file_bytes',67108864,None,'bytes/file',None,'execution/child_workspaces.py:imported'),
    ('workflow.git_seconds',120,None,'seconds/command',None,'execution/child_workspaces.py:History.git'),
    ('workflow.history_lock_seconds',5,None,'seconds/acquisition',None,'execution/child_workspaces.py:History.exclusive'),
    ('workflow.search_seconds',30,None,'seconds/search',None,'execution/child_workspaces.py:History.search'),
    ('workflow.changed_paths',100,None,'paths',None,'execution/child_workspaces.py:History.apply'),
    ('workflow.review_page',100,None,'paths/page',None,'execution/workflow_controller.py:frozen_read'),
    ('workflow.child_depth',1,1,'edges',None,'execution/workflow_children.py:validate_child'),
    ('workflow.child_page',50,50,'children',None,'execution/workflow_children.py:wf_children'),
    ('workflow.wait_capacity',256,100,'waits/run',None,'execution/workflow_children.py:wf_spawn_child,execution/workflow_store.py:wf_open_wait'),
    ('workflow.serial_children',1,1,'children',None,'execution/workflow_controller.py:stages'),
    ('workflow.child_job_receipt_grace',30,30,'seconds',None,'execution/job_store.py:select,execution/job_store.py:_settle'),
    ('workflow.controllers',4,2,'controllers','BOB_WORKFLOW_RUN_CONTROLLER_LIMIT','execution/workflow_controller.py:capacity'),
    ('workflow.turn_seconds',7200,1800,'seconds','BOB_WORKFLOW_TURN_SECONDS','execution/workflow_controller.py:remaining'),
    ('workflow.tool_rounds',400,100,'rounds','BOB_WORKFLOW_TOOL_ROUNDS','execution/agent_turn.py:run'),
    ('workflow.proposal_ttl',3600,900,'seconds',None,'execution/workflows.py:_propose'),
    ('workflow.top_stages',128,32,'stages',None,'execution/workflow_schema.py:validate'),
    ('workflow.body_stages',64,16,'stages',None,'execution/workflow_schema.py:validate'),
    ('workflow.static_leaves',1024,128,'leaves',None,'execution/workflow_schema.py:validate'),
    ('workflow.expanded_leaves',16384,4096,'leaves','BOB_WORKFLOW_MAX_EXPANDED_LEAVES','execution/workflow_schema.py:validate,execution/workflows.py:coverage'),
    ('workflow.definition.agents',64,16,'agents',None,'execution/workflow_schema.py:validate'),
    ('workflow.definition.inputs',64,16,'inputs',None,'execution/workflow_schema.py:validate'),
    ('worker.queue_principal',128,32,'jobs',None,'execution/job_store.py:JobStore'),
    ('worker.queue_lane',1024,256,'jobs',None,'execution/job_store.py:JobStore'),
    ('chat.rounds.default',100,25,'rounds','BOB_TOOL_LOOP_MAX_ROUNDS','config.py:TOOL_LOOP_MAX_ROUNDS,nodes/execute.py:tool_loop'),
    ('chat.rounds.assistant',200,50,'rounds',None,'faces/registry.py:_load_file,nodes/execute.py:tool_loop'),
    ('chat.rounds.planner',200,50,'rounds',None,'faces/registry.py:_load_file,nodes/execute.py:tool_loop'),
    ('chat.rounds.builder',400,100,'rounds',None,'faces/registry.py:_load_file,nodes/execute.py:tool_loop'),
    ('question.chars',1000,199,'characters',None,'tools/ask.py:_ask_question'),
    ('chat.tool_result.chars',50000,None,'characters/result','BOB_TOOL_RESULT_CHARS','tools/results.py:fit'),
    ('chat.tool_result.lines',2000,None,'lines/result',None,'tools/results.py:fit'),
    ('chat.tool_result.line_chars',2000,None,'characters/line',None,'tools/results.py:fit,tools/results.py:result_read'),
    ('chat.cli.prompt_tokens',150000,None,'estimated tokens/prompt','BOB_CLI_PROMPT_TOKENS','context/cli.py:fit_turn'),
    ('chat.tool_results.turn_chars',200000,None,'characters/turn','BOB_TOOL_RESULTS_TURN_CHARS','tools/results.py:TurnBudget'),
    ('chat.history.tool_chars',160000,None,'characters','BOB_HISTORY_TOOL_CHARS','tools/results.py:prune_threshold'),
    ('chat.history.keep_rounds',4,None,'rounds',None,'nodes/execute.py:tool_loop'),
    ('chat.history.stub_min_chars',1200,None,'characters/result',None,'tools/results.py:hygiene'),
    ('chat.history.stub_arg_chars',2000,None,'characters/argument',None,'tools/results.py:hygiene'),
    ('chat.history.clear_at_least_chars',16000,None,'characters',None,'tools/results.py:hygiene'),
    ('chat.history.ledger_chars',2000,None,'characters/turn',None,'tools/results.py:ledger'),
    ('chat.history.ledger_turns',3,None,'turns',None,'tools/results.py:ledger_note'),
    ('chat.result_handles.keep_seconds',604800,86400,'seconds','BOB_RESULT_HANDLE_SECONDS','tools/results.py:_sweep'),
    ('chat.result_handles.lane_bytes',1073741824,None,'bytes','BOB_RESULT_HANDLE_LANE_BYTES','tools/results.py:_sweep'),
    # Local models: small windows and a full prefill on every prefix change.
    ('chat.local.tool_result.chars',12000,None,'characters/result',None,'tools/results.py:fit'),
    ('chat.local.tool_results.turn_chars',60000,None,'characters/turn',None,'tools/results.py:TurnBudget'),
    ('chat.local.history.keep_rounds',2,None,'rounds',None,'tools/results.py:policy_for'),
]:
    _policy(name, default, unit, consumer, old=old, env=env)
for key, default, unit, consumer in [
    ('pending_timers_per_conversation', 128, 'timers/conversation', 'execution/wake_store.py:create_timer'),
    ('autonomous_turns_per_hour', 60, 'starts/hour', 'execution/wake_store.py:claim_ready,execution/wake_store.py:mark_dispatched'),
    ('autonomous_turns_per_owner_epoch', 200, 'starts/owner epoch', 'execution/wake_store.py:claim_ready,execution/wake_store.py:mark_dispatched'),
    ('timer_note_bytes', 2048, 'bytes', 'execution/wake_store.py:create_timer'),
    ('turn_note_bytes', 12288, 'bytes', 'execution/wake_store.py:claim_ready'),
    ('poll_seconds', 1, 'seconds', 'wake worker (WK3/WK4)'),
    ('coalesce_seconds', 2, 'seconds', 'execution/wake_store.py:claim_ready'),
    ('compose_lease_seconds', 20, 'seconds', 'composer lease (deferred by A3)'),
    ('retry_attempts', 5, 'attempts', 'wake dispatch retry (later round)'),
    ('retry_initial_seconds', 30, 'seconds', 'wake dispatch retry (later round)'),
    ('retry_max_seconds', 900, 'seconds', 'wake dispatch retry (later round)'),
    ('concurrent_turns_per_lane', 8, 'turns/lane', 'wake worker (WK3)'),
]:
    _policy('wake.' + key, default, unit, consumer, env='BOB_WAKE_' + key.upper())
# O1: approvals, questions and PC requests wait live for a short time, then park.
# A parked item waits approval.park_seconds (none = never), then it is auto-denied
# with a notice. The later posture round reads these values; it does not own them.
_policy('approval.live_wait', 90, 'seconds',
        'builder/service.py:Builder.tool,tools/ask.py:_ask_question,execution/pc.py:PC.request',
        old=600, env='BOB_APPROVAL_LIVE_WAIT')
_policy('approval.park_seconds', 2592000, 'seconds', 'execution/parking.py:park_deadline,execution/parking.py:sweep',
        env='BOB_APPROVAL_PARK_SECONDS', nullable=True)
# Where parking is unavailable (no stored conversation, parking storage failed,
# platform step-limit questions), today's live wait still applies unchanged.
_policy('approval.unparked_wait', 600, 'seconds',
        'builder/service.py:Builder.tool,tools/ask.py:_ask_question,execution/pc.py:PC.request',
        old=600, env='BOB_APPROVAL_UNPARKED_WAIT')
# One-release aliases of approval.live_wait: the same setting, so the same value.
for _alias in ('builder.approval_wait', 'question.wait'):
    _policy(_alias, 90, 'seconds', 'execution/limits.py:approval.live_wait', old=600, env='BOB_APPROVAL_LIVE_WAIT')
    SPECS[_alias]['alias_of'] = 'approval.live_wait'
for key, old in [('calls',100000),('active_seconds',604800),('job_seconds',604800),
                 ('job_attempts',10000),('grant_seconds',604800)]:
    _policy('workflow.max_'+key, None, 'calls' if key == 'calls' else 'attempts' if key == 'job_attempts' else 'seconds',
        'execution/workflows.py:coverage,execution/workflows.py:_propose', old=old,
        env='BOB_WORKFLOW_MAX_'+key.upper(), nullable=True)
for name, default, old, unit, env, process, consumer in [
    ('gateway.requests',1200,600,'requests/minute','RATE_LIMIT_PER_MINUTE','gateway','rate_limit.py:TokenBucket'),
    ('gateway.burst',600,300,'requests','RATE_LIMIT_BURST','gateway','rate_limit.py:TokenBucket'),
    ('gateway.chat_streams',8,4,'streams','BOBCLAW_MAX_CONCURRENT_STREAMS_PER_USER','gateway','routers/chat.py:ws_chat'),
    ('owner.session_seconds',43200,300,'seconds','BOB_OWNER_SESSION_SECONDS','gateway','owner_sessions.py:confirm'),
    ('portal.chat_active',1800,300,'seconds',None,'portal','portal-broker.py:ChatStream'),
]:
    _policy(name, default, unit, consumer, old=old, env=env, process=process)
SPECS['owner.session_seconds']['authority_class'] = 'security'
for name, env, old in [('backend.kimi_daily_usd','KIMI_PLATFORM_DAILY_USD_LIMIT',20.0),
                       ('research.usd','RESEARCH_CONVERGE_MAX_USD',0.5),
                       ('council.usd','COUNCIL_MAX_USD',5.0)]:
    _policy(name,None,'USD','config.py:'+env,old=old,env=env,nullable=True)


def value(name, environ=None):
    """Resolve only registered policy; explicit env values, even old defaults, win."""
    spec = SPECS[name]
    env = os.environ if environ is None else environ
    raw = env.get(spec.get('env')) if spec.get('env') else None
    if raw is None:
        return spec['default']
    if spec.get('nullable') and raw.strip().lower() in {'none', 'null', ''}:
        return None
    try:
        result = float(raw) if spec['type'] == 'number' else int(raw)
        if (not math.isfinite(result) or result < 0 or result > spec['representation_max']
                or result == 0 and spec['type'] != 'number'):
            raise ValueError()
    except (ValueError, TypeError, OverflowError):
        raise ValueError('invalid limit setting: '+spec['env']) from None
    return result


def gateway_rate(name, environ=None):
    env = os.environ if environ is None else environ
    if env.get('BOB_LIMITS_GATEWAY_SOURCE') == 'desktop_defaults' or SPECS[name]['env'] in env:
        return value(name,env)
    # Generic (non-desktop) gateways keep their separate compatibility default.
    return 60


WORKFLOW_KEYS = dict(run_controller_limit='workflow.controllers',
    workflow_turn_seconds='workflow.turn_seconds', workflow_tool_rounds='workflow.tool_rounds',
    max_expanded_leaves='workflow.expanded_leaves',
    **{'max_'+k:'workflow.max_'+k for k in ('calls','active_seconds','job_seconds','job_attempts','grant_seconds')})


def workflow_limits():
    result = {key:value(name) for key,name in WORKFLOW_KEYS.items()}
    result['child_depth'] = value('workflow.child_depth')
    # Unmigrated installed/policy readers keep their actual existing values.
    result.update(workflow_parallelism=int(os.environ.get('BOB_WORKFLOW_PARALLELISM','2')),
                  effective_worker_slots=1, snapshot_max_files=2048,
                  snapshot_max_bytes=33554432, snapshot_max_file_bytes=4194304)
    if not 1 <= result['workflow_parallelism'] <= 16:
        raise ValueError('invalid limit setting: BOB_WORKFLOW_PARALLELISM')
    return result


def face_rounds(face_id, explicit=None):
    if explicit is not None:
        return explicit
    name = 'chat.rounds.'+face_id
    return value(name if name in SPECS else 'chat.rounds.default')


def frozen_rounds(frozen, workflow_rounds):
    # Before this registry shipped the global fallback was 25. Old receipts
    # without a captured fallback retain exactly that historical meaning.
    rounds = frozen['definition'].get('tool_loop_max_rounds')
    if rounds is None:
        rounds = frozen.get('default_tool_loop_max_rounds',25)
    return min(workflow_rounds,rounds)


def _literal(node, names=None):
    """A small source-data evaluator. Never executes inspected application code."""
    names = names or {}
    if isinstance(node, ast.Constant): return node.value
    if isinstance(node, ast.Name) and node.id in names: return names[node.id]
    if isinstance(node, (ast.List,ast.Tuple)): return [_literal(x,names) for x in node.elts]
    if isinstance(node, ast.Dict): return {_literal(k,names):_literal(v,names) for k,v in zip(node.keys,node.values)}
    if isinstance(node, ast.BinOp):
        a,b = _literal(node.left,names),_literal(node.right,names)
        if isinstance(node.op, ast.Mult): return a*b
        if isinstance(node.op, ast.Add): return a+b
        if isinstance(node.op, ast.Sub): return a-b
        if isinstance(node.op, ast.Pow): return a**b
        if isinstance(node.op, ast.Div): return a/b
    if isinstance(node, ast.Call):
        fn = ast.unparse(node.func)
        if fn == 'os.getenv' or fn == 'os.environ.get':
            key = _literal(node.args[0],names)
            return os.environ.get(key, _literal(node.args[1],names) if len(node.args)>1 else None)
        args = [_literal(x,names) for x in node.args]
        if fn in {'int','float','max','min'}: return {'int':int,'float':float,'max':max,'min':min}[fn](*args)
    raise ValueError('source expression is not numeric data')


def _source(spec):
    binding = spec['binding']
    if binding['kind'] == 'workflow_key':
        return workflow_limits()[binding['key']]
    if binding['kind'] == 'premade':
        data = json.loads((ROOT/'bobclaw-core/core/execution/workflow_premades.json').read_text(encoding='utf-8'))
        return data[binding['id']]['budget'][binding['key']]
    if binding['kind'] == 'context':
        from core.context.windows import limits_for
        return getattr(limits_for(binding['backend']),binding['key'])
    if binding['kind'] == 'runtime_dict':
        obj = importlib.import_module(binding['module'])
        for key in binding['attribute'].split('.'):
            obj = obj[key] if isinstance(obj,dict) else getattr(obj,key)
        return obj
    if binding['kind'] == 'runtime':
        module = importlib.import_module(binding['module'])
        obj = module
        for key in binding['attribute'].split('.'): obj = getattr(obj,key)
        return obj
    path = ROOT / binding['path']
    if binding['kind'] == 'conditional':
        tree = _tree(str(path),path.stat().st_mtime_ns)
        node = next(n.value for n in tree.body if isinstance(n,(ast.Assign,ast.AnnAssign)) and
                    any(isinstance(t,ast.Name) and t.id==binding['name'] for t in
                        (n.targets if isinstance(n,ast.Assign) else [n.target])))
        return _literal(node.body if binding['branch']=='windows' else node.orelse)
    if binding['kind'] == 'source_number':
        match = re.search(binding['pattern'], path.read_text(encoding='utf-8-sig'))
        if match is None:
            raise ValueError('source binding no longer matches')
        return _literal(ast.parse(match.group(1).replace('_',''),mode='eval').body)
    if binding['kind'] == 'systemd':
        match = re.search(r'^'+re.escape(binding['directive'])+r'=(.+)$',path.read_text(),re.M)
        raw = match.group(1).strip()
        multiplier = {'K':1024,'M':1024**2,'G':1024**3}.get(raw[-1],1)
        return float(raw.rstrip('KMG%s'))*multiplier
    tree = _tree(str(path), path.stat().st_mtime_ns)
    if binding['kind'] == 'constant':
        expressions = {}
        for node in ast.walk(tree):
            if isinstance(node,(ast.Assign,ast.AnnAssign)):
                targets = node.targets if isinstance(node,ast.Assign) else [node.target]
                for target in targets:
                    if isinstance(target,ast.Name):
                        expressions[target.id] = node.value
        def read(name,seen=()):
            if name in seen: raise ValueError('cyclic source constant')
            expression = expressions[name]
            names = {item.id:read(item.id,(*seen,name)) for item in ast.walk(expression)
                     if isinstance(item,ast.Name) and item.id in expressions}
            return _literal(expression,names)
        # Do not evaluate unrelated assignments (especially credential getenvs).
        return read(binding['name'])
    raise ValueError('unknown source adapter')


@lru_cache(maxsize=128)
def _tree(path, mtime):
    return ast.parse(Path(path).read_text(encoding='utf-8-sig'))


def definitions():
    inventory = json.loads(Path(__file__).with_name('limits_inventory.json').read_text(encoding='utf-8'))
    return {**{s['name']:s for s in inventory}, **SPECS}


def _entry(spec, process, observations):
    name = spec['name']; reasons = []
    source = dict(kind='default', reference='core/execution/limits.py')
    current = spec['default']; available = True
    if name in observations:
        current, source = observations[name]
    elif spec.get('process','core') != process:
        current = None; available = False
        reasons.append('effective value requires '+spec['process']+' observation')
        source = dict(kind='unavailable',reference=spec['process'])
    elif spec.get('registry_backed'):
        current = value(name)
        if spec.get('env') and spec['env'] in os.environ:
            source = dict(kind='explicit_setting',reference=spec['env'])
    elif spec.get('binding'):
        try:
            current = _source(spec)
            source = dict(kind='installed_runtime' if spec['binding']['kind']=='runtime' else 'default',
                          reference=spec['binding'].get('path') or spec['binding'].get('module') or spec['enforcers'][0])
            if spec.get('env') and spec['env'] in os.environ:
                source = dict(kind='explicit_setting',reference=spec['env'])
        except (OSError,ValueError,KeyError,AttributeError,ImportError,TypeError,SyntaxError):
            current = None; available = False
            reasons.append('source adapter unavailable')
            source = dict(kind='unavailable',reference=spec['enforcers'][0])
    else:
        current = None; available = False
        reasons.append(spec.get('reason','not enforced'))
        source = dict(kind='unavailable',reference=spec['enforcers'][0])
    backed = spec.get('registry_backed',False)
    if (spec.get('binding') or {}).get('kind') == 'systemd':
        reasons.append('shipped unit value; installed cgroup overrides are not verified by this source read')
    return dict(name=name,unit=spec['unit'],type=spec['type'],default=spec['default'],
        current=current,requested=current,effective=current,source=source,
        ceiling=spec.get('ceiling'),ceiling_source=spec.get('ceiling_source'),
        ceiling_verified_at=None,representation_max=spec.get('representation_max'),
        scope='lane',authority_class=spec.get('authority_class','execution_policy'),
        change_timing='future_admissions',enforcers=spec['enforcers'],
        registry_backed=backed,changeable=False,available=available,reasons=reasons,
        revision=REVISION)


def revise(catalog):
    # Native clients use JSON numbers only through the exact IEEE-754 range.
    def wire(obj):
        if type(obj) is int and abs(obj)>9007199254740991: return str(obj)
        if isinstance(obj,dict): return {key:wire(value) for key,value in obj.items()}
        if isinstance(obj,(list,tuple)): return [wire(value) for value in obj]
        return obj
    catalog['subsystems'] = wire(catalog['subsystems'])
    payload = json.dumps(catalog['subsystems'],sort_keys=True,separators=(',',':'),allow_nan=False)
    catalog['revision'] = REVISION+':'+hashlib.sha256(payload.encode()).hexdigest()[:16]
    return catalog


def process_observations(process):
    """Read only adapters owned by this process, without contacting services."""
    observations = {}
    for name,spec in definitions().items():
        if spec.get('process','core') == process and not spec.get('registry_backed') and spec.get('binding'):
            try:
                current = _source(spec)
                kind = 'explicit_setting' if spec.get('env') and spec['env'] in os.environ else 'installed_runtime'
                observations[name] = (current,dict(kind=kind,reference=spec['enforcers'][0]))
            except (OSError,ValueError,KeyError,AttributeError,ImportError,TypeError,SyntaxError):
                pass
    return observations


def catalog(*, process='core', observations=None):
    observations = dict(observations or {})
    if process == 'core':
        from core.faces.registry import get_registry
        faces = get_registry()
        for face in faces.all_faces():
            name = 'chat.rounds.'+face.id
            if name in SPECS and name not in observations:
                observations[name] = (face.tool_loop_max_rounds or value('chat.rounds.default'),
                    dict(kind='installed_runtime',reference='faces/registry.py:'+face.id))
    groups = {}
    for name,spec in sorted(definitions().items()):
        groups.setdefault(name.split('.')[0],[]).append(_entry(spec,process,observations))
    return revise(dict(schema=REVISION,subsystems=groups))


def observe(catalog, observations):
    """Enrich an existing catalog at a process boundary, preserving core scope."""
    specs = definitions()
    for entries in catalog['subsystems'].values():
        for i,entry in enumerate(entries):
            if entry['name'] in observations:
                entries[i] = _entry(specs[entry['name']], '', observations)
    return revise(catalog)


def guide_text(face_registry, visible):
    from core.config import config
    observations = {}
    for face in visible:
        name = 'chat.rounds.'+face
        if name in SPECS:
            observations[name] = (face_registry.get_face(face).tool_loop_max_rounds or value('chat.rounds.default'),
                                  dict(kind='installed_runtime',reference='faces/registry.py'))
    groups = catalog(observations=observations)['subsystems']
    names = ['workflow.controllers','workflow.turn_seconds','workflow.tool_rounds',
             'workflow.parallelism','worker.slots.effective','question.chars','question.wait',
             'approval.live_wait','approval.unparked_wait',
             'workflow.proposal_ttl','workflow.child_depth','workflow.wait_capacity','builder.approval_wait','builder.command_default','builder.command_max','builder.output',
             'worker.queue_principal','worker.queue_lane','chat.rounds.default', *observations]
    entries = {e['name']:e for group in groups.values() for e in group}
    # A value this process cannot read is left out, never printed as a guess.
    lines = [name+'='+str(entries[name]['current'])+' '+entries[name]['unit'] for name in names
             if entries[name]['current'] is not None]
    park = value('approval.park_seconds')
    lines.append('approval.park_seconds='+('never' if park is None else str(park)+' seconds'))
    lines.append('portal.chat_active default='+str(value('portal.chat_active'))+' seconds (the app states the value it uses)')
    lines.extend(face+': tool rounds='+str(face_registry.get_face(face).tool_loop_max_rounds or config.TOOL_LOOP_MAX_ROUNDS)
                 for face in visible)
    return '\n'.join(lines)
