"""Apply Configuration Changes (engine P1, ADR-011): real columns, custom object tables, write-through and DB filters."""
import uuid
from django.db import connection
from django.test import TestCase, override_settings
from .tests import Fixtures
from .test_objects import NoCodeHelpers
from .models import MetaAttribute, MetaObject, ConfigApplyRun, EntityDefinition, EntitySchemaVersion, EntityRecord, AuditEvent
from . import physical


def raw(sql, params=()):
    with connection.cursor() as cursor:
        cursor.execute(sql, params)
        return cursor.fetchall()


@override_settings(SECURE_SSL_REDIRECT=False)
class ConfigApplyTests(NoCodeHelpers, Fixtures, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.build_fixtures()

    def values(self, ticket, values, version):
        return self.ok(self.post(self.manager, f'/api/v1/objects/INCIDENT/{ticket.id}/values', dict(values=values, expected_version=version)))

    def apply(self, actor=None, expected=200):
        response = self.post(actor or self.admin, '/api/v1/metadata/apply', dict(reason='구성 적용'))
        self.assertEqual(response.status_code, expected, response.content.decode())
        return response.json()

    def column(self, ticket, col):
        return raw(f'SELECT {physical.qn(col)} FROM desk_ticket WHERE id = %s', [physical._id(ticket.id)])[0][0]

    def test_extension_attributes_become_columns_with_backfill_and_write_through(self):
        self.attribute('score', 'integer'); self.attribute('owner_team')
        first, second = self.incident(), self.incident()
        self.values(first, {'score': 7, 'owner_team': 'NET'}, 0)
        self.values(second, {'score': 2}, 0)
        self.client.force_login(self.admin.user)
        pending = self.ok(self.client.get('/api/v1/metadata/apply'))['pending']
        self.assertEqual({(w['table'], w['column']) for w in pending}, {('desk_ticket', 'x_score'), ('desk_ticket', 'x_owner_team')})
        result = self.apply()
        self.assertEqual((result['status'], result['counts']['columns'], result['counts']['backfilled']), ('APPLIED', 2, 2))
        self.assertTrue(any('ALTER TABLE' in sql and 'x_score' in sql for sql in result['statements']))
        self.assertTrue({'x_score', 'x_owner_team'} <= physical._columns('desk_ticket'))
        self.assertEqual((self.column(first, 'x_score'), self.column(first, 'x_owner_team'), self.column(second, 'x_owner_team')), (7, 'NET', None))
        self.assertTrue(MetaAttribute.objects.get(organization=self.org, object__key='INCIDENT', key='score').applied)
        self.values(second, {'score': 9, 'owner_team': 'APP'}, 1)  # write-through after apply
        self.assertEqual((self.column(second, 'x_score'), self.column(second, 'x_owner_team')), (9, 'APP'))
        self.assertEqual(self.apply()['status'], 'NOTHING')
        self.assertTrue(AuditEvent.objects.filter(action='CONFIGURATION_APPLIED').exists())
        self.assertEqual(self.post(self.employee, '/api/v1/metadata/apply', dict(reason='x')).status_code, 403)

    def test_lists_filter_and_sort_on_physical_columns(self):
        self.attribute('score', 'integer'); self.attribute('owner_team')
        tickets = [self.incident() for _ in range(4)]
        for ticket, score, team in zip(tickets, [5, 1, 8, None], ['NET', 'NET', 'APP', 'NET']):
            self.values(ticket, {'owner_team': team, **({'score': score} if score is not None else {})}, 0)
        self.apply()
        self.ok(self.post(self.admin, '/api/v1/object-config/INCIDENT/list', dict(code='HIGH', name='높은 점수', columns=['number', 'score'], sort_key='score', sort_desc=True,
                    page_size=25, condition={'all': [{'field': 'score', 'op': 'gte', 'value': 2}, {'field': 'owner_team', 'op': 'in', 'value': ['NET', 'APP']}]},
                    active=True, expected_version=0, reason='목록')))
        self.client.force_login(self.manager.user)
        data = self.client.get('/api/v1/objects/INCIDENT/lists/HIGH').json()
        self.assertTrue(data['database'])
        self.assertEqual([row['values'][1] for row in data['rows']], [8, 5])
        from .condition_query import translate
        from .objects import fields
        q, exact = translate(self.org, 'INCIDENT', {'field': 'owner_team', 'op': 'empty'}, fields(self.org, 'INCIDENT'))
        self.assertTrue(exact)

    def test_direct_column_predicates_keep_null_semantics_under_negation(self):
        from .condition_query import translate
        from .objects import fields, spec
        self.attribute('score', 'integer'); self.attribute('owner_team')
        tickets = [self.incident() for _ in range(3)]
        for ticket, values in zip(tickets, [{'score': 5, 'owner_team': 'NET'}, {'score': 1, 'owner_team': 'APP'}, {}]):
            if values: self.values(ticket, values, 0)
        self.apply()
        model = spec('INCIDENT')['model']
        ids = {t.id for t in tickets}

        def match(condition):
            q, exact = translate(self.org, 'INCIDENT', condition, fields(self.org, 'INCIDENT'))
            self.assertTrue(exact)
            self.assertIn('COALESCE', str(model.objects.filter(q).query))
            return {t.id for t in model.objects.filter(q, id__in=ids)}
        first, second, blank = (t.id for t in tickets)
        self.assertEqual(match({'field': 'owner_team', 'op': 'eq', 'value': 'NET'}), {first})
        self.assertEqual(match({'field': 'owner_team', 'op': 'ne', 'value': 'NET'}), {second, blank})
        self.assertEqual(match({'field': 'owner_team', 'op': 'not_in', 'value': ['NET', 'APP']}), {blank})
        self.assertEqual(match({'not': {'field': 'score', 'op': 'gte', 'value': 2}}), {second, blank})
        self.assertEqual(match({'field': 'score', 'op': 'empty'}), {blank})

    def test_custom_object_table_created_and_filled(self):
        entity = EntityDefinition.objects.create(organization=self.org, code='VENDOR_RISK', name='공급사 위험')
        schema = EntitySchemaVersion.objects.create(organization=self.org, entity=entity, version=1, name='공급사 위험',
            fields=[{'key': 'score', 'label': '점수', 'type': 'integer'}, {'key': 'vendor', 'label': '공급사', 'type': 'text'}],
            schema_digest='x', published_by=self.admin, reason='게시', request_id=uuid.uuid4())
        record = EntityRecord.objects.create(organization=self.org, entity=entity, schema_version=schema, values={'score': 3, 'vendor': 'ACME'},
                                             created_by=self.admin, updated_by=self.admin, request_id=uuid.uuid4())
        result = self.apply()
        self.assertEqual((result['counts']['tables'], result['counts']['columns'], result['counts']['backfilled']), (1, 2, 1))
        table = MetaObject.objects.get(organization=self.org, key='ENT_VENDOR_RISK').table
        self.assertEqual(table, 'x_ent_vendor_risk')
        self.assertEqual(raw(f'SELECT x_score, x_vendor FROM {table} WHERE id = %s', [physical._id(record.id)]), [(3, 'ACME')])
        self.assertEqual(physical.pending(self.org), [])

    def test_conflicting_column_type_across_organizations_is_refused(self):
        self.attribute('score', 'integer')
        self.apply()
        response = self.post(self.foreign, '/api/v1/object-config/INCIDENT/attribute', dict(key='score', label='점수', type='text', required=False, active=True, expected_version=0, reason='x'))
        self.assertEqual(response.status_code, 200, response.content.decode())
        self.assertEqual(self.apply(self.foreign, 409)['error']['code'], 'COLUMN_CONFLICT')
        self.assertFalse(ConfigApplyRun.objects.filter(organization=self.other_org).exists())

    def test_dropped_column_is_detected_as_pending(self):
        self.attribute('score', 'integer')
        self.apply()
        MetaAttribute.objects.filter(organization=self.org, key='score').update(applied=False)
        self.assertEqual([w['column'] for w in physical.pending(self.org)], ['x_score'])
        self.assertEqual(self.apply()['counts']['columns'], 0)  # column exists: only re-marked and back-filled
        self.assertEqual(physical.pending(self.org), [])

    def test_console_shows_pending_work(self):
        self.attribute('score', 'integer')
        self.client.force_login(self.admin.user)
        page = self.client.get('/console/objects').content.decode()
        self.assertIn('x_score', page); self.assertIn('구성 적용 (1건)', page)

    def test_decimal_strings_filter_physical_columns(self):
        self.attribute('cost', 'decimal', options=dict(precision=10, scale=4))
        tickets = [self.incident() for _ in range(3)]
        for ticket, cost in zip(tickets, ['1.2500', '2.0000', '7.1250']):
            self.values(ticket, {'cost': cost}, 0)
        self.apply()
        self.assertEqual(MetaAttribute.objects.get(organization=self.org, key='cost').options, dict(precision=10, scale=4))
        if connection.vendor == 'postgresql':
            self.assertTrue(any('x_cost' in sql and 'numeric(10, 4)' in sql for sql in ConfigApplyRun.objects.get(organization=self.org).statements))
        from .condition_query import translate
        from .objects import fields
        from .models import Ticket
        def ids(condition):
            q, exact = translate(self.org, 'INCIDENT', condition, fields(self.org, 'INCIDENT'))
            self.assertTrue(exact)
            return {t.id for t in Ticket.objects.filter(q)}
        self.assertEqual(ids({'field': 'cost', 'op': 'gte', 'value': '1.25'}), {t.id for t in tickets})
        self.assertEqual(ids({'field': 'cost', 'op': 'gt', 'value': '2'}), {tickets[2].id})
        self.assertEqual(ids({'field': 'cost', 'op': 'between', 'value': ['1.3', '7.125']}), {tickets[1].id, tickets[2].id})
        self.assertEqual(ids({'field': 'cost', 'op': 'eq', 'value': '1.25'}), {tickets[0].id})
        self.assertEqual(ids({'field': 'cost', 'op': 'eq', 'value': True}), set())
        from decimal import Decimal
        self.assertEqual(Decimal(str(self.column(tickets[2], 'x_cost'))), Decimal('7.125'))
        response = self.attribute('cost', 'decimal', expected=422, options=dict(precision=12, scale=2), expected_version=1)
        self.assertEqual(response['error']['code'], 'IMMUTABLE_TYPE')

    def test_same_entity_code_in_two_organizations_shares_the_table(self):
        def publish(org, actor, value):
            entity = EntityDefinition.objects.create(organization=org, code='VENDOR_RISK', name='공급사 위험')
            schema = EntitySchemaVersion.objects.create(organization=org, entity=entity, version=1, name='공급사 위험',
                fields=[{'key': 'score', 'label': '점수', 'type': 'integer'}], schema_digest='x', published_by=actor, reason='게시', request_id=uuid.uuid4())
            return EntityRecord.objects.create(organization=org, entity=entity, schema_version=schema, values={'score': value},
                                               created_by=actor, updated_by=actor, request_id=uuid.uuid4())
        mine = publish(self.org, self.admin, 3)
        self.apply()
        theirs = publish(self.other_org, self.foreign, 9)
        result = self.apply(self.foreign)
        self.assertEqual((result['counts']['tables'], result['counts']['backfilled']), (0, 1))
        self.assertEqual(MetaObject.objects.get(organization=self.other_org, key='ENT_VENDOR_RISK').table, 'x_ent_vendor_risk')
        rows = dict(raw('SELECT id, x_score FROM x_ent_vendor_risk'))
        self.assertEqual(sorted(rows.values()), [3, 9])
        self.assertEqual(physical.pending(self.other_org), [])

    def test_objects_sharing_a_table_cannot_reuse_a_column_with_another_type(self):
        self.attribute('score', 'integer')
        self.apply()
        self.attribute('score', 'text', object_key='SERVICE_REQUEST')
        self.assertEqual(self.apply(expected=409)['error']['code'], 'COLUMN_CONFLICT')
