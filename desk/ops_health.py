"""Operational probes for load balancers and monitoring (ADR-035).

/healthz  liveness: the process answers; touches nothing else.
/readyz   readiness: the database answers, no migration is pending and the instance is not draining
          (the file named by DRAIN_FILE exists while it shuts down, ADR-048).
/metrics  Prometheus text: queue depth and 24-hour failures summed over all organizations.
          Off (404) unless METRICS_TOKEN is set; then a matching Bearer token is required.

These endpoints carry no session and no organization data, so they sit outside menu access.
"""
import os
from datetime import timedelta

from django.db import DEFAULT_DB_ALIAS, connections
from django.db.migrations.executor import MigrationExecutor
from django.db.models import Count, Q
from django.http import HttpResponse, JsonResponse
from django.utils import timezone
from django.utils.crypto import constant_time_compare
from django.views.decorators.http import require_GET

OUTBOX_MAX_ATTEMPTS = 5
WINDOW = timedelta(hours=24)


def _no_store(response):
    response['Cache-Control'] = 'no-store'
    return response


@require_GET
def healthz(request):
    return _no_store(JsonResponse({'status': 'ok'}))


def readiness():
    """Return (ok, checks). Never raises: a failing check is reported, not thrown."""
    checks = {}
    drain_file = os.environ.get('DRAIN_FILE', '')
    if drain_file and os.path.exists(drain_file):
        checks['draining'] = 'yes'
        return False, checks
    try:
        with connections[DEFAULT_DB_ALIAS].cursor() as cursor:
            cursor.execute('SELECT 1')
            cursor.fetchone()
        checks['database'] = 'ok'
    except Exception as exc:  # any driver error means "not ready"
        checks['database'] = 'error: ' + type(exc).__name__
        return False, checks
    try:
        executor = MigrationExecutor(connections[DEFAULT_DB_ALIAS])
        pending = executor.migration_plan(executor.loader.graph.leaf_nodes())
        checks['migrations'] = 'ok' if not pending else f'pending: {len(pending)}'
    except Exception as exc:
        checks['migrations'] = 'error: ' + type(exc).__name__
    return all(v == 'ok' for v in checks.values()), checks


@require_GET
def readyz(request):
    ok, checks = readiness()
    return _no_store(JsonResponse({'status': 'ok' if ok else 'unavailable', 'checks': checks}, status=200 if ok else 503))


def collect(now=None):
    """Return a list of (name, help, value) gauges, summed over all organizations."""
    from .models import GroupwareApproval, IntakeMessage, IntegrationJob, NotificationDelivery, OutboxEvent, PipelineRun
    now = now or timezone.now()
    since = now - WINDOW
    n = NotificationDelivery.objects.aggregate(
        pending=Count('id', filter=Q(status='PENDING')), failed=Count('id', filter=Q(status='FAILED', created_at__gte=since)))
    bad = Q(status__in=['FAILED', 'MAPPING_FAILED', 'UNKNOWN'])
    j = IntegrationJob.objects.aggregate(
        pending=Count('id', filter=Q(status__in=['QUEUED', 'RUNNING'])), failed=Count('id', filter=bad & Q(completed_at__gte=since)))
    g = GroupwareApproval.objects.aggregate(
        pending=Count('id', filter=Q(status='QUEUED')), failed=Count('id', filter=Q(status='FAILED', updated_at__gte=since)))
    pbad = Q(status__in=['ERROR', 'UNKNOWN'])
    p = PipelineRun.objects.aggregate(
        pending=Count('id', filter=Q(status='QUEUED')), failed=Count('id', filter=pbad & Q(updated_at__gte=since)))
    o = OutboxEvent.objects.aggregate(
        pending=Count('id', filter=Q(processed_at__isnull=True, attempts__lt=OUTBOX_MAX_ATTEMPTS)),
        failed=Count('id', filter=Q(processed_at__isnull=True, attempts__gte=OUTBOX_MAX_ATTEMPTS, created_at__gte=since)))
    rejected = IntakeMessage.objects.filter(outcome='REJECTED', created_at__gte=since).count()
    rows = []
    for kind, d in (('notification', n), ('integration_job', j), ('groupware', g), ('pipeline', p), ('outbox', o)):
        rows.append(('studio_queue_pending', 'Items waiting to be processed.', {'kind': kind}, d['pending']))
    for kind, d in (('notification', n), ('integration_job', j), ('groupware', g), ('pipeline', p), ('outbox', o)):
        rows.append(('studio_failures_24h', 'Failures in the last 24 hours.', {'kind': kind}, d['failed']))
    rows.append(('studio_failures_24h', 'Failures in the last 24 hours.', {'kind': 'intake'}, rejected))
    # Scheduled jobs and worker liveness (ADR-037).
    from .models import ScheduledJob, WorkerHeartbeat
    jobs = list(ScheduledJob.objects.order_by('code'))  # samples of one metric stay together (exposition format)
    for job in jobs:
        rows.append(('studio_job_failing', 'Scheduled job whose last run ended in an error.', {'job': job.code}, 1 if job.last_status == 'ERROR' else 0))
    for job in jobs:
        if job.last_success_at:
            rows.append(('studio_job_seconds_since_success', 'Seconds since the scheduled job last succeeded.', {'job': job.code},
                         int((now - job.last_success_at).total_seconds())))
    seen = WorkerHeartbeat.objects.order_by('-last_seen_at').values_list('last_seen_at', flat=True).first()
    rows.append(('studio_worker_seconds_since_heartbeat', 'Seconds since any worker last reported; -1 when none ever did.', {},
                 int((now - seen).total_seconds()) if seen else -1))
    return rows


def render(rows, ready):
    out, seen = [], set()
    for name, help_text, labels, value in rows:
        if name not in seen:
            seen.add(name)
            out += [f'# HELP {name} {help_text}', f'# TYPE {name} gauge']
        label = ','.join(f'{k}="{v}"' for k, v in labels.items())
        out.append(f'{name}{{{label}}} {value}' if label else f'{name} {value}')
    out += ['# HELP studio_ready 1 when the database answers and no migration is pending.', '# TYPE studio_ready gauge',
            f'studio_ready {1 if ready else 0}']
    return '\n'.join(out) + '\n'


@require_GET
def metrics(request):
    token = os.environ.get('METRICS_TOKEN', '')
    if not token:
        return HttpResponse(status=404)
    header = request.headers.get('Authorization', '')
    if not header.startswith('Bearer ') or not constant_time_compare(header[7:], token):
        return _no_store(HttpResponse('unauthorized\n', status=401, content_type='text/plain'))
    ready, _ = readiness()
    body = render(collect() if ready else [], ready)
    return _no_store(HttpResponse(body, content_type='text/plain; version=0.0.4; charset=utf-8'))
