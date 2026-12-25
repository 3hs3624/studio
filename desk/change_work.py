"""Change management additions (ADR-019): per-type processes, work orders and planned CI updates.

- Per-type process (유형별 프로세스, ProcessVariant): the value of an attribute (change: `type`) selects the steps.
  Change flags: approval (승인 단계), full_plan (시험 계획까지 필수), work_orders (작업지시 사용),
  expedite (동결 기간 예외·예정 전 착수·승인자 1명), review_required (사후 검토 필수), ci_required (구성항목 필수).
  Any object may bind a published workflow per type value (started on creation instead of the object binding).
- Work orders (작업지시): 1..n units of work of a change for people or work groups; the change completes only
  after all of them are done or cancelled, and takes its actual start/end from them.
- Planned CI updates (구성정보 변경 예정): attribute values compared with the current CI, kept with the change and
  applied when the change closes with a successful or partial outcome; discarded otherwise.
"""
import uuid

from django.db.models import Q
from django.utils import timezone

from . import services as s
from .models import (ChangeCI, ChangeCIUpdate, ChangeRequest, ChangeWorkOrder, ConfigurationItem, Group, Membership, Person,
                     ProcessVariant, WORK_ORDER_STATUSES)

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
    out['approval'] = approval_needed(c.organization, 'CHANGE', out['approval'])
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
LABELS = {'OPEN': '대기', 'IN_PROGRESS': '작업 중', 'DONE': '완료', 'CANCELLED': '취소'}


def _cc():
    from . import change_control
    return change_control


def work_query(p):
    """Change staff see every work order; others see the work orders of their groups, their own and delegated ones."""
    from .itsm_flow import delegators
    from .access_graph import group_ids
    from .object_security import row_filter
    qs = ChangeWorkOrder.objects.filter(organization=p.organization).select_related('change', 'group', 'assignee', 'created_by')
    if not _cc().staff(p): qs = qs.filter(Q(assignee=p) | Q(assignee_id__in=delegators(p)) | Q(group_id__in=group_ids(p)))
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


def can_order(p, c):
    from .stage_actions import permitted
    return permitted(p, 'CHANGE', c, 'WORK_ORDER')


def order_mode(c):
    """Work orders of this change now: 'OFF' (type or stage), 'OPTIONAL' or 'REQUIRED' (workflow stage, ADR-063)."""
    from .stage_actions import rule
    found = rule('CHANGE', c, 'WORK_ORDER')
    return 'OFF' if not found else 'REQUIRED' if found['required'] else 'OPTIONAL'


def uses_orders(c):
    """Does any stage of the workflow offer work orders for this change type?"""
    from .stage_actions import rule
    return any(rule('CHANGE', c, 'WORK_ORDER', st) for st in WORK_CHANGE_STATES)


def work_actions(p, w):
    if w.status not in OPEN_WORK: return []
    acts = []
    if can_do(p, w):
        if w.status == 'OPEN':
            if w.assignee_id is None: acts.append('TAKE')
            if w.change.status in ('SCHEDULED', 'IMPLEMENTING'): acts.append('START')
        else: acts.append('DONE')
    if _cc().can_work(p, w.change): acts.append('CANCEL')
    from .statemachine import disabled
    off = disabled(p.organization, 'WORK_ORDER')
    return [a for a in acts if a not in off]


def _iso(v): return v.isoformat() if v else None


def work_data(p, w, detail=False):
    d = dict(id=str(w.id), number=w.number, title=w.title, status=w.status, group={'id': str(w.group_id), 'name': w.group.name},
             assignee=s.person_data(w.assignee) if w.assignee_id else None,
             change={'id': str(w.change_id), 'number': w.change.number, 'title': w.change.title, 'status': w.change.status},
             planned_start=_iso(w.planned_start), planned_end=_iso(w.planned_end), actual_start=_iso(w.actual_start), actual_end=_iso(w.actual_end),
             created_at=_iso(w.created_at), version=w.row_version, allowed_actions=work_actions(p, w))
    if detail:
        d.update(instructions=w.instructions, result=w.result, created_by=s.person_data(w.created_by))
    return d


def _moment(data, key):
    return _cc().moment(data.get(key), key) if data.get(key) else None


def create_work(p, data, request_id, target):
    """1..n work orders: one per selected assignee, or one for the work group queue when nobody is selected."""
    s.check_fields(data, ['title', 'instructions', 'group_id', 'assignee_ids', 'planned_start', 'planned_end', 'expected_version'],
                   ['title', 'instructions', 'group_id', 'expected_version'])
    c = _cc().get_change(p, target, True); s.version(c, data)
    if not uses_orders(c): s.fail('WORK_ORDERS_DISABLED', '이 유형의 변경은 작업지시를 사용하지 않습니다(워크플로우·유형별 프로세스 설정).', 409)
    from .stage_actions import confirm, require
    require(p, 'CHANGE', c, 'WORK_ORDER')
    group = Group.objects.filter(organization=p.organization, id=s.identifier(data['group_id']), active=True).first()
    if not group: s.fail('INVALID_GROUP', '활성 작업그룹을 선택하십시오.')
    raw = data.get('assignee_ids') or []
    if not isinstance(raw, list) or len(raw) > 20 or len(set(map(str, raw))) != len(raw): s.fail('INVALID_ASSIGNEE', '작업자는 20명 이내로 중복 없이 선택하십시오.')
    people = []
    for value in raw:
        person = Person.objects.filter(organization=p.organization, id=s.identifier(value), active=True, user__is_active=True).first()
        if not person or not Membership.objects.filter(group=group, person=person).exists(): s.fail('INVALID_ASSIGNEE', '선택한 작업그룹의 활성 구성원을 지정하십시오.')
        people.append(person)
    start, end = _moment(data, 'planned_start'), _moment(data, 'planned_end')
    if start and end and end <= start: s.fail('INVALID_WINDOW', '종료 예정 일시는 시작 이후여야 합니다.')
    confirm(p, 'CHANGE', c, 'WORK_ORDER', request_id)
    title, instructions = s.text(data, 'title', 200), s.text(data, 'instructions', 20000)
    created = []
    for person in people or [None]:
        w = ChangeWorkOrder.objects.create(organization=p.organization, change=c, number=f'WO-{uuid.uuid4().hex[:10].upper()}', title=title,
                                           instructions=instructions, group=group, assignee=person, planned_start=start, planned_end=end, created_by=p)
        s.record(p, w, 'WORK_ORDER_CREATED', request_id, after={'change': c.number, 'group': group.name, 'assignee': str(person.id) if person else None})
        from .objects import created as object_created
        object_created(p, 'WORK_ORDER', w)
        created.append(w)
    s.bump(c)
    _cc().history(p, 'CHANGE', c, c.status, f"작업지시 {len(created)}건: {', '.join(w.number for w in created)}")
    return dict(id=str(c.id), version=c.row_version, work_orders=[work_data(p, w) for w in created]), 201


def work_action(p, data, request_id, target):
    s.check_fields(data, ['action', 'result', 'reason', 'expected_version'], ['action', 'expected_version'])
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
        w.result = note(p, w, s.text(data, 'result', 20000))
        w.status, w.actual_end = 'DONE', timezone.now()
        text = w.result
    else:
        text = s.text(data, 'reason', 2000)
        w.status = 'CANCELLED'
    s.bump(w)
    s.record(p, w, f'WORK_ORDER_{action}', request_id, before={'status': old}, after={'status': w.status, 'note': text[:500],
                                                                                     'on_behalf_of': str(represented(p, w.assignee_id) or '') or None})
    c = w.change
    if old != w.status:
        _cc().history(p, 'CHANGE', c, c.status, f'작업지시 {w.number} {LABELS[w.status]}' + (f': {text}' if text else ''))
    if action == 'START' and c.status == 'SCHEDULED' and window_open(c):  # the first work order starts the work of the change
        c = _cc().get_locked(c)
        c.actual_start = c.actual_start or w.actual_start
        _cc().move(p, 'CHANGE', c, 'IMPLEMENTING', request_id, f'작업지시 {w.number} 시작')
    return work_data(p, w, True), 200


def window_open(c, now=None):
    """Work and its completion wait for the approved start time; the expedite flag of the type lifts this."""
    return flags(c)['expedite'] or not c.planned_start or (now or timezone.now()) >= c.planned_start


def complete_blocked(c):
    """Why [처리완료] of a change cannot be used now, or None."""
    count = open_work(c).count()
    if count: return f'완료되지 않은 작업지시가 {count}건 있습니다.'
    if not window_open(c): return f'작업 시작 예정 시각({timezone.localtime(c.planned_start):%m.%d %H:%M}) 전입니다.'
    return None


def open_work(c):
    return ChangeWorkOrder.objects.filter(change=c, status__in=OPEN_WORK)


def before_complete(c):
    """Gate and actual times for COMPLETE: every work order is done or cancelled; times come from the work orders."""
    pending = list(open_work(c).values_list('number', flat=True)[:5])
    if pending: s.fail('WORK_ORDERS_OPEN', '완료되지 않은 작업지시가 있습니다: ' + ', '.join(pending), 409)
    from .stage_actions import decisions, done as ordered, rule
    if decisions('CHANGE', c).get('WORK_ORDER') and rule('CHANGE', c, 'WORK_ORDER') and not ordered('CHANGE', c, 'WORK_ORDER'):
        s.fail('WORK_ORDER_MISSING', '작업 지시 여부가 Y인데 작업지시가 없습니다. 작업지시를 추가하거나 N으로 바꾸십시오.', 409)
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
    if c.status in ('CLOSED', 'CANCELLED', 'REJECTED', 'POST_APPROVAL', 'REVIEW'): s.fail('INVALID_STATE', '종료·사후 검토 단계의 변경은 구성정보 변경을 바꿀 수 없습니다.', 409)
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
        if not ChangeCI.objects.filter(change=c, ci=ci).exists():
            _cc()._add_ci(p, c, str(ci.id)); _cc().refresh_risk(c)
        pending.update(status='DISCARDED', note='새 변경 값으로 대체')
        ChangeCIUpdate.objects.create(organization=p.organization, change=c, ci=ci, attribute=attribute, baseline=ci_value(ci, attribute), proposed=value, created_by=p)
        action = 'CHANGE_CI_UPDATE_PLANNED'
    s.bump(c)
    s.record(p, c, action, request_id, after={'ci': ci.ci_no, 'attribute': attribute})
    return _cc().change_data(p, c, True), 200


def settle_ci_updates(p, c, request_id):
    """On a final change status: apply the planned CI updates (closed, successful or partial outcome) or discard them."""
    pending = list(ChangeCIUpdate.objects.filter(change=c, status='PENDING').select_related('ci'))
    if not pending: return
    if c.status == 'CLOSED' and c.outcome in ('SUCCESSFUL', 'PARTIAL'):
        from .cmdb import _set, CORE
        now = timezone.now()
        for u in pending:
            ci = ConfigurationItem.objects.select_for_update().get(id=u.ci_id)
            before = ci_value(ci, u.attribute)
            drift = before != u.baseline
            if u.attribute == 'status': ci.status = u.proposed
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
            u.note = f'계획 시점 값({u.baseline!r})과 반영 직전 값({before!r})이 달랐음' if drift else ''
            u.save(update_fields=['status', 'applied_at', 'note'])
            s.record(p, ci, 'CI_UPDATED_BY_CHANGE', request_id, before={u.attribute: before}, after={u.attribute: u.proposed, 'change': c.number})
    else:
        reason = '변경 실패로 반영하지 않음' if c.status == 'CLOSED' else '변경 반려·취소로 반영하지 않음'
        ChangeCIUpdate.objects.filter(change=c, status='PENDING').update(status='DISCARDED', note=reason)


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
    if op in ('wo_create', 'wo_ci'):
        _cc().require_staff(p); return
    if op == 'wo_action': get_work(p, target); return
    s.fail('INVALID_OPERATION', '지원하지 않는 동작입니다.', 400)


def replay(p, op, data, result, target):
    """An idempotent retry re-checks today's access before returning the cached response."""
    if op == 'vrt_save':
        from .permissions import require
        row = ProcessVariant.objects.filter(organization=p.organization, id=result.get('id')).first()
        require(p, 'change.manage' if (row and row.object_key == 'CHANGE') else 'config.manage')
    elif op == 'wo_action':
        w = get_work(p, target)
        if not (can_do(p, w) or _cc().can_work(p, w.change)): s.fail('FORBIDDEN', '작업지시 처리 권한이 없습니다.', 403)
    else:
        c = _cc().get_change(p, target)
        if not _cc().can_work(p, c): s.fail('FORBIDDEN', '변경 처리 권한이 없습니다.', 403)
    return result


def mutate(p, op, data, request_id, target):
    handlers = {'vrt_save': save_variant, 'wo_create': create_work, 'wo_action': work_action, 'wo_ci': plan_ci}
    if op not in handlers: s.fail('INVALID_OPERATION', '지원하지 않는 동작입니다.', 400)
    return handlers[op](p, data, request_id, target)
