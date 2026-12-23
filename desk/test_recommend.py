"""Recommendations on incidents and service requests (AI-01, ADR-051)."""
import json
import uuid

from django.test import TestCase, override_settings

from .models import AuditEvent, RecommendationFeedback, Ticket
from .tests import Fixtures
from .test_catalog import CatalogFixtures, VALUES


@override_settings(SECURE_SSL_REDIRECT=False)
class RecommendationTests(Fixtures, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.build_fixtures()

    def call(self, person, path, data=None, expected=200, method='post'):
        self.client.force_login(person.user)
        if method == 'get':
            response = self.client.get(path)
        else:
            response = self.client.post(path, data=json.dumps(data or {}), content_type='application/json', HTTP_IDEMPOTENCY_KEY=uuid.uuid4().hex)
        self.assertEqual(response.status_code, expected, response.content.decode()[:500])
        return response.json() if response.content else None

    def incident(self, title, description, assignee=None):
        t = self.call(self.employee, '/api/v1/incidents', {'title': title, 'description': description, 'impact': 2, 'urgency': 2}, 201)
        data = {'group_id': str(self.group.id), 'expected_version': t['version']}
        if assignee: data['assignee_id'] = str(assignee.id)
        return self.call(self.manager, f'/api/v1/itsm/incidents/{t["id"]}/assign', data)

    def resolve(self, t, resolution):
        t = self.call(self.agent, f'/api/v1/incidents/{t["id"]}/transitions', {'action': 'START', 'expected_version': t['version']})
        return self.call(self.agent, f'/api/v1/incidents/{t["id"]}/transitions', {'action': 'RESOLVE', 'resolution': resolution, 'expected_version': t['version']})

    def setUp(self):
        self.old1 = self.resolve(self.incident('VPN 접속 불가 재택근무', 'OTP 입력 후 VPN 터널 연결 실패', self.agent), 'VPN 클라이언트 재설치')
        self.old2 = self.resolve(self.incident('VPN 접속 끊김', 'VPN 터널이 자주 끊어짐', self.agent), '인증서 갱신')
        self.printer = self.incident('프린터 용지 걸림', '3층 프린터 용지 걸림', self.agent)
        a = self.call(self.agent, '/api/v1/knowledge', {'kind': 'KEDB', 'title': 'VPN 터널 연결 실패 조치', 'symptom': 'VPN 접속 불가',
                                                       'resolution': '클라이언트 재설치', 'keywords': 'VPN, OTP', 'audience': 'INTERNAL'}, 201)
        self.article = self.call(self.manager, f'/api/v1/knowledge/{a["id"]}/actions', {'action': 'PUBLISH', 'expected_version': a['version']})
        self.new = self.incident('VPN 접속 불가', '재택에서 VPN 터널 연결 실패')

    def recs(self, person=None, expected=200, t=None):
        return self.call(person or self.manager, f'/api/v1/recommendations/{(t or self.new)["id"]}', expected=expected, method='get')

    def test_recommendations_with_reasons(self):
        r = self.recs()
        similar = [i['id'] for i in r['similar']]
        self.assertIn(self.old1['id'], similar)
        self.assertIn(self.old2['id'], similar)
        self.assertNotIn(self.printer['id'], similar)
        first = r['similar'][0]
        self.assertEqual(first['id'], self.old1['id'])
        self.assertTrue(any(x.startswith('제목 단어 일치') for x in first['reasons']))
        self.assertIn('처리 완료 건', first['reasons'])
        self.assertEqual(first['resolution'], 'VPN 클라이언트 재설치')
        self.assertEqual([i['id'] for i in r['knowledge']], [self.article['id']])
        self.assertIn('알려진 오류(KEDB)', r['knowledge'][0]['reasons'])
        top = r['assignees'][0]
        self.assertEqual(top['id'], str(self.agent.id))
        self.assertTrue(top['reasons'][0].startswith('유사 건 2건 처리'))
        self.assertTrue(all(0 <= i['score'] <= 100 for i in r['similar'] + r['knowledge'] + r['assignees']))
        # group members see them too; the requester and other groups do not
        self.assertEqual(self.recs(self.agent)['similar'][0]['id'], self.old1['id'])
        self.recs(self.employee, 403)
        self.recs(self.other_agent, 404)
        self.recs(self.foreign, 404)

    def test_adopt_assignee_assigns_and_records(self):
        r = self.recs()
        t = Ticket.objects.get(id=self.new['id'])
        out = self.call(self.manager, f'/api/v1/recommendations/{self.new["id"]}',
                        {'kind': 'ASSIGNEE', 'target_id': str(self.agent.id), 'outcome': 'ADOPTED', 'expected_version': t.row_version})
        self.assertEqual(out['assignment']['assignee']['id'], str(self.agent.id))
        self.assertEqual(out['score'], r['assignees'][0]['score'])
        self.assertEqual(Ticket.objects.get(id=self.new['id']).assignee_id, self.agent.id)
        f = RecommendationFeedback.objects.get(ticket_id=self.new['id'])
        self.assertEqual((f.kind, f.outcome, f.actor_id), ('ASSIGNEE', 'ADOPTED', self.manager.id))
        self.assertTrue(f.reasons)
        self.assertTrue(AuditEvent.objects.filter(action='RECOMMENDATION_ADOPTED', entity_id=self.new['id']).exists())
        # the current assignee is no longer suggested, and the decision is listed with the recommendations
        r = self.recs()
        self.assertNotIn(str(self.agent.id), [i['id'] for i in r['assignees']])
        self.assertEqual(r['feedback'][0]['outcome'], 'ADOPTED')

    def test_dismiss_needs_reason_and_hides_item(self):
        path = f'/api/v1/recommendations/{self.new["id"]}'
        self.call(self.agent, path, {'kind': 'SIMILAR', 'target_id': self.old2['id'], 'outcome': 'DISMISSED'}, 422)
        self.call(self.agent, path, {'kind': 'SIMILAR', 'target_id': self.old2['id'], 'outcome': 'DISMISSED', 'note': '원인이 다름'})
        self.assertNotIn(self.old2['id'], [i['id'] for i in self.recs()['similar']])
        # only what is recommended now can be decided
        self.call(self.agent, path, {'kind': 'SIMILAR', 'target_id': self.printer['id'], 'outcome': 'ADOPTED'}, 409)
        self.call(self.agent, path, {'kind': 'SIMILAR', 'target_id': self.old2['id'], 'outcome': 'ADOPTED'}, 409)
        self.call(self.agent, path, {'kind': 'KNOWLEDGE', 'target_id': self.article['id'], 'outcome': 'ADOPTED'})
        self.call(self.agent, path, {'kind': 'OTHER', 'target_id': self.article['id'], 'outcome': 'ADOPTED'}, 422)
        self.call(self.employee, path, {'kind': 'KNOWLEDGE', 'target_id': self.article['id'], 'outcome': 'ADOPTED'}, 403)
        self.call(self.other_agent, path, {'kind': 'KNOWLEDGE', 'target_id': self.article['id'], 'outcome': 'ADOPTED'}, 404)
        stats = self.call(self.manager, '/api/v1/recommendations/stats?days=30', method='get')
        by = {k['kind']: k for k in stats['kinds']}
        self.assertEqual((by['SIMILAR']['dismissed'], by['KNOWLEDGE']['adopted'], by['KNOWLEDGE']['adoption_rate']), (1, 1, 100.0))
        self.call(self.agent, '/api/v1/recommendations/stats', expected=403, method='get')
        self.call(self.manager, '/api/v1/recommendations/stats?days=0', expected=422, method='get')

    def test_panels_are_hidden_by_default(self):
        self.call(self.agent, f'/api/v1/recommendations/{self.new["id"]}',
                  {'kind': 'SIMILAR', 'target_id': self.old2['id'], 'outcome': 'DISMISSED', 'note': '원인이 다름'})
        for person in (self.agent, self.manager):
            self.client.force_login(person.user)
            response = self.client.get(f'/work/incidents/{self.new["id"]}')
            self.assertFalse({'recommendations', 'recommendation_feedback'} & {x.get('key') for x in response.context['sections']})
            self.assertNotIn('recommendation', [c['key'] for c in response.context['commands']])
            self.assertNotContains(response, '추천 채택')
        self.assertTrue(self.recs()['similar'])  # the API and past decisions stay

    def test_saved_layout_with_panels_stays_valid(self):
        from .app_runtime import related_keys
        for key in ('INCIDENT', 'SERVICE_REQUEST'):
            self.assertLessEqual({'recommendations', 'recommendation_feedback'}, set(related_keys(key)))

    @override_settings(RECOMMENDATIONS_VISIBLE=True)
    def test_detail_screen_shows_section_and_command(self):
        self.client.force_login(self.agent.user)
        page = self.client.get(f'/work/incidents/{self.new["id"]}').content.decode()
        self.assertIn('추천 판단 저장', page)
        self.assertIn('/api/v1/recommendations/', page)
        self.assertNotIn('data-knowledge-search', page)  # the group queue: take the record first (ADR-063)
        self.client.force_login(self.manager.user)
        self.assertContains(self.client.get(f'/work/incidents/{self.new["id"]}'), 'VPN 터널 연결 실패 조치')
        self.client.force_login(self.employee.user)
        page = self.client.get(f'/portal/incidents/{self.new["id"]}').content.decode()
        self.assertNotIn('추천 판단 저장', page)


@override_settings(SECURE_SSL_REDIRECT=False)
class RequestRecommendationTests(CatalogFixtures, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.build_catalog()

    def run_op(self, p, op, data, target=None):
        from . import services as s
        return s.execute(p, op, data, uuid.uuid4().hex, uuid.uuid4(), target)[0]

    def request(self, fulfil=False):
        r = self.run_op(self.employee, 'req_create', {'catalog_version_id': self.version_id, 'values': VALUES})
        r = self.run_op(self.peer, 'req_decision', {'decision': 'APPROVE', 'reason': '확인 사유', 'expected_version': r['version']}, uuid.UUID(r['id']))
        if fulfil:
            r = self.run_op(self.manager, 'req_assign', {'assignee_id': str(self.agent.id), 'expected_version': r['version']}, uuid.UUID(r['id']))
            for action in ('START', 'FULFILL'):
                r = self.run_op(self.agent, 'req_action', {'action': action, 'reason': '처리 내용', 'expected_version': r['version']}, uuid.UUID(r['id']))
        return r

    def test_service_request_recommendations(self):
        done = self.request(fulfil=True)
        new = self.request()
        self.client.force_login(self.agent.user)
        r = self.client.get(f'/api/v1/recommendations/{new["id"]}').json()
        self.assertEqual(r['object'], 'SERVICE_REQUEST')
        self.assertEqual(r['similar'][0]['id'], done['id'])
        self.assertEqual(r['similar'][0]['url'], f'/portal/requests/{done["id"]}')
        self.assertEqual(r['assignees'][0]['id'], str(self.agent.id))
        self.assertNotContains(self.client.get(f'/portal/requests/{new["id"]}'), '추천 채택')  # hidden by default
        with override_settings(RECOMMENDATIONS_VISIBLE=True):
            self.assertContains(self.client.get(f'/portal/requests/{new["id"]}'), '추천 판단 저장')
        self.client.force_login(self.employee.user)
        self.assertEqual(self.client.get(f'/api/v1/recommendations/{new["id"]}').status_code, 403)
