"""PR-6c (ADR-026): groupware approval bridge for service request and change approvals."""
import json
import time
import uuid
from unittest import mock

from django.test import TestCase, override_settings

from . import groupware as gw, services as s
from .integrations.transport import seal
from .models import GroupwareApproval, GroupwareConnector, RequestApproval, Ticket, UserProfile, ChangeRequest
from .test_catalog import VALUES, CatalogFixtures
from . import test_change_control as cc
from .tests import Fixtures

SECRET = 'groupware-shared-secret-123'


class Bridge:
    def connector(self):
        return GroupwareConnector.objects.create(organization=self.org, url='https://gw.example.test/approvals', encrypted_secret=seal({'secret': SECRET}), updated_by=self.admin)

    def callback(self, c, payload, secret=SECRET, stamp=None, expected=200):
        body = json.dumps(payload).encode()
        stamp = stamp or str(int(time.time()))
        self.client.logout()
        r = self.client.post(f'/api/groupware/{c.id}/decision', data=body, content_type='application/json',
                             HTTP_X_STUDIO_TIMESTAMP=stamp, HTTP_X_STUDIO_SIGNATURE=gw.sign(secret, stamp, body))
        self.assertEqual(r.status_code, expected, r.content.decode()[:300])
        return r.json()

    def send_all(self):
        with mock.patch('desk.integrations.transport.request', return_value=(200, b'{"document_id":"GW-1"}', 'application/json')) as post:
            gw.run_due()
        return post


@override_settings(SECURE_SSL_REDIRECT=False)
class GroupwareRequestTests(Bridge, CatalogFixtures, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.build_catalog()
        UserProfile.objects.update_or_create(person=cls.peer, defaults=dict(organization=cls.org, full_name='peer', employee_id='E100', email='peer@example.com'))

    def test_request_approval_sent_signed_and_decided_as_designated_approver(self):
        c = self.connector()
        t, _ = s.execute(self.employee, 'req_create', {'catalog_version_id': self.version_id, 'values': VALUES}, uuid.uuid4().hex, uuid.uuid4())
        post = self.send_all()
        a = GroupwareApproval.objects.get(kind='REQUEST')
        self.assertEqual((a.status, a.external_id, a.approver_id), ('SENT', 'GW-1', self.peer.id))
        headers, body = post.call_args[0][3], post.call_args[0][4]
        self.assertEqual(headers['X-Studio-Signature'], gw.sign(SECRET, headers['X-Studio-Timestamp'], body))
        doc = json.loads(body); self.assertEqual(doc['approver']['employee_id'], 'E100'); self.assertEqual(doc['ref'], str(a.id))
        self.send_all(); self.assertEqual(GroupwareApproval.objects.count(), 1)  # sent once
        ref = {'ref': str(a.id), 'decision': 'APPROVE'}
        self.callback(c, {**ref, 'approver': {'employee_id': 'E100'}}, secret='wrong-secret-wrong-secret', expected=401)
        self.callback(c, {**ref, 'approver': {'employee_id': 'E100'}}, stamp=str(int(time.time()) - 3600), expected=401)
        self.callback(c, {**ref, 'approver': {'employee_id': 'E999'}}, expected=403)
        out = self.callback(c, {**ref, 'approver': {'email': 'PEER@example.com'}, 'reason': '승인합니다'})
        self.assertEqual(out['status'], 'DECIDED')
        self.assertEqual(Ticket.objects.get(id=t['id']).status, 'APPROVED')
        self.assertEqual(RequestApproval.objects.get(ticket_id=t['id']).decisions.get().actor, self.peer)
        self.assertTrue(self.callback(c, {**ref, 'approver': {'employee_id': 'E100'}})['duplicate'])
        self.callback(c, {**ref, 'decision': 'REJECT', 'approver': {'employee_id': 'E100'}}, expected=409)

    def test_request_registered_again_asks_the_groupware_again(self):
        c = self.connector()
        t, _ = s.execute(self.employee, 'req_create', {'catalog_version_id': self.version_id, 'values': VALUES}, uuid.uuid4().hex, uuid.uuid4())
        self.send_all()
        first = GroupwareApproval.objects.get(kind='REQUEST')
        self.callback(c, {'ref': str(first.id), 'decision': 'REJECT', 'reason': '사유 부족', 'approver': {'employee_id': 'E100'}})
        row = Ticket.objects.get(id=t['id']); self.assertEqual(row.status, 'RETURNED')
        s.execute(self.employee, 'req_action', dict(action='RESUBMIT', values=VALUES, expected_version=row.row_version), uuid.uuid4().hex, uuid.uuid4(), row.id)
        self.send_all()
        second = GroupwareApproval.objects.get(kind='REQUEST', round=2)
        self.assertEqual(second.status, 'SENT')
        self.callback(c, {'ref': str(second.id), 'decision': 'APPROVE', 'approver': {'employee_id': 'E100'}})
        row.refresh_from_db(); self.assertEqual(row.status, 'APPROVED')

    def test_decided_in_studio_first_is_closed_and_connector_is_admin_only(self):
        c = self.connector()
        t, _ = s.execute(self.employee, 'req_create', {'catalog_version_id': self.version_id, 'values': VALUES}, uuid.uuid4().hex, uuid.uuid4())
        self.send_all()
        a = GroupwareApproval.objects.get()
        tk = Ticket.objects.get(id=t['id'])
        s.execute(self.peer, 'req_decision', {'decision': 'REJECT', 'reason': '불필요', 'expected_version': tk.row_version}, uuid.uuid4().hex, uuid.uuid4(), str(tk.id))
        self.callback(c, {'ref': str(a.id), 'decision': 'APPROVE', 'approver': {'employee_id': 'E100'}}, expected=409)
        self.send_all()
        self.assertEqual(GroupwareApproval.objects.get().status, 'CLOSED')
        self.client.force_login(self.manager.user)
        r = self.client.post('/api/v1/groupware', data=json.dumps({'url': 'https://gw.example.test/a', 'active': True, 'expected_version': 1}),
                             content_type='application/json', HTTP_IDEMPOTENCY_KEY=uuid.uuid4().hex)
        self.assertEqual(r.status_code, 403)

    def test_sweep_keeps_decision_recorded_by_concurrent_callback(self):
        c = self.connector()
        s.execute(self.employee, 'req_create', {'catalog_version_id': self.version_id, 'values': VALUES}, uuid.uuid4().hex, uuid.uuid4())
        self.send_all()
        a = GroupwareApproval.objects.get()
        ref = {'ref': str(a.id), 'decision': 'APPROVE', 'approver': {'employee_id': 'E100'}}
        original = gw._still_pending

        fired = []

        def callback_lands_first(row):
            # The callback commits between the sweep's read and its closure decision.
            if not fired:
                fired.append(1); self.callback(c, ref)
            return original(row)
        with mock.patch.object(gw, '_still_pending', side_effect=callback_lands_first):
            gw.run_due()
        self.assertEqual(GroupwareApproval.objects.get().status, 'DECIDED')
        self.assertTrue(self.callback(c, ref)['duplicate'])

    def test_locked_send_rechecks_backoff(self):
        self.connector()
        s.execute(self.employee, 'req_create', {'catalog_version_id': self.version_id, 'values': VALUES}, uuid.uuid4().hex, uuid.uuid4())
        from django.utils import timezone
        from datetime import timedelta
        with mock.patch.object(gw, 'send_one') as send:
            original = gw._discover

            def discover_then_backoff(org):
                original(org)
                # Another worker recorded a retryable failure after this worker listed the row as due.
                GroupwareApproval.objects.update(next_attempt_at=timezone.now() + timedelta(minutes=5))
            original_q = gw.models_q_due
            calls = {'n': 0}

            def q_due():
                calls['n'] += 1
                if calls['n'] == 1:  # the unlocked listing still sees the row as due
                    from django.db.models import Q
                    return Q()
                return original_q()
            with mock.patch.object(gw, '_discover', side_effect=discover_then_backoff), mock.patch.object(gw, 'models_q_due', side_effect=q_due):
                gw.run_due()
        send.assert_not_called()

    def test_transport_failure_retries_then_fails(self):
        self.connector()
        s.execute(self.employee, 'req_create', {'catalog_version_id': self.version_id, 'values': VALUES}, uuid.uuid4().hex, uuid.uuid4())
        from .integrations.transport import TransportError
        with mock.patch('desk.integrations.transport.request', side_effect=TransportError('HTTP_ERROR', 503, True)):
            gw.run_due()
        a = GroupwareApproval.objects.get()
        self.assertEqual((a.status, a.attempts, a.last_error), ('QUEUED', 1, 'HTTP_ERROR_503')); self.assertIsNotNone(a.next_attempt_at)
        with mock.patch('desk.integrations.transport.request', side_effect=TransportError('HTTP_ERROR', 400, False)):
            GroupwareApproval.objects.update(next_attempt_at=None); gw.run_due()
        self.assertEqual(GroupwareApproval.objects.get().status, 'FAILED')


@override_settings(SECURE_SSL_REDIRECT=False)
class GroupwareChangeTests(Bridge, Fixtures, TestCase):
    setUpTestData = classmethod(cc.ChangeControlTests.setUpTestData.__func__)
    call, new_change, act = cc.ChangeControlTests.call, cc.ChangeControlTests.new_change, cc.ChangeControlTests.act

    def test_change_approval_round_decided_through_groupware(self):
        UserProfile.objects.update_or_create(person=self.cab, defaults=dict(organization=self.org, full_name='cab', employee_id='CAB1'))
        c = self.connector()
        ch = self.act(self.agent, self.new_change(), 'SUBMIT')
        ch = self.act(self.manager, ch, 'REQUEST_APPROVAL', approver_ids=[str(self.cab.id)], planned_start=cc.iso(-1), planned_end=cc.iso(3))
        self.send_all()
        a = GroupwareApproval.objects.get(kind='CHANGE')
        self.callback(c, {'ref': str(a.id), 'decision': 'APPROVE', 'approver': {'employee_id': 'CAB1'}})
        self.assertEqual(ChangeRequest.objects.get(id=ch['id']).status, 'SCHEDULED')
