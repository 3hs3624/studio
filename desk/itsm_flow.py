"""ITSM work handling shared by incidents, service requests, problems and changes (ADR-018).

- Group assignment: a record can be sent to a work group queue without a person; a group member takes it.
- Reassignment (담당자 이관): moving a record to another person or group needs a reason and is kept as history.
- Receiving (접수, ADR-064, ADR-069): the [접수] button completes the stage and settles who handles the record. What the
  receiver chooses (group, person or both) is the assignment mode of the process; a record without a person waits in
  the queue of its group. Until then a manager can send the record to another group.
- Stage actions (ADR-063): reassignment and transfers run only in the stages the operator allows, by the assignee,
  the assignee's delegate or the group manager, after the '이관 여부' decision is not N.
- Delegation (대결): during an active Delegation the delegate sees and works the delegator's assigned records.
  Every step a delegate takes is recorded with the represented person.
- Process transfer (프로세스 이관): service request -> incident or change, incident -> change or problem,
  problem -> change. The source stays open and is linked to the new record. An incident that turns out to be a request
  (incident -> service request, ADR-073) ends as 이관 and the request takes over. A service request can only be
  fulfilled after the records it was transferred to are finished; their result is written back to it.
"""

from django.db.models import Q
from django.utils import timezone

from . import secret_incidents, services as s, tenancy
from .access_cache import cached
from .models import (Comment, Delegation, Group, Incident, Membership, Person, ProcessLink, Ticket, TicketResource,
                     WorkAssignment)

LABELS = {'INCIDENT': '장애', 'SERVICE_REQUEST': '서비스요청', 'PROBLEM': '문제', 'CHANGE': '변경', 'RELEASE': '릴리스'}
API = {'incidents': 'INCIDENT', 'requests': 'SERVICE_REQUEST', 'problems': 'PROBLEM', 'changes': 'CHANGE', 'releases': 'RELEASE'}
ROUTES = {'SERVICE_REQUEST': ['INCIDENT', 'CHANGE'], 'INCIDENT': ['CHANGE', 'PROBLEM', 'SERVICE_REQUEST'], 'PROBLEM': ['CHANGE'], 'CHANGE': ['INCIDENT'], 'RELEASE': ['INCIDENT']}
# statuses in which the owner may change at all; the stages of reassignment and transfers are operator settings
# (stage_actions, ADR-063)
ASSIGNABLE = {'INCIDENT': ['NEW', 'ASSIGNED', 'IN_PROGRESS', 'PENDING'], 'SERVICE_REQUEST': ['APPROVED', 'IN_PROGRESS', 'PENDING'],
              'PROBLEM': ['NEW', 'ANALYSIS', 'KNOWN_ERROR', 'RESOLVED'],
              'CHANGE': ['DRAFT', 'ASSESSMENT', 'APPROVAL', 'SCHEDULED', 'IMPLEMENTING', 'POST_APPROVAL', 'REVIEW']}
# statuses of the receiving stage: its button ([접수]) settles the assignee
RECEIVING = {'INCIDENT': ['NEW', 'ASSIGNED'], 'SERVICE_REQUEST': ['APPROVED'], 'PROBLEM': ['NEW'], 'CHANGE': ['DRAFT']}
# inputs of [접수] that an assignment mode does not ask (work_groups.MODES, ADR-069)
UNASKED = {'BOTH': (), 'STRICT': (), 'GROUP': ('assignee_id',), 'PERSON': ('group_id',)}
RECEIVE_ACTION = {'CHANGE': 'SUBMIT'}  # the action behind [접수]; START for the others
# transfers that end the source as 이관
ENDING_TRANSFERS = {('SERVICE_REQUEST', 'INCIDENT'), ('INCIDENT', 'SERVICE_REQUEST')}
# a transferred record is finished in these statuses (its outcome is written back to the source)
FINISHED = {'INCIDENT': ['RESOLVED', 'CLOSED', 'CANCELLED', 'TRANSFERRED'], 'CHANGE': ['CLOSED', 'CANCELLED', 'REJECTED'], 'PROBLEM': ['RESOLVED', 'CLOSING', 'CLOSED', 'CANCELLED']}


def url(key, ident):
    return {'INCIDENT': '/work/incidents/{}', 'SERVICE_REQUEST': '/portal/requests/{}', 'PROBLEM': '/work/problems/{}',
            'CHANGE': '/work/changes/{}', 'RELEASE': '/work/releases/{}', 'WORK_ORDER': '/work/change-tasks/{}', 'KNOWLEDGE': '/knowledge/{}', 'SLA_CONTRACT': '/slm/contracts/{}', 'SLA_EVALUATION': '/slm/evaluations/{}', 'FEEDBACK': '/feedback/{}', 'ASSET': '/assets/{}', 'STD_EXCEPTION': '/standard-exceptions/{}', 'CI': '/cis/{}',
            'CONTRACT': '/contracts/{}', 'PURCHASE_REQUISITION': '/procurement/requisitions/{}', 'PURCHASE_ORDER': '/procurement/orders/{}'}[key].format(ident)


def record_key(obj):
    """INCIDENT, SERVICE_REQUEST, PROBLEM or CHANGE of a record."""
    if isinstance(obj, Ticket): return 'INCIDENT' if obj.type == 'INCIDENT' else 'SERVICE_REQUEST'
    return {'Problem': 'PROBLEM', 'ChangeRequest': 'CHANGE'}[type(obj).__name__]


def api_url(key, obj, action):
    api = {v: k for k, v in API.items()}.get(key)
    return f'/api/v1/itsm/{api}/{obj.id}/{action}' if api else None


# ---------------------------------------------------------------- delegation (대결)

@cached('itsm_delegators')
def delegators(p):
    """People whose work `p` handles right now as delegate (active Delegation covering now); request-local cache."""
    now = timezone.now()
    return frozenset(Delegation.objects.filter(organization_id=p.organization_id, delegate_id=p.id, active=True, starts_at__lte=now, ends_at__gt=now,
                                               person__active=True).values_list('person_id', flat=True))


def acting_ids(p):
    return {p.id} | delegators(p)


def acts_for(p, assignee_id):
    """True when `p` is the assignee or currently stands in for the assignee."""
    return bool(assignee_id) and assignee_id in acting_ids(p)


def represented(p, assignee_id):
    """The represented person when `p` acts as delegate of the assignee, else None."""
    return assignee_id if assignee_id and assignee_id != p.id and assignee_id in delegators(p) else None


def mark(rep, text=''):
    """Text with the delegation mark '[대결: 원 담당자 X]' when the actor stands in for `rep`."""
    if not rep: return text
    return f'[대결: 원 담당자 {Person.objects.get(id=rep).display_name}] {text}'.strip()


def note(p, obj, text=''):
    """History text of a step on `obj`, marked when the actor works it as the assignee's delegate."""
    return mark(represented(p, getattr(obj, 'assignee_id', None)), text)


# ---------------------------------------------------------------- records

def _load(p, key, ident, lock=False):
    from . import catalog, change_control as cc
    if key == 'INCIDENT': return s.get_ticket(p, ident, lock)
    if key == 'SERVICE_REQUEST': return catalog.get_request(p, ident, lock)
    if key == 'PROBLEM': return cc.get_problem(p, ident, lock)
    if key == 'CHANGE': return cc.get_change(p, ident, lock)
    if key == 'RELEASE': return cc.get_release(p, ident, lock)
    s.fail('NOT_FOUND', '지원하지 않는 업무입니다.', 404)


WRITE_SCOPE = {'INCIDENT': 'incidents', 'SERVICE_REQUEST': 'requests'}


def _writable(p, key, obj):
    """The role write scope (data_access) also bounds ITSM commands, as it does the incident and request commands."""
    if key not in WRITE_SCOPE: return
    from .data_access import can_write
    if not can_write(p, WRITE_SCOPE[key], obj, 'requested_by', 'assignee_id'):
        s.fail('FORBIDDEN', '이 업무의 변경 범위를 벗어났습니다.', 403)


def _can_work(p, key, obj):
    """Who works the record: managers, members of the owning group, the assignee and the assignee's delegate."""
    from . import catalog, change_control as cc
    if acts_for(p, obj.assignee_id): return True
    if key == 'INCIDENT': return s.staff(p, obj)
    if key == 'SERVICE_REQUEST': return catalog.request_staff(p, obj)
    if key == 'RELEASE': return cc.release_manager(p)
    return cc.can_work(p, obj)


def group_manager(p, key, obj):
    """Manager of the owning group (그룹 매니저), or the organization's service manager (the manager of the
    process for problems and changes), who manages every group."""
    from . import change_control as cc
    if s.manager(p) or (key in ('PROBLEM', 'CHANGE', 'RELEASE') and cc.manages(p, obj)): return True
    return Membership.objects.filter(organization_id=p.organization_id, group_id=obj.group_id, person=p, manager=True).exists()


def workflow_managed(key, obj):
    if key != 'SERVICE_REQUEST': return False
    from .catalog import own_flow
    return own_flow(obj.service_request.catalog_version)


def is_take(p, obj, group, person):
    """담당 접수: a member takes an unassigned record of the same group; not a reassignment."""
    return person is not None and person.id == p.id and obj.assignee_id is None and group.id == obj.group_id


def check_reassign(p, key, obj, group, person):
    """Stage, role and Y/N rules of a reassignment; every assign command calls it inside its transaction."""
    if is_take(p, obj, group, person): return
    from . import stage_actions as sa
    if receiving(key, obj):
        if not can_dispatch(p, key, obj): s.fail('FORBIDDEN', '접수 전 작업그룹·담당자 변경은 ' + '·'.join(sa.ROLES[r] for r in sa.rule(key, obj, 'ASSIGN')['roles']) + '만 할 수 있습니다.', 403)
        return
    sa.require(p, key, obj, 'ASSIGN')
    sa.require_not_no(key, obj, 'ASSIGN')
    sa.clear(key, obj, 'ASSIGN')


def receiving(key, obj):
    return obj.status in RECEIVING.get(key, []) and not workflow_managed(key, obj)


def can_dispatch(p, key, obj):
    """Before the record is received the people the workflow names (standard: its group manager and the person it was
    assigned to) can send it elsewhere."""
    from .stage_actions import permitted
    return receiving(key, obj) and permitted(p, key, obj, 'ASSIGN')


def _eligible(p, key, obj):
    return Membership.objects.filter(group_id=obj.group_id, person=p).exists() and (key not in ('INCIDENT', 'SERVICE_REQUEST') or 'AGENT' in s.roles(p))


def can_receive(p, key, obj):
    """[접수]: the assigned person, the manager of the group, or any eligible member when nobody is assigned."""
    if not receiving(key, obj) or not _can_work(p, key, obj): return False
    return acts_for(p, obj.assignee_id) or group_manager(p, key, obj) or obj.assignee_id is None and _eligible(p, key, obj)


def receive(p, key, obj, data, request_id):
    """Settles the group and the person when the record is received; part of the action that moves the status.
    A named group without a person is a choice: the record waits in the queue of that group. Without either (an API
    caller or the workflow) the record stays with its assignee, or with the person who receives it."""
    from .catalog_rules import check_handler
    from .work_groups import check_queue, group_for, mode
    asks, raw, chosen = mode(obj, key), data.get('assignee_id') or None, data.get('group_id') or None
    refused = next((n for n in UNASKED[asks] if data.get(n)), None)
    if refused: s.fail('ASSIGN_MODE', '이 업무의 배정 방식은 ' + ('"그룹만"이므로 담당자를' if asks == 'GROUP' else '"담당자만"이므로 처리그룹을') + ' 지정하지 않습니다.')
    before = (obj.group, obj.assignee)
    group = _group(p, chosen, obj.group_id) if chosen else group_for(p, key, obj, raw) if raw and asks == 'PERSON' else obj.group
    if key == 'INCIDENT': secret_incidents.check_group(obj, group)
    if asks == 'STRICT' and not raw: s.fail('ASSIGNEE_REQUIRED', '처리그룹과 담당자를 모두 선택하십시오.')
    if raw: person = _member(p, key, group, raw)
    elif asks == 'GROUP' or chosen: person = None
    else:
        person = obj.assignee or (p if _eligible(p, key, obj) else None)
        if person is None: s.fail('ASSIGNEE_REQUIRED', '이 작업그룹의 처리자가 아니므로 담당자를 선택해야 합니다.')
    if person is None: check_queue(group)
    if key == 'SERVICE_REQUEST': check_handler(obj, person)
    if (group, person) == before: return
    ids = lambda g, x: {'group_id': str(g.id), 'assignee_id': str(x.id) if x else None}
    WorkAssignment.objects.create(organization=p.organization, object_key=key, object_id=obj.id, kind='GROUP' if person is None else 'TAKE' if person.id == p.id else 'PERSON',
                                  from_group=before[0], to_group=group, from_person=before[1], to_person=person, reason='접수', actor=p,
                                  on_behalf_of_id=represented(p, obj.assignee_id))
    obj.group, obj.assignee = group, person
    s.record(p, obj, f'{key}_RECEIVED', request_id, ids(*before), ids(group, person))
    from .service_desk import notify_assigned
    notify_assigned(obj, group, person, f'{p.display_name}님이 접수하여', skip=p.id)


def _group(p, raw, current=None):
    """An active group, or the group the record already has (it finishes its records after being deactivated)."""
    group = Group.objects.filter(organization=p.organization, id=s.identifier(raw)).filter(Q(active=True) | Q(id=current)).first()
    if not group: s.fail('INVALID_GROUP', '활성 작업그룹을 선택하십시오.')
    return group


def _member(p, key, group, raw):
    if raw in (None, ''): return None
    person = Person.objects.filter(organization=p.organization, id=s.identifier(raw), active=True, user__is_active=True).first()
    if not person or not Membership.objects.filter(group=group, person=person).exists():
        s.fail('INVALID_ASSIGNEE', '선택한 작업그룹에 소속된 활성 담당자를 선택하십시오.')
    if key in ('INCIDENT', 'SERVICE_REQUEST') and 'AGENT' not in s.roles(person):
        s.fail('INVALID_ASSIGNEE', '처리 담당자(AGENT) 권한이 있는 사람만 배정할 수 있습니다.')
    return person


def notify_reassigned(p, obj, before, reason=''):
    """Tells the new assignee, or the members of the group whose queue received the record. `before` is the
    (group id, assignee id) it had. Nobody is told about their own action or when the owner stays the same."""
    if (obj.group_id, obj.assignee_id) == before or obj.assignee_id and obj.assignee_id == before[1]: return
    from .service_desk import notify_assigned
    notify_assigned(obj, obj.group, obj.assignee, f'{p.display_name}님이 담당을 바꾸어', skip=p.id, reason=reason)


def assign(p, key, data, request_id, target):
    """Group assignment (assignee empty), reassignment to a person, or taking the record (assignee = self)."""
    s.check_fields(data, ['group_id', 'assignee_id', 'reason', 'expected_version'], ['group_id', 'expected_version'])
    obj = _load(p, key, target, True)
    _writable(p, key, obj)
    s.version(obj, data)
    if obj.status not in ASSIGNABLE[key]: s.fail('INVALID_STATE', '현재 단계에서는 담당을 바꿀 수 없습니다.', 409)
    if workflow_managed(key, obj): s.fail('WORKFLOW_MANAGED', '연결된 워크플로우 업무·결재 화면에서 처리하십시오.', 409)
    if not _can_work(p, key, obj): s.fail('FORBIDDEN', '배정 권한이 없습니다.', 403)
    group = _group(p, data['group_id'], obj.group_id)
    if key == 'INCIDENT': secret_incidents.check_group(obj, group)
    person = _member(p, key, group, data.get('assignee_id'))
    if key == 'SERVICE_REQUEST':
        from .catalog_rules import check_handler
        check_handler(obj, person)
    if group.id == obj.group_id and (person.id if person else None) == obj.assignee_id and not (key == 'INCIDENT' and obj.status == 'NEW'):
        s.fail('NO_CHANGE', '현재 담당과 같습니다.')
    take = is_take(p, obj, group, person)
    check_reassign(p, key, obj, group, person)
    # a reason is needed to take a record away from a person or to move it to another group after it was received
    first_dispatch = obj.assignee_id is None and (group.id == obj.group_id or receiving(key, obj))
    reason = s.text(data, 'reason', 2000, required=not (take or first_dispatch))
    kind = 'TAKE' if take else ('PERSON' if person else 'GROUP')
    rep = represented(p, obj.assignee_id)
    before = {'group_id': str(obj.group_id), 'assignee_id': str(obj.assignee_id) if obj.assignee_id else None}
    row = WorkAssignment.objects.create(organization=p.organization, object_key=key, object_id=obj.id, kind=kind, from_group_id=obj.group_id,
                                        to_group=group, from_person_id=obj.assignee_id, to_person=person, reason=reason, actor=p, on_behalf_of_id=rep)
    old_owner = (obj.group_id, obj.assignee_id)
    obj.group, obj.assignee = group, person
    if key == 'INCIDENT' and obj.status == 'NEW':
        obj.status = 'ASSIGNED'
        s.history(p, obj, 'NEW', mark(rep, reason))
    s.bump(obj)
    s.record(p, obj, f'{key}_REASSIGNED', request_id, before,
             {'group_id': str(group.id), 'assignee_id': str(person.id) if person else None, 'kind': kind, 'on_behalf_of': str(rep) if rep else None})
    if key in ('INCIDENT', 'SERVICE_REQUEST'):
        text = {'TAKE': '담당 접수', 'GROUP': f'작업그룹 할당: {group.name}', 'PERSON': f'담당자 이관: {group.name} / {person.display_name if person else ""}'}[kind]
        Comment.objects.create(organization=p.organization, ticket=obj, author=p, visibility='INTERNAL', body=mark(rep, f'{text}. {reason}'.strip()))
    notify_reassigned(p, obj, old_owner, reason)
    return dict(id=str(obj.id), object=key, kind=kind, group={'id': str(group.id), 'name': group.name},
                assignee=s.person_data(person) if person else None, version=obj.row_version, assignment_id=str(row.id)), 200


# ---------------------------------------------------------------- process transfer (프로세스 이관)

def _sr_text(t):
    sr = t.service_request
    lines = [t.description or '']
    labels = {f['key']: f['label'] for f in sr.snapshot.get('fields', [])}
    for k, v in (sr.values or {}).items():
        if v not in (None, '', []): lines.append(f'- {labels.get(k, k)}: {v}')
    return '\n'.join(x for x in lines if x)


def _source_text(key, obj):
    if key == 'SERVICE_REQUEST': body = _sr_text(obj)
    elif key == 'RELEASE': body = f'배포가 실패했습니다.\n결과 설명: {obj.outcome_notes}\n되돌림 수행: {"예" if obj.backout_performed else "아니오"}\n\n포함 변경: ' + ', '.join(obj.changes.values_list('number', flat=True))
    elif key == 'INCIDENT': body = obj.description + (f'\n\n처리 내용: {obj.incident.resolution}' if obj.incident.resolution else '')
    elif key == 'CHANGE': body = f'변경이 실패했습니다.\n결과 설명: {obj.outcome_notes}\n복구 수행: {"예" if obj.backout_performed else "아니오"}\n\n변경 내용: {obj.description}'
    else: body = obj.description + ''.join(f'\n\n{label}: {v}' for label, v in (('근본 원인', obj.root_cause), ('임시 해결책', obj.workaround)) if v)
    return f'{body}\n\n[{LABELS[key]} {obj.number}에서 이관]'.strip()


def _cis(key, obj):
    if key in ('INCIDENT', 'SERVICE_REQUEST'):
        return [str(x) for x in TicketResource.objects.filter(ticket=obj, ci__isnull=False).values_list('ci_id', flat=True)]
    if key == 'PROBLEM':
        return [str(x) for x in TicketResource.objects.filter(ticket__problem_links__problem=obj, ci__isnull=False).values_list('ci_id', flat=True).distinct()]
    if key == 'CHANGE': return [str(x) for x in obj.ci_links.values_list('ci_id', flat=True)]
    if key == 'RELEASE':
        from .models import ChangeCI
        return [str(x) for x in ChangeCI.objects.filter(change__release=obj).values_list('ci_id', flat=True).distinct()]
    return []


def _level(data, key, default=2):
    value = data.get(key, default)
    if type(value) is not int or value not in (1, 2, 3): s.fail('INVALID_PRIORITY', '영향도와 긴급도는 1~3입니다.')
    return value


def _new_incident(p, src_key, src, data, request_id):
    impact, urgency = _level(data, 'impact'), _level(data, 'urgency')
    if data.get('group_id'): group, status = _group(p, data['group_id']), 'ASSIGNED'
    else:
        group, status = Group.objects.filter(organization=p.organization, active=True, triage=True).first(), 'NEW'
        if not group: s.fail('TRIAGE_UNCONFIGURED', '기본 접수 그룹이 설정되지 않았습니다.')
    requester = src.requested_by if src_key == 'SERVICE_REQUEST' else p
    from .numbers import new as new_number
    t = Ticket.objects.create(organization=p.organization, number=new_number(p.organization, 'INC', 32), title=s.text(data, 'title', 200, False) or src.title[:200],
                              description=_source_text(src_key, src), requested_by=requester, group=group, status=status, tenant_id=tenancy.of(src))
    from .itsm_rules import priority
    Incident.objects.create(ticket=t, channel='TRANSFER', impact=impact, urgency=urgency, priority=priority(p.organization, 'INCIDENT', impact, urgency, t))
    if src_key in ('CHANGE', 'RELEASE'):
        for ci in _cis(src_key, src): TicketResource.objects.create(organization=p.organization, ticket=t, ci_id=ci)
    else:
        for r in TicketResource.objects.filter(ticket=src):
            TicketResource.objects.create(organization=p.organization, ticket=t, asset_id=r.asset_id, ci_id=r.ci_id)
    s.history(p, t, '', f'{LABELS[src_key]} {src.number}에서 이관')
    s.record(p, t, 'INCIDENT_CREATED', request_id, after={'status': t.status, 'version': 1, 'transferred_from': src.number})
    from .sla import apply_to_new_ticket
    apply_to_new_ticket(t, p)
    from .objects import created
    created(p, 'INCIDENT', t)
    return t


def _new_change(p, src_key, src, data, request_id):
    if src_key == 'INCIDENT' and data.get('change_type') == 'STANDARD': s.fail('INVALID_FIELD', '장애에서 만드는 변경은 일반 또는 긴급입니다.')
    from . import change_control as cc
    from .models import ChangeRequest
    payload = {'title': s.text(data, 'title', 200, False) or src.title[:200], 'description': _source_text(src_key, src),
               'type': data.get('change_type') or 'NORMAL', 'group_id': data.get('group_id') or str(src.group_id), 'ci_ids': _cis(src_key, src)}
    if src_key == 'PROBLEM': payload['problem_id'] = str(src.id)
    with tenancy.made_from(src): result, _ = cc.create_change(p, payload, request_id, None)
    return ChangeRequest.objects.get(id=result['id'])


def can_become_request(p, t):
    """[서비스 요청 이관]: not for an event, which nobody asked for, nor for a security incident."""
    from .process_marks import automatic_record
    return t.incident.channel != 'EVENT' and not automatic_record('INCIDENT', t) and not secret_incidents.secret(t)


def _new_request(p, src_key, src, data, request_id):
    """The request of the person who registered the incident, for the chosen service: it starts at 접수, or at 요청승인
    when the service needs an approval."""
    from .catalog import submit
    from .models import DocumentLink, StatusHistory
    if not can_become_request(p, src): s.fail('INVALID_TRANSFER', '이벤트로 등록된 장애와 보안 사고는 서비스 요청으로 이관할 수 없습니다.', 409)
    if not data.get('catalog_version_id'): s.fail('SERVICE_REQUIRED', '이관할 요청 항목을 선택하십시오.')
    from .stage_fields import unattended
    with unattended(): result, _ = submit(p, {'catalog_version_id': data['catalog_version_id'], 'values': data.get('values') or {}}, request_id, requester=src.requested_by)
    t = Ticket.objects.get(id=result['id'])
    t.title, t.description = s.text(data, 'title', 200, False) or src.title[:200], f'{_source_text(src_key, src)}\n장애 등록 시각: {timezone.localtime(src.created_at):%Y-%m-%d %H:%M}'
    t.save(update_fields=['title', 'description'])
    for link in DocumentLink.objects.filter(organization=p.organization, kind=src_key, object_id=src.id):
        DocumentLink.objects.create(organization=p.organization, document=link.document, kind='SERVICE_REQUEST', object_id=t.id, created_by=p)
    for r in TicketResource.objects.filter(ticket=src): TicketResource.objects.create(organization=p.organization, ticket=t, asset_id=r.asset_id, ci_id=r.ci_id)
    return t


def _new_problem(p, src_key, src, data, request_id):
    from . import change_control as cc
    from .models import Problem
    payload = {'title': s.text(data, 'title', 200, False) or src.title[:200], 'description': _source_text(src_key, src),
               'priority': src.incident.priority, 'impact': src.incident.impact, 'urgency': src.incident.urgency, 'group_id': data.get('group_id') or str(src.group_id), 'incident_ids': [str(src.id)]}
    with tenancy.made_from(src): result, _ = cc.create_problem(p, payload, request_id, None)
    return Problem.objects.get(id=result['id'])


def transfer(p, key, data, request_id, target):
    s.check_fields(data, ['to', 'title', 'group_id', 'change_type', 'impact', 'urgency', 'catalog_version_id', 'values', 'reason', 'expected_version'], ['to', 'reason', 'expected_version'])
    src = _load(p, key, target, True)
    _writable(p, key, src)
    s.version(src, data)
    secret_incidents.stay(key, src)
    to = data['to']
    from .itsm_rules import route
    rule = route(p.organization, key, to) if isinstance(to, str) else None  # operator settings (ADR-030)
    if not rule or not rule[0]: s.fail('INVALID_TRANSFER', f'{LABELS[key]}에서 지원하지 않거나 사용하지 않는 이관입니다.')
    if src.status not in rule[1]: s.fail('INVALID_STATE', '이 상태에서는 이관할 수 없습니다(워크플로우의 단계별 액션 설정).', 409)
    from .stage_actions import confirm, label_of, require
    from .decision_tables import transfer_allowed
    allowed, message = transfer_allowed(p.organization, key, src, to)  # TRANSFER decision table (ADR-036)
    if not allowed: s.fail('TRANSFER_DENIED', message, 409)
    if workflow_managed(key, src): s.fail('WORKFLOW_MANAGED', '연결된 워크플로우 업무·결재 화면에서 처리하십시오.', 409)
    require(p, key, src, to)
    reason = s.text(data, 'reason', 2000)
    from . import change_control as cc
    if to in ('CHANGE', 'PROBLEM') and not cc.staff(p): s.fail('FORBIDDEN', '문제·변경 관리 권한이 필요합니다.', 403)
    closing = (key, to) in ENDING_TRANSFERS  # the new record takes over, this one is finished as 이관
    # a problem or change made from the source before goes on by itself (SR-T08, INC-T04, ADR-110)
    confirm(p, key, src, to, request_id)
    new = {'INCIDENT': _new_incident, 'CHANGE': _new_change, 'PROBLEM': _new_problem, 'SERVICE_REQUEST': _new_request}[to](p, key, src, data, request_id)
    from .stage_fields import carry
    carry(p, key, src, to, new, request_id)
    rep = represented(p, src.assignee_id)
    link = ProcessLink.objects.create(organization=p.organization, source_key=key, source_id=src.id, source_number=src.number, target_key=to,
                                      target_id=new.id, target_number=new.number, reason=reason, actor=p, on_behalf_of_id=rep,
                                      **(dict(finished_at=timezone.now(), outcome='TRANSFERRED') if to == 'SERVICE_REQUEST' else {}))
    if closing:
        old, src.status = src.status, 'TRANSFERRED'
    s.bump(src)
    if closing:
        name, was = ('장애', '요청은') if to == 'INCIDENT' else ('서비스 요청', '장애는')
        if key == 'SERVICE_REQUEST':
            from .change_work import cancel_open_work
            cancel_open_work(p, src, request_id, label_of(key, to))
        else:
            from .models import IncidentParent
            from .sla import transition
            transition(src, 'CANCEL', p)
            IncidentParent.objects.filter(Q(child=src) | Q(parent=src)).delete()
        s.history(p, src, old, note(p, src, f'{name} {new.number}(으)로 이관. {reason}'))
        from .process_marks import tell
        tell(key, src, [src.requested_by], label_of(key, to), f'{name} {new.number}(으)로 옮겨 처리합니다. {was} 이관으로 종료되었습니다.\n사유: {reason}', skip=p.id)
    s.record(p, src, f'{key}_TRANSFERRED', request_id, after={'to': to, 'number': new.number, 'on_behalf_of': str(rep) if rep else None})
    from .record_comments import note as leave
    leave(p, key, src, note(p, src, f'{label_of(key, to)}: {new.number}. {reason}'))
    return dict(id=str(src.id), object=key, version=src.row_version, transfer=link_data(link)), 201


def link_data(link):
    return dict(id=str(link.id), source={'object': link.source_key, 'id': str(link.source_id), 'number': link.source_number},
                target={'object': link.target_key, 'id': str(link.target_id), 'number': link.target_number}, reason=link.reason,
                at=link.created_at.isoformat(), finished_at=link.finished_at.isoformat() if link.finished_at else None, outcome=link.outcome)


def open_transfers(key, obj):
    return ProcessLink.objects.filter(organization_id=obj.organization_id, source_key=key, source_id=obj.id, finished_at__isnull=True)


def no_open_transfers(t):
    numbers = ', '.join(open_transfers('SERVICE_REQUEST', t).values_list('target_number', flat=True))
    if numbers: s.fail('TRANSFER_OPEN', f'이관된 건({numbers})이 끝난 뒤 처리 완료할 수 있습니다.', 409)


def status_changed(p, key, obj):
    """Called after a status change of a record that may be a transfer target: finishes or reopens its links."""
    links = ProcessLink.objects.filter(organization_id=obj.organization_id, target_key=key, target_id=obj.id)
    if not links.exists(): return
    if obj.status in FINISHED.get(key, []):
        outcome = getattr(obj, 'outcome', '') or obj.status
        for link in links.filter(finished_at__isnull=True):
            link.finished_at, link.outcome = timezone.now(), outcome[:20]
            link.save(update_fields=['finished_at', 'outcome'])
            _write_back(p, link, obj)
            _resume_source(p, link)
    else:
        links.filter(finished_at__isnull=False).update(finished_at=None, outcome='')


def _resume_source(p, link):
    """The work a source was on hold for is finished: it goes on by itself."""
    source = Ticket.objects.filter(id=link.source_id).first() if link.source_key in ('INCIDENT', 'SERVICE_REQUEST') else None
    if source and link.target_key == 'CHANGE' and not open_transfers(link.source_key, source).filter(target_key='CHANGE').exists():
        from .process_marks import resume
        from .stages import follow
        if resume(p, source, ['LINKED_CHANGE'], f'연결 변경 {link.target_number}이(가) 끝나 보류 해제'): follow(p, link.source_key, source.id)


def _write_back(p, link, obj):
    """The transferred record's result goes back to the source (K-ECP: 이관된 처리가 끝나면 원 요청을 마저 완료)."""
    from .objects import system_get
    try: source = system_get(link.organization, link.source_key, link.source_id)
    except s.BusinessError: return
    from .templatetags.desk_tags import change_label, state_label
    if link.target_key == 'CHANGE':
        local = lambda v: timezone.localtime(v).strftime('%Y-%m-%d %H:%M') if v else '-'
        parts = [f'변경 {obj.number} {change_label(obj.status)}']
        if obj.outcome: parts.append(f'결과 {change_label(obj.outcome)}')
        if obj.actual_start: parts.append(f'작업 {local(obj.actual_start)} ~ {local(obj.actual_end)}')
        if obj.outcome_notes: parts.append(obj.outcome_notes)
        body = ' · '.join(parts)
    elif link.target_key == 'INCIDENT':
        body = f'장애 {obj.number} {state_label(obj.status)}' + (f' · 해결 내용: {obj.incident.resolution}' if obj.incident.resolution else '')
    else:
        body = f'{LABELS[link.target_key]} {obj.number} {change_label(obj.status)}'
    from .record_comments import note as leave
    leave(p, link.source_key, source, f'[이관 결과] {body}')
    from .my_work import FINAL
    told = link.source_key == 'PROBLEM' and link.target_key == 'CHANGE' and obj.status == 'CLOSED' and obj.problem_id == source.id  # record_notices says it already
    who = getattr(source, 'assignee', None) or getattr(source, 'owner', None)
    if who and not told and source.status not in FINAL.get(link.source_key, ()):  # J-09: a source that is over keeps the comment only
        from .process_marks import tell
        tell(link.source_key, source, [who], '이관 결과', body, skip=p.id)


# ---------------------------------------------------------------- screens

def _result(link):
    """How the linked work ended, in the words of its own screen."""
    if not link.finished_at: return '진행 중'
    from .templatetags.desk_tags import change_label, state_label
    name = (state_label if link.target_key in ('INCIDENT', 'SERVICE_REQUEST') else change_label)(link.outcome)
    return '종료' if name in ('', '종료') else f'종료 · {name}'


def transfer_items(p, key, obj):
    from . import linked
    rows = ProcessLink.objects.filter(organization_id=obj.organization_id).filter(Q(source_key=key, source_id=obj.id) | Q(target_key=key, target_id=obj.id)).order_by('created_at')
    items = []
    for x in rows.select_related('actor', 'on_behalf_of'):
        outgoing = x.source_key == key and x.source_id == obj.id
        other_key, other_id, other_no = (x.target_key, x.target_id, x.target_number) if outgoing else (x.source_key, x.source_id, x.source_number)
        found = linked.link(p, other_key, other_id)
        if not found: other_no = f'({linked.HIDDEN})'
        state = _result(x) if outgoing else None
        if outgoing and other_key == 'SERVICE_REQUEST':
            from .templatetags.desk_tags import state_label
            state = state_label(Ticket.objects.filter(id=other_id).values_list('status', flat=True).first())
        title = f"{LABELS.get(other_key, other_key)} {other_no}" + (f"(으)로 이관 · {state}" if outgoing else '에서 이관됨')
        actor = x.actor.display_name + (f' (대결: {x.on_behalf_of.display_name})' if x.on_behalf_of_id else '')
        items.append(dict(title=title, at=x.created_at.isoformat(), actor=actor, text=x.reason, link=found))
    return items


def transfers_section(key):
    def provider(p, obj, params):
        items = transfer_items(p, key, obj)
        if not _can_work(p, key, obj):  # the requester sees the transfer, the linked work records stay with the workers
            for item in items: item.pop('link', None); item['actor'] = None
        return dict(kind='timeline', empty='', items=items) if items else None
    return ('이관 기록', provider)


def assignments_section(key):
    def provider(p, obj, params):
        if not _can_work(p, key, obj): return None
        rows = WorkAssignment.objects.filter(organization_id=obj.organization_id, object_key=key, object_id=obj.id).select_related(
            'to_group', 'to_person', 'from_person', 'actor', 'on_behalf_of').order_by('created_at')
        kinds = {'GROUP': '작업그룹 할당', 'PERSON': '담당자 이관', 'TAKE': '담당 접수'}
        items = [dict(title=f"{kinds[r.kind]} · {r.to_group.name}" + (f" / {r.to_person.display_name}" if r.to_person_id else ' (그룹 큐)'),
                      at=r.created_at.isoformat(),
                      actor=r.actor.display_name + (f' (대결: {r.on_behalf_of.display_name})' if r.on_behalf_of_id else ''),
                      text=(f"이전 담당 {r.from_person.display_name}. " if r.from_person_id else '') + r.reason) for r in rows]
        return dict(kind='timeline', empty='', items=items) if items else None
    return ('담당 이력', provider)


def assignment_choices(p, key, obj):
    """One composite select: each active group as a queue, and each eligible member of each group."""
    from .work_groups import work_groups
    groups = work_groups(p.organization, obj.group)
    out = []
    for g in groups:
        out.append(dict(value=f'{g.id}:', label=f'{g.name} · 그룹 큐(담당자 미지정)', extra={'group_id': str(g.id), 'assignee_id': None}))
        for m in tenancy.members(Membership.objects.filter(group=g, person__active=True, person__user__is_active=True), obj).select_related('person').order_by('person__profile__full_name'):
            if key in ('INCIDENT', 'SERVICE_REQUEST') and 'AGENT' not in s.roles(m.person): continue
            out.append(dict(value=f'{g.id}:{m.person_id}', label=f'{g.name} / {m.person.display_name}', extra={'group_id': str(g.id), 'assignee_id': str(m.person_id)}))
    return out


def can_assign(p, key, obj):
    """담당자 이관: allowed in this stage, for the assignee or the group manager."""
    from .stage_actions import permitted
    if receiving(key, obj): return can_dispatch(p, key, obj)
    return not workflow_managed(key, obj) and permitted(p, key, obj, 'ASSIGN')


def can_take(p, key, obj):
    return obj.status in ASSIGNABLE[key] and not workflow_managed(key, obj) and _can_work(p, key, obj) and obj.assignee_id is None and _eligible(p, key, obj)


def transfer_targets(p, key, obj):
    if key not in ROUTES: return []
    if workflow_managed(key, obj): return []
    from . import change_control as cc
    from .stage_actions import permitted
    from .decision_tables import transfer_allowed
    out = []
    for to in ROUTES[key]:
        if to == 'SERVICE_REQUEST' and not can_become_request(p, obj): continue
        if permitted(p, key, obj, to) and (to in ('INCIDENT', 'SERVICE_REQUEST') or cc.staff(p)) and transfer_allowed(p.organization, key, obj, to)[0]: out.append(to)
    return out


def screen_commands(key):
    """Generated-screen commands: take, group assignment / reassignment and the transfers of this process."""
    api = {v: k for k, v in API.items()}[key]
    base = f'/api/v1/itsm/{api}/{{id}}'
    from .stage_actions import label_of

    def choices(p, obj):
        from .work_groups import work_groups
        groups = [dict(value=str(g.id), label=g.name) for g in work_groups(p.organization)]
        return {'itsm_assignment': assignment_choices(p, key, obj), 'itsm_groups': groups,
                'itsm_queues': [dict(g, extra={'group_id': g['value'], 'assignee_id': None}) for g in groups if g['value'] != str(obj.group_id)]}
    reason = dict(key='reason', label='사유 (필수)', type='textarea', required=True)
    commands = [
        dict(key='itsm_take', label='담당 접수', title='내가 담당하기', url=f'{base}/assign', version=True,
             when=lambda p, d: d.get('itsm_can_take'), note='작업그룹 큐에 있는 건을 내 담당으로 접수합니다.',
             constants=lambda p, d: {'group_id': d['group']['id'], 'assignee_id': str(p.id)}, fields=[]),
        dict(key='itsm_dispatch', label='담당자 이관', title='담당자 이관', dialog=True, url=f'{base}/assign', version=True, choices=choices,
             when=lambda p, d: d.get('itsm_can_dispatch'), note='다른 작업그룹이 처리할 건이면 그 그룹의 접수 대기로 보냅니다. 받은 그룹이 [접수]를 눌러 담당자를 정합니다.',
             fields=[dict(key='itsm_queue', label='작업그룹', type='select', choices='itsm_queues', required=True, extra_only=True),
                     dict(reason, label='사유 · 이미 담당자가 지정된 건이면 필수', required=False)]),
        dict(key='itsm_assign', label='담당자 이관', title='담당자 이관', decision='ASSIGN', url=f'{base}/assign', version=True, choices=choices,
             when=lambda p, d: d.get('itsm_can_assign'), note='그룹 큐를 고르면 담당자를 비우고 작업그룹 전체가 받습니다. 담당자를 바꾸면 사유와 함께 처리 이력에 남습니다.',
             fields=[dict(key='itsm_assignment', label='작업그룹 / 담당자', type='select', choices='itsm_assignment', required=True, extra_only=True),
                     dict(reason, label='사유 · 담당자 교체·다른 그룹 이관 시 필수', required=False)]),
    ]
    levels = [dict(value='1', label='높음'), dict(value='2', label='보통'), dict(value='3', label='낮음')]
    if key != 'CHANGE':
        commands.append(dict(key='itsm_priority', label='우선순위 조정', title='우선순위 조정', dialog=True, url=f'{base}/priority', version=True, when=lambda p, d: d.get('can_adjust_priority'),
                             choices=lambda p, obj: {'itsm_priorities': _priorities(p, key)}, note='우선순위를 사유와 함께 바꿉니다. 목표 시간을 넘긴 건은 낮출 수 없습니다. 바꾸기 전과 뒤의 값이 이력에 남습니다.',
                             fields=[dict(key='priority', label='우선순위', type='select', choices='itsm_priorities', required=True, number=True, when='adjust_by_value'),
                                     dict(key='impact', label='영향도', type='select', options=levels, required=True, number=True, when='adjust_by_levels', default='adjust_impact'),
                                     dict(key='urgency', label='긴급도', type='select', options=levels, required=True, number=True, when='adjust_by_levels', default='adjust_urgency'), dict(reason, label='조정 사유 (필수)')]))
    change_types = [dict(value='NORMAL', label='일반'), dict(value='EMERGENCY', label='긴급')] + ([] if key == 'INCIDENT' else [dict(value='STANDARD', label='단순')])
    for to in ROUTES.get(key, []):
        if to == 'SERVICE_REQUEST': continue  # a link to the catalog: the service decides what is asked (_with_itsm)
        fields = [dict(key='title', label='제목 · 비우면 원 건 제목', type='text')]
        if to == 'INCIDENT':
            fields += [dict(key='impact', label='영향도', type='select', options=levels, required=True, number=True),
                       dict(key='urgency', label='긴급도', type='select', options=levels, required=True, number=True),
                       dict(key='group_id', label='처리 작업그룹 · 비우면 접수 그룹', type='select', choices='itsm_groups', null_empty=True)]
        elif to == 'CHANGE':
            fields += [dict(key='change_type', label='변경 유형', type='select', options=change_types, required=True, no_blank=True),
                       dict(key='group_id', label='처리 작업그룹', type='select', choices='itsm_groups', required=True)]
        else:
            fields += [dict(key='group_id', label='처리 작업그룹', type='select', choices='itsm_groups', required=True)]
        name = '실패한 변경의 장애 등록' if key == 'CHANGE' else '실패한 릴리스의 장애 등록' if key == 'RELEASE' else label_of(key, to)
        commands.append(dict(key=f'itsm_transfer_{to.lower()}', decision=to, label=label_of(key, to), title=name, url=f'{base}/transfer', version=True,
                             choices=choices, when=(lambda target: lambda p, d: target in (d.get('itsm_transfers') or []))(to),
                             note='장애가 이 요청을 이어받습니다. 요청은 이관으로 종료되고 요청자에게 알림이 갑니다.' if key == 'SERVICE_REQUEST' and to == 'INCIDENT'
                             else '변경 내용과 결과 설명, 대상 구성항목이 장애로 옮겨지고 이관 기록으로 연결됩니다. 재작업은 새 변경으로 진행하십시오.' if key == 'CHANGE'
                             else '결과 설명과 포함 변경의 구성항목이 장애로 옮겨지고 이관 기록으로 연결됩니다.' if key == 'RELEASE'
                             else f'원 {LABELS[key]} 건은 유지되고, 새 {LABELS[to]} 건과 이관 기록으로 연결됩니다.',
                             constants=(lambda target: lambda p, d: {'to': target})(to), fields=fields + [dict(reason, label='사유 (필수)' if key in ('CHANGE', 'RELEASE') else '이관 사유 (필수)')]))
    from .record_rules import commands as record_commands
    return commands + record_commands(key, base)


def _priorities(p, key):
    from .itsm_rules import lowest
    return [dict(value=str(n), label=f'P{n}') for n in range(1, lowest(p.organization, 'SERVICE_REQUEST' if key == 'SERVICE_REQUEST' else 'INCIDENT') + 1)]


def screen_data(p, key, obj, d):
    """Flags the generated screens read (added to the business serializer output)."""
    waiting = receiving(key, obj)  # in the receiving stage [접수] and the 담당자 이관 of the queue take the place of these two
    d['itsm_can_assign'] = not waiting and can_assign(p, key, obj)
    d['itsm_can_take'] = not waiting and can_take(p, key, obj)
    d['itsm_can_dispatch'] = can_dispatch(p, key, obj)
    from .work_groups import mode
    asks = mode(obj, key) if waiting else ''
    d['itsm_ask_group'], d['itsm_ask_person'], d['itsm_need_person'] = asks in ('BOTH', 'STRICT', 'GROUP'), asks == 'BOTH', asks == 'PERSON'
    d['itsm_need_both'] = asks == 'STRICT'
    d['itsm_group'] = str(obj.group_id)
    d['itsm_receiver'] = str(obj.assignee_id or (p.id if waiting and _eligible(p, key, obj) else '')) or None
    d['itsm_transfers'] = transfer_targets(p, key, obj)
    from .incident_rules import adjust_data, can_adjust
    d['can_adjust_priority'] = can_adjust(p, key, obj)
    if d['can_adjust_priority']: d.update(adjust_data(key, obj))
    from .stage_actions import screen_rules
    d['stage_rules'] = screen_rules(key, obj)
    d['itsm_open_transfers'] = open_transfers(key, obj).count()
    from .record_rules import screen_data as record_data
    d.update(record_data(p, key, obj))
    if key == 'SERVICE_REQUEST':
        from .change_work import open_work
        from .resource_rules import ASSET_ACTIONS, asset_done
        from .stage_conditions import blocked
        left = open_work(obj).count()
        out = []
        if d['itsm_open_transfers']: out.append(f"이관된 {d['itsm_open_transfers']}건이 끝나야 합니다.")
        if left: out.append(f'완료되지 않은 작업지시가 {left}건 있습니다.')
        if not asset_done(obj): out.append(f'이 서비스는 {ASSET_ACTIONS[obj.service_request.catalog_version.asset_action]} 처리가 끝나야 완료할 수 있습니다.')
        if out: d['fulfill_blocked'] = blocked(key, obj, out)
    return d


SCOPES = {'MINE': '내 담당', 'GROUP': '내 작업그룹', 'QUEUE': '그룹 큐(담당자 미지정)', 'DELEGATED': '대결(위임받은 건)'}


def scope_filter():
    def apply(p, qs, chosen):
        from .access_graph import group_ids
        if chosen == 'MINE': return qs.filter(assignee=p)
        if chosen == 'GROUP': return qs.filter(group_id__in=group_ids(p))
        if chosen == 'QUEUE': return qs.filter(group_id__in=group_ids(p), assignee__isnull=True)
        return qs.filter(assignee_id__in=delegators(p))
    return dict(param='scope', label='담당 범위', values=list(SCOPES), field='assignee', apply=apply, error='담당 범위를 확인하십시오.', labels=SCOPES.get)


# ---------------------------------------------------------------- command plumbing

def available(p, key, obj, action):
    """May `p` run this Y/N action on the record now (stage and role)?"""
    if action == 'ASSIGN': return can_assign(p, key, obj)
    if action == 'BROADCAST':
        from .knowledge import can_broadcast
        return key == 'INCIDENT' and can_broadcast(p, obj)
    if action == 'WORK_ORDER':
        from .change_work import can_order
        return key in ('CHANGE', 'RELEASE', 'SERVICE_REQUEST') and can_order(p, obj, key)
    if action in ('KB_SEARCH', 'KB_REGISTER'):
        from . import knowledge as kb
        return key not in ('CHANGE', 'RELEASE') and (kb.can_search if action == 'KB_SEARCH' else kb.can_register)(p, key, obj)
    return action in transfer_targets(p, key, obj)


def decide(p, key, data, request_id, target):
    """'... 여부(Y/N)' radio: records the decision; the button appears on Y. The record's version does not change, so
    other inputs open on the screen stay valid."""
    from . import stage_actions as sa
    s.check_fields(data, ['action', 'value'], ['action', 'value'])
    if not isinstance(data['action'], str) or data['action'] not in sa.SPEC[key]: s.fail('INVALID_FIELD', '액션을 확인하십시오.')
    if type(data['value']) is not bool: s.fail('INVALID_FIELD', 'value는 참/거짓입니다.')
    obj = _load(p, key, target, True)
    _writable(p, key, obj)
    if not available(p, key, obj, data['action']): s.fail('INVALID_STATE', '현재 단계 또는 권한으로는 선택할 수 없습니다.', 409)
    sa.check_answer(key, obj, data['action'], data['value'])
    sa.decide(p, key, obj, data['action'], data['value'], request_id)
    return dict(id=str(obj.id), object=key, action=data['action'], value=data['value']), 200


# commands on one kind of record (ADR-070): 주요 장애, 부모·자식, 우선순위 조정, 연결 장애 일괄 처리
RECORD_OPS = {'itsm_major': ['INCIDENT'], 'itsm_children': ['INCIDENT'], 'itsm_priority': ['INCIDENT', 'SERVICE_REQUEST', 'PROBLEM'], 'itsm_finish': ['PROBLEM'], 'itsm_risk': ['PROBLEM'], 'itsm_security': ['INCIDENT'],
              'itsm_duplicate': ['INCIDENT', 'SERVICE_REQUEST'], 'itsm_hold': ['INCIDENT', 'SERVICE_REQUEST'], 'itsm_rework': ['INCIDENT', 'SERVICE_REQUEST'],  # ADR-072
              'itsm_correct': ['INCIDENT', 'SERVICE_REQUEST', 'PROBLEM', 'CHANGE'], 'itsm_correction': ['INCIDENT', 'SERVICE_REQUEST', 'PROBLEM', 'CHANGE']}
CORRECTIONS = ('itsm_correct', 'itsm_correction')  # done by administrators and managers, not by the people who work the record


def _run(p, op, key, data, request_id, target):
    from . import incident_rules, problem_rules, record_rules
    if key not in RECORD_OPS[op]: s.fail('NOT_FOUND', '지원하지 않는 작업입니다.', 404)
    obj = _load(p, key, target, True)
    if op not in CORRECTIONS: _writable(p, key, obj)
    if op in record_rules.OPS: return record_rules.OPS[op](p, key, obj, data, request_id)
    if op == 'itsm_major': return incident_rules.major(p, obj, data, request_id)
    if op == 'itsm_risk':
        from .problem_rules import review_risk
        return review_risk(p, obj, data, request_id)
    if op == 'itsm_security': return secret_incidents.hand_over(p, obj, data, request_id)
    if op == 'itsm_children': return incident_rules.family(p, obj, data, request_id)
    if op == 'itsm_finish': return problem_rules.finish_incidents(p, obj, data, request_id)
    return incident_rules.adjust(p, key, obj, data, request_id)


def authorize(p, op, target):
    if op not in ('itsm_assign', 'itsm_transfer', 'itsm_decide', *RECORD_OPS): s.fail('INVALID_OPERATION', '지원하지 않는 동작입니다.', 400)


def replay(p, op, data, result, target):
    """An idempotent retry re-checks today's access: the record must still be visible and writable, and a transfer
    still needs the processing right (an expired delegation no longer replays the cached reason and links)."""
    key = data.get('object')
    if key not in API.values(): s.fail('INVALID_OBJECT', '업무 종류를 확인하십시오.')
    if op == 'itsm_security': return result  # the record may be out of the sight of the person who sent it; the result holds no content
    obj = _load(p, key, target)
    if op in CORRECTIONS: return result  # its own rights are checked when it runs; the result holds no content of the record
    _writable(p, key, obj)
    if op == 'itsm_transfer' and not (acts_for(p, obj.assignee_id) or _can_work(p, key, obj)): s.fail('FORBIDDEN', '이관 권한이 없습니다.', 403)
    if op in ('itsm_decide', *RECORD_OPS) and not _can_work(p, key, obj): s.fail('FORBIDDEN', '처리 권한이 없습니다.', 403)
    if op == 'itsm_assign' and not (_can_work(p, key, obj) or _assigned_by(p, key, obj)):
        s.fail('FORBIDDEN', '배정 권한이 없습니다.', 403)
    return result


def _assigned_by(p, key, obj):
    """The actor made the latest assignment in its own name (a retry after handing the work to another group stays
    valid); an assignment made as a delegate replays only while the delegation still grants the work."""
    last = WorkAssignment.objects.filter(organization=p.organization, object_key=key, object_id=obj.id).order_by('-created_at').first()
    return bool(last and last.actor_id == p.id and last.on_behalf_of_id is None)


def mutate(p, op, data, request_id, target):
    data = dict(data)
    key = data.pop('object', None)
    if key not in API.values(): s.fail('INVALID_OBJECT', '업무 종류를 확인하십시오.')
    if op == 'itsm_assign': return assign(p, key, data, request_id, target)
    if op == 'itsm_transfer': return transfer(p, key, data, request_id, target)
    if op == 'itsm_decide': return decide(p, key, data, request_id, target)
    if op in RECORD_OPS: return _run(p, op, key, data, request_id, target)
    s.fail('INVALID_OPERATION', '지원하지 않는 동작입니다.', 400)
