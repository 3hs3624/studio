"""Service desk common functions (ADR-022): stage stepper, per-stage comments, handling time, request priority,
rule-based assignment and feedback."""
import json
import uuid

from django.test import TestCase, override_settings

from . import services as s, service_desk as sd
from .models import AssignmentRule, Feedback, Notification, NotificationChannel, NotificationDelivery, RequestPriority, Ticket, WorkAssignment
from .test_catalog import VALUES, CatalogFixtures


@override_settings(SECURE_SSL_REDIRECT=False)
class ServiceDeskTests(CatalogFixtures, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.build_catalog()

    def run_op(self, p, op, data, target=None, expected=None):
        if expected:
            with self.assertRaises(s.BusinessError) as ctx:
                s.execute(p, op, data, uuid.uuid4().hex, uuid.uuid4(), target)
            self.assertEqual(ctx.exception.code, expected)
            return None
        return s.execute(p, op, data, uuid.uuid4().hex, uuid.uuid4(), target)[0]

    def post(self, person, path, data, expected=200):
        self.client.force_login(person.user)
        r = self.client.post(path, data=json.dumps(data), content_type='application/json', HTTP_IDEMPOTENCY_KEY=uuid.uuid4().hex)
        self.assertEqual(r.status_code, expected, r.content.decode()[:400])
        return r.json()

    def incident(self, title='프린터 고장'):
        return self.run_op(self.employee, 'create', {'title': title, 'description': '출력이 안 됩니다', 'impact': 2, 'urgency': 2})

    def test_stepper_stage_comments_and_handling_time(self):
        t = self.incident()
        t = self.run_op(self.manager, 'assign', {'group_id': str(self.group.id), 'assignee_id': str(self.agent.id), 'expected_version': t['version']}, uuid.UUID(t['id']))
        self.run_op(self.employee, 'comment', {'body': '언제 되나요', 'visibility': 'PUBLIC', 'expected_version': t['version']}, uuid.UUID(t['id']))
        t = s.ticket_data(self.agent, Ticket.objects.get(id=t['id']))
        t = self.run_op(self.agent, 'transition', {'action': 'START', 'expected_version': t['version']}, uuid.UUID(t['id']))
        self.run_op(self.agent, 'comment', {'body': '토너 교체 중', 'visibility': 'PUBLIC', 'expected_version': t['version']}, uuid.UUID(t['id']))
        obj = Ticket.objects.get(id=t['id'])
        self.assertEqual([x['state'] for x in sd.steps('INCIDENT', 'IN_PROGRESS')], ['done', 'done', 'current', 'todo'])
        self.assertEqual(sd.steps('SERVICE_REQUEST', 'REJECTED')[-1]['state'], 'stopped')
        self.assertEqual({k: sd.steps('INCIDENT', 'PENDING')[2][k] for k in ('label', 'state', 'hold')}, {'label': '처리', 'state': 'current', 'hold': '대기'})
        self.assertEqual([x['label'] for x in sd.steps('SERVICE_REQUEST', 'APPROVED', approval=False)], ['등록', '접수', '처리', '요청자 확인', '종료'])
        b = sd.handling_time(obj)
        self.assertFalse(b['finished']); self.assertGreaterEqual(b['elapsed'], b['working'])
        self.client.force_login(self.agent.user)
        page = self.client.get(f"/work/incidents/{t['id']}").content.decode()
        self.assertIn('stage-current', page); self.assertIn('[접수] employee', page); self.assertIn('[처리] agent', page)
        self.assertNotIn('처리 소요시간', page)  # not in the default layout
        from .app_runtime import related_keys
        self.assertIn('effort', related_keys('INCIDENT'))  # but an operator can place it
        self.assertIsNone(sd.effort_section(self.employee, obj, {}))  # requesters never see handling time

    def test_rule_based_assignment_and_notification(self):
        NotificationChannel.objects.create(organization=self.org, kind='SLACK', name='운영실', active=True, updated_by=self.admin)
        base = {'name': '메일 장애', 'object_key': 'INCIDENT', 'keywords': '메일, mail', 'group_id': str(self.other_group.id)}
        self.post(self.agent, '/api/v1/assignment-rules', base, 403)
        self.post(self.manager, '/api/v1/assignment-rules', dict(base, keywords=''), 422)  # no condition
        self.post(self.manager, '/api/v1/assignment-rules', dict(base, assignee_id=str(self.agent.id)), 422)  # not a member of the group
        rule = self.post(self.manager, '/api/v1/assignment-rules', dict(base, assignee_id=str(self.other_agent.id)), 201)
        t = self.incident('사내 메일 발송 불가')
        obj = Ticket.objects.get(id=t['id'])
        self.assertEqual((obj.group_id, obj.assignee_id, obj.status), (self.other_group.id, self.other_agent.id, 'ASSIGNED'))
        self.assertTrue(WorkAssignment.objects.filter(object_id=obj.id, reason__contains='메일 장애').exists())
        sent = Notification.objects.filter(kind='WORK_ASSIGNED', ticket=obj)
        self.assertEqual([n.recipient_id for n in sent], [self.other_agent.id])
        delivery = NotificationDelivery.objects.filter(notification__in=sent).first()
        self.assertIsNotNone(delivery)
        from .notification_delivery import message
        self.assertNotIn('사내 메일', message(sent[0])['shared'])
        other = Ticket.objects.get(id=self.incident('프린터 고장')['id'])
        self.assertEqual(other.group_id, self.group.id)  # no rule matched: triage group
        # group-queue rule: the incident becomes ASSIGNED so the receiving group sees it
        q = self.post(self.manager, '/api/v1/assignment-rules', {'name': '네트워크', 'object_key': 'INCIDENT', 'keywords': 'VPN', 'max_priority': None,
                                                                 'group_id': str(self.other_group.id), 'assignee_id': None, 'order': 50}, 201)
        net = Ticket.objects.get(id=self.incident('VPN 접속 불가')['id'])
        self.assertEqual((net.group_id, net.assignee_id, net.status), (self.other_group.id, None, 'ASSIGNED'))
        self.client.force_login(self.other_agent.user)
        self.assertEqual(self.client.get(f'/work/incidents/{net.id}').status_code, 200)
        # an assignee who left the group is not used any more: the ticket goes to the group queue
        from .models import Membership
        Membership.objects.filter(group=self.other_group, person=self.other_agent).delete()
        left = Ticket.objects.get(id=self.incident('메일 수신 지연')['id'])
        self.assertEqual((left.group_id, left.assignee_id), (self.other_group.id, None))
        Membership.objects.create(organization=self.org, group=self.other_group, person=self.other_agent)
        self.post(self.manager, f"/api/v1/assignment-rules/{q['id']}", {'active': False, 'expected_version': q['version']})
        # switched off → no longer applied
        self.post(self.manager, f"/api/v1/assignment-rules/{rule['id']}", {'active': False, 'expected_version': rule['version']})
        self.assertEqual(Ticket.objects.get(id=self.incident('메일 안 됨')['id']).group_id, self.group.id)
        # service request rule by catalog item, group queue only
        self.post(self.manager, '/api/v1/assignment-rules', {'name': '노트북', 'object_key': 'SERVICE_REQUEST', 'catalog_item_id': self.item_id,
                                                            'group_id': str(self.other_group.id), 'notify': True}, 201)
        r = self.run_op(self.employee, 'req_create', {'catalog_version_id': self.version_id, 'values': VALUES})
        self.assertEqual(Ticket.objects.get(id=r['id']).group_id, self.other_group.id)
        self.assertTrue(Notification.objects.filter(kind='WORK_ASSIGNED', ticket_id=r['id'], recipient=self.other_agent).exists())
        self.client.force_login(self.manager.user)
        listing = self.client.get('/work/incidents').content.decode()
        self.assertIn('자동 할당 규칙', listing); self.assertIn('data-command="rule"', listing)

    def test_service_request_priority(self):
        r = self.run_op(self.employee, 'req_create', {'catalog_version_id': self.version_id, 'values': VALUES})
        r = self.run_op(self.peer, 'req_decision', {'decision': 'APPROVE', 'reason': '확인', 'expected_version': r['version']}, uuid.UUID(r['id']))
        path = f"/api/v1/requests/{r['id']}/priority"
        self.post(self.employee, path, {'impact': 1, 'urgency': 1, 'expected_version': r['version']}, 403)
        self.post(self.agent, path, {'impact': 4, 'urgency': 1, 'expected_version': r['version']}, 422)
        out = self.post(self.agent, path, {'impact': 1, 'urgency': 2, 'expected_version': r['version']})
        self.assertEqual(out['priority'], 2)
        out = self.post(self.agent, path, {'impact': 3, 'urgency': 3, 'expected_version': out['version']})
        self.assertEqual(RequestPriority.objects.get(ticket_id=r['id']).priority, 5)
        self.client.force_login(self.agent.user)
        page = self.client.get(f"/portal/requests/{r['id']}").content.decode()
        self.assertIn('P5', page); self.assertIn('data-command="sr_priority"', page)

    def test_feedback_flow(self):
        f = self.post(self.employee, '/api/v1/feedback', {'kind': 'DEFECT', 'title': '목록 정렬 오류', 'body': '번호순 정렬이 안 됩니다', 'page': '/work/incidents'}, 201)
        self.post(self.employee, '/api/v1/feedback', {'kind': 'OTHER', 'title': 'x', 'body': 'y'}, 422)
        self.client.force_login(self.peer.user)
        self.assertEqual(self.client.get(f"/api/v1/feedback/{f['id']}").status_code, 404)  # others' feedback is private
        self.post(self.employee, f"/api/v1/feedback/{f['id']}/actions", {'action': 'ACCEPT', 'expected_version': f['version']}, 409)
        f = self.post(self.admin, f"/api/v1/feedback/{f['id']}/actions", {'action': 'ACCEPT', 'expected_version': f['version']})
        self.post(self.admin, f"/api/v1/feedback/{f['id']}/actions", {'action': 'COMPLETE', 'expected_version': f['version']}, 422)  # answer required
        f = self.post(self.admin, f"/api/v1/feedback/{f['id']}/actions", {'action': 'COMPLETE', 'response': '다음 배포에 반영', 'expected_version': f['version']})
        self.assertEqual(Feedback.objects.get(id=f['id']).status, 'DONE')
        self.client.force_login(self.employee.user)
        listing = self.client.get('/feedback').content.decode()
        self.assertIn('목록 정렬 오류', listing)
        page = self.client.get(f"/feedback/{f['id']}").content.decode()
        self.assertIn('다음 배포에 반영', page)
