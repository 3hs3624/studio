"""Releases, work orders and work templates of the standard process (ADR-070)."""
from datetime import timedelta

from django.db import IntegrityError, transaction
from django.utils import timezone

from . import change_work as cw, release_rules as rules, stage_actions as sa, standard_process
from .models import (ChangeFreeze, ChangeHistory, ChangeRequest, ChangeWorkOrder, Notification, ProcessLink, RecordReturn, Release, Ticket, WorkTemplate)
from .test_catalog import VALUES, CatalogFixtures
from .test_change_standard import ChangeBase
from .test_change_work import iso


class ReleaseBase(ChangeBase):
    def package(self, key):
        """Settings and stage actions as the standard package publishes them."""
        from unittest import mock
        self.standard(key)
        offered, built_in = {n['status']: n['stage_actions'] for n in standard_process.workflow(key)['nodes'] if n['type'] == 'STAGE'}, sa._built_in
        patch = mock.patch.object(sa, '_built_in', lambda organization, k: offered if k == key else built_in(organization, k))
        patch.start(); self.addCleanup(patch.stop)

    def release(self, changes=1, status='SCHEDULED', **data):
        body = dict(dict(name='12월 정기 배포', planned_start=iso(-1), planned_end=iso(4)), **data)
        r = Release.objects.get(id=self.ok(self.post(self.manager, '/api/v1/releases', body), 201)['id'])
        for _ in range(changes):
            c = self.change()
            ChangeRequest.objects.filter(id=c.id).update(status=status, planned_start=timezone.now(), planned_end=timezone.now() + timedelta(hours=1))
            r.refresh_from_db()
            self.ok(self.post(self.manager, f'/api/v1/releases/{r.id}/changes', dict(change_id=str(c.id), expected_version=r.row_version)))
        r.refresh_from_db()
        return r

    def step(self, actor, r, action, expected=200, code=None, **data):
        r.refresh_from_db()
        out = self.ok(self.post(actor, f'/api/v1/releases/{r.id}/actions', dict(action=action, expected_version=r.row_version, **data)), expected)
        if code: self.assertEqual(out['error']['code'], code, out)
        r.refresh_from_db()
        return out

    def order(self, actor, kind, obj, expected=201, code=None, **data):
        obj.refresh_from_db()
        body = dict(dict(title='배포 작업', instructions='패키지 설치', group_id=str(self.group.id), planned_start=iso(-1), planned_end=iso(1), expected_version=obj.row_version), **data)
        out = self.ok(self.post(actor, f'/api/v1/{kind}/{obj.id}/work-orders', body), expected)
        if code: self.assertEqual(out['error']['code'], code, out)
        return ChangeWorkOrder.objects.get(id=out['work_orders'][0]['id']) if expected == 201 else out

    def work(self, actor, w, action, expected=200, **data):
        w.refresh_from_db()
        out = self.ok(self.post(actor, f'/api/v1/work-orders/{w.id}/actions', dict(action=action, expected_version=w.row_version, **data)), expected)
        w.refresh_from_db()
        return out

    def finish(self, w):
        self.work(self.agent, w, 'START')
        self.work(self.agent, w, 'DONE', result='완료', outcome='SUCCESS')


class DefaultReleaseTests(ReleaseBase):
    def test_product_default_keeps_the_short_path(self):
        r = self.release()
        self.step(self.manager, r, 'BUILD')
        self.assertEqual(rules.actions(self.manager, r), ['DEPLOY', 'CANCEL'])
        self.step(self.manager, r, 'DEPLOY')
        self.assertEqual(rules.actions(self.manager, r), ['CLOSE'])
        self.step(self.manager, r, 'CLOSE', 409, 'CHANGES_OPEN')
        r.changes.update(status='CLOSED')
        self.step(self.manager, r, 'CLOSE')
        self.assertEqual(r.status, 'CLOSED')
        self.client.force_login(self.manager.user)
        page = self.client.get(f'/work/releases/{r.id}').content.decode()
        self.assertNotIn('배포 승인', page)  # unused stages are left out of the stepper

    def test_work_orders_are_off_until_the_workflow_offers_them(self):
        r = self.release(); self.step(self.manager, r, 'BUILD')
        self.order(self.manager, 'releases', r, 409, 'WORK_ORDERS_DISABLED')


class StandardReleaseTests(ReleaseBase):
    def setUp(self):
        super().setUp()
        self.package('RELEASE')

    def tested(self, **data):
        r = self.release(**data)
        self.step(self.manager, r, 'BUILD'); self.step(self.manager, r, 'BUILT')
        self.step(self.manager, r, 'TESTED', test_result='PASS', test_notes='회귀 시험 120건 통과')
        return r

    def test_full_path(self):
        r = self.release()
        self.step(self.manager, r, 'BUILD')
        self.assertEqual(rules.actions(self.manager, r), ['BUILT', 'CANCEL'])
        self.step(self.manager, r, 'BUILT')
        self.step(self.manager, r, 'TESTED', 422, 'INVALID_FIELD', test_result='PASS')
        self.step(self.manager, r, 'TESTED', test_result='FAIL', test_notes='로그인 실패')
        self.assertEqual((r.status, r.test_result), ('BUILD', 'FAIL'))
        self.step(self.manager, r, 'BUILT')
        self.assertEqual(r.test_result, '')
        self.step(self.manager, r, 'TESTED', test_result='PASS', test_notes='통과')
        self.assertEqual(r.status, 'DEPLOY_APPROVAL')
        self.assertIn(self.boss.id, self.heard('배포 승인 요청'))
        self.step(self.manager, r, 'APPROVE', 409, 'INVALID_TRANSITION')  # the owner may not approve
        self.step(self.boss, r, 'REJECT', 422)
        self.step(self.boss, r, 'REJECT', reason='성능 시험 누락')
        self.assertEqual(r.status, 'TESTING')
        self.assertEqual(RecordReturn.objects.get(object_key='RELEASE').reason, '성능 시험 누락')
        self.step(self.manager, r, 'TESTED', test_result='PASS', test_notes='성능 포함 통과')
        self.assertFalse(RecordReturn.objects.filter(ended_at__isnull=True).exists())
        self.step(self.boss, r, 'APPROVE')
        self.assertEqual((r.status, r.approved_by_id), ('DEPLOYMENT', self.boss.id))
        self.step(self.manager, r, 'DEPLOYED', 409, 'ACTION_REQUIRED', outcome='SUCCESSFUL')  # REL-06: work orders are required
        w = self.order(self.manager, 'releases', r)
        self.step(self.manager, r, 'DEPLOYED', 409, 'WORK_ORDERS_OPEN', outcome='SUCCESSFUL')
        self.finish(w)
        self.step(self.manager, r, 'DEPLOYED', 422, 'INVALID_OUTCOME', outcome='SUCCESSFUL', backout_performed=True)
        self.step(self.manager, r, 'DEPLOYED', 422, 'INVALID_FIELD', outcome='FAILED')
        self.step(self.manager, r, 'DEPLOYED', outcome='SUCCESSFUL')
        self.assertEqual((r.status, r.actual_start, r.actual_end), ('DEPLOY_REVIEW', w.actual_start, w.actual_end))
        self.step(self.manager, r, 'FINISH', 409, 'CHANGES_OPEN', review_notes='정상')
        r.changes.update(status='CLOSED')
        self.step(self.manager, r, 'FINISH', 422)
        self.step(self.manager, r, 'FINISH', review_notes='정상')
        self.assertEqual((r.status, r.review_notes), ('CLOSED', '정상'))

    def test_plan_needs_the_window_and_a_change(self):
        r = self.release(changes=0, planned_start=None, planned_end=None)
        self.step(self.manager, r, 'BUILD', 409, 'RELEASE_EMPTY')
        r = self.release(planned_start=None, planned_end=None)
        self.step(self.manager, r, 'BUILD', 422, 'WINDOW_REQUIRED')

    def test_approval_waits_for_changes_and_freezes(self):
        r = self.release(status='APPROVAL')
        self.step(self.manager, r, 'BUILD'); self.step(self.manager, r, 'BUILT')
        self.step(self.manager, r, 'TESTED', 409, 'CHANGES_NOT_READY', test_result='PASS', test_notes='통과')
        r.changes.update(status='SCHEDULED')
        freeze = ChangeFreeze.objects.create(organization=self.org, name='연말 동결', starts_at=timezone.now() - timedelta(days=1), ends_at=timezone.now() + timedelta(days=1), reason='마감', active=True, updated_by=self.manager)
        self.step(self.manager, r, 'TESTED', 409, 'CHANGE_FREEZE', test_result='PASS', test_notes='통과')
        ChangeFreeze.objects.filter(id=freeze.id).update(active=False)
        self.step(self.manager, r, 'TESTED', test_result='PASS', test_notes='통과')
        ChangeFreeze.objects.filter(id=freeze.id).update(active=True)
        self.step(self.boss, r, 'APPROVE', 409, 'CHANGE_FREEZE')  # it is checked again when the approver decides
        Release.objects.filter(id=r.id).update(type='EMERGENCY')
        self.step(self.boss, r, 'APPROVE', 409, 'CHANGE_FREEZE')  # an emergency release is stopped too
        ChangeFreeze.objects.filter(id=freeze.id).update(active=False)
        self.step(self.boss, r, 'APPROVE')

    def test_deployment_waits_for_its_time_and_cannot_be_cancelled_after_it(self):
        r = self.tested(planned_start=iso(5), planned_end=iso(8))
        self.step(self.boss, r, 'APPROVE')
        w = self.order(self.manager, 'releases', r)
        self.work(self.agent, w, 'START', 409)
        self.assertIn('CANCEL', rules.actions(self.manager, r))
        Release.objects.filter(id=r.id).update(planned_start=timezone.now() - timedelta(minutes=1)); r.refresh_from_db()
        self.assertNotIn('CANCEL', rules.actions(self.manager, r))
        self.work(self.agent, w, 'START')

    def test_cancel_ends_open_work(self):
        r = self.release(); self.step(self.manager, r, 'BUILD')
        w = self.order(self.manager, 'releases', r)
        self.step(self.manager, r, 'CANCEL', reason='범위 변경')
        w.refresh_from_db()
        self.assertEqual(w.status, 'CANCELLED')

    def test_failed_deployment_makes_an_incident(self):
        r = self.tested(); self.step(self.boss, r, 'APPROVE')
        self.finish(self.order(self.manager, 'releases', r))
        self.assertEqual(sa.rule('RELEASE', r, 'INCIDENT', 'DEPLOY_REVIEW'), None)
        self.step(self.manager, r, 'DEPLOYED', outcome='FAILED', outcome_notes='서비스 기동 실패', backout_performed=True)
        out = self.post(self.manager, f'/api/v1/itsm/releases/{r.id}/transfer', dict(to='INCIDENT', reason='복구 필요', impact=1, urgency=1, expected_version=r.row_version))
        self.ok(out, 201)
        link = ProcessLink.objects.get(source_key='RELEASE')
        found = Ticket.objects.get(id=link.target_id)
        self.assertIn('서비스 기동 실패', found.description)
        self.assertEqual([x.ci_id for x in found.resources.all()], [self.server.id])

    def test_owner_change_and_approvals_page(self):
        r = self.release()
        self.ok(self.post(self.manager, f'/api/v1/releases/{r.id}/update', dict(owner_id=str(self.agent.id), expected_version=r.row_version)), 422)
        self.ok(self.post(self.manager, f'/api/v1/releases/{r.id}/update', dict(owner_id=str(self.boss.id), expected_version=r.row_version)))
        self.assertIn(self.boss.id, self.heard('릴리스 책임자 지정'))
        self.step(self.manager, r, 'BUILD'); self.step(self.manager, r, 'BUILT'); self.step(self.manager, r, 'TESTED', test_result='PASS', test_notes='통과')
        self.assertEqual(([x.id for x in rules.waiting(self.manager)], list(rules.waiting(self.boss))), ([r.id], []))
        self.client.force_login(self.manager.user)
        page = self.client.get('/tasks/approvals')
        self.assertContains(page, r.number) if page.status_code == 200 else self.fail(page.status_code)
        page = self.client.get(f'/work/releases/{r.id}').content.decode()
        for text in ('배포 승인', '승인 반려', '시험 · 배포 결과', '통과'): self.assertIn(text, page)

    def test_every_work_order_has_one_parent(self):
        r = self.release(); self.step(self.manager, r, 'BUILD')
        w = self.order(self.manager, 'releases', r)
        for change in (dict(release=None), dict(change=r.changes.first())):
            with self.assertRaises(IntegrityError), transaction.atomic(): ChangeWorkOrder.objects.filter(id=w.id).update(**change)


class WorkOrderTests(ReleaseBase):
    def setUp(self):
        super().setUp()
        self.package('RELEASE')
        self.r = self.release(); self.step(self.manager, self.r, 'BUILD')

    def make(self, title, **data): return self.order(self.manager, 'releases', self.r, title=title, **data)

    def test_predecessors(self):
        a, b = self.make('백업'), self.make('중지', position=2)
        c = self.make('배포', position=3, before_ids=[str(a.id), str(b.id)], assignee_ids=[str(self.agent.id)])
        self.work(self.agent, c, 'START', 409)
        self.finish(a)
        self.assertNotIn(self.agent.id, self.heard('선행 작업 완료'))
        self.work(self.manager, b, 'CANCEL', reason='필요 없음')
        self.work(self.agent, c, 'START')
        self.assertEqual(self.ok(self.client.get(f'/api/v1/work-orders/{c.id}'))['waiting_for'], [])

    def test_followers_hear_and_circles_are_refused(self):
        a = self.make('백업')
        b = self.make('배포', before_ids=[str(a.id)], assignee_ids=[str(self.agent.id)])
        out = self.ok(self.post(self.manager, f'/api/v1/work-orders/{a.id}/arrange', dict(before_ids=[str(b.id)], expected_version=a.row_version)), 409)
        self.assertEqual(out['error']['code'], 'WORK_ORDER_CYCLE')
        self.ok(self.post(self.manager, f'/api/v1/work-orders/{a.id}/arrange', dict(before_ids=[str(a.id)], expected_version=a.row_version)), 409)
        self.ok(self.post(self.manager, f'/api/v1/work-orders/{b.id}/arrange', dict(position=1000, expected_version=b.row_version)), 422)
        self.ok(self.post(self.manager, f'/api/v1/work-orders/{b.id}/arrange', dict(position=999, expected_version=b.row_version)))
        self.work(self.manager, a, 'START'); self.work(self.manager, a, 'DONE', result='완료', outcome='SUCCESS')
        self.assertIn(self.agent.id, self.heard('선행 작업 완료'))

    def test_schedule_is_required_and_the_number_is_limited(self):
        self.order(self.manager, 'releases', self.r, 422, 'WINDOW_REQUIRED', planned_end=None)
        with self.settings():
            from . import work_bundles as wb
            before, wb.MAX_WORK = wb.MAX_WORK, 1
            try:
                self.make('하나')
                self.order(self.manager, 'releases', self.r, 409, 'LIMIT_EXCEEDED')
            finally: wb.MAX_WORK = before

    def test_operating_policies_of_work_orders(self):
        from .test_policies import in_force
        a = self.make('백업')
        in_force(self.org, self.manager, 'work.orders', max_orders=2)
        in_force(self.org, self.manager, 'work.give_back', use='OFF')
        w = self.make('배포', assignee_ids=[str(self.agent.id)])
        self.work(self.agent, w, 'GIVE_BACK', 409, reason='권한이 없음')
        self.make('확인', expected=409)
        # the record existed before predecessors were switched off, so it keeps them
        in_force(self.org, self.manager, 'work.before', before=0)
        self.ok(self.post(self.manager, f'/api/v1/work-orders/{w.id}/arrange', dict(before_ids=[str(a.id)], expected_version=w.row_version)))
        in_force(self.org, self.manager, 'work.before', at=a.release.created_at, before=0)
        out = self.ok(self.post(self.manager, f'/api/v1/work-orders/{w.id}/arrange', dict(before_ids=[str(a.id)], expected_version=w.row_version + 1)), 409)
        self.assertEqual(out['error']['code'], 'POLICY_OFF')

    def test_give_back_and_cancel(self):
        w = self.make('배포', assignee_ids=[str(self.agent.id)])
        self.work(self.agent, w, 'START')
        self.work(self.manager, w, 'CANCEL', 409, reason='중단')  # started work is not cancelled
        self.work(self.agent, w, 'GIVE_BACK', 422)
        self.work(self.agent, w, 'GIVE_BACK', reason='권한이 없음')
        self.assertEqual((w.status, w.assignee_id, w.actual_start), ('OPEN', None, None))
        self.assertTrue(ChangeHistory.objects.filter(object_key='RELEASE', object_id=self.r.id, reason__contains='그룹에 되돌림').exists())
        self.work(self.manager, w, 'CANCEL', reason='중단')

    def test_templates(self):
        a = self.make('백업', instructions='전체 백업')
        self.make('배포', position=2, before_ids=[str(a.id)])
        body = dict(object='RELEASE', name='표준 배포', from_id=str(self.r.id), expected_version=0)
        self.ok(self.post(self.agent, '/api/v1/work-templates', body), 403)
        t = self.ok(self.post(self.manager, '/api/v1/work-templates', body), 201)
        self.assertEqual([(x['title'], x['after'], x['length']) for x in t['items']], [('백업', [], 120), ('배포', [1], 120)])
        self.ok(self.post(self.manager, '/api/v1/work-templates', body), 409)
        r = self.release(); self.step(self.manager, r, 'BUILD')
        out = self.ok(self.post(self.manager, f'/api/v1/releases/{r.id}/work-templates', dict(template_id=t['id'], expected_version=r.row_version)), 201)
        first, second = out['work_orders']
        self.assertEqual((second['title'], [x['id'] for x in second['before']], second['group']['id']), ('배포', [first['id']], str(self.group.id)))
        self.assertTrue(first['planned_start'] and first['planned_end'])
        self.client.force_login(self.manager.user)
        self.assertContains(self.client.get('/work/change-tasks'), '표준 배포')
        loop = [dict(title='가', instructions='가', group=self.group.code, after=[2]), dict(title='나', instructions='나', group=self.group.code, after=[1])]
        self.ok(self.post(self.manager, '/api/v1/work-templates', dict(object='RELEASE', name='순환', items=loop, expected_version=0)), 422)
        self.ok(self.post(self.manager, f'/api/v1/work-templates/{t["id"]}', dict(name='표준 배포', active=False, expected_version=1)))
        r.refresh_from_db()
        self.ok(self.post(self.manager, f'/api/v1/releases/{r.id}/work-templates', dict(template_id=t['id'], expected_version=r.row_version)), 404)

    def test_screens(self):
        w = self.make('배포')
        self.client.force_login(self.manager.user)
        page = self.client.get(f'/work/releases/{self.r.id}').content.decode()
        for text in ('작업 지시', w.number, '선행 작업', '작업 묶음으로 저장', '빌드완료'): self.assertIn(text, page)
        page = self.client.get(f'/work/change-tasks/{w.id}').content.decode()
        for text in ('순서 · 일정 변경', self.r.number, '릴리스 보기'): self.assertIn(text, page)
        self.assertContains(self.client.get('/work/change-tasks'), self.r.number)


class RequestWorkTests(ReleaseBase):
    """하위 작업 of a service request (SR-13)."""
    def setUp(self):
        super().setUp()
        self.package('SERVICE_REQUEST')
        data = CatalogFixtures.publication.__func__(type(self), approval_required=False, approver_id=None)
        self.item = self.ok(self.post(self.manager, '/api/v1/catalog/versions', data), 201)

    def request(self):
        out = self.ok(self.post(self.employee, '/api/v1/requests', dict(catalog_version_id=self.item['catalog_version_id'], values=VALUES)), 201)
        return Ticket.objects.get(id=out['id'])

    def move(self, actor, t, action, expected=200, code=None, **data):
        t.refresh_from_db()
        out = self.ok(self.post(actor, f'/api/v1/requests/{t.id}/actions', dict(action=action, expected_version=t.row_version, **data)), expected)
        if code: self.assertEqual(out['error']['code'], code, out)
        t.refresh_from_db()
        return out

    def received(self):
        t = self.request()
        self.move(self.agent, t, 'START', group_id=str(self.group.id), assignee_id=str(self.agent.id))
        return t

    def test_open_work_blocks_the_completion(self):
        t = self.received()
        self.order(self.employee, 'requests', t, 403)
        w = self.order(self.agent, 'requests', t)
        self.assertEqual((w.parent, w.parent_key), (t, 'SERVICE_REQUEST'))
        self.move(self.agent, t, 'FULFILL', 409, 'WORK_ORDERS_OPEN', reason='지급')
        self.client.force_login(self.agent.user)
        page = self.client.get(f'/portal/requests/{t.id}')
        self.assertContains(page, w.number); self.assertContains(page, '완료되지 않은 작업지시가 1건')
        self.client.force_login(self.employee.user)
        self.assertNotContains(self.client.get(f'/portal/requests/{t.id}'), w.number)  # the requester does not see how the work is split
        self.finish(w)
        self.move(self.agent, t, 'FULFILL', reason='지급')
        self.assertEqual(t.status, 'FULFILLED')

    def test_people_outside_do_not_see_it(self):
        w = self.order(self.agent, 'requests', self.received())
        self.assertTrue(cw.work_query(self.agent).filter(id=w.id).exists())
        self.assertTrue(cw.work_query(self.manager).filter(id=w.id).exists())
        self.assertFalse(cw.work_query(self.employee).filter(id=w.id).exists())
        self.assertFalse(cw.work_query(self.other_agent).filter(id=w.id).exists())
        self.assertFalse(cw.work_query(self.boss).filter(id=w.id).exists())  # a change manager has no business with requests

    def test_template_of_the_catalog_item_and_cancel(self):
        items = [dict(title='장비 준비', instructions='재고 확인', group=self.group.code), dict(title='설치', instructions='자리 설치', group=self.group.code, after=[1])]
        self.ok(self.post(self.manager, '/api/v1/work-templates', dict(object='SERVICE_REQUEST', name='노트북 지급', items=items, catalog_item_id=self.item['id'], expected_version=0)), 201)
        t = self.received()
        self.assertEqual([(w.title, w.predecessors.count()) for w in t.work_orders.order_by('position')], [('장비 준비', 0), ('설치', 1)])
        self.move(self.agent, t, 'CANCEL', reason='중복 신청')
        self.assertEqual(set(t.work_orders.values_list('status', flat=True)), {'CANCELLED'})


class PackageTests(ReleaseBase):
    def test_release_and_work_settings(self):
        graph = {key: {n['status']: n for n in standard_process.workflow(key)['nodes'] if n['type'] == 'STAGE'} for key in ('RELEASE', 'CHANGE', 'SERVICE_REQUEST')}
        self.assertEqual({st: n['settings']['button'] for st, n in graph['RELEASE'].items() if 'button' in n['settings']},
                         {'PLANNING': '계획완료', 'BUILD': '빌드완료', 'TESTING': '시험완료', 'DEPLOY_APPROVAL': '승인', 'DEPLOYMENT': '배포완료', 'DEPLOY_REVIEW': '검토완료'})
        self.assertEqual({st: n['stage_actions']['WORK_ORDER']['required'] for st, n in graph['RELEASE'].items() if 'WORK_ORDER' in n['stage_actions']},
                         {'BUILD': False, 'TESTING': False, 'DEPLOYMENT': True})
        self.assertEqual(graph['CHANGE']['SCHEDULED']['stage_actions']['WORK_ORDER']['types'], {'NORMAL': 'REQUIRED', 'EMERGENCY': 'REQUIRED', 'STANDARD': 'OPTIONAL'})
        self.assertIn('WORK_ORDER', graph['SERVICE_REQUEST']['IN_PROGRESS']['stage_actions'])
        self.assertEqual((graph['RELEASE']['BUILD']['fields']['build_version'], graph['RELEASE']['PLANNING']['fields']['build_version'], graph['RELEASE']['TESTING']['fields']['build_version']),
                         ('REQUIRED', 'HIDDEN', 'READ'))
