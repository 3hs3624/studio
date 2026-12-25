"""G1 (ADR-033): integration operations console: connection states, recent failures, safe retry."""
import json
import uuid
from unittest import mock

from django.test import TestCase, override_settings

from . import integration_health as health, outbox, services as s
from .integrations.transport import TransportError
from .models import AuditEvent, GroupwareApproval, Notification, NotificationChannel, NotificationDelivery, OutboxEvent, UserProfile
from .test_catalog import VALUES, CatalogFixtures
from .test_groupware import Bridge


@override_settings(SECURE_SSL_REDIRECT=False)
class IntegrationHealthTests(Bridge, CatalogFixtures, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.build_catalog()
        UserProfile.objects.update_or_create(person=cls.peer, defaults=dict(organization=cls.org, full_name='peer', employee_id='E100', email='peer@example.com'))

    def post(self, person, data, expected=200):
        self.client.force_login(person.user)
        r = self.client.post('/api/v1/integration-health/retry', data=json.dumps(data), content_type='application/json', HTTP_IDEMPOTENCY_KEY=uuid.uuid4().hex)
        self.assertEqual(r.status_code, expected, r.content.decode()[:400])
        return r.json()

    def failed_groupware(self):
        self.connector()
        s.execute(self.employee, 'req_create', {'catalog_version_id': self.version_id, 'values': VALUES}, uuid.uuid4().hex, uuid.uuid4())
        with mock.patch('desk.integrations.transport.request', side_effect=TransportError('HTTP_ERROR', 400, False)):
            from . import groupware
            groupware.run_due()
        a = GroupwareApproval.objects.get()
        self.assertEqual(a.status, 'FAILED')
        return a

    def failed_delivery(self):
        c = NotificationChannel.objects.create(organization=self.org, kind='WEBHOOK', name='ops-hook', updated_by=self.admin)
        n = Notification.objects.create(organization=self.org, recipient=self.admin, kind='REPORT_READY', object_id=uuid.uuid4(), dispatch_key='r1')
        d = NotificationDelivery.objects.filter(channel=c).first() or NotificationDelivery.objects.create(organization=self.org, channel=c, notification=n, dedupe_key='r1')
        NotificationDelivery.objects.filter(id=d.id).update(status='FAILED', attempts=5, last_error='HTTP_500')
        return c, d

    def test_overview_marks_failing_connections_and_is_integration_manager_only(self):
        self.failed_groupware()
        self.failed_delivery()
        OutboxEvent.objects.create(organization=self.org, event_type='X', entity_id=uuid.uuid4(), attempts=5, last_error='RuntimeError')
        rows = {(r['kind'], r['name']): r for r in health.overview(self.admin)}
        self.assertEqual(rows[('GROUPWARE', '그룹웨어')]['state'], 'FAIL')
        self.assertEqual(rows[('NOTIFICATION', 'ops-hook')]['failed_24h'], 1)
        self.assertEqual(rows[('OUTBOX', '내부 이벤트 큐')]['failed_24h'], 1)
        self.assertEqual(list(rows)[0][0] in ('GROUPWARE', 'NOTIFICATION', 'OUTBOX'), True)  # failures sort first
        kinds = {f['kind'] for f in health.failures(self.admin)}
        self.assertEqual(kinds, {'GROUPWARE', 'NOTIFICATION', 'OUTBOX'})
        self.client.force_login(self.admin.user)
        page = self.client.get('/console/integration-health')
        self.assertContains(page, 'data-health-jobs'); self.assertContains(page, '자동 처리')
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, 'ops-hook')
        self.assertContains(page, '다시 보내기')
        got = self.client.get('/api/v1/integration-health').json()
        self.assertEqual(got['summary']['FAIL'], sum(1 for r in got['connections'] if r['state'] == 'FAIL'))
        self.assertEqual(self.client.get('/api/v1/integration-health?x=1').status_code, 400)
        self.client.force_login(self.manager.user)
        self.assertEqual(self.client.get('/api/v1/integration-health').status_code, 403)
        self.assertEqual(self.client.get('/console/integration-health').status_code, 403)
        self.post(self.manager, {'kind': 'OUTBOX', 'id': str(uuid.uuid4()), 'reason': 'x'}, 403)

    def test_retry_requeues_failed_groupware_and_is_audited(self):
        a = self.failed_groupware()
        self.post(self.admin, {'kind': 'GROUPWARE', 'id': str(a.id)}, 400)  # reason required
        out = self.post(self.admin, {'kind': 'GROUPWARE', 'id': str(a.id), 'reason': '그룹웨어 복구 후 재전송'})
        self.assertTrue(out['queued'])
        a.refresh_from_db()
        self.assertEqual((a.status, a.attempts, a.last_error), ('QUEUED', 0, ''))
        ev = AuditEvent.objects.get(action='INTEGRATION_RETRY_REQUESTED')
        self.assertEqual((ev.entity_id, ev.after_data['reason']), (a.id, '그룹웨어 복구 후 재전송'))
        self.send_all()
        a.refresh_from_db()
        self.assertEqual(a.status, 'SENT')
        self.post(self.admin, {'kind': 'GROUPWARE', 'id': str(a.id), 'reason': '다시'}, 409)  # only FAILED rows

    def test_retry_notification_and_exhausted_outbox(self):
        _, d = self.failed_delivery()
        self.post(self.admin, {'kind': 'NOTIFICATION', 'id': str(d.id), 'reason': '수신 서버 복구'})
        d.refresh_from_db()
        self.assertEqual((d.status, d.attempts), ('PENDING', 0))
        e = OutboxEvent.objects.create(organization=self.org, event_type='X', entity_id=uuid.uuid4(), attempts=2)
        self.post(self.admin, {'kind': 'OUTBOX', 'id': str(e.id), 'reason': '재시도'}, 409)  # still retrying by itself
        OutboxEvent.objects.filter(id=e.id).update(attempts=5)
        self.post(self.admin, {'kind': 'OUTBOX', 'id': str(e.id), 'reason': '재시도'})
        self.assertTrue(outbox.process_one(e.id))

    def test_unsafe_kinds_and_other_organizations_are_refused(self):
        self.post(self.admin, {'kind': 'API', 'id': str(uuid.uuid4()), 'reason': 'x'}, 409)
        self.post(self.admin, {'kind': 'PIPELINE', 'id': str(uuid.uuid4()), 'reason': 'x'}, 409)
        self.post(self.admin, {'kind': 'NOTIFICATION', 'id': str(uuid.uuid4()), 'reason': 'x'}, 404)
        from .models import Organization
        other = Organization.objects.create(name='other-org')
        e = OutboxEvent.objects.create(organization=other, event_type='X', entity_id=uuid.uuid4(), attempts=5)
        self.post(self.admin, {'kind': 'OUTBOX', 'id': str(e.id), 'reason': 'x'}, 404)

    def test_api_failures_counted_when_they_end_and_sso_failures_persist(self):
        from datetime import timedelta
        from django.utils import timezone
        from .integrations import service
        from .models import IdentityProvider, IntegrationDefinition, IntegrationJob, IntegrationNetworkPolicy, IntegrationVersion
        IntegrationNetworkPolicy.objects.create(organization=self.org, allowed_hosts=['api.example.com'], updated_by=self.admin)
        definition = IntegrationDefinition.objects.create(organization=self.org, code='HR', name='인사 조회', protocol='REST', run_as=self.admin, updated_by=self.admin)
        settings, _ = service.validate(self.admin, definition, dict(url='https://api.example.com/x', method='GET', input_fields=[], response_mapping={'answer': {'path': 'value'}}))
        version = IntegrationVersion.objects.create(organization=self.org, definition=definition, version=1, settings=settings, published_by=self.admin, reason='t', digest='x')
        now = timezone.now()
        ok = service.enqueue(self.admin, version, {}, 'ok')
        IntegrationJob.objects.filter(id=ok.id).update(status='SUCCESS', completed_at=now - timedelta(hours=1))
        old = service.enqueue(self.admin, version, {}, 'old')  # queued two days ago, failed just now
        IntegrationJob.objects.filter(id=old.id).update(status='FAILED', created_at=now - timedelta(days=2), completed_at=now - timedelta(minutes=5))
        row = next(r for r in health.overview(self.admin) if r['kind'] == 'API')
        self.assertEqual((row['state'], row['failed_24h']), ('FAIL', 1))
        IdentityProvider.objects.create(organization=self.org, slug='corp-health', name='사내 계정', active=True, issuer='https://idp.example.com',
                                        client_id='studio', updated_by=self.admin)
        self.client.logout()
        self.assertEqual(self.client.get('/sso/corp-health/callback').status_code, 302)  # SSO disabled -> failure, rolled back login
        row = next(r for r in health.overview(self.admin) if r['kind'] == 'SSO')
        self.assertEqual(row['failed_24h'], 1)
