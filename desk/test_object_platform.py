"""Phase 4 of the no-code platform: status actions, dialogs, signature options, data restrictions,
relationships, list designer, search index and inbound data."""
from types import SimpleNamespace
from django.test import TestCase, override_settings
from .tests import Fixtures
from .test_objects import NoCodeHelpers
from .test_procurement import SupplyFixtures
from .models import (RoleGrant, Ticket, StatusHistory, ObjectExtension, ObjectAttributeIndex, ObjectImport, AuditEvent, ProcessRun, PurchaseOrder)
from . import object_lists, object_inbound


@override_settings(SECURE_SSL_REDIRECT=False)
class ObjectPlatformTests(NoCodeHelpers, Fixtures, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.build_fixtures()
        RoleGrant.objects.create(organization=cls.org, person=cls.peer, role='SOLUTION_OPERATOR')

    def config(self, action, object_key='INCIDENT', expected=200, **data):
        data.setdefault('expected_version', 0); data.setdefault('reason', '구성')
        response = self.post(self.admin, f'/api/v1/object-config/{object_key}/{action}', data)
        self.assertEqual(response.status_code, expected, response.content.decode())
        return response.json()

    def action(self, code, kind, params, expected=200, **extra):
        response = self.post(self.admin, '/api/v1/automation/actions', dict(code=code, name=code, object_key='INCIDENT', kind=kind, params=params, active=True, expected_version=0, reason='구성', **extra))
        self.assertEqual(response.status_code, expected, response.content.decode())
        return response.json()

    def in_progress(self):
        ticket = self.incident()
        self.ok(self.post(self.manager, f'/api/v1/incidents/{ticket.id}/assign', dict(group_id=str(self.group.id), assignee_id=str(self.agent.id), expected_version=ticket.row_version)))
        ticket.refresh_from_db()
        self.ok(self.post(self.agent, f'/api/v1/incidents/{ticket.id}/transitions', dict(action='START', expected_version=ticket.row_version)))
        ticket.refresh_from_db()
        return ticket

    def invoke(self, actor, ticket, code, values=None):
        return self.post(actor, f'/api/v1/objects/INCIDENT/{ticket.id}/actions', dict(code=code, values=values or {}))

    def test_invocable_status_action_with_dialog_runs_the_business_command(self):
        self.action('BAD', 'CHANGE_STATUS', {'action': 'EXPLODE'}, expected=422)
        self.action('BAD2', 'CHANGE_STATUS', {'action': 'RESOLVE', 'inputs': {'resolution': {'dialog': 'missing'}}}, expected=422, invocable=True, dialog=[])
        self.action('RESOLVE_NOW', 'CHANGE_STATUS', {'action': 'RESOLVE', 'inputs': {'resolution': {'dialog': 'note'}}}, invocable=True,
                    dialog=[{'key': 'note', 'label': '해결 내용', 'type': 'textarea', 'required': True}])
        ticket = self.in_progress()
        self.client.force_login(self.agent.user)
        page = self.client.get(f'/work/incidents/{ticket.id}')
        self.assertContains(page, 'RESOLVE_NOW')
        self.assertEqual(self.invoke(self.agent, ticket, 'RESOLVE_NOW').status_code, 422)  # dialog requires the note
        self.assertEqual(self.invoke(self.employee, ticket, 'RESOLVE_NOW', {'note': 'x'}).status_code, 403)  # requester cannot change the incident
        self.ok(self.invoke(self.agent, ticket, 'RESOLVE_NOW', {'note': '케이블 교체'}))
        ticket.refresh_from_db()
        self.assertEqual(ticket.status, 'CLOSED')
        self.assertEqual(ticket.incident.resolution, '케이블 교체')
        self.assertTrue(StatusHistory.objects.filter(ticket=ticket, to_status='CLOSED', actor=self.agent).exists())
        self.assertTrue(AuditEvent.objects.filter(action='OBJECT_ACTION_INVOKED', entity_id=ticket.id).exists())
        self.assertEqual(self.invoke(self.agent, ticket, 'RESOLVE_NOW', {'note': '다시'}).status_code, 409)  # business state rule still applies

    def test_signature_options_narrow_existing_buttons_and_no_code_actions(self):
        self.config('signature', option='STATUS:EXPLODE', roles=[], active=True, expected=422)
        self.config('signature', option='STATUS:RESOLVE', roles=['SERVICE_MANAGER'], active=True)
        ticket = self.in_progress()
        refused = self.post(self.agent, f'/api/v1/incidents/{ticket.id}/transitions', dict(action='RESOLVE', resolution='done', expected_version=ticket.row_version))
        self.assertEqual(refused.status_code, 403)
        self.assertEqual(refused.json()['error']['code'], 'SIGNATURE_REQUIRED')
        self.ok(self.post(self.agent, f'/api/v1/incidents/{ticket.id}/transitions', dict(action='WAIT', reason='부품 대기', hold_reason='PARTS', resume_on='2099-12-31', expected_version=ticket.row_version)))  # other actions unaffected
        ticket.refresh_from_db()
        self.ok(self.post(self.manager, f'/api/v1/incidents/{ticket.id}/transitions', dict(action='RESUME', expected_version=ticket.row_version)))
        ticket.refresh_from_db()
        self.ok(self.post(self.manager, f'/api/v1/incidents/{ticket.id}/transitions', dict(action='RESOLVE', resolution='교체', expected_version=ticket.row_version)))
        # conditional signature on attribute editing
        self.attribute('frozen', type_='boolean')
        self.config('signature', option='EDIT_ATTRIBUTES', roles=[], condition={'field': 'frozen', 'op': 'ne', 'value': True}, active=True)
        other = self.in_progress()
        self.ok(self.post(self.agent, f'/api/v1/objects/INCIDENT/{other.id}/values', dict(values={'frozen': True}, expected_version=0)))
        self.assertEqual(self.post(self.agent, f'/api/v1/objects/INCIDENT/{other.id}/values', dict(values={'frozen': False}, expected_version=1)).status_code, 403)

    def test_data_restrictions_hide_lock_and_filter_rows(self):
        self.attribute('cost_center'); self.attribute('vip', type_='boolean'); self.attribute('note')
        ticket = self.in_progress()
        self.ok(self.post(self.manager, f'/api/v1/objects/INCIDENT/{ticket.id}/values', dict(values={'cost_center': 'CC-1', 'note': 'n'}, expected_version=0)))
        self.config('restriction', code='NO_COST', kind='HIDDEN', attribute='cost_center', roles=['AGENT'], active=True)
        self.config('restriction', code='LOCK_NOTE', kind='READONLY', attribute='note', roles=[], condition={'field': 'status', 'op': 'eq', 'value': 'CLOSED'}, active=True)
        self.config('restriction', code='ALL_ROWS', kind='ROW', roles=[], active=True, expected=422)
        self.config('restriction', code='VIP_ONLY', kind='ROW', roles=['AGENT'], condition={'field': 'vip', 'op': 'eq', 'value': True}, active=True)
        self.client.force_login(self.agent.user)
        values = self.client.get(f'/api/v1/objects/INCIDENT/{ticket.id}/values').json()['values']
        self.assertNotIn('cost_center', values); self.assertEqual(values['note'], 'n')
        self.client.force_login(self.manager.user)  # manager is also AGENT: the role rule hides it for them too
        self.assertNotIn('cost_center', self.client.get(f'/api/v1/objects/INCIDENT/{ticket.id}/values').json()['values'])
        self.assertEqual(self.post(self.agent, f'/api/v1/objects/INCIDENT/{ticket.id}/values', dict(values={'cost_center': 'X'}, expected_version=1)).status_code, 403)
        self.ok(self.post(self.agent, f'/api/v1/objects/INCIDENT/{ticket.id}/values', dict(values={'vip': True}, expected_version=1)))
        self.client.force_login(self.agent.user)
        self.assertEqual(self.client.get(f'/api/v1/objects/INCIDENT/{ticket.id}/values').status_code, 404)  # ROW restriction
        self.assertEqual(self.client.get(f'/work/incidents/{ticket.id}').status_code, 404)
        # phase C: the hand-built incident list, its API and search apply the ROW restriction too
        self.assertNotContains(self.client.get('/work/incidents'), ticket.number)
        self.client.force_login(self.employee.user)  # requester has no AGENT role: the rule does not apply
        self.assertEqual(self.client.get(f'/api/v1/incidents/{ticket.id}').status_code, 200)
        self.client.force_login(self.agent.user)
        other = self.in_progress()
        queue = [r['id'] for r in self.client.get('/api/v1/incidents?scope=queue').json()['items']]
        self.assertIn(str(other.id), queue); self.assertNotIn(str(ticket.id), queue)
        self.ok(self.post(self.agent, f'/api/v1/objects/INCIDENT/{other.id}/values', dict(values={'note': 'a'}, expected_version=0)))
        other.refresh_from_db()
        self.ok(self.post(self.agent, f'/api/v1/incidents/{other.id}/transitions', dict(action='RESOLVE', resolution='r', expected_version=other.row_version)))
        self.assertEqual(self.post(self.agent, f'/api/v1/objects/INCIDENT/{other.id}/values', dict(values={'note': 'b'}, expected_version=1)).status_code, 403)  # READONLY once closed

    def test_list_designer_search_index_and_relationship_count(self):
        self.attribute('owner_team')
        self.config('relationship', key='assets', name='자산', target_key='ASSET', source='BUILTIN', source_name='assets', active=True)
        self.config('relationship', key='bad', name='x', target_key='CI', source='BUILTIN', source_name='assets', active=True, expected=422)
        self.config('list', code='BAD', name='x', columns=['nope'], sort_key='created_at', active=True, expected=422)
        self.config('list', code='TEAM', name='팀별 장애', columns=['number', 'owner_team', 'assets.count'], sort_key='owner_team', sort_desc=False,
                    condition={'field': 'owner_team', 'op': 'not_empty'}, active=True)
        first, second, third = self.in_progress(), self.in_progress(), self.in_progress()
        for ticket, team in ((first, 'Network'), (second, 'Apps')):
            self.ok(self.post(self.manager, f'/api/v1/objects/INCIDENT/{ticket.id}/values', dict(values={'owner_team': team}, expected_version=0)))
        first.refresh_from_db()
        self.ok(self.post(self.agent, f'/api/v1/incidents/{first.id}/resources', dict(resource_type='ASSET', resource_id=str(self.asset.id), expected_version=first.row_version)))
        self.assertEqual(ObjectAttributeIndex.objects.filter(key='owner_team').count(), 2)
        self.client.force_login(self.manager.user)
        data = self.client.get('/api/v1/objects/INCIDENT/lists/TEAM').json()
        self.assertEqual([row['values'][1] for row in data['rows']], ['Apps', 'Network'])  # filtered and sorted
        self.assertEqual(data['rows'][1]['values'][2], 1)
        found = self.client.get('/api/v1/objects/INCIDENT/lists/TEAM?q=netw').json()
        self.assertEqual([row['id'] for row in found['rows']], [str(first.id)])  # search uses the index
        self.assertEqual(self.client.get('/api/v1/objects/INCIDENT/search?attribute=owner_team&value=apps').json()['results'][0]['id'], str(second.id))
        self.assertContains(self.client.get('/objects/INCIDENT/lists/TEAM'), 'Network')
        self.client.force_login(self.employee.user)  # requester sees only their own incidents
        self.assertEqual(self.client.get('/api/v1/objects/INCIDENT/lists/TEAM').json()['total'], 2)
        self.client.force_login(self.peer.user)
        self.assertEqual(self.client.get('/api/v1/objects/INCIDENT/lists/TEAM').json()['total'], 0)
        ObjectAttributeIndex.objects.all().delete()
        self.assertEqual(object_lists.rebuild(self.org), 2)
        self.assertIsNotNone(third)

    def test_csv_import_updates_only_extension_attributes_row_by_row(self):
        self.attribute('owner_team'); self.attribute('score', type_='integer')
        first, second = self.in_progress(), self.in_progress()
        csv = f'number,team,score\n{first.number},Network,5\n{second.number},Apps,oops\nINC-NOPE,Ghost,1\n'
        # orgadmin may configure but is not incident staff: every row is "not found" for them
        self.assertEqual(self.ok(self.post(self.admin, '/api/v1/object-config/INCIDENT/import', dict(csv=csv, match_column='number', mapping={'team': 'owner_team'}, dry_run=True, reason='x')))['counts']['not_found'], 3)
        RoleGrant.objects.create(organization=self.org, person=self.manager, role='SOLUTION_OPERATOR')
        dry = self.ok(self.post(self.manager, '/api/v1/object-config/INCIDENT/import', dict(csv=csv, match_column='number', mapping={'team': 'owner_team', 'score': 'score'}, dry_run=True, reason='이관')))
        self.assertEqual(dry['counts'], dict(updated=1, unchanged=0, created=0, not_found=1, failed=1, rows=3))
        self.assertFalse(ObjectExtension.objects.exists())
        self.assertEqual(self.post(self.employee, '/api/v1/object-config/INCIDENT/import', dict(csv=csv, match_column='number', mapping={'team': 'owner_team'}, reason='x')).status_code, 403)
        result = self.ok(self.post(self.manager, '/api/v1/object-config/INCIDENT/import', dict(csv=csv, match_column='number', mapping={'team': 'owner_team', 'score': 'score'}, reason='이관')))
        self.assertEqual(result['counts']['updated'], 1)
        self.assertEqual(ObjectExtension.objects.get(object_id=first.id).values, {'owner_team': 'Network', 'score': 5})
        self.assertFalse(ObjectExtension.objects.filter(object_id=second.id).exists())  # invalid row rolled back on its own
        self.assertEqual(ObjectImport.objects.filter(dry_run=False).count(), 1)
        counts = object_inbound.api_sink(SimpleNamespace(id='job-1', organization=self.org), {'items': [{'ref': second.number, 'team': 'Ops'}]},
                                         {'object_key': 'INCIDENT', 'items_path': 'items', 'external_key_path': 'ref', 'record_mapping': {'owner_team': {'path': 'team'}}}, self.manager)
        self.assertEqual(counts['updated'], 1)
        self.assertEqual(ObjectExtension.objects.get(object_id=second.id).values, {'owner_team': 'Ops'})

    def test_inbound_creates_missing_objects_through_business_commands(self):
        self.attribute('owner_team')
        RoleGrant.objects.create(organization=self.org, person=self.manager, role='SOLUTION_OPERATOR')
        existing = self.in_progress()
        csv = ('number,title,description,impact,urgency,team\n'
               f'{existing.number},,,,,Network\n'
               ',프린터 고장,3층 프린터,2,2,Apps\n'
               ',설명 없음,,2,9,Apps\n'
               'INC-NOPE,유령,x,1,1,Ghost\n')
        create = {'title': 'title', 'description': 'description', 'impact': 'impact', 'urgency': 'urgency'}
        self.assertEqual(self.post(self.manager, '/api/v1/object-config/CONTRACT/import', dict(csv='code\nX\n', match_column='code', mapping={}, create={'code': 'title'}, reason='x')).status_code, 422)
        self.assertEqual(self.post(self.manager, '/api/v1/object-config/INCIDENT/import', dict(csv=csv, match_column='number', mapping={}, create={'title': 'status'}, reason='x')).status_code, 422)
        before = Ticket.objects.count()
        dry = self.ok(self.post(self.manager, '/api/v1/object-config/INCIDENT/import', dict(csv=csv, match_column='number', mapping={'team': 'owner_team'}, create=create, dry_run=True, reason='이관')))
        self.assertEqual(dry['counts'], dict(updated=1, unchanged=0, created=1, not_found=1, failed=1, rows=4))
        self.assertEqual(Ticket.objects.count(), before)
        result = self.ok(self.post(self.manager, '/api/v1/object-config/INCIDENT/import', dict(csv=csv, match_column='number', mapping={'team': 'owner_team'}, create=create, reason='이관')))
        self.assertEqual(result['counts']['created'], 1)
        made = Ticket.objects.get(title='프린터 고장')
        self.assertEqual((made.requested_by, made.incident.priority), (self.manager, 3))
        self.assertEqual(ObjectExtension.objects.get(object_id=made.id).values, {'owner_team': 'Apps'})
        self.assertTrue(AuditEvent.objects.filter(action='INCIDENT_CREATED', entity_id=made.id).exists())
        self.assertTrue(StatusHistory.objects.filter(ticket=made).exists())
        # the create command runs with the importer's own rights: an employee importer is refused before parsing
        self.assertEqual(self.post(self.employee, '/api/v1/object-config/INCIDENT/import', dict(csv=csv, match_column='number', mapping={}, create=create, reason='x')).status_code, 403)
        job = SimpleNamespace(id='job-7', organization=self.org)
        settings = {'object_key': 'INCIDENT', 'items_path': 'items', 'record_mapping': {'owner_team': {'path': 'team'}},
                    'create_mapping': {'title': {'path': 'subject'}, 'description': {'path': 'body'}, 'impact': {'path': 'impact', 'default': 3}, 'urgency': {'path': 'urgency', 'default': 3}}}
        counts = object_inbound.api_sink(job, {'items': [{'subject': '모니터 깜빡임', 'body': '2층', 'team': 'Desk'}]}, settings, self.manager)
        self.assertEqual(counts['created'], 1)
        made = Ticket.objects.get(title='모니터 깜빡임')
        self.assertEqual((made.incident.priority, ObjectExtension.objects.get(object_id=made.id).values), (5, {'owner_team': 'Desk'}))
        # Blank optional text cells (asset model) are sent as '' rather than dropped.
        RoleGrant.objects.create(organization=self.org, person=self.manager, role='ASSET_MANAGER')
        asset_csv = 'asset_no,name,model,location\nNEW-1,신규 노트북,,본사\n'
        result = self.ok(self.post(self.manager, '/api/v1/object-config/ASSET/import', dict(csv=asset_csv, match_column='asset_no', mapping={}, create={'name': 'name', 'model': 'model', 'location': 'location'}, reason='이관')))
        self.assertEqual(result['counts']['created'], 1, result)
        from .models import Asset
        self.assertEqual(Asset.objects.get(asset_no='NEW-1').model, '')

    def test_workflow_node_changes_object_status(self):
        self.attribute('note')
        version = self.publish(dict(start='start', object_key='INCIDENT', fields=[dict(key='note', label='메모', type='text', required=False)], nodes=[
            dict(key='start', label='시작', type='START', next='resolve'),
            dict(key='resolve', label='해결', type='ACTION', action='CHANGE_OBJECT_STATUS', status_action='RESOLVE', inputs={'resolution': {'field': 'note'}}, next='end'),
            dict(key='end', label='종료', type='END')]))
        self.ok(self.post(self.admin, '/api/v1/object-config/INCIDENT/workflow', dict(version_id=str(version.id), auto_start=False, active=True, expected_version=0, reason='연결')))
        empty = self.in_progress()
        self.assertEqual(self.post(self.agent, f'/api/v1/objects/INCIDENT/{empty.id}/workflow', {}).status_code, 422)  # RESOLVE needs a resolution
        self.assertFalse(ProcessRun.objects.exists())
        ticket = self.in_progress()
        self.ok(self.post(self.agent, f'/api/v1/objects/INCIDENT/{ticket.id}/values', dict(values={'note': '재부팅'}, expected_version=0)))
        run = self.ok(self.post(self.agent, f'/api/v1/objects/INCIDENT/{ticket.id}/workflow', {}), 201)
        ticket.refresh_from_db()
        self.assertEqual((ticket.status, ticket.incident.resolution), ('CLOSED', '재부팅'))
        self.assertEqual(ProcessRun.objects.get(id=run['id']).status, 'COMPLETED')


@override_settings(SECURE_SSL_REDIRECT=False)
class ObjectRelationshipTests(NoCodeHelpers, SupplyFixtures, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.build_supply()

    def test_relationship_values_respect_the_readers_view_of_the_related_object(self):
        RoleGrant.objects.create(organization=self.org, person=self.buyer, role='SOLUTION_OPERATOR')
        self.ok(self.post(self.admin, '/api/v1/object-config/PURCHASE_ORDER/relationship', dict(key='contract', name='계약', target_key='CONTRACT', source='BUILTIN', source_name='contract', active=True, expected_version=0, reason='관계')))
        order = PurchaseOrder.objects.get(id=self.ready_order()['id'])
        values = object_lists.relation_values(self.org, 'PURCHASE_ORDER', order, self.buyer)
        self.assertEqual(values['contract.code'], 'C1'); self.assertEqual(values['contract.amount'], '10000.00')
        stock_view = object_lists.relation_values(self.org, 'PURCHASE_ORDER', order, self.stock)  # ASSET_MANAGER sees the contract, not its amount
        self.assertEqual(stock_view['contract.code'], 'C1'); self.assertNotIn('contract.amount', stock_view)
        self.ok(self.post(self.admin, '/api/v1/object-config/PURCHASE_ORDER/list', dict(code='PO_C1', name='C1 발주', columns=['number', 'contract.code', 'contract.amount'], sort_key='number',
                condition={'field': 'contract.code', 'op': 'eq', 'value': 'C1'}, active=True, expected_version=0, reason='목록')))
        self.client.force_login(self.stock.user)
        row = self.client.get('/api/v1/objects/PURCHASE_ORDER/lists/PO_C1').json()['rows'][0]
        self.assertEqual(row['values'][1], 'C1'); self.assertIsNone(row['values'][2])
        from .models import CommTemplate
        from . import automation
        template = CommTemplate.objects.create(organization=self.org, code='PO', name='PO', object_key='PURCHASE_ORDER', subject='{{number}}', body='계약 {{contract.code}} 금액 {{contract.amount}}', recipients=[{'kind': 'OBJECT_ROLE', 'role': 'requester'}], updated_by=self.admin)
        created = automation.send(self.buyer, template, 'PURCHASE_ORDER', order, [self.buyer, self.stock])
        bodies = {n.recipient_id: n.body for n in created}
        self.assertIn('10000', bodies[self.buyer.id]); self.assertNotIn('10000', bodies[self.stock.id])
