"""Custom catalog objects in automation and security (engine P4, ADR-014)."""
import uuid
from django.test import TestCase, override_settings
from .tests import Fixtures
from .test_objects import NoCodeHelpers
from .models import EntityDefinition, EntitySchemaVersion, EntityRecord, AuditEvent, EscalationLog, ProcessRun
from . import objects

KEY = 'ENT_VENDOR_RISK'


@override_settings(SECURE_SSL_REDIRECT=False)
class CustomObjectTests(NoCodeHelpers, Fixtures, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.build_fixtures()
        from .models import RoleGrant
        RoleGrant.objects.create(organization=cls.org, person=cls.peer, role='SOLUTION_OPERATOR')  # independent workflow review

    def setUp(self):
        entity = EntityDefinition.objects.create(organization=self.org, code='VENDOR_RISK', name='공급사 위험')
        EntitySchemaVersion.objects.create(organization=self.org, entity=entity, version=1, name='공급사 위험',
            fields=[{'key': 'vendor', 'label': '공급사', 'type': 'text', 'required': True}, {'key': 'score', 'label': '점수', 'type': 'integer', 'required': False},
                    {'key': 'secret', 'label': '내부 메모', 'type': 'text', 'required': False}],
            schema_digest='x', published_by=self.admin, reason='게시', request_id=uuid.uuid4())
        self.ok(self.post(self.admin, '/api/v1/metadata/apps/VRISK', dict(object=KEY, title='공급사 위험', expected_version=0, reason='앱')), 201)

    def config(self, path, expected=200, **data):
        data.setdefault('expected_version', 0); data.setdefault('reason', '구성')
        response = self.post(self.admin, path, data)
        self.assertEqual(response.status_code, expected, response.content.decode())
        return response.json()

    def record(self, actor=None, **values):
        return self.ok(self.post(actor or self.admin, '/api/v1/apps/VRISK/records', dict(values=dict({'vendor': 'ACME'}, **values))), 201)

    def test_registry_fields_and_unknown_objects(self):
        self.assertTrue(objects.spec(KEY, self.org)['custom'])
        self.assertEqual(self.post(self.admin, '/api/v1/automation/actions', dict(code='X', name='x', object_key='ENT_NOPE', kind='START_WORKFLOW', params={}, active=True, expected_version=0, reason='x')).status_code, 404)
        keys = [f['key'] for f in objects.fields(self.org, KEY)]
        self.assertEqual(keys, ['created_by', 'created_at', 'updated_by', 'updated_at', 'vendor', 'score', 'secret'])
        self.assertIn(KEY, [o['key'] for o in objects.catalogue(self.org)])
        self.client.force_login(self.admin.user)
        for path in (f'/console/objects/{KEY}', '/console/automation/actions', '/console/conditions/new'):
            response = self.client.get(path)
            self.assertEqual(response.status_code, 200, path); self.assertIn(KEY, response.content.decode())
        self.config(f'/api/v1/object-config/{KEY}/attribute', expected=409, key='x', label='x', type='text', required=False, active=True)

    def test_actions_and_escalations_run_on_custom_objects(self):
        created = self.record(score=2)
        self.config('/api/v1/automation/actions', code='BUMP', name='점수 올림', object_key=KEY, kind='SET_ATTRIBUTE', params={'attribute': 'score', 'value': 9}, invocable=True, active=True)
        self.ok(self.post(self.admin, f"/api/v1/objects/{KEY}/{created['id']}/actions", dict(code='BUMP', values={})))
        record = EntityRecord.objects.get(id=created['id'])
        self.assertEqual((record.values['score'], record.row_version), (9, 2))
        self.assertTrue(AuditEvent.objects.filter(action='OBJECT_ATTRIBUTES_CHANGED', after_data__object_key=KEY).exists())
        self.config('/api/v1/conditions/save', code='LOW_SCORE', name='낮은 점수', object_key=KEY, expression={'field': 'score', 'op': 'lte', 'value': 3}, active=True)
        self.config('/api/v1/automation/actions', code='FLAG', name='표시', object_key=KEY, kind='SET_ATTRIBUTE', params={'attribute': 'secret', 'value': '검토 필요'}, active=True)
        self.config('/api/v1/automation/escalations', code='LOW', name='낮은 점수', object_key=KEY, active=True, interval_minutes=5, condition={'field': 'score', 'op': 'lte', 'value': 3},
                    points=[{'key': 'p', 'elapsed_attribute': 'created_at', 'elapsed_minutes': -5, 'actions': ['FLAG']}])
        low = self.record(score=1)
        fired = self.ok(self.post(self.admin, '/api/v1/automation/escalations/LOW/run', dict(reason='점검')))['fired']
        self.assertEqual(fired, 1)
        self.assertEqual(EntityRecord.objects.get(id=low['id']).values['secret'], '검토 필요')
        self.assertEqual(EscalationLog.objects.count(), 1)

    def test_row_hidden_and_readonly_restrictions_apply_to_the_app(self):
        visible = self.record(vendor='Open', score=1, secret='비밀-s1')
        self.ok(self.post(self.admin, '/api/v1/metadata/apply', dict(reason='구성 적용')))  # ROW conditions need exact (column) translation
        blocked = self.record(vendor='Blocked', score=9)
        base = f'/api/v1/object-config/{KEY}/restriction'
        self.config(base, code='HIGH_ROWS', kind='ROW', roles=['ORG_ADMIN'], condition={'field': 'score', 'op': 'gte', 'value': 5}, active=True)
        self.config(base, code='NO_SECRET', kind='HIDDEN', attribute='secret', roles=['ORG_ADMIN'], active=True)
        self.config(base, code='LOCK_SCORE', kind='READONLY', attribute='score', roles=['ORG_ADMIN'], active=True)
        self.client.force_login(self.admin.user)
        rows = self.client.get('/api/v1/apps/VRISK/records').json()['rows']
        self.assertEqual([r['id'] for r in rows], [visible['id']])
        self.assertEqual(self.client.get(f"/api/v1/apps/VRISK/records/{blocked['id']}").status_code, 404)
        detail = self.client.get(f"/api/v1/apps/VRISK/records/{visible['id']}").json()
        self.assertNotIn('secret', detail['values'])
        page = self.client.get(f"/apps/VRISK/{visible['id']}").content.decode()
        self.assertNotIn('비밀-s1', page); self.assertIn('data-value="vendor"', page); self.assertNotIn('data-value="score"', page)
        denied = self.post(self.admin, f"/api/v1/apps/VRISK/records/{visible['id']}", dict(values={'score': 3}, expected_version=1))
        self.assertEqual(denied.status_code, 403)
        self.ok(self.post(self.admin, f"/api/v1/apps/VRISK/records/{visible['id']}", dict(values={'vendor': 'Open 2', 'score': 1}, expected_version=1)))
        self.assertEqual(EntityRecord.objects.get(id=visible['id']).values['secret'], '비밀-s1')  # hidden value kept

    def test_workflow_auto_starts_on_custom_object_creation(self):
        graph = dict(start='start', object_key=KEY, fields=[dict(key='vendor', label='공급사', type='text', required=True)], nodes=[
            dict(key='start', label='시작', type='START', next='review'),
            dict(key='review', label='검토', type='TASK', selector=dict(kind='USER', ids=[str(self.agent.id)]), mode='ANY', field_keys=[], next='end'),
            dict(key='end', label='종료', type='END')])
        version = self.publish(graph)
        self.config(f'/api/v1/object-config/{KEY}/workflow', version_id=str(version.id), auto_start=True, active=True)
        created = self.record(vendor='Flow')
        run = ProcessRun.objects.get(object_key=KEY, object_id=created['id'])
        self.assertEqual(run.data['vendor'], 'Flow')
        self.client.force_login(self.admin.user)
        self.assertIn('워크플로우', self.client.get(f"/apps/VRISK/{created['id']}").content.decode())

    def test_review_fixes_redaction_context_and_choices(self):
        created = self.record(score=1, secret='비밀-s1')
        base = f'/api/v1/object-config/{KEY}/restriction'
        # condition on a base attribute (created_by) must see the full object context
        self.config(base, code='MINE_SECRET', kind='HIDDEN', attribute='secret', roles=[], condition={'field': 'created_by', 'op': 'eq', 'value': str(self.admin.id)}, active=True)
        self.client.force_login(self.admin.user)
        self.assertNotIn('secret', self.client.get(f"/api/v1/apps/VRISK/records/{created['id']}").json()['values'])
        saved = self.ok(self.post(self.admin, f"/api/v1/apps/VRISK/records/{created['id']}", dict(values={'vendor': 'ACME 2'}, expected_version=1)))
        self.assertNotIn('secret', saved['values'])  # update response is redacted too
        self.assertEqual(EntityRecord.objects.get(id=created['id']).values['secret'], '비밀-s1')
        # choice membership is enforced on object writes (actions, values endpoint)
        EntitySchemaVersion.objects.create(organization=self.org, entity=EntityDefinition.objects.get(code='VENDOR_RISK'), version=2, name='공급사 위험',
            fields=[{'key': 'vendor', 'label': '공급사', 'type': 'text', 'required': True}, {'key': 'grade', 'label': '등급', 'type': 'choice', 'options': ['A', 'B'], 'required': False}],
            schema_digest='y', published_by=self.admin, reason='게시', request_id=uuid.uuid4())
        bad = self.post(self.admin, f"/api/v1/objects/{KEY}/{created['id']}/values", dict(values={'grade': 'Z'}, expected_version=2))
        self.assertEqual(bad.status_code, 422, bad.content.decode())
        self.ok(self.post(self.admin, f"/api/v1/objects/{KEY}/{created['id']}/values", dict(values={'grade': 'A'}, expected_version=2)))
