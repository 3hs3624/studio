"""휴대전화 and 사무실 전화, and changing one's own (ADR-122)."""
import json
import uuid
from importlib import import_module
from unittest import mock

from django.test import SimpleTestCase, TestCase, override_settings

from . import cti, hr_sync, initial_load, notification_delivery as nd, phone_numbers as pn, services as s
from .models import AuditEvent, IdempotencyRecord, Person, PrivacyAccessEvent, SystemProperty, UserProfile
from .test_catalog import CatalogFixtures


class SortTests(SimpleTestCase):
    def test_the_form_of_a_number_says_where_it_belongs(self):
        moved = import_module('desk.migrations.0107_mobile_and_office_phone').is_office
        for raw, office in (('010-1234-5678', False), ('+82 10 1234 5678', False), ('011-234-5678', False), ('+1 650 253 0000', False), ('02-123-4567', True), ('', False),
                            ('+82 2 123 4567', True), ('070-1234-5678', True), ('1588-1234', True), ('1234', True), ('02-123-4567 내선 12', True), ('031-123-4567 (내선 7)', True)):
            self.assertEqual((pn.is_office(raw), moved(raw)), (office, office), raw)
        self.assertEqual(pn.sort('02-123-4567'), {'office_phone': '02-123-4567'}); self.assertEqual(pn.sort(' '), {})
        self.assertEqual(pn.bare('02-123-4567 (내선 12)'), '021234567')


@override_settings(SECURE_SSL_REDIRECT=False)
class PhoneTests(CatalogFixtures, TestCase):
    @classmethod
    def setUpTestData(cls): cls.build_catalog()

    def profile(self, person): return UserProfile.objects.get(person=person)

    def own(self, person, mobile, office, version=None):
        self.client.force_login(person.user); person.refresh_from_db()
        return self.client.post('/api/v1/account/contacts', json.dumps(dict(mobile_phone=mobile, office_phone=office, expected_version=version or person.row_version)),
                                content_type='application/json', HTTP_IDEMPOTENCY_KEY=str(uuid.uuid4()))

    def test_a_person_changes_the_own_numbers_and_leaves_a_trace_without_them(self):
        old = self.employee.row_version
        answer = self.own(self.employee, '010-1234-5678', '02-123-4567 내선 12')
        self.assertEqual(answer.status_code, 200, answer.content)
        self.assertEqual((self.profile(self.employee).mobile_phone, self.profile(self.employee).office_phone), ('010-1234-5678', '02-123-4567 내선 12'))
        event = AuditEvent.objects.get(action='OWN_CONTACTS_CHANGED')
        self.assertEqual((event.entity_id, event.after_data['profile_fields']), (self.employee.id, ['mobile_phone', 'office_phone']))
        kept = str(event.after_data) + str(event.before_data) + ''.join(str(x.response_body) for x in IdempotencyRecord.objects.filter(operation__startswith='own_contacts'))
        for number in ('1234-5678', '123-4567'): self.assertNotIn(number, kept)
        self.assertEqual(PrivacyAccessEvent.objects.filter(subject=self.employee, actor=self.employee, action='UPDATE').count(), 1)
        self.assertEqual(self.own(self.employee, '010-9999-5678', '', old).status_code, 409)  # changed meanwhile
        self.assertEqual(self.own(self.employee, '010-1234-5678', '02-123-4567 내선 12').json()['changed'], [])
        self.assertEqual(AuditEvent.objects.filter(action='OWN_CONTACTS_CHANGED').count(), 1)
        shown = self.client.get('/account/profile').json()
        self.assertEqual((shown['mobile_phone'], shown['own_contacts']), ('0***78', True)); self.assertNotIn('phone', shown)
        self.client.force_login(self.admin.user)
        self.assertContains(self.client.get(f'/console/users/{self.employee.id}?tab=history'), '사용자 정보 변경: 휴대전화, 사무실 전화')

    def test_a_number_that_cannot_be_used_is_refused(self):
        for mobile, office in (('02-123-4567', ''), ('010-12', ''), ('전화 주세요', ''), ('010-1234-5678 내선 3', ''), ('', '없음'), ('', '1')):
            answer = self.own(self.employee, mobile, office)
            self.assertEqual((answer.status_code, answer.json()['error']['code']), (422, 'INVALID_PHONE'), (mobile, office))
        UserProfile.objects.filter(person=self.employee).update(mobile_phone='집 전화')  # from before: it does not stop the other field
        self.assertEqual(self.own(self.employee, '집 전화', '1234').status_code, 200)

    def test_the_company_can_switch_it_off(self):
        self.client.force_login(self.employee.user)
        self.assertContains(self.client.get('/account/contacts'), 'data-url="/api/v1/account/contacts"')
        SystemProperty.objects.create(organization=self.org, key=pn.PROPERTY, value='false', updated_by=self.admin)
        self.assertEqual(self.own(self.employee, '010-1234-5678', '').status_code, 403)
        self.assertEqual(self.profile(self.employee).mobile_phone, '')
        self.assertFalse(self.client.get('/account/profile').json()['own_contacts'])
        page = self.client.get('/account/contacts')
        self.assertNotContains(page, 'data-url="/api/v1/account/contacts"'); self.assertContains(page, '회사 설정에 따라')

    def test_messages_go_to_the_mobile_and_callers_are_found_by_both(self):
        UserProfile.objects.filter(person=self.employee).update(mobile_phone='010-1234-5678', office_phone='02-345-6789 내선 12')
        UserProfile.objects.filter(person=self.agent).update(office_phone='02-345-0000')
        for ani in ('+82 10 1234 5678', '02-345-6789'):
            self.assertEqual([x['display_name'] for x in cti.lookup(self.manager, ani)['people']], ['employee'], ani)
        content = dict(subject='x', url='', personal='', kind='WORK_ASSIGNED'); config = dict(url='https://sms.example.test', api_key='k', sender='1')
        with mock.patch.object(nd, '_post_json') as post: nd.send_sms(None, config, Person.objects.get(id=self.employee.id), content)
        self.assertEqual(post.call_args[0][2]['to'], '01012345678')
        with self.assertRaises(nd.DeliveryError) as refused: nd.send_sms(None, config, Person.objects.get(id=self.agent.id), content)
        self.assertEqual(refused.exception.code, 'NO_PHONE')

    def test_an_hr_feed_with_one_number_or_with_two(self):
        def feed(**record):
            run = hr_sync.sync(self.admin, [dict(employee_id='E1', **record)], False, 'API', str(uuid.uuid4()), '연동'); self.assertEqual(run.errors, []); return self.profile(self.employee)
        UserProfile.objects.filter(person=self.employee).update(employee_id='E1', mobile_phone='010-1111-2222')
        self.assertEqual((feed(phone='02-123-4567').office_phone, feed(phone='').mobile_phone), ('02-123-4567', '010-1111-2222'))
        self.assertEqual(feed(phone='010-3333-4444').mobile_phone, '010-3333-4444')
        both = feed(mobile_phone='010-5555-6666', office_phone='', phone='010-0000-0000')
        self.assertEqual((both.mobile_phone, both.office_phone), ('010-5555-6666', ''))

    def test_a_manager_and_older_callers_and_the_load_file(self):
        self.client.force_login(self.admin.user)
        def post(url, **data): return self.client.post(url, json.dumps(dict(reason='시험', **data)), content_type='application/json', HTTP_IDEMPOTENCY_KEY=str(uuid.uuid4()))
        made = post('/api/v1/management/users', username='old-caller', full_name='예전 방식', invite=True, phone='02-777-8888')
        self.assertEqual(made.status_code, 200, made.content)
        person = Person.objects.get(id=made.json()['id']); self.assertEqual((person.profile.mobile_phone, person.profile.office_phone), ('', '02-777-8888'))
        saved = post(f'/api/v1/management/users/{person.id}', full_name='예전 방식', expires_on='', expected_version=person.row_version, mobile_phone='010-2222-3333', office_phone='02-777-8888')
        self.assertEqual(saved.status_code, 200, saved.content)
        self.assertEqual(AuditEvent.objects.get(entity_id=person.id, action='USER_PROFILE_CHANGED').after_data['profile_fields'], ['mobile_phone'])
        parsed, errors = initial_load.parse({'PEOPLE': [['username', 'full_name', 'phone'], ['kim', '김', '010-1']]}); self.assertEqual(errors, [])
        header = {c for c, _, _ in initial_load.SHEETS['PEOPLE'][1]}; self.assertTrue({'mobile_phone', 'office_phone'} <= header); self.assertNotIn('phone', header)
