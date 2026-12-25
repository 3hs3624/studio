"""What the process standard adds to assets in use and to the check of configuration items (ADR-076)."""
import io
from datetime import timedelta
from unittest.mock import patch

from django.utils import timezone

from . import cmdb, my_work, resource_steps as steps, scheduler
from .models import (Asset, AuditEvent, AssetCustody, CICheck, CIRelation, CIReview, CommonCodeGroup, CommonCodeItem, ConfigurationItem, Department, DiscoverySource, Notification,
                     ReconciliationConflict)
from .test_policies import in_force
from .test_resource_knowledge_standard import ASSETS, CIS, AssetTests, Base
from .test_change_work import iso


class StepBase(Base):
    new_asset, _act = AssetTests.new_asset, AssetTests.act

    def policy(self, key, **values): return in_force(self.org, self.manager, key, timezone.now() - timedelta(days=30), **values)

    def act(self, a, action, expected=200, code=None, actor=None, **data):
        a.refresh_from_db()
        out = self.ok(self.post(actor or self.admin, f'{ASSETS}/{a.id}/actions', dict(dict(action=action, reason='처리', expected_version=a.row_version), **data)), expected)
        if code: self.assertEqual(out['error']['code'], code, out)
        a.refresh_from_db()
        return out

    def issued(self, **data):
        a = self.new_asset()
        self.act(a, 'ISSUE', person_id=str(self.employee.id), location='자리', **data)
        return a

    def item(self, number, **data): return ConfigurationItem.objects.create(organization=self.org, ci_no=number, name=data.pop('name', number), type=data.pop('type', 'SERVER'), **data)

    def told(self, person, what): return Notification.objects.filter(recipient=person, subject__startswith=f'[{what}]').count()


class AssetStepTests(StepBase):
    def test_nothing_new_without_the_policies(self):
        a = self.issued()
        self.assertEqual(a.status, 'IN_USE')
        self.act(a, 'REASSIGN', 409, person_id=str(self.peer.id))
        self.act(a, 'LOSE', 409, lost_at=iso(-1), actor=self.employee)
        self.act(a, 'RETIRE', 409)

    def test_a_delivery_is_checked_or_cancelled(self):
        self.package('ASSET')
        a = self.new_asset(verify=False)
        self.assertEqual(a.status, 'UNVERIFIED')
        self.act(a, 'ISSUE', 409, person_id=str(self.employee.id), location='x')
        self.act(a, 'CANCEL', 422, reason='')
        self.act(a, 'CANCEL', reason='주문과 다른 모델')
        self.assertEqual(a.status, 'CANCELLED')
        self.act(a, 'VERIFY', 409, location='창고')
        self.assertIn('입고 취소', self.page(self.admin, f'/assets/{a.id}'))
        self.assertEqual(self.new_asset().status, 'STOCK')  # the number is free again

    def test_the_next_user_confirms(self):
        self.policy('asset.reassign', use='ON')
        a = self.issued()
        self.act(a, 'REASSIGN', 422, 'INVALID_RECIPIENT', person_id=str(self.employee.id))
        self.act(a, 'REASSIGN', 403, actor=self.employee, person_id=str(self.peer.id))
        self.act(a, 'REASSIGN', person_id=str(self.peer.id), reason='업무 인계')
        old, new = AssetCustody.objects.filter(asset=a).order_by('created_at')
        self.assertEqual((old.person_id, bool(old.returned_at), new.person_id, new.returned_at, a.status), (self.employee.id, True, self.peer.id, None, 'IN_USE'))
        self.assertEqual(self.told(self.peer, '자산 인수 확인'), 1)
        self.assertIn('인수 확인 필요', self.page(self.peer, '/my-assets'))
        self.assertIn('인수 확인', self.page(self.peer, f'/assets/{a.id}'))
        self.act(a, 'ACCEPT', 403, actor=self.admin)
        self.act(a, 'MOVE', 403, actor=self.peer, location='내 자리')
        self.act(a, 'ACCEPT', actor=self.peer, reason='')
        new.refresh_from_db()
        self.assertEqual(new.accepted_by_id, self.peer.id)
        self.act(a, 'ACCEPT', 409, actor=self.peer)
        self.act(a, 'RETURN', location='창고')
        self.assertIn('사용자 변경', self.page(self.admin, f'/assets/{a.id}'))

    def test_a_lost_asset_is_found_or_retired(self):
        self.policy('asset.lost', use='ON', days=30)
        self.package('ASSET')
        a = self.issued()
        self.act(a, 'LOSE', 422, 'INVALID_DATE', lost_at=iso(5), actor=self.employee)
        self.act(a, 'LOSE', lost_at=iso(-3), reason='출장 중 분실', actor=self.employee)
        self.assertEqual((a.status, a.lost_note, self.told(self.admin, '자산 분실')), ('IN_USE', '출장 중 분실', 1))
        self.assertIn('출장 중 분실', self.page(self.admin, f'/assets/{a.id}'))
        self.act(a, 'RETURN', 409, location='창고')
        self.act(a, 'FOUND', 403, actor=self.employee)
        self.act(a, 'FOUND')
        self.assertIsNone(a.lost_at)
        self.act(a, 'LOSE', lost_at=iso(-3))
        self.assertIn(a.asset_no, self.page(self.admin, '/tasks/todo'))
        self.assertEqual(steps.times(), 0)
        later = timezone.now() + timedelta(days=30)
        self.assertEqual((steps.times(later), steps.times(later)), (1, 0))
        a.refresh_from_db()
        self.assertEqual(a.status, 'IN_USE')  # nobody retires it by itself
        self.act(a, 'RETIRE', reason='찾지 못함')
        self.assertEqual((a.status, a.custodian_id, AssetCustody.objects.filter(asset=a, returned_at__isnull=True).count()), ('RETIRED', None, 0))
        self.assertFalse(steps.tasks(self.admin).exists())
        self.assertIn('분실 신고', self.page(self.admin, f'/assets/{a.id}'))

    def test_the_day_of_return(self):
        self.policy('asset.return_notice', days=1)
        today = timezone.localdate()
        a = self.new_asset()
        self.act(a, 'ISSUE', 422, 'INVALID_DATE', person_id=str(self.employee.id), location='자리', return_due=str(today - timedelta(days=1)))
        self.act(a, 'ISSUE', person_id=str(self.employee.id), location='자리', return_due=str(today + timedelta(days=3)))
        self.assertIn(str(today + timedelta(days=3)), self.page(self.employee, '/my-assets'))
        self.assertEqual(steps.times(), 0)
        self.assertEqual((steps.times(timezone.now() + timedelta(days=2)), steps.times(timezone.now() + timedelta(days=2))), (1, 0))
        self.assertEqual(self.told(self.employee, '자산 반납 예정'), 1)

    def test_the_ci_goes_before_its_asset(self):
        self.package('ASSET')
        a = self.new_asset()
        item = self.item('SRV-1', asset=a)
        self.act(a, 'RETIRE', 409, 'ASSET_LINKED')
        ConfigurationItem.objects.filter(id=item.id).update(status='RETIRED')
        self.act(a, 'RETIRE')
        self.assertEqual(a.status, 'RETIRED')

    def test_repair_is_told_to_the_owners_of_the_ci(self):
        self.package('ASSET')
        a = self.issued()
        self.item('SRV-1', asset=a, owner_group=self.group)
        self.act(a, 'REPAIR')
        self.assertEqual(self.told(self.agent, '구성항목의 자산 수리'), 1)


class ImportTests(StepBase):
    HEAD = ['자산번호', '자산 이름', '보관 위치', '공개(예/아니오)']

    def book(self, *rows):
        from .xlsx import workbook
        f = io.BytesIO(workbook([('자산', [self.HEAD, *rows])])); f.name = 'assets.xlsx'
        return f

    def send(self, expected=200, **data):
        self.client.force_login(self.admin.user)
        r = self.client.post('/assets/import', data)
        self.assertEqual(r.status_code, expected)
        return r

    def test_good_rows_are_registered_and_bad_ones_explained(self):
        self.new_asset(asset_no='PC-1')
        r = self.send(file=self.book(['PC-1', 'a', '창고', ''], ['PC-2', '모니터', '창고', '예'], ['PC-3', '', '창고', ''], ['PC-4', 'b', '창고', '글쎄'], ['PC-2', '같은 번호', '창고', '']))
        self.assertEqual([x['state'] for x in r.context['result']], ['SKIP', 'NEW', 'ERROR', 'ERROR', 'SKIP'])
        self.assertIn('자산 이름 항목을 입력하십시오.', r.content.decode())
        self.assertEqual(Asset.objects.filter(asset_no__startswith='PC-').count(), 1)  # a check keeps nothing
        r = self.send(rows=r.context['payload'])
        self.assertEqual((r.context['done'], [x['state'] for x in r.context['result']]), (True, ['NEW']))
        self.assertTrue(Asset.objects.get(asset_no='PC-2').portal_visible)

    def test_who_may_use_it_and_what_it_refuses(self):
        self.assertIn('엑셀 일괄 등록', self.page(self.admin, '/assets'))
        self.assertNotIn('엑셀 일괄 등록', self.page(self.employee, '/assets'))
        self.page(self.employee, '/assets/import', 403)
        self.client.force_login(self.admin.user)
        from .xlsx import read
        self.assertEqual(read(self.client.get('/assets/import/template').content)['자산'][0][:3], self.HEAD[:3])
        self.assertIn('읽을 수 없습니다', self.send(file=io.BytesIO(b'not a workbook')).content.decode())
        self.policy('asset.import', use='OFF')
        self.page(self.admin, '/assets/import', 403)


class CiStepTests(StepBase):
    def save(self, item, expected=200, code=None, **data):
        item.refresh_from_db()
        out = self.ok(self.post(self.admin, f'{CIS}/{item.id}', dict(dict(reason='정정', expected_version=item.row_version), **data)), expected)
        if code: self.assertEqual(out['error']['code'], code, out)
        item.refresh_from_db()
        return out

    def test_a_retired_ci_leaves_its_asset_to_the_asset_managers(self):
        self.policy('ci.retire', retire_check='WARN', asset_days=14)
        a = self.new_asset()
        item, service = self.item('SRV-1', asset=a), self.item('SVC-1', type='SERVICE')
        CIRelation.objects.create(organization=self.org, source=service, target=item, type='DEPENDS_ON', created_by=self.admin)
        self.save(item, status='RETIRED')
        self.assertIn('SVC-1', AuditEvent.objects.filter(entity_id=item.id).latest('created_at').after_data['warning'])
        row = steps.task_row(steps.tasks(self.admin).get())
        self.assertEqual((row['status_label'], row['due']), ('구성항목 폐기 뒤 처리', item.retired_at + timedelta(days=14)))
        self.assertEqual(sum(qs.count() for qs, build in my_work.todo(self.admin) if build is steps.task_row), 1)
        self.act(a, 'MOVE', location='폐기 대기')
        self.assertFalse(steps.tasks(self.admin).exists())

    def test_a_change_retires_a_ci_the_same_way(self):
        import uuid
        from .change_work import settle_ci_updates
        from .models import ChangeCIUpdate
        self.policy('ci.retire', retire_check='WARN', asset_days=14)
        item, c = self.item('SRV-1', asset=self.new_asset()), self.change()
        ChangeCIUpdate.objects.create(organization=self.org, change=c, ci=item, attribute='status', baseline='ACTIVE', proposed='RETIRED', created_by=self.admin)
        c.status, c.outcome = 'CLOSED', 'SUCCESSFUL'
        settle_ci_updates(self.manager, c, uuid.uuid4())
        item.refresh_from_db()
        self.assertEqual((item.status, bool(item.retired_at), self.told(self.admin, '구성항목 폐기')), ('RETIRED', True, 1))
        self.assertTrue(steps.tasks(self.admin).exists())

    def test_one_ci_for_one_asset(self):
        a = self.new_asset()
        first, second = self.item('SRV-1', asset=a), self.item('SRV-2')
        self.save(second, asset_id=str(a.id))  # the product's default
        self.save(second, asset_id=None)
        self.package('CI')
        self.save(second, 409, 'ASSET_LINKED', asset_id=str(a.id))
        self.save(first, asset_id=str(a.id))

    def test_a_stopped_item_is_out_of_the_impact(self):
        base, app, off = self.item('DB'), self.item('APP'), self.item('OLD', status='INACTIVE')
        for x in (app, off): CIRelation.objects.create(organization=self.org, source=x, target=base, type='DEPENDS_ON', created_by=self.admin)
        self.assertEqual(cmdb.impacted_ids(self.org, [base.id]), {app.id})
        self.assertEqual([n['ci_no'] for n in cmdb.impact(self.admin, base)['nodes']], ['APP'])

    def test_an_organization_adds_a_kind_of_relation(self):
        a, b = self.item('A'), self.item('B')
        add = dict(action='ADD', source_id=str(a.id), target_id=str(b.id), type='BACKS_UP', reason='백업')
        self.ok(self.post(self.admin, '/api/v1/cmdb/relations', add), 422)
        group = CommonCodeGroup.objects.create(organization=self.org, code=cmdb.RELATION_GROUP, name='구성항목 관계')
        CommonCodeItem.objects.create(organization=self.org, group=group, code='BACKS_UP', label='백업 대상')
        self.assertEqual(self.ok(self.post(self.admin, '/api/v1/cmdb/relations', add), 201)['label'], '백업 대상')
        self.ok(self.post(self.admin, '/api/v1/cmdb/relations', dict(add, source_id=str(b.id), target_id=str(a.id))), 409)  # it carries an impact, so no circle
        self.assertIn('백업 대상', self.page(self.admin, f'/work/cmdb/cis/{a.id}'))


class CollectTests(StepBase):
    def setUp(self):
        super().setUp()
        DiscoverySource.objects.create(organization=self.org, code='SCAN', name='자동 수집', priority=50, updated_by=self.admin)

    def collect(self, *records, **extra): return self.ok(self.post(self.admin, '/api/v1/cmdb/reconcile', dict(source='SCAN', records=list(records), reason='수집', **extra)), None)

    def ok(self, response, status=200):
        if status is None:
            self.assertIn(response.status_code, (200, 201), response.content.decode())
            return response.json()
        return super().ok(response, status)

    def open(self, kind): return ReconciliationConflict.objects.filter(kind=kind, status='OPEN')

    def decide(self, c, decision='ACCEPT', expected=200, **data): return self.ok(self.post(self.admin, f'/api/v1/cmdb/conflicts/{c.id}', dict(decision=decision, expected_version=c.row_version, reason='확인', **data)), expected)

    def test_a_collection_only_lists_what_differs(self):
        self.policy('ci.collect', apply='LIST')
        web, db = self.item('WEB', name='웹', attributes={'os': 'Linux'}), self.item('DB')
        found = dict(ci_no='WEB', name='웹', type='SERVER', attributes={'os': 'Windows'}, relations=[dict(type='RUNS_ON', target_ci_no='DB')])
        self.collect(found, dict(ci_no='NEW-1', name='새 서버', type='SERVER'), dict(ci_no='DB', name='DB', type='SERVER'), dict(name='형식 오류'), dry_run=True)
        self.assertFalse(ReconciliationConflict.objects.exists())
        for _ in range(2): self.collect(found, dict(ci_no='NEW-1', name='새 서버', type='SERVER'), dict(ci_no='DB', name='DB', type='SERVER'), dict(ci_no='X-1', relations='형식 오류'))
        web.refresh_from_db(); db.refresh_from_db()
        self.assertEqual((web.attributes, CIRelation.objects.count(), ConfigurationItem.objects.filter(ci_no='NEW-1').exists(), db.status), ({'os': 'Linux'}, 0, False, 'ACTIVE'))
        self.assertEqual([self.open(k).count() for k in ('ATTRIBUTE', 'RELATION', 'NEW', 'FAILED')], [1, 1, 1, 1])
        self.assertGreater(self.told(self.admin, '대사 차이'), 0)
        page = self.page(self.admin, '/work/cmdb')
        for text in ('새 서버', '수집 실패', '관계 차이'): self.assertIn(text, page)
        for kind in ('ATTRIBUTE', 'RELATION', 'NEW', 'FAILED'): self.decide(self.open(kind).get())
        web.refresh_from_db()
        self.assertEqual((web.attributes['os'], CIRelation.objects.get().target_id, ConfigurationItem.objects.get(ci_no='NEW-1').name), ('Windows', db.id, '새 서버'))

    def test_a_controlled_value_still_needs_a_change(self):
        self.policy('ci.collect', apply='LIST')
        self.package('CI')
        self.item('WEB', attributes={'os': 'Linux'})
        self.collect(dict(ci_no='WEB', name='WEB', type='SERVER', attributes={'os': 'Windows'}))
        c = self.open('ATTRIBUTE').get()
        self.decide(c, expected=409)
        self.decide(c, 'REJECT')

    def test_the_round_of_a_period(self):
        ConfigurationItem.objects.update(status='RETIRED')
        a, b, c, d = (self.item(x) for x in 'ABCD')
        self.assertEqual(steps.reviews(), 0)
        self.policy('ci.review', months='3', days=14)
        self.assertEqual((steps.reviews(), steps.reviews()), (1, 0))
        review = CIReview.objects.get()
        self.assertEqual((review.total, review.due_on, self.told(self.admin, '구성 정보 확인 시작')), (4, timezone.localdate() + timedelta(days=14), 1))
        check = lambda x, expected=200, **data: self.ok(self.post(self.admin, f'{CIS}/{x.id}/check', data), expected)
        check(a, result='SAME')
        check(b, 422, result='DIFFERENT')
        check(b, result='DIFFERENT', reason='메모리 용량이 다름')
        self.collect(dict(ci_no='B', name='B', type='SERVER'), dict(ci_no='C', name='C', type='SERVER'))
        self.assertEqual(set(CICheck.objects.values_list('ci__ci_no', 'result')), {('A', 'SAME'), ('B', 'DIFFERENT'), ('C', 'SAME')})
        page = self.page(self.admin, '/work/cmdb')
        for text in ('확인하지 않은 구성항목 (1)', review.period, '메모리 용량이 다름'): self.assertIn(text, page)
        self.assertIn('ci-check', self.page(self.admin, f'/work/cmdb/cis/{a.id}'))
        with patch('django.utils.timezone.now', return_value=timezone.now() + timedelta(days=15)): self.assertGreaterEqual(steps.reviews(), 1)
        review.refresh_from_db()
        out = steps.review_data(review)
        self.assertEqual((out['closed'], out['results'], out['differences'], out['accuracy'], out['checked']), (True, dict(SAME=2, DIFFERENT=1, MISSING=1, FAILED=0), 2, 50.0, 3))
        self.assertEqual((self.open('MISSING').get().ci_id, self.open('CHECK').get().ci_id), (d.id, b.id))
        self.decide(self.open('MISSING').get())
        d.refresh_from_db()
        self.assertEqual(d.status, 'ACTIVE')  # the answer is recorded; the register changes by its own commands

    def test_a_manager_starts_and_ends_a_round(self):
        go = lambda expected, **data: self.ok(self.post(self.admin, '/api/v1/cmdb/review', data), expected)
        go(409, action='START')
        self.policy('ci.review', months='1', days=5)
        out = go(200, action='START')
        go(409, action='FINISH', expected_version=out['version'] + 1)
        self.assertTrue(go(200, action='FINISH', expected_version=out['version'])['closed'])
        go(409, action='START')  # once in a period
        self.client.force_login(self.agent.user)
        self.assertEqual(self.client.get('/api/v1/cmdb/review').json()['items'][0]['period'], out['period'])
        self.assertTrue({'ASSET_TIMES', 'CI_REVIEWS'} <= set(scheduler.JOBS))
