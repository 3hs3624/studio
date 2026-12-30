"""What every screen shares (ADR-095): how values are written, lists, several records at once, linked records, files, search,
the end of a session and what a refused page says."""
import json
import uuid
from datetime import date, datetime, timedelta, timezone as utc
from unittest.mock import patch
from urllib.parse import parse_qs

from django.core.files.uploadedfile import SimpleUploadedFile
from django.http import QueryDict
from django.test import SimpleTestCase, TestCase, override_settings
from django.utils import timezone

from . import documents, durations, list_view, people_names, services as s
from .models import BusinessCalendar, Document, Group, Incident, Notification, Problem, ProcessLink, RoleGrant, SLAPolicy, Tenant, Ticket
from .templatetags import desk_tags as tags
from .test_catalog import CatalogFixtures


class WrittenValuesTests(SimpleTestCase):
    def test_times_lengths_amounts_and_shares(self):
        at = datetime(2026, 12, 28, 12, 5, 30, tzinfo=utc.utc)
        self.assertEqual((tags.local_time(at), tags.local_seconds(at), tags.local_date(at)), ('2026-12-28 21:05', '2026-12-28 21:05:30', '2026-12-28'))
        self.assertEqual((durations.span(90), durations.span(60), durations.span(0), durations.span(1530, True)), ('1시간 30분', '1시간', '0분', '1일 1시간 30분'))
        working = dict(weekdays=[0, 1, 2, 3, 4], starts_at='09:00', ends_at='18:00', holidays=[])
        always = dict(weekdays=list(range(7)), starts_at='00:00', ends_at='24:00', holidays=[])
        self.assertEqual((durations.by_calendar(1440, working), durations.by_calendar(1440, always)), ('업무 시간 24시간', '1일'))
        self.assertEqual((tags.figure(1234567), tags.money(5000, 'KRW'), tags.ratio(99.46), tags.ratio(None)), ('1,234,567', '5,000원', '99.5%', '대상 없음'))

    def test_people_are_told_apart(self):
        self.assertEqual((people_names.written('김하나', '운영팀'), people_names.written('김하나', '운영팀', False)), ('김하나 (운영팀)', '김하나 (사용 안 함)'))

    def test_pages_periods_and_conditions(self):
        rows, pages = list_view.paged(list(range(260)), {'page': '5'}, 260)
        self.assertEqual((rows[0], pages['first'], pages['to'], pages['last'], pages['steps']), (100, 101, 125, 11, [1, 0, 3, 4, 5, 6, 7, 0, 11]))
        self.assertEqual(list_view.paged([], {'page': '9'}, 0)[1]['number'], 1)  # past the end: the last page
        for wrong in ({'page': '0'}, {'limit': '101'}, {'limit': 'x'}):
            with self.assertRaises(s.BusinessError): list_view.paged([], wrong, 0)
        spans = {name: (a.isoformat(), b.isoformat()) for name, a, b in list_view.spans(date(2026, 12, 28))}
        self.assertEqual(spans, {'오늘': ('2026-12-28', '2026-12-28'), '이번 주': ('2026-12-27', '2027-01-02'), '이번 달': ('2026-12-01', '2026-12-31'), '지난달': ('2026-11-01', '2026-11-30')})
        self.assertEqual(list_view.between({'from': '20261201'}), (date(2026, 12, 1), None))
        for wrong in ({'from': '2026-02-30'}, {'from': '2026-12-02', 'to': '2026-12-01'}):
            with self.assertRaises(s.BusinessError): list_view.between(wrong)

    def test_an_address_names_the_page_and_the_size_once(self):
        _, pages = list_view.paged(list(range(260)), {'page': '2', 'limit': '50'}, 260)
        foot = list_view.turns([('q', ''), ('limit', 50)], pages)
        self.assertEqual((foot['previous'], foot['next'], foot['steps'][2]['url']), ('?limit=50&page=1', '?limit=50&page=3', '?limit=50&page=3'))
        self.assertEqual([x['url'] for x in foot['sizes']], ['?limit=25', '?limit=50', '?limit=100'])
        # an address kept from before still opens: the last page counts, the values of one condition add up
        self.assertEqual(list_view.given(QueryDict('page=1&page=2&limit=50&limit=100&status=NEW&status=&status=PENDING')), {'page': '2', 'limit': '100', 'status': 'NEW,PENDING'})

    def test_a_state_and_a_priority_have_one_colour(self):
        self.assertEqual([list_view.tone('INCIDENT', x) for x in ('IN_PROGRESS', 'CLOSED', 'PENDING', 'CANCELLED')], ['blue', 'green', 'yellow', 'gray'])
        self.assertEqual((list_view.priority_class('P2'), list_view.priority_class(2), list_view.priority_class('높음')), ('priority-2', 'priority-2', ''))


@override_settings(SECURE_SSL_REDIRECT=False)
class ScreenRuleTests(CatalogFixtures, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.build_catalog()
        calendar = BusinessCalendar.objects.create(organization=cls.org, name='상시', timezone='Asia/Seoul', weekdays=[0, 1, 2, 3, 4, 5, 6], starts_at='00:00', ends_at='23:59', holidays=[])
        for priority in range(1, 6): SLAPolicy.objects.create(organization=cls.org, calendar=calendar, name=f'P{priority}', priority=priority, version=1, response_minutes=60, resolution_minutes=600)
        cls.second = Group.objects.create(organization=cls.org, name='네트워크팀')

    def incident(self, title, status='IN_PROGRESS', assignee=None, group=None, days=0):
        t = s.execute(self.employee, 'create', {'title': title, 'description': '설명', 'impact': 2, 'urgency': 2}, uuid.uuid4().hex, uuid.uuid4())[0]
        Ticket.objects.filter(id=t['id']).update(status=status, assignee=assignee, group=group or self.group, created_at=timezone.now() - timedelta(days=days))
        return Ticket.objects.get(id=t['id'])

    def get(self, person, path, expected=200):
        self.client.force_login(person.user)
        r = self.client.get(path)
        self.assertEqual(r.status_code, expected, path)
        return r

    def send(self, person, path, data, expected=200, key=None):
        self.client.force_login(person.user)
        r = self.client.post(path, json.dumps(data), content_type='application/json', HTTP_IDEMPOTENCY_KEY=key or uuid.uuid4().hex)
        self.assertEqual(r.status_code, expected, r.content.decode()[:300])
        return r.json()

    # lists
    def test_a_list_sorts_by_its_heads_and_shows_its_conditions(self):
        a, b = self.incident('나중', days=1), self.incident('먼저')
        Incident.objects.filter(ticket=a).update(priority=1); Incident.objects.filter(ticket=b).update(priority=4)
        numbers = lambda query: [row['cells'][0]['value'] for row in self.get(self.agent, '/work/incidents' + query).context['items']]
        self.assertEqual(numbers(''), [b.number, a.number]); self.assertEqual(numbers('?sort=priority'), [a.number, b.number])
        self.assertEqual(numbers('?sort=-priority'), [b.number, a.number]); self.assertEqual(numbers('?sort=nothing'), [b.number, a.number])
        today = timezone.localdate()
        r = self.get(self.agent, f'/work/incidents?q=먼저&status=IN_PROGRESS&status=PENDING&from={today}&to={today}')
        self.assertEqual([c['label'] for c in r.context['conditions']], ['검색', *[c['label'] for c in r.context['controls'] if c['param'] == 'status'], '등록일'])
        self.assertEqual(r.context['total'], 1); self.assertContains(r, '조건 지우기')
        self.assertEqual(numbers('?status=PENDING,CLOSED'), [])
        self.get(self.agent, '/work/incidents?from=2026-02-30', 400)

    def test_every_address_at_the_foot_of_every_list_opens(self):
        from config.urls import urlpatterns
        from .metadata_views import system_list
        lists = ['/' + str(x.pattern) for x in urlpatterns if getattr(x, 'callback', None) is system_list]
        self.assertGreater(len(lists), 20)
        for n in range(4): self.incident(f'쪽 {n}', assignee=self.agent)
        for role in ('SERVICE_MANAGER', 'ASSET_MANAGER', 'PROCUREMENT_MANAGER', 'CONFIGURATION_MANAGER', 'STOCK_MANAGER'): RoleGrant.objects.get_or_create(organization=self.org, person=self.manager, role=role)
        turned = 0
        with patch.object(list_view, 'SIZES', (1, 2, 3)):
            for path in lists:
                for query in ('', '?limit=2', '?q=쪽', '?sort=-number', '?page=2'):
                    foot = self.get(self.manager, path + query).context['turns']
                    for url in {x['url'] for x in foot['steps'] + foot['sizes']} | {foot['previous'], foot['next']} - {0, None}:
                        with self.subTest(path=path, query=query, url=url):
                            self.assertTrue(all(len(v) == 1 for v in parse_qs(url[1:]).values()), url)
                            shown = self.get(self.manager, path + url).context['pages']
                            asked = parse_qs(url[1:])
                            self.assertEqual((str(shown['number']), str(shown['size'])), (asked.get('page', ['1'])[0], asked.get('limit', ['1'])[0]))
                            turned += shown['number'] > 1
        self.assertGreater(turned, 5)

    # several records at once
    def test_chosen_records_move_and_the_refused_ones_say_why(self):
        open_, held, closed = self.incident('A'), self.incident('B', assignee=self.agent), self.incident('C', 'CLOSED')
        page = self.get(self.manager, '/work/incidents')
        self.assertContains(page, 'data-bulk-open'); self.assertContains(page, f'value="{open_.id}"')
        given = {'group_id': str(self.second.id), 'ids': [str(x.id) for x in (open_, held, closed)]}
        key = uuid.uuid4().hex
        out = self.send(self.manager, '/api/v1/itsm/incidents/group', dict(given, reason='담당 조직 변경'), key=key)
        self.assertEqual((out['done'], [x['number'] for x in out['failed']]), (2, [closed.number])); self.assertTrue(out['failed'][0]['message'])
        self.assertEqual(set(Ticket.objects.filter(group=self.second).values_list('id', flat=True)), {open_.id, held.id})
        held.refresh_from_db(); self.assertIsNone(held.assignee_id)
        self.assertEqual(self.send(self.manager, '/api/v1/itsm/incidents/group', dict(given, reason='담당 조직 변경'), key=key)['done'], 2)  # the same request again

    def test_everything_that_matches_moves_and_nothing_else(self):
        for n in range(27): self.incident(f'메일 {n}')
        other = self.incident('결재')
        path, everything = '/api/v1/itsm/incidents/group', {'group_id': str(self.second.id), 'reason': '이관', 'all': {'conditions': 'q=메일&limit=25', 'mode': 'work', 'open': True}}
        self.assertEqual(self.send(self.manager, path, everything)['done'], 27)
        other.refresh_from_db(); self.assertEqual(other.group_id, self.group.id)
        self.send(self.employee, path, everything, 403)
        self.send(self.manager, path, {'group_id': str(self.second.id), 'ids': []}, 422)
        self.send(self.manager, '/api/v1/itsm/releases/group', everything, 404)
        self.send(self.manager, path, dict(everything, all={'mode': 'none'}), 400)
        self.assertNotContains(self.get(self.employee, '/portal/incidents'), 'data-bulk')

    # linked records
    def test_a_linked_record_shows_its_stage_or_nothing(self):
        t = self.incident('원 건', assignee=self.agent)
        problem = Problem.objects.create(organization=self.org, number='PRB-7', title='반복 원인', status='ANALYSIS', group=self.group, created_by=self.manager)
        ProcessLink.objects.create(organization=self.org, source_key='INCIDENT', source_id=t.id, source_number=t.number, target_key='PROBLEM', target_id=problem.id, target_number='PRB-7', reason='반복', actor=self.agent)
        from . import linked
        self.assertRegex(linked.shown(self.agent, 'PROBLEM', problem.id)['text'], r'^PRB-7 반복 원인 \(.+\)$')
        self.assertContains(self.get(self.agent, f'/work/incidents/{t.id}'), 'PRB-7 반복 원인')
        self.assertEqual(linked.shown(self.employee, 'PROBLEM', problem.id), {'text': '볼 수 없는 건', 'url': ''})
        hers = self.get(self.employee, f'/portal/incidents/{t.id}')
        self.assertNotContains(hers, 'PRB-7'); self.assertNotContains(hers, '반복 원인')

    # history
    def test_history_is_newest_first_with_both_values(self):
        t = self.incident('이력', assignee=self.agent)
        self.send(self.manager, f'/api/v1/itsm/incidents/{t.id}/assign', {'group_id': str(self.second.id), 'assignee_id': None, 'reason': '이관', 'expected_version': t.row_version})
        page = self.get(self.manager, f'/work/incidents/{t.id}?tab=history')
        # one line for the group and the assignee, with both values of each (ADR-111)
        self.assertContains(page, f'작업그룹 할당: {self.group.name} / {self.agent.display_name} → 네트워크팀 (담당자 미지정)')

    # files
    def attach(self, person, target, name, content, expected=201, key=None, folder=None):
        self.client.force_login(person.user)
        r = self.client.post('/api/v1/documents/attach', {'kind': 'INCIDENT', 'object_id': str(target.id), **({'folder_id': folder} if folder else {}), 'file': SimpleUploadedFile(name, content)}, HTTP_IDEMPOTENCY_KEY=key or uuid.uuid4().hex)
        self.assertEqual(r.status_code, expected, r.content.decode()[:300])
        return r.json()

    def test_a_file_is_put_on_a_record_from_its_screen(self):
        t = self.incident('첨부', assignee=self.agent)
        page = self.get(self.agent, f'/work/incidents/{t.id}')  # no folder of the document box is needed (ADR-115)
        self.assertContains(page, 'data-attach '); self.assertContains(page, '파일당 10MB 이하')
        key = uuid.uuid4().hex
        self.attach(self.agent, t, '보고서.txt', b'hello', key=key); self.attach(self.agent, t, '보고서.txt', b'hello', 200, key=key)
        self.assertEqual(Document.objects.count(), 1)
        page = self.get(self.agent, f'/work/incidents/{t.id}')
        self.assertContains(page, '보고서.txt'); self.assertContains(page, people_names.full(self.agent))
        self.attach(self.agent, t, 'run.exe', b'MZ', 422)
        self.assertEqual(Document.objects.count(), 1)  # a refused file leaves nothing behind
        self.attach(self.employee, t, 'a.txt', b'a')  # who registered it
        folder = self.send(self.manager, '/api/v1/document-folders', {'name': '업무 첨부', 'expected_version': 0}, 201)['id']
        self.attach(self.agent, t, '절차.txt', b'x', folder=folder); self.attach(self.employee, t, 'b.txt', b'a', 403, folder=folder)
        hers = self.get(self.employee, f'/portal/incidents/{t.id}')
        self.assertContains(hers, '보고서.txt'); self.assertNotContains(hers, '절차.txt')  # a document of the box keeps the rights of its folder
        self.assertEqual(documents.limits(self.org)['size'], 10 * 1024 * 1024)

    # search, notices, session, refusals
    def test_one_search_over_what_the_reader_may_open(self):
        t = self.incident('결재 지연')
        Problem.objects.create(organization=self.org, number='PRB-9', title='결재 서버', status='NEW', group=self.group, created_by=self.manager)
        page = self.get(self.agent, '/search?q=결재')
        self.assertContains(page, t.number); self.assertContains(page, 'PRB-9')
        self.assertNotContains(self.get(self.employee, '/search?q=결재'), 'PRB-9')
        self.get(self.agent, '/search')

    def test_all_notices_are_read_at_once(self):
        for n in range(3): Notification.objects.create(organization=self.org, recipient=self.agent, kind='REPORT_READY', object_id=uuid.uuid4(), dispatch_key=f'n{n}')
        waiting = Notification.objects.filter(recipient=self.agent, read_at__isnull=True)
        others = Notification.objects.filter(read_at__isnull=True).exclude(recipient=self.agent).count()
        self.send(self.agent, '/api/v1/notifications/read-all', {})
        self.assertFalse(waiting.exists()); self.assertEqual(Notification.objects.filter(read_at__isnull=True).exclude(recipient=self.agent).count(), others)

    def test_a_refused_page_says_what_to_do_with_a_number(self):
        page = self.get(self.employee, '/work/changes/calendar', 403)
        self.assertContains(page, '열 수 없는 화면입니다', status_code=403); self.assertContains(page, '문의 번호', status_code=403)
        self.assertNotIn('text/html', self.client.get('/api/v1/problems').get('Content-Type'))

    def test_after_an_expired_login_only_the_same_person_returns(self):
        from .views import resumed
        left = lambda: {'resume': {'user': self.agent.user_id, 'path': '/work/incidents?q=a'}}
        self.assertEqual(resumed(left(), self.agent.user_id, '/work/incidents?q=a'), '/work/incidents?q=a')
        self.assertEqual(resumed(left(), self.peer.user_id, '/work/incidents?q=a'), '/')
        self.assertEqual(resumed({}, self.peer.user_id, '/work/problems'), '/work/problems')

    def test_times_follow_the_customer(self):
        from . import clock
        calendar = BusinessCalendar.objects.create(organization=self.org, name='해외', timezone='America/New_York', weekdays=[0], starts_at='09:00', ends_at='18:00', holidays=[])
        tenant = Tenant.objects.filter(organization=self.org).first()
        try:
            Tenant.objects.filter(id=tenant.id).update(calendar=calendar)
            clock.activate(tenant.id)
            self.assertTrue(clock.elsewhere()); self.assertEqual(tags.local_time(datetime(2026, 12, 28, 12, 5, tzinfo=utc.utc)), '2026-12-28 07:05 (EST)')
        finally: timezone.deactivate()


class SettingAndChoiceTests(CatalogFixtures, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.build_catalog()

    def test_a_setting_says_from_when_a_change_counts(self):
        from .launch_checks import effect
        self.assertEqual((effect('/console/menus'), effect('/console/catalog/x'), effect('/console/catalogue'), effect('/work/incidents')), ('즉시', '새 신청부터', '', ''))

    def test_the_page_of_customers_says_that_more_can_be_added(self):
        RoleGrant.objects.get_or_create(organization=self.org, person=self.agent, role='ORG_ADMIN')
        Ticket.objects.create(organization=self.org, type='INCIDENT', title='x', description='x', requested_by=self.employee, group=Group.objects.filter(organization=self.org).first())
        self.client.force_login(self.agent.user)
        self.assertContains(self.client.get('/console/customers'), '고객사 추가는 언제든')

    def test_a_saved_value_out_of_use_stays_chosen_and_says_so(self):
        from .app_runtime import _with_saved
        gone = Group.objects.create(organization=self.org, name='옛 팀', active=False)
        field = dict(key='owner_group_id', type='select', value=str(gone.id), options=[dict(value='x', label='새 팀')])
        self.assertEqual(_with_saved(field)['options'][-1], dict(value=str(gone.id), label='옛 팀 (사용 안 함)'))
        self.assertEqual(_with_saved(dict(field, value='x')), dict(field, value='x'))
        self.assertEqual(len(_with_saved(dict(field, value=str(uuid.uuid4())))['options']), 1)

    def test_what_a_job_did_is_written_as_the_system(self):
        from .record_history import _by_system
        ticket = Ticket.objects.create(organization=self.org, type='INCIDENT', title='x', description='x', requested_by=self.employee, group=Group.objects.filter(organization=self.org).first())
        s.record(self.agent, ticket, 'INCIDENT_HOLD_ENDED', uuid.uuid4(), {}, {'reason': '보류 기한 경과', 'automatic': True})
        items = _by_system(ticket, [dict(actor='가', text='보류 기한 경과'), dict(actor='가', text='직접 재개')])
        self.assertEqual([h['actor'] for h in items], ['시스템', '가'])

    def test_a_holiday_is_shown_by_its_name(self):
        from . import sla
        from .change_calendar import _holidays
        data = dict(name='휴일 달력', timezone='Asia/Seoul', weekdays=[0, 1, 2, 3, 4], starts_at='09:00', ends_at='18:00', holidays=['2026-12-25', '2027-01-01'], holiday_names={'2026-12-25': '성탄절'})
        with self.assertRaises(s.BusinessError): sla.publish(self.manager, 'sla_calendar', dict(data, holiday_names={'2026-12-24': '전날'}), uuid.uuid4())
        made, _ = sla.publish(self.manager, 'sla_calendar', data, uuid.uuid4())
        Tenant.objects.filter(organization=self.org).update(calendar_id=made['id'])
        self.assertEqual(_holidays(self.manager), {'2026-12-25': '성탄절', '2027-01-01': '휴일'})
