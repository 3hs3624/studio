"""Safe formulas: calculated attributes, default formulas, conditional required, validation rules (engine R6, ADR-061)."""
import datetime
import json
import uuid
from decimal import Decimal

from django.test import SimpleTestCase, TestCase, override_settings
from django.utils import timezone

from .tests import Fixtures
from .test_objects import NoCodeHelpers
from . import formulas
from .formulas import FormulaError, parse, evaluate


class FormulaLanguageTests(SimpleTestCase):
    def test_only_the_safe_subset_is_accepted(self):
        names = {'a', 'b', 'name', 'day'}
        for bad in ("__import__('os')", 'a.real', 'a[0]', '2 ** 10', 'lambda: 1', '[x for x in a]', 'unknown + 1', 'open("x")',
                    'ROUND(a, digits=1)', 'ROUND(*a)', 'a if b', '', 'x' * 1001, 'ABS(' * 25 + 'a' + ')' * 25, ' + '.join(['a'] * 120),
                    'a in [b]', "f'{a}'", 'a := 1', '{a: 1}', 'ABS()', 'TODAY(1)'):
            with self.assertRaises(FormulaError, msg=bad): parse(bad, names)
        for good in ('a + b * 2', "name + '-' + TEXT(a)", "a if b > 0 else -a", "name in ['X', 'Y'] and not ISBLANK(day)", 'ROUND(a / 3, 2)'):
            parse(good, names)

    def test_evaluation(self):
        data = dict(a=2, b='10.50', name='Disk', day='2026-12-21', none=None, zero=0)
        self.assertEqual(evaluate('a * b', data), Decimal('21.00'))
        self.assertEqual(evaluate("name + '-' + TEXT(a)", data), 'Disk-2')
        self.assertIsNone(evaluate('none + 1', data))
        self.assertIsNone(evaluate('a / zero', data))  # runtime errors give a missing value
        self.assertIs(evaluate("name in ['Disk', 'Tape']", data), True)
        self.assertIs(evaluate('a == 2.0', data), True)
        self.assertEqual(evaluate('ADD_DAYS(day, 10)', data), '2026-12-31')
        self.assertEqual(evaluate("DAYS_BETWEEN(day, '2027-01-01')", data), Decimal(11))
        self.assertEqual(evaluate('ROUND(a / 3, 2)', data), Decimal('0.67'))
        self.assertEqual(evaluate('MAX(a, b, none)', data), Decimal('10.50'))
        self.assertEqual(evaluate("COALESCE(none, name)", data), 'Disk')
        self.assertIsNone(evaluate("CONCAT(name, name)" + ' + name' * 0 + " * 2", data))  # text * number is refused at run time
        big = ' + '.join(["CONCAT(name, name, name, name, name, name, name, name, name, name, name, name, name, name, name, name, name, name, name, name)"] * 1)
        self.assertEqual(len(evaluate(big, dict(name='x' * 150))), 3000)
        self.assertIsNone(evaluate(big, dict(name='x' * 250)))  # text limit 4000


@override_settings(SECURE_SSL_REDIRECT=False)
class FormulaAttributeTests(NoCodeHelpers, Fixtures, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.build_fixtures()

    def values(self, ticket, values, version, expected=200):
        response = self.post(self.manager, f'/api/v1/objects/INCIDENT/{ticket.id}/values', dict(values=values, expected_version=version))
        self.assertEqual(response.status_code, expected, response.content.decode())
        return response.json()

    def stored(self, ticket):
        from .objects import extension
        return extension(self.org, 'INCIDENT', ticket.id).values

    def test_system_object_formulas(self):
        self.attribute('qty', type_='integer', options={'validation': {'expression': 'value <= 100', 'message': '100개 이하로 입력하십시오.'}})
        self.attribute('unit_cost', type_='decimal')
        for bad in ({'formula': 'total + 1'}, {'formula': 'nope * 2'}, {'formula': "__import__('os')"}, {'formula': 'qty', 'default': '1'},
                    {'validation': {'expression': 'value > 0', 'other': 1}}, {'required_when': 'qty.real'}):
            self.assertEqual(self.attribute('total', type_='decimal', options=bad, expected=422)['error']['code'], 'INVALID_FORMULA', bad)
        self.attribute('total', type_='decimal', options={'formula': 'qty * unit_cost'}, required=True, expected=422)
        self.attribute('total', type_='decimal', options={'formula': 'qty * unit_cost'})
        self.attribute('due', type_='date', options={'default_formula': 'ADD_DAYS(TODAY(), 7)'})
        self.attribute('note', options={'required_when': 'qty > 10'})
        self.attribute('urgent', type_='boolean', options={'formula': "impact == 1 or qty >= 50"})
        ticket = self.incident()
        self.values(ticket, {'qty': 2, 'unit_cost': '10.50', 'total': '999.00'}, 0)
        stored = self.stored(ticket)
        self.assertEqual(stored['total'], '21.00')  # input to a calculated attribute is replaced
        self.assertEqual(stored['due'], (timezone.localdate() + datetime.timedelta(days=7)).isoformat())
        self.assertIs(stored['urgent'], False)
        self.assertEqual(self.values(ticket, {'qty': 20}, 1, 422)['error']['code'], 'REQUIRED_FIELD')
        refused = self.values(ticket, {'qty': 200, 'note': '대량'}, 1, 422)['error']
        self.assertEqual((refused['code'], refused['message']), ('VALIDATION_RULE', 'QTY: 100개 이하로 입력하십시오.'))
        self.values(ticket, {'qty': 60, 'note': '대량'}, 1)
        stored = self.stored(ticket)
        self.assertEqual((stored['total'], stored['urgent']), ('630.00', True))
        self.assertEqual(stored['due'], (timezone.localdate() + datetime.timedelta(days=7)).isoformat())  # defaults only on creation
        # the detail panel shows calculated attributes read-only
        from .objects import panel
        fields = {f['key']: f for f in panel(self.manager, 'INCIDENT', ticket)['fields']}
        self.assertTrue(fields['total']['read_only'])
        # formula trial endpoint (config.manage, nothing saved)
        check = self.post(self.admin, '/api/v1/metadata/formulas/check', dict(object='INCIDENT', expression='qty * 2', values={'qty': 3}))
        self.assertEqual(check.json(), {'valid': True, 'result': '6'})
        self.assertEqual(self.post(self.admin, '/api/v1/metadata/formulas/check', dict(object='INCIDENT', expression='a.b')).json()['valid'], False)
        self.assertEqual(self.post(self.agent, '/api/v1/metadata/formulas/check', dict(object='INCIDENT', expression='1')).status_code, 403)

    def test_custom_object_formulas(self):
        self.client.force_login(self.admin.user)
        post = lambda path, data: self.client.post('/api/v1/admin/entities' + path, json.dumps(data), content_type='application/json', HTTP_IDEMPOTENCY_KEY=uuid.uuid4().hex)
        bad = post('', dict(code='F_BAD', name='x', fields=[{'key': 'a', 'label': 'A', 'type': 'integer', 'required': False, 'formula': 'a + 1'}], expected_version=0, reason='초안'))
        self.assertEqual(bad.status_code, 422, bad.content.decode())
        fields = [{'key': 'a', 'label': 'A', 'type': 'integer', 'required': True, 'validation': {'expression': 'value >= 0', 'message': '0 이상'}},
                  {'key': 'b', 'label': 'B', 'type': 'integer', 'required': False},
                  {'key': 'total', 'label': '합계', 'type': 'integer', 'required': False, 'formula': 'a + COALESCE(b, 0)'},
                  {'key': 'reason', 'label': '사유', 'type': 'text', 'required': False, 'required_when': 'a > 10'}]
        draft = post('', dict(code='F_OK', name='수식', fields=fields, expected_version=0, reason='초안'))
        self.assertEqual(draft.status_code, 201, draft.content.decode())
        entity = draft.json()['id']
        schema = post('/' + entity + '/publish', dict(expected_version=1, reason='게시')).json()['published']['id']
        made = post('/' + entity + '/records', dict(schema_version_id=schema, values={'a': 2, 'b': 3}))
        self.assertEqual(made.status_code, 201, made.content.decode())
        self.assertEqual(made.json()['values']['total'], 5)
        self.assertEqual(post('/' + entity + '/records', dict(schema_version_id=schema, values={'a': -1})).json()['error']['code'], 'VALIDATION_RULE')
        self.assertEqual(post('/' + entity + '/records', dict(schema_version_id=schema, values={'a': 11})).json()['error']['code'], 'REQUIRED_FIELD')
        # updates through the object API (custom object) recompute
        record = made.json()['id']
        from .objects import store
        from .models import EntityRecord
        from django.db import transaction
        row = EntityRecord.objects.get(id=record)
        with transaction.atomic(): store(self.admin, 'ENT_F_OK', row, {'b': 10}, expected=row.row_version)
        row.refresh_from_db()
        self.assertEqual(row.values['total'], 12)
