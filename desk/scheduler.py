"""Scheduled job console and runner (H2, ADR-037).

Background work used to run in one fixed loop in run_platform_worker. Each piece is now a registered job with a
platform-wide schedule row (ScheduledJob): active flag, interval, next run, lease, last result and a run history.

- Registry: JOBS below. Jobs are code (like Maximo cron task classes); operators change only schedule and state.
- Claiming: a worker takes a due job with one conditional UPDATE (active, next_run_at <= now, no live lease), so
  several workers never run the same job at once. A running job renews its lease every RENEW_EVERY; a lease
  expires after LEASE, so only a crashed worker loses the job to another.
- A job that did work is due again at once (drain); an idle one waits its interval. Errors are caught per job,
  stored (class and first line, 300 chars) and do not stop the other jobs.
- History keeps runs that did work, failed or were started by hand, at most KEEP per job.
- "Run now" sets a request flag; the next worker cycle runs the job (even when switched off) and records it MANUAL.
- Platform operators (settings.STUDIO_PLATFORM_OPERATORS usernames, with console access) change schedules and
  start runs. Jobs serve every organization, so organization administrators do not get this by role.
"""
import os
import socket
import threading
import uuid
from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.db.models import F, Q
from django.utils import timezone

from . import services as s, tenancy
from .first_accounts import listed
from .models import ScheduledJob, ScheduledJobRun, WorkerHeartbeat

LEASE = timedelta(minutes=5)
RENEW_EVERY = timedelta(minutes=1)
KEEP = 500
MIN_INTERVAL, MAX_INTERVAL = 1, 86400
HEARTBEAT_EVERY = timedelta(seconds=10)


def _integration_jobs():
    from .integrations.service import process_one
    return 1 if process_one() else 0


def _outbox():
    from .outbox import drain
    return drain(100)


def _notifications():
    from .notification_delivery import drain
    return drain(20)


def _sla_clocks():
    from .sla import evaluate_due
    return evaluate_due()


def _escalations():
    from .automation import run_due
    return run_due()


def _workflow_timeouts():
    from .process_engine import process_timeouts
    return process_timeouts()


def _workflow_waits():
    from .process_engine import process_waits
    return process_waits()


def _request_surveys():
    from .catalog import close_unanswered
    return close_unanswered()


def _problem_observation():
    from .problem_rules import close_observed, deadlines
    return close_observed() + deadlines()


def _knowledge_expiry():
    from .knowledge_rules import expiry_notices, known_error_checks
    return expiry_notices() + known_error_checks()


def _incident_progress():
    from .incident_rules import major_reminders, progress_reminders
    return progress_reminders() + major_reminders()


def _contract_expiry():
    from .lifecycle import expiry_notices
    return expiry_notices()


def _slm_monthly():
    from .slm import run_due
    return run_due()


def _slm_notices():
    from .slm_evaluation import notices
    return notices()


def _slm_live():
    from .slm_live import alert_due
    return alert_due()


def _groupware():
    from .groupware import run_due
    return run_due()


def _pipelines():
    from .pipelines import run_due
    return run_due()


def _reports():
    from .reports import run_due
    return run_due()


def _inbound_purge():
    from .inbound import purge
    return purge()


def _policy_values():
    from .policies import apply_due
    return apply_due()


def _setting_changes():
    from .setting_changes import apply_due
    return apply_due()


def _post_approval():
    from .change_rules import overdue
    return overdue()


def _delegations():
    from .delegations import hand_open_steps
    return hand_open_steps()


def _change_times():
    from .change_steps import times
    return times()


def _returned_records():
    from .record_deadlines import returned
    return returned()


def _approval_reminders():
    from .record_deadlines import approvals
    return approvals()


def _hold_resume():
    from .record_deadlines import resuming
    return resuming()


def _hold_limits():
    from .record_deadlines import holds
    return holds()


def _asset_times():
    from .resource_steps import times
    return times()


def _ci_reviews():
    from .resource_steps import reviews
    return reviews()


def _exception_expiry():
    from .standard_exceptions import expiry
    return expiry()


def _exception_urgent():
    from .standard_exceptions import urgent
    return urgent()


def _job_watch():
    from .record_deadlines import watch
    return watch()


def _destruction():
    from .retention import due
    return due()


# code: (label, function, default interval seconds). Order is the run order inside one worker cycle.
JOBS = {
    'INTEGRATION_JOBS': ('API·데이터 연계 실행 큐', _integration_jobs, 2),
    'OUTBOX': ('내부 이벤트 처리·발행 채널', _outbox, 2),
    'NOTIFICATIONS': ('알림 발송', _notifications, 2),
    'SLA_CLOCKS': ('장애 목표 시간 임박·초과 점검', _sla_clocks, 60),
    'ESCALATIONS': ('에스컬레이션', _escalations, 2),
    'WORKFLOW_TIMEOUTS': ('워크플로우 태스크 기한', _workflow_timeouts, 2),
    'WORKFLOW_WAITS': ('워크플로우 시간 대기', _workflow_waits, 2),
    'POLICY_VALUES': ('정책 값 예약 적용', _policy_values, 60),
    'SETTING_CHANGES': ('설정 변경 예약 적용', _setting_changes, 60),
    'REQUEST_SURVEYS': ('서비스 요청 만족도 미응답 자동 종료', _request_surveys, 600),
    'PROBLEM_OBSERVATION': ('문제 재발 관찰 종료와 기한 안내', _problem_observation, 600),
    'CHANGE_POST_APPROVAL': ('긴급 변경 사후 결재 기한 알림', _post_approval, 600),
    'DELEGATIONS': ('대결 시작·종료에 맞춘 업무 넘기기', _delegations, 60),
    'CHANGE_TIMES': ('변경·작업지시·릴리스 예정 시각과 되돌리기 결정 알림', _change_times, 60),
    'RETURNED_RECORDS': ('반려된 건 알림·자동 취소', _returned_records, 3600),
    'APPROVAL_REMINDERS': ('결재 다시 알림·기한 초과', _approval_reminders, 3600),
    'HOLD_RESUME': ('보류 재개 예정 알림', _hold_resume, 3600),
    'HOLD_LIMITS': ('보류 한도와 답변 다시 요청', _hold_limits, 3600),
    'EXCEPTION_EXPIRY': ('표준 예외 기한 점검', _exception_expiry, 86400),
    'EXCEPTION_URGENT': ('긴급 예외 상신 점검', _exception_urgent, 3600),
    'JOB_WATCH': ('자동 처리 감시', _job_watch, 300),
    'ASSET_TIMES': ('자산 반납 예정·분실 기한 알림', _asset_times, 3600),
    'CI_REVIEWS': ('구성 정보 확인 회차 시작·종료', _ci_reviews, 3600),
    'DESTRUCTION': ('보관 기간이 끝난 데이터의 파기 목록·파기', _destruction, 3600),
    'KNOWLEDGE_EXPIRY': ('지식 유효 기간·알려진 오류 확인 요청', _knowledge_expiry, 3600),
    'INCIDENT_PROGRESS': ('P1 장애 진행 안내·주요 장애 보고 요청', _incident_progress, 60),
    'CONTRACT_EXPIRY': ('계약 만료 알림', _contract_expiry, 600),
    'SLM_MONTHLY': ('SLA 월 실적 집계 · 월 평가 시작', _slm_monthly, 600),
    'SLM_NOTICES': ('SLA 계약 만료·개선 조치 기한 알림', _slm_notices, 3600),
    'SLM_LIVE': ('실시간 SLM 경보', _slm_live, 600),
    'GROUPWARE': ('그룹웨어 결재 문서 전송', _groupware, 2),
    'PIPELINES': ('배포 파이프라인 실행', _pipelines, 2),
    'REPORTS': ('예약 보고서', _reports, 2),
    'INBOUND_PURGE': ('외부 시스템 수신 기록 정리(30일)', _inbound_purge, 3600),
}


def _count(value):
    if isinstance(value, bool): return int(value)
    if isinstance(value, int): return max(value, 0)
    if isinstance(value, (list, tuple, set, dict)): return len(value)
    return 1 if value else 0


def ensure():
    """Create missing schedule rows with their defaults (new jobs appear without a data migration)."""
    have = set(ScheduledJob.objects.values_list('code', flat=True))
    missing = [ScheduledJob(code=c, interval_seconds=JOBS[c][2], next_run_at=timezone.now()) for c in JOBS if c not in have]
    if missing: ScheduledJob.objects.bulk_create(missing, ignore_conflicts=True)


def worker_id():
    return f'{socket.gethostname()[:60]}:{os.getpid()}:{uuid.uuid4().hex[:8]}'


def heartbeat(worker, started_at, now=None, force=False):
    now = now or timezone.now()
    row = WorkerHeartbeat.objects.filter(worker=worker).first()
    if row and not force and now - row.last_seen_at < HEARTBEAT_EVERY: return
    WorkerHeartbeat.objects.update_or_create(worker=worker, defaults=dict(host=socket.gethostname()[:200], pid=os.getpid(), started_at=started_at, last_seen_at=now))
    WorkerHeartbeat.objects.filter(last_seen_at__lt=now - timedelta(days=1)).delete()


def claim(code, worker, now, force=False):
    """Take the job's lease. Returns 'MANUAL' when a "run now" request was consumed, 'SCHEDULE' when the job was
    due (force: any active job, for --once runs), or None when another worker holds it or it is not due.
    The request flag is cleared in the same UPDATE that takes the lease, so a request made while a run is in
    progress waits for the next claim instead of being lost."""
    free = Q(lease_until__isnull=True) | Q(lease_until__lt=now)
    lease = dict(lease_owner=worker, lease_until=now + LEASE, last_started_at=now)
    if ScheduledJob.objects.filter(free, code=code, run_requested=True).update(run_requested=False, **lease) == 1:
        return 'MANUAL'
    due = (Q() if force else Q(next_run_at__isnull=True) | Q(next_run_at__lte=now)) & Q(active=True)
    return 'SCHEDULE' if ScheduledJob.objects.filter(free, due, code=code).update(**lease) == 1 else None


def renew(code, worker):
    """Extend this worker's lease; returns False when the worker no longer holds it."""
    return ScheduledJob.objects.filter(code=code, lease_owner=worker).update(lease_until=timezone.now() + LEASE) == 1


class _Renewer(threading.Thread):
    """Extends the lease while a long job runs, so a healthy run never loses ownership to another worker."""
    def __init__(self, code, worker):
        super().__init__(daemon=True)
        self.code, self.worker, self.done = code, worker, threading.Event()

    def run(self):
        from django.db import connection
        try:
            while not self.done.wait(RENEW_EVERY.total_seconds()):
                try:
                    renew(self.code, self.worker)
                except Exception:  # a missed renewal only shortens the lease; the job itself keeps running
                    pass
        finally:
            connection.close()


def _record(job, started, finished, status, count, error, worker, trigger):
    if not (count or status == 'ERROR' or trigger == 'MANUAL'): return
    ScheduledJobRun.objects.create(job=job, started_at=started, finished_at=finished, status=status, count=count, error=error, worker=worker, trigger=trigger)
    old = list(ScheduledJobRun.objects.filter(job=job).order_by('-started_at').values_list('id', flat=True)[KEEP:KEEP + 200])
    if old: ScheduledJobRun.objects.filter(id__in=old).delete()


def run(code, worker, trigger='SCHEDULE'):
    """Run one claimed job and release its lease. Returns the work count (0 on error)."""
    label, func, _ = JOBS[code]
    started = timezone.now()
    status, count, error = 'OK', 0, ''
    renewer = _Renewer(code, worker)
    renewer.start()
    try:
        with tenancy.everything(): count = _count(func())  # "run now" of an operator is no work of one person
    except Exception as exc:  # one failing job must not stop the others
        status, error = 'ERROR', f'{type(exc).__name__}: {str(exc).splitlines()[0] if str(exc) else ""}'[:300]
    finally:
        renewer.done.set()
        renewer.join()
    finished = timezone.now()
    job = ScheduledJob.objects.get(code=code)
    nxt = finished if count and status == 'OK' else finished + timedelta(seconds=job.interval_seconds)
    fields = dict(lease_owner='', lease_until=None, last_finished_at=finished, last_status=status, last_count=count, last_error=error, next_run_at=nxt)
    if status == 'OK': fields['last_success_at'] = finished
    ScheduledJob.objects.filter(code=code, lease_owner=worker).update(**fields)
    _record(job, started, finished, status, count, error, worker, trigger)
    return count


def tick(worker, force=False):
    """One worker cycle: run every due job this worker can claim. Returns True when any job did work.
    force=True (run_platform_worker --once, e.g. from cron) runs every active job regardless of its next run."""
    ensure()
    progress = False
    for code in JOBS:
        trigger = claim(code, worker, timezone.now(), force)
        if trigger:
            progress = bool(run(code, worker, trigger)) or progress
    return progress


# ---- console --------------------------------------------------------------------------------------------

def operator(p):
    return bool(p and listed(p.user.username, getattr(settings, 'STUDIO_PLATFORM_OPERATORS', [])) and s.can_console(p))


def require(p):
    if not operator(p): s.fail('FORBIDDEN', '예약 작업은 플랫폼 운영자(STUDIO_PLATFORM_OPERATORS)가 관리합니다.', 403)


def job_data(j, now=None):
    now = now or timezone.now()
    label = JOBS[j.code][0] if j.code in JOBS else j.code
    leased = bool(j.lease_until and j.lease_until > now)
    return dict(code=j.code, label=label, active=j.active, interval_seconds=j.interval_seconds, default_interval=JOBS.get(j.code, (None, None, None))[2],
                next_run_at=j.next_run_at.isoformat() if j.next_run_at else None, running=leased, worker=j.lease_owner if leased else '',
                last_started_at=j.last_started_at.isoformat() if j.last_started_at else None,
                last_finished_at=j.last_finished_at.isoformat() if j.last_finished_at else None,
                last_success_at=j.last_success_at.isoformat() if j.last_success_at else None,
                run_requested=j.run_requested, last_status=j.last_status, last_count=j.last_count, last_error=j.last_error, registered=j.code in JOBS,
                updated_by=j.updated_by, version=j.row_version)


def overview():
    ensure()
    now = timezone.now()
    jobs = [job_data(j, now) for j in ScheduledJob.objects.order_by('code')]
    order = list(JOBS)
    jobs.sort(key=lambda j: order.index(j['code']) if j['code'] in order else len(order))
    workers = [dict(worker=w.worker, host=w.host, pid=w.pid, started_at=w.started_at.isoformat(), last_seen_at=w.last_seen_at.isoformat(),
                    alive=now - w.last_seen_at < timedelta(minutes=2)) for w in WorkerHeartbeat.objects.order_by('-last_seen_at')[:20]]
    return dict(jobs=jobs, workers=workers)


def history(code, limit=50):
    return [dict(started_at=r.started_at.isoformat(), finished_at=r.finished_at.isoformat(), status=r.status, count=r.count, error=r.error,
                 worker=r.worker, trigger=r.trigger)
            for r in ScheduledJobRun.objects.filter(job__code=code).order_by('-started_at')[:limit]]


def _job(code, lock=True):
    query = ScheduledJob.objects.select_for_update() if lock else ScheduledJob.objects
    j = query.filter(code=code).first() if isinstance(code, str) else None
    if not j or code not in JOBS: s.fail('NOT_FOUND', '예약 작업을 찾을 수 없습니다.', 404)
    return j


def update(p, data, request_id, target):
    s.check_fields(data, ['active', 'interval_seconds', 'reason', 'expected_version'], ['reason', 'expected_version'])
    ensure()
    j = _job(target)
    s.version(j, data)
    before = job_data(j)
    if 'active' in data:
        if type(data['active']) is not bool: s.fail('INVALID_FLAG', 'active는 참/거짓입니다.')
        j.active = data['active']
    if 'interval_seconds' in data:
        v = data['interval_seconds']
        if type(v) is not int or not MIN_INTERVAL <= v <= MAX_INTERVAL: s.fail('INVALID_INTERVAL', f'주기는 {MIN_INTERVAL}~{MAX_INTERVAL}초입니다.')
        if j.next_run_at and j.next_run_at > timezone.now() + timedelta(seconds=v):
            j.next_run_at = timezone.now() + timedelta(seconds=v)  # a shorter interval applies now, not after the old wait
        j.interval_seconds = v
    j.updated_by = p.user.username
    j.row_version += 1
    j.save()
    s.record(p, j, 'SCHEDULED_JOB_UPDATED', request_id, before=before, after={**job_data(j), 'reason': s.text(data, 'reason', 500)})
    return job_data(j), 200


def run_now(p, data, request_id, target):
    """Ask the workers to run a job on their next cycle (also when it is switched off). The run is recorded as MANUAL."""
    s.check_fields(data, ['reason', 'expected_version'], ['reason', 'expected_version'])
    ensure()
    j = _job(target)
    s.version(j, data)
    j.run_requested = True
    j.updated_by = p.user.username
    j.row_version += 1
    j.save()
    s.record(p, j, 'SCHEDULED_JOB_RUN_REQUESTED', request_id, after={'code': j.code, 'reason': s.text(data, 'reason', 500)})
    return job_data(j), 200


OPS = {'sj_update': update, 'sj_run': run_now}


def authorize(p, op, target):
    if op not in OPS: s.fail('INVALID_OPERATION', '지원하지 않는 동작입니다.', 400)
    require(p)


def replay(p, op, data, result, target):
    require(p)
    return result


def mutate(p, op, data, request_id, target):
    return OPS[op](p, data, request_id, target)
