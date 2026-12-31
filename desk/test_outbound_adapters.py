"""PR-6b (ADR-025): SMS notification channel and CTI caller lookup."""
import json
import uuid
from unittest import mock

from django.test import TestCase, override_settings

from . import notification_delivery as nd, cti
from .models import NotificationChannel, PrivacyAccessEvent, UserProfile
from .integrations.transport import seal
from .test_catalog import CatalogFixtures


@override_settings(SECURE_SSL_REDIRECT=False)
class OutboundAdapterTests(CatalogFixtures, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.build_catalog()
        UserProfile.objects.update_or_create(person=cls.employee, defaults=dict(organization=cls.org, full_name='employee', mobile_phone='010-1234-5678'))
        UserProfile.objects.update_or_create(person=cls.agent, defaults=dict(organization=cls.org, full_name='agent', mobile_phone='+82 10 9999 0000'))

    def test_sms_sends_subject_and_link_only_and_requires_phone(self):
        ch = NotificationChannel.objects.create(organization=self.org, kind='SMS', name='문자', updated_by=self.admin,
                                                encrypted_config=seal({'url': 'https://sms.example.test/send', 'api_key': 'k', 'sender': '0212345678'}))
        content = {'subject': '[통합 ITSM] 장애 배정', 'url': 'https://itsm.example/work/incidents/1', 'personal': '긴 본문 비밀', 'kind': 'WORK_ASSIGNED'}
        from .models import Person
        agent = Person.objects.select_related('profile').get(id=self.agent.id)
        with mock.patch.object(nd, '_post_json') as post:
            nd.send_sms(ch, {'url': 'https://sms.example.test/send', 'api_key': 'k', 'sender': '0212345678'}, agent, content)
        url, payload, headers = post.call_args[0][1], post.call_args[0][2], post.call_args[0][3]
        self.assertEqual(payload['to'], '01099990000'); self.assertEqual(payload['type'], 'SMS')
        self.assertNotIn('비밀', payload['text']); self.assertIn('/work/incidents/1', payload['text'])
        self.assertEqual(headers['Authorization'], 'Bearer k')
        self.assertEqual(nd.sms_text({**content, 'subject': '가' * 60})[0], 'LMS')
        with self.assertRaises(nd.DeliveryError) as ctx:
            nd.send_sms(ch, {'url': 'u', 'api_key': 'k', 'sender': 's'}, Person.objects.get(id=self.peer.id), content)
        self.assertEqual(ctx.exception.code, 'NO_PHONE')
        self.assertTrue(nd.personal('SMS'))

    def test_cti_lookup_scoped_logged_and_staff_only(self):
        from . import services as s
        t, _ = s.execute(self.employee, 'create', {'title': '모니터 고장', 'description': 'x', 'impact': 2, 'urgency': 2}, uuid.uuid4().hex, uuid.uuid4())
        out = cti.lookup(self.manager, '010 1234 5678')
        self.assertEqual([p['display_name'] for p in out['people']], ['employee'])
        self.assertEqual(out['people'][0]['incidents'][0]['id'], t['id'])
        self.assertEqual(PrivacyAccessEvent.objects.filter(actor=self.manager, subject=self.employee, action='CTI_LOOKUP').count(), 1)
        self.assertEqual(cti.lookup(self.manager, '+82-10-9999-0000')['people'][0]['display_name'], 'agent')
        self.assertEqual(cti.lookup(self.manager, '010-0000-0000')['people'], [])
        self.assertEqual(cti.normalize('+82 2 123 4567'), cti.normalize('02-123-4567'))
        self.assertEqual(cti.normalize('0082-10-1234-5678'), '01012345678')
        self.assertEqual(cti.normalize('1588-1234'), '15881234')
        with self.assertRaises(s.BusinessError): cti.lookup(self.employee, '01012345678')
        self.client.force_login(self.manager.user)
        page = self.client.get('/work/cti?ani=01012345678')
        self.assertEqual(page.status_code, 200); self.assertIn('모니터 고장', page.content.decode())
        api = self.client.get('/api/v1/cti/lookup?ani=01012345678').json()
        self.assertEqual(api['screen'], '/work/cti?ani=01012345678')
        self.client.force_login(self.employee.user)
        self.assertIn(self.client.get('/work/cti?ani=01012345678').status_code, (302, 403))
