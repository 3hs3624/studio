"""건 번호 (C-39), ADR-079 and ADR-080. 고객사 관리는 test_tenants.py에 있다."""
from django.utils import timezone

from . import numbers
from .models import SystemProperty, Ticket
from .test_incident_problem_standard import Base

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
