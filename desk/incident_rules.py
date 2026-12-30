"""Rules of the standard process for incidents (ADR-070), all switched by settings of the workflow stages.

- Levels: with `levels` = RECEIVE impact and urgency are settled by [접수], not by the person who registers. Until then the
  record carries provisional middle values; [접수] calculates the priority again and moves the targets to its policy.
- Broadcast at [접수]: with `broadcast_priority` = n the receiver answers "전파 여부". P1..Pn are announced unless the
  receiver gives a reason not to. The first announcement goes out once; [처리완료] tells the same people that it is over
  (`recovery_notice`), and the assignee of a P1 is reminded every `progress_minutes` to send an update.
- 주요 장애: a P1 is a candidate; a service manager names a lead and a reason, and a review ends it.
- 부모·자식: one level, at most MAX_CHILDREN. Finishing the parent finishes the open children with the same answer.
- Manual priority: the group manager may set it with a reason; the values before and after are audited.
"""
import uuid
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import timedelta

from django.db import transaction
from django.utils import timezone

from . import services as s
from .models import (ConfigurationItem, IncidentBroadcast, IncidentParent, MajorIncident, Notification, Organization, Person, RequestPriority, StatusHistory, Ticket)

LEVELS_AT = {'REGISTER': '등록할 때 입력', 'RECEIVE': '접수할 때 확정'}
SWITCH = {'OFF': '사용 안 함', 'ON': '사용'}
MAX_CHILDREN = 200
OPEN = ['NEW', 'ASSIGNED', 'IN_PROGRESS', 'PENDING']
DONE = ['CLOSED', 'CANCELLED', 'RESOLVED', 'TRANSFERRED']
CHANNELS = {'SCREEN': '화면', 'PHONE': '전화', 'MAIL': '메일', 'EVENT': '모니터링 이벤트', 'TRANSFER': '이관'}  # Incident.channel
PROVISIONAL = 2  # impact and urgency of a record whose levels are not settled yet


def setting(organization, key, name, default=None):
    from .stage_actions import profile
    return profile(organization, key).get(name, default)


# ---------------------------------------------------------------- 접수 경로

_arriving = ContextVar('incident_channel', default='SCREEN')


@contextmanager
def arriving(channel):
    """Incidents registered inside came through this channel (mail, event)."""
    token = _arriving.set(channel)
    try: yield
    finally: _arriving.reset(token)


def channel_open(organization, channel):
    from .policies import value
    return channel in ('SCREEN', 'TRANSFER') or value(organization, 'incident.channels', channel.lower()) == 'ON'


def can_answer_phone(p):
    from .cti import can_lookup
    return channel_open(p.organization, 'PHONE') and can_lookup(p)


def registered_channel(p, data):
    """The channel of a new incident: set by the interface, or 전화 when the service desk registers a call."""
    given = data.get('channel') or _arriving.get()
    if data.get('channel') not in (None, '', 'SCREEN', 'PHONE'): s.fail('INVALID_FIELD', '접수 경로는 화면이나 전화입니다.')
    if given == 'PHONE':
        from .cti import can_lookup
        if not can_lookup(p): s.fail('FORBIDDEN', '전화 접수는 서비스 담당자만 등록합니다.', 403)
    if not channel_open(p.organization, given): s.fail('CHANNEL_OFF', f'{CHANNELS[given]} 접수를 사용하지 않는 설정입니다.', 409)
    return given


# ---------------------------------------------------------------- levels

def at_receipt(organization, key): return setting(organization, key, 'levels') == 'RECEIVE'


def levels_pending(key, obj):
    from .itsm_flow import RECEIVING
    return key in ('INCIDENT', 'PROBLEM') and at_receipt(obj, key) and obj.status in ['RETURNED', *RECEIVING[key]]


def level(raw, label):
    """1 to 3; a workflow step sends its inputs as text."""
    if isinstance(raw, str) and raw in ('1', '2', '3'): raw = int(raw)
    if type(raw) is not int or raw not in (1, 2, 3): s.fail('INVALID_PRIORITY', f'{label}를 높음(1)·보통(2)·낮음(3) 중에서 선택하십시오.')
    return raw


def registered_levels(organization, data):
    """(impact, urgency) of a new incident. Asked at [접수]: what a channel already knows is kept until then."""
    if not at_receipt(organization, 'INCIDENT'): s.check_fields(data, data.keys(), ['impact', 'urgency'])
    return tuple(data.get(name, PROVISIONAL) for name in ('impact', 'urgency'))


def settle(p, key, obj, data):
    """Part of [접수]: the levels and the priority they give."""
    given = [name for name in ('impact', 'urgency') if data.get(name) not in (None, '')]
    if not at_receipt(obj, key):
        if given: s.fail('INVALID_FIELD', '이 업무는 영향도와 긴급도를 접수할 때 정하지 않습니다(워크플로우 설정).')
        return
    if len(given) < 2: s.fail('LEVELS_REQUIRED', '영향도와 긴급도를 선택하십시오.')
    impact, urgency = level(data['impact'], '영향도'), level(data['urgency'], '긴급도')
    from .itsm_rules import priority
    row = obj.incident if key == 'INCIDENT' else obj
    row.impact, row.urgency = impact, urgency
    row.priority = priority(obj.organization, 'INCIDENT', impact, urgency, obj if key == 'INCIDENT' else None)
    if key == 'INCIDENT':
        row.save(update_fields=['impact', 'urgency', 'priority'])
        from .sla import reprioritize
        reprioritize(obj, p)


# ---------------------------------------------------------------- inputs of [접수]

def unasked(organization, key):
    """Inputs of the stage commands that the settings do not use."""
    if key == 'CHANGE':
        from .change_rules import unasked as of_change
        return of_change(organization)
    out = set() if at_receipt(organization, key) else {'impact', 'urgency'}
    if not setting(organization, key, 'broadcast_priority'): out |= {'broadcast', 'broadcast_message', 'broadcast_reason'}
    if setting(organization, key, 'known_error') != 'ASK': out.add('known_error')
    return out


def needed(organization, key):
    """Inputs that the settings make required."""
    if key == 'CHANGE':
        from .change_rules import asks_cab
        return ({'type'} if setting(organization, key, 'type_at') == 'RECEIVE' else set()) | ({'cab_review'} if asks_cab(organization) else set())
    return ({'impact', 'urgency'} if at_receipt(organization, key) else set()) | ({'known_error'} if setting(organization, key, 'known_error') == 'ASK' else set())


def draft(t):
    """The announcement prefilled from what was registered."""
    from .objects import extension
    row = extension(t.organization, 'INCIDENT', t.id)
    service = (row.values if row else {}).get('service')
    return '\n'.join([f'대상 서비스: {service or t.title}', f'증상: {t.description[:500]}', '영향 범위: ', '현재 상황: 접수하여 처리하고 있습니다.', '다음 안내 예정: '])


def screen_data(p, t, d):
    """Values the dialogs of an incident read."""
    from . import secret_incidents
    d['channel_label'], d['can_mark_security'] = CHANNELS[t.incident.channel], secret_incidents.can_hand_over(p, t)
    if secret_incidents.secret(t): d['secret'] = True
    if 'requester_line' in d: d['requester_line'] += f" · 접수 경로 {d['channel_label']}"
    pending = levels_pending('INCIDENT', t)
    d['ask_levels'] = pending
    if pending: d['levels_pending'] = True
    if t.status in ('NEW', 'ASSIGNED') and setting(t, 'INCIDENT', 'broadcast_priority') and s.staff(p, t):
        d['ask_broadcast'], d['broadcast_draft'] = True, draft(t)
    return d


# ---------------------------------------------------------------- announcements

def _managers(organization):
    from .permissions import people_with
    return list(people_with(organization, 'service.manage'))


def answer_broadcast(p, t, data, request_id):
    """The "전파 여부" of [접수], after the priority and the group are settled."""
    limit, given = setting(t, 'INCIDENT', 'broadcast_priority', 0), data.get('broadcast') or ''
    names = ('broadcast', 'broadcast_message', 'broadcast_reason', 'broadcast_groups', 'broadcast_people')
    if not limit:
        if any(data.get(n) for n in names): s.fail('INVALID_FIELD', '접수할 때 장애 전파를 정하지 않습니다(워크플로우 설정).')
        return
    if given not in ('', 'Y', 'N'): s.fail('INVALID_FIELD', '전파 여부를 확인하십시오.')
    from .secret_incidents import secret
    expected = t.incident.priority <= limit and not secret(t)  # the security group decides about its own
    send = given == 'Y' or not given and expected
    reason = s.text(data, 'broadcast_reason', 1000, required=expected and not send) if data.get('broadcast_reason') or expected and not send else ''
    if IncidentBroadcast.objects.filter(ticket=t, point='RECEIVE').exists(): return  # received a second time after a return
    from .stage_actions import decide
    if not send:
        if IncidentBroadcast.objects.filter(ticket=t).exists(): s.fail('BROADCAST_SENT', '이미 전파한 장애입니다. "전파 안 함"으로 바꿀 수 없습니다. 정정 내용을 다시 전파하십시오.', 409)
        decide(p, 'INCIDENT', t, 'BROADCAST', False, request_id)
        if reason:
            s.record(p, t, 'INCIDENT_BROADCAST_DECLINED', request_id, after={'priority': t.incident.priority, 'reason': reason})
            from .models import Comment
            Comment.objects.create(organization=t.organization, ticket=t, author=p, visibility='INTERNAL', body=f'[장애 전파 안 함] P{t.incident.priority} · 사유: {reason}')
        return
    from .knowledge import recipients, send_broadcast
    groups, people, everyone = recipients(p, data.get('broadcast_groups'), data.get('broadcast_people'))
    if not groups and not people:  # nobody chosen: the group that handles it, the owner groups of its configuration items, and for the highest priority the service managers
        owners = {str(x) for x in ConfigurationItem.objects.filter(ticketresource__ticket=t, owner_group__active=True).values_list('owner_group_id', flat=True)}
        groups, people, everyone = recipients(p, list({str(t.group_id), *owners}), [str(x.id) for x in _managers(t.organization)] if t.incident.priority == 1 else [])
    decide(p, 'INCIDENT', t, 'BROADCAST', True, request_id)
    send_broadcast(p, t, s.text(data, 'broadcast_message', 4000) if data.get('broadcast_message') else draft(t), groups, people, everyone, 'RECEIVE', request_id)


def announce_recovery(p, t, request_id):
    """[처리완료]: the people who were told about the incident hear that it is over, once per round of announcements."""
    if setting(t, 'INCIDENT', 'recovery_notice') != 'ON': return
    last = IncidentBroadcast.objects.filter(ticket=t).order_by('-created_at', '-id').first()
    if not last or last.point == 'RECOVERY': return
    since = IncidentBroadcast.objects.filter(ticket=t, point='RECOVERY').order_by('-created_at').values_list('created_at', flat=True).first()
    rows = IncidentBroadcast.objects.filter(ticket=t, **({'created_at__gt': since} if since else {}))
    told = Notification.objects.filter(organization=t.organization, kind='INCIDENT_BROADCAST', dispatch_key__in=[str(r.id) for r in rows]).values('recipient_id')
    everyone = {x.id: x for x in Person.objects.filter(id__in=told, active=True, user__is_active=True)}
    if not everyone: return
    from .knowledge import send_broadcast
    send_broadcast(p, t, f'복구되었습니다.\n조치 내용: {t.incident.resolution}', [], [], everyone, 'RECOVERY', request_id)


def progress_reminders(now=None):
    """Scheduled job: asks the assignee of an announced P1 for an update when the last one is older than the period."""
    from .process_marks import tell
    now, count = now or timezone.now(), 0
    waiting = Ticket.objects.filter(type='INCIDENT', status='IN_PROGRESS', incident__priority=1, assignee__isnull=False, broadcasts__isnull=False)
    for org in Organization.objects.filter(active=True, id__in=waiting.values('organization_id')):
        with transaction.atomic():
            Organization.objects.select_for_update().get(pk=org.pk)
            for t in waiting.filter(organization=org).select_related('assignee').distinct():
                minutes = setting(t, 'INCIDENT', 'progress_minutes', 0)
                since = now - timedelta(minutes=minutes)
                if not minutes or t.broadcasts.filter(created_at__gt=since).exists(): continue
                if Notification.objects.filter(organization=org, object_id=t.id, dispatch_key='progress', created_at__gt=since).exists(): continue
                tell('INCIDENT', t, [t.assignee], '진행 안내 요청', f'마지막 전파 뒤 {minutes}분이 지났습니다. [장애 전파]로 현재 상황과 다음 안내 예정 시각을 알리십시오.', dispatch='progress')
                count += 1
    return count


# ---------------------------------------------------------------- 주요 장애

def _manages(p, t):
    """Who names a major incident is a policy; the person in charge may always write its review."""
    from .itsm_flow import group_manager
    from .policies import value
    return s.staff(p, t) and (s.manager(p) if value(t, 'incident.major', 'by') == 'MANAGER' else group_manager(p, 'INCIDENT', t))


def critical_service(t):
    """A configuration item marked as a critical service is linked, or is the 대상 서비스 of the incident."""
    from .objects import extension
    marked = ConfigurationItem.objects.filter(organization=t.organization, critical=True)
    row = extension(t.organization, 'INCIDENT', t.id)
    service = (row.values if row else {}).get('service')
    return marked.filter(ticketresource__ticket=t).exists() or bool(service) and marked.filter(name=service).exists()


def major_candidate(t):
    from .policies import values
    given = values(t, 'incident.major')
    return t.incident.priority <= given['priority'] and (given['critical'] != 'ON' or critical_service(t))


def _business_days(start, days, source):
    """The end of the n-th working day after `start`: Monday to Friday without the holidays of the
    customer's own calendar or of the P1 calendar."""
    from . import tenancy
    from .models import SLAPolicy
    mine = tenancy.calendar(source)
    policy = None if mine else tenancy.own(SLAPolicy.objects.filter(organization=getattr(source, 'organization', source), calendar__isnull=False), None).select_related('calendar').order_by('-priority', '-version').first()
    off = set(mine.holidays if mine else policy.calendar.holidays if policy else [])
    day = timezone.localtime(start)
    while days:
        day += timedelta(days=1)
        if day.weekday() < 5 and day.date().isoformat() not in off: days -= 1
    return day


def major_reminders(now=None):
    """Scheduled job: asks the person in charge to report while the incident is open, and for the review once it is due."""
    from .policies import values
    from .record_deadlines import _each, _once
    now = now or timezone.now()

    def remind(row):
        t, given = row.ticket, values(row.ticket, 'incident.major')
        if t.status in OPEN:
            minutes = given['report_minutes']
            turn = int((now - row.created_at).total_seconds() // 60 // minutes) if minutes else 0
            return _once('INCIDENT', t, [row.lead], '주요 장애 보고', f'주요 장애로 지정한 뒤 {turn * minutes}분이 지났습니다. 현재 상황과 예상 복구 시각을 보고하십시오.', 'major', row.id, turn) if turn else 0
        ended = StatusHistory.objects.filter(ticket=t, to_status=t.status).order_by('-created_at').values_list('created_at', flat=True).first()
        if not given['review_days'] or not ended: return 0
        due = _business_days(ended, given['review_days'], t)
        if now < due - timedelta(days=1): return 0
        late = now > due
        return _once('INCIDENT', t, [row.lead, *(_managers(t.organization) if late else [])], '주요 장애 검토 보고서',
                     f"검토 보고서 기한은 {due:%Y-%m-%d}입니다." + (' 기한이 지났습니다.' if late else '') + ' 주요 장애 화면에서 원인, 조치, 재발 방지를 적어 끝내십시오.', 'major-review', row.id, ended.isoformat(), late)
    return _each(MajorIncident.objects.filter(ended_at__isnull=True).select_related('ticket__organization', 'ticket__incident', 'lead__user'), remind)


def major_data(p, t):
    row = MajorIncident.objects.filter(ticket=t).select_related('lead', 'declared_by').first()
    open_, manages = t.status in OPEN, _manages(p, t)
    if row and s.staff(p, t) and row.lead_id == p.id and not open_: manages = True  # the person in charge writes the review
    return dict(major=row and dict(lead=row.lead.display_name, reason=row.reason, declared_by=row.declared_by.display_name, at=row.created_at.isoformat(),
                                   ended_at=row.ended_at.isoformat() if row.ended_at else None, review=row.review),
                major_candidate=not row and open_ and not levels_pending('INCIDENT', t) and major_candidate(t),
                can_declare_major=manages and not row and open_, can_end_major=bool(row and not row.ended_at and manages))


def major(p, t, data, request_id):
    """Declares a major incident, or ends it with its review."""
    s.check_fields(data, ['action', 'lead_id', 'reason', 'review', 'expected_version'], ['action', 'expected_version'])
    s.version(t, data)
    row = MajorIncident.objects.select_for_update().filter(ticket=t).first()
    if not _manages(p, t) and not (data['action'] == 'END' and row and row.lead_id == p.id and s.staff(p, t)):
        s.fail('FORBIDDEN', '주요 장애는 권한이 있는 관리자가 지정합니다. 검토 보고서는 책임자도 적을 수 있습니다.', 403)
    if data['action'] == 'DECLARE':
        if row: s.fail('ALREADY_MAJOR', '이미 주요 장애로 지정된 건입니다.', 409)
        if t.status not in OPEN: s.fail('INVALID_STATE', '진행 중인 장애만 주요 장애로 지정할 수 있습니다.', 409)
        lead = Person.objects.filter(organization=p.organization, id=s.identifier(data.get('lead_id')), active=True, user__is_active=True).first()
        if not lead or not s.staff(lead, t): s.fail('INVALID_ASSIGNEE', '이 장애를 볼 수 있는 책임자를 선택하십시오.')
        row = MajorIncident.objects.create(organization=t.organization, ticket=t, lead=lead, declared_by=p, reason=s.text(data, 'reason', 4000))
        event, detail = 'MAJOR_INCIDENT_DECLARED', {'lead': str(lead.id), 'reason': row.reason}
        from .process_marks import tell
        tell('INCIDENT', t, [lead, *_managers(t.organization)], '주요 장애 지정', f'책임자: {lead.display_name}\n사유·영향 범위: {row.reason}', skip=p.id)
    elif data['action'] == 'END':
        if not row or row.ended_at: s.fail('INVALID_STATE', '진행 중인 주요 장애가 아닙니다.', 409)
        if t.status in OPEN: s.fail('INVALID_STATE', '장애를 처리완료한 뒤 사후 검토를 적습니다.', 409)
        row.review, row.ended_at = s.text(data, 'review', 10000), timezone.now()
        row.save(update_fields=['review', 'ended_at'])
        event, detail = 'MAJOR_INCIDENT_REVIEWED', {'review': row.review}
    else: s.fail('INVALID_ACTION', '지원하지 않는 동작입니다.')
    s.bump(t)
    s.record(p, t, event, request_id, after=detail)
    return dict(id=str(t.id), version=t.row_version, major=str(row.id)), 200


# ---------------------------------------------------------------- 부모·자식

def children(t):
    return Ticket.objects.filter(parent_link__parent=t).select_related('incident', 'assignee', 'group').order_by('created_at')


def family_data(p, t):
    from . import secret_incidents
    from .policies import on
    link = IncidentParent.objects.filter(child=t).select_related('parent').first()
    visible = s.ticket_query(p, True).filter(id__in=children(t).values('id')).order_by('created_at')
    worker = s.staff(p, t) and t.status in OPEN
    return dict(parent=link and dict(id=str(link.parent_id), number=link.parent.number, title=link.parent.title if secret_incidents.cleared(p, link.parent) else secret_incidents.TITLE),
                children=[dict(id=str(c.id), number=c.number, title=c.title, status=c.status) for c in visible],
                can_link_child=worker and not link and on(t, 'incident.family'), can_unlink_child=worker and visible.exists())


def family(p, t, data, request_id):
    """Links incidents with the same cause under this one, or takes one out again."""
    s.check_fields(data, ['action', 'ticket_ids', 'expected_version'], ['action', 'ticket_ids', 'expected_version'])
    s.version(t, data)
    if not s.staff(p, t): s.fail('FORBIDDEN', '처리 권한이 없습니다.', 403)
    if t.status not in OPEN: s.fail('INVALID_STATE', '끝난 장애의 묶음은 바꿀 수 없습니다.', 409)
    raw = data['ticket_ids']
    if not isinstance(raw, list) or not raw or len(raw) > MAX_CHILDREN: s.fail('INVALID_FIELD', f'장애를 1~{MAX_CHILDREN}건 선택하십시오.')
    if data['action'] not in ('LINK', 'UNLINK'): s.fail('INVALID_ACTION', '지원하지 않는 동작입니다.')
    from .policies import values
    policy = values(t, 'incident.family')
    if data['action'] == 'LINK' and policy['use'] != 'ON': s.fail('POLICY_OFF', '장애 묶기를 사용하지 않는 설정입니다.', 409)
    changed = []
    for ident in dict.fromkeys(raw):
        child = s.get_ticket(p, s.identifier(ident), True)
        if not s.staff(p, child): s.fail('FORBIDDEN', '처리 권한이 있는 장애만 묶을 수 있습니다.', 403)
        if data['action'] == 'UNLINK':
            if not IncidentParent.objects.filter(child=child, parent=t).delete()[0]: s.fail('NOT_FOUND', '이 장애에 묶인 건이 아닙니다.', 404)
        else:
            if child.id == t.id or child.status not in OPEN: s.fail('INVALID_STATE', f'{child.number}: 진행 중인 다른 장애만 묶을 수 있습니다.', 409)
            if IncidentParent.objects.filter(child=t).exists() or IncidentParent.objects.filter(parent=child).exists() or IncidentParent.objects.filter(child=child).exists():
                s.fail('ONE_LEVEL', '부모·자식은 한 단계만 묶을 수 있습니다. 이미 묶인 장애인지 확인하십시오.', 409)
            IncidentParent.objects.create(organization=t.organization, child=child, parent=t, actor=p)
        s.bump(child)
        s.record(p, child, 'INCIDENT_PARENT_CHANGED', request_id, after={'action': data['action'], 'parent': t.number})
        changed.append(child.number)
    if data['action'] == 'LINK' and children(t).count() > policy['children']: s.fail('TOO_MANY_CHILDREN', f"한 장애에 묶을 수 있는 건은 {policy['children']}건까지입니다.", 409)
    s.bump(t)
    s.record(p, t, 'INCIDENT_CHILDREN_CHANGED', request_id, after={'action': data['action'], 'children': changed})
    return dict(id=str(t.id), version=t.row_version, children=changed), 200


def family_reopened(p, key, t, request_id=None):
    """재처리 of a parent leaves the children finished and tells their people. A child reopened alone goes on by itself."""
    if key != 'INCIDENT': return
    from .process_marks import tell
    link = IncidentParent.objects.filter(child=t).select_related('parent').first()
    if link and link.parent.status not in OPEN:
        link.delete()
        s.record(p, t, 'INCIDENT_PARENT_CHANGED', request_id or uuid.uuid4(), after={'action': 'UNLINK', 'parent': link.parent.number, 'reason': 'REOPENED'})
    for child in children(t):
        tell('INCIDENT', child, [child.assignee], '부모 장애 재처리', f'함께 끝낸 부모 장애 {t.number}을(를) 다시 처리합니다. 이 장애는 끝난 상태를 유지합니다. 같은 증상이 남아 있으면 이 장애도 재처리하십시오.', skip=p.id)


def finish(p, t, resolution, why, request_id, source=None):
    """처리완료 of an incident as part of another record: the answer and the attributes of the 처리 stage come from there."""
    from .itsm_flow import status_changed
    from .process_marks import tell
    from .sla import transition
    from .stage_actions import without_requirements
    from .stages import follow
    old, inc = t.status, t.incident
    if source is not None: _copy_answers(p, source, t, request_id)
    inc.resolution, inc.pending_reason = resolution, ''
    inc.save(update_fields=['resolution', 'pending_reason'])
    t.status = 'CLOSED'
    s.bump(t)
    with without_requirements(): s.history(p, t, old, why)
    status_changed(p, 'INCIDENT', t)
    s.record(p, t, 'INCIDENT_RESOLVE', request_id, {'status': old}, {'status': 'CLOSED', 'version': t.row_version, 'reason': why})
    for action in [*(['RESUME'] if old == 'PENDING' else ['START'] if old in ('NEW', 'ASSIGNED') else []), 'RESOLVE']: transition(t, action, p)
    announce_recovery(p, t, request_id)
    tell('INCIDENT', t, [t.requested_by, *([t.assignee] if t.assignee_id else [])], '처리완료', f'{why}\n조치 내용: {resolution}', skip=p.id)
    follow(p, 'INCIDENT', t.id)


def _copy_answers(p, source, t, request_id):
    """해결 코드, 임시·영구 구분 and what else the 처리 stage asked for."""
    from .objects import extension, store
    from .stage_fields import rules
    asked = {k for k, v in rules(t, 'INCIDENT').get('PROCESS', {}).items() if v in ('REQUIRED', 'INPUT')}
    row = extension(t.organization, 'INCIDENT', source.id)
    values = {k: v for k, v in (row.values if row else {}).items() if k in asked and v not in (None, '')}
    if values:
        store(p, 'INCIDENT', t, values, source='STAGE', request_id=request_id)


def finish_children(p, t, request_id):
    for child in list(children(t).filter(status__in=OPEN).select_for_update(of=('self',))):
        finish(p, child, t.incident.resolution, f'부모 장애 {t.number}과(와) 함께 처리완료', request_id, t)


# ---------------------------------------------------------------- manual priority

def how_set(key, obj):
    """What stands behind a priority on its record: worked out by the system, or set by a person (G-38)."""
    from .models import AuditEvent
    last = AuditEvent.objects.filter(organization_id=obj.organization_id, entity_id=obj.id, action=f'{key}_PRIORITY_ADJUSTED').order_by('-created_at').first()
    return ' (직접 조정)' if last and 'impact' not in (last.after_data or {}) else ' (자동 · 영향도와 긴급도로 계산)'


def values_of(obj):
    from .policies import values
    return values(obj, 'priority.adjust')


def can_adjust(p, key, obj):
    from .itsm_flow import ASSIGNABLE, _can_work, group_manager
    given = values_of(obj)
    return key != 'CHANGE' and given['use'] == 'ON' and (key != 'PROBLEM' or given['problem'] == 'ON') and obj.status in ASSIGNABLE[key] and not levels_pending(key, obj) and _can_work(p, key, obj) and group_manager(p, key, obj)


def missed(key, obj):
    """Has the record missed its target? Its priority cannot be lowered any more, whatever the policy says (C-13)."""
    now = timezone.now()
    if key == 'INCIDENT':
        from .models import SLAInstance
        row = SLAInstance.objects.filter(ticket=obj).first()
        return bool(row) and any(due and (done or row.paused_at or now) > due for due, done in ((row.response_due_at, row.response_completed_at), (row.resolution_due_at, row.resolved_at)))
    if key == 'SERVICE_REQUEST':
        from .timeliness import ensure
        row = ensure(obj)
        return bool(row.due_at) and now > row.due_at and obj.status != 'PENDING'
    return False


def adjust_data(key, obj):
    """What the dialog of [우선순위 조정] asks: the priority itself or the levels it is calculated from."""
    from .policies import value
    by = value(obj, 'priority.adjust', 'by')
    row = obj.incident if key == 'INCIDENT' else obj if key == 'PROBLEM' else RequestPriority.objects.filter(ticket=obj).first()
    return dict(adjust_by_value=by == 'VALUE', adjust_by_levels=by == 'LEVELS', adjust_impact=str(row.impact) if row and row.impact else '', adjust_urgency=str(row.urgency) if row and row.urgency else '')


def adjust(p, key, obj, data, request_id):
    """우선순위 수동 조정: the reason and the values before and after stay in the audit trail."""
    s.check_fields(data, ['priority', 'impact', 'urgency', 'reason', 'expected_version'], ['reason', 'expected_version'])
    s.version(obj, data)
    if key == 'CHANGE': s.fail('INVALID_OBJECT', '변경은 위험도로 관리합니다.')
    from .policies import values
    given = values(obj, 'priority.adjust')
    if given['use'] != 'ON': s.fail('POLICY_OFF', '우선순위를 손으로 조정하지 않는 설정입니다.', 409)
    if not can_adjust(p, key, obj): s.fail('FORBIDDEN', '접수한 진행 중인 건의 우선순위를 그룹 매니저나 서비스 관리자가 조정합니다.', 403)
    from .itsm_rules import lowest, priority
    process, reason = 'SERVICE_REQUEST' if key == 'SERVICE_REQUEST' else 'INCIDENT', s.text(data, 'reason', 1000)
    levels = given['by'] == 'LEVELS'
    if any(data.get(n) not in (None, '') for n in (('priority',) if levels else ('impact', 'urgency'))):
        s.fail('INVALID_FIELD', '우선순위는 영향도와 긴급도로 조정합니다(정책 설정).' if levels else '우선순위를 직접 고르는 설정입니다(정책 설정).')
    if levels:
        impact, urgency = level(data.get('impact'), '영향도'), level(data.get('urgency'), '긴급도')
        value = priority(p.organization, process, impact, urgency, None if key == 'PROBLEM' else obj)
    else: value = data.get('priority')
    if type(value) is not int or not 1 <= value <= lowest(p.organization, process):
        s.fail('INVALID_PRIORITY', '우선순위 표에서 쓰는 값 중에서 고르십시오.')
    if key == 'SERVICE_REQUEST':
        row = RequestPriority.objects.filter(ticket=obj).first() or RequestPriority(organization=obj.organization, ticket=obj, impact=PROVISIONAL, urgency=PROVISIONAL)
        row.updated_by = p
    else: row = obj.incident if key == 'INCIDENT' else obj
    before, old = row.priority, dict(priority=row.priority, impact=row.impact, urgency=row.urgency)
    if before == value and (not levels or (row.impact, row.urgency) == (impact, urgency)): s.fail('NO_CHANGE', '지금 우선순위와 같습니다.')
    if before and value > before and missed(key, obj): s.fail('TARGET_MISSED', '목표 시간을 넘긴 건의 우선순위는 낮출 수 없습니다.', 409)
    row.priority = value
    if levels: row.impact, row.urgency = impact, urgency
    if key != 'PROBLEM': row.save()
    s.bump(obj)  # saves a problem with its new values
    if key == 'INCIDENT':
        from .sla import reprioritize
        reprioritize(obj, p)
    s.record(p, obj, f'{key}_PRIORITY_ADJUSTED', request_id, old if levels else {'priority': before}, {'priority': value, 'reason': reason, **({'impact': impact, 'urgency': urgency} if levels else {})})
    if key != 'PROBLEM':
        from .models import Comment
        Comment.objects.create(organization=obj.organization, ticket=obj, author=p, visibility='INTERNAL', body=f'[우선순위 조정] {f"P{before}" if before else "미지정"} → P{value} · 사유: {reason}')
    return dict(id=str(obj.id), version=obj.row_version, priority=value), 200
