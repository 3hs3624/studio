"""Change types (일반·긴급·단순), work orders, planned CI updates and CI process history (ADR-019)."""
import json
import uuid
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.utils import timezone

from . import change_work as cw
from .models import (AuditEvent, ChangeCIUpdate, ChangeWorkOrder, ConfigurationItem, Delegation, Person, ProcessVariant, RoleGrant)
from .tests import Fixtures


def iso(delta_hours):
    return (timezone.now() + timedelta(hours=delta_hours)).isoformat()


@override_settings(SECURE_SSL_REDIRECT=False)
class ChangeWorkTests(Fixtures, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.build_fixtures()
        user = get_user_model().objects.create_user(username='cab', password='test-only-password')
        cls.cab = Person.objects.create(user=user, organization=cls.org, display_name='cab')
        RoleGrant.objects.create(organization=cls.org, person=cls.cab, role='CHANGE_MANAGER')
        cls.server = ConfigurationItem.objects.create(organization=cls.org, ci_no='C2', name='Mail', type='SERVER', serial_number='S-1',
                                                      attributes={'os': 'RHEL 8'}, portal_visible=True)

    # helpers
    def call(self, person, path, data=None, expected=200, method='post', key=None):
        self.client.force_login(person.user)
        if method == 'get':
            response = self.client.get(path)
        else:
            response = self.client.post(path, data=json.dumps(data or {}), content_type='application/json', HTTP_IDEMPOTENCY_KEY=key or uuid.uuid4().hex)
        self.assertEqual(response.status_code, expected, response.content.decode()[:500])
        return response.json() if 'json' in response.get('Content-Type', '') else response

    def new_change(self, kind='NORMAL', **extra):
        data = {'title': '메일 서버 OS 업그레이드', 'description': 'RHEL 9 전환', 'type': kind, 'group_id': str(self.group.id), 'ci_ids': [str(self.server.id)],
                'implementation_plan': '업그레이드', 'backout_plan': '스냅샷 복구', 'test_plan': '송수신 확인', **extra}
        return self.call(self.agent, '/api/v1/changes', data, 201)

    def act(self, person, c, action, expected=200, **extra):
        return self.call(person, f'/api/v1/changes/{c["id"]}/actions', {'action': action, 'expected_version': c['version'], **extra}, expected)

    def fresh(self, c, person=None):
        return self.call(person or self.agent, f'/api/v1/changes/{c["id"]}', method='get')

    def scheduled(self, kind='NORMAL'):
        c = self.act(self.agent, self.new_change(kind), 'SUBMIT')
        c = self.act(self.manager, c, 'REQUEST_APPROVAL', approver_ids=[str(self.cab.id)], planned_start=iso(-1), planned_end=iso(3))
        c = self.call(self.cab, f'/api/v1/changes/{c["id"]}/decision', {'decision': 'APPROVE', 'expected_version': c['version']})
        return self.call(self.manager, f'/api/v1/changes/{c["id"]}/assign', {'assignee_id': str(self.agent.id), 'expected_version': c['version']})

    def order(self, c, expected=201, **extra):
        data = {'title': 'OS 업그레이드 작업', 'instructions': '패키지 업데이트 후 재부팅', 'group_id': str(self.group.id), 'expected_version': c['version'], **extra}
        return self.call(self.agent, f'/api/v1/changes/{c["id"]}/work-orders', data, expected)

    def work(self, person, w, action, expected=200, **extra):
        return self.call(person, f'/api/v1/work-orders/{w["id"]}/actions', {'action': action, 'expected_version': w['version'], **extra}, expected)

    # ---------------------------------------------------------- change types

    def test_types_drive_the_change_process(self):
        cw.ensure(self.org)
        self.assertEqual({v.value: v.name for v in ProcessVariant.objects.filter(organization=self.org, object_key='CHANGE')},
                         {'NORMAL': '일반', 'EMERGENCY': '긴급', 'STANDARD': '단순'})
        # 단순: no approval step, scheduled directly by the worker
        c = self.act(self.agent, self.new_change('STANDARD'), 'SUBMIT')
        self.assertIn('SCHEDULE', c['allowed_actions']); self.assertNotIn('REQUEST_APPROVAL', c['allowed_actions'])
        self.assertFalse(c['process']['flags']['work_orders'])
        # every type needs a target CI before its plan is complete
        bare = self.act(self.agent, self.new_change('NORMAL', ci_ids=[]), 'SUBMIT')
        out = self.act(self.agent, bare, 'REQUEST_APPROVAL', 422, approver_ids=[str(self.cab.id)], planned_start=iso(1), planned_end=iso(2))
        self.assertEqual(out['error']['code'], 'CI_REQUIRED')
        # an operator switches approval on for 단순 and work orders off for 일반: the process follows the setting
        std = ProcessVariant.objects.get(organization=self.org, object_key='CHANGE', value='STANDARD')
        self.call(self.agent, f'/api/v1/process-variants/{std.id}', {'name': '단순', 'approval': True, 'expected_version': std.row_version, 'reason': '통제 강화'}, 403)
        self.call(self.cab, f'/api/v1/process-variants/{std.id}', {'name': '단순', 'approval': True, 'expected_version': std.row_version, 'reason': '통제 강화'})
        c = self.fresh(c, self.manager)
        self.assertIn('REQUEST_APPROVAL', c['allowed_actions']); self.assertNotIn('SCHEDULE', c['allowed_actions'])
        normal = ProcessVariant.objects.get(organization=self.org, object_key='CHANGE', value='NORMAL')
        self.call(self.cab, f'/api/v1/process-variants/{normal.id}', {'name': '일반', 'work_orders': False, 'expected_version': normal.row_version, 'reason': '작업지시 미사용'})
        c = self.scheduled()
        self.order(c, 409)
        listed = self.call(self.agent, '/api/v1/process-variants?object=CHANGE', method='get')['items']
        self.assertEqual(len(listed), 3)

    # ---------------------------------------------------------- work orders

    def test_work_orders_gate_change_completion(self):
        c = self.scheduled()
        out = self.order(c, assignee_ids=[str(self.agent.id), str(self.manager.id)], planned_start=iso(0), planned_end=iso(2))
        self.assertEqual(len(out['work_orders']), 2)
        queue = self.order(self.fresh(c))['work_orders'][0]
        self.assertIsNone(queue['assignee'])
        self.order(self.fresh(c), 422, assignee_ids=[str(self.other_agent.id)])  # not a member of the work group
        mine = next(w for w in out['work_orders'] if w['assignee']['id'] == str(self.agent.id))
        theirs = next(w for w in out['work_orders'] if w['assignee']['id'] == str(self.manager.id))
        # the change is scheduled: work can start
        mine = self.work(self.agent, mine, 'START')
        self.work(self.agent, mine, 'DONE', 422)  # result required
        mine = self.work(self.agent, mine, 'DONE', result='업그레이드 완료')
        self.assertEqual(mine['status'], 'DONE')
        c = self.fresh(c)
        self.assertEqual(c['status'], 'IMPLEMENTING')  # the first work order starts the work of the change
        self.assertIn('2건', c['complete_blocked'])
        # completion is blocked while work orders are open
        response = self.act(self.agent, c, 'COMPLETE', 409, outcome='SUCCESSFUL')
        self.assertEqual(response['error']['code'], 'WORK_ORDERS_OPEN')
        # the work group takes the queue order; the absent manager's order is done by the delegate
        queue = self.work(self.agent, queue, 'TAKE')
        self.assertEqual(queue['assignee']['id'], str(self.agent.id))
        queue = self.work(self.agent, queue, 'CANCEL', reason='중복 지시')
        Delegation.objects.create(organization=self.org, person=self.manager, delegate=self.other_agent, starts_at=timezone.now() - timedelta(minutes=1),
                                  ends_at=timezone.now() + timedelta(hours=8), reason='휴가', created_by=self.manager)
        theirs = self.work(self.other_agent, theirs, 'START')
        theirs = self.work(self.other_agent, theirs, 'DONE', result='재부팅 확인')
        self.assertTrue(theirs['result'].startswith('[대결: 원 담당자 manager]'))
        c = self.act(self.agent, self.fresh(c), 'COMPLETE', outcome='SUCCESSFUL')
        self.assertEqual(c['status'], 'REVIEW')
        # the work order list and detail
        self.assertEqual(len(self.call(self.agent, '/api/v1/work-orders', method='get')['items']), 3)
        self.call(self.employee, f'/api/v1/work-orders/{mine["id"]}', expected=404, method='get')

    def test_work_orders_wait_for_the_schedule_and_cancel_with_the_change(self):
        c = self.act(self.agent, self.new_change(), 'SUBMIT')
        w = self.order(c, assignee_ids=[str(self.agent.id)])['work_orders'][0]
        self.assertNotIn('START', w['allowed_actions'])  # not before the change is approved and scheduled
        c = self.act(self.agent, self.fresh(c), 'CANCEL', reason='보류')
        self.assertEqual(ChangeWorkOrder.objects.get(id=w['id']).status, 'CANCELLED')

    # ---------------------------------------------------------- planned CI updates

    def plan(self, c, expected=200, **data):
        return self.call(self.agent, f'/api/v1/changes/{c["id"]}/ci-updates', {'expected_version': c['version'], 'ci_id': str(self.server.id), **data}, expected)

    def finish(self, c, outcome='SUCCESSFUL'):
        c = self.act(self.agent, self.fresh(c), 'COMPLETE', outcome=outcome, outcome_notes='' if outcome == 'SUCCESSFUL' else '일부 실패')
        return self.act(self.cab, c, 'CLOSE', review_notes='검토 완료')

    def test_ci_updates_apply_only_when_the_change_succeeds(self):
        c = self.scheduled()
        self.plan(c, 422, attribute='name', value='Mail')  # same as the current value
        c = self.plan(c, attribute='attributes.os', value='RHEL 9')
        c = self.plan(c, attribute='status', value='INACTIVE')
        self.plan(c, 422, attribute='status', value='BROKEN')
        rows = {u['attribute']: u for u in c['process']['ci_updates']}
        self.assertEqual((rows['attributes.os']['current'], rows['attributes.os']['proposed'], rows['attributes.os']['status']), ('RHEL 8', 'RHEL 9', 'PENDING'))
        # the CI is untouched until the change is closed; the CI screen shows the pending values
        self.server.refresh_from_db()
        self.assertEqual((self.server.attributes['os'], self.server.status), ('RHEL 8', 'ACTIVE'))
        self.assertEqual(len(cw.pending_for_ci(self.agent, self.server)), 2)
        # a manual edit after planning is detected (drift), the planned value still wins on close
        self.server.serial_number = 'S-2'; self.server.save()
        c = self.plan(self.fresh(c), attribute='serial_number', value='S-3')
        c = self.finish(c)
        self.server.refresh_from_db()
        self.assertEqual((self.server.attributes['os'], self.server.status, self.server.serial_number), ('RHEL 9', 'INACTIVE', 'S-3'))
        self.assertEqual(set(ChangeCIUpdate.objects.filter(change_id=c['id']).values_list('status', flat=True)), {'APPLIED'})
        self.assertEqual(AuditEvent.objects.filter(action='CI_UPDATED_BY_CHANGE').count(), 3)

    def test_failed_change_discards_and_withdrawal(self):
        c = self.scheduled()
        c = self.plan(c, attribute='name', value='Mail-NEW')
        c = self.plan(c, attribute='type', value='VM')
        c = self.plan(c, attribute='type', remove=True)
        self.assertEqual([u['attribute'] for u in c['process']['ci_updates'] if u['status'] == 'PENDING'], ['name'])
        self.finish(c, 'FAILED')
        self.server.refresh_from_db()
        self.assertEqual(self.server.name, 'Mail')
        self.assertEqual(ChangeCIUpdate.objects.get(change_id=c['id'], attribute='name').status, 'DISCARDED')

    # ---------------------------------------------------------- CI process history and screens

    def test_ci_history_and_generated_screens(self):
        t = self.call(self.employee, '/api/v1/incidents', {'title': '메일 장애', 'description': 'x', 'impact': 2, 'urgency': 2,
                                                          'resources': [{'resource_type': 'CI', 'resource_id': str(self.server.id)}]}, 201)
        c = self.scheduled()
        c = self.plan(c, attribute='name', value='Mail-2')
        w = self.order(self.fresh(c), assignee_ids=[str(self.agent.id)])['work_orders'][0]
        kinds = {(x['kind'], x['number']) for x in cw.ci_history(self.manager, self.server)}
        self.assertIn(('장애', t['number']), kinds); self.assertIn(('변경', c['number']), kinds)
        self.assertEqual(cw.ci_history(self.employee, self.server)[0]['kind'], '장애')  # the requester sees only their own ticket
        self.client.force_login(self.manager.user)
        page = self.client.get(f'/cis/{self.server.id}').content.decode()
        self.assertIn('프로세스 이력', page); self.assertIn(t['number'], page); self.assertIn('변경 예정', page); self.assertIn('Mail-2', page)
        page = self.client.get(f'/work/changes/{c["id"]}').content.decode()
        self.assertIn('유형별 프로세스 · 작업지시', page); self.assertIn(w['number'], page); self.assertIn('구성정보 변경(예정)', page)
        self.assertIn('data-command="wo_create"', page); self.assertIn('data-command="wo_ci"', page)
        page = self.client.get('/work/change-tasks').content.decode()
        self.assertIn(w['number'], page)
        page = self.client.get(f'/work/change-tasks/{w["id"]}').content.decode()
        self.assertIn('패키지 업데이트 후 재부팅', page); self.assertIn(c['number'], page)
        self.client.force_login(self.cab.user)
        self.assertIn('변경 유형별 프로세스', self.client.get('/work/changes').content.decode())

    def test_replay_rechecks_work_order_access(self):
        c = self.scheduled()
        w = self.order(c, assignee_ids=[str(self.manager.id)])['work_orders'][0]
        d = Delegation.objects.create(organization=self.org, person=self.manager, delegate=self.other_agent, starts_at=timezone.now() - timedelta(minutes=1),
                                      ends_at=timezone.now() + timedelta(hours=8), reason='휴가', created_by=self.manager)
        key = uuid.uuid4().hex
        body = {'action': 'START', 'expected_version': w['version']}
        self.call(self.other_agent, f'/api/v1/work-orders/{w["id"]}/actions', body, key=key)
        d.active = False; d.save()
        self.call(self.other_agent, f'/api/v1/work-orders/{w["id"]}/actions', body, 403, key=key)

    def test_review_fixes_row_restriction_and_attribute_namespace(self):
        c = self.scheduled()
        # an attribute key that collides with a core field stays in the CMDB attribute namespace
        c = self.plan(c, attribute='attributes.name', value='메일서버-별칭')
        self.client.force_login(self.agent.user)
        self.assertIn('attributes.os', self.client.get(f'/work/changes/{c["id"]}').content.decode())
        self.finish(c)
        self.server.refresh_from_db()
        self.assertEqual((self.server.name, self.server.attributes['name']), ('Mail', '메일서버-별칭'))
        # ROW restriction on WORK_ORDER hides orders from the native list, detail and actions
        c2 = self.scheduled()
        w = self.order(c2, assignee_ids=[str(self.agent.id)])['work_orders'][0]
        self.call(self.admin, '/api/v1/object-config/WORK_ORDER/restriction', dict(code='HIDE_WO', kind='ROW', roles=['AGENT'],
                  condition={'field': 'title', 'op': 'eq', 'value': 'OS 업그레이드 작업'}, active=True, expected_version=0, reason='제한'))
        self.assertEqual(self.call(self.agent, '/api/v1/work-orders', method='get')['items'], [])
        self.call(self.agent, f'/api/v1/work-orders/{w["id"]}', expected=404, method='get')

    # ---------------------------------------------------------- Y/N question and workflow settings (ADR-063)

    def answer(self, person, c, value, expected=200):
        return self.call(person, f'/api/v1/itsm/changes/{c["id"]}/decisions', {'action': 'WORK_ORDER', 'value': value}, expected)

    def rules(self, **types):
        """Publishes the standard change workflow with work order modes per change type."""
        from . import process_engine as engine, stage_actions as sa
        d, _ = sa.install(self.manager, 'CHANGE', '표준', uuid.uuid4())
        for n in d.draft['nodes']:
            if n.get('status') in ('SCHEDULED', 'IMPLEMENTING'): n['stage_actions']['WORK_ORDER']['types'] = types
            elif 'WORK_ORDER' in n.get('stage_actions', {}): n['stage_actions']['WORK_ORDER']['types'] = {k: 'OPTIONAL' if v == 'REQUIRED' else v for k, v in types.items()}
        graph = engine.validate(self.manager, 'WORKFLOW', d.draft)
        engine.publish_version(self.manager, d, graph, engine.digest(graph), self.cab, 'x', uuid.uuid4())

    def test_answer_reveals_orders_and_holds_completion(self):
        c = self.scheduled()
        self.answer(self.agent, c, False)
        self.order(c, 409)
        self.answer(self.agent, c, True)
        out = self.act(self.agent, c, 'COMPLETE', 409, outcome='SUCCESSFUL')
        self.assertEqual(out['error']['code'], 'WORK_ORDER_MISSING')
        orders = self.order(c, assignee_ids=[str(self.agent.id), str(self.manager.id)])['work_orders']
        self.answer(self.agent, c, False, 409)  # open work orders
        for w, person in zip(orders, (self.agent, self.manager)):
            self.assertEqual(self.act(self.agent, self.fresh(c), 'COMPLETE', 409, outcome='SUCCESSFUL')['error']['code'], 'WORK_ORDERS_OPEN')
            self.work(person, self.work(person, w, 'START'), 'DONE', result='완료')
        self.act(self.agent, self.fresh(c), 'COMPLETE', outcome='SUCCESSFUL')
        page = self.call(self.agent, f'/work/changes/{self.act(self.agent, self.new_change(), "SUBMIT")["id"]}', method='get').content.decode()
        self.assertIn('작업 지시 여부', page); self.assertIn('data-choice="WORK_ORDER"', page); self.assertIn('작업 지시 추가', page)

    def test_required_optional_or_off_per_change_type(self):
        self.rules(NORMAL='REQUIRED', EMERGENCY='OFF', STANDARD='OPTIONAL')
        c = self.scheduled()
        self.assertEqual(c['process']['work_order_mode'], 'REQUIRED')
        self.answer(self.agent, c, False, 409)
        self.assertIn(self.act(self.agent, c, 'COMPLETE', 409, outcome='SUCCESSFUL')['error']['code'], ('ACTION_REQUIRED', 'WORK_ORDER_MISSING'))
        w = self.order(c, assignee_ids=[str(self.agent.id)])['work_orders'][0]
        self.work(self.agent, w, 'CANCEL', reason='x')
        self.act(self.agent, self.fresh(c), 'COMPLETE', 409, outcome='SUCCESSFUL')
        # the workflow wins over the control of the change type in both directions
        self.order(self.act(self.agent, self.new_change('EMERGENCY'), 'SUBMIT'), 409)
        c = self.act(self.agent, self.new_change('STANDARD'), 'SUBMIT')
        self.order(c)
