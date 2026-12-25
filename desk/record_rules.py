"""Common procedures of the process standard for single records (ADR-072): 중복 종료, 보류 한도와 연장, 되풀이되는 재처리, 관리자 교정.

Every procedure is a policy (ADR-071) that is off until an organization sets it.

- 중복 종료: a ticket whose content is already handled by another one is closed with the number of that original. It is
  stored as CANCELLED with a RecordDuplicate row, so everything that leaves cancelled records out (satisfaction, targets,
  statistics) leaves it out too. The requester hears the result when the original ends.
- 보류 한도: a hold that stops the clock is at most n working days long; only the group manager goes beyond it, with a reason.
- 재처리: from the n-th time the group manager hears about it, from the m-th time they write the cause before the ticket can
  be completed again. Reopening itself is never refused.
- 관리자 교정: a system administrator corrects a wrong step, closing kind or assignee and another manager of the process
  decides. Approval results, the history and finalized evaluations cannot be corrected.
"""
from datetime import date

from django.utils import timezone

from . import services as s
from .models import (ChangeHistory, Membership, Person, Problem, RecordCorrection, RecordDuplicate, ReworkCause, StatusHistory, Ticket, WorkAssignment)

LIVE = {'INCIDENT': ('NEW', 'ASSIGNED', 'IN_PROGRESS', 'PENDING'), 'SERVICE_REQUEST': ('APPROVED', 'IN_PROGRESS', 'PENDING')}
DONE = ('FULFILLED', 'RESOLVED', 'CLOSED')
ITEMS = {'STAGE': '단계', 'CLOSE_KIND': '종료 구분', 'ASSIGNEE': '담당자'}
CORRECTED = '관리자 교정'  # begins the history row of a corrected step
KINDS = {'CLOSED': '완료', 'CANCELLED': '취소'}
APPROVING = ('PENDING_APPROVAL', 'APPROVAL', 'POST_APPROVAL', 'RETURNED', 'PENDING')


def key_of(t): return 'INCIDENT' if t.type == 'INCIDENT' else 'SERVICE_REQUEST'


def _process_managers(organization, ticket, problem=False):
    from .duties import people
    from .permissions import people_with
    return people_with(organization, 'service.manage') if ticket else people(organization, 'PROBLEM' if problem else 'CHANGE')


def leads(obj, *without):
    """The managers of the group that has the record, or the managers of the process when the group has none."""
    rows = Membership.objects.filter(group_id=obj.group_id, manager=True, person__active=True, person__user__is_active=True).select_related('person__user')
    found = {m.person_id: m.person for m in rows if m.person_id not in without}
    if not found:
        found = {x.id: x for x in _process_managers(obj.organization, isinstance(obj, Ticket), isinstance(obj, Problem)) if x.id not in without}
    return list(found.values())


LABELS = {'status': '단계', 'group_id': '작업그룹', 'assignee_id': '담당자', 'priority': '우선순위', 'comment_id': '댓글', 'resume_on': '재개 예정일', 'planned_start': '시작 예정', 'planned_end': '종료 예정', 'title': '제목', 'active': '사용 여부'}


def who_changed(obj):
    """동시 수정 방지: who saved the record in the meantime and what of it, as the refusal writes it."""
    from .models import AuditEvent
    last = AuditEvent.objects.filter(entity_type=type(obj).__name__, entity_id=obj.id).select_related('actor').order_by('-created_at').first() if getattr(obj, 'id', None) else None
    if not last: return ''
    items = [name for k, name in LABELS.items() if k in last.after_data and last.after_data[k] != last.before_data.get(k)]
    return f' {last.actor.display_name}님이 {timezone.localtime(last.created_at):%m-%d %H:%M}에 먼저 저장했습니다' + (f'(바뀐 항목: {", ".join(items)}).' if items else '.')


# ---------------------------------------------------------------- 중복 종료

def can_close_duplicate(p, key, t):
    from .itsm_flow import acts_for, can_receive, workflow_managed
    from .policies import on
    from .stages import engine_moves
    if key not in LIVE or t.status not in LIVE[key] or workflow_managed(key, t) or engine_moves(key, t.id) or not on(t, 'record.duplicate'): return False
    return can_receive(p, key, t) or t.status in ('IN_PROGRESS', 'PENDING') and (acts_for(p, t.assignee_id) or s.manager(p))


def _original(p, key, t, raw):
    number = raw.strip() if isinstance(raw, str) else ''
    if not number: s.fail('ORIGINAL_REQUIRED', '원래 건의 번호를 입력하십시오.')
    from .catalog import request_query
    seen = s.ticket_query(p, True) if key == 'INCIDENT' else request_query(p)
    found = seen.filter(number__iexact=number).first()
    if not found: s.fail('NOT_FOUND', '원래 건을 찾을 수 없습니다. 번호를 확인하십시오.', 404)
    if found.id == t.id: s.fail('INVALID_ORIGINAL', '같은 건을 원래 건으로 정할 수 없습니다.')
    if RecordDuplicate.objects.filter(ticket=found).exists(): s.fail('INVALID_ORIGINAL', '이미 중복으로 끝난 건입니다. 그 건의 원래 건 번호를 입력하십시오.')
    if found.status in ('CANCELLED', 'REJECTED', 'RETURNED'): s.fail('INVALID_ORIGINAL', '취소되었거나 등록한 사람에게 돌아간 건은 원래 건으로 정할 수 없습니다.')
    return found


def close_duplicate(p, key, t, data, request_id):
    s.check_fields(data, ['original', 'reason', 'expected_version'], ['original', 'expected_version'])
    s.version(t, data)
    if not can_close_duplicate(p, key, t): s.fail('INVALID_STATE', '지금 단계나 권한으로는 중복으로 종료할 수 없습니다.', 409)
    from .itsm_flow import note, open_transfers, status_changed
    from .models import IncidentParent
    if open_transfers(key, t).exists(): s.fail('TRANSFER_OPEN', '이관한 건이 끝나지 않아 중복으로 종료할 수 없습니다.', 409)
    if IncidentParent.objects.filter(parent=t).exists() or t.duplicates.exists():
        s.fail('HAS_CHILDREN', '이 건에 묶인 다른 건이 있습니다. 먼저 묶음을 풀거나 원래 건으로 옮기십시오.', 409)
    first = _original(p, key, t, data['original'])
    reason, old = s.text(data, 'reason', 2000, required=False) or '', t.status
    row = RecordDuplicate.objects.create(organization=t.organization, ticket=t, original=first, actor=p)
    if key == 'SERVICE_REQUEST':
        from .change_work import cancel_open_work
        cancel_open_work(p, t, request_id, '중복 종료')
    t.status = 'CANCELLED'
    s.bump(t)
    s.history(p, t, old, note(p, t, f'중복으로 종료 · 원래 건 {first.number}. {reason}'.strip()))
    if key == 'INCIDENT':
        IncidentParent.objects.filter(child=t).delete()
        from .sla import transition
        transition(t, 'CANCEL', p)
    s.record(p, t, f'{key}_DUPLICATE', request_id, {'status': old}, {'status': t.status, 'version': t.row_version, 'original': first.number, 'reason': reason})
    status_changed(p, key, t)
    from .process_marks import tell
    tell(key, t, [t.requested_by], '중복 종료', f'같은 내용의 건 {first.number}에서 처리합니다. 그 건이 끝나면 결과를 알려 드립니다.' + (f'\n{reason}' if reason else ''), skip=p.id)
    from .stages import follow
    follow(p, key, t.id)
    if first.status in DONE: _tell_result(row)
    return dict(id=str(t.id), version=t.row_version, status=t.status, original=first.number), 200


def _tell_result(row):
    """N-76: the requester of the duplicate hears how the original ended, once."""
    from .process_marks import close_kind, tell
    t, first = row.ticket, row.original
    key = key_of(first)
    answer = first.incident.resolution if key == 'INCIDENT' else StatusHistory.objects.filter(ticket=first, to_status='FULFILLED').order_by('-created_at').values_list('reason', flat=True).first()
    tell(key_of(t), t, [t.requested_by], '원래 건의 결과', f'원래 건 {first.number}이(가) 끝났습니다. 종료 구분: {close_kind(key, first) or "처리완료"}' + (f'\n조치 내용: {answer}' if answer else ''))
    row.told_at = timezone.now()
    row.save(update_fields=['told_at'])


def original_ended(t):
    """Called for every ticket that ends."""
    for row in RecordDuplicate.objects.filter(original=t, told_at__isnull=True).select_related('ticket__requested_by', 'original'): _tell_result(row)


def duplicate_data(p, key, t):
    if key not in LIVE: return {}
    row = RecordDuplicate.objects.filter(ticket=t).select_related('original').first()
    out = dict(can_close_duplicate=can_close_duplicate(p, key, t))
    if row: out['duplicate_of'] = row.original.number
    return out


# ---------------------------------------------------------------- 보류 한도 · 연장

def longest(organization, now=None):
    """The latest resume date of a hold that starts now, None without a limit."""
    from .change_rules import business_day_end
    from .policies import value
    days = value(organization, 'record.hold', 'max_days')
    return timezone.localtime(business_day_end(organization, now or timezone.now(), days)).date() if days else None


def check_length(p, key, obj, resume_on, stops, reason):
    limit = longest(obj.organization) if stops else None
    if not limit or resume_on <= limit: return
    from .itsm_flow import group_manager
    if not group_manager(p, key, obj): s.fail('HOLD_TOO_LONG', f'시계가 멈추는 보류는 한 번에 {limit.isoformat()}까지입니다. 더 길게 하려면 그룹 매니저가 사유를 적고 정합니다.', 409)
    if not (reason or '').strip(): s.fail('REASON_REQUIRED', f'보류 한도({limit.isoformat()})를 넘기는 사유를 입력하십시오.')


def can_extend(p, key, obj):
    from .itsm_flow import acts_for, group_manager
    from .process_marks import open_hold
    return key in LIVE and obj.status == 'PENDING' and (acts_for(p, obj.assignee_id) or group_manager(p, key, obj)) and open_hold(key, obj) is not None


def extend_hold(p, key, obj, data, request_id):
    """[보류 연장]: another resume date for the hold that is running."""
    s.check_fields(data, ['resume_on', 'reason', 'expected_version'], ['resume_on', 'reason', 'expected_version'])
    s.version(obj, data)
    if not can_extend(p, key, obj): s.fail('INVALID_STATE', '보류 중인 건의 담당자나 그룹 매니저가 재개 예정일을 바꿀 수 있습니다.', 409)
    from .process_marks import open_hold, tell
    row, reason = open_hold(key, obj), s.text(data, 'reason', 2000)
    try: until = date.fromisoformat(data['resume_on'])
    except (TypeError, ValueError): s.fail('RESUME_DATE_REQUIRED', '재개 예정일을 입력하십시오.')
    if until < timezone.localdate(): s.fail('RESUME_DATE_REQUIRED', '재개 예정일은 오늘 이후여야 합니다.')
    if until == row.resume_on: s.fail('NO_CHANGE', '지금 재개 예정일과 같습니다.')
    if until > row.resume_on: check_length(p, key, obj, until, row.stops_clock, reason)
    before, row.resume_on = row.resume_on, until
    row.save(update_fields=['resume_on'])
    s.bump(obj)
    s.record(p, obj, f'{key}_HOLD_EXTENDED', request_id, {'resume_on': before.isoformat()}, {'resume_on': until.isoformat(), 'reason': reason})
    from .models import Comment
    Comment.objects.create(organization=obj.organization, ticket=obj, author=p, visibility='INTERNAL', body=f'[보류 연장] 재개 예정일 {before.isoformat()} → {until.isoformat()} · 사유: {reason}')
    tell(key, obj, [obj.requested_by, *([obj.assignee] if obj.assignee_id else [])], '보류 연장', f'재개 예정일이 {until.isoformat()}(으)로 바뀌었습니다.\n사유: {reason}', skip=p.id)
    return dict(id=str(obj.id), version=obj.row_version, resume_on=until.isoformat()), 200


# ---------------------------------------------------------------- 되풀이되는 재처리

def _reopenings(t): return StatusHistory.objects.filter(ticket=t, from_status__in=DONE, to_status='IN_PROGRESS')


def last_reopened(t): return _reopenings(t).order_by('-created_at').values_list('created_at', flat=True).first()


def cause_needed(t):
    """The number of this reopening when the group manager still has to write its cause, else 0."""
    if t.status not in ('IN_PROGRESS', 'PENDING'): return 0
    from .policies import value
    start, times = value(t, 'record.rework', 'cause_from'), _reopenings(t).count()
    return times if start and times >= start and not ReworkCause.objects.filter(ticket=t, times=times).exists() else 0


def check_cause(t):
    times = cause_needed(t)
    if times: s.fail('REWORK_CAUSE_REQUIRED', f'{times}번째 재처리입니다. 그룹 매니저가 [재처리 원인]을 적은 뒤에 처리완료할 수 있습니다.', 409)


def write_cause(p, key, t, data, request_id):
    s.check_fields(data, ['cause', 'expected_version'], ['cause', 'expected_version'])
    s.version(t, data)
    from .itsm_flow import group_manager
    if not group_manager(p, key, t): s.fail('FORBIDDEN', '재처리 원인은 그룹 매니저나 서비스 관리자가 적습니다.', 403)
    times = cause_needed(t)
    if not times: s.fail('INVALID_STATE', '원인을 적어야 하는 재처리가 없습니다.', 409)
    row = ReworkCause.objects.create(organization=t.organization, ticket=t, times=times, cause=s.text(data, 'cause', 4000), actor=p)
    s.bump(t)
    s.record(p, t, f'{key}_REWORK_CAUSE', request_id, after={'times': times, 'cause': row.cause})
    from .models import Comment
    Comment.objects.create(organization=t.organization, ticket=t, author=p, visibility='INTERNAL', body=f'[재처리 원인 · {times}번째] {row.cause}')
    return dict(id=str(t.id), version=t.row_version, times=times), 200


def reopened(p, key, t, reason):
    """N-73: from the n-th time the managers of the group hear about it."""
    from .policies import value
    from .process_marks import tell
    from .incident_rules import family_reopened
    family_reopened(p, key, t)
    start, times = value(t, 'record.rework', 'notice_from'), _reopenings(t).count()
    if start and times >= start: tell(key, t, leads(t), '재처리 되풀이', f'{times}번째 재처리입니다.\n사유: {reason}', skip=p.id)


# ---------------------------------------------------------------- 관리자 교정

def _allowed_items(organization):
    from .policies import values
    chosen = values(organization, 'record.correction')
    return [item for item, name in (('STAGE', 'stage'), ('CLOSE_KIND', 'close_kind'), ('ASSIGNEE', 'assignee')) if chosen[name] == 'ON']


def _moves(key, obj):
    if key in LIVE: return StatusHistory.objects.filter(ticket=obj).order_by('-created_at', '-id')
    return ChangeHistory.objects.filter(organization_id=obj.organization_id, object_key=key, object_id=obj.id).order_by('-created_at', '-id')


def step_back(key, obj):
    """The status before the last button, '' when that step cannot be taken back: approvals and holds have their own way."""
    last = _moves(key, obj).first()
    if not last or not last.from_status or last.to_status != obj.status or last.from_status == last.to_status: return ''
    if last.from_status in APPROVING or obj.status in APPROVING or obj.status == 'TRANSFERRED' or last.reason.startswith(CORRECTED): return ''
    if key == 'CHANGE' and obj.status in ('SCHEDULED', 'CLOSED'): return ''  # approved, or its results are already in the configuration
    return last.from_status


def _kind_choices(key, obj):
    if obj.status not in KINDS or key == 'CHANGE' or RecordDuplicate.objects.filter(ticket_id=obj.id).exists(): return {}
    return {k: v for k, v in KINDS.items() if k != obj.status}


def _administrator(p): return 'ORG_ADMIN' in s.roles(p)


def _manages(p, key):
    from .duties import may
    return s.manager(p) if key in LIVE else may(p, key)


def _status_name(obj, key, status):
    from .app_runtime import status_labels
    return status_labels(obj.organization, key).get(status, status)


def correction_choices(p, key, obj):
    """[(value, label)] of the correction dialog."""
    from .itsm_flow import workflow_managed
    from .stages import engine_moves
    items = _allowed_items(obj.organization)
    if not items or key == 'RELEASE' or not _administrator(p) or workflow_managed(key, obj) or engine_moves(key, obj.id): return []
    out = []
    back = step_back(key, obj) if 'STAGE' in items else ''
    if back: out.append((f'STAGE:{back}', f'단계: {_status_name(obj, key, obj.status)} → {_status_name(obj, key, back)}'))
    if 'CLOSE_KIND' in items: out += [(f'CLOSE_KIND:{k}', f'종료 구분: {KINDS[obj.status]} → {v}') for k, v in _kind_choices(key, obj).items()]
    if 'ASSIGNEE' in items and obj.group_id:
        from .work_groups import fits
        rows = Membership.objects.filter(group_id=obj.group_id, person__active=True, person__user__is_active=True).exclude(person_id=obj.assignee_id).select_related('person__user').order_by('person__profile__full_name')
        out += [(f'ASSIGNEE:{m.person_id}', f'담당자: {obj.assignee.display_name if obj.assignee_id else "없음"} → {m.person.display_name}') for m in rows if fits(key, obj.group, m.person)]
    return out


def waiting_correction(key, obj): return RecordCorrection.objects.filter(organization_id=obj.organization_id, object_key=key, object_id=obj.id, status='REVIEW').select_related('requested_by').first()


def correction_data(p, key, obj):
    row = waiting_correction(key, obj)
    if not row: return dict(can_correct=_administrator(p) and bool(correction_choices(p, key, obj)))
    text = _correction_text(row)
    return dict(can_correct=False, correction=dict(id=str(row.id), text=text, reason=row.reason, requested_by=row.requested_by.display_name), can_decide_correction=_manages(p, key) and row.requested_by_id != p.id)


def _correction_text(row): return f"{ITEMS[row.item]}: {row.before['label']} → {row.after['label']}"


def request_correction(p, key, obj, data, request_id):
    s.check_fields(data, ['correction', 'reason', 'expected_version'], ['correction', 'reason', 'expected_version'])
    s.version(obj, data)
    if not _administrator(p): s.fail('FORBIDDEN', '교정은 시스템 관리자가 요청합니다.', 403)
    if waiting_correction(key, obj): s.fail('ALREADY_REQUESTED', '승인을 기다리는 교정이 있습니다.', 409)
    if data['correction'] not in dict(correction_choices(p, key, obj)): s.fail('INVALID_CORRECTION', '지금 교정할 수 있는 항목이 아닙니다.', 409)
    item, new = data['correction'].split(':', 1)
    if item == 'ASSIGNEE':
        before = dict(value=str(obj.assignee_id or ''), label=obj.assignee.display_name if obj.assignee_id else '없음')
        after = dict(value=new, label=Person.objects.get(id=new, organization=p.organization).display_name)
    else:
        name = (lambda v: KINDS[v]) if item == 'CLOSE_KIND' else (lambda v: _status_name(obj, key, v))
        before, after = dict(value=obj.status, label=name(obj.status)), dict(value=new, label=name(new))
    people = [x for x in _process_managers(p.organization, key in LIVE, key == 'PROBLEM') if x.id != p.id]
    if not people: s.fail('NO_APPROVER', '교정을 승인할 다른 업무 관리자가 없습니다.', 409)
    row = RecordCorrection.objects.create(organization=p.organization, object_key=key, object_id=obj.id, item=item, before=before, after=after, reason=s.text(data, 'reason', 4000), requested_by=p)
    s.record(p, obj, 'CORRECTION_REQUESTED', request_id, before, dict(after, item=item, reason=row.reason))
    from .process_marks import tell
    tell(key, obj, people, '교정 승인 요청', f'{_correction_text(row)}\n사유: {row.reason}')
    return dict(id=str(obj.id), version=obj.row_version, correction=str(row.id)), 200


def decide_correction(p, key, obj, data, request_id):
    s.check_fields(data, ['decision', 'reason', 'expected_version'], ['decision', 'expected_version'])
    s.version(obj, data)
    row = waiting_correction(key, obj)
    if not row: s.fail('INVALID_STATE', '승인을 기다리는 교정이 없습니다.', 409)
    if not _manages(p, key): s.fail('FORBIDDEN', '교정은 업무 관리자가 승인합니다.', 403)
    if row.requested_by_id == p.id: s.fail('SELF_APPROVAL', '교정을 요청한 사람은 직접 승인할 수 없습니다.', 403)
    if data['decision'] not in ('APPROVE', 'REJECT'): s.fail('INVALID_FIELD', '승인 또는 승인 반려를 선택하십시오.')
    row.decision_reason = s.text(data, 'reason', 4000, required=data['decision'] == 'REJECT') or ''
    row.decided_by, row.decided_at = p, timezone.now()
    from .process_marks import owner, tell
    text = _correction_text(row)
    if data['decision'] == 'REJECT':
        row.status = 'REJECTED'
        row.save()
        s.record(p, obj, 'CORRECTION_REJECTED', request_id, after={'item': row.item, 'reason': row.decision_reason})
        tell(key, obj, [row.requested_by], '교정 승인 반려', f'{text}\n사유: {row.decision_reason}')
        return dict(id=str(obj.id), version=obj.row_version), 200
    if row.item == 'ASSIGNEE': _correct_assignee(p, key, obj, row)
    else: _correct_status(p, key, obj, row, request_id)
    row.status = 'APPROVED'
    row.save()
    s.record(p, obj, 'CORRECTION_APPLIED', request_id, row.before, dict(row.after, item=row.item, reason=row.reason, requested_by=row.requested_by.display_name))
    tell(key, obj, [owner(key, obj), row.requested_by, *([obj.assignee] if obj.assignee_id else [])], '관리자 교정', f'{text}\n사유: {row.reason}', skip=p.id)
    from .stages import refresh_people
    refresh_people(p, p.organization, key, obj.id)
    return dict(id=str(obj.id), version=obj.row_version), 200


def _correct_assignee(p, key, obj, row):
    from .work_groups import fits
    person = Person.objects.filter(organization=p.organization, id=row.after['value']).select_related('user').first()
    if str(obj.assignee_id or '') != row.before['value'] or not fits(key, obj.group, person): s.fail('CORRECTION_STALE', '교정을 요청한 뒤 담당이 바뀌었습니다. 반려하고 다시 요청하십시오.', 409)
    WorkAssignment.objects.create(organization=p.organization, object_key=key, object_id=obj.id, kind='PERSON', from_group_id=obj.group_id, to_group=obj.group, from_person_id=obj.assignee_id, to_person=person,
                                  reason=f'관리자 교정: {row.reason}', actor=p)
    obj.assignee = person
    s.bump(obj)


def _correct_status(p, key, obj, row, request_id):
    if obj.status != row.before['value']: s.fail('CORRECTION_STALE', '교정을 요청한 뒤 단계가 바뀌었습니다. 반려하고 다시 요청하십시오.', 409)
    from .itsm_flow import status_changed
    from .stage_actions import without_requirements
    old, new, why = obj.status, row.after['value'], f'{CORRECTED}: {row.reason}'
    with without_requirements():
        if key not in LIVE:
            from .change_control import move
            move(p, key, obj, new, request_id, why, 'CORRECTION_MOVED')
            return
        obj.status = new
        s.bump(obj)
        s.history(p, obj, old, why)
    if key == 'INCIDENT':
        from .sla import transition
        if old in DONE and new in LIVE['INCIDENT']: transition(obj, 'REOPEN', p)
        elif new == 'CANCELLED': transition(obj, 'CANCEL', p)
        elif new in DONE: transition(obj, 'RESOLVE', p)
    status_changed(p, key, obj)


# ---------------------------------------------------------------- screens and commands

def screen_data(p, key, obj):
    out = {**duplicate_data(p, key, obj), **correction_data(p, key, obj)}
    if key in LIVE:
        from .itsm_flow import group_manager
        out['can_extend_hold'] = can_extend(p, key, obj)
        times = cause_needed(obj)
        if times: out.update(rework_times=times, can_write_cause=group_manager(p, key, obj))
    return out


OPS = {'itsm_duplicate': close_duplicate, 'itsm_hold': extend_hold, 'itsm_rework': write_cause, 'itsm_correct': request_correction, 'itsm_correction': decide_correction}


def commands(key, base):
    """The buttons of these procedures on a process screen."""
    reason = dict(key='reason', label='사유 (필수)', type='textarea', required=True)
    out = [dict(key='itsm_correct', label='관리자 교정', title='관리자 교정', dialog=True, url=f'{base}/correct', version=True, when=lambda p, d: d.get('can_correct'),
                choices=lambda p, obj: {'corrections': [dict(value=v, label=n) for v, n in correction_choices(p, key, obj)]},
                note='잘못 누른 단계, 종료 구분, 담당을 바로잡습니다. 다른 업무 관리자가 승인해야 적용되고, 앞뒤 값과 사유가 이력에 남습니다.',
                fields=[dict(key='correction', label='교정할 내용', type='select', choices='corrections', required=True), reason]),
           dict(key='itsm_correction', label='교정 결정', title='관리자 교정 승인', dialog=True, url=f'{base}/correction', version=True, when=lambda p, d: d.get('can_decide_correction'),
                note=lambda p, d: f"{d['correction']['requested_by']}님의 요청 · {d['correction']['text']} · 사유: {d['correction']['reason']}",
                fields=[dict(key='decision', label='결정', type='select', required=True, options=[dict(value='APPROVE', label='승인'), dict(value='REJECT', label='승인 반려')]), dict(reason, label='의견 · 반려하면 필수', required=False)])]
    if key not in LIVE: return out
    return [dict(key='itsm_duplicate', label='중복으로 종료', title='중복으로 종료', dialog=True, url=f'{base}/duplicate', version=True, when=lambda p, d: d.get('can_close_duplicate'),
                 note='같은 내용의 건이 이미 있을 때 원래 건의 번호를 적고 끝냅니다. 원래 건이 끝나면 등록한 사람에게 결과를 알립니다. 만족도와 목표 준수율에는 넣지 않습니다.',
                 fields=[dict(key='original', label='원래 건 번호 (필수)', type='text', required=True), dict(reason, label='설명', required=False)]),
            dict(key='itsm_hold', label='보류 연장', title='보류 연장', dialog=True, url=f'{base}/hold', version=True, when=lambda p, d: d.get('can_extend_hold'),
                 note='재개 예정일을 바꿉니다. 보류 한도를 넘기는 연장은 그룹 매니저만 할 수 있습니다.', fields=[dict(key='resume_on', label='새 재개 예정일', type='date', required=True), reason]),
            dict(key='itsm_rework', label='재처리 원인', title='재처리 원인', dialog=True, url=f'{base}/rework', version=True, when=lambda p, d: d.get('can_write_cause'),
                 note=lambda p, d: f"{d['rework_times']}번째 재처리입니다. 원인을 적어야 다시 처리완료할 수 있습니다.", fields=[dict(key='cause', label='되풀이되는 원인 (필수)', type='textarea', required=True)]), *out]
