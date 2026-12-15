import json, uuid
from django.test import TestCase, override_settings
from .tests import Fixtures
from .models import (RoleGrant, ProcessDefinition, ProcessRun, ObjectAttribute, ObjectExtension, AuditEvent,
                     CommonCodeGroup, CommonCodeItem, Ticket)


class NoCodeHelpers:
    """Publishing helpers shared by the no-code configuration tests."""
    def post(self, actor, path, data, key=None):
        self.client.force_login(actor.user)
        return self.client.post(path, json.dumps(data), content_type='application/json', HTTP_IDEMPOTENCY_KEY=key or uuid.uuid4().hex)

    def ok(self, response, status=200):
        self.assertEqual(response.status_code, status, response.content.decode())
        return response.json() if response.content else {}

    def publish(self, graph, kind='WORKFLOW'):
        code = 'P_' + uuid.uuid4().hex[:10]
        saved = self.ok(self.post(self.admin, '/api/v1/processes/save', dict(code=code, kind=kind, name='검증 ' + kind, graph=graph, active=True, expected_version=0, reason='구성')))
        definition = ProcessDefinition.objects.get(id=saved['id'])
        self.assertEqual(definition.validation_errors, [], definition.validation_errors)
        self.ok(self.post(self.peer, '/api/v1/processes/review/' + saved['id'], dict(expected_version=definition.row_version, reason='검토')))
        self.ok(self.post(self.admin, '/api/v1/processes/publish/' + saved['id'], dict(expected_version=definition.row_version, reason='게시')))
        definition.refresh_from_db()
        return definition.published

    def attribute(self, key, type_='text', object_key='INCIDENT', expected=200, **extra):
        payload = dict(key=key, label=key.upper(), type=type_, required=False, active=True, expected_version=0, reason='속성 추가')
        payload.update(extra)
        response = self.post(self.admin, f'/api/v1/object-config/{object_key}/attribute', payload)
        self.assertEqual(response.status_code, expected, response.content.decode())
        return response.json()

    def incident(self, actor=None):
        result = self.ok(self.post(actor or self.employee, '/api/v1/incidents', dict(title='접속 장애', description='연결 불가', impact=2, urgency=2)), 201)
        return Ticket.objects.get(id=result['id'])


@override_settings(SECURE_SSL_REDIRECT=False)
class ObjectConfigurationTests(NoCodeHelpers, Fixtures, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.build_fixtures()
        RoleGrant.objects.create(organization=cls.org, person=cls.peer, role='SOLUTION_OPERATOR')
        cls.codes = CommonCodeGroup.objects.create(organization=cls.org, code='IMPACT_AREA', name='영향 범위')
        for code in ('NETWORK', 'SERVER'):
            CommonCodeItem.objects.create(organization=cls.org, group=cls.codes, code=code, label=code)

    def values(self, actor, ticket, values, version, expected=200):
        response = self.post(actor, f'/api/v1/objects/INCIDENT/{ticket.id}/values', dict(values=values, expected_version=version))
        self.assertEqual(response.status_code, expected, response.content.decode())
        return response.json()

    def test_attribute_definition_rules(self):
        self.attribute('area', code_group_id=str(self.codes.id))
        self.attribute('status', expected=422)  # collides with a base attribute
        self.attribute('Bad-Key', expected=422)
        self.attribute('weight', type_='integer', options={'minimum': 0, 'maximum': 10})
        # type is immutable and edits need the current version
        changed = self.post(self.admin, '/api/v1/object-config/INCIDENT/attribute', dict(key='weight', label='가중치', type='text', required=False, active=True, expected_version=1, reason='변경'))
        self.assertEqual(changed.status_code, 422, changed.content)
        stale = self.post(self.admin, '/api/v1/object-config/INCIDENT/attribute', dict(key='weight', label='가중치', type='integer', required=False, active=True, expected_version=0, reason='변경'))
        self.assertEqual(stale.status_code, 409)
        self.assertEqual(ObjectAttribute.objects.get(key='area').options['code_group_id'], str(self.codes.id))
        # operators without config.manage cannot configure objects
        self.assertEqual(self.post(self.manager, '/api/v1/object-config/INCIDENT/attribute', dict(key='x1', label='x', type='text', required=False, active=True, expected_version=0, reason='r')).status_code, 403)
        self.assertEqual(self.post(self.admin, '/api/v1/object-config/NOPE/attribute', dict(key='x1', label='x', type='text', required=False, active=True, expected_version=0, reason='r')).status_code, 404)

    def test_extension_values_follow_object_permissions_and_domains(self):
        self.attribute('area', code_group_id=str(self.codes.id))
        self.attribute('weight', type_='integer', options={'minimum': 0, 'maximum': 10})
        ticket = self.incident()
        self.values(self.employee, ticket, {'area': 'NETWORK'}, 0, expected=403)  # requester is not staff
        self.values(self.manager, ticket, {'area': 'DESKTOP'}, 0, expected=422)  # outside the domain
        self.values(self.manager, ticket, {'weight': 11}, 0, expected=422)
        result = self.values(self.manager, ticket, {'area': 'NETWORK', 'weight': 3}, 0)
        self.assertEqual(result['version'], 1)
        self.values(self.manager, ticket, {'weight': 4}, 0, expected=409)
        self.values(self.manager, ticket, {'weight': None}, 1)
        row = ObjectExtension.objects.get(object_id=ticket.id)
        self.assertEqual(row.values, {'area': 'NETWORK'})
        self.assertTrue(AuditEvent.objects.filter(action='OBJECT_ATTRIBUTES_CHANGED', entity_id=ticket.id).exists())
        # other organizations never see the object
        self.assertEqual(self.post(self.foreign, f'/api/v1/objects/INCIDENT/{ticket.id}/values', dict(values={}, expected_version=1)).status_code, 404)
        # required attributes must be present once a user saves
        self.attribute('owner_note', required=True)
        self.values(self.manager, ticket, {'area': 'SERVER'}, 2, expected=422)
        self.values(self.manager, ticket, {'area': 'SERVER', 'owner_note': '확인'}, 2)

    def test_designed_screen_binding_controls_fields(self):
        self.attribute('area')
        self.attribute('note', type_='textarea')
        bad = self.publish(dict(fields=[dict(key='unknown', label='미정', type='text', required=False)], read_only=[], columns=2), 'SCREEN')
        self.assertEqual(self.post(self.admin, '/api/v1/object-config/INCIDENT/screen', dict(version_id=str(bad.id), expected_version=0, reason='연결')).status_code, 422)
        screen = self.publish(dict(fields=[dict(key='status', label='상태', type='text', required=False), dict(key='area', label='영역', type='text', required=False),
                                           dict(key='note', label='메모', type='textarea', required=False)], read_only=['note'], columns=2), 'SCREEN')
        self.ok(self.post(self.admin, '/api/v1/object-config/INCIDENT/screen', dict(version_id=str(screen.id), expected_version=0, reason='연결')))
        ticket = self.incident()
        self.values(self.manager, ticket, {'note': '읽기 전용'}, 0, expected=403)
        self.values(self.manager, ticket, {'area': '본사'}, 0)
        self.client.force_login(self.manager.user)
        page = self.client.get(f'/work/incidents/{ticket.id}')
        self.assertContains(page, '추가 정보')
        self.assertContains(page, '본사')

    def test_workflow_on_incident_auto_start_and_attribute_writeback(self):
        self.attribute('risk')
        fields = [dict(key='priority', label='우선순위', type='integer', required=True), dict(key='risk', label='위험', type='text', required=False)]
        graph = dict(start='start', object_key='INCIDENT', fields=fields, nodes=[
            dict(key='start', label='시작', type='START', next='check'),
            dict(key='check', label='우선순위', type='CONDITION', condition=dict(field='priority', op='lte', value=3), true='review', false='end'),
            dict(key='review', label='위험 검토', type='TASK', selector=dict(kind='USER', ids=[str(self.agent.id)]), mode='ANY', field_keys=['risk'], next='apply'),
            dict(key='apply', label='위험 반영', type='ACTION', action='SET_OBJECT_FIELD', field='risk', attribute='risk', next='end'),
            dict(key='end', label='종료', type='END')])
        version = self.publish(graph)
        # an object workflow cannot be started outside its object
        started = self.post(self.employee, '/api/v1/process-runs/start', dict(version_id=str(version.id), title='x', values={'priority': 1}))
        self.assertEqual(started.status_code, 422, started.content)
        self.ok(self.post(self.admin, '/api/v1/object-config/INCIDENT/workflow', dict(version_id=str(version.id), auto_start=True, active=True, expected_version=0, reason='연결')))
        ticket = self.incident()
        run = ProcessRun.objects.get(object_key='INCIDENT', object_id=ticket.id)
        self.assertEqual(run.data['priority'], 3)
        task = run.tasks.get(status='OPEN')
        self.ok(self.post(self.agent, f'/api/v1/process-runs/act/{run.id}', dict(expected_version=run.row_version, task_id=str(task.id), decision='COMPLETE', values={'risk': 'HIGH'}, reason='검토')))
        run.refresh_from_db()
        self.assertEqual(run.status, 'COMPLETED')
        self.assertEqual(ObjectExtension.objects.get(object_id=ticket.id).values, {'risk': 'HIGH'})
        # manual start is refused while... no run is active now, so it starts again; a second concurrent start is refused
        self.ok(self.post(self.manager, f'/api/v1/objects/INCIDENT/{ticket.id}/workflow', {}), 201)
        self.assertEqual(self.post(self.manager, f'/api/v1/objects/INCIDENT/{ticket.id}/workflow', {}).status_code, 409)

    def test_per_type_workflow_starts_for_matching_records_only(self):
        from .models import ProcessVariant
        graph = dict(start='start', object_key='INCIDENT', fields=[dict(key='priority', label='우선순위', type='integer', required=True)], nodes=[
            dict(key='start', label='시작', type='START', next='review'),
            dict(key='review', label='P3 검토', type='TASK', selector=dict(kind='USER', ids=[str(self.agent.id)]), mode='ANY', field_keys=[], next='end'),
            dict(key='end', label='종료', type='END')])
        version = self.publish(graph)
        ProcessVariant.objects.create(organization=self.org, object_key='INCIDENT', attribute='priority', value='3', name='P3 처리', workflow=version)
        ticket = self.incident()  # impact 2 + urgency 2 - 1 = priority 3
        self.assertEqual(ProcessRun.objects.get(object_key='INCIDENT', object_id=ticket.id).version_id, version.id)
        ProcessVariant.objects.filter(organization=self.org, object_key='INCIDENT').update(value='1')
        other = self.incident()
        self.assertFalse(ProcessRun.objects.filter(object_key='INCIDENT', object_id=other.id).exists())

    def test_workflow_binding_requires_matching_object_and_failed_auto_start_keeps_record(self):
        plain = self.publish(dict(start='start', fields=[], nodes=[dict(key='start', label='시작', type='START', next='end'), dict(key='end', label='종료', type='END')]))
        self.assertEqual(self.post(self.admin, '/api/v1/object-config/INCIDENT/workflow', dict(version_id=str(plain.id), auto_start=True, active=True, expected_version=0, reason='연결')).status_code, 422)
        needs = self.publish(dict(start='start', object_key='INCIDENT', fields=[dict(key='budget', label='예산', type='integer', required=True)],
                                  nodes=[dict(key='start', label='시작', type='START', next='end'), dict(key='end', label='종료', type='END')]))
        self.ok(self.post(self.admin, '/api/v1/object-config/INCIDENT/workflow', dict(version_id=str(needs.id), auto_start=True, active=True, expected_version=0, reason='연결')))
        ticket = self.incident()
        self.assertFalse(ProcessRun.objects.filter(object_id=ticket.id).exists())
        self.assertTrue(AuditEvent.objects.filter(action='OBJECT_WORKFLOW_START_FAILED', entity_id=ticket.id).exists())

    def test_set_object_field_validation(self):
        self.attribute('risk')
        bad = dict(start='start', fields=[dict(key='risk', label='위험', type='text', required=False)], nodes=[
            dict(key='start', label='시작', type='START', next='apply'),
            dict(key='apply', label='반영', type='ACTION', action='SET_OBJECT_FIELD', field='risk', attribute='risk', next='end'),
            dict(key='end', label='종료', type='END')])
        saved = self.ok(self.post(self.admin, '/api/v1/processes/save', dict(code='P_NO_OBJECT', kind='WORKFLOW', name='x', graph=bad, active=True, expected_version=0, reason='r')))
        self.assertTrue(ProcessDefinition.objects.get(id=saved['id']).validation_errors)
        bad['object_key'] = 'ASSET'  # attribute belongs to INCIDENT
        saved = self.ok(self.post(self.admin, '/api/v1/processes/save', dict(code='P_WRONG_OBJECT', kind='WORKFLOW', name='x', graph=bad, active=True, expected_version=0, reason='r')))
        self.assertTrue(ProcessDefinition.objects.get(id=saved['id']).validation_errors)

    def test_console_page_and_asset_panel(self):
        self.client.force_login(self.admin.user)
        self.assertEqual(self.client.get('/console/objects').status_code, 200)
        self.assertEqual(self.client.get('/console/objects/ASSET').status_code, 200)
        self.client.force_login(self.employee.user)
        self.assertNotEqual(self.client.get('/console/objects').status_code, 200)
        self.attribute('warranty_until', type_='date', object_key='ASSET')
        RoleGrant.objects.create(organization=self.org, person=self.manager, role='ASSET_MANAGER')
        response = self.post(self.manager, f'/api/v1/objects/ASSET/{self.asset.id}/values', dict(values={'warranty_until': '2027-12-31'}, expected_version=0))
        self.ok(response)
        self.client.force_login(self.manager.user)
        self.assertContains(self.client.get(f'/assets/{self.asset.id}'), '2027-12-31')
        config = self.client.get('/api/v1/object-config/ASSET')
        self.assertEqual(config.status_code, 403)
        self.client.force_login(self.admin.user)
        self.assertEqual([a['key'] for a in self.client.get('/api/v1/object-config/ASSET').json()['attributes']], ['warranty_until'])
