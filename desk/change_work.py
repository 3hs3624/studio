"""Change management additions (ADR-019): per-type processes, work orders and planned CI updates.

- Per-type process (유형별 프로세스, ProcessVariant): the value of an attribute (change: `type`) selects the steps.
  Change flags: approval (승인 단계), full_plan (시험 계획까지 필수), work_orders (작업지시 사용),
  expedite (동결 기간 예외·예정 전 착수·승인자 1명), review_required (사후 검토 필수), ci_required (구성항목 필수).
  Any object may bind a published workflow per type value (started on creation instead of the object binding).
- Work orders (작업지시): 1..n units of work of a change, a release or a service request (ADR-070) for people or work groups; the change completes only
  after all of them are done or cancelled, and takes its actual start/end from them.
- Planned CI updates (구성정보 변경 예정): attribute values compared with the current CI, kept with the change and
  applied when the change closes with a successful or partial outcome; discarded otherwise. A value that cannot be
  written then stays FAILED until a configuration manager settles it (ADR-082).
"""
import uuid

from django.db import DatabaseError, transaction
from django.db.models import Q
from django.utils import timezone

from . import services as s
from .models import (ChangeCI, ChangeCIUpdate, ChangeRequest, ChangeWorkOrder, ConfigurationItem, Group, Membership, Person,
                     ProcessVariant, WORK_ORDER_STATUSES)
from .resource_rules import retirable
from .resource_steps import retired
from .work_bundles import _allow, apply, before_of, can_edit, position, put_before, room, save, usable, waiting_for

# ---------------------------------------------------------------- per-type processes

DEFAULTS = {
    'CHANGE': [
        dict(value='NORMAL', name='일반', description='접수 → 변경계획 → 변경 승인 → 처리 → 사후검토 → 종료',
             approval=True, full_plan=True, work_orders=True, expedite=False, review_required=False, ci_required=True),
        dict(value='EMERGENCY', name='긴급', description='신속 승인(1명), 동결 기간 예외, 예정 전 착수, 사후 검토 필수',
             approval=True, full_plan=True, work_orders=True, expedite=True, review_required=True, ci_required=True),
        dict(value='STANDARD', name='단순', description='사전 승인된 단순 변경: 접수 → 변경계획 → 처리 → 사후검토 → 종료',
             approval=False, full_plan=False, work_orders=False, expedite=False, review_required=False, ci_required=True),
    ],
}
FLAGS = ['approval', 'full_plan', 'work_orders', 'expedite', 'review_required', 'ci_required']


def ensure(org):
    """Register the system variants of this organization once (operator changes are kept)."""
    for key, rows in DEFAULTS.items():
        existing = set(ProcessVariant.objects.filter(organization=org, object_key=key, attribute='type').values_list('value', flat=True))
        for row in rows:
            if row['value'] not in existing:
                ProcessVariant.objects.create(organization=org, object_key=key, attribute='type', system=True, **row)


def variant(org, key, value, attribute='type'):
    ensure(org)
    return ProcessVariant.objects.filter(organization=org, object_key=key, attribute=attribute, value=value, active=True).first()


def flags(c):
    """Flags of a change's type; an inactive or missing variant falls back to the system defaults of the type.
    The workflow decides whether the approval stage follows the type or is never or always used (ADR-064)."""
    row = variant(c.organization, 'CHANGE', c.type)
    default = next((d for d in DEFAULTS['CHANGE'] if d['value'] == c.type), DEFAULTS['CHANGE'][0])
    out = {f: getattr(row, f) if row else default[f] for f in FLAGS}
    from .stage_actions import approval_needed
    out['approval'] = approval_needed(c, 'CHANGE', out['approval'])
    return out


def types(org, key='CHANGE'):
    ensure(org)
    return list(ProcessVariant.objects.filter(organization=org, object_key=key, attribute='type', active=True).order_by('value'))


def variant_data(v):
    return dict(id=str(v.id), object=v.object_key, attribute=v.attribute, value=v.value, name=v.name, description=v.description,
                active=v.active, system=v.system, workflow_version_id=str(v.workflow_id) if v.workflow_id else None,
                version=v.row_version, **{f: getattr(v, f) for f in FLAGS})


def workflow_for(actor, key, obj):
    """A published workflow bound to the type value of this record (any object), else None."""
    from .objects import values
    rows = ProcessVariant.objects.filter(organization=actor.organization, object_key=key, active=True, workflow__isnull=False)
    if not rows.exists(): return None
    current = values(actor.organization, key, obj)
    for row in rows:
        if str(current.get(row.attribute)) == row.value: return row
    return None


def save_variant(p, data, request_id, target):
    from .permissions import require
    s.check_fields(data, ['object', 'attribute', 'value', 'name', 'description', 'active', 'workflow_version_id', *FLAGS, 'expected_version', 'reason'],
                   ['name', 'expected_version', 'reason'])
    if target:
        row = ProcessVariant.objects.select_for_update().filter(organization=p.organization, id=target).first()
        if not row: s.fail('NOT_FOUND', '유형별 프로세스를 찾을 수 없습니다.', 404)
        s.version(row, data)
        if row.system and any(k in data for k in ('object', 'attribute', 'value')): s.fail('SYSTEM_VARIANT', '시스템 유형의 값은 바꿀 수 없습니다.', 409)
    else:
        if data.get('expected_version') != 0: s.fail('VERSION_CONFLICT', '최신 내용을 다시 확인하십시오.', 409)
        from .objects import spec
        key = data.get('object')
        if not isinstance(key, str): s.fail('INVALID_OBJECT', '객체를 선택하십시오.')
        spec(key, p.organization)
        attribute = s.text(data, 'attribute', 60, False) or 'type'
        from .objects import fields
        if attribute not in {f['key'] for f in fields(p.organization, key)}: s.fail('INVALID_ATTRIBUTE', '객체의 속성을 선택하십시오.')
        value = s.text(data, 'value', 100)
        if ProcessVariant.objects.filter(organization=p.organization, object_key=key, attribute=attribute, value=value).exists():
            s.fail('DUPLICATE', '같은 값의 유형별 프로세스가 있습니다.', 409)
        row = ProcessVariant(organization=p.organization, object_key=key, attribute=attribute, value=value, row_version=0)
    require(p, 'change.manage' if row.object_key == 'CHANGE' else 'config.manage')
    row.name = s.text(data, 'name', 100)
    if 'description' in data: row.description = s.text(data, 'description', 500, False)
    for f in FLAGS + ['active']:
        if f in data:
            if type(data[f]) is not bool: s.fail('INVALID_FIELD', f'{f}는 참/거짓입니다.')
            setattr(row, f, data[f])
    if 'workflow_version_id' in data:
        if data['workflow_version_id'] in (None, ''): row.workflow = None
        else:
            from . import process_engine as engine
            row.workflow = engine.version(p, s.identifier(data['workflow_version_id']), 'WORKFLOW', True)
    row.updated_by = p
    row.row_version += 1
    row.save()
    s.record(p, row, 'PROCESS_VARIANT_SAVED', request_id, after={**variant_data(row), 'reason': s.text(data, 'reason', 500)})
    return variant_data(row), 201 if row.row_version == 1 else 200


# ---------------------------------------------------------------- work orders

OPEN_WORK = ['OPEN', 'IN_PROGRESS']
WORK_CHANGE_STATES = ['ASSESSMENT', 'APPROVAL', 'SCHEDULED', 'IMPLEMENTING']
PARENT = {'CHANGE': 'change', 'RELEASE': 'release', 'SERVICE_REQUEST': 'ticket'}
RUNNING = {'CHANGE': ['SCHEDULED', 'IMPLEMENTING'], 'RELEASE': ['BUILD', 'TESTING', 'DEPLOYMENT'], 'SERVICE_REQUEST': ['IN_PROGRESS']}  # the work can start
SCHEDULE = {'OPTIONAL': '선택', 'REQUIRED': '필수'}
RESULT = {'TEXT': '내용만 입력', 'OUTCOME': '성공·실패와 내용'}
OUTCOMES = {'SUCCESS': '성공', 'FAILED': '실패'}
FOLLOW_UPS = {'REWORK': '재작업', 'BACKOUT': '복구', 'CONTINUE': '계속'}
LABELS = {'OPEN': '배정', 'IN_PROGRESS': '수행', 'DONE': '완료', 'CANCELLED': '취소'}


def _cc():
    from . import change_control
    return change_control


def work_query(p):
    """Change staff see every work order of changes and releases, service managers those of requests; others see the work
    orders of their groups, of the requests their groups handle, their own and delegated ones."""
    from .itsm_flow import delegators
    from .access_graph import group_ids
    from .object_security import row_filter
    qs = ChangeWorkOrder.objects.filter(organization=p.organization).select_related('change', 'release', 'ticket', 'group', 'assignee', 'created_by').prefetch_related('predecessors__before')
    mine = Q(assignee=p) | Q(assignee_id__in=delegators(p)) | Q(group_id__in=group_ids(p))
    if _cc().staff(p): mine |= Q(ticket__isnull=True) | Q(ticket__group_id__in=group_ids(p))
    if s.manager(p): mine |= Q(ticket__isnull=False)
    qs = qs.filter(mine)
    return row_filter(p, 'WORK_ORDER', qs)  # ROW data restrictions configured for WORK_ORDER (ADR-007)


def get_work(p, ident, lock=False):
    qs = work_query(p)
    if lock: qs = qs.select_for_update(of=('self',))
    row = qs.filter(id=ident).first()
    if not row: s.fail('NOT_FOUND', '작업지시를 찾을 수 없습니다.', 404)
    return row


def can_do(p, w):
    """Assignee, the assignee's delegate, a group member of an unassigned work order, or a change manager."""
    from .itsm_flow import acts_for
    from .access_graph import group_ids
    if _cc().change_manager(p) or acts_for(p, w.assignee_id): return True
    return w.assignee_id is None and w.group_id in group_ids(p)


def can_manage(p, key, obj):
    """May withdraw and arrange the work orders of the record."""
    from .itsm_flow import _can_work
    return _can_work(p, key, obj)


def can_order(p, obj, key='CHANGE'):
    from .itsm_flow import workflow_managed
    from .stage_actions import permitted
    return permitted(p, key, obj, 'WORK_ORDER') and not (key == 'SERVICE_REQUEST' and workflow_managed(key, obj))


def scheduled(record, key):
    """Do the work orders of this process need a planned start and end (작업 일정, a setting of the workflow)?"""
    from .stage_actions import profile
    return profile(record, key)['work_schedule'] == 'REQUIRED'


def asks_outcome(record, key):
    """Does [작업 완료] ask for 성공 or 실패 (ADR-075)? A failure keeps the next work closed until the owner decides."""
    from .stage_actions import profile
    return profile(record, key)['work_result'] == 'OUTCOME'


def failed_open(w): return w.status == 'DONE' and w.outcome == 'FAILED' and not w.follow_up


def order_mode(c):
    """Work orders of this change now: 'OFF' (type or stage), 'OPTIONAL' or 'REQUIRED' (workflow stage, ADR-063)."""
    from .stage_actions import rule
    found = rule('CHANGE', c, 'WORK_ORDER')
    return 'OFF' if not found else 'REQUIRED' if found['required'] else 'OPTIONAL'


def uses_orders(obj, key='CHANGE'):
    """Does any stage of the workflow offer work orders for this record (change type)?"""
    from .stage_actions import SPEC, rule
    return any(rule(key, obj, 'WORK_ORDER', st) for st in SPEC[key]['WORK_ORDER'][0])


def startable(w):
    """The record is in a stage where its work is done; the work of a deployment waits for the planned start."""
    from .release_rules import started
    return w.parent.status in RUNNING[w.parent_key] and (w.parent_key != 'RELEASE' or w.parent.status != 'DEPLOYMENT' or started(w.parent))


def work_actions(p, w):
    from .statemachine import disabled
    if w.status not in OPEN_WORK:
        return [a for a in ['FOLLOW_UP'] if failed_open(w) and w.parent.status in RUNNING[w.parent_key] and can_manage(p, w.parent_key, w.parent) and a not in disabled(p.organization, 'WORK_ORDER')]
    from .policies import value
    acts = []
    if can_do(p, w):
        if w.status == 'OPEN':
            if w.assignee_id is None: acts.append('TAKE')
            if startable(w) and not waiting_for(w): acts.append('START')
        else: acts.append('DONE')
        if w.assignee_id and value(w, 'work.give_back', 'use') in (('ON', 'OPEN') if w.status == 'OPEN' else ('ON',)): acts.append('GIVE_BACK')
    if w.status == 'OPEN' and can_manage(p, w.parent_key, w.parent): acts.append('CANCEL')
    off = disabled(p.organization, 'WORK_ORDER')
    return [a for a in acts if a not in off]


def _iso(v): return v.isoformat() if v else None


def parent_data(w):
    from .itsm_flow import LABELS as NAMES, url
    obj = w.parent
    return dict(object=w.parent_key, label=NAMES[w.parent_key], id=str(obj.id), number=obj.number, title=obj.title, status=obj.status, url=url(w.parent_key, obj.id))


def work_data(p, w, detail=False):
    d = dict(id=str(w.id), number=w.number, title=w.title, status=w.status, group={'id': str(w.group_id), 'name': w.group.name},
             assignee=s.person_data(w.assignee) if w.assignee_id else None,
             change={'id': str(w.change_id), 'number': w.change.number, 'title': w.change.title, 'status': w.change.status} if w.change_id else None,
             parent=parent_data(w), position=w.position, before=[dict(id=str(x.before_id), number=x.before.number, status=x.before.status) for x in w.predecessors.all()], waiting_for=waiting_for(w),
             planned_start=_iso(w.planned_start), planned_end=_iso(w.planned_end), actual_start=_iso(w.actual_start), actual_end=_iso(w.actual_end),
             outcome=w.outcome, follow_up=w.follow_up, created_at=_iso(w.created_at), version=w.row_version, allowed_actions=work_actions(p, w))
    if detail:
        d.update(follow_reason=w.follow_reason, ask_outcome=asks_outcome(w.parent, w.parent_key))
        d.update(instructions=w.instructions, result=w.result, created_by=s.person_data(w.created_by),
                 can_arrange=w.status == 'OPEN' and can_manage(p, w.parent_key, w.parent))
    return d


def _moment(data, key):
    return _cc().moment(data.get(key), key) if data.get(key) else None


def add_work(p, key, obj, request_id, **values):
    """One work order of a record, with its record of creation."""
    from .numbers import new as new_number
    w = ChangeWorkOrder.objects.create(organization=p.organization, number=new_number(p.organization, 'WO'), created_by=p, **{PARENT[key]: obj}, **values)
    s.record(p, w, 'WORK_ORDER_CREATED', request_id, after={key.lower(): obj.number, 'group': w.group.name, 'assignee': str(w.assignee_id) if w.assignee_id else None})
    from .objects import created
    created(p, 'WORK_ORDER', w)
    return w


def _noted(p, key, obj, text):
    """The record's own history shows what happened to its work orders; requests keep it in the audit trail, because the
    requester reads their status history."""
    if key != 'SERVICE_REQUEST': _cc().history(p, key, obj, obj.status, text)


def _for_new(p, key, data, target):
    """The locked record that gets work orders."""
    from .itsm_flow import _load, workflow_managed
    from .stage_actions import require
    obj = _cc().get_change(p, target, True) if key == 'CHANGE' else _load(p, key, target, True)
    s.version(obj, data)
    if not uses_orders(obj, key):
        s.fail('WORK_ORDERS_DISABLED', '이 유형의 변경은 작업지시를 사용하지 않습니다(워크플로우·유형별 프로세스 설정).' if key == 'CHANGE' else '작업지시를 사용하지 않는 업무입니다(워크플로우의 단계별 액션 설정).', 409)
    if key == 'SERVICE_REQUEST' and workflow_managed(key, obj): s.fail('WORKFLOW_MANAGED', '연결된 워크플로우 업무·결재 화면에서 처리하십시오.', 409)
    require(p, key, obj, 'WORK_ORDER')
    return obj


def _ordered(p, key, obj, made):
    s.bump(obj)
    _noted(p, key, obj, f"작업지시 {len(made)}건: {', '.join(w.number for w in made)}")
    return dict(id=str(obj.id), version=obj.row_version, work_orders=[work_data(p, w) for w in made]), 201


def _window(record, key, data):
    start, end = _moment(data, 'planned_start'), _moment(data, 'planned_end')
    if not (start and end) and scheduled(record, key): s.fail('WINDOW_REQUIRED', '작업지시의 시작·종료 예정 일시를 입력하십시오.')
    if start and end and end <= start: s.fail('INVALID_WINDOW', '종료 예정 일시는 시작 이후여야 합니다.')
    return start, end


def apply_bundle(p, key, data, request_id, target):
    """Adds the work orders of a template (작업 묶음)."""
    from .stage_actions import confirm
    s.check_fields(data, ['template_id', 'expected_version'], ['template_id', 'expected_version'])
    obj = _for_new(p, key, data, target)
    template = usable(obj, key).filter(id=s.identifier(data['template_id'])).first()
    if not template: s.fail('NOT_FOUND', '작업 묶음을 찾을 수 없습니다.', 404)
    confirm(p, key, obj, 'WORK_ORDER', request_id)
    return _ordered(p, key, obj, apply(p, key, obj, template, request_id))


def arrange(p, data, request_id, target):
    """Order, predecessors and schedule of a work order that has not started."""
    s.check_fields(data, ['position', 'before_ids', 'planned_start', 'planned_end', 'expected_version'], ['expected_version'])
    w = get_work(p, target, True); s.version(w, data)
    if w.status != 'OPEN': s.fail('INVALID_STATE', '시작하지 않은 작업지시만 순서와 일정을 바꿀 수 있습니다.', 409)
    if not can_manage(p, w.parent_key, w.parent): s.fail('FORBIDDEN', '작업지시를 고칠 권한이 없습니다.', 403)
    if 'position' in data: w.position = position(data['position'])
    if 'planned_start' in data or 'planned_end' in data:
        w.planned_start, w.planned_end = _window(w.parent, w.parent_key, {'planned_start': _iso(w.planned_start), 'planned_end': _iso(w.planned_end), **data})
    if 'before_ids' in data:
        type(w.parent).objects.select_for_update(of=('self',)).get(id=w.parent.id)  # two edits at once could close a circle
        put_before(w, before_of(w.parent, data['before_ids']))
    s.bump(w)
    s.record(p, w, 'WORK_ORDER_ARRANGED', request_id, after={'position': w.position, 'before': [x.before.number for x in w.predecessors.select_related('before')]})
    return work_data(p, get_work(p, w.id), True), 200


def create_work(p, key, data, request_id, target):
    """1..n work orders: one per selected assignee, or one for the work group queue when nobody is selected."""
    s.check_fields(data, ['title', 'instructions', 'group_id', 'assignee_ids', 'planned_start', 'planned_end', 'position', 'before_ids', 'expected_version'],
                   ['title', 'instructions', 'group_id', 'expected_version'])
    c = _for_new(p, key, data, target)
    from .stage_actions import confirm
    group = Group.objects.filter(organization=p.organization, id=s.identifier(data['group_id']), active=True).first()
    if not group: s.fail('INVALID_GROUP', '활성 작업그룹을 선택하십시오.')
    raw = data.get('assignee_ids') or []
    from .policies import value
    most = value(p.organization, 'work.assignees', 'people')
    if not isinstance(raw, list) or len(raw) > most or len(set(map(str, raw))) != len(raw): s.fail('INVALID_ASSIGNEE', f'작업자는 {most}명 이내로 중복 없이 선택하십시오.')
    people = []
    for value in raw:
        person = Person.objects.filter(organization=p.organization, id=s.identifier(value), active=True, user__is_active=True).first()
        if not person or not Membership.objects.filter(group=group, person=person).exists(): s.fail('INVALID_ASSIGNEE', '선택한 작업그룹의 활성 구성원을 지정하십시오.')
        people.append(person)
    start, end = _window(c, key, data)
    order, before = position(1 if data.get('position') is None else data['position']), before_of(c, data.get('before_ids'))
    room(c, len(people) or 1)
    confirm(p, key, c, 'WORK_ORDER', request_id)
    title, instructions = s.text(data, 'title', 200), s.text(data, 'instructions', 20000)
    created = []
    for person in people or [None]:
        w = add_work(p, key, c, request_id, title=title, instructions=instructions, group=group, assignee=person, planned_start=start, planned_end=end, position=order)
        if before: put_before(w, before)
        created.append(w)
    return _ordered(p, key, c, created)


def work_action(p, data, request_id, target):
    s.check_fields(data, ['action', 'result', 'outcome', 'follow_up', 'reason', 'expected_version'], ['action', 'expected_version'])
    w = get_work(p, target, True); s.version(w, data)
    action = data['action']
    if action not in work_actions(p, w): s.fail('INVALID_TRANSITION', '현재 상태에서 수행할 수 없는 동작이거나 권한이 없습니다.', 409)
    from .itsm_flow import note, represented
    old = w.status
    text = ''
    if action == 'TAKE':
        w.assignee = p
        text = note(p, w, s.text(data, 'reason', 2000, False))
    elif action == 'START':
        if w.assignee_id is None: w.assignee = p
        w.status, w.actual_start = 'IN_PROGRESS', timezone.now()
        text = note(p, w, s.text(data, 'reason', 2000, False))
    elif action == 'DONE':
        if asks_outcome(w.parent, w.parent_key):
            if data.get('outcome') not in OUTCOMES: s.fail('OUTCOME_REQUIRED', '작업 결과를 성공과 실패 중에서 고르십시오.')
            w.outcome = data['outcome']
        w.result = note(p, w, s.text(data, 'result', 20000))
        w.status, w.actual_end = 'DONE', timezone.now()
        text = (f'{OUTCOMES[w.outcome]} · ' if w.outcome else '') + w.result
    elif action == 'FOLLOW_UP': return _follow_up(p, w, data, request_id)
    elif action == 'GIVE_BACK':
        text = note(p, w, s.text(data, 'reason', 2000))
        w.status, w.assignee, w.actual_start = 'OPEN', None, None
    else:
        text = s.text(data, 'reason', 2000)
        w.status = 'CANCELLED'
    s.bump(w)
    s.record(p, w, f'WORK_ORDER_{action}', request_id, before={'status': old}, after={'status': w.status, 'note': text[:500],
                                                                                     'on_behalf_of': str(represented(p, w.assignee_id) or '') or None})
    key, c = w.parent_key, w.parent
    if old != w.status or action == 'GIVE_BACK':
        _noted(p, key, c, f"작업지시 {w.number} {'그룹에 되돌림' if action == 'GIVE_BACK' else LABELS[w.status]}" + (f': {text}' if text else ''))
    if action == 'DONE': _tell_done(p, w)
    if key == 'CHANGE' and action == 'START' and c.status == 'SCHEDULED' and window_open(c):  # the first work order starts the work of the change
        c = _cc().get_locked(c)
        c.actual_start = c.actual_start or w.actual_start
        _cc().move(p, 'CHANGE', c, 'IMPLEMENTING', request_id, f'작업지시 {w.number} 시작')
    return work_data(p, w, True), 200


def _tell_done(p, w):
    """The owner of the record hears that the work ended; after a failure nobody else may start."""
    from .process_marks import tell
    owner, line = [w.parent.assignee], f'{w.number} {w.title}\n{w.result}'
    if w.outcome == 'FAILED': tell('WORK_ORDER', w, owner, '작업 실패', f'{line}\n다음 작업을 멈췄습니다. 재작업, 복구, 계속 가운데 하나를 고르십시오.')
    else:
        tell('WORK_ORDER', w, owner, '작업 완료', line, skip=p.id)
        _tell_followers(p, w)


def _follow_up(p, w, data, request_id):
    """[실패 처리 결정]: the work is done again or taken back by a new work order that the next work waits for, or the next
    work goes on as it is."""
    choice, reason = data.get('follow_up'), s.text(data, 'reason', 2000)
    if choice not in FOLLOW_UPS: s.fail('INVALID_FIELD', '재작업, 복구, 계속 가운데 하나를 고르십시오.')
    key, obj = w.parent_key, w.parent
    type(obj).objects.select_for_update(of=('self',)).get(id=obj.id)
    w.follow_up, w.follow_reason = choice, reason
    s.bump(w)
    made = None
    if choice != 'CONTINUE':
        room(obj, 1)
        plan = getattr(obj, 'backout_plan', '') if choice == 'BACKOUT' else ''
        made = add_work(p, key, obj, request_id, title=f"{'재작업' if choice == 'REWORK' else '원복'}: {w.title}"[:200], instructions=plan.strip() or f'{w.instructions}\n\n앞 작업의 결과: {w.result}\n사유: {reason}',
                        group=w.group, assignee=w.assignee, position=w.position)
        from .models import WorkOrderPredecessor
        WorkOrderPredecessor.objects.bulk_create([WorkOrderPredecessor(organization_id=w.organization_id, work_order=link.work_order, before=made) for link in w.followers.select_related('work_order') if link.work_order.status == 'OPEN'])
    s.record(p, w, 'WORK_ORDER_FOLLOW_UP', request_id, after={'follow_up': choice, 'reason': reason, 'made': made.number if made else None})
    _noted(p, key, obj, f'작업지시 {w.number} 실패 처리: {FOLLOW_UPS[choice]}' + (f'({made.number})' if made else '') + f'. {reason}')
    if choice == 'CONTINUE': _tell_followers(p, w)
    return work_data(p, get_work(p, w.id), True), 200


def _tell_followers(p, w):
    """The people of the work orders that can start now, because `w` was the last one they waited for."""
    from .process_marks import tell
    for link in w.followers.select_related('work_order__assignee', 'work_order__group').prefetch_related('work_order__predecessors__before'):
        x = link.work_order
        if x.status != 'OPEN' or waiting_for(x): continue
        people = [x.assignee] if x.assignee_id else [m.person for m in Membership.objects.filter(group=x.group, person__active=True).select_related('person')]
        tell('WORK_ORDER', x, people, '선행 작업 완료', f'{w.number} {w.title} 작업이 끝나 시작할 수 있습니다.', skip=p.id)


def window_open(c, now=None):
    """Work and its completion wait for the approved start time; the expedite flag of the type lifts this."""
    return flags(c)['expedite'] or not c.planned_start or (now or timezone.now()) >= c.planned_start


def complete_blocked(c):
    """Everything that keeps [처리완료] of a change from being used now, or None."""
    from .stage_conditions import blocked
    count, out = open_work(c).count(), []
    if count: out.append(f'완료되지 않은 작업지시가 {count}건 있습니다.')
    if failures(c).exists(): out.append('실패한 작업지시의 처리를 결정하지 않았습니다.')
    if not window_open(c): out.append(f'작업 시작 예정 시각({timezone.localtime(c.planned_start):%m.%d %H:%M}) 전입니다.')
    return blocked('CHANGE', c, out)


def open_work(obj):
    return obj.work_orders.filter(status__in=OPEN_WORK)


def failures(obj): return obj.work_orders.filter(status='DONE', outcome='FAILED', follow_up='')


def no_open_work(obj):
    no_failed_work(obj)
    no_unfinished_work(obj)


def no_failed_work(obj):
    undecided = list(failures(obj).values_list('number', flat=True)[:5])
    if undecided: s.fail('WORK_FAILED', '실패한 작업지시의 처리를 먼저 결정하십시오: ' + ', '.join(undecided), 409)


def no_unfinished_work(obj):
    pending = list(open_work(obj).values_list('number', flat=True)[:5])
    if pending: s.fail('WORK_ORDERS_OPEN', '완료되지 않은 작업지시가 있습니다: ' + ', '.join(pending), 409)


def work_answered(c):
    from .stage_actions import decisions, done as ordered, rule
    if decisions('CHANGE', c).get('WORK_ORDER') and rule('CHANGE', c, 'WORK_ORDER') and not ordered('CHANGE', c, 'WORK_ORDER'):
        s.fail('WORK_ORDER_MISSING', '작업 지시 여부가 Y인데 작업지시가 없습니다. 작업지시를 추가하거나 N으로 바꾸십시오.', 409)


def in_window(c, now=None):
    if not window_open(c, now): s.fail('WINDOW_NOT_OPEN', '승인된 작업 시작 시각 전에는 처리를 완료할 수 없습니다.', 409)


def before_complete(c):
    """Gate and actual times for COMPLETE: every work order is done or cancelled; times come from the work orders."""
    no_open_work(c)
    work_answered(c)
    done = ChangeWorkOrder.objects.filter(change=c, status='DONE')
    starts = [x for x in done.values_list('actual_start', flat=True) if x]
    ends = [x for x in done.values_list('actual_end', flat=True) if x]
    if starts and (not c.actual_start or min(starts) < c.actual_start): c.actual_start = min(starts)
    return max(ends) if ends else None


def cancel_open_work(p, c, request_id, reason):
    for w in open_work(c):
        w.status = 'CANCELLED'; s.bump(w)
        s.record(p, w, 'WORK_ORDER_CANCEL', request_id, after={'status': 'CANCELLED', 'note': reason})


# ---------------------------------------------------------------- planned CI updates

CI_FIELDS = {'name': '이름', 'type': '유형', 'status': '상태', 'serial_number': '일련번호'}
CI_STATUS = ['ACTIVE', 'INACTIVE', 'RETIRED']


def ci_value(ci, attribute):
    if attribute in CI_FIELDS: return getattr(ci, attribute)
    return (ci.attributes or {}).get(attribute[len('attributes.'):])


def attribute_label(attribute):
    return CI_FIELDS.get(attribute) or f"속성 {attribute[len('attributes.'):]}"


def _attribute(raw):
    if not isinstance(raw, str): s.fail('INVALID_ATTRIBUTE', '변경할 속성을 선택하십시오.')
    if raw in CI_FIELDS: return raw
    if raw.startswith('attributes.') and 0 < len(raw) - len('attributes.') <= 80 and raw[len('attributes.'):].replace('_', '').replace('-', '').isalnum():
        return raw
    s.fail('INVALID_ATTRIBUTE', '이름·유형·상태·일련번호 또는 attributes.<키> 형식의 속성만 변경할 수 있습니다.')


def _proposed(attribute, raw):
    if attribute == 'status':
        if raw not in CI_STATUS: s.fail('INVALID_FIELD', 'CI 상태는 ACTIVE·INACTIVE·RETIRED 중 하나입니다.')
        return raw
    if attribute in ('name', 'type'):
        if not isinstance(raw, str) or not raw.strip() or len(raw) > (200 if attribute == 'name' else 80): s.fail('INVALID_FIELD', '값을 입력하십시오.')
        return raw.strip()
    if attribute == 'serial_number':
        if not isinstance(raw, str) or len(raw) > 200: s.fail('INVALID_FIELD', '일련번호는 200자 이내입니다.')
        return raw.strip()
    if raw is not None and not isinstance(raw, (str, int, float, bool)): s.fail('INVALID_FIELD', '속성 값은 문자·숫자·참/거짓입니다.')
    if isinstance(raw, str) and len(raw) > 1000: s.fail('INVALID_FIELD', '속성 값은 1000자 이내입니다.')
    return raw


def plan_ci(p, data, request_id, target):
    """Add or replace a planned CI update, or withdraw one (`remove`)."""
    s.check_fields(data, ['ci_id', 'attribute', 'value', 'remove', 'expected_version'], ['ci_id', 'attribute', 'expected_version'])
    c = _cc().get_change(p, target, True); s.version(c, data)
    if not _cc().values_open(c): s.fail('INVALID_STATE', '구성 항목의 바꿀 값은 변경계획 단계에서만 입력합니다.' if _cc().plan_only(c) else '종료·사후 검토 단계의 변경은 구성정보 변경을 바꿀 수 없습니다.', 409)
    if not _cc().can_work(p, c): s.fail('FORBIDDEN', '구성정보 변경 권한이 없습니다.', 403)
    ci = s.resources_query(p, ConfigurationItem).filter(id=s.identifier(data['ci_id'])).first()
    if not ci: s.fail('NOT_FOUND', '구성항목을 찾을 수 없습니다.', 404)
    attribute = _attribute(data['attribute'])
    pending = ChangeCIUpdate.objects.filter(change=c, ci=ci, attribute=attribute, status='PENDING')
    if data.get('remove') is True:
        if not pending.exists(): s.fail('NOT_FOUND', '예정된 구성정보 변경이 없습니다.', 404)
        pending.update(status='DISCARDED', note='변경 담당자가 철회')
        action = 'CHANGE_CI_UPDATE_WITHDRAWN'
    else:
        if 'value' not in data: s.fail('INVALID_FIELD', '변경 값을 입력하십시오.')
        value = _proposed(attribute, data['value'])
        if value == ci_value(ci, attribute): s.fail('NO_CHANGE', '현재 값과 같습니다.')
        if attribute == 'status' and value == 'RETIRED': retirable(ci)
        if not ChangeCI.objects.filter(change=c, ci=ci).exists():
            _cc()._add_ci(p, c, str(ci.id)); _cc().refresh_risk(c)
        pending.update(status='DISCARDED', note='새 변경 값으로 대체')
        ChangeCIUpdate.objects.create(organization=p.organization, change=c, ci=ci, attribute=attribute, baseline=ci_value(ci, attribute), proposed=value, created_by=p)
        action = 'CHANGE_CI_UPDATE_PLANNED'
    s.bump(c)
    s.record(p, c, action, request_id, after={'ci': ci.ci_no, 'attribute': attribute})
    return _cc().change_data(p, c, True), 200


def _apply_ci(p, u, request_id):
    """Writes one planned value to its CI; raises when that is not possible."""
    from .cmdb import _set, CORE
    c, now = u.change, timezone.now()
    ci = ConfigurationItem.objects.select_for_update().get(id=u.ci_id)
    if ci.status == 'MERGED': s.fail('CI_MERGED', '다른 구성항목에 병합된 구성항목입니다.', 409)
    before, warned = ci_value(ci, u.attribute), None
    drift = before != u.baseline
    if u.attribute == 'status':
        if u.proposed == 'RETIRED' and ci.status != 'RETIRED': warned = retirable(ci); ci.retired_at = now
        ci.status = u.proposed
    elif u.attribute in CI_FIELDS: _set(ci, u.attribute, u.proposed, 'MANUAL')  # manual edits win (ADR-008)
    else:
        # CMDB attribute namespace: never routed to a core field even when the key is e.g. "name"
        key = u.attribute[len('attributes.'):]
        if u.proposed is None: ci.attributes.pop(key, None)
        else: ci.attributes[key] = u.proposed
        if key not in CORE: ci.attribute_sources[key] = 'MANUAL'
    ci.row_version += 1
    ci.save()
    u.status, u.applied_at = 'APPLIED', now
    u.note = f'계획 시점 값({u.baseline!r})과 반영 직전 값({before!r})이 달랐음'[:300] if drift else ''
    u.save(update_fields=['status', 'applied_at', 'note'])
    s.record(p, ci, 'CI_UPDATED_BY_CHANGE', request_id, before={u.attribute: before}, after={u.attribute: u.proposed, 'change': c.number, **({'warning': warned} if warned else {})})
    if warned is not None: retired(p, ci, warned)


def settle_ci_updates(p, c, request_id):
    """On a final change status: apply the planned CI updates (closed, successful or partial outcome) or discard them.
    A value that cannot be written does not keep the change open: it stays as FAILED for the configuration managers."""
    pending = list(ChangeCIUpdate.objects.filter(change=c, status='PENDING').select_related('ci', 'change'))
    if not pending: return
    if c.status == 'CLOSED' and c.outcome in ('SUCCESSFUL', 'PARTIAL'):
        failed = []
        for u in pending:
            if u.chosen is False:
                u.status, u.note = 'DISCARDED', '부분 성공: 반영하지 않기로 함'
                u.save(update_fields=['status', 'note'])
                continue
            try:
                with transaction.atomic(): _apply_ci(p, u, request_id)
            except (s.BusinessError, DatabaseError) as exc:
                why = exc.message if isinstance(exc, s.BusinessError) else '저장 오류'
                u.status, u.applied_at, u.note = 'FAILED', None, why[:300]
                u.save(update_fields=['status', 'applied_at', 'note'])
                failed.append(u)
        if failed:
            s.record(p, c, 'CHANGE_CI_UPDATE_FAILED', request_id, after={'failed': [dict(ci=u.ci.ci_no, attribute=u.attribute, reason=u.note) for u in failed]})
            _tell_failed(p, c, failed)
    else:
        reason = '변경 실패로 반영하지 않음' if c.status == 'CLOSED' else '변경 반려·취소로 반영하지 않음'
        ChangeCIUpdate.objects.filter(change=c, status='PENDING').update(status='DISCARDED', note=reason)


def _tell_failed(p, c, failed):
    """The configuration managers who may open the change; the assignee learns it as well."""
    from .permissions import people_with
    from .process_marks import tell
    people = [x for x in people_with(c.organization, 'cmdb.manage') if _cc().change_query(x).filter(id=c.id).exists()]
    lines = '\n'.join(f'{u.ci.ci_no} {attribute_label(u.attribute)}: {u.note}' for u in failed[:10])
    tell('CHANGE', c, [*people, *([c.assignee] if c.assignee_id else [])], '구성정보 반영 실패', f'변경은 끝났지만 구성항목 값 {len(failed)}건을 반영하지 못했습니다. 구성 관리자가 다시 반영하거나 반영하지 않음으로 정리합니다.\n{lines}')


def failed_updates(p, **where):
    """Values the configuration manager still has to settle."""
    from . import cmdb
    if not cmdb.manager(p): return ChangeCIUpdate.objects.none()
    return ChangeCIUpdate.objects.filter(organization=p.organization, status='FAILED', ci__in=cmdb.ci_query(p), **where).select_related('ci', 'change').order_by('created_at')


def failed_choices(p, **where):
    return [dict(value=str(u.id), label=f'{u.change.number} · {u.ci.ci_no} · {attribute_label(u.attribute)} → {"(삭제)" if u.proposed is None else u.proposed}') for u in failed_updates(p, **where)[:100]]


def failed_cis(p):
    """The CIs of these values, for 내 할 일."""
    from . import cmdb
    return cmdb.ci_query(p).filter(id__in=failed_updates(p).order_by().values('ci_id'))


def failed_row(ci):
    return dict(type='구성항목', number=ci.ci_no, title=ci.name, url=f'/cis/{ci.id}', status=ci.status, status_label='변경 값 반영 실패', owner=ci.owner_group.name if ci.owner_group_id else '-', created_at=ci.created_at, due=None)


def settle_failed(p, data, request_id, target):
    """The configuration manager applies a failed value again, or drops it with a reason."""
    s.check_fields(data, ['update_id', 'decision', 'reason'], ['update_id', 'decision'])
    from .cmdb import require_manager
    require_manager(p)
    u = failed_updates(p).select_for_update(of=('self',)).filter(id=s.identifier(data['update_id'])).first()
    if not u: s.fail('NOT_FOUND', '반영하지 못한 변경 값을 찾을 수 없습니다.', 404)
    if data['decision'] not in FAILED_CHOICES: s.fail('INVALID_FIELD', '다시 반영과 반영하지 않음 중에서 고르십시오.')
    reason = s.text(data, 'reason', 200, data['decision'] == 'DISCARD')
    if data['decision'] == 'RETRY': _apply_ci(p, u, request_id)
    else:
        u.status, u.note = 'DISCARDED', f'구성 관리자가 반영하지 않기로 함: {reason}'[:300]
        u.save(update_fields=['status', 'note'])
    s.record(p, u.change, f'CHANGE_CI_UPDATE_{data["decision"]}', request_id, after={'ci': u.ci.ci_no, 'attribute': u.attribute, 'status': u.status, 'reason': reason})
    return dict(id=str(u.id), change=u.change.number, ci=u.ci.ci_no, attribute=u.attribute, status=u.status, note=u.note), 200


FAILED_CHOICES = {'RETRY': '다시 반영', 'DISCARD': '반영하지 않음'}


def status_changed(p, c, request_id=None):
    if c.status in ('CLOSED', 'CANCELLED', 'REJECTED'):
        rid = request_id or uuid.uuid4()
        settle_ci_updates(p, c, rid)
        if c.status != 'CLOSED': cancel_open_work(p, c, rid, f'변경 {c.status}')


def ci_update_rows(c, live=True):
    rows = []
    for u in ChangeCIUpdate.objects.filter(change=c).exclude(status='DISCARDED', note='새 변경 값으로 대체').select_related('ci').order_by('ci__ci_no', 'attribute', 'created_at'):
        current = ci_value(u.ci, u.attribute) if live else u.baseline
        rows.append(dict(id=str(u.id), ci={'id': str(u.ci_id), 'ci_no': u.ci.ci_no, 'name': u.ci.name}, attribute=u.attribute, label=attribute_label(u.attribute),
                         baseline=u.baseline, current=current, proposed=u.proposed, status=u.status, drift=u.status == 'PENDING' and current != u.baseline,
                         note=u.note, applied_at=_iso(u.applied_at)))
    return rows


# ---------------------------------------------------------------- CI process history

def ci_history(p, ci):
    """Records of every process that used this CI, newest first, limited to what the reader may open."""
    from . import catalog
    from .models import Problem, Ticket
    from .templatetags.desk_tags import change_label, state_label
    items = []
    tickets = Ticket.objects.filter(organization=ci.organization, resources__ci=ci).distinct()
    used = tickets.filter(type='INCIDENT').values('id')
    seen = {}
    for qs in ([s.ticket_query(p, True)] if (s.group_ids(p) or s.manager(p)) else []) + [s.ticket_query(p, False)]:
        for t in qs.filter(id__in=used).order_by('-created_at')[:50]: seen.setdefault(t.id, t)
    for t in seen.values():
        items.append(dict(kind='장애', number=t.number, title=t.title, status=state_label(t.status), at=t.created_at, url=f'/work/incidents/{t.id}' if s.staff(p, t) else f'/portal/incidents/{t.id}'))
    for t in catalog.request_query(p).filter(id__in=tickets.filter(type='SERVICE_REQUEST').values('id')).order_by('-created_at')[:50]:
        items.append(dict(kind='서비스요청', number=t.number, title=t.title, status=state_label(t.status), at=t.created_at, url=f'/portal/requests/{t.id}'))
    cc = _cc()
    if cc.staff(p):
        for pr in cc.problem_query(p).filter(incident_links__ticket__resources__ci=ci).distinct().order_by('-created_at')[:50]:
            items.append(dict(kind='문제', number=pr.number, title=pr.title, status=change_label(pr.status), at=pr.created_at, url=f'/work/problems/{pr.id}'))
        for c in cc.change_query(p).filter(ci_links__ci=ci).distinct().order_by('-created_at')[:50]:
            applied = ChangeCIUpdate.objects.filter(change=c, ci=ci, status='APPLIED').count()
            items.append(dict(kind='변경', number=c.number, title=c.title + (f' · 구성정보 {applied}건 반영' if applied else ''),
                              status=change_label(c.status), at=c.created_at, url=f'/work/changes/{c.id}'))
    items.sort(key=lambda x: x['at'], reverse=True)
    return items


def pending_for_ci(p, ci):
    """Planned updates of open changes on this CI, current vs. proposed (shown on the CI screen)."""
    cc = _cc()
    if not cc.staff(p): return []
    visible = cc.change_query(p).values('id')
    rows = ChangeCIUpdate.objects.filter(ci=ci, status='PENDING', change_id__in=visible).select_related('change').order_by('created_at')
    return [dict(change={'id': str(u.change_id), 'number': u.change.number}, label=attribute_label(u.attribute), current=ci_value(ci, u.attribute),
                 proposed=u.proposed, drift=ci_value(ci, u.attribute) != u.baseline) for u in rows]


# ---------------------------------------------------------------- command plumbing

def authorize(p, op, target):
    if op == 'vrt_save': return
    if op == 'wo_ci_failed':
        from .cmdb import require_manager
        require_manager(p); return
    if op in ('wo_create', 'wo_ci', 'wo_release', 'wo_apply_change', 'wo_apply_release'):
        _cc().require_staff(p); return
    if op in ('wo_request', 'wo_apply_request'):
        from .itsm_flow import _load
        if not can_manage(p, 'SERVICE_REQUEST', _load(p, 'SERVICE_REQUEST', target)): s.fail('FORBIDDEN', '요청 처리 권한이 없습니다.', 403)
        return
    if op in ('wo_action', 'wo_arrange'): get_work(p, target); return
    if op == 'wo_template':
        if not can_edit(p): s.fail('FORBIDDEN', '작업 묶음 관리 권한이 없습니다.', 403)
        return
    s.fail('INVALID_OPERATION', '지원하지 않는 동작입니다.', 400)


def replay(p, op, data, result, target):
    """An idempotent retry re-checks today's access before returning the cached response."""
    if op == 'vrt_save':
        from .permissions import require
        row = ProcessVariant.objects.filter(organization=p.organization, id=result.get('id')).first()
        require(p, 'change.manage' if (row and row.object_key == 'CHANGE') else 'config.manage')
    elif op in ('wo_action', 'wo_arrange'):
        w = get_work(p, target)
        if not (can_do(p, w) or can_manage(p, w.parent_key, w.parent)): s.fail('FORBIDDEN', '작업지시 처리 권한이 없습니다.', 403)
    elif op == 'wo_template': _allow(p, result['object'])
    elif op == 'wo_ci_failed': authorize(p, op, target)
    elif op in ORDERING and ORDERING[op] != 'CHANGE':
        from .itsm_flow import _load
        if not can_manage(p, ORDERING[op], _load(p, ORDERING[op], target)): s.fail('FORBIDDEN', '작업지시 권한이 없습니다.', 403)
    else:
        c = _cc().get_change(p, target)
        if not _cc().can_work(p, c): s.fail('FORBIDDEN', '변경 처리 권한이 없습니다.', 403)
    return result


ORDERING = {'wo_create': 'CHANGE', 'wo_release': 'RELEASE', 'wo_request': 'SERVICE_REQUEST',
            'wo_apply_change': 'CHANGE', 'wo_apply_release': 'RELEASE', 'wo_apply_request': 'SERVICE_REQUEST'}


def mutate(p, op, data, request_id, target):
    if op in ORDERING: return (apply_bundle if '_apply_' in op else create_work)(p, ORDERING[op], data, request_id, target)
    handlers = {'vrt_save': save_variant, 'wo_action': work_action, 'wo_arrange': arrange, 'wo_template': save, 'wo_ci': plan_ci, 'wo_ci_failed': settle_failed}
    if op not in handlers: s.fail('INVALID_OPERATION', '지원하지 않는 동작입니다.', 400)
    return handlers[op](p, data, request_id, target)
