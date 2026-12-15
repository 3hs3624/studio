"""Application Designer and generated application screens (engine P3, ADR-013)."""
import uuid
from django.test import TestCase, override_settings
from .tests import Fixtures
from .test_objects import NoCodeHelpers
from .models import MetaApp, EntityDefinition, EntitySchemaVersion, EntityRecord, AuditEvent
from . import metadata


@override_settings(SECURE_SSL_REDIRECT=False)
class ApplicationTests(NoCodeHelpers, Fixtures, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.build_fixtures()

    def entity(self):
        entity = EntityDefinition.objects.create(organization=self.org, code='VENDOR_RISK', name='공급사 위험')
        EntitySchemaVersion.objects.create(organization=self.org, entity=entity, version=1, name='공급사 위험',
            fields=[{'key': 'vendor', 'label': '공급사', 'type': 'text', 'required': True}, {'key': 'score', 'label': '점수', 'type': 'integer', 'required': False},
                    {'key': 'grade', 'label': '등급', 'type': 'choice', 'options': ['A', 'B'], 'required': False}, {'key': 'watch', 'label': '관찰', 'type': 'boolean', 'required': False}],
            schema_digest='x', published_by=self.admin, reason='게시', request_id=uuid.uuid4())
        return entity

    def app(self, **extra):
        payload = dict(object='ENT_VENDOR_RISK', title='공급사 위험 관리', expected_version=0, reason='앱 생성')
        payload.update(extra)
        return self.post(self.admin, '/api/v1/metadata/apps/VRISK', payload)

    def test_system_apps_are_registered_and_open_native_screens(self):
        metadata.ensure(self.org)
        self.assertEqual(MetaApp.objects.filter(organization=self.org, kind='SYSTEM').count(), 12)
        self.client.force_login(self.manager.user)
        self.assertRedirects(self.client.get('/apps/INCIDENT'), '/work/incidents', fetch_redirect_response=False)
        codes = [a['code'] for a in self.client.get('/api/v1/apps').json()['items']]
        self.assertIn('CHANGE', codes)
        app = MetaApp.objects.get(organization=self.org, code='INCIDENT')
        problem = MetaApp.objects.get(organization=self.org, code='PROBLEM')  # layouts only for generated screens (ADR-017)
        from unittest.mock import patch
        from . import app_runtime
        with patch.dict(app_runtime.SCREENS):
            del app_runtime.SCREENS['PROBLEM']  # every system object has a generated screen now; keep the guard covered
            response = self.post(self.admin, '/api/v1/metadata/apps/PROBLEM', dict(title='문제', sections=[{'title': 'x', 'attributes': []}], expected_version=problem.row_version, reason='x'))
        self.assertEqual(response.status_code, 422)
        saved = self.ok(self.post(self.admin, '/api/v1/metadata/apps/INCIDENT', dict(title='장애 처리 앱', menu=False, expected_version=app.row_version, reason='이름')))
        self.assertEqual((saved['title'], saved['menu']), ('장애 처리 앱', False))
        metadata.sync(self.org)
        self.assertEqual(MetaApp.objects.get(organization=self.org, code='INCIDENT').title, '장애 처리 앱')  # sync keeps operator settings

    def test_generated_app_creates_lists_and_edits_records(self):
        self.entity()
        created = self.ok(self.app(), 201)
        self.assertEqual(created['list_columns'], ['vendor', 'score', 'grade', 'watch'])
        self.assertEqual(created['sections'][0]['attributes'], ['vendor', 'score', 'grade', 'watch'])
        self.assertEqual(self.app().status_code, 409)  # version 0 again
        record = self.ok(self.post(self.admin, '/api/v1/apps/VRISK/records', dict(values={'vendor': 'ACME', 'score': 3, 'grade': 'A', 'watch': True})), 201)
        self.assertEqual(record['code'], f"VRISK/{record['id']}")
        self.assertEqual(self.post(self.admin, '/api/v1/apps/VRISK/records', dict(values={'score': 1})).status_code, 422)  # vendor required
        self.client.force_login(self.admin.user)
        listing = self.client.get('/api/v1/apps/VRISK/records').json()
        self.assertEqual((listing['total'], listing['rows'][0]['values']), (1, ['ACME', 3, 'A', '예']))
        page = self.client.get('/apps/VRISK').content.decode()
        self.assertIn('ACME', page); self.assertIn('새로 등록', page)
        detail = self.client.get(f"/apps/VRISK/{record['id']}").content.decode()
        self.assertIn('기본 정보', detail); self.assertIn('value="ACME"', detail)
        self.assertEqual(self.client.get('/apps/VRISK/new').status_code, 200)
        updated = self.ok(self.post(self.admin, f"/api/v1/apps/VRISK/records/{record['id']}", dict(values={'score': 9}, expected_version=1)))
        self.assertEqual((updated['values']['score'], updated['values']['vendor'], updated['row_version']), (9, 'ACME', 2))
        self.assertEqual(self.post(self.admin, f"/api/v1/apps/VRISK/records/{record['id']}", dict(values={'score': 1}, expected_version=1)).status_code, 409)
        self.assertTrue(AuditEvent.objects.filter(action='ENTITY_RECORD_UPDATED').exists())
        self.assertEqual(self.client.get('/api/v1/apps/VRISK/records?q=acm').json()['total'], 1)
        self.assertEqual(self.client.get('/api/v1/apps/VRISK/records?q=zzz').json()['total'], 0)

    def test_layout_validation_and_physical_write_through(self):
        self.entity()
        self.assertEqual(self.app(list_columns=['nope']).status_code, 422)
        self.ok(self.app(), 201)
        app = MetaApp.objects.get(organization=self.org, code='VRISK')
        bad = self.post(self.admin, '/api/v1/metadata/apps/VRISK', dict(title='x', list_columns=['nope'], expected_version=app.row_version, reason='x'))
        self.assertEqual(bad.status_code, 422)
        twice = self.post(self.admin, '/api/v1/metadata/apps/VRISK', dict(title='x', sections=[{'title': 'a', 'attributes': ['vendor']}, {'title': 'b', 'attributes': ['vendor']}],
                                                                      expected_version=app.row_version, reason='x'))
        self.assertEqual(twice.status_code, 422)
        self.ok(self.post(self.admin, '/api/v1/metadata/apps/VRISK', dict(title='공급사', list_columns=['vendor'], sections=[{'title': '요약', 'attributes': ['vendor', 'score']}],
                                                                       expected_version=app.row_version, reason='배치')))
        self.assertEqual(self.post(self.admin, '/api/v1/metadata/apps/NOPE', dict(object='INCIDENT', title='x', expected_version=0, reason='x')).status_code, 422)
        self.ok(self.post(self.admin, '/api/v1/metadata/apply', dict(reason='구성 적용')))
        record = self.ok(self.post(self.admin, '/api/v1/apps/VRISK/records', dict(values={'vendor': 'Beta Corp', 'score': 2})), 201)
        self.ok(self.post(self.admin, f"/api/v1/apps/VRISK/records/{record['id']}", dict(values={'vendor': 'Gamma'}, expected_version=1)))
        from .test_physical import raw
        from . import physical
        self.assertEqual(raw('SELECT x_vendor, x_score FROM x_ent_vendor_risk WHERE id = %s', [physical._id(uuid.UUID(record['id']))]), [('Gamma', 2)])
        self.client.force_login(self.admin.user)
        self.assertEqual(self.client.get('/api/v1/apps/VRISK/records?q=gam').json()['total'], 1)  # physical text search
        self.assertEqual(self.client.get('/api/v1/apps/VRISK/records').json()['columns'], [{'key': 'vendor', 'label': '공급사'}])

    def test_app_roles_control_access(self):
        self.entity(); self.ok(self.app(), 201)
        self.client.force_login(self.employee.user)
        self.assertEqual(self.client.get('/apps/VRISK').status_code, 403)
        self.assertNotIn('VRISK', [a['code'] for a in self.client.get('/api/v1/apps').json()['items']])
        app = MetaApp.objects.get(organization=self.org, code='VRISK')
        self.ok(self.post(self.admin, '/api/v1/metadata/apps/VRISK', dict(title='공급사 위험 관리', roles=['AGENT'], expected_version=app.row_version, reason='역할')))
        self.ok(self.post(self.agent, '/api/v1/apps/VRISK/records', dict(values={'vendor': 'ACME'})), 201)
        self.assertEqual(self.post(self.employee, '/api/v1/apps/VRISK/records', dict(values={'vendor': 'ACME'})).status_code, 403)
        self.client.force_login(self.foreign.user)
        self.assertEqual(self.client.get('/api/v1/apps/VRISK/records').status_code, 404)
        self.assertEqual(EntityRecord.objects.filter(organization=self.org).count(), 1)

    def test_designer_console_renders(self):
        self.entity(); self.ok(self.app(), 201)
        self.client.force_login(self.admin.user)
        page = self.client.get('/console/apps/VRISK').content.decode()
        self.assertIn('애플리케이션 디자이너', page); self.assertIn('&quot;vendor&quot;', page)
        self.assertEqual(self.client.get('/console/apps').status_code, 200)
        self.client.force_login(self.employee.user)
        self.assertNotEqual(self.client.get('/console/apps').status_code, 200)
