"""H3a (ADR-038): object structures and publish channels on top of the API integration framework."""
import json
import uuid
from unittest import mock

from django.test import TestCase, override_settings

from . import outbox, publishing
from . import test_itsm_flow as tf
from .integrations import service
from .models import (IntegrationDefinition, IntegrationJob, IntegrationNetworkPolicy, IntegrationVersion, OutboxEvent,
                     PublishChannel, PublishMessage, RoleGrant)
from .test_catalog import CatalogFixtures


@override_settings(SECURE_SSL_REDIRECT=False)
class PublishingTests(CatalogFixtures, TestCase):
    setUpTestData = tf.ItsmFlowTests.__dict__['setUpTestData']
    call = tf.ItsmFlowTests.__dict__['call']

    def setUp(self):
        RoleGrant.objects.get_or_create(organization=self.org, person=self.manager, role='SOLUTION_OPERATOR')

    def send(self, person, method, path, data=None, expected=200):
        self.client.force_login(person.user)
        if method == 'get':
            r = self.client.get(path, data or {})
        else:
            r = getattr(self.client, method)(path, data=json.dumps(data), content_type='application/json', HTTP_IDEMPOTENCY_KEY=uuid.uuid4().hex)
        self.assertEqual(r.status_code, expected, r.content.decode()[:400])
        return r.json()

    def integration(self, code='ERP_OUT', run_as=None, **extra):
        IntegrationNetworkPolicy.objects.get_or_create(organization=self.org, defaults=dict(allowed_hosts=['erp.example.com'], updated_by=self.admin))
        d = IntegrationDefinition.objects.create(organization=self.org, code=code, name='ERP 전송', protocol='REST', run_as=run_as or self.manager, updated_by=self.admin)
        raw = dict(url='https://erp.example.com/events', method='POST', effect='WRITE', input_fields=[], response_mapping={}, **{'accept_any_json': True, **extra})
        settings, _ = service.validate(self.admin, d, raw)
        v = IntegrationVersion.objects.create(organization=self.org, definition=d, version=1, settings=settings, published_by=self.admin, reason='t', digest=code)
        d.published = v
        d.save(update_fields=['published'])
        return d

    def channel(self, fields=('number', 'title', 'status'), active=True, run_as=None, **extra):
        x = self.send(self.manager, 'post', '/api/v1/object-structures', {'code': f'S_{uuid.uuid4().hex[:6].upper()}', 'name': '장애', 'object_key': 'INCIDENT', 'fields': list(fields)}, 201)
        d = self.integration(code=f'I_{uuid.uuid4().hex[:6].upper()}', run_as=run_as)
        c = self.send(self.manager, 'post', '/api/v1/publish-channels', {'code': f'C_{uuid.uuid4().hex[:6].upper()}', 'name': 'ERP', 'structure_id': x['id'], 'integration_id': str(d.id), **extra}, 201)
        self.assertFalse(c['active'])
        if active:
            c = self.send(self.manager, 'patch', f"/api/v1/publish-channels/{c['id']}", {'active': True, 'expected_version': c['version']})
        return c

    def incident(self, title='메일 접속 불가'):
        return self.call(self.employee, 'create', {'title': title, 'description': '메일 서버 연결 실패', 'impact': 2, 'urgency': 1})

    def test_validation_and_permissions(self):
        base = {'code': 'INC_OUT', 'name': '장애', 'object_key': 'INCIDENT', 'fields': ['number', 'title']}
        self.send(self.employee, 'post', '/api/v1/object-structures', base, 403)
        self.send(self.manager, 'post', '/api/v1/object-structures', {**base, 'code': 'bad'}, 422)
        self.send(self.manager, 'post', '/api/v1/object-structures', {**base, 'object_key': 'NOPE'}, 404)
        self.send(self.manager, 'post', '/api/v1/object-structures', {**base, 'fields': ['nope']}, 422)
        self.send(self.manager, 'post', '/api/v1/object-structures', {**base, 'fields': []}, 422)
        x = self.send(self.manager, 'post', '/api/v1/object-structures', base, 201)
        self.send(self.manager, 'post', '/api/v1/object-structures', base, 409)
        get = self.client.get('/api/v1/object-structures')
        self.assertEqual(get.json()['items'][0]['code'], 'INC_OUT')
        read = IntegrationDefinition.objects.create(organization=self.org, code='READ', name='조회', protocol='REST', run_as=self.admin, updated_by=self.admin)
        payload = {'code': 'C1', 'name': 'c', 'structure_id': x['id'], 'integration_id': str(read.id)}
        self.send(self.manager, 'post', '/api/v1/publish-channels', payload, 422)  # not published
        strict = self.integration('STRICT', accept_any_json=False)
        self.send(self.manager, 'post', '/api/v1/publish-channels', {**payload, 'integration_id': str(strict.id)}, 422)
        ok = self.integration('OK')
        self.send(self.manager, 'post', '/api/v1/publish-channels', {**payload, 'integration_id': str(ok.id), 'actions': ['bad action']}, 422)
        self.send(self.manager, 'post', '/api/v1/publish-channels', {**payload, 'integration_id': str(ok.id), 'condition': {'field': 'nope', 'op': 'eq', 'value': 1}}, 422)
        c = self.send(self.manager, 'post', '/api/v1/publish-channels', {**payload, 'integration_id': str(ok.id)}, 201)
        self.send(self.manager, 'patch', f"/api/v1/publish-channels/{c['id']}", {'active': True, 'expected_version': 99}, 409)
        self.assertEqual(self.client.get('/console/publish-channels').status_code, 200)
        self.assertEqual(self.client.get(f"/console/publish-channels/{c['id']}").status_code, 200)
        self.client.force_login(self.employee.user)
        self.assertIn(self.client.get('/console/publish-channels').status_code, (302, 403))

    def test_change_is_queued_once_with_only_listed_fields(self):
        c = self.channel()
        t = self.incident()
        self.assertGreaterEqual(outbox.drain(), 1)
        m = PublishMessage.objects.get(channel_id=c['id'])
        self.assertEqual((m.status, m.action, str(m.object_id)), ('QUEUED', 'INCIDENT_CREATED', t['id']))
        body = service.unseal(m.job.input_cipher)
        self.assertEqual(set(body['data']), {'number', 'title', 'status'})
        self.assertEqual((body['object'], body['id'], body['data']['title']), ('INCIDENT', t['id'], '메일 접속 불가'))
        self.assertEqual(body['number'], t['number'])
        # retrying the same outbox event never queues a second job
        event = OutboxEvent.objects.get(entity_id=t['id'], event_type='INCIDENT_CREATED')
        self.assertEqual(publishing.dispatch(event), 0)
        self.assertEqual(IntegrationJob.objects.filter(version__definition_id=c['integration']['id']).count(), 1)
        detail = self.send(self.manager, 'get', f"/api/v1/publish-channels/{c['id']}")
        self.assertEqual(detail['messages'][0]['status'], 'QUEUED')

    def test_action_filter_condition_and_old_events(self):
        t0 = self.incident('채널 전 장애')
        filtered = self.channel(actions=['TICKET_TRANSITIONED'])
        conditional = self.channel(condition={'field': 'title', 'op': 'contains', 'value': 'VPN'})
        outbox.drain()
        self.assertFalse(PublishMessage.objects.filter(object_id=t0['id']).exists())  # before the channels existed
        self.incident('메일 장애')
        vpn = self.incident('VPN 장애')
        outbox.drain()
        self.assertFalse(PublishMessage.objects.filter(channel_id=filtered['id']).exists())
        self.assertEqual(list(PublishMessage.objects.filter(channel_id=conditional['id']).values_list('object_id', flat=True)), [uuid.UUID(vpn['id'])])

    def test_run_as_who_cannot_see_the_record_is_skipped_and_preview_hides(self):
        c = self.channel()
        t = self.incident()
        with mock.patch.object(publishing, '_visible', return_value=False):
            outbox.drain()
        m = PublishMessage.objects.get(channel_id=c['id'])
        self.assertEqual(m.status, 'SKIPPED')
        self.assertIsNone(m.job_id)
        out = self.send(self.manager, 'get', f"/api/v1/publish-channels/{c['id']}/preview", {'record': t['id']}, 200)
        self.assertEqual(out['action'], 'PREVIEW')
        self.send(self.manager, 'get', f"/api/v1/publish-channels/{c['id']}/preview", {}, 400)
        real = publishing.objects.readable_values
        def operator_view(person, key, obj, relations=False):  # the operator may read less than the run-as account
            data = real(person, key, obj, relations)
            return {k: v for k, v in data.items() if k != 'title'} if relations else data
        with mock.patch.object(publishing.objects, 'readable_values', side_effect=operator_view):
            out = self.send(self.manager, 'get', f"/api/v1/publish-channels/{c['id']}/preview", {'record': t['id']}, 200)
        self.assertEqual(set(out['data']), {'number', 'status'})
        with mock.patch.object(publishing, '_visible', return_value=False):
            self.send(self.manager, 'get', f"/api/v1/publish-channels/{c['id']}/preview", {'record': t['id']}, 409)

    def test_inactive_channel_or_structure_publishes_nothing(self):
        c = self.channel(active=False)
        self.incident()
        outbox.drain()
        self.assertFalse(PublishMessage.objects.filter(channel_id=c['id']).exists())
        PublishChannel.objects.filter(id=c['id']).update(active=True)
        PublishChannel.objects.get(id=c['id']).structure.__class__.objects.filter(channels__id=c['id']).update(active=False)
        self.incident('두 번째')
        outbox.drain()
        self.assertFalse(PublishMessage.objects.filter(channel_id=c['id']).exists())
