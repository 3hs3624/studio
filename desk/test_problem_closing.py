"""The closing stage of a problem, accepted risks, deadlines and known errors of the process standard (ADR-074)."""
from datetime import timedelta
from unittest.mock import patch

from django.test import override_settings
from django.utils import timezone

from . import change_control as cc, knowledge_rules as kr, problem_rules as prb
from .models import AuditEvent, ChangeHistory, CommonCodeGroup, KnowledgeArticle, ObjectAttribute, Problem, RoleGrant
from .objects import store
from .test_common_procedures import CommonCase


@override_settings(SECURE_SSL_REDIRECT=False)
class ProblemClosingTests(CommonCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        for person, role in ((cls.manager, 'CHANGE_MANAGER'), (cls.admin, 'CHANGE_MANAGER')): RoleGrant.objects.create(organization=cls.org, person=person, role=role)

    def act(self, person, pr, action, expected=200, **data):
        pr.refresh_from_db()
        out = self.post(person, f'/api/v1/problems/{pr.id}/actions', expected, action=action, expected_version=pr.row_version, **data)
        pr.refresh_from_db()
        return out

    def problem(self, *incidents, until='KNOWN_ERROR'):
        made = self.post(self.manager, '/api/v1/problems', 201, title='메일 서버 재시작 반복', description='매주 재시작', group_id=str(self.group.id), assignee_id=str(self.agent.id), incident_ids=[str(t.id) for t in incidents])
        pr = Problem.objects.get(id=made['id'])
        self.act(self.manager, pr, 'START')
        if until == 'KNOWN_ERROR': self.act(self.agent, pr, 'KNOWN_ERROR', root_cause='메모리 누수', workaround='재시작')
        return pr

    def confirming(self, recur='OPTIONAL'):
        """As if the workflow of this organization had these settings on its last two stages."""
        from .stage_actions import SETTINGS
        for status, given in (('CLOSED', {'close_confirm': 'ON'}), ('RESOLVED', {'recur_incident': recur})):
            changed = patch.dict(SETTINGS['PROBLEM'][status], given)
            changed.start()
            self.addCleanup(changed.stop)

    def test_the_manager_settles_how_it_ended(self):
        self.confirming()
        t = self.working()
        self.command(self.manager, t, 'assign', group_id=str(self.group.id), assignee_id=str(self.peer.id), reason='담당 변경')
        pr = self.problem(t)
        self.act(self.agent, pr, 'RESOLVE', resolution='패치 적용')
        self.assertEqual((pr.status, self.told(self.admin, '해결 구분 확인'), self.told(self.peer, '문제 종료')), ('CLOSING', 1, 0))
        self.act(self.agent, pr, 'CONFIRM', 'INVALID_TRANSITION')
        page = self.get(self.manager, f'/work/problems/{pr.id}')
        for text in ('종료 확인', '다시 분석', '확인 중'): self.assertContains(page, text)
        self.assertContains(self.get(self.manager, '/work/problems?status=CLOSING'), pr.title)
        self.act(self.manager, pr, 'REANALYSE', 'INVALID_FIELD')
        self.act(self.manager, pr, 'REANALYSE', reason='원인이 다릅니다')
        self.assertEqual((pr.status, pr.resolution_kind), ('ANALYSIS', ''))
        self.act(self.agent, pr, 'KNOWN_ERROR', root_cause='설정', workaround='재시작')
        self.act(self.agent, pr, 'RESOLVE', resolution='설정 수정')
        self.act(self.manager, pr, 'CONFIRM')
        self.assertEqual((pr.status, pr.resolution_kind), ('CLOSED', 'PERMANENT'))
        self.assertEqual(self.told(self.peer, '문제 종료') + self.told(self.peer, '연결된 문제 종료'), 1)
        self.assertContains(self.get(self.manager, f'/work/problems/{pr.id}'), '완료 · manager')

    def test_without_the_policy_a_problem_ends_as_before(self):
        pr = self.problem()
        self.act(self.agent, pr, 'ACCEPT_RISK', 'INVALID_TRANSITION', reason='x')
        self.act(self.agent, pr, 'RESOLVE', resolution='패치', resolution_kind='RISK_ACCEPTED')
        self.assertEqual(pr.status, 'CLOSED')

    def test_an_unknown_cause_waits_for_the_manager(self):
        self.confirming()
        pr = self.problem(until='ANALYSIS')
        self.act(self.agent, pr, 'GIVE_UP', reason='로그가 남지 않음')
        self.assertEqual((pr.status, pr.resolution_kind), ('CLOSING', 'UNKNOWN'))
        self.act(self.manager, pr, 'CONFIRM')
        self.assertEqual(pr.status, 'CLOSED')

    def test_observation_ends_in_the_closing_stage(self):
        self.confirming(recur='REQUIRED')
        self.policy('problem.observe', observe_days=14)
        pr = self.problem()
        self.act(self.agent, pr, 'RESOLVE', resolution='패치')
        self.assertEqual(pr.status, 'RESOLVED')
        with self.ahead(days=13, hours=2): self.assertEqual((prb.deadlines(), prb.deadlines()), (1, 0))
        self.assertEqual(self.told(self.agent, '재발 관찰 종료 예고'), 1)
        self.act(self.agent, pr, 'RECUR', 'INCIDENT_REQUIRED', reason='또 멈춤')
        self.act(self.agent, pr, 'RECUR', 'INCIDENT_NOT_FOUND', reason='또 멈춤', incident='INC-0')
        t = self.working()
        self.act(self.agent, pr, 'RECUR', reason='또 멈춤', incident=t.number)
        self.assertEqual(pr.status, 'ANALYSIS')
        self.assertTrue(pr.incident_links.filter(ticket=t).exists())
        self.assertIn(t.number, ChangeHistory.objects.filter(object_id=pr.id).order_by('-created_at').first().reason)
        self.act(self.agent, pr, 'KNOWN_ERROR', root_cause='원인', workaround='우회')
        self.act(self.agent, pr, 'RESOLVE', resolution='패치 2')
        with self.ahead(days=15): self.assertEqual(prb.close_observed(), 1)
        pr.refresh_from_db()
        self.assertEqual((pr.status, self.told(self.admin, '해결 구분 확인')), ('CLOSING', 1))

    def test_an_accepted_risk_is_reviewed_again(self):
        self.confirming()
        self.policy('problem.risk', use='ON', months=6)
        pr = self.problem()
        self.assertContains(self.get(self.agent, f'/work/problems/{pr.id}'), '위험 수용')
        self.act(self.agent, pr, 'RESOLVE', 'USE_RISK_BUTTON', resolution='x', resolution_kind='RISK_ACCEPTED')
        self.act(self.agent, pr, 'ACCEPT_RISK', 'INVALID_DATE', reason='단종 예정', review_on='2020-01-01')
        self.act(self.agent, pr, 'ACCEPT_RISK', reason='단종 예정')
        due = kr.months_after(timezone.localtime(), 6).date()
        self.assertEqual((pr.status, pr.resolution_kind, pr.review_on), ('CLOSING', 'RISK_ACCEPTED', due))
        self.act(self.manager, pr, 'CONFIRM')
        self.assertEqual(prb.deadlines(), 0)
        with self.ahead(days=190): self.assertEqual((prb.deadlines(), prb.deadlines()), (1, 0))
        self.assertEqual(self.told(self.manager, '위험 수용 재검토'), 1)
        self.command(self.agent, pr, 'risk', 'INVALID_STATE', kind='problems', reason='x')
        self.command(self.manager, pr, 'risk', kind='problems', reason='유지', review_on=(due + timedelta(days=30)).isoformat())
        self.assertEqual(pr.review_on, due + timedelta(days=30))
        self.command(self.manager, pr, 'risk', kind='problems', reason='장비 교체 완료')
        self.assertIsNone(pr.review_on)
        self.assertEqual(AuditEvent.objects.filter(action='PROBLEM_RISK_REVIEWED').count(), 2)

    def test_the_target_date_draws_near(self):
        self.policy('problem.due', days=3)
        ObjectAttribute.objects.create(organization=self.org, object_key='PROBLEM', key='target_date', label='목표일', type='date', active=True, updated_by=self.admin)
        pr = self.problem()
        day = timezone.localtime().date() + timedelta(days=30)
        store(self.agent, 'PROBLEM', pr, {'target_date': day.isoformat()})
        self.assertEqual(prb.deadlines(), 0)
        with self.ahead(days=28): self.assertEqual((prb.deadlines(), prb.deadlines()), (1, 0))
        self.assertEqual(self.told(self.agent, '문제 목표일'), 1)

    def test_a_known_error_is_checked_after_it_went_out(self):
        self.policy('knowledge.known_error', mode='DIRECT', days=3)
        with patch('desk.problem_rules.setting', side_effect=lambda source, key, name, default=None: 'ASK' if name == 'known_error' else default):
            pr = self.problem(until='ANALYSIS')
            self.act(self.agent, pr, 'KNOWN_ERROR', root_cause='메모리', workaround='재시작', known_error='Y')
        a = KnowledgeArticle.objects.get(source_id=pr.id)
        self.assertEqual((a.status, self.told(self.manager, '알려진 오류 확인'), kr.known_error_checks()), ('PUBLISHED', 1, 0))
        with self.ahead(days=6): self.assertEqual((kr.known_error_checks(), kr.known_error_checks()), (1, 0))
        self.post(self.manager, f'/api/v1/knowledge/{a.id}/actions', action='CONFIRM', expected_version=a.row_version)
        a.refresh_from_db()
        self.assertFalse(kr.unchecked(a))

    def test_a_known_error_may_need_a_review_first(self):
        self.policy('knowledge.known_error', mode='REVIEW', days=0)
        with patch('desk.problem_rules.setting', side_effect=lambda source, key, name, default=None: 'ASK' if name == 'known_error' else default):
            pr = self.problem(until='ANALYSIS')
            self.act(self.agent, pr, 'KNOWN_ERROR', root_cause='메모리', workaround='재시작', known_error='Y')
        a = KnowledgeArticle.objects.get(source_id=pr.id)
        self.assertEqual((a.status, self.told(self.manager, '지식 검토 요청')), ('REVIEW', 1))
        self.post(self.manager, f'/api/v1/knowledge/{a.id}/actions', action='APPROVE', expected_version=a.row_version)
        a.refresh_from_db()
        self.assertEqual(a.status, 'PUBLISHED')
        self.assertIsNotNone(cc.get_problem(self.manager, pr.id))
