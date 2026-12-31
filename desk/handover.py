"""퇴직·부서 이동 인계와 대체 승인자 (ADR-072).

- Before an account is switched off by hand everything its person still holds is listed and handed over; until then the
  account stays on. An account the HR feed switches off is handed over by itself, to the places the policy names.
- 부서장: the managers of the work groups linked to the person's department, the nearest department first (the same people
  the 사후 결재 of an emergency change asks).
- Nobody approves their own record: a new approver is never the requester, nor for a change its assignee.
"""
from django.db.models import Q

from . import services as s, tenancy
from .delegations import deputies, running
from .models import (ChangeApproval, ChangeRequest, ChangeWorkOrder, GroupDepartment, Person, Problem, ProcessAssignment,
                     PurchaseRequisition, Release, RequestApproval, Ticket, WorkAssignment)

DONE = ('CLOSED', 'REJECTED', 'CANCELLED', 'TRANSFERRED')
RECORDS = {'INCIDENT': '장애', 'SERVICE_REQUEST': '서비스 요청', 'PROBLEM': '문제', 'CHANGE': '변경', 'WORK_ORDER': '작업지시', 'RELEASE': '릴리스'}


# ---------------------------------------------------------------- 부서장

def heads(person, *without):
    """The managers of the nearest department of `person` that has one, never one of `without`."""
    from .access_graph import chain
    for at, department in enumerate(chain(person)):
        links = GroupDepartment.objects.filter(department=department, group__active=True, **({'include_children': True} if at else {}))
        found = Person.objects.filter(organization_id=person.organization_id, membership__group_id__in=links.values('group_id'), membership__manager=True, active=True, user__is_active=True)
        found = list(found.exclude(id__in=[x for x in without if x]).select_related('user').distinct().order_by('created_at', 'id'))
        if found: return found
    return []


def gone(person): return not person.active or not person.user.is_active


def away(person, process='SERVICE_REQUEST'):
    """The account is off, or the person handed the work of this process to a delegate for now."""
    return gone(person) or running(process).filter(person=person).exists()


def answered(person, requester):
    """Somebody stands in for this approver and may decide on what this requester asks for."""
    from .delegations import own_allowed
    found = deputies([person], 'SERVICE_REQUEST').get(person.id, [])
    return any(x.id != requester.id or own_allowed(requester) for x in found)


def request_approver(v, requester):
    """Who approves a request of this service: the person of the service or the head of the requester's department, and the
    substitute when that person is the requester or away. A delegate decides for an approver who is away (ADR-120), so the
    substitute is asked only where nobody stands in. None when nobody may."""
    from .policies import value
    def missing(x): return away(x) and (gone(x) or not answered(x, requester))
    if value(requester, 'request.approver', 'who') == 'HEAD':
        found = heads(requester, requester.id)
        person = next((x for x in found if not missing(x)), found[0] if found else None)
    else: person = v.approver
    if person and person.id != requester.id and not (missing(person) if value(requester, 'approval.substitute', 'to') == 'HEAD' else gone(person)): return person
    if value(requester, 'approval.substitute', 'to') != 'HEAD': return None
    return next((x for x in heads(person or requester, requester.id, person.id if person else None) if not missing(x)), None)


# ---------------------------------------------------------------- what a person still holds

def _tickets(person, kind): return Ticket.objects.filter(organization_id=person.organization_id, type=kind, assignee=person).exclude(status__in=DONE)


def open_records(person):
    """[(key, query)] of the records in progress this person is responsible for."""
    org = person.organization_id
    return [('INCIDENT', _tickets(person, 'INCIDENT')), ('SERVICE_REQUEST', _tickets(person, 'SERVICE_REQUEST')),
            ('PROBLEM', Problem.objects.filter(organization_id=org, assignee=person).exclude(status__in=DONE)),
            ('CHANGE', ChangeRequest.objects.filter(organization_id=org, assignee=person).exclude(status__in=DONE)),
            ('WORK_ORDER', ChangeWorkOrder.objects.filter(organization_id=org, assignee=person, status__in=('OPEN', 'IN_PROGRESS'))),
            ('RELEASE', Release.objects.filter(Q(owner=person) | Q(tester=person), organization_id=org).exclude(status__in=DONE))]


def open_approvals(person):
    org = person.organization_id
    from .approval_lines import held_by, running
    return dict(lines=held_by(person), requests=RequestApproval.objects.filter(organization_id=org, approver=person, status='PENDING').exclude(ticket_id__in=running('SERVICE_REQUEST')).select_related('ticket__requested_by'),
                changes=ChangeApproval.objects.filter(organization_id=org, approver=person, decision='PENDING', change__status__in=('APPROVAL', 'POST_APPROVAL')).select_related('change'),
                purchases=PurchaseRequisition.objects.filter(organization_id=org, approver=person, status='PENDING').select_related('requester', 'item'),
                steps=ProcessAssignment.objects.filter(organization_id=org, person=person, task__status='OPEN', task__run__status__in=('ACTIVE', 'BLOCKED')).select_related('task__run'))


def holds(person):
    """The list the administrator sees before the account goes off."""
    from .access_graph import role_rows
    from .itsm_flow import url
    rows = [dict(kind=RECORDS[key], number=x.number, title=getattr(x, 'title', None) or getattr(x, 'name', ''), url=url(key, x.id)) for key, query in open_records(person) for x in query.order_by('created_at')[:100]]
    waiting = open_approvals(person)
    votes = [dict(kind='서비스 요청 승인', number=a.ticket.number, title=a.ticket.title, url=url('SERVICE_REQUEST', a.ticket_id)) for a in waiting['requests'][:100]]
    votes += [dict(kind='변경 승인', number=a.change.number, title=a.change.title, url=url('CHANGE', a.change_id)) for a in waiting['changes'][:100]]
    votes += [dict(kind='결재선', number='', title=f'{RECORDS.get(a.round.object_key, a.label)} · {a.label}', url=url(a.round.object_key, a.round.object_id)) for a in waiting['lines'][:100]]
    votes += [dict(kind='구매 승인', number='', title=a.item.name, url='/procurement') for a in waiting['purchases'][:100]]
    votes += [dict(kind='워크플로우', number='', title=f'{a.task.run.title} · {a.task.label}', url=f'/processes/{a.task.run_id}') for a in waiting['steps'][:100]]
    seen = _count(person)
    with tenancy.everything(): others = _count(person) - seen  # of customers the administrator does not handle
    from .catalog import latest_versions
    services = latest_versions(person, False).filter(approver=person)[:100]
    return dict(records=rows, approvals=votes, services=[dict(name=v.name) for v in services], roles=[dict(name=r['name'], paths=r['paths']) for r in role_rows(person) if r['key'] != 'EVERYONE'],
                open=bool(rows or votes), others=others)


def _count(person): return sum(q.count() for _, q in open_records(person)) + sum(q.count() for q in open_approvals(person).values())


def anything_open(person): return any(q.exists() for _, q in open_records(person)) or any(q.exists() for q in open_approvals(person).values())


def check_free(person):
    """계정을 끄기 전: refuses while something is open."""
    with tenancy.everything(): _check_free(person)


def _check_free(person):
    if any(q.exists() for _, q in open_records(person)): s.fail('OPEN_ASSIGNMENTS', '열린 배정 건을 먼저 재배정하십시오. 사용자 화면의 [인계]에서 한 번에 넘길 수 있습니다.', 409)
    if any(q.exists() for q in open_approvals(person).values()): s.fail('PENDING_APPROVALS', '대기 중인 승인을 먼저 정리하십시오. 사용자 화면의 [인계]에서 한 번에 넘길 수 있습니다.', 409)


# ---------------------------------------------------------------- handing over

def _tell(key, obj, person, before, why, actor):
    from .process_marks import tell
    tell(key, obj, [person], '인계', f'{before.display_name}님의 건을 이어받았습니다.\n사유: {why}', skip=actor.id)


def _steps_follow(actor, key, obj):
    from .stages import refresh_people
    refresh_people(actor, obj.organization, key, obj.id)


def _records(actor, person, to, why, request_id, left):
    """`to` is the new assignee; without one, or where that person cannot work the record, it goes to the queue of its group."""
    from .service_desk import notify_assigned
    from .work_groups import fits
    moved = 0
    for key, query in open_records(person):
        for obj in list(query.select_for_update(of=('self',))):
            if key == 'RELEASE' and obj.tester_id == person.id:  # without a tester the owner tests
                from .change_control import staff
                keep = to if to and staff(to) and to.id != obj.owner_id and tenancy.handlers([to], obj) else None
                obj.tester = keep
                if obj.owner_id != person.id:
                    s.bump(obj)
                    s.record(actor, obj, 'RELEASE_HANDED_OVER', request_id, {'tester': str(person.id)}, {'tester': str(keep.id) if keep else None, 'reason': why})
                    _tell(key, obj, keep or obj.owner, person, why, actor)
                    moved += 1
                    continue
            if key == 'RELEASE':
                new = to or next(iter(tenancy.handlers(_managers(person.organization, person.id), obj)), None)
                if not new: left.append(obj.number); continue
                obj.owner = new
                s.bump(obj)
                s.record(actor, obj, 'RELEASE_HANDED_OVER', request_id, {'owner': str(person.id)}, {'owner': str(new.id), 'reason': why})
                _tell(key, obj, new, person, why, actor)
                moved += 1
                continue
            new = to if to and obj.group_id and fits(key if key != 'WORK_ORDER' else 'CHANGE', obj.group, to) and tenancy.handlers([to], obj) else None
            obj.assignee = new
            s.bump(obj)
            s.record(actor, obj, f'{key}_HANDED_OVER', request_id, {'assignee_id': str(person.id)}, {'assignee_id': str(new.id) if new else None, 'reason': why})
            if key != 'WORK_ORDER':
                WorkAssignment.objects.create(organization_id=obj.organization_id, object_key=key, object_id=obj.id, kind='PERSON' if new else 'GROUP', from_group_id=obj.group_id, to_group=obj.group,
                                              from_person=person, to_person=new, reason=f'인계: {why}', actor=actor)
                notify_assigned(obj, obj.group, new, f'{person.display_name}님의 인계로', skip=actor.id, reason=why)
            elif new: _tell(key, obj, new, person, why, actor)
            if key != 'WORK_ORDER': _steps_follow(actor, key, obj)
            moved += 1
    return moved


def _managers(organization, *without):
    from .permissions import people_with
    from .admin_access import without as regular
    return regular(people_with(organization, 'change.manage').exclude(id__in=[x for x in without if x]).order_by('created_at', 'id'), permission='change.manage')


def _approvals(actor, person, to, why, request_id, left):
    """`to`, else the head of the person's department, else a manager of the process takes each vote."""
    from .change_control import change_manager, current_round
    from .change_control import staff as change_staff
    from .permissions import people_with
    moved, waiting = 0, open_approvals(person)
    line = ([to] if to else []) + heads(person, person.id)
    from .admin_access import without as regular
    service = regular(people_with(person.organization, 'service.manage').exclude(id=person.id).order_by('created_at', 'id'), permission='service.manage')
    def pick(people, *without): return next((x for x in people if x.id not in without and x.id != person.id), None)
    for a in list(waiting['requests']):
        new = pick(tenancy.handlers(line + service, a.ticket), a.ticket.requested_by_id)
        if not new: left.append(a.ticket.number); continue
        a.approver = new
        a.save(update_fields=['approver'])
        s.record(actor, a.ticket, 'REQUEST_APPROVER_CHANGED', request_id, {'approver': str(person.id)}, {'approver': str(new.id), 'reason': why})
        _tell('SERVICE_REQUEST', a.ticket, new, person, why, actor)
        _steps_follow(actor, 'SERVICE_REQUEST', a.ticket)
        moved += 1
    for a in list(waiting['changes']):
        c = a.change
        voters = set(ChangeApproval.objects.filter(change=c, round=a.round).values_list('approver_id', flat=True)) if a.round == current_round(c) else set()
        able = [x for x in line if (change_manager(x) if a.part in ('APPROVER', 'MANAGER', 'BOTH') else change_staff(x))] + _managers(person.organization, person.id)
        new = pick(tenancy.handlers(able, c), c.requested_by_id, c.assignee_id, *voters)
        if not new: left.append(c.number); continue
        a.approver = new
        a.save(update_fields=['approver'])
        s.record(actor, c, 'CHANGE_APPROVER_CHANGED', request_id, {'approver': str(person.id)}, {'approver': str(new.id), 'reason': why})
        _tell('CHANGE', c, new, person, why, actor)
        _steps_follow(actor, 'CHANGE', c)
        moved += 1
    from .approval_lines import hand_over
    for a in list(waiting['lines']):
        obj, new = hand_over(a, line + service + _managers(person.organization, person.id))
        if not new: left.append(getattr(obj, 'number', a.label)); continue
        s.record(actor, obj, 'APPROVAL_LINE_PERSON_CHANGED', request_id, {'approver': str(person.id)}, {'approver': str(new.id), 'reason': why})
        if a.state == 'ASKED': _tell(a.round.object_key, obj, new, person, why, actor)
        moved += 1
    buyers = regular(people_with(person.organization, 'procurement.manage').exclude(id=person.id).order_by('created_at', 'id'), permission='procurement.manage')
    for a in list(waiting['purchases']):
        new = pick(tenancy.handlers(line + buyers, a), a.requester_id)
        if not new: left.append(a.item.name); continue
        a.approver = new
        s.bump(a)
        s.record(actor, a, 'PURCHASE_APPROVER_CHANGED', request_id, {'approver': str(person.id)}, {'approver': str(new.id), 'reason': why})
        moved += 1
    for a in list(waiting['steps']):
        run = a.task.run
        others = set(ProcessAssignment.objects.filter(task=a.task).values_list('person_id', flat=True)) - {person.id}
        new = pick(tenancy.handlers(line + service, run), run.started_by_id, *others)
        if not new and not others: left.append(run.title); continue
        task, old = a.task, str(person.id)
        for name in ('person_ids', 'required_ids'):
            ids = [str(new.id) if x == old and new else x for x in getattr(task, name)]
            setattr(task, name, [x for x in dict.fromkeys(ids) if x != old])
        task.row_version += 1
        task.save()
        if new: ProcessAssignment.objects.get_or_create(task=task, person=new, defaults=dict(organization_id=a.organization_id))
        a.delete()
        s.record(actor, run, 'PROCESS_STEP_HANDED_OVER', request_id, {'person': str(person.id)}, {'person': str(new.id) if new else None, 'reason': why})
        moved += 1
    return moved


def give(actor, person, records, approvals, why, request_id):
    """Hands over what `person` holds. records and approvals: None leaves it, 'AUTO' uses the group queue and the
    department head, a Person takes it. Returns the counts and what nobody could take."""
    left = []
    out = dict(records=0, approvals=0, left=left)
    if records: out['records'] = _records(actor, person, None if records == 'AUTO' else records, why, request_id, left)
    if approvals: out['approvals'] = _approvals(actor, person, None if approvals == 'AUTO' else approvals, why, request_id, left)
    return out


def command(p, member, data, request_id):
    """[인계] on the user page: where the open records and the pending approvals of this person go."""
    s.check_fields(data, ['records_to', 'approvals_to', 'reason', 'expected_version'], ['reason', 'expected_version'])
    s.version(member, data)
    reason = s.text(data, 'reason', 500)
    def chosen(name):
        raw = data.get(name)
        if raw in (None, ''): return 'AUTO'
        found = Person.objects.filter(organization=p.organization, id=s.identifier(raw), active=True, user__is_active=True).exclude(id=member.id).select_related('user').first()
        if not found: s.fail('INVALID_PERSON', '넘겨받을 활성 사용자를 선택하십시오.')
        return found
    if not anything_open(member): s.fail('NO_CHANGE', '넘길 건이나 결재가 없습니다.', 409)
    done = give(p, member, chosen('records_to'), chosen('approvals_to'), reason, request_id)
    s.bump(member)
    s.record(p, member, 'HANDED_OVER', request_id, after={**done, 'reason': reason})
    return dict(person_version=member.row_version, **done), 200
