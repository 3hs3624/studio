"""No-code pilot applications delivered as standard packages (J2, docs/no-code-pilot-apps.md): access requests and vulnerability remediation.

Both apps are configuration only (entity, conditions, templates, actions, escalation, lists, app). The tests run the
business scenario end to end through the generic APIs to prove no product code is needed.
"""
from datetime import timedelta
from django.test import TestCase, override_settings
from django.utils import timezone
from .tests import Fixtures
from .test_objects import NoCodeHelpers
from .models import Notification, EntityRecord, Escalation
from . import automation


@override_settings(SECURE_SSL_REDIRECT=False)
class NoCodePilotAppTests(NoCodeHelpers, Fixtures, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.build_fixtures()

    def setUp(self):
        for code in ('ACCESS_REQUEST_APP', 'VULN_REMEDIATION_APP'):
            result = self.ok(self.post(self.admin, '/api/v1/metadata/standard-packages/install', dict(code=code, expected_version=0, reason='실증 앱 설치')))
            self.assertTrue(result['applied'], result)

    def day(self, offset):
        return (timezone.localdate() + timedelta(days=offset)).isoformat()

    def listing(self, key, code):
        self.client.force_login(self.admin.user)
        response = self.client.get(f'/api/v1/objects/{key}/lists/{code}')
        self.assertEqual(response.status_code, 200, response.content.decode())
        return response.json()

    def escalate(self, code, days_later=0):
        Escalation.objects.filter(organization=self.org, code=code).update(next_run_at=None)
        automation.run_due(now=timezone.now() + timedelta(days=days_later))

    def notices(self, person, template):
        return Notification.objects.filter(recipient=person, template__code=template).count()

    def test_access_request_flow(self):
        created = self.ok(self.post(self.agent, '/api/v1/apps/ACCESS_REQ/records', dict(values=dict(
            target_system='ERP', account='agent01', access_level='ADMIN', justification='월말 결산 지원',
            valid_until=self.day(5), approver=str(self.manager.id), state='REQUESTED'))), 201)
        self.assertEqual(self.post(self.agent, '/api/v1/apps/ACCESS_REQ/records', dict(values=dict(target_system='ERP'))).status_code, 422)
        self.assertEqual(self.listing('ENT_ACCESS_REQUEST', 'AR_PENDING')['total'], 1)
        # The approver named on the request is notified, then reminded daily while it waits.
        self.escalate('AR_APPROVAL')
        self.assertEqual(self.notices(self.manager, 'AR_APPROVAL_REQUEST'), 1)
        self.escalate('AR_APPROVAL', days_later=1)
        self.assertEqual(self.notices(self.manager, 'AR_APPROVAL_REQUEST'), 2)
        note = Notification.objects.filter(recipient=self.manager, template__code='AR_APPROVAL_REQUEST').first()
        self.assertIn('ERP', note.subject); self.assertIn('agent01', note.subject)
        # Granted, then the validity period passes: the escalation revokes it and tells the approver.
        record = EntityRecord.objects.get(id=created['id'])
        self.ok(self.post(self.manager, f"/api/v1/apps/ACCESS_REQ/records/{created['id']}", dict(values=dict(state='GRANTED', decision_note='승인'), expected_version=record.row_version)))
        self.assertEqual(self.listing('ENT_ACCESS_REQUEST', 'AR_PENDING')['total'], 0)
        self.assertEqual(self.listing('ENT_ACCESS_REQUEST', 'AR_GRANTED')['total'], 1)
        self.escalate('AR_EXPIRY')
        self.assertEqual(self.notices(self.manager, 'AR_EXPIRED_NOTICE'), 0)  # still valid
        self.escalate('AR_EXPIRY', days_later=7)
        self.assertEqual(self.notices(self.manager, 'AR_EXPIRED_NOTICE'), 1)
        self.client.force_login(self.manager.user)
        self.assertEqual(self.client.get(f"/api/v1/apps/ACCESS_REQ/records/{created['id']}").json()['values']['state'], 'REVOKED')
        self.assertEqual(self.listing('ENT_ACCESS_REQUEST', 'AR_GRANTED')['total'], 0)

    def test_vulnerability_deadlines(self):
        def report(title, severity, due, state='OPEN'):
            return self.ok(self.post(self.admin, '/api/v1/apps/SEC_VULN/records', dict(values=dict(
                title=title, target='웹 서버 WEB-01', severity=severity, due_date=due, owner=str(self.agent.id), state=state))), 201)
        report('OpenSSL 취약점', 'CRITICAL', self.day(2))
        report('오래된 TLS 설정', 'MEDIUM', self.day(-3))
        report('조치 완료 건', 'HIGH', self.day(-10), state='FIXED')
        self.assertEqual(self.listing('ENT_SEC_VULN', 'VULN_OPEN')['total'], 2)
        self.assertEqual(self.listing('ENT_SEC_VULN', 'VULN_SEVERE')['total'], 1)
        self.escalate('VULN_DEADLINE')
        # due in 2 days -> due-soon notice; 3 days overdue -> overdue notice; fixed item -> nothing
        self.assertEqual(self.notices(self.agent, 'VULN_DUE_SOON'), 2)  # the overdue one also passed its due-soon point
        self.assertEqual(self.notices(self.agent, 'VULN_OVERDUE'), 1)
        self.escalate('VULN_DEADLINE')  # repeat interval (1 day) not reached
        self.assertEqual(self.notices(self.agent, 'VULN_OVERDUE'), 1)
        self.escalate('VULN_DEADLINE', days_later=4)  # days later: repeated for the overdue item, and the other item is overdue now
        self.assertEqual(self.notices(self.agent, 'VULN_OVERDUE'), 3)

    def test_pages_render(self):
        self.client.force_login(self.admin.user)
        for path in ('/apps/ACCESS_REQ', '/apps/ACCESS_REQ/new', '/apps/SEC_VULN', '/apps/SEC_VULN/new'):
            response = self.client.get(path)
            self.assertEqual(response.status_code, 200, path)
        self.assertIn('조치 기한', self.client.get('/apps/SEC_VULN/new').content.decode())

    def test_vulnerability_formulas_fill_deadline_and_require_fix_date(self):
        """R6 (ADR-061): the pilot app's deadline rule and completion check become formulas instead of manual entry."""
        from .models import EntityDefinition
        entity = EntityDefinition.objects.get(organization=self.org, code='SEC_VULN')
        fields = []
        for f in entity.draft_fields:
            f = dict(f)
            if f['key'] == 'due_date': f['default_formula'] = "ADD_DAYS(TODAY(), 7 if severity == 'CRITICAL' else 30)"
            if f['key'] == 'fixed_on':
                f['required_when'] = "state == 'FIXED'"
                f['validation'] = {'expression': 'value <= TODAY()', 'message': '조치 완료일은 오늘 이후일 수 없습니다.'}
            fields.append(f)
        self.ok(self.post(self.admin, '/api/v1/admin/entities', dict(code='SEC_VULN', name=entity.name, fields=fields, expected_version=entity.row_version, reason='수식 적용')))
        entity.refresh_from_db()
        self.ok(self.post(self.admin, f'/api/v1/admin/entities/{entity.id}/publish', dict(expected_version=entity.row_version, reason='게시')), 201)
        def report(severity, **extra):
            return self.post(self.admin, '/api/v1/apps/SEC_VULN/records', dict(values=dict(
                **dict(dict(title='취약점', target='WEB-01', severity=severity, owner=str(self.agent.id), state='OPEN'), **extra))))
        self.assertEqual(self.ok(report('CRITICAL'), 201)['values']['due_date'], self.day(7))
        self.assertEqual(self.ok(report('LOW'), 201)['values']['due_date'], self.day(30))
        self.assertEqual(self.ok(report('LOW', due_date=self.day(3)), 201)['values']['due_date'], self.day(3))  # entered value wins
        self.assertEqual(report('HIGH', **{'state': 'FIXED'}).json()['error']['code'], 'REQUIRED_FIELD')
        self.assertEqual(report('HIGH', state='FIXED', fixed_on=self.day(1)).json()['error']['code'], 'VALIDATION_RULE')
        self.ok(report('HIGH', state='FIXED', fixed_on=self.day(0)), 201)
