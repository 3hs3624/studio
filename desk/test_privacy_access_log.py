"""개인정보 접속기록 (L3, ADR-049): client address, console list/filter/export, monthly review record."""
import uuid

from django.db import IntegrityError, transaction
from django.test import TestCase, override_settings

from .models import AuditEvent, PrivacyAccessEvent, SecurityPolicy, UserProfile
from .security_policy import policy
from .tests import Fixtures


@override_settings(SECURE_SSL_REDIRECT=False)
class PrivacyAccessLogTests(Fixtures, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.build_fixtures()

    def setUp(self):
        self.client.force_login(self.admin.user)

    def test_request_records_client_address_and_stays_append_only(self):
        self.client.get('/console/users/' + str(self.employee.id), REMOTE_ADDR='198.51.100.7')
        event = PrivacyAccessEvent.objects.filter(subject=self.employee, action='VIEW_MASKED').latest('created_at')
        self.assertEqual(event.client_ip, '198.51.100.7')
        outside = PrivacyAccessEvent.objects.create(organization=self.org, actor=self.admin, subject=self.employee, action='UPDATE', request_id=uuid.uuid4())
        self.assertIsNone(outside.client_ip)
        with self.assertRaises(IntegrityError), transaction.atomic():
            PrivacyAccessEvent.objects.filter(id=event.id).update(client_ip='203.0.113.1')

    def test_console_lists_filters_and_requires_security_permission(self):
        self.client.get('/console/users/' + str(self.employee.id), REMOTE_ADDR='198.51.100.7')
        PrivacyAccessEvent.objects.create(organization=self.other_org, actor=self.foreign, subject=self.foreign, action='SELF_VIEW', request_id=uuid.uuid4())
        page = self.client.get('/console/privacy-access')
        self.assertEqual(page.status_code, 200)
        text = page.content.decode()
        self.assertIn('198.51.100.7', text)
        self.assertIn('사용자 상세 조회(마스킹)', text)
        self.assertNotIn('foreign-manager', text)  # other organization
        filtered = self.client.get('/console/privacy-access', {'action': 'ERASE'}).content.decode()
        self.assertNotIn('198.51.100.7', filtered)
        self.assertEqual(self.client.get('/console/privacy-access', {'from': '2026-02-01', 'to': '2026-01-01'}).status_code, 422)
        self.assertEqual(self.client.get('/console/privacy-access', {'action': 'NOPE'}).status_code, 422)
        self.client.force_login(self.agent.user)
        self.assertIn(self.client.get('/console/privacy-access').status_code, (302, 403))

    def test_csv_export_is_recorded_and_guards_formulas(self):
        UserProfile.objects.filter(person=self.employee).update(full_name='=HYPERLINK("x")')
        self.client.get('/console/users/' + str(self.employee.id), REMOTE_ADDR='198.51.100.9')
        response = self.client.get('/console/privacy-access', {'format': 'csv'})
        self.assertEqual(response.status_code, 200)
        self.assertIn('attachment;', response['Content-Disposition'])
        body = response.content.decode('utf-8-sig')
        self.assertTrue(body.startswith('일시,처리자,접속지(IP),정보주체,수행업무,업무코드,추적ID'))
        self.assertIn('198.51.100.9', body)
        self.assertNotIn('=HYPERLINK', body)  # full names are not exported, and cells never start a formula
        self.assertTrue(PrivacyAccessEvent.objects.filter(actor=self.admin, action='ACCESS_LOG_EXPORT').exists())

    def test_review_flags_heavy_original_viewing_and_records_evidence(self):
        config = policy(self.org, 'audit'); config['reveal_review_threshold'] = 2
        SecurityPolicy.objects.create(organization=self.org, category='audit', configuration=config, applied_by=self.admin)
        for _ in range(2):
            PrivacyAccessEvent.objects.create(organization=self.org, actor=self.agent, subject=self.employee, action='VIEW_REVEALED', request_id=uuid.uuid4())
        page = self.client.get('/console/privacy-access').content.decode()
        self.assertIn('1인 1일 2건 이상', page)
        self.assertIn('<td>agent</td>', page)
        self.assertEqual(self.client.post('/console/privacy-access', {'note': 'x'}).status_code, 422)
        response = self.client.post('/console/privacy-access', {'note': '기준 초과 1명 소명 확인'})
        self.assertEqual(response.status_code, 302)
        review = AuditEvent.objects.get(organization=self.org, action='PRIVACY_LOG_REVIEWED')
        self.assertEqual(review.after_data['heavy'][0]['user'], 'agent')
        self.assertEqual(review.after_data['heavy'][0]['count'], 2)
        self.assertIn('기준 초과 1명 소명 확인', self.client.get(response['Location']).content.decode())
