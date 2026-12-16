"""Integration operations console (ADR-033).

One read-only view over every outbound and inbound connection an organization runs: notification channels,
API · data integrations, intake channels, the groupware bridge, deployment pipelines, discovery collectors,
SSO providers and the local outbox. For each connection it shows the latest success and failure, failures in the
last 24 hours and work still waiting, and derives one state (OK, WARN, FAIL, IDLE, OFF).

Retry from this console is limited to work that is safe to send again:
- notification deliveries in FAILED (the dispatcher re-checks the recipient's access before sending),
- groupware approvals in FAILED whose approval is still pending (the document carries its studio id as `ref`,
  so a groupware that already received it can recognise the duplicate),
- outbox events that used up their attempts.
API · data integration jobs keep their own retry rules (the API console checks write idempotency), and
pipeline runs are never resent from here because a resend may deploy twice; both are shown with a link only.
Every retry needs a reason and is audited.
"""
from datetime import timedelta

from django.db import transaction
from django.db.models import Count, Max, Min, Q
from django.utils import timezone

from . import services as s
from .models import (DiscoveryCollector, ExternalIdentity, GroupwareApproval, GroupwareConnector, IdentityProvider,
                     IntakeChannel, IntakeMessage, IntegrationDefinition, IntegrationJob, NotificationChannel,
                     NotificationDelivery, OutboxEvent, PipelineConnector, PipelineRun, SecurityEvent)
from .permissions import require as require_permission

KINDS = {'NOTIFICATION': '알림 채널', 'API': 'API · 데이터 연계', 'INTAKE': '메일·이벤트 접수', 'GROUPWARE': '그룹웨어 결재',
         'PIPELINE': '배포 파이프라인', 'DISCOVERY': 'CI 자동 수집', 'SSO': 'SSO', 'OUTBOX': '내부 이벤트 큐'}
STATES = {'OK': '정상', 'WARN': '주의', 'FAIL': '장애', 'IDLE': '기록 없음', 'OFF': '사용 안 함'}
RETRYABLE = ('NOTIFICATION', 'GROUPWARE', 'OUTBOX')
STALE_PENDING = timedelta(minutes=15)
WINDOW = timedelta(hours=24)
FAILURE_DAYS = 7
OUTBOX_MAX_ATTEMPTS = 5  # desk.outbox stops after five attempts


def require(p):
    require_permission(p, 'integration.manage')


def _state(active, last_success, last_failure, failed, oldest_pending, now, warn=''):
    if not active: return 'OFF'
    if failed and (not last_success or (last_failure and last_failure > last_success)): return 'FAIL'
    if failed or warn or (oldest_pending and now - oldest_pending > STALE_PENDING): return 'WARN'
    if not last_success and not last_failure and not oldest_pending: return 'IDLE'
    return 'OK'


def _row(kind, name, code, active, last_success, last_failure, failed, pending, oldest_pending, link, now, warn=''):
    state = _state(active, last_success, last_failure, failed, oldest_pending, now, warn)
    return dict(kind=kind, kind_label=KINDS[kind], name=name, code=code, active=active, state=state, state_label=STATES[state],
                last_success=last_success, last_failure=last_failure, failed_24h=failed, pending=pending,
                oldest_pending=oldest_pending, note=warn, link=link)


def overview(p):
    """All connections of the actor's organization with their derived state, worst first."""
    require(p)
    org, now = p.organization, timezone.now()
    since = now - WINDOW
    rows = []
    for c in NotificationChannel.objects.filter(organization=org).order_by('name'):
        d = NotificationDelivery.objects.filter(channel=c).aggregate(
            ok=Max('sent_at'), bad=Max('created_at', filter=Q(status='FAILED')),
            failed=Count('id', filter=Q(status='FAILED', created_at__gte=since)),
            pending=Count('id', filter=Q(status='PENDING')), oldest=Min('created_at', filter=Q(status='PENDING')))
        rows.append(_row('NOTIFICATION', c.name, c.kind, c.active, d['ok'], d['bad'], d['failed'], d['pending'], d['oldest'],
                         f'/console/notification-channels/{c.id}', now))
    for c in IntegrationDefinition.objects.filter(organization=org).order_by('code'):
        jobs = IntegrationJob.objects.filter(version__definition=c)
        bad = Q(status__in=['FAILED', 'MAPPING_FAILED', 'UNKNOWN'])
        # completed_at is set when a job ends in FAILED, MAPPING_FAILED or UNKNOWN; a retried job keeps its old created_at.
        d = jobs.aggregate(ok=Max('completed_at', filter=Q(status='SUCCESS')), bad=Max('completed_at', filter=bad),
                           failed=Count('id', filter=bad & Q(completed_at__gte=since)),
                           pending=Count('id', filter=Q(status__in=['QUEUED', 'RUNNING'])),
                           oldest=Min('created_at', filter=Q(status__in=['QUEUED', 'RUNNING'])))
        warn = '' if c.published_id else '게시 버전 없음'
        rows.append(_row('API', c.name, c.code, c.active, d['ok'], d['bad'], d['failed'], d['pending'], d['oldest'],
                         f'/console/integrations/{c.id}', now, warn))
    for c in IntakeChannel.objects.filter(organization=org).order_by('code'):
        d = IntakeMessage.objects.filter(channel=c).aggregate(
            ok=Max('created_at', filter=~Q(outcome='REJECTED')), bad=Max('created_at', filter=Q(outcome='REJECTED')),
            failed=Count('id', filter=Q(outcome='REJECTED', created_at__gte=since)))
        warn = '' if c.issued else '수신 토큰 미발급'
        rows.append(_row('INTAKE', c.name, c.code, c.active, d['ok'], d['bad'], d['failed'], 0, None, '/work/incidents', now, warn))
    gw = GroupwareConnector.objects.filter(organization=org).first()
    if gw:
        d = GroupwareApproval.objects.filter(organization=org).aggregate(
            ok=Max('updated_at', filter=Q(status__in=['SENT', 'DECIDED'])), bad=Max('updated_at', filter=Q(status='FAILED')),
            failed=Count('id', filter=Q(status='FAILED', updated_at__gte=since)),
            pending=Count('id', filter=Q(status='QUEUED')), oldest=Min('created_at', filter=Q(status='QUEUED')))
        rows.append(_row('GROUPWARE', '그룹웨어', '', gw.active, d['ok'], d['bad'], d['failed'], d['pending'], d['oldest'],
                         '/console/integrations', now))
    for c in PipelineConnector.objects.filter(organization=org).order_by('code'):
        bad = Q(status__in=['ERROR', 'UNKNOWN'])
        d = PipelineRun.objects.filter(connector=c).aggregate(
            ok=Max('updated_at', filter=Q(status__in=['TRIGGERED', 'RUNNING', 'SUCCESS', 'FAILURE', 'CANCELLED'])),
            bad=Max('updated_at', filter=bad), failed=Count('id', filter=bad & Q(updated_at__gte=since)),
            pending=Count('id', filter=Q(status='QUEUED')), oldest=Min('created_at', filter=Q(status='QUEUED')))
        rows.append(_row('PIPELINE', c.name, c.code, c.active, d['ok'], d['bad'], d['failed'], d['pending'], d['oldest'],
                         '/console/integrations', now))
    for c in DiscoveryCollector.objects.filter(organization=org).select_related('last_run').order_by('code'):
        run = c.last_run
        ok = run.created_at if run and not run.errors else None
        bad = run.created_at if run and run.errors else None
        failed = 1 if bad and bad >= since else 0
        warn = '' if c.issued else '수신 토큰 미발급'
        rows.append(_row('DISCOVERY', c.name, c.code, c.active, ok, bad, failed, 0, None, '/work/cmdb', now, warn))
    providers = list(IdentityProvider.objects.filter(organization=org).order_by('name'))
    if providers:
        # SSO_FAILED is written by the callback after the login transaction rolled back, with the provider's organization.
        denied = SecurityEvent.objects.filter(organization=org, action='SSO_FAILED')
        d = denied.aggregate(bad=Max('created_at'), failed=Count('id', filter=Q(created_at__gte=since)))
        for c in providers:
            ok = ExternalIdentity.objects.filter(provider=c).aggregate(x=Max('last_login_at'))['x']
            # Failures are recorded per organization, not per provider: every provider shows the organization's count.
            rows.append(_row('SSO', c.name, c.slug, c.active, ok, d['bad'], d['failed'], 0, None, '/console/sso', now))
    exhausted = Q(processed_at__isnull=True, attempts__gte=OUTBOX_MAX_ATTEMPTS)
    waiting = Q(processed_at__isnull=True, attempts__lt=OUTBOX_MAX_ATTEMPTS)
    d = OutboxEvent.objects.filter(organization=org).aggregate(
        ok=Max('processed_at'), bad=Max('created_at', filter=exhausted), failed=Count('id', filter=exhausted & Q(created_at__gte=since)),
        pending=Count('id', filter=waiting), oldest=Min('created_at', filter=waiting))
    rows.append(_row('OUTBOX', '내부 이벤트 큐', '', True, d['ok'], d['bad'], d['failed'], d['pending'], d['oldest'], '', now))
    order = {'FAIL': 0, 'WARN': 1, 'OK': 2, 'IDLE': 3, 'OFF': 4}
    rows.sort(key=lambda r: order[r['state']])
    return rows


def summary(rows):
    return {k: sum(1 for r in rows if r['state'] == k) for k in STATES}


def failures(p, limit=100):
    """Recent failed work items, newest first. retry=True only where this console may resend."""
    require(p)
    org = p.organization
    since = timezone.now() - timedelta(days=FAILURE_DAYS)
    out = []
    for d in NotificationDelivery.objects.filter(organization=org, status='FAILED', created_at__gte=since).select_related('channel', 'notification').order_by('-created_at')[:limit]:
        out.append(dict(kind='NOTIFICATION', id=str(d.id), target=d.channel.name, subject=d.notification.kind, error=d.last_error,
                        attempts=d.attempts, at=d.created_at, retry=True, link=f'/console/notification-channels/{d.channel_id}'))
    for a in GroupwareApproval.objects.filter(organization=org, status='FAILED', updated_at__gte=since).select_related('ticket', 'change').order_by('-updated_at')[:limit]:
        number = a.ticket.number if a.ticket_id else a.change.number
        out.append(dict(kind='GROUPWARE', id=str(a.id), target='그룹웨어', subject=f'{number} {a.round}차', error=a.last_error,
                        attempts=a.attempts, at=a.updated_at, retry=True, link='/console/integrations'))
    for e in OutboxEvent.objects.filter(organization=org, processed_at__isnull=True, attempts__gte=OUTBOX_MAX_ATTEMPTS, created_at__gte=since).order_by('-created_at')[:limit]:
        out.append(dict(kind='OUTBOX', id=str(e.id), target='내부 이벤트 큐', subject=e.event_type, error=e.last_error,
                        attempts=e.attempts, at=e.created_at, retry=True, link=''))
    for j in IntegrationJob.objects.filter(organization=org, status__in=['FAILED', 'MAPPING_FAILED', 'UNKNOWN'], completed_at__gte=since).select_related('version__definition').order_by('-completed_at')[:limit]:
        out.append(dict(kind='API', id=str(j.id), target=j.version.definition.name, subject=j.status, error=j.error_code,
                        attempts=j.attempts, at=j.completed_at, retry=False, link=f'/console/integrations/{j.version.definition_id}#history'))
    for r in PipelineRun.objects.filter(organization=org, status__in=['ERROR', 'UNKNOWN'], updated_at__gte=since).select_related('connector').order_by('-updated_at')[:limit]:
        out.append(dict(kind='PIPELINE', id=str(r.id), target=r.connector.name, subject=r.status, error=r.last_error,
                        attempts=r.attempts, at=r.updated_at, retry=False, link=f'/work/change-tasks/{r.work_order_id}'))
    for m in IntakeMessage.objects.filter(organization=org, outcome='REJECTED', created_at__gte=since).select_related('channel').order_by('-created_at')[:limit]:
        out.append(dict(kind='INTAKE', id=str(m.id), target=m.channel.name, subject=m.external_id[:80], error=m.note[:100],
                        attempts=1, at=m.created_at, retry=False, link='/work/incidents'))
    out.sort(key=lambda x: x['at'], reverse=True)
    for x in out: x['kind_label'] = KINDS[x['kind']]
    return out[:limit]


def _retry(p, data, request_id, target):
    require(p)
    s.check_fields(data, ['kind', 'id', 'reason'], ['kind', 'id', 'reason'])
    kind, reason = data['kind'], s.text(data, 'reason', 500)
    if kind not in RETRYABLE: s.fail('UNSAFE_RETRY', '이 화면에서는 알림 발송·그룹웨어 결재 문서·내부 이벤트만 재처리합니다.', 409)
    ident = s.identifier(data['id'])
    org, now = p.organization, timezone.now()
    with transaction.atomic():
        if kind == 'NOTIFICATION':
            row = NotificationDelivery.objects.select_for_update(of=('self',)).filter(organization=org, id=ident).first()
            if not row: s.fail('NOT_FOUND', '발송 기록을 찾을 수 없습니다.', 404)
            if row.status != 'FAILED': s.fail('NOT_FAILED', '실패한 발송만 재처리할 수 있습니다.', 409)
            before = dict(status=row.status, attempts=row.attempts, last_error=row.last_error)
            row.status, row.attempts, row.next_attempt_at, row.last_error = 'PENDING', 0, now, ''
            row.save(update_fields=['status', 'attempts', 'next_attempt_at', 'last_error'])
        elif kind == 'GROUPWARE':
            row = GroupwareApproval.objects.select_for_update(of=('self',)).filter(organization=org, id=ident).first()
            if not row: s.fail('NOT_FOUND', '결재 문서 기록을 찾을 수 없습니다.', 404)
            if row.status != 'FAILED': s.fail('NOT_FAILED', '실패한 결재 문서만 재처리할 수 있습니다.', 409)
            before = dict(status=row.status, attempts=row.attempts, last_error=row.last_error)
            row.status, row.attempts, row.next_attempt_at, row.last_error = 'QUEUED', 0, now, ''
            row.save(update_fields=['status', 'attempts', 'next_attempt_at', 'last_error', 'updated_at'])
        else:
            row = OutboxEvent.objects.select_for_update().filter(organization=org, id=ident).first()
            if not row: s.fail('NOT_FOUND', '이벤트를 찾을 수 없습니다.', 404)
            if row.processed_at or row.attempts < OUTBOX_MAX_ATTEMPTS: s.fail('NOT_FAILED', '재시도 횟수를 모두 쓴 이벤트만 재처리할 수 있습니다.', 409)
            before = dict(attempts=row.attempts, last_error=row.last_error)
            row.attempts, row.next_attempt_at, row.last_error = 0, now, ''
            row.save(update_fields=['attempts', 'next_attempt_at', 'last_error'])
    s.record(p, row, 'INTEGRATION_RETRY_REQUESTED', request_id, before=before, after=dict(kind=kind, reason=reason))
    return {'kind': kind, 'id': str(row.id), 'queued': True}, 200


OPS = {'ih_retry': _retry}


def authorize(p, op, target):
    if op not in OPS: s.fail('INVALID_OPERATION', '지원하지 않는 동작입니다.', 400)
    require(p)


def replay(p, op, data, result, target):
    require(p)
    return result


def mutate(p, op, data, request_id, target):
    return OPS[op](p, data, request_id, target)
