"""Service level management: SLA contracts by 차수, KPI Pool, monthly results and overall score (ADR-021)."""
import json
import uuid
from datetime import date, timedelta

from django.test import TestCase, override_settings
from django.utils import timezone

from . import slm
from .models import SlaContract, SlaKpiDefinition, SlaKpiResult
from .tests import Fixtures


@override_settings(SECURE_SSL_REDIRECT=False)
class SlmTests(Fixtures, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.build_fixtures()

    def call(self, person, path, data=None, expected=200, method='post'):
        self.client.force_login(person.user)
        if method == 'get':
            response = self.client.get(path)
        else:
            response = self.client.post(path, data=json.dumps(data or {}), content_type='application/json', HTTP_IDEMPOTENCY_KEY=uuid.uuid4().hex)
        self.assertEqual(response.status_code, expected, response.content.decode()[:500])
        return response.json()

    def cmd(self, c, op, expected=200, **body):
        return self.call(self.manager, f'/api/v1/slm/contracts/{c["id"]}/{op}', dict(body, expected_version=c['version']), expected)

    def test_contract_catalog_results_score_and_renewal(self):
        today = timezone.localdate()
        month = f'{today.year:04d}-{today.month:02d}'
        self.call(self.employee, '/api/v1/slm/contracts', method='get', expected=403)
        self.call(self.agent, '/api/v1/slm/contracts', {'code': 'X1', 'name': 'x', 'starts_on': '2026-01-01', 'ends_on': '2026-12-31'}, 403)
        pool = self.call(self.manager, '/api/v1/slm/kpis', method='get')
        codes = {k['code']: k for k in pool['items']}
        self.assertIn('INC_COUNT', codes); self.assertIn('CSAT', codes); self.assertEqual(codes['INC_COUNT']['measure'], 'AUTO')
        # CSAT is quarterly by default; make it monthly through the pool editor
        csat = self.call(self.manager, f"/api/v1/slm/kpis/{codes['CSAT']['id']}", {'period': 'MONTHLY', 'expected_version': codes['CSAT']['version']})
        self.call(self.manager, f"/api/v1/slm/kpis/{codes['CSAT']['id']}", {'metric': 'INC_COUNT', 'expected_version': csat['version']}, 422)
        csat_id = codes['CSAT']['id']

        c = self.call(self.manager, '/api/v1/slm/contracts', {'code': 'ITO-2026', 'name': 'IT 운영 서비스', 'customer': '본사',
                                                               'starts_on': date(today.year, 1, 1).isoformat(), 'ends_on': date(today.year, 12, 31).isoformat()}, 201)
        self.assertEqual((c['degree'], c['status']), (1, 'DRAFT'))
        c = self.cmd(c, 'services', 201, level='GROUP', name='운영 서비스')
        group = c['services'][0]['id']
        self.cmd(c, 'services', 422, level='SERVICE', name='고아')
        c = self.cmd(c, 'services', 201, level='SERVICE', name='장애 관리', parent_id=group)
        service = [n for n in c['services'] if n['level'] == 'SERVICE'][0]['id']
        self.cmd(c, 'kpis', 422, service_id=service, kpi_id=codes['INC_COUNT']['id'], target='5', minimum='3', weight='60')  # LOWER: minimum must be >= target
        c = self.cmd(c, 'kpis', 201, service_id=service, kpi_id=codes['INC_COUNT']['id'], target='5', minimum='10', weight='60')
        self.cmd(c, 'actions', 409, action='ACTIVATE')  # weights 60 != 100
        self.cmd(c, 'kpis', 422, service_id=service, kpi_id=codes['CSAT']['id'], target='4.5', minimum='4', weight='50')  # total 110
        c = self.cmd(c, 'kpis', 201, service_id=service, kpi_id=codes['CSAT']['id'], target='4.5', minimum='4', weight='40')
        self.assertEqual(c['weight_total'], '100.00')
        self.call(self.manager, f'/api/v1/slm/kpis/{csat_id}', {'period': 'QUARTERLY', 'expected_version': csat['version']}, 409)  # in use
        self.cmd(c, 'aggregate', 409, month=month)  # drafts are not measured
        c = self.cmd(c, 'actions', action='ACTIVATE')
        self.assertEqual(c['status'], 'ACTIVE')
        self.cmd(c, 'kpis', 409, service_id=service, kpi_id=codes['INC_MTTR']['id'], target='4', minimum='8', weight='1')  # structure is frozen

        for title in ('메일 장애', '로그인 장애'):
            self.call(self.employee, '/api/v1/incidents', {'title': title, 'description': '확인 요청', 'impact': 2, 'urgency': 2}, 201)
        c = self.cmd(c, 'aggregate', month=month)
        self.assertEqual(c['aggregated'], 1)
        auto = SlaKpiResult.objects.get(contract_kpi__kpi__code='INC_COUNT')
        self.assertEqual((auto.value, auto.score, auto.level), (2, 100, 'MET'))
        line = [l for l in c['kpis'] if l['kpi']['code'] == 'CSAT'][0]['id']
        auto_line = [l for l in c['kpis'] if l['kpi']['code'] == 'INC_COUNT'][0]['id']
        self.cmd(c, 'results', 409, line_id=auto_line, month=month, value='1')
        nxt = today.replace(day=28) + timedelta(days=5)
        self.cmd(c, 'results', 422, line_id=line, month=f'{nxt.year:04d}-{nxt.month:02d}', value='4.2')  # future month
        c = self.cmd(c, 'results', line_id=line, month=month, value='4.2', note='분기 만족도 조사')
        manual = SlaKpiResult.objects.get(contract_kpi_id=line)
        self.assertEqual((str(manual.score), manual.level, manual.source), ('76.00', 'MINIMUM', 'MANUAL'))
        c = self.cmd(c, 'aggregate', month=month)  # re-aggregation leaves manual results alone
        self.assertEqual(SlaKpiResult.objects.get(contract_kpi_id=line).value, manual.value)
        scores = self.call(self.manager, f"/api/v1/slm/contracts/{c['id']}/scores", method='get')
        self.assertEqual(scores['months'], [{'month': month, 'score': '90.40', 'coverage': '100.00', 'grade': '우수'}])
        self.assertEqual(scores['score'], '90.40')

        # screens
        self.client.force_login(self.manager.user)
        listing = self.client.get('/slm/contracts').content.decode()
        self.assertIn('KPI Pool', self.client.get('/slm/kpis').content.decode()); self.assertIn('IT 운영 서비스', listing)
        scored = self.client.get('/slm/scores').content.decode()
        self.assertIn('IT 운영 서비스 (1차)', scored); self.assertIn('90.40 · 우수', scored)
        page = self.client.get(f"/slm/contracts/{c['id']}").content.decode()
        self.assertIn('서비스 카탈로그 · KPI', page); self.assertIn('4.20 · 76.00점', page); self.assertIn('data-command="slm_renew"', page)
        self.client.force_login(self.employee.user)
        self.assertEqual(self.client.get('/slm/contracts').status_code, 403)

        # renewal: next 차수 copies the structure; activating it closes the current one
        n = self.cmd(c, 'renew', 201, starts_on=today.isoformat(), ends_on=date(today.year, 12, 31).isoformat())
        self.assertEqual((n['degree'], n['status'], n['code'], len(n['kpis']), len(n['services'])), (2, 'DRAFT', 'ITO-2026', 2, 2))
        c = self.call(self.manager, f"/api/v1/slm/contracts/{c['id']}", method='get')
        self.assertFalse(c['can_renew'])
        n = self.cmd(n, 'actions', action='ACTIVATE')
        self.assertEqual(SlaContract.objects.get(id=c['id']).status, 'CLOSED')
        self.assertEqual(SlaContract.objects.get(id=n['id']).status, 'ACTIVE')

        # worker: after the month ends, last month's automatic indicators are calculated once
        first_next = (today.replace(day=28) + timedelta(days=5)).replace(day=1)
        now = timezone.make_aware(timezone.datetime.combine(first_next, timezone.datetime.min.time()) + timedelta(hours=9))
        self.cmd(n, 'aggregate', month=month)  # provisional, during the month: the worker still finalizes it
        from unittest import mock
        with mock.patch('django.utils.timezone.now', return_value=now):  # the worker runs after the month closed
            self.assertEqual(slm.run_due(now), 1)
            self.assertTrue(SlaKpiResult.objects.filter(contract_kpi__contract_id=n['id'], source='AUTO', updated_at=now).exists())
            self.assertEqual(slm.run_due(now), 0)

    def test_pool_validation_and_org_isolation(self):
        self.call(self.manager, '/api/v1/slm/kpis', {'code': 'AUTO_X', 'name': '자동', 'measure': 'AUTO', 'metric': 'NOPE'}, 422)
        k = self.call(self.manager, '/api/v1/slm/kpis', {'code': 'AVAIL', 'name': '시스템 가용률', 'measure': 'MANUAL', 'unit': '%', 'period': 'MONTHLY'}, 201)
        self.call(self.manager, '/api/v1/slm/kpis', {'code': 'AVAIL', 'name': '중복', 'measure': 'MANUAL'}, 409)
        self.assertEqual(k['direction'], 'HIGHER')
        c = self.call(self.manager, '/api/v1/slm/contracts', {'code': 'A1', 'name': '알파', 'starts_on': '2026-01-01', 'ends_on': '2026-12-31'}, 201)
        self.call(self.manager, '/api/v1/slm/contracts', {'code': 'A1', 'name': '중복', 'starts_on': '2026-01-01', 'ends_on': '2026-12-31'}, 409)
        self.call(self.manager, '/api/v1/slm/contracts', {'code': 'A2', 'name': '역순', 'starts_on': '2026-12-31', 'ends_on': '2026-01-01'}, 422)
        self.call(self.foreign, f"/api/v1/slm/contracts/{c['id']}", method='get', expected=404)
        self.assertFalse(SlaKpiDefinition.objects.filter(organization=self.other_org, code='AVAIL').exists())
