"""Values a closed change could not write, releases that are cancelled or tested by somebody else, and cancelled SLA drafts (ADR-082)."""
from unittest.mock import patch

from django.db import DatabaseError

from . import handover, slm
from .models import (AuditEvent, ChangeCIUpdate, ChangeHistory, ChangeRequest, CIRelation, ConfigurationItem, Release, RoleGrant, SlaContract)
from .test_change_steps import StepBase
from .test_incident_problem_standard import Base
from .test_slm_standard import SlmStandardTests

FAILED = '/api/v1/cmdb/failed-updates'


class FailedUpdateTests(StepBase):
    def setUp(self):
        super().setUp()
        RoleGrant.objects.create(organization=self.org, person=self.cab[2], role='CONFIGURATION_MANAGER')
        self.keeper = self.cab[2]

    def closed(self, value='RETIRED', attribute='status', break_=None):
        """A change with two planned values; the one on the server cannot be written when it closes."""
        web = ConfigurationItem.objects.create(organization=self.org, ci_no='C8', name='Web', type='SERVER', portal_visible=True)
        c = self.approved()
        for ci, name, new in ((self.server, attribute, value), (web, 'name', 'Web 2')):
            c.refresh_from_db()
            self.ok(self.post(self.agent, f'/api/v1/changes/{c.id}/ci-updates', dict(ci_id=str(ci.id), attribute=name, value=new, expected_version=c.row_version)))
        self.finish(self.order(self.agent, 'changes', c))
        self.do(self.agent, c, 'COMPLETE', outcome='SUCCESSFUL')
        (break_ or self.depend)()
        self.do(self.boss, c, 'CLOSE', review_notes='정상')
        self.server.refresh_from_db(); web.refresh_from_db()
        return c, web, ChangeCIUpdate.objects.get(change=c, ci=self.server)

    def depend(self):
        self.standard('CI')
        self.service = ConfigurationItem.objects.create(organization=self.org, ci_no='SVC-900', name='주문', type='SERVICE')
        CIRelation.objects.create(organization=self.org, source=self.service, target=self.server, type='DEPENDS_ON', created_by=self.admin)

    def settle(self, actor, u, decision, expected=200, code=None, **data):
        out = self.ok(self.post(actor, FAILED, dict(update_id=str(u.id), decision=decision, **data)), expected)
        if code: self.assertEqual(out['error']['code'], code, out)
        u.refresh_from_db()
        return out

    def test_the_change_closes_and_the_configuration_manager_applies_the_value_again(self):
        c, web, u = self.closed()
        self.assertEqual((c.status, self.server.status, self.server.retired_at, web.name), ('CLOSED', 'ACTIVE', None, 'Web 2'))
        self.assertEqual((u.status, u.applied_at), ('FAILED', None))
        self.assertIn('SVC-900', u.note)
        self.assertEqual((self.told(self.keeper, '구성정보 반영 실패'), self.told(self.agent, '구성정보 반영 실패')), (1, 1))
        self.assertTrue(AuditEvent.objects.filter(entity_id=c.id, action='CHANGE_CI_UPDATE_FAILED').exists())
        for url in (f'/work/changes/{c.id}', f'/cis/{self.server.id}'): self.assertIn('반영하지 못한 구성정보 변경', self.page(self.keeper, url))
        self.assertIn('반영 실패', self.page(self.agent, f'/work/changes/{c.id}'))
        self.assertNotIn('반영하지 못한 구성정보 변경', self.page(self.agent, f'/work/changes/{c.id}'))
        self.assertIn('변경 값 반영 실패', self.page(self.keeper, '/tasks/todo'))
        self.settle(self.agent, u, 'RETRY', 403)
        self.settle(self.keeper, u, 'RETRY', 409, 'CI_IN_USE')
        self.assertEqual(u.status, 'FAILED')
        ConfigurationItem.objects.filter(id=self.service.id).update(status='INACTIVE')
        self.settle(self.keeper, u, 'RETRY')
        self.server.refresh_from_db()
        self.assertEqual((u.status, self.server.status, bool(self.server.retired_at)), ('APPLIED', 'RETIRED', True))
        self.settle(self.keeper, u, 'RETRY', 404)
        c.refresh_from_db()
        self.assertEqual(c.status, 'CLOSED')

    def test_the_configuration_manager_drops_the_value(self):
        c, _, u = self.closed('Mail 2', 'name', lambda: ConfigurationItem.objects.filter(id=self.server.id).update(status='MERGED', merged_into=ConfigurationItem.objects.get(ci_no='C8')))
        self.assertEqual((u.status, u.note), ('FAILED', '다른 구성항목에 병합된 구성항목입니다.'))
        self.settle(self.keeper, u, 'DISCARD', 422)
        self.settle(self.keeper, u, 'DISCARD', reason='병합된 항목')
        self.assertEqual((u.status, '병합된 항목' in u.note), ('DISCARDED', True))
        self.client.force_login(self.keeper.user)
        self.assertEqual(self.client.get(FAILED).json()['items'], [])

    def test_a_database_error_is_kept_as_a_failure(self):
        c = self.approved()
        c.refresh_from_db()
        self.ok(self.post(self.agent, f'/api/v1/changes/{c.id}/ci-updates', dict(ci_id=str(self.server.id), attribute='name', value='Mail 2', expected_version=c.row_version)))
        self.finish(self.order(self.agent, 'changes', c))
        self.do(self.agent, c, 'COMPLETE', outcome='SUCCESSFUL')
        with patch('desk.cmdb._set', side_effect=DatabaseError('disk')): self.do(self.boss, c, 'CLOSE', review_notes='정상')
        self.assertEqual((c.status, ChangeCIUpdate.objects.get(change=c).note), ('CLOSED', '저장 오류'))


class ReleaseTests(StepBase):
    def built(self, **data):
        r = self.release(**data)
        self.step(self.manager, r, 'BUILD'); self.step(self.manager, r, 'BUILT')
        return r

    def test_a_cancelled_release_lets_go_of_its_open_changes(self):
        r = self.release(changes=2)
        done, open_ = ChangeRequest.objects.filter(release=r).order_by('number')
        ChangeRequest.objects.filter(id=done.id).update(status='CLOSED')
        ChangeRequest.objects.filter(id=open_.id).update(assignee=self.agent)
        self.step(self.manager, r, 'CANCEL', reason='일정 취소')
        done.refresh_from_db(); open_.refresh_from_db()
        self.assertEqual((done.release_id, open_.release_id, self.told(self.agent, '릴리스 취소')), (r.id, None, 1))
        reason = ChangeHistory.objects.get(object_id=r.id, to_status='CANCELLED').reason
        self.assertTrue(done.number in reason and open_.number in reason, reason)
        other = self.release(changes=0)
        self.ok(self.post(self.manager, f'/api/v1/releases/{other.id}/changes', dict(change_id=str(open_.id), expected_version=other.row_version)))

    def test_a_change_an_older_cancelled_release_still_holds_can_move(self):
        r, other = self.release(), self.release(changes=0)
        Release.objects.filter(id=r.id).update(status='CANCELLED')
        c = ChangeRequest.objects.get(release=r)
        self.assertIn(c.number, self.page(self.manager, f'/work/releases/{other.id}'))
        self.ok(self.post(self.manager, f'/api/v1/releases/{other.id}/changes', dict(change_id=str(c.id), expected_version=other.row_version)))
        c.refresh_from_db()
        self.assertEqual(c.release_id, other.id)

    def update(self, r, expected=200, **data):
        r.refresh_from_db()
        self.ok(self.post(self.manager, f'/api/v1/releases/{r.id}/update', dict(expected_version=r.row_version, **data)), expected)
        r.refresh_from_db()

    def test_the_named_tester_is_asked_and_records_the_test(self):
        self.package('RELEASE')
        r = self.release()
        self.update(r, 422, tester_id=str(self.employee.id))
        self.update(r, tester_id=str(self.agent.id))
        self.assertEqual(self.told(self.agent, '시험 담당 지정'), 1)
        self.step(self.agent, r, 'BUILD', 409)  # only the test
        self.step(self.manager, r, 'BUILD'); self.step(self.manager, r, 'BUILT')
        self.assertEqual((self.told(self.agent, '시험 요청'), self.told(self.manager, '시험 요청')), (1, 0))
        page = self.page(self.agent, f'/work/releases/{r.id}')
        self.assertTrue('시험완료' in page and '시험 담당 agent' in page)
        self.assertIn(r.number, self.page(self.agent, '/tasks/todo'))
        self.step(self.other_agent, r, 'TESTED', 403, test_result='PASS', test_notes='통과')
        self.step(self.agent, r, 'TESTED', test_result='PASS', test_notes='통과')
        self.assertEqual((r.status, r.test_result), ('DEPLOY_APPROVAL', 'PASS'))
        self.step(self.boss, r, 'REJECT', reason='성능 시험 추가')
        self.assertEqual((r.status, self.told(self.agent, '배포 승인 반려')), ('TESTING', 1))

    def test_without_a_tester_the_owner_tests(self):
        self.package('RELEASE')
        r = self.built()
        self.assertEqual(r.status, 'TESTING')
        self.step(self.agent, r, 'TESTED', 403, test_result='PASS', test_notes='통과')
        self.step(self.manager, r, 'TESTED', test_result='PASS', test_notes='통과')

    def test_the_test_of_a_person_who_leaves_goes_on(self):
        self.package('RELEASE')
        r = self.release()
        self.update(r, tester_id=str(self.agent.id))
        self.assertIn(r, [x for key, q in handover.open_records(self.agent) if key == 'RELEASE' for x in q])
        handover._records(self.admin, self.agent, None, '퇴직', r.id, [])
        r.refresh_from_db()
        self.assertEqual((r.tester_id, r.owner_id, self.told(self.manager, '인계')), (None, self.manager.id, 1))

    def test_the_release_managers_are_asked_to_review_the_deployment(self):
        self.package('RELEASE')
        RoleGrant.objects.create(organization=self.org, person=self.cab[0], role='RELEASE_MANAGER')
        RoleGrant.objects.create(organization=self.org, person=self.manager, role='RELEASE_MANAGER')
        r = self.built(changes=1)
        self.step(self.manager, r, 'TESTED', test_result='PASS', test_notes='통과')
        self.step(self.boss, r, 'APPROVE')
        self.finish(self.order(self.manager, 'releases', r))
        self.step(self.cab[0], r, 'DEPLOYED', outcome='SUCCESSFUL')
        self.assertEqual(r.status, 'DEPLOY_REVIEW')
        self.assertEqual((self.told(self.manager, '배포 검토 요청'), self.told(self.cab[0], '배포 검토 요청')), (1, 0))  # who did it knows
        Release.objects.filter(id=r.id).update(status='DEPLOYMENT', outcome='')
        self.step(self.manager, r, 'DEPLOYED', outcome='SUCCESSFUL')
        self.assertEqual(self.told(self.cab[0], '배포 검토 요청'), 1)


class CancelledDraftTests(Base):
    contract, call, act, standards = SlmStandardTests.contract, SlmStandardTests.call, SlmStandardTests.act, SlmStandardTests.standards

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        slm.ensure(cls.org)

    def renew(self, c, expected=201):
        c.refresh_from_db()
        out = self.ok(self.post(self.manager, f'/api/v1/slm/contracts/{c.id}/renew', dict(starts_on=f'{c.starts_on.year + 1}-01-01', ends_on=f'{c.starts_on.year + 1}-12-31', expected_version=c.row_version)), expected)
        return SlaContract.objects.get(id=out['id']) if expected == 201 else out

    def test_a_draft_is_cancelled_and_its_degree_stays(self):
        c = self.contract()
        self.act(self.manager, c, 'CANCEL', 409, reason='x')
        draft = self.renew(c)
        self.act(self.manager, draft, 'CANCEL', 422)
        self.client.force_login(self.manager.user)
        self.assertIn('작성 취소', self.client.get(f'/slm/contracts/{draft.id}').content.decode())
        self.act(self.manager, draft, 'CANCEL', reason='조건 재협의')
        c.refresh_from_db()
        self.assertEqual((draft.status, c.status, slm.actions(self.manager, draft)), ('CANCELLED', 'ACTIVE', []))
        self.assertEqual(ChangeHistory.objects.get(object_id=draft.id, to_status='CANCELLED').reason, '조건 재협의')
        page = self.client.get(f'/slm/contracts/{draft.id}').content.decode()
        self.assertIn('작성 취소', page)
        again = self.renew(c)
        self.assertEqual((again.degree, again.previous_id), (3, c.id))
        self.renew(c, 409)

    def test_the_code_of_a_cancelled_first_draft_can_be_used_again(self):
        body = dict(code='NEW', name='신규', starts_on='2027-01-01', ends_on='2027-12-31')
        first = SlaContract.objects.get(id=self.ok(self.post(self.manager, '/api/v1/slm/contracts', body), 201)['id'])
        self.ok(self.post(self.manager, '/api/v1/slm/contracts', body), 409)
        self.act(self.manager, first, 'CANCEL', reason='코드 오기')
        self.assertEqual(self.ok(self.post(self.manager, '/api/v1/slm/contracts', body), 201)['degree'], 2)

    def test_waiting_for_approval_is_not_cancelled_directly(self):
        self.standards()
        c = self.contract('DRAFT')
        self.assertEqual(slm.actions(self.manager, c), ['APPLY', 'CANCEL'])
        self.act(self.manager, c, 'APPLY')
        self.act(self.manager, c, 'CANCEL', 409, reason='x')


class PublishTests(StepBase):
    def test_a_configuration_manager_publishes_a_service_to_requesters(self):
        from . import services as s
        RoleGrant.objects.create(organization=self.org, person=self.cab[2], role='CONFIGURATION_MANAGER')
        service = ConfigurationItem.objects.create(organization=self.org, ci_no='SVC-1', name='그룹웨어', type='SERVICE')
        self.assertIn('요청자에게 공개', self.page(self.cab[2], f'/cis/{service.id}'))
        self.assertIn('요청자에게 공개', self.page(self.cab[2], '/work/cmdb'))
        self.assertFalse(s.resources_query(self.employee, ConfigurationItem).filter(id=service.id).exists())
        self.ok(self.post(self.cab[2], f'/api/v1/cmdb/cis/{service.id}', dict(portal_visible=True, reason='접수 대상', expected_version=service.row_version)))
        self.assertTrue(s.resources_query(self.employee, ConfigurationItem).filter(id=service.id).exists())

    def test_the_step_of_a_workflow_offers_the_people_of_the_chosen_group(self):
        from django.template.loader import render_to_string
        inputs = [dict(key='group_id', label='처리그룹', chosen=True, options=[dict(id='g1', name='A', selected=True)], edges=['next']),
                  dict(key='assignee_id', label='담당자', filter='group_id', blank='그룹 작업함으로 보냄', options=[dict(id='p1', name='김', groups='g1 g2')], edges=['next'])]
        html = render_to_string('desk/record-open-steps.html', dict(steps=[dict(label='접수', form=True, kind='TASK', button='접수', inputs=inputs)]))
        for part in ('data-filter-by="group_id"', 'data-groups="g1 g2"', '그룹 작업함으로 보냄', 'value="g1" selected'): self.assertIn(part, html)
