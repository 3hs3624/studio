"""I1 (ADR-040): role-based start centers on the home page; portlets run as the reader and never widen access."""
import json
import uuid

from django.test import TestCase, override_settings

from . import services as s
from .conditions import validate
from . import objects
from .models import AuditEvent, ObjectList
from .test_catalog import CatalogFixtures


@override_settings(SECURE_SSL_REDIRECT=False)
class StartCenterTests(CatalogFixtures, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.build_catalog()
        cls.open_list = ObjectList.objects.create(organization=cls.org, code='OPEN_INC', name='열린 장애', object_key='INCIDENT', columns=['number', 'title', 'status'],
                                                  condition=validate({'field': 'status', 'op': 'not_in', 'value': ['CLOSED']}, objects.fields(cls.org, 'INCIDENT'), cls.admin),
                                                  sort_key='created_at', page_size=25, updated_by=cls.admin)

    def send(self, method, path, data, expected=200, person=None):
        self.client.force_login((person or self.admin).user)
        r = getattr(self.client, method)(path, data=json.dumps(data), content_type='application/json', HTTP_IDEMPOTENCY_KEY=uuid.uuid4().hex)
        self.assertEqual(r.status_code, expected, r.content.decode()[:400])
        return r.json()

    def incident(self, who, title):
        return s.execute(who, 'create', {'title': title, 'description': '설명', 'impact': 2, 'urgency': 2}, uuid.uuid4().hex, uuid.uuid4())[0]

    def center(self, code, roles, portlets, priority=100, active=True):
        c = self.send('post', '/api/v1/start-centers', {'code': code, 'name': code.title(), 'roles': roles, 'portlets': portlets, 'priority': priority}, 201)
        if active:
            c = self.send('patch', f"/api/v1/start-centers/{c['id']}", {'active': True, 'expected_version': c['version']})
        return c

    def home(self, person, query=''):
        self.client.force_login(person.user)
        r = self.client.get('/' + query)
        self.assertEqual(r.status_code, 200)
        return r.content.decode()

    def test_validation_and_permissions(self):
        base = {'code': 'DESK', 'name': '서비스데스크', 'roles': ['SERVICE_MANAGER'], 'portlets': [{'type': 'INBOX'}]}
        self.send('post', '/api/v1/start-centers', base, 403, person=self.agent)
        self.send('post', '/api/v1/start-centers', {**base, 'roles': ['NOPE']}, 422)
        self.send('post', '/api/v1/start-centers', {**base, 'portlets': [{'type': 'CHART'}]}, 422)
        self.send('post', '/api/v1/start-centers', {**base, 'portlets': [{'type': 'RESULT_SET', 'title': 't', 'object': 'INCIDENT', 'list': 'NONE'}]}, 422)
        self.send('post', '/api/v1/start-centers', {**base, 'portlets': [{'type': 'LINKS', 'title': 't', 'links': [{'label': 'x', 'path': '//evil.example.com'}]}]}, 422)
        self.send('post', '/api/v1/start-centers', {**base, 'portlets': [{'type': 'LINKS', 'title': 't', 'links': [{'label': 'x', 'path': 'https://evil.example.com'}]}]}, 422)
        self.send('post', '/api/v1/start-centers', {**base, 'portlets': [{'type': 'KPI', 'title': 't', 'object': 'INCIDENT', 'list': 'OPEN_INC', 'warn': 10, 'alarm': 5}]}, 422)
        self.send('post', '/api/v1/start-centers', {**base, 'portlets': [{'type': 'NOTICE', 'title': 't', 'text': 'x', 'html': '<b>'}]}, 422)
        c = self.send('post', '/api/v1/start-centers', base, 201)
        self.assertFalse(c['active'])
        self.send('post', '/api/v1/start-centers', base, 409)
        self.send('patch', f"/api/v1/start-centers/{c['id']}", {'active': True, 'expected_version': 99}, 409)
        self.assertTrue(AuditEvent.objects.filter(action='START_CENTER_CREATED').exists())
        self.client.force_login(self.admin.user)
        self.assertEqual(self.client.get('/console/start-centers').status_code, 200)
        self.assertEqual(self.client.get(f"/console/start-centers/{c['id']}").status_code, 200)

    def test_home_shows_role_centers_as_tabs_and_classic_fallback(self):
        self.center('DESK', ['SERVICE_MANAGER'], [
            {'type': 'NOTICE', 'title': '오늘의 공지', 'text': '변경 동결 기간 안내-7Q'},
            {'type': 'LINKS', 'title': '바로가기', 'links': [{'label': '장애 처리 화면', 'path': '/work/incidents'}, {'label': '보안 관리 화면', 'path': '/console/security'}]}])
        self.center('DESK2', ['SERVICE_MANAGER'], [{'type': 'NOTICE', 'title': '두 번째', 'text': '두번째-센터-9K'}], priority=200)
        self.center('OFF', ['SERVICE_MANAGER'], [{'type': 'NOTICE', 'title': 'x', 'text': '꺼진센터-3Z'}], priority=1, active=False)
        page = self.home(self.manager)
        self.assertIn('변경 동결 기간 안내-7Q', page)
        self.assertIn('장애 처리 화면', page)
        self.assertNotIn('보안 관리 화면', page)  # the manager's menus do not include security console
        self.assertNotIn('꺼진센터-3Z', page)
        self.assertIn('/?sc=DESK2', page)
        self.assertIn('두번째-센터-9K', self.home(self.manager, '?sc=DESK2'))
        self.assertNotIn('변경 동결 기간 안내-7Q', self.home(self.manager, '?classic=1'))
        self.assertNotIn('변경 동결 기간 안내-7Q', self.home(self.employee))  # no center for this role: standard portal

    def test_result_set_and_kpi_run_as_the_reader(self):
        self.incident(self.employee, '직원 장애-A1')
        self.incident(self.peer, '동료 장애-B2')
        self.center('ALL', ['EVERYONE'], [
            {'type': 'INBOX'},
            {'type': 'RESULT_SET', 'title': '열린 장애 목록', 'object': 'INCIDENT', 'list': 'OPEN_INC', 'limit': 5},
            {'type': 'KPI', 'title': '열린 장애 수', 'object': 'INCIDENT', 'list': 'OPEN_INC', 'warn': 2, 'alarm': 3}])
        mine = self.home(self.employee)
        self.assertIn('직원 장애-A1', mine)
        self.assertNotIn('동료 장애-B2', mine)  # requester sees only own incidents
        self.assertIn('내가 할 일', mine)
        from . import start_centers
        from .models import StartCenter
        c = StartCenter.objects.get(code='ALL')
        kpi = lambda p: next(x for x in start_centers.render(p, c) if x['type'] == 'KPI')
        self.assertEqual((kpi(self.employee)['total'], kpi(self.employee)['state']), (1, 'OK'))
        self.assertEqual((kpi(self.manager)['total'], kpi(self.manager)['state']), (2, 'WARN'))
        ObjectList.objects.filter(id=self.open_list.id).update(active=False)
        self.assertEqual(kpi(self.manager)['error'], '목록을 사용할 수 없습니다.')
        self.assertIn('목록을 사용할 수 없습니다.', self.home(self.manager))
