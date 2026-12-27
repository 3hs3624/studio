"""Service level standard (ADR-070): applying a contract, the monthly evaluation, its correction and the improvements."""
from datetime import date, datetime, timedelta
from unittest import mock

from django.core.exceptions import ValidationError
from django.utils import timezone

from . import my_work, services as s, slm, slm_evaluation as ev, stage_actions as sa
from .models import ChangeHistory, Notification, Problem, SlaContract, SlaContractKpi, SlaEvaluation, SlaKpiDefinition, SlaKpiResult, SlaServiceNode
from .test_incident_problem_standard import Base


class SlmStandardTests(Base):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        from .models import RoleGrant
        for person in (cls.admin, cls.peer): RoleGrant.objects.create(organization=cls.org, person=person, role='SERVICE_MANAGER')
        slm.ensure(cls.org)
        SlaKpiDefinition.objects.filter(organization=cls.org, code='CSAT').update(period='MONTHLY')

    def contract(self, status='ACTIVE', **values):
        """A contract with a counted indicator (weight 60) and a typed one (weight 40)."""
        today = timezone.localdate()
        c = SlaContract.objects.create(organization=self.org, number=f'SLA-{SlaContract.objects.count()}', code='ITO', degree=1, name='IT 운영', customer='본사', created_by=self.manager, status=status,
                                       starts_on=date(today.year - 1, 1, 1), ends_on=date(today.year + 1, 12, 31), **values)
        group = SlaServiceNode.objects.create(organization=self.org, contract=c, level='GROUP', name='운영', order=0)
        service = SlaServiceNode.objects.create(organization=self.org, contract=c, parent=group, level='SERVICE', name='장애 관리', order=1)
        for code, target, minimum, weight in (('INC_COUNT', 5, 10, 60), ('CSAT', '4.5', 4, 40)):
            SlaContractKpi.objects.create(organization=self.org, contract=c, service=service, kpi=SlaKpiDefinition.objects.get(organization=self.org, code=code), target=target, minimum=minimum, weight=weight)
        return c

    def call(self, actor, e, op, expected=200, code=None, **data):
        e.refresh_from_db()
        out = self.ok(self.post(actor, f'/api/v1/slm/{"evaluations" if isinstance(e, SlaEvaluation) else "contracts"}/{e.id}/{op}', dict(expected_version=e.row_version, **data)), expected)
        if code: self.assertEqual(out['error']['code'], code)
        e.refresh_from_db()
        return out

    def act(self, actor, e, action, expected=200, code=None, **data): return self.call(actor, e, 'actions', expected, code, action=action, **data)
    def standards(self): self.standard('SLA_CONTRACT'); self.standard('SLA_EVALUATION')
    def last_month(self): return (timezone.localdate().replace(day=1) - timedelta(days=1)).replace(day=1)

    def evaluation(self, c):
        slm.run_due()
        return SlaEvaluation.objects.get(contract=c, month=self.last_month())

    def line(self, e, code): return str(e.contract.kpis.get(kpi__code=code).id)
    def told(self, obj): return set(Notification.objects.filter(object_id=obj.id).values_list('recipient_id', flat=True))

    def reported(self, c, value='3.6'):
        """An evaluation taken to 보고·개선; 3.6 of 4.5 is 80 points and a missed target."""
        e = self.evaluation(c)
        self.call(self.manager, e, 'results', line_id=self.line(e, 'CSAT'), value=value, evidence='만족도 조사 결과 v1')
        self.act(self.manager, e, 'SUBMIT'); self.act(self.admin, e, 'APPROVE')
        self.act(self.manager, e, 'REQUEST', summary='만족도 하락'); self.act(self.admin, e, 'FINALIZE')
        return e

    # ---- product default

    def test_product_default_stays(self):
        c = self.contract('DRAFT')
        self.assertEqual(slm.actions(self.manager, c), ['ACTIVATE', 'CANCEL'])
        self.act(self.manager, c, 'ACTIVATE')
        slm.run_due()
        self.assertFalse(SlaEvaluation.objects.exists())
        self.call(self.manager, c, 'evaluations', 409, 'EVALUATION_OFF', month=f'{self.last_month():%Y-%m}')
        self.call(self.manager, c, 'results', line_id=self.line_of(c), month=f'{self.last_month():%Y-%m}', value='4.2')
        self.assertEqual(str(SlaKpiResult.objects.get(contract_kpi__kpi__code='CSAT').score), '76.00')
        self.client.force_login(self.manager.user)
        page = self.client.get(f'/slm/contracts/{c.id}')
        self.assertContains(page, 'data-command="slm_result"'); self.assertNotContains(page, 'data-command="slm_eval_start"')

    def line_of(self, c): return str(c.kpis.get(kpi__code='CSAT').id)

    # ---- contract

    def test_contract_is_applied_by_another_manager(self):
        self.standards()
        c = self.contract('DRAFT')
        self.act(self.manager, c, 'ACTIVATE', 409)
        self.act(self.manager, c, 'APPLY')
        self.assertEqual(c.status, 'APPLYING'); self.assertIn(self.admin.id, self.told(c)); self.assertNotIn(self.manager.id, self.told(c))
        self.act(self.manager, c, 'ACTIVATE', 409)  # wrote it
        self.assertEqual([r['number'] for r in self.waiting(self.admin)], [c.number]); self.assertEqual(self.waiting(self.manager), [])
        self.act(self.admin, c, 'REJECT', 422)  # needs a reason
        self.act(self.admin, c, 'REJECT', reason='목표값 근거 부족')
        self.assertEqual(c.status, 'DRAFT'); self.assertIn(self.manager.id, self.told(c))
        self.client.force_login(self.manager.user)
        page = self.client.get(f'/slm/contracts/{c.id}')
        self.assertContains(page, '반려됨'); self.assertContains(page, '계약 적용'); self.assertContains(page, '적용 요청')
        self.act(self.manager, c, 'APPLY'); self.act(self.admin, c, 'ACTIVATE')
        self.assertEqual(c.status, 'ACTIVE')
        self.assertEqual(list(ChangeHistory.objects.filter(object_id=c.id).order_by('created_at').values_list('to_status', flat=True)), ['APPLYING', 'DRAFT', 'APPLYING', 'ACTIVE'])

    def waiting(self, p): return [row(o) for qs, row in my_work.approvals(p) for o in qs]

    def test_contract_needs_weights_and_a_customer(self):
        self.standards()
        c = self.contract('DRAFT'); c.kpis.filter(kpi__code='CSAT').update(weight=30)
        self.act(self.manager, c, 'APPLY', 409, 'INVALID_WEIGHT')
        c.kpis.filter(kpi__code='CSAT').update(weight=40); SlaContract.objects.filter(id=c.id).update(customer='')
        self.act(self.manager, c, 'APPLY', 422, 'REQUIRED_FIELD')

    def test_expiry_notice_is_sent_once(self):
        self.standards()
        c = self.contract()
        self.assertEqual(ev.notices(), 0)
        SlaContract.objects.filter(id=c.id).update(ends_on=timezone.localdate() + timedelta(days=60))
        self.assertEqual((ev.notices(), ev.notices()), (1, 0))
        self.assertIn(self.manager.id, self.told(c))

    # ---- monthly evaluation

    def test_months_open_by_themselves_and_run_to_the_report(self):
        self.standards()
        c = self.contract()
        e = self.evaluation(c)
        self.assertEqual(SlaEvaluation.objects.count(), 2)  # last month and this month
        slm.run_due(); self.assertEqual(SlaEvaluation.objects.count(), 2)
        self.assertTrue(SlaKpiResult.objects.filter(contract_kpi__kpi__code='INC_COUNT', period_start=e.month).exists())
        self.act(self.manager, e, 'SUBMIT', 409, 'RESULTS_MISSING')
        self.call(self.manager, e, 'results', 422, 'EVIDENCE_REQUIRED', line_id=self.line(e, 'CSAT'), value='3.6')
        out = self.call(self.manager, e, 'results', line_id=self.line(e, 'CSAT'), value='3.6', evidence='만족도 조사 결과 v1')
        self.assertIsNone(out['score']); self.assertEqual({l['level'] for l in out['lines']}, {'ENTERED'})  # no score while collecting
        self.act(self.manager, e, 'SUBMIT')
        self.assertIn(self.admin.id, self.told(e)); self.assertNotIn(self.manager.id, self.told(e))
        self.call(self.manager, c, 'results', 409, 'RESULTS_LOCKED', line_id=self.line(e, 'CSAT'), month=f'{e.month:%Y-%m}', value='5', evidence='x')
        self.act(self.manager, e, 'APPROVE', 409)  # typed the result
        self.assertEqual([r['number'] for r in self.waiting(self.admin)], [e.number])
        self.act(self.admin, e, 'REJECT', reason='증빙 다시 확인')
        self.assertEqual((e.status, ev.data(self.manager, e)['mark']), ('COLLECT', '반려됨')); self.assertIn(self.manager.id, self.told(e))
        self.act(self.manager, e, 'SUBMIT'); self.act(self.admin, e, 'APPROVE')
        self.assertEqual((e.status, str(e.score)), ('EVALUATE', '92.00'))  # 100 x 60% + 80 x 40%
        self.act(self.manager, e, 'REQUEST', summary='만족도 하락')
        self.act(self.manager, e, 'FINALIZE', 409)  # asked for it
        self.act(self.admin, e, 'SEND_BACK', reason='총평 보완')
        self.assertEqual((e.status, str(e.score)), ('EVALUATE', '92.00'))  # the approved results stay
        self.act(self.manager, e, 'REQUEST'); self.act(self.admin, e, 'FINALIZE')
        self.assertEqual((e.status, e.finalized_by), ('REPORT', self.admin))
        self.assertEqual(slm.month_scores(c, e.month.year)[0][e.month.month]['score'], e.score)

    def test_this_month_cannot_be_submitted_yet(self):
        self.standards()
        e = self.evaluation(self.contract())
        now = SlaEvaluation.objects.exclude(id=e.id).get()
        self.act(self.manager, now, 'SUBMIT', 409, 'MONTH_OPEN')

    def test_left_out_kpi_gives_its_weight_to_the_others(self):
        self.standards()
        e = self.evaluation(self.contract())
        line = self.line(e, 'CSAT')
        self.call(self.manager, e, 'exclusions', 422, line_id=line, excluded='CUSTOMER')  # why, in words
        self.call(self.manager, e, 'exclusions', line_id=line, excluded='CUSTOMER', note='고객이 조사를 미룸')
        self.call(self.manager, e, 'exclusions', line_id=line)
        self.assertFalse(SlaKpiResult.objects.filter(contract_kpi=line).exists())
        self.call(self.manager, e, 'exclusions', line_id=line, excluded='CUSTOMER', note='고객이 조사를 미룸')
        self.act(self.manager, e, 'SUBMIT')
        self.act(self.manager, e, 'APPROVE', 409)
        self.act(self.admin, e, 'APPROVE')
        self.assertEqual(str(e.score), '100.00')
        self.assertEqual({l['level'] for l in e.lines}, {'MET', 'EXCLUDED'})

    def test_nothing_counted_is_not_a_miss_and_nothing_collected_stops(self):
        self.standards()
        c = self.contract()
        c.kpis.filter(kpi__code='INC_COUNT').update(kpi=SlaKpiDefinition.objects.get(organization=self.org, code='INC_RESOLUTION_SLA'), target=95, minimum=90)
        e = self.evaluation(c)
        self.call(self.manager, e, 'results', line_id=self.line(e, 'CSAT'), value='4.5', evidence='조사')
        self.act(self.manager, e, 'SUBMIT'); self.act(self.admin, e, 'APPROVE')
        self.assertEqual((str(e.score), {l['level'] for l in e.lines}), ('100.00', {'NODATA', 'MET'}))
        e.lines[0]['level'] = 'HELD'; e.save()
        self.act(self.manager, e, 'REQUEST', 409, 'RESULTS_HELD')

    def test_band_table_scores_a_kpi(self):
        self.standards()
        c = self.contract(); kpi = c.kpis.get(kpi__code='CSAT')
        kpi.bands = slm.bands('4.5=100, 4=80, 3=50', kpi.kpi); kpi.save()
        self.assertEqual([str(slm.score(kpi, s_)[0]) for s_ in map(slm.Decimal, ('4.7', '4.2', '3', '1'))], ['100.00', '80.00', '50.00', '0.00'])
        self.assertEqual(slm.bands_text(kpi.bands), '4.50=100.00, 4.00=80.00, 3.00=50.00')
        for wrong in ('4.5', '4.5=100, 4=100', '4=101'):
            with self.assertRaises(s.BusinessError): slm.bands(wrong, kpi.kpi)

    def test_missed_kpi_needs_an_improvement(self):
        self.standards()
        e = self.reported(self.contract())
        self.act(self.manager, e, 'COMPLETE', 409, 'IMPROVEMENT_REQUIRED')
        due = (timezone.localdate() + timedelta(days=10)).isoformat()
        body = dict(line_id=self.line(e, 'CSAT'), plan='응대 교육', owner_id=str(self.admin.id), due_on=due)
        self.call(self.manager, e, 'improvements', 404, **{**body, 'line_id': self.line(e, 'INC_COUNT')})  # met its target
        self.call(self.manager, e, 'improvements', 422, 'INVALID_ASSIGNEE', **{**body, 'owner_id': str(self.employee.id)})
        out = self.call(self.manager, e, 'improvements', 201, **body, follow_up='PROBLEM', group_id=str(self.group.id))
        problem = Problem.objects.get(number=out['improvements'][0]['link']['number'])
        self.assertIn(e.number, problem.description); self.assertIn(self.admin.id, self.told(e))
        self.call(self.manager, e, 'improvements', 201, **body, follow_up='LINK', number=problem.number)
        self.client.force_login(self.manager.user)
        self.assertContains(self.client.get(f'/slm/evaluations/{e.id}'), problem.number)
        self.act(self.manager, e, 'COMPLETE', customer_opinion='개선 요청')
        self.assertEqual(e.status, 'CLOSED')
        with mock.patch('django.utils.timezone.now', return_value=timezone.now() + timedelta(days=10)):
            self.assertEqual((ev.notices(), ev.notices()), (2, 0))
        self.call(self.admin, e, 'improvement-results', improvement_id=out['improvements'][0]['id'], result='교육 완료')
        self.assertEqual(ev.data(self.manager, e, True)['improvements'][0]['result'], '교육 완료')

    def test_confirmed_evaluation_is_corrected_in_a_new_revision(self):
        self.standards()
        c = self.contract()
        e = self.reported(c)
        self.act(self.manager, e, 'REJECT', 409)
        self.call(self.manager, e, 'results', 409, 'RESULTS_LOCKED', line_id=self.line(e, 'CSAT'), value='4.5', evidence='재조사')
        self.call(self.manager, e, 'corrections', 400)
        out = self.call(self.manager, e, 'corrections', 201, reason='조사 표본 누락')
        n = SlaEvaluation.objects.get(id=out['id'])
        self.assertEqual((n.revision, n.status, n.previous), (2, 'COLLECT', e))
        self.call(self.manager, e, 'corrections', 409, reason='두 번')  # only the latest
        self.call(self.manager, n, 'results', line_id=self.line(n, 'CSAT'), value='4.5', evidence='재조사')
        month = lambda: str(slm.month_scores(c, e.month.year)[0][e.month.month]['score'])
        self.assertEqual(month(), '92.00')  # the confirmed one stays in force
        self.act(self.manager, n, 'SUBMIT'); self.act(self.admin, n, 'APPROVE'); self.act(self.manager, n, 'REQUEST'); self.act(self.admin, n, 'FINALIZE')
        e.refresh_from_db()
        self.assertEqual((month(), str(e.score), e.status), ('100.00', '92.00', 'REPORT'))
        self.act(self.manager, n, 'COMPLETE')  # nothing was missed

    def test_an_earlier_month_is_opened_by_hand(self):
        self.standards()
        c = self.contract()
        self.evaluation(c)
        earlier = (self.last_month() - timedelta(days=1)).replace(day=1)
        out = self.call(self.manager, c, 'evaluations', 201, month=f'{earlier:%Y-%m}')
        self.assertEqual((out['month'], out['status']), (f'{earlier:%Y-%m}', 'COLLECT'))
        self.call(self.manager, c, 'evaluations', 409, 'DUPLICATE_EVALUATION', month=f'{earlier:%Y-%m}')

    def test_screens_and_access(self):
        self.standards()
        c = self.contract()
        e = self.reported(c)
        for actor, status in ((self.employee, 403), (self.agent, 403)):
            self.ok(self.client_get(actor, '/api/v1/slm/evaluations'), status)
        self.assertEqual(self.client_get(self.foreign, f'/api/v1/slm/evaluations/{e.id}').status_code, 404)
        self.client.force_login(self.manager.user)
        self.assertContains(self.client.get('/slm/evaluations'), e.number)
        page = self.client.get(f'/slm/evaluations/{e.id}')
        for text in ('실적 수집', '보고·개선', '만족도 조사 결과 v1', '92.00점', '개선 조치 등록', '보고 완료', '정정'): self.assertContains(page, text)
        self.assertContains(self.client.get(f'/slm/contracts/{c.id}'), f'/slm/evaluations/{e.id}')
        self.assertEqual(self.client.get('/slm/contracts').status_code, 200)

    def client_get(self, actor, path):
        self.client.force_login(actor.user)
        return self.client.get(path)
