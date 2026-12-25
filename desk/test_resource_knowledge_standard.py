"""Configuration items, assets and knowledge of the standard process (ADR-070)."""
from datetime import timedelta

from django.db import IntegrityError, transaction
from django.utils import timezone

from . import knowledge_rules as kr, resource_rules as rr, scheduler
from .models import (Asset, AssetCustody, AssetHistory, CIRelation, ConfigurationItem, Department, KnowledgeArticle, Membership,
                     RecordReturn, RoleGrant, Ticket)
from .test_release_standard import ReleaseBase
from .test_catalog import VALUES, CatalogFixtures

KB, ASSETS, CIS = '/api/v1/knowledge', '/api/v1/assets', '/api/v1/cmdb/cis'


class Base(ReleaseBase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        for role in ('ASSET_MANAGER', 'CONFIGURATION_MANAGER'):
            RoleGrant.objects.get_or_create(organization=cls.org, person=cls.admin, role=role)

    def page(self, actor, url, expected=200):
        self.client.force_login(actor.user)
        r = self.client.get(url)
        self.assertEqual(r.status_code, expected, url)
        return r.content.decode()


class KnowledgeTests(Base):
    def article(self, actor=None, **data):
        body = dict(dict(kind='FAQ', title='VPN 접속 오류', symptom='접속이 끊긴다', resolution='클라이언트를 다시 설치한다', audience='INTERNAL'), **data)
        return KnowledgeArticle.objects.get(id=self.ok(self.post(actor or self.agent, KB, body), 201)['id'])

    def act(self, actor, a, action, expected=200, code=None, **data):
        a.refresh_from_db()
        out = self.ok(self.post(actor, f'{KB}/{a.id}/actions', dict(action=action, expected_version=a.row_version, **data)), expected)
        if code: self.assertEqual(out['error']['code'], code, out)
        a.refresh_from_db()
        return out

    def test_product_default_is_direct_publication(self):
        a = self.article(symptom='')
        self.assertEqual(kr.actions(self.agent, a, True, False), ['RETIRE'])
        self.act(self.agent, a, 'SUBMIT', 409)
        self.act(self.manager, a, 'PUBLISH')
        self.act(self.manager, a, 'REVISE')
        self.assertEqual((a.status, a.revision), ('DRAFT', 1))
        self.act(self.manager, a, 'PUBLISH')
        self.assertEqual(a.revision, 2)
        self.assertIsNone(kr.valid_until(a))
        self.assertNotIn('>검토<', self.page(self.manager, f'/knowledge/{a.id}'))

    def test_review_of_a_public_article(self):
        self.package('KNOWLEDGE')
        a = self.article(audience='PUBLIC', symptom='')
        self.act(self.agent, a, 'SUBMIT', 422, 'REQUIRED_FIELD')
        self.ok(self.post(self.agent, f'{KB}/{a.id}/update', dict(symptom='끊긴다', expected_version=a.row_version)))
        self.act(self.agent, a, 'PUBLISH', 409)  # an article for everyone is always reviewed
        self.act(self.agent, a, 'SUBMIT')
        self.assertEqual(a.status, 'REVIEW')
        self.assertIn(self.manager.id, self.heard('지식 검토 요청'))
        self.assertIn(a, kr.waiting(self.manager))
        self.act(self.agent, a, 'APPROVE', 409)
        self.act(self.manager, a, 'REJECT', 422)
        self.act(self.manager, a, 'REJECT', reason='원인 보완')
        self.assertEqual((a.status, RecordReturn.objects.get(object_key='KNOWLEDGE').reason), ('DRAFT', '원인 보완'))
        self.assertIn('원인 보완', self.page(self.agent, f'/knowledge/{a.id}'))
        self.act(self.agent, a, 'SUBMIT')
        self.act(self.manager, a, 'APPROVE')
        self.assertEqual(a.status, 'PUBLISHED')
        self.assertFalse(RecordReturn.objects.filter(object_key='KNOWLEDGE', ended_at__isnull=True).exists())
        self.page(self.employee, f'/knowledge/{a.id}')

    def test_the_writer_never_reviews_and_may_publish_internal_articles(self):
        self.package('KNOWLEDGE')
        a = self.article(self.manager, audience='PUBLIC')
        self.act(self.manager, a, 'SUBMIT')
        self.act(self.manager, a, 'APPROVE', 409)
        b = self.article()
        self.act(self.agent, b, 'PUBLISH')
        self.assertEqual(b.status, 'PUBLISHED')

    def test_revision_keeps_the_published_version_readable(self):
        self.package('KNOWLEDGE')
        a = self.article(audience='PUBLIC'); self.act(self.agent, a, 'SUBMIT'); self.act(self.manager, a, 'APPROVE')
        copy = KnowledgeArticle.objects.get(id=self.act(self.agent, a, 'REVISE', 201)['id'])
        self.assertEqual((a.status, copy.status, copy.revision), ('PUBLISHED', 'DRAFT', 2))
        self.act(self.agent, a, 'REVISE', 409)  # one revision at a time
        self.ok(self.post(self.agent, f'{KB}/{copy.id}/update', dict(resolution='새 해결 방법', expected_version=copy.row_version)))
        self.act(self.agent, copy, 'SUBMIT')
        self.assertIn('이전 판과 비교', self.page(self.manager, f'/knowledge/{copy.id}'))
        self.assertIn('클라이언트를 다시 설치한다', self.page(self.employee, f'/knowledge/{a.id}'))
        number = a.number
        self.act(self.manager, copy, 'APPROVE'); a.refresh_from_db()
        self.assertEqual((a.number, a.resolution, a.revision, a.status), (number, '새 해결 방법', 2, 'PUBLISHED'))
        self.assertEqual((copy.status, copy.resolution, copy.number), ('RETIRED', '클라이언트를 다시 설치한다', f'{number}-R1'))
        self.assertIn('판 이력', self.page(self.agent, f'/knowledge/{a.id}'))
        self.assertNotIn(copy.number, self.page(self.agent, '/knowledge'))
        given_up = KnowledgeArticle.objects.get(id=self.act(self.agent, a, 'REVISE', 201)['id'])
        self.act(self.agent, given_up, 'RETIRE', reason='취소')
        self.act(self.agent, a, 'REVISE', 201)  # its number is free again

    def test_group_audience(self):
        a = self.article(audience='GROUP', group_ids=[str(self.group.id)])
        self.act(self.manager, a, 'PUBLISH')
        self.page(self.employee, f'/knowledge/{a.id}', 404)
        Membership.objects.create(organization=self.org, person=self.employee, group=self.group)
        self.page(self.employee, f'/knowledge/{a.id}')
        self.ok(self.post(self.agent, KB, dict(kind='FAQ', title='x', resolution='y', audience='GROUP')), 422)

    def test_expiry_and_confirmation(self):
        self.package('KNOWLEDGE')
        a = self.article(); self.act(self.agent, a, 'PUBLISH')
        self.assertEqual(kr.expiry_notices(), 0)
        KnowledgeArticle.objects.filter(id=a.id).update(published_at=timezone.now() - timedelta(days=370))
        self.assertEqual((kr.expiry_notices(), kr.expiry_notices()), (1, 0))
        self.assertIn(self.manager.id, self.heard('지식 유효 확인'))
        self.act(self.manager, a, 'CONFIRM')
        self.assertGreater(kr.valid_until(a), timezone.now() + timedelta(days=360))
        self.assertIsNone(a.expiry_notified_at)

    def test_rating_and_views(self):
        a = self.article(audience='PUBLIC'); self.act(self.manager, a, 'PUBLISH')
        self.ok(self.post(self.employee, f'{KB}/{a.id}/ratings', dict(helpful='Y')), 409)  # off by default
        self.package('KNOWLEDGE')
        self.assertIn('도움이 되었습니까?', self.page(self.employee, f'/knowledge/{a.id}'))
        self.ok(self.post(self.employee, f'{KB}/{a.id}/ratings', dict(helpful='Y')))
        self.ok(self.post(self.employee, f'{KB}/{a.id}/ratings', dict(helpful='N')))
        self.ok(self.post(self.agent, f'{KB}/{a.id}/ratings', dict(helpful='Y')), 409)  # the writer
        a.refresh_from_db()
        self.assertEqual((a.views, a.ratings.count(), a.ratings.get().helpful), (1, 1, False))


class AssetTests(Base):
    def new_asset(self, expected=201, verify=True, **data):
        body = dict(dict(asset_no='PC-900', name='노트북', manufacturer='', serial_number='', model='', location='창고', portal_visible=False, reason='입고'), **data)
        out = self.ok(self.post(self.admin, ASSETS, body), expected)
        if expected != 201: return out
        a = Asset.objects.get(id=out['id'])
        if a.status == 'UNVERIFIED' and verify: self.act(a, 'VERIFY', location='창고')  # the standard asks for the check of the delivery
        return a

    def act(self, a, action, expected=200, code=None, **data):
        a.refresh_from_db()
        out = self.ok(self.post(self.admin, f'{ASSETS}/{a.id}/actions', dict(dict(action=action, reason='처리', expected_version=a.row_version), **data)), expected)
        if code: self.assertEqual(out['error']['code'], code, out)
        a.refresh_from_db()
        return out

    def test_repair_check_and_department_are_off_by_default(self):
        a, d = self.new_asset(), Department.objects.create(organization=self.org, code='D9', name='영업부')
        self.assertEqual(rr.asset_actions(a), ['ISSUE', 'MOVE', 'RETIRE'])
        self.act(a, 'REPAIR', 409)
        self.act(a, 'ISSUE', 422, 'INVALID_RECIPIENT', department_id=str(d.id), location='x')
        self.act(a, 'ISSUE', person_id=str(self.employee.id), location='자리')
        self.act(a, 'RETURN', location='창고')
        self.assertEqual(a.status, 'STOCK')

    def test_issue_repair_and_check(self):
        self.package('ASSET')
        d = Department.objects.create(organization=self.org, code='D9', name='영업부')
        a = self.new_asset()
        self.act(a, 'ISSUE', department_id=str(d.id), location='영업부 회의실')
        self.assertEqual((a.department_id, a.custodian_id, a.status), (d.id, None, 'IN_USE'))
        self.act(a, 'REPAIR', vendor='수리점')
        self.assertEqual((a.status, a.department_id), ('IN_REPAIR', d.id))
        self.act(a, 'REPAIRED', 422, cost='-1')
        self.act(a, 'REPAIRED', cost='50000', vendor='수리점')
        self.assertEqual(a.status, 'IN_USE')
        self.assertEqual(AssetHistory.objects.get(asset=a, kind='REPAIRED').after_data['cost'], '50000')
        self.act(a, 'RETURN', location='반납대')
        self.assertEqual((a.status, a.department_id), ('RETURNED', None))
        self.act(a, 'ISSUE', 409, person_id=str(self.employee.id), location='x')
        page = self.page(self.admin, f'/assets/{a.id}')
        for text in ('영업부', '수리점', '비용 50000', '반납 확인'): self.assertIn(text, page)
        self.act(a, 'CHECK', 422)
        self.act(a, 'CHECK', condition='GOOD', location='창고')
        self.assertEqual(a.status, 'STOCK')

    def test_custody_has_exactly_one_holder(self):
        a = self.new_asset()
        with self.assertRaises(IntegrityError), transaction.atomic():
            AssetCustody.objects.create(organization=self.org, asset=a, issued_by=self.admin, issue_location='x', issue_reason='x')

    def request(self, wanted):
        data = CatalogFixtures.publication.__func__(type(self), approval_required=False, approver_id=None, asset_action=wanted)
        item = self.ok(self.post(self.manager, '/api/v1/catalog/versions', data), 201)
        t = Ticket.objects.get(id=self.ok(self.post(self.employee, '/api/v1/requests', dict(catalog_version_id=item['catalog_version_id'], values=VALUES)), 201)['id'])
        t.refresh_from_db()
        self.ok(self.post(self.manager, f'/api/v1/requests/{t.id}/actions', dict(action='START', assignee_id=str(self.agent.id), group_id=str(t.group_id), expected_version=t.row_version)))
        t.refresh_from_db()
        return t

    def done(self, t, expected):
        t.refresh_from_db()
        return self.ok(self.post(self.agent, f'/api/v1/requests/{t.id}/actions', dict(action='FULFILL', reason='완료', expected_version=t.row_version)), expected)

    def test_a_request_waits_for_the_asset(self):
        RoleGrant.objects.get_or_create(organization=self.org, person=self.agent, role='ASSET_MANAGER')
        t = self.request('ISSUE')
        self.assertIn(self.admin.id, self.heard('자산 지급 요청'))
        self.assertEqual(self.done(t, 409)['error']['code'], 'ASSET_REQUIRED')
        self.assertIn('자산 지급 처리가 끝나야', self.page(self.agent, f'/portal/requests/{t.id}'))
        a = self.new_asset(); t.refresh_from_db()
        self.ok(self.post(self.agent, f'{ASSETS}/{a.id}/actions', dict(action='ISSUE', person_id=str(self.employee.id), location='자리', reason='지급', service_request_id=str(t.id),
                                                                       expected_request_version=t.row_version, expected_version=a.row_version)))
        self.done(t, 200)

    def test_a_return_request_ends_when_the_asset_was_checked(self):
        self.package('ASSET')
        RoleGrant.objects.get_or_create(organization=self.org, person=self.agent, role='ASSET_MANAGER')
        a = self.new_asset()
        self.act(a, 'ISSUE', person_id=str(self.employee.id), location='자리')
        t = self.request('RETURN')
        self.assertIn('요청에 연결해 반납', self.page(self.agent, f'/portal/requests/{t.id}'))
        self.act(a, 'RETURN', 403, service_request_id=str(t.id), expected_request_version=t.row_version, location='반납대')  # not the request's worker
        self.ok(self.post(self.agent, f'{ASSETS}/{a.id}/actions', dict(action='RETURN', location='반납대', reason='반납', service_request_id=str(t.id),
                                                                       expected_request_version=t.row_version, expected_version=a.row_version)))
        self.assertEqual(self.done(t, 409)['error']['code'], 'ASSET_REQUIRED')  # returned, not checked yet
        self.act(a, 'CHECK', condition='DAMAGED', location='창고')
        self.done(t, 200)

    def test_holder_is_not_shown_to_others(self):
        a = self.new_asset(portal_visible=True)
        self.act(a, 'ISSUE', person_id=str(self.employee.id), location='자리')
        self.assertNotIn(self.employee.display_name, self.page(self.peer, f'/assets/{a.id}'))


class CiTests(Base):
    def setUp(self):
        super().setUp()
        self.item = ConfigurationItem.objects.create(organization=self.org, ci_no='CI-900', name='주문 DB', type='DATABASE', owner_group=self.group)

    def save(self, actor, expected=200, code=None, **data):
        self.item.refresh_from_db()
        out = self.ok(self.post(actor, f'{CIS}/{self.item.id}', dict(dict(reason='정정', expected_version=self.item.row_version), **data)), expected)
        if code: self.assertEqual(out['error']['code'], code, out)
        self.item.refresh_from_db()
        return out

    def test_owner_group_keeps_its_own_fields(self):
        self.save(self.agent, name='주문 DB 1', attributes={'location': '1센터', 'description': '주 DB'})
        self.assertEqual((self.item.name, self.item.attributes['location']), ('주문 DB 1', '1센터'))
        self.save(self.agent, 403, status='INACTIVE')
        self.save(self.agent, 403, attributes={'cpu': 4})
        self.save(self.admin, status='INACTIVE')  # the product's default lets the manager write directly

    def test_the_rest_needs_a_change_in_progress(self):
        self.package('CI')
        self.save(self.admin, 409, 'CHANGE_REQUIRED', status='INACTIVE')
        c = self.change()
        self.save(self.admin, 409, 'INVALID_CHANGE', status='INACTIVE', change_id=str(c.id))
        c.ci_links.get_or_create(ci=self.item, defaults=dict(organization=self.org))
        type(c).objects.filter(id=c.id).update(status='IMPLEMENTING', planned_start=timezone.now(), planned_end=timezone.now() + timedelta(hours=1))
        self.assertIn(c.number, self.page(self.admin, f'/cis/{self.item.id}'))
        self.save(self.admin, status='INACTIVE', change_id=str(c.id))
        self.assertEqual(self.item.status, 'INACTIVE')
        self.save(self.admin, owner_group_id=None)
        self.assertIsNone(self.item.owner_group)

    def test_a_ci_under_a_running_service_stays(self):
        service = ConfigurationItem.objects.create(organization=self.org, ci_no='SVC-900', name='주문', type='SERVICE')
        CIRelation.objects.create(organization=self.org, source=service, target=self.item, type='DEPENDS_ON', created_by=self.admin)
        self.package('CI')
        from unittest import mock
        with mock.patch.object(rr, 'change_only', lambda organization: False):
            self.save(self.admin, 409, 'CI_IN_USE', status='RETIRED')
            ConfigurationItem.objects.filter(id=service.id).update(status='INACTIVE')
            self.save(self.admin, status='RETIRED')
        self.assertIn('폐기', self.page(self.admin, f'/cis/{self.item.id}'))


class JobTests(Base):
    def test_the_scheduler_knows_the_job(self):
        self.assertIn('KNOWLEDGE_EXPIRY', str(vars(scheduler)))
