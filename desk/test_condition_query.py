"""Database translation of condition expressions must agree with conditions.evaluate (phase C)."""
import itertools

from django.test import TestCase

from . import objects
from .condition_query import translate
from .conditions import evaluate, validate
from .models import Incident, ObjectAttribute, ObjectExtension, Ticket
from .object_lists import reindex
from .tests import Fixtures

EXPRESSIONS = [
    {'field': 'status', 'op': 'eq', 'value': 'NEW'},
    {'field': 'status', 'op': 'ne', 'value': 'NEW'},
    {'field': 'status', 'op': 'in', 'value': ['NEW', 'RESOLVED']},
    {'field': 'status', 'op': 'not_in', 'value': ['NEW']},
    {'field': 'title', 'op': 'contains', 'value': '메일'},
    {'field': 'title', 'op': 'starts_with', 'value': 'vpn'},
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
        self.assertEqual(exactness[-2:], [False, False])
        self.assertTrue(all(exactness[:-2]))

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
