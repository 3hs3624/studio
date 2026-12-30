"""PR-5b (ADR-023): mail/event intake channels, CI base items and per-type attributes, request-type and CI statistics."""
import json
import uuid

from django.test import TestCase, override_settings

from . import services as s, reports
from .models import (AuditEvent, CiTypeAttribute, Comment, ConfigurationItem, IntakeChannel, IntakeMessage, Person, RoleGrant, Ticket,
                     TicketResource)
from .test_catalog import VALUES, CatalogFixtures


@override_settings(SECURE_SSL_REDIRECT=False)
class IntakeTests(CatalogFixtures, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.build_catalog()
        from .models import UserProfile
        UserProfile.objects.update_or_create(person=cls.employee, defaults=dict(organization=cls.org, full_name='employee', email='Employee@Example.com'))
        RoleGrant.objects.create(organization=cls.org, person=cls.manager, role='CONFIGURATION_MANAGER')

    def post(self, person, path, data, expected=200):
        self.client.force_login(person.user)
        r = self.client.post(path, data=json.dumps(data), content_type='application/json', HTTP_IDEMPOTENCY_KEY=uuid.uuid4().hex)
        self.assertEqual(r.status_code, expected, r.content.decode()[:400])
        return r.json()

    def channel(self, kind, **extra):
        data = dict(code=kind + '1', name=kind, kind=kind, run_as_id=str(self.agent.id), **extra)
        result = self.post(self.manager, '/api/v1/intake-channels', data, 201)
        self.assertTrue(result['token']); self.assertEqual(result['endpoint'], f"/api/intake/{result['id']}/{kind.lower()}")
        return result

    def send(self, ch, payload, expected=201, token=None):
        self.client.logout()
        r = self.client.post(ch['endpoint'], data=json.dumps(payload), content_type='application/json',
                             HTTP_AUTHORIZATION='Bearer ' + (token or ch['token']))
        self.assertEqual(r.status_code, expected, r.content.decode()[:400])
        return r.json()

    def test_channel_management_is_manager_only_and_token_is_hashed_and_rotatable(self):
        self.post(self.agent, '/api/v1/intake-channels', dict(code='X1', name='x', kind='EMAIL', run_as_id=str(self.agent.id)), 403)
        ch = self.channel('EMAIL')
        stored = IntakeChannel.objects.get(id=ch['id'])
        self.assertNotIn(ch['token'], stored.token_hash); self.assertEqual(len(stored.token_hash), 64)
        self.assertFalse(AuditEvent.objects.filter(after_data__icontains=ch['token']).exists())
        self.send(ch, {'message_id': 'm0', 'from': 'a@b.c'}, 401, token='wrong')
        rotated = self.post(self.manager, f"/api/v1/intake-channels/{ch['id']}", {'rotate': True, 'expected_version': 1})
        self.assertTrue(rotated['token']); self.assertNotEqual(rotated['token'], ch['token'])
        self.send(ch, {'message_id': 'm0', 'from': 'a@b.c'}, 401)  # old token is void
        self.send({**ch, 'token': rotated['token']}, {'message_id': 'm0', 'from': 'a@b.c', 'subject': '문의'}, 201)
        self.client.force_login(self.manager.user)
        page = self.client.get('/work/incidents').content.decode()
        self.assertIn('접수 채널 (메일·이벤트)', page); self.assertIn('EMAIL1', page); self.assertNotIn(rotated['token'], page)

    def test_email_creates_incident_as_sender_dedupes_and_replies_become_comments(self):
        ch = self.channel('EMAIL', accept_unknown=False)
        out = self.send(ch, {'message_id': '<m1@mail>', 'from': 'employee@example.com', 'subject': '메일이 안 열립니다', 'body': '오류 0x1'})
        self.assertEqual(out['outcome'], 'CREATED')
        t = Ticket.objects.get(id=out['ticket']['id'])
        self.assertEqual(t.requested_by, self.employee); self.assertIn('[메일 접수] 보낸 사람: employee@example.com', t.description)
        again = self.send(ch, {'message_id': '<m1@mail>', 'from': 'employee@example.com', 'subject': '메일이 안 열립니다'}, 200)
        self.assertTrue(again['duplicate']); self.assertEqual(Ticket.objects.filter(type='INCIDENT').count(), 1)
        reply = self.send(ch, {'message_id': '<m2@mail>', 'from': 'employee@example.com', 'subject': f'RE: [{t.number}] 메일', 'body': '아직 안 됩니다'})
        self.assertEqual(reply['outcome'], 'COMMENTED'); self.assertEqual(reply['ticket']['id'], str(t.id))
        self.assertTrue(Comment.objects.filter(ticket=t, author=self.employee, body__contains='아직 안 됩니다').exists())
        # Someone else quoting the number cannot comment on it: unknown senders are rejected by this channel.
        out = self.send(ch, {'message_id': '<m3@mail>', 'from': 'stranger@evil.test', 'subject': f'RE: {t.number}'}, 200)
        self.assertEqual(out['outcome'], 'REJECTED'); self.assertEqual(Comment.objects.filter(ticket=t).count(), 1)
        self.assertEqual(IntakeMessage.objects.filter(channel_id=ch['id']).count(), 3)

    def test_a_reply_to_a_closed_incident_becomes_a_new_one(self):
        ch = self.channel('EMAIL', accept_unknown=False)
        out = self.send(ch, {'message_id': '<c0@mail>', 'from': 'employee@example.com', 'subject': '메일이 안 열립니다', 'body': '오류'})
        t = Ticket.objects.get(id=out['ticket']['id'])
        for n, status in enumerate(('CLOSED', 'CANCELLED', 'TRANSFERRED'), 1):  # no comment on what is over (ADR-111), and the words are not lost
            Ticket.objects.filter(id=t.id).update(status=status)
            reply = self.send(ch, {'message_id': f'<c{n}@mail>', 'from': 'employee@example.com', 'subject': f'RE: [{t.number}] 메일', 'body': f'다시 안 됩니다 {n}'})
            self.assertEqual(reply['outcome'], 'CREATED'); self.assertNotEqual(reply['ticket']['id'], str(t.id))
            self.assertIn(f'다시 안 됩니다 {n}', Ticket.objects.get(id=reply['ticket']['id']).description)
        self.assertFalse(Comment.objects.filter(ticket=t).exists())

    def test_unknown_sender_uses_run_as_when_accepted(self):
        ch = self.channel('EMAIL')
        out = self.send(ch, {'message_id': 'u1', 'from': 'vendor@partner.test', 'subject': '포털 접속 불가'})
        t = Ticket.objects.get(id=out['ticket']['id'])
        self.assertEqual(t.requested_by, self.agent); self.assertIn('vendor@partner.test', t.description)

    def test_event_severity_threshold_correlation_and_clear(self):
        ch = self.channel('EVENT', min_severity='MAJOR')
        low = self.send(ch, {'event_id': 'e0', 'alert_key': 'db:cpu', 'severity': 'WARNING', 'summary': 'CPU 80%'}, 200)
        self.assertEqual(low['outcome'], 'IGNORED')
        out = self.send(ch, {'event_id': 'e1', 'alert_key': 'net:down', 'severity': 'CRITICAL', 'summary': '코어 스위치 다운', 'ci': 'C1'})
        t = Ticket.objects.get(id=out['ticket']['id'])
        self.assertEqual(t.incident.priority, 1); self.assertTrue(TicketResource.objects.filter(ticket=t, ci=self.ci).exists())
        repeat = self.send(ch, {'event_id': 'e2', 'alert_key': 'net:down', 'severity': 'CRITICAL', 'summary': '여전히 다운'})
        self.assertEqual(repeat['outcome'], 'COMMENTED'); self.assertEqual(repeat['ticket']['id'], str(t.id))
        clear = self.send(ch, {'event_id': 'e3', 'alert_key': 'net:down', 'status': 'OK', 'summary': '복구'})
        self.assertEqual(clear['outcome'], 'CLEARED')
        self.assertEqual(Ticket.objects.filter(type='INCIDENT').count(), 1)
        self.assertEqual(Comment.objects.filter(ticket=t).count(), 2)
        self.send(ch, {'event_id': 'e9', 'alert_key': 'k', 'severity': 'BAD', 'summary': 'x'}, 422)
        long = self.send(ch, {'event_id': 'e10', 'alert_key': 'disk:full', 'severity': 'CRITICAL', 'summary': '재발생', 'detail': 'x' * 15000})
        self.assertEqual(long['outcome'], 'CREATED')  # long details are cut to fit, never dropped
        email = self.channel('EMAIL')
        self.send({**ch, 'token': email['token']}, {'event_id': 'e4', 'alert_key': 'k', 'summary': 'x'}, 401)  # token of another channel
        IntakeChannel.objects.filter(id=ch['id']).update(rate_limit=1, calls=0, window_started=None)
        self.send(ch, {'event_id': 'e5', 'alert_key': 'k2', 'severity': 'INFO', 'summary': 'x'}, 200)
        self.send(ch, {'event_id': 'e6', 'alert_key': 'k2', 'severity': 'INFO', 'summary': 'x'}, 429)

    def test_ci_base_items_and_type_attributes_are_validated_and_shown(self):
        self.client.force_login(self.manager.user)
        listed = self.client.get('/api/v1/cmdb/type-attributes').json()['items']
        self.assertEqual({x['key'] for x in listed}, {'install_date', 'location', 'license'})
        self.post(self.agent, '/api/v1/cmdb/type-attributes', {'ci_type': 'SERVER', 'key': 'cpu', 'label': 'CPU', 'data_type': 'NUMBER'}, 403)
        cpu = self.post(self.manager, '/api/v1/cmdb/type-attributes', {'ci_type': 'SERVER', 'key': 'cpu_cores', 'label': 'CPU 코어', 'data_type': 'NUMBER', 'required': True}, 201)
        self.post(self.manager, '/api/v1/cmdb/type-attributes', {'ci_type': 'SERVER', 'key': 'location', 'label': '위치', 'data_type': 'TEXT'}, 409)
        base = {'ci_no': 'SV1', 'name': 'web01', 'type': 'SERVER', 'reason': '등록'}
        err = self.post(self.manager, '/api/v1/cmdb/cis', base, 422)
        self.assertEqual(err['error']['code'], 'REQUIRED_ATTRIBUTES')
        err = self.post(self.manager, '/api/v1/cmdb/cis', {**base, 'attributes': {'cpu_cores': 8, 'install_date': '2026-13-01'}}, 422)
        self.assertEqual(err['error']['code'], 'INVALID_ATTRIBUTES')
        ci = self.post(self.manager, '/api/v1/cmdb/cis', {**base, 'attributes': {'cpu_cores': 8, 'install_date': '2026-03-02', 'location': 'IDC A-3'}}, 201)
        self.post(self.manager, f"/api/v1/cmdb/cis/{ci['id']}", {'attributes': {'cpu_cores': 'many'}, 'expected_version': 1, 'reason': 'x'}, 422)
        # Other types are not bound by SERVER attributes.
        self.post(self.manager, '/api/v1/cmdb/cis', {'ci_no': 'NW9', 'name': 'sw', 'type': 'NETWORK', 'reason': '등록'}, 201)
        nw = ConfigurationItem.objects.get(ci_no='NW9')
        err = self.post(self.manager, f'/api/v1/cmdb/cis/{nw.id}', {'type': 'SERVER', 'expected_version': nw.row_version, 'reason': 'x'}, 422)
        self.assertEqual(err['error']['code'], 'REQUIRED_ATTRIBUTES')
        self.post(self.manager, '/api/v1/cmdb/type-attributes', {'ci_type': 'DB', 'key': 'engine', 'label': '엔진', 'data_type': 'TEXT'}, 201)
        self.post(self.manager, '/api/v1/cmdb/type-attributes', {'key': 'engine', 'label': '엔진', 'data_type': 'NUMBER'}, 409)
        self.post(self.manager, f"/api/v1/cmdb/type-attributes/{cpu['id']}", {'required': False, 'expected_version': 1})
        page = self.client.get(f"/cis/{ci['id']}").content.decode()
        self.assertIn('구성 속성', page); self.assertIn('IDC A-3', page); self.assertIn('2026-03-02', page)
        self.assertIn('CI 기본항목·유형별 속성', self.client.get('/cis').content.decode())

    def test_statistics_by_request_type_and_by_ci(self):
        s.execute(self.employee, 'req_create', {'catalog_version_id': self.version_id, 'values': VALUES}, uuid.uuid4().hex, uuid.uuid4())
        cols, rows = reports.DATASETS['REQUESTS_BY_TYPE'][2](self.manager, {'days': 30})
        self.assertEqual(cols[0], '요청 유형'); self.assertEqual(sum(r[3] for r in rows), 1); self.assertEqual(rows[0][0], 'LAPTOP')
        t, _ = s.execute(self.employee, 'create', {'title': 'x', 'description': 'y', 'impact': 2, 'urgency': 2,
                                                   'resources': [{'resource_type': 'CI', 'resource_id': str(self.ci.id)}]}, uuid.uuid4().hex, uuid.uuid4())
        cols, rows = reports.DATASETS['TICKETS_BY_CI'][2](self.manager, {'days': 30})
        self.assertEqual(rows, [['C1', 'Network', 'NETWORK', 1, 1, 0]])
        self.assertIn('TICKETS_BY_CI', {d['key'] for d in reports.available(self.manager)})
        self.assertNotIn('TICKETS_BY_CI', {d['key'] for d in reports.available(self.employee)})
