"""통합테스트 계정 전환 (ADR-100)."""
import uuid
from datetime import timedelta
from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.utils import timezone
from .models import LoginSession, Person, RoleGrant, SecurityEvent
from .security_policy import state
from .tests import Fixtures


@override_settings(SECURE_SSL_REDIRECT=False, STUDIO_ENVIRONMENT='staging')
class AccountSwitchTests(Fixtures, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.build_fixtures()
        user = get_user_model().objects.create_user(username='temp-admin', password='test-only-password')
        cls.tester = Person.objects.create(user=user, organization=cls.org, display_name='조직 관리자')
        RoleGrant.objects.create(organization=cls.org, person=cls.tester, role='ORG_ADMIN')

    def setUp(self): self.client.force_login(self.tester.user)

    def go(self, person): return self.client.post('/account/switch', {'person': str(person.id)})
    def current(self): return get_user_model().objects.get(pk=self.client.session['_auth_user_id']).username

    def test_every_account_is_listed_and_the_switch_leads_there_on_and_back(self):
        Person.objects.filter(id=self.peer.id).update(active=False)
        page = self.client.get('/').content.decode()
        for person in (self.employee, self.agent, self.manager, self.admin, self.tester): self.assertIn(f'>{person.user.username} · ', page)
        self.assertIn('peer · peer (사용 안 함)', page)
        self.assertNotIn('foreign-manager', page)
        self.assertNotIn('돌아가기', page)
        for person in (self.agent, self.employee):  # from one account straight to the next
            self.assertRedirects(self.go(person), '/')
            self.assertEqual(self.current(), person.user.username)
            page = self.client.get('/').content.decode()
            self.assertIn('id="account-switch"', page); self.assertIn('temp-admin으로 돌아가기', page)
        self.assertEqual(self.client.get('/console').status_code, 403)  # the rights are those of the account
        self.assertRedirects(self.go(self.tester), '/')
        self.assertEqual(self.current(), 'temp-admin')
        self.assertNotIn('account_switch', self.client.session)
        self.assertEqual(self.client.get('/console').status_code, 200)
        self.assertEqual(list(SecurityEvent.objects.filter(action='ACCOUNT_SWITCHED').order_by('created_at').values_list('person', 'detail')), [
            (self.agent.id, 'temp-admin 로그인 · temp-admin → agent'), (self.employee.id, 'temp-admin 로그인 · agent → employee'), (self.tester.id, 'temp-admin 로그인 · employee → temp-admin')])
        self.assertFalse(SecurityEvent.objects.filter(action='LOGIN_SUCCESS', person=self.agent).exists())

    def test_nobody_else_sees_or_uses_it(self):
        for person in (self.admin, self.manager, self.employee, self.agent):
            self.client.force_login(person.user)
            self.assertNotContains(self.client.get('/'), 'account-switch')
            self.assertEqual(self.go(self.tester).status_code, 403)
        RoleGrant.objects.filter(person=self.tester).delete()
        self.client.force_login(self.tester.user)
        self.assertNotContains(self.client.get('/'), 'account-switch')
        self.assertEqual(self.go(self.agent).status_code, 403)

    def test_not_in_production_or_an_environment_without_a_name(self):
        self.go(self.agent)
        for environment in ('production', 'unspecified'):
            with override_settings(STUDIO_ENVIRONMENT=environment):
                self.client.force_login(self.tester.user)
                self.assertNotContains(self.client.get('/'), 'account-switch')
                self.assertEqual(self.go(self.agent).status_code, 403)
        self.go(self.agent)
        with override_settings(STUDIO_ENVIRONMENT='production'):
            self.assertRedirects(self.client.get('/'), '/login/')  # a session switched before does not go on

    def test_accounts_that_cannot_sign_in_and_of_others_are_refused(self):
        Person.objects.filter(id=self.peer.id).update(active=False)
        Person.objects.filter(id=self.agent.id).update(expires_on=timezone.localdate() - timedelta(days=1))
        for person in (self.peer, self.agent, self.foreign): self.assertEqual(self.go(person).status_code, 422, person)
        for wrong in ('', 'x', str(uuid.uuid4())): self.assertEqual(self.client.post('/account/switch', {'person': wrong}).status_code, 422)
        self.assertEqual(self.client.get('/account/switch').status_code, 405)
        self.assertEqual(self.current(), 'temp-admin')

    def test_ends_when_the_test_administrator_is_revoked_or_loses_the_role(self):
        for change in (lambda: Person.objects.filter(id=self.tester.id).update(session_epoch=uuid.uuid4()), lambda: RoleGrant.objects.filter(person=self.tester).delete()):
            self.client.force_login(self.tester.user); self.go(self.agent)
            self.assertEqual(self.client.get('/').status_code, 200)
            change()
            self.assertRedirects(self.client.get('/'), '/login/')

    def test_keeps_the_start_of_the_session_and_the_second_factor_of_the_administrator(self):
        started = timezone.now() - timedelta(hours=2)
        self.client.get('/')
        LoginSession.objects.filter(person=self.tester).update(started_at=started)
        session = self.client.session; session['mfa_verified_for'] = str(self.tester.id); session.save()
        credential = state(self.agent); credential.force_change = True; credential.save()  # a new password is asked of the person, not of the tester
        first = self.client.session.session_key
        self.go(self.agent)
        self.assertEqual(self.client.get('/').status_code, 200)
        self.assertEqual(LoginSession.objects.get(session_key=self.client.session.session_key).started_at, started)
        self.assertTrue(LoginSession.objects.get(session_key=first).revoked)
        self.go(self.tester)
        self.assertEqual(self.client.session['mfa_verified_for'], str(self.tester.id))

    def test_needs_the_form_token(self):
        from django.test import Client
        client = Client(enforce_csrf_checks=True); client.force_login(self.tester.user)
        self.assertEqual(client.post('/account/switch', {'person': str(self.agent.id)}).status_code, 403)
