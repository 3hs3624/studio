"""Indicators of the process standard (K-01 ~ K-12, ADR-077), calculated from the records.

They stand next to the built-in indicators of slm.METRICS, so a contract that uses one of those keeps its meaning. Every
function answers (numerator, denominator, value) for the records of [lo, hi); without a record the value is None: 대상
없음, which does not count in the score. Values have one decimal. Only server times of the status changes are used.
"""
from decimal import Decimal, ROUND_HALF_UP

from django.db.models import F, Min, Max, Q

from .business_time import business_microseconds
from .models import (ChangeHistory, ChangeRequest, CICheck, ObjectExtension, Problem, RecordHold, RecordReturn, RequestSurvey, SLAInstance, StatusHistory, Ticket,
                     TimelinessTarget)

TENTH, HUNDRED, HOUR_US = Decimal('0.1'), Decimal('100'), 3_600_000_000
DROPPED, MOVED = ('CANCELLED', 'REJECTED'), ('CANCELLED', 'REJECTED', 'TRANSFERRED')  # a duplicate ends as cancelled
DONE = ('FULFILLED', 'RESOLVED', 'CLOSED')


def _ratio(met, total):
    return Decimal(met), Decimal(total), (Decimal(met) * HUNDRED / Decimal(total)).quantize(TENTH, ROUND_HALF_UP) if total else None


def _average(amount, count):
    amount = Decimal(str(amount))
    return amount.quantize(Decimal('0.01'), ROUND_HALF_UP), Decimal(count), (amount / count).quantize(TENTH, ROUND_HALF_UP) if count else None


def _in(name, lo, hi): return {f'{name}__gte': lo, f'{name}__lt': hi}


def _of_group(qs, group, path='ticket__group'): return qs.filter(**{path: group}) if group else qs


# ---------------------------------------------------------------- requests and incidents

def _request_responses(org, lo, hi, group):
    """(within the target, received) of the requests whose [접수] falls into the period; none without a target."""
    from .policies import value
    rows = Ticket.objects.filter(organization=org, type='SERVICE_REQUEST').exclude(status__in=DROPPED)
    rows = _of_group(rows, group, 'group').annotate(received=Min('statushistory__created_at', filter=Q(statushistory__to_status='IN_PROGRESS'))).filter(**_in('received', lo, hi))
    returned = set(RecordReturn.objects.filter(organization=org, object_key='SERVICE_REQUEST').values_list('object_id', flat=True))
    met = total = 0
    for t in rows.select_related('timelinesstarget', 'organization'):
        minutes, target = value(t, 'request.response', 'minutes'), getattr(t, 'timelinesstarget', None)
        if not minutes: continue
        total += 1
        met += _response_time(t, target, returned) <= minutes * 60_000_000
    return met, total


def _response_time(t, target, returned):
    """Working time between the start of the receiving stage and [접수]; the time with the requester does not count."""
    from .process_marks import stopped_time
    since, calendar = (target.stage_at if target else None) or t.created_at, target.snapshot.get('calendar') if target else None
    if t.received <= since: return 0
    spent = business_microseconds(since, t.received, calendar) if calendar else int((t.received - since).total_seconds() * 1_000_000)
    return spent - (stopped_time(t, calendar, until=t.received, since=since) if t.id in returned else 0)


def response(org, lo, hi, group):
    rows = _of_group(SLAInstance.objects.filter(organization=org, **_in('response_completed_at', lo, hi)), group).exclude(ticket__status__in=DROPPED)
    met, total = _request_responses(org, lo, hi, group)
    return _ratio(met + rows.filter(response_completed_at__lte=F('response_due_at')).count(), total + rows.count())


def resolution(org, lo, hi, group):
    incidents = _of_group(SLAInstance.objects.filter(organization=org, **_in('resolved_at', lo, hi)), group).exclude(ticket__status__in=MOVED)
    requests = _of_group(TimelinessTarget.objects.filter(organization=org, ticket__type='SERVICE_REQUEST', due_at__isnull=False, **_in('completed_at', lo, hi)), group).exclude(ticket__status__in=MOVED)
    met = incidents.filter(resolved_at__lte=F('resolution_due_at')).count() + requests.filter(completed_at__lte=F('due_at')).count()
    return _ratio(met, incidents.count() + requests.count())


def recovery(org, lo, hi, group):
    rows = _of_group(SLAInstance.objects.filter(organization=org, **_in('resolved_at', lo, hi)), group).exclude(ticket__status__in=MOVED)
    spent = list(rows.values_list('resolution_elapsed_us', flat=True))
    return _average(Decimal(sum(spent)) / HOUR_US, len(spent))


def rework(org, lo, hi, group):
    rows = _of_group(Ticket.objects.filter(organization=org).exclude(status__in=MOVED), group, 'group')
    done = set(rows.annotate(first=Min('statushistory__created_at', filter=Q(statushistory__to_status__in=DONE))).filter(**_in('first', lo, hi)).values_list('id', flat=True))
    again = set(StatusHistory.objects.filter(organization=org, from_status__in=DONE, to_status='IN_PROGRESS').values_list('ticket_id', flat=True))
    return _ratio(len(done & again), len(done))


def _ended(org, lo, hi, group):
    """Service requests whose last end falls into the period."""
    rows = _of_group(Ticket.objects.filter(organization=org, type='SERVICE_REQUEST', status='CLOSED'), group, 'group')
    return rows.annotate(ended=Max('statushistory__created_at', filter=Q(statushistory__to_status='CLOSED'))).filter(**_in('ended', lo, hi))


def _ratings(org, lo, hi, group):
    ended = _ended(org, lo, hi, group).values_list('id', flat=True)
    return list(RequestSurvey.objects.filter(ticket_id__in=list(ended), rating__isnull=False).values_list('rating', flat=True)), len(ended)


def satisfaction(org, lo, hi, group):
    ratings, _ = _ratings(org, lo, hi, group)
    return _average(sum(ratings), len(ratings))


def answered(org, lo, hi, group):
    """The note next to the satisfaction: how many of the requests that ended were rated."""
    ratings, ended = _ratings(org, lo, hi, group)
    return f'응답률 {_ratio(len(ratings), ended)[2]}% ({len(ratings)} / {ended})' if ended else ''


def unanswered(org, lo, hi, group):
    ended = list(_ended(org, lo, hi, group).values_list('id', flat=True))
    return _ratio(RequestSurvey.objects.filter(ticket_id__in=ended, automatic=True).count(), len(ended))


def held(org, lo, hi, group):
    done = {t.ticket_id: t for t in _of_group(TimelinessTarget.objects.filter(organization=org, **_in('completed_at', lo, hi)), group)}
    spent, records = 0, set()
    for row in RecordHold.objects.filter(organization=org, object_key__in=['INCIDENT', 'SERVICE_REQUEST'], object_id__in=list(done), stops_clock=True, ended_at__isnull=False):
        calendar = _calendar(done[row.object_id])
        spent += business_microseconds(row.created_at, row.ended_at, calendar) if calendar else int((row.ended_at - row.created_at).total_seconds() * 1_000_000)
        records.add(row.object_id)
    return _average(Decimal(spent) / HOUR_US, len(records))


def _calendar(target):
    """The hours the target clock of the record runs in: an incident has its own clock."""
    clock = SLAInstance.objects.filter(ticket_id=target.ticket_id).values_list('snapshot', flat=True).first()
    return (clock or target.snapshot).get('calendar')


# ---------------------------------------------------------------- changes, problems and CIs

def _changes(org, group): return _of_group(ChangeRequest.objects.filter(organization=org), group, 'group').exclude(status='CANCELLED')


def change_success(org, lo, hi, group):
    rows = _changes(org, group).filter(**_in('first_completed_at', lo, hi))
    return _ratio(rows.filter(outcome='SUCCESSFUL', backout_performed=False).count(), rows.count())


def change_emergency(org, lo, hi, group):
    received = ChangeHistory.objects.filter(organization=org, object_key='CHANGE', from_status='DRAFT', to_status='ASSESSMENT').values('object_id').annotate(first=Min('created_at')).filter(**_in('first', lo, hi))
    rows = _changes(org, group).filter(id__in=[r['object_id'] for r in received])
    return _ratio(rows.filter(type='EMERGENCY').count(), rows.count())


def post_approval(org, lo, hi, group):
    """An emergency change whose approval afterwards has no deadline is not measured."""
    rows = list(_of_group(ChangeRequest.objects.filter(organization=org), group, 'group').filter(type='EMERGENCY', post_due_at__isnull=False, **_in('first_completed_at', lo, hi)))
    ends = {r['object_id']: r['last'] for r in ChangeHistory.objects.filter(organization=org, object_key='CHANGE', object_id__in=[c.id for c in rows], from_status='POST_APPROVAL', to_status__in=['REVIEW', 'CLOSED'])
            .values('object_id').annotate(last=Max('created_at'))}
    return _ratio(sum(c.id in ends and ends[c.id] <= c.post_due_at for c in rows), len(rows))


def problem_target(org, lo, hi, group):
    """Problems with a target date that were solved in the period."""
    from django.utils import timezone
    solved = {r['object_id']: r['last'] for r in ChangeHistory.objects.filter(organization=org, object_key='PROBLEM', from_status='KNOWN_ERROR', to_status__in=['RESOLVED', 'CLOSING', 'CLOSED'])
              .values('object_id').annotate(last=Max('created_at')).filter(**_in('last', lo, hi))}
    rows = _of_group(Problem.objects.filter(organization=org, id__in=list(solved)), group, 'group').exclude(status='CANCELLED').exclude(resolution_kind='RISK_ACCEPTED')
    dates = dict(ObjectExtension.objects.filter(organization=org, object_key='PROBLEM', object_id__in=[p.id for p in rows]).values_list('object_id', 'values'))
    due = {p.id: dates[p.id]['target_date'] for p in rows if dates.get(p.id, {}).get('target_date')}
    return _ratio(sum(timezone.localdate(solved[i]).isoformat() <= day for i, day in due.items()), len(due))


def ci_accuracy(org, lo, hi, group):
    rows = _of_group(CICheck.objects.filter(organization=org, **_in('created_at', lo, hi)), group, 'ci__owner_group').exclude(result='FAILED')
    return _ratio(rows.filter(result='SAME').count(), rows.count())


# metric -> (label, unit, direction, calculation, formula)
STANDARD = {
    'K-01': ('응답 준수율', '%', 'HIGHER', response, '응답 목표 안에 접수한 건 ÷ 기간에 접수한 요청과 장애 × 100 (중복·취소 제외)'),
    'K-02': ('처리 준수율', '%', 'HIGHER', resolution, '처리 목표 안에 처리완료한 건 ÷ 기간에 처리완료한 건 × 100 (마지막 처리완료 기준, 중복·취소·이관 제외)'),
    'K-03': ('평균 복구 시간', '시간', 'LOWER', recovery, '복구 시계로 잰 시간의 합 ÷ 기간에 처리완료한 장애 건수 (업무 달력 적용, 중복·취소·이관 제외)'),
    'K-04': ('재처리율', '%', 'LOWER', rework, '재처리 요청을 받은 건 ÷ 기간에 처음 처리완료한 요청과 장애 × 100 (중복·취소·이관 제외)'),
    'K-05': ('만족도', '점', 'HIGHER', satisfaction, '만족도 점수의 합 ÷ 만족도를 입력한 요청 건수 (미응답 종료 제외, 응답률 따로 표시)'),
    'K-06': ('미응답 종료율', '%', 'LOWER', unanswered, '미응답 종료한 요청 ÷ 기간에 끝난 요청 × 100 (중복·취소·이관 제외)'),
    'K-07': ('변경 성공률', '%', 'HIGHER', change_success, '결과가 성공이고 복구하지 않은 변경 ÷ 기간에 처음 처리완료한 변경 × 100 (취소 제외)'),
    'K-08': ('긴급 변경 비율', '%', 'LOWER', change_emergency, '긴급 변경 ÷ 기간에 접수한 변경 × 100 (취소 제외)'),
    'K-09': ('사후 결재 기한 준수율', '%', 'HIGHER', post_approval, '기한 안에 사후 결재가 끝난 긴급 변경 ÷ 기간에 처리완료한 긴급 변경 × 100'),
    'K-10': ('문제 목표일 준수율', '%', 'HIGHER', problem_target, '목표일 안에 조치완료한 문제 ÷ 기간에 조치완료한 문제 × 100 (취소·위험 수용 제외)'),
    'K-11': ('평균 보류 시간', '시간', 'LOWER', held, '시계가 멈춘 보류 시간의 합 ÷ 기간에 처리완료한 건 가운데 보류가 있었던 건수 (업무 달력 적용)'),
    'K-12': ('구성 정보 정확도', '%', 'HIGHER', ci_accuracy, '차이가 없던 구성항목 ÷ 기간에 확인한 구성항목 × 100 (수집 실패 제외)'),
}
NOTES = {'K-05': answered}  # what is shown next to a result
