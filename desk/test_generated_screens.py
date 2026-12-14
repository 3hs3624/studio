"""Generated SYSTEM application screens (ADR-017): equivalence with the business layer, designer, actions."""
from django.test import TestCase, override_settings
from .tests import Fixtures
from .test_objects import NoCodeHelpers
from .models import Asset, RoleGrant, Person
from . import assets, app_runtime


@override_settings(SECURE_SSL_REDIRECT=False)
class GeneratedAssetScreenTests(NoCodeHelpers, Fixtures, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.build_fixtures()
        RoleGrant.objects.create(organization=cls.org, person=cls.manager, role='ASSET_MANAGER')

    def page(self, person, url, status=200):
        self.client.force_login(person.user)
        response = self.client.get(url)
        self.assertEqual(response.status_code, status, response.content.decode()[:500])
        return response

    def act(self, asset, **data):
        asset.refresh_from_db()
        return self.ok(self.post(self.manager, f'/api/v1/assets/{asset.id}/actions', dict(data, expected_version=asset.row_version)))

    def test_list_shows_exactly_the_business_query_for_each_reader(self):
        for person in Person.objects.filter(organization=self.org):
            response = self.page(person, '/assets')
            ids = [row['id'] for row in response.context['items']]
            expected = [str(a.id) for a in assets.query(person).order_by('-created_at', '-id')[:25]]
            self.assertEqual(ids, expected, person.user.username)
            self.assertContains(response, 'data-generated-app="ASSET"')
        filtered = self.page(self.manager, '/assets?status=UNVERIFIED').context['items']
        self.assertTrue(filtered and all(row['status'] == 'UNVERIFIED' for row in filtered))
        self.assertEqual(self.page(self.manager, '/assets?status=NOPE', 400).status_code, 400)
        self.assertNotContains(self.page(self.manager, '/assets'), 'Secret beta')  # other organization

    def test_detail_shows_business_values_and_hides_private_ones(self):
        self.act(self.asset, action='VERIFY', location='창고', reason='확인')
        self.act(self.asset, action='ISSUE', person_id=str(self.employee.id), location='본사', service_request_id=None, reason='지급')
        self.asset.refresh_from_db()
        Asset.objects.filter(id=self.asset.id).update(serial_number='SN-PRIVATE-9')
        manager = self.page(self.manager, f'/assets/{self.asset.id}')
        self.assertContains(manager, 'SN-PRIVATE-9'); self.assertContains(manager, self.employee.display_name)
        self.assertEqual([a['action'] for a in manager.context['actions']], assets.data(self.asset, self.manager)['allowed_actions'])
        self.assertIsNotNone(manager.context['edit'])
        custodian = self.page(self.employee, f'/assets/{self.asset.id}')
        self.assertContains(custodian, 'SN-PRIVATE-9')
        self.assertEqual(custodian.context['actions'], []); self.assertIsNone(custodian.context['edit'])
        peer = self.page(self.peer, f'/assets/{self.asset.id}')  # public asset, not the custodian: no private details
        self.assertNotContains(peer, 'SN-PRIVATE-9'); self.assertNotContains(peer, self.employee.display_name)
        self.assertNotContains(peer, '자산 처리')
        history = next(s for s in manager.context['sections'] if s['title'] == '자산 이력')['related']['items']
        self.assertEqual([h['title'] for h in history], ['지급', '입고 확인'])
        self.page(self.peer, f'/assets/{self.private_asset.id}', 404)
        unverified = self.page(self.manager, f'/assets/{self.private_asset.id}')
        self.assertContains(unverified, '보유 상태 확인이 필요합니다.')

    def test_create_page_and_permission(self):
        page = self.page(self.manager, '/assets/new')
        self.assertEqual([f['key'] for f in page.context['create']['fields']],
                         ['asset_no', 'name', 'manufacturer', 'model', 'serial_number', 'location', 'reason', 'portal_visible'])
        self.page(self.employee, '/assets/new', 403)
        created = self.ok(self.post(self.manager, '/api/v1/assets', dict(asset_no='N1', name='새 장비', manufacturer='', model='', serial_number='',
                                                                         location='창고', reason='등록', portal_visible=False)), 201)
        self.assertContains(self.page(self.manager, f"/assets/{created['id']}"), '새 장비')

    def test_designer_configures_columns_sections_and_related_tables(self):
        from .metadata import ensure
        from .models import MetaApp
        ensure(self.org)
        self.attribute('owner_team', object_key='ASSET')
        app = MetaApp.objects.get(organization=self.org, code='ASSET')
        base = dict(title='자산', expected_version=app.row_version, reason='화면 구성')
        self.assertEqual(self.post(self.admin, '/api/v1/metadata/apps/ASSET', dict(base, sections=[dict(title='x', related='nope')])).status_code, 422)
        self.ok(self.post(self.admin, '/api/v1/metadata/apps/ASSET', dict(base, list_columns=['asset_no', 'name', 'owner_team'],
                sections=[dict(title='요약', attributes=['asset_no', 'owner_team']), dict(title='이력', related='history')])))
        listing = self.page(self.manager, '/assets')
        self.assertEqual([c['label'] for c in listing.context['columns']], ['자산번호', '자산 이름', 'OWNER_TEAM'])
        detail = self.page(self.manager, f'/assets/{self.asset.id}')
        self.assertEqual([s['title'] for s in detail.context['sections']], ['요약', '이력'])
        incident = MetaApp.objects.get(organization=self.org, code='INCIDENT')
        self.assertEqual(self.post(self.admin, '/api/v1/metadata/apps/INCIDENT', dict(title='장애', list_columns=['status'], expected_version=incident.row_version, reason='x')).status_code, 422)
        console = self.page(self.admin, '/console/apps/ASSET')
        self.assertContains(console, '관련 표'); self.assertContains(console, 'history')

    def test_hidden_base_values_are_not_in_the_edit_form_and_are_kept(self):
        Asset.objects.filter(id=self.asset.id).update(manufacturer='ACME', serial_number='SN-1', status='STOCK')
        self.ok(self.post(self.admin, '/api/v1/object-config/ASSET/restriction', dict(code='NO_SERIAL', kind='HIDDEN', attribute='serial_number', roles=['SERVICE_MANAGER'],
                                                                                      active=True, expected_version=0, reason='숨김')))
        page = self.page(self.manager, f'/assets/{self.asset.id}')
        self.assertNotIn('serial_number', [f['key'] for f in page.context['edit']['fields']]); self.assertNotContains(page, 'SN-1')
        self.asset.refresh_from_db()
        self.client.force_login(self.manager.user)
        import json, uuid, time
        session = self.client.session; session['recent_auth_at'] = int(time.time()); session.save()
        response = self.client.put(f'/api/v1/assets/{self.asset.id}', json.dumps(dict(name='새 이름', model='', manufacturer='ACME', portal_visible=True, reason='이름 변경',
                                   expected_version=self.asset.row_version)), content_type='application/json', HTTP_IDEMPOTENCY_KEY=str(uuid.uuid4()))
        self.assertEqual(response.status_code, 200, response.content.decode())
        self.asset.refresh_from_db()
        self.assertEqual((self.asset.name, self.asset.serial_number), ('새 이름', 'SN-1'))

    def test_extension_attributes_follow_data_restrictions(self):
        self.attribute('owner_team', object_key='ASSET')
        self.ok(self.post(self.manager, f'/api/v1/objects/ASSET/{self.asset.id}/values', dict(values={'owner_team': 'NET-SECRET'}, expected_version=0)))
        from .models import MetaApp
        from .metadata import ensure
        ensure(self.org)
        app = MetaApp.objects.get(organization=self.org, code='ASSET')
        self.ok(self.post(self.admin, '/api/v1/metadata/apps/ASSET', dict(title='자산', expected_version=app.row_version, reason='구성',
                sections=[dict(title='자산 정보', attributes=['asset_no', 'owner_team'])])))
        self.assertContains(self.page(self.manager, f'/assets/{self.asset.id}'), 'NET-SECRET')
        self.ok(self.post(self.admin, '/api/v1/object-config/ASSET/restriction', dict(code='NO_TEAM', kind='HIDDEN', attribute='owner_team', roles=['SERVICE_MANAGER'],
                                                                                      active=True, expected_version=0, reason='숨김')))
        self.assertNotContains(self.page(self.manager, f'/assets/{self.asset.id}'), 'NET-SECRET')
