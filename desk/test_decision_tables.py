"""H1 (ADR-036): generic decision tables for priority, assignment with load balancing and transfer permission."""
import json
import uuid

from django.test import TestCase, override_settings

from . import decision_tables as dt, itsm_flow, itsm_rules, services as s
from . import test_itsm_flow as tf
from .models import AssignmentRule, DecisionTable, Department, Incident, Membership, Notification, Ticket, WorkAssignment
from .test_catalog import CatalogFixtures


@override_settings(SECURE_SSL_REDIRECT=False)
class DecisionTableTests(CatalogFixtures, TestCase):
    setUpTestData = tf.ItsmFlowTests.__dict__['setUpTestData']
    call, itsm = tf.ItsmFlowTests.__dict__['call'], tf.ItsmFlowTests.__dict__['itsm']
    request_in_progress, started_incident = tf.ItsmFlowTests.__dict__['request_in_progress'], tf.ItsmFlowTests.__dict__['started_incident']

    def send(self, person, method, path, data, expected=200):
        self.client.force_login(person.user)
        r = getattr(self.client, method)(path, data=json.dumps(data), content_type='application/json', HTTP_IDEMPOTENCY_KEY=uuid.uuid4().hex)
        self.assertEqual(r.status_code, expected, r.content.decode()[:400])
        return r.json()

    def table(self, purpose, key, rows, active=True, code=None):
        out = self.send(self.manager, 'post', '/api/v1/decision-tables',
                        {'code': code or f'T_{uuid.uuid4().hex[:8].upper()}', 'name': '시험', 'object_key': key, 'purpose': purpose, 'rows': rows}, 201)
        if active:
            out = self.send(self.manager, 'patch', f"/api/v1/decision-tables/{out['id']}", {'active': True, 'reason': '적용', 'expected_version': out['version']})
        return out

    def incident(self, title='프린터 고장', description='출력이 안 됩니다', impact=2, urgency=2, who=None):
        return self.call(who or self.employee, 'create', {'title': title, 'description': description, 'impact': impact, 'urgency': urgency})

    def test_validation_permissions_and_single_active_table(self):
        base = {'code': 'INC_P', 'name': '장애 우선순위', 'object_key': 'INCIDENT', 'purpose': 'PRIORITY'}
        self.send(self.agent, 'post', '/api/v1/decision-tables', base, 403)
        self.send(self.manager, 'post', '/api/v1/decision-tables', {**base, 'code': 'bad'}, 422)
        self.send(self.manager, 'post', '/api/v1/decision-tables', {**base, 'purpose': 'PRIORITY', 'object_key': 'PROBLEM'}, 422)
        self.send(self.manager, 'post', '/api/v1/decision-tables', {**base, 'purpose': 'X'}, 422)
        err = self.send(self.manager, 'post', '/api/v1/decision-tables', {**base, 'rows': [{'when': None, 'then': {'priority': 9}}]}, 422)
        self.assertIn('1행', err['error']['message'])
        self.send(self.manager, 'post', '/api/v1/decision-tables', {**base, 'rows': [{'when': {'field': 'nope', 'op': 'eq', 'value': 1}, 'then': {'priority': 1}}]}, 422)
        self.send(self.manager, 'post', '/api/v1/decision-tables', {**base, 'code': 'A1', 'purpose': 'ASSIGNMENT', 'rows': [{'then': {'group_id': str(uuid.uuid4())}}]}, 422)
        self.send(self.manager, 'post', '/api/v1/decision-tables', {**base, 'code': 'A1', 'purpose': 'ASSIGNMENT',
                                                                     'rows': [{'then': {'group_id': str(self.group.id), 'strategy': 'ROUND_ROBIN', 'assignee_id': str(self.agent.id)}}]}, 422)
        first = self.send(self.manager, 'post', '/api/v1/decision-tables', base, 201)
        self.assertFalse(first['active'])
        self.send(self.manager, 'post', '/api/v1/decision-tables', base, 409)  # duplicate code
        first = self.send(self.manager, 'patch', f"/api/v1/decision-tables/{first['id']}", {'active': True, 'reason': '적용', 'expected_version': first['version']})
        second = self.send(self.manager, 'post', '/api/v1/decision-tables', {**base, 'code': 'INC_P2'}, 201)
        out = self.send(self.manager, 'patch', f"/api/v1/decision-tables/{second['id']}", {'active': True, 'reason': '적용', 'expected_version': second['version']}, 409)
        self.assertEqual(out['error']['code'], 'ACTIVE_EXISTS')
        self.send(self.manager, 'patch', f"/api/v1/decision-tables/{first['id']}", {'active': False, 'reason': 'x', 'expected_version': 1}, 409)  # stale

    def test_priority_table_decides_first_and_falls_back_to_the_matrix(self):
        self.table('PRIORITY', 'INCIDENT', [
            {'label': 'VIP 메일', 'when': {'all': [{'field': 'title', 'op': 'contains', 'value': '메일'}, {'field': 'urgency', 'op': 'lte', 'value': 2}]}, 'then': {'priority': 1}}])
        hit = self.incident(title='메일 발송 안 됨')
        self.assertEqual(Incident.objects.get(ticket_id=hit['id']).priority, 1)
        miss = self.incident(title='프린터')
        self.assertEqual(Incident.objects.get(ticket_id=miss['id']).priority, 3)  # 2 + 2 - 1 from the built-in matrix
        self.table('PRIORITY', 'SERVICE_REQUEST', [{'label': '노트북 항목은 낮게', 'when': {'field': 'catalog_item', 'op': 'not_empty'}, 'then': {'priority': 5}}])
        r = self.request_in_progress()
        Ticket.objects.filter(id=r['id']).update(status='APPROVED')  # 접수: later only [우선순위 조정] changes it
        self.client.force_login(self.agent.user)
        out = self.client.post(f"/api/v1/requests/{r['id']}/priority", data=json.dumps({'impact': 1, 'urgency': 1, 'expected_version': r['version']}),
                               content_type='application/json', HTTP_IDEMPOTENCY_KEY=uuid.uuid4().hex).json()
        self.assertEqual(out['priority'], 5)

    def test_imported_priority_matrix_is_equivalent(self):
        grid = [[1, 1, 2], [1, 3, 4], [3, 4, 5]]
        self.send(self.manager, 'post', '/api/v1/itsm-rules/priority', {'process': 'INCIDENT', 'matrix': grid, 'reason': '운영 기준'})
        out = self.send(self.manager, 'post', '/api/v1/decision-tables/import', {'code': 'INC_PRI', 'name': '가져옴', 'object_key': 'INCIDENT', 'purpose': 'PRIORITY'}, 201)
        self.assertEqual((len(out['rows']), out['active']), (9, False))
        legacy = {(i, u): itsm_rules.priority(self.org, 'INCIDENT', i, u) for i in (1, 2, 3) for u in (1, 2, 3)}
        self.send(self.manager, 'patch', f"/api/v1/decision-tables/{out['id']}", {'active': True, 'reason': '전환', 'expected_version': out['version']})
        for (i, u), level in legacy.items():
            self.assertEqual(dt.priority(self.org, 'INCIDENT', i, u), level, (i, u))

    def test_imported_assignment_rules_assign_like_the_fixed_rules(self):
        dept = Department.objects.create(organization=self.org, code='NET', name='네트워크팀')
        type(self.employee).objects.filter(id=self.peer.id).update(department=dept)
        AssignmentRule.objects.create(organization=self.org, name='메일', object_key='INCIDENT', order=10, keywords='메일, MAIL', group=self.other_group,
                                      assignee=self.other_agent, updated_by=self.manager)
        AssignmentRule.objects.create(organization=self.org, name='네트워크 부서', object_key='INCIDENT', order=20, department=dept, group=self.group, updated_by=self.manager)
        stale = AssignmentRule.objects.create(organization=self.org, name='옛 담당자', object_key='INCIDENT', order=30, keywords='모니터', group=self.group,
                                              assignee=self.agent, updated_by=self.manager)
        Membership.objects.filter(group=self.group, person=self.agent).delete()  # the agent left the group after the rule was saved
        AssignmentRule.objects.create(organization=self.org, name='꺼진 규칙', object_key='INCIDENT', order=5, keywords='프린터', group=self.group, active=False, updated_by=self.manager)
        cases = [dict(title='접속 불가', description='mail 서버 응답 없음'), dict(title='프린터', description='x', who=self.peer), dict(title='프린터', description='x'),
                 dict(title='모니터 깜빡임', description='x')]

        def outcome():
            out = []
            for c in cases:
                t = Ticket.objects.get(id=self.incident(**c)['id'])
                out.append((t.group_id, t.assignee_id, t.status))
            return out
        legacy = outcome()
        self.assertEqual(legacy[0][:2], (self.other_group.id, self.other_agent.id))
        self.assertEqual(legacy[1][0], self.group.id)
        imported = self.send(self.manager, 'post', '/api/v1/decision-tables/import', {'code': 'INC_ASSIGN', 'name': '가져옴', 'object_key': 'INCIDENT', 'purpose': 'ASSIGNMENT'}, 201)
        self.assertEqual(len(imported['rows']), 4)
        self.assertNotIn('assignee_id', imported['rows'][3]['then'])
        self.assertEqual(legacy[3][:2], (self.group.id, None))
        self.assertFalse(imported['rows'][0]['active'])  # the disabled rule stays disabled
        self.send(self.manager, 'patch', f"/api/v1/decision-tables/{imported['id']}", {'active': True, 'reason': '전환', 'expected_version': imported['version']})
        self.assertEqual(outcome(), legacy)
        last = WorkAssignment.objects.filter(object_key='INCIDENT').order_by('-created_at').first()
        self.assertTrue(last.reason.startswith('결정 테이블'))

    def test_round_robin_and_least_loaded_balance_the_group(self):
        Membership.objects.create(organization=self.org, group=self.other_group, person=self.agent)
        members = sorted([self.agent, self.other_agent], key=lambda m: m.id)
        self.table('ASSIGNMENT', 'INCIDENT', [{'label': '순환', 'when': None, 'then': {'group_id': str(self.other_group.id), 'strategy': 'ROUND_ROBIN', 'notify': False}}],
                   code='RR')
        picks = [Ticket.objects.get(id=self.incident()['id']).assignee_id for _ in range(4)]
        self.assertEqual(picks, [members[0].id, members[1].id, members[0].id, members[1].id])
        self.assertFalse(Notification.objects.filter(kind='WORK_ASSIGNED').exists())
        rr = DecisionTable.objects.get(code='RR')
        self.send(self.manager, 'patch', f'/api/v1/decision-tables/{rr.id}', {'active': False, 'reason': '교체', 'expected_version': rr.row_version})
        Ticket.objects.filter(assignee=members[1]).update(status='CLOSED')  # members[1] now has no open work
        self.table('ASSIGNMENT', 'INCIDENT', [{'label': '최소 부하', 'when': None, 'then': {'group_id': str(self.other_group.id), 'strategy': 'LEAST_LOADED'}}])
        first = Ticket.objects.get(id=self.incident()['id'])
        self.assertEqual(first.assignee_id, members[1].id)
        self.assertTrue(Notification.objects.filter(kind='WORK_ASSIGNED', recipient=members[1]).exists())
        second = Ticket.objects.get(id=self.incident()['id'])
        self.assertEqual(second.assignee_id, members[1].id)  # 1 open vs 2 open

    def test_no_matching_assignment_row_leaves_the_record_unassigned(self):
        AssignmentRule.objects.create(organization=self.org, name='전체', object_key='INCIDENT', keywords='프린터', group=self.other_group, updated_by=self.manager)
        self.table('ASSIGNMENT', 'INCIDENT', [{'label': '메일만', 'when': {'field': 'title', 'op': 'contains', 'value': '메일'}, 'then': {'group_id': str(self.group.id)}}])
        t = Ticket.objects.get(id=self.incident()['id'])
        self.assertIsNone(t.assignee_id)
        self.assertNotEqual(t.group_id, self.other_group.id)  # the fixed rule no longer applies

    def test_transfer_table_denies_a_target(self):
        t = self.started_incident()
        obj = Ticket.objects.get(id=t['id'])
        self.assertIn('CHANGE', itsm_flow.transfer_targets(self.agent, 'INCIDENT', obj))
        self.table('TRANSFER', 'INCIDENT', [{'label': '고우선 장애는 변경 금지', 'when': {'field': 'priority', 'op': 'lte', 'value': 3},
                                             'then': {'target': 'CHANGE', 'allow': False, 'message': '긴급 장애는 먼저 복구하십시오.'}}])
        self.send(self.manager, 'post', '/api/v1/decision-tables', {'code': 'BAD_T', 'name': 'x', 'object_key': 'INCIDENT', 'purpose': 'TRANSFER',
                                                                     'rows': [{'then': {'target': 'ASSET', 'allow': False}}]}, 422)
        self.assertNotIn('CHANGE', itsm_flow.transfer_targets(self.agent, 'INCIDENT', obj))
        self.assertIn('PROBLEM', itsm_flow.transfer_targets(self.agent, 'INCIDENT', obj))
        with self.assertRaises(s.BusinessError) as ctx:
            s.execute(self.agent, 'itsm_transfer', {'object': 'INCIDENT', 'expected_version': obj.row_version, 'to': 'CHANGE', 'change_type': 'NORMAL',
                                                    'group_id': str(self.group.id), 'reason': 'x'}, uuid.uuid4().hex, uuid.uuid4(), obj.id)
        self.assertEqual((ctx.exception.code, ctx.exception.message), ('TRANSFER_DENIED', '긴급 장애는 먼저 복구하십시오.'))

    def test_simulation_and_console_pages(self):
        table = self.table('PRIORITY', 'INCIDENT', [{'label': '모두 P4', 'when': None, 'then': {'priority': 4}}], active=False)
        t = Ticket.objects.get(id=self.incident()['id'])
        from .models import RoleGrant
        RoleGrant.objects.create(organization=self.org, person=self.manager, role='SOLUTION_OPERATOR')  # console entry
        self.client.force_login(self.manager.user)
        got = self.client.get(f"/api/v1/decision-tables/{table['id']}/simulate", {'record': t.number}).json()
        self.assertEqual((got['row'], got['then']), (0, {'priority': 4}))
        self.assertEqual(got['inputs']['impact'], 2)
        self.assertEqual(Incident.objects.get(ticket=t).priority, 3)  # simulation changes nothing; inactive table not applied
        self.assertEqual(self.client.get(f"/api/v1/decision-tables/{table['id']}/simulate", {'record': 'INC-NONE'}).status_code, 404)
        listing = self.client.get('/console/decision-tables')
        self.assertContains(listing, table['code'])
        self.assertContains(self.client.get(f"/console/decision-tables/{table['id']}"), '기존 기록으로 시험')
        self.assertEqual(self.client.get('/api/v1/decision-tables').json()['items'][0]['code'], table['code'])
        self.client.force_login(self.agent.user)
        self.assertEqual(self.client.get('/console/decision-tables').status_code, 403)
        self.assertEqual(self.client.get(f"/api/v1/decision-tables/{table['id']}/simulate", {'record': t.number}).status_code, 403)

    def test_simulation_hides_restricted_fields(self):
        from unittest import mock
        table = self.table('PRIORITY', 'INCIDENT', [{'label': '모두 P4', 'when': None, 'then': {'priority': 4}}], active=False)
        t = Ticket.objects.get(id=self.incident(title='비밀 프로젝트 장애')['id'])
        self.client.force_login(self.manager.user)
        with mock.patch('desk.objects.hidden_keys', return_value={'title'}):
            got = self.client.get(f"/api/v1/decision-tables/{table['id']}/simulate", {'record': t.number}).json()
        self.assertNotIn('title', got['inputs'])
        self.assertEqual(got['then'], {'priority': 4})

