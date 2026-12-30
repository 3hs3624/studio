"""PR-6g (ADR-030): no-code ITSM rule tables (priority matrix, transfer routes)."""
import json
import uuid

from django.test import TestCase, override_settings

from . import itsm_flow, itsm_rules as rules
from . import test_itsm_flow as tf
from .models import Incident, PriorityRule, RequestPriority, RoleGrant, Ticket, TransferRoute
from .test_catalog import CatalogFixtures

GRID = [[1, 1, 2], [2, 3, 4], [3, 4, 5]]


@override_settings(SECURE_SSL_REDIRECT=False)
class ItsmRuleTests(CatalogFixtures, TestCase):
    setUpTestData = tf.ItsmFlowTests.__dict__['setUpTestData']
    call, itsm, incident = tf.ItsmFlowTests.__dict__['call'], tf.ItsmFlowTests.__dict__['itsm'], tf.ItsmFlowTests.__dict__['incident']
    request_in_progress, started_incident = tf.ItsmFlowTests.__dict__['request_in_progress'], tf.ItsmFlowTests.__dict__['started_incident']

    def post(self, person, path, data, expected=200):
        self.client.force_login(person.user)
        r = self.client.post(path, data=json.dumps(data), content_type='application/json', HTTP_IDEMPOTENCY_KEY=uuid.uuid4().hex)
        self.assertEqual(r.status_code, expected, r.content.decode()[:400])
        return r.json()

    def test_default_matrix_keeps_built_in_rule(self):
        self.assertEqual(rules.matrix(self.org, 'INCIDENT'), [[1, 2, 3], [2, 3, 4], [3, 4, 5]])
        self.assertEqual(rules.priority(self.org, 'SERVICE_REQUEST', 2, 3), 4)
        t = self.incident()
        self.assertEqual(Incident.objects.get(ticket_id=t['id']).priority, 2)  # impact 2, urgency 1

    def test_priority_matrix_drives_incident_and_request_priority(self):
        path = '/api/v1/itsm-rules/priority'
        self.post(self.agent, path, {'process': 'INCIDENT', 'matrix': GRID, 'reason': '운영 기준'}, 403)
        self.post(self.manager, path, {'process': 'INCIDENT', 'matrix': [[1, 2], [3, 4]], 'reason': 'x'}, 422)
        self.post(self.manager, path, {'process': 'INCIDENT', 'matrix': [[0, 1, 2]] * 3, 'reason': 'x'}, 422)
        self.post(self.manager, path, {'process': 'PROBLEM', 'matrix': GRID, 'reason': 'x'}, 422)
        out = self.post(self.manager, path, {'process': 'INCIDENT', 'matrix': [[1, 1, 2], [1, 3, 4], [3, 4, 5]], 'reason': '운영 기준'})
        self.assertEqual(out['matrix'][1][0], 1)
        self.assertEqual(PriorityRule.objects.filter(organization=self.org, process='INCIDENT').count(), 9)
        t = self.incident()  # impact 2, urgency 1 -> P1 by the saved matrix (built-in rule would give P2)
        self.assertEqual(Incident.objects.get(ticket_id=t['id']).priority, 1)
        self.post(self.manager, path, {'process': 'SERVICE_REQUEST', 'matrix': [[5, 5, 5]] * 3, 'reason': '요청은 낮게'})
        r = self.request_in_progress()
        Ticket.objects.filter(id=r['id']).update(status='APPROVED')  # 접수: later only [우선순위 조정] changes it
        out = self.post(self.agent, f"/api/v1/requests/{r['id']}/priority", {'impact': 1, 'urgency': 1, 'expected_version': r['version']})
        self.assertEqual(out['priority'], 5)
        self.assertEqual(RequestPriority.objects.get(ticket_id=r['id']).priority, 5)
        self.client.force_login(self.manager.user)
        got = self.client.get('/api/v1/itsm-rules').json()
        self.assertEqual(got['priority']['SERVICE_REQUEST'], [[5, 5, 5]] * 3)

    def test_inactive_route_is_hidden_and_refused(self):
        t = self.started_incident()
        obj = Ticket.objects.get(id=t['id'])
        self.assertIn('PROBLEM', itsm_flow.transfer_targets(self.agent, 'INCIDENT', obj))
        path = '/api/v1/itsm-rules/routes'
        base = {'source': 'INCIDENT', 'target': 'PROBLEM', 'from_statuses': ['IN_PROGRESS'], 'reason': '문제는 별도 접수'}
        self.post(self.agent, path, {**base, 'active': False, 'expected_version': 0}, 403)
        self.post(self.manager, path, {**base, 'source': 'CHANGE', 'active': False, 'expected_version': 0}, 422)
        self.post(self.manager, path, {**base, 'target': 'INCIDENT', 'active': False, 'expected_version': 0}, 422)
        self.post(self.manager, path, {**base, 'from_statuses': ['NEW'], 'active': False, 'expected_version': 0}, 422)
        self.post(self.manager, path, {**base, 'from_statuses': [], 'active': False, 'expected_version': 0}, 422)
        out = self.post(self.manager, path, {**base, 'active': False, 'expected_version': 0})
        self.assertEqual((out['active'], out['version']), (False, 1))
        self.post(self.manager, path, {**base, 'active': True, 'expected_version': 0}, 409)  # stale version
        self.assertNotIn('PROBLEM', itsm_flow.transfer_targets(self.agent, 'INCIDENT', obj))
        self.itsm(self.agent, 'itsm_transfer', 'INCIDENT', t, expected='INVALID_TRANSFER', to='PROBLEM', group_id=str(self.group.id), reason='x')
        self.assertIn('CHANGE', itsm_flow.transfer_targets(self.agent, 'INCIDENT', obj))  # other routes untouched

    def test_narrowed_statuses_refuse_transfer(self):
        t = self.started_incident()
        self.post(self.manager, '/api/v1/itsm-rules/routes', {'source': 'INCIDENT', 'target': 'CHANGE', 'active': True,
                                                               'from_statuses': ['ASSIGNED'], 'expected_version': 0, 'reason': '처리 전에만'})
        self.assertEqual(TransferRoute.objects.get(organization=self.org, source_key='INCIDENT', target_key='CHANGE').from_statuses, ['ASSIGNED'])
        self.assertNotIn('CHANGE', itsm_flow.transfer_targets(self.agent, 'INCIDENT', Ticket.objects.get(id=t['id'])))
        self.itsm(self.agent, 'itsm_transfer', 'INCIDENT', t, expected='INVALID_STATE', to='CHANGE', change_type='NORMAL',
                  group_id=str(self.group.id), reason='x')

    def test_console_page(self):
        self.client.force_login(self.agent.user)
        self.assertEqual(self.client.get('/console/itsm-rules').status_code, 403)
        RoleGrant.objects.create(organization=self.org, person=self.manager, role='SOLUTION_OPERATOR')  # console entry
        self.client.force_login(self.manager.user)
        page = self.client.get('/console/itsm-rules').content.decode()
        self.assertIn('data-matrix="matrix"', page)
        self.assertIn('ITSM 규칙', page)
        self.assertEqual(len(rules.routes(self.org)), 8)
