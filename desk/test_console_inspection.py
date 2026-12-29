"""Defects found by pressing every button on the screens (docs/audits/2026-12-30-screen-inspection.md): each stays fixed."""
from unittest.mock import patch

from django.test import Client, TestCase, override_settings

from . import lookups, stage_actions, stage_fields
from .models import Asset, AssetCustody, CatalogVersion, CIRelation, Membership, RoleGrant, Ticket
from .test_common_procedures import CommonCase
from .test_procurement import SupplyFixtures
from .test_resource_steps import StepBase


class AssetScreenTests(StepBase):
    def test_a_repeated_number_or_serial_is_named(self):
        data = dict(asset_no='PC-1', name='노트북', manufacturer='LG', model='', serial_number='S-1', location='창고', portal_visible=False, reason='입고')
        self.ok(self.post(self.admin, '/api/v1/assets', data), 201)
        for change, code, word in ((dict(serial_number='S-2'), 'DUPLICATE_ASSET_NO', 'PC-1'), (dict(asset_no='PC-2'), 'DUPLICATE_SERIAL', 'S-1')):
            error = self.ok(self.post(self.admin, '/api/v1/assets', dict(data, **change)), 409)['error']
            self.assertEqual(error['code'], code); self.assertIn(word, error['message'])

    def test_the_holder_opens_the_own_asset_when_the_register_is_closed(self):
        a, other = self.issued(), Asset.objects.create(organization=self.org, asset_no='PC-9', name='다른 자산', status='STOCK')
        self.policy('menu.resources', shown='STAFF')
        self.assertIn(a.asset_no, self.page(self.employee, f'/assets/{a.id}'))
        client = Client(); client.force_login(self.employee.user)
        for path in (f'/assets/{other.id}', '/assets'): self.assertEqual(client.get(path).status_code, 403, path)

    def test_an_asset_and_its_items_show_each_other(self):
        a = self.new_asset()
        server, database = self.item('SRV-1', asset=a), self.item('DB-1', type='DATABASE')
        CIRelation.objects.create(organization=self.org, source=database, target=server, type='RUNS_ON', created_by=self.admin)
        asset, item = self.page(self.admin, f'/assets/{a.id}'), self.page(self.admin, f'/cis/{server.id}')
        for number in ('SRV-1', 'DB-1'): self.assertIn(number, asset)
        for number in (a.asset_no, 'DB-1', '상대 → 이 항목'): self.assertIn(number, item)

    def test_a_free_asset_is_offered_to_an_item(self):
        self.package('CI')  # one asset, one item
        a = self.new_asset(); self.item('SRV-1', asset=a)
        free = Asset.objects.create(organization=self.org, asset_no='SV-2', name='서버', status='STOCK')
        offered = set(lookups.SOURCES['asset'][0](self.admin, {}))
        self.assertIn(free, offered); self.assertNotIn(a, offered)

    def test_the_input_box_allows_what_the_server_allows(self):
        self.assertGreaterEqual(stage_actions._setting('INCIDENT', 'escalate_minutes', 240)['max'], 240)  # the designer refused the value of the standard


class RequestScreenTests(CommonCase):
    def test_without_a_head_the_message_says_what_to_set(self):
        self.policy('request.approver', who='HEAD')
        Membership.objects.filter(person=self.head).delete()
        self.assertIn('부서장', self.request(self.asked, 422)['error']['message'])

    def test_a_refused_form_names_the_fields(self):
        message = self.post(self.employee, '/api/v1/incidents', 400, title='x', junction='y')['error']['message']
        self.assertIn('빠진 항목: description', message); self.assertIn('받지 않는 항목: junction', message)

    def test_an_asset_manager_reaches_the_request_that_waits_for_an_asset(self):
        RoleGrant.objects.create(organization=self.org, person=self.other, role='ASSET_MANAGER')
        version = CatalogVersion.objects.create(organization=self.org, item=self.plain.item, version=2, name='장비 신청', description='r', fulfillment_group=self.group,
                                                approval_required=False, public_to_org=True, available=True, fields=[], asset_action='ISSUE')
        t = self.request(version)
        self.assertEqual(self.get(self.other, f'/portal/requests/{t.id}').status_code, 404)
        Ticket.objects.filter(id=t.id).update(status='IN_PROGRESS', assignee=self.agent)
        self.assertEqual(self.get(self.other, f'/portal/requests/{t.id}').status_code, 200)
        a = Asset.objects.create(organization=self.org, asset_no='PC-1', name='노트북', status='STOCK')
        t.refresh_from_db()
        self.assertIn(str(t.id), self.get(self.other, f'/assets/{a.id}').content.decode())
        self.post(self.other, f'/api/v1/assets/{a.id}/actions', action='ISSUE', person_id=str(self.employee.id), location='자리', reason='지급', expected_version=a.row_version,
                  service_request_id=str(t.id), expected_request_version=t.row_version)
        self.assertEqual(AssetCustody.objects.get(asset=a).issue_request_id, t.id)

    def test_the_current_version_is_ready_to_be_changed(self):
        page = self.get(self.manager, '/console/catalog')
        self.assertEqual(page.context['current']['A']['approver_name'], self.manager.display_name)
        self.assertContains(page, 'data-new-version="A"')


@override_settings(SECURE_SSL_REDIRECT=False)
class ReceiptTests(SupplyFixtures, TestCase):
    @classmethod
    def setUpTestData(cls): cls.build_supply()

    def test_a_receipt_asks_what_the_registration_of_an_asset_asks(self):
        order = self.ready_order(self.serial, 1)
        with patch.object(stage_fields, 'created') as saved:
            self.call(self.stock, 'buy_receipt', dict(stockroom_id=str(self.room.id), quantity=1, reference='R-1', serials=[dict(asset_no='S-1', serial_number='1')], reason='입고',
                                                      expected_version=order['version'], fields={'asset_type': 'LAPTOP'}), order['id'])
        self.assertEqual(saved.call_args.args[3], {'asset_type': 'LAPTOP'})


class ItemListTests(StepBase):
    def test_items_are_found_by_number_and_by_type(self):
        self.item('SRV-7', name='업무 서버'); self.item('DB-7', name='업무 DB', type='DATABASE', status='INACTIVE')
        for query, shown, left in (('q=srv-7', '업무 서버', '업무 DB'), ('type=DATABASE', '업무 DB', '업무 서버'), ('status=INACTIVE', '업무 DB', '업무 서버')):
            with self.subTest(query=query):
                page = self.page(self.admin, f'/cis?{query}')
                self.assertIn(shown, page); self.assertNotIn(left, page)

    def test_steps_that_wait_for_a_person_are_in_the_own_work(self):
        from . import my_work
        parts = my_work.handled(self.agent)
        self.assertEqual(parts[-1][0].model.__name__, 'ProcessTask')


class ObjectListFormTests(CommonCase):
    """The list form proposes a sort attribute the object really has, and a taken code is named as such."""
    def test_the_proposed_sort_attribute_is_accepted(self):
        import json
        from . import objects
        self.client.force_login(self.admin.user)
        for key in objects.OBJECTS:
            page = self.client.get(f'/console/objects/{key}')
            if page.status_code != 200 or 'default_sort' not in page.context: continue
            with self.subTest(key):
                data = dict(code=f'ZL_{key}'[:40], name='목록', columns=[page.context['default_sort']], sort_key=page.context['default_sort'], active=True, expected_version=0, reason='점검')
                send = lambda: self.client.post(f'/api/v1/object-config/{key}/list', json.dumps(data), content_type='application/json', HTTP_IDEMPOTENCY_KEY=f'{key}-{self.shots()}')
                first = send(); self.assertEqual(first.status_code, 200, (data, first.content.decode()))
                again = send()
                self.assertEqual((again.status_code, again.json()['error']['code']), (409, 'DUPLICATE_CODE'))

    def shots(self):
        import uuid
        return uuid.uuid4().hex
