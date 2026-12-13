from django.test import TestCase, SimpleTestCase, override_settings
from .tests import Fixtures
from .test_objects import NoCodeHelpers
from .models import RoleGrant, ProcessRun, ProcessDefinition, ConditionDefinition, ObjectExtension
from . import conditions
from .services import BusinessError

FIELDS = [dict(key='priority', label='우선순위', type='integer', required=False), dict(key='cost', label='금액', type='decimal', required=False, precision=10, scale=2),
          dict(key='title', label='제목', type='text', required=False), dict(key='due_on', label='기한', type='date', required=False),
          dict(key='promised_on', label='약속일', type='date', required=False)]


class EvaluatorTests(SimpleTestCase):
    def check(self, expr, data, expected):
        normalized = conditions.validate(expr, FIELDS, None)
        self.assertEqual(conditions.evaluate(normalized, data, FIELDS), expected, (expr, data))

    def test_legacy_semantics_unchanged(self):
        self.check({'field': 'priority', 'op': 'eq', 'value': 1}, {'priority': 1}, True)
        self.check({'field': 'priority', 'op': 'eq', 'value': 1}, {'priority': 1.0}, False)  # strict type match kept
        self.check({'field': 'cost', 'op': 'gt', 'value': '10.00'}, {'cost': '10.01'}, True)
        self.check({'field': 'title', 'op': 'empty'}, {}, True)
        self.check({'field': 'priority', 'op': 'in', 'value': [1, 2]}, {'priority': 3}, False)

    def test_compound_and_extended_operators(self):
        expr = {'all': [{'any': [{'field': 'priority', 'op': 'lte', 'value': 2}, {'field': 'title', 'op': 'contains', 'value': 'outage'}]},
                        {'not': {'field': 'cost', 'op': 'between', 'value': ['0', '100']}}]}
        self.check(expr, {'priority': 5, 'title': 'Major OUTAGE', 'cost': '150.00'}, True)
        self.check(expr, {'priority': 1, 'cost': '50.00'}, False)
        self.check({'field': 'title', 'op': 'starts_with', 'value': 'vpn'}, {'title': 'VPN down'}, True)
        self.check({'field': 'priority', 'op': 'not_in', 'value': [1, 2]}, {'priority': 3}, True)
        self.check({'field': 'title', 'op': 'not_empty'}, {'title': ''}, False)
        self.check({'field': 'due_on', 'op': 'gt', 'value_field': 'promised_on'}, {'due_on': '2026-12-20', 'promised_on': '2026-12-15'}, True)
        self.check({'field': 'due_on', 'op': 'gt', 'value_field': 'promised_on'}, {'due_on': '2026-12-20'}, False)  # missing never matches

    def test_validation_limits(self):
        for bad in ({'field': 'nope', 'op': 'eq', 'value': 1}, {'field': 'priority', 'op': 'regex', 'value': 'x'},
                    {'field': 'priority', 'op': 'contains', 'value': 'x'}, {'field': 'priority', 'op': 'eq', 'value': 'x'},
                    {'field': 'title', 'op': 'eq', 'value_field': 'priority'}, {'all': []}, {'all': [], 'any': []}):
            with self.assertRaises(BusinessError, msg=bad):
                conditions.validate(bad, FIELDS, None)
        deep = {'field': 'priority', 'op': 'eq', 'value': 1}
        for _ in range(8): deep = {'not': deep}
        with self.assertRaises(BusinessError):
            conditions.validate(deep, FIELDS, None)


@override_settings(SECURE_SSL_REDIRECT=False)
class ConditionLibraryTests(NoCodeHelpers, Fixtures, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.build_fixtures()
        RoleGrant.objects.create(organization=cls.org, person=cls.peer, role='SOLUTION_OPERATOR')

    def save(self, code, expression, object_key='', expected=200, version=0):
        response = self.post(self.admin, '/api/v1/conditions/save', dict(code=code, name=code, object_key=object_key, expression=expression, active=True, expected_version=version, reason='조건식'))
        self.assertEqual(response.status_code, expected, response.content.decode())
        return response.json()

    def test_library_references_cycles_and_preview(self):
        self.save('URGENT', {'field': 'priority', 'op': 'lte', 'value': 2}, 'INCIDENT')
        self.save('BAD_KEY', {'field': 'unknown', 'op': 'empty'}, 'INCIDENT', expected=422)
        self.save('URGENT_NETWORK', {'all': [{'ref': 'URGENT'}, {'field': 'title', 'op': 'contains', 'value': '망'}]}, 'INCIDENT')
        # editing URGENT to reference URGENT_NETWORK would create a cycle
        self.save('URGENT', {'ref': 'URGENT_NETWORK'}, 'INCIDENT', expected=422, version=1)
        self.assertEqual(self.post(self.manager, '/api/v1/conditions/save', dict(code='X', name='x', expression={'field': 'a', 'op': 'empty'}, active=True, expected_version=0, reason='r')).status_code, 403)
        ticket = self.incident()
        RoleGrant.objects.create(organization=self.org, person=self.admin, role='SERVICE_MANAGER')  # preview needs object visibility
        preview = self.ok(self.post(self.admin, '/api/v1/conditions/evaluate', dict(expression={'ref': 'URGENT'}, object_key='INCIDENT', object_id=str(ticket.id))))
        self.assertFalse(preview['result'])  # impact 2 + urgency 2 -> priority 3
        preview = self.ok(self.post(self.admin, '/api/v1/conditions/evaluate', dict(expression={'ref': 'URGENT'}, object_key='INCIDENT', values={'priority': 1})))
        self.assertTrue(preview['result'])
        self.client.force_login(self.admin.user)
        self.assertEqual(self.client.get('/console/conditions/URGENT').status_code, 200)

    def test_workflow_compound_condition_snapshots_reference(self):
        self.save('BIG', {'field': 'cost', 'op': 'gte', 'value': 100})
        fields = [dict(key='cost', label='금액', type='integer', required=True), dict(key='kind', label='유형', type='text', required=True)]
        graph = dict(start='start', fields=fields, nodes=[
            dict(key='start', label='시작', type='START', next='route'),
            dict(key='route', label='분기', type='CONDITION', condition={'any': [{'ref': 'BIG'}, {'field': 'kind', 'op': 'in', 'value': ['SERVER', 'NETWORK']}]}, true='work', false='end'),
            dict(key='work', label='검토', type='TASK', selector=dict(kind='USER', ids=[str(self.agent.id)]), mode='ANY', next='end'),
            dict(key='end', label='종료', type='END')])
        version = self.publish(graph)
        route = next(n for n in version.graph['nodes'] if n['key'] == 'route')
        self.assertEqual(route['condition']['any'][0]['snapshot'], {'field': 'cost', 'op': 'gte', 'value': 100})
        # changing the library after publication does not change the published graph
        self.save('BIG', {'field': 'cost', 'op': 'gte', 'value': 1}, version=1)

        def start(values):
            result = self.ok(self.post(self.employee, '/api/v1/process-runs/start', dict(version_id=str(version.id), title='검증', values=values)), 201)
            return ProcessRun.objects.get(id=result['id'])
        self.assertEqual(start({'cost': 5, 'kind': 'DESKTOP'}).status, 'COMPLETED')
        self.assertEqual(start({'cost': 5, 'kind': 'SERVER'}).tasks.count(), 1)
        self.assertEqual(start({'cost': 150, 'kind': 'DESKTOP'}).tasks.count(), 1)

    def test_conditional_ui_on_workflow_task_is_enforced(self):
        fields = [dict(key='category', label='분류', type='text', required=False),
                  dict(key='reason', label='사유', type='text', required=False, required_when={'field': 'category', 'op': 'eq', 'value': 'EMERGENCY'}),
                  dict(key='secret', label='내부값', type='text', required=False, visible_when={'field': 'category', 'op': 'eq', 'value': 'INTERNAL'})]
        graph = dict(start='start', fields=fields, nodes=[
            dict(key='start', label='시작', type='START', next='work'),
            dict(key='work', label='작성', type='TASK', selector=dict(kind='USER', ids=[str(self.agent.id)]), mode='ANY', field_keys=['category', 'reason', 'secret'], next='end'),
            dict(key='end', label='종료', type='END')])
        version = self.publish(graph)
        result = self.ok(self.post(self.employee, '/api/v1/process-runs/start', dict(version_id=str(version.id), title='검증', values={})), 201)
        run = ProcessRun.objects.get(id=result['id']); task = run.tasks.get()
        act = lambda values, version_: self.post(self.agent, f'/api/v1/process-runs/act/{run.id}', dict(expected_version=version_, task_id=str(task.id), decision='COMPLETE', values=values, reason='처리'))
        # hidden field cannot be written; emergency requires a reason
        self.assertEqual(act({'category': 'EMERGENCY', 'secret': 'x'}, run.row_version).status_code, 422)
        run.refresh_from_db()
        self.assertEqual(act({'category': 'EMERGENCY'}, run.row_version).status_code, 422)
        run.refresh_from_db()
        self.ok(act({'category': 'EMERGENCY', 'reason': '서버 다운'}, run.row_version))
        run.refresh_from_db()
        self.assertEqual(run.status, 'COMPLETED')

    def test_conditional_ui_on_object_screen(self):
        self.attribute('category')
        self.attribute('approval_note')
        screen = self.publish(dict(fields=[dict(key='priority', label='우선순위', type='integer', required=False), dict(key='category', label='분류', type='text', required=False),
                                           dict(key='approval_note', label='승인 메모', type='text', required=False,
                                                required_when={'field': 'category', 'op': 'eq', 'value': 'MAJOR'},
                                                readonly_when={'field': 'priority', 'op': 'gte', 'value': 5})], read_only=[], columns=2), 'SCREEN')
        self.ok(self.post(self.admin, '/api/v1/object-config/INCIDENT/screen', dict(version_id=str(screen.id), expected_version=0, reason='연결')))
        ticket = self.incident()
        path = f'/api/v1/objects/INCIDENT/{ticket.id}/values'
        self.assertEqual(self.post(self.manager, path, dict(values={'category': 'MAJOR'}, expected_version=0)).status_code, 422)
        self.ok(self.post(self.manager, path, dict(values={'category': 'MAJOR', 'approval_note': '승인'}, expected_version=0)))
        self.assertEqual(ObjectExtension.objects.get(object_id=ticket.id).values['approval_note'], '승인')
