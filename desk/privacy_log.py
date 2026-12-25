"""Personal-data access log (개인정보 접속기록) console (L3, ADR-049).

Every PrivacyAccessEvent carries who (actor), when (created_at), from where (client_ip), whose data (subject) and
what was done (action). This module lists and exports them for the organization, summarises the review period
(heavy original-value viewing per person and day) and records that a reviewer checked the log, so the monthly
review required by Korean personal-information safety rules leaves evidence. Records are never deleted here:
only the confirmed 파기 of ADR-078 removes them, and the retention period in the audit policy is a floor for it.
"""
import csv
import io
import uuid
from datetime import datetime, time, timedelta

from django.db.models import Count, Q
from django.db.models.functions import TruncDate
from django.utils import timezone

from . import downloads, services as s
from .models import AuditEvent, PrivacyAccessEvent
from .permissions import require
from .security_policy import policy

PERMISSION = 'security.manage'
REVIEW_ACTION = 'PRIVACY_LOG_REVIEWED'
EXPORT_ACTION = 'ACCESS_LOG_EXPORT'
LABELS = {
    'VIEW_MASKED': '사용자 상세 조회(마스킹)', 'VIEW_REVEALED': '사용자 상세 원문 조회', 'LIST_MASKED': '사용자 목록 조회(마스킹)',
    'UPDATE': '개인정보 변경', 'ERASE': '개인정보 파기', 'CTI_LOOKUP': '발신 번호 조회', 'SELF_VIEW': '본인 정보 조회',
    EXPORT_ACTION: '접속기록 내려받기',
}
MAX_ROWS = 10000
PAGE = 200


def _day(text, default):
    if not text: return default
    try: return datetime.strptime(text[:10], '%Y-%m-%d').date()
    except ValueError: s.fail('INVALID_DATE', '날짜는 YYYY-MM-DD 형식으로 입력하십시오.')


def filters(actor, params):
    """Validated filter values: from/to dates (inclusive, default the last 30 days), actor/subject username, action."""
    today = timezone.localdate()
    start = _day(params.get('from'), today - timedelta(days=29))
    end = _day(params.get('to'), today)
    if start > end: s.fail('INVALID_DATE', '시작일은 종료일보다 늦을 수 없습니다.')
    if (end - start).days > 366: s.fail('INVALID_DATE', '한 번에 조회할 수 있는 기간은 1년입니다.')
    action = params.get('action', '')
    if action and action not in LABELS: s.fail('INVALID_ACTION', '수행 업무를 목록에서 고르십시오.')
    return {'from': start, 'to': end, 'user': (params.get('user') or '')[:150].strip(), 'subject': (params.get('subject') or '')[:150].strip(), 'action': action}


def period(f):
    """From the start of the first day to the end of the last."""
    tz = timezone.get_current_timezone()
    return timezone.make_aware(datetime.combine(f['from'], time.min), tz), timezone.make_aware(datetime.combine(f['to'] + timedelta(days=1), time.min), tz)


def query(actor, f):
    require(actor, PERMISSION)
    since, until = period(f)
    rows = PrivacyAccessEvent.objects.filter(organization=actor.organization, created_at__gte=since, created_at__lt=until)
    if f['user']: rows = rows.filter(actor__user__username__icontains=f['user'])
    if f['subject']: rows = rows.filter(subject__user__username__icontains=f['subject'])
    if f['action']: rows = rows.filter(action=f['action'])
    return rows.select_related('actor__user', 'subject__user').order_by('-created_at', '-id')


def row(event):
    return {'at': timezone.localtime(event.created_at).strftime('%Y-%m-%d %H:%M:%S'), 'actor': event.actor.user.username if event.actor.user_id else '',
            'client_ip': event.client_ip or '', 'subject': event.subject.user.username if event.subject.user_id else '',
            'action': event.action, 'action_label': LABELS.get(event.action, event.action), 'request_id': str(event.request_id)}


def review_summary(actor, f):
    """People whose original-value views in one day reach the policy threshold, plus totals per action."""
    rows = query(actor, f)
    threshold = policy(actor.organization, 'audit')['reveal_review_threshold']
    heavy = (rows.filter(action='VIEW_REVEALED').annotate(day=TruncDate('created_at')).values('actor__user__username', 'day')
             .annotate(n=Count('id'), subjects=Count('subject', distinct=True)).filter(n__gte=threshold).order_by('-n')[:50])
    totals = rows.order_by().values('action').annotate(n=Count('id')).order_by('-n')
    return {'threshold': threshold, 'heavy': list(heavy),
            'totals': [{'action': t['action'], 'label': LABELS.get(t['action'], t['action']), 'n': t['n']} for t in totals],
            'outside': rows.filter(client_ip__isnull=True).count()}


def export_csv(actor, f, request_id, request=None):
    """CSV bytes (UTF-8 with BOM for Excel); the export itself is recorded as an access event."""
    rows = query(actor, f)
    if rows.count() > MAX_ROWS: s.fail('TOO_MANY_ROWS', f'{MAX_ROWS:,}건을 넘습니다. 기간을 줄여 내려받으십시오.')
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(['일시', '처리자', '접속지(IP)', '정보주체', '수행업무', '업무코드', '추적ID'])
    for event in rows:
        r = row(event)
        writer.writerow([_cell(v) for v in (r['at'], r['actor'], r['client_ip'], r['subject'], r['action_label'], r['action'], r['request_id'])])
    PrivacyAccessEvent.objects.create(organization=actor.organization, actor=actor, subject=actor, action=EXPORT_ACTION, request_id=request_id)
    downloads.record(actor, 'PRIVACY_LOG', '개인정보 접속기록', len(rows), request)
    return ('\ufeff' + out.getvalue()).encode('utf-8')


def _cell(value):
    """Spreadsheet formula injection guard: a cell starting with = + - @ is read as text."""
    text = str(value)
    return "'" + text if text[:1] in ('=', '+', '-', '@', '\t', '\r') else text


def record_review(actor, f, note, request_id):
    require(actor, PERMISSION)
    note = (note or '').strip()
    if len(note) < 5: s.fail('NOTE_REQUIRED', '점검 의견을 5자 이상 적으십시오.')
    summary = review_summary(actor, f)
    return AuditEvent.objects.create(
        organization=actor.organization, actor=actor, action=REVIEW_ACTION, entity_type='PrivacyAccessLog', entity_id=actor.organization_id,
        after_data={'from': f['from'].isoformat(), 'to': f['to'].isoformat(), 'note': note[:1000], 'threshold': summary['threshold'],
                    'heavy': [{'user': h['actor__user__username'], 'day': h['day'].isoformat(), 'count': h['n']} for h in summary['heavy']],
                    'totals': {t['action']: t['n'] for t in summary['totals']}},
        request_id=request_id)


def reviews(actor):
    require(actor, PERMISSION)
    return AuditEvent.objects.filter(organization=actor.organization, action=REVIEW_ACTION).select_related('actor').order_by('-created_at')[:24]
