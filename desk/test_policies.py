"""Operating policies (ADR-071): ranges, impact, approval by another person, reserved start, versions per record, revert."""
import json
import uuid
from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth.models import User
from django.test import Client, TestCase
from django.utils import timezone

from . import catalog, policies, scheduler
from .models import (AuditEvent, CatalogItem, CatalogVersion, Delegation, Group, Membership, Notification, Organization, Person, PolicyValue, RoleGrant, ServiceRequest, StatusHistory, Ticket)
from .policy_rules import FIXED, POLICIES


def in_force(organization, actor, key, at=None, stored=False, **values):
    """A version in force, for tests of the rules that read it. `stored`: saved before its range was narrowed (0 or 사용 안 함)."""
    at = at or timezone.now()
    if key == 'delegation': values = {**policies.common(organization, key), **values}  # the tests name only what they change
    PolicyValue.objects.filter(organization=organization, key=key, status='APPLIED').update(status='PAST', ended_at=at)
    return PolicyValue.objects.create(organization=organization, key=key, version=PolicyValue.objects.filter(organization=organization, key=key).count() + 1,
                                      values=values if stored else policies.checked(key, values), status='APPLIED', applied_at=at, reason='시험', created_by=actor)


REST = dict(own='OFF', list_button='HIDE')  # the other fields of C-08


class PolicyTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.org = Organization.objects.create(name='Policy org')
        cls.other = Organization.objects.create(name='Other org')
        def person(name, *roles, org=cls.org):
            found = Person.objects.create(user=User.objects.create_user(name), organization=org, display_name=name)
            for role in roles: RoleGrant.objects.create(organization=org, person=found, role=role)
            return found
        cls.admin = person('admin', 'ORG_ADMIN')
        cls.both = person('both', 'ORG_ADMIN', 'POLICY_APPROVER')
        cls.approver = person('approver', 'POLICY_APPROVER')
        cls.manager = person('manager', 'SERVICE_MANAGER', 'AGENT')
        cls.employee = person('employee')
        cls.foreign = person('foreign', 'ORG_ADMIN', 'POLICY_APPROVER', org=cls.other)
        cls.foreign_second = person('second', 'ORG_ADMIN', 'POLICY_APPROVER', org=cls.other)
        cls.group = Group.objects.create(organization=cls.org, name='Desk', code='DESK')
        Membership.objects.create(organization=cls.org, group=cls.group, person=cls.manager)

        item = CatalogItem.objects.create(organization=cls.org, code='R')
        cls.item = CatalogVersion.objects.create(organization=cls.org, item=item, version=1, name='r', description='r', fulfillment_group=cls.group, approval_required=False,
                                                 public_to_org=True, available=True, fields=[])

    def client_of(self, person):
        c = Client(); c.force_login(person.user)
        return c

    def post(self, person, path, expected=200, **data):
        r = self.client_of(person).post('/api/v1/policies/' + path, json.dumps(data), content_type='application/json', HTTP_IDEMPOTENCY_KEY=uuid.uuid4().hex)
        self.assertEqual(r.status_code if isinstance(expected, int) else r.json()['error']['code'], expected, r.content.decode())
        return r.json()

    def change(self, person, key, reason='운영 기준 변경', expected=201, **values):
        return self.post(person, key, expected, values=values, reason=reason)

    def submit(self, person, row, expected=200, **data):
        return self.post(person, f"values/{row['id']}/submit", expected, expected_version=row['row_version'], confirmed=True, **data)

    def decide(self, person, row, decision='APPROVE', expected=200, reason='확인'):
        return self.post(person, f"values/{row['id']}/decision", expected, expected_version=row['row_version'], decision=decision, reason=reason)

    def applied(self, key, **values):
        """A value in force, through the screen's own commands."""
        row = self.submit(self.admin, self.change(self.admin, key, **values))
        return self.decide(self.approver, row) if row['status'] == 'REVIEW' else row

    def waiting_request(self, days):
        t = Ticket.objects.create(organization=self.org, type='SERVICE_REQUEST', number=uuid.uuid4().hex, title='r', requested_by=self.employee, group=self.group, status='FULFILLED')
        ServiceRequest.objects.create(organization=self.org, ticket=t, catalog_version=self.item, snapshot={'name': 'r'})
        with patch('django.utils.timezone.now', return_value=timezone.now() - timedelta(days=days)):
            StatusHistory.objects.create(organization=self.org, ticket=t, actor=self.manager, from_status='IN_PROGRESS', to_status='FULFILLED')
        return t

    def test_registry_is_complete_and_nothing_changes_before_a_version(self):
        numbers = [d['no'] for d in [*POLICIES.values(), *FIXED]]
        self.assertEqual(len(numbers), len(set(numbers)))
        for key, d in POLICIES.items():
            with self.subTest(key):
                given = policies.values(self.org, key)
                self.assertEqual(set(given), set(d['fields']))
                filled = {n: next(o for o in f['options'] if o not in f['apart']) if f.get('apart') else f['default'] if 'min' not in f else max(f['min'], given[n] or 0) for n, f in d['fields'].items()}
                policies.checked(key, filled)
                self.assertEqual(set(policies.impact(self.org, key, filled)), {'new', 'kept', 'customers', 'replay'})
        self.assertEqual(policies.value(self.org, 'request.unanswered', 'survey_days'), 7)

    def test_a_value_outside_its_range_is_refused(self):
        self.change(self.admin, 'delegation', expected='OUT_OF_RANGE', days=181, **REST)
        self.change(self.admin, 'delegation', expected='OUT_OF_RANGE', days='30', **REST)
        self.change(self.admin, 'request.survey', expected='OUT_OF_RANGE', use='ON', scale='10')
        self.change(self.admin, 'request.unanswered', expected='OUT_OF_RANGE', survey_days=3, survey_notice_days=3)
        self.change(self.admin, 'request.unanswered', expected='INVALID_FIELD', survey_days=3)
        self.change(self.admin, 'delegation', expected='NOTHING_CHANGED', days=90, **REST)
        self.change(self.admin, 'nothing', expected=404, days=1)
        self.assertFalse(PolicyValue.objects.exists())

    def test_operator_applies_a_direct_policy_and_the_limit_is_used(self):
        row = self.applied('delegation', days=10, **REST)
        self.assertEqual((row['status'], row['version']), ('APPLIED', 1))
        from .automation import delegation_mutate
        start = timezone.now()
        data = lambda days: dict(delegate_id=str(self.manager.id), starts_at=start.isoformat(), ends_at=(start + timedelta(days=days)).isoformat(), reason='휴가')
        from .services import BusinessError
        with self.assertRaisesMessage(BusinessError, '10일'): delegation_mutate(self.employee, 'dlg_create', data(11), uuid.uuid4(), None)
        delegation_mutate(self.employee, 'dlg_create', data(9), uuid.uuid4(), None)
        self.assertEqual(Delegation.objects.count(), 1)
        self.assertEqual(AuditEvent.objects.filter(action='POLICY_APPLIED').get().before_data, {'days': 90, **REST})

    def test_approval_by_another_person(self):
        self.waiting_request(1)
        row = self.change(self.both, 'request.unanswered', survey_days=10, survey_notice_days=2)
        self.assertEqual(row['impact']['kept'], 1)
        self.post(self.both, f"values/{row['id']}/submit", 'IMPACT_NOT_CONFIRMED', expected_version=1)
        row = self.submit(self.both, row)
        self.assertEqual(row['status'], 'REVIEW')
        self.assertEqual(set(Notification.objects.filter(object_key='POLICY').values_list('recipient_id', flat=True)), {self.approver.id})
        self.decide(self.both, row, expected='SELF_APPROVAL')
        self.decide(self.admin, row, expected=403)
        self.decide(self.approver, row, 'REJECT', 'INVALID_FIELD', reason='')
        self.change(self.admin, 'request.unanswered', expected='POLICY_WAITING', survey_days=11, survey_notice_days=2)
        self.assertEqual(policies.value(self.org, 'request.unanswered', 'survey_days'), 7)
        row = self.decide(self.approver, row)
        self.assertEqual(row['status'], 'APPLIED')
        self.assertEqual(policies.value(self.org, 'request.unanswered', 'survey_days'), 10)
        self.assertEqual(policies.value(self.other, 'request.unanswered', 'survey_days'), 7)
        self.assertTrue(Notification.objects.filter(object_key='POLICY', recipient=self.both, subject__contains='적용').exists())

    def test_rejection_and_missing_approver(self):
        row = self.submit(self.admin, self.change(self.admin, 'incident.reopen', reopen_days=5))
        row = self.decide(self.approver, row, 'REJECT', reason='고객 합의가 먼저입니다.')
        self.assertEqual(row['status'], 'REJECTED')
        self.assertEqual(policies.value(self.org, 'incident.reopen', 'reopen_days'), 3)
        RoleGrant.objects.filter(role='POLICY_APPROVER').delete()
        self.submit(self.admin, self.change(self.admin, 'incident.reopen', reopen_days=5), 'NO_APPROVER')

    def test_switching_off_what_the_standard_keeps_on_needs_an_exception(self):
        """C-30, C-31, CHG-24: 0 and 사용 안 함 are refused with the way to an exception; what is stored already goes on."""
        cases = [('approval.deadline', 'C-30', dict(days=2, cab_days=3, remind_days=1, return_late='ON'), dict(days=0, cab_days=0, remind_days=0, return_late='OFF')),
                 ('record.hold', 'C-31', dict(max_days=10, ask_days=3, ask_times=3), dict(max_days=0, ask_days=0)),
                 ('change.emergency', 'CHG-24', dict(use='ON', incident='ON', security='ON', legal='ON', percent=10), dict(use='OFF', percent=0))]
        for key, number, good, off in cases:
            for name, raw in off.items():
                with self.subTest(key=key, field=name):
                    details = self.change(self.admin, key, expected='OUT_OF_RANGE', **{**good, name: raw})['error']['details']
                    self.assertEqual((details['standard'], details['exception_allowed']), (number, True))
                    page = self.client_of(self.admin).get(details['exception_url'])
                    self.assertContains(page, 'id="exception-values"')
                    self.assertEqual(policies.outside(key, {**good, name: raw})[name], raw)
            in_force(self.org, self.admin, key, stored=True, **{**good, **off})
            self.assertEqual({n: policies.value(self.org, key, n) for n in off}, off)
        self.assertContains(self.client_of(self.admin).get('/console/policies/change.emergency'), '사용 안 함 (표준 예외 필요)')
        for key, given in (('record.return', dict(notice_days=0, cancel_days=0)), ('knowledge.valid', dict(valid_months=0))): policies.checked(key, given)  # 0 may be chosen there

    def test_the_comparison_of_policy_values_cannot_be_chosen(self):
        """C-52 is a principle, C-53 the policy; versions and packages from before still name the policy values."""
        self.assertIn('C-52', [d['no'] for d in FIXED]); self.assertEqual(POLICIES['exception.check']['no'], 'C-53')
        in_force(self.org, self.admin, 'exception.check', stored=True, when=['SAVE'], targets=['POLICY', 'CODE'])
        self.assertEqual(policies.value(self.org, 'exception.check', 'targets'), ['CODE'])
        self.assertEqual(policies.checked('exception.check', dict(when=['SAVE'], targets=['POLICY', 'FLOW']))['targets'], ['FLOW'])
        self.assertNotContains(self.client_of(self.admin).get('/console/policies/exception.check'), 'value="POLICY"')

    def test_every_stage_policy_reaches_its_process(self):
        from .stage_actions import profile
        for key, d in POLICIES.items():
            if not d.get('process'): continue
            for name, field in d['fields'].items():
                default = field.get('default')
                other = next(o for o in field['options'] if o != default) if 'options' in field else default + 1
                with self.subTest(key=key, field=name):
                    in_force(self.org, self.admin, key, **{n: other if n == name else policies.value(self.org, key, n) for n in d['fields']})
                    self.assertEqual(profile(self.org, d['process'])[name], other)

    def test_warning_share(self):
        from types import SimpleNamespace
        from .sla import warning
        instance = SimpleNamespace(organization=self.org, snapshot={'warning_percent': 60})
        self.assertEqual(warning(instance), 60)
        self.applied('sla.warning', percent=80)
        self.assertEqual(warning(instance), 80)

    def test_requests_answer_within_the_target(self):
        from .slm_metrics import _request_responses
        t = self.waiting_request(0)
        Ticket.objects.filter(id=t.id).update(created_at=timezone.now() - timedelta(days=1))
        StatusHistory.objects.create(organization=self.org, ticket=t, from_status='APPROVED', to_status='IN_PROGRESS', actor=self.manager)
        span = timezone.now() - timedelta(days=2), timezone.now() + timedelta(days=1), None
        self.assertEqual(_request_responses(self.org, *span), (0, 0))
        in_force(self.org, self.admin, 'request.response', at=timezone.now() - timedelta(days=3), minutes=60)
        self.assertEqual(_request_responses(self.org, *span), (0, 1))
        PolicyValue.objects.all().delete()
        in_force(self.org, self.admin, 'request.response', at=timezone.now() - timedelta(days=3), minutes=2880)
        self.assertEqual(_request_responses(self.org, *span), (1, 1))

    def test_records_keep_the_value_they_started_with(self):
        old = self.waiting_request(8)
        self.applied('request.unanswered', survey_days=10, survey_notice_days=2)
        new = self.waiting_request(0)
        self.assertEqual(policies.value(old, 'request.unanswered', 'survey_days'), 7)
        self.assertEqual(policies.value(new, 'request.unanswered', 'survey_days'), 10)
        self.assertEqual(catalog.close_unanswered(), 1)
        old.refresh_from_db(); new.refresh_from_db()
        self.assertEqual((old.status, new.status), ('CLOSED', 'FULFILLED'))
        self.assertEqual(catalog.close_unanswered(timezone.now() + timedelta(days=8)), 0)
        self.assertEqual(catalog.close_unanswered(timezone.now() + timedelta(days=11)), 1)

    def test_revert_is_a_new_version(self):
        self.applied('work.assignees', people=5)
        self.applied('work.assignees', people=7)
        first = PolicyValue.objects.get(key='work.assignees', version=1)
        self.assertEqual((first.status, first.ended_at is not None), ('PAST', True))
        row = self.submit(self.admin, self.post(self.admin, 'work.assignees', 201, reverts_to=str(first.id), reason='되돌림'))
        self.assertEqual((row['version'], row['reverts_to'], row['values']), (3, 1, {'people': 5}))
        self.assertEqual(policies.value(self.org, 'work.assignees', 'people'), 5)
        self.assertEqual(PolicyValue.objects.filter(key='work.assignees', status='APPLIED').count(), 1)

    def test_reserved_start_and_failure(self):
        self.post(self.admin, 'work.assignees', 'INVALID_DATETIME', values={'people': 3}, reason='x', starts_at='2020-01-01T00:00')
        at = timezone.now() + timedelta(hours=1)
        row = self.submit(self.admin, self.post(self.admin, 'work.assignees', 201, values={'people': 3}, reason='예약', starts_at=at.isoformat()))
        self.assertEqual(row['status'], 'APPROVED')
        self.assertEqual((policies.apply_due(), policies.value(self.org, 'work.assignees', 'people')), (0, 20))
        self.assertEqual(policies.apply_due(at), 1)
        self.assertEqual(policies.value(self.org, 'work.assignees', 'people'), 3)
        self.assertIn('POLICY_VALUES', scheduler.JOBS)
        row = self.submit(self.admin, self.post(self.admin, 'work.assignees', 201, values={'people': 4}, reason='예약', starts_at=at.isoformat()))
        with patch.object(policies, 'checked', side_effect=RuntimeError('broken')): policies.apply_due(at)
        failed = PolicyValue.objects.get(id=row['id'])
        self.assertEqual((failed.status, policies.value(self.org, 'work.assignees', 'people')), ('FAILED', 3))
        self.assertIn('broken', failed.error)
        self.assertTrue(Notification.objects.filter(recipient=self.admin, subject__contains='적용 실패').exists())

    def test_cancel_and_versions_of_two_people(self):
        row = self.change(self.admin, 'work.assignees', people=3)
        self.post(self.admin, 'work.assignees', 'INVALID_VERSION', values={'people': 4}, reason='x')
        again = self.post(self.admin, 'work.assignees', 200, values={'people': 4}, reason='x', expected_version=1)
        self.submit(self.admin, row, 'VERSION_CONFLICT')
        self.assertEqual(self.post(self.admin, f"values/{row['id']}/cancel", expected_version=again['row_version'], reason='그만둠')['status'], 'CANCELLED')
        self.assertEqual(policies.value(self.org, 'work.assignees', 'people'), 20)

    def test_who_may_read_and_change(self):
        self.change(self.approver, 'work.assignees', expected=403, people=3)
        self.change(self.employee, 'work.assignees', expected=403, people=3)
        row = self.change(self.admin, 'work.assignees', people=3)
        self.post(self.foreign, f"values/{row['id']}/submit", 404, expected_version=1, confirmed=True)
        self.assertEqual(self.client_of(self.employee).get('/api/v1/policies').status_code, 403)
        for person in (self.admin, self.approver):
            page = self.client_of(person).get('/console/policies')
            self.assertContains(page, '미응답 자동 종료')
            self.assertContains(page, '등록과 승인을 나누는 통제입니다.')
            self.assertContains(self.client_of(person).get('/console/policies/work.assignees'), '한 번에 배정하는 작업자')
        self.assertContains(self.client_of(self.admin).get('/console'), '/console/policies')
        for path in ('/console/policies', '/console/policies/work.assignees'):
            self.assertIn('text/csv', self.client_of(self.admin).get(path + '?format=csv')['Content-Type'])
        self.assertEqual(self.client_of(self.admin).get('/console/policies/none').status_code, 404)

    def test_switches(self):
        self.assertTrue(catalog.proxy(self.manager))
        self.applied('request.proxy', use='OFF')
        self.assertFalse(catalog.proxy(self.manager))
        t = self.waiting_request(0)
        from .services import BusinessError
        self.assertEqual(catalog.score_of(t, 5), 5)
        self.applied('request.survey', use='ON', scale='3')
        self.assertEqual(catalog.score_of(t, 5), 5)  # registered before
        t = self.waiting_request(0)
        with self.assertRaises(BusinessError): catalog.score_of(t, 4)
        self.applied('request.survey', use='OFF', scale='3')
        self.assertIsNone(catalog.score_of(self.waiting_request(0), None))

    def test_stage_settings_follow_the_policy(self):
        from .stage_actions import profile, stage_profile
        self.applied('knowledge.rating', kb_rating='ON')
        self.assertEqual((profile(self.org, 'KNOWLEDGE')['kb_rating'], stage_profile(self.org, 'KNOWLEDGE')['kb_rating']), ('ON', 'OFF'))

    def test_values_travel_with_a_configuration_package(self):
        from . import packages
        self.applied('work.assignees', people=5)
        self.applied('incident.reopen', reopen_days=7)
        found = {key: data for kind, key, _, data in packages.components(self.org) if kind == 'policy'}
        self.assertEqual(found, {'work.assignees': {'values': {'people': 5}}, 'incident.reopen': {'values': {'reopen_days': 7}}})
        items = [dict(kind='policy', key=key, data=data) for key, data in found.items()]
        self.assertEqual([packages._reviewed(i) for i in items], [False, True] if items[0]['key'] == 'work.assignees' else [True, False])
        for item in items: packages._apply_component(self.foreign, item, '이관', self.foreign_second)
        row = PolicyValue.objects.get(organization=self.other, key='incident.reopen')
        self.assertEqual((row.status, row.version, row.decided_by, row.values), ('APPLIED', 1, self.foreign_second, {'reopen_days': 7}))
        self.assertIsNone(PolicyValue.objects.get(organization=self.other, key='work.assignees').decided_by)
