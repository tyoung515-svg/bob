"""bob_map: where an outside agent is, what it may do and what is going on, on one small page.

Every line comes from a gateway route that this token can already read. A route that says no
becomes a line under `may_not`, so the map never shows more than the tools give.
"""
import asyncio
from datetime import datetime, timezone

from mcp.types import ToolAnnotations as Marks

from core.mcp import answers
from core.mcp.answers import Refused, answer, drop_empty, dump
from core.mcp.runs import V2, FLOW, WORKING, saved_teams

AREAS = ('now', 'agents', 'models', 'teams', 'workflows', 'memory', 'install')


def register(mcp, cfg, call, all_runs, claims):
    async def tried(work):
        try:
            return await work
        except Refused as no:
            if no.status in (0, 401):
                raise
            return no

    # The gateway checks this too. Here it keeps the map from asking for what the tools do not show.
    starts, looks = cfg.face_allowed('researcher'), any(map(cfg.face_allowed, ('assistant', 'planner')))

    async def closed():
        raise answers.refusal(403, '')

    def inspect(name, **args):
        return call('POST', '/bob-inspection/' + name, body=args, timeout=100) if looks else closed()

    def teams_of_owner():
        return saved_teams(call) if starts else closed()

    async def runs():
        return (await all_runs())[0] if starts else await closed()

    async def agents():
        return [f for f in await call('GET', '/faces') if cfg.face_allowed(f['id'])]

    async def now(id, cursor):
        faces, models, teams, flows, memory, projects, going = await asyncio.gather(*map(tried, (
            agents(), call('GET', '/backends/catalog'), teams_of_owner(), call('GET', '/workflows', params={**FLOW, 'limit': 50}) if starts else closed(),
            call('GET', '/agent-memory/status'), inspect('projects_list', limit=1), runs())))

        def count(value, how):
            return ('off for you' if value.status == 403 else 'not known now') if isinstance(value, Refused) else how(value)

        def ready(rows, name):
            return f"{sum(bool(r.get(name)) for r in rows)} of {len(rows)} ready"
        rights = {'chat with agents': faces, 'read projects and files': projects, 'read and save memory': memory, 'start teams, propose workflows': going}
        rows = [] if isinstance(going, Refused) else going
        waits = [r for r in rows if r.get('waits_for_the_owner') or r['state'] in ('paused', 'needs_you')]
        busy = [r for r in rows if r['state'] in WORKING and r not in waits]

        def short(row):
            return drop_empty({k: row.get(k) for k in ('id', 'name', 'state', 'why')})
        body = {
            'you': drop_empty({'work_for': claims.get('sub'), 'until': day(claims.get('exp')), 'time': datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%MZ')}),
            'may': [k for k, v in rights.items() if not isinstance(v, Refused)] + (['read work notes'] if cfg.work_read_allowed else []),
            'may_not': [k for k, v in rights.items() if isinstance(v, Refused) and v.status == 403] + ['approve, start workflows, change settings: only the owner'],
            'areas': {'agents': count(faces, len), 'models': count(models, lambda v: ready(v, 'available')), 'teams': count(teams, lambda v: ready(v, 'runnable')),
                      'workflows': count(flows, lambda v: f"{len(v['items'])} own" + ('+' if v.get('next_cursor') else '')),
                      'memory': count(memory, lambda v: f"{sum(v['counts_by_kind'].values())} notes"), 'install': 'version, PC, channels'},
            'projects': count(projects, lambda v: v['total']),
            'running': [short(r) for r in busy[:3]], 'waiting_for_owner': [short(r) for r in waits[:3]],
        }
        body |= {k: f'{len(v) - 3} more: run_list()' for k, v in (('running_more', busy), ('waiting_more', waits)) if len(v) > 3}
        if waits:
            step = f"run_read(id='{waits[0]['id']}'), then tell the owner"
        elif busy:
            step = f"run_read(id='{busy[0]['id']}', wait=45)"
        elif not isinstance(memory, Refused):
            step = 'bob_memory_search(query=...) for what the owner already decided'
        else:
            step = "bob_map(area='agents')"
        return answer(drop_empty(body), next=step)

    async def agent_area(id, cursor):
        everybody = await call('GET', '/faces')
        rows = [f for f in everybody if cfg.face_allowed(f['id'])]
        if id:
            if id not in {f['id'] for f in rows}:
                raise Refused(f"Your access does not cover the agent '{id[:60]}'.", "bob_map(area='agents') lists yours.")
            guide = await call('GET', '/bob-guide', params={'topic': 'tools', 'face_id': id})
            return answers.text(guide['content'], cursor, head={'agent': id}, next=f"chat_with_face(face_id='{id}', message=...)")
        rows = [drop_empty({'id': f['id'], 'does': f.get('blurb'), 'model': f.get('preferred_backend')}) for f in rows]
        others = len(everybody) - len(rows)
        return answers.listed(rows, cursor, head={'not_yours': f'{others} more, outside your access'} if others else None,
                              next="bob_map(area='agents', id=...) shows the tools of one")

    async def model_area(id, cursor):
        catalog, services, faces = await asyncio.gather(call('GET', '/backends/catalog'), call('GET', '/agent-services/catalog', params=V2), agents())
        if id:
            row = next((m for m in catalog if m['backend'] == id), None)
            if row is None:
                raise Refused(f"There is no model service '{id[:60]}'.", "bob_map(area='models') lists them.")
            return answer({'item': answers.clip(row, 2000)})
        pinned = await asyncio.gather(*(tried(call('GET', '/faces/' + f['id'])) for f in faces))
        wrong = {}
        for face in pinned:
            if isinstance(face, Refused):
                continue
            row = next((m for m in catalog if m['backend'] == face.get('preferred_backend')), None)
            names = [(face.get(p) or {}).get('model') for p in ('codex_posture', 'pi_posture', 'agy_posture') if isinstance(face.get(p), dict)]
            for name in filter(None, names):
                if row and row.get('models') and name not in row['models']:
                    wrong.setdefault(row['backend'], []).append(f"{face['id']} asks for {name}, which is not offered")
        rows = [drop_empty({'id': m['backend'], 'kind': m.get('kind'), 'ready': bool(m.get('available')), 'why': m.get('unavailable_reason'), 'model': m.get('model'),
                            'paid_by': m.get('billing'), 'used_by': [f['id'] for f in faces if f.get('preferred_backend') == m['backend']], 'wrong': wrong.get(m['backend'])})
                for m in catalog]
        rows += [{'id': m['id'], 'kind': 'role in save_team', 'ready': bool(m.get('enabled')), 'model': m.get('model')} for m in services['model_faces']]
        return answers.listed(rows, cursor, next="bob_map(area='models', id=...) shows the models of one service")

    async def team_area(id, cursor):
        services, saved = await asyncio.gather(call('GET', '/agent-services/catalog', params=V2), tried(teams_of_owner()))
        rows = [] if isinstance(saved, Refused) else saved
        if id:
            row = next((t for t in rows + services['teams'] if t['id'] == id), None)
            if row is None:
                raise Refused(f"Team '{id[:60]}' does not exist." + (' You may use: ' + ', '.join(t['id'] for t in rows + services['teams']) + '.' if rows or services['teams'] else ''),
                              "bob_map(area='teams').", 'Repeat: yes, with the right name.')
            return answer({'item': answers.clip(row, 4000)}, next=f"run_start(team='{id}', task=...)" if row.get('runnable') else None)
        shown = [drop_empty({'id': t['id'], 'revision': t.get('revision'), 'way': t.get('topology'), 'ready': bool(t.get('runnable')), 'why': t.get('blocked_reasons')}) for t in rows]
        shown += [drop_empty({'id': t['id'], 'way': 'fixed, 4 calls, 15 minutes', 'ready': bool(t.get('runnable')), 'why': t.get('blocked_reasons'),
                              'worker': [w.get('id') if isinstance(w, dict) else w for w in (services.get('worker_choices') or {}).get(t['id']) or []]}) for t in services['teams']]
        head = drop_empty({'local': services.get('local_backend'), 'not_yours': 'saved teams' if isinstance(saved, Refused) else None})
        return answers.listed(shown, cursor, head=head, next='run_start(team=..., task=...)' if any(t.get('ready') for t in shown)
                              else "save_team(...) makes one from bob_map(area='models')" if not isinstance(saved, Refused) else None)

    async def workflow_area(id, cursor):
        if not starts:
            await closed()
        if id:
            from core.execution.workflows import identifier
            try:
                identifier(id)
            except Exception:
                raise Refused(f"There is no workflow '{id[:60]}'.", "bob_map(area='workflows') lists them.") from None
            value = await call('GET', '/workflows/' + id, params=FLOW)
            return answers.text(dump(value['definition']), cursor, head={'workflow': id}, next='workflows_propose(...)')
        shop = await call('GET', '/workflows/catalog', params=FLOW)  # First alone: it may still write the ready-made ones.
        own = await saved_workflows()
        rows = [drop_empty({'id': w['id'], 'revision': w['revision'], 'name': w['definition'].get('name'), 'does': w['definition'].get('summary'),
                            'agents': list(w['definition'].get('agents') or {}), 'inputs': [k if v.get('required') else k + '?' for k, v in (w['definition'].get('inputs') or {}).items()],
                            'calls': (w['definition'].get('budget') or {}).get('calls')}) for w in shop['templates'] + own]
        rows += [drop_empty({'binding': b['binding_id'], 'model': b.get('model'), 'ready': bool(b.get('runnable')), 'why': b.get('reasons'), 'tools': bool(b.get('tool_capable'))})
                 for b in shop['bindings']]
        return answers.listed(rows, cursor, head=drop_empty({'why_not': shop.get('reasons')}), next="workflows_propose(...) asks the owner to start one; bob_map(area='workflows', id=...) shows one whole")

    async def saved_workflows():
        rows, cursor = [], None
        for _ in range(4):
            value = await call('GET', '/workflows', params={**FLOW, 'limit': 50, **({'cursor': cursor} if cursor else {})})
            rows += value['items']
            cursor = value.get('next_cursor')
            if not cursor:
                break
        return rows

    async def memory_area(id, cursor):
        return answer(await call('GET', '/agent-memory/status'), next='bob_memory_search(query=...)')

    async def install_area(id, cursor):
        value = await inspect('bob_installation')
        if id:
            if id not in value:
                raise Refused(f"There is no part '{id[:60]}'.", 'use one of: ' + ', '.join(value) + '.')
            return answers.text(dump(value[id]), cursor, head={'part': id})
        return answer({k: v if len(dump(v)) <= 700 else f"bob_map(area='install', id='{k}')" for k, v in value.items()})

    areas = dict(zip(AREAS, (now, agent_area, model_area, team_area, workflow_area, memory_area, install_area)))

    @mcp.tool(annotations=Marks(readOnlyHint=True, idempotentHint=True, openWorldHint=False), meta={'anthropic/alwaysLoad': True})
    async def bob_map(area: str = '', id: str = '', cursor: str = '') -> str:
        """Start here: who you are, what you may do, what runs, what waits, the next step. area: agents, models, teams, workflows, memory or install; id opens one entry; cursor is `more` of the last page."""
        show = areas.get(area or 'now')
        if show is None:
            raise Refused(f'There is no area {area[:40]!r}.', 'use one of: ' + ', '.join(AREAS) + '.')
        if area in ('', 'now', 'memory') and (id or cursor):
            raise Refused('This page has no entries and no second page.', 'leave id and cursor out.')
        return await show(id, cursor)


def day(seconds):
    try:
        return datetime.fromtimestamp(int(seconds), timezone.utc).date().isoformat()
    except (TypeError, ValueError, OverflowError, OSError):
        return None
