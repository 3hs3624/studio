"""Process stages of service requests and changes (ADR-064): receiving, plan, approval mode, completion, survey."""
import uuid
from datetime import timedelta

from django.test import TestCase, override_settings
from django.utils import timezone

from . import catalog, scheduler, services as s, test_process_stages as ps
from .models import (CatalogVersion, ChangeRequest, ChangeWorkOrder, Notification, RequestApproval, RequestSurvey, StatusHistory, Ticket,
                     WorkAssignment)
from .object_actions import change_status, validate_inputs
from .test_catalog import CatalogFixtures, VALUES
from .test_change_control import iso


@override_settings(SECURE_SSL_REDIRECT=False)
class RequestChangeStageTests(CatalogFixtures, TestCase):
    base = ps.ProcessStageTests
    setUpTestData = base.__dict__['setUpTestData']
    call, itsm, fresh, post, operators, teammate, workflow, edit = (base.call, base.itsm, base.fresh, base.post, base.operators, base.teammate,
                                                                    base.workflow, base.edit)
    screen, buttons, steps, settings = base.screen, base.buttons, base.steps, base.settings

    # ---- service requests

    def request(self):
        return self.call(self.employee, 'req_create', {'catalog_version_id': self.version_id, 'values': VALUES})

    def act(self, person, r, action, code=None, **extra):
        return self.call(person, 'req_action', {'action': action, 'expected_version': r['version'], **extra}, uuid.UUID(r['id']), code)

    def decide(self, person, r, decision='APPROVE', **extra):
        return self.call(person, 'req_decision', {'decision': decision, 'expected_version': r['version'], **extra}, uuid.UUID(r['id']))

    def fulfilled(self):
        r = self.act(self.agent, self.decide(self.peer, self.request()), 'START')
        return self.act(self.agent, r, 'FULFILL', reason='설치 완료')

    def labels(self, person, ident, key='SERVICE_REQUEST'):
        return self.buttons(person, ident, key)

    def states(self, person, ident, key='SERVICE_REQUEST'):
        return [(x['label'], x['state']) for x in self.steps(person, ident, key)]

    def test_request_buttons_complete_each_stage(self):
        r = self.request()
        self.assertEqual(self.states(self.employee, r['id'])[:3], [('등록', 'done'), ('요청승인', 'current'), ('접수', 'todo')])
        self.assertEqual(self.labels(self.peer, r['id']), {'APPROVE': '승인', 'REJECT': '승인 반려'})
        self.assertEqual(self.labels(self.employee, r['id']), {'CANCEL': '취소'})
        r = self.decide(self.peer, r)
        self.assertEqual(self.labels(self.agent, r['id']), {'START': '접수', 'RETURN': '접수 반려'})
        r = self.act(self.agent, r, 'START')  # nobody was assigned: whoever receives it handles it
        self.assertEqual((r['status'], r['assignee']['id']), ('IN_PROGRESS', str(self.agent.id)))
        self.assertEqual(WorkAssignment.objects.get(object_id=r['id']).kind, 'TAKE')
        self.assertEqual(self.labels(self.agent, r['id']), {'FULFILL': '처리완료', 'WAIT': '보류', 'CANCEL': '취소'})
        r = self.act(self.agent, r, 'FULFILL', reason='설치 완료')
        self.assertEqual(self.labels(self.employee, r['id']), {'CLOSE': '확인 완료', 'REOPEN': '재처리 요청'})
        self.assertEqual(self.labels(self.agent, r['id']), {})
        self.act(self.employee, r, 'CLOSE', 'INVALID_SATISFACTION')
        self.act(self.employee, r, 'CLOSE', 'INVALID_SATISFACTION', satisfaction=6)
        self.act(self.agent, r, 'CLOSE', 'ACTION_NOT_ALLOWED', satisfaction=5)
        r = self.act(self.employee, r, 'CLOSE', satisfaction=4, comment='빠른 처리')
        self.assertEqual((r['status'], r['survey']['rating'], r['survey']['comment']), ('CLOSED', 4, '빠른 처리'))
        self.assertEqual({state for _, state in self.states(self.employee, r['id'])}, {'done'})
        survey = next(x for x in self.screen(self.employee, r['id'], 'SERVICE_REQUEST')['sections'] if x['title'] == '만족도 조사')
        self.assertEqual(survey['related']['pairs'][0], ('만족도', '4점 / 5점'))

    def test_member_receives_a_request_for_a_colleague(self):
        self.teammate()
        r = self.decide(self.peer, self.request())
        r = self.act(self.agent, r, 'START', assignee_id=str(self.other_agent.id))
        self.assertEqual(r['assignee']['id'], str(self.other_agent.id))

    def test_unresolved_request_goes_back_to_processing(self):
        r = self.fulfilled()
        self.act(self.employee, r, 'REOPEN', 'INVALID_FIELD')  # a reason is needed
        r = self.act(self.employee, r, 'REOPEN', reason='아직 실행되지 않습니다.')
        self.assertEqual((r['status'], r['assignee']['id']), ('IN_PROGRESS', str(self.agent.id)))
        self.assertTrue(Notification.objects.filter(ticket_id=r['id'], recipient=self.agent, kind='REQUEST_READY').exists())
        r = self.act(self.agent, r, 'FULFILL', reason='재설치')
        self.assertEqual(self.act(self.employee, r, 'CLOSE', satisfaction=5)['status'], 'CLOSED')

    def test_unanswered_survey_closes_after_the_period(self):
        r = self.fulfilled()
        now = timezone.now()
        self.assertEqual(catalog.close_unanswered(now + timedelta(days=6, hours=23)), 0)
        self.assertIn('REQUEST_SURVEYS', scheduler.JOBS)
        self.assertEqual(catalog.close_unanswered(now + timedelta(days=7, minutes=1)), 1)
        self.assertEqual(catalog.close_unanswered(now + timedelta(days=15)), 0)
        t = Ticket.objects.get(id=r['id'])
        self.assertEqual(t.status, 'CLOSED')
        row = RequestSurvey.objects.get(ticket=t)
        self.assertEqual((row.rating, row.automatic), (None, True))
        self.assertIn('미응답 7일', StatusHistory.objects.get(ticket=t, to_status='CLOSED').reason)
        self.assertEqual([x['who'] for x in self.steps(self.employee, t.id, 'SERVICE_REQUEST')[-2:]], ['완료 · 미응답 자동 종료'] * 2)

    def test_survey_period_and_button_follow_the_workflow(self):
        def change(nodes):
            nodes['FULFILLED']['settings'] = {'button': '확인했습니다', 'survey_days': 0}
            nodes['FULFILLED']['label'] = '결과 확인'
        self.settings('SERVICE_REQUEST', change)
        r = self.fulfilled()
        self.assertEqual(self.labels(self.employee, r['id'])['CLOSE'], '확인했습니다')
        self.assertIn(('결과 확인', 'current'), self.states(self.employee, r['id']))
        self.assertEqual(catalog.close_unanswered(timezone.now() + timedelta(days=80)), 0)  # 0: never closed automatically
        self.act(self.manager, r, 'EXPIRE', 'INVALID_FIELD')
        r = self.act(self.manager, r, 'EXPIRE', reason='퇴사자 요청')
        self.assertEqual((r['status'], r['survey']['rating'], r['survey']['automatic']), ('CLOSED', None, False))

    def approval(self, mode, key='SERVICE_REQUEST', status='PENDING_APPROVAL'):
        def change(nodes): nodes[status]['settings'] = {'button': '승인', 'approval': mode}
        return self.settings(key, change)

    def test_request_approval_stage_off_optional_required(self):
        self.approval('OFF')
        r = self.request()  # the catalog item asks for approval, the workflow does not use the stage
        self.assertEqual(r['status'], 'APPROVED')
        self.assertFalse(RequestApproval.objects.filter(ticket_id=r['id']).exists())
        self.assertNotIn('요청승인', [label for label, _ in self.states(self.employee, r['id'])])
        self.approval('REQUIRED')
        self.assertEqual(self.request()['status'], 'PENDING_APPROVAL')
        self.approval('OPTIONAL')
        self.assertEqual(self.request()['status'], 'PENDING_APPROVAL')

    def test_required_approval_needs_an_approver_on_every_service(self):
        from . import process_engine as engine, stage_actions as sa
        current = CatalogVersion.objects.get(id=self.version_id)
        CatalogVersion.objects.create(organization=self.org, item=current.item, version=current.version + 1, name=current.name, description='x',
                                      fulfillment_group=self.group, approval_required=False, public_to_org=True, available=True, fields=current.fields)
        graph = engine.validate(self.manager, 'WORKFLOW', self.workflow('SERVICE_REQUEST').draft)
        sa.check_publish(self.org, graph)
        next(n for n in graph['nodes'] if n.get('status') == 'PENDING_APPROVAL')['settings']['approval'] = 'REQUIRED'
        with self.assertRaises(s.BusinessError) as caught: sa.check_publish(self.org, graph)
        self.assertEqual(caught.exception.code, 'APPROVER_REQUIRED')
        self.assertIn(current.name, caught.exception.message)
        with self.assertRaises(s.BusinessError): sa.validate_settings('SERVICE_REQUEST', 'PENDING_APPROVAL', {'approval': 'SOMETIMES'})

    # ---- changes

    def change(self, kind='STANDARD', **extra):
        return self.call(self.employee if extra.pop('own', False) else self.agent, 'chg_create', {
            'title': '메일 서버 패치', 'description': '보안 패치', 'type': kind, 'group_id': str(self.group.id), 'ci_ids': [str(self.ci2.id)], **extra})

    def step(self, person, c, action, code=None, **extra):
        return self.call(person, 'chg_action', {'action': action, 'expected_version': c['version'], **extra}, uuid.UUID(c['id']), code)

    PLAN = dict(implementation_plan='적용', backout_plan='원복', test_plan='확인')

    def test_a_stopped_record_keeps_the_stages_it_finished(self):
        c = self.step(self.agent, self.change(), 'SUBMIT')
        self.step(self.agent, c, 'CANCEL', reason='중복')
        found = {x['code']: (x['state'], x.get('who')) for x in self.steps(self.agent, c['id'], 'CHANGE')}
        self.assertEqual(found['RECEIVE'], ('done', f'완료 · {self.agent.display_name}'))
        self.assertEqual((found['REGISTER'][0], found['PLAN'][0], found['PROCESS'][0], found['CLOSE'][0]), ('done', 'todo', 'todo', 'stopped'))
        r = self.act(self.agent, self.decide(self.peer, self.request()), 'START')
        self.act(self.agent, r, 'CANCEL', reason='중복')
        self.assertEqual([x for _, x in self.states(self.employee, r['id'])], ['done', 'done', 'done', 'todo', 'todo', 'stopped'])

    def test_change_without_approval_goes_from_plan_to_processing(self):
        c = self.change()
        self.assertEqual(self.states(self.agent, c['id'], 'CHANGE'),
                         [('등록', 'done'), ('접수', 'current'), ('변경계획', 'todo'), ('처리', 'todo'), ('사후검토', 'todo'), ('종료', 'todo')])
        self.assertEqual(self.labels(self.agent, c['id'], 'CHANGE').get('SUBMIT'), '접수')
        c = self.step(self.agent, c, 'SUBMIT')
        self.assertEqual((c['status'], c['assignee']['id']), ('ASSESSMENT', str(self.agent.id)))
        self.assertEqual(self.labels(self.agent, c['id'], 'CHANGE').get('SCHEDULE'), '계획완료')
        self.step(self.agent, c, 'SCHEDULE', 'PLAN_REQUIRED', planned_start=iso(-1), planned_end=iso(2))
        c = self.step(self.agent, c, 'SCHEDULE', planned_start=iso(-1), planned_end=iso(2), **self.PLAN)
        self.assertEqual((c['status'], c['implementation_plan']), ('SCHEDULED', '적용'))
        self.assertIn(('처리', 'current'), self.states(self.agent, c['id'], 'CHANGE'))
        self.assertEqual(self.labels(self.agent, c['id'], 'CHANGE').get('COMPLETE'), '처리완료')
        self.step(self.agent, c, 'COMPLETE', 'INVALID_WINDOW', outcome='SUCCESSFUL', actual_start=iso(1))
        c = self.step(self.agent, c, 'COMPLETE', outcome='SUCCESSFUL')
        row = ChangeRequest.objects.get(id=c['id'])
        self.assertEqual((row.status, row.actual_start), ('REVIEW', row.planned_start))  # no work order and no other time given
        self.assertEqual(self.labels(self.agent, c['id'], 'CHANGE'), {'CLOSE': '검토완료'})
        self.assertEqual(self.step(self.agent, c, 'CLOSE')['status'], 'CLOSED')

    def test_completion_waits_for_work_orders_and_the_start_time(self):
        c = self.step(self.agent, self.change('NORMAL'), 'SUBMIT')
        c = self.step(self.agent, c, 'REQUEST_APPROVAL', approver_ids=[str(self.manager.id)], planned_start=iso(2), planned_end=iso(4), **self.PLAN)
        self.assertEqual(self.labels(self.manager, c['id'], 'CHANGE').get('APPROVE'), '승인')
        c = self.call(self.manager, 'chg_decide', {'decision': 'APPROVE', 'expected_version': c['version']}, uuid.UUID(c['id']))
        self.assertEqual(c['status'], 'SCHEDULED')  # straight to processing after the last approval
        button = next(b for b in self.screen(self.agent, c['id'], 'CHANGE')['stage_buttons'] if b['action'] == 'COMPLETE')
        self.assertIn('전입니다', button['blocked'])
        self.step(self.agent, c, 'COMPLETE', 'WINDOW_NOT_OPEN', outcome='SUCCESSFUL')
        self.client.force_login(self.agent.user)
        page = self.client.get(f"/work/changes/{c['id']}").content.decode()
        self.assertRegex(page, r'disabled title="작업 시작 예정[^>]*>처리완료</button>')
        self.assertNotIn('data-dialog-open="stage-COMPLETE"', page)
        ChangeRequest.objects.filter(id=c['id']).update(planned_start=timezone.now() - timedelta(minutes=5))
        w = ChangeWorkOrder.objects.create(organization=self.org, change_id=c['id'], number='WO-1', title='패치', instructions='x', group=self.group, assignee=self.agent, created_by=self.agent)
        button = next(b for b in self.screen(self.agent, c['id'], 'CHANGE')['stage_buttons'] if b['action'] == 'COMPLETE')
        self.assertIn('작업지시가 1건', button['blocked'])
        self.step(self.agent, self.fresh(ChangeRequest, c['id']), 'COMPLETE', 'WORK_ORDERS_OPEN', outcome='SUCCESSFUL')
        w = self.call(self.agent, 'wo_action', {'action': 'START', 'expected_version': w.row_version}, w.id)
        row = ChangeRequest.objects.get(id=c['id'])
        self.assertEqual(row.status, 'IMPLEMENTING')
        self.assertIsNotNone(row.actual_start)
        self.call(self.agent, 'wo_action', {'action': 'DONE', 'result': '완료', 'expected_version': w['version']}, uuid.UUID(w['id']))
        self.assertEqual(self.step(self.agent, self.fresh(ChangeRequest, c['id']), 'COMPLETE', outcome='SUCCESSFUL')['status'], 'REVIEW')

    def test_change_approval_stage_follows_the_workflow(self):
        self.approval('REQUIRED', 'CHANGE', 'APPROVAL')
        c = self.step(self.agent, self.change('STANDARD'), 'SUBMIT')
        self.assertIn('REQUEST_APPROVAL', c['allowed_actions']); self.assertNotIn('SCHEDULE', c['allowed_actions'])
        self.assertIn('변경 승인', [label for label, _ in self.states(self.agent, c['id'], 'CHANGE')])
        self.approval('OFF', 'CHANGE', 'APPROVAL')
        c = self.step(self.agent, self.change('NORMAL'), 'SUBMIT')
        self.assertIn('SCHEDULE', c['allowed_actions']); self.assertNotIn('REQUEST_APPROVAL', c['allowed_actions'])
        self.assertNotIn('변경 승인', [label for label, _ in self.states(self.agent, c['id'], 'CHANGE')])

    def test_one_button_name_covers_both_ways_out_of_the_plan(self):
        def rename(nodes): nodes['ASSESSMENT']['settings'] = {'button': '계획 확정'}
        self.settings('CHANGE', rename)
        c = self.step(self.agent, self.change('STANDARD'), 'SUBMIT')
        self.assertEqual(self.labels(self.agent, c['id'], 'CHANGE')['SCHEDULE'], '계획 확정')
        c = self.step(self.agent, self.change('NORMAL'), 'SUBMIT')
        self.assertEqual(self.labels(self.agent, c['id'], 'CHANGE')['REQUEST_APPROVAL'], '계획 확정')

    def test_stage_commands_are_available_to_configured_actions(self):
        """Text inputs only: the no-code actions and the workflow engine run the same commands."""
        c = ChangeRequest.objects.get(id=self.change('NORMAL')['id'])
        change_status(self.agent, 'CHANGE', c, 'SUBMIT', {})
        given = validate_inputs('CHANGE', 'REQUEST_APPROVAL', {'approver_ids': str(self.manager.id), 'planned_start': iso(-1), 'planned_end': iso(1), **self.PLAN})
        change_status(self.agent, 'CHANGE', c, 'REQUEST_APPROVAL', given)
        change_status(self.manager, 'CHANGE', c, 'APPROVE', {})
        change_status(self.agent, 'CHANGE', c, 'COMPLETE', {'outcome': 'SUCCESSFUL'})
        self.assertEqual(c.status, 'REVIEW')
        t = Ticket.objects.get(id=self.fulfilled()['id'])
        change_status(self.employee, 'SERVICE_REQUEST', t, 'CLOSE', {'satisfaction': '5'})
        self.assertEqual((t.status, t.survey.rating), ('CLOSED', 5))
