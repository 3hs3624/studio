"""I2 (ADR-041): report designer on extension columns and related objects, cross tabs and Excel export."""
import io
import json
import uuid
import zipfile

from django.test import TestCase, override_settings

from . import report_designer as rd
from .models import ChangeRequest, ObjectRelationship, Problem
from .test_objects import NoCodeHelpers
from .tests import Fixtures


@override_settings(SECURE_SSL_REDIRECT=False)
class ReportDesignerExtensionTests(NoCodeHelpers, Fixtures, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.build_fixtures()

    def call(self, person, path, data=None, expected=200, method='post'):
        self.client.force_login(person.user)
        r = self.client.get(path) if method == 'get' else self.client.post(path, data=json.dumps(data or {}), content_type='application/json', HTTP_IDEMPOTENCY_KEY=uuid.uuid4().hex)
        self.assertEqual(r.status_code, expected, r.content.decode()[:500])
        return r.json()

    def design(self, code, expected=200, **params):
        body = {'object': 'INCIDENT', 'measure': 'COUNT', 'chart': 'TABLE', **params}
        return self.call(self.manager, '/api/v1/reports', dict(code=code, name=code, dataset='DESIGNER', params=body, expected_version=0, reason='현황'), expected)

    def run_report(self, d):
        out = self.call(self.manager, f'/api/v1/reports/{d["id"]}/run', {}, 201)
        self.assertEqual(out['status'], 'OK', out)
        return out

    def test_extension_columns_group_and_measure_after_apply(self):
        self.attribute('score', 'integer'); self.attribute('owner_team')
        for team, score in (('NET', 5), ('NET', 1), ('APP', 8)):
            t = self.incident()
            self.ok(self.post(self.manager, f'/api/v1/objects/INCIDENT/{t.id}/values', dict(values={'owner_team': team, 'score': score}, expected_version=0)))
        self.assertNotIn('owner_team', {f['key'] for f in rd.fields_for(self.manager, 'INCIDENT')})  # not applied yet: no column
        self.design('BEFORE', expected=422, group_by=['owner_team'])
        self.ok(self.post(self.admin, '/api/v1/metadata/apply', dict(reason='구성 적용')))
        catalog = {f['key']: f for f in self.call(self.manager, '/api/v1/reports/designer?object=INCIDENT', method='get')['fields']}
        self.assertEqual((catalog['owner_team']['source'], catalog['score']['measure']), ('physical', True))
        d = self.design('BY_TEAM', group_by=['owner_team'], measure='SUM', measure_field='score', sort='GROUP')
        out = self.run_report(d)
        self.assertEqual(out['columns'], ['OWNER_TEAM', 'SCORE 합계'])
        self.assertEqual(out['rows'], [['APP', 8], ['NET', 6]])

    def test_to_one_relation_attributes_group_through_the_foreign_key(self):
        ObjectRelationship.objects.create(organization=self.org, object_key='CHANGE', key='problem', name='원인 문제', target_key='PROBLEM',
                                          source='BUILTIN', source_name='problem', updated_by=self.admin)
        ObjectRelationship.objects.create(organization=self.org, object_key='CHANGE', key='cis', name='대상 구성항목', target_key='CI',
                                          source='BUILTIN', source_name='cis', updated_by=self.admin)
        p1 = Problem.objects.create(organization=self.org, number='PRB-1', title='DB 지연', description='x', priority=1, group=self.group, created_by=self.manager)
        p2 = Problem.objects.create(organization=self.org, number='PRB-2', title='메일', description='x', priority=3, group=self.group, created_by=self.manager)
        for i, prb in enumerate((p1, p1, p2, None)):
            ChangeRequest.objects.create(organization=self.org, number=f'CHG-{i}', title='변경', description='x', requested_by=self.manager, group=self.group, problem=prb)
        keys = {f['key']: f for f in rd.fields_for(self.manager, 'CHANGE')}
        self.assertEqual(keys['problem.priority']['source'], 'relation')
        self.assertFalse(any(k.startswith('cis.') for k in keys))  # to-many relations are not grouped
        d = self.design('CHG_BY_PRB', object='CHANGE', group_by=['problem.priority'], sort='GROUP')
        out = self.run_report(d)
        self.assertEqual(out['columns'], ['원인 문제 · 우선순위', '건수'])
        self.assertCountEqual(out['rows'], [[1, 2], [3, 1], ['—', 1]])  # NULL ordering differs between SQLite and PostgreSQL

    def test_crosstab_layout_page_and_excel_export(self):
        for impact, urgency in ((1, 1), (2, 2), (2, 2), (3, 3)):
            self.ok(self.post(self.employee, '/api/v1/incidents', dict(title='장애', description='x', impact=impact, urgency=urgency)), 201)
        self.design('ONE_GROUP', expected=422, group_by=['status'], layout='CROSSTAB')
        d = self.design('XTAB', group_by=['status', 'priority'], layout='CROSSTAB', sort='GROUP')
        self.assertEqual(d['params']['layout'], 'CROSSTAB')
        plain = self.design('PLAIN', group_by=['status'], layout='TABLE')
        self.assertNotIn('layout', plain['params'])  # default layout keeps the params of reports saved before I2
        out = self.run_report(d)
        pivot = rd.crosstab(d['params'], out)
        self.assertEqual(pivot['heads'][0], '상태 / 우선순위')
        self.assertEqual(pivot['footer'][-1], 4)
        self.client.force_login(self.manager.user)
        page = self.client.get(f'/reports/{d["id"]}').content.decode()
        self.assertIn('report-crosstab', page)
        self.assertIn(f'/runs/{out["id"]}.xlsx', page)
        r = self.client.get(f'/reports/{d["id"]}/runs/{out["id"]}.xlsx')
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r['Content-Type'], 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
        with zipfile.ZipFile(io.BytesIO(r.content)) as z:
            self.assertIn('xl/worksheets/sheet2.xml', z.namelist())
            self.assertIn('상태 / 우선순위', z.read('xl/worksheets/sheet2.xml').decode())
            self.assertIn('<sheet name="교차표"', z.read('xl/workbook.xml').decode())
        self.client.force_login(self.employee.user)
        self.assertNotEqual(self.client.get(f'/reports/{d["id"]}/runs/{out["id"]}.xlsx').status_code, 200)

    def test_xlsx_cells_are_text_never_formulas(self):
        from .xlsx import workbook
        data = workbook([('결과', [['이름', '값'], ['=HYPERLINK("http://x")', 3], [None, True]])])
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            sheet = z.read('xl/worksheets/sheet1.xml').decode()
        self.assertNotIn('<f>', sheet)
        self.assertIn('t="inlineStr"', sheet)
        self.assertIn('<v>3</v>', sheet)
