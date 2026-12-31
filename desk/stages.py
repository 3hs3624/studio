"""Stage model of the catalog and the workflow that drives it (ADR-065).

Maximo separates two things: statuses are fixed internal values with business logic behind them, and a workflow is a
free graph whose actions change those statuses. Studio does the same:

- MetaStage: the ordered stages of a catalog object, each made of internal statuses. SYSTEM rows are registered from the
  code definitions by metadata.sync; a custom object has one stage per value of its status attribute.
- MetaStageAction: the occasional actions a stage may offer (reassignment, transfers, broadcast ...) and, for a
  transfer, the object it creates.
- MetaStatusTransition.inputs: what the business command behind a transition accepts and requires.
- A workflow with `staged: true` puts every step (task, approval, wait ...) in one stage. When the run enters a step of
  another stage, the engine runs the transition that leads there. It never writes a status itself, so the required
  inputs, approvals and permissions of the command still apply. This module has no branch on an object's name.

While such a run is active it alone moves the record forward. A direct command may pause and resume the record
within its stage, stop it (the run is cancelled) or send it back (the run continues from that stage).
"""
import uuid
from contextlib import contextmanager
from contextvars import ContextVar

from django.db import transaction
from django.db.models import Q

from . import services as s, tenancy
from .models import MetaStage, MetaStageAction, MetaStatusTransition, ProcessRun, ProcessVote

_moving = ContextVar('workflow_moving_record', default=None)
_unattended = ContextVar('workflow_step_without_a_person', default=False)
_known = ContextVar('workflow_stage_model', default=None)
AUTOMATIC = ('START', 'CONDITION', 'PARALLEL', 'JOIN', 'ACTION')  # nodes that take no stage of their own
NODE_KINDS = ('START', 'TASK', 'APPROVAL', 'CONDITION', 'PARALLEL', 'JOIN', 'WAIT', 'ACTION', 'SUBPROCESS', 'API', 'END')
# 재발 관찰, 사후 결재: a record run by a workflow is never in them (problem_rules, change_rules)
UNUSED = {'PROBLEM': {'RESOLVED'}, 'CHANGE': {'POST_APPROVAL'}}
UNDRIVEN = ('RELEASE', 'KNOWLEDGE', 'ASSET', 'CI', 'SLA_CONTRACT', 'SLA_EVALUATION')  # its stages follow the settings only (release_rules); an executable workflow cannot move it
EDGES = ('next', 'true', 'false', 'reject', 'timeout')


# ---- catalog ----

def seeds():
    """Code definitions of the stages, stage actions and command inputs (part of the catalog fingerprint)."""
    from .itsm_flow import ROUTES
    from .object_actions import INPUT_LABELS, STATUS_ACTIONS
    labels = {**INPUT_LABELS, 'assignee_id': '담당자'}
    from .service_desk import STAGES
    from .stage_actions import SPEC, label_of
    stages = {key: [dict(code=code, label=label, statuses=list(statuses), position=i * 10, final=i == len(rows) - 1)
                    for i, (code, label, statuses) in enumerate(rows)] for key, rows in STAGES.items() if key not in UNDRIVEN}
    actions = {key: [dict(key=a, label=label_of(key, a), target=a if a in ROUTES.get(key, []) else '', statuses=possible, defaults=default, position=i * 10)
                     for i, (a, (possible, default)) in enumerate(rows.items())] for key, rows in SPEC.items() if key not in UNDRIVEN}
    inputs = {key: {a: [dict(key=n, label=labels.get(n, n), required=n in required) for n in accepted]
                    for a, (_, _, accepted, required) in rows.items()} for key, rows in STATUS_ACTIONS.items()}
    return dict(stages=stages, actions=actions, inputs=inputs)


def sync(organization, objects_by_key):
    """Registers the SYSTEM rows; called by metadata.sync after the transitions."""
    from .metadata import _deactivate, _upsert
    found = seeds()
    for model, rows, name in ((MetaStage, found['stages'], 'code'), (MetaStageAction, found['actions'], 'key')):
        for key, obj in objects_by_key.items():
            seen = []
            for row in rows.get(key, []):
                values = {k: v for k, v in row.items() if k != name}
                seen.append(_upsert(model, {'object': obj, name: row[name]}, dict(organization=organization, active=True, **values))[0].id)
            _deactivate(model.objects.filter(object=obj).exclude(id__in=seen))
    for t in MetaStatusTransition.objects.filter(organization=organization, system=True).select_related('object'):
        inputs = found['inputs'].get(t.object.key, {}).get(t.action)
        if t.inputs != inputs:
            t.inputs = inputs
            t.save(update_fields=['inputs'])


@contextmanager
def one_reading():
    """One reading of the stage model for everything inside; the command holds the organization lock, so it cannot change."""
    token = _known.set(_known.get() or {})
    try: yield
    finally: _known.reset(token)


@contextmanager
def unattended():
    """The worker moves the run (a wait or a deadline is over): nobody decided, `actor` only stands for the run."""
    token = _unattended.set(True)
    try: yield
    finally: _unattended.reset(token)


def automatic(): return _unattended.get()


def stages(organization, key):
    """Stages of an object in order: [{code, label, statuses, final}]; empty when it has no status model."""
    known = _known.get()
    if known is None: return _stages(organization, key)
    if (organization.id, key) not in known: known[organization.id, key] = _stages(organization, key)
    return known[organization.id, key]


def _stages(organization, key):
    from .objects import is_custom
    if is_custom(key):
        from .statemachine import custom_rows, status_field, status_values
        field = status_field(organization, key)
        if not field: return []
        leaves = {v for r in custom_rows(organization, key) for v in r.from_values}
        return [dict(code=v, label=v, statuses=[v], final=v not in leaves) for v in status_values(organization, field)]
    from .metadata import ensure
    ensure(organization)
    return [dict(code=r.code, label=r.label, statuses=r.statuses, final=r.final)
            for r in MetaStage.objects.filter(organization=organization, object__key=key, active=True) if set(r.statuses) != UNUSED.get(key)]


def endings(organization, key, rows):
    """Codes an END step may carry: the final stages and the statuses that stop a record outside of its stages."""
    from .objects import is_custom
    if is_custom(key): return {r['code'] for r in rows if r['final']} or {r['code'] for r in rows}
    from .models import MetaDomainValue
    inside = {st for r in rows for st in r['statuses']}
    values = MetaDomainValue.objects.filter(organization=organization, domain__attributes__object__key=key, domain__type='SYNONYM', system=True, active=True)
    return {r['code'] for r in rows if r['final']} | (set(values.values_list('value', flat=True)) - inside)


def statuses_of(rows, code):
    """Internal statuses of a stage code; a stopping status stands for itself."""
    return next((r['statuses'] for r in rows if r['code'] == code), [code])


def stage_of(rows, status):
    return next((r['code'] for r in rows if status in r['statuses']), status)


def transitions(organization, key):
    from .objects import is_custom
    rows = MetaStatusTransition.objects.filter(organization=organization, object__key=key, active=True, system=not is_custom(key)).order_by('action')
    # a system transition without `inputs` has no command the engine can run
    return [dict(action=r.action, label=r.label_override or r.label, sources=r.from_values, to=r.to_value, inputs=r.inputs or [])
            for r in rows if (is_custom(key) or r.inputs is not None) and set(r.from_values) != UNUSED.get(key)]


def between(moves, rows, source, target):
    """Transitions that lead from one stage to another."""
    here, there = set(statuses_of(rows, source)), set(statuses_of(rows, target))
    return [m for m in moves if here & set(m['sources']) and m['to'] in there]


# ---- graph ----

def edges(node):
    return [node[e] for e in EDGES if e in node] + node.get('branches', [])


def ahead(nodes, key):
    """Steps with a stage that are reached from `key` through automatic nodes only (the step itself when it has one)."""
    found, seen, pending = [], set(), [key]
    while pending:
        current = pending.pop(0)
        if current in seen: continue
        seen.add(current)
        node = nodes[current]
        if node['type'] in AUTOMATIC: pending += edges(node)
        else: found.append(node)
    return found


def validate_node(organization, key, node, rows, raw):
    """Stage properties of one step of a staged workflow, added to the normalized node."""
    kind = node['type']
    if kind not in NODE_KINDS: s.fail('INVALID_NODE', f'"{node["label"]}": 업무 단계 워크플로우에서 사용할 수 없는 노드 유형입니다.')
    if kind == 'ACTION' and node.get('action') == 'CHANGE_OBJECT_STATUS':
        s.fail('INVALID_ACTION', f'"{node["label"]}": 업무 상태는 다음 단계의 노드로 넘어갈 때 자동으로 바뀝니다. 상태 변경 동작은 사용하지 않습니다.')
    if kind in AUTOMATIC:
        if raw.get('stage'): s.fail('INVALID_STAGE', f'"{node["label"]}": 조건·병렬·합류·데이터 동작 노드는 업무 단계를 지정하지 않습니다.')
        return
    allowed = endings(organization, key, rows) if kind == 'END' else {r['code'] for r in rows if r['statuses'] and not r['final']}
    if raw.get('stage') not in allowed: s.fail('INVALID_STAGE', f'"{node["label"]}": 업무 단계를 선택하십시오.')
    node['stage'] = raw['stage']
    label = raw.get('complete_label', '')
    if not isinstance(label, str) or len(label.strip()) > 30: s.fail('INVALID_NODE', '완료 버튼 이름은 30자 이내입니다.')
    if label.strip() and kind == 'TASK': node['complete_label'] = label.strip()


def _approves(node): return node['type'] == 'APPROVAL' or bool(node.get('approval_version_id'))


def validate_graph(organization, key, nodes, start, rows):
    """Every connection either stays in its stage or has a transition of the catalog that leads to the next one."""
    if not rows: s.fail('STAGE_MODEL_REQUIRED', '이 업무 객체에는 단계(상태 속성)가 정의되지 않았습니다.')
    names = {r['code']: r['label'] for r in rows}
    moves = transitions(organization, key)
    for node in nodes.values():
        if node['type'] in AUTOMATIC: continue
        if (node['type'] == 'APPROVAL' or node.get('approval_version_id')) and not node.get('reject'):
            s.fail('REJECT_REQUIRED', f'"{node["label"]}": 반려했을 때 이동할 노드를 지정하십시오.')
        for target in edges(node):
            for following in ahead(nodes, target):
                source, to = node['stage'], following['stage']
                found = between(moves, rows, source, to)
                if found and all(m['action'] == 'APPROVE' for m in found) and not any(_approves(n) and n['stage'] == source for n in nodes.values()):
                    s.fail('APPROVAL_STEP_REQUIRED', f'{names.get(source, source)} 단계에는 결재 노드가 하나 이상 있어야 합니다.')
                if source == to or found: continue
                s.fail('NO_TRANSITION', f'"{node["label"]}" → "{following["label"]}": {names.get(source, source)}에서 '
                                        f'{names.get(to, to)}(으)로 바꾸는 상태 전이가 없습니다. 중간 단계를 추가하거나 연결을 바꾸십시오.')
    for node in nodes.values():
        if node['type'] != 'PARALLEL': continue
        found = {n['stage'] for n in _inside(nodes, node)}
        if len(found) > 1: s.fail('STAGE_IN_PARALLEL', f'"{node["label"]}": 병렬 구간의 노드는 모두 같은 업무 단계여야 합니다.')
    first = {n['stage'] for n in ahead(nodes, start)}
    if len(first) != 1: s.fail('INVALID_STAGE', '시작 노드 다음에는 하나의 업무 단계만 올 수 있습니다.')


def _inside(nodes, fork):
    """Steps between a parallel fork and its join."""
    seen, pending = set(), list(fork['branches'])
    while pending:
        current = pending.pop()
        if current == fork['join'] or current in seen: continue
        seen.add(current)
        pending += edges(nodes[current])
    return [nodes[k] for k in seen if nodes[k]['type'] not in AUTOMATIC]


def entry(graph, stage):
    """Node at which a record that already is in `stage` starts: where the flow crosses into that stage."""
    nodes = {n['key']: n for n in graph['nodes']}
    order, seen, pending = [], set(), [graph['start']]
    while pending:
        current = pending.pop(0)
        if current in seen: continue
        seen.add(current); order.append(nodes[current]); pending += edges(nodes[current])
    for node in order:
        if node['type'] != 'START' and (node['type'] in AUTOMATIC or node.get('stage') == stage): continue
        for edge in ('next', 'true', 'false', 'timeout'):
            if edge in node and {n['stage'] for n in ahead(nodes, node[edge])} == {stage}: return node[edge]
    inside = {n['key'] for f in order if f['type'] == 'PARALLEL' for n in _inside(nodes, f)}
    return next((n['key'] for n in order if n.get('stage') == stage and n['type'] != 'END' and n['key'] not in inside), None)


# ---- running ----

def record_status(organization, key, obj):
    from .objects import is_custom, values
    if not is_custom(key): return obj.status
    from .statemachine import status_field
    return values(organization, key, obj).get(status_field(organization, key)['key'])


def bound(run):
    from .objects import system_get
    return system_get(run.organization, run.object_key, run.object_id)


def completion_inputs(run, node, edge='next'):
    """Inputs the command behind the next stage takes, for the dialog that completes this step."""
    if not run.graph.get('staged') or edge not in node: return []
    nodes = {n['key']: n for n in run.graph['nodes']}
    rows = stages(run.organization, run.object_key)
    moves, out = transitions(run.organization, run.object_key), {}
    from .itsm_flow import UNASKED, RECEIVING
    from .work_groups import mode
    from .incident_rules import needed, unasked as off
    settled = run.object_key in RECEIVING
    record = bound(run) if settled else None
    unasked = {*UNASKED[mode(record, run.object_key)], *off(record, run.object_key)} - set(DESIGNATES) if settled else ()
    required = needed(record, run.object_key) if settled else ()
    for following in ahead(nodes, node[edge]):
        if following['stage'] == node['stage']: continue
        for move in between(moves, rows, node['stage'], following['stage'])[:1]:
            for field in move['inputs']:
                if field['key'] in DESIGNATES and not _asks(following, DESIGNATES[field['key']]): continue  # the workflow names them itself
                if field['key'] in unasked: continue
                out.setdefault(field['key'], dict(field, required=field['required'] or field['key'] in required))
    return list(out.values())


def reason_required(run, node):
    return any(f['key'] == 'reason' and f['required'] for f in completion_inputs(run, node))


def _asks(node, role):
    """True when a step is for the people of the record in this role."""
    selector = node.get('selector') or {}
    return selector.get('kind') == 'RECORD' and role in selector['ids']


def task_inputs(run, node, decision_edges=('next', 'reject'), actor=None):
    """The same inputs for the screen of an open step: one list, each with the decisions that use it. What the record
    already holds is left out unless it is required."""
    if not run.graph.get('staged'): return []
    from .object_actions import INPUT_CHOICES, INPUT_TYPES
    out, obj = {}, bound(run)
    for edge in decision_edges:
        for field in completion_inputs(run, node, edge):
            if field['key'] == 'reason': continue  # the comment of the decision
            if not field['required'] and field['key'] not in ('group_id', 'assignee_id') and getattr(obj, field['key'], None): continue
            item = out.setdefault(field['key'], dict(field, edges=[]))
            item['edges'].append(edge)
            if field['key'] == 'assignee_id':
                from .work_groups import mode, receive_choices
                item['options'] = [dict(id=o['value'], name=o['label'], groups=o['groups']) for o in receive_choices(actor or run.started_by, run.object_key, obj)[1]]
                asks = mode(obj, run.object_key)
                if asks in ('BOTH', 'STRICT'): item.update(filter='group_id', blank='그룹 작업함으로 보냄' if asks == 'BOTH' else '')
                if asks == 'STRICT': item['required'] = True
            elif field['key'] == 'group_id':
                from .work_groups import receive_choices
                item['options'] = [dict(id=o['value'], name=o['label'], selected=o['value'] == str(obj.group_id)) for o in receive_choices(actor or run.started_by, run.object_key, obj)[0]]
                item['chosen'] = True
            elif field['key'] in DESIGNATES:
                from .permissions import people_with
                item['multiple'] = True
                item['options'] = [dict(id=str(p.id), name=p.display_name) for p in people_with(run.organization, spec_of(run)['approve_permission']).exclude(id=run.started_by_id)]
            elif field['key'] == 'pre_approved_id':
                from .change_rules import valid_work
                item['options'] = [dict(id=str(w.id), name=w.name) for w in valid_work(run.organization)]
            elif field['key'] in INPUT_CHOICES: item['options'] = [dict(id=v, name=n) for v, n in INPUT_CHOICES[field['key']]]
            else: item['type'] = INPUT_TYPES.get(field['key'], 'textarea')
    return list(out.values())


@contextmanager
def moving(run):
    token = _moving.set((run.object_key, str(run.object_id)))
    try: yield
    finally: _moving.reset(token)


def enter(actor, run, node):
    """Called when the run enters a step: moves the record to the stage of the step."""
    stage = node.get('stage')
    if not run.graph.get('staged') or not stage: return
    from .object_actions import change_status
    rows, obj = stages(run.organization, run.object_key), bound(run)
    status = record_status(run.organization, run.object_key, obj)
    moves_known = transitions(run.organization, run.object_key)
    if stage not in [r['code'] for r in rows] and not any(m['to'] == stage for m in moves_known):
        # an END of a flow published before ADR-070 names the former 반려 status: it means "refused", so REJECT decides
        refusal = next((m['to'] for m in moves_known if m['action'] == 'REJECT'), stage)
        stage = stage_of(rows, refusal)
    if status in statuses_of(rows, stage): return
    there = statuses_of(rows, stage)
    moves = [m for m in moves_known if status in m['sources'] and m['to'] in there]
    given = dict(run.inputs or {})
    if automatic(): given.setdefault('reason', f'워크플로우 자동 진행: {node["label"]}')
    def ready(m): return all(given.get(f['key']) for f in m['inputs'] if f['required'] and f['key'] not in DESIGNATES)
    move = next((m for m in moves if ready(m)), moves[0] if moves else None)
    if not move:
        s.fail('NO_TRANSITION', f'현재 상태에서는 "{node["label"]}" 단계로 넘어갈 수 없습니다. 대기 중이면 먼저 처리를 재개하십시오.', 409)
    if move['action'] == 'APPROVE' and not _approved(run, stage_of(rows, status)):
        s.fail('APPROVAL_REQUIRED', '승인한 사람이 없어 승인 단계를 마칠 수 없습니다.', 409)
    accepted = {f['key'] for f in move['inputs']}
    given = {k: v for k, v in given.items() if k in accepted}
    for name, role in DESIGNATES.items():
        if name in accepted and _asks(node, role) and not given.get(name): s.fail('REQUIRED_FIELD', f'"{node["label"]}" 단계의 담당자를 지정해야 합니다.')
    with moving(run):
        change_status(actor, run.object_key, obj, move['action'], given)
    run.inputs = {k: v for k, v in (run.inputs or {}).items() if k not in given} or None
    from .process_engine import event
    event(actor, run, 'OBJECT_STATUS_CHANGED', node['key'], {'action': move['action'], 'stage': stage})


def _approved(run, stage):
    """Somebody approved in this stage since the run last came (back) to it: a deadline or a plain task approves nothing."""
    keys = [n['key'] for n in run.graph['nodes'] if n['type'] == 'APPROVAL' and n.get('stage') == stage]
    votes = ProcessVote.objects.filter(task__run=run, task__node_key__in=keys, decision='APPROVE')
    again = run.events.filter(action='RESUMED_AT_STAGE').order_by('-created_at').first()
    return votes.filter(created_at__gte=again.created_at).exists() if again else votes.exists()


def active(organization, key, ident):
    """The staged run that moves this record, or None."""
    run = ProcessRun.objects.filter(organization=organization, object_key=key, object_id=ident, status__in=['ACTIVE', 'BLOCKED']).order_by('-created_at').first()
    return run if run and run.graph.get('staged') else None


def _moved_by_engine(key, ident):
    return _moving.get() == (key, str(ident))


def engine_moves(key, ident):
    """True while the workflow itself moves this record. Who may complete a step is decided by the published workflow, so
    the command it runs does not ask again whether the person works the record; every other rule of the command applies."""
    return _moved_by_engine(key, ident)


def ballot(actor, run):
    """The open approval step this person still has to decide, or None."""
    from .process_engine import recipients, refused_as_own
    if not run: return None
    for task in run.tasks.filter(status='OPEN', kind='APPROVAL', assignments__person=actor).distinct():
        if actor.id in recipients(actor, task.selector, run) and not refused_as_own(run, task, actor.id) and not ProcessVote.objects.filter(task=task, actor=actor).exists(): return task
    return None


def may_decide(actor, key, obj):
    """Whether the approval buttons of the record do something for this person while a workflow runs."""
    run = active(obj.organization, key, obj.id)
    return not run or ballot(actor, run) is not None


def decide(actor, key, obj, decision, reason, request_id):
    """An approval button, inbox or connected system decides the step of the workflow. False when no step waits for the
    person: the command then goes on as without a workflow."""
    if engine_moves(key, obj.id): return False
    run = active(obj.organization, key, obj.id)
    task = ballot(actor, run)
    if not task: return False
    from .process_engine import mutate
    mutate(actor, 'flow_act', dict(expected_version=run.row_version, task_id=str(task.id), decision=decision, reason=reason), request_id, run.id)
    return True


def voted(actor, run, decision, reason):
    """Keeps the approval record of the business object in step with a decision made in the workflow."""
    if not run.graph.get('staged'): return
    hook = spec_of(run).get('voted')
    if hook: hook(actor, bound(run), decision, reason)


def spec_of(run):
    from .objects import spec
    return spec(run.object_key, run.organization)


def restart(actor, key, obj):
    """The steps of the present stage start again, for a command that repeats its stage (a new approval round)."""
    run = active(obj.organization, key, obj.id)
    if not run: return
    run = ProcessRun.objects.select_for_update().get(pk=run.pk)
    run.row_version += 1
    resume(actor, run, stage_of(stages(obj.organization, key), obj.status))


def landing(actor, run, key):
    """Steps the run would open from node `key`, with conditions read on the record as it is now."""
    from .process_engine import condition_match
    nodes = {n['key']: n for n in run.graph['nodes']}
    live(actor, run)
    found, seen, pending = [], set(), [key]
    while pending:
        node = nodes[pending.pop(0)]
        if node['key'] in seen: continue
        seen.add(node['key'])
        if node['type'] == 'CONDITION': pending.append(node['true'] if condition_match(run.data, node['condition'], run.graph.get('fields', [])) else node['false'])
        elif node['type'] in AUTOMATIC: pending += edges(node)
        else: found.append(node)
    return found


def finishing(actor, run, stage=None):
    """(task, node) that a business button finishes: the only open step, the actor's own vote completes it, and the flow
    goes from it straight to `stage` (None = to any other stage). The button then does what completing the step would."""
    from .process_engine import _slots
    tasks = list(run.tasks.filter(status='OPEN'))
    if len(tasks) != 1 or tasks[0].kind != 'TASK': return None
    task = tasks[0]
    node = next(n for n in run.graph['nodes'] if n['key'] == task.node_key)
    if task.selector.get('kind') != 'RECORD' and str(actor.id) not in task.person_ids: return None  # people of the record: its command decides
    if task.mode == 'ALL' and set(task.required_ids or task.person_ids) - _slots(task, actor.id): return None
    if any(run.data.get(k) in (None, '') for k in node.get('required_fields', [])): return None
    following = {n['stage'] for n in landing(actor, run, node['next'])}
    if len(following) != 1 or following == {node['stage']} or stage and following != {stage}: return None
    return task, node


def check_direct(actor, key, ident, status, target):
    """Refuses a status change outside of the workflow that would carry the record past its open steps."""
    if _moved_by_engine(key, ident) or status == target: return
    organization = actor.organization
    run = active(organization, key, ident)
    if not run: return
    rows = stages(organization, key)
    order = [r['code'] for r in rows]
    here, there = stage_of(rows, status), stage_of(rows, target)
    if here == there or there not in order: return  # pause, resume, stop
    from .objects import is_custom
    if not is_custom(key) and here in order and order.index(there) < order.index(here): return  # sent back
    if finishing(actor, run, there): return
    waiting = ', '.join(run.tasks.filter(status='OPEN').values_list('label', flat=True))
    s.fail('WORKFLOW_MANAGED', f'워크플로우가 진행하는 건입니다. 현재 단계를 완료하십시오: {waiting}', 409)


def check_command(actor, key, ident, row):
    """The same check for a business command, before it runs (statemachine.guard)."""
    organization = actor.organization
    run = None if _moved_by_engine(key, ident) else active(organization, key, ident)
    if not run or row.action in DECISIONS and ballot(actor, run): return
    from .objects import system_get
    status = record_status(organization, key, system_get(organization, key, ident))
    if status in row.from_values: check_direct(actor, key, ident, status, row.to_value)


def begin(run, obj):
    """Node at which a new run starts: the start, or the stage a record already is in (transferred or existing records)."""
    if not run.graph.get('staged'): return run.graph['start']
    nodes = {n['key']: n for n in run.graph['nodes']}
    stage = stage_of(stages(run.organization, run.object_key), record_status(run.organization, run.object_key, obj))
    if stage in {n['stage'] for n in ahead(nodes, run.graph['start'])}: return run.graph['start']
    key = entry(run.graph, stage)
    if not key: s.fail('NO_STAGE_STEP', '워크플로우에 이 건의 현재 단계에 해당하는 노드가 없습니다.', 409)
    return key


def collect(run, node, decision, inputs, reason):
    """Keeps the inputs a person gave with a decision until the run crosses into the next stage."""
    if inputs is None: inputs = {}
    fields = {f['key'] for f in completion_inputs(run, node, 'reject' if decision == 'REJECT' else 'next')}
    if not isinstance(inputs, dict) or set(inputs) - fields or any(not isinstance(v, str) or len(v) > 20000 for v in inputs.values()):
        s.fail('INVALID_VALUES', '다음 단계에 필요한 입력 항목만 전달하십시오.')
    if reason and 'reason' in fields: inputs = {'reason': reason, **inputs}
    given = {k: v for k, v in inputs.items() if v.strip()}
    if given: run.inputs = {**(run.inputs or {}), **given}


def after_command(actor, target):
    """After any business command (services.execute): the runs of the record the command worked on follow it."""
    from .objects import OBJECTS
    try: ident = uuid.UUID(str(target))
    except ValueError: return
    found = ProcessRun.objects.filter(organization=actor.organization, object_key__in=list(OBJECTS), object_id=ident).values_list('object_key', flat=True).distinct()
    for key in found: follow(actor, key, ident)


def follow(actor, key, ident):
    """Status first, then the people: a run sent back opens its steps with the present assignee."""
    if _moved_by_engine(key, ident): return
    if not ProcessRun.objects.filter(organization=actor.organization, object_key=key, object_id=ident).exists(): return
    from .objects import system_get
    obj = system_get(actor.organization, key, ident)
    status_changed(actor, actor.organization, key, obj, record_status(actor.organization, key, obj))
    refresh_people(actor, actor.organization, key, ident)


def status_changed(actor, organization, key, obj, status):
    """After a direct status change: the run follows the record."""
    from . import process_engine as engine
    rows = stages(organization, key)
    order, stage = [r['code'] for r in rows], stage_of(rows, status)
    ended = {r['code'] for r in rows if r['final']}
    run = active(organization, key, obj.id)
    if run:
        here = {n['stage'] for n in _open_nodes(run)}
        if stage in here: return
        run = ProcessRun.objects.select_for_update().get(pk=run.pk)
        run.row_version += 1
        if stage not in order:
            run.status = 'CANCELLED'; run.save()
            engine.cancel_descendants(actor, run)
            run.tasks.filter(status='OPEN').update(status='CANCELLED')
            engine.event(actor, run, 'CANCELLED', details={'reason': f'업무 상태 변경: {status}'})
            return
        done = finishing(actor, run, stage)
        if done:
            task, node = done
            ProcessVote.objects.create(organization=organization, task=task, actor=actor, decision='COMPLETE', reason='')
            task.status = 'COMPLETED'; task.save(update_fields=['status'])
            engine.event(actor, run, 'COMPLETE', task.node_key, {'task_id': str(task.id), 'by': 'BUSINESS_COMMAND'})
            engine.advance(actor, run, [(node['next'], task.frames)])
            return
    else:
        last = ProcessRun.objects.filter(organization=organization, object_key=key, object_id=obj.id).order_by('-created_at').first()
        if not last or not last.graph.get('staged') or last.status != 'COMPLETED' or stage not in order or stage in ended: return
        run = ProcessRun.objects.select_for_update().get(pk=last.pk)  # reopened: the same run goes on, with its history
        run.row_version += 1
    resume(actor, run, stage)


def resume(actor, run, stage):
    """Closes the open steps and continues the run where the flow enters `stage`."""
    from . import process_engine as engine
    key = entry(run.graph, stage)
    if not key: s.fail('NO_STAGE_STEP', '워크플로우에 이 단계의 노드가 없어 되돌릴 수 없습니다.', 409)
    engine.cancel_descendants(actor, run)
    run.tasks.filter(status='OPEN').update(status='CANCELLED')
    run.status, run.block_reason, run.inputs = 'ACTIVE', '', None
    run.save()
    engine.event(actor, run, 'RESUMED_AT_STAGE', key, {'stage': stage})
    engine.advance(actor, run, [(key, [])])


def _open_nodes(run):
    keys = set(run.tasks.filter(status='OPEN').values_list('node_key', flat=True))
    return [n for n in run.graph['nodes'] if n['key'] in keys]


# ---- people of the record ----

# input of a command that names people -> the record role those people get; asked only when a step is for that role
DESIGNATES = {'approver_ids': 'approver'}
DECISIONS = ('APPROVE', 'REJECT')
RECORD_ROLES = {'GROUP': '담당 작업그룹', 'GROUP_MANAGER': '그룹 매니저'}
PERSON_LABELS = {'requester': '요청자', 'assignee': '담당자', 'creator': '등록자', 'custodian': '사용자', 'approver': '승인자'}


def record_roles(organization, key):
    """Who a step can be assigned to by the record itself: its person attributes, its work group and the group's manager."""
    from .objects import attribute_field, attributes, is_custom, spec
    item = spec(key, organization)
    if is_custom(key):
        return [dict(id=a.key, name=a.label) for a in attributes(organization, key) if attribute_field(a)['type'] == 'person']
    out = [dict(id=k, name=PERSON_LABELS.get(k, k)) for k in item['people']]
    if item.get('approvers') and 'approver' not in item['people']: out.append(dict(id='approver', name=PERSON_LABELS['approver']))
    if any(f.name == 'group' for f in item['model']._meta.get_fields()): out += [dict(id=k, name=v) for k, v in RECORD_ROLES.items()]
    return out


def record_role_ids(organization, key):
    """Accepted role ids; key None = an approval line, checked again by the workflow that uses it."""
    if key is None: return set(RECORD_ROLES) | set(PERSON_LABELS)
    from .objects import EXTRA_RECORDS
    return {r['id'] for r in record_roles(organization, key)} if key and key not in EXTRA_RECORDS else set()


def record_people(run, role):
    """Person ids for one record role. An unassigned record belongs to its whole work group."""
    from .models import Membership
    from .objects import is_custom, spec, values
    if not run or not run.object_id: return []
    obj, key = bound(run), run.object_key
    group = getattr(obj, 'group_id', None)
    members = tenancy.members(Membership.objects.filter(organization=run.organization, group_id=group, person__active=True, person__user__is_active=True), obj)
    if role == 'GROUP': return list(members.values_list('person_id', flat=True)) if group else []
    if role == 'GROUP_MANAGER': return list(members.filter(manager=True).values_list('person_id', flat=True)) if group else []
    if is_custom(key): return [v for v in [values(run.organization, key, obj).get(role)] if v]
    if role == 'approver' and spec(key).get('approvers'): return spec(key)['approvers'](obj)
    path = spec(key)['people'].get(role)
    value = obj
    for part in (path or '').split('__'): value = getattr(value, part, None) if part else None
    if value is None and role == 'assignee' and group: return list(members.values_list('person_id', flat=True))
    return [value] if value else []


def refresh_people(actor, organization, key, ident):
    """After a command on a record: open steps assigned through the record follow its new assignee or group."""
    from . import process_engine as engine
    from .models import ProcessAssignment
    runs = ProcessRun.objects.filter(organization=organization, object_key=key, object_id=ident, status__in=['ACTIVE', 'BLOCKED'])
    for run in runs:
        changed = False
        for task in run.tasks.filter(status='OPEN', kind__in=['TASK', 'APPROVAL']):
            if task.selector.get('kind') != 'RECORD' or task.processvote_set.exists(): continue
            people, required, represents = engine.assignment(actor, task.selector, run, task.kind, task.mode)
            people = [str(p) for p in people]
            if set(people) == set(task.person_ids): continue
            before, task.person_ids, task.required_ids, task.represents = task.person_ids, people, required, represents
            task.row_version += 1; task.save()
            ProcessAssignment.objects.filter(task=task).exclude(person_id__in=people).delete()
            for person in people: ProcessAssignment.objects.get_or_create(organization=organization, task=task, person_id=person)
            engine.event(actor, run, 'REASSIGNED', task.node_key, {'before': before, 'after': people, 'reason': '업무 담당 변경'})
            changed = True
        if changed:
            run.row_version += 1
            empty = any(t.kind in ('TASK', 'APPROVAL') and not t.person_ids for t in run.tasks.filter(status='OPEN'))
            run.status = 'BLOCKED' if run.block_reason or empty else 'ACTIVE'
            run.save(update_fields=['status', 'row_version'])


# ---- workflow designer ----

STARTER = dict(kind='STARTER', ids=[])
# who a step of a stage is for in the first draft, by the stage codes of ADR-064; else the assignee
STEP_PEOPLE = {'RECEIVE': 'GROUP', 'APPROVE': 'approver', 'CONFIRM': 'requester'}
NEEDS_APPROVAL = 'approval_required'  # attribute of a record whose approval stage depends on its type


def default_graph(organization, key):
    """A first draft that works at once: one step for every stage on the way from the first stage to the last."""
    from .objects import spec
    rows = [r for r in stages(organization, key) if r['statuses']]
    moves = transitions(organization, key)
    if not rows or not moves: return None
    path = [rows[0]]
    while not path[-1]['final']:
        later = rows[rows.index(path[-1]) + 1:]
        following = next((r for r in sorted(later, key=lambda r: r['final']) if between(moves, rows, path[-1]['code'], r['code'])), None)
        if not following: return None
        path.append(following)
    if len(path) < 2: return None
    roles = [r['id'] for r in record_roles(organization, key)]
    def people(first, code):
        wanted = [STEP_PEOPLE[code]] if code in STEP_PEOPLE else []
        role = next((r for r in (*wanted, *(('GROUP', 'assignee') if first else ('assignee', 'GROUP'))) if r in roles), roles[0] if roles else None)
        return dict(kind='RECORD', ids=[role]) if role else STARTER
    names = [f'step_{i + 1}' for i in range(len(path) - 1)] + ['end']
    nodes = [dict(key='start', label='시작', type='START', next=names[0])]
    data, refused = [], None
    for i, r in enumerate(path[:-1]):
        decisions = {m['action']: m for m in moves if set(m['sources']) & set(r['statuses']) and m['action'] in DECISIONS}
        node = dict(key=names[i], label=r['label'], type='TASK', stage=r['code'], selector=people(i == 0, r['code']), mode='ANY', next=names[i + 1])
        if len(decisions) == 2 and 'approver' in roles:
            refused = decisions['REJECT']['to']
            back = next((n for n, r2 in enumerate(path) if refused in r2['statuses']), None)  # sent back to an earlier step
            node.update(type='APPROVAL', mode='ALL', reject=names[back] if back is not None else 'refused')
            if back is not None: refused = None
            if i and between(moves, rows, path[i - 1]['code'], path[i + 1]['code']) and NEEDS_APPROVAL in spec(key, organization).get('live', {}):
                nodes[-1]['next'] = 'needs_approval'
                data = [dict(key=NEEDS_APPROVAL, label='승인 필요', type='boolean', required=False)]
                nodes.append(dict(key='needs_approval', label='승인 필요 여부', type='CONDITION', condition=dict(field=NEEDS_APPROVAL, op='eq', value=True), true=names[i], false=names[i + 1]))
        nodes.append(node)
    nodes.append(dict(key='end', label='종료', type='END', stage=path[-1]['code']))
    if refused: nodes.append(dict(key='refused', label='반려', type='END', stage=refused))
    return dict(staged=True, object_key=key, start='start', fields=data, nodes=nodes)


def drivable(organization):
    """Objects whose stages a workflow can drive, each with its first draft."""
    from .metadata import ensure
    from .models import MetaObject
    ensure(organization)
    keys = list(MetaObject.objects.filter(organization=organization, active=True, kind='SYSTEM', stages__active=True).distinct().values_list('key', 'label', 'label_override'))
    keys += list(MetaObject.objects.filter(organization=organization, active=True, kind='CUSTOM').exclude(status_attribute='').values_list('key', 'label', 'label_override'))
    found = [dict(key=k, label=override or label, graph=default_graph(organization, k)) for k, label, override in keys]
    return [f for f in found if f['graph']]


def designer(organization, key):
    """What the workflow designer needs to know about the stages of the object."""
    from .data_types import SCREEN_TYPES
    from .objects import fields, spec
    rows = stages(organization, key)
    computed = [dict(key=k, label=label, type=kind) for k, (label, kind, _) in spec(key, organization).get('live', {}).items()]
    names = _status_names(organization, key)
    outside = endings(organization, key, rows) - {r['code'] for r in rows}
    return dict(stages=[dict(id=r['code'], name=r['label'], statuses=r['statuses'], final=r['final']) for r in rows if r['statuses']],
                endings=[dict(id=r['code'], name=r['label']) for r in rows if r['final']] + [dict(id=c, name=names.get(c, c)) for c in sorted(outside)],
                transitions=transitions(organization, key),
                fields=[dict(key=f['key'], label=f['label'], type=f['type']) for f in fields(organization, key) if f['type'] in SCREEN_TYPES] + computed)


def _status_names(organization, key):
    from .models import MetaDomainValue
    return dict(MetaDomainValue.objects.filter(organization=organization, domain__attributes__object__key=key, domain__type='SYNONYM', system=True).values_list('value', 'label'))


def live(actor, run):
    """Before a condition of a staged run: the data items named like an attribute of the record take its present value."""
    if not run.graph.get('staged'): return
    from .objects import values
    from .process_engine import values_validate
    obj = bound(run)
    current = {**values(run.organization, run.object_key, obj), **{k: get(obj) for k, (_, _, get) in spec_of(run).get('live', {}).items()}}
    for field in run.graph.get('fields', []):
        if field['key'] not in current: continue
        value = current[field['key']]
        try: run.data.update(values_validate([field], {} if value in (None, '') else {field['key']: value}, False, actor=actor))
        except s.BusinessError: value = None
        if value in (None, ''): run.data.pop(field['key'], None)


# ---- record screens ----

def blocked(p, key, obj):
    """Business actions the running workflow holds back now; screens and commands leave them out."""
    if engine_moves(key, obj.id): return set()
    mark = (obj.row_version, obj.status, p.id)
    if getattr(obj, '_held_back', (None,))[0] == mark: return obj._held_back[1]
    out, run = set(), active(obj.organization, key, obj.id)
    obj._held_back = (mark, out)
    if not run: return out
    for move in transitions(obj.organization, key):
        if obj.status not in move['sources']: continue
        try: check_direct(p, key, obj.id, obj.status, move['to'])
        except s.BusinessError: out.add(move['action'])
    return out


def open_steps(p, key, obj):
    """Open steps of the running workflow for the stage display: who has them, and the inputs when `p` completes one here."""
    from . import process_engine as engine
    from .models import Person
    run = active(obj.organization, key, obj.id)
    if not run: return []
    nodes = {n['key']: n for n in run.graph['nodes']}
    button = finishing(p, run)  # the button of the stage does it already
    out = []
    for task in run.tasks.filter(status='OPEN').order_by('created_at', 'id'):
        node = nodes[task.node_key]
        names = list(Person.objects.filter(id__in=task.person_ids).select_related('profile')) if task.kind in ('TASK', 'APPROVAL') else []
        step = dict(id=str(task.id), label=task.label, stage=node['stage'], kind=task.kind, run=str(run.id), version=run.row_version,
                    who=', '.join(x.display_name for x in names[:3]) + (f' 외 {len(names) - 3}명' if len(names) > 3 else ''))
        mine = (task.kind in ('TASK', 'APPROVAL') and str(p.id) in task.person_ids and not engine.refused_as_own(run, task, p.id)
                and p.id in engine.recipients(p, task.selector, run) and not ProcessVote.objects.filter(task=task, actor=p).exists())
        if mine and not button:
            fields = engine.task_fields(p, run, node, task, True) if task.kind == 'TASK' else []
            step.update(form=not fields, url=f'/processes/{run.id}', inputs=task_inputs(run, node), reason_required=reason_required(run, node), button=node.get('complete_label') or '완료')
        out.append(step)
    return out


# ---- switching a process over (per object, reversible) ----

BATCH = 100
OWNERS = ('requested_by', 'created_by', 'requester')


def _working(organization, key):
    """Records of the object that are in a stage a workflow drives."""
    from .objects import is_custom, queryset
    rows = [r for r in stages(organization, key) if not r['final']]
    values = [st for r in rows for st in r['statuses']]
    if is_custom(key):
        from .statemachine import status_field
        return queryset(organization, key).filter(**{'values__' + status_field(organization, key)['key'] + '__in': values})
    return queryset(organization, key).filter(status__in=values)


def _owner(obj):
    """Who registered the record, while that account is in use."""
    person = next((getattr(obj, name) for name in OWNERS if getattr(obj, name, None)), None)
    return person if person and person.active and person.user.is_active else None


def _in_a_run(organization, key):
    """Records a workflow already works on, whether it moves their stages or runs them by itself (Ticket.process_run)."""
    from django.db.models.functions import Coalesce
    return ProcessRun.objects.filter(organization=organization, status__in=['ACTIVE', 'BLOCKED']).filter(
        Q(object_key=key, object_id__isnull=False) | Q(ticket__isnull=False)).values_list(Coalesce('object_id', 'ticket_id'))


def switch_state(organization, key):
    """How many open records follow the workflow, for the configuration screen."""
    if not stages(organization, key): return None
    from django.db.models import Count
    running = ProcessRun.objects.filter(organization=organization, object_key=key, status__in=['ACTIVE', 'BLOCKED'], graph__staged=True)
    count = running.aggregate(total=Count('id'), blocked=Count('id', filter=Q(status='BLOCKED')))
    waiting = _working(organization, key).exclude(id__in=_in_a_run(organization, key)).count()
    return dict(running=count['total'], blocked=count['blocked'], waiting=waiting)


def switch(actor, key, data, request_id):
    """Command obj_adopt. START: open records without a run continue in the bound workflow from their present stage.
    STOP: running workflows end and the records go on with the plain stage buttons. Works in batches: the caller repeats
    with `after` until `next` is null."""
    from . import process_engine as engine
    from .models import ObjectProcessBinding
    s.check_fields(data, ['mode', 'after', 'reason'], ['mode', 'reason'])
    reason, after, organization = s.text(data, 'reason', 500), data.get('after'), actor.organization
    if after is not None: after = s.identifier(after)
    if data['mode'] == 'START':
        binding = ObjectProcessBinding.objects.filter(organization=organization, object_key=key, active=True).select_related('version').first()
        if not binding or not binding.version.graph.get('staged'): s.fail('BINDING_REQUIRED', '업무 단계를 움직이는 워크플로우를 먼저 연결하십시오.', 409)
        query = _working(organization, key).exclude(id__in=_in_a_run(organization, key))
    elif data['mode'] == 'STOP':
        query = ProcessRun.objects.filter(organization=organization, object_key=key, status__in=['ACTIVE', 'BLOCKED'], graph__staged=True)
    else: s.fail('INVALID_FIELD', '전환 방식은 START 또는 STOP입니다.')
    if after: query = query.filter(id__gt=after)
    if data['mode'] == 'START':
        from .objects import spec
        owners = [f.name + '__user' for f in spec(key, organization)['model']._meta.get_fields() if f.name in OWNERS]
        if owners: query = query.select_related(*owners)
        engine.version(actor, binding.version_id, 'WORKFLOW', True)
    rows = list(query.order_by('id')[:BATCH])
    with one_reading(): done, failed = _switch_rows(actor, key, data['mode'], rows, reason, binding if data['mode'] == 'START' else None)
    s.record(actor, organization, 'OBJECT_WORKFLOW_SWITCHED', request_id, after={'object_key': key, 'mode': data['mode'], 'done': done, 'failed': len(failed), 'reason': reason})
    return dict(done=done, failed=failed, next=str(rows[-1].id) if len(rows) == BATCH else None), 200


def _switch_rows(actor, key, mode, rows, reason, binding):
    from types import SimpleNamespace
    from . import process_engine as engine
    from .objects import flow_version, start_workflow
    done, failed, flows = 0, [], {}
    def flow(row):
        """(version, compiled graph) for the record: the one of its service or type, else the bound one."""
        ident = flow_version(actor, key, row) or binding.version_id
        if ident not in flows:
            version = engine.version(actor, ident, 'WORKFLOW', True)
            if not version.graph.get('staged'): s.fail('BINDING_REQUIRED', '이 건의 유형에 연결된 워크플로우는 업무 단계를 움직이지 않습니다.', 409)
            flows[ident] = SimpleNamespace(version_id=ident, version=version), engine.compile_graph(actor, version)
        return flows[ident]
    for row in rows:
        if mode == 'STOP':
            run = ProcessRun.objects.select_for_update().get(pk=row.pk)
            run.status = 'CANCELLED'; run.row_version += 1; run.save(update_fields=['status', 'row_version'])
            engine.cancel_descendants(actor, run)
            run.tasks.filter(status='OPEN').update(status='CANCELLED')
            engine.event(actor, run, 'CANCELLED', details={'reason': reason, 'source': 'SWITCH'})
            done += 1
            continue
        try:
            with transaction.atomic():
                chosen, graph = flow(row)
                start_workflow(actor, key, row, chosen, _owner(row), graph)
            done += 1
        except s.BusinessError as exc: failed.append(dict(id=str(row.id), number=getattr(row, 'number', ''), message=exc.message))
    return done, failed
