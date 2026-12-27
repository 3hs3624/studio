"""Requests that a workflow of their own runs (before ADR-065): the request screen follows and serves the workflow."""
import json
import uuid

from django.test import TestCase, override_settings

from . import catalog, services as s
from .models import CatalogVersion, Person, ProcessRun, RequestSurvey, RoleGrant, StatusHistory, Ticket
from .service_request_setup import USERNAMES, configure
from .test_policies import in_force
from .tests import Fixtures


@override_settings(SECURE_SSL_REDIRECT=False)
class OwnFlowTests(Fixtures, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.build_fixtures()
        cls.setup = configure(cls.org.id, {n: 'A1!' + uuid.uuid4().hex + 'zX' for n in USERNAMES}, force_change=False)
        cls.people = {p.user.username: p for p in Person.objects.filter(user__username__in=USERNAMES).select_related('user')}
        cls.item = CatalogVersion.objects.get(item_id=cls.setup['catalog_id'])

    def run_(self, who, operation, data, target=None):
        return s.execute(self.people[who], operation, data, uuid.uuid4().hex, uuid.uuid4(), target)[0]

    def submit(self):
        out = self.run_('user1', 'req_create', dict(catalog_version_id=str(self.item.id), values={'title': '노트북', 'description': '교체'}))
        return Ticket.objects.get(id=out['id'])

    def act(self, who, t, **values):
        run = ProcessRun.objects.get(ticket=t)
        self.run_(who, 'flow_act', dict(expected_version=run.row_version, task_id=str(run.tasks.get(status='OPEN').id), decision='COMPLETE', values=values, reason=''), run.id)
        t.refresh_from_db()

    def decide(self, who, t, decision='APPROVE', reason=''):
        t.refresh_from_db()
        self.run_(who, 'req_decision', dict(decision=decision, reason=reason, expected_version=t.row_version), str(t.id))
        t.refresh_from_db()

    def test_the_approver_decides_on_the_request(self):
        t = self.submit()
        self.assertIn(t, catalog.pending_approval_requests(self.people['user_auth1']))
        self.assertTrue(catalog.request_data(self.people['user_auth1'], t)['can_decide'])
        self.assertFalse(catalog.request_data(self.people['user1'], t)['can_decide'])
        with self.assertRaises(s.BusinessError) as refused: self.decide('worker1', t)
        self.assertIn(refused.exception.status, (403, 404, 409))
        self.client.force_login(self.people['user_auth1'].user)
        self.assertContains(self.client.get(f'/portal/requests/{t.id}'), f'/api/v1/requests/{t.id}/decision')
        self.decide('user_auth1', t)
        self.assertEqual((t.status, catalog.request_data(self.people['user_auth1'], t)['can_decide']), ('APPROVED', False))

    def test_a_refusal_on_the_request_ends_it_and_needs_a_reason(self):
        t = self.submit()
        with self.assertRaises(s.BusinessError): self.decide('user_auth1', t, 'REJECT')
        self.decide('user_auth1', t, 'REJECT', '예산 없음')
        self.assertEqual((t.status, ProcessRun.objects.get(ticket=t).status), ('REJECTED', 'REJECTED'))

    def to_confirmation(self):
        t = self.submit()
        self.decide('user_auth1', t)
        self.act('worker1', t, assignee=str(self.people['worker2'].id), receipt_note='배정')
        self.assertEqual((t.status, t.assignee), ('IN_PROGRESS', self.people['worker2']))
        self.act('worker2', t, resolution='교체함')
        self.assertEqual(t.status, 'FULFILLED')
        return t

    def test_the_stages_follow_the_workflow(self):
        from .service_desk import steps_section
        t = self.to_confirmation()
        self.act('user1', t, confirmed=False)
        self.assertEqual(t.status, 'IN_PROGRESS')  # worked on again
        self.act('worker2', t, resolution='다시 교체함')
        self.act('user1', t, confirmed=True)
        self.assertEqual(t.status, 'CLOSED')
        steps = steps_section('SERVICE_REQUEST')(self.people['worker1'], t, {})['steps']
        self.assertEqual({st['state'] for st in steps}, {'done'}, steps)
        self.assertEqual(list(StatusHistory.objects.filter(ticket=t).order_by('created_at', 'id').values_list('to_status', flat=True)).count('FULFILLED'), 2)

    def test_the_requester_rates_a_request_whose_workflow_did_not_ask(self):
        t = self.to_confirmation()
        self.assertEqual(catalog.request_data(self.people['user1'], t)['allowed_actions'], [])
        self.act('user1', t, confirmed=True)
        self.assertEqual(catalog.request_data(self.people['user1'], t)['allowed_actions'], ['RATE'])
        self.assertEqual(catalog.request_data(self.people['worker1'], t)['allowed_actions'], [])
        def rate(who, **data): return self.run_(who, 'req_action', dict(action='RATE', expected_version=t.row_version, **data), str(t.id))
        for who, data in (('worker1', dict(satisfaction=5)), ('user1', {}), ('user1', dict(satisfaction=6))):
            with self.assertRaises(s.BusinessError): rate(who, **data)
        with self.assertRaises(s.BusinessError): self.run_('user1', 'req_action', dict(action='REOPEN', reason='x', expected_version=t.row_version), str(t.id))
        self.client.force_login(self.people['user1'].user)
        self.assertContains(self.client.get(f'/portal/requests/{t.id}'), '만족도 평가')
        self.assertEqual(rate('user1', satisfaction=4, comment='좋음')['survey']['rating'], 4)
        t.refresh_from_db()
        self.assertEqual((t.status, catalog.request_data(self.people['user1'], t)['allowed_actions']), ('CLOSED', []))

    def test_no_rating_is_asked_while_the_survey_is_off(self):
        in_force(self.org, self.admin, 'request.survey', use='OFF', scale='5')  # read as of the registration
        t = self.to_confirmation()
        self.act('user1', t, confirmed=True)
        self.assertEqual(catalog.request_data(self.people['user1'], t)['allowed_actions'], [])

    def test_the_answer_a_workflow_asked_for_is_the_survey(self):
        t = self.to_confirmation()
        run = ProcessRun.objects.get(ticket=t)
        run.data.update(satisfaction=5, survey_comment='빠름')
        run.save()
        self.act('user1', t, confirmed=True)
        self.assertEqual((RequestSurvey.objects.get(ticket=t).rating, catalog.request_data(self.people['user1'], t)['allowed_actions']), (5, []))

    def test_a_service_manager_opens_the_catalog_settings(self):
        person = self.people['worker3']
        self.client.force_login(person.user)
        self.assertEqual(self.client.get('/console/catalog').status_code, 403)
        RoleGrant.objects.create(organization=self.org, person=person, role='SERVICE_MANAGER')
        from .access_cache import clear
        clear()
        self.client.force_login(person.user)
        self.assertEqual(self.client.get('/console/catalog').status_code, 200)
        for path in ('/console/access', '/console/security', '/console/workflows', '/console/codes', '/console/entities'):
            self.assertEqual(self.client.get(path).status_code, 403, path)
