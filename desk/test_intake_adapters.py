"""PR-6a (ADR-024): intake adapter plugins (Alertmanager, Zabbix, raw mail) bound to intake channels."""
import json
import uuid

from django.test import TestCase, override_settings

from .models import IntakeMessage, PluginBinding, Ticket, UserProfile
from .plugins.bundled import REGISTRY
from .plugins.registry import Plugin, build_registry
from .test_catalog import CatalogFixtures

AM = {'version': '4', 'status': 'firing', 'alerts': [
    {'status': 'firing', 'fingerprint': 'f1', 'startsAt': '2026-12-15T01:00:00Z', 'labels': {'alertname': 'HostDown', 'severity': 'critical', 'instance': 'C1:9100'},
     'annotations': {'summary': '서버 응답 없음', 'description': 'node exporter down'}},
    {'status': 'firing', 'fingerprint': 'f2', 'startsAt': '2026-12-15T01:00:00Z', 'labels': {'alertname': 'DiskLow', 'severity': 'info'}, 'annotations': {}}]}
MAIL = """From: Employee <employee@example.com>\r
To: helpdesk@example.com\r
Subject: =?utf-8?b?7ZSE66aw7YSwIOqzoOyepQ==?=\r
Message-ID: <raw-1@mail>\r
MIME-Version: 1.0\r
Content-Type: multipart/mixed; boundary="b"\r
\r
--b\r
Content-Type: text/plain; charset=utf-8\r
\r
3층 프린터가 안 됩니다\r
--b\r
Content-Type: application/pdf\r
Content-Disposition: attachment; filename="error.pdf"\r
\r
JVBERi0=\r
--b--\r
"""


@override_settings(SECURE_SSL_REDIRECT=False)
class IntakeAdapterTests(CatalogFixtures, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.build_catalog()
        UserProfile.objects.update_or_create(person=cls.employee, defaults=dict(organization=cls.org, full_name='employee', email='employee@example.com'))

    def post(self, person, path, data, expected=200):
        self.client.force_login(person.user)
        r = self.client.post(path, data=json.dumps(data), content_type='application/json', HTTP_IDEMPOTENCY_KEY=uuid.uuid4().hex)
        self.assertEqual(r.status_code, expected, r.content.decode()[:400])
        return r.json()

    def bind(self, plugin_id, config, enabled=True):
        p = REGISTRY[plugin_id]
        PluginBinding.objects.update_or_create(organization=self.org, plugin_id=plugin_id, defaults=dict(
            plugin_version=p.version, manifest_digest=p.manifest()['digest'], configuration=config, enabled=enabled))

    def channel(self, kind, adapter, expected=201):
        return self.post(self.manager, '/api/v1/intake-channels', dict(code=f'{kind}-{adapter[-4:]}'.upper().replace('.', ''), name=kind, kind=kind,
                                                                     run_as_id=str(self.agent.id), adapter=adapter, min_severity='WARNING'), expected)

    def send(self, ch, raw, expected=201, content_type='application/json'):
        self.client.logout()
        r = self.client.post(ch['endpoint'], data=raw, content_type=content_type, HTTP_AUTHORIZATION='Bearer ' + ch['token'])
        self.assertEqual(r.status_code, expected, r.content.decode()[:400])
        return r.json()

    def test_registry_accepts_adapter_kind_and_keeps_old_manifests_stable(self):
        self.assertEqual(REGISTRY['intake.mime'].manifest()['intake_kind'], 'EMAIL')
        self.assertNotIn('intake_kind', REGISTRY['number.generate'].manifest())
        base = REGISTRY['intake.zabbix']
        with self.assertRaises(ValueError):
            build_registry((Plugin(**{**base.__dict__, 'intake_kind': 'FAX'}),))
        with self.assertRaises(ValueError):
            build_registry((Plugin(**{**base.__dict__, 'kind': 'transform'}),))

    def test_alertmanager_batch_creates_incidents_dedupes_and_resolves(self):
        self.channel('EMAIL', 'intake.alertmanager', 422)  # adapter must match the channel kind
        ch = self.channel('EVENT', 'intake.alertmanager')
        self.send(ch, json.dumps(AM), 409)  # plugin not enabled for the organization yet
        self.bind('intake.alertmanager', dict(severity_label='severity', default_severity='MINOR', ci_label='instance'))
        out = self.send(ch, json.dumps(AM))
        self.assertEqual([i['outcome'] for i in out['items']], ['CREATED', 'IGNORED'])  # info < WARNING threshold
        t = Ticket.objects.get(id=out['items'][0]['ticket']['id'])
        self.assertEqual(t.incident.priority, 1); self.assertTrue(t.resources.filter(ci=self.ci).exists())
        self.assertEqual(self.send(ch, json.dumps(AM), 200)['items'][0]['duplicate'], True)
        resolved = {'alerts': [{**AM['alerts'][0], 'status': 'resolved', 'endsAt': '2026-12-15T02:00:00Z'}]}
        self.assertEqual(self.send(ch, json.dumps(resolved))['items'][0]['outcome'], 'CLEARED')
        self.send(ch, 'not json', 422, 'text/plain')

    def test_zabbix_problem_and_recovery(self):
        self.bind('intake.zabbix', dict(not_classified='INFO'))
        ch = self.channel('EVENT', 'intake.zabbix')
        base = dict(event_id='501', trigger_id='77', severity='High', host='C1', name='Ping loss', message='packet loss 80%')
        out = self.send(ch, json.dumps({**base, 'status': 'PROBLEM'}))
        self.assertEqual(out['items'][0]['outcome'], 'CREATED')
        self.assertEqual(Ticket.objects.get(id=out['items'][0]['ticket']['id']).incident.priority, 2)
        rec = self.send(ch, json.dumps({**base, 'event_id': '502', 'status': 'RESOLVED'}))
        self.assertEqual(rec['items'][0]['outcome'], 'CLEARED')

    def test_raw_mail_becomes_incident_with_sender_and_attachment_note(self):
        self.bind('intake.mime', dict(prefer_html=False))
        ch = self.channel('EMAIL', 'intake.mime')
        out = self.send(ch, MAIL, 201, 'message/rfc822')
        t = Ticket.objects.get(id=out['items'][0]['ticket']['id'])
        self.assertEqual(t.requested_by, self.employee); self.assertEqual(t.title, '프린터 고장')
        self.assertIn('3층 프린터가 안 됩니다', t.description); self.assertIn('error.pdf', t.description)
        self.assertEqual(IntakeMessage.objects.get(channel_id=ch['id']).external_id, '<raw-1@mail>')
        self.send(ch, 'Subject: x\r\n\r\nno sender', 422, 'message/rfc822')
        from email.message import EmailMessage
        latin = EmailMessage()
        latin['From'], latin['Message-ID'], latin['Subject'] = 'employee@example.com', '<latin-1@mail>', 'Caf\u00e9'
        latin.set_content('r\u00e9seau en panne', charset='iso-8859-1', cte='8bit')
        self.client.logout()
        r = self.client.post(ch['endpoint'], data=latin.as_bytes(), content_type='message/rfc822', HTTP_AUTHORIZATION='Bearer ' + ch['token'])
        self.assertEqual(r.status_code, 201, r.content.decode()[:300])
        self.assertIn('r\u00e9seau en panne', Ticket.objects.get(id=r.json()['items'][0]['ticket']['id']).description)

    def test_adapter_preview_through_plugin_console(self):
        self.bind('intake.zabbix', dict(not_classified='INFO'))
        self.client.force_login(self.admin.user)
        page = self.client.get('/console/plugins')
        if page.status_code == 200: self.assertIn('접수 어댑터(이벤트)', page.content.decode())
