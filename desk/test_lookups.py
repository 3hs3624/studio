"""Search fields in place of lists that stopped at 300 or 500 (ADR-090)."""
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core import signing
from django.test import Client, TestCase

from . import lookups
from .models import ChangeCI, ChangeRequest, ConfigurationItem, Department, Group, Membership, Organization, Person, RoleDefinition, CustomRoleGrant, RoleGrant, ScopedRoleGrant
from .permissions import people_with


class LookupTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.org = Organization.objects.create(code='LOOK', name='검색 조직')
        cls.dep = Department.objects.create(organization=cls.org, code='OPS', name='운영팀')
        users = get_user_model().objects.bulk_create([get_user_model()(username=f'look{i:03}', password='!') for i in range(320)])
        cls.people = [Person.objects.create(organization=cls.org, user=u, display_name=f'직원{i:03}', department=cls.dep if i % 2 else None) for i, u in enumerate(users)]
        cls.actor = cls.people[0]
        RoleGrant.objects.create(organization=cls.org, person=cls.actor, role='SERVICE_MANAGER')

    def ask(self, options, person=None, **params):
        client = Client(); client.force_login((person or self.actor).user)
        return client.get('/api/v1/lookups', {'token': options.token, **params})

    def names(self, response):
        self.assertEqual(response.status_code, 200, response.content.decode()[:300])
        return [x['name'] for x in response.json()['items']]

    def test_everyone_can_be_found_a_page_at_a_time(self):
        options = lookups.options(self.actor, 'person')
        self.assertEqual(list(options), [])
        first = self.ask(options).json()
        self.assertEqual((first['total'], first['next'], len(first['items'])), (320, 2, 20))
        self.assertEqual(self.names(self.ask(options, q='직원319')), ['직원319'])
        self.assertEqual(self.names(self.ask(options, q='운영팀 look31')), ['직원311', '직원313', '직원315', '직원317', '직원319'])
        self.assertEqual(len(self.ask(options, page=16).json()['items']), 20)

    def test_the_token_answers_only_the_person_and_the_day_it_was_given_for(self):
        options = lookups.options(self.actor, 'person')
        self.assertEqual(self.ask(options, person=self.people[1]).status_code, 403)
        options.token += 'x'
        self.assertEqual(self.ask(options).status_code, 400)
        self.assertEqual(Client().get('/api/v1/lookups', {'token': 'x'}).status_code in (302, 401), True)
        import time
        with patch('django.core.signing.time.time', return_value=time.time() - lookups.MAX_AGE - 60): old = lookups.options(self.actor, 'person')
        response = self.ask(old)
        self.assertEqual((response.status_code, response.json()['error']['code']), (403, 'LOOKUP_EXPIRED'))

    def test_stopped_accounts_and_other_organizations_stay_out(self):
        other = Organization.objects.create(code='LOOK2', name='다른 조직')
        Person.objects.create(organization=other, user=get_user_model().objects.create(username='outsider', password='!'), display_name='직원외부')
        stopped = self.people[5]; stopped.user.is_active = False; stopped.user.save()
        self.assertEqual(self.names(self.ask(lookups.options(self.actor, 'person'), q='외부')), [])
        self.assertEqual(self.names(self.ask(lookups.options(self.actor, 'person'), q='직원005')), [])
        self.assertEqual(self.names(self.ask(lookups.options(self.actor, 'person', stopped=True), q='직원005')), ['직원005'])

    def test_what_is_chosen_is_shown_even_when_it_no_longer_fits(self):
        gone = self.people[7]; gone.active = False; gone.save()
        self.assertEqual([(o['value'], o['label']) for o in lookups.options(self.actor, 'person', [gone, None])], [(str(gone.id), '직원007 (look007)')])

    def test_holders_of_a_permission_match_the_check_of_each_person(self):
        RoleGrant.objects.create(organization=self.org, person=self.people[3], role='AGENT')
        custom = RoleDefinition.objects.create(organization=self.org, code='WORKER', name='처리', permissions=['service.work'])
        CustomRoleGrant.objects.create(organization=self.org, person=self.people[4], role=custom)
        group = Group.objects.create(organization=self.org, code='CHG', name='변경')
        Membership.objects.create(organization=self.org, group=group, person=self.people[6])
        ScopedRoleGrant.objects.create(organization=self.org, role_key='CHANGE_MANAGER', group=group)
        found = set(Person.objects.filter(lookups.holding(self.org, 'service.work', 'change.manage'), organization=self.org))
        self.assertEqual(found, set(people_with(self.org, 'service.work')) | set(people_with(self.org, 'change.manage')))
        self.assertEqual(found, {self.people[i] for i in (0, 3, 4, 6)})
        self.assertEqual(self.names(self.ask(lookups.options(self.actor, 'person', permissions=['service.work', 'change.manage']))), ['직원000', '직원003', '직원004', '직원006'])
        self.assertEqual(self.names(self.ask(lookups.options(self.actor, 'person', grouped=True))), ['직원006'])

    def test_configuration_items_follow_what_the_person_may_read(self):
        items = [ConfigurationItem.objects.create(organization=self.org, ci_no=f'CI-{i:03}', name=f'서버 {i}', type='SERVER', portal_visible=i == 1) for i in range(3)]
        self.assertEqual(self.names(self.ask(lookups.options(self.people[1], 'ci'), person=self.people[1])), ['CI-001 · 서버 1'])
        RoleGrant.objects.create(organization=self.org, person=self.actor, role='CONFIGURATION_MANAGER')
        group = Group.objects.create(organization=self.org, code='CHG', name='변경')
        change = ChangeRequest.objects.create(organization=self.org, number='CHG-1', title='교체', description='교체', requested_by=self.actor, group=group)
        ChangeCI.objects.create(organization=self.org, change=change, ci=items[0])
        self.assertEqual(len(self.names(self.ask(lookups.options(self.actor, 'ci')))), 3)
        self.assertEqual(self.names(self.ask(lookups.options(self.actor, 'ci', not_in_change=str(change.id)))), ['CI-001 · 서버 1', 'CI-002 · 서버 2'])
