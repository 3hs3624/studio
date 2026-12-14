"""Roadmap phase E: stock counts, supplier returns, contract renewal/expiry notices and costs (ADR-009)."""
import uuid
from datetime import timedelta
from decimal import Decimal

from django.test import TestCase, override_settings
from django.utils import timezone

from . import services as s, lifecycle
from .models import (Asset, AssetContractLink, Contract, ContractRenewal, Notification, StockBalance, StockCount, StockMovement,
                     SupplierReturn, PurchaseOrder, RoleGrant)
from .test_procurement import SupplyFixtures


@override_settings(SECURE_SSL_REDIRECT=False)
class LifecycleTests(SupplyFixtures, TestCase):
    @classmethod
    def setUpTestData(cls): cls.build_supply()

    def stocked(self, qty=5):
        o = self.ready_order(qty=qty); self.receive(o, qty, 'IN-1'); return self.fresh(o)

    def test_stock_count_posts_variances_and_blocks_on_movement(self):
        self.stocked(5)
        count = self.call(self.stock, 'stock_count_open', {'stockroom_id': str(self.room.id), 'reason': '정기 실사'})
        with self.assertRaises(s.BusinessError) as dup:
            self.call(self.stock, 'stock_count_open', {'stockroom_id': str(self.room.id), 'reason': 'x'})
        self.assertEqual(dup.exception.code, 'COUNT_IN_PROGRESS')
        line = next(l for l in count['lines'] if l['item']['code'] == 'CABLE')
        self.assertEqual(line['book_quantity'], 5)
        self.assertNotIn('DEVICE', [l['item']['code'] for l in count['lines']])  # serialized items are not counted here
        with self.assertRaises(s.BusinessError) as incomplete:
            self.call(self.stock, 'stock_count_action', {'action': 'POST', 'reason': 'x', 'expected_version': count['version']}, count['id'])
        self.assertEqual(incomplete.exception.code, 'COUNT_INCOMPLETE')
        count = self.call(self.stock, 'stock_count_record', {'values': {line['item']['id']: 3}, 'expected_version': count['version']}, count['id'])
        self.assertEqual(count['variance_lines'], 1)
        with self.assertRaises(s.BusinessError):
            self.call(self.buyer, 'stock_count_record', {'values': {line['item']['id']: 3}, 'expected_version': count['version']}, count['id'])
        posted = self.call(self.stock, 'stock_count_action', {'action': 'POST', 'reason': '파손 2개', 'expected_version': count['version']}, count['id'])
        self.assertEqual(posted['status'], 'POSTED')
        self.assertEqual(StockBalance.objects.get(stockroom=self.room, item=self.bulk).quantity, 3)
        adj = StockMovement.objects.get(kind='ADJUST_OUT')
        self.assertEqual((adj.quantity, adj.source_id), (2, self.room.id))
        # a movement during the count blocks posting
        second = self.call(self.stock, 'stock_count_open', {'stockroom_id': str(self.room.id), 'reason': '재실사'})
        balance = StockBalance.objects.get(stockroom=self.room, item=self.bulk)
        self.call(self.stock, 'stock_issue', {'item_id': str(self.bulk.id), 'source_id': str(self.room.id), 'quantity': 1, 'reason': '지급',
                                              'expected_source_version': balance.row_version, 'person_id': str(self.employee.id), 'destination': '3층'})
        line = second['lines'][0]
        second = self.call(self.stock, 'stock_count_record', {'values': {line['item']['id']: 2}, 'expected_version': second['version']}, second['id'])
        with self.assertRaises(s.BusinessError) as moved:
            self.call(self.stock, 'stock_count_action', {'action': 'POST', 'reason': 'x', 'expected_version': second['version']}, second['id'])
        self.assertEqual(moved.exception.code, 'STOCK_MOVED_DURING_COUNT')
        self.call(self.stock, 'stock_count_action', {'action': 'CANCEL', 'reason': '재실사 필요', 'expected_version': second['version']}, second['id'])
        self.assertEqual(StockCount.objects.get(id=second['id']).status, 'CANCELLED')

    def test_supplier_return_reopens_order_for_replacement(self):
        o = self.stocked(5)
        from . import procurement
        self.assertTrue(procurement.order_data(PurchaseOrder.objects.get(id=o['id']), self.stock)['can_return'])
        result = self.call(self.stock, 'buy_return', {'stockroom_id': str(self.room.id), 'reference': 'RMA-1', 'quantity': 2, 'reason': '불량',
                                                      'expected_version': o['version']}, o['id'])
        self.assertEqual((result['order']['status'], result['order']['received_quantity'], result['order']['remaining_quantity']), ('PART_RECEIVED', 3, 2))
        self.assertEqual(StockBalance.objects.get(stockroom=self.room, item=self.bulk).quantity, 3)
        self.assertTrue(StockMovement.objects.filter(kind='VENDOR_RET', quantity=2).exists())
        o = self.fresh(o)
        with self.assertRaises(s.BusinessError) as over:
            self.call(self.stock, 'buy_return', {'stockroom_id': str(self.room.id), 'reference': 'RMA-2', 'quantity': 4, 'reason': 'x', 'expected_version': o['version']}, o['id'])
        self.assertEqual(over.exception.code, 'OVER_RETURN')
        self.receive(o, 2, 'REPLACEMENT')
        self.assertEqual(self.fresh(o)['status'], 'RECEIVED')
        with self.assertRaises(s.BusinessError):
            self.call(self.buyer, 'buy_return', {'stockroom_id': str(self.room.id), 'reference': 'RMA-3', 'quantity': 1, 'reason': 'x', 'expected_version': o['version']}, o['id'])

    def test_serialized_return_retires_the_asset(self):
        o = self.ready_order(item=self.serial, qty=2)
        self.receive(o, 2, 'IN-S', serials=[{'asset_no': 'LT-1', 'serial_number': 'S1'}, {'asset_no': 'LT-2', 'serial_number': 'S2'}])
        o = self.fresh(o)
        asset = Asset.objects.get(asset_no='LT-1')
        with self.assertRaises(s.BusinessError):
            self.call(self.stock, 'buy_return', {'stockroom_id': str(self.room.id), 'reference': 'R', 'quantity': 1, 'asset_ids': [], 'reason': 'x', 'expected_version': o['version']}, o['id'])
        self.call(self.stock, 'buy_return', {'stockroom_id': str(self.room.id), 'reference': 'R', 'quantity': 1, 'asset_ids': [str(asset.id)], 'reason': '초기 불량', 'expected_version': o['version']}, o['id'])
        asset.refresh_from_db()
        self.assertEqual(asset.status, 'RETIRED')
        self.assertEqual(SupplierReturn.objects.get().asset_ids, [str(asset.id)])

    def test_contract_renewal_and_expiry_notices(self):
        today = timezone.localdate()
        ending = Contract.objects.create(organization=self.org, supplier=self.supplier, code='MAINT-25', name='유지보수', starts_on=today - timedelta(days=300),
                                         ends_on=today + timedelta(days=20), currency='KRW', amount=Decimal('5000000'))
        self.assertEqual(lifecycle.contract_state(ending), 'EXPIRING')
        created = lifecycle.expiry_notices()
        self.assertGreaterEqual(created, 1)
        notice = Notification.objects.get(kind='CONTRACT_EXPIRY', object_id=ending.id, recipient=self.buyer)
        self.assertIn('MAINT-25', notice.subject)
        self.assertEqual(lifecycle.expiry_notices(), 0)  # once per threshold
        self.assertFalse(Notification.objects.filter(kind='CONTRACT_EXPIRY', recipient=self.stock).exists())  # not a buyer
        self.assertEqual(lifecycle.expiry_notices(today + timedelta(days=14)), 1)  # 7-day threshold for the one buyer
        self.client.force_login(self.buyer.user)
        self.assertContains(self.client.get('/notifications'), '계약 만료 예정')
        AssetContractLink.objects.create(organization=self.org, asset=self.asset, contract=ending, actor=self.buyer, reason='x')
        with self.assertRaises(s.BusinessError):
            self.call(self.stock, 'buy_contract_renew', {'code': 'MAINT-26', 'ends_on': (today + timedelta(days=400)).isoformat(), 'amount': '6000000', 'reason': 'x'}, ending.id)
        renewed = self.call(self.buyer, 'buy_contract_renew', {'code': 'MAINT-26', 'ends_on': (today + timedelta(days=400)).isoformat(), 'amount': '6000000', 'reason': '연간 갱신'}, ending.id)
        self.assertEqual(renewed['starts_on'], (ending.ends_on + timedelta(days=1)).isoformat())
        self.assertTrue(ContractRenewal.objects.filter(previous=ending).exists())
        self.assertTrue(AssetContractLink.objects.filter(asset=self.asset, contract__code='MAINT-26').exists())
        self.assertEqual(lifecycle.contract_state(Contract.objects.get(id=ending.id)), 'RENEWED')
        self.assertEqual(lifecycle.expiry_notices(today + timedelta(days=20)), 0)  # renewed contracts are skipped
        with self.assertRaises(s.BusinessError) as again:
            self.call(self.buyer, 'buy_contract_renew', {'code': 'MAINT-27', 'ends_on': (today + timedelta(days=500)).isoformat(), 'amount': '1', 'reason': 'x'}, ending.id)
        self.assertEqual(again.exception.code, 'ALREADY_RENEWED')

    def test_costs_view(self):
        o = self.stocked(5)  # 5 x 1000 KRW
        self.call(self.stock, 'buy_return', {'stockroom_id': str(self.room.id), 'reference': 'RMA', 'quantity': 1, 'reason': '불량', 'expected_version': o['version']}, o['id'])
        data = lifecycle.costs(self.buyer)
        self.assertEqual(data['spend_by_supplier'], [{'supplier': 'Supplier', 'currency': 'KRW', 'amount': '5000.00'}])
        contract = next(c for c in data['contracts'] if c['code'] == 'C1')
        self.assertEqual((contract['committed'], contract['utilization']), ('5000.00', 50.0))
        self.assertEqual(data['inventory'], [{'stockroom': 'Main warehouse', 'item': 'Cable', 'quantity': 4, 'currency': 'KRW', 'unit_cost': '1000.00', 'value': '4000.00'}])
        with self.assertRaises(s.BusinessError):
            lifecycle.costs(self.stock)
        self.client.force_login(self.buyer.user)
        for path in ('/procurement/costs', '/contracts', f"/procurement/orders/{o['id']}"):
            self.assertEqual(self.client.get(path).status_code, 200, path)
        self.client.force_login(self.stock.user)
        for path in ('/inventory/counts', f"/procurement/orders/{o['id']}"):
            self.assertEqual(self.client.get(path).status_code, 200, path)
        self.assertContains(self.client.get(f"/procurement/orders/{o['id']}"), '반품 이력')

    def test_count_on_empty_stockroom_creates_balance(self):
        count = self.call(self.stock, 'stock_count_open', {'stockroom_id': str(self.other_room.id), 'reason': '신규 창고'})
        line = next(l for l in count['lines'] if l['item']['code'] == 'CABLE')
        count = self.call(self.stock, 'stock_count_record', {'values': {l['item']['id']: (3 if l is line else 0) for l in count['lines']}, 'expected_version': count['version']}, count['id'])
        self.call(self.stock, 'stock_count_action', {'action': 'POST', 'reason': '최초 실사', 'expected_version': count['version']}, count['id'])
        self.assertEqual(StockBalance.objects.get(stockroom=self.other_room, item=self.bulk).quantity, 3)
