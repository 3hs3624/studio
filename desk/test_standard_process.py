"""Standard process (ADR-070): returns, holds, per-stage fields of the form designer and the package that installs them."""
import uuid
from datetime import timedelta

from django.test import TestCase, override_settings
from django.utils import timezone

from . import process_marks as pm, services as s, stage_actions as sa, stage_fields as sf, standard_packages, standard_process
from .models import (ConfigurationItem, Notification, Problem, ObjectExtension, ProxyRegistration, RecordHold, RecordReturn, RoleGrant, Ticket)
from .test_objects import NoCodeHelpers
from .test_catalog import VALUES, CatalogFixtures
from .tests import Fixtures


@override_settings(SECURE_SSL_REDIRECT=False)
class StandardProcessTests(NoCodeHelpers, Fixtures, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.build_fixtures()
        RoleGrant.objects.create(organization=cls.org, person=cls.peer, role='SOLUTION_OPERATOR')
        RoleGrant.objects.create(organization=cls.org, person=cls.admin, role='SERVICE_MANAGER')  # target times and the priority table
        ConfigurationItem.objects.create(organization=cls.org, ci_no='CI-900', name='메일 서비스', type='SERVICE', portal_visible=True)

    def install(self):
        body = dict(code=standard_process.CODE, reason='표준 적용')
        self.ok(self.post(self.peer, '/api/v1/metadata/standard-packages/review', body), 201)
        out = self.ok(self.post(self.admin, '/api/v1/metadata/standard-packages/install', dict(body, expected_version=0)))
        self.assertTrue(out['applied'], out['results'])
        return out

    def new(self, expected=201, **data):
        return self.ok(self.post(self.employee, '/api/v1/incidents', dict(dict(title='메일 안 됨', description='발송 오류', impact=2, urgency=2), **data)), expected)

    def dispatched(self, **data):
        t = self.new(**data)
        return self.ok(self.post(self.manager, f"/api/v1/incidents/{t['id']}/assign", dict(group_id=str(self.group.id), assignee_id=str(self.agent.id), expected_version=t['version'])))

    def move(self, actor, t, action, expected=200, **data):
        t = Ticket.objects.get(id=t['id'] if isinstance(t, dict) else t.id)
        return self.ok(self.post(actor, f'/api/v1/incidents/{t.id}/transitions', dict(action=action, expected_version=t.row_version, **data)), expected)

    def test_shipped_file_matches_the_module(self):
        path = standard_packages.LIBRARY / (standard_process.CODE + '.json')
        self.assertEqual(path.read_text(encoding='utf-8'), standard_process.text(), 'python manage.py build_standard_process')

    def test_package_shows_the_gap_and_installs(self):
        before = standard_packages.compare(self.org, standard_process.CODE)
        self.assertEqual(before['state'], 'NOT_INSTALLED'); self.assertTrue(before['review']['required'])
        self.assertGreater(before['counts']['NEW'], 25)
        self.install()
        after = standard_packages.compare(self.org, standard_process.CODE)
        self.assertEqual(after['counts']['SAME'], len(after['rows']), [r for r in after['rows'] if r['status'] != 'SAME'])
        self.assertEqual(sa.profile(self.org, 'INCIDENT')['reopen_days'], 7)
        self.assertEqual(sf.rules(self.org, 'INCIDENT')['REGISTER']['service'], 'REQUIRED')
        self.assertEqual(sf.rules(self.org, 'INCIDENT')['REGISTER']['resolution_code'], 'HIDDEN')
        self.client.force_login(self.admin.user)
        definition = sa.workflow(self.org, 'INCIDENT').definition
        self.assertContains(self.client.get(f'/console/workflows/{definition.id}'), 'resolution_code')

    def test_a_problem_under_observation_may_still_be_moved(self):
        self.install()
        pr = Problem.objects.get(id=self.ok(self.post(self.agent, '/api/v1/problems', dict(title='메일 큐 정지', description='y', fields={'service': '메일 서비스'})), 201)['id'])
        Problem.objects.filter(id=pr.id).update(status='RESOLVED', group=self.group, assignee=self.agent)
        self.client.force_login(self.agent.user)
        page = self.client.get(f'/work/problems/{pr.id}')
        for label in ('담당자 이관', '변경 이관', '지식 검색'): self.assertTrue(f'>{label}</button>' in page.content.decode(), label)
        self.ok(self.post(self.agent, f'/api/v1/itsm/problems/{pr.id}/assign', dict(group_id=str(self.group.id), assignee_id=None, reason='휴가', expected_version=Problem.objects.get(id=pr.id).row_version)))
        pr.refresh_from_db()
        self.assertEqual((pr.status, pr.assignee), ('RESOLVED', None))

    def test_asset_registration_asks_for_the_type(self):
        self.install()
        RoleGrant.objects.get_or_create(organization=self.org, person=self.admin, role='ASSET_MANAGER')
        body = dict(asset_no='PC-901', name='노트북', manufacturer='', serial_number='', model='gram 16', location='창고', portal_visible=False, reason='입고')
        self.assertEqual(self.ok(self.post(self.admin, '/api/v1/assets', body), 422)['error']['code'], 'REQUIRED_FIELD')
        a = self.ok(self.post(self.admin, '/api/v1/assets', dict(body, fields={'asset_type': 'LAPTOP'})), 201)
        self.assertEqual(ObjectExtension.objects.get(object_id=a['id']).values['asset_type'], 'LAPTOP')
        self.client.force_login(self.admin.user)
        self.assertContains(self.client.get('/assets/new'), 'data-value="asset_type"')
        self.assertContains(self.client.get(f"/assets/{a['id']}"), '노트북')

    def test_fields_of_each_stage_are_enforced(self):
        self.install()
        self.client.force_login(self.employee.user)
        self.assertContains(self.client.get('/portal/incidents/new'), 'data-value="service"')
        self.assertEqual(self.new(422)['error']['code'], 'REQUIRED_FIELD')
        self.new(422, fields={'service': '없는 서비스'})
        self.new(422, fields={'service': '메일 서비스', 'resolution_code': 'PATCH'})  # not of this stage
        t = self.dispatched(fields={'service': '메일 서비스'})
        self.assertEqual(ObjectExtension.objects.get(object_id=t['id']).values['service'], '메일 서비스')
        self.move(self.agent, t, 'START', 422, impact=2, urgency=2)  # 분류
        self.move(self.agent, t, 'START', impact=2, urgency=2, fields={'category': 'ERROR'})
        self.client.force_login(self.agent.user)
        page = self.client.get(f"/work/incidents/{t['id']}")
        resolve = next(a for a in page.context['stage_buttons'] if a['action'] == 'RESOLVE')
        self.assertLessEqual({'resolution_code', 'fix_kind', 'cause'}, {i['key'] for i in resolve['inputs']})
        self.assertContains(page, 'data-bag="fields"')
        self.move(self.agent, t, 'RESOLVE', 422, resolution='교체')
        self.move(self.agent, t, 'RESOLVE', 422, resolution='교체', fields={'service': '메일 서비스', 'resolution_code': 'PATCH', 'fix_kind': 'PERMANENT'})
        done = self.move(self.agent, t, 'RESOLVE', resolution='교체', fields={'resolution_code': 'PATCH', 'fix_kind': 'PERMANENT'})
        self.assertEqual((done['status'], done['close_kind']), ('CLOSED', '완료'))

    def test_return_to_the_requester_and_register_again(self):
        t = self.dispatched()
        self.move(self.agent, t, 'RETURN', 422)  # a reason is needed
        back = self.move(self.agent, t, 'RETURN', reason='증상을 적어 주십시오')
        self.assertEqual((back['status'], back['mark'], back['close_kind']), ('RETURNED', '반려됨', ''))
        self.assertTrue(Notification.objects.filter(recipient=self.employee, kind='RECORD_NOTICE', subject__startswith='[접수 반려]').exists())
        self.client.force_login(self.employee.user)
        page = self.client.get(f"/portal/incidents/{t['id']}")
        self.assertContains(page, '증상을 적어 주십시오'); self.assertEqual({a['label'] for a in page.context['stage_buttons']}, {'다시 등록', '취소'})
        self.move(self.agent, t, 'RESUBMIT', 403, title='x', description='y')
        again = self.move(self.employee, t, 'RESUBMIT', title='메일 발송 오류', description='오전 9시부터 발송 실패')
        self.assertEqual((again['number'], again['title'], again['mark']), (t['number'], '메일 발송 오류', ''))
        self.assertIn(again['status'], ('NEW', 'ASSIGNED')); self.assertEqual(pm.return_count('INCIDENT', Ticket.objects.get(id=t['id'])), 1)
        self.move(self.agent, t, 'RETURN', reason='다시')
        self.assertEqual(self.move(self.employee, t, 'CANCEL', reason='해결됨')['close_kind'], '취소')

    def test_hold_reason_decides_the_clock_and_an_answer_resumes(self):
        t = self.dispatched(); self.move(self.agent, t, 'START')
        soon = (timezone.localdate() + timedelta(days=2)).isoformat()
        self.move(self.agent, t, 'WAIT', 422, reason='x', resume_on=soon)
        self.move(self.agent, t, 'WAIT', 422, hold_reason='REQUESTER')
        self.move(self.agent, t, 'WAIT', 422, hold_reason='OTHER', resume_on=soon)  # 기타 needs a text
        held = self.move(self.agent, t, 'WAIT', hold_reason='REQUESTER', resume_on=soon)
        self.assertEqual((held['mark'], held['hold']['stops_clock']), ('보류', True))
        self.move(self.agent, t, 'RESOLVE', 409, resolution='x')
        row = Ticket.objects.get(id=t['id'])
        self.ok(self.post(self.employee, f"/api/v1/incidents/{t['id']}/comments", dict(body='오늘 오후에 가능합니다', visibility='PUBLIC', expected_version=row.row_version)), 201)
        row.refresh_from_db(); self.assertEqual(row.status, 'IN_PROGRESS')
        self.assertIsNotNone(RecordHold.objects.get(object_id=row.id).ended_at)
        self.assertFalse(self.move(self.agent, t, 'WAIT', hold_reason='VENDOR', resume_on=soon)['hold']['stops_clock'])

    def test_transfer_carries_the_service_and_cannot_be_returned(self):
        self.install()
        t = self.dispatched(fields={'service': '메일 서비스'})
        self.move(self.agent, t, 'START', impact=2, urgency=2, fields={'category': 'DEFECT'})
        row = Ticket.objects.get(id=t['id'])
        out = self.ok(self.post(self.agent, f"/api/v1/itsm/incidents/{row.id}/transfer", dict(to='PROBLEM', reason='원인 확인', expected_version=row.row_version)), 201)
        problem = Problem.objects.get(id=out['transfer']['target']['id'])
        self.assertEqual(ObjectExtension.objects.get(object_id=problem.id).values, {'service': '메일 서비스'})
        data = self.ok(self.client.get(f'/api/v1/problems/{problem.id}'))
        self.assertNotIn('RETURN', data['allowed_actions'])
        refused = self.post(self.agent, f'/api/v1/problems/{problem.id}/actions', dict(action='RETURN', reason='x', expected_version=problem.row_version))
        self.assertEqual((refused.status_code, refused.json()['error']['code']), (409, 'RETURN_NOT_ALLOWED'))

    def test_problem_goes_back_to_its_author(self):
        data = self.ok(self.post(self.agent, '/api/v1/problems', dict(title='반복 장애', description='재기동 반복', priority=3, group_id=str(self.group.id))), 201)
        act = lambda actor, action, expected=200, **more: self.ok(self.post(actor, f"/api/v1/problems/{data['id']}/actions", dict(
            action=action, expected_version=Problem.objects.get(id=data['id']).row_version, **more)), expected)
        self.assertEqual(act(self.agent, 'RETURN', reason='현상 보완')['mark'], '반려됨')
        self.assertEqual(act(self.agent, 'RESUBMIT', title='반복 장애', description='매일 09시 재기동')['status'], 'NEW')


@override_settings(SECURE_SSL_REDIRECT=False)
class StandardRequestTests(NoCodeHelpers, CatalogFixtures, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.build_catalog()

    def submit(self, actor=None, expected=201, **data):
        return self.ok(self.post(actor or self.employee, '/api/v1/requests', dict(dict(catalog_version_id=self.version_id, values=VALUES), **data)), expected)

    def act(self, actor, r, action, expected=200, path='actions', field='action', **data):
        t = Ticket.objects.get(id=r['id'])
        return self.ok(self.post(actor, f'/api/v1/requests/{t.id}/{path}', dict({field: action, 'expected_version': t.row_version}, **data)), expected)

    def decide(self, r, value, **data): return self.act(self.peer, r, value, path='decision', field='decision', **data)

    def test_refused_request_is_corrected_under_the_same_number(self):
        r = self.submit()
        back = self.decide(r, 'REJECT', reason='사유 부족')
        self.assertEqual((back['status'], back['mark'], back['returned']['reason']), ('RETURNED', '반려됨', '사유 부족'))
        self.client.force_login(self.employee.user)
        page = self.client.get(f"/portal/requests/{r['id']}")
        self.assertContains(page, '승인 반려되었습니다.'); self.assertContains(page, 'data-bag="values"')
        again = self.act(self.employee, r, 'RESUBMIT', values={**VALUES, 'reason': '개발 장비 교체'})
        self.assertEqual((again['number'], again['status'], again['values']['reason']), (r['number'], 'PENDING_APPROVAL', '개발 장비 교체'))
        self.decide(r, 'APPROVE', reason='')
        back = self.act(self.agent, r, 'RETURN', reason='수량 확인')  # 접수 반려: the approval is asked again
        self.assertEqual(self.act(self.employee, r, 'RESUBMIT', values=VALUES)['status'], 'PENDING_APPROVAL')
        self.assertEqual(RecordReturn.objects.filter(object_id=r['id'], ended_at__isnull=False).count(), 2)

    def test_agent_registers_for_somebody_else(self):
        self.submit(expected=403, requested_for_id=str(self.agent.id))  # not a member of the desk
        r = self.submit(self.agent, requested_for_id=str(self.employee.id))
        t = Ticket.objects.get(id=r['id'])
        self.assertEqual((t.requested_by_id, ProxyRegistration.objects.get(ticket=t).registered_by_id), (self.employee.id, self.agent.id))
        self.client.force_login(self.agent.user)
        self.assertEqual(self.client.get(f'/portal/requests/{t.id}').status_code, 200)
        self.assertContains(self.client.get(f'/catalog/items/{self.item_id}'), 'requested_for_id')

    def test_hold_and_cancel_while_handling(self):
        r = self.submit(); self.decide(r, 'APPROVE', reason=''); self.act(self.agent, r, 'START')
        soon = (timezone.localdate() + timedelta(days=1)).isoformat()
        held = self.act(self.agent, r, 'WAIT', hold_reason='PARTS', resume_on=soon)
        self.assertEqual((held['status'], held['hold']['label'], held['hold']['stops_clock']), ('PENDING', '부품·자재', False))
        self.act(self.agent, r, 'FULFILL', 409, reason='완료')
        self.act(self.agent, r, 'RESUME')
        self.act(self.employee, r, 'CANCEL', 409, reason='필요 없음')  # handling has started: only the assignee
        self.assertEqual(self.act(self.agent, r, 'CANCEL', reason='요청자 확인')['close_kind'], '취소')
