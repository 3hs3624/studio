"""Stage actions ("단계별 액션") of the ITSM processes, defined by the workflow (ADR-063).

A stage action is an occasional action a worker starts with a button: reassignment, a process transfer, knowledge
search and registration, incident broadcast, change work orders. Everything about it is a property of the workflow
stage and is edited in the workflow designer:

- in which stages the action is offered (the button is shown only there and the commands refuse it elsewhere),
- `ask`: an "... 여부(Y/N)" radio comes first; `default`: the preselected answer; N refuses the action,
- `required`: the action has to be done before the record moves on from the stage,
- `roles`: who may run it (assignee, group manager, group member),
- `types` (work orders): not used / optional / required per change type.

The standard workflow of a process is a WORKFLOW definition with the code in CODES whose graph is `stage_only`: its
STAGE nodes describe the statuses of the business record and are never executed as process runs. The latest published
version applies to every record from then on. Without a published standard workflow the built-in standard applies
(SPEC and standard() below, with the stages an operator saved earlier as transfer routes, ADR-030).

SPEC is what the code supports; closed and cancelled records never offer a transfer or a reassignment.
"""
from . import services as s
from .access_cache import read_cached
from .models import (ChangeWorkOrder, IncidentBroadcast, KnowledgeLink, ProcessDefinition, ProcessLink, ProcessRetirement,
                     RecordDecision, TransferRoute)

LABELS = {'ASSIGN': '담당자 이관', 'INCIDENT': '장애 이관', 'CHANGE': '변경 이관', 'PROBLEM': '문제 이관',
          'KB_SEARCH': '지식 검색', 'KB_REGISTER': '지식 등록', 'BROADCAST': '장애 전파', 'WORK_ORDER': '작업 지시'}
TRANSFERS = ('INCIDENT', 'CHANGE', 'PROBLEM')
CODES = {'INCIDENT': 'ITSM_INCIDENT', 'SERVICE_REQUEST': 'ITSM_REQUEST', 'PROBLEM': 'ITSM_PROBLEM', 'CHANGE': 'ITSM_CHANGE'}
ROLES = {'ASSIGNEE': '담당자', 'GROUP_MANAGER': '그룹 매니저', 'GROUP_MEMBER': '그룹 구성원'}
MODES = {'OFF': '사용 안 함', 'OPTIONAL': '선택', 'REQUIRED': '필수'}
ANSWERS = ('', 'Y', 'N')

# process -> action -> (stages the code supports, stages of the built-in standard); PENDING is a pause of the processing stage
SPEC = {
    'INCIDENT': {
        'ASSIGN': (['NEW', 'ASSIGNED', 'IN_PROGRESS', 'PENDING', 'RESOLVED'], ['NEW', 'ASSIGNED', 'IN_PROGRESS', 'PENDING']),
        'CHANGE': (['ASSIGNED', 'IN_PROGRESS', 'PENDING', 'RESOLVED'], ['IN_PROGRESS', 'PENDING']),
        'PROBLEM': (['ASSIGNED', 'IN_PROGRESS', 'PENDING', 'RESOLVED'], ['IN_PROGRESS', 'PENDING', 'RESOLVED']),
        'BROADCAST': (['NEW', 'ASSIGNED', 'IN_PROGRESS', 'PENDING', 'RESOLVED'], ['NEW', 'ASSIGNED', 'IN_PROGRESS']),
        'KB_SEARCH': (['NEW', 'ASSIGNED', 'IN_PROGRESS', 'PENDING', 'RESOLVED', 'CLOSED'], ['NEW', 'ASSIGNED', 'IN_PROGRESS', 'PENDING']),
        'KB_REGISTER': (['IN_PROGRESS', 'PENDING', 'RESOLVED', 'CLOSED'], ['RESOLVED', 'CLOSED']),
    },
    'SERVICE_REQUEST': {
        'ASSIGN': (['APPROVED', 'IN_PROGRESS'], ['APPROVED', 'IN_PROGRESS']),
        'INCIDENT': (['APPROVED', 'IN_PROGRESS'], ['APPROVED', 'IN_PROGRESS']),
        'CHANGE': (['APPROVED', 'IN_PROGRESS'], ['IN_PROGRESS']),
        'KB_SEARCH': (['APPROVED', 'IN_PROGRESS', 'FULFILLED', 'CLOSED'], ['APPROVED', 'IN_PROGRESS']),
        'KB_REGISTER': (['IN_PROGRESS', 'FULFILLED', 'CLOSED'], ['FULFILLED', 'CLOSED']),
    },
    'PROBLEM': {
        'ASSIGN': (['NEW', 'ANALYSIS', 'KNOWN_ERROR', 'RESOLVED'], ['NEW', 'ANALYSIS', 'KNOWN_ERROR']),
        'CHANGE': (['NEW', 'ANALYSIS', 'KNOWN_ERROR'], ['ANALYSIS', 'KNOWN_ERROR']),
        'KB_SEARCH': (['NEW', 'ANALYSIS', 'KNOWN_ERROR', 'RESOLVED', 'CLOSED'], ['NEW', 'ANALYSIS', 'KNOWN_ERROR']),
        'KB_REGISTER': (['KNOWN_ERROR', 'RESOLVED', 'CLOSED'], ['RESOLVED', 'CLOSED']),
    },
    'CHANGE': {
        'ASSIGN': (['DRAFT', 'ASSESSMENT', 'APPROVAL', 'SCHEDULED', 'IMPLEMENTING', 'REVIEW'],
                   ['DRAFT', 'ASSESSMENT', 'APPROVAL', 'SCHEDULED', 'IMPLEMENTING']),
        'WORK_ORDER': (['ASSESSMENT', 'APPROVAL', 'SCHEDULED', 'IMPLEMENTING'], ['ASSESSMENT', 'APPROVAL', 'SCHEDULED', 'IMPLEMENTING']),
    },
}


def standard(action):
    """Built-in rule of one action: transfers, broadcast and work orders ask Y/N first, knowledge buttons do not."""
    roles = {'KB_REGISTER': ['ASSIGNEE'], 'BROADCAST': list(ROLES), 'WORK_ORDER': list(ROLES)}.get(action, ['ASSIGNEE', 'GROUP_MANAGER'])
    return dict(ask=not action.startswith('KB_'), default='', required=False, roles=roles, types={})


def statuses(key):
    """Stages of a process in order; a pause (PENDING) follows the stage it interrupts."""
    from .service_desk import ON_PATH, PATHS
    out = []
    for st in PATHS[key]: out += [st, *[x for x, on in ON_PATH.items() if on == st and key == 'INCIDENT']]
    return out


# ---- which rules apply ----

def workflow(organization, key):
    """The published standard workflow version of a process, or None."""
    d = ProcessDefinition.objects.filter(organization=organization, kind='WORKFLOW', code=CODES[key], active=True, published__isnull=False).select_related('published').first()
    if not d or not d.published.graph.get('stage_only') or d.published.graph.get('object_key') != key: return None
    return None if ProcessRetirement.objects.filter(version=d.published).exists() else d.published


def _built_in(organization, key):
    rows = {r.target_key: r for r in TransferRoute.objects.filter(organization=organization, source_key=key)}
    out = {st: {} for st in statuses(key)}
    for action, (_, default) in SPEC[key].items():
        row = rows.get(action)
        for st in ((row.from_statuses if row.active else []) if row else default): out[st][action] = standard(action)
    return out


@read_cached('stage_actions')
def rules(organization, key):
    """status -> action -> rule of one process."""
    if key not in SPEC: return {}
    version = workflow(organization, key)
    if version: return {n['status']: n['stage_actions'] for n in version.graph['nodes'] if n['type'] == 'STAGE'}
    return _built_in(organization, key)


def configured(organization, key):
    """action -> stages in which it is offered."""
    current = rules(organization, key)
    return {a: [st for st in possible if a in current.get(st, {})] for a, (possible, _) in SPEC.get(key, {}).items()}


def rule(key, obj, action, status=None):
    """The rule of an action for this record in its current (or the given) stage, or None when it is not offered."""
    found = rules(obj.organization, key).get(status or obj.status, {}).get(action)
    if found is None or action != 'WORK_ORDER': return found
    mode = found['types'].get(obj.type)
    if mode is None:  # not set for this type in the workflow: the control of the change type decides (ADR-019)
        from .change_work import flags
        if not flags(obj)['work_orders']: return None
        return found
    return None if mode == 'OFF' else dict(found, required=mode == 'REQUIRED')


def permitted(p, key, obj, action):
    """Offered in the current stage and `p` has one of the roles of the rule."""
    found = rule(key, obj, action)
    if not found: return False
    from .itsm_flow import _can_work, acts_for, group_manager
    roles = found['roles']
    if 'ASSIGNEE' in roles and acts_for(p, obj.assignee_id): return True
    if 'GROUP_MANAGER' in roles and group_manager(p, key, obj) and (_can_work(p, key, obj) or s.manager(p)): return True
    return 'GROUP_MEMBER' in roles and _can_work(p, key, obj)


def require(p, key, obj, action):
    """Stage and role check of a command."""
    found = rule(key, obj, action)
    if not found:
        s.fail('INVALID_STATE', f'현재 단계에서는 "{LABELS[action]}"을(를) 할 수 없습니다(워크플로우의 단계별 액션 설정).', 409)
    if not permitted(p, key, obj, action):
        s.fail('FORBIDDEN', f'{LABELS[action]}: ' + '·'.join(ROLES[r] for r in found['roles']) + '만 할 수 있습니다.', 403)


# ---- Y/N decision on a record ----

def decisions(key, obj):
    return dict(RecordDecision.objects.filter(organization_id=obj.organization_id, object_key=key, object_id=obj.id).values_list('action', 'value'))


def _answer(found, recorded):
    """Effective answer 'Y', 'N' or '' (undecided)."""
    if found['required'] or not found['ask']: return 'Y'
    if recorded is not None: return 'Y' if recorded else 'N'
    return found['default']


def screen_rules(key, obj):
    """What the record screen needs for each action offered in the current stage."""
    recorded, out = decisions(key, obj), {}
    for action in SPEC.get(key, {}):
        found = rule(key, obj, action)
        if found: out[action] = dict(ask=found['ask'], locked=found['required'], chosen=_answer(found, recorded.get(action)))
    return out


def decide(p, key, obj, action, value, request_id):
    row, created = RecordDecision.objects.get_or_create(organization=p.organization, object_key=key, object_id=obj.id, action=action,
                                                        defaults={'value': value, 'actor': p})
    before = None if created else row.value
    if before == value: return row
    if not created:
        row.value, row.actor = value, p
        row.save()
    s.record(p, obj, 'STAGE_DECISION', request_id, before={'action': action, 'value': before}, after={'action': action, 'value': value})
    return row


def check_answer(key, obj, action, value):
    """A radio answer that the rule or the record's work does not allow."""
    found = rule(key, obj, action)
    if not found['ask']: s.fail('INVALID_FIELD', '여부를 묻지 않는 액션입니다.')
    if value: return
    if found['required']: s.fail('ACTION_REQUIRED', f'이 단계에서 "{LABELS[action]}"은(는) 필수입니다.', 409)
    if action == 'WORK_ORDER' and ChangeWorkOrder.objects.filter(change=obj, status__in=['OPEN', 'IN_PROGRESS']).exists():
        s.fail('WORK_ORDERS_OPEN', '진행 중인 작업지시가 있습니다. 완료하거나 취소한 뒤 N으로 바꾸십시오.', 409)


def require_not_no(key, obj, action):
    if _answer(rule(key, obj, action), decisions(key, obj).get(action)) == 'N':
        s.fail('DECISION_IS_NO', f'"{LABELS[action]}" 여부가 N입니다. Y로 바꾼 뒤 실행하십시오.', 409)


def confirm(p, key, obj, action, request_id):
    """Running the action needs an answer other than N; an undecided record is recorded as Y (API callers)."""
    require_not_no(key, obj, action)
    if rule(key, obj, action)['ask']: decide(p, key, obj, action, True, request_id)


def clear(key, obj, action):
    """A reassignment answers the question for this time only: the next person decides again."""
    RecordDecision.objects.filter(organization_id=obj.organization_id, object_key=key, object_id=obj.id, action=action).delete()


# ---- required actions ----

def done(key, obj, action):
    if action in TRANSFERS:
        return ProcessLink.objects.filter(organization_id=obj.organization_id, source_key=key, source_id=obj.id, target_key=action).exists()
    if action == 'BROADCAST': return IncidentBroadcast.objects.filter(ticket=obj).exists()
    if action == 'KB_SEARCH': return KnowledgeLink.objects.filter(organization_id=obj.organization_id, object_key=key, object_id=obj.id).exists()
    if action == 'KB_REGISTER':
        from .knowledge import registered
        return registered(key, obj) is not None
    if action == 'WORK_ORDER': return ChangeWorkOrder.objects.filter(change=obj).exclude(status='CANCELLED').exists()
    return True


def leaving(key, obj, old):
    """Every status change: moving forward from a stage needs its required actions. Going back, pausing, cancelling
    and rejecting do not; service requests run by an executable workflow follow that workflow."""
    if key not in SPEC or not old or old == obj.status: return
    from .itsm_flow import workflow_managed
    from .service_desk import ON_PATH, PATHS
    path = PATHS[key]
    here, there = ON_PATH.get(old, old), ON_PATH.get(obj.status, obj.status)
    if here not in path or there not in path or path.index(there) <= path.index(here) or workflow_managed(key, obj): return
    missing = [LABELS[a] for a in SPEC[key] if (rule(key, obj, a, old) or {}).get('required') and not done(key, obj, a)]
    if missing: s.fail('ACTION_REQUIRED', '다음 단계로 가기 전에 필요한 업무가 있습니다: ' + ', '.join(missing), 409)


# ---- workflow designer ----

def designer(key):
    """What the workflow designer offers for the STAGE nodes of this process."""
    from .change_work import DEFAULTS
    from .service_desk import _label
    return dict(statuses=[dict(id=st, name=_label(key, st)) for st in statuses(key)], roles=[dict(id=k, name=v) for k, v in ROLES.items()],
                modes=[dict(id=k, name=v) for k, v in MODES.items()],
                actions=[dict(key=a, label=LABELS[a], possible=possible, requirable=a != 'ASSIGN', standard=standard(a),
                              types=[dict(id=t['value'], name=t['name']) for t in DEFAULTS['CHANGE']] if a == 'WORK_ORDER' else [])
                         for a, (possible, _) in SPEC[key].items()])


def validate_node(key, status, raw):
    """Properties of a STAGE node, normalized."""
    if status not in statuses(key): s.fail('INVALID_STAGE', '단계의 업무 상태를 선택하십시오.')
    if not isinstance(raw, dict): s.fail('INVALID_STAGE_ACTION', '단계별 액션 설정을 확인하십시오.')
    out = {}
    for action, value in raw.items():
        if action not in SPEC[key] or status not in SPEC[key][action][0]:
            s.fail('INVALID_STAGE_ACTION', f'{status} 단계에서 지원하지 않는 액션입니다: {LABELS.get(action, action)}')
        if not isinstance(value, dict): s.fail('INVALID_STAGE_ACTION', '단계별 액션 설정을 확인하십시오.')
        s.check_fields(value, ['ask', 'default', 'required', 'roles', 'types'], ['ask', 'default', 'required', 'roles'])
        name, roles, types = LABELS[action], value['roles'], value.get('types') or {}
        if type(value['ask']) is not bool or type(value['required']) is not bool or value['default'] not in ANSWERS:
            s.fail('INVALID_STAGE_ACTION', f'{name}: 여부 선택·기본값·필수 설정을 확인하십시오.')
        if not isinstance(roles, list) or not roles or any(not isinstance(r, str) or r not in ROLES for r in roles) or len(set(roles)) != len(roles):
            s.fail('INVALID_STAGE_ACTION', f'{name}: 실행할 수 있는 역할을 하나 이상 고르십시오.')
        if not isinstance(types, dict) or types and action != 'WORK_ORDER' or any(m not in MODES for m in types.values()):
            s.fail('INVALID_STAGE_ACTION', f'{name}: 유형별 설정을 확인하십시오.')
        if value['required'] and action == 'ASSIGN': s.fail('INVALID_STAGE_ACTION', '담당자 이관은 필수로 지정할 수 없습니다.')
        if value['required'] and value['default'] == 'N': s.fail('INVALID_STAGE_ACTION', f'{name}: 필수인 액션의 기본값은 N일 수 없습니다.')
        if value['default'] and not value['ask']: s.fail('INVALID_STAGE_ACTION', f'{name}: 기본값은 여부(Y/N)를 물을 때만 지정합니다.')
        out[action] = dict(ask=value['ask'], default=value['default'], required=value['required'], roles=[r for r in ROLES if r in roles], types=dict(types))
    return out


def graph(organization, key):
    """Graph of the standard workflow with the rules in force now."""
    from .service_desk import _label
    current, path = rules(organization, key), statuses(key)
    nodes = [dict(key='start', label='시작', type='START', next=path[0].lower())]
    for i, st in enumerate(path):
        nodes.append(dict(key=st.lower(), label=_label(key, st), type='STAGE', status=st, stage_actions=current.get(st, {}),
                          next=path[i + 1].lower() if i + 1 < len(path) else 'end'))
    return dict(object_key=key, stage_only=True, start='start', fields=[], nodes=[*nodes, dict(key='end', label='종료', type='END')])


def install(p, key, reason, request_id):
    """Creates the standard workflow of a process. Version 1 is what applies already, so it needs no review of its own;
    every later change goes through draft, independent review and publication."""
    from . import process_engine as engine
    from .itsm_flow import LABELS as PROCESS
    if key not in SPEC: s.fail('INVALID_PROCESS', '업무 종류를 확인하십시오.')
    found = ProcessDefinition.objects.filter(organization=p.organization, code=CODES[key]).first()
    if found:
        if not found.draft.get('stage_only'): s.fail('CODE_IN_USE', f'같은 코드({CODES[key]})의 다른 정의가 있습니다.', 409)
        return found, False
    value = ProcessDefinition(organization=p.organization, kind='WORKFLOW', code=CODES[key], name=f'{PROCESS[key]} 표준 워크플로우', row_version=0, draft_author=p)
    value.draft = engine.validate(p, 'WORKFLOW', graph(p.organization, key))
    value.save()
    engine.publish_version(p, value, value.draft, engine.digest(value.draft), p, reason, request_id, source='STANDARD')
    return value, True


def overview(organization):
    """Standard workflows on the workflow list page."""
    from .itsm_flow import LABELS as PROCESS
    found = {d.code: d for d in ProcessDefinition.objects.filter(organization=organization, code__in=CODES.values()).select_related('published')}
    return [dict(process=k, label=f'{PROCESS[k]} 표준 워크플로우', definition=found.get(code), applied=workflow(organization, k),
                 actions=' · '.join(LABELS[a] for a in SPEC[k])) for k, code in CODES.items()]
