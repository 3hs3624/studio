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

    # ---- D1 (ADR-060): areas, widths, metrics, menus, cards, header actions, packages ----

    def page(self, person, path):
        self.client.force_login(person.user)
        r = self.client.get(path)
        self.assertEqual(r.status_code, 200)
        return r.content.decode()

    def test_system_area_center_replaces_system_page_for_its_roles(self):
        c = self.center('SVC_DESK', ['SERVICE_MANAGER'], [{'type': 'NOTICE', 'title': '서비스 공지', 'text': '서비스영역-공지-4R'}])
        self.send('patch', f"/api/v1/start-centers/{c['id']}", {'area': 'SERVICE', 'expected_version': c['version']})
        self.assertIn('서비스영역-공지-4R', self.page(self.manager, '/systems/service'))
        self.assertNotIn('서비스영역-공지-4R', self.page(self.manager, '/systems/service?classic=1'))
        self.assertIn('/systems/service?classic=1', self.page(self.manager, '/systems/service'))
        self.assertNotIn('서비스영역-공지-4R', self.home(self.manager))  # another area: home keeps its own page
        self.assertNotIn('서비스영역-공지-4R', self.page(self.employee, '/systems/service'))  # role does not match
        self.assertNotIn('서비스영역-공지-4R', self.page(self.manager, '/systems/asset'))
        self.send('patch', f"/api/v1/start-centers/{c['id']}", {'area': 'NOWHERE', 'expected_version': c['version'] + 1}, 422)

    def test_metrics_menu_cards_and_widths(self):
        self.incident(self.employee, '직원 장애-M1')
        self.incident(self.peer, '동료 장애-M2')
        portlets = [
            {'type': 'METRICS', 'items': [{'label': '열린 장애-지표', 'object': 'INCIDENT', 'list': 'OPEN_INC', 'path': '/portal/incidents'},
                                          {'label': '승인 대기-지표', 'metric': 'PENDING_APPROVALS'},
                                          {'label': '알림-지표', 'metric': 'UNREAD_NOTIFICATIONS'}]},
            {'type': 'MENU', 'area': 'SERVICE', 'width': 'HALF'},
            {'type': 'LINKS', 'title': '자주 찾는 업무', 'style': 'CARDS', 'width': 'HALF',
             'links': [{'label': '서비스 요청하기-카드', 'path': '/catalog', 'description': '필요한 서비스를 찾아 신청-설명'},
                       {'label': '보안 관리-카드', 'path': '/console/security'}]}]
        self.center('ALL', ['EVERYONE'], portlets)
        from . import start_centers
        from .models import StartCenter
        c = StartCenter.objects.get(code='ALL')
        view = start_centers.render(self.employee, c)
        metrics = {m['label']: m for m in view[0]['metrics']}
        self.assertEqual(metrics['열린 장애-지표']['value'], 1)  # own incidents only
        self.assertEqual(metrics['열린 장애-지표']['url'], '/portal/incidents')
        self.assertEqual(metrics['승인 대기-지표']['url'], '/approvals')
        self.assertEqual(start_centers.render(self.manager, c)[0]['metrics'][0]['value'], 2)
        self.assertEqual([x['width'] for x in view], ['FULL', 'HALF', 'HALF'])
        menu_labels = [link['label'] for g in view[1]['groups'] for link in g['links']]
        self.assertIn('서비스 카탈로그', menu_labels)
        self.assertNotIn('서비스 현황', menu_labels)  # the area page itself is not repeated
        self.assertNotIn('장애 관리 목록', menu_labels)  # employee cannot work incidents
        self.assertIn('장애 관리 목록', [link['label'] for g in start_centers.render(self.manager, c)[1]['groups'] for link in g['links']])
        page = self.home(self.employee)
        self.assertIn('필요한 서비스를 찾아 신청-설명', page)
        self.assertNotIn('보안 관리-카드', page)
        self.assertIn('width-half', page)
        bad = {'code': 'BAD', 'name': 'x', 'roles': ['EVERYONE']}
        self.send('post', '/api/v1/start-centers', {**bad, 'portlets': [{'type': 'NOTICE', 'title': 't', 'text': 'x', 'width': 'HUGE'}]}, 422)
        self.send('post', '/api/v1/start-centers', {**bad, 'portlets': [{'type': 'METRICS', 'items': [{'label': 'x', 'metric': 'SALARY'}]}]}, 422)
        self.send('post', '/api/v1/start-centers', {**bad, 'portlets': [{'type': 'METRICS', 'items': [{'label': 'x', 'object': 'INCIDENT', 'list': 'NONE'}]}]}, 422)
        self.send('post', '/api/v1/start-centers', {**bad, 'portlets': [{'type': 'METRICS', 'items': []}]}, 422)
        self.send('post', '/api/v1/start-centers', {**bad, 'portlets': [{'type': 'MENU', 'area': 'ADMIN'}]}, 422)
        self.send('post', '/api/v1/start-centers', {**bad, 'portlets': [{'type': 'LINKS', 'title': 't', 'style': 'BIG', 'links': [{'label': 'x', 'path': '/catalog'}]}]}, 422)

    def test_header_actions_follow_roles_and_menus(self):
        c = self.center('ACT', ['EVERYONE'], [{'type': 'NOTICE', 'title': '공지', 'text': '머리버튼-5T'}])
        self.send('patch', f"/api/v1/start-centers/{c['id']}", {'expected_version': c['version'], 'actions': [
            {'label': '관리자 버튼-AA', 'path': '/work/incidents', 'roles': ['SERVICE_MANAGER']},
            {'label': '모두 버튼-BB', 'path': '/catalog'},
            {'label': '콘솔 버튼-CC', 'path': '/console/security'}]})
        mine = self.home(self.employee)
        self.assertIn('모두 버튼-BB', mine)
        self.assertNotIn('관리자 버튼-AA', mine)
        self.assertNotIn('콘솔 버튼-CC', mine)
        self.assertIn('관리자 버튼-AA', self.home(self.manager))
        self.send('patch', f"/api/v1/start-centers/{c['id']}", {'expected_version': c['version'] + 1, 'actions': [{'label': 'x', 'path': 'https://evil.example.com'}]}, 422)
        self.send('patch', f"/api/v1/start-centers/{c['id']}", {'expected_version': c['version'] + 1, 'actions': [{'label': str(i), 'path': '/catalog'} for i in range(4)]}, 422)

    def test_start_centers_travel_in_packages(self):
        from . import packages
        from .models import StartCenter
        c = self.center('PKG_SVC', ['SERVICE_MANAGER'], [{'type': 'MENU', 'area': 'SERVICE'}])
        self.send('patch', f"/api/v1/start-centers/{c['id']}", {'area': 'SERVICE', 'expected_version': c['version'], 'actions': [{'label': '요청', 'path': '/catalog'}]})
        rows = [r for r in packages.components(self.org) if r[0] == 'start_center']
        self.assertEqual([(r[1], r[3]['area'], r[3]['actions'][0]['label']) for r in rows], [('PKG_SVC', 'SERVICE', '요청')])
        manifest = packages.export(self.org)
        StartCenter.objects.filter(code='PKG_SVC').update(area='HOME', actions=[], row_version=9)
        result, _ = packages.apply(self.admin, {'manifest': manifest, 'reason': '복원'}, uuid.uuid4())
        self.assertTrue(result['applied'], result)
        restored = StartCenter.objects.get(code='PKG_SVC')
        self.assertEqual((restored.area, restored.actions), ('SERVICE', [{'label': '요청', 'path': '/catalog'}]))

    def test_console_page_carries_visual_editor_data(self):
        self.center('ED', ['EVERYONE'], [{'type': 'INBOX'}, {'type': 'METRICS', 'items': [{'label': '승인', 'metric': 'PENDING_APPROVALS'}]}])
        from .models import StartCenter
        page = self.page(self.admin, f"/console/start-centers/{StartCenter.objects.get(code='ED').id}")
        self.assertIn('data-start-center-editor', page)
        self.assertIn('start-center-designer-data', page)
        self.assertIn('start-center-designer.js', page)
        self.assertIn('OPEN_INC', page)  # designed lists offered to the editor
        self.assertIn('todo-count', page)  # the INBOX preview has its task counts

    # ---- D5 (ADR-060): report and realtime SLA portlets ----

    def test_report_portlet_runs_live_as_the_reader(self):
        from . import reports, start_centers
        from .models import ReportDefinition, StartCenter
        params = reports._params('DESIGNER', {'object': 'INCIDENT', 'group_by': ['status'], 'measure': 'COUNT', 'chart': 'BAR'}, self.manager)
        ReportDefinition.objects.create(organization=self.org, code='INC_BY_STATUS', name='상태별 장애', dataset='DESIGNER', params=params, owner=self.manager)
        self.incident(self.employee, '보고서 장애-R1')
        self.incident(self.peer, '보고서 장애-R2')
        self.center('RPT', ['EVERYONE'], [{'type': 'REPORT', 'title': '상태별 장애-포틀릿', 'report': 'INC_BY_STATUS', 'limit': 5}, {'type': 'SLA_LIVE'}])
        c = StartCenter.objects.get(code='RPT')
        manager_view = start_centers.render(self.manager, c)
        self.assertEqual(sum(r[-1] for r in manager_view[0]['rows']), 2)
        self.assertIsNotNone(manager_view[0]['chart'])
        self.assertTrue(manager_view[0]['url'].startswith('/reports/'))  # the owner may open the definition
        agent_view = start_centers.render(self.agent, c)[0]
        self.assertEqual((agent_view['rows'], agent_view.get('url')), ([], None))  # the worker's own scope, no link to another's report
        self.assertEqual(start_centers.render(self.employee, c)[0]['error'], '보고서를 사용할 수 없습니다.')  # no dataset capability
        self.assertIn('contracts', manager_view[1])
        self.assertIn('error', start_centers.render(self.employee, c)[1])
        page = self.home(self.manager)
        self.assertIn('상태별 장애-포틀릿', page)
        self.assertIn('chart-bar', page)
        self.assertIn('적용 중인 SLA 계약이 없습니다.', page)
        bad = {'code': 'BAD2', 'name': 'x', 'roles': ['EVERYONE']}
        self.send('post', '/api/v1/start-centers', {**bad, 'portlets': [{'type': 'REPORT', 'title': 't', 'report': 'NOPE'}]}, 422)
        self.send('post', '/api/v1/start-centers', {**bad, 'portlets': [{'type': 'REPORT', 'title': 't', 'report': 'INC_BY_STATUS', 'limit': 99}]}, 422)

    def test_portlet_audience_and_required_permission(self):
        from . import start_centers
        from .models import StartCenter
        self.center('AUD', ['EVERYONE'], [
            {'type': 'NOTICE', 'title': 'w', 'text': '처리자용-W1', 'audience': 'WORKERS'},
            {'type': 'NOTICE', 'title': 'r', 'text': '요청자용-R1', 'audience': 'REQUESTERS'},
            {'type': 'NOTICE', 'title': 'd', 'text': '배포권한-D1', 'requires': 'delivery.read'},
            {'type': 'NOTICE', 'title': 'n', 'text': '권한요청-N1', 'lacks': 'delivery.read'}])
        c = StartCenter.objects.get(code='AUD')
        texts = lambda p: [x['text'] for x in start_centers.render(p, c)]
        self.assertEqual(texts(self.employee), ['요청자용-R1', '권한요청-N1'])
        self.assertIn('처리자용-W1', texts(self.manager))
        self.assertNotIn('요청자용-R1', texts(self.manager))
        self.assertIn('배포권한-D1', texts(self.admin))
        self.assertNotIn('권한요청-N1', texts(self.admin))
        bad = {'code': 'BAD3', 'name': 'x', 'roles': ['EVERYONE']}
        self.send('post', '/api/v1/start-centers', {**bad, 'portlets': [{'type': 'INBOX', 'requires': 'god.mode'}]}, 422)
        self.send('post', '/api/v1/start-centers', {**bad, 'portlets': [{'type': 'INBOX', 'audience': 'BOSSES'}]}, 422)
        self.send('post', '/api/v1/start-centers', {**bad, 'portlets': [{'type': 'INBOX', 'requires': 'delivery.read', 'lacks': 'delivery.read'}]}, 422)

    def test_cards_per_row_is_one_to_eight_and_only_for_cards(self):
        from .models import StartCenter
        metrics = {'type': 'METRICS', 'items': [{'label': '승인', 'metric': 'PENDING_APPROVALS'}]}
        links = {'type': 'LINKS', 'title': '이동', 'links': [{'label': '알림', 'path': '/notifications'}]}
        cards = {**links, 'style': 'CARDS'}
        c = self.center('PERROW', ['EVERYONE'], [{**metrics, 'per_row': 8, 'items': metrics['items'] * 8}, {**cards, 'per_row': 2}, metrics])
        row = StartCenter.objects.get(id=c['id'])
        self.assertEqual([x.get('per_row') for x in row.portlets], [8, 2, None])  # nothing is stored when nothing is chosen
        self.client.force_login(self.employee.user)
        page = self.client.get('/')
        self.assertContains(page, 'start-center-metrics per-row-8"', 1)
        self.assertContains(page, 'start-center-cards per-row-2"', 1)
        self.assertContains(page, 'start-center-metrics"', 1)  # as before
        self.client.force_login(self.admin.user)
        for bad in ({**metrics, 'per_row': 0}, {**metrics, 'per_row': 9}, {**metrics, 'items': metrics['items'] * 9}, {**metrics, 'per_row': '4'}, {**metrics, 'per_row': True},
                    {**links, 'per_row': 2}, {'type': 'INBOX', 'per_row': 2}):
            self.send('patch', f"/api/v1/start-centers/{c['id']}", {'portlets': [bad], 'expected_version': row.row_version}, 422)

    def test_hidden_portlet_stays_in_the_definition_and_is_shown_to_nobody(self):
        from . import start_centers
        from .models import StartCenter
        notice = {'type': 'NOTICE', 'title': '점검 안내', 'text': '본문'}
        c = self.center('HIDE', ['EVERYONE'], [{**notice, 'hidden': True}, {'type': 'INBOX', 'hidden': False}])
        row = StartCenter.objects.get(id=c['id'])
        self.assertEqual([x.get('hidden') for x in row.portlets], [True, None])  # "false" is not stored
        self.assertEqual([x['type'] for x in start_centers.render(self.employee, row)], ['INBOX'])
        self.client.force_login(self.employee.user)
        self.assertNotContains(self.client.get('/'), '점검 안내')
        self.client.force_login(self.admin.user)
        self.assertContains(self.client.get('/console/start-centers'), '숨김 1')
        self.send('patch', f"/api/v1/start-centers/{c['id']}", {'portlets': [{**notice, 'hidden': 'yes'}], 'expected_version': row.row_version}, 422)
        self.send('patch', f"/api/v1/start-centers/{c['id']}", {'portlets': [notice], 'expected_version': row.row_version})
        self.client.force_login(self.employee.user)
        self.assertContains(self.client.get('/'), '점검 안내')
