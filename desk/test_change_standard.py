"""Standard process of changes (ADR-070): type at receipt, allowed list, approval by risk, 사후 결재, freeze, calendar."""
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.utils import timezone

from . import change_rules as rules, stage_actions as sa, standard_process
from .models import (ChangeApproval, ChangeCI, ChangeFreeze, ChangeHistory, ChangeRequest, ConfigurationItem, Department, Group, GroupDepartment, Membership, Notification,
                     Person, PreApprovedChange, ProcessVariant, RoleGrant, Ticket)
from .change_work import ensure
from .test_change_work import iso
from .test_incident_problem_standard import Base

LATER = ('group_id', 'impact', 'likelihood', 'planned_start', 'planned_end', 'implementation_plan', 'backout_plan', 'test_plan')
PLAN = dict(implementation_plan='업그레이드', backout_plan='스냅샷 복구', test_plan='송수신 확인')


class ChangeBase(Base):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()

        def person(name, role, group=None):
            p = Person.objects.create(user=get_user_model().objects.create_user(username=name, password='test-only-password'), organization=cls.org, display_name=name)
            RoleGrant.objects.create(organization=cls.org, person=p, role=role)
            if group: Membership.objects.create(organization=cls.org, person=p, group=group)
            return p
        cls.cab_group = Group.objects.create(organization=cls.org, name='CAB', code='CAB')
        cls.boss = person('boss', 'CHANGE_MANAGER')
        cls.cab = [person(f'cab{i}', 'AGENT', cls.cab_group) for i in range(3)]
        cls.server = ConfigurationItem.objects.create(organization=cls.org, ci_no='C2', name='Mail', type='SERVER', portal_visible=True)

    def apply(self):
        """The settings the standard package brings."""
        self.standard('CHANGE')
        ensure(self.org)
        ProcessVariant.objects.filter(organization=self.org, object_key='CHANGE', value='EMERGENCY').update(**standard_process.EMERGENCY)

    def change(self, ci=True, **data):
        body = dict(dict(title='메일 서버 업그레이드', description='버전 전환', group_id=str(self.group.id), **PLAN), **data)
        if ci: body['ci_ids'] = [str(self.server.id)]
        if sa.profile(self.org, 'CHANGE')['plan_at'] == 'PLAN': body = {k: v for k, v in body.items() if k not in LATER}
        return ChangeRequest.objects.get(id=self.ok(self.post(self.other_agent, '/api/v1/changes', body), 201)['id'])

    def do(self, actor, c, action, expected=200, code=None, **data):
        c.refresh_from_db()
        out = self.ok(self.post(actor, f'/api/v1/changes/{c.id}/actions', dict(action=action, expected_version=c.row_version, **data)), expected)
        if code: self.assertEqual(out['error']['code'], code, out)
        c.refresh_from_db()
        return out

    def vote(self, actor, c, decision='APPROVE', expected=200, code=None, **data):
        c.refresh_from_db()
        out = self.ok(self.post(actor, f'/api/v1/changes/{c.id}/decision', dict(decision=decision, expected_version=c.row_version, **data)), expected)
        if code: self.assertEqual(out['error']['code'], code, out)
        c.refresh_from_db()
        return out

    def patch(self, actor, c, data, expected=200): self.ok(self.post(actor, f'/api/v1/changes/{c.id}/update', data), expected)

    def received(self, kind='NORMAL', extra=None, **data):
        c = self.change(**data)
        self.do(self.manager, c, 'SUBMIT', type=kind, group_id=str(self.group.id), assignee_id=str(self.agent.id), **(extra or {}))
        if sa.profile(self.org, 'CHANGE')['plan_at'] == 'PLAN':  # what registration does not take is written in 변경계획
            self.patch(self.agent, c, dict(dict(impact=2, likelihood=2, **PLAN), **{k: v for k, v in data.items() if k in LATER}, expected_version=c.row_version))
            c.refresh_from_db()
        return c

    def asked(self, start=-1, cab=None, **data):
        """[계획완료], by default with the answer the risk suggests."""
        c = self.received(**data)
        self.do(self.agent, c, 'REQUEST_APPROVAL', cab_review=cab or ('N' if c.risk == 'LOW' else 'Y'), planned_start=iso(start), planned_end=iso(start + 4))
        return c

    def emergency(self):
        c = self.received('EMERGENCY', dict(emergency_reason='메일 중단', start_report='팀장, 09:10'))
        self.do(self.agent, c, 'SCHEDULE', planned_start=iso(-1), planned_end=iso(3))
        return c

    def parts(self, c): return {a.approver_id: a.part for a in ChangeApproval.objects.filter(change=c)}
    def heard(self, title): return set(Notification.objects.filter(subject__contains=title).values_list('recipient_id', flat=True))


class TypeTests(ChangeBase):
    def test_product_default_stays(self):
        c = self.change(type='NORMAL')
        self.do(self.manager, c, 'SUBMIT', 422, 'INVALID_FIELD', type='EMERGENCY', group_id=str(self.group.id))
        self.do(self.manager, c, 'SUBMIT', group_id=str(self.group.id), assignee_id=str(self.agent.id))
        when = dict(planned_start=iso(-1), planned_end=iso(3))
        self.do(self.manager, c, 'REQUEST_APPROVAL', 422, 'INVALID_FIELD', cab_review='Y', approver_ids=[str(self.boss.id)], **when)
        self.do(self.manager, c, 'REQUEST_APPROVAL', approver_ids=[str(self.boss.id)], **when)
        self.assertEqual(self.parts(c), {self.boss.id: 'APPROVER'})
        self.vote(self.boss, c)
        self.do(self.manager, c, 'COMPLETE', outcome='SUCCESSFUL')
        self.assertEqual((c.status, c.type), ('REVIEW', 'NORMAL'))

    def test_a_change_manager_settles_the_type_at_receipt(self):
        self.apply()
        self.client.force_login(self.other_agent.user)
        self.assertNotIn('type', {f['key'] for f in self.client.get('/work/changes/new').context['create']['fields']})
        c = self.change()
        who = dict(group_id=str(self.group.id), assignee_id=str(self.agent.id))
        self.do(self.agent, c, 'SUBMIT', 409, 'INVALID_TRANSITION', type='NORMAL', **who)
        self.do(self.manager, c, 'SUBMIT', 422, 'TYPE_REQUIRED', **who)
        self.do(self.manager, c, 'SUBMIT', 422, 'EMERGENCY_RECORD_REQUIRED', type='EMERGENCY', emergency_reason='중단', **who)
        self.do(self.manager, c, 'SUBMIT', type='EMERGENCY', emergency_reason='중단', start_report='팀장 09:10', **who)
        self.assertEqual((c.type, c.status), ('EMERGENCY', 'ASSESSMENT'))
        self.assertTrue(ChangeHistory.objects.filter(object_id=c.id, reason__contains='변경 유형: 일반 → 긴급').exists())
        # corrected later: only a change manager, with a reason
        body = dict(type='NORMAL', expected_version=c.row_version)
        self.patch(self.agent, c, body, 403)
        self.patch(self.manager, c, body, 422)
        self.patch(self.manager, c, dict(body, reason='중단 아님'))
        c.refresh_from_db()
        self.assertEqual((c.type, c.emergency_reason), ('NORMAL', ''))

    def test_standard_changes_come_from_the_allowed_list(self):
        self.apply()
        today = timezone.localdate()
        body = dict(name='인증서 교체', implementation_plan='교체', backout_plan='이전 인증서', valid_from=str(today), valid_until=str(today + timedelta(days=30)), reason='CAB 승인', expected_version=0)
        self.ok(self.post(self.agent, '/api/v1/pre-approved-changes', body), 403)
        self.ok(self.post(self.manager, '/api/v1/pre-approved-changes', dict(body, valid_until=str(today - timedelta(days=1)))), 422)
        work = self.ok(self.post(self.manager, '/api/v1/pre-approved-changes', body), 201)
        old = PreApprovedChange.objects.create(organization=self.org, name='지난 작업', valid_from=today - timedelta(days=9), valid_until=today - timedelta(days=1), updated_by=self.manager)
        c = self.change(implementation_plan='', backout_plan='', test_plan='')
        who = dict(type='STANDARD', group_id=str(self.group.id), assignee_id=str(self.agent.id))
        self.do(self.manager, c, 'SUBMIT', 409, 'NOT_PRE_APPROVED', **who)
        self.do(self.manager, c, 'SUBMIT', 409, 'NOT_PRE_APPROVED', pre_approved_id=str(old.id), **who)
        self.do(self.manager, c, 'SUBMIT', pre_approved_id=work['id'], **who)
        self.assertEqual((c.type, c.implementation_plan, c.pre_approved.name), ('STANDARD', '교체', '인증서 교체'))
        when = dict(planned_start=iso(-1), planned_end=iso(3))
        self.do(self.agent, c, 'SCHEDULE', 422, 'GRADE_REQUIRED', **when)
        self.patch(self.agent, c, dict(impact=3, likelihood=3, expected_version=c.row_version))
        self.ok(self.post(self.manager, f"/api/v1/pre-approved-changes/{work['id']}", dict(active=False, reason='중지', expected_version=1)))
        self.do(self.agent, c, 'SCHEDULE', 409, 'NOT_PRE_APPROVED', **when)
        self.ok(self.post(self.manager, f"/api/v1/pre-approved-changes/{work['id']}", dict(active=True, reason='재개', expected_version=2)))
        self.do(self.agent, c, 'SCHEDULE', **when)
        self.assertEqual(c.status, 'SCHEDULED')
        self.client.force_login(self.manager.user)
        self.assertContains(self.client.get('/work/changes'), '인증서 교체')
        self.assertContains(self.client.get(f'/work/changes/{c.id}'), '허용된 작업')


class ApprovalTests(ChangeBase):
    def setUp(self):
        """The CAB asked together with the change manager; the order of the standard is in test_change_steps."""
        self.apply()
        given = standard_process.SETTINGS['CHANGE']
        self.use('CHANGE', **{**given, 'APPROVAL': {**given['APPROVAL'], 'cab_order': 'TOGETHER', 'cab_reason': 'OPTIONAL'}})

    def test_low_risk_needs_one_change_manager(self):
        c = self.asked(impact=1, likelihood=1)
        self.assertEqual(self.parts(c), {self.manager.id: 'MANAGER', self.boss.id: 'MANAGER'})
        self.vote(self.boss, c)
        self.assertEqual(c.status, 'SCHEDULED')

    def test_medium_risk_needs_a_manager_and_the_majority_of_the_cab(self):
        c = self.asked(impact=2, likelihood=2)
        self.assertEqual({p for p in self.parts(c).values()}, {'MANAGER', 'CAB'})
        self.vote(self.cab[0], c); self.vote(self.cab[1], c)
        self.assertEqual(c.status, 'APPROVAL')
        self.vote(self.boss, c)
        self.assertEqual(c.status, 'SCHEDULED')

    def test_medium_risk_is_refused_when_the_majority_is_out_of_reach(self):
        c = self.asked(impact=2, likelihood=2)
        self.vote(self.cab[0], c, 'REJECT', reason='일정')
        self.assertEqual(c.status, 'APPROVAL')
        self.vote(self.cab[1], c, 'REJECT', reason='일정')
        self.assertEqual(c.status, 'ASSESSMENT')

    def test_high_risk_needs_the_whole_cab(self):
        c = self.asked(impact=3, likelihood=3)
        self.vote(self.manager, c); self.vote(self.cab[0], c); self.vote(self.cab[1], c)
        self.assertEqual(c.status, 'APPROVAL')
        self.vote(self.cab[2], c)
        self.assertEqual(c.status, 'SCHEDULED')

    def test_the_cab_needs_two_members_who_are_not_involved(self):
        Membership.objects.filter(group=self.cab_group).exclude(person=self.cab[0]).delete()
        c = self.received(impact=3, likelihood=3)
        when = dict(planned_start=iso(-1), planned_end=iso(3), cab_review='Y')
        self.do(self.agent, c, 'REQUEST_APPROVAL', 409, 'CAB_TOO_SMALL', **when)
        self.do(self.agent, c, 'REQUEST_APPROVAL', 422, 'INVALID_APPROVERS', approver_ids=[str(self.boss.id)], **when)
        self.do(self.agent, c, 'REQUEST_APPROVAL', **dict(when, cab_review='N'))
        self.assertEqual(self.parts(c), {self.manager.id: 'MANAGER', self.boss.id: 'MANAGER'})

    def test_the_cab_review_is_chosen_by_the_assignee(self):
        when = dict(planned_start=iso(-1), planned_end=iso(3))
        c = self.received(impact=3, likelihood=3)
        for wrong in ({}, {'cab_review': 'X'}): self.do(self.agent, c, 'REQUEST_APPROVAL', 422, 'CAB_REVIEW_REQUIRED', **wrong, **when)
        self.do(self.agent, c, 'REQUEST_APPROVAL', cab_review='N', reason='단독 장비', **when)
        self.assertIs(c.cab_review, False)
        self.assertEqual(set(self.parts(c).values()), {'MANAGER'})
        self.assertEqual(ChangeHistory.objects.filter(object_id=c.id, to_status='APPROVAL').get().reason, 'CAB 심의: 아니오. 단독 장비')
        self.client.force_login(self.manager.user)
        self.assertContains(self.client.get(f'/work/changes/{c.id}'), 'CAB 심의')
        self.vote(self.boss, c)
        self.assertEqual(c.status, 'SCHEDULED')

    def test_a_low_risk_change_goes_to_the_cab_when_it_is_chosen(self):
        c = self.asked(cab='Y', impact=1, likelihood=1)
        self.assertEqual(set(self.parts(c).values()), {'MANAGER', 'CAB'})
        self.vote(self.boss, c); self.vote(self.cab[0], c)
        self.assertEqual(c.status, 'APPROVAL')
        self.vote(self.cab[1], c)
        self.assertEqual(c.status, 'SCHEDULED')

    def test_the_answer_stays_for_a_new_round(self):
        c = self.asked(cab='N', impact=3, likelihood=3)
        self.do(self.agent, c, 'REPLAN', reason='일정 변경')
        self.do(self.agent, c, 'REQUEST_APPROVAL', cab_review='N', planned_start=iso(5), planned_end=iso(8))
        self.assertEqual(set(self.parts(c).values()), {'MANAGER'})
        self.vote(self.boss, c, 'REJECT', reason='CAB 심의 필요')
        self.assertEqual(c.status, 'ASSESSMENT')
        self.assertEqual(self.radio(c), 'N')
        self.do(self.agent, c, 'REQUEST_APPROVAL', cab_review='Y', planned_start=iso(5), planned_end=iso(8))
        self.assertIn('CAB', self.parts(c).values())

    def radio(self, c):
        """The preselected answer of the [계획완료] dialog."""
        import re
        self.client.force_login(self.agent.user)
        page = self.client.get(f'/work/changes/{c.id}').content.decode()
        found = re.findall(r'<input type="radio" name="cab_review"[^>]*value="(\w)"([^>]*)>', page)
        self.assertEqual([v for v, _ in found], ['Y', 'N'])
        self.assertTrue(all('required' in rest for _, rest in found))
        return next(v for v, rest in found if 'checked' in rest)

    def test_the_grade_suggests_the_answer_and_both_may_be_chosen(self):
        for level, grade, answer in ((3, 1, 'Y'), (2, 2, 'Y'), (1, 3, 'N')):
            c = self.received(impact=level, likelihood=level)
            self.assertEqual(self.radio(c), answer)
            self.assertContains(self.client.get(f'/work/changes/{c.id}'), f'변경 등급은 {grade}등급')
            self.do(self.manager, c, 'REQUEST_APPROVAL', cab_review='N' if answer == 'Y' else 'Y', planned_start=iso(-1), planned_end=iso(3), override_reason='같은 시간 작업 확인')
            self.assertEqual('CAB' in self.parts(c).values(), answer == 'N')

    def test_another_grade_suggests_its_own_answer(self):
        c = self.asked(impact=1, likelihood=1)
        self.vote(self.boss, c, 'REJECT', reason='영향 재평가')
        self.assertEqual(self.radio(c), 'N')
        self.patch(self.agent, c, dict(impact=3, likelihood=3, expected_version=c.row_version))
        self.assertEqual(self.radio(c), 'Y')

    def test_switched_off_the_cab_never_votes(self):
        self.use('CHANGE', **{**standard_process.SETTINGS['CHANGE'], 'APPROVAL': {'approval_line': 'RISK', 'cab_review': 'OFF', 'self_approval': 'BOTH'}})
        when = dict(planned_start=iso(-1), planned_end=iso(3))
        c = self.received(impact=3, likelihood=3)
        self.do(self.agent, c, 'REQUEST_APPROVAL', 422, 'INVALID_FIELD', cab_review='Y', **when)
        self.do(self.agent, c, 'REQUEST_APPROVAL', **when)
        self.assertEqual(set(self.parts(c).values()), {'MANAGER'})
        self.assertIsNone(c.cab_review)

    def test_the_cab_joins_the_approvers_named_by_hand(self):
        self.use('CHANGE', **{**standard_process.SETTINGS['CHANGE'], 'APPROVAL': {'approval_line': 'NAMED', 'cab_review': 'ASK'}})
        when = dict(planned_start=iso(-1), planned_end=iso(3), approver_ids=[str(self.boss.id)])
        c = self.received(impact=2, likelihood=2)
        self.do(self.agent, c, 'REQUEST_APPROVAL', cab_review='Y', **when)
        self.assertEqual(self.parts(c), {self.boss.id: 'APPROVER', **{x.id: 'CAB' for x in self.cab}})
        self.vote(self.boss, c); self.vote(self.cab[0], c)
        self.assertEqual(c.status, 'APPROVAL')
        self.vote(self.cab[1], c)
        self.assertEqual(c.status, 'SCHEDULED')
        c = self.received(impact=2, likelihood=2)
        self.do(self.manager, c, 'REQUEST_APPROVAL', cab_review='N', override_reason='같은 시간 작업 확인', **when)
        self.assertEqual(self.parts(c), {self.boss.id: 'APPROVER'})

    def test_the_assignee_neither_approves_nor_reviews(self):
        c = self.change(impact=2, likelihood=2)
        self.do(self.manager, c, 'SUBMIT', type='NORMAL', group_id=str(self.group.id), assignee_id=str(self.manager.id))
        self.patch(self.manager, c, dict(PLAN, impact=2, likelihood=2, expected_version=c.row_version))
        self.do(self.manager, c, 'REQUEST_APPROVAL', cab_review='Y', planned_start=iso(-1), planned_end=iso(3))
        self.assertNotIn(self.manager.id, self.parts(c))
        self.vote(self.boss, c); self.vote(self.cab[0], c); self.vote(self.cab[1], c)
        self.do(self.manager, c, 'COMPLETE', outcome='SUCCESSFUL', backout_performed=True, expected=422, code='INVALID_OUTCOME')
        self.do(self.manager, c, 'COMPLETE', outcome='SUCCESSFUL')
        self.assertEqual(self.do(self.manager, c, 'CLOSE', expected=409)['error']['code'], 'INVALID_TRANSITION')
        self.do(self.boss, c, 'CLOSE', review_notes='적합')
        self.assertEqual(c.status, 'CLOSED')


class PostApprovalTests(ChangeBase):
    def setUp(self):
        self.apply()
        department = Department.objects.create(organization=self.org, name='영업부', code='SALES')
        desk = Group.objects.create(organization=self.org, name='영업 결재', code='SALES_APPROVE')
        GroupDepartment.objects.create(organization=self.org, group=desk, department=department)
        Membership.objects.create(organization=self.org, person=self.cab[2], group=desk, manager=True)
        self.other_agent.department = department; self.other_agent.save()

    def test_work_first_then_two_approvals(self):
        c = self.emergency()
        self.assertEqual(c.status, 'SCHEDULED')
        self.do(self.agent, c, 'COMPLETE', outcome='SUCCESSFUL')
        first = c.first_completed_at
        self.assertEqual(c.status, 'POST_APPROVAL'); self.assertTrue(c.post_due_at)
        self.assertEqual(set(self.parts(c).values()), {'OPERATION'})
        self.assertNotIn(self.agent.id, self.parts(c))
        self.vote(self.agent, c, expected=403)
        self.vote(self.manager, c, 'REJECT', reason='기록 보완')
        self.assertEqual(c.status, 'IMPLEMENTING')
        self.do(self.agent, c, 'COMPLETE', outcome='SUCCESSFUL')
        self.assertEqual(c.first_completed_at, first)
        self.vote(self.manager, c)
        self.assertEqual(c.status, 'POST_APPROVAL')
        self.assertEqual(self.parts(c)[self.cab[2].id], 'FINAL')
        self.client.force_login(self.cab[2].user)
        self.assertContains(self.client.get(f'/work/changes/{c.id}'), '사후 결재')
        self.vote(self.cab[2], c)
        self.assertEqual(c.status, 'REVIEW')
        self.do(self.boss, c, 'CLOSE', 422)
        self.do(self.boss, c, 'CLOSE', review_notes='적합')
        self.assertEqual(c.status, 'CLOSED')

    def test_overdue_and_repeated_returns_reach_the_change_managers(self):
        c = self.emergency()
        for _ in range(2):
            self.do(self.agent, c, 'COMPLETE', outcome='SUCCESSFUL')
            self.vote(self.manager, c, 'REJECT', reason='보완')
        self.assertIn(self.boss.id, self.heard('사후 결재 반복 반려'))
        self.do(self.agent, c, 'COMPLETE', outcome='SUCCESSFUL')
        self.assertEqual(rules.overdue(), 0)
        later = c.post_due_at + timedelta(minutes=1)
        self.assertEqual((rules.overdue(later), rules.overdue(later)), (1, 0))
        self.assertIn(self.boss.id, self.heard('사후 결재 기한 초과'))

    def test_a_failed_change_becomes_an_incident(self):
        c = self.asked(impact=1, likelihood=1); self.vote(self.boss, c)
        self.do(self.agent, c, 'COMPLETE', outcome='FAILED', outcome_notes='기동 실패', backout_performed=True)
        self.client.force_login(self.agent.user)
        page = self.client.get(f'/work/changes/{c.id}')
        self.assertContains(page, '장애 등록')
        out = self.ok(self.post(self.agent, f'/api/v1/itsm/changes/{c.id}/transfer', dict(to='INCIDENT', expected_version=c.row_version, reason='메일 중단')), 201)
        t = Ticket.objects.get(id=out['transfer']['target']['id'])
        self.assertIn('기동 실패', t.description)

    def test_business_days(self):
        friday = timezone.make_aware(timezone.datetime(2026, 12, 25, 10, 0))
        self.assertEqual(rules.business_day_end(self.org, friday, 3).strftime('%Y-%m-%d %H:%M'), '2026-12-30 18:00')


class CalendarTests(ChangeBase):
    def test_freeze_needs_the_reason_of_a_change_manager(self):
        self.apply()
        ChangeFreeze.objects.create(organization=self.org, name='연말 마감', starts_at=timezone.now(), ends_at=timezone.now() + timedelta(days=2), reason='결산', updated_by=self.manager)
        c = self.received(impact=1, likelihood=1)
        when = dict(planned_start=iso(1), planned_end=iso(3), cab_review='N')
        self.do(self.agent, c, 'REQUEST_APPROVAL', 409, 'CHANGE_FREEZE', **when)
        self.do(self.agent, c, 'REQUEST_APPROVAL', 403, override_reason='급함', **when)
        self.do(self.manager, c, 'REQUEST_APPROVAL', override_reason='법정 기한', **when)
        self.assertEqual(c.freeze_override['reason'], '법정 기한')
        self.vote(self.boss, c)
        self.assertEqual(c.status, 'SCHEDULED')

    def test_month_and_week(self):
        now = timezone.now()
        def put(number, hours, **data):
            c = ChangeRequest.objects.create(organization=self.org, number=number, title=number, description='x', requested_by=self.agent, group=self.group, status='SCHEDULED',
                                             planned_start=now + timedelta(hours=hours), planned_end=now + timedelta(hours=hours + 2), **data)
            ChangeCI.objects.create(organization=self.org, change=c, ci=self.server)
            return c
        put('CHG-A', 0); put('CHG-B', 1); put('CHG-C', 5)
        ChangeFreeze.objects.create(organization=self.org, name='연말 마감', starts_at=now, ends_at=now + timedelta(days=1), reason='결산', updated_by=self.manager)
        for view in ('month', 'week'):
            page = self.ok_page(self.agent, f'/work/changes/calendar?view={view}')
            self.assertContains(page, 'CHG-A'); self.assertContains(page, '동결 · 연말 마감'); self.assertContains(page, '겹침 CHG-B')
            self.assertNotContains(page, '겹침 CHG-C')
        self.assertNotContains(self.ok_page(self.agent, '/work/changes/calendar?date=2025-01-15'), 'CHG-A')
        self.ok_page(self.agent, '/work/changes/calendar?date=wrong')
        self.client.force_login(self.employee.user)
        self.assertEqual(self.client.get('/work/changes/calendar').status_code, 403)

    def ok_page(self, actor, url):
        self.client.force_login(actor.user)
        page = self.client.get(url)
        self.assertEqual(page.status_code, 200)
        return page


class WorkflowSettingTests(ChangeBase):
    def test_the_settings_are_offered_by_the_designer(self):
        rows = {st: {x['key'] for x in found} for st, found in sa.designer('CHANGE')['settings'].items()}
        self.assertLessEqual({'type_at', 'allowed_list'}, rows['DRAFT'])
        self.assertLessEqual({'approval_line', 'cab_review', 'self_approval'}, rows['APPROVAL'])
        self.assertLessEqual({'post_approval', 'post_days'}, rows['POST_APPROVAL'])


class GuardTests(ChangeBase):
    def test_a_workflow_step_stays_on_its_snapshot(self):
        """SQLite rebuilds a table when a check changes; the triggers have to come back."""
        from django.db import connection
        with connection.cursor() as cursor:
            cursor.execute("select count(*) from sqlite_master where type='trigger' and name='desk_processtask_pinned'" if connection.vendor == 'sqlite'
                           else "select count(*) from pg_trigger where tgname='desk_processtask_pinned'")
            self.assertEqual(cursor.fetchone()[0], 1)
