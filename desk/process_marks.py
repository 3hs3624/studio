"""Marks of the standard process (ADR-070): 반려됨, 보류 and 종료 구분 are shown on a stage, they are not stages.

- Return: only two kinds. 승인 반려 goes to the stage directly before the approval, 접수 반려 to 등록 (the person who
  registered the record). The record stays open; [다시 등록] runs the whole flow again under the same number.
- A record that came by transfer, or that an event registered by itself, has nobody to go back to: 접수 반려 is neither
  shown nor accepted. It is sent to another group or cancelled instead.
- Hold: a coded reason and a planned resume date. The workflow says for each reason whether the target clock stops
  (settings of the 보류 node). A public answer of the requester or the end of the linked change ends the hold.
"""
import uuid
from datetime import date

from django.db.models import Count
from django.utils import timezone

from . import services as s
from .models import IntakeMessage, Notification, ProcessLink, RecordHold, RecordReturn, Ticket

RETURNED = 'RETURNED'
HOLD_REASONS = {'REQUESTER': '요청자 답변', 'AGREED_TIME': '합의한 작업 시각', 'LINKED_CHANGE': '연결 변경',
                'VENDOR': '외부 업체', 'PARTS': '부품·자재', 'OTHER': '기타'}
STOPPING = ('REQUESTER', 'AGREED_TIME', 'LINKED_CHANGE')  # standard: these stop the clock, the others do not
CLOCK = {'STOP': '시계 멈춤', 'RUN': '시계 계속'}
HOLD_SETTINGS = {f'hold_{code.lower()}': 'STOP' if code in STOPPING else 'RUN' for code in HOLD_REASONS}
OWNER = {'INCIDENT': 'requested_by', 'SERVICE_REQUEST': 'requested_by', 'PROBLEM': 'created_by', 'CHANGE': 'requested_by'}


def owner(key, obj):
    """The person who registered the record and receives it back."""
    return getattr(obj, OWNER[key])


# ---------------------------------------------------------------- reading

def _rows(model, key, obj): return model.objects.filter(organization_id=obj.organization_id, object_key=key, object_id=obj.id)
def open_return(key, obj): return _rows(RecordReturn, key, obj).filter(ended_at__isnull=True).select_related('actor').first()
def open_hold(key, obj): return _rows(RecordHold, key, obj).filter(ended_at__isnull=True).select_related('actor').first()
def return_count(key, obj): return _rows(RecordReturn, key, obj).count()


def return_counts(organization, key, ids):
    rows = RecordReturn.objects.filter(organization=organization, object_key=key, object_id__in=ids).values('object_id').annotate(n=Count('id'))
    return {r['object_id']: r['n'] for r in rows}


def mark(key, obj):
    """The mark on the current stage: 반려됨, 보류 or ''. """
    if obj.status == RETURNED or open_return(key, obj): return '반려됨'
    return '보류' if obj.status == 'PENDING' else '재발 관찰' if key == 'PROBLEM' and obj.status == 'RESOLVED' else ''


def close_kind(key, obj):
    """종료 구분 of a finished record, '' while it is open."""
    if obj.status == 'CLOSED':
        if key == 'SERVICE_REQUEST':
            from .catalog import survey_data
            if (survey_data(obj) or {}).get('automatic'): return '미응답 종료'
        return '완료'
    if obj.status == 'CANCELLED' and isinstance(obj, Ticket):
        from .models import RecordDuplicate
        if RecordDuplicate.objects.filter(ticket=obj).exists(): return '중복'
    return {'CANCELLED': '취소', 'TRANSFERRED': '이관', 'REJECTED': '반려'}.get(obj.status, '')  # REJECTED: before ADR-070


def automatic_record(key, obj):
    """Registered by a monitoring event: there is no person who asked for it."""
    return key == 'INCIDENT' and IntakeMessage.objects.filter(ticket=obj, outcome='CREATED', channel__kind='EVENT').exists()


def transferred_in(key, obj):
    return ProcessLink.objects.filter(organization_id=obj.organization_id, target_key=key, target_id=obj.id).exists()


# ---------------------------------------------------------------- status changes

def moved(key, obj, old):
    """Every status change ends the mark of the stage it leaves."""
    now = timezone.now()
    _rows(RecordReturn, key, obj).filter(ended_at__isnull=True, to_status=old).update(ended_at=now)
    if old == 'PENDING': _rows(RecordHold, key, obj).filter(ended_at__isnull=True).update(ended_at=now)
    if old in ('PENDING', RETURNED) and isinstance(obj, Ticket):
        from .timeliness import clock_resumed
        clock_resumed(obj)


def stopped_tickets(organization):
    """Ids of the tickets whose target clock stands still now."""
    found = dict(organization=organization, object_key__in=['INCIDENT', 'SERVICE_REQUEST'], ended_at__isnull=True)
    return {*RecordHold.objects.filter(stops_clock=True, **found).values_list('object_id', flat=True),
            *RecordReturn.objects.filter(to_status=RETURNED, **found).values_list('object_id', flat=True)}


def record_return(p, key, obj, kind, source, reason):
    """After the status went back: who sent it back, from where and why."""
    return RecordReturn.objects.create(organization_id=obj.organization_id, object_key=key, object_id=obj.id, kind=kind, from_status=source,
                                       to_status=obj.status, reason=reason, actor=p)


# ---------------------------------------------------------------- 접수 반려 · 다시 등록

def can_return(p, key, obj):
    from .itsm_flow import can_receive
    return can_receive(p, key, obj) and not transferred_in(key, obj) and not automatic_record(key, obj)


def check_return(key, obj):
    if transferred_in(key, obj):
        s.fail('RETURN_NOT_ALLOWED', '이관으로 들어온 건은 접수 반려할 수 없습니다. [담당자 이관]으로 다른 작업그룹에 보내거나 취소하십시오.', 409)
    if automatic_record(key, obj):
        s.fail('RETURN_NOT_ALLOWED', '이벤트로 자동 등록된 건은 돌려보낼 요청자가 없습니다. 취소로 처리하십시오.', 409)


def can_resubmit(p, key, obj):
    return obj.status == RETURNED and owner(key, obj).id == p.id


def resubmitted_status(key, obj):
    """Where a returned record goes: the first stage of its flow. A ticket that a group already had goes back to it."""
    if key == 'INCIDENT':
        last = _rows(RecordReturn, key, obj).order_by('-created_at').first()
        return last.from_status if last and last.from_status in ('NEW', 'ASSIGNED') else 'NEW' if obj.group.triage else 'ASSIGNED'
    return {'PROBLEM': 'NEW', 'CHANGE': 'DRAFT'}[key]


def data(key, obj):
    """What the business serializers add for the screens."""
    out = dict(mark=mark(key, obj), close_kind=close_kind(key, obj))
    found = open_return(key, obj)
    if found: out['returned'] = dict(kind=found.kind, reason=found.reason, actor=found.actor.display_name, at=found.created_at.isoformat())
    held = open_hold(key, obj) if obj.status == 'PENDING' else None
    if held: out['hold'] = dict(reason=held.reason_code, label=HOLD_REASONS[held.reason_code], resume_on=held.resume_on.isoformat(), stops_clock=held.stops_clock)
    return out


def after(p, key, obj, action, old, reason):
    """Follow-up of the commands of the marks: the record of the return and who has to know."""
    if action == 'RETURN':
        record_return(p, key, obj, 'RECEIVE', old, reason)
        tell(key, obj, [owner(key, obj)], '접수 반려', f'{p.display_name}님이 돌려보냈습니다. 내용을 고쳐 다시 등록하거나 취소하십시오.\n사유: {reason}', skip=p.id)
    elif action == 'CANCEL':
        tell(key, obj, [owner(key, obj), *([obj.assignee] if obj.assignee_id else [])], '취소', f'{p.display_name}님이 취소했습니다.\n사유: {reason}', skip=p.id)
    elif action == 'RESUBMIT':
        from .service_desk import notify_assigned
        if obj.status != 'PENDING_APPROVAL': notify_assigned(obj, obj.group, obj.assignee, f'{p.display_name}님이 다시 등록하여', skip=p.id)
    elif action == 'WAIT':
        held = open_hold(key, obj)
        tell(key, obj, [owner(key, obj)], '보류', f'사유: {HOLD_REASONS[held.reason_code]}\n재개 예정일: {held.resume_on.isoformat()}'
             + ('\n댓글로 답변하시면 처리가 다시 시작됩니다.' if held.reason_code == 'REQUESTER' else ''), skip=p.id)
    elif action == 'RESUME':
        tell(key, obj, [owner(key, obj)], '보류 해제', '처리를 다시 시작했습니다.', skip=p.id)


def answered(p, ticket, visibility):
    """A public comment of the requester is the answer a hold waited for."""
    if visibility == 'PUBLIC' and p.id == ticket.requested_by_id: resume(p, ticket, ['REQUESTER'], '요청자 답변으로 보류 해제')


def keep_corrected(key, obj, **before):
    """What the corrected registration replaces stays with the return that asked for it."""
    found = open_return(key, obj)
    if found:
        found.replaced = {**found.replaced, **before}
        found.save(update_fields=['replaced'])


def edit_registration(key, obj, data):
    """[다시 등록] corrects what was registered."""
    before = {name: getattr(obj, name) for name in ('title', 'description') if name in data and data[name] != getattr(obj, name)}
    if before: keep_corrected(key, obj, **before)
    for name, size in (('title', 200), ('description', 10000)):
        if name in data: setattr(obj, name, s.text(data, name, size))


def restart_flow(p, key, obj):
    """The workflow of the earlier registration ended with the return: the record starts a new one."""
    from .objects import created
    return created(p, key, obj)


# ---------------------------------------------------------------- 보류

def hold(p, key, obj, data):
    """Records the hold from the input of the [보류] dialog; returns its row."""
    code, raw = data.get('hold_reason'), data.get('resume_on')
    if code not in HOLD_REASONS: s.fail('HOLD_REASON_REQUIRED', '보류 사유를 선택하십시오.')
    try: resume_on = date.fromisoformat(raw)
    except (TypeError, ValueError): s.fail('RESUME_DATE_REQUIRED', '재개 예정일을 입력하십시오.')
    if resume_on < timezone.localdate(): s.fail('RESUME_DATE_REQUIRED', '재개 예정일은 오늘 이후여야 합니다.')
    from .stage_actions import profile
    stops = profile(obj, key).get(f'hold_{code.lower()}') == 'STOP'
    from .record_rules import check_length
    check_length(p, key, obj, resume_on, stops, data.get('reason'))
    return RecordHold.objects.create(organization_id=obj.organization_id, object_key=key, object_id=obj.id, reason_code=code,
                                     note=s.text(data, 'reason', 2000, required=code == 'OTHER'), resume_on=resume_on, stops_clock=stops, actor=p)


def hold_text(row):
    return f'{HOLD_REASONS[row.reason_code]} · 재개 예정 {row.resume_on.isoformat()} · {CLOCK["STOP" if row.stops_clock else "RUN"]}' + (f' · {row.note}' if row.note else '')


def resume(p, ticket, reasons, why):
    """Ends a hold that waited for one of `reasons`; nothing happens otherwise."""
    if ticket.status != 'PENDING': return False
    key = 'INCIDENT' if ticket.type == 'INCIDENT' else 'SERVICE_REQUEST'
    row = open_hold(key, ticket)
    if not row or row.reason_code not in reasons: return False
    ticket.status = 'IN_PROGRESS'
    if key == 'INCIDENT':
        ticket.incident.pending_reason = ''
        ticket.incident.save(update_fields=['pending_reason'])
    s.bump(ticket)
    s.history(p, ticket, 'PENDING', why)
    s.record(p, ticket, f'{key}_HOLD_ENDED', uuid.uuid4(), {'status': 'PENDING'}, {'status': 'IN_PROGRESS', 'reason': why, 'automatic': True})
    from .sla import transition
    transition(ticket, 'RESUME', p)
    tell(key, ticket, [ticket.assignee] if ticket.assignee_id else [], '보류 해제', why, skip=p.id)
    return True


def stopped_time(ticket, calendar, until=None, since=None):
    """Microseconds in which the target clock of a ticket stood still: holds whose reason stops it and returns."""
    from .business_time import business_microseconds
    key = 'INCIDENT' if ticket.type == 'INCIDENT' else 'SERVICE_REQUEST'
    rows = [*_rows(RecordHold, key, ticket).filter(stops_clock=True), *_rows(RecordReturn, key, ticket).filter(to_status=RETURNED)]
    total = 0
    for row in rows:
        end = row.ended_at or until
        begin = max(row.created_at, since) if since else row.created_at  # what came before the clock started does not count
        if not end or end <= begin: continue
        total += business_microseconds(begin, end, calendar) if calendar else int((end - begin).total_seconds() * 1_000_000)
    return total


# ---------------------------------------------------------------- notices

def inform(obj, people, what, body, link):
    """An app notice about something that is no record of a process, such as a list or a round of checks."""
    from . import tenancy
    for person in {x.id: x for x in tenancy.handlers(people, obj) if x.active}.values():
        Notification.objects.create(organization_id=obj.organization_id, recipient=person, kind='RECORD_NOTICE', subject=f'[{what}]'[:200], body=body, link=link,
                                    object_key='SYSTEM', object_id=obj.id, dispatch_key=uuid.uuid4().hex)


def tell(key, obj, people, what, body, skip=None, dispatch=None):
    """An app notice about the record; the requester gets the link of the portal."""
    from .contacts import shown
    from .itsm_flow import url
    asked = getattr(obj, 'requested_by_id', None)
    if key == 'INCIDENT':
        from .secret_incidents import audience
        people = audience(obj, people)
    from . import tenancy
    for person in {x.id: x for x in tenancy.handlers(people, obj) if x.id != skip and x.active}.values():
        link = f'/portal/incidents/{obj.id}' if key == 'INCIDENT' and person.id == asked else url(key, obj.id)
        name = getattr(obj, 'title', None) or getattr(obj, 'name', '')
        subject, words = shown(person, obj, [f'[{what}] {getattr(obj, "number", None) or getattr(obj, "asset_no", "")} {name}'[:200], body])
        Notification.objects.create(organization_id=obj.organization_id, recipient=person, ticket=obj if isinstance(obj, Ticket) else None, kind='RECORD_NOTICE',
                                    subject=subject[:200], body=words, link=link, object_key=key, object_id=obj.id,
                                    dispatch_key=(dispatch or uuid.uuid4().hex)[:40])
