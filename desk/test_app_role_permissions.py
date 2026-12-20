"""App roles also allow the object's screen actions and value changes (K2, ADR-044)."""
from django.test import TestCase, override_settings
from .tests import Fixtures
from .test_objects import NoCodeHelpers
from .models import EntityRecord, MetaApp


@override_settings(SECURE_SSL_REDIRECT=False)
class AppRolePermissionTests(NoCodeHelpers, Fixtures, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.build_fixtures()

    def setUp(self):
        self.ok(self.post(self.admin, '/api/v1/metadata/standard-packages/install', dict(code='ACCESS_REQUEST_APP', expected_version=0, reason='설치')))
        self.ok(self.post(self.admin, '/api/v1/automation/actions', dict(code='AR_GRANT', name='부여 처리', object_key='ENT_ACCESS_REQUEST', kind='SET_ATTRIBUTE',
                                                                        params={'attribute': 'state', 'value': 'GRANTED'}, invocable=True, active=True, expected_version=0, reason='액션')))
        self.record = self.ok(self.post(self.agent, '/api/v1/apps/ACCESS_REQ/records', dict(values=dict(
            target_system='ERP', account='a', access_level='READ', justification='업무', valid_until='2030-01-01',
            approver=str(self.manager.id), state='REQUESTED'))), 201)

    def act(self, actor):
        return self.post(actor, f"/api/v1/objects/ENT_ACCESS_REQUEST/{self.record['id']}/actions", dict(code='AR_GRANT', values={}))

    def test_app_role_runs_screen_actions(self):
        page = self.client
        page.force_login(self.manager.user)
        self.assertContains(page.get(f"/apps/ACCESS_REQ/{self.record['id']}"), '부여 처리')
        self.ok(self.act(self.manager))
        self.assertEqual(EntityRecord.objects.get(id=self.record['id']).values['state'], 'GRANTED')

    def test_without_the_role_or_the_app(self):
        self.assertIn(self.act(self.employee).status_code, (403, 404))
        app = MetaApp.objects.get(organization=self.org, code='ACCESS_REQ')
        self.ok(self.post(self.admin, '/api/v1/metadata/apps/ACCESS_REQ', dict(title=app.title, active=False, expected_version=app.row_version, reason='중지')))
        self.assertEqual(self.act(self.manager).status_code, 403)  # the app no longer grants anything
        self.assertEqual(EntityRecord.objects.get(id=self.record['id']).values['state'], 'REQUESTED')
