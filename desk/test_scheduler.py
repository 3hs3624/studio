"""H2 (ADR-037): scheduled job registry, leases, history, console and worker."""
import io
import json
import os
import uuid
from datetime import timedelta
from unittest import mock

from django.core.management import call_command
from django.test import TestCase, override_settings
from django.utils import timezone

from . import scheduler
from .models import AuditEvent, RoleGrant, ScheduledJob, ScheduledJobRun, WorkerHeartbeat
from .tests import Fixtures


@override_settings(SECURE_SSL_REDIRECT=False, STUDIO_PLATFORM_OPERATORS=['orgadmin'])
class SchedulerTests(Fixtures, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.build_fixtures()

    def send(self, person, method, path, data, expected=200):
        self.client.force_login(person.user)
        r = getattr(self.client, method)(path, data=json.dumps(data), content_type='application/json', HTTP_IDEMPOTENCY_KEY=uuid.uuid4().hex)
        self.assertEqual(r.status_code, expected, r.content.decode()[:400])
        return r.json()

    def test_registry_rows_are_created_with_defaults(self):
        scheduler.ensure()
        self.assertEqual(set(ScheduledJob.objects.values_list('code', flat=True)), set(scheduler.JOBS))
        self.assertEqual(ScheduledJob.objects.get(code='CONTRACT_EXPIRY').interval_seconds, 600)
        scheduler.ensure()  # idempotent
        self.assertEqual(ScheduledJob.objects.count(), len(scheduler.JOBS))

    def test_claim_is_exclusive_and_respects_schedule(self):
        scheduler.ensure()
        now = timezone.now()
        self.assertEqual(scheduler.claim('REPORTS', 'w1', now), 'SCHEDULE')
        self.assertIsNone(scheduler.claim('REPORTS', 'w2', now))  # leased by w1
        self.assertIsNone(scheduler.claim('REPORTS', 'w2', now, force=True))
        ScheduledJob.objects.filter(code='REPORTS').update(run_requested=True)  # "run now" during w1's run waits for the lease
        self.assertIsNone(scheduler.claim('REPORTS', 'w2', now))
        self.assertTrue(ScheduledJob.objects.get(code='REPORTS').run_requested)
        self.assertEqual(scheduler.claim('REPORTS', 'w2', now + scheduler.LEASE + timedelta(seconds=1)), 'MANUAL')  # lease expired
        self.assertFalse(ScheduledJob.objects.get(code='REPORTS').run_requested)
        ScheduledJob.objects.filter(code='SLM_LIVE').update(next_run_at=now + timedelta(minutes=5))
        self.assertIsNone(scheduler.claim('SLM_LIVE', 'w1', now))
        self.assertEqual(scheduler.claim('SLM_LIVE', 'w1', now, force=True), 'SCHEDULE')
        ScheduledJob.objects.filter(code='GROUPWARE').update(active=False)
        self.assertIsNone(scheduler.claim('GROUPWARE', 'w1', now, force=True))
        ScheduledJob.objects.filter(code='GROUPWARE').update(run_requested=True)
        self.assertEqual(scheduler.claim('GROUPWARE', 'w1', now), 'MANUAL')  # "run now" works even when switched off

    def test_run_records_work_errors_and_reschedules(self):
        scheduler.ensure()
        with mock.patch.dict(scheduler.JOBS, {'REPORTS': ('보고서', lambda: 3, 2)}):
            self.assertEqual(scheduler.claim('REPORTS', 'w1', timezone.now()), 'SCHEDULE')
            self.assertEqual(scheduler.run('REPORTS', 'w1'), 3)
        job = ScheduledJob.objects.get(code='REPORTS')
        self.assertEqual((job.last_status, job.last_count, job.lease_owner), ('OK', 3, ''))
        self.assertLessEqual(job.next_run_at, timezone.now())  # did work: due again at once
        self.assertEqual(ScheduledJobRun.objects.get(job=job).count, 3)

        def boom():
            raise RuntimeError('smtp down\nsecret details')
        with mock.patch.dict(scheduler.JOBS, {'REPORTS': ('보고서', boom, 2)}):
            scheduler.claim('REPORTS', 'w1', timezone.now())
            self.assertEqual(scheduler.run('REPORTS', 'w1'), 0)
        job.refresh_from_db()
        self.assertEqual((job.last_status, job.last_error), ('ERROR', 'RuntimeError: smtp down'))
        self.assertGreater(job.next_run_at, timezone.now())
        self.assertIsNotNone(job.last_success_at)  # kept from the earlier success
        with mock.patch.dict(scheduler.JOBS, {'REPORTS': ('보고서', lambda: 0, 2)}):
            scheduler.claim('REPORTS', 'w1', timezone.now(), force=True)
            scheduler.run('REPORTS', 'w1')
        self.assertEqual(ScheduledJobRun.objects.filter(job=job).count(), 2)  # idle runs are not kept

    def test_lease_is_renewed_while_a_long_job_runs(self):
        scheduler.ensure()
        renewed = []
        real = scheduler._Renewer

        class Fast(real):
            def run(inner):  # no database access here: the test transaction holds the SQLite write lock
                renewed.append(('started', inner.code, inner.worker))
                inner.done.wait(5)
                renewed.append(('stopped', inner.done.is_set()))
        with mock.patch.object(scheduler, '_Renewer', Fast), mock.patch.dict(scheduler.JOBS, {'REPORTS': ('보고서', lambda: __import__('time').sleep(0.2) or 0, 2)}):
            trigger = scheduler.claim('REPORTS', 'w1', timezone.now())
            scheduler.run('REPORTS', 'w1', trigger)
        self.assertEqual(renewed, [('started', 'REPORTS', 'w1'), ('stopped', True)])  # ran alongside the job, stopped with it
        self.assertEqual(ScheduledJob.objects.get(code='REPORTS').lease_owner, '')
        scheduler.claim('REPORTS', 'w1', timezone.now() - timedelta(minutes=4), force=True)
        self.assertTrue(scheduler.renew('REPORTS', 'w1'))
        self.assertGreater(ScheduledJob.objects.get(code='REPORTS').lease_until, timezone.now() + timedelta(minutes=4))
        self.assertFalse(scheduler.renew('REPORTS', 'w2'))

    def test_one_failing_job_does_not_stop_the_cycle(self):
        calls = []

        def bad():
            raise ValueError('x')
        jobs = {'A_BAD': ('a', bad, 2), 'B_OK': ('b', lambda: calls.append(1) or 1, 2)}
        with mock.patch.object(scheduler, 'JOBS', jobs):
            self.assertTrue(scheduler.tick('w1'))
        self.assertEqual(calls, [1])
        self.assertEqual(ScheduledJob.objects.get(code='A_BAD').last_status, 'ERROR')

    def test_worker_once_runs_jobs_and_reports_heartbeat(self):
        call_command('run_platform_worker', '--once', stdout=io.StringIO())
        self.assertEqual(WorkerHeartbeat.objects.count(), 1)
        self.assertEqual(ScheduledJob.objects.filter(last_status='OK').count(), len(scheduler.JOBS))
        call_command('run_platform_worker', '--once', stdout=io.StringIO())  # --once ignores next_run_at
        self.assertEqual(ScheduledJob.objects.filter(last_status='OK').count(), len(scheduler.JOBS))

    def test_console_and_api_are_for_platform_operators(self):
        scheduler.ensure()
        self.client.force_login(self.admin.user)
        self.assertEqual(self.client.get('/api/v1/scheduled-jobs').status_code, 200)
        page = self.client.get('/console/scheduler')
        self.assertContains(page, '예약 보고서')
        job = ScheduledJob.objects.get(code='REPORTS')
        self.send(self.admin, 'patch', '/api/v1/scheduled-jobs/REPORTS', {'interval_seconds': 0, 'reason': 'x', 'expected_version': job.row_version}, 422)
        self.send(self.admin, 'patch', '/api/v1/scheduled-jobs/NOPE', {'active': False, 'reason': 'x', 'expected_version': 1}, 404)
        out = self.send(self.admin, 'patch', '/api/v1/scheduled-jobs/REPORTS', {'active': False, 'interval_seconds': 60, 'reason': '야간 점검', 'expected_version': job.row_version})
        self.assertEqual((out['active'], out['interval_seconds'], out['updated_by']), (False, 60, 'orgadmin'))
        out = self.send(self.admin, 'post', '/api/v1/scheduled-jobs/REPORTS/run', {'reason': '수동 확인', 'expected_version': out['version']})
        self.assertTrue(out['run_requested'])
        self.assertTrue(AuditEvent.objects.filter(action='SCHEDULED_JOB_RUN_REQUESTED', organization=self.org).exists())
        scheduler.tick('w9')
        run = ScheduledJobRun.objects.get(job__code='REPORTS')
        self.assertEqual(run.trigger, 'MANUAL')
        self.assertFalse(ScheduledJob.objects.get(code='REPORTS').run_requested)
        detail = self.client.get('/api/v1/scheduled-jobs/REPORTS').json()
        self.assertEqual(detail['history'][0]['trigger'], 'MANUAL')
        # Organization roles alone are not enough: the job serves every organization.
        RoleGrant.objects.create(organization=self.org, person=self.manager, role='ORG_ADMIN')
        self.client.force_login(self.manager.user)
        self.assertEqual(self.client.get('/api/v1/scheduled-jobs').status_code, 403)
        self.assertEqual(self.client.get('/console/scheduler').status_code, 403)
        self.send(self.manager, 'patch', '/api/v1/scheduled-jobs/REPORTS', {'active': True, 'reason': 'x', 'expected_version': 3}, 403)

    def test_metrics_expose_job_and_worker_state(self):
        scheduler.ensure()
        ScheduledJob.objects.filter(code='REPORTS').update(last_status='ERROR')
        with mock.patch.dict(os.environ, {'METRICS_TOKEN': 'scrape-secret-7f3'}):
            body = self.client.get('/metrics', HTTP_AUTHORIZATION='Bearer scrape-secret-7f3').content.decode()
        self.assertIn('studio_job_failing{job="REPORTS"} 1', body)
        self.assertIn('studio_worker_seconds_since_heartbeat -1', body)
        scheduler.heartbeat('w1', timezone.now())
        with mock.patch.dict(os.environ, {'METRICS_TOKEN': 'scrape-secret-7f3'}):
            body = self.client.get('/metrics', HTTP_AUTHORIZATION='Bearer scrape-secret-7f3').content.decode()
        self.assertRegex(body, r'studio_worker_seconds_since_heartbeat [0-9]+')
