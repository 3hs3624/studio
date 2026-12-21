"""Operator NUMERIC / TABLE (CROSSOVER) domains (engine R4, ADR-059)."""
from django.test import TestCase, override_settings
from .tests import Fixtures
from .test_objects import NoCodeHelpers
from .objects import spec
from . import domains, packages


@override_settings(SECURE_SSL_REDIRECT=False)
class DomainTests(NoCodeHelpers, Fixtures, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.build_fixtures()

    def domain(self, code, kind, definition, expected=200, version=0, active=True):
        response = self.post(self.admin, f'/api/v1/metadata/domains/{code}', dict(name=code + ' 도메인', type=kind, definition=definition, active=active,
                                                                                    expected_version=version, reason='도메인'))
        self.assertEqual(response.status_code, expected, response.content.decode())
        return response.json()

    def values(self, ticket, values, version, expected=200, actor=None):
        response = self.post(actor or self.manager, f'/api/v1/objects/INCIDENT/{ticket.id}/values', dict(values=values, expected_version=version))
        self.assertEqual(response.status_code, expected, response.content.decode())
        return response.json()

    def stored(self, ticket):
        from .objects import extension
        row = extension(self.org, 'INCIDENT', ticket.id)
        return row.values if row else {}

    def test_numeric_domain_values_and_ranges(self):
        for bad in ({}, {'values': [{'value': 'x'}]}, {'ranges': [{'min': '5', 'max': '1'}]}, {'ranges': [{'min': '0', 'max': '1', 'step': '0'}]},
                    {'values': [{'value': '1'}, {'value': '1.0'}]}):
            self.assertEqual(self.domain('DISK_GB', 'NUMERIC', bad, 422)['error']['code'], 'INVALID_DOMAIN')
        self.domain('DISK_GB', 'NUMERIC', {'other': 1}, 400)
        self.domain('CC_DISK', 'NUMERIC', {'values': [{'value': '1'}]}, 422)
        self.domain('INCIDENTSTATUS', 'NUMERIC', {'values': [{'value': '1'}]}, 409)  # system status domain
        saved = self.domain('DISK_GB', 'NUMERIC', {'values': [{'value': '8', 'label': '8 GB'}, {'value': '16.0'}], 'ranges': [{'min': '100', 'max': '1000', 'step': '100'}]})
        self.assertEqual(saved['definition']['values'][1], {'value': '16', 'label': '16'})
        self.domain('DISK_GB', 'TABLE', {'object': 'ASSET', 'value_attribute': 'asset_no'}, 422, version=1)  # type is fixed
        # binding: numeric attributes only, default must be allowed
        self.attribute('disk_text', options={'domain': 'DISK_GB'}, expected=422)
        self.attribute('disk_bad', type_='integer', options={'domain': 'DISK_GB', 'default': 50}, expected=422)
        self.attribute('disk_gb', type_='integer', options={'domain': 'DISK_GB'})
        ticket = self.incident()
        self.values(ticket, {'disk_gb': 16}, 0)
        self.values(ticket, {'disk_gb': 300}, 1)
        for bad in (17, 350, 1100):
            self.assertEqual(self.values(ticket, {'disk_gb': bad}, 2, 422)['error']['code'], 'INVALID_DOMAIN')
        self.assertEqual(self.stored(ticket)['disk_gb'], 300)
        # the catalog shows the binding; a stopped domain no longer restricts values
        self.client.force_login(self.admin.user)
        page = self.client.get('/console/domains/DISK_GB')
        self.assertContains(page, 'data-domain-form'); self.assertContains(page, '8 GB'); self.assertContains(page, 'INCIDENT.disk_gb')
        self.assertEqual(self.client.get('/api/v1/metadata/domains/DISK_GB').json()['definition']['ranges'][0]['step'], '100')
        self.domain('DISK_GB', 'NUMERIC', saved['definition'], version=1, active=False)
        self.values(ticket, {'disk_gb': 17}, 2)
        # values-only domains become select options on screens
        self.domain('SIZES', 'NUMERIC', {'values': [{'value': '8', 'label': '8 GB'}, {'value': '16', 'label': '16 GB'}]})
        self.assertEqual(domains.options(self.manager, {'domain': 'SIZES', 'type': 'integer'}), [{'code': '8', 'label': '8 GB'}, {'code': '16', 'label': '16 GB'}])
        self.assertIsNone(domains.options(self.manager, {'domain': 'DISK_GB', 'type': 'integer'}))  # stopped
        exported = {c[1]: c[3] for c in packages.components(self.org) if c[0] == 'domain'}
        self.assertEqual(exported['SIZES']['type'], 'NUMERIC')

    def test_table_domain_validates_against_readable_records_and_crosses_over(self):
        self.attribute('asset_name')
        self.attribute('asset_ref')
        for bad in ({'object': 'NOPE', 'value_attribute': 'x'}, {'object': 'ASSET', 'value_attribute': 'nope'},
                    {'object': 'ASSET', 'value_attribute': 'asset_no', 'crossover': [{'source': 'nope', 'target': 'asset_name'}]},
                    {'object': 'ASSET', 'value_attribute': 'asset_no', 'condition': {'field': 'nope', 'op': 'eq', 'value': 1}}):
            self.domain('ASSETS', 'TABLE', bad, 422)
        definition = {'object': 'ASSET', 'value_attribute': 'asset_no', 'label_attribute': 'name',
                      'condition': {'field': 'asset_no', 'op': 'ne', 'value': 'A2'}, 'crossover': [{'source': 'name', 'target': 'asset_name'}]}
        self.domain('ASSETS', 'TABLE', definition)
        self.attribute('asset_ref2', object_key='PROBLEM', options={'domain': 'ASSETS'}, expected=422)  # PROBLEM has no asset_name
        self.attribute('asset_ref', options={'domain': 'ASSETS'}, expected=200, expected_version=1)
        self.domain('ASSETS', 'TABLE', dict(definition, crossover=[{'source': 'name', 'target': 'missing'}]), 409, version=1)
        ticket = self.incident()
        visible = set(spec('ASSET')['query'](self.manager).values_list('asset_no', flat=True))
        self.assertIn('A1', visible)
        self.values(ticket, {'asset_ref': 'A1'}, 0)
        self.assertEqual(self.stored(ticket)['asset_name'], 'Public laptop')  # CROSSOVER
        self.values(ticket, {'asset_ref': 'A1', 'asset_name': '직접 입력'}, 1)
        self.assertEqual(self.stored(ticket)['asset_name'], '직접 입력')  # the same request wins over crossover
        self.assertEqual(self.values(ticket, {'asset_ref': 'A2'}, 2, 422)['error']['code'], 'INVALID_DOMAIN')  # excluded by the condition
        self.assertEqual(self.values(ticket, {'asset_ref': 'B1'}, 2, 422)['error']['code'], 'INVALID_DOMAIN')  # other organization
        codes = {o['code'] for o in domains.options(self.manager, {'domain': 'ASSETS', 'type': 'text'})}
        self.assertEqual(codes, visible - {'A2'})
        self.assertIn({'code': 'A1', 'label': 'A1 · Public laptop'}, domains.options(self.manager, {'domain': 'ASSETS', 'type': 'text'}))
        # a reader who cannot see the record cannot enter it either
        for person in (self.employee, self.agent, self.peer):
            if 'A1' not in set(spec('ASSET')['query'](person).values_list('asset_no', flat=True)):
                with self.assertRaises(Exception): domains.check(person, {'domain': 'ASSETS', 'label': '자산'}, 'A1')

    def test_custom_object_fields_use_domains(self):
        import json, uuid
        self.domain('SIZES', 'NUMERIC', {'values': [{'value': '8'}, {'value': '16'}]})
        self.domain('ASSETS', 'TABLE', {'object': 'ASSET', 'value_attribute': 'asset_no', 'crossover': [{'source': 'name', 'target': 'asset_name'}]})
        self.client.force_login(self.admin.user)
        post = lambda path, data: self.client.post('/api/v1/admin/entities' + path, json.dumps(data), content_type='application/json', HTTP_IDEMPOTENCY_KEY=uuid.uuid4().hex)
        bad = post('', dict(code='DOM_BAD', name='x', fields=[{'key': 'size', 'label': '크기', 'type': 'text', 'required': False, 'domain': 'SIZES'}], expected_version=0, reason='초안'))
        self.assertEqual(bad.status_code, 422, bad.content.decode())
        fields = [{'key': 'size', 'label': '크기', 'type': 'integer', 'required': False, 'domain': 'SIZES'},
                  {'key': 'asset', 'label': '자산', 'type': 'text', 'required': False, 'domain': 'ASSETS'},
                  {'key': 'asset_name', 'label': '자산 이름', 'type': 'text', 'required': False}]
        draft = post('', dict(code='DOM_OK', name='도메인', fields=fields, expected_version=0, reason='초안'))
        self.assertEqual(draft.status_code, 201, draft.content.decode())
        published = post('/' + draft.json()['id'] + '/publish', dict(expected_version=1, reason='게시'))
        self.assertIn(published.status_code, (200, 201), published.content.decode())
        schema = published.json()['published']['id']
        made = post('/' + draft.json()['id'] + '/records', dict(schema_version_id=schema, values={'size': 8, 'asset': 'A1'}))
        self.assertEqual(made.status_code, 201, made.content.decode())
        self.assertEqual(made.json()['values']['asset_name'], 'Public laptop')
        for values in ({'size': 9}, {'asset': 'ZZ'}):
            refused = post('/' + draft.json()['id'] + '/records', dict(schema_version_id=schema, values=values))
            self.assertEqual(refused.status_code, 422, refused.content.decode())
