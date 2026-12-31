"""Approval lines connected to the approval stages of the processes (C-11, SR-05, REL-04, CHG-25, ADR-084)."""
from datetime import timedelta

from django.test import override_settings
from django.utils import timezone

from . import approval_lines as lines, my_work, process_engine as engine, record_deadlines, services as s
from .models import ApprovalDecision, ApprovalRound, ApprovalSeat, CabMember, ChangeApproval, Delegation, KnowledgeArticle, Membership, Notification, ProcessDefinition, RoleGrant, SlaContract
from .test_change_steps import StepBase
from .test_common_procedures import CommonCase
from .test_resource_knowledge_standard import Base as ResourceBase
from .test_slm_standard import SlmStandardTests


def step(label, *people, kind='APPROVE', mode='ANY', refuse='RETURN', selector=None):
    return dict(label=label, kind=kind, mode=mode, refuse=refuse, selector=selector or dict(kind='USER', ids=[str(x.id) for x in people]))


def publish(actor, reviewer, code, key, status, steps, order=100, active=True, **when):
    """A published line, normalized like one saved on the screen."""
    raw = dict(use=dict(object=key, status=status, order=order, when=when), stages=[dict(x, key=f'step_{n}') for n, x in enumerate(steps)])
    graph = engine.validate(actor, 'APPROVAL', raw)
    value = ProcessDefinition.objects.filter(organization=actor.organization, code=code).first() or ProcessDefinition(organization=actor.organization, kind='APPROVAL', code=code, name=code)
    value.draft, value.draft_author, value.active = graph, actor, active
    value.save()
    number = value.versions.count() + 1
    value.published = value.versions.create(organization=actor.organization, version=number, graph=graph, digest=engine.digest(graph), published_by=actor, reviewed_by=reviewer, reason='시험')
    value.save()
    return value


def states(obj): return [(x.step, x.person_id, x.state) for x in ApprovalSeat.objects.filter(round__object_id=obj.id, round__state='OPEN').order_by('step', 'created_at')]


class ChangeLineTests(StepBase):
    def line(self, *steps, code='CHG', status='APPROVAL', **values): return publish(self.admin, self.boss, code, 'CHANGE', status, steps, **values)
    def submit(self, cab='N', expected=200, code=None, skip='', **data):
        c = self.received(**data)
        self.do(self.agent, c, 'REQUEST_APPROVAL', expected, code, cab_review=cab, **(dict(cab_skip_reason=skip) if skip else {}), **self.when())
        return c

    def when(self):
        from .test_change_work import iso
        return dict(planned_start=iso(-1), planned_end=iso(3))

    def test_steps_follow_one_another_and_agreement_differs_from_approval(self):
        self.line(step('작업 합의', *self.cab, kind='AGREE', mode='MAJORITY', refuse='CONTINUE'), step('참조', self.manager, kind='REFER'), step('승인', self.boss))
        c = self.submit(impact=1, likelihood=1)
        self.assertEqual((c.status, ChangeApproval.objects.filter(change=c).count()), ('APPROVAL', 0))
        self.assertEqual([self.told(x, '합의 요청') for x in (*self.cab, self.boss)], [1, 1, 1, 0])
        self.assertIn('결재 진행', self.page(self.cab[0], f'/work/changes/{c.id}'))
        self.vote(self.boss, c, expected=403)
        self.vote(self.cab[0], c)
        self.vote(self.cab[1], c, 'REJECT', reason='점검과 겹침')
        self.assertEqual(c.status, 'APPROVAL')
        self.vote(self.cab[2], c, 'REJECT', reason='인력 부족')  # no majority: an opinion, the line goes on
        self.assertEqual((c.status, self.told(self.manager, '결재 참조'), self.told(self.boss, '결재 요청')), ('APPROVAL', 1, 1))
        self.assertIn('인력 부족', Notification.objects.get(recipient=self.boss, subject__startswith='[결재 요청]').body)
        self.vote(self.manager, c, expected=403)
        self.vote(self.boss, c)
        self.assertEqual((c.status, ApprovalRound.objects.get(object_id=c.id).state), ('SCHEDULED', 'APPROVED'))

    def test_a_refusal_returns_the_change_and_the_next_round_starts_over(self):
        self.line(step('1차', *self.cab, mode='MAJORITY'), step('2차', self.boss))
        c = self.submit(impact=1, likelihood=1)
        self.vote(self.cab[0], c)
        self.vote(self.cab[1], c, 'REJECT', reason='복구 계획 부족')
        self.assertEqual((c.status, lines.open_round('CHANGE', c)), ('ASSESSMENT', None))
        self.do(self.agent, c, 'REQUEST_APPROVAL', cab_review='N', **self.when())
        self.assertEqual({x for _, _, x in states(c)}, {'ASKED', 'WAITING'})
        self.assertEqual(ApprovalRound.objects.filter(object_id=c.id).count(), 2)

    def test_the_version_and_the_people_are_those_of_the_submission(self):
        self.line(step('승인', self.boss))
        c = self.submit(impact=1, likelihood=1)
        self.line(step('승인', self.cab[0]))
        self.vote(self.cab[0], c, expected=403)
        self.vote(self.boss, c)
        self.assertEqual(c.status, 'SCHEDULED')

    def test_conditions_and_order_choose_the_line(self):
        self.line(step('기본', self.boss), code='A', order=200)
        self.line(step('1등급', *self.cab, mode='ALL'), code='B', order=10, grade=['HIGH'])
        self.line(step('중지', self.cab[2]), code='C', order=1, active=False)
        low = self.submit(impact=1, likelihood=1)
        self.do(self.manager, low, 'CANCEL', reason='같은 구성항목의 일정')
        high = self.submit(impact=3, likelihood=3, skip='이전 심의')
        self.assertEqual([ApprovalSeat.objects.filter(round__object_id=x.id).count() for x in (low, high)], [1, 3])

    def test_a_change_of_the_first_grade_needs_two_approvals(self):
        self.line(step('승인', self.boss))
        self.submit(impact=3, likelihood=3, expected=409, code='INVALID_APPROVERS', skip='이전 심의')

    def test_nobody_decides_on_their_own_change(self):
        self.line(step('승인', self.other_agent, self.agent))
        self.submit(impact=1, likelihood=1, expected=409, code='NO_APPROVER')
        self.line(step('승인', self.other_agent, self.boss, mode='ALL'))
        c = self.submit(impact=1, likelihood=1)
        self.assertEqual([x for _, x, _ in states(c)], [self.boss.id])
        Delegation.objects.create(organization=self.org, created_by=self.admin, person=self.boss, delegate=self.other_agent, starts_at=timezone.now() - timedelta(days=1), ends_at=timezone.now() + timedelta(days=1))
        # the requester stands in for the approver: the company chooses whether that is allowed (ADR-120)
        self.policy('delegation', own='ON')
        self.vote(self.other_agent, c, expected=403)
        self.policy('delegation', own='OFF')
        self.vote(self.other_agent, c)
        self.assertEqual((c.status, ApprovalSeat.objects.get(round__object_id=c.id, round__state='APPROVED', person=self.boss).decided_by), ('SCHEDULED', self.other_agent))

    def test_the_cab_is_confirmed_for_each_change_and_a_deputy_votes(self):
        self.line(step('변경 관리자', self.boss), step('CAB 심의', selector=dict(kind='CAB'), mode='ALL'), cab=['Y'])
        c = self.submit('Y', impact=2, likelihood=2)
        self.assertIn('CAB 위원 확정', self.page(self.boss, f'/work/changes/{c.id}'))
        self.vote(self.boss, c, expected=409, code='CAB_TOO_SMALL', cab_ids=[str(self.cab[0].id)])
        self.vote(self.boss, c, expected=422, cab_ids=[str(self.agent.id), str(self.cab[0].id)])
        self.vote(self.boss, c, cab_ids=[str(x.id) for x in self.cab[:2]])
        self.assertEqual({x: state for _, x, state in states(c)}, {self.boss.id: 'APPROVED', self.cab[0].id: 'ASKED', self.cab[1].id: 'ASKED', self.cab[2].id: 'DROPPED'})
        Delegation.objects.create(organization=self.org, created_by=self.admin, person=self.cab[1], delegate=self.cab[2], starts_at=timezone.now() - timedelta(days=1), ends_at=timezone.now() + timedelta(days=1))
        self.vote(self.cab[0], c)
        self.vote(self.cab[2], c)
        self.assertEqual((c.status, ApprovalSeat.objects.get(round__object_id=c.id, person=self.cab[1]).decided_by), ('SCHEDULED', self.cab[2]))

    def test_the_deputy_of_the_cab_goes_before_the_delegate(self):  # CHG-25
        CabMember.objects.create(organization=self.org, person=self.cab[0], deputy=self.cab[2], updated_by=self.manager)
        CabMember.objects.create(organization=self.org, person=self.cab[1], updated_by=self.manager)
        def leave(): return Delegation.objects.create(organization=self.org, created_by=self.admin, person=self.cab[0], delegate=self.other_agent, starts_at=timezone.now() - timedelta(days=1), ends_at=timezone.now() + timedelta(days=1))
        self.line(step('변경 관리자', self.boss), step('CAB 심의', selector=dict(kind='CAB'), mode='ALL'), cab=['Y'])
        away = leave()
        c = self.submit('Y', impact=2, likelihood=2)
        self.vote(self.boss, c)
        self.assertEqual({x for _, x, state in states(c) if state == 'ASKED'}, {self.cab[0].id, self.cab[1].id})
        self.assertIn(f'(CAB 대리자 {self.cab[2].display_name})', self.page(self.boss, f'/work/changes/{c.id}'))
        self.vote(self.other_agent, c, expected=403)
        away.delete(); leave()  # the same while the CAB votes
        self.assertEqual([my_work.count(x, 'approvals') for x in (self.other_agent, self.cab[2])], [0, 1])
        self.vote(self.cab[2], c)
        self.vote(self.cab[1], c)
        self.assertEqual((c.status, ApprovalSeat.objects.get(round__object_id=c.id, person=self.cab[0]).decided_by), ('SCHEDULED', self.cab[2]))

    def test_reminders_and_the_overdue_notice(self):
        self.policy('approval.deadline', days=2, cab_days=3, remind_days=1, return_late='OFF', stored=True)
        self.line(step('승인', self.boss))
        c = self.submit(impact=1, likelihood=1)
        with self.later(days=6): record_deadlines.approvals()
        self.assertEqual((c.status, self.told(self.boss, '결재 다시 알림'), self.told(self.manager, '결재 기한 초과')), ('APPROVAL', 1, 1))

    def test_the_approvals_page_shows_only_whose_turn_it_is(self):
        self.line(step('1차', self.cab[0]), step('2차', self.boss))
        c = self.submit(impact=1, likelihood=1)
        def waiting(p): return [row(o)['number'] for qs, row in my_work.approvals(p) for o in qs]
        self.assertEqual((waiting(self.cab[0]), waiting(self.boss)), ([c.number], []))
        self.vote(self.cab[0], c)
        self.assertEqual((waiting(self.cab[0]), waiting(self.boss)), ([], [c.number]))

    def test_an_emergency_change_uses_its_own_line_afterwards(self):
        self.line(step('운영 검토', self.cab[0]), step('최종', self.boss), code='POST', status='POST_APPROVAL', type=['EMERGENCY'])
        c = self.emergency()
        self.do(self.agent, c, 'COMPLETE', outcome='SUCCESSFUL')
        self.assertEqual((c.status, ChangeApproval.objects.filter(change=c).count()), ('POST_APPROVAL', 0))
        self.vote(self.cab[0], c)
        self.vote(self.boss, c)
        self.assertEqual(c.status, 'REVIEW')

    def test_leaving_the_stage_withdraws_the_line(self):
        self.line(step('승인', self.boss))
        c = self.submit(impact=1, likelihood=1)
        self.do(self.manager, c, 'CANCEL', reason='필요 없음')
        self.assertEqual(ApprovalRound.objects.get(object_id=c.id).state, 'CANCELLED')

    def test_the_designer_refuses_what_a_line_cannot_do(self):
        one = step('승인', self.boss)
        for steps, status, when in (([step('합의', self.boss, kind='AGREE')], 'APPROVAL', {}), ([dict(one, refuse='CONTINUE')], 'APPROVAL', {}), ([one], 'REVIEW', {}), ([one], 'APPROVAL', dict(grade=['X'])),
                                    ([step('CAB', selector=dict(kind='CAB'))], 'POST_APPROVAL', {}), ([step('신청자', selector=dict(kind='STARTER', ids=[]))], 'APPROVAL', {})):
            with self.subTest(status=status, when=when), self.assertRaises(s.BusinessError): self.line(*steps, status=status, **when)
        self.assertIn('approval-line-use', self.page(self.admin, f'/console/approval-lines/{self.line(one).id}'))
        self.assertIn('변경 · 변경 승인', self.page(self.admin, '/console/approval-lines'))

    def test_a_connected_line_is_no_line_of_a_workflow(self):
        from .process_views import versions
        self.line(step('승인', self.boss))
        self.assertFalse(versions(self.admin, 'APPROVAL').exists())


class ReleaseLineTests(StepBase):
    def setUp(self):
        super().setUp()
        self.standard('RELEASE')

    def test_an_emergency_release_has_its_own_line(self):
        publish(self.admin, self.boss, 'REL_EMG', 'RELEASE', 'DEPLOY_APPROVAL', [step('긴급 승인', self.cab[0])], type=['EMERGENCY'])
        for kind, person, other, refused in (('EMERGENCY', self.cab[0], self.boss, 409), ('REGULAR', self.boss, self.cab[0], 403)):
            with self.subTest(kind):
                r = self.release(type=kind, **self.window())
                for action, data in (('BUILD', {}), ('BUILT', {}), ('TESTED', dict(test_result='PASS', test_notes='정상'))): self.step(self.manager, r, action, **data)
                self.assertEqual(r.status, 'DEPLOY_APPROVAL')
                self.step(other, r, 'APPROVE', refused)
                self.step(person, r, 'APPROVE')
                self.assertEqual(r.status, 'DEPLOYMENT')

    def window(self):
        from .test_change_work import iso
        return dict(planned_start=iso(-1), planned_end=iso(3))


class KnowledgeLineTests(ResourceBase):
    def test_review_in_two_steps(self):
        publish(self.admin, self.manager, 'KM', 'KNOWLEDGE', 'REVIEW', [step('검토', self.other_agent), step('공개 승인', self.manager)], audience=['PUBLIC'])
        self.standard('KNOWLEDGE')
        a = KnowledgeArticle.objects.create(organization=self.org, number='KB-1', kind='FAQ', title='메일', symptom='느림', resolution='재시작', audience='PUBLIC', created_by=self.agent)
        def act(person, action, expected=200, **data):
            a.refresh_from_db()
            self.ok(self.post(person, f'/api/v1/knowledge/{a.id}/actions', dict(action=action, expected_version=a.row_version, **data)), expected)
            a.refresh_from_db()
        act(self.agent, 'SUBMIT')
        act(self.manager, 'APPROVE', 409)
        act(self.other_agent, 'APPROVE')
        self.assertEqual(a.status, 'REVIEW')
        act(self.manager, 'APPROVE')
        self.assertEqual(a.status, 'PUBLISHED')


class SlmLineTests(SlmStandardTests):
    def test_contract_and_evaluation_follow_their_lines(self):
        self.standards()
        publish(self.admin, self.manager, 'SLA', 'SLA_CONTRACT', 'APPLYING', [step('1차', self.peer), step('2차', self.admin)])
        c = self.contract('DRAFT')
        self.act(self.manager, c, 'APPLY')
        self.act(self.admin, c, 'ACTIVATE', 409)
        self.act(self.peer, c, 'ACTIVATE')
        self.assertEqual(c.status, 'APPLYING')
        self.act(self.admin, c, 'ACTIVATE')
        self.assertEqual(c.status, 'ACTIVE')
        publish(self.admin, self.manager, 'EVAL', 'SLA_EVALUATION', 'RESULT_APPROVAL', [step('실적', self.peer, self.admin, mode='ALL')])
        e = self.evaluation(c)
        self.call(self.manager, e, 'results', line_id=self.line(e, 'CSAT'), value='4.6', evidence='조사 결과')
        self.act(self.manager, e, 'SUBMIT')
        self.act(self.peer, e, 'APPROVE')
        self.assertEqual(e.status, 'RESULT_APPROVAL')
        self.act(self.admin, e, 'REJECT', reason='다시 계산')
        self.assertEqual(e.status, 'COLLECT')


for name in [n for n in dir(SlmStandardTests) if n.startswith('test_')]: setattr(SlmLineTests, name, None)  # only the fixtures of that class


@override_settings(SECURE_SSL_REDIRECT=False)
class RequestLineTests(CommonCase):
    def line(self, *steps, **values): return publish(self.admin, self.manager, 'SR', 'SERVICE_REQUEST', 'PENDING_APPROVAL', steps, **values)

    def decide(self, person, t, decision='APPROVE', expected=200, **data):
        t.refresh_from_db()
        out = self.post(person, f'/api/v1/requests/{t.id}/decision', expected, decision=decision, expected_version=t.row_version, **data)
        t.refresh_from_db()
        return out

    def test_a_role_and_the_head_of_the_department_approve(self):
        self.line(step('부서장', selector=dict(kind='HEAD')), step('서비스 관리자', selector=dict(kind='ROLE', ids=['SERVICE_MANAGER'])))
        t = self.request(self.asked)
        self.assertEqual((t.status, [x[1] for x in states(t)]), ('PENDING_APPROVAL', [self.head.id, self.admin.id, self.manager.id]))
        self.decide(self.manager, t, expected=403)
        self.assertIn(t.number, self.get(self.head, '/api/v1/approvals').content.decode())
        self.decide(self.head, t)
        self.assertEqual((t.status, ApprovalDecision.objects.count()), ('PENDING_APPROVAL', 0))
        self.decide(self.manager, t)
        self.assertEqual((t.status, ApprovalDecision.objects.get().actor), ('APPROVED', self.manager))

    def test_a_returned_request_is_asked_again_from_the_first_step(self):
        self.line(step('1차', self.head), step('2차', self.manager))
        t = self.request(self.asked)
        self.decide(self.head, t)
        self.decide(self.manager, t, 'REJECT', reason='사유 부족')
        self.assertEqual(t.status, 'RETURNED')
        self.post(self.employee, f'/api/v1/requests/{t.id}/actions', action='RESUBMIT', expected_version=t.row_version)
        t.refresh_from_db()
        self.assertEqual((t.status, [x[2] for x in states(t)]), ('PENDING_APPROVAL', ['ASKED', 'WAITING']))

    def test_without_a_fitting_line_the_approver_of_the_service_stays(self):
        self.line(step('부서장', self.head), service=['R'])
        t = self.request(self.asked)
        self.assertFalse(ApprovalRound.objects.exists())
        self.decide(self.manager, t)
        self.assertEqual(t.status, 'APPROVED')

    def test_the_requester_alone_blocks_the_submission(self):
        self.line(step('본인', self.employee))
        self.assertEqual(self.request(self.asked, 409)['error']['code'], 'NO_APPROVER')

    def test_a_person_who_leaves_hands_the_seat_over(self):
        self.line(step('승인', self.peer))
        t = self.request(self.asked)
        from . import handover
        self.assertEqual(handover.holds(self.peer)['approvals'][0]['kind'], '결재선')
        left = []
        handover._approvals(self.admin, self.peer, self.other, '퇴직', __import__('uuid').uuid4(), left)
        self.assertEqual((left, [x[1] for x in states(t)]), ([], [self.other.id]))
        self.decide(self.other, t)
        self.assertEqual(t.status, 'APPROVED')
