"""PR-6h (ADR-031): report designer (operator-defined grouping, measure, filter and chart)."""
from django.test import TestCase, override_settings

from . import reports, report_designer as rd
from . import test_sam_reports_hr as tf
from .models import ConditionDefinition, DataRestriction, Incident, ReportDefinition, Ticket
from .tests import Fixtures


@override_settings(SECURE_SSL_REDIRECT=False)
class ReportDesignerTests(Fixtures, TestCase):
    setUpTestData = tf.PhaseFTests.__dict__['setUpTestData']
    call = tf.PhaseFTests.__dict__['call']

    def incidents(self):
        for impact, urgency in ((1, 1), (2, 2), (3, 3)):
            self.call(self.employee, '/api/v1/incidents', {'title': '장애', 'description': 'x', 'impact': impact, 'urgency': urgency}, 201)

    def design(self, person=None, expected=200, code='INC_DESIGN', **params):
        body = {'object': 'INCIDENT', 'group_by': ['status'], 'measure': 'COUNT', 'chart': 'BAR', **params}
        return self.call(person or self.manager, '/api/v1/reports', dict(code=code, name='장애 디자인', dataset='DESIGNER', params=body,
                                                                       expected_version=0, reason='현황'), expected)

    def test_designed_report_runs_in_owner_scope_with_chart(self):
        self.incidents()
        listing = self.call(self.manager, '/api/v1/reports/designer', method='get')
        self.assertIn('INCIDENT', [o['key'] for o in listing['objects']])
        catalog = self.call(self.manager, '/api/v1/reports/designer?object=INCIDENT', method='get')
        keys = {f['key']: f for f in catalog['fields']}
        self.assertTrue(keys['status']['group'] and keys['priority']['measure'])
        d = self.design()
        self.assertEqual(d['dataset'], 'DESIGNER')
        run = self.call(self.manager, f'/api/v1/reports/{d["id"]}/run', {}, 201)
        self.assertEqual(run['status'], 'OK', run)
        self.assertEqual(run['columns'], ['상태', '건수'])
        self.assertEqual(sum(r[1] for r in run['rows']), Ticket.objects.filter(organization=self.org, type='INCIDENT').count())
        self.client.force_login(self.manager.user)
        page = self.client.get(f'/reports/{d["id"]}').content.decode()
        self.assertIn('class="chart-bar"', page)
        self.assertIn('보고서 디자이너', self.client.get('/reports').content.decode())
        # Two groups, a date bucket and an average of a numeric attribute.
        d2 = self.design(code='INC_MONTH', group_by=['created_at@MONTH', 'priority'], measure='AVG', measure_field='impact', chart='LINE', sort='GROUP')
        run = self.call(self.manager, f'/api/v1/reports/{d2["id"]}/run', {}, 201)
        self.assertEqual(run['columns'], ['등록 시각(월)', '우선순위', '영향도 평균'])
        self.assertEqual(len(run['rows'][0][0]), 10)  # ISO date of the month bucket
        self.assertIn('class="chart-line"', self.client.get(f'/reports/{d2["id"]}').content.decode())

    def test_condition_filter_and_validation(self):
        self.incidents()
        ConditionDefinition.objects.create(organization=self.org, code='P1_ONLY', name='P1', object_key='INCIDENT',
                                           expression={'field': 'priority', 'op': 'eq', 'value': 1}, updated_by=self.manager)
        catalog = self.call(self.manager, '/api/v1/reports/designer?object=INCIDENT', method='get')
        self.assertIn('P1_ONLY', [c['code'] for c in catalog['conditions']])
        d = self.design(group_by=['priority'], condition='P1_ONLY')
        run = self.call(self.manager, f'/api/v1/reports/{d["id"]}/run', {}, 201)
        self.assertEqual(run['rows'], [[1, Incident.objects.filter(ticket__organization=self.org, priority=1).count()]])
        self.design(code='BAD1', group_by=['created_at'], expected=422)  # date needs a bucket
        self.design(code='BAD2', group_by=['status@MONTH'], expected=422)  # bucket on non-date
        self.design(code='BAD3', measure='SUM', expected=422)  # numeric field required
        self.design(code='BAD4', group_by=['title', 'status', 'priority'], expected=422)
        self.design(code='BAD5', condition='MISSING', expected=422)
        self.design(code='BAD6', group_by=['nope'], expected=422)
        self.design(code='BAD7', object='NOPE', expected=404)

    def test_permissions_hidden_attributes_and_locked_design(self):
        self.incidents()
        # An employee has no incident report capability: object not offered and saving refused.
        self.assertNotIn('INCIDENT', [o['key'] for o in self.call(self.employee, '/api/v1/reports/designer', method='get')['objects']])
        self.call(self.employee, '/api/v1/reports/designer?object=INCIDENT', expected=403, method='get')
        self.design(person=self.employee, expected=403)
        # Recipients must be allowed to read the design.
        self.call(self.manager, '/api/v1/reports', dict(code='R1', name='x', dataset='DESIGNER', expected_version=0, reason='x',
                                                       params=dict(object='INCIDENT', group_by=['status']), recipients=[str(self.employee.id)]), 422)
        d = self.design(group_by=['priority'])
        self.call(self.manager, f'/api/v1/reports/{d["id"]}/run', {}, 201)
        # Design is locked once it has results; schedule changes stay possible.
        self.call(self.manager, f'/api/v1/reports/{d["id"]}', dict(name='x', dataset='DESIGNER', params=dict(object='INCIDENT', group_by=['status']),
                                                                  expected_version=d['version'], reason='x'), 409)
        same = dict(object='INCIDENT', group_by=['priority'], measure='COUNT', chart='BAR')
        self.call(self.manager, f'/api/v1/reports/{d["id"]}', dict(name='x', dataset='DESIGNER', params=same, schedule='DAILY',
                                                                  expected_version=d['version'], reason='x'))
        # A HIDDEN restriction on priority removes it from the designer and makes the existing report unreadable and its run fail.
        DataRestriction.objects.create(organization=self.org, code='HIDE_P', object_key='INCIDENT', kind='HIDDEN', attribute='priority',
                                       roles=[], condition=None, reason='x', updated_by=self.manager)
        catalog = self.call(self.manager, '/api/v1/reports/designer?object=INCIDENT', method='get')
        self.assertNotIn('priority', [f['key'] for f in catalog['fields']])
        self.call(self.manager, f'/api/v1/reports/{d["id"]}/run', {}, 403)
        self.assertEqual(reports.execute(ReportDefinition.objects.get(id=d['id']), 'SCHEDULE').status, 'FAILED')
        self.assertFalse(rd.can_read(self.manager, ReportDefinition.objects.get(id=d['id']).params))

    def test_date_attributes_group_without_timezone(self):
        for code, starts in (('SLA-A', '2026-01-15'), ('SLA-B', '2026-01-20'), ('SLA-C', '2026-03-01')):
            self.call(self.manager, '/api/v1/slm/contracts', {'code': code, 'name': code, 'starts_on': starts, 'ends_on': '2026-12-31'}, 201)
        d = self.design(code='SLA_MONTH', object='SLA_CONTRACT', group_by=['starts_on@MONTH'], sort='GROUP', days=0)
        run = self.call(self.manager, f'/api/v1/reports/{d["id"]}/run', {}, 201)
        self.assertEqual((run['status'], run['rows']), ('OK', [['2026-01-01', 2], ['2026-03-01', 1]]), run)
        d = self.design(code='SLA_DAY', object='SLA_CONTRACT', group_by=['starts_on@DAY', 'ends_on@WEEK'], sort='GROUP', days=0)
        run = self.call(self.manager, f'/api/v1/reports/{d["id"]}/run', {}, 201)
        self.assertEqual(run['status'], 'OK', run)
        self.assertEqual([r[0] for r in run['rows']], ['2026-01-15', '2026-01-20', '2026-03-01'])
