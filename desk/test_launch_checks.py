"""운영 시작 전 확인 (ADR-092): the list, the badges, the question before the first record and the notice."""
from django.utils import timezone

from . import launch_checks as launch, numbers
from .models import AuditEvent, BusinessCalendar, EnvironmentChoice, LaunchCheck, Notification, Person, SystemProperty, Ticket
from .test_incident_problem_standard import Base


class LaunchCheckTests(Base):
    def setUp(self):
        super().setUp()
        EnvironmentChoice.objects.create()  # the environment is chosen before this list opens (ADR-102)

    def rows(self): return {row['key']: row for row in launch.listing(self.org)}

    def confirm(self, key, person=None, value=None):
        return self.post(person or self.admin, f'/api/v1/launch-checks/{key}', dict(value=value or self.rows()[key]['stored']))

    def register(self, person, answer=None):
        self.client.force_login(person.user)
        extra = {'HTTP_X_LAUNCH_PROMPT': answer} if answer else {}
        import json, uuid
        return self.client.post('/api/v1/incidents', json.dumps(dict(title='접속 장애', description='연결이 되지 않습니다.', impact=2, urgency=2)), content_type='application/json', HTTP_IDEMPOTENCY_KEY=uuid.uuid4().hex, **extra)

    def test_an_administrator_confirms_each_item_with_the_value_shown(self):
        BusinessCalendar.objects.create(organization=self.org, name='평일', timezone='Asia/Seoul', weekdays=[0, 1, 2, 3, 4], starts_at='09:00', ends_at='18:00', holidays=['2026-01-01'])
        self.assertEqual({row['state'] for row in self.rows().values()}, {'OPEN'})
        self.assertEqual(self.rows()['calendar']['value'], '평일 월화수목금 09:00~18:00, 휴일 1일')
        year = timezone.localdate().year
        self.assertIn(f'INC-{year}-000001', self.rows()['number']['value'])
        self.assertEqual(self.confirm('number', person=self.agent).status_code, 403)
        self.assertEqual(self.confirm('none', value='x').status_code, 404)
        self.assertEqual(self.confirm('number', value='순번 4자리').json()['error']['code'], 'SETTING_CHANGED')
        told = self.ok(self.confirm('number'))
        self.assertEqual((told['state_label'], told['what'], told['by']), ('확정', '확정', self.admin.display_name))
        row = self.rows()['number']
        self.assertEqual((row['state'], row['confirmed_by']), ('CONFIRMED', self.admin.display_name))
        self.assertTrue(AuditEvent.objects.filter(action='LAUNCH_SETTING_CONFIRMED', actor=self.admin).exists())

    def test_a_value_changed_after_the_confirmation_opens_the_item_again(self):
        self.ok(self.confirm('number')); self.ok(self.confirm('customers'))
        SystemProperty.objects.create(organization=self.org, key='number.digits', value='5', updated_by=self.admin)
        SystemProperty.objects.create(organization=self.org, key='customer.several', value='false', updated_by=self.admin)
        for key in ('number', 'customers'):
            self.assertEqual((self.rows()[key]['state'], self.rows()[key]['changed']), ('OPEN', True))

    def test_the_console_lists_open_items_until_all_are_confirmed(self):
        self.client.force_login(self.admin.user)
        first = self.client.get('/console')
        self.assertContains(first, 'data-launch="number"')
        self.assertTrue(first.context['launch_now'])  # opens by itself once in a login
        self.assertFalse(self.client.get('/console').context['launch_now'])
        self.client.logout(); self.client.force_login(self.admin.user)
        self.assertTrue(self.client.get('/console').context['launch_now'])
        self.assertContains(self.client.get('/?classic=1'), 'data-launch-waiting')
        self.client.logout(); self.client.force_login(self.admin.user)
        self.assertTrue(self.client.get('/').context['launch_now'])  # on the home, where a login leads
        for path in ('/', '/console'): self.assertFalse(self.client.get(path).context['launch_now'])
        self.assertTrue(self.client.get('/?launch=open').context['launch_now'])
        for key in launch.ITEMS: self.ok(self.confirm(key))
        self.assertNotContains(self.client.get('/console'), 'id="launch-checks"')
        self.assertNotContains(self.client.get('/?classic=1'), 'data-launch-waiting')
        page = self.client.get('/console/launch-checks')
        self.assertContains(page, self.admin.display_name)
        self.assertEqual(page.context['launch_history'].__len__(), len(launch.ITEMS))
        self.client.force_login(self.agent.user)
        self.assertNotContains(self.client.get('/?classic=1'), 'data-launch-waiting')

    def test_an_administrator_is_asked_once_before_the_first_record(self):
        refused = self.register(self.admin, 'ask')
        self.assertEqual((refused.status_code, refused.json()['error']['code']), (409, 'LAUNCH_NOT_CONFIRMED'))
        self.assertIn('건 번호 형식', refused.json()['error']['message'])
        self.assertFalse(Ticket.objects.filter(organization=self.org).exists())
        self.assertFalse(LaunchCheck.objects.exists())
        self.ok(self.register(self.admin, 'yes'), 201)
        self.assertFalse(Notification.objects.filter(link=launch.URL).exists())
        self.assertEqual(LaunchCheck.objects.filter(action='STARTED', actor=self.admin).count(), len(launch.ITEMS))
        self.ok(self.register(self.admin, 'ask'), 201)

    def test_a_confirmed_setting_is_not_asked_about(self):
        for key in launch.ITEMS: self.ok(self.confirm(key))
        self.ok(self.register(self.admin, 'ask'), 201)
        self.ok(self.register(self.employee, 'ask'), 201)
        self.assertFalse(Notification.objects.filter(link=launch.URL).exists())

    def test_anyone_else_registers_without_being_stopped_and_the_administrators_are_told_once(self):
        self.ok(self.register(self.employee, 'ask'), 201)
        told = Notification.objects.filter(link=launch.URL)
        self.assertEqual({n.recipient_id for n in told}, {p.id for p in Person.objects.filter(organization=self.org) if launch._administrator(p)})
        self.assertIn('건 번호 형식', told[0].body)
        before = told.count()
        self.ok(self.register(self.employee, 'ask'), 201)
        self.assertEqual(told.count(), before)

    def test_a_program_of_an_administrator_is_not_stopped(self):
        self.ok(self.register(self.admin), 201)
        self.assertTrue(Notification.objects.filter(link=launch.URL).exists())

    def test_the_setting_pages_say_when_it_is_decided_and_when_it_is_locked(self):
        self.client.force_login(self.admin.user)
        self.assertContains(self.client.get('/console/properties'), '첫 건 이후 변경 불가')
        self.ok(self.register(self.employee), 201)
        self.client.force_login(self.admin.user)
        self.assertContains(self.client.get('/console/properties'), '잠김')
        rows = {x['key']: x for x in self.client.get('/api/v1/system-properties').json()['properties']}
        self.assertTrue(all(rows[key]['locked'] for key in numbers.PROPERTIES))
        self.assertFalse(rows['report.max_rows']['locked'])
        self.assertEqual(self.confirm('number').json()['error']['code'], 'ALREADY_STARTED')

    def test_what_can_be_changed_later_is_kept_apart_from_what_locks(self):
        self.client.force_login(self.admin.user)
        body = self.client.get('/console').content.decode()
        self.assertLess(body.index('data-launch-group="locks"'), body.index('data-launch="number"'))
        self.assertLess(body.index('data-launch="number"'), body.index('data-launch-group="free"'))
        self.assertEqual(body.count('data-launch-group='), 2)
        def check(number, other):
            for key, row in self.rows().items():
                self.assertEqual(row['state_label'], number if row['locks'] else other, key)
                self.assertEqual('언제든' in row['why'], not row['locks'], key)
        check('확정 필요', '확인 필요')
        asked = self.register(self.admin, 'ask').json()['error']['message'].split('\n')
        self.assertEqual([('바꿀 수 없습니다' in line, '언제든 바꿀 수 있습니다' in line) for line in asked if '장애 응답' in line or '건 번호' in line], [(True, False), (False, True)])
        self.ok(self.register(self.employee), 201)
        check('잠김', '변경 가능')
        self.assertEqual(launch.badge(self.org, 'sla')['text'], '언제든 변경 (새 건부터)')

    def test_every_setting_page_shows_the_way_back_to_the_list(self):
        from .models import RoleGrant
        RoleGrant.objects.get_or_create(organization=self.org, person=self.admin, role='SERVICE_MANAGER')
        self.client.force_login(self.admin.user)
        for item in launch.ITEMS.values():
            for where, back in (('home', '/?launch=open'), ('list', '/console?launch=open'), ('page', launch.URL)):
                page = self.client.get(f"{item['url']}{'&' if '?' in item['url'] else '?'}launch={where}")
                self.assertContains(page, 'data-launch-return'); self.assertContains(page, f'href="{back}"')
            self.assertNotContains(self.client.get(item['url']), 'data-launch-return')

    def test_the_first_record_locks_random_numbers_too(self):
        SystemProperty.objects.create(organization=self.org, key='number.sequential', value='false', updated_by=self.admin)
        self.ok(self.register(self.employee), 201)
        self.assertEqual(self.rows()['number']['state'], 'CLOSED')

    def test_a_later_record_costs_one_query(self):
        self.ok(self.register(self.employee), 201)
        SystemProperty.objects.filter(organization=self.org).delete()
        with self.assertNumQueries(1): launch.starting(self.org, 'INC')
        with self.assertNumQueries(0): launch.starting(self.org, 'KB')
