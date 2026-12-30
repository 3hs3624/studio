"""ITSM work handling (ADR-018): group assignment, reassignment, delegation (대결) and process transfer."""
import uuid
from datetime import timedelta

from django.test import TestCase, override_settings
from django.utils import timezone

from . import services as s
from .models import (ChangeRequest, Comment, ConfigurationItem, Delegation, Problem, ProblemIncident, ProcessLink, StatusHistory, Ticket,
                     TicketResource, WorkAssignment)
from .test_catalog import VALUES, CatalogFixtures


def iso(hours):
    return (timezone.now() + timedelta(hours=hours)).isoformat()


@override_settings(SECURE_SSL_REDIRECT=False)
class ItsmFlowTests(CatalogFixtures, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.build_catalog()
        cls.ci2 = ConfigurationItem.objects.create(organization=cls.org, ci_no='C9', name='WAS', type='SERVER')

    def call(self, p, op, data, target=None, expected=None):
        if expected:
            with self.assertRaises(s.BusinessError) as ctx:
                s.execute(p, op, data, uuid.uuid4().hex, uuid.uuid4(), target)
            self.assertEqual(ctx.exception.code, expected)
            return None
        return s.execute(p, op, data, uuid.uuid4().hex, uuid.uuid4(), target)[0]

    def itsm(self, p, op, key, obj, expected=None, **data):
        return self.call(p, op, {'object': key, 'expected_version': obj['version'], **data}, uuid.UUID(obj['id']), expected)

    def incident(self, ci=True):
        t = self.call(self.employee, 'create', {'title': '메일 접속 불가', 'description': '메일 서버 연결 실패', 'impact': 2, 'urgency': 1,
                                                'resources': [{'resource_type': 'CI', 'resource_id': str(self.ci.id)}] if ci else []})
        return t

    def request_in_progress(self):
        r = self.call(self.employee, 'req_create', {'catalog_version_id': self.version_id, 'values': VALUES})
        r = self.call(self.peer, 'req_decision', {'decision': 'APPROVE', 'reason': '확인', 'expected_version': r['version']}, uuid.UUID(r['id']))
        r = self.call(self.manager, 'req_assign', {'assignee_id': str(self.agent.id), 'expected_version': r['version']}, uuid.UUID(r['id']))
        r = self.call(self.agent, 'req_action', {'action': 'START', 'reason': '시작', 'expected_version': r['version']}, uuid.UUID(r['id']))
        TicketResource.objects.create(organization=self.org, ticket_id=r['id'], ci=self.ci2)
        return r

    def fresh(self, model, ident):
        return {'id': str(ident), 'version': model.objects.get(id=ident).row_version}

    # ---------------------------------------------------------- group assignment / reassignment

    def test_group_queue_take_and_reassign_with_history(self):
        t = self.incident()
        # triage: send to the work group queue without a person (no reason needed for the first dispatch)
        r = self.itsm(self.manager, 'itsm_assign', 'INCIDENT', t, group_id=str(self.group.id))
        self.assertEqual((r['kind'], r['assignee']), ('GROUP', None))
        ticket = Ticket.objects.get(id=t['id'])
        self.assertEqual((ticket.status, ticket.assignee_id), ('ASSIGNED', None))
        # a group member sees it in the group queue and takes it
        listed = s.ticket_query(self.agent, True).filter(id=t['id'])
        self.assertTrue(listed.exists())
        r = self.itsm(self.agent, 'itsm_assign', 'INCIDENT', r, group_id=str(self.group.id), assignee_id=str(self.agent.id))
        self.assertEqual(r['kind'], 'TAKE')
        # reassigning away from a person needs a reason
        self.itsm(self.agent, 'itsm_assign', 'INCIDENT', r, expected='INVALID_FIELD', group_id=str(self.group.id), assignee_id=str(self.manager.id))
        r = self.itsm(self.agent, 'itsm_assign', 'INCIDENT', r, group_id=str(self.other_group.id), assignee_id=str(self.other_agent.id), reason='네트워크 담당 그룹 처리 건')
        self.assertEqual((r['kind'], r['group']['name']), ('PERSON', 'Other'))
        rows = list(WorkAssignment.objects.filter(object_id=t['id']).order_by('created_at').values_list('kind', 'reason'))
        self.assertEqual([k for k, _ in rows], ['GROUP', 'TAKE', 'PERSON'])
        self.assertEqual(rows[-1][1], '네트워크 담당 그룹 처리 건')
        # the previous worker lost access, the new assignee can start it
        self.assertFalse(s.ticket_query(self.agent, True).filter(id=t['id']).exists())
        r = self.call(self.other_agent, 'transition', {'action': 'START', 'expected_version': r['version']}, uuid.UUID(t['id']))
        self.assertEqual(r['status'], 'IN_PROGRESS')
        # members must belong to the chosen group; outsiders cannot assign
        self.itsm(self.other_agent, 'itsm_assign', 'INCIDENT', r, expected='INVALID_ASSIGNEE', group_id=str(self.group.id), assignee_id=str(self.other_agent.id), reason='x')
        self.itsm(self.agent, 'itsm_assign', 'INCIDENT', r, expected='NOT_FOUND', group_id=str(self.group.id), reason='x')

    def test_assignment_works_for_requests_problems_and_changes(self):
        r = self.request_in_progress()
        r = self.itsm(self.agent, 'itsm_assign', 'SERVICE_REQUEST', r, group_id=str(self.group.id), assignee_id=str(self.manager.id), reason='휴가')
        self.assertEqual(Ticket.objects.get(id=r['id']).assignee_id, self.manager.id)
        pr = self.call(self.agent, 'prb_create', {'title': '반복 장애', 'description': 'x', 'group_id': str(self.group.id)})
        pr = self.itsm(self.agent, 'itsm_assign', 'PROBLEM', pr, group_id=str(self.group.id), assignee_id=str(self.agent.id))
        self.assertEqual(pr['kind'], 'TAKE')
        c = self.call(self.agent, 'chg_create', {'title': '패치', 'description': 'x', 'group_id': str(self.group.id)})
        self.itsm(self.agent, 'itsm_assign', 'CHANGE', c, expected='FORBIDDEN', group_id=str(self.other_group.id), reason='인프라 그룹 작업')  # queue member: take it first
        c = self.itsm(self.agent, 'itsm_assign', 'CHANGE', c, group_id=str(self.group.id), assignee_id=str(self.agent.id))
        c = self.itsm(self.agent, 'itsm_assign', 'CHANGE', c, group_id=str(self.other_group.id), reason='인프라 그룹 작업')
        self.assertEqual((ChangeRequest.objects.get(id=c['id']).group_id, c['kind']), (self.other_group.id, 'GROUP'))

    def test_scope_filter_lists_my_group_queue_and_delegated_work(self):
        from .app_runtime import list_page
        t = self.incident()
        self.itsm(self.manager, 'itsm_assign', 'INCIDENT', t, group_id=str(self.group.id))
        queue = list_page(self.agent, 'INCIDENT', {'scope': 'QUEUE'}, 'work')
        self.assertEqual([i['id'] for i in queue['items']], [t['id']])
        self.assertEqual(list_page(self.agent, 'INCIDENT', {'scope': 'MINE'}, 'work')['items'], [])
        with self.assertRaises(s.BusinessError):
            list_page(self.agent, 'INCIDENT', {'scope': 'ALL'}, 'work')

    # ---------------------------------------------------------- delegation (대결)

    def delegate(self, person, delegate, hours=8):
        return Delegation.objects.create(organization=self.org, person=person, delegate=delegate, starts_at=timezone.now() - timedelta(minutes=1),
                                         ends_at=timezone.now() + timedelta(hours=hours), reason='휴가', created_by=person)

    def test_delegate_sees_and_works_the_absent_persons_records(self):
        t = self.incident()
        t = self.call(self.manager, 'assign', {'group_id': str(self.group.id), 'assignee_id': str(self.agent.id), 'expected_version': t['version']}, uuid.UUID(t['id']))
        # other_agent is not in the incident's group: no access before the delegation
        self.assertFalse(s.ticket_query(self.other_agent, True).filter(id=t['id']).exists())
        row = self.delegate(self.agent, self.other_agent)
        self.assertTrue(s.ticket_query(self.other_agent, True).filter(id=t['id']).exists())
        t = self.call(self.other_agent, 'transition', {'action': 'START', 'reason': '대신 처리', 'expected_version': t['version']}, uuid.UUID(t['id']))
        last = StatusHistory.objects.filter(ticket_id=t['id']).order_by('-created_at').first()
        self.assertEqual((last.actor_id, last.reason), (self.other_agent.id, '[대결: 원 담당자 agent] 대신 처리'))
        from .app_runtime import list_page
        self.assertEqual([i['id'] for i in list_page(self.other_agent, 'INCIDENT', {'scope': 'DELEGATED'}, 'work')['items']], [t['id']])
        # a service request assigned to the absent person can be worked too
        r = self.request_in_progress()
        r = self.call(self.other_agent, 'req_action', {'action': 'FULFILL', 'reason': '처리함', 'expected_version': r['version']}, uuid.UUID(r['id']))
        self.assertEqual(r['status'], 'FULFILLED')
        # the delegation ends: access is gone
        row.active = False; row.save()
        self.assertFalse(s.ticket_query(self.other_agent, True).filter(id=t['id']).exists())
        self.call(self.other_agent, 'transition', {'action': 'RESOLVE', 'resolution': 'x', 'expected_version': t['version']}, uuid.UUID(t['id']), 'NOT_FOUND')

    def test_delegate_reassignment_records_the_represented_person(self):
        c = self.call(self.agent, 'chg_create', {'title': '패치', 'description': 'x', 'group_id': str(self.group.id), 'assignee_id': str(self.agent.id)})
        self.delegate(self.agent, self.other_agent)
        c = self.itsm(self.other_agent, 'itsm_assign', 'CHANGE', c, group_id=str(self.group.id), assignee_id=str(self.manager.id), reason='부재 중 재배정')
        row = WorkAssignment.objects.get(object_id=c['id'])
        self.assertEqual((row.actor_id, row.on_behalf_of_id), (self.other_agent.id, self.agent.id))

    # ---------------------------------------------------------- process transfer

    def close_change(self, change_id):
        c = self.fresh(ChangeRequest, change_id)
        c = self.call(self.agent, 'chg_update', {'type': 'STANDARD', 'implementation_plan': '작업', 'backout_plan': '복구', 'expected_version': c['version']}, uuid.UUID(c['id']))
        c = self.call(self.agent, 'chg_action', {'action': 'SUBMIT', 'expected_version': c['version']}, uuid.UUID(c['id']))
        c = self.call(self.manager, 'chg_assign', {'assignee_id': str(self.agent.id), 'expected_version': c['version']}, uuid.UUID(c['id']))
        c = self.call(self.agent, 'chg_action', {'action': 'SCHEDULE', 'planned_start': iso(-1), 'planned_end': iso(2), 'expected_version': c['version']}, uuid.UUID(c['id']))
        c = self.call(self.agent, 'chg_action', {'action': 'COMPLETE', 'outcome': 'SUCCESSFUL', 'expected_version': c['version']}, uuid.UUID(c['id']))
        return self.call(self.manager, 'chg_action', {'action': 'CLOSE', 'expected_version': c['version']}, uuid.UUID(c['id']))

    def test_service_request_to_change_blocks_fulfilment_until_the_change_closes(self):
        r = self.request_in_progress()
        out = self.itsm(self.agent, 'itsm_transfer', 'SERVICE_REQUEST', r, to='CHANGE', change_type='NORMAL', group_id=str(self.group.id), reason='인프라 설치 작업 필요')
        link = ProcessLink.objects.get(id=out['transfer']['id'])
        change = ChangeRequest.objects.get(id=link.target_id)
        self.assertEqual((change.status, change.group_id, change.title), ('DRAFT', self.group.id, r['title']))
        self.assertIn(f"[서비스요청 {r['number']}에서 이관]", change.description)
        self.assertIn('유형: 노트북', change.description)  # the request answers travel with the change
        self.assertEqual(list(change.ci_links.values_list('ci_id', flat=True)), [self.ci2.id])
        r = self.fresh(Ticket, r['id'])
        self.call(self.agent, 'req_action', {'action': 'FULFILL', 'reason': '완료', 'expected_version': r['version']}, uuid.UUID(r['id']), 'TRANSFER_OPEN')
        from django.db import transaction
        with transaction.atomic():  # the open change does not keep the request from becoming an incident (SR-T08, ADR-110)
            out = self.itsm(self.agent, 'itsm_transfer', 'SERVICE_REQUEST', r, to='INCIDENT', impact=2, urgency=2, reason='장애로 확인')
            self.assertEqual((Ticket.objects.get(id=r['id']).status, ChangeRequest.objects.get(id=change.id).status), ('TRANSFERRED', 'DRAFT'))
            transaction.set_rollback(True)
        self.close_change(change.id)
        link.refresh_from_db()
        self.assertIsNotNone(link.finished_at); self.assertEqual(link.outcome, 'SUCCESSFUL')
        self.assertTrue(Comment.objects.filter(ticket_id=r['id'], body__startswith='[이관 결과] 변경').exists())
        r = self.fresh(Ticket, r['id'])
        r = self.call(self.agent, 'req_action', {'action': 'FULFILL', 'reason': '변경 완료로 처리', 'expected_version': r['version']}, uuid.UUID(r['id']))
        self.assertEqual(r['status'], 'FULFILLED')

    def test_service_request_to_incident(self):
        r = self.request_in_progress()
        out = self.itsm(self.agent, 'itsm_transfer', 'SERVICE_REQUEST', r, to='INCIDENT', impact=1, urgency=2, group_id=str(self.group.id), reason='기능 불가')
        t = Ticket.objects.get(id=out['transfer']['target']['id'])
        self.assertEqual((t.type, t.status, t.requested_by_id, t.incident.priority), ('INCIDENT', 'ASSIGNED', self.employee.id, 2))
        self.assertTrue(TicketResource.objects.filter(ticket=t, ci=self.ci2).exists())
        t = self.call(self.agent, 'assign', {'group_id': str(self.group.id), 'assignee_id': str(self.agent.id), 'expected_version': t.row_version}, t.id)
        t = self.call(self.agent, 'transition', {'action': 'START', 'expected_version': t['version']}, uuid.UUID(t['id']))
        self.call(self.agent, 'transition', {'action': 'RESOLVE', 'resolution': '설정 수정', 'expected_version': t['version']}, uuid.UUID(t['id']))
        self.assertTrue(Comment.objects.filter(ticket_id=r['id'], body__contains='해결 내용: 설정 수정').exists())
        self.assertFalse(ProcessLink.objects.filter(source_id=r['id'], finished_at__isnull=True).exists())

    def started_incident(self):
        t = self.incident()
        t = self.call(self.manager, 'assign', {'group_id': str(self.group.id), 'assignee_id': str(self.agent.id), 'expected_version': t['version']}, uuid.UUID(t['id']))
        return self.call(self.agent, 'transition', {'action': 'START', 'expected_version': t['version']}, uuid.UUID(t['id']))

    def test_incident_to_change_and_problem_and_problem_to_change(self):
        t = self.started_incident()
        out = self.itsm(self.agent, 'itsm_transfer', 'INCIDENT', t, to='CHANGE', change_type='EMERGENCY', group_id=str(self.group.id), reason='설정 변경 필요')
        change = ChangeRequest.objects.get(id=out['transfer']['target']['id'])
        self.assertEqual((change.type, list(change.ci_links.values_list('ci_id', flat=True))), ('EMERGENCY', [self.ci.id]))
        t = self.fresh(Ticket, t['id'])
        out = self.itsm(self.agent, 'itsm_transfer', 'INCIDENT', t, to='PROBLEM', group_id=str(self.group.id), reason='근본 원인 분석')
        problem = Problem.objects.get(id=out['transfer']['target']['id'])
        self.assertEqual(problem.priority, 2)
        self.assertTrue(ProblemIncident.objects.filter(problem=problem, ticket_id=t['id']).exists())
        # the incident stays open and can be resolved independently
        t = self.fresh(Ticket, t['id'])
        self.call(self.agent, 'transition', {'action': 'RESOLVE', 'resolution': '임시 조치', 'expected_version': t['version']}, uuid.UUID(t['id']))
        pr = self.call(self.agent, 'prb_action', {'action': 'START', 'expected_version': problem.row_version}, problem.id)
        self.assertEqual(pr['assignee']['id'], str(self.agent.id))  # who receives a record handles it
        out = self.itsm(self.agent, 'itsm_transfer', 'PROBLEM', pr, to='CHANGE', change_type='NORMAL', group_id=str(self.group.id), reason='영구 해결')
        change = ChangeRequest.objects.get(id=out['transfer']['target']['id'])
        self.assertEqual((change.problem_id, list(change.ci_links.values_list('ci_id', flat=True))), (problem.id, [self.ci.id]))

    def test_transfer_rules(self):
        t = self.incident()
        t = self.call(self.manager, 'assign', {'group_id': str(self.group.id), 'assignee_id': str(self.agent.id), 'expected_version': t['version']}, uuid.UUID(t['id']))
        self.itsm(self.agent, 'itsm_transfer', 'INCIDENT', t, expected='INVALID_STATE', to='CHANGE', group_id=str(self.group.id), reason='x')
        t = self.call(self.agent, 'transition', {'action': 'START', 'expected_version': t['version']}, uuid.UUID(t['id']))
        self.itsm(self.agent, 'itsm_transfer', 'INCIDENT', t, expected='INVALID_TRANSFER', to='INCIDENT', reason='x')
        self.itsm(self.agent, 'itsm_transfer', 'INCIDENT', t, expected='INVALID_SCHEMA', to='CHANGE', group_id=str(self.group.id))
        self.itsm(self.employee, 'itsm_transfer', 'INCIDENT', t, expected='FORBIDDEN', to='CHANGE', group_id=str(self.group.id), reason='x')
        self.itsm(self.manager, 'itsm_transfer', 'INCIDENT', t, expected='INVALID_VERSION', to='CHANGE', group_id=str(self.group.id), reason='x', expected_version=0)

    # ---------------------------------------------------------- screens

    def test_screens_offer_transfers_and_show_both_sides(self):
        from .app_runtime import detail_page
        r = self.request_in_progress()
        page = detail_page(self.agent, 'SERVICE_REQUEST', r['id'], {})
        keys = [c['key'] for c in page['commands']]
        self.assertIn('itsm_transfer_incident', keys); self.assertIn('itsm_transfer_change', keys)
        out = self.itsm(self.agent, 'itsm_transfer', 'SERVICE_REQUEST', r, to='CHANGE', change_type='STANDARD', group_id=str(self.group.id), reason='설치')
        page = detail_page(self.agent, 'SERVICE_REQUEST', r['id'], {})
        section = next(x for x in page['sections'] if x['title'] == '이관 기록')
        self.assertIn('진행 중', section['related']['items'][0]['title'])
        self.assertEqual(section['related']['items'][0]['link']['url'], f"/work/changes/{out['transfer']['target']['id']}")
        change = detail_page(self.agent, 'CHANGE', out['transfer']['target']['id'], {})
        back = next(x for x in change['sections'] if x['title'] == '이관 기록')['related']['items'][0]
        self.assertIn(f"서비스요청 {r['number']}에서 이관됨", back['title'])
        # the requester sees the transfer without links or worker names, and no assignment history
        mine = detail_page(self.employee, 'SERVICE_REQUEST', r['id'], {})
        item = next(x for x in mine['sections'] if x['title'] == '이관 기록')['related']['items'][0]
        self.assertNotIn('link', item); self.assertIsNone(item['actor'])
        self.assertFalse([x for x in mine['sections'] if x['title'] == '담당 이력'])
        self.assertFalse([c for c in mine['commands'] if c['key'].startswith('itsm_')])

    def test_api_endpoint(self):
        import json
        t = self.started_incident()
        self.client.force_login(self.agent.user)
        response = self.client.post(f"/api/v1/itsm/incidents/{t['id']}/transfer", data=json.dumps({'to': 'PROBLEM', 'group_id': str(self.group.id), 'reason': '분석', 'expected_version': t['version']}),
                                    content_type='application/json', HTTP_IDEMPOTENCY_KEY=uuid.uuid4().hex)
        self.assertEqual(response.status_code, 201, response.content)
        self.assertEqual(response.json()['transfer']['target']['object'], 'PROBLEM')
        response = self.client.post(f"/api/v1/itsm/assets/{t['id']}/assign", data='{}', content_type='application/json', HTTP_IDEMPOTENCY_KEY='k')
        self.assertEqual(response.status_code, 404)

    # ---------------------------------------------------------- write scope and replay (review fixes)

    def test_write_scope_bounds_itsm_commands(self):
        from .models import RoleDataPolicy
        t = self.incident()
        RoleDataPolicy.objects.create(organization=self.org, role_key='SERVICE_MANAGER', menu_key='incidents', read_scope='LEGACY', write_scope='NONE')
        self.itsm(self.manager, 'itsm_assign', 'INCIDENT', t, expected='FORBIDDEN', group_id=str(self.group.id))
        r = self.request_in_progress()
        RoleDataPolicy.objects.create(organization=self.org, role_key='AGENT', menu_key='requests', read_scope='LEGACY', write_scope='NONE')
        self.itsm(self.agent, 'itsm_transfer', 'SERVICE_REQUEST', r, expected='FORBIDDEN', to='INCIDENT', reason='장애로 확인', impact=2, urgency=2)

    def test_replay_rechecks_access_after_the_delegation_ends(self):
        t = self.incident()
        t = self.call(self.manager, 'assign', {'group_id': str(self.group.id), 'assignee_id': str(self.agent.id), 'expected_version': t['version']}, uuid.UUID(t['id']))
        t = self.call(self.agent, 'transition', {'action': 'START', 'reason': '확인', 'expected_version': t['version']}, uuid.UUID(t['id']))
        row = self.delegate(self.agent, self.other_agent)
        data, key = {'object': 'INCIDENT', 'expected_version': t['version'], 'to': 'PROBLEM', 'reason': '근본 원인 분석'}, uuid.uuid4().hex
        first = s.execute(self.other_agent, 'itsm_transfer', data, key, uuid.uuid4(), uuid.UUID(t['id']))[0]
        self.assertEqual(s.execute(self.other_agent, 'itsm_transfer', data, key, uuid.uuid4(), uuid.UUID(t['id']))[0], first)
        row.active = False; row.save()
        with self.assertRaises(s.BusinessError) as ctx:
            s.execute(self.other_agent, 'itsm_transfer', data, key, uuid.uuid4(), uuid.UUID(t['id']))
        self.assertEqual(ctx.exception.code, 'NOT_FOUND')
