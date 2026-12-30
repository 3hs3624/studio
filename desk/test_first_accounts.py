"""ADR-104: an installation made with the temp- names gets the short ones at its next start."""
import io
import json
import tempfile
from pathlib import Path
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import TestCase, override_settings

from . import first_accounts, scheduler
from .models import Group, Membership, Person, RoleGrant, SecurityEvent


@override_settings(SECURE_SSL_REDIRECT=False)
class RenamingTests(TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(); self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / 'accounts.json'
        self.start()
        self.passwords = {a['username']: a['password'] for a in self.file()}
        for name in first_accounts.NAMES: get_user_model().objects.filter(username=name).update(username='temp-' + name)
        data = json.loads(self.path.read_text())
        for account in data['accounts']: account['username'] = 'temp-' + account['username']
        self.path.write_text(json.dumps(data, ensure_ascii=False))

    def start(self):
        out = io.StringIO()
        call_command('bootstrap_local_access', credential_file=str(self.path), stdout=out, stderr=out)
        return out.getvalue()

    def file(self): return json.loads(self.path.read_text())['accounts']

    def names(self): return set(Person.objects.values_list('user__username', flat=True))

    def login(self, username, password): return self.client.post('/login/', {'username': username, 'password': password}).status_code == 302

    def test_only_the_names_change(self):
        kept = lambda: (set(Person.objects.values_list('id', 'user__password', 'session_epoch', 'profile__full_name')), set(RoleGrant.objects.values_list('person', 'role')), set(Membership.objects.values_list('person', 'group')))
        before = kept()
        admin = Person.objects.get(user__username='temp-admin')
        self.client.force_login(admin.user)
        self.start()
        self.assertEqual(self.client.get('/api/v1/me').status_code, 200)  # whoever is logged in stays logged in
        self.assertEqual(self.names(), set(first_accounts.NAMES))
        self.assertEqual(kept(), before)
        self.assertEqual({a['username']: a['password'] for a in self.file()}, self.passwords)
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(SecurityEvent.objects.get(person=admin, action='ACCOUNT_RENAMED').detail, 'temp-admin → admin')
        self.client.logout()
        self.assertTrue(self.login('admin', self.passwords['admin']))
        self.client.logout()
        self.assertFalse(self.login('temp-admin', self.passwords['admin']))
        content = self.path.read_bytes()
        self.start()
        self.assertEqual((self.path.read_bytes(), SecurityEvent.objects.filter(action='ACCOUNT_RENAMED').count()), (content, 5))

    def test_a_name_in_use_is_left_alone(self):
        organization = Group.objects.get().organization
        own = Person.objects.create(organization=organization, user=get_user_model().objects.create_user(username='Admin', password='test-only-password'), display_name='회사 관리자')
        RoleGrant.objects.create(organization=organization, person=own, role='ORG_ADMIN')
        out = self.start()
        self.assertIn('another account is called admin', out)
        self.assertEqual(self.names(), {'Admin', 'temp-admin', 'manager', 'employee', 'assets', 'buyer'})
        self.assertEqual({a['username'] for a in self.file()}, {'temp-admin', 'manager', 'employee', 'assets', 'buyer'})
        self.start()  # the service still starts
        with override_settings(STUDIO_ENVIRONMENT='development'):
            from .account_switch import may
            get_user_model().objects.filter(id=own.user_id).update(username='admin')
            self.assertTrue(may(Person.objects.get(user__username='temp-admin')))
            self.assertFalse(may(Person.objects.get(user__username='admin')))
            out = io.StringIO(); call_command('setup_test_accounts', stdout=out)
            self.assertEqual(set(RoleGrant.objects.filter(person=own).values_list('role', flat=True)), {'ORG_ADMIN'})
        with override_settings(STUDIO_PLATFORM_OPERATORS=['temp-admin']):
            self.assertFalse(scheduler.operator(Person.objects.get(user__username='admin')))

    def test_an_unwritable_or_broken_file_changes_nothing(self):
        with mock.patch.object(Path, 'replace', side_effect=PermissionError):
            self.assertIn('keep their old names', self.start())
        self.assertIn('temp-admin', self.names())
        self.assertFalse(SecurityEvent.objects.filter(action='ACCOUNT_RENAMED').exists())
        self.path.write_text('not json')
        self.assertIn('keep their old names', self.start())
        self.assertIn('temp-admin', self.names())

    def test_a_restored_backup_and_an_interrupted_start(self):
        self.start()
        get_user_model().objects.filter(username='admin').update(username='temp-admin')  # old database, new file
        self.start()
        self.assertIn('admin', self.names())
        data = json.loads(self.path.read_text())
        data['accounts'][0]['username'] = 'temp-admin'  # new database, old file
        self.path.write_text(json.dumps(data))
        self.start()
        self.assertEqual({a['username'] for a in self.file()}, set(first_accounts.NAMES))

    def test_settings_with_the_old_name_go_on_working(self):
        with override_settings(STUDIO_PLATFORM_OPERATORS=['temp-admin'], AUTH_MODE='sso', SSO_BREAK_GLASS_USERS=['temp-admin']):
            self.start()
            self.assertTrue(scheduler.operator(Person.objects.get(user__username='admin')))
            self.assertFalse(scheduler.operator(Person.objects.get(user__username='manager')))
            self.assertTrue(self.login('admin', self.passwords['admin']))
            self.client.logout()
            self.assertFalse(self.login('manager', self.passwords['manager']))
