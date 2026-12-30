"""admin holds every role, work group and customer as ordinary assignments (ADR-106)."""
import uuid

from django.contrib.auth import get_user_model
from django.test import TestCase

from . import admin_access, duties
from .access_cache import clear
from .change_rules import cab_group
from .menu_access import menu_keys
from .metadata import prop
from .models import (AdminAccess, AuditEvent, CustomRoleGrant, Group, Membership, Organization, Person, RoleDefinition, RoleGrant, SystemProperty,
                     Tenant, TenantMember)
from .permissions import BUILTIN
from .role_members import Holders, change
from .work_groups import check_queue


class AdminAccessTests(TestCase):
    def setUp(self):
        self.org = Organization.objects.create(name='가온')
        self.desk = Group.objects.create(organization=self.org, code='IT_SERVICE_DESK', name='서비스 데스크', triage=True)
        self.admin = self.person('admin', 'ORG_ADMIN')
        self.manager = self.person('manager', 'SERVICE_MANAGER', 'AGENT')
        Membership.objects.create(organization=self.org, group=self.desk, person=self.manager)
        clear()

    def person(self, name, *roles):
        person = Person.objects.create(organization=self.org, user=get_user_model().objects.create_user(name, password='x'), display_name=name)
        for role in roles: RoleGrant.objects.create(organization=self.org, person=person, role=role)
        return person

    def roles(self): return set(RoleGrant.objects.filter(person=self.admin).values_list('role', flat=True))

    def groups(self): return set(Membership.objects.filter(person=self.admin).values_list('group__code', flat=True))

    def group(self, code): return Group.objects.create(organization=self.org, code=code, name=code)

    def test_every_role_group_and_customer_is_given_once(self):
        custom = RoleDefinition.objects.create(organization=self.org, name='외부 감사')
        self.group('NET'); customer = Tenant.objects.create(organization=self.org, code='C1', name='고객 하나')
        self.assertTrue(admin_access.enroll())
        self.assertEqual(self.roles(), set(BUILTIN) - {'EVERYONE'})
        self.assertEqual(self.groups(), {'IT_SERVICE_DESK', 'NET'})
        self.assertTrue(CustomRoleGrant.objects.filter(person=self.admin, role=custom, active=True).exists())
        self.assertTrue(TenantMember.objects.filter(person=self.admin, tenant=customer).exists())
        self.assertTrue(AuditEvent.objects.filter(action='ROLES_CHANGED', entity_id=self.admin.id).exists())
        self.assertEqual(admin_access.enroll(), [])

    def test_later_groups_roles_and_customers_follow(self):
        self.group('BEFORE')
        self.assertEqual(self.groups(), set())
        admin_access.enroll()
        self.group('LATER')
        custom = RoleDefinition.objects.create(organization=self.org, name='나중 역할')
        customer = Tenant.objects.create(organization=self.org, code='C2', name='나중 고객')
        self.assertIn('LATER', self.groups())
        self.assertTrue(CustomRoleGrant.objects.filter(person=self.admin, role=custom, active=True).exists())
        self.assertTrue(TenantMember.objects.filter(person=self.admin, tenant=customer).exists())

    def test_what_is_taken_away_stays_away(self):
        custom = RoleDefinition.objects.create(organization=self.org, name='외부 감사')
        admin_access.enroll()
        Membership.objects.get(person=self.admin, group=self.desk).delete()
        for key in ('CHANGE_MANAGER', str(custom.id)): change(self.admin, key, [], [str(self.admin.id)], '운영 전 회수', uuid.uuid4())
        clear()
        self.assertEqual(admin_access.enroll(), [])
        self.assertNotIn('CHANGE_MANAGER', self.roles()); self.assertEqual(self.groups(), set())
        self.assertFalse(CustomRoleGrant.objects.filter(person=self.admin, active=True).exists())

    def test_the_property_stops_new_ones(self):
        self.assertTrue(prop(self.org, admin_access.PROPERTY))
        SystemProperty.objects.create(organization=self.org, key=admin_access.PROPERTY, value=False, updated_by=self.admin); clear()
        self.assertEqual(admin_access.enroll(), []); self.assertEqual(self.roles(), {'ORG_ADMIN'})

    def test_only_a_system_administrator_gets_them(self):
        RoleGrant.objects.filter(person=self.admin).delete(); clear()
        self.assertEqual(admin_access.enroll(), []); self.assertFalse(AdminAccess.objects.exists())

    def test_all_menus_a_role_can_open_are_open(self):
        admin_access.enroll(); clear()
        self.assertGreaterEqual(menu_keys(self.admin), menu_keys(self.manager))

    def test_duties_stay_with_those_who_do_them_today(self):
        before = {key: duties.assigned(self.org, key) for key in duties.DUTIES}
        admin_access.enroll(); clear()
        self.assertEqual({key: duties.assigned(self.org, key) for key in duties.DUTIES}, before)

    def test_a_role_given_on_a_screen_counts(self):
        admin_access.enroll()
        RoleGrant.objects.get(person=self.admin, role='RELEASE_MANAGER').delete()
        RoleGrant.objects.create(organization=self.org, person=self.admin, role='RELEASE_MANAGER'); clear()
        self.assertFalse(admin_access.only_added(self.admin, ['RELEASE_MANAGER']))
        self.assertTrue(admin_access.only_added(self.admin, ['CHANGE_MANAGER']))

    def test_admin_is_left_out_only_while_others_are_there(self):
        admin_access.enroll(); clear()
        self.assertEqual(admin_access.without([self.admin, self.manager], groups=[self.desk.id]), [self.manager])
        self.assertEqual(admin_access.without([self.admin], groups=[self.desk.id]), [self.admin])

    def test_admin_sits_on_the_cab_only_where_the_others_are_too_few(self):
        from types import SimpleNamespace
        cab = self.group(prop(self.org, 'change.cab_group'))
        for name in ('worker1', 'worker2'): Membership.objects.create(organization=self.org, group=cab, person=self.person(name, 'AGENT'))
        admin_access.enroll(); clear()
        asked = lambda assignee: {x.user.username for x in cab_group(SimpleNamespace(organization=self.org, requested_by_id=self.manager.id, assignee_id=assignee)).values()}
        self.assertEqual(asked(None), {'worker1', 'worker2'})
        self.assertEqual(asked(Person.objects.get(user__username='worker1').id), {'worker2', 'admin'})

    def test_a_queue_with_admin_alone_counts_as_empty(self):
        from .services import BusinessError
        admin_access.enroll(); clear()
        check_queue(self.desk)
        Membership.objects.filter(person=self.manager).delete()
        with self.assertRaises(BusinessError): check_queue(self.desk)

    def test_screens_mark_the_automatic_ones(self):
        admin_access.enroll(); clear()
        rows = Holders(self.org, 'SERVICE_MANAGER').rows(Person.objects.filter(organization=self.org).order_by('user__username'))
        self.assertEqual({r['person'].display_name: r['automatic'] for r in rows}, {'admin': True, 'manager': False})
        self.client.force_login(self.admin.user)
        for url in (f'/console/access?tab=groups&selected={self.desk.id}', '/console/access?tab=roles&selected=AGENT', f'/console/users/{self.admin.id}?tab=roles'):
            self.assertContains(self.client.get(url), '자동 배정', msg_prefix=url)
