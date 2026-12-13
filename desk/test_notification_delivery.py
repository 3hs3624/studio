import hashlib, hmac, json, uuid
from unittest.mock import patch
from django.core import mail
from django.test import TestCase, override_settings
from .tests import Fixtures
from unittest import skipUnless
from django.db import connection
from django.test import TransactionTestCase
from .models import (Membership, Ticket, AuditEvent, Notification, NotificationChannel, NotificationDelivery,
                     IntegrationNetworkPolicy, IdempotencyRecord, UserProfile)
from .integrations.transport import seal, unseal, TransportError
from . import notification_delivery as nd


@override_settings(SECURE_SSL_REDIRECT=False, STUDIO_BASE_URL='https://itsm.example.com')
class NotificationDeliveryTests(Fixtures, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.build_fixtures()
        IntegrationNetworkPolicy.objects.create(organization=cls.org, allowed_hosts=['hooks.slack.com', 'api.kakaowork.com', 'hooks.example.com'], updated_by=cls.admin)
        UserProfile.objects.filter(person=cls.agent).update(email='agent@example.com')
        cls.ticket = Ticket.objects.create(organization=cls.org, number='SR-0001', title='급여 시스템 접근 권한 요청', description='x',
                                           requested_by=cls.employee, group=cls.group, status='ASSIGNED')

    def channel(self, kind, config=None, **kwargs):
        return NotificationChannel.objects.create(organization=self.org, kind=kind, name=kind + uuid.uuid4().hex[:4],
                                                  encrypted_config=seal(config) if config else '', updated_by=self.admin, **kwargs)

    def notify(self, recipient, kind='REQUEST_READY', event=None):
        event = event or AuditEvent.objects.create(organization=self.org, actor=self.employee, action='X', entity_type='Ticket',
                                                   entity_id=self.ticket.id, request_id=uuid.uuid4())
        return Notification.objects.create(organization=self.org, recipient=recipient, ticket=self.ticket, event=event, kind=kind)

    def post(self, action, data, id=None, actor=None):
        self.client.force_login((actor or self.admin).user)
        return self.client.post('/api/v1/notification-channels/' + action + ('/' + str(id) if id else ''), json.dumps(data),
                                content_type='application/json', HTTP_IDEMPOTENCY_KEY=uuid.uuid4().hex)

    def test_email_sent_to_recipient_profile_with_title_and_link(self):
        self.channel('EMAIL')
        n = self.notify(self.agent)
        delivery = NotificationDelivery.objects.get(notification=n)
        self.assertEqual(delivery.status, 'PENDING')
        self.assertEqual(nd.drain(), 1)
        delivery.refresh_from_db(); self.assertEqual(delivery.status, 'SENT')
        self.assertEqual(len(mail.outbox), 1); self.assertEqual(mail.outbox[0].to, ['agent@example.com'])
        self.assertIn('급여 시스템', mail.outbox[0].body); self.assertIn('https://itsm.example.com/portal/requests/', mail.outbox[0].body)

    def test_missing_email_is_skipped_not_retried(self):
        self.channel('EMAIL')
        n = self.notify(self.employee)  # requester: visible, but no profile e-mail
        nd.drain(); delivery = NotificationDelivery.objects.get(notification=n)
        self.assertEqual((delivery.status, delivery.last_error), ('SKIPPED', 'NO_EMAIL')); self.assertEqual(len(mail.outbox), 0)

    def test_personal_delivery_rechecks_current_visibility(self):
        self.channel('EMAIL'); n = self.notify(self.agent)
        Membership.objects.filter(person=self.agent, group=self.group).delete()
        nd.drain(); delivery = NotificationDelivery.objects.get(notification=n)
        self.assertEqual((delivery.status, delivery.last_error), ('SKIPPED', 'NOT_VISIBLE')); self.assertEqual(len(mail.outbox), 0)

    def test_shared_channel_posts_once_per_event_without_title(self):
        self.channel('SLACK', {'url': 'https://hooks.slack.com/services/T/B/X'})
        event = AuditEvent.objects.create(organization=self.org, actor=self.employee, action='X', entity_type='Ticket', entity_id=self.ticket.id, request_id=uuid.uuid4())
        self.notify(self.agent, event=event); self.notify(self.manager, event=event)
        self.assertEqual(NotificationDelivery.objects.count(), 1)
        with patch('desk.notification_delivery.http_request', return_value=(200, b'ok', 'text/plain')) as request:
            self.assertEqual(nd.drain(), 1)
        body = json.loads(request.call_args.args[4])
        self.assertIn('SR-0001', body['text']); self.assertNotIn('급여', body['text'])
        self.assertEqual(request.call_args.args[2], 'https://hooks.slack.com/services/T/B/X')

    def test_event_filter_and_inactive_channel(self):
        self.channel('EMAIL', event_kinds=['SLA']); self.channel('EMAIL', active=False)
        self.notify(self.agent)
        self.assertEqual(NotificationDelivery.objects.count(), 0)

    def test_retry_with_backoff_then_permanent_failure(self):
        self.channel('TEAMS', {'url': 'https://hooks.example.com/teams'})
        n = self.notify(self.agent)
        with patch('desk.notification_delivery.http_request', side_effect=TransportError('HTTP_ERROR', 503, True)):
            nd.drain()
        delivery = NotificationDelivery.objects.get(notification=n)
        self.assertEqual((delivery.status, delivery.attempts, delivery.last_error), ('PENDING', 1, 'HTTP_ERROR_503'))
        self.assertIsNotNone(delivery.next_attempt_at)
        self.assertEqual(nd.drain(), 0)  # not due yet
        NotificationDelivery.objects.filter(id=delivery.id).update(next_attempt_at=None)
        with patch('desk.notification_delivery.http_request', side_effect=TransportError('HOST_NOT_ALLOWED')):
            nd.drain()
        delivery.refresh_from_db(); self.assertEqual((delivery.status, delivery.attempts), ('FAILED', 2))

    def test_teams_adaptive_card_payload(self):
        self.channel('TEAMS', {'url': 'https://hooks.example.com/teams'}); self.notify(self.agent)
        with patch('desk.notification_delivery.http_request', return_value=(202, b'', '')) as request:
            nd.drain()
        body = json.loads(request.call_args.args[4])
        self.assertEqual(body['attachments'][0]['contentType'], 'application/vnd.microsoft.card.adaptive')
        self.assertEqual(body['attachments'][0]['content']['actions'][0]['type'], 'Action.OpenUrl')

    def test_kakaowork_by_email_and_error_code(self):
        self.channel('KAKAOWORK', {'app_key': 'synthetic-app-key'}); n = self.notify(self.agent)
        with patch('desk.notification_delivery.http_request', return_value=(200, b'{"success":false,"error":{"code":"invalid_parameter"}}', 'application/json')) as request:
            nd.drain()
        self.assertEqual(request.call_args.args[2], nd.KAKAOWORK_URL)
        self.assertEqual(request.call_args.args[3]['Authorization'], 'Bearer synthetic-app-key')
        self.assertEqual(json.loads(request.call_args.args[4])['email'], 'agent@example.com')
        delivery = NotificationDelivery.objects.get(notification=n)
        self.assertEqual((delivery.status, delivery.last_error), ('FAILED', 'KAKAOWORK_INVALID_PARAMETER'))

    def test_generic_webhook_is_signed(self):
        self.channel('WEBHOOK', {'url': 'https://hooks.example.com/in', 'signing_secret': 'synthetic-signing'}); self.notify(self.agent)
        with patch('desk.notification_delivery.http_request', return_value=(200, b'', '')) as request:
            nd.drain()
        headers, body = request.call_args.args[3], request.call_args.args[4]
        expected = hmac.new(b'synthetic-signing', (headers['X-Studio-Timestamp'] + '.').encode() + body, hashlib.sha256).hexdigest()
        self.assertEqual(headers['X-Studio-Signature'], 'sha256=' + expected)

    def test_console_api_validates_host_seals_secret_and_checks_permission(self):
        data = dict(name='운영팀 Slack', kind='SLACK', active=True, event_kinds=['SLA'], expected_version=0, reason='설정',
                    config={'url': 'https://evil.example.net/hook'})
        response = self.post('save', data); self.assertEqual(response.status_code, 422); self.assertEqual(response.json()['error']['code'], 'HOST_NOT_ALLOWED')
        marker = 'https://hooks.slack.com/services/SYNTHETIC/MARKER'
        response = self.post('save', {**data, 'config': {'url': marker}}); self.assertEqual(response.status_code, 200, response.content)
        channel = NotificationChannel.objects.get(id=response.json()['id'])
        self.assertNotIn(marker, channel.encrypted_config); self.assertEqual(unseal(channel.encrypted_config)['url'], marker)
        for record in IdempotencyRecord.objects.all():
            self.assertNotIn('MARKER', record.request_hash + json.dumps(record.response_body))
        data.pop('config'); response = self.post('save', {**data, 'name': '이름 변경', 'expected_version': 1}, channel.id)
        self.assertEqual(response.status_code, 200, response.content); channel.refresh_from_db(); self.assertEqual(unseal(channel.encrypted_config)['url'], marker)
        self.assertEqual(self.post('save', {**data, 'expected_version': 0}, actor=self.employee).status_code, 403)
        self.client.force_login(self.admin.user)
        page = self.client.get('/console/notification-channels/' + str(channel.id)); self.assertEqual(page.status_code, 200); self.assertContains(page, '알림 채널 관리')
        self.assertNotContains(page, 'MARKER')

    def test_test_send_uses_actor_email(self):
        channel = self.channel('EMAIL'); UserProfile.objects.filter(person=self.admin).update(email='admin@example.com')
        response = self.post('test', {'reason': '시험'}, channel.id); self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()['status'], 'SENT'); self.assertEqual(mail.outbox[-1].to, ['admin@example.com'])


@skipUnless(connection.vendor == 'postgresql', 'PostgreSQL row locking')
@override_settings(SECURE_SSL_REDIRECT=False)
class NotificationDeliveryLockTests(Fixtures, TransactionTestCase):
    """FOR UPDATE must not touch the nullable alert join on PostgreSQL."""
    def test_sla_notification_delivery_locks_on_postgresql(self):
        self.build_fixtures()
        UserProfile.objects.filter(person=self.agent).update(email='agent@example.com')
        ticket = Ticket.objects.create(organization=self.org, number='SR-9', title='t', description='x', requested_by=self.employee,
                                       group=self.group, status='ASSIGNED')
        NotificationChannel.objects.create(organization=self.org, kind='EMAIL', name='mail', updated_by=self.admin)
        event = AuditEvent.objects.create(organization=self.org, actor=self.employee, action='X', entity_type='Ticket', entity_id=ticket.id, request_id=uuid.uuid4())
        Notification.objects.create(organization=self.org, recipient=self.agent, ticket=ticket, event=event, kind='REQUEST_READY')
        self.assertEqual(nd.drain(), 1)
