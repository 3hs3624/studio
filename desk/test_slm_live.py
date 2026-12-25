"""PR-6i (ADR-032): realtime SLM board, live contract status and in-period KPI alerts."""
from datetime import date, timedelta

from django.test import TestCase, override_settings
from django.utils import timezone

from . import slm_live
from . import test_slm as ts
from .models import BusinessCalendar, Notification, SLAInstance, SLAPolicy, SlaKpiResult
from .notification_delivery import message
from .test_sla import CALENDAR
from .tests import Fixtures


@override_settings(SECURE_SSL_REDIRECT=False)
class SlmLiveTests(Fixtures, TestCase):
    setUpTestData = ts.SlmTests.__dict__['setUpTestData']
    call, cmd = ts.SlmTests.__dict__['call'], ts.SlmTests.__dict__['cmd']

    def contract(self):
        today = timezone.localdate()
        codes = {k['code']: k for k in self.call(self.manager, '/api/v1/slm/kpis', method='get')['items']}
        c = self.call(self.manager, '/api/v1/slm/contracts', {'code': 'LIVE', 'name': '실시간 계약', 'starts_on': date(today.year, 1, 1).isoformat(),
                                                               'ends_on': date(today.year, 12, 31).isoformat()}, 201)
        c = self.cmd(c, 'services', 201, level='GROUP', name='운영')
        c = self.cmd(c, 'services', 201, level='SERVICE', name='장애 관리', parent_id=c['services'][0]['id'])
        service = [n for n in c['services'] if n['level'] == 'SERVICE'][0]['id']
        # LOWER indicator: target 0 incidents, minimum 1 → two incidents this month are below the minimum
        c = self.cmd(c, 'kpis', 201, service_id=service, kpi_id=codes['INC_COUNT']['id'], target='0', minimum='1', weight='70')
        c = self.cmd(c, 'kpis', 201, service_id=service, kpi_id=codes['REPORT_ONTIME']['id'], target='100', minimum='90', weight='30')
        return self.cmd(c, 'actions', action='ACTIVATE')

    def test_live_board_scores_period_to_date_without_storing(self):
        c = self.contract()
        calendar = BusinessCalendar.objects.create(organization=self.org, name='업무 시간', **CALENDAR)
        SLAPolicy.objects.create(organization=self.org, calendar=calendar, name='P3', priority=3, version=1, response_minutes=60, resolution_minutes=240)
        for title in ('메일 장애', '로그인 장애'):
            self.call(self.employee, '/api/v1/incidents', {'title': title, 'description': '확인', 'impact': 2, 'urgency': 2}, 201)
        live = self.call(self.manager, f"/api/v1/slm/contracts/{c['id']}/live", method='get')
        inc = next(l for l in live['lines'] if l['code'] == 'INC_COUNT')
        self.assertEqual((inc['value'], inc['score'], inc['level'], inc['source']), ('2', '0.00', 'BELOW', '실시간'))
        manual = next(l for l in live['lines'] if l['code'] == 'REPORT_ONTIME')
        self.assertEqual((manual['value'], manual['level'], manual['source']), (None, 'NODATA', '수기 · 미입력'))
        self.assertEqual((live['score'], live['coverage'], live['below']), ('0.00', '70.00', 1))
        self.assertFalse(SlaKpiResult.objects.exists())  # live numbers are never stored
        # open incident clocks in scope: one past due (breached), one due soon (at risk)
        clocks = list(SLAInstance.objects.filter(ticket__organization=self.org, ticket__type='INCIDENT'))
        self.assertEqual(len(clocks), 2)
        now = timezone.now()
        SLAInstance.objects.filter(id=clocks[0].id).update(resolution_due_at=now - timedelta(minutes=5))
        SLAInstance.objects.filter(id=clocks[1].id).update(resolution_due_at=now + timedelta(hours=1))
        board = self.call(self.manager, '/api/v1/slm/live', method='get')
        item = next(i for i in board['items'] if i['id'] == c['id'])
        self.assertEqual((item['at_risk'], item['breached']), (1, 1))
        # access: service managers only; inactive contracts have no live view
        self.call(self.agent, '/api/v1/slm/live', method='get', expected=403)
        self.call(self.employee, f"/api/v1/slm/contracts/{c['id']}/live", method='get', expected=403)
        self.client.force_login(self.manager.user)
        page = self.client.get('/slm/live').content.decode()
        self.assertIn('실시간 계약 (1차)', page); self.assertIn('badge BELOW', page); self.assertIn('slm-live.js', page)
        self.assertIn('실시간 현황', self.client.get(f"/slm/contracts/{c['id']}").content.decode())
        self.client.force_login(self.agent.user)
        self.assertEqual(self.client.get('/slm/live').status_code, 403)
        c = self.cmd(self.call(self.manager, f"/api/v1/slm/contracts/{c['id']}", method='get'), 'actions', action='CLOSE', reason='종료')
        self.call(self.manager, f"/api/v1/slm/contracts/{c['id']}/live", method='get', expected=409)

    def test_alerts_once_per_line_period_and_level(self):
        c = self.contract()
        self.assertEqual(slm_live.alert_due(), 0)  # no incidents yet: INC_COUNT 0 meets the target
        self.call(self.employee, '/api/v1/incidents', {'title': '장애 1', 'description': '확인', 'impact': 2, 'urgency': 2}, 201)
        self.assertEqual(slm_live.alert_due(), 1)  # 1 incident = minimum → MINIMUM alert to the service manager
        self.assertEqual(slm_live.alert_due(), 0)
        self.call(self.employee, '/api/v1/incidents', {'title': '장애 2', 'description': '확인', 'impact': 2, 'urgency': 2}, 201)
        self.assertEqual(slm_live.alert_due(), 1)  # now BELOW: a second, distinct alert
        self.assertEqual(slm_live.alert_due(), 0)
        alerts = Notification.objects.filter(kind='SLM_ALERT').order_by('created_at')
        self.assertEqual([n.recipient_id for n in alerts], [self.manager.id, self.manager.id])
        self.assertEqual(alerts[1].subject, 'SLA KPI 미달 · LIVE')
        content = message(alerts[1])
        self.assertNotIn('실시간 계약', content['shared'])  # shared rooms get the contract code and link only
        self.assertIn('실시간 계약', content['personal'])
        self.client.force_login(self.manager.user)
        self.assertEqual({n['label'] for n in self.client.get('/api/v1/notifications').json()['items']}, {'SLA KPI 경보', '처리 안내'})  # the second is the notice of the new incident
        self.client.force_login(self.agent.user)
        self.assertNotIn('SLM_ALERT', {n['kind'] for n in self.client.get('/api/v1/notifications').json()['items']})
        self.assertEqual(c['status'], 'ACTIVE')

    def test_overlapping_scopes_count_each_clock_once(self):
        calendar = BusinessCalendar.objects.create(organization=self.org, name='업무 시간', **CALENDAR)
        SLAPolicy.objects.create(organization=self.org, calendar=calendar, name='P3', priority=3, version=1, response_minutes=60, resolution_minutes=240)
        today = timezone.localdate()
        codes = {k['code']: k for k in self.call(self.manager, '/api/v1/slm/kpis', method='get')['items']}
        c = self.call(self.manager, '/api/v1/slm/contracts', {'code': 'OVERLAP', 'name': '중첩', 'starts_on': date(today.year, 1, 1).isoformat(),
                                                               'ends_on': date(today.year, 12, 31).isoformat()}, 201)
        c = self.cmd(c, 'services', 201, level='GROUP', name='운영')
        c = self.cmd(c, 'services', 201, level='SERVICE', name='장애', parent_id=c['services'][0]['id'])
        service = [n for n in c['services'] if n['level'] == 'SERVICE'][0]['id']
        c = self.cmd(c, 'kpis', 201, service_id=service, kpi_id=codes['INC_COUNT']['id'], target='5', minimum='10', weight='50')
        c = self.cmd(c, 'kpis', 201, service_id=service, kpi_id=codes['INC_MAJOR_COUNT']['id'], target='0', minimum='1', weight='50', group_id=str(self.group.id))
        c = self.cmd(c, 'actions', action='ACTIVATE')
        t = self.call(self.employee, '/api/v1/incidents', {'title': '장애', 'description': '확인', 'impact': 2, 'urgency': 2}, 201)
        from .models import Ticket
        Ticket.objects.filter(id=t['id']).update(group=self.group)
        SLAInstance.objects.filter(ticket_id=t['id']).update(resolution_due_at=timezone.now() - timedelta(minutes=1))
        live = self.call(self.manager, f"/api/v1/slm/contracts/{c['id']}/live", method='get')
        self.assertEqual([l['breached'] for l in live['lines']], [1, 1])  # each line sees the clock
        self.assertEqual(live['breached'], 1)  # the contract counts it once

    def test_alerts_respect_contract_row_restrictions(self):
        from .models import DataRestriction
        c = self.contract()
        for title in ('장애 1', '장애 2'):
            self.call(self.employee, '/api/v1/incidents', {'title': title, 'description': '확인', 'impact': 2, 'urgency': 2}, 201)
        rule = DataRestriction.objects.create(organization=self.org, code='HIDE_LIVE', object_key='SLA_CONTRACT', kind='ROW', roles=['SERVICE_MANAGER'],
                                              condition={'field': 'code', 'op': 'eq', 'value': 'LIVE'}, reason='x', updated_by=self.manager)
        self.assertEqual(slm_live.alert_due(), 0)  # the only manager cannot read the contract
        DataRestriction.objects.filter(id=rule.id).update(active=False)
        self.assertEqual(slm_live.alert_due(), 1)
        self.client.force_login(self.manager.user)
        self.assertEqual(len([n for n in self.client.get('/api/v1/notifications').json()['items'] if n['kind'] == 'SLM_ALERT']), 1)
        DataRestriction.objects.filter(id=rule.id).update(active=True)
        self.assertEqual([n for n in self.client.get('/api/v1/notifications').json()['items'] if n['kind'] == 'SLM_ALERT'], [])
        self.assertEqual(c['code'], 'LIVE')
