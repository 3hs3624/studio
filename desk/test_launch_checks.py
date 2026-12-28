"""운영 시작 전 확인 (ADR-092): the list, the badges, the question before the first record and the notice."""
from django.utils import timezone

from . import launch_checks as launch, numbers
from .models import AuditEvent, LaunchCheck, Notification, Person, SystemProperty, Tenant, Ticket
from .test_incident_problem_standard import Base


class LaunchCheckTests(Base):
    def rows(self): return {row['key']: row for row in launch.listing(self.org)}

    def confirm(self, key, person=None, value=None):
        return self.post(person or self.admin, f'/api/v1/launch-checks/{key}', dict(value=value or self.rows()[key]['stored']))

    def register(self, person, answer=None):
        self.client.force_login(person.user)
        extra = {'HTTP_X_LAUNCH_PROMPT': answer} if answer else {}
        import json, uuid
        return self.client.post('/api/v1/incidents', json.dumps(dict(title='접속 장애', description='연결이 되지 않습니다.', impact=2, urgency=2)), content_type='application/json', HTTP_IDEMPOTENCY_KEY=uuid.uuid4().hex, **extra)

    def test_an_administrator_confirms_each_item_with_the_value_shown(self):
        self.assertEqual({row['state'] for row in self.rows().values()}, {'OPEN'})
        year = timezone.localdate().year
        self.assertIn(f'INC-{year}-000001', self.rows()['number']['value'])
        self.assertEqual(self.confirm('number', person=self.agent).status_code, 403)
        self.assertEqual(self.confirm('none', value='x').status_code, 404)
        self.assertEqual(self.confirm('number', value='순번 4자리').json()['error']['code'], 'SETTING_CHANGED')
        self.ok(self.confirm('number'))
        row = self.rows()['number']
        self.assertEqual((row['state'], row['confirmed_by']), ('CONFIRMED', self.admin.display_name))
        self.assertTrue(AuditEvent.objects.filter(action='LAUNCH_SETTING_CONFIRMED', actor=self.admin).exists())

    def test_a_value_changed_after_the_confirmation_opens_the_item_again(self):
        self.ok(self.confirm('number')); self.ok(self.confirm('customers'))
        SystemProperty.objects.create(organization=self.org, key='number.digits', value='5', updated_by=self.admin)
        Tenant.objects.create(organization=self.org, code='BETA', name='베타산업')
        for key in ('number', 'customers'):
            self.assertEqual((self.rows()[key]['state'], self.rows()[key]['changed']), ('OPEN', True))

    def test_the_console_lists_open_items_until_all_are_confirmed(self):
        self.client.force_login(self.admin.user)
        self.assertContains(self.client.get('/console'), 'data-launch="number"')
        self.assertContains(self.client.get('/?classic=1'), 'data-launch-waiting')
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
        self.assertContains(self.client.get('/console/properties'), '운영 전 결정')
        self.ok(self.register(self.employee), 201)
        self.client.force_login(self.admin.user)
        self.assertContains(self.client.get('/console/properties'), '잠김')
        rows = {x['key']: x for x in self.client.get('/api/v1/system-properties').json()['properties']}
        self.assertTrue(all(rows[key]['locked'] for key in numbers.PROPERTIES))
        self.assertFalse(rows['report.max_rows']['locked'])
        self.assertEqual(self.confirm('number').json()['error']['code'], 'ALREADY_STARTED')

    def test_random_numbers_are_never_decided_by_a_record(self):
        SystemProperty.objects.create(organization=self.org, key='number.sequential', value='false', updated_by=self.admin)
        self.ok(self.register(self.employee), 201)
        self.assertEqual(self.rows()['number']['state'], 'OPEN')
        self.assertFalse(LaunchCheck.objects.filter(item='number').exists())

    def test_a_later_record_costs_one_query(self):
        self.ok(self.register(self.employee), 201)
        SystemProperty.objects.filter(organization=self.org).delete()
        with self.assertNumQueries(1): launch.starting(self.org, 'INC')
        with self.assertNumQueries(0): launch.starting(self.org, 'KB')
