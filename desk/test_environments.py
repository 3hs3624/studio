"""운영 환경 선택 (ADR-102): who sees and changes the environment, the first choice, and what the choice switches."""
from importlib import import_module

from django.apps import apps
from django.test import override_settings

from . import account_switch, environments as env
from .models import AuditEvent, EnvironmentChoice, Person, RoleGrant
from .test_incident_problem_standard import Base

BADGE = 'class="environment-badge {}">{}</span>'


@override_settings(STUDIO_ENVIRONMENT='development')
class EnvironmentTests(Base):
    def choose(self, value, person=None, **more):
        given = dict(value=value, expected=env.current() if env.chosen() else '', **({'reason': '환경 전환'} if env.chosen() else {}))
        return self.post(person or self.admin, '/api/v1/environment', {**given, **more})

    def page(self, person, path='/?classic=1'):
        self.client.force_login(person.user)
        return self.client.get(path)

    def register(self):
        return self.post(self.agent, '/api/v1/incidents', dict(title='접속 장애', description='연결이 되지 않습니다.', impact=2, urgency=2))

    def test_a_new_installation_asks_a_system_administrator_until_the_environment_is_chosen(self):
        for path in ('/', '/console'):
            page = self.page(self.admin, path)
            self.assertContains(page, 'id="environment-ask"'); self.assertContains(page, f'data-redirect="{path}?launch=open"')
            self.assertNotContains(page, 'id="launch-list"')  # one question at a time
            self.assertRegex(page.content.decode(), r'value="development" required checked')  # the value given at the installation
        self.assertNotContains(self.page(self.manager, '/'), 'environment-ask')
        self.ok(self.choose('staging'))
        page = self.page(self.admin, '/?launch=open')
        self.assertNotContains(page, 'environment-ask'); self.assertContains(page, 'id="launch-list"')
        self.assertEqual(env.current(), 'staging')
        self.assertContains(self.page(self.admin, '/console/environment'), '최초 설치 시 선택')
        self.assertTrue(AuditEvent.objects.filter(action='ENVIRONMENT_CHOSEN', actor=self.admin).exists())

    def test_an_installation_in_use_is_not_asked_and_keeps_its_environment(self):
        import_module('desk.migrations.0101_environment_choice').keep(apps, None)
        self.assertNotContains(self.page(self.admin, '/'), 'environment-ask')
        self.assertEqual(env.current(), 'development')
        with override_settings(STUDIO_ENVIRONMENT='staging'): self.assertEqual(env.current(), 'staging')  # still the server setting
        self.ok(self.choose('production'))
        self.assertEqual(env.current(), 'production')

    def test_the_history_cannot_be_changed_or_deleted(self):
        from django.db import DatabaseError, transaction
        row = EnvironmentChoice.objects.create(value='development')
        for attempt in (lambda: EnvironmentChoice.objects.filter(id=row.id).update(value='production'), lambda: EnvironmentChoice.objects.filter(id=row.id).delete()):
            with self.assertRaises(DatabaseError), transaction.atomic(): attempt()
        self.assertEqual(env.current(), 'development')

    def test_only_system_administrators_see_the_production_environment(self):
        developer = Person.objects.get(id=self.peer.id)
        RoleGrant.objects.create(organization=self.org, person=developer, role='DEVELOPER')
        for value, text in env.LABELS.items():
            EnvironmentChoice.objects.create(value=value)
            for person, path in ((self.admin, '/?classic=1'), (self.admin, '/console'), (self.employee, '/?classic=1'), (self.agent, '/?classic=1'), (developer, '/console')):
                page = self.page(person, path)
                if person == self.admin or value != 'production': self.assertContains(page, BADGE.format(value, text))
                else: self.assertNotContains(page, 'environment-badge'); self.assertNotContains(page, '운영 환경')

    def test_only_a_system_administrator_chooses(self):
        RoleGrant.objects.create(organization=self.org, person=self.peer, role='DEVELOPER')
        for person in (self.employee, self.agent, self.manager, self.peer):
            self.assertEqual(self.choose('production', person).status_code, 403)
            self.assertEqual(self.page(person, '/console/environment').status_code, 403)
        self.assertNotContains(self.page(self.peer, '/console'), '/console/environment')
        self.assertContains(self.page(self.admin, '/console'), '/console/environment')
        self.assertFalse(env.chosen())

    def test_a_change_needs_a_reason_and_the_environment_shown(self):
        self.assertEqual(self.choose('test').status_code, 422)
        self.ok(self.choose('development'))
        self.assertEqual(self.choose('staging', reason='').status_code, 422)
        self.assertEqual(self.choose('development').json()['error']['code'], 'NOT_CHANGED')
        for expected in ('', 'production'): self.assertEqual(self.choose('staging', expected=expected).json()['error']['code'], 'SETTING_CHANGED')
        self.ok(self.choose('staging'))
        self.assertEqual(list(EnvironmentChoice.objects.order_by('created_at').values_list('before', 'value', 'reason')),
                         [('development', 'development', '최초 설치 시 선택'), ('development', 'staging', '환경 전환')])

    def test_production_blocks_registration_until_the_locking_settings_are_confirmed(self):
        self.ok(self.choose('production'))
        self.assertEqual(self.register().json()['error']['code'], 'GO_LIVE_NOT_CONFIRMED')
        self.ok(self.choose('development'))
        self.assertEqual(self.register().status_code, 201)

    def test_records_of_production_keep_the_account_switch_closed(self):
        self.assertEqual(self.register().status_code, 201)  # registered in development: no obstacle
        self.assertTrue(account_switch.enabled())
        self.ok(self.choose('production')); self.assertFalse(account_switch.enabled())
        self.ok(self.choose('development')); self.assertTrue(account_switch.enabled())  # tried out, nothing registered
        self.ok(self.choose('production'))
        self.assertEqual(self.register().status_code, 201)
        self.ok(self.choose('development')); self.assertFalse(account_switch.enabled())
        self.assertContains(self.page(self.admin, '/console/environment'), '운영 환경에서 등록한 건이 있어')

    def test_an_installation_that_was_production_by_its_server_setting(self):
        with override_settings(STUDIO_ENVIRONMENT='production'):
            EnvironmentChoice.objects.create()
            for key in ('number', 'customers'):
                from .launch_checks import state
                self.ok(self.post(self.admin, f'/api/v1/launch-checks/{key}', dict(value=state(self.org, key)['stored'])))
            self.assertEqual(self.register().status_code, 201)
            self.ok(self.choose('staging'))
            self.assertEqual(env.current(), 'staging'); self.assertFalse(account_switch.enabled())
