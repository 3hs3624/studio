"""Process-based side menu, in-progress lists and 할 일 pages (ADR-062)."""
import json
import uuid
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.utils import timezone

from . import menu_layout as ml, my_work, packages, services as s
from .menu_access import MENUS
from .menu_icons import ICONS, ITEM_ICONS, group_icon
from .models import AuditEvent, BusinessCalendar, ChangeApproval, ChangeRequest, MenuLayout, Person, Problem, RoleGrant, RoleMenuPolicy, SLAInstance, SLAPolicy, Ticket
from .test_catalog import CatalogFixtures, VALUES


@override_settings(SECURE_SSL_REDIRECT=False)
class MenuLayoutTests(CatalogFixtures, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.build_catalog()
        calendar = BusinessCalendar.objects.create(organization=cls.org, name='상시', timezone='Asia/Seoul', weekdays=[0, 1, 2, 3, 4, 5, 6], starts_at='00:00', ends_at='23:59', holidays=[])
        for priority in range(1, 6): SLAPolicy.objects.create(organization=cls.org, calendar=calendar, name=f'P{priority}', priority=priority, version=1, response_minutes=60, resolution_minutes=600)

    def incident(self, title, status='IN_PROGRESS', by=None, assignee=None, group=None):
        t = s.execute(by or self.employee, 'create', {'title': title, 'description': '설명', 'impact': 2, 'urgency': 2}, uuid.uuid4().hex, uuid.uuid4())[0]
        Ticket.objects.filter(id=t['id']).update(status=status, assignee=assignee, group=group or self.group)
        return Ticket.objects.get(id=t['id'])

    def problem(self, title, status, assignee=None):
        return Problem.objects.create(organization=self.org, number='PRB-' + uuid.uuid4().hex[:8], title=title, status=status, group=self.group, assignee=assignee,
                                      created_by=self.manager, **({'root_cause': 'x', 'workaround': 'y', 'resolution': 'z'} if status != 'NEW' else {}))

    def get(self, person, path, expected=200):
        self.client.force_login(person.user)
        r = self.client.get(path)
        self.assertEqual(r.status_code, expected, path)
        return r

    def menu(self, person, path='/catalog'):
        return {g['title']: [x['label'] for x in g['links']] for g in self.get(person, path).context['nav_groups']}

    def active(self, person, path):
        return [x['label'] for g in self.get(person, path).context['nav_groups'] for x in g['links'] if x['active']]

    def save(self, person, groups, version=0, expected=200, area='SERVICE'):
        self.client.force_login(person.user)
        r = self.client.post(f'/api/v1/menu-layouts/{area}', data=json.dumps({'groups': groups, 'expected_version': version, 'reason': '메뉴 정리'}),
                             content_type='application/json', HTTP_IDEMPOTENCY_KEY=uuid.uuid4().hex)
        self.assertEqual(r.status_code, expected, r.content.decode()[:300])
        return r.json()

    # menu
    def test_process_order_and_visibility_by_role(self):
        menu = self.menu(self.manager)
        self.assertEqual(list(menu), ['할 일', '서비스요청 관리', '장애 관리', '문제 관리', '변경 관리', '구성 관리', '서비스 수준 관리', '지식 관리', '보고 · 공지'])
        self.assertEqual(menu['할 일'], ['내 할 일', '결재함', '내 요청 현황', '내 처리 현황'])
        for title, short in (('서비스요청 관리', '서비스요청'), ('장애 관리', '장애'), ('문제 관리', '문제'), ('변경 관리', '변경')):
            self.assertEqual(menu[title][:2], [f'{short} 현황', f'{short} 관리 목록'])
        employee = self.menu(self.employee)
        self.assertEqual(list(employee), ['할 일', '서비스요청 관리', '구성 관리', '지식 관리', '보고 · 공지'])
        self.assertEqual(employee['서비스요청 관리'], ['서비스 카탈로그', '웹 문서함', '피드백'])
        self.assertNotIn('서비스 수준 관리', self.menu(self.agent))
        self.assertEqual(list(self.menu(self.employee, '/notifications')), ['할 일', '내 자산'])

    def test_role_menu_policy_removes_one_process(self):
        RoleMenuPolicy.objects.create(organization=self.org, role_key='AGENT', menu_keys=['work-incidents', 'change-tasks'])
        menu = self.menu(self.agent)
        self.assertIn('장애 관리', menu)
        self.assertNotIn('문제 관리', menu)
        self.assertEqual(menu['변경 관리'], ['작업 현황', '작업 목록'])
        self.get(self.agent, '/work/problems/open', 403)

    def test_one_active_entry(self):
        t = self.incident('활성 메뉴', assignee=self.agent)
        for person, path, label in [(self.agent, '/work/incidents', '장애 관리 목록'), (self.agent, '/work/incidents/open', '장애 현황'), (self.agent, '/work/change-tasks/open', '작업 현황'), (self.agent, '/work/change-tasks', '작업 목록'), (self.agent, f'/work/incidents/{t.id}', '장애 관리 목록'),
                                    (self.employee, f'/portal/incidents/{t.id}', '내 요청 현황'), (self.employee, '/portal/requests', '내 요청 현황'), (self.manager, '/approvals', '결재함'),
                                    (self.manager, '/processes', '결재함'), (self.manager, '/knowledge/kedb', '알려진 오류'), (self.manager, '/knowledge', '지식 · FAQ'),
                                    (self.manager, '/tasks/work', '내 처리 현황'), (self.admin, '/portal/requests/open', '서비스요청 현황'), (self.admin, '/portal/requests', '서비스요청 관리 목록')]:
            with self.subTest(path=path): self.assertEqual(self.active(person, path), [label])

    def test_every_default_entry_exists_and_opens_for_a_full_operator(self):
        self.assertEqual({k for groups in ml.DEFAULTS.values() for _, keys in groups for k in keys} | {'service-home', 'notifications'}, set(ml.ITEMS))
        for g in self.get(self.manager, '/catalog').context['nav_groups']:
            for link in g['links']:
                with self.subTest(link['url']): self.get(self.manager, link['url'])

    # status list and management list
    def test_status_list_shows_only_records_in_progress(self):
        for status in ('IN_PROGRESS', 'PENDING', 'CLOSED'): self.incident('장애-' + status, status, assignee=self.agent)
        for status in ('NEW', 'KNOWN_ERROR', 'CLOSED'): self.problem('문제-' + status, status)
        titles = lambda path: {next(c['value'] for c in row['cells'] if c['key'] == 'title') for row in self.get(self.agent, path).context['items']}
        self.assertEqual(titles('/work/incidents/open'), {'장애-IN_PROGRESS', '장애-PENDING'})
        self.assertEqual(titles('/work/incidents'), {'장애-IN_PROGRESS', '장애-PENDING', '장애-CLOSED'})
        self.assertEqual(titles('/work/problems/open'), {'문제-NEW', '문제-KNOWN_ERROR'})
        self.assertEqual(titles('/work/problems'), {'문제-NEW', '문제-KNOWN_ERROR', '문제-CLOSED'})
        page = self.get(self.agent, '/work/incidents/open').content.decode()
        self.assertIn('<h1>장애 현황</h1>', page)
        self.assertNotIn('value="CLOSED"', page)
        self.get(self.agent, '/work/incidents/open?status=CLOSED', 400)
        self.get(self.employee, '/work/incidents/open', 403)

    def board(self, person, path):
        return {x['title']: {m['label']: m for m in x['metrics']} for x in self.get(person, path).context['board']['rows']}

    def test_status_board_counts_match_the_filtered_list(self):
        now = timezone.now()
        for n, (status, due) in enumerate([('IN_PROGRESS', 1), ('IN_PROGRESS', 30), ('PENDING', -1), ('CLOSED', 1)]):
            t = self.incident(f'현황 {n}', status, assignee=self.agent)
            SLAInstance.objects.filter(ticket=t).update(resolution_due_at=now + timedelta(hours=due), resolved_at=now if status == 'CLOSED' else None)
        self.incident('다른 그룹', group=self.other_group)
        board = self.board(self.agent, '/work/incidents/open')
        self.assertEqual({k: v['value'] for k, v in board['단계별'].items() if v['value']}, {'처리': 3})
        self.assertEqual(sum(v['value'] for v in board['우선순위별'].values()), 3)
        self.assertEqual([(m['value'], m['state']) for m in board['SLA'].values()], [(1, 'WARN'), (1, 'ALARM')])
        for cards in board.values():
            for m in cards.values():
                with self.subTest(m['url']): self.assertEqual(self.get(self.agent, '/work/incidents/open' + m['url']).context['total'], m['value'])
        self.problem('문제', 'ANALYSIS')
        self.assertEqual(self.board(self.agent, '/work/problems/open')['우선순위별']['P3']['value'], 1)
        self.assertEqual(list(self.board(self.agent, '/work/changes/open')), ['단계별', '표시', '유형별', '위험도별(등급)', '조치 대상'])
        s.execute(self.employee, 'req_create', {'catalog_version_id': self.version_id, 'values': VALUES}, uuid.uuid4().hex, uuid.uuid4())
        requests = self.board(self.manager, '/work/requests/open')
        self.assertEqual(list(requests), ['단계별', '표시', '우선순위별', 'SLA', '조치 대상'])
        for kind in ('requests', 'incidents', 'problems', 'changes', 'change-tasks'):  # counts of what is open, folded, and nothing else (ADR-117)
            page = self.get(self.manager, f'/work/{kind}/open')
            self.assertEqual({x['type'] for x in page.context['board']['rows']}, {'METRICS'})
            self.assertRegex(page.content.decode(), r'<details class="count-fold" data-fold="[A-Z_]+">')
        for cards in requests.values():
            for m in cards.values(): self.assertEqual(self.get(self.manager, '/work/requests/open' + m['url']).context['total'], m['value'])

    def test_management_list_defaults_to_three_months(self):
        old = self.incident('오래된 건', 'CLOSED', assignee=self.agent)
        Ticket.objects.filter(id=old.id).update(created_at=timezone.now() - timedelta(days=200))
        for n in range(26): self.incident(f'최근 {n}', assignee=self.agent)
        r = self.get(self.agent, '/work/incidents')
        self.assertEqual(r.context['total'], 26)
        self.assertContains(r, '전체 기간 보기')
        following = self.get(self.agent, f"/work/incidents?{r.context['filter_query']}&page={r.context['pages']['next']}")
        self.assertEqual(len(following.context['items']), 1)
        self.assertEqual(self.get(self.agent, '/work/incidents?period=6M').context['total'], 26)
        self.assertEqual(self.get(self.agent, '/work/incidents?period=ALL').context['total'], 27)
        self.get(self.agent, '/work/incidents?period=9Y', 400)
        self.assertEqual(self.get(self.employee, '/portal/incidents').context['total'], 27)  # own requests are never cut off
        self.assertIn('period', [c['param'] for c in self.get(self.admin, '/portal/requests').context['controls']])
        self.assertEqual(self.get(self.agent, '/work/incidents/open').context['total'], 26)

    def test_final_statuses_are_real_statuses(self):
        from . import models as m
        known = {'INCIDENT': m.STATUSES, 'SERVICE_REQUEST': m.REQUEST_STATUSES, 'PROBLEM': m.PROBLEM_STATUSES, 'CHANGE': m.CHANGE_STATUSES,
                 'RELEASE': m.RELEASE_STATUSES, 'WORK_ORDER': m.WORK_ORDER_STATUSES}
        for key, values in my_work.FINAL.items(): self.assertLessEqual(set(values), set(known[key]), key)

    # 할 일
    def titles(self, person, name, query=''):
        return {r['title'] for r in self.get(person, f'/tasks/{name}{query}').context['rows']}

    def test_todo_is_mine_plus_my_groups_queue(self):
        self.incident('내 담당', assignee=self.agent)
        self.incident('그룹 대기', 'ASSIGNED')
        self.incident('동료 담당', assignee=self.manager)
        self.incident('다른 그룹', 'ASSIGNED', group=self.other_group)
        self.incident('끝난 건', 'CLOSED', assignee=self.agent)
        self.problem('내 문제', 'NEW', self.agent)
        self.assertEqual(self.titles(self.agent, 'todo'), {'내 담당', '그룹 대기', '내 문제'})
        self.assertEqual(self.titles(self.agent, 'todo', '?scope=MINE'), {'내 담당', '내 문제'})
        self.assertEqual(self.titles(self.agent, 'todo', '?scope=GROUP'), {'그룹 대기'})
        self.assertEqual(self.titles(self.employee, 'todo'), set())
        self.assertEqual(self.titles(self.agent, 'work'), {'내 담당', '그룹 대기', '내 문제'})  # U-10
        self.assertEqual(self.titles(self.agent, 'work', '?scope=DONE'), {'끝난 건'})
        self.assertEqual(self.titles(self.employee, 'requests', '?scope=ALL') - self.titles(self.employee, 'requests'), {'끝난 건'})
        links = {x['label']: x.get('count') for x in self.get(self.agent, '/catalog').context['nav_groups'][0]['links']}
        self.assertEqual(links, {'내 할 일': 3, '결재함': 0, '내 요청 현황': 0, '내 처리 현황': 3})
        self.assertIn('<span class="nav-count">3</span>', self.get(self.agent, '/catalog').content.decode())
        self.get(self.agent, '/tasks/todo?scope=ALL', 400)
        self.assertEqual(self.get(self.agent, '/tasks/todo?page=x').context['page_number'], 1)

    def test_approval_box_collects_request_and_change_decisions(self):
        r = s.execute(self.employee, 'req_create', {'catalog_version_id': self.version_id, 'values': VALUES}, uuid.uuid4().hex, uuid.uuid4())[0]
        user = get_user_model().objects.create_user(username='cab2', password='test-only-password')
        cab = Person.objects.create(user=user, organization=self.org, display_name='cab2')
        RoleGrant.objects.create(organization=self.org, person=cab, role='CHANGE_MANAGER')
        c = s.execute(self.agent, 'chg_create', {'title': '승인 대상 변경', 'description': 'x', 'group_id': str(self.group.id), 'ci_ids': [str(self.ci.id)], 'implementation_plan': 'a',
                                                 'backout_plan': 'b', 'test_plan': 'c'}, uuid.uuid4().hex, uuid.uuid4())[0]
        ChangeRequest.objects.filter(id=c['id']).update(status='APPROVAL')
        ChangeApproval.objects.create(organization=self.org, change_id=c['id'], approver=cab)
        self.assertEqual({x['url'] for x in self.get(self.peer, '/tasks/approvals').context['rows']}, {f"/portal/requests/{r['id']}"})
        self.assertEqual(self.titles(cab, 'approvals'), {'승인 대상 변경'})
        self.assertEqual(self.titles(self.employee, 'approvals'), set())
        self.assertEqual(self.titles(self.employee, 'requests'), {Ticket.objects.get(id=r['id']).title})

    def test_paging_covers_every_source_once(self):
        for n in range(20): self.incident(f'장애 {n}', assignee=self.agent)
        for n in range(10): self.problem(f'문제 {n}', 'NEW', self.agent)
        first, second = self.titles(self.agent, 'todo'), self.titles(self.agent, 'todo', '?page=2')
        self.assertEqual((len(first), len(second), len(first | second)), (25, 5, 30))

    # configuration
    def test_layout_is_configurable_and_never_widens_access(self):
        groups = [{'title': '운영', 'items': [{'key': 'incident-all', 'label': '장애 티켓'}, {'key': 'problem-all'}, {'path': '/apps', 'label': '우리 앱'}, {'path': '/console/security', 'label': '보안'}]}]
        self.save(self.agent, groups, expected=403)
        saved = self.save(self.admin, groups)
        self.assertEqual((saved['version'], saved['customized']), (1, True))
        self.assertEqual(self.menu(self.manager), {'운영': ['장애 티켓', '문제 관리 목록', '우리 앱']})
        self.assertEqual(self.menu(self.employee), {'운영': ['우리 앱']})
        self.assertIn('자산 관리', self.menu(self.manager, '/assets'))  # other areas keep their default
        self.save(self.admin, groups, version=0, expected=409)
        for bad in ([], [{'title': 'a', 'items': [{'key': 'nope'}]}], [{'title': 'a', 'items': [{'path': '//evil.example.com', 'label': 'x'}]}],
                    [{'title': 'a', 'items': [{'key': 'ci'}, {'key': 'ci'}]}], [{'title': ' ', 'items': []}], [{'title': 'a', 'items': [], 'x': 1}]):
            self.save(self.admin, bad, version=1, expected=422)
        manifest = packages.export(self.org)
        self.assertEqual([(c['key'], c['data']['groups']) for c in manifest['components'] if c['kind'] == 'menu_layout'], [('SERVICE', groups)])
        self.assertFalse(self.save(self.admin, None, version=1)['customized'])
        self.assertIn('장애 관리', self.menu(self.manager))
        self.assertEqual(AuditEvent.objects.filter(action='MENU_LAYOUT_SAVED').count(), 2)

    def test_console_page(self):
        self.assertContains(self.get(self.admin, '/console/menus'), 'data-menu-editor')
        self.assertEqual(self.get(self.admin, '/console/menus/ASSET').status_code, 200)
        self.get(self.admin, '/console/menus/NOPE', 404)
        self.get(self.manager, '/console/menus', 403)
        self.get(self.foreign, '/console/menus')
        MenuLayout.objects.create(organization=self.org, area='SERVICE', groups=[{'title': 'x', 'items': [{'key': 'removed-later'}, {'key': 'catalog'}]}], updated_by=self.admin)
        self.assertEqual(self.menu(self.employee), {'x': ['서비스 카탈로그']})
        self.assertNotEqual(self.menu(self.foreign), {'x': ['서비스 카탈로그']})
        self.assertIn('menus', MENUS)

    def test_icons_of_the_folded_menu(self):  # ADR-114
        from .standard_process import MENUS as STANDARD, menu_groups
        self.assertEqual(set(ITEM_ICONS), set(ml.ITEMS))
        self.assertLessEqual(set(ITEM_ICONS.values()), set(ICONS))
        for area in ml.DEFAULTS:  # nothing to set by hand: every shipped group has an icon, and no two of one menu share it
            for groups in [ml.default_groups(area)] + ([menu_groups(area)] if area in STANDARD else []):
                icons = [group_icon(g) for g in groups]
                self.assertNotIn('folder', icons)
                self.assertEqual(len(icons), len(set(icons)), (area, icons))
        groups = [{'title': '운영', 'icon': 'people', 'items': [{'key': 'incident-all'}]}, {'title': '앱', 'items': [{'path': '/apps', 'label': '우리 앱'}]}]
        for bad in ('nope', '', 3, ['people']): self.save(self.admin, [dict(groups[0], icon=bad)], expected=422)
        self.assertEqual(self.save(self.admin, groups)['groups'], groups)
        page = self.get(self.manager, '/catalog')
        self.assertEqual([g['icon'] for g in page.context['nav_groups']], ['people', 'apps'])
        self.assertContains(page, ICONS['people'][1])
        manifest = packages.export(self.org)
        self.assertEqual([c['data']['groups'] for c in manifest['components'] if c['kind'] == 'menu_layout'], [groups])

    def test_hidden_entries_and_groups_keep_their_place_and_are_not_drawn(self):  # ADR-119
        groups = [{'title': '나의 할일', 'items': [{'key': 'my-todo'}, {'key': 'my-work', 'label': '나의 처리현황', 'hidden': True}, {'key': 'notifications', 'hidden': True}]},
                  {'title': '장애', 'hidden': True, 'icon': 'bell', 'items': [{'key': 'incident-all', 'label': '장애목록'}, {'key': 'reports'}]},
                  {'title': '빈 묶음', 'items': [{'path': '/apps', 'label': '우리 앱', 'hidden': True}]}]
        for bad in ('true', 1, None):
            self.save(self.admin, [dict(groups[0], hidden=bad)], expected=422)
            self.save(self.admin, [{'title': 'a', 'items': [{'key': 'ci', 'hidden': bad}]}], expected=422)
        self.assertEqual(self.save(self.admin, groups)['groups'], groups)
        self.assertEqual(self.menu(self.manager), {'나의 할일': ['내 할 일']})
        page = self.get(self.manager, '/catalog')
        self.assertEqual(page.context['common_links'], [])  # what is hidden here does not come back under 공통 업무
        self.assertIn('/reports', [x['url'] for x in self.get(self.manager, '/assets').context['common_links']])  # other areas are not touched
        self.get(self.manager, '/work/incidents'); self.get(self.manager, '/tasks/work')  # the display only: the screens still open
        self.assertEqual(ml.title_of(self.org, '/work/incidents', '장애 관리'), '장애목록')
        self.assertEqual([c['data']['groups'] for c in packages.export(self.org)['components'] if c['kind'] == 'menu_layout'], [groups])
        shown = [dict(g, items=[{k: v for k, v in i.items() if k != 'hidden'} for i in g['items']], hidden=False) for g in groups]
        saved = self.save(self.admin, shown, version=1)['groups']
        self.assertNotIn('hidden', json.dumps(saved))  # only what is hidden is stored
        self.assertEqual(self.menu(self.manager), {'나의 할일': ['내 할 일', '나의 처리현황', '알림함'], '장애': ['장애목록', '보고서'], '빈 묶음': ['우리 앱']})

    def test_home_row_is_a_setting_hidden_by_default(self):  # ADR-114
        def set_row(value, version, expected=200, by=None):
            self.client.force_login((by or self.admin).user)
            r = self.client.post('/api/v1/system-properties/nav.home_link', data=json.dumps({'value': value, 'expected_version': version, 'reason': '홈 줄'}),
                                 content_type='application/json', HTTP_IDEMPOTENCY_KEY=uuid.uuid4().hex)
            self.assertEqual(r.status_code, expected, r.content.decode()[:300])
        self.assertNotContains(self.get(self.manager, '/catalog'), 'class="nav-home portal-link"')
        self.assertContains(self.get(self.admin, '/console/menus'), '통합 홈 줄 · 숨김')
        set_row('true', 0, 403, self.manager)
        set_row('true', 0)
        for path in ('/', '/catalog', '/assets'): self.assertContains(self.get(self.manager, path), 'class="nav-home portal-link" href="/"')
        self.assertContains(self.get(self.admin, '/console/menus'), '통합 홈 줄 · 보임')
        set_row('false', 1)
        self.assertNotContains(self.get(self.manager, '/catalog'), 'class="nav-home portal-link"')
        self.assertContains(self.get(self.manager, '/catalog'), 'class="shell-title" href="/"')
