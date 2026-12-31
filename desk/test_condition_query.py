"""Database translation of condition expressions must agree with conditions.evaluate (phase C)."""
import itertools

from django.test import TestCase

from . import objects
from .condition_query import translate
from .conditions import evaluate, validate
from .models import Incident, ObjectAttribute, ObjectExtension, Ticket
from .object_lists import reindex
from .services import BusinessError
from .tests import Fixtures

EXPRESSIONS = [
    {'field': 'status', 'op': 'eq', 'value': 'NEW'},
    {'field': 'status', 'op': 'ne', 'value': 'NEW'},
    {'field': 'status', 'op': 'in', 'value': ['NEW', 'RESOLVED']},
    {'field': 'status', 'op': 'not_in', 'value': ['NEW']},
    {'field': 'title', 'op': 'contains', 'value': '메일'},
    {'field': 'title', 'op': 'starts_with', 'value': 'vpn'},        # inexact: cased value, casefold in Python
    {'field': 'priority', 'op': 'lte', 'value': 2},
    {'field': 'priority', 'op': 'between', 'value': [2, 4]},
    {'field': 'priority', 'op': 'ne', 'value': 3},
    {'field': 'assignee', 'op': 'empty'},
    {'field': 'assignee', 'op': 'not_empty'},
    {'field': 'team', 'op': 'eq', 'value': 'Network'},
    {'field': 'team', 'op': 'ne', 'value': 'Network'},
    {'field': 'team', 'op': 'in', 'value': ['Network', 'Apps']},
    {'field': 'team', 'op': 'not_in', 'value': ['Apps']},
    {'field': 'team', 'op': 'empty'},
    {'field': 'team', 'op': 'not_empty'},
    {'field': 'vip', 'op': 'eq', 'value': True},
    {'field': 'vip', 'op': 'ne', 'value': True},
    {'field': 'vip', 'op': 'empty'},
    {'field': 'score', 'op': 'gte', 'value': 10},
    {'field': 'score', 'op': 'eq', 'value': 7},
    {'field': 'score', 'op': 'between', 'value': [5, 12]},
    {'field': 'team', 'op': 'contains', 'value': 'net'},            # inexact: index is lower-cased
    {'field': 'score', 'op': 'lt', 'value_field': 'priority'},        # inexact: field-to-field
]


class ConditionQueryTests(Fixtures, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.build_fixtures()
        for key, type_ in (('team', 'text'), ('vip', 'boolean'), ('score', 'integer')):
            ObjectAttribute.objects.create(organization=cls.org, object_key='INCIDENT', key=key, label=key, type=type_, updated_by=cls.admin)
        titles = ['메일 장애', 'VPN 접속 불가', 'vpn 느림', '프린터', 'Mail 지연']
        statuses = ['NEW', 'ASSIGNED', 'IN_PROGRESS', 'RESOLVED', 'CLOSED']
        teams = ['Network', 'Apps', 'network', '', None, 'Network']
        for i in range(30):
            status = statuses[i % 5]
            t = Ticket.objects.create(organization=cls.org, number=f'INC-Q{i:03d}', title=titles[i % 5], description='x',
                                      requested_by=cls.employee, group=cls.group, status=status,
                                      assignee=cls.agent if status != 'NEW' and i % 3 else None)
            Incident.objects.create(ticket=t, impact=1, urgency=1, priority=1 + i % 5)
            values = {}
            team = teams[i % 6]
            if team is not None: values['team'] = team
            if i % 4 == 0: values['vip'] = True
            elif i % 4 == 1: values['vip'] = False
            if i % 7: values['score'] = i % 15
            if values or i % 2:
                ObjectExtension.objects.create(organization=cls.org, object_key='INCIDENT', object_id=t.id, values=values, updated_by=cls.admin)
                reindex(cls.org, 'INCIDENT', t.id, values)

    def check(self, expr):
        fields = objects.fields(self.org, 'INCIDENT')
        expr = validate(expr, fields, self.admin)
        tickets = list(objects.queryset(self.org, 'INCIDENT'))
        expected = {t.id for t in tickets if evaluate(expr, objects.values(self.org, 'INCIDENT', t), fields)}
        q, exact = translate(self.org, 'INCIDENT', expr, fields)
        selected = set(objects.queryset(self.org, 'INCIDENT').filter(q).values_list('id', flat=True))
        if exact: self.assertEqual(selected, expected, expr)
        else: self.assertTrue(expected <= selected, expr)
        return exact

    def test_single_conditions_agree_with_python_evaluation(self):
        exactness = [self.check(expr) for expr in EXPRESSIONS]
        inexact = {i for i, expr in enumerate(EXPRESSIONS) if expr.get('op') == 'starts_with' and expr['value'] == 'vpn'}
        self.assertEqual(exactness[-2:], [False, False])
        self.assertTrue(all(e for i, e in enumerate(exactness[:-2]) if i not in inexact))
        self.assertFalse(any(exactness[i] for i in inexact))

    def test_decimal_index_rounding_does_not_drop_matches(self):
        ObjectAttribute.objects.create(organization=self.org, object_key='INCIDENT', key='cost', label='cost', type='decimal', options={'precision': 20, 'scale': 12}, updated_by=self.admin)
        t = Ticket.objects.filter(organization=self.org).first()
        ext = ObjectExtension.objects.filter(object_id=t.id).first()
        values = {**(ext.values if ext else {}), 'cost': '1.00000000001'}
        if ext: ext.values = values; ext.save()
        else: ObjectExtension.objects.create(organization=self.org, object_key='INCIDENT', object_id=t.id, values=values, updated_by=self.admin)
        reindex(self.org, 'INCIDENT', t.id, values)
        for op, value in (('eq', '1.00000000001'), ('gt', '1.000000000005'), ('lte', '1.00000000001'), ('between', ['1.00000000001', '2'])):
            self.check({'field': 'cost', 'op': op, 'value': value})

    def test_casefold_text_matches_are_not_narrowed_by_the_database(self):
        t = Ticket.objects.filter(organization=self.org).first()
        Ticket.objects.filter(id=t.id).update(title='Straße 공사')
        self.assertFalse(self.check({'field': 'title', 'op': 'contains', 'value': 'STRASSE'}))
        self.assertTrue(self.check({'field': 'title', 'op': 'contains', 'value': '공사'}))

    def test_compound_conditions_agree(self):
        for left, right in itertools.combinations(EXPRESSIONS[::3], 2):
            self.check({'all': [left, right]})
            self.check({'any': [left, right]})
            self.check({'not': {'all': [left, {'not': right}]}})

    def test_designed_list_uses_database_paging_when_exact(self):
        from .models import ObjectList
        from .object_lists import run_list
        definition = ObjectList.objects.create(organization=self.org, code='Q', name='q', object_key='INCIDENT', columns=['number', 'team'],
                                               condition=validate({'field': 'team', 'op': 'eq', 'value': 'Network'}, objects.fields(self.org, 'INCIDENT'), self.admin),
                                               sort_key='created_at', page_size=5, updated_by=self.admin)
        data = run_list(self.manager, definition)
        self.assertTrue(data['database'])
        self.assertEqual(data['total'], 10)
        self.assertEqual(len(data['rows']), 5)
        definition.sort_key = 'team'; definition.save()
        self.assertFalse(run_list(self.manager, definition)['database'])
        self.assertEqual(run_list(self.manager, definition)['total'], 10)

    def test_days_are_read_against_today_in_python_and_in_the_database(self):
        """ADR-118: days_ago, last_days and next_days of base and extension dates, on their edges."""
        from datetime import timedelta
        from django.utils import timezone
        for key, type_ in (('due_on', 'date'), ('visit_at', 'datetime')):
            ObjectAttribute.objects.create(organization=self.org, object_key='INCIDENT', key=key, label=key, type=type_, updated_by=self.admin)
        now, today = timezone.now(), timezone.localdate()
        for i, t in enumerate(Ticket.objects.filter(organization=self.org, number__startswith='INC-Q').order_by('number')):
            days = i % 11 - 5
            Ticket.objects.filter(id=t.id).update(created_at=now + timedelta(days=days, minutes=1))
            ext, _ = ObjectExtension.objects.get_or_create(organization=self.org, object_key='INCIDENT', object_id=t.id, defaults=dict(values={}, updated_by=self.admin))
            if i % 6: ext.values = {**ext.values, 'due_on': (today + timedelta(days=days)).isoformat(), 'visit_at': (now + timedelta(days=days, minutes=1)).isoformat()}
            ext.save(); reindex(self.org, 'INCIDENT', t.id, ext.values)
        for field in ('created_at', 'due_on', 'visit_at'):
            for op in ('days_ago', 'last_days', 'next_days'):
                for days in (0, 1, 3) if field == 'due_on' or op == 'days_ago' else (1, 3):
                    leaf = {'field': field, 'op': op, 'value': days}
                    self.assertTrue(self.check(leaf), leaf)
                    self.check({'not': leaf})
        found = lambda expr: Ticket.objects.filter(translate(self.org, 'INCIDENT', expr, objects.fields(self.org, 'INCIDENT'))[0], number__startswith='INC-Q').count()
        self.assertEqual([found({'field': 'created_at', 'op': 'days_ago', 'value': n}) for n in (3, 4, 6)], [6, 3, 0])  # -4 and -5 days, plus one minute; -3 days is a minute short
        passed = {'field': 'due_on', 'op': 'days_ago', 'value': 3}
        self.assertTrue(evaluate(passed, {'due_on': (today - timedelta(days=3)).isoformat()}))
        self.assertFalse(evaluate(passed, {'due_on': (today - timedelta(days=2)).isoformat()}))
        self.assertFalse(evaluate(passed, {}))
        self.assertTrue(evaluate({'field': 'due_on', 'op': 'last_days', 'value': 0}, {'due_on': today.isoformat()}))

    def test_a_number_of_days_belongs_to_a_date(self):
        fields = objects.fields(self.org, 'INCIDENT')
        for expr in ({'field': 'title', 'op': 'days_ago', 'value': 3}, {'field': 'created_at', 'op': 'days_ago', 'value': '3'}, {'field': 'created_at', 'op': 'days_ago', 'value': -1},
                     {'field': 'created_at', 'op': 'last_days', 'value': 0}, {'field': 'created_at', 'op': 'next_days', 'value': 4000}, {'field': 'created_at', 'op': 'days_ago', 'value': True},
                     {'field': 'created_at', 'op': 'days_ago'}, {'field': 'created_at', 'op': 'days_ago', 'value_field': 'updated_at'}):
            with self.assertRaises(BusinessError): validate(expr, fields, self.admin)
