"""H3b (ADR-039): external systems group machine entry points; common gate refuses suspended systems and
sources outside the allowed networks, and records each call without bodies or credentials."""
import json
import uuid
from datetime import timedelta

from django.test import TestCase, override_settings
from django.utils import timezone

from . import inbound
from .models import AuditEvent, ExternalSystemEndpoint, InboundCall, RoleGrant
from . import test_intake
from .test_catalog import CatalogFixtures


@override_settings(SECURE_SSL_REDIRECT=False)
class InboundTests(CatalogFixtures, TestCase):
    setUpTestData = test_intake.IntakeTests.__dict__['setUpTestData']
    post, channel, send = test_intake.IntakeTests.post, test_intake.IntakeTests.channel, test_intake.IntakeTests.send

    def setUp(self):
        RoleGrant.objects.get_or_create(organization=self.org, person=self.manager, role='SOLUTION_OPERATOR')

    def call(self, method, path, data=None, expected=200, person=None):
        self.client.force_login((person or self.manager).user)
        if method == 'get':
            r = self.client.get(path)
        else:
            r = getattr(self.client, method)(path, data=json.dumps(data), content_type='application/json', HTTP_IDEMPOTENCY_KEY=uuid.uuid4().hex)
        self.assertEqual(r.status_code, expected, r.content.decode()[:400])
        return r.json()

    def system(self, **extra):
        return self.call('post', '/api/v1/external-systems', {'code': 'MON', 'name': '모니터링', **extra}, 201)

    def test_validation_permissions_and_binding(self):
        self.call('post', '/api/v1/external-systems', {'code': 'MON', 'name': 'x'}, 403, person=self.agent)
        self.call('post', '/api/v1/external-systems', {'code': 'bad', 'name': 'x'}, 422)
        self.call('post', '/api/v1/external-systems', {'code': 'MON', 'name': 'x', 'allowed_networks': ['nope']}, 422)
        x = self.system(allowed_networks=['10.0.0.9/24', '10.0.0.0/24'])
        self.assertEqual(x['allowed_networks'], ['10.0.0.0/24'])
        self.call('post', '/api/v1/external-systems', {'code': 'MON', 'name': 'x'}, 409)
        ch = self.channel('EVENT')
        listing = self.call('get', '/api/v1/external-systems')
        row = next(e for e in listing['endpoints'] if e['id'] == ch['id'])
        self.assertEqual((row['kind'], row['auth'], row['system']), ('INTAKE', 'Bearer 토큰', None))
        self.call('post', f"/api/v1/external-systems/{x['id']}/endpoints", {'kind': 'INTAKE', 'endpoint_id': str(uuid.uuid4()), 'expected_version': x['version']}, 404)
        self.call('post', f"/api/v1/external-systems/{x['id']}/endpoints", {'kind': 'DISCOVERY', 'endpoint_id': ch['id'], 'expected_version': x['version']}, 404)
        x = self.call('post', f"/api/v1/external-systems/{x['id']}/endpoints", {'kind': 'INTAKE', 'endpoint_id': ch['id'], 'expected_version': x['version']})
        other = self.call('post', '/api/v1/external-systems', {'code': 'OTHER', 'name': 'o'}, 201)
        self.call('post', f"/api/v1/external-systems/{other['id']}/endpoints", {'kind': 'INTAKE', 'endpoint_id': ch['id'], 'expected_version': other['version']}, 409)
        self.assertTrue(AuditEvent.objects.filter(action='EXTERNAL_SYSTEM_BOUND').exists())
        self.client.force_login(self.manager.user)
        self.assertEqual(self.client.get('/console/external-systems').status_code, 200)
        self.assertEqual(self.client.get(f"/console/external-systems/{x['id']}").status_code, 200)
        x = self.call('post', f"/api/v1/external-systems/{x['id']}/endpoints/remove", {'kind': 'INTAKE', 'endpoint_id': ch['id'], 'expected_version': x['version']})
        self.assertFalse(ExternalSystemEndpoint.objects.exists())

    def test_gate_suspends_restricts_sources_and_records_calls(self):
        ch = self.channel('EVENT')
        def event(i): return {'event_id': i, 'alert_key': 'k:' + i, 'severity': 'CRITICAL', 'summary': 'CPU 과다'}
        self.send(ch, event('e1'), 201)
        self.assertFalse(InboundCall.objects.exists())  # unbound endpoints behave as before, nothing recorded
        x = self.system()
        x = self.call('post', f"/api/v1/external-systems/{x['id']}/endpoints", {'kind': 'INTAKE', 'endpoint_id': ch['id'], 'expected_version': x['version']})
        self.send(ch, event('e2'), 201)
        self.send(ch, event('e3'), 401, token='wrong')
        x = self.call('patch', f"/api/v1/external-systems/{x['id']}", {'active': False, 'reason': '점검', 'expected_version': x['version']})
        out = self.send(ch, event('e4'), 403)
        self.assertEqual(out['error']['code'], 'SYSTEM_SUSPENDED')
        x = self.call('patch', f"/api/v1/external-systems/{x['id']}", {'active': True, 'allowed_networks': ['192.0.2.0/24'], 'reason': '재개', 'expected_version': x['version']})
        out = self.send(ch, event('e5'), 403)  # test client comes from 127.0.0.1
        self.assertEqual(out['error']['code'], 'SOURCE_NOT_ALLOWED')
        self.client.logout()
        r = self.client.post(ch['endpoint'], data=json.dumps(event('e6')), content_type='application/json',
                             HTTP_AUTHORIZATION='Bearer ' + ch['token'], REMOTE_ADDR='192.0.2.7')
        self.assertEqual(r.status_code, 201, r.content.decode()[:300])
        calls = list(InboundCall.objects.order_by('created_at').values_list('status', 'error_code', 'source_ip'))
        self.assertEqual([c[:2] for c in calls], [(201, ''), (401, 'CHANNEL_AUTH_FAILED'), (403, 'SYSTEM_SUSPENDED'), (403, 'SOURCE_NOT_ALLOWED'), (201, '')])
        self.assertEqual(calls[-1][2], '192.0.2.7')
        detail = self.call('get', f"/api/v1/external-systems/{x['id']}")
        b = detail['bound'][0]
        self.assertEqual((b['ok_24h'], b['failed_24h'], b['refused_24h'], b['last_status']), (2, 3, 2, 201))
        self.assertNotIn(ch['token'], json.dumps(detail))
        InboundCall.objects.filter(id=InboundCall.objects.order_by('created_at').first().id).update(created_at=timezone.now() - timedelta(days=31))
        self.assertEqual(inbound.purge(), 1)

    def test_api_client_and_discovery_paths_are_guarded(self):
        x = self.system(allowed_networks=['192.0.2.0/24'])
        from .models import DiscoveryCollector, DiscoverySource
        src = DiscoverySource.objects.create(organization=self.org, code='ANS', name='ansible', updated_by=self.manager)
        col = DiscoveryCollector.objects.create(organization=self.org, code='C1', name='c', source=src, run_as=self.manager, updated_by=self.manager, token_hash='0' * 64, issued=True)
        self.call('post', f"/api/v1/external-systems/{x['id']}/endpoints", {'kind': 'DISCOVERY', 'endpoint_id': str(col.id), 'expected_version': x['version']})
        self.client.logout()
        r = self.client.post(f'/api/discovery/{col.id}', data='{}', content_type='application/json', HTTP_AUTHORIZATION='Bearer x')
        self.assertEqual((r.status_code, r.json()['error']['code']), (403, 'SOURCE_NOT_ALLOWED'))
        r = self.client.post(f'/api/discovery/{col.id}', data='{}', content_type='application/json', HTTP_AUTHORIZATION='Bearer x', REMOTE_ADDR='192.0.2.1')
        self.assertEqual(r.status_code, 401)
        self.assertEqual(InboundCall.objects.filter(kind='DISCOVERY').count(), 2)
