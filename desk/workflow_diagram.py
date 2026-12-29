"""What the workflow diagram of a record or of a run shows (ADR-103): the published workflow the run was started with, and
how far it has come. The drawing itself is desk/static/desk/workflow-diagram.js, shared with the workflow designer."""
from .models import Person, ProcessRun

KINDS = dict(START='시작', TASK='업무', APPROVAL='결재', CONDITION='조건 분기', PARALLEL='병렬 분기', JOIN='병렬 합류', WAIT='대기', SUBPROCESS='하위 프로세스',
             TRANSFER='프로세스 이관', API='API 호출', ACTION='데이터 동작', END='종료')
AHEAD = ('next', 'true', 'false')
AWAY = ('reject', 'timeout')
SILENT = ('START', 'CONDITION', 'PARALLEL', 'JOIN', 'ACTION')  # the engine passes these by itself: no badge
BADGES = dict(done=('완료', 'good'), now=('진행 중', 'info'), skip=('생략', 'none'), stopped=('중단', 'bad'))
DECIDED = ('COMPLETE', 'APPROVE')


def _edges(nodes):
    out = []
    for node in nodes:
        out += [dict(zip(('from', 'to', 'kind'), (node['key'], node[k], k))) for k in AHEAD if node.get(k)]
        out += [dict(zip(('from', 'to', 'kind'), (node['key'], to, 'branch'))) for to in node.get('branches', [])]
        out += [dict(zip(('from', 'to', 'kind'), (node['key'], node[k], k))) for k in AWAY if node.get(k)]
    return out


def _reachable(nodes, starts, known=None):
    """Steps that can still follow on the ways ahead. With `known` also the ways a rejection or a missed limit opens, as far as
    they do not lead through a step the run has already been to."""
    every, found, pending = known is not None, set(), []
    for key in starts: pending += _ahead(nodes[key], every)
    while pending:
        key = pending.pop()
        if key in found or key not in nodes or every and key in known: continue
        found.add(key); pending += _ahead(nodes[key], every)
    return found


def _ahead(node, every=False):
    return [node[k] for k in AHEAD + (AWAY if every else ()) if node.get(k)] + list(node.get('branches', []))


def progress(run):
    """{step: state} of a run: done, now, todo, skip (passed by) or stopped. After a rejection or another way back the steps
    that follow count as ahead again."""
    nodes = {n['key']: n for n in run.graph['nodes']}
    waiting = {t.node_key for t in run.tasks.all() if t.status == 'OPEN'}
    entered, first, passed = [], None, set()
    for key in run.events.filter(action='NODE_ENTERED').order_by('created_at', 'id').values_list('node_key', flat=True):
        if key not in nodes: continue
        first = first or key
        after = _reachable(nodes, [key])
        if key not in entered: entered = [k for k in entered if k not in after or key in _reachable(nodes, [k])]
        elif nodes[key]['type'] != 'JOIN': entered = [k for k in entered if k not in after]  # every branch enters the join once
        if key not in entered: entered.append(key)
        passed = {k for k in passed if k in entered} | {k for k in entered if nodes[k]['type'] == 'JOIN' and nodes[k].get('next') == key}
    joins = {k for k, n in nodes.items() if n['type'] == 'JOIN'}
    over = run.status not in ('ACTIVE', 'BLOCKED')
    ended = {t.node_key for t in run.tasks.all() if t.status in ('CANCELLED', 'REJECTED')} if run.status in ('CANCELLED', 'REJECTED') else set()
    ahead = set() if over else _reachable(nodes, waiting, waiting | set(entered) - joins)
    out = {}
    for key in nodes:
        if key in waiting: out[key] = 'now'
        elif key in entered: out[key] = 'stopped' if key in ended else 'done'
        else: out[key] = 'todo' if key in ahead else 'skip'
    for key in joins - passed:  # the first branch to arrive enters the join; it is passed once the step after it has been entered
        if out[key] == 'done' and not over: out[key] = 'todo'
    if first and first != run.graph['start']:  # handed to the workflow on the way: what came before is not known to the run
        for key in nodes:
            if out[key] == 'skip' and first in _reachable(nodes, [key]): out[key] = 'before'
    return out


def _names(ids, known):
    names = [known[i] for i in ids if i in known]
    return ', '.join(names[:2]) + (f' 외 {len(names) - 2}명' if len(names) > 2 else '')


def for_run(run):
    """Diagram of a run."""
    nodes, states = run.graph['nodes'], progress(run)
    tasks = {t.node_key: t for t in sorted(run.tasks.all(), key=lambda t: (t.created_at, str(t.id)))}
    known = {str(x.id): x.display_name for x in Person.objects.filter(id__in={i for t in tasks.values() if t.status == 'OPEN' for i in t.person_ids}).select_related('profile')}
    by = {}
    for event in run.events.filter(action__in=DECIDED).select_related('actor').order_by('created_at', 'id'): by[event.node_key] = event.actor.display_name
    cards = []
    for node in nodes:
        key, state, kind = node['key'], states[node['key']], node['type']
        task = tasks.get(key)
        who = _names(task.person_ids, known) if state == 'now' and task else by.get(key, '') if state == 'done' else ''
        badge = None if kind in SILENT else BADGES.get(state)
        if state == 'now' and run.status == 'BLOCKED' and (run.block_reason or not (task and task.person_ids)): badge = ('확인 필요', 'warn')
        cards.append(dict(key=key, label=node['label'], type=kind, stage=node.get('stage', ''), state='skip' if state == 'before' else state,
                          sub=' · '.join(x for x in (KINDS.get(kind, kind), who) if x), badge=dict(text=badge[0], tone=badge[1]) if badge else None))
    lanes = []
    if run.graph.get('staged'):
        from .stages import designer
        flow = designer(run.organization, run.object_key)
        inside = {s['id'] for s in flow['stages']}
        lanes = [dict(id=s['id'], name=s['name']) for s in flow['stages'] + [e for e in flow['endings'] if e['id'] not in inside]]
        if run.object_key: lanes = _renamed(run, lanes)
    return dict(start=run.graph['start'], nodes=cards, edges=_edges(nodes), lanes=lanes)


def _renamed(run, lanes):
    """Stage names as the standard workflow of the process gives them, like everywhere else on the record."""
    from .service_desk import STAGES, stage_names
    if run.object_key not in STAGES: return lanes
    names = stage_names(run.organization, run.object_key)
    return [dict(x, name=names.get(x['id'], x['name'])) for x in lanes]


def for_steps(steps):
    """Diagram of a record no workflow runs for: its stages, one after another."""
    states = dict(current='now')
    cards = []
    for i, step in enumerate(steps):
        state = states.get(step['state'], step['state'])
        badge = BADGES.get(state)
        if step.get('hold'): badge = (step['hold'], 'bad' if state == 'stopped' or step['hold'] == '반려됨' else 'warn')
        kind = 'START' if i == 0 else 'END' if i == len(steps) - 1 else 'APPROVAL' if step['code'] in ('APPROVE', 'POST_APPROVE') else 'TASK'
        cards.append(dict(key=step['code'], label=step['label'], type=kind, stage='', state=state, sub=step.get('who', '').split(' · ', 1)[-1] if state != 'skip' else '',
                          badge=dict(text=badge[0], tone=badge[1]) if badge else None))
    return dict(start=cards[0]['key'], nodes=cards, lanes=[], edges=[{'from': a['key'], 'to': b['key'], 'kind': 'next'} for a, b in zip(cards, cards[1:])])


def for_record(key, obj, steps):
    """Diagram of the run that moves or moved the record; its stages when there is none."""
    run = (ProcessRun.objects.filter(organization_id=obj.organization_id, object_key=key, object_id=obj.id).exclude(status='CANCELLED')
           .select_related('organization').prefetch_related('tasks').order_by('-created_at').first())
    return for_run(run) if run and run.graph.get('staged') else for_steps(steps)
