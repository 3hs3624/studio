"""Scheduled jobs for the dates of records in progress (ADR-072): returned records, approvals, holds, and the jobs themselves.

Each notice is sent once: its key is built from the record and the date it is about, so a job that runs twice, or late,
does not repeat one. Every change locks the organization like a command does. The policies decide the days; 0 is off.
"""
import uuid
from datetime import timedelta

from django.db import transaction
from django.utils import timezone

from . import services as s, tenancy
from .models import ApprovalRound, ChangeApproval, ChangeRequest, Notification, Organization, RecordHold, RecordReturn, RequestApproval, ScheduledJob, StatusHistory, ChangeHistory, Ticket

LATE_FACTOR, LATE_FLOOR = 2, timedelta(minutes=5)


def _key(obj, *parts): return uuid.uuid5(obj.id, ':'.join(str(x) for x in parts)).hex


def _once(key, obj, people, what, body, *parts):
    """Sends a notice unless it was sent before. Returns 1 when it was sent now."""
    from .process_marks import tell
    dispatch = _key(obj, *parts)
    if Notification.objects.filter(object_id=obj.id, dispatch_key=dispatch).exists(): return 0
    people = [x for x in people if x and x.active]
    if people: tell(key, obj, people, what, body, dispatch=dispatch)
    return int(bool(people))


def _each(rows, work):
    """Runs `work(row)` for the rows of every active organization, each under the lock of its organization."""
    done = 0
    for org in Organization.objects.filter(active=True, id__in=rows.values('organization_id')):
        for ident in list(rows.filter(organization=org).order_by('created_at').values_list('id', flat=True)):
            with transaction.atomic():
                Organization.objects.select_for_update().get(pk=org.pk)
                row = rows.filter(id=ident).first()
                if row: done += work(row) or 0
    return done


def _record_of(row):
    from .objects import system_get
    return system_get(row.organization, row.object_key, row.object_id)


def _day(at): return f'{timezone.localtime(at):%Y-%m-%d}'


# ---------------------------------------------------------------- 반려된 건 (J-16)

def returned(now=None):
    """Tells the person a returned record waits for, and cancels it as 미응답 when nobody registered it again."""
    now = now or timezone.now()

    def work(row):
        from .policies import values
        from .process_marks import owner
        given = values(row, 'record.return')
        if not given['notice_days'] and not given['cancel_days']: return 0
        obj, key = _record_of(row), row.object_key
        if obj.status != 'RETURNED': return 0
        ends = row.created_at + timedelta(days=given['cancel_days'])
        if given['cancel_days'] and now >= ends:
            _cancel(row.actor, key, obj, f'미응답 · 반려 뒤 {given["cancel_days"]}일 동안 다시 등록하지 않아 자동 취소')
            return 1
        if given['notice_days'] and now >= row.created_at + timedelta(days=given['notice_days']):
            return _once(key, obj, [owner(key, obj)], '반려된 건 확인', '돌려받은 건이 그대로 있습니다. 고쳐서 다시 등록하거나 취소하십시오.' + (f'\n{_day(ends)}까지 다시 등록하지 않으면 자동으로 취소됩니다.' if given['cancel_days'] else ''), 'return', row.id)
        return 0
    return _each(RecordReturn.objects.filter(ended_at__isnull=True, to_status='RETURNED'), work)


def _cancel(actor, key, obj, reason):
    from .process_marks import owner, tell
    from .stages import follow
    request_id, old = uuid.uuid4(), obj.status
    if isinstance(obj, Ticket):
        obj.status = 'CANCELLED'
        s.bump(obj)
        s.history(actor, obj, old, reason)
        if key == 'INCIDENT':
            from .sla import transition
            transition(obj, 'CANCEL', actor)
        s.record(actor, obj, f'{key}_AUTO_CANCELLED', request_id, {'status': old}, {'status': 'CANCELLED', 'reason': reason, 'automatic': True})
    else:
        from .change_control import move
        move(actor, key, obj, 'CANCELLED', request_id, reason, f'{key}_AUTO_CANCELLED', {'automatic': True})
    tell(key, obj, [owner(key, obj)], '자동 취소', reason)
    follow(actor, key, obj.id)


# ---------------------------------------------------------------- 결재 (J-17)

class _Asked:
    """When an approval was asked for: decides which version of the policy counts."""
    def __init__(self, record, at): self.organization, self.tenant_id, self.created_at = record.organization, tenancy.of(record), at


def _remind(key, obj, asked, waiting, days, every, now, what, cab=()):
    """The reminders and the overdue notice of one approval round. `waiting`: the people who still have to
    decide; `cab`: those of them who sit in the CAB."""
    from .change_rules import business_day_end
    from .handover import heads
    from .permissions import people_with
    from .delegations import process_of, with_deputies
    org, sent = obj.organization, 0
    from .change_steps import heard
    asked_too = heard(obj, cab, [x for x in waiting if x not in cab]) if cab else with_deputies(waiting, process_of(key))  # who stands in for them is reminded as well
    due = business_day_end(obj, asked, days) if days else None
    if every:
        step = next((n for n in range(30, 0, -1) if business_day_end(obj, asked, n * every) <= now), 0)  # only the newest one after a pause
        if step: sent += _once(key, obj, asked_too, '결재 다시 알림', f'{what}을(를) 기다리고 있습니다.' + (f' 결재 기한: {_day(due)}' if due else ''), 'ask', asked.isoformat(), step)
    if due and now >= due:
        above = {x.id: x for person in waiting for x in heads(person, person.id)}
        above.update({x.id: x for x in people_with(org, 'change.manage' if key in ('CHANGE', 'RELEASE') else 'service.manage')})
        if key == 'STD_EXCEPTION': above = {x.id: x for x in (obj.created_by, *people_with(org, 'standard.review'))}
        names = ', '.join(x.display_name for x in waiting)
        sent += _once(key, obj, list(above.values()), '결재 기한 초과', f'결재 기한 {_day(due)}이(가) 지났습니다. 승인자: {names}\n자동으로 승인되지 않습니다. 승인자에게 확인하십시오.', 'late', asked.isoformat())
    return sent


def approvals(now=None):
    now = now or timezone.now()
    from .approval_lines import POINTS, running, waiting_seats
    from .policies import values

    def line(row):
        obj, seats = _record_of(row), waiting_seats(row)
        if obj.status != row.status or not seats: return 0
        asked, name = seats[0].asked_at, POINTS[row.object_key, row.status][0]
        given = values(_Asked(obj, asked), 'approval.deadline')
        if row.object_key == 'STD_EXCEPTION': given['days'] = values(obj, 'exception.approval')['days']
        return _remind(row.object_key, obj, asked, [x.person for x in seats], given['cab_days'] if seats[0].source == 'CAB' else given['days'], given['remind_days'], now, f'{name}({seats[0].label})', [x.person for x in seats if x.source == 'CAB'])

    def request(a):
        t = a.ticket
        asked = StatusHistory.objects.filter(ticket=t, to_status='PENDING_APPROVAL').order_by('-created_at').values_list('created_at', flat=True).first() or a.created_at
        given = values(_Asked(t, asked), 'approval.deadline')
        return _remind('SERVICE_REQUEST', t, asked, [a.approver], given['days'], given['remind_days'], now, '요청 승인')

    def change(c):
        asked = ChangeHistory.objects.filter(object_key='CHANGE', object_id=c.id, to_status='APPROVAL').order_by('-created_at').values_list('created_at', flat=True).first() or c.updated_at
        given = values(_Asked(c, asked), 'approval.deadline')
        if given['return_late'] == 'ON' and c.planned_start and c.planned_start <= now:
            _late_change(c)
            return 1
        from .change_control import current_round
        rows = list(ChangeApproval.objects.filter(change=c, round=current_round(c), decision='PENDING').select_related('approver__user'))
        cab = any(r.part in ('CAB', 'BOTH') for r in rows)
        return _remind('CHANGE', c, asked, [r.approver for r in rows], given['cab_days'] if cab else given['days'], given['remind_days'], now, '변경 승인', [r.approver for r in rows if r.part in ('CAB', 'BOTH')]) if rows else 0
    return (_each(ApprovalRound.objects.filter(state='OPEN').select_related('version__definition'), line)
            + _each(RequestApproval.objects.filter(status='PENDING', ticket__status='PENDING_APPROVAL').exclude(ticket_id__in=running('SERVICE_REQUEST')).select_related('ticket__organization', 'ticket__requested_by', 'approver__user'), request)
            + _each(ChangeRequest.objects.filter(status='APPROVAL').select_related('organization', 'requested_by', 'assignee'), change))


def due_of(key, obj):
    """The deadline of the stage the record stands in, or None where nothing sets one (the progress diagram shows it)."""
    from .approval_lines import open_round, waiting_seats
    from .change_rules import business_day_end
    from .policies import values

    def approval(asked, cab=False):
        days = values(_Asked(obj, asked), 'approval.deadline')['cab_days' if cab else 'days']
        return business_day_end(obj, asked, days) if days else None
    if obj.status == 'RETURNED':
        row = RecordReturn.objects.filter(object_key=key, object_id=obj.id, ended_at__isnull=True, to_status='RETURNED').order_by('-created_at').first()
        days = values(row, 'record.return')['cancel_days'] if row else 0
        return row.created_at + timedelta(days=days) if days else None
    if key == 'CHANGE' and obj.status == 'POST_APPROVAL': return obj.post_due_at
    round_ = open_round(key, obj)
    seats = waiting_seats(round_) if round_ else []
    if seats: return approval(seats[0].asked_at, seats[0].source == 'CAB')
    if key == 'SERVICE_REQUEST' and obj.status == 'PENDING_APPROVAL':
        return approval(StatusHistory.objects.filter(ticket=obj, to_status='PENDING_APPROVAL').order_by('-created_at').values_list('created_at', flat=True).first() or obj.created_at)
    if key == 'CHANGE' and obj.status == 'APPROVAL':
        from .change_control import current_round
        asked = ChangeHistory.objects.filter(object_key='CHANGE', object_id=obj.id, to_status='APPROVAL').order_by('-created_at').values_list('created_at', flat=True).first() or obj.updated_at
        return approval(asked, ChangeApproval.objects.filter(change=obj, round=current_round(obj), decision='PENDING', part__in=('CAB', 'BOTH')).exists())
    if key == 'CHANGE' and obj.status in ('SCHEDULED', 'IMPLEMENTING') or key == 'RELEASE' and obj.status == 'DEPLOYMENT': return obj.planned_end
    if key == 'INCIDENT' and obj.status in ('NEW', 'ASSIGNED', 'IN_PROGRESS'):
        from django.utils.dateparse import parse_datetime
        from .sla import summary
        found = summary(obj)
        goal = found and next((found[x] for x in ('response', 'resolution') if not found[x]['completed_at']), None)
        return parse_datetime(goal['due_at']) if goal and goal['due_at'] else None
    if key == 'SERVICE_REQUEST' and obj.status in ('APPROVED', 'IN_PROGRESS'):
        from .models import TimelinessTarget
        return TimelinessTarget.objects.filter(ticket=obj, completed_at__isnull=True).values_list('due_at', flat=True).first()
    if key == 'PROBLEM' and obj.status in ('NEW', 'ANALYSIS', 'KNOWN_ERROR'):
        from .objects import extension
        row = extension(obj.organization, 'PROBLEM', obj.id)
        return (row.values if row else {}).get('target_date') or None  # a day
    return None


def _late_change(c):
    """The planned start came before the approval: back to 변경계획, where the schedule is made again. It is no rejection."""
    from .change_control import move
    from .process_marks import owner, tell
    from .stages import follow
    actor, reason = c.assignee or c.requested_by, f'예정 시작({timezone.localtime(c.planned_start):%Y-%m-%d %H:%M})까지 승인이 끝나지 않아 변경계획으로 되돌림'
    ChangeApproval.objects.filter(change=c, decision='PENDING').update(decision='REJECTED', reason='예정 시작까지 승인이 끝나지 않음', decided_at=timezone.now())
    move(actor, 'CHANGE', c, 'ASSESSMENT', uuid.uuid4(), reason, 'CHANGE_APPROVAL_EXPIRED', {'automatic': True})
    tell('CHANGE', c, [c.assignee, owner('CHANGE', c)], '변경계획으로 되돌림', f'{reason}\n일정을 다시 잡아 승인을 요청하십시오.')
    follow(actor, 'CHANGE', c.id)


# ---------------------------------------------------------------- 보류 (J-04, J-18)

def _open_holds(): return RecordHold.objects.filter(ended_at__isnull=True)


def resuming(now=None):
    """On the planned resume date the assignee hears about it, once a day. The hold never ends by itself."""
    today = timezone.localtime(now).date() if now else timezone.localdate()

    def work(row):
        t = _record_of(row)
        if t.status != 'PENDING' or not t.assignee_id: return 0
        return _once(row.object_key, t, [t.assignee], '보류 재개 예정', f'재개 예정일 {row.resume_on.isoformat()}이(가) 되었습니다. 처리를 재개하거나 재개 예정일을 바꾸십시오.', 'resume', row.id, today)
    return _each(_open_holds().filter(resume_on__lte=today), work)


def holds(now=None):
    """Asks the requester again, then the assignee what to do; tells the managers when a hold reaches its limit."""
    now = now or timezone.now()

    def work(row):
        from .change_rules import business_day_end
        from .policies import values
        from .record_rules import leads
        given, t, sent = values(row, 'record.hold'), _record_of(row), 0
        if t.status != 'PENDING': return 0
        every, times = given['ask_days'], given['ask_times']
        if row.reason_code == 'REQUESTER' and every:
            step = next((n for n in range(times + 1, 0, -1) if business_day_end(t, row.created_at, n * every) <= now), 0)
            if step > times: sent += _once(row.object_key, t, [t.assignee], '답변 없음', f'요청자에게 {times}번 물었으나 답변이 없습니다. 처리를 재개하거나 취소하는 등 처리 방법을 정하십시오.', 'silent', row.id)
            elif step: sent += _once(row.object_key, t, [t.requested_by], '답변 다시 요청', f'답변을 기다리고 있습니다({step}/{times}). 댓글로 답변하시면 처리가 다시 시작됩니다.\n질문: {row.note or "댓글을 확인하십시오."}', 'answer', row.id, step)
        if row.stops_clock and given['max_days'] and now >= business_day_end(t, row.created_at, given['max_days']):
            sent += _once(row.object_key, t, [t.assignee, *leads(t)], '보류 한도', f'보류한 지 {given["max_days"]}영업일이 되었습니다. 재개하거나 그룹 매니저가 사유를 적고 연장하십시오.', 'limit', row.id)
        return sent
    return _each(_open_holds(), work)


# ---------------------------------------------------------------- 자동 처리 감시 (J-24)

def late_jobs(now):
    """Active jobs that should have run twice since they were due, and jobs whose last run failed."""
    from .scheduler import JOBS
    rows = ScheduledJob.objects.filter(active=True, code__in=[c for c in JOBS if c != 'JOB_WATCH'])
    late = [r for r in rows if r.next_run_at and now > r.next_run_at + max(LATE_FLOOR, LATE_FACTOR * timedelta(seconds=r.interval_seconds)) and not (r.lease_until and r.lease_until > now)]
    return late, [r for r in rows if r.last_status == 'ERROR' and r not in late]


def watch(now=None):
    """Tells the system administrators, once a day per problem: a job is late or failed, or deliveries gave up."""
    from .models import IntegrationJob, NotificationDelivery, RoleGrant
    from .scheduler import JOBS, operator as platform_operator
    now = now or timezone.now()
    today, sent = timezone.localtime(now).date(), 0
    late, failed = late_jobs(now)
    common = [('late', r, f'예정 시각({timezone.localtime(r.next_run_at):%Y-%m-%d %H:%M})에서 2회 이상 늦었습니다.') for r in late] + [('error', r, f'마지막 실행이 실패했습니다: {r.last_error}') for r in failed]
    since = now - timedelta(days=1)
    links = dict(mail='/console/notification-channels', integration='/console/integration-health')
    for org in Organization.objects.filter(active=True):
        admins = [g.person for g in RoleGrant.objects.filter(organization=org, role='ORG_ADMIN', person__active=True, person__user__is_active=True).select_related('person__user')]
        lines = [(what, r.code, f'{JOBS[r.code][0]}: {text}', r.id) for what, r, text in common]
        mails = NotificationDelivery.objects.filter(organization=org, status='FAILED', created_at__gte=since).exclude(notification__object_key='SYSTEM').count()
        if mails: lines.append(('mail', 'NOTIFICATIONS', f'최근 하루 동안 보내지 못한 알림이 {mails}건입니다. 발송 이력에서 확인하십시오.', org.id))
        jobs = IntegrationJob.objects.filter(organization=org, status__in=('FAILED', 'MAPPING_FAILED'), created_at__gte=since).count()
        if jobs: lines.append(('integration', 'INTEGRATION_JOBS', f'최근 하루 동안 실패한 연계 실행이 {jobs}건입니다. 연계 · 자동 처리 현황에서 확인하십시오.', org.id))
        for what, code, text, ident in lines:
            key = uuid.uuid5(org.id, f'{what}:{code}:{today}').hex
            if not admins or Notification.objects.filter(organization=org, dispatch_key=key).exists(): continue
            for person in admins:
                Notification.objects.create(organization=org, recipient=person, kind='RECORD_NOTICE', subject=f'[자동 처리 확인] {JOBS[code][0]}'[:200], body=text, link=links.get(what) or ('/console/scheduler' if platform_operator(person) else '/console/integration-health'), object_key='SYSTEM', object_id=ident, dispatch_key=key)
            sent += 1
    return sent
