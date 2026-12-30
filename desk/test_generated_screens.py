"""Generated SYSTEM application screens (ADR-017): equivalence with the business layer, designer, actions."""
import json
import re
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
        history = next(s for s in manager.context['sections'] if s['title'] == '처리 이력')['related']['items']
        self.assertEqual([h['title'] for h in history], ['지급', '입고 확인'])
        self.page(self.peer, f'/assets/{self.private_asset.id}', 404)
        unverified = self.page(self.manager, f'/assets/{self.private_asset.id}')
        self.assertContains(unverified, '입고 확인을 기다립니다.')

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
        self.assertEqual([s['title'] for s in detail.context['sections']], ['요약', '처리 이력', '처리 단계', '댓글'])
        problem = MetaApp.objects.get(organization=self.org, code='PROBLEM')  # PROBLEM is generated too (2026-12-14): its columns are checked
        self.assertEqual(self.post(self.admin, '/api/v1/metadata/apps/PROBLEM', dict(title='문제', list_columns=['nope'], expected_version=problem.row_version, reason='x')).status_code, 422)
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


@override_settings(SECURE_SSL_REDIRECT=False)
class GeneratedCIScreenTests(NoCodeHelpers, Fixtures, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.build_fixtures()
        from .models import ConfigurationItem
        cls.hidden_ci = ConfigurationItem.objects.create(organization=cls.org, ci_no='CI-9', name='가상화 호스트', type='SERVER', status='ACTIVE')

    def test_list_and_detail_follow_the_resource_query(self):
        from .models import ConfigurationItem
        from . import services as s
        for person in Person.objects.filter(organization=self.org):
            self.client.force_login(person.user)
            listing = self.client.get('/cis')
            self.assertEqual(listing.status_code, 200)
            visible = list(s.resources_query(person, ConfigurationItem).order_by('-created_at', '-id').values_list('id', flat=True)[:25])
            self.assertEqual([row['id'] for row in listing.context['items']], [str(i) for i in visible], person.user.username)
            for item in ConfigurationItem.objects.filter(organization=self.org):
                detail = self.client.get(f'/cis/{item.id}')
                self.assertEqual(detail.status_code, 200 if item.id in visible else 404, (person.user.username, item.ci_no))
                if item.id in visible:
                    self.assertContains(detail, item.ci_no); self.assertContains(detail, 'data-generated-app="CI"')
        self.client.force_login(self.manager.user)
        self.assertContains(self.client.get('/cis?q=가상화'), 'CI-9')
        self.assertNotContains(self.client.get('/cis?q=없는이름'), 'CI-9')


@override_settings(SECURE_SSL_REDIRECT=False)
class GeneratedContractScreenTests(NoCodeHelpers, Fixtures, TestCase):
    @classmethod
    def setUpTestData(cls):
        import datetime
        from .models import Supplier, Contract
        cls.build_fixtures()
        RoleGrant.objects.create(organization=cls.org, person=cls.manager, role='PROCUREMENT_MANAGER')
        RoleGrant.objects.create(organization=cls.org, person=cls.agent, role='ASSET_MANAGER')
        cls.supplier = Supplier.objects.create(organization=cls.org, code='V1', name='공급사A')
        today = datetime.date.today()
        cls.contract = Contract.objects.create(organization=cls.org, code='C-1', name='유지보수', supplier=cls.supplier, starts_on=today,
                                               ends_on=today + datetime.timedelta(days=200), currency='KRW', amount=1000000, notes='비공개 메모')

    def get(self, person, url, status=200):
        self.client.force_login(person.user)
        response = self.client.get(url)
        self.assertEqual(response.status_code, status, url)
        return response

    def test_list_columns_follow_the_buyer_rule(self):
        self.get(self.employee, '/contracts', 403)
        buyer = self.get(self.manager, '/contracts')
        self.assertIn('amount', [c['key'] for c in buyer.context['columns']]); self.assertContains(buyer, '1,000,000원')
        asset_manager = self.get(self.agent, '/contracts')
        self.assertNotIn('amount', [c['key'] for c in asset_manager.context['columns']]); self.assertNotContains(asset_manager, '1000000')
        self.assertContains(asset_manager, '유효')

    def test_detail_commands_and_renewal(self):
        buyer = self.get(self.manager, f'/contracts/{self.contract.id}')
        self.assertContains(buyer, '비공개 메모')
        self.assertEqual([c['key'] for c in buyer.context['commands']], ['renew', 'comment'])
        asset_manager = self.get(self.agent, f'/contracts/{self.contract.id}')
        self.assertNotContains(asset_manager, '비공개 메모')
        self.assertEqual([c['key'] for c in asset_manager.context['commands']], ['link', 'comment'])
        self.ok(self.post(self.agent, '/api/v1/procurement/asset-contracts', dict(asset_id=str(self.asset.id), contract_id=str(self.contract.id), reason='연결')), 201)
        self.assertContains(self.get(self.agent, f'/contracts/{self.contract.id}'), self.asset.asset_no)
        import datetime
        self.ok(self.post(self.manager, f'/api/v1/procurement/contracts/{self.contract.id}/renew',
                          dict(code='C-2', ends_on=(datetime.date.today() + datetime.timedelta(days=500)).isoformat(), amount='2000000', reason='갱신')), 201)
        renewed = self.get(self.manager, f'/contracts/{self.contract.id}')
        self.assertContains(renewed, '후속 계약'); self.assertEqual([c['key'] for c in renewed.context['commands']], ['comment'])
        self.assertEqual(renewed.context['heading']['badge'], 'RENEWED')

    def test_create_page(self):
        page = self.get(self.manager, '/contracts/new')
        self.assertEqual(page.context['create']['fields'][2]['options'], [dict(value=str(self.supplier.id), label='공급사A')])
        self.assertEqual([f['title'] for f in page.context['extra_forms']], ['공급업체 등록'])
        self.get(self.agent, '/contracts/new', 403)


@override_settings(SECURE_SSL_REDIRECT=False)
class GeneratedPurchasingScreenTests(NoCodeHelpers, __import__('desk.test_procurement', fromlist=['SupplyFixtures']).SupplyFixtures, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.build_supply()

    def test_related_orders_follow_row_restrictions(self):
        order = self.draft(self.approve(self.request_purchase()))
        self.client.force_login(self.buyer.user)
        orders = lambda: next(s for s in self.client.get(f'/contracts/{self.contract.id}').context['sections'] if s['title'] == '발주')['related']['rows']
        self.assertEqual([r[0] for r in orders()], [order['number']])
        self.ok(self.post(self.admin, '/api/v1/object-config/PURCHASE_ORDER/restriction', dict(code='HIDE_PO', kind='ROW', roles=['PROCUREMENT_MANAGER'],
                                                                                               condition={'field': 'number', 'op': 'eq', 'value': order['number']},
                                                                                               active=True, expected_version=0, reason='제한')))
        self.client.force_login(self.buyer.user)
        self.assertEqual(orders(), [])

    def get(self, person, url, status=200):
        self.client.force_login(person.user)
        response = self.client.get(url)
        self.assertEqual(response.status_code, status, response.content.decode()[:300])
        return response

    def commands(self, response):
        return [c['key'] for c in response.context['commands']]

    def test_requisition_list_create_and_commands_follow_the_business_rules(self):
        from . import procurement
        pending = self.request_purchase()
        listing = self.get(self.manager, '/procurement/requisitions')
        self.assertEqual([r['id'] for r in listing.context['items']], [str(r.id) for r in procurement.request_query(self.manager).order_by('-created_at', '-id')[:25]])
        self.assertContains(listing, '5,000원'); self.assertContains(listing, '+ 구매 요청')
        self.get(self.employee, '/procurement/requisitions/new', 403)
        new = self.get(self.manager, '/procurement/requisitions/new')
        approvers = next(f for f in new.context['create']['fields'] if f['key'] == 'approver_id')['options']
        self.assertEqual([o['value'] for o in approvers], [str(self.buyer.id)])
        self.assertEqual(self.commands(self.get(self.manager, f"/procurement/requisitions/{pending['id']}")), ['cancel', 'comment'])
        self.assertEqual(self.commands(self.get(self.buyer, f"/procurement/requisitions/{pending['id']}")), ['decide', 'comment'])
        approved = self.approve(pending)
        page = self.get(self.buyer, f"/procurement/requisitions/{approved['id']}")
        self.assertEqual(self.commands(page), ['order', 'comment'])
        order_form = page.context['commands'][0]
        self.assertEqual(order_form['redirect'], '/procurement/orders/'); self.assertTrue(order_form['version'])
        self.assertEqual([o['label'] for o in next(f for f in order_form['inputs'] if f['key'] == 'contract_id')['options']], ['C1 · Contract'])
        self.get(self.employee, f"/procurement/requisitions/{approved['id']}", 403)  # no purchasing menu
        self.get(self.stock, f"/procurement/requisitions/{approved['id']}", 404)  # menu, but not the requester or a buyer

    def test_order_detail_actions_receipt_and_return_forms(self):
        order = self.draft(self.approve(self.request_purchase()))
        draft = self.get(self.buyer, f"/procurement/orders/{order['id']}")
        self.assertEqual([a['action'] for a in draft.context['actions']], ['RELEASE', 'CANCEL'])
        self.assertEqual([a['label'] for a in draft.context['actions']], ['발주 확정', '발주 취소'])
        self.assertContains(draft, '5,000원')
        released = self.release(order)
        stock = self.get(self.stock, f"/procurement/orders/{order['id']}")
        self.assertNotContains(stock, '5,000원')  # amounts are buyer-only
        self.assertNotIn('total', [c['key'] for c in self.get(self.stock, '/procurement/orders').context['columns']])
        receive = stock.context['commands'][0]
        self.assertEqual(receive['key'], 'receive'); self.assertNotIn('serials', [f['key'] for f in receive['inputs']])
        self.assertEqual(receive['constants'], '{"serials": []}')
        self.receive(released, 2, 'DELIVERY-1')
        after = self.get(self.stock, f"/procurement/orders/{order['id']}")
        self.assertEqual(self.commands(after), ['receive', 'return', 'comment'])
        receipts = next(s for s in after.context['sections'] if s['title'] == '입고 이력')['related']['items']
        self.assertEqual([r['title'] for r in receipts], ['DELIVERY-1 · 2개'])
        self.assertContains(after, '<dd>3</dd>', html=False)  # remaining quantity

    def test_serialized_receipt_needs_asset_manager_and_takes_lines(self):
        released = self.ready_order(item=self.serial, qty=2)
        RoleGrant.objects.filter(person=self.stock, role='ASSET_MANAGER').delete()
        blocked = self.get(self.stock, f"/procurement/orders/{released['id']}").context['commands'][0]
        self.assertEqual(blocked['inputs'], []); self.assertIn('자산 관리자', blocked['blocked'])
        RoleGrant.objects.create(organization=self.org, person=self.stock, role='ASSET_MANAGER')
        receive = self.get(self.stock, f"/procurement/orders/{released['id']}").context['commands'][0]
        serials = next(f for f in receive['inputs'] if f['key'] == 'serials')
        self.assertEqual((serials['type'], serials['columns']), ('lines', 'asset_no,serial_number')); self.assertEqual(receive['constants'], '')


@override_settings(SECURE_SSL_REDIRECT=False)
class GeneratedServiceRequestScreenTests(NoCodeHelpers, __import__('desk.test_catalog', fromlist=['CatalogFixtures']).CatalogFixtures, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.build_catalog()
        RoleGrant.objects.create(organization=cls.org, person=cls.agent, role='ASSET_MANAGER')

    def call(self, p, op, data, target=None):
        import uuid
        from . import services as s
        return s.execute(p, op, data, uuid.uuid4().hex, uuid.uuid4(), uuid.UUID(target) if target else None)[0]

    def submit(self, **values):
        from .test_catalog import VALUES
        return self.call(self.employee, 'req_create', {'catalog_version_id': self.version_id, 'values': dict(VALUES, **values)})

    def get(self, person, url, status=200):
        self.client.force_login(person.user)
        response = self.client.get(url)
        self.assertEqual(response.status_code, status, response.content.decode()[:300])
        return response

    def keys(self, response):
        return [c['key'] for c in response.context['commands']]

    def test_work_lists_match_the_business_queries(self):
        from . import catalog
        pending = self.submit()
        cases = [(self.employee, '/portal/requests', catalog.request_query(self.employee, 'mine')),
                 (self.manager, '/work/requests', catalog.request_query(self.manager, 'queue')),
                 (self.peer, '/approvals', catalog.pending_approval_requests(self.peer)),
                 (self.admin, '/portal/requests', catalog.request_query(self.admin, 'visible'))]
        for person, url, qs in cases:
            page = self.get(person, url)
            self.assertEqual([r['id'] for r in page.context['items']], [str(t.id) for t in qs.order_by('-created_at', '-id')[:25]], url)
        self.assertEqual(self.get(self.peer, '/approvals').context['sc']['title'], '승인함')
        self.assertEqual(self.get(self.admin, '/portal/requests').context['sc']['title'], '전체 서비스 요청')
        self.assertContains(self.get(self.employee, '/portal/requests'), '미지정')
        self.get(self.employee, '/work/requests', 403)
        self.assertIn(str(pending['id']), [r['id'] for r in self.get(self.peer, '/approvals').context['items']])

    def test_detail_answers_dialogs_and_comment_visibility(self):
        r = self.submit(remote=False, quantity=0)
        approver = self.get(self.peer, f"/portal/requests/{r['id']}")
        self.assertEqual(self.keys(approver), ['comment'])
        self.assertEqual([a['label'] for a in approver.context['stage_buttons']], ['승인', '승인 반려'])
        answers = dict(next(s for s in approver.context['sections'] if s['title'] == '신청 내용')['related']['pairs'])
        self.assertEqual((answers['원격 근무'], answers['수량'], answers['희망일']), ('아니오', 0, '-'))
        r = self.call(self.peer, 'req_decision', {'decision': 'APPROVE', 'reason': '확인', 'expected_version': r['version']}, r['id'])
        manager = self.get(self.manager, f"/portal/requests/{r['id']}")
        self.assertIn('itsm_dispatch', self.keys(manager))
        receive = next(a for a in manager.context['actions'] if a['action'] == 'START')
        self.assertEqual(receive['label'], '접수')
        self.assertIn(str(self.agent.id), [o['value'] for o in receive['inputs'][1]['options']])
        r = self.call(self.manager, 'req_assign', {'assignee_id': str(self.agent.id), 'expected_version': r['version']}, r['id'])
        r = self.call(self.agent, 'req_action', {'action': 'START', 'reason': '시작', 'expected_version': r['version']}, r['id'])
        self.call(self.agent, 'req_comment', {'body': '내부-메모-비밀', 'visibility': 'INTERNAL', 'expected_version': r['version']}, r['id'])
        agent = self.get(self.agent, f"/portal/requests/{r['id']}")
        self.assertContains(agent, '내부-메모-비밀')
        self.assertEqual([a['label'] for a in agent.context['actions']], ['처리완료', '보류', '취소'])
        issue = next(c for c in agent.context['commands'] if c['key'] == 'issue')
        self.assertEqual(issue['url_template'], '/api/v1/assets/{id}/actions')
        self.assertIn('"service_request_id"', issue['constants'])
        visibility = next(f for f in next(c for c in agent.context['commands'] if c['key'] == 'comment')['inputs'] if f['key'] == 'visibility')['options']
        self.assertEqual([o['value'] for o in visibility], ['INTERNAL', 'PUBLIC'])
        requester = self.get(self.employee, f"/portal/requests/{r['id']}")
        self.assertNotContains(requester, '내부-메모-비밀')
        self.assertEqual(self.keys(requester), ['comment'])
        history = next(s for s in requester.context['sections'] if s['title'] == '처리 이력')['related']['items']
        self.assertEqual([h['title'] for h in history][0], '접수 → 처리')
        # stages, comments, processing history (and the workflow, when one runs) are vertical side tabs in this order
        labels = [t['label'] for t in requester.context['side_tabs']]
        self.assertIn(labels, (['처리 단계', '댓글', '처리 이력'], ['처리 단계', '댓글', '처리 이력', '적용 워크플로우']))
        self.assertEqual(next(t for t in requester.context['side_tabs'] if t['key'] == 'comments')['command']['key'], 'comment')
        page = requester.content.decode()
        self.assertIn('data-side-tabs', page); self.assertIn('aria-orientation="vertical"', page); self.assertIn('data-side-toggle', page)
        for title in ('처리 단계', '처리 이력', '적용 워크플로우'):
            self.assertNotIn(f'<section class="panel form-panel" data-section="{title}">', page)
        self.assertNotIn('<section class="panel form-panel" data-command="comment">', page)
        self.assertLess(page.index('class="side-tab-rail"'), page.index('id="side-body"'))  # the tab rail is on the panel's left edge

    def test_hidden_status_does_not_break_the_detail(self):
        r = self.submit()
        self.ok(self.post(self.admin, '/api/v1/object-config/SERVICE_REQUEST/restriction', dict(code='NO_STATUS', kind='HIDDEN', attribute='status', roles=['SERVICE_MANAGER'],
                                                                                           active=True, expected_version=0, reason='숨김')))
        page = self.get(self.manager, f"/portal/requests/{r['id']}")
        self.assertNotIn('issue', self.keys(page))


@override_settings(SECURE_SSL_REDIRECT=False)
class GeneratedIncidentScreenTests(NoCodeHelpers, Fixtures, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.build_fixtures()

    def write(self, p, path, data, status=200, method='post'):
        import json, uuid
        self.client.force_login(p.user)
        response = getattr(self.client, method)(path, data=json.dumps(data), content_type='application/json', HTTP_IDEMPOTENCY_KEY=uuid.uuid4().hex)
        self.assertEqual(response.status_code, status, response.content.decode())
        return response.json() if status != 204 else {}

    def get(self, person, url, status=200):
        self.client.force_login(person.user)
        response = self.client.get(url)
        self.assertEqual(response.status_code, status, response.content.decode()[:300])
        return response

    def create(self):
        return self.write(self.employee, '/api/v1/incidents', {'title': '접속 장애', 'description': '연결 안 됨', 'impact': 3, 'urgency': 2}, 201)

    def test_lists_follow_ticket_queries_and_create_link(self):
        from . import services as s
        self.create()
        for person, url, work in [(self.employee, '/portal/incidents', False), (self.manager, '/work/incidents', True)]:
            page = self.get(person, url)
            self.assertEqual([r['id'] for r in page.context['items']], [str(t.id) for t in s.ticket_query(person, work).order_by('-created_at', '-id')[:25]])
            self.assertContains(page, 'href="/portal/incidents/new"')
        work = self.get(self.manager, '/work/incidents')
        self.assertTrue(all(r['url'].startswith('/work/incidents/') for r in work.context['items']))
        self.assertIn('SLA 해결 기한', [c['label'] for c in work.context['columns']])
        self.get(self.employee, '/work/incidents', 403)
        new = self.get(self.employee, '/portal/incidents/new')
        resources = next(f for f in new.context['create']['fields'] if f['key'] == 'resource')
        self.assertTrue(resources['extra_only'])
        self.assertIn({'resources': [{'resource_type': 'ASSET', 'resource_id': str(self.asset.id)}]}, [o['extra'] for o in resources['options']])

    def test_detail_dialogs_follow_roles(self):
        t = self.create()
        manager = self.get(self.manager, f"/work/incidents/{t['id']}")
        self.assertEqual([c['key'] for c in manager.context['commands']], ['attach', 'comment', 'itsm_dispatch', 'itsm_priority', 'kb_search', 'broadcast', 'major_declare', 'child_link'])  # service manager is staff
        start = next(a for a in manager.context['stage_buttons'] if a['action'] == 'START')
        self.assertEqual((start['label'], [i['key'] for i in start['inputs']], start['inputs'][1]['value']), ('접수', ['group_id', 'assignee_id'], str(self.manager.id)))
        option = next(c for c in manager.context['commands'] if c['key'] == 'itsm_dispatch')['inputs'][0]['options'][0]
        self.assertEqual(set(option['extra']), {'group_id', 'assignee_id'})
        t = self.write(self.manager, f"/api/v1/incidents/{t['id']}/assign", {'group_id': str(self.group.id), 'assignee_id': str(self.agent.id), 'expected_version': t['version']})
        t = self.write(self.agent, f"/api/v1/incidents/{t['id']}/transitions", {'action': 'START', 'expected_version': t['version']})
        t = self.write(self.agent, f"/api/v1/incidents/{t['id']}/resources", {'resource_type': 'ASSET', 'resource_id': str(self.asset.id), 'expected_version': t['version']})
        agent = self.get(self.agent, f"/work/incidents/{t['id']}")
        self.assertEqual([(a['action'], a['label'], a['main']) for a in agent.context['stage_buttons']], [('RESOLVE', '처리완료', True), ('WAIT', '보류', False)])
        # the stage tab shows only the stages, with who handled each one and when; input panels are in the main column
        stages = next(s for s in agent.context['side_tabs'] if s['key'] == 'progress')['related']['steps']
        current = next(st for st in stages if st['state'] == 'current')
        self.assertIn(self.agent.display_name, current['who']); self.assertTrue(current['who'].startswith('진행 중 · ')); self.assertNotIn('at', current)
        done = next(st for st in stages if st['state'] == 'done')
        self.assertTrue(done['who'].startswith('완료 · ')); self.assertTrue(done['at'])
        page = agent.content.decode()
        side = page[page.index('<aside class="record-side"'):page.index('</aside>', page.index('<aside class="record-side"'))]
        self.assertNotIn('data-actions', side); self.assertNotIn('data-command="itsm_assign"', side); self.assertNotIn('data-command="attach"', side)
        self.assertIn('data-dialog-open="stage-RESOLVE"', page)
        groups = {g['key']: [k for i in g['items'] for k in ([c['key'] for c in i.get('cmds', [])] or [i.get('section', {}).get('key') or i['type']])] for g in agent.context['stage_groups']}
        self.assertNotIn('actions', groups.get('work', [])); self.assertIn('attr:담당 정보', groups['assign']); self.assertIn('content', groups['request'])
        detach = next(c for c in agent.context['commands'] if c['key'] == 'detach')
        self.assertEqual((detach['url_template'], detach['method']), (f"/api/v1/incidents/{t['id']}/resources/{{id}}", 'DELETE'))
        self.assertContains(agent, 'Public laptop')
        # 관련 자산 · CI: [연결] beside the title and an x on each row, not cards of their own
        linked = next(x for x in agent.context['sections'] if x['key'] == 'resources')
        self.assertEqual([c['key'] for c in linked['buttons']], ['attach'])
        link = t['resources'][0]['link_id']
        self.assertEqual([r['url'] for r in linked['related']['row_items']], [f"/api/v1/incidents/{t['id']}/resources/{link}"])
        self.assertContains(agent, f'data-dialog-open="dialog-detach-{link}"')
        self.assertFalse({'attach', 'detach'} & {k for keys in groups.values() for k in keys})
        # the requester gets no input dialog; the only one is the diagram to look at (ADR-103)
        opened = re.findall(r'data-dialog-open="([^"]+)"', self.get(self.employee, f"/portal/incidents/{t['id']}").content.decode())
        self.assertEqual(opened, ['workflow-diagram'])
        # an operator layout without that table keeps the inputs as buttons of the stage
        from .models import MetaApp
        app = MetaApp.objects.get(organization=self.manager.organization, object__key='INCIDENT', kind='SYSTEM')
        app.sections = [dict(title='장애 내용', related='content')]; app.save()
        cards = [c['key'] for g in self.get(self.agent, f"/work/incidents/{t['id']}").context['stage_groups'] for i in g['items'] for c in i.get('cmds', [])]
        self.assertLessEqual({'attach', 'detach'}, set(cards))
        app.sections = []; app.save()
        requester = self.get(self.employee, f"/portal/incidents/{t['id']}")
        self.assertEqual([c['key'] for c in requester.context['commands']], ['comment'])
        self.assertEqual(requester.context['actions'], [])
        self.assertContains(requester, '서비스 처리 목표')
        self.get(self.peer, f"/portal/incidents/{t['id']}", 404)


from .test_change_control import ChangeControlTests as _CC, iso  # noqa: E402


class GeneratedChangeScreenTests(NoCodeHelpers, Fixtures, TestCase):
    """Change screens come from the CHANGE spec (ADR-017); API helpers are borrowed from the change control tests."""
    setUpTestData = classmethod(_CC.setUpTestData.__func__)
    call, new_change, act = _CC.call, _CC.new_change, _CC.act

    def test_list_follows_change_query_filters_and_calendar(self):
        from . import change_control as cc
        c = self.new_change()
        self.client.force_login(self.manager.user)
        page = self.client.get('/work/changes')
        self.assertEqual(page.status_code, 200)
        self.assertEqual([r['id'] for r in page.context['items']], [str(x.id) for x in cc.change_query(self.manager).order_by('-created_at', '-id')[:25]])
        self.assertContains(page, 'href="/work/changes/new"')
        self.assertCountEqual([s['title'] for s in page.context['extra_sections']], ['변경 일정 (오늘부터 14일)', '변경 동결 기간', '변경 유형별 프로세스'])  # wide tables come first (ADR-096)
        self.assertEqual([x['key'] for x in page.context['extra_commands']], ['freeze', 'variant_emergency', 'variant_normal', 'variant_standard'])
        filtered = self.client.get('/work/changes?status=APPROVAL')
        self.assertEqual(filtered.context['items'], [])
        self.assertEqual(self.client.get('/work/changes?status=BOGUS').status_code, 400)
        self.client.force_login(self.agent.user)
        agent = self.client.get('/work/changes')
        self.assertEqual(agent.context['extra_commands'], [])
        self.assertIn(c['id'], [r['id'] for r in agent.context['items']])
        self.client.force_login(self.employee.user)
        self.assertEqual(self.client.get('/work/changes').status_code, 403)
        self.assertEqual(self.client.get(f"/work/changes/{c['id']}").status_code, 403)

    def test_detail_actions_and_commands_follow_state(self):
        c = self.new_change()
        self.client.force_login(self.agent.user)
        page = self.client.get(f"/work/changes/{c['id']}")
        self.assertEqual([a['action'] for a in page.context['actions']], c['allowed_actions'])
        self.assertEqual({x['key'] for x in page.context['commands']}, {'add_ci', 'remove_ci', 'wo_ci', 'comment'})
        self.assertIsNotNone(page.context['edit'])
        c = self.act(self.agent, c, 'SUBMIT')
        c = self.act(self.manager, c, 'REQUEST_APPROVAL', approver_ids=[str(self.cab.id)], planned_start=iso(-1), planned_end=iso(3))
        self.client.force_login(self.cab.user)
        page = self.client.get(f"/work/changes/{c['id']}")
        self.assertEqual([(a['action'], a['label'], a['url'], a['field']) for a in page.context['stage_buttons'] if a['action'] in ('APPROVE', 'REJECT')],
                         [(x, label, f"/api/v1/changes/{c['id']}/decision", 'decision') for x, label in (('APPROVE', '승인'), ('REJECT', '승인 반려'))])
        self.assertContains(page, '승인 현황')
        self.assertContains(page, self.ci.name)
        self.client.force_login(self.agent.user)
        self.assertNotIn('APPROVE', [x['action'] for x in self.client.get(f"/work/changes/{c['id']}").context['actions']])

    def test_problem_and_release_screens_follow_state_and_roles(self):
        t = _CC.incident(self)  # assigned to the agent's group, so it is in the agent's work queue
        pr = self.call(self.agent, '/api/v1/problems', {'title': '반복 장애', 'description': 'x', 'group_id': str(self.group.id)}, 201)
        self.client.force_login(self.agent.user)
        listing = self.client.get('/work/problems')
        self.assertEqual([r['id'] for r in listing.context['items']], [pr['id']])
        self.assertContains(listing, 'href="/work/problems/new"')
        detail = self.client.get(f"/work/problems/{pr['id']}")
        self.assertEqual([a['action'] for a in detail.context['actions']], pr['allowed_actions'])
        link = next(x for x in detail.context['commands'] if x['key'] == 'link_incident')
        self.assertIn(t['id'], [o['value'] for o in link['inputs'][0]['options']])
        self.assertEqual(self.client.get('/work/releases').status_code, 200)
        self.assertNotContains(self.client.get('/work/releases'), 'href="/work/releases/new"')  # release registration is for change managers
        c = self.new_change()
        r = self.call(self.manager, '/api/v1/releases', {'name': '12월 릴리스'}, 201)
        self.client.force_login(self.manager.user)
        self.assertContains(self.client.get('/work/releases'), 'href="/work/releases/new"')
        page = self.client.get(f"/work/releases/{r['id']}")
        add = next(x for x in page.context['commands'] if x['key'] == 'add_change')
        self.assertIn(c['id'], [o['value'] for o in add['inputs'][0]['options']])
        self.assertNotIn('remove_change', [x['key'] for x in page.context['commands']])
        r = self.call(self.manager, f"/api/v1/releases/{r['id']}/changes", {'change_id': c['id'], 'expected_version': r['version']})
        page = self.client.get(f"/work/releases/{r['id']}")
        remove = next(x for x in page.context['commands'] if x['key'] == 'remove_change')
        self.assertEqual(json.loads(remove['constants']), {'remove': True})
        self.assertContains(page, '메일 서버 패치')
        self.client.force_login(self.employee.user)
        self.assertEqual(self.client.get(f"/work/releases/{r['id']}").status_code, 403)
        self.assertEqual(self.client.get('/work/problems/new').status_code, 403)

    def test_hidden_risk_does_not_break_the_detail_and_only_standard_values_are_preset(self):
        c = self.new_change()
        self.ok(self.post(self.admin, '/api/v1/object-config/CHANGE/restriction', dict(code='NO_RISK', kind='HIDDEN', attribute='risk', roles=['CHANGE_MANAGER'],
                                                                                   active=True, expected_version=0, reason='숨김')))
        self.client.force_login(self.cab.user)
        page = self.client.get(f"/work/changes/{c['id']}")
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, '작업 예정')
        self.assertNotContains(page, '× 발생 가능성')
        self.client.force_login(self.agent.user)
        problem = {f['key']: f for f in self.client.get('/work/problems/new').context['create']['fields']}
        self.assertEqual(problem['priority']['value'], '3')
        change = self.client.get('/work/changes/new')
        self.assertNotContains(change, '<option value="2" selected')  # impact and likelihood start empty (ADR-095)
