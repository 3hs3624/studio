import json
import uuid
from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.db import IntegrityError, transaction
from django.test import TestCase, override_settings
from django.utils import timezone

from .models import (AuditEvent, ChangeApproval, ChangeHistory, ChangeRequest, ConfigurationItem, Membership, Person,
                     Problem, RoleGrant)
from .tests import Fixtures


def iso(delta_hours):
    return (timezone.now() + timedelta(hours=delta_hours)).isoformat()


@override_settings(SECURE_SSL_REDIRECT=False)
class ChangeControlTests(Fixtures, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.build_fixtures()
        user = get_user_model().objects.create_user(username='cab', password='test-only-password')
        cls.cab = Person.objects.create(user=user, organization=cls.org, display_name='cab')
        RoleGrant.objects.create(organization=cls.org, person=cls.cab, role='CHANGE_MANAGER')
        cls.ci2 = ConfigurationItem.objects.create(organization=cls.org, ci_no='C2', name='Mail', type='SERVER')

    # helpers
    def call(self, person, path, data=None, expected=200, method='post'):
        self.client.force_login(person.user)
        if method == 'get':
            response = self.client.get(path)
        else:
            response = self.client.post(path, data=json.dumps(data or {}), content_type='application/json',
                                        HTTP_IDEMPOTENCY_KEY=uuid.uuid4().hex)
        self.assertEqual(response.status_code, expected, response.content.decode())
        return response.json()

    def incident(self):
        t = self.call(self.employee, '/api/v1/incidents', {'title': '메일 장애', 'description': 'x', 'impact': 2, 'urgency': 2}, 201)
        t = self.call(self.manager, f'/api/v1/incidents/{t["id"]}/assign', {'group_id': str(self.group.id), 'assignee_id': str(self.agent.id), 'expected_version': t['version']})
        return t

    def new_change(self, person=None, **extra):
        data = {'title': '메일 서버 패치', 'description': '보안 패치 적용', 'group_id': str(self.group.id), 'ci_ids': [str(self.ci.id)],
                'implementation_plan': '패치 적용', 'backout_plan': '스냅샷 복구', 'test_plan': '메일 송수신 확인', **extra}
        return self.call(person or self.agent, '/api/v1/changes', data, 201)

    def act(self, person, c, action, expected=200, **extra):
        return self.call(person, f'/api/v1/changes/{c["id"]}/actions', {'action': action, 'expected_version': c['version'], **extra}, expected)

    def decide(self, person, c, decision='APPROVE', expected=200, **extra):
        return self.call(person, f'/api/v1/changes/{c["id"]}/decision', {'decision': decision, 'expected_version': c['version'], **extra}, expected)

    def approved(self, **extra):
        c = self.act(self.agent, self.new_change(**extra), 'SUBMIT')
        c = self.act(self.manager, c, 'REQUEST_APPROVAL', approver_ids=[str(self.cab.id)], planned_start=iso(-1), planned_end=iso(3))
        return self.decide(self.cab, c)

    # problems
    def test_problem_lifecycle_known_error_and_change_gate(self):
        t = self.incident()
        pr = self.call(self.agent, '/api/v1/problems', {'title': '메일 반복 장애', 'description': '주 2회 발생', 'group_id': str(self.group.id),
                                                        'priority': 2, 'incident_ids': [t['id']]}, 201)
        self.assertEqual(pr['status'], 'NEW'); self.assertEqual(len(pr['incidents']), 1)
        self.call(self.agent, f'/api/v1/problems/{pr["id"]}/actions', {'action': 'RESOLVE', 'resolution': 'x', 'expected_version': pr['version']}, 409)  # stage by stage
        pr = self.call(self.agent, f'/api/v1/problems/{pr["id"]}/actions', {'action': 'START', 'expected_version': pr['version']})
        self.call(self.agent, f'/api/v1/problems/{pr["id"]}/actions', {'action': 'KNOWN_ERROR', 'root_cause': '', 'workaround': 'x', 'expected_version': pr['version']}, 422)
        pr = self.call(self.agent, f'/api/v1/problems/{pr["id"]}/actions', {'action': 'KNOWN_ERROR', 'root_cause': '큐 누수', 'workaround': '재시작', 'expected_version': pr['version']})
        self.assertEqual(pr['status'], 'KNOWN_ERROR')
        c = self.new_change(problem_id=pr['id'])
        pr = self.call(self.agent, f'/api/v1/problems/{pr["id"]}', method='get')
        response = self.call(self.agent, f'/api/v1/problems/{pr["id"]}/actions', {'action': 'RESOLVE', 'resolution': '패치', 'expected_version': pr['version']}, 409)
        self.assertEqual(response['error']['code'], 'CHANGE_NOT_COMPLETED')
        c = self.approved_from(c)
        c = self.call(self.manager, f'/api/v1/changes/{c["id"]}/assign', {'assignee_id': str(self.agent.id), 'expected_version': c['version']})
        c = self.act(self.agent, c, 'COMPLETE', outcome='SUCCESSFUL')
        c = self.act(self.manager, c, 'CLOSE')
        pr = self.call(self.agent, f'/api/v1/problems/{pr["id"]}/actions', {'action': 'RESOLVE', 'resolution': '패치', 'expected_version': pr['version']})
        self.assertEqual(pr['status'], 'CLOSED')
        self.assertEqual(list(ChangeHistory.objects.filter(object_key='PROBLEM').order_by('created_at').values_list('to_status', flat=True)),
                         ['NEW', 'ANALYSIS', 'KNOWN_ERROR', 'CLOSED'])

    def approved_from(self, c):
        c = self.act(self.agent, c, 'SUBMIT')
        c = self.act(self.manager, c, 'REQUEST_APPROVAL', approver_ids=[str(self.cab.id)], planned_start=iso(-1), planned_end=iso(3))
        return self.decide(self.cab, c)

    def test_known_error_requires_fields_at_database_level(self):
        pr = Problem.objects.create(organization=self.org, number='PRB-X', title='x', description='x', group=self.group, created_by=self.agent)
        pr.status = 'KNOWN_ERROR'
        with self.assertRaises(IntegrityError), transaction.atomic():
            pr.save()

    def test_employee_cannot_see_problems_or_changes(self):
        self.call(self.employee, '/api/v1/problems', {'title': 'x', 'description': 'x', 'group_id': str(self.group.id)}, 403)
        c = self.new_change()
        self.call(self.employee, f'/api/v1/changes/{c["id"]}', method='get', expected=404)
        self.assertEqual(self.client.get('/work/changes').status_code, 403)

    # changes
    def test_normal_change_full_lifecycle_with_cab_approval(self):
        c = self.new_change()
        self.assertEqual((c['status'], c['risk']), ('DRAFT', 'MEDIUM'))
        c = self.act(self.agent, c, 'SUBMIT')
        self.assertEqual(c['assignee']['id'], str(self.agent.id))  # [접수] settles who handles the change
        bad = self.act(self.manager, c, 'REQUEST_APPROVAL', 422, approver_ids=[str(self.agent.id)], planned_start=iso(1), planned_end=iso(2))
        self.assertEqual(bad['error']['code'], 'INVALID_APPROVERS')
        c = self.act(self.manager, c, 'REQUEST_APPROVAL', approver_ids=[str(self.cab.id), str(self.manager.id)], planned_start=iso(-1), planned_end=iso(3))
        self.assertEqual(c['status'], 'APPROVAL')
        self.decide(self.agent, c, expected=403)
        c = self.decide(self.cab, c)
        self.assertEqual(c['status'], 'APPROVAL')
        c = self.decide(self.manager, c)
        self.assertEqual(c['status'], 'SCHEDULED')
        self.act(self.agent, c, 'COMPLETE', 422, outcome='FAILED')
        c = self.act(self.agent, c, 'COMPLETE', outcome='FAILED', backout_performed=True, outcome_notes='메일 큐 오류로 복구')
        self.assertEqual(c['status'], 'REVIEW')
        self.act(self.manager, c, 'CLOSE', 422)
        c = self.act(self.manager, c, 'CLOSE', review_notes='재시도 전 큐 점검 절차 추가')
        self.assertEqual(c['status'], 'CLOSED')
        self.assertTrue(AuditEvent.objects.filter(action='CHANGE_APPROVAL_DECIDED').count() == 2)

    def test_submit_requires_plans_and_reject_goes_back_to_planning(self):
        c = self.new_change(test_plan='')
        c = self.act(self.agent, c, 'SUBMIT')
        window = dict(approver_ids=[str(self.cab.id)], planned_start=iso(1), planned_end=iso(2))
        response = self.act(self.agent, c, 'REQUEST_APPROVAL', 422, **window)
        self.assertEqual(response['error']['code'], 'PLAN_REQUIRED')
        c = self.act(self.agent, c, 'REQUEST_APPROVAL', test_plan='확인', **window)  # the plan can be written in the dialog
        self.assertEqual(c['test_plan'], '확인')
        self.decide(self.cab, c, 'REJECT', 422)
        c = self.decide(self.cab, c, 'REJECT', reason='영향 분석 부족')
        self.assertEqual((c['status'], c['mark'], c['returned']['reason']), ('ASSESSMENT', '반려됨', '영향 분석 부족'))

    def test_high_risk_needs_two_approvers_and_many_cis_raise_risk(self):
        c = self.new_change(impact=3, likelihood=2)
        self.assertEqual(c['risk'], 'HIGH')
        c = self.act(self.agent, c, 'SUBMIT')
        response = self.act(self.manager, c, 'REQUEST_APPROVAL', 422, approver_ids=[str(self.cab.id)], planned_start=iso(1), planned_end=iso(2))
        self.assertIn('2명', response['error']['message'])
        cis = [ConfigurationItem.objects.create(organization=self.org, ci_no=f'R{i}', name=f'r{i}', type='SERVER') for i in range(5)]
        low = self.new_change(impact=1, likelihood=1, ci_ids=[str(x.id) for x in cis])
        self.assertEqual(low['risk'], 'MEDIUM')

    def test_freeze_window_blocks_normal_but_not_emergency(self):
        freeze = self.call(self.manager, '/api/v1/change-freezes', {'name': '연말 동결', 'starts_at': iso(0), 'ends_at': iso(48), 'reason': '결산',
                                                                   'expected_version': 0}, 201)
        self.call(self.agent, '/api/v1/change-freezes', {'name': 'x', 'starts_at': iso(0), 'ends_at': iso(1), 'reason': 'x', 'expected_version': 0}, 403)
        c = self.act(self.agent, self.new_change(), 'SUBMIT')
        response = self.act(self.manager, c, 'REQUEST_APPROVAL', 409, approver_ids=[str(self.cab.id)], planned_start=iso(2), planned_end=iso(4))
        self.assertEqual(response['error']['code'], 'CHANGE_FREEZE')
        e = self.act(self.agent, self.new_change(type='EMERGENCY'), 'SUBMIT')
        e = self.act(self.manager, e, 'REQUEST_APPROVAL', approver_ids=[str(self.cab.id)], planned_start=iso(2), planned_end=iso(4))
        self.assertEqual(self.decide(self.cab, e)['status'], 'SCHEDULED')
        # Deactivated freeze no longer blocks.
        self.call(self.manager, f'/api/v1/change-freezes/{freeze["id"]}', {'name': '연말 동결', 'starts_at': iso(0), 'ends_at': iso(48), 'reason': '해제',
                                                                         'active': False, 'expected_version': freeze['version']})
        self.assertEqual(self.act(self.manager, c, 'REQUEST_APPROVAL', approver_ids=[str(self.cab.id)], planned_start=iso(5), planned_end=iso(6))['status'], 'APPROVAL')

    def test_schedule_conflict_only_warns_when_the_policy_says_so(self):
        from .test_policies import in_force
        first = self.approved()
        in_force(self.org, self.manager, 'change.conflict', mode='WARN')
        std = self.act(self.agent, self.new_change(type='STANDARD'), 'SUBMIT')
        std = self.act(self.agent, std, 'SCHEDULE', planned_start=iso(0), planned_end=iso(1))
        self.assertEqual(std['status'], 'SCHEDULED')
        self.assertIn(first['number'], std['conflict_override'])

    def test_schedule_conflict_on_same_ci_needs_manager_override(self):
        first = self.approved()
        self.assertEqual(first['status'], 'SCHEDULED')
        std = self.act(self.agent, self.new_change(type='STANDARD'), 'SUBMIT')
        response = self.act(self.agent, std, 'SCHEDULE', 409, planned_start=iso(0), planned_end=iso(1))
        self.assertEqual(response['error']['code'], 'SCHEDULE_CONFLICT')
        self.assertIn(first['number'], response['error']['message'])
        self.act(self.agent, std, 'SCHEDULE', 403, planned_start=iso(0), planned_end=iso(1), override_reason='야간 병행 가능')
        std = self.act(self.manager, std, 'SCHEDULE', planned_start=iso(0), planned_end=iso(1), override_reason='야간 병행 가능')
        self.assertEqual(std['status'], 'SCHEDULED')
        self.assertIn(first['number'], std['conflict_override'])
        other = self.act(self.agent, self.new_change(type='STANDARD', ci_ids=[str(self.ci2.id)]), 'SUBMIT')
        self.assertEqual(self.act(self.agent, other, 'SCHEDULE', planned_start=iso(0), planned_end=iso(1))['status'], 'SCHEDULED')

    def test_start_before_window_is_refused_and_past_window_rejected(self):
        c = self.act(self.agent, self.new_change(type='STANDARD', assignee_id=str(self.agent.id)), 'SUBMIT')
        self.act(self.agent, c, 'SCHEDULE', 422, planned_start=iso(-5), planned_end=iso(-1))
        c = self.act(self.agent, c, 'SCHEDULE', planned_start=iso(5), planned_end=iso(6))
        response = self.act(self.agent, c, 'COMPLETE', 409, outcome='SUCCESSFUL')
        self.assertIn('전입니다', c['complete_blocked'])
        self.assertEqual(response['error']['code'], 'WINDOW_NOT_OPEN')

    def test_reschedule_requires_new_approval_round(self):
        c = self.approved()
        c = self.act(self.manager, c, 'RESCHEDULE', reason='장비 입고 지연', planned_start=iso(24), planned_end=iso(26))
        self.assertEqual((c['status'], c['approval_round']), ('APPROVAL', 2))
        self.assertEqual(ChangeApproval.objects.filter(change_id=c['id'], round=2, decision='PENDING').count(), 1)
        self.assertEqual(self.decide(self.cab, c)['status'], 'SCHEDULED')

    def test_freeze_during_approval_can_be_rescheduled_and_revoked_approver_cannot_decide(self):
        c = self.act(self.agent, self.new_change(), 'SUBMIT')
        c = self.act(self.manager, c, 'REQUEST_APPROVAL', approver_ids=[str(self.cab.id)], planned_start=iso(2), planned_end=iso(4))
        self.call(self.manager, '/api/v1/change-freezes', {'name': '긴급 동결', 'starts_at': iso(0), 'ends_at': iso(8), 'reason': '장애 대응', 'expected_version': 0}, 201)
        self.assertEqual(self.decide(self.cab, c, expected=409)['error']['code'], 'CHANGE_FREEZE')
        self.assertIn('RESCHEDULE', c['allowed_actions'])
        c = self.act(self.manager, c, 'RESCHEDULE', reason='동결 이후로 이동', planned_start=iso(10), planned_end=iso(12))
        self.assertEqual((c['status'], c['approval_round']), ('APPROVAL', 2))
        self.assertEqual(ChangeApproval.objects.filter(change_id=c['id'], round=1, decision='PENDING').count(), 0)
        # Losing change.manage revokes the pending approval authority.
        RoleGrant.objects.filter(person=self.cab).delete()
        RoleGrant.objects.create(organization=self.org, person=self.cab, role='AGENT')
        self.decide(self.cab, c, expected=403)

    def test_problem_detail_hides_incidents_the_reader_cannot_see(self):
        t = self.incident()
        pr = self.call(self.agent, '/api/v1/problems', {'title': '반복 메일 장애', 'description': 'x', 'group_id': str(self.group.id), 'incident_ids': [t['id']]}, 201)
        self.assertEqual(len(self.call(self.agent, f'/api/v1/problems/{pr["id"]}', method='get')['incidents']), 1)
        self.assertEqual(self.call(self.other_agent, f'/api/v1/problems/{pr["id"]}', method='get')['incidents'], [])

    def test_cancel_and_version_conflict_and_idempotent_replay(self):
        c = self.new_change()
        self.client.force_login(self.agent.user)
        key = uuid.uuid4().hex
        body = json.dumps({'action': 'CANCEL', 'reason': '중복 요청', 'expected_version': c['version']})
        first = self.client.post(f'/api/v1/changes/{c["id"]}/actions', body, content_type='application/json', HTTP_IDEMPOTENCY_KEY=key)
        again = self.client.post(f'/api/v1/changes/{c["id"]}/actions', body, content_type='application/json', HTTP_IDEMPOTENCY_KEY=key)
        self.assertEqual((first.status_code, again.status_code), (200, 200))
        self.assertEqual(again.json()['status'], 'CANCELLED')
        self.assertEqual(ChangeHistory.objects.filter(object_id=c['id'], to_status='CANCELLED').count(), 1)
        self.act(self.agent, c, 'SUBMIT', 409)

    # releases
    def test_release_gates_deployment_and_close_on_change_states(self):
        self.call(self.agent, '/api/v1/releases', {'name': 'R1'}, 403)
        r = self.call(self.manager, '/api/v1/releases', {'name': '12월 정기 릴리스'}, 201)
        self.call(self.manager, f'/api/v1/releases/{r["id"]}/actions', {'action': 'BUILD', 'expected_version': r['version']}, 409)
        draft = self.new_change(ci_ids=[str(self.ci2.id)])
        ready = self.approved()
        r = self.call(self.manager, f'/api/v1/releases/{r["id"]}/changes', {'change_id': draft['id'], 'expected_version': r['version']})
        r = self.call(self.manager, f'/api/v1/releases/{r["id"]}/changes', {'change_id': ready['id'], 'expected_version': r['version']})
        r = self.call(self.manager, f'/api/v1/releases/{r["id"]}/actions', {'action': 'BUILD', 'expected_version': r['version']})
        response = self.call(self.manager, f'/api/v1/releases/{r["id"]}/actions', {'action': 'DEPLOY', 'expected_version': r['version']}, 409)
        self.assertIn(draft['number'], response['error']['message'])
        r = self.call(self.manager, f'/api/v1/releases/{r["id"]}/changes', {'change_id': draft['id'], 'remove': True, 'expected_version': r['version']})
        r = self.call(self.manager, f'/api/v1/releases/{r["id"]}/actions', {'action': 'DEPLOY', 'expected_version': r['version']})
        self.assertEqual(r['status'], 'DEPLOYMENT')
        self.call(self.manager, f'/api/v1/releases/{r["id"]}/actions', {'action': 'CLOSE', 'expected_version': r['version']}, 409)
        c = self.call(self.manager, f'/api/v1/changes/{ready["id"]}/assign', {'assignee_id': str(self.agent.id), 'expected_version': self.call(self.agent, f'/api/v1/changes/{ready["id"]}', method='get')['version']})
        c = self.act(self.agent, c, 'COMPLETE', outcome='SUCCESSFUL'); self.act(self.manager, c, 'CLOSE')
        r = self.call(self.manager, f'/api/v1/releases/{r["id"]}', method='get')
        self.assertEqual(self.call(self.manager, f'/api/v1/releases/{r["id"]}/actions', {'action': 'CLOSE', 'expected_version': r['version']})['status'], 'CLOSED')

    # no-code integration and pages
    def test_change_is_a_no_code_object_with_status_actions(self):
        from . import objects
        c = ChangeRequest.objects.get(id=self.new_change()['id'])
        self.assertIn('CHANGE', [o['key'] for o in objects.catalogue()])
        from .object_actions import change_status
        change_status(self.agent, 'CHANGE', c, 'SUBMIT', {})
        c.refresh_from_db()
        self.assertEqual(c.status, 'ASSESSMENT')

    def test_pages_render_for_staff(self):
        c = self.new_change()
        pr = self.call(self.agent, '/api/v1/problems', {'title': '문제', 'description': 'x', 'group_id': str(self.group.id)}, 201)
        r = self.call(self.manager, '/api/v1/releases', {'name': 'R'}, 201)
        self.client.force_login(self.manager.user)
        for path in ['/work/problems', f'/work/problems/{pr["id"]}', '/work/changes', f'/work/changes/{c["id"]}', '/work/releases', f'/work/releases/{r["id"]}']:
            response = self.client.get(path)
            self.assertEqual(response.status_code, 200, path)
        self.assertContains(self.client.get('/systems/service'), 'href="/work/changes"')
