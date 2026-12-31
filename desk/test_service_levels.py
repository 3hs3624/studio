"""Service levels, menus and roles of the standard (ADR-077): duties of their own, the standard indicators, the monthly
report, notices, the monthly trend and the menu policy."""
import io
import json
import zipfile
from datetime import timedelta
from unittest import mock

from django.db import IntegrityError, transaction
from django.utils import timezone

from . import duties, notices, slm, slm_evaluation as ev, slm_metrics, slm_report
from .models import BusinessCalendar, MajorIncident, Notification, RoleGrant, SecurityIncident, SLAInstance, SlaKpiDefinition, SlaReport, SLAPolicy, Ticket
from .test_incident_problem_standard import Base
from .test_policies import in_force
from .test_slm_standard import SlmStandardTests


def _grant(person, role): return RoleGrant.objects.create(organization=person.organization, person=person, role=role)


def _policies(cls):
    calendar = BusinessCalendar.objects.create(organization=cls.org, name='24', timezone='Asia/Seoul', weekdays=list(range(7)), starts_at='00:00', ends_at='24:00', holidays=[])
    for level in range(1, 6): SLAPolicy.objects.create(organization=cls.org, calendar=calendar, name=f'P{level}', priority=level, version=1, response_minutes=60, resolution_minutes=600, warning_percent=80, pause_on_pending=True)


class Quick(Base):
    def dispatched(self, title='메일 안 됨', **data): return super().dispatched(title, impact=2, urgency=2, **data)


class Reports(Quick):
    """Helpers of the evaluation tests without running those tests again."""
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        _policies(cls)
        for person in (cls.admin, cls.peer): _grant(person, 'SERVICE_MANAGER')
        slm.ensure(cls.org)
        SlaKpiDefinition.objects.filter(organization=cls.org, code='CSAT').update(period='MONTHLY')

    contract, call, act = SlmStandardTests.contract, SlmStandardTests.call, SlmStandardTests.act
    standards, last_month, evaluation = SlmStandardTests.standards, SlmStandardTests.last_month, SlmStandardTests.evaluation
    line, reported = SlmStandardTests.line, SlmStandardTests.reported

    def page(self, person, path, status=200):
        self.client.force_login(person.user)
        r = self.client.get(path)
        self.assertEqual(r.status_code, status, path)
        return r


class DutyTests(Base):
    def test_a_named_person_takes_the_duty_over(self):
        self.assertTrue(duties.may(self.manager, 'PROBLEM'))
        self.assertFalse(duties.may(self.employee, 'PROBLEM'))
        _grant(self.peer, 'PROBLEM_MANAGER')
        self.assertEqual({x.id for x in duties.people(self.org, 'PROBLEM')}, {self.peer.id})
        self.assertFalse(duties.may(self.manager, 'PROBLEM'))
        self.assertTrue(duties.may(self.manager, 'CHANGE'))
        self.assertTrue(duties.may(self.manager, 'RELEASE'))

    def test_a_retired_person_does_not_keep_the_duty(self):
        _grant(self.peer, 'PROBLEM_MANAGER')
        type(self.peer).objects.filter(id=self.peer.id).update(active=False)
        self.assertTrue(duties.may(type(self.manager).objects.get(id=self.manager.id), 'PROBLEM'))


class MetricTests(Quick):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        _policies(cls)

    def value(self, code):
        now = timezone.now()
        return slm_metrics.STANDARD[code][3](self.org, now - timedelta(days=2), now + timedelta(days=2), None)

    def test_no_record_means_no_value(self):
        for code in slm_metrics.STANDARD:
            with self.subTest(code): self.assertIsNone(self.value(code)[2])

    def test_incident_indicators_and_rework(self):
        a, b = self.dispatched('첫째'), self.dispatched('둘째')
        for t in (a, b): self.act(self.agent, t, 'START'); self.act(self.agent, t, 'RESOLVE', reason='조치함', resolution='재기동')
        self.assertEqual([str(x) for x in self.value('K-02')], ['2', '2', '100.0'])
        self.assertEqual(self.value('K-01')[1], 2)
        self.assertEqual(self.value('K-03')[1], 2)
        self.assertEqual(self.value('K-04')[2], 0)
        self.act(self.employee, a, 'REOPEN', reason='다시 안 됨')
        self.assertEqual(self.value('K-04')[1], 2)
        SLAInstance.objects.filter(ticket=b).update(resolution_due_at=timezone.now() - timedelta(days=1))
        self.assertLess(self.value('K-02')[2], 100)

    def test_cancelled_records_do_not_count(self):
        t = self.dispatched(); self.act(self.agent, t, 'START'); self.act(self.agent, t, 'RESOLVE', reason='조치함', resolution='재기동')
        Ticket.objects.filter(id=t.id).update(status='CANCELLED')
        for code in ('K-01', 'K-02', 'K-03', 'K-04'): self.assertIsNone(self.value(code)[2])


class ReportTests(Reports):
    def test_draft_words_files_and_the_closed_report(self):
        self.standards()
        e = self.evaluation(self.contract())
        url = f'/slm/evaluations/{e.id}/report'
        draft = self.page(self.manager, url)
        for title in ('1. 요약', '2. 건수', '3. 서비스수준', '4. 목표를 넘긴 건', '5. 보류', '6. 주요 장애', '7. 변경', '8. 문제', '9. 개선 조치'): self.assertContains(draft, title)
        self.assertContains(draft, '초안')
        self.call(self.manager, e, 'results', line_id=self.line(e, 'CSAT'), value='3.6', evidence='조사 결과')
        self.act(self.manager, e, 'SUBMIT'); self.act(self.admin, e, 'APPROVE')
        self.act(self.manager, e, 'REQUEST', summary='만족도 하락'); self.act(self.admin, e, 'FINALIZE')
        self.call(self.manager, e, 'report', 422, 'INVALID_FIELD', points='하나\n둘\n셋\n넷')
        self.call(self.manager, e, 'report', 422, 'INVALID_FIELD', causes='번호 없는 줄')
        self.call(self.manager, e, 'report', points='만족도 <주의>\n인력 보강', causes='inc-1: 부품 지연')
        self.assertEqual(SlaReport.objects.get(evaluation=e).causes, {'INC-1': '부품 지연'})
        self.call(self.employee, e, 'report', 403, points='하나')
        page = self.page(self.manager, url)
        self.assertContains(page, '만족도 &lt;주의&gt;'); self.assertContains(page, '만족도 하락')
        self.call(self.manager, e, 'improvements', 201, line_id=self.line(e, 'CSAT'), plan='응대 교육', owner_id=str(self.admin.id), due_on=(timezone.localdate() + timedelta(days=10)).isoformat())
        self.act(self.manager, e, 'COMPLETE', customer_opinion='개선 바람')
        report = SlaReport.objects.get(evaluation=e)
        self.assertEqual((e.status, len(report.content), report.closed_at is not None), ('CLOSED', 9, True))
        kept = report.content
        self.dispatched('마감 뒤 장애')
        after = self.page(self.manager, url)
        self.assertContains(after, '확정본'); self.assertNotContains(after, '보고서 작성')
        self.assertEqual(json.dumps(after.context['r']['sections'], ensure_ascii=False), json.dumps(kept, ensure_ascii=False))
        self.call(self.manager, e, 'report', 409, 'REPORT_CLOSED', points='고침')
        word = self.page(self.manager, url + '.docx')
        with zipfile.ZipFile(io.BytesIO(word.content)) as z:
            self.assertIsNone(z.testzip())
            from xml.dom import minidom
            for name in z.namelist():
                if not name.endswith('.xlsx'): minidom.parseString(z.read(name))
            self.assertIn('만족도 &lt;주의&gt;', z.read('word/document.xml').decode())
        with zipfile.ZipFile(io.BytesIO(self.page(self.manager, url + '.xlsx').content)) as z: self.assertEqual(len([n for n in z.namelist() if n.startswith('xl/worksheets/sheet')]), 10)
        for path in (url, url + '.docx', url + '.xlsx'): self.page(self.employee, path, 403)

    def test_the_trend_is_a_table_and_lines_on_the_page_and_in_the_files(self):
        from . import xlsx
        self.standards()
        e = self.evaluation(self.contract())
        self.dispatched()
        lo, hi = slm_report._bounds(e.month.year, e.month.month)
        ids = list(Ticket.objects.filter(organization=self.org, type='INCIDENT').values_list('id', flat=True))
        Ticket.objects.filter(id__in=ids).update(created_at=lo + timedelta(days=2))
        table, block = slm_report._volume(e)[1:]
        self.assertEqual((block['kind'], len(block['labels']), [c['title'] for c in block['charts']]), ('lines', 6, ['서비스 요청', '장애', '문제', '변경', '릴리스']))
        for row, c in zip(table['rows'], block['charts']):  # the lines draw what the table says
            self.assertEqual(row[1:], [f'{a} / {b}' for a, b in zip(c['lines'][0][1], c['lines'][1][1])])
        self.assertEqual(block['charts'][1]['lines'][0][1][-1], len(ids))
        url = f'/slm/evaluations/{e.id}/report'
        page = self.page(self.manager, url)
        self.assertContains(page, '<figure class="line-chart">', 5); self.assertContains(page, '<polyline', 10)
        self.assertContains(page, f"{block['labels'][-1]} 등록 {len(ids)}건")
        book = self.page(self.manager, url + '.xlsx').content
        rows = xlsx.read(book)['2 건수']
        at = next(i for i, r in enumerate(rows) if r[:2] == ['장애', '등록']) + 1
        self.assertEqual(rows[at - 1][-1], str(len(ids)))
        with zipfile.ZipFile(io.BytesIO(book)) as z:
            self.assertEqual(len([n for n in z.namelist() if n.startswith('xl/charts/')]), 5)
            self.assertIn(f"'2 건수'!$C${at}:$H${at}", z.read('xl/charts/chart3_2.xml').decode())
        with zipfile.ZipFile(io.BytesIO(self.page(self.manager, url + '.docx').content)) as z:
            self.assertEqual(len([n for n in z.namelist() if n.startswith('word/charts/chart')]), 5)
            self.assertEqual(xlsx.read(z.read('word/embeddings/chart2.xlsx'))['Sheet1'][1][-1], str(len(ids)))

    def test_lines_of_a_report_scale(self):
        def ends(a, b): return slm_report.drawn(dict(labels=['1', '2'], charts=[dict(title='x', lines=[['등록', a], ['완료', b]])]))[0]
        empty = ends([0, 0], [0, 0])
        self.assertEqual([g['value'] for g in empty['scale']], [0, 1, 2])
        for values in (([0, 0], [0, 0]), ([5, 100], [3, 99]), ([1, 0], [0, 1234])):
            c = ends(*values)
            self.assertGreaterEqual(c['scale'][-1]['value'], max(map(max, values)))
            self.assertGreaterEqual(abs(c['lines'][0]['end'] - c['lines'][1]['end']), 11.9)
            self.assertTrue(all(12 <= d['y'] <= 132 for l in c['lines'] for d in l['dots']))

    def test_late_records_major_incidents_and_security_incidents(self):
        self.standards()
        e = self.evaluation(self.contract())
        t, secret = self.dispatched('늦은 장애'), self.dispatched('숨긴 장애')
        lo, hi = slm_report._bounds(e.month.year, e.month.month)
        moment = lo + timedelta(days=3)
        for x in (t, secret):
            SLAInstance.objects.filter(ticket=x).update(resolution_due_at=moment, resolved_at=moment + timedelta(hours=5))
            m = MajorIncident.objects.create(organization=self.org, ticket=x, lead=self.agent, declared_by=self.manager, reason='전사 영향')
            MajorIncident.objects.filter(id=m.id).update(created_at=moment)
        SecurityIncident.objects.create(organization=self.org, ticket=secret, marked_by=self.manager)
        text = json.dumps(slm_report._build(e, None), ensure_ascii=False)
        self.assertIn('늦은 장애', text); self.assertIn('5.0시간', text); self.assertIn('전사 영향', text)
        self.assertNotIn('숨긴 장애', text)

    def test_the_score_is_compared_with_the_month_before(self):
        self.standards()
        e = self.reported(self.contract())
        self.assertIn('비교할 확정 점수가 없습니다', slm_report._compared(e))
        y, m = slm_report._month(e, 1)
        type(e).objects.create(organization=self.org, contract=e.contract, number='SLE-OLD', month=slm.date(y, m, 1), revision=1, status='REPORT', score='90.00', lines=[], finalized_at=timezone.now(), created_by=self.manager)
        self.assertIn('지난달 90.00점보다', slm_report._compared(e))

    def test_the_draft_is_due_on_the_working_day_of_the_policy(self):
        self.standards()
        e = self.evaluation(self.contract())
        in_force(self.org, self.manager, 'sla.report', days=5)
        first = timezone.localtime().replace(day=1, hour=9, minute=0)
        def told(): return Notification.objects.filter(object_id=e.id, subject__contains='월간 보고서 초안').count()
        ev.notices(first)
        self.assertEqual(told(), 0)
        later = first + timedelta(days=20)
        with mock.patch('django.utils.timezone.now', return_value=later): ev.notices(later)
        sent = told()
        self.assertGreater(sent, 0)
        with mock.patch('django.utils.timezone.now', return_value=later): ev.notices(later + timedelta(hours=1))
        self.assertEqual(told(), sent)

    def test_menu_pages(self):
        self.standards()
        self.reported(self.contract())
        self.assertContains(self.page(self.manager, f'/slm/scores?year={self.last_month().year}'), 'IT 운영 (1차)')
        self.assertContains(self.page(self.manager, '/slm/services'), '장애 관리')
        pool = self.page(self.manager, '/slm/kpis')
        self.assertContains(pool, 'KPI 등록')
        for path in ('/slm/scores', '/slm/services', '/slm/kpis'): self.page(self.employee, path, 403)

    def test_a_closed_report_cannot_be_empty(self):
        self.standards()
        e = self.evaluation(self.contract())
        with self.assertRaises(IntegrityError), transaction.atomic(): SlaReport.objects.create(organization=self.org, evaluation=e, updated_by=self.manager, closed_at=timezone.now())

    def test_owner_confirms_and_the_result_person_only_enters(self):
        self.standards()
        _grant(self.peer, 'SERVICE_OWNER'); _grant(self.agent, 'RESULT_ENTRY')
        e = self.evaluation(self.contract())
        self.call(self.agent, e, 'results', line_id=self.line(e, 'CSAT'), value='4.6', evidence='조사')
        self.assertFalse(slm.confirms(self.agent)); self.assertTrue(slm.confirms(self.peer))
        self.assertFalse(slm.confirms(self.admin))  # the named owner took the duty over
        self.act(self.manager, e, 'SUBMIT'); self.act(self.admin, e, 'APPROVE'); self.act(self.manager, e, 'REQUEST', summary='이상 없음')
        self.act(self.admin, e, 'FINALIZE', 409); self.act(self.peer, e, 'FINALIZE')
        self.page(self.agent, '/slm/evaluations'); self.page(self.peer, '/slm/evaluations')


class NoticeTests(Base):
    def send(self, person, data, expected=201, ident=''): return self.ok(self.post(person, '/api/v1/notices' + (f'/{ident}' if ident else ''), data), expected)

    def test_publish_show_change_and_end(self):
        now = timezone.localtime()
        local = lambda at: at.strftime('%Y-%m-%dT%H:%M')
        body = dict(kind='MAINTENANCE', title='메일 점검', body='<b>점검</b>합니다', starts_at=local(now + timedelta(days=1)), ends_at=local(now + timedelta(days=1, hours=2)), tell=True)
        self.send(self.employee, body, 403)
        self.send(self.manager, dict(body, ends_at=local(now)), 422)
        self.send(self.manager, dict(body, kind='X'), 422)
        n = self.send(self.manager, body)
        self.assertEqual((n['state'], n['kind_label']), ('예정', '점검'))
        self.assertTrue(Notification.objects.filter(recipient=self.employee, subject__contains='점검').exists())
        self.client.force_login(self.employee.user)
        self.assertContains(self.client.get('/'), '메일 점검')
        page = self.client.get('/notices')
        self.assertContains(page, '&lt;b&gt;점검'); self.assertNotContains(page, '공지 등록')
        self.send(self.manager, dict(title='메일 점검 취소', starts_at=local(now - timedelta(hours=3)), ends_at=local(now - timedelta(hours=1)), expected_version=n['version']), 200, n['id'])
        self.send(self.manager, dict(title='늦은 수정', expected_version=n['version']), 409, n['id'])
        self.assertFalse(notices.current(self.org).exists())
        self.client.force_login(self.employee.user)
        self.assertNotContains(self.client.get('/'), '메일 점검')


class ScreenTests(Quick):
    def test_menu_policy_hides_the_resource_lists_from_employees(self):
        self.client.force_login(self.employee.user)
        self.assertEqual(self.client.get('/assets').status_code, 200)
        in_force(self.org, self.manager, 'menu.resources', shown='STAFF')
        self.assertRedirects(self.client.get('/assets'), '/login/')  # other menus are other rights: sign in again
        self.client.force_login(self.employee.user)
        self.assertEqual(self.client.get('/assets').status_code, 403)
        self.assertEqual(self.client.get('/my-assets').status_code, 200)
        self.client.force_login(self.manager.user)
        self.assertEqual(self.client.get('/cis').status_code, 200)

    def test_status_pages_show_the_monthly_trend(self):
        self.dispatched()
        self.client.force_login(self.manager.user)
        self.assertContains(self.client.get('/work/incidents/open'), '월별 추이')
        self.assertNotContains(self.client.get('/work/problems/open'), '월별 추이')  # nothing registered or ended
