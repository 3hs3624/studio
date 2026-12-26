"""고객사 관리, 공통 값과 고객사 값 (C-40) and 건 번호 (C-39), ADR-079."""
from django.test import override_settings
from django.utils import timezone

from . import numbers, policies
from .models import Organization, Person, RoleGrant, SystemProperty, Ticket
from .test_incident_problem_standard import Base
from .test_policies import in_force

PASSWORD = 'First-login-2026!'


@override_settings(STUDIO_PLATFORM_OPERATORS=['orgadmin'])
class CustomerTests(Base):
    def customer(self, code='ACME', expected=201, **data):
        return self.ok(self.post(self.admin, '/api/v1/customers', dict(dict(code=code, name=f'{code} 고객', common_id=str(self.org.id), admin_username=f'{code.lower()}-admin', admin_name='관리자',
                                                                          admin_password=PASSWORD, reason='신규 계약'), **data)), expected)

    def change(self, o, expected=200, **data):
        o.refresh_from_db()
        self.client.force_login(self.admin.user)
        r = self.client.patch(f'/api/v1/customers/{o.id}', dict(dict(code=o.code or 'X-1', name=o.name, common_id=None, active=True, reason='정리', expected_version=o.row_version), **data), content_type='application/json',
                              HTTP_IDEMPOTENCY_KEY=str(timezone.now().timestamp()))
        self.assertEqual(r.status_code, expected, r.content.decode())
        return r.json()

    def test_only_the_platform_operator(self):
        self.post(self.manager, '/api/v1/customers', dict(code='A1', name='a', admin_username='a', admin_name='a', admin_password=PASSWORD, reason='x'))
        self.assertFalse(Organization.objects.filter(code='A1').exists())
        for person, status in ((self.admin, 200), (self.manager, 403)):
            self.client.force_login(person.user)
            self.assertEqual(self.client.get('/console/customers').status_code, status)
            self.assertEqual(self.client.get('/api/v1/customers').status_code, status)

    def test_a_customer_starts_with_its_administrator_and_sees_nothing_of_the_others(self):
        t = self.dispatched(impact=2, urgency=2)
        out = self.customer()
        person = Person.objects.get(user__username='acme-admin')
        self.assertEqual((str(person.organization_id), set(RoleGrant.objects.filter(person=person).values_list('role', flat=True))), (out['id'], {'ORG_ADMIN'}))
        RoleGrant.objects.create(organization=person.organization, person=person, role='SERVICE_MANAGER')
        from .security_policy import state
        credential = state(person); self.assertTrue(credential.force_change)
        credential.force_change = False; credential.save()
        self.client.force_login(person.user)
        self.assertEqual(self.client.get(f'/api/v1/incidents/{t.id}').status_code, 404)
        self.assertEqual(self.client.get(f'/work/incidents/{t.id}').status_code, 404)
        self.assertNotIn(t.number, self.client.get('/work/incidents').content.decode())
        self.assertEqual(self.client.get('/api/v1/incidents').json()['items'], [])
        self.assertNotIn(t.number.encode(), self.client.get('/work/incidents?export=xlsx').content)
        self.customer(expected=409, admin_username='other')
        self.customer('B2', expected=409, admin_username='acme-admin')
        self.customer('B2', expected=422, admin_password='1')
        self.assertFalse(Organization.objects.filter(code='B2').exists())

    def test_the_common_value_applies_until_the_customer_sets_its_own(self):
        o = Organization.objects.get(id=self.customer()['id'])
        key, field = 'incident.reopen', next(iter(policies.POLICIES['incident.reopen']['fields']))
        value = lambda: policies.value(Organization.objects.get(id=o.id), key, field)
        start = value()
        in_force(self.org, self.admin, key, **{field: 11})
        self.assertEqual(value(), 11)
        boss = Person.objects.get(user__username='acme-admin')
        in_force(o, boss, key, **{field: 4})
        self.assertEqual(value(), 4)
        self.assertEqual([d['key'] for d in policies.differences(Organization.objects.get(id=o.id))], [key])
        in_force(self.org, self.admin, key, **{field: 12})
        self.assertEqual(value(), 4)
        self.assertNotEqual(start, 4)

    def test_back_to_the_common_value_through_the_same_procedure(self):
        o = Organization.objects.get(id=self.customer()['id'])
        key = 'request.proxy'  # applied by the operator
        boss, field = Person.objects.get(user__username='acme-admin'), next(iter(policies.POLICIES['request.proxy']['fields']))
        common, own = list(policies.POLICIES[key]['fields'][field]['options'])[:2]
        in_force(self.org, self.admin, key, **{field: common}); in_force(o, boss, key, **{field: own})
        from .security_policy import state
        credential = state(boss); credential.force_change = False; credential.save()
        boss = Person.objects.get(id=boss.id)
        out = self.ok(self.post(boss, f'/api/v1/policies/{key}', dict(follow=True, reason='공통으로')), 201)
        self.assertEqual(out['text'], '공통 값을 따름')
        self.ok(self.post(boss, f"/api/v1/policies/values/{out['id']}/submit", dict(confirmed=True, expected_version=out['row_version'])))
        o = Organization.objects.get(id=o.id)
        self.assertEqual((policies.value(o, key, field), policies.origin(o, key)), (common, '공통 값'))
        self.client.force_login(boss.user)
        self.assertContains(self.client.get(f'/console/policies/{key}'), '공통 값을 따름')
        self.assertContains(self.client.get('/console/policies'), '공통 값')
        self.ok(self.post(boss, f'/api/v1/policies/{key}', dict(follow=True, reason='다시')), 409)
        # the organization that follows nobody has no common value to go back to
        self.ok(self.post(self.admin, f'/api/v1/policies/{key}', dict(follow=True, reason='x')), 409)
        self.assertEqual([x.id for x in policies.followers(self.org, key)], [o.id])
        self.client.force_login(self.admin.user)
        self.assertContains(self.client.get('/console/customers'), 'ACME 고객')

    def test_common_values_go_one_level_and_a_source_stays_in_use(self):
        o = Organization.objects.get(id=self.customer()['id'])
        self.customer('B2', expected=409, common_id=str(o.id))
        self.change(self.org, 409, active=False)
        self.change(self.org, 409, common_id=str(self.other_org.id))
        self.assertIsNone(self.change(o, active=False)['common'])


class NumberTests(Base):
    def sequential(self, **more):
        for key, value in more.items(): SystemProperty.objects.create(organization=self.org, key=key, value=value, updated_by=self.admin, row_version=1)

    def random(self): SystemProperty.objects.create(organization=self.org, key='number.sequential', value='false', updated_by=self.admin, row_version=1)

    def test_an_organization_can_keep_the_random_form(self):
        self.random()
        self.assertRegex(self.new(impact=2, urgency=2)['number'], r'^INC-[0-9A-F]{32}$')
        self.assertFalse(numbers.fixed(self.org))

    def test_numbers_run_on_by_kind_and_year_and_are_not_used_twice(self):
        self.random()
        old = self.new(impact=2, urgency=2)['number']
        SystemProperty.objects.filter(organization=self.org, key='number.sequential').delete()  # the default is the standard form
        year = timezone.localdate().year
        first = Ticket.objects.get(id=self.new(impact=2, urgency=2)['id'])
        self.assertEqual(first.number, f'INC-{year}-000001')
        self.ok(self.post(self.employee, f'/api/v1/incidents/{first.id}/transitions', dict(action='CANCEL', reason='중복', expected_version=first.row_version)))
        self.assertEqual(self.new(impact=2, urgency=2)['number'], f'INC-{year}-000002')
        self.assertEqual(numbers.new(self.org, 'CHG'), f'CHG-{year}-000001')
        self.assertTrue(Ticket.objects.filter(number=old).exists())

    def test_without_a_year_and_with_other_digits(self):
        self.sequential(**{'number.year': 'false', 'number.digits': '4'})
        self.assertEqual([numbers.new(self.org, 'WO') for _ in range(2)], ['WO-0001', 'WO-0002'])

    def test_the_form_cannot_change_once_records_have_it(self):
        self.new(impact=2, urgency=2)
        self.client.force_login(self.admin.user)
        for key, value in (('number.sequential', False), ('number.digits', 5)):
            from . import metadata, services as s
            with self.assertRaises(s.BusinessError) as caught:
                metadata.mutate(self.admin, 'meta_property', dict(value=value, expected_version=0, reason='x'), None, key)
            self.assertEqual(caught.exception.code, 'NUMBER_FIXED')

    def test_a_mail_reply_finds_the_record_by_either_form(self):
        for subject, number in (('RE: [장애] INC-2026-000012 처리', 'INC-2026-000012'), ('RE: INC-' + 'A1' * 16, 'INC-' + 'A1' * 16), ('INC-000012', 'INC-000012')):
            self.assertEqual(numbers.INCIDENT.search(subject).group(0), number)
        self.assertIsNone(numbers.INCIDENT.search('INC-12'))
