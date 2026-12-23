"""Knowledge management (FAQ · KEDB) and incident broadcast (ADR-020)."""
import json
import uuid

from django.test import TestCase, override_settings

from .models import (IncidentBroadcast, KnowledgeArticle, Notification, NotificationChannel, NotificationDelivery, Comment)
from .tests import Fixtures


@override_settings(SECURE_SSL_REDIRECT=False)
class KnowledgeTests(Fixtures, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.build_fixtures()

    def call(self, person, path, data=None, expected=200, method='post', key=None):
        self.client.force_login(person.user)
        if method == 'get':
            response = self.client.get(path)
        else:
            response = self.client.post(path, data=json.dumps(data or {}), content_type='application/json', HTTP_IDEMPOTENCY_KEY=key or uuid.uuid4().hex)
        self.assertEqual(response.status_code, expected, response.content.decode()[:500])
        return response.json()

    def article(self, person=None, expected=201, **extra):
        data = {'kind': 'FAQ', 'title': 'VPN 접속 방법', 'symptom': 'VPN 연결이 안 됩니다', 'resolution': 'VPN 클라이언트 재설치 후 OTP로 로그인',
                'keywords': 'VPN, 원격', 'audience': 'PUBLIC', **extra}
        return self.call(person or self.agent, '/api/v1/knowledge', data, expected)

    def act(self, person, a, action, expected=200, **extra):
        return self.call(person, f'/api/v1/knowledge/{a["id"]}/actions', {'action': action, 'expected_version': a['version'], **extra}, expected)

    def incident(self, title='VPN 접속 불가'):
        t = self.call(self.employee, '/api/v1/incidents', {'title': title, 'description': '재택 중 VPN 연결 실패', 'impact': 2, 'urgency': 2}, 201)
        return self.call(self.manager, f'/api/v1/incidents/{t["id"]}/assign', {'group_id': str(self.group.id), 'assignee_id': str(self.agent.id), 'expected_version': t['version']})

    def test_article_lifecycle_and_visibility(self):
        self.article(self.employee, 403)
        a = self.article()
        self.assertEqual((a['status'], a['can_edit']), ('DRAFT', True))
        # requesters see nothing until it is published
        self.call(self.employee, f'/api/v1/knowledge/{a["id"]}', expected=404, method='get')
        self.act(self.agent, a, 'PUBLISH', 409)  # workers write, managers publish
        a = self.act(self.manager, a, 'PUBLISH')
        self.assertEqual(a['status'], 'PUBLISHED')
        found = self.call(self.employee, '/api/v1/knowledge?q=VPN', method='get')['items']
        self.assertEqual([x['id'] for x in found], [a['id']])
        internal = self.article(title='VPN 서버 재기동 절차', kind='GUIDE', audience='INTERNAL')
        self.act(self.manager, internal, 'PUBLISH')
        self.assertEqual(len(self.call(self.employee, '/api/v1/knowledge?q=VPN', method='get')['items']), 1)
        self.assertEqual(len(self.call(self.agent, '/api/v1/knowledge?q=VPN', method='get')['items']), 2)
        # a published article is revised back to a draft before editing, and retired with a reason
        self.call(self.agent, f'/api/v1/knowledge/{a["id"]}/update', {'title': '바뀐 제목', 'expected_version': a['version']}, 409)
        a = self.act(self.agent, a, 'REVISE')
        a = self.call(self.agent, f'/api/v1/knowledge/{a["id"]}/update', {'title': 'VPN 접속 방법(개정)', 'expected_version': a['version']})
        a = self.act(self.manager, a, 'PUBLISH')
        self.act(self.manager, a, 'RETIRE', 422)
        a = self.act(self.manager, a, 'RETIRE', reason='신규 VPN 도입')
        self.assertEqual(a['status'], 'RETIRED')
        self.assertEqual(self.call(self.employee, '/api/v1/knowledge?q=VPN', method='get')['items'], [])

    def test_incident_and_problem_register_knowledge_and_show_related(self):
        faq = self.act(self.manager, self.article(), 'PUBLISH')
        t = self.incident()
        t = self.call(self.agent, f'/api/v1/incidents/{t["id"]}/transitions', {'action': 'START', 'expected_version': t['version']})
        self.call(self.agent, f'/api/v1/incidents/{t["id"]}/transitions', {'action': 'RESOLVE', 'resolution': 'x', 'register_knowledge': 'yes', 'expected_version': t['version']}, 422)
        t = self.call(self.agent, f'/api/v1/incidents/{t["id"]}/transitions',
                      {'action': 'RESOLVE', 'resolution': '인증서 갱신으로 해결', 'register_knowledge': True, 'expected_version': t['version']})
        kedb = KnowledgeArticle.objects.get(source_key='INCIDENT', source_id=t['id'])
        self.assertEqual((kedb.kind, kedb.status, kedb.resolution, kedb.source_number), ('KEDB', 'DRAFT', '인증서 갱신으로 해결', t['number']))
        # problem: known error registers a KEDB draft from root cause and workaround
        pr = self.call(self.agent, '/api/v1/problems', {'title': 'VPN 반복 장애', 'description': '주 2회', 'group_id': str(self.group.id), 'priority': 2, 'incident_ids': [t['id']]}, 201)
        pr = self.call(self.agent, f'/api/v1/problems/{pr["id"]}/actions', {'action': 'START', 'expected_version': pr['version']})
        pr = self.call(self.agent, f'/api/v1/problems/{pr["id"]}/actions', {'action': 'KNOWN_ERROR', 'root_cause': '인증서 만료', 'workaround': '수동 갱신',
                                                                             'register_knowledge': True, 'expected_version': pr['version']})
        self.assertEqual(pr['status'], 'KNOWN_ERROR')
        row = KnowledgeArticle.objects.get(source_key='PROBLEM', source_id=pr['id'])
        self.assertEqual((row.cause, row.resolution), ('인증서 만료', '수동 갱신'))
        # screens: related knowledge on the incident and problem, the source link on the article
        self.client.force_login(self.agent.user)
        page = self.client.get(f'/work/incidents/{t["id"]}').content.decode()
        self.assertIn('연결된 지식', page); self.assertNotIn(faq['number'], page); self.assertIn(kedb.number, page)
        self.assertIn('register_knowledge', self.client.get(f'/work/problems/{pr["id"]}').content.decode())
        page = self.client.get(f'/knowledge/{kedb.id}').content.decode()
        self.assertIn(t['number'], page)
        self.assertEqual(self.client.get('/knowledge').status_code, 200)
        self.client.force_login(self.employee.user)
        listing = self.client.get('/knowledge').content.decode()
        self.assertIn(faq['number'], listing); self.assertNotIn(kedb.number, listing)

    def test_incident_broadcast(self):
        NotificationChannel.objects.create(organization=self.org, kind='SLACK', name='상황실', active=True, updated_by=self.admin)
        t = self.incident('메일 전사 장애')
        body = {'message': '메일 송수신 불가, 웹메일로 우회', 'group_ids': [str(self.other_group.id)], 'person_ids': [str(self.peer.id)], 'expected_version': t['version']}
        self.call(self.employee, f'/api/v1/incidents/{t["id"]}/broadcasts', body, 403)
        self.client.force_login(self.agent.user)
        self.assertNotContains(self.client.get(f'/work/incidents/{t["id"]}'), '장애 전파 이력')  # no tab before the first broadcast
        self.call(self.agent, f'/api/v1/incidents/{t["id"]}/broadcasts', dict(body, group_ids=[], person_ids=[]), 422)
        out = self.call(self.agent, f'/api/v1/incidents/{t["id"]}/broadcasts', body, 201)
        self.assertEqual(out['recipients'], 2)  # other_agent (group member) + peer
        sent = Notification.objects.filter(kind='INCIDENT_BROADCAST', ticket_id=t['id'])
        self.assertEqual({n.recipient_id for n in sent}, {self.other_agent.id, self.peer.id})
        self.assertEqual(NotificationDelivery.objects.filter(notification__in=sent).count(), 1)  # a shared room gets one message per broadcast
        self.assertTrue(Comment.objects.filter(ticket_id=t['id'], visibility='INTERNAL', body__startswith='[장애 전파]').exists())
        self.assertEqual(len(self.call(self.agent, f'/api/v1/incidents/{t["id"]}/broadcasts', method='get')['items']), 1)
        self.client.force_login(self.agent.user)
        page = self.client.get(f'/work/incidents/{t["id"]}').content.decode()
        self.assertIn('data-command="broadcast"', page)
        # the history is a side tab that names who was notified
        tab = next(x for x in self.client.get(f'/work/incidents/{t["id"]}').context['side_tabs'] if x['key'] == 'broadcasts')
        facts = dict(tab['related']['items'][0]['facts'])
        self.assertEqual((tab['label'], facts['작업그룹']), ('장애 전파 이력', self.other_group.name))
        self.assertEqual(set(facts['받은 사람'].split(', ')), {self.other_agent.display_name, self.peer.display_name})
        # the peer's inbox shows it
        self.client.force_login(self.peer.user)
        self.assertIn('장애 전파', json.dumps(self.client.get('/api/v1/notifications').json(), ensure_ascii=False))
        self.assertEqual(IncidentBroadcast.objects.count(), 1)

    def test_broadcast_reaches_department_members_and_keeps_title_out_of_shared_rooms(self):
        from django.contrib.auth import get_user_model
        from .models import Department, GroupDepartment, Person
        from .notification_delivery import EVENT_KINDS, message
        self.assertIn('INCIDENT_BROADCAST', EVENT_KINDS)
        parent = Department.objects.create(organization=self.org, code='OPS', name='운영본부')
        child = Department.objects.create(organization=self.org, code='NET', name='네트워크팀', parent=parent)
        def member(name, dep):
            user = get_user_model().objects.create_user(username=name, password='test-only-password')
            return Person.objects.create(user=user, organization=self.org, display_name=name, department=dep)
        direct, nested = member('ops-lead', parent), member('net-eng', child)
        link = GroupDepartment.objects.create(organization=self.org, group=self.other_group, department=parent, include_children=False)
        t = self.incident('기밀 프로젝트 서버 장애')
        body = {'message': '서버 다운', 'group_ids': [str(self.other_group.id)], 'person_ids': [], 'expected_version': t['version']}
        out = self.call(self.agent, f'/api/v1/incidents/{t["id"]}/broadcasts', body, 201)
        recipients = set(Notification.objects.filter(kind='INCIDENT_BROADCAST', ticket_id=t['id']).values_list('recipient_id', flat=True))
        self.assertEqual(recipients, {self.other_agent.id, direct.id})
        link.include_children = True; link.save()
        t2 = self.call(self.agent, f'/api/v1/incidents/{t["id"]}', method='get')
        out = self.call(self.agent, f'/api/v1/incidents/{t["id"]}/broadcasts', dict(body, expected_version=t2['version']), 201)
        self.assertEqual(out['recipients'], 3)
        self.assertTrue(Notification.objects.filter(kind='INCIDENT_BROADCAST', recipient=nested).exists())
        content = message(Notification.objects.filter(kind='INCIDENT_BROADCAST').first())
        self.assertNotIn('기밀 프로젝트', content['shared']); self.assertNotIn('기밀 프로젝트', content['number'])
        self.assertIn('기밀 프로젝트', content['personal']); self.assertIn('장애 전파', content['shared'])
