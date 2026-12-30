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
        user = get_user_model().objects.create_user(username='admin', password='test-only-password')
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
            self.assertIn('id="account-switch"', page); self.assertIn('aria-label="admin으로 돌아가기"', page)
        self.assertEqual(self.client.get('/console').status_code, 403)  # the rights are those of the account
        self.assertRedirects(self.go(self.tester), '/')
        self.assertEqual(self.current(), 'admin')
        self.assertNotIn('account_switch', self.client.session)
        self.assertEqual(self.client.get('/console').status_code, 200)
        self.assertEqual(list(SecurityEvent.objects.filter(action='ACCOUNT_SWITCHED').order_by('created_at').values_list('person', 'detail')), [
            (self.agent.id, 'admin 로그인 · admin → agent'), (self.employee.id, 'admin 로그인 · agent → employee'), (self.tester.id, 'admin 로그인 · employee → admin')])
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
        self.assertEqual(self.current(), 'admin')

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


@override_settings(STUDIO_ENVIRONMENT='development')
class TestRoleTests(TestCase):
    """setup_test_roles: what the integration test needs on the accounts of the installer."""
    def setUp(self):
        import tempfile
        folder = tempfile.TemporaryDirectory(); self.addCleanup(folder.cleanup)
        self.run_command('bootstrap_local_access', credential_file=folder.name + '/accounts.json')
        self.assets = Person.objects.get(user__username='assets')

    def run_command(self, name, **options):
        from io import StringIO
        from django.core.management import call_command
        out = StringIO(); call_command(name, stdout=out, **options); return out.getvalue()

    def roles(self): return set(RoleGrant.objects.filter(person=self.assets).values_list('role', flat=True))

    def start(self): return self.run_command('setup_test_accounts', start=True)

    def test_the_start_gives_the_role_once_and_not_again_after_it_was_taken_away(self):
        from .models import AuditEvent
        others = set(RoleGrant.objects.exclude(person=self.assets).values_list('person', 'role'))
        self.assertIn('assets', self.start())
        self.assertEqual(self.roles(), {'ASSET_MANAGER', 'STOCK_MANAGER', 'RESOURCE_READER', 'CONFIGURATION_MANAGER'})
        self.assertEqual(AuditEvent.objects.get(action='ROLES_CHANGED', entity_id=self.assets.id).actor.user.username, 'admin')
        self.assertEqual(self.start(), '')
        RoleGrant.objects.filter(person=self.assets, role='CONFIGURATION_MANAGER').delete()
        self.start()
        self.assertNotIn('CONFIGURATION_MANAGER', self.roles())
        self.assertEqual(set(RoleGrant.objects.exclude(person=self.assets).values_list('person', 'role')), others)
        self.assertEqual(Person.objects.count(), 5)

    def test_not_in_production_or_without_the_accounts(self):
        from django.core.management.base import CommandError
        for environment in ('production', 'unspecified'):
            with override_settings(STUDIO_ENVIRONMENT=environment):
                self.assertEqual(self.start(), '')
                with self.assertRaises(CommandError): self.run_command('setup_test_accounts')
        self.assertNotIn('CONFIGURATION_MANAGER', self.roles())
        Person.objects.filter(user__username='admin').update(active=False)
        self.assertEqual(self.start(), '')
        with self.assertRaises(CommandError): self.run_command('setup_test_accounts')
        self.assertEqual((Person.objects.count(), self.roles() & {'CONFIGURATION_MANAGER'}), (5, set()))

    def table(self):
        """Section 6 of the scenarios, read from the installation."""
        from .models import Membership
        names = lambda **kw: set(Membership.objects.filter(**kw).values_list('person__user__username', flat=True))
        return dict(roles={u: set(RoleGrant.objects.filter(person__user__username=u).values_list('role', flat=True)) for u in ('admin', 'manager', 'assets', 'buyer', 'worker1', 'worker2', 'worker3', 'user1', 'user_auth1', 'employee')},
                    groups={g: names(group__name=g) for g in ('서비스요청 접수그룹', '변경자문위원회(CAB)', '보안 그룹', '요청부서장', '서비스요청 신청대상')},
                    managers={(m.group.name, m.person.user.username) for m in Membership.objects.filter(manager=True)},
                    department=set(Person.objects.filter(department__name='요청부서').values_list('user__username', flat=True)))

    def test_one_command_prepares_the_table_of_the_scenarios(self):
        from .handover import heads
        from .models import Group, Membership
        self.run_command('setup_test_accounts')
        found = self.table()
        self.assertGreater(found['roles'].pop('admin'), {'ORG_ADMIN', 'SERVICE_MANAGER', 'POLICY_APPROVER'})  # every role and group (ADR-107)
        self.assertEqual({'admin' in found['groups'][g] for g in found['groups']}, {True})
        for people in found['groups'].values(): people.discard('admin')
        self.assertEqual(found['roles'], {
            'manager': {'SERVICE_MANAGER', 'AGENT', 'INTAKE', 'RESOURCE_READER', 'SOLUTION_OPERATOR', 'POLICY_APPROVER', 'PROBLEM_MANAGER', 'RELEASE_MANAGER', 'KNOWLEDGE_REVIEWER'},
            'assets': {'ASSET_MANAGER', 'STOCK_MANAGER', 'RESOURCE_READER', 'CONFIGURATION_MANAGER'}, 'buyer': {'PROCUREMENT_MANAGER'}, 'worker1': {'AGENT'}, 'worker2': {'AGENT'}, 'worker3': {'AGENT'},
            'user1': set(), 'user_auth1': set(), 'employee': set()})
        self.assertEqual(found['groups'], {'서비스요청 접수그룹': {'manager', 'worker1', 'worker2', 'worker3'}, '변경자문위원회(CAB)': {'manager', 'worker1', 'worker2'},
                                           '보안 그룹': {'manager', 'worker3'}, '요청부서장': {'user_auth1'}, '서비스요청 신청대상': {'user1', 'employee'}})
        self.assertEqual(found['managers'], {('서비스요청 접수그룹', 'manager'), ('요청부서장', 'user_auth1')})
        self.assertEqual(found['department'], {'user1', 'employee', 'user_auth1'})
        self.assertTrue(Group.objects.get(name='보안 그룹').security)
        self.assertEqual([x.user.username for x in heads(Person.objects.get(user__username='user1'))], ['user_auth1'])
        self.assertFalse(get_user_model().objects.get(username='user1').has_usable_password())
        self.client.force_login(Person.objects.get(user__username='admin').user)  # in through the switcher, although there is no password
        with override_settings(SECURE_SSL_REDIRECT=False):
            self.assertRedirects(self.client.post('/account/switch', {'person': str(Person.objects.get(user__username='user1').id)}), '/')
        # again: nothing changes; what an administrator set up is kept
        extra = Membership.objects.create(organization=self.assets.organization, person=self.assets, group=Group.objects.get(name='보안 그룹'))
        found = self.table()
        self.assertIn('바꾼 것이 없습니다', self.run_command('setup_test_accounts'))
        self.assertEqual(self.table(), found)
        self.assertTrue(Membership.objects.filter(id=extra.id).exists())

    def test_keeps_the_groups_and_accounts_that_are_there(self):
        from .models import Department, Group
        organization = self.assets.organization
        old = Group.objects.create(organization=organization, code='SR_DEMO_INTAKE', name='접수팀')
        elsewhere = Department.objects.create(organization=organization, code='D1', name='총무부')
        worker = Person.objects.create(organization=organization, user=get_user_model().objects.create_user(username='user1', password='test-only-password'), display_name='김요청', department=elsewhere)
        out = self.run_command('setup_test_accounts')
        self.assertIn('총무부', out)
        worker.refresh_from_db()
        self.assertEqual((worker.department, worker.display_name, worker.user.has_usable_password()), (elsewhere, '김요청', True))
        self.assertFalse(Group.objects.filter(code='SR_INTAKE').exists())
        self.assertEqual(set(old.membership_set.values_list('person__user__username', flat=True)), {'manager', 'worker1', 'worker2', 'worker3', 'admin'})  # admin: ADR-107
