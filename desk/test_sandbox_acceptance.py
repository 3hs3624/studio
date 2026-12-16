"""G2 (ADR-034): acceptance against real integration tools in the sandbox (deploy/sandbox/compose.yaml).

Runs only inside the sandbox "acceptance" container (SANDBOX=1). Every call goes through the same code paths as
production: the allow-listed HTTPS transport (TLS gateway with a local CA), Django's SMTP backend, the OIDC
adapter, and the intake endpoint receiving Alertmanager's own webhook. Customer systems are still unverified:
this proves the protocols, not a customer's configuration.
"""
import http.cookiejar
import json
import os
import re
import socket
import time
import urllib.parse
import urllib.request
import uuid
from html import unescape
from unittest import skipUnless

from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.core.management import call_command
from django.db import connection
from django.test import override_settings

from . import groupware, intake, services as s
from .integrations import service
from .integrations.transport import seal
from .models import (GroupwareApproval, GroupwareConnector, IdentityProvider, IntakeMessage, IntegrationDefinition,
                     IntegrationNetworkPolicy, IntegrationVersion, PluginBinding, SecurityEvent, Ticket, UserProfile)
from .plugins.bundled import REGISTRY
from .test_catalog import VALUES, CatalogFixtures

SANDBOX = os.environ.get('SANDBOX') == '1'
HOSTS = ['idp.sandbox.test', 'api.sandbox.test', 'groupware.sandbox.test', 'hooks.sandbox.test']
MAILPIT = 'http://mailpit:8025'
ALERTMANAGER = 'http://alertmanager:9093'
SELF = 'http://acceptance:8090'


def http_json(method, url, data=None):
    body = json.dumps(data).encode() if data is not None else None
    req = urllib.request.Request(url, data=body, method=method, headers={'Content-Type': 'application/json'} if body else {})
    with urllib.request.urlopen(req, timeout=10) as r:
        raw = r.read()
    try:
        return json.loads(raw) if raw else None
    except ValueError:  # e.g. Mailpit answers DELETE with plain "ok"
        return raw.decode()


def wait_for(check, seconds=40, step=1):
    deadline = time.time() + seconds
    while time.time() < deadline:
        value = check()
        if value: return value
        time.sleep(step)
    return None


@skipUnless(SANDBOX, 'Runs only in the integration sandbox (deploy/sandbox, SANDBOX=1)')
@override_settings(SECURE_SSL_REDIRECT=False, SESSION_COOKIE_SECURE=False, CSRF_COOKIE_SECURE=False, ALLOWED_HOSTS=['*'])
class SandboxAcceptanceTests(CatalogFixtures, StaticLiveServerTestCase):
    host = '0.0.0.0'
    port = 8090

    def setUp(self):
        self.__class__.build_catalog()
        for p, email in ((self.employee, 'employee@example.com'), (self.admin, 'admin@example.com'), (self.peer, 'peer@example.com')):
            UserProfile.objects.update_or_create(person=p, defaults=dict(organization=self.org, full_name=p.display_name, email=email, employee_id='E-' + p.display_name))
        gateway = sorted({item[4][0] for host in HOSTS for item in socket.getaddrinfo(host, 443)})
        IntegrationNetworkPolicy.objects.create(organization=self.org, allowed_hosts=HOSTS, allowed_private_cidrs=[ip + '/32' for ip in gateway], updated_by=self.admin)
        self.admin._recent_auth = time.time()

    def _fixture_teardown(self):
        # Same as the browser E2E: SQLite flushes with DELETE, so lift append-only triggers for this disposable DB.
        if connection.vendor != 'sqlite':
            return super()._fixture_teardown()
        with connection.cursor() as cursor:
            cursor.execute("SELECT name, sql FROM sqlite_master WHERE type='trigger' AND (sql LIKE '%append only%' OR sql LIKE '%immutable source fields%' OR sql LIKE '%immutable custody record%')")
            triggers = cursor.fetchall()
            for name, _ in triggers:
                cursor.execute(f'DROP TRIGGER "{name}"')
        try:
            super()._fixture_teardown()
        finally:
            with connection.cursor() as cursor:
                for _, sql in triggers:
                    cursor.execute(sql)

    def run_cmd(self, op, data, target=None):
        return s.execute(self.admin, op, data, uuid.uuid4().hex, uuid.uuid4(), target)[0]

    # Django's test runner swaps in the in-memory mail backend; put the real SMTP backend back for this test.
    @override_settings(EMAIL_BACKEND='django.core.mail.backends.smtp.EmailBackend')
    def test_smtp_email_reaches_mail_server(self):
        http_json('DELETE', MAILPIT + '/api/v1/messages')
        ch = self.run_cmd('ntf_channel', dict(name='sandbox-mail', kind='EMAIL', active=True, event_kinds=[], config={}, expected_version=0, reason='sandbox'))
        self.assertEqual(self.run_cmd('ntf_test', {'reason': 'sandbox'}, ch['id'])['status'], 'SENT')
        found = wait_for(lambda: http_json('GET', MAILPIT + '/api/v1/messages')['messages'], 10)
        self.assertTrue(found, 'mail did not arrive at the SMTP server')
        self.assertEqual(found[0]['To'][0]['Address'], 'admin@example.com')
        self.assertIn('알림 채널 테스트', found[0]['Subject'])

    def test_https_webhook_and_rest_api_through_tls_gateway(self):
        ch = self.run_cmd('ntf_channel', dict(name='sandbox-hook', kind='WEBHOOK', active=True, event_kinds=[],
                                              config={'url': 'https://hooks.sandbox.test/notify', 'signing_secret': 'sandbox-signing-secret'}, expected_version=0, reason='sandbox'))
        self.assertEqual(self.run_cmd('ntf_test', {'reason': 'sandbox'}, ch['id']), {'status': 'SENT'})
        definition = IntegrationDefinition.objects.create(organization=self.org, code='SBX', name='sandbox status', protocol='REST', run_as=self.admin, updated_by=self.admin)
        settings, errors = service.validate(self.admin, definition, dict(url='https://api.sandbox.test/status', method='GET', input_fields=[], response_mapping={'answer': {'path': 'value'}}))
        self.assertFalse(errors)
        version = IntegrationVersion.objects.create(organization=self.org, definition=definition, version=1, settings=settings, published_by=self.admin, reason='sandbox', digest='x')
        job = service.enqueue(self.admin, version, {}, 'sandbox')
        job = service.process_one(job.id)
        self.assertEqual((job.status, job.http_status), ('SUCCESS', 200))

    def test_groupware_document_posted_over_https(self):
        GroupwareConnector.objects.create(organization=self.org, url='https://groupware.sandbox.test/approvals',
                                          encrypted_secret=seal({'secret': 'groupware-sandbox-secret'}), updated_by=self.admin)
        s.execute(self.employee, 'req_create', {'catalog_version_id': self.version_id, 'values': VALUES}, uuid.uuid4().hex, uuid.uuid4())
        groupware.run_due()
        a = GroupwareApproval.objects.get()
        self.assertEqual((a.status, a.external_id, a.last_error), ('SENT', 'GW-SANDBOX-1', ''))

    def test_oidc_discovery_and_login_with_real_provider(self):
        IdentityProvider.objects.create(organization=self.org, slug='sandbox', name='Sandbox IdP', active=True, issuer='https://idp.sandbox.test/dex',
                                        client_id='studio-sandbox', encrypted_secret=seal({'client_secret': 'sandbox-client-secret'}),
                                        scopes='openid email profile', allowed_domains=['example.com'], link_by_email=True, updated_by=self.admin)
        out = []
        call_command('check_integrations', '--json', organization=str(self.org.id), stdout=type('W', (), {'write': lambda _, x: out.append(x)})())
        result = json.loads(''.join(out))
        self.assertEqual([r['status'] for r in result if r['kind'] == 'SSO/OIDC'], ['OK'])
        jar = http.cookiejar.CookieJar()
        opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
        page = opener.open(SELF + '/sso/sandbox/start', timeout=15)  # studio -> IdP authorize -> IdP login form
        html = page.read().decode()
        action = unescape(re.search(r'<form[^>]*action="([^"]+)"', html).group(1))
        form_url = urllib.parse.urljoin(page.geturl(), action)
        done = opener.open(form_url, data=urllib.parse.urlencode({'login': 'employee@example.com', 'password': 'sandbox-password'}).encode(), timeout=15)
        self.assertTrue(done.geturl().startswith(SELF), done.geturl())  # IdP -> studio callback -> studio home
        self.assertNotIn('sso_error', done.geturl())
        self.assertTrue(SecurityEvent.objects.filter(person=self.employee, action='SSO_LOGIN').exists())

    def test_alertmanager_webhook_creates_incident(self):
        p = REGISTRY['intake.alertmanager']
        PluginBinding.objects.create(organization=self.org, plugin_id='intake.alertmanager', plugin_version=p.version, manifest_digest=p.manifest()['digest'],
                                     configuration=dict(severity_label='severity', default_severity='MINOR', ci_label='instance'), enabled=True)
        ch = s.execute(self.manager, 'in_create', dict(code='AM-SBX', name='alertmanager', kind='EVENT', run_as_id=str(self.agent.id),
                                                       adapter='intake.alertmanager', min_severity='WARNING'), uuid.uuid4().hex, uuid.uuid4())[0]
        token = intake.issue_token(self.manager, ch['id'])
        with open('/shared/intake-url', 'w') as f: f.write(SELF + ch['endpoint'])
        with open('/shared/intake-token', 'w') as f: f.write(token)
        name = 'SandboxDown' + uuid.uuid4().hex[:6]
        http_json('POST', ALERTMANAGER + '/api/v2/alerts', [{'labels': {'alertname': name, 'severity': 'critical', 'instance': 'C1:9100'},
                                                             'annotations': {'summary': 'sandbox host down'}}])
        message = wait_for(lambda: IntakeMessage.objects.filter(channel_id=ch['id'], outcome='CREATED').first())
        self.assertIsNotNone(message, 'Alertmanager did not deliver the alert to the intake endpoint')
        self.assertEqual(Ticket.objects.get(id=message.ticket_id).incident.priority, 1)
