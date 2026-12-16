import json
from io import StringIO
from unittest.mock import patch

from django.core.cache import cache
from django.core.management import call_command
from django.test import TestCase, override_settings

from .models import AuditEvent, IdentityProvider, IntegrationNetworkPolicy, NotificationChannel
from .integrations.transport import seal, TransportError
from .tests import Fixtures

ISSUER = 'https://idp.example.com/realms/corp'


def fake_idp(organization, method, url, headers, body, timeout):
    if url.endswith('/.well-known/openid-configuration'):
        return 200, json.dumps({'issuer': ISSUER, 'authorization_endpoint': ISSUER + '/auth',
                                'token_endpoint': ISSUER + '/token', 'jwks_uri': ISSUER + '/certs'}).encode(), 'application/json'
    if url.endswith('/certs'):
        return 200, json.dumps({'keys': [{'kty': 'RSA', 'kid': 'k1', 'n': 'AQAB', 'e': 'AQAB'}]}).encode(), 'application/json'
    raise AssertionError(url)


@override_settings(SECURE_SSL_REDIRECT=False, STUDIO_BASE_URL='https://itsm.example.com')
class CheckIntegrationsTests(Fixtures, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.build_fixtures()
        IntegrationNetworkPolicy.objects.create(organization=cls.org, allowed_hosts=['idp.example.com', 'hooks.slack.com'],
                                                updated_by=cls.admin)
        IdentityProvider.objects.create(organization=cls.org, slug='corp', name='사내 계정', active=True, issuer=ISSUER,
                                        client_id='studio', updated_by=cls.admin)
        cls.slack = NotificationChannel.objects.create(organization=cls.org, kind='SLACK', name='운영 채널',
                                                       encrypted_config=seal({'url': 'https://hooks.slack.com/services/T/B/x'}),
                                                       updated_by=cls.admin)
        NotificationChannel.objects.create(organization=cls.org, kind='TEAMS', name='설정 누락', updated_by=cls.admin)

    def setUp(self):
        cache.clear()

    def run_command(self, *args):
        out = StringIO()
        code = 0
        try:
            call_command('check_integrations', '--organization', str(self.org.id), '--json', *args, stdout=out)
        except SystemExit as exc:
            code = exc.code
        return code, {r['name']: r for r in json.loads(out.getvalue())}

    def test_read_only_check_reports_reachable_idp_and_missing_channel_settings(self):
        with patch('desk.sso.http_request', side_effect=fake_idp):
            code, results = self.run_command()
        self.assertEqual(code, 1)
        self.assertEqual(results['corp']['status'], 'OK')
        self.assertEqual(results['운영 채널']['status'], 'OK')
        self.assertEqual(results['설정 누락']['status'], 'FAILED')
        self.assertFalse(AuditEvent.objects.filter(action='NOTIFICATION_CHANNEL_TESTED').exists())

    def test_unreachable_idp_fails_without_leaking_details(self):
        NotificationChannel.objects.filter(name='설정 누락').delete()
        with patch('desk.sso.http_request', side_effect=TransportError('HOST_NOT_ALLOWED')):
            code, results = self.run_command()
        self.assertEqual(code, 1)
        self.assertEqual(results['corp'], {'kind': 'SSO/OIDC', 'name': 'corp', 'status': 'FAILED', 'detail': 'IDP_UNREACHABLE'})

    def test_send_test_uses_audited_command_and_requires_permission(self):
        NotificationChannel.objects.filter(name='설정 누락').delete()
        with patch('desk.sso.http_request', side_effect=fake_idp), \
                patch('desk.notification_delivery.http_request', return_value=(200, b'ok', 'text/plain')) as sent:
            code, results = self.run_command('--send-test', '--actor', 'orgadmin')
        self.assertEqual(code, 0)
        self.assertEqual(results['운영 채널']['status'], 'SENT')
        self.assertEqual(sent.call_count, 1)
        self.assertTrue(AuditEvent.objects.filter(action='NOTIFICATION_CHANNEL_TESTED').exists())
        with patch('desk.sso.http_request', side_effect=fake_idp):
            code, results = self.run_command('--send-test', '--actor', 'employee')
        self.assertEqual(code, 1)
        self.assertEqual(results['운영 채널']['status'], 'FAILED')

    def test_email_channel_without_smtp_backend_is_reported_as_failed(self):
        NotificationChannel.objects.filter(name='설정 누락').delete()
        NotificationChannel.objects.create(organization=self.org, kind='EMAIL', name='메일', updated_by=self.admin)
        with patch('desk.sso.http_request', side_effect=fake_idp), \
                override_settings(EMAIL_BACKEND='django.core.mail.backends.console.EmailBackend'):
            code, results = self.run_command('--send-test', '--actor', 'orgadmin')
        self.assertEqual(code, 1)
        self.assertEqual(results['메일']['status'], 'FAILED')
        self.assertIn('SMTP', results['메일']['detail'])
        with patch('desk.sso.http_request', side_effect=fake_idp), \
                override_settings(EMAIL_BACKEND='django.core.mail.backends.smtp.EmailBackend'):
            code, results = self.run_command()
        self.assertEqual(results['메일']['status'], 'OK')

    def test_connectors_checked_without_sending(self):
        from .models import GroupwareConnector, IntakeChannel, IntegrationDefinition, PipelineConnector
        NotificationChannel.objects.filter(name='설정 누락').delete()
        IntegrationNetworkPolicy.objects.filter(organization=self.org).update(allowed_hosts=['idp.example.com', 'hooks.slack.com', 'gw.example.com'])
        GroupwareConnector.objects.create(organization=self.org, url='https://gw.example.com/approvals', encrypted_secret=seal({'secret': 'x' * 16}), updated_by=self.admin)
        PipelineConnector.objects.create(organization=self.org, code='DEPLOY', name='deploy', kind='JENKINS', url='https://jenkins.internal/job/x',
                                         encrypted_credentials=seal({}), updated_by=self.admin)
        IntegrationDefinition.objects.create(organization=self.org, code='DRAFT', name='draft', protocol='REST', run_as=self.admin, updated_by=self.admin)
        IntakeChannel.objects.create(organization=self.org, code='MAIL', name='mail', kind='EMAIL', run_as=self.agent, updated_by=self.admin)
        public = [(2, 1, 6, '', ('93.184.216.34', 443))]
        with patch('desk.sso.http_request', side_effect=fake_idp), patch('socket.getaddrinfo', return_value=public), \
                patch('desk.integrations.transport.request', side_effect=AssertionError('must not send')):
            code, results = self.run_command()
        self.assertEqual(code, 1)
        self.assertEqual(results['groupware']['status'], 'OK')
        self.assertEqual((results['DEPLOY']['status'], results['DEPLOY']['detail']), ('FAILED', 'HOST_NOT_ALLOWED'))
        self.assertEqual((results['DRAFT']['status'], results['DRAFT']['detail']), ('FAILED', 'no published version'))
        self.assertEqual((results['MAIL']['status'], results['MAIL']['detail']), ('FAILED', 'token not issued'))

    def test_webhook_client_pinned_to_older_version_still_counts(self):
        from .models import IntegrationClient, IntegrationDefinition, IntegrationVersion
        NotificationChannel.objects.filter(name='설정 누락').delete()
        d = IntegrationDefinition.objects.create(organization=self.org, code='INBOUND', name='inbound', protocol='WEBHOOK', run_as=self.admin, updated_by=self.admin)
        v1 = IntegrationVersion.objects.create(organization=self.org, definition=d, version=1, settings={}, published_by=self.admin, reason='v1', digest='a')
        v2 = IntegrationVersion.objects.create(organization=self.org, definition=d, version=2, settings={}, published_by=self.admin, reason='v2', digest='b')
        IntegrationDefinition.objects.filter(id=d.id).update(published=v2)
        IntegrationClient.objects.create(organization=self.org, version=v1, name='erp', issued=True, created_by=self.admin)
        with patch('desk.sso.http_request', side_effect=fake_idp):
            code, results = self.run_command()
        self.assertEqual((code, results['INBOUND']['status']), (0, 'OK'))
