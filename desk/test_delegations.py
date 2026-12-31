"""대결 for everything and per process, from the profile dialog (ADR-120)."""
import uuid
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.utils import timezone

from . import delegations, my_work, scheduler, services as s
from .models import AuditEvent, ChangeApproval, Delegation, KnowledgeArticle, Notification, Person, PolicyValue, ProcessAssignment, ProcessRun, ProcessTask, RoleGrant, StatusHistory, SystemProperty
from .test_change_steps import StepBase
from .test_common_procedures import CommonCase
from .test_objects import NoCodeHelpers
from .test_procurement import SupplyFixtures
from .tests import Fixtures

URL = '/api/v1/delegations'


def period(start=-1, end=24): return dict(starts_at=(timezone.now() + timedelta(hours=start)).isoformat(), ends_at=(timezone.now() + timedelta(hours=end)).isoformat(), reason='휴가')


class RegisterTests(CommonCase):
    def give(self, person, delegate=None, expected=201, processes=None, start=-1, end=24):
        return self.post(person, URL, expected, delegate_id=str(delegate.id) if delegate else None, processes={k: str(v.id) if v else None for k, v in (processes or {}).items()}, **period(start, end))

    def test_one_registration_covers_everything_and_a_process_goes_first(self):
        self.give(self.manager, self.lead, processes={'CHANGE': self.agent, 'PROBLEM': self.peer, 'RELEASE': None})
        self.assertEqual(sorted(Delegation.objects.values_list('process', 'delegate__user__username')), [('', 'lead'), ('CHANGE', 'agent'), ('PROBLEM', 'peer')])
        for key, person in (('INCIDENT', self.lead), ('RELEASE', self.lead), ('SLA_CONTRACT', self.lead), ('CHANGE', self.agent), ('PROBLEM', self.peer)):
            self.assertEqual([x for x in (self.lead, self.agent, self.peer) if self.manager.id in delegations.standing_for(x, key)], [person], key)
        self.assertEqual(self.told(self.agent, '대결 지정'), 1)
        self.assertIn('범위: 변경', Notification.objects.get(recipient=self.agent, subject__startswith='[대결 지정]').body)
        # the delegate of the process can no longer sign in: the general one steps in
        type(self.agent.user).objects.filter(pk=self.agent.user_id).update(is_active=False)
        self.assertIn(self.manager.id, set(delegations.running('CHANGE').values_list('person_id', flat=True)))
        self.assertEqual(set(delegations.running('CHANGE').values_list('delegate_id', flat=True)), {self.lead.id})

    def test_what_is_not_accepted(self):
        self.give(self.employee, None, 'REQUIRED_FIELD')
        self.give(self.employee, self.employee, 'INVALID_DELEGATE')
        self.give(self.employee, None, 'INVALID_DELEGATE', processes={'CHANGE': self.employee})
        self.give(self.employee, self.other, 'INVALID_PROCESS', processes={'SALES': self.other})
        self.give(self.employee, self.other, 'INVALID_PERIOD', end=24 * 91)
        self.give(self.employee, self.other)
        self.give(self.employee, self.head, 'OVERLAPPING_DELEGATION')
        self.give(self.employee, None, processes={'CHANGE': self.head})
        self.give(self.employee, self.head, start=25, end=30)  # after the first one
        self.assertEqual(Delegation.objects.count(), 3)
        row = Delegation.objects.first()
        self.post(self.head, f'{URL}/{row.id}/end', 404, reason='x')
        self.post(self.employee, f'{URL}/{row.id}/end', reason='복귀')
        self.assertEqual(AuditEvent.objects.filter(action='DELEGATION_CREATED').count(), 3)

    def test_the_profile_the_mark_and_the_window(self):
        page = self.get(self.employee, '/').content.decode()
        self.assertNotIn('class="notification-link" href="/account/security"', page)
        self.assertIn('내 계정 보안', page.split('id="self-profile-dialog"')[1])
        self.assertIn('data-dialog-page="delegation"', page.split('id="self-profile-dialog"')[1])
        self.assertRegex(page, r'class="away-badge"[^>]* hidden>대결 중')
        self.give(self.employee, self.other, processes={'CHANGE': self.head})
        page = self.get(self.employee, '/').content.decode()
        self.assertRegex(page, r'class="away-badge"[^>]*title="모든 업무: other, 변경: head">대결 중')
        window = self.get(self.employee, '/account/delegation?process=CHANGE').content.decode()
        for text in ('모든 업무의 대결자', '프로세스별로 다르게 지정', '내 대결', '대결 종료', 'data-value="CHANGE" data-bag="processes"', 'delegation-processes" open'): self.assertIn(text, window)
        self.assertNotIn('delegation-processes" open', self.get(self.employee, '/account/delegation').content.decode())
        self.assertEqual(self.get(self.employee, '/account/profile').json()['away'], '모든 업무: other, 변경: head')
        self.assertEqual(self.get(self.head, '/account/profile').json()['stands_in'], ['employee (변경)'])
        self.give(self.other, self.head, start=5)
        self.assertRegex(self.get(self.other, '/').content.decode(), r'class="away-badge"[^>]* hidden>')  # not begun yet

    def test_the_button_on_the_lists_is_a_choice(self):
        lists = ['/tasks/todo', '/work/incidents', '/work/changes']
        for url in lists: self.assertNotIn('부재 · 대결 설정', self.get(self.manager, url).content.decode(), url)
        old = SystemProperty.objects.create(organization=self.org, key='delegation.list_button', value='true', updated_by=self.admin)  # chosen before C-08 had it
        for url in lists: self.assertIn('부재 · 대결 설정', self.get(self.manager, url).content.decode(), url)
        self.policy('delegation', list_button='HIDE')
        self.assertNotIn('부재 · 대결 설정', self.get(self.manager, lists[0]).content.decode())
        old.delete()
        self.policy('delegation', list_button='SHOW')
        self.assertIn('부재 · 대결 설정', self.get(self.manager, lists[0]).content.decode())
        self.assertIn('/account/delegation?process=CHANGE" data-dialog-page="delegation"', self.get(self.manager, '/work/changes').content.decode())

    def test_the_first_value_is_no_limit_and_an_earlier_choice_stays(self):
        from . import policies
        self.assertEqual(policies.values(self.org, 'delegation'), dict(days=90, own='OFF', list_button='HIDE'))
        PolicyValue.objects.create(organization=self.org, key='delegation.own', version=1, values={'own': 'DENY'}, status='APPLIED', applied_at=timezone.now(), reason='x', created_by=self.admin)
        PolicyValue.objects.create(organization=self.org, key='delegation', version=1, values={'days': 30}, status='APPLIED', applied_at=timezone.now(), reason='x', created_by=self.admin)
        self.assertEqual(policies.values(self.org, 'delegation'), dict(days=30, own='ON', list_button='HIDE'))
        self.assertFalse(delegations.own_allowed(self.org))

    def test_an_administrator_registers_for_somebody_else(self):
        chief = self.admin
        made = dict(person_id=str(self.employee.id), delegate_id=str(self.other.id), **period())
        self.post(self.head, URL, 'FORBIDDEN', **made)
        self.assertEqual(self.get(self.head, f'/console/users/{self.employee.id}?tab=delegation').status_code, 403)
        page = self.get(chief, f'/console/users/{self.employee.id}?tab=delegation').content.decode()
        for text in ('등록한 대결이 없습니다.', '대결 대신 등록', f'data-field="person_id" value="{self.employee.id}"'): self.assertIn(text, page)
        self.post(chief, URL, 201, **made)
        row = Delegation.objects.get()
        self.assertEqual((row.person, row.delegate, row.created_by), (self.employee, self.other, chief))
        self.assertEqual((self.told(self.employee, '대결 등록'), self.told(self.other, '대결 지정')), (1, 1))
        for who, url in ((chief, f'/console/users/{self.employee.id}?tab=delegation'), (self.employee, '/account/delegation')):
            self.assertIn(f'등록한 사람 {chief.display_name}', self.get(who, url).content.decode())
        self.post(self.head, f'{URL}/{row.id}/end', 404, reason='x')
        self.post(chief, f'{URL}/{row.id}/end', reason='복귀')
        self.assertEqual(self.told(self.employee, '대결 종료'), 1)

    def test_the_window_says_what_a_delegate_cannot_open(self):
        found = self.get(self.manager, f'/account/delegation?person={self.employee.id}').json()
        names = {x['name'] for x in found['closed']}
        self.assertLessEqual({'장애', '변경', '구매'}, names)
        self.assertNotIn('서비스 요청', names)
        self.assertIn('CHANGE', found['mine'])
        self.assertNotIn('CHANGE', self.get(self.employee, f'/account/delegation?person={self.agent.id}').json()['mine'])
        self.assertNotIn('변경', {x['name'] for x in self.get(self.manager, f'/account/delegation?person={self.agent.id}').json()['closed']})
        self.assertEqual(self.get(self.manager, f'/account/delegation?person={uuid.uuid4()}').status_code, 404)
        self.give(self.manager, self.employee)  # it only informs
        self.assertRegex(self.get(self.manager, '/account/delegation').content.decode(), r'볼 권한 없음: [^<]*변경')

    def test_a_request_is_decided_by_the_delegate_of_that_process(self):
        self.give(self.manager, self.lead, processes={'SERVICE_REQUEST': self.head})
        t = self.request(self.asked)
        self.assertEqual(my_work.count(self.head, 'approvals'), 1)
        self.assertEqual(my_work.count(self.lead, 'approvals'), 0)
        self.post(self.lead, f'/api/v1/requests/{t.id}/decision', 403 if self.sees(self.lead, t) else 404, decision='APPROVE', reason='확인', expected_version=t.row_version)
        self.post(self.head, f'/api/v1/requests/{t.id}/decision', decision='APPROVE', reason='확인', expected_version=t.row_version)
        t.refresh_from_db()
        self.assertEqual(t.status, 'APPROVED')
        self.assertIn('[대결: 원 승인자 manager] 확인', list(StatusHistory.objects.filter(ticket=t).values_list('reason', flat=True)))

    def sees(self, person, t):
        from .catalog import request_query
        return request_query(person).filter(id=t.id).exists()

    def test_the_requester_as_delegate_is_a_choice(self):
        self.give(self.manager, self.employee)
        t = self.request(self.asked)
        self.policy('delegation', own='ON')
        self.post(self.employee, f'/api/v1/requests/{t.id}/decision', 403, decision='APPROVE', reason='확인', expected_version=t.row_version)
        self.policy('delegation', own='OFF')
        self.post(self.employee, f'/api/v1/requests/{t.id}/decision', decision='APPROVE', reason='확인', expected_version=t.row_version)

    def test_choosing_the_approver_never_takes_the_requester(self):
        """본인 승인 금지 stays where approvers are chosen, whatever the choice for delegates says."""
        for own in ('OFF', 'ON'):
            self.policy('delegation', own=own)
            made = self.post(self.manager, '/api/v1/requests', 422, catalog_version_id=str(self.asked.id), values={})  # the approver asks
            self.assertEqual(made['error']['code'], 'INVALID_APPROVER')


class RecordTests(StepBase):
    def give(self, person, delegate, process=''):
        return Delegation.objects.create(organization=self.org, person=person, delegate=delegate, process=process, starts_at=timezone.now() - timedelta(minutes=5), ends_at=timezone.now() + timedelta(days=1), reason='휴가', created_by=person)

    def test_a_change_without_a_line(self):
        c = self.received(impact=1, likelihood=1)
        self.do(self.agent, c, 'REQUEST_APPROVAL', cab_review='N', planned_start=timezone.now().isoformat(), planned_end=(timezone.now() + timedelta(hours=3)).isoformat())
        self.give(self.boss, self.cab[0])
        self.give(self.boss, self.agent, 'CHANGE')  # the assignee of the change
        self.vote(self.cab[0], c, expected=403)
        self.policy('delegation', own='ON')
        self.vote(self.agent, c, expected=403)
        self.policy('delegation', own='OFF')
        self.assertEqual(my_work.count(self.agent, 'approvals'), 1)
        self.vote(self.agent, c)
        row = ChangeApproval.objects.get(change=c, approver=self.boss)
        self.assertEqual((c.status, row.decision, row.decided_by), ('SCHEDULED', 'APPROVED', self.agent))
        page = self.page(self.agent, f'/work/changes/{c.id}')
        self.assertIn('boss (대결: agent)', page)

    def test_an_approval_that_belongs_to_a_role(self):
        from . import knowledge_rules, release_rules
        a = KnowledgeArticle(organization=self.org, status='REVIEW', created_by=self.agent, edited_by=self.agent)
        self.assertFalse(knowledge_rules.reviews(self.agent, a))
        self.assertTrue(knowledge_rules.reviews(self.manager, a))
        self.assertFalse(knowledge_rules.reviews(self.cab[0], a))
        self.give(self.manager, self.cab[0], 'KNOWLEDGE')
        self.assertTrue(knowledge_rules.reviews(self.cab[0], a))
        r = self.release()
        self.assertFalse(release_rules.approver(self.cab[0], r))  # another process
        self.give(self.boss, self.cab[0], 'RELEASE')
        self.assertTrue(release_rules.approver(self.cab[0], r))
        reason = delegations.said_by_role(self.cab[0], 'RELEASE', r, lambda x: release_rules.approves(x, r), '확인')
        self.assertEqual(reason, '[대결: 원 승인자 boss] 확인')


class PurchaseTests(SupplyFixtures, TestCase):
    @classmethod
    def setUpTestData(cls): cls.build_supply()

    def test_a_buyer_decides_for_the_approver(self):
        r = self.request_purchase()
        with self.assertRaises(s.BusinessError): self.call(self.other_buyer(), 'buy_decide', {'decision': 'APPROVE', 'expected_version': r['version']}, r['id'])
        deputy = Person.objects.get(user__username='buyer2')
        Delegation.objects.create(organization=self.org, person=self.buyer, delegate=deputy, process='PURCHASE', starts_at=timezone.now() - timedelta(minutes=5), ends_at=timezone.now() + timedelta(days=1), reason='휴가', created_by=self.buyer)
        got = self.call(deputy, 'buy_decide', {'decision': 'APPROVE', 'reason': '확인', 'expected_version': r['version']}, r['id'])
        self.assertEqual(got['status'], 'APPROVED')

    def other_buyer(self):
        person = Person.objects.create(user=get_user_model().objects.create_user('buyer2'), organization=self.org, display_name='buyer2')
        RoleGrant.objects.create(organization=self.org, person=person, role='PROCUREMENT_MANAGER')
        return person


@override_settings(SECURE_SSL_REDIRECT=False)
class OpenStepTests(NoCodeHelpers, Fixtures, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.build_fixtures()
        RoleGrant.objects.create(organization=cls.org, person=cls.peer, role='SOLUTION_OPERATOR')

    def flow(self, kind='TASK'):
        version = self.publish(dict(start='start', fields=[], nodes=[dict(key='start', label='시작', type='START', next='work'),
                                    dict(key='work', label='처리', type=kind, selector=dict(kind='USER', ids=[str(self.agent.id)]), mode='ANY', next='end', **({'rejected': 'end'} if kind == 'APPROVAL' else {})), dict(key='end', label='종료', type='END')]))
        return ProcessRun.objects.get(id=self.ok(self.post(self.employee, '/api/v1/process-runs/start', dict(version_id=str(version.id), title='위임', values={})), 201)['id'])

    def test_an_open_step_is_handed_on_and_given_back(self):
        task = self.flow().tasks.get()
        self.assertEqual(task.person_ids, [str(self.agent.id)])
        made = self.ok(self.post(self.agent, URL, dict(delegate_id=str(self.other_agent.id), **period())), 201)
        task.refresh_from_db()
        self.assertEqual((task.person_ids, task.represents), ([str(self.agent.id), str(self.other_agent.id)], {str(self.other_agent.id): [str(self.agent.id)]}))
        self.assertEqual(delegations.hand_open_steps(), 0)  # nothing new
        self.ok(self.post(self.agent, f"{URL}/{made['id']}/end", dict(reason='복귀')))
        task.refresh_from_db()
        self.assertEqual((task.person_ids, task.represents), ([str(self.agent.id)], {}))
        self.assertFalse(ProcessAssignment.objects.filter(task=task, person=self.other_agent).exists())

    def test_the_job_hands_on_what_begins_and_ends_by_itself(self):
        self.assertIn('DELEGATIONS', scheduler.JOBS)
        task = self.flow().tasks.get()
        now = timezone.now()
        Delegation.objects.create(organization=self.org, person=self.agent, delegate=self.other_agent, process='WORKFLOW', starts_at=now + timedelta(hours=1), ends_at=now + timedelta(hours=2), reason='휴가', created_by=self.agent)
        from unittest import mock
        run = scheduler.JOBS['DELEGATIONS'][1]
        self.assertEqual(run(), 0)
        with mock.patch('django.utils.timezone.now', return_value=now + timedelta(minutes=90)): self.assertEqual(run(), 1)
        self.assertEqual(len(ProcessTask.objects.get(id=task.id).person_ids), 2)
        with mock.patch('django.utils.timezone.now', return_value=now + timedelta(hours=3)): self.assertEqual(run(), 1)
        self.assertEqual(len(ProcessTask.objects.get(id=task.id).person_ids), 1)

