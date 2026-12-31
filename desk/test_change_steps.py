"""The steps the process standard adds to changes, work orders and releases (ADR-075)."""
from datetime import timedelta
from unittest.mock import patch

from django.utils import timezone

from . import change_steps as steps, my_work
from .models import (CabMember, ChangeApproval, ChangeCIUpdate, ChangeFreeze, ChangeHistory, ChangeRequest, ChangeWorkOrder, ConfigurationItem, Delegation, Incident,
                     Membership, Notification, PreApprovedChange, Release)
from .test_change_work import iso
from .test_policies import in_force
from .test_release_standard import ReleaseBase


class StepBase(ReleaseBase):
    def setUp(self): self.apply()

    def policy(self, key, **values): return in_force(self.org, self.manager, key, timezone.now() - timedelta(days=30), **values)

    def told(self, person, what): return Notification.objects.filter(recipient=person, subject__startswith=f'[{what}]').count()

    def later(self, **delta): return patch('django.utils.timezone.now', return_value=timezone.now() + timedelta(**delta))

    def approved(self, values=(), start=-1, **data):
        """A change of the lowest grade in 처리; `values`: (item, attribute, value) written in 변경계획."""
        c = self.received(impact=1, likelihood=1, **data)
        for ci, name, value in values:
            c.refresh_from_db()
            self.ok(self.post(self.agent, f'/api/v1/changes/{c.id}/ci-updates', dict(ci_id=str(ci.id), attribute=name, value=value, expected_version=c.row_version)))
        c.refresh_from_db()
        self.do(self.agent, c, 'REQUEST_APPROVAL', cab_review='N', planned_start=iso(start), planned_end=iso(start + 4))
        self.vote(self.boss, c)
        self.assertEqual(c.status, 'SCHEDULED')
        return c

    def page(self, person, url):
        self.client.force_login(person.user)
        return self.client.get(url).content.decode()


class CabTests(StepBase):
    def test_the_cab_is_asked_after_the_change_manager(self):
        c = self.asked()
        self.assertEqual(set(self.parts(c).values()), {'MANAGER'})
        self.vote(self.cab[0], c, expected=403)
        self.assertIn('CAB 위원 확정', self.page(self.boss, f'/work/changes/{c.id}'))
        self.vote(self.boss, c, cab_ids=[str(x.id) for x in self.cab[:2]])
        self.assertEqual((c.status, {k: v for k, v in self.parts(c).items() if v == 'CAB'}), ('APPROVAL', {x.id: 'CAB' for x in self.cab[:2]}))
        self.assertEqual([self.told(x, 'CAB 심의 요청') for x in self.cab], [1, 1, 0])
        self.vote(self.cab[0], c)
        self.assertEqual(c.status, 'APPROVAL')
        self.vote(self.cab[1], c)
        self.assertEqual(c.status, 'SCHEDULED')

    def test_one_refusal_of_the_cab_sends_the_change_back(self):
        c = self.asked()
        self.vote(self.boss, c)
        self.vote(self.cab[2], c, 'REJECT', reason='점검 시간과 겹침')
        self.assertEqual(c.status, 'ASSESSMENT')
        self.assertFalse(ChangeApproval.objects.filter(change=c, decision='PENDING').exists())

    def test_a_manager_on_the_cab_votes_for_both(self):
        Membership.objects.create(organization=self.org, person=self.boss, group=self.cab_group)
        c = self.asked()
        self.vote(self.boss, c)
        self.assertEqual(self.parts(c)[self.boss.id], 'BOTH')
        for person in self.cab[:2]: self.vote(person, c)
        self.assertEqual(c.status, 'SCHEDULED')

    def test_grades_1_and_2_need_a_reason_to_go_without_the_cab(self):
        c = self.received(impact=3, likelihood=3)
        self.do(self.agent, c, 'REQUEST_APPROVAL', 422, 'CAB_REASON_REQUIRED', cab_review='N', planned_start=iso(-1), planned_end=iso(3))
        self.do(self.agent, c, 'REQUEST_APPROVAL', cab_review='N', cab_skip_reason='같은 작업을 지난주 심의함', planned_start=iso(-1), planned_end=iso(3))
        self.assertIn('같은 작업을 지난주 심의함', self.page(self.boss, f'/work/changes/{c.id}'))
        self.vote(self.boss, c)
        self.assertEqual(c.status, 'SCHEDULED')

    def seat(self, person, expected=201, **data):
        out = self.ok(self.post(self.manager, '/api/v1/cab-members', dict(dict(person_id=str(person.id), reason='위촉', expected_version=0), **data)), expected)
        return CabMember.objects.get(id=out['id']) if expected == 201 else out

    def test_registered_members_and_deputies_vote(self):
        self.seat(self.cab[0], deputy_id=str(self.cab[2].id)); self.seat(self.cab[1])
        self.seat(self.cab[2], service='다른 서비스')
        self.seat(self.cab[0], 409)
        self.assertEqual(self.seat(self.agent, 422, deputy_id=str(self.agent.id))['error']['code'], 'INVALID_PERSON')
        Delegation.objects.create(organization=self.org, person=self.cab[0], delegate=self.cab[1], starts_at=timezone.now() - timedelta(hours=1), ends_at=timezone.now() + timedelta(days=1), reason='휴가', created_by=self.manager)
        c = self.asked(impact=3, likelihood=3)
        self.vote(self.boss, c, expected=422, cab_ids=[str(self.other_agent.id), str(self.cab[1].id)])
        self.vote(self.boss, c)
        # the seat stays with the member who is away; the deputy decides in it, not the delegate (CHG-25)
        self.assertEqual({k for k, v in self.parts(c).items() if v == 'CAB'}, {self.cab[0].id, self.cab[1].id})
        self.assertEqual([self.told(x, 'CAB 심의 요청') for x in self.cab], [1, 1, 1])
        self.assertIn(f'CAB 대리자: {self.cab[2].display_name}', self.page(self.boss, f'/work/changes/{c.id}'))
        self.assertEqual([my_work.count(x, 'approvals') for x in self.cab[1:]], [1, 1])
        self.vote(self.cab[1], c)
        self.assertEqual(c.status, 'APPROVAL')  # grade 1: everybody
        self.vote(self.cab[1], c, expected=403)
        self.vote(self.cab[2], c)
        self.assertEqual((c.status, ChangeApproval.objects.get(change=c, approver=self.cab[0]).decided_by), ('SCHEDULED', self.cab[2]))

    def test_the_deputy_goes_before_a_delegate_named_after_the_cab_was_asked(self):
        """Also when the absence begins while the CAB votes, and the seat goes back when it ends (CHG-25, J-15)."""
        self.seat(self.cab[0], deputy_id=str(self.cab[2].id)); self.seat(self.cab[1])
        c = self.asked(impact=3, likelihood=3)
        self.vote(self.boss, c)
        self.vote(self.cab[2], c, expected=403)  # nobody is away
        away = Delegation.objects.create(organization=self.org, person=self.cab[0], delegate=self.other_agent, starts_at=timezone.now() - timedelta(hours=1), ends_at=timezone.now() + timedelta(days=1), reason='휴가', created_by=self.manager)
        self.vote(self.other_agent, c, expected=403)
        self.assertEqual([my_work.count(x, 'approvals') for x in (self.other_agent, self.cab[2])], [0, 1])
        Delegation.objects.filter(id=away.id).update(active=False)
        self.vote(self.cab[2], c, expected=403)
        Delegation.objects.filter(id=away.id).update(active=True)
        # a deputy who is away too leaves it to the delegate
        other = Delegation.objects.create(organization=self.org, person=self.cab[2], delegate=self.manager, starts_at=timezone.now() - timedelta(hours=1), ends_at=timezone.now() + timedelta(days=1), reason='휴가', created_by=self.manager)
        self.assertEqual(my_work.count(self.other_agent, 'approvals'), 1)
        Delegation.objects.filter(id=other.id).update(active=False)
        self.vote(self.cab[2], c)
        self.assertEqual(ChangeApproval.objects.get(change=c, approver=self.cab[0]).decided_by, self.cab[2])

    def test_the_policy_switches_the_cab_off_from_the_next_request_on(self):
        c = self.asked()
        self.policy('change.cab', cab_review='OFF', cab_order='AFTER')
        self.vote(self.boss, c)
        self.assertEqual(c.status, 'APPROVAL')  # its answer was given before
        other = self.received()
        self.do(self.agent, other, 'REQUEST_APPROVAL', planned_start=iso(20), planned_end=iso(24))
        self.vote(self.boss, other)
        self.assertEqual(other.status, 'SCHEDULED')


class ListReviewTests(StepBase):
    WORK = dict(name='디스크 증설', valid_from='2020-01-01', valid_until='2099-12-31', reason='반복 작업', expected_version=0)

    def test_the_allowed_list_changes_with_a_second_manager(self):
        self.policy('change.allowed', review='ON')
        out = self.ok(self.post(self.manager, '/api/v1/pre-approved-changes', self.WORK), 201)
        row = PreApprovedChange.objects.get(id=out['id'])
        self.assertEqual((row.active, row.pending['active'], self.told(self.boss, '단순 변경 허용 목록 승인 요청')), (False, True, 1))
        url = f'/api/v1/pre-approved-changes/{row.id}'
        self.assertEqual(self.ok(self.post(self.manager, url, dict(decision='APPROVE', expected_version=row.row_version)), 403)['error']['code'], 'SELF_APPROVAL')
        self.assertIn('승인 대기', self.page(self.boss, '/work/changes'))
        self.ok(self.post(self.boss, url, dict(decision='APPROVE', expected_version=row.row_version)))
        row.refresh_from_db()
        self.assertEqual((row.active, row.pending), (True, None))
        self.ok(self.post(self.manager, url, dict(name='디스크 교체', reason='이름', expected_version=row.row_version)))
        row.refresh_from_db()
        self.assertEqual((row.name, row.pending['name']), ('디스크 증설', '디스크 교체'))
        self.ok(self.post(self.boss, url, dict(decision='REJECT', expected_version=row.row_version)), 422)
        self.ok(self.post(self.boss, url, dict(decision='REJECT', reason='이름 유지', expected_version=row.row_version)))
        row.refresh_from_db()
        self.assertEqual((row.name, row.pending, self.told(self.manager, '단순 변경 허용 목록 반려')), ('디스크 증설', None, 1))

    def test_cab_members_change_with_a_second_manager(self):
        self.policy('change.cab_members', review='ON')
        out = self.ok(self.post(self.manager, '/api/v1/cab-members', dict(person_id=str(self.cab[0].id), reason='위촉', expected_version=0)), 201)
        self.assertFalse(CabMember.objects.get().active)
        self.assertIn('CAB 위원 승인', self.page(self.boss, '/work/changes'))
        self.ok(self.post(self.boss, f"/api/v1/cab-members/{out['id']}", dict(decision='APPROVE', expected_version=out['version'])))
        self.assertTrue(CabMember.objects.get().active)


class PlanTests(StepBase):
    def test_an_approved_plan_goes_back_to_the_plan(self):
        c = self.approved()
        self.assertIn('계획 변경', self.page(self.agent, f'/work/changes/{c.id}'))
        self.do(self.agent, c, 'REPLAN', 422)
        self.do(self.agent, c, 'REPLAN', reason='장비 교체 추가')
        self.assertEqual(c.status, 'ASSESSMENT')
        self.do(self.agent, c, 'REQUEST_APPROVAL', cab_review='N', planned_start=iso(-1), planned_end=iso(3))
        self.do(self.agent, c, 'REPLAN', reason='일정 조정')
        self.assertFalse(ChangeApproval.objects.filter(change=c, decision='PENDING').exists())
        self.do(self.agent, c, 'REQUEST_APPROVAL', cab_review='N', planned_start=iso(-1), planned_end=iso(3))
        self.vote(self.boss, c)
        w = self.order(self.agent, 'changes', c)
        self.work(self.agent, w, 'START')
        self.do(self.agent, c, 'REPLAN', 409, 'INVALID_TRANSITION', reason='늦음')

    def test_an_emergency_needs_a_ground_and_evidence(self):
        self.policy('change.emergency', use='ON', incident='ON', security='ON', legal='OFF', percent=10)
        c = self.change()
        given = dict(type='EMERGENCY', group_id=str(self.group.id), assignee_id=str(self.agent.id), emergency_reason='중단', start_report='팀장, 09:10')
        self.do(self.manager, c, 'SUBMIT', 422, 'EMERGENCY_CRITERIA', **given)
        self.do(self.manager, c, 'SUBMIT', 422, 'EMERGENCY_CRITERIA', emergency_kind='LEGAL', emergency_ref='법', **given)
        self.do(self.manager, c, 'SUBMIT', 422, 'EMERGENCY_EVIDENCE', emergency_kind='SECURITY', **given)
        t = self.dispatched(impact=1, urgency=1)
        Incident.objects.filter(ticket=t).update(priority=4)
        self.do(self.manager, c, 'SUBMIT', 422, 'EMERGENCY_EVIDENCE', emergency_kind='INCIDENT', emergency_ref=t.number, **given)
        Incident.objects.filter(ticket=t).update(priority=1)
        self.do(self.manager, c, 'SUBMIT', emergency_kind='INCIDENT', emergency_ref=t.number.lower(), **given)
        self.assertEqual((c.emergency_kind, c.emergency_ref, self.told(self.boss, '긴급 변경 비율 경고')), ('INCIDENT', t.number, 1))
        self.do(self.manager, self.change(), 'SUBMIT', emergency_kind='SECURITY', emergency_ref='취약점 공지', **given)
        self.assertEqual(self.told(self.boss, '긴급 변경 비율 경고'), 1)  # once a month

    def test_a_freeze_reaches_the_assignees_and_may_only_warn(self):
        c = self.approved()
        self.ok(self.post(self.manager, '/api/v1/change-freezes', dict(name='연말 동결', starts_at=iso(-2), ends_at=iso(9), reason='마감', expected_version=0)), 201)
        self.assertEqual(self.told(self.agent, '변경 동결 기간과 겹침'), 1)
        other = self.received(impact=1, likelihood=1)
        plan = dict(cab_review='N', planned_start=iso(-1), planned_end=iso(3))
        ConfigurationItem.objects.create(organization=self.org, ci_no='C9', name='Web', type='SERVER', portal_visible=True)
        other.ci_links.update(ci=ConfigurationItem.objects.get(ci_no='C9'))
        self.do(self.agent, other, 'REQUEST_APPROVAL', 409, 'CHANGE_FREEZE', **plan)
        self.policy('change.freeze', mode='WARN')
        self.do(self.agent, other, 'REQUEST_APPROVAL', **plan)
        self.assertEqual(other.freeze_override['names'], ['연말 동결'])
        self.vote(self.boss, other)
        self.assertEqual((other.status, c.status), ('SCHEDULED', 'SCHEDULED'))


class BackoutTests(StepBase):
    def setUp(self):
        super().setUp()
        self.policy('change.backout', use='REQUIRED')

    def planned(self, **data):
        c = self.received(impact=2, likelihood=2)
        plan = dict(cab_review='N', cab_skip_reason='이전 심의', planned_start=iso(-2), planned_end=iso(4))
        self.do(self.agent, c, 'REQUEST_APPROVAL', 422, 'DECIDE_BY_REQUIRED', **plan)
        self.do(self.agent, c, 'REQUEST_APPROVAL', 422, 'INVALID_WINDOW', decide_by=iso(6), **plan)
        self.do(self.agent, c, 'REQUEST_APPROVAL', decide_by=iso(.25), **plan)
        self.vote(self.boss, c)
        return c

    def worked(self, c):
        w = self.order(self.agent, 'changes', c)
        self.finish(w)
        return w

    def test_going_on_is_confirmed_by_a_change_manager(self):
        c = self.planned()
        self.do(self.agent, c, 'DECIDE', 409, 'INVALID_TRANSITION', backout_choice='CONTINUE', reason='이름')
        w = self.order(self.agent, 'changes', c)
        with self.later(minutes=20):
            self.assertEqual((steps.times() > 0, steps.times()), (True, 0))
            self.assertEqual((self.told(self.agent, '되돌리기 결정'), self.told(self.boss, '되돌리기 결정')), (1, 1))
            self.finish(w)
            self.do(self.agent, c, 'COMPLETE', 409, 'BACKOUT_DECISION_REQUIRED', outcome='SUCCESSFUL')
            self.do(self.agent, c, 'DECIDE', backout_choice='CONTINUE', reason='90% 끝남')
            self.do(self.agent, c, 'COMPLETE', 409, 'CONTINUE_NOT_CONFIRMED', outcome='SUCCESSFUL')
            self.do(self.agent, c, 'CONFIRM_CONTINUE', 409)
            self.do(self.boss, c, 'CONFIRM_CONTINUE')
            self.do(self.agent, c, 'COMPLETE', outcome='SUCCESSFUL')
        self.assertEqual((c.status, c.backout_confirmed_by_id), ('REVIEW', self.boss.id))
        self.assertEqual(self.told(self.boss, '사후검토 요청'), 1)
        self.assertTrue(ChangeHistory.objects.filter(object_id=c.id, reason__contains='되돌리기 결정: 계속').exists())

    def test_taking_it_back_adds_a_work_order(self):
        c = self.planned()
        self.worked(c)
        with self.later(minutes=20):
            self.do(self.agent, c, 'DECIDE', backout_choice='BACKOUT', reason='오류 발생')
            w = c.work_orders.get(status='OPEN')
            self.assertEqual((w.title, w.instructions, w.assignee_id), (f'원복: {c.title}', c.backout_plan, self.agent.id))
            self.do(self.agent, c, 'COMPLETE', 409, 'WORK_ORDERS_OPEN', outcome='FAILED', outcome_notes='원복')

    def test_work_that_ended_in_time_needs_no_decision(self):
        c = self.planned()
        self.worked(c)
        with self.later(minutes=20): self.do(self.agent, c, 'COMPLETE', outcome='SUCCESSFUL')
        self.assertEqual(c.status, 'REVIEW')


class WorkResultTests(StepBase):
    def setUp(self):
        super().setUp()
        Membership.objects.create(organization=self.org, person=self.other_agent, group=self.group)

    def test_a_failure_stops_the_next_work_until_the_owner_decides(self):
        c = self.approved()
        first = self.order(self.agent, 'changes', c, assignee_ids=[str(self.other_agent.id)])
        second = self.order(self.agent, 'changes', c, before_ids=[str(first.id)], assignee_ids=[str(self.agent.id)])
        self.work(self.other_agent, first, 'START')
        self.work(self.other_agent, first, 'DONE', 422, result='디스크 오류')
        self.work(self.other_agent, first, 'DONE', result='디스크 오류', outcome='FAILED')
        self.assertEqual((self.told(self.agent, '작업 실패'), self.told(self.agent, '선행 작업 완료')), (1, 0))
        self.work(self.agent, second, 'START', 409)
        self.work(self.agent, second, 'CANCEL', reason='확인')
        self.do(self.agent, c, 'COMPLETE', 409, 'WORK_FAILED', outcome='FAILED', outcome_notes='x')
        third = self.order(self.agent, 'changes', c, before_ids=[str(first.id)])
        self.assertIn('실패 처리 결정', self.page(self.agent, f'/work/change-tasks/{first.id}'))
        self.work(self.agent, first, 'FOLLOW_UP', 422, follow_up='REWORK')
        self.work(self.agent, first, 'FOLLOW_UP', follow_up='REWORK', reason='디스크 교체 뒤 다시')
        again = ChangeWorkOrder.objects.get(change=c, title__startswith='재작업')
        self.assertEqual(again.assignee_id, self.other_agent.id)
        self.work(self.agent, third, 'START', 409)
        self.work(self.other_agent, again, 'START'); self.work(self.other_agent, again, 'DONE', result='완료', outcome='SUCCESS')
        self.assertEqual(self.told(self.agent, '작업 완료'), 1)
        self.work(self.agent, third, 'START')

    def test_going_on_opens_the_next_work(self):
        c = self.approved()
        first = self.order(self.agent, 'changes', c); second = self.order(self.agent, 'changes', c, before_ids=[str(first.id)])
        self.work(self.agent, first, 'START'); self.work(self.agent, first, 'DONE', result='일부 오류', outcome='FAILED')
        self.work(self.agent, first, 'FOLLOW_UP', follow_up='CONTINUE', reason='영향 없음')
        self.work(self.agent, second, 'START')
        self.assertIn('실패(계속)', self.page(self.agent, f'/work/changes/{c.id}'))


class ResultTests(StepBase):
    def test_a_partial_change_updates_only_the_chosen_items(self):
        web = ConfigurationItem.objects.create(organization=self.org, ci_no='C8', name='Web', type='SERVER', portal_visible=True)
        c = self.approved([(ci, 'name', f'{ci.name} 2') for ci in (self.server, web)])
        self.finish(self.order(self.agent, 'changes', c))
        self.assertIn('값을 반영할 구성항목', self.page(self.agent, f'/work/changes/{c.id}'))
        given = dict(outcome='PARTIAL', outcome_notes='웹은 미완료')
        self.do(self.agent, c, 'COMPLETE', 422, 'CI_CHOICE_REQUIRED', **given)
        self.do(self.agent, c, 'COMPLETE', apply_ci_ids=[str(self.server.id)], **given)
        self.do(self.boss, c, 'CLOSE', review_notes='웹은 새 변경으로')
        self.server.refresh_from_db(); web.refresh_from_db()
        self.assertEqual((self.server.name, web.name), ('Mail 2', 'Web'))
        self.assertEqual(set(ChangeCIUpdate.objects.filter(change=c).values_list('ci__ci_no', 'status')), {('C2', 'APPLIED'), ('C8', 'DISCARDED')})

    def test_the_deployment_writes_the_result_of_each_change(self):
        self.package('RELEASE')
        a, b = self.approved(), self.approved(ci=False, ci_ids=[str(ConfigurationItem.objects.create(organization=self.org, ci_no='C7', name='DB', type='SERVER', portal_visible=True).id)])
        r = self.release(changes=0)
        for c in (a, b):
            r.refresh_from_db()
            self.ok(self.post(self.manager, f'/api/v1/releases/{r.id}/changes', dict(change_id=str(c.id), expected_version=r.row_version)))
        for c in (a, b): self.finish(self.order(self.agent, 'changes', c))
        self.do(self.agent, a, 'COMPLETE', 409, 'RELEASE_NOT_DEPLOYED', outcome='SUCCESSFUL')
        self.step(self.manager, r, 'BUILD'); self.step(self.manager, r, 'BUILT'); self.step(self.manager, r, 'TESTED', test_result='PASS', test_notes='통과')
        self.step(self.boss, r, 'APPROVE')
        self.finish(self.order(self.manager, 'releases', r))
        self.assertIn('실패했거나 되돌린 변경', self.page(self.manager, f'/work/releases/{r.id}'))
        given = dict(outcome='PARTIAL', outcome_notes='DB 되돌림', backout_performed=True)
        self.step(self.manager, r, 'DEPLOYED', 422, 'CHANGE_RESULTS_REQUIRED', **given)
        self.step(self.manager, r, 'DEPLOYED', 422, 'INVALID_OUTCOME', outcome='SUCCESSFUL', failed_change_ids=[str(b.id)])
        self.step(self.manager, r, 'DEPLOYED', failed_change_ids=[str(b.id)], **given)
        self.assertEqual((r.status, self.told(self.agent, '배포 결과')), ('DEPLOY_REVIEW', 2))
        self.do(self.agent, b, 'COMPLETE', 409, 'DEPLOY_FAILED', outcome='SUCCESSFUL')
        self.do(self.agent, b, 'COMPLETE', outcome='FAILED', outcome_notes='되돌림')
        self.do(self.agent, a, 'COMPLETE', outcome='SUCCESSFUL')
        self.assertEqual((a.deploy_outcome, b.deploy_outcome), ('SUCCESSFUL', 'FAILED'))


class TimeTests(StepBase):
    def test_each_date_is_told_once(self):
        c = self.asked(start=2, cab='N', impact=1, likelihood=1)
        self.vote(self.boss, c)
        self.assertIn('예정 시작 전', self.page(self.agent, f'/work/changes/{c.id}'))
        w = self.order(self.agent, 'changes', c, planned_start=iso(2), planned_end=iso(3))
        self.assertEqual(steps.times(), 0)
        with self.later(hours=2, minutes=5): self.assertEqual((steps.times(), steps.times()), (1, 0))
        with self.later(hours=7): self.assertEqual((steps.times(), steps.times()), (2, 0))  # the change and its work order
        self.assertEqual((self.told(self.agent, '작업 시작 시각'), self.told(self.boss, '작업 지연'), self.told(self.agent, '작업 지연')), (1, 1, 2))
        with self.later(days=9): self.assertEqual(steps.times(), 0)
        self.assertEqual(w.status, 'OPEN')

    def test_a_deployment_that_runs_late(self):
        r = Release.objects.create(organization=self.org, number='REL-1', name='배포', owner=self.manager, status='DEPLOYMENT', planned_start=timezone.now() - timedelta(hours=3), planned_end=timezone.now() - timedelta(hours=1))
        self.assertEqual((steps.times(), steps.times()), (2, 0))
        self.assertEqual((self.told(self.manager, '배포 시작 시각'), self.told(self.manager, '배포 지연'), r.status), (1, 1, 'DEPLOYMENT'))


class DefaultTests(ReleaseBase):
    """Nothing of this is asked before the settings or policies say so."""
    def test_the_product_default_stays(self):
        c = self.change()
        self.do(self.manager, c, 'SUBMIT', group_id=str(self.group.id), assignee_id=str(self.agent.id))
        self.do(self.agent, c, 'REQUEST_APPROVAL', approver_ids=[str(self.boss.id)], planned_start=iso(-1), planned_end=iso(3))
        self.vote(self.boss, c)
        self.assertEqual(c.status, 'SCHEDULED')
        page = self.client.get(f'/work/changes/{c.id}').content.decode()
        for text in ('계획 변경', '되돌리기 결정', '값을 반영할 구성항목', 'CAB 위원 확정'): self.assertNotIn(text, page)
        self.do(self.agent, c, 'REPLAN', 409, 'INVALID_TRANSITION', reason='x')
